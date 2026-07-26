"""Paper broker trade-update streaming and idempotent state reconciliation.

The stream is advisory; Alpaca REST remains the recovery source of truth.  A
full reconciliation runs at application startup and after every reconnect so
events missed while disconnected cannot leave the dashboard permanently stale.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
from collections import deque
from collections.abc import Awaitable, Callable
from contextlib import suppress
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any, Literal
from urllib.parse import urlparse

from websockets.asyncio.client import connect

from .audit import AuditStore, emit
from .market import TradingProvider
from .market.alpaca import normalize_alpaca_order
from .market.stream import (
    StreamAuthenticationError,
    StreamConnection,
    StreamError,
    StreamProtocolError,
    WebSocketStreamConnection,
)
from .models import Order, Position, TradeUpdate, TradingAccount


class BrokerStateUnavailable(StreamError):
    """Raised when broker state has not completed a successful reconciliation."""


@dataclass(frozen=True)
class ReconciliationHealth:
    status: str
    reconciled_at: datetime | None
    version: int
    account_id: str | None
    position_count: int
    order_count: int
    last_error: str | None


@dataclass(frozen=True)
class TradeUpdateStreamHealth:
    status: str
    connected_at: datetime | None
    last_message_at: datetime | None
    last_heartbeat_at: datetime | None
    reconnect_count: int
    last_error: str | None
    reconciliation: ReconciliationHealth


class BrokerReconciliationService:
    """Maintain one atomically replaced account, position and order snapshot."""

    def __init__(
        self,
        provider: TradingProvider,
        audit_store: AuditStore,
        *,
        environment: Literal["paper"] = "paper",
        replay_window: int = 4096,
        position_symbols_changed: Callable[[tuple[str, ...]], Awaitable[None]] | None = None,
    ) -> None:
        if environment != "paper" or provider.environment != "paper":
            raise ValueError("Milestone 1 broker reconciliation is paper-only")
        if replay_window < 1:
            raise ValueError("replay_window must be positive")
        self.provider = provider
        self.audit = audit_store
        self.environment = environment
        self._account: TradingAccount | None = None
        self._positions: dict[str, Position] = {}
        self._orders: dict[str, Order] = {}
        self._state_lock = asyncio.Lock()
        self._reconcile_lock = asyncio.Lock()
        self._reconciled_at: datetime | None = None
        self._version = 0
        self._status = "uninitialized"
        self._last_error: str | None = None
        self._replay_window = replay_window
        self._position_symbols_changed = position_symbols_changed
        self._seen_order: deque[str] = deque(maxlen=replay_window)
        self._seen_keys: set[str] = set()
        for event in reversed(self.audit.query(category="order", limit=replay_window)):
            event_key = event.payload.get("event_fingerprint")
            if isinstance(event_key, str):
                self._remember_event(event_key)

    @property
    def health(self) -> ReconciliationHealth:
        return ReconciliationHealth(
            status=self._status,
            reconciled_at=self._reconciled_at,
            version=self._version,
            account_id=self._account.id if self._account else None,
            position_count=len(self._positions),
            order_count=len(self._orders),
            last_error=self._last_error,
        )

    async def reconcile(self, *, reason: str) -> None:
        """Atomically replace local state from the paper broker REST API."""
        async with self._reconcile_lock:
            self._status = "reconciling"
            try:
                account, positions, orders = await asyncio.gather(
                    self.provider.get_account(),
                    self.provider.get_positions(),
                    self.provider.get_orders(),
                )
                self._validate_environment(account, orders)
                async with self._state_lock:
                    previous_by_client = {
                        item.client_order_id: item for item in self._orders.values()
                    }
                    for order in orders:
                        previous = self._orders.get(order.id) or previous_by_client.get(
                            order.client_order_id
                        )
                        if previous is not None:
                            order.strategy_id = previous.strategy_id
                            order.proposal_id = previous.proposal_id
                    self._account = account
                    self._positions = {position.symbol: position for position in positions}
                    self._orders = {order.id: order for order in orders}
                    self._version += 1
                    self._reconciled_at = datetime.now(UTC)
                    self._last_error = None
                    self._status = "ready"
                await self._notify_positions(positions)
                emit(
                    self.audit,
                    category="trading_state",
                    action="reconciled",
                    payload={
                        "reason": reason,
                        "version": self._version,
                        "positions": len(positions),
                        "orders": len(orders),
                    },
                    actor="broker_reconciler",
                    environment=self.environment,
                )
            except Exception as exc:
                self._status = "error"
                self._last_error = f"{type(exc).__name__}: {exc}"
                raise

    async def apply_trade_update(self, update: TradeUpdate) -> bool:
        """Apply an event once, refresh portfolio state, and append one audit event."""
        if update.order.environment != self.environment:
            raise PermissionError("Trade update environment does not match reconciliation state")
        event_key = _trade_update_key(update)
        async with self._state_lock:
            if event_key in self._seen_keys:
                return False

        try:
            account, positions = await asyncio.gather(
                self.provider.get_account(), self.provider.get_positions()
            )
            self._validate_environment(account, [update.order])
        except Exception as exc:
            self._status = "error"
            self._last_error = f"{type(exc).__name__}: {exc}"
            raise

        async with self._state_lock:
            if event_key in self._seen_keys:
                return False
            previous = self._orders.get(update.order.id)
            if previous is not None:
                update.order.strategy_id = previous.strategy_id
                update.order.proposal_id = previous.proposal_id
            self._orders[update.order.id] = update.order
            self._account = account
            self._positions = {position.symbol: position for position in positions}
            self._remember_event(event_key)
            self._version += 1
            self._reconciled_at = datetime.now(UTC)
            self._last_error = None
            self._status = "ready"

        await self._notify_positions(positions)
        emit(
            self.audit,
            category="order",
            action=_audit_action(update.event),
            payload={
                "event": update.event,
                "event_fingerprint": event_key,
                "execution_id": update.execution_id,
                "event_id": update.event_id,
                "order": update.order.model_dump(mode="json"),
                "price": str(update.price) if update.price is not None else None,
                "qty": str(update.qty) if update.qty is not None else None,
                "position_qty": (
                    str(update.position_qty) if update.position_qty is not None else None
                ),
            },
            actor="alpaca",
            environment=self.environment,
            correlation_id=update.order.client_order_id,
        )
        return True

    async def record_submitted(self, order: Order) -> None:
        if order.environment != self.environment:
            raise PermissionError("Submitted order environment does not match reconciliation state")
        async with self._state_lock:
            self._orders[order.id] = order.model_copy(deep=True)
            self._version += 1

    async def get_account(self) -> TradingAccount:
        async with self._state_lock:
            if self._account is None:
                raise BrokerStateUnavailable("Paper broker account has not reconciled")
            return self._account.model_copy(deep=True)

    async def get_positions(self) -> list[Position]:
        async with self._state_lock:
            if self._account is None:
                raise BrokerStateUnavailable("Paper broker positions have not reconciled")
            return [position.model_copy(deep=True) for position in self._positions.values()]

    async def get_orders(self) -> list[Order]:
        async with self._state_lock:
            if self._account is None:
                raise BrokerStateUnavailable("Paper broker orders have not reconciled")
            orders = [order.model_copy(deep=True) for order in self._orders.values()]
        return sorted(orders, key=lambda order: order.updated_at, reverse=True)

    def _validate_environment(self, account: TradingAccount, orders: list[Order]) -> None:
        if account.environment != self.environment:
            raise PermissionError("Broker account environment does not match paper reconciliation")
        if any(order.environment != self.environment for order in orders):
            raise PermissionError("Broker order environment does not match paper reconciliation")

    def _remember_event(self, event_key: str) -> None:
        if event_key in self._seen_keys:
            return
        if len(self._seen_order) == self._replay_window and self._seen_order:
            self._seen_keys.discard(self._seen_order[0])
        self._seen_order.append(event_key)
        self._seen_keys.add(event_key)

    async def _notify_positions(self, positions: list[Position]) -> None:
        if self._position_symbols_changed is None:
            return
        await self._position_symbols_changed(
            tuple(dict.fromkeys(position.symbol.upper() for position in positions))
        )


class AlpacaTradeUpdateConnector:
    """Open Alpaca's paper trading WebSocket and subscribe to trade updates."""

    def __init__(
        self,
        *,
        api_key: str,
        api_secret: str,
        trading_host: str,
        environment: Literal["paper"] = "paper",
        open_timeout_seconds: float = 10.0,
        ping_timeout_seconds: float = 10.0,
    ) -> None:
        if (
            environment != "paper"
            or urlparse(trading_host).hostname != "paper-api.alpaca.markets"
        ):
            raise ValueError("Trade-update streaming is restricted to the Alpaca paper host")
        self._api_key = api_key
        self._api_secret = api_secret
        self._url = _stream_url(trading_host)
        self._open_timeout_seconds = open_timeout_seconds
        self._ping_timeout_seconds = ping_timeout_seconds

    def __repr__(self) -> str:
        return f"AlpacaTradeUpdateConnector(url={self._url!r}, environment='paper')"

    async def __call__(self) -> StreamConnection:
        websocket = await connect(
            self._url,
            open_timeout=self._open_timeout_seconds,
            ping_interval=None,
            close_timeout=self._ping_timeout_seconds,
            max_queue=128,
        )
        connection = WebSocketStreamConnection(websocket)
        try:
            await connection.send_json(
                {"action": "auth", "key": self._api_key, "secret": self._api_secret}
            )
            await asyncio.wait_for(
                self._expect_authorized(connection), timeout=self._open_timeout_seconds
            )
            await connection.send_json(
                {"action": "listen", "data": {"streams": ["trade_updates"]}}
            )
            await asyncio.wait_for(
                self._expect_listening(connection), timeout=self._open_timeout_seconds
            )
        except Exception:
            await connection.close()
            raise
        return connection

    @staticmethod
    async def _expect_authorized(connection: StreamConnection) -> None:
        for message in await connection.receive_json():
            if message.get("stream") != "authorization":
                continue
            data = message.get("data") or {}
            if data.get("status") == "authorized":
                return
            raise StreamAuthenticationError("Alpaca paper trade stream authorization failed")
        raise StreamProtocolError("Expected Alpaca trade-stream authorization response")

    @staticmethod
    async def _expect_listening(connection: StreamConnection) -> None:
        for message in await connection.receive_json():
            if message.get("stream") == "listening":
                streams = (message.get("data") or {}).get("streams", [])
                if "trade_updates" in streams:
                    return
                raise StreamProtocolError("Alpaca did not enable trade_updates")
            if message.get("action") == "error":
                raise StreamProtocolError(_error_message(message))
        raise StreamProtocolError("Expected Alpaca trade-stream listening response")


class TradeUpdateStreamManager:
    """Reconnect a paper trade stream and reconcile every connection boundary."""

    def __init__(
        self,
        connector: AlpacaTradeUpdateConnector,
        reconciliation: BrokerReconciliationService,
        *,
        heartbeat_interval_seconds: float = 20.0,
        heartbeat_timeout_seconds: float = 10.0,
        reconnect_initial_seconds: float = 0.5,
        reconnect_max_seconds: float = 15.0,
    ) -> None:
        self._connector = connector
        self._reconciliation = reconciliation
        self._heartbeat_interval = heartbeat_interval_seconds
        self._heartbeat_timeout = heartbeat_timeout_seconds
        self._reconnect_initial = reconnect_initial_seconds
        self._reconnect_max = reconnect_max_seconds
        self._stop = asyncio.Event()
        self._task: asyncio.Task[None] | None = None
        self._connection: StreamConnection | None = None
        self._status = "stopped"
        self._connected_at: datetime | None = None
        self._last_message_at: datetime | None = None
        self._last_heartbeat_at: datetime | None = None
        self._reconnect_count = 0
        self._last_error: str | None = None

    @property
    def health(self) -> TradeUpdateStreamHealth:
        return TradeUpdateStreamHealth(
            status=self._status,
            connected_at=self._connected_at,
            last_message_at=self._last_message_at,
            last_heartbeat_at=self._last_heartbeat_at,
            reconnect_count=self._reconnect_count,
            last_error=self._last_error,
            reconciliation=self._reconciliation.health,
        )

    async def start(self) -> None:
        if self._task is not None and not self._task.done():
            return
        self._stop.clear()
        self._status = "connecting"
        self._task = asyncio.create_task(self._run(), name="paper-trade-update-stream")

    async def close(self) -> None:
        self._stop.set()
        if self._task is not None:
            self._task.cancel()
            with suppress(asyncio.CancelledError):
                await self._task
        if self._connection is not None:
            with suppress(Exception):
                await self._connection.close()
        self._task = None
        self._connection = None
        self._status = "stopped"

    async def request_reconnect(self, *, reason: str = "diagnostic_drill") -> None:
        """Close the active paper stream so the normal reconnect path is exercised."""
        if self._task is None or self._task.done() or self._stop.is_set():
            raise RuntimeError("Paper trade-update stream is not running")
        connection = self._connection
        if connection is None:
            raise RuntimeError("Paper trade-update stream is not connected")
        self._status = "reconnecting"
        self._last_error = f"Reconnect requested: {reason[:80]}"
        await connection.close()

    async def _run(self) -> None:
        reconnect_delay = self._reconnect_initial
        while not self._stop.is_set():
            self._status = "connecting" if self._reconnect_count == 0 else "reconnecting"
            try:
                await self._run_connection()
                reconnect_delay = self._reconnect_initial
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                self._last_error = f"{type(exc).__name__}: {exc}"
                self._status = "reconnecting"
                self._reconnect_count += 1
                try:
                    await asyncio.wait_for(self._stop.wait(), timeout=reconnect_delay)
                except TimeoutError:
                    pass
                reconnect_delay = min(
                    max(reconnect_delay * 2, self._reconnect_initial), self._reconnect_max
                )

    async def _run_connection(self) -> None:
        connection = await self._connector()
        self._connection = connection
        now = datetime.now(UTC)
        self._connected_at = now
        self._last_heartbeat_at = now
        self._last_error = None
        try:
            await self._reconciliation.reconcile(reason="trade_stream_connected")
            self._status = "connected"
            while not self._stop.is_set():
                try:
                    messages = await asyncio.wait_for(
                        connection.receive_json(), timeout=self._heartbeat_interval
                    )
                except TimeoutError:
                    await asyncio.wait_for(
                        connection.ping(), timeout=self._heartbeat_timeout
                    )
                    self._last_heartbeat_at = datetime.now(UTC)
                    continue
                self._last_message_at = datetime.now(UTC)
                for message in messages:
                    await self._handle_message(message)
        finally:
            self._connection = None
            with suppress(Exception):
                await connection.close()

    async def _handle_message(self, message: dict[str, Any]) -> None:
        if message.get("action") == "error":
            raise StreamProtocolError(_error_message(message))
        if message.get("stream") != "trade_updates":
            return
        update = normalize_trade_update(message, environment="paper")
        await self._reconciliation.apply_trade_update(update)


def normalize_trade_update(
    message: dict[str, Any], *, environment: Literal["paper"]
) -> TradeUpdate:
    data = message.get("data")
    if message.get("stream") != "trade_updates" or not isinstance(data, dict):
        raise StreamProtocolError("Invalid Alpaca trade_updates envelope")
    raw_order = data.get("order")
    event = data.get("event")
    if not isinstance(raw_order, dict) or not isinstance(event, str):
        raise StreamProtocolError("Alpaca trade update is missing event or order")
    order = normalize_alpaca_order(raw_order, environment)
    raw_timestamp = data.get("timestamp") or data.get("at")
    timestamp = _parse_timestamp(raw_timestamp) if raw_timestamp else order.updated_at
    return TradeUpdate(
        event=event,
        order=order,
        timestamp=timestamp,
        execution_id=_optional_string(data.get("execution_id")),
        event_id=_optional_string(data.get("event_id")),
        price=_optional_decimal(data.get("price")),
        qty=_optional_decimal(data.get("qty")),
        position_qty=_optional_decimal(data.get("position_qty")),
    )


def _trade_update_key(update: TradeUpdate) -> str:
    stable = {
        "event": update.event,
        "event_id": update.event_id,
        "execution_id": update.execution_id,
        "order_id": update.order.id,
        "order_updated_at": update.order.updated_at.isoformat(),
        "status": update.order.status.value,
        "filled_qty": str(update.order.filled_qty),
        "price": str(update.price) if update.price is not None else None,
        "qty": str(update.qty) if update.qty is not None else None,
    }
    encoded = json.dumps(stable, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def _audit_action(event: str) -> str:
    return {
        "fill": "filled",
        "partial_fill": "partially_filled",
        "canceled": "canceled",
        "rejected": "rejected",
        "expired": "expired",
    }.get(event, f"broker_{event}")


def _stream_url(trading_host: str) -> str:
    host = trading_host.rstrip("/")
    if host.startswith("https://"):
        host = "wss://" + host.removeprefix("https://")
    elif host.startswith("http://"):
        host = "ws://" + host.removeprefix("http://")
    return f"{host}/stream"


def _parse_timestamp(value: Any) -> datetime:
    if not isinstance(value, str):
        raise StreamProtocolError(f"Invalid trade-update timestamp: {value!r}")
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError as exc:
        raise StreamProtocolError(f"Invalid trade-update timestamp: {value!r}") from exc


def _optional_string(value: Any) -> str | None:
    return str(value) if value not in (None, "") else None


def _optional_decimal(value: Any) -> Decimal | None:
    return Decimal(str(value)) if value not in (None, "") else None


def _error_message(message: dict[str, Any]) -> str:
    data = message.get("data")
    if isinstance(data, dict):
        return str(data.get("error_message") or data.get("message") or "trade stream error")
    return str(message.get("message") or "trade stream error")
