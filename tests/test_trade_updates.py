"""Deterministic paper broker stream and reconciliation tests."""

from __future__ import annotations

import asyncio
import json
from collections import deque
from collections.abc import Callable
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest

from financier.audit import AuditStore
from financier.models import (
    Order,
    OrderSide,
    OrderStatus,
    OrderType,
    Position,
    TimeInForce,
    TradingAccount,
    ValidatedOrder,
)
from financier.trade_updates import (
    AlpacaTradeUpdateConnector,
    BrokerReconciliationService,
    TradeUpdateStreamManager,
    normalize_trade_update,
)


class FakeWebSocket:
    def __init__(self, messages: list[bytes]) -> None:
        self.messages = deque(messages)
        self.sent: list[str] = []
        self.closed = False

    async def recv(self) -> bytes:
        return self.messages.popleft()

    async def send(self, message: str) -> None:
        self.sent.append(message)

    async def ping(self) -> asyncio.Future[None]:
        future = asyncio.get_running_loop().create_future()
        future.set_result(None)
        return future

    async def close(self) -> None:
        self.closed = True


class FakeConnection:
    def __init__(self, frames: list[list[dict[str, Any]] | BaseException]) -> None:
        self.frames: asyncio.Queue[list[dict[str, Any]] | BaseException] = asyncio.Queue()
        for frame in frames:
            self.frames.put_nowait(frame)
        self.close_count = 0

    async def send_json(self, _message: dict[str, Any]) -> None:
        return None

    async def receive_json(self) -> list[dict[str, Any]]:
        frame = await self.frames.get()
        if isinstance(frame, BaseException):
            raise frame
        return frame

    async def ping(self) -> None:
        return None

    async def close(self) -> None:
        self.close_count += 1
        if self.frames.empty():
            self.frames.put_nowait(ConnectionError("connection closed"))


class FakeConnector:
    def __init__(self, *connections: FakeConnection) -> None:
        self.connections = deque(connections)
        self.calls = 0

    async def __call__(self) -> FakeConnection:
        self.calls += 1
        if not self.connections:
            await asyncio.Event().wait()
        return self.connections.popleft()


class FakeTradingProvider:
    environment = "paper"

    def __init__(self, order: Order) -> None:
        self.account = TradingAccount(
            id="paper-account",
            equity=Decimal("100000"),
            cash=Decimal("100000"),
            buying_power=Decimal("200000"),
            market_value=Decimal("0"),
            environment="paper",
        )
        self.positions: list[Position] = []
        self.orders = {order.id: order}
        self.reconcile_reads = 0

    async def get_account(self) -> TradingAccount:
        self.reconcile_reads += 1
        return self.account.model_copy(deep=True)

    async def get_positions(self) -> list[Position]:
        return [position.model_copy(deep=True) for position in self.positions]

    async def get_orders(self) -> list[Order]:
        return [order.model_copy(deep=True) for order in self.orders.values()]

    async def submit_order(self, _order: ValidatedOrder) -> Order:
        raise NotImplementedError

    async def cancel_order(self, _order_id: str) -> None:
        raise NotImplementedError

    async def close_position(self, _symbol: str) -> Order:
        raise NotImplementedError


async def eventually(predicate: Callable[[], bool], timeout: float = 1.0) -> None:
    async with asyncio.timeout(timeout):
        while not predicate():
            await asyncio.sleep(0)


def domain_order(
    status: OrderStatus = OrderStatus.pending,
    *,
    filled_qty: Decimal = Decimal("0"),
    updated_at: str = "2026-07-22T18:00:00+00:00",
) -> Order:
    created = datetime(2026, 7, 22, 18, tzinfo=UTC)
    return Order(
        id="order-1",
        client_order_id="client-1",
        symbol="AAPL",
        side=OrderSide.buy,
        order_type=OrderType.market,
        qty=Decimal("10"),
        time_in_force=TimeInForce.day,
        status=status,
        filled_qty=filled_qty,
        filled_avg_price=Decimal("190") if filled_qty else None,
        created_at=created,
        updated_at=datetime.fromisoformat(updated_at),
        environment="paper",
    )


def fill_message() -> dict[str, Any]:
    return {
        "stream": "trade_updates",
        "data": {
            "event": "fill",
            "event_id": "event-1",
            "execution_id": "execution-1",
            "timestamp": "2026-07-22T18:01:00Z",
            "price": "190",
            "qty": "10",
            "position_qty": "10",
            "order": {
                "id": "order-1",
                "client_order_id": "client-1",
                "symbol": "AAPL",
                "side": "buy",
                "type": "market",
                "qty": "10",
                "notional": None,
                "limit_price": None,
                "stop_price": None,
                "time_in_force": "day",
                "status": "filled",
                "filled_qty": "10",
                "filled_avg_price": "190",
                "created_at": "2026-07-22T18:00:00Z",
                "updated_at": "2026-07-22T18:01:00Z",
            },
        },
    }


@pytest.mark.asyncio
async def test_trade_connector_authenticates_and_listens_over_binary_json(monkeypatch):
    websocket = FakeWebSocket(
        [
            b'{"stream":"authorization","data":{"status":"authorized"}}',
            b'{"stream":"listening","data":{"streams":["trade_updates"]}}',
        ]
    )

    async def fake_connect(*_args: object, **_kwargs: object) -> FakeWebSocket:
        return websocket

    monkeypatch.setattr("financier.trade_updates.connect", fake_connect)
    connector = AlpacaTradeUpdateConnector(
        api_key="paper-key",
        api_secret="paper-secret",
        trading_host="https://paper-api.alpaca.markets",
    )

    connection = await connector()

    assert [json.loads(message) for message in websocket.sent] == [
        {"action": "auth", "key": "paper-key", "secret": "paper-secret"},
        {"action": "listen", "data": {"streams": ["trade_updates"]}},
    ]
    assert "paper-key" not in repr(connector)
    assert "paper-secret" not in repr(connector)
    await connection.close()


def test_trade_connector_rejects_live_host():
    with pytest.raises(ValueError, match="paper host"):
        AlpacaTradeUpdateConnector(
            api_key="live-key",
            api_secret="live-secret",
            trading_host="https://api.alpaca.markets",
        )


@pytest.mark.asyncio
async def test_reconciliation_is_idempotent_across_replay_and_restart(tmp_path: Path):
    provider = FakeTradingProvider(domain_order())
    audit_path = tmp_path / "audit.jsonl"
    audit = AuditStore(path=audit_path)
    position_updates: list[tuple[str, ...]] = []

    async def capture_positions(symbols: tuple[str, ...]) -> None:
        position_updates.append(symbols)

    service = BrokerReconciliationService(
        provider, audit, position_symbols_changed=capture_positions
    )
    await service.reconcile(reason="startup")

    provider.account.cash = Decimal("98100")
    provider.account.market_value = Decimal("1900")
    provider.positions = [
        Position(
            symbol="AAPL",
            qty=Decimal("10"),
            avg_entry_price=Decimal("190"),
            market_value=Decimal("1900"),
            cost_basis=Decimal("1900"),
            unrealized_pl=Decimal("0"),
            unrealized_pl_pct=Decimal("0"),
            current_price=Decimal("190"),
        )
    ]
    provider.orders["order-1"] = domain_order(
        OrderStatus.filled,
        filled_qty=Decimal("10"),
        updated_at="2026-07-22T18:01:00+00:00",
    )
    update = normalize_trade_update(fill_message(), environment="paper")

    assert await service.apply_trade_update(update) is True
    assert await service.apply_trade_update(update) is False
    assert len(await service.get_orders()) == 1
    assert (await service.get_orders())[0].status == OrderStatus.filled
    assert (await service.get_positions())[0].qty == Decimal("10")
    assert position_updates == [(), ("AAPL",)]

    restarted_audit = AuditStore(path=audit_path)
    restarted = BrokerReconciliationService(provider, restarted_audit)
    await restarted.reconcile(reason="application_restart")
    assert await restarted.apply_trade_update(update) is False
    assert len(await restarted.get_orders()) == 1
    assert len(
        [
            event
            for event in restarted_audit.query(category="order")
            if event.action == "filled"
        ]
    ) == 1


@pytest.mark.asyncio
async def test_disconnect_reconnect_reconciles_and_suppresses_replayed_fill():
    filled = domain_order(
        OrderStatus.filled,
        filled_qty=Decimal("10"),
        updated_at="2026-07-22T18:01:00+00:00",
    )
    provider = FakeTradingProvider(filled)
    audit = AuditStore()
    service = BrokerReconciliationService(provider, audit)
    connector = FakeConnector(
        FakeConnection([[fill_message()], ConnectionError("disconnect")]),
        FakeConnection([[fill_message()]]),
    )
    manager = TradeUpdateStreamManager(
        connector,  # type: ignore[arg-type]
        service,
        reconnect_initial_seconds=0.001,
        reconnect_max_seconds=0.001,
    )

    await manager.start()
    await eventually(lambda: connector.calls >= 2)
    await eventually(lambda: service.health.version >= 3)
    await manager.close()

    fills = [event for event in audit.query(category="order") if event.action == "filled"]
    assert len(fills) == 1
    assert len(await service.get_orders()) == 1
    assert manager.health.reconnect_count == 1


@pytest.mark.asyncio
async def test_diagnostic_reconnect_uses_normal_reconciliation_path():
    provider = FakeTradingProvider(domain_order())
    service = BrokerReconciliationService(provider, AuditStore())
    first = FakeConnection([])
    second = FakeConnection([])
    connector = FakeConnector(first, second)
    manager = TradeUpdateStreamManager(
        connector,  # type: ignore[arg-type]
        service,
        reconnect_initial_seconds=0.001,
        reconnect_max_seconds=0.001,
    )

    await manager.start()
    await eventually(lambda: manager.health.status == "connected")
    initial_version = service.health.version

    await manager.request_reconnect(reason="paper_smoke_drill")
    await eventually(lambda: connector.calls >= 2)
    await eventually(lambda: manager.health.status == "connected")
    await manager.close()

    assert first.close_count >= 1
    assert manager.health.reconnect_count == 1
    assert service.health.version > initial_version
