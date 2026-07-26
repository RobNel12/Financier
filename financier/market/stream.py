"""Shared, reconnecting Alpaca market-stream infrastructure.

The manager owns one authenticated upstream connection and fans normalized
events out to any number of in-process consumers.  It deliberately has no
FastAPI dependency so reconnect, ordering, and prioritization can be tested
without a network or browser.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import Awaitable, Callable, Iterable
from contextlib import suppress
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation
from enum import IntEnum
from typing import Any, Literal, Protocol
from uuid import uuid4

from websockets.asyncio.client import connect

from ..models import MarketEvent, MarketSnapshot

_CRYPTO_BASES = {
    "AAVE",
    "AVAX",
    "BCH",
    "BTC",
    "DOGE",
    "ETH",
    "LINK",
    "LTC",
    "SOL",
    "UNI",
}


def is_crypto_symbol(symbol: str) -> bool:
    normalized = symbol.upper()
    return "/" in normalized or normalized in _CRYPTO_BASES


def alpaca_crypto_symbol(symbol: str) -> str:
    normalized = symbol.upper()
    return normalized if "/" in normalized else f"{normalized}/USD"


def dashboard_symbol(symbol: str) -> str:
    """Use the base symbol for USD crypto pairs in the existing UI contract."""
    normalized = symbol.upper()
    if normalized.endswith("/USD"):
        return normalized.removesuffix("/USD")
    return normalized


class StreamError(RuntimeError):
    """Base error for a normalized upstream stream failure."""


class StreamAuthenticationError(StreamError):
    """The upstream connection rejected its credentials."""


class StreamProtocolError(StreamError):
    """The upstream sent an invalid or explicit error frame."""


class SubscriptionPriority(IntEnum):
    """Priority used when the provider's unique-symbol limit is reached."""

    WATCHLIST = 10
    VIEWED = 20
    ALERT = 30
    POSITION = 40


class StreamConnection(Protocol):
    async def send_json(self, message: dict[str, Any]) -> None: ...

    async def receive_json(self) -> list[dict[str, Any]]: ...

    async def ping(self) -> None: ...

    async def close(self) -> None: ...


StreamConnector = Callable[[], Awaitable[StreamConnection]]


class WebSocketStreamConnection:
    """Small adapter around ``websockets`` for easy deterministic testing."""

    def __init__(self, websocket: Any) -> None:
        self._websocket = websocket

    async def send_json(self, message: dict[str, Any]) -> None:
        await self._websocket.send(json.dumps(message, separators=(",", ":")))

    async def receive_json(self) -> list[dict[str, Any]]:
        raw = await self._websocket.recv()
        if isinstance(raw, bytes):
            raw = raw.decode("utf-8")
        try:
            decoded = json.loads(raw)
        except (TypeError, UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise StreamProtocolError("Upstream stream returned invalid JSON") from exc
        messages = decoded if isinstance(decoded, list) else [decoded]
        if not all(isinstance(message, dict) for message in messages):
            raise StreamProtocolError("Upstream stream frame must contain objects")
        return messages

    async def ping(self) -> None:
        pong = await self._websocket.ping()
        await pong

    async def close(self) -> None:
        await self._websocket.close()


class AlpacaStreamConnector:
    """Open and authenticate exactly one Alpaca market-data WebSocket."""

    def __init__(
        self,
        *,
        api_key: str,
        api_secret: str,
        stream_host: str,
        endpoint: str,
        open_timeout_seconds: float = 10.0,
        ping_timeout_seconds: float = 10.0,
    ) -> None:
        self._api_key = api_key
        self._api_secret = api_secret
        self._url = f"{stream_host.rstrip('/')}/{endpoint.lstrip('/')}"
        self._open_timeout_seconds = open_timeout_seconds
        self._ping_timeout_seconds = ping_timeout_seconds

    def __repr__(self) -> str:
        return f"AlpacaStreamConnector(url={self._url!r})"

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
            await asyncio.wait_for(
                self._expect_success(connection, "connected"),
                timeout=self._open_timeout_seconds,
            )
            await connection.send_json(
                {"action": "auth", "key": self._api_key, "secret": self._api_secret}
            )
            await asyncio.wait_for(
                self._expect_success(connection, "authenticated"),
                timeout=self._open_timeout_seconds,
            )
        except Exception:
            await connection.close()
            raise
        return connection

    @staticmethod
    async def _expect_success(connection: StreamConnection, expected: str) -> None:
        messages = await connection.receive_json()
        for message in messages:
            if message.get("T") == "success" and message.get("msg") == expected:
                return
            if message.get("T") == "error":
                detail = message.get("msg", "unknown upstream error")
                if expected == "authenticated":
                    raise StreamAuthenticationError(str(detail))
                raise StreamProtocolError(str(detail))
        raise StreamProtocolError(f"Expected Alpaca {expected!r} acknowledgement")


@dataclass(frozen=True)
class StreamHealth:
    status: str
    active_symbols: tuple[str, ...]
    connected_at: datetime | None
    last_message_at: datetime | None
    last_heartbeat_at: datetime | None
    reconnect_count: int
    dropped_events: int
    last_error: str | None


@dataclass
class _SubscriptionRequest:
    id: str
    symbols: tuple[str, ...]
    priority: SubscriptionPriority
    queue: asyncio.Queue[MarketEvent]
    order: int


class StreamConsumer:
    """A bounded per-consumer queue returned by ``MarketStreamManager``."""

    def __init__(self, manager: MarketStreamManager, request: _SubscriptionRequest) -> None:
        self.id = request.id
        self.symbols = request.symbols
        self.priority = request.priority
        self._manager = manager
        self._queue = request.queue
        self._closed = False

    async def get(self) -> MarketEvent:
        return await self._queue.get()

    async def close(self) -> None:
        if not self._closed:
            self._closed = True
            await self._manager.unsubscribe(self.id)

    async def __aenter__(self) -> StreamConsumer:
        return self

    async def __aexit__(self, *_exc: object) -> None:
        await self.close()


class MarketStreamManager:
    """Maintain one upstream stream and fan it out to prioritized consumers."""

    _CHANNELS = ("quotes", "trades", "bars")

    def __init__(
        self,
        connector: StreamConnector,
        *,
        symbol_limit: int = 30,
        heartbeat_interval_seconds: float = 20.0,
        heartbeat_timeout_seconds: float = 10.0,
        reconnect_initial_seconds: float = 0.5,
        reconnect_max_seconds: float = 15.0,
        consumer_queue_size: int = 128,
    ) -> None:
        if symbol_limit < 1:
            raise ValueError("symbol_limit must be positive")
        if consumer_queue_size < 1:
            raise ValueError("consumer_queue_size must be positive")
        self._connector = connector
        self._symbol_limit = symbol_limit
        self._heartbeat_interval = heartbeat_interval_seconds
        self._heartbeat_timeout = heartbeat_timeout_seconds
        self._reconnect_initial = reconnect_initial_seconds
        self._reconnect_max = reconnect_max_seconds
        self._consumer_queue_size = consumer_queue_size
        self._requests: dict[str, _SubscriptionRequest] = {}
        self._request_counter = 0
        self._subscription_changed = asyncio.Event()
        self._stop = asyncio.Event()
        self._task: asyncio.Task[None] | None = None
        self._connection: StreamConnection | None = None
        self._upstream_symbols: set[str] = set()
        self._sequence = 0
        self._last_frames: dict[tuple[str, str], tuple[datetime, str]] = {}
        self._status = "stopped"
        self._connected_at: datetime | None = None
        self._last_message_at: datetime | None = None
        self._last_heartbeat_at: datetime | None = None
        self._reconnect_count = 0
        self._dropped_events = 0
        self._last_error: str | None = None

    @property
    def active_symbols(self) -> tuple[str, ...]:
        return self._desired_symbols()

    @property
    def health(self) -> StreamHealth:
        return StreamHealth(
            status=self._status,
            active_symbols=self.active_symbols,
            connected_at=self._connected_at,
            last_message_at=self._last_message_at,
            last_heartbeat_at=self._last_heartbeat_at,
            reconnect_count=self._reconnect_count,
            dropped_events=self._dropped_events,
            last_error=self._last_error,
        )

    async def start(self) -> None:
        if self._task is not None and not self._task.done():
            return
        self._stop.clear()
        self._status = "idle"
        self._task = asyncio.create_task(self._run(), name="market-stream-manager")

    async def close(self) -> None:
        self._stop.set()
        self._subscription_changed.set()
        if self._connection is not None:
            with suppress(Exception):
                await self._connection.close()
        if self._task is not None:
            self._task.cancel()
            with suppress(asyncio.CancelledError):
                await self._task
        self._task = None
        self._connection = None
        self._status = "stopped"

    async def subscribe(
        self,
        symbols: Iterable[str],
        *,
        priority: SubscriptionPriority = SubscriptionPriority.VIEWED,
    ) -> StreamConsumer:
        normalized = tuple(
            dict.fromkeys(symbol.strip().upper() for symbol in symbols if symbol.strip())
        )
        if not normalized:
            raise ValueError("At least one symbol is required")
        self._request_counter += 1
        request = _SubscriptionRequest(
            id=str(uuid4()),
            symbols=normalized,
            priority=priority,
            queue=asyncio.Queue(maxsize=self._consumer_queue_size),
            order=self._request_counter,
        )
        self._requests[request.id] = request
        self._subscription_changed.set()
        return StreamConsumer(self, request)

    async def unsubscribe(self, subscription_id: str) -> None:
        if self._requests.pop(subscription_id, None) is not None:
            self._subscription_changed.set()

    def _desired_symbols(self) -> tuple[str, ...]:
        ranked: dict[str, tuple[int, int, int]] = {}
        for request in self._requests.values():
            for symbol_order, symbol in enumerate(request.symbols):
                candidate = (-int(request.priority), request.order, symbol_order)
                if symbol not in ranked or candidate < ranked[symbol]:
                    ranked[symbol] = candidate
        ordered = sorted(ranked, key=lambda symbol: (*ranked[symbol], symbol))
        return tuple(ordered[: self._symbol_limit])

    async def _run(self) -> None:
        reconnect_delay = self._reconnect_initial
        while not self._stop.is_set():
            if not self._requests:
                self._status = "idle"
                self._subscription_changed.clear()
                await self._subscription_changed.wait()
                continue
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
        self._upstream_symbols.clear()
        now = datetime.now(UTC)
        self._connected_at = now
        self._last_heartbeat_at = now
        self._last_error = None
        self._status = "connected"
        receive_task: asyncio.Task[list[dict[str, Any]]] | None = None
        try:
            await self._sync_subscriptions(connection)
            receive_task = asyncio.create_task(connection.receive_json())
            while not self._stop.is_set():
                change_task = asyncio.create_task(self._subscription_changed.wait())
                stop_task = asyncio.create_task(self._stop.wait())
                done, pending = await asyncio.wait(
                    {receive_task, change_task, stop_task},
                    timeout=self._heartbeat_interval,
                    return_when=asyncio.FIRST_COMPLETED,
                )
                canceled = [task for task in pending if task is not receive_task]
                for task in canceled:
                    task.cancel()
                if canceled:
                    await asyncio.gather(*canceled, return_exceptions=True)
                if stop_task in done and stop_task.result():
                    return
                if change_task in done:
                    self._subscription_changed.clear()
                    await self._sync_subscriptions(connection)
                    if not self._requests:
                        return
                if receive_task in done:
                    messages = receive_task.result()
                    self._last_message_at = datetime.now(UTC)
                    for message in messages:
                        await self._handle_message(message)
                    receive_task = asyncio.create_task(connection.receive_json())
                if not done:
                    await asyncio.wait_for(connection.ping(), timeout=self._heartbeat_timeout)
                    self._last_heartbeat_at = datetime.now(UTC)
        finally:
            if receive_task is not None:
                receive_task.cancel()
                with suppress(asyncio.CancelledError):
                    await receive_task
            self._connection = None
            self._upstream_symbols.clear()
            with suppress(Exception):
                await connection.close()

    async def _sync_subscriptions(self, connection: StreamConnection) -> None:
        desired = set(self._desired_symbols())
        removed = sorted(self._upstream_symbols - desired)
        added = sorted(desired - self._upstream_symbols)
        if removed:
            await connection.send_json(
                {"action": "unsubscribe", **{channel: removed for channel in self._CHANNELS}}
            )
        if added:
            await connection.send_json(
                {"action": "subscribe", **{channel: added for channel in self._CHANNELS}}
            )
        self._upstream_symbols = desired

    async def _handle_message(self, message: dict[str, Any]) -> None:
        message_type = message.get("T")
        if message_type in {"success", "subscription"}:
            return
        if message_type == "error":
            code = message.get("code", "unknown")
            raise StreamProtocolError(f"Alpaca stream error {code}: {message.get('msg', '')}")
        event = self._normalize_event(message)
        if event is None:
            return
        for request in self._requests.values():
            if event.symbol not in request.symbols or event.symbol not in self._upstream_symbols:
                continue
            if request.queue.full():
                with suppress(asyncio.QueueEmpty):
                    request.queue.get_nowait()
                self._dropped_events += 1
            request.queue.put_nowait(event)

    def _normalize_event(self, message: dict[str, Any]) -> MarketEvent | None:
        kind_by_type: dict[str, Literal["quote", "trade", "bar"]] = {
            "q": "quote",
            "t": "trade",
            "b": "bar",
        }
        message_type = message.get("T")
        if not isinstance(message_type, str):
            return None
        kind = kind_by_type.get(message_type)
        symbol = str(message.get("S", "")).upper()
        raw_timestamp = message.get("t")
        if kind is None or not symbol or not isinstance(raw_timestamp, str):
            return None
        timestamp = _parse_timestamp(raw_timestamp)
        fingerprint = json.dumps(message, sort_keys=True, separators=(",", ":"), default=str)
        event_key = (kind, symbol)
        previous = self._last_frames.get(event_key)
        if previous is not None:
            previous_timestamp, previous_fingerprint = previous
            if timestamp < previous_timestamp:
                self._dropped_events += 1
                return None
            if timestamp == previous_timestamp and fingerprint == previous_fingerprint:
                self._dropped_events += 1
                return None
        self._last_frames[event_key] = (timestamp, fingerprint)
        self._sequence += 1
        return MarketEvent(
            kind=kind,
            symbol=symbol,
            payload=_event_payload(kind, message),
            timestamp=timestamp,
            sequence=self._sequence,
        )


class SnapshotProvider(Protocol):
    async def get_snapshot(self, symbol: str) -> MarketSnapshot: ...


@dataclass(frozen=True)
class BrowserSnapshot:
    sequence: int
    snapshot: MarketSnapshot


class UpstreamSnapshotSession:
    """Bridge stock and crypto stream events to browser snapshot updates."""

    def __init__(
        self,
        *,
        provider: SnapshotProvider,
        managers: dict[str, MarketStreamManager],
        symbols: Iterable[str],
        priority: SubscriptionPriority = SubscriptionPriority.VIEWED,
    ) -> None:
        self._provider = provider
        self._managers = managers
        self._priority = priority
        self._symbols = tuple(
            dict.fromkeys(dashboard_symbol(symbol.strip()) for symbol in symbols if symbol.strip())
        )
        if not self._symbols:
            raise ValueError("At least one symbol is required")
        self._upstream_to_dashboard = {
            (
                alpaca_crypto_symbol(symbol)
                if is_crypto_symbol(symbol)
                else symbol
            ): symbol
            for symbol in self._symbols
        }
        self._snapshots: dict[str, MarketSnapshot] = {}
        self._consumers: list[StreamConsumer] = []
        self._receive_tasks: dict[asyncio.Task[MarketEvent], StreamConsumer] = {}
        self._ready_events: list[MarketEvent] = []
        self._sequence = 0
        self._started = False

    async def start(self) -> list[BrowserSnapshot]:
        if self._started:
            raise RuntimeError("Snapshot session is already started")
        self._started = True
        stock_symbols = [symbol for symbol in self._symbols if not is_crypto_symbol(symbol)]
        crypto_symbols = [
            alpaca_crypto_symbol(symbol) for symbol in self._symbols if is_crypto_symbol(symbol)
        ]
        try:
            for manager_name, group in (("stock", stock_symbols), ("crypto", crypto_symbols)):
                if not group:
                    continue
                manager = self._managers.get(manager_name)
                if manager is None:
                    raise StreamError(f"Missing {manager_name} stream manager")
                consumer = await manager.subscribe(group, priority=self._priority)
                self._consumers.append(consumer)

            snapshots = await asyncio.gather(
                *(self._provider.get_snapshot(symbol) for symbol in self._symbols)
            )
            for requested_symbol, snapshot in zip(self._symbols, snapshots, strict=True):
                self._snapshots[requested_symbol] = snapshot.model_copy(
                    update={"symbol": requested_symbol}
                )
            for consumer in self._consumers:
                task = asyncio.create_task(consumer.get())
                self._receive_tasks[task] = consumer
        except Exception:
            await self.close()
            raise
        return [self._next_browser_snapshot(self._snapshots[symbol]) for symbol in self._symbols]

    async def next_snapshot(self) -> BrowserSnapshot:
        if not self._started:
            raise RuntimeError("Snapshot session has not been started")
        while True:
            event = await self._next_event()
            symbol = self._upstream_to_dashboard.get(event.symbol)
            if symbol is None:
                continue
            current = self._snapshots.get(symbol)
            if current is None:
                continue
            updated = update_snapshot_from_event(current, event)
            if updated is None:
                continue
            self._snapshots[symbol] = updated
            return self._next_browser_snapshot(updated)

    async def close(self) -> None:
        tasks = list(self._receive_tasks)
        self._receive_tasks.clear()
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
        consumers = self._consumers
        self._consumers = []
        for consumer in consumers:
            await consumer.close()

    async def _next_event(self) -> MarketEvent:
        if self._ready_events:
            return self._ready_events.pop(0)
        if not self._receive_tasks:
            raise StreamError("Snapshot session has no active stream consumers")
        done, _ = await asyncio.wait(
            self._receive_tasks, return_when=asyncio.FIRST_COMPLETED
        )
        for task in done:
            consumer = self._receive_tasks.pop(task)
            event = task.result()
            self._ready_events.append(event)
            replacement = asyncio.create_task(consumer.get())
            self._receive_tasks[replacement] = consumer
        return self._ready_events.pop(0)

    def _next_browser_snapshot(self, snapshot: MarketSnapshot) -> BrowserSnapshot:
        self._sequence += 1
        return BrowserSnapshot(sequence=self._sequence, snapshot=snapshot)


def update_snapshot_from_event(
    snapshot: MarketSnapshot, event: MarketEvent
) -> MarketSnapshot | None:
    """Apply one normalized event without losing REST-derived daily context."""
    price: Decimal | None
    if event.kind == "quote":
        bid = _optional_decimal(event.payload.get("bid"))
        ask = _optional_decimal(event.payload.get("ask"))
        price = (bid + ask) / 2 if bid is not None and ask is not None else None
    elif event.kind == "trade":
        price = _optional_decimal(event.payload.get("price"))
    else:
        price = _optional_decimal(event.payload.get("close"))
    if price is None or price <= 0:
        return None

    event_high = _optional_decimal(event.payload.get("high"))
    event_low = _optional_decimal(event.payload.get("low"))
    day_high = max(snapshot.day_high, event_high or price, price)
    positive_lows = [
        value
        for value in (snapshot.day_low, event_low, price)
        if value is not None and value > 0
    ]
    day_low = min(positive_lows) if positive_lows else price
    change = price - snapshot.prev_close
    change_pct = (
        change / snapshot.prev_close * Decimal("100")
        if snapshot.prev_close > 0
        else Decimal("0")
    )
    return snapshot.model_copy(
        update={
            "last_price": price,
            "change": change,
            "change_pct": change_pct,
            "day_high": day_high,
            "day_low": day_low,
            "timestamp": event.timestamp,
        }
    )


def _optional_decimal(value: Any) -> Decimal | None:
    if value is None:
        return None
    try:
        return Decimal(str(value))
    except (InvalidOperation, ValueError):
        return None


def _parse_timestamp(value: str) -> datetime:
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError as exc:
        raise StreamProtocolError(f"Invalid upstream timestamp: {value!r}") from exc
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=UTC)
    return parsed.astimezone(UTC)


def _event_payload(kind: str, message: dict[str, Any]) -> dict[str, Any]:
    if kind == "quote":
        return {
            "bid": message.get("bp"),
            "ask": message.get("ap"),
            "bid_size": message.get("bs", 0),
            "ask_size": message.get("as", 0),
            "bid_exchange": message.get("bx", ""),
            "ask_exchange": message.get("ax", ""),
        }
    if kind == "trade":
        return {
            "price": message.get("p"),
            "size": message.get("s", 0),
            "exchange": message.get("x", ""),
            "trade_id": message.get("i"),
        }
    return {
        "open": message.get("o"),
        "high": message.get("h"),
        "low": message.get("l"),
        "close": message.get("c"),
        "volume": message.get("v", 0),
        "trade_count": message.get("n"),
        "vwap": message.get("vw"),
    }
