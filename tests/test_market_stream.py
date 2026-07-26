"""Deterministic tests for the shared Alpaca stream manager."""

from __future__ import annotations

import asyncio
import json
from collections import deque
from collections.abc import Callable
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

import pytest

from financier.market.stream import (
    AlpacaStreamConnector,
    MarketStreamManager,
    StreamAuthenticationError,
    SubscriptionPriority,
    UpstreamSnapshotSession,
)
from financier.models import MarketSnapshot


class FakeConnection:
    def __init__(self, frames: list[list[dict[str, Any]] | BaseException] | None = None) -> None:
        self.sent: list[dict[str, Any]] = []
        self.frames: asyncio.Queue[list[dict[str, Any]] | BaseException] = asyncio.Queue()
        for frame in frames or []:
            self.frames.put_nowait(frame)
        self.ping_count = 0
        self.close_count = 0

    async def send_json(self, message: dict[str, Any]) -> None:
        self.sent.append(message)

    async def receive_json(self) -> list[dict[str, Any]]:
        frame = await self.frames.get()
        if isinstance(frame, BaseException):
            raise frame
        return frame

    async def ping(self) -> None:
        self.ping_count += 1

    async def close(self) -> None:
        self.close_count += 1


class FakeConnector:
    def __init__(self, *connections: FakeConnection) -> None:
        self.connections = deque(connections)
        self.calls = 0

    async def __call__(self) -> FakeConnection:
        self.calls += 1
        if not self.connections:
            await asyncio.Event().wait()
        return self.connections.popleft()


class FakeWebSocket:
    def __init__(self, messages: list[str]) -> None:
        self.messages = deque(messages)
        self.sent: list[str] = []
        self.closed = False

    async def recv(self) -> str:
        return self.messages.popleft()

    async def send(self, message: str) -> None:
        self.sent.append(message)

    async def ping(self) -> asyncio.Future[None]:
        future = asyncio.get_running_loop().create_future()
        future.set_result(None)
        return future

    async def close(self) -> None:
        self.closed = True


class FakeSnapshotProvider:
    def __init__(self) -> None:
        self.calls: list[str] = []

    async def get_snapshot(self, symbol: str) -> MarketSnapshot:
        self.calls.append(symbol)
        price = Decimal("64000") if symbol == "BTC" else Decimal("190")
        return MarketSnapshot(
            symbol=symbol,
            last_price=price,
            prev_close=price - Decimal("1"),
            change=Decimal("1"),
            change_pct=Decimal("1") / (price - Decimal("1")) * Decimal("100"),
            day_high=price + Decimal("2"),
            day_low=price - Decimal("2"),
            volume=Decimal("1000000"),
            timestamp=datetime(2026, 7, 22, 18, tzinfo=UTC),
            source="alpaca_iex",
        )


async def eventually(predicate: Callable[[], bool], timeout: float = 1.0) -> None:
    async with asyncio.timeout(timeout):
        while not predicate():
            await asyncio.sleep(0)


def quote(timestamp: str, price: float) -> list[dict[str, Any]]:
    return [
        {
            "T": "q",
            "S": "AAPL",
            "bp": price - 0.01,
            "ap": price + 0.01,
            "bs": 2,
            "as": 3,
            "t": timestamp,
        }
    ]


@pytest.mark.asyncio
async def test_alpaca_connector_authenticates_once_and_hides_credentials(monkeypatch):
    websocket = FakeWebSocket(
        [
            '[{"T":"success","msg":"connected"}]',
            '[{"T":"success","msg":"authenticated"}]',
        ]
    )

    async def fake_connect(*_args: object, **_kwargs: object) -> FakeWebSocket:
        return websocket

    monkeypatch.setattr("financier.market.stream.connect", fake_connect)
    connector = AlpacaStreamConnector(
        api_key="paper-key",
        api_secret="paper-secret",
        stream_host="wss://stream.example",
        endpoint="v2/iex",
    )

    connection = await connector()

    assert json.loads(websocket.sent[0]) == {
        "action": "auth",
        "key": "paper-key",
        "secret": "paper-secret",
    }
    assert "paper-key" not in repr(connector)
    assert "paper-secret" not in repr(connector)
    await connection.close()


@pytest.mark.asyncio
async def test_alpaca_connector_fails_closed_on_authentication_error(monkeypatch):
    websocket = FakeWebSocket(
        [
            '[{"T":"success","msg":"connected"}]',
            '[{"T":"error","code":402,"msg":"auth failed"}]',
        ]
    )

    async def fake_connect(*_args: object, **_kwargs: object) -> FakeWebSocket:
        return websocket

    monkeypatch.setattr("financier.market.stream.connect", fake_connect)
    connector = AlpacaStreamConnector(
        api_key="bad-key",
        api_secret="bad-secret",
        stream_host="wss://stream.example",
        endpoint="v2/iex",
    )

    with pytest.raises(StreamAuthenticationError, match="auth failed"):
        await connector()

    assert websocket.closed is True


@pytest.mark.asyncio
async def test_symbol_limit_prefers_positions_alerts_and_viewed_symbols():
    connector = FakeConnector(FakeConnection())
    manager = MarketStreamManager(connector, symbol_limit=3)

    watchlist = await manager.subscribe(
        ["DIA", "GLD", "QQQ"], priority=SubscriptionPriority.WATCHLIST
    )
    viewed = await manager.subscribe(["MSFT"], priority=SubscriptionPriority.VIEWED)
    alert = await manager.subscribe(["TSLA"], priority=SubscriptionPriority.ALERT)
    position = await manager.subscribe(["AAPL"], priority=SubscriptionPriority.POSITION)

    assert manager.active_symbols == ("AAPL", "TSLA", "MSFT")

    await position.close()
    assert manager.active_symbols == ("TSLA", "MSFT", "DIA")
    await alert.close()
    await viewed.close()
    await watchlist.close()


@pytest.mark.asyncio
async def test_subscription_changes_share_one_connection_and_send_deltas():
    connection = FakeConnection()
    connector = FakeConnector(connection)
    manager = MarketStreamManager(connector, symbol_limit=1)
    viewed = await manager.subscribe(["AAPL"], priority=SubscriptionPriority.VIEWED)
    await manager.start()
    await eventually(lambda: len(connection.sent) == 1)

    position = await manager.subscribe(["MSFT"], priority=SubscriptionPriority.POSITION)
    await eventually(lambda: len(connection.sent) == 3)

    assert connector.calls == 1
    assert connection.sent == [
        {
            "action": "subscribe",
            "quotes": ["AAPL"],
            "trades": ["AAPL"],
            "bars": ["AAPL"],
        },
        {
            "action": "unsubscribe",
            "quotes": ["AAPL"],
            "trades": ["AAPL"],
            "bars": ["AAPL"],
        },
        {
            "action": "subscribe",
            "quotes": ["MSFT"],
            "trades": ["MSFT"],
            "bars": ["MSFT"],
        },
    ]

    await position.close()
    await viewed.close()
    await manager.close()


@pytest.mark.asyncio
async def test_reconnect_resubscribes_and_drops_replayed_or_out_of_order_frames():
    first_frame = quote("2026-07-22T18:00:00Z", 190.0)
    older_frame = quote("2026-07-22T17:59:59Z", 189.0)
    second_frame = quote("2026-07-22T18:00:01Z", 191.0)
    first = FakeConnection([first_frame, ConnectionError("socket lost")])
    second = FakeConnection([first_frame, older_frame, second_frame])
    connector = FakeConnector(first, second)
    manager = MarketStreamManager(
        connector,
        reconnect_initial_seconds=0.001,
        reconnect_max_seconds=0.001,
    )
    consumer = await manager.subscribe(["AAPL"])
    await manager.start()

    first_event = await asyncio.wait_for(consumer.get(), timeout=1)
    second_event = await asyncio.wait_for(consumer.get(), timeout=1)

    assert first_event.sequence == 1
    assert first_event.payload["bid"] == 189.99
    assert second_event.sequence == 2
    assert second_event.payload["bid"] == 190.99
    await eventually(lambda: manager.health.dropped_events == 2)
    assert connector.calls == 2
    assert manager.health.reconnect_count == 1
    assert first.sent[0]["action"] == "subscribe"
    assert second.sent[0]["action"] == "subscribe"

    await consumer.close()
    await manager.close()


@pytest.mark.asyncio
async def test_idle_stream_uses_heartbeat_without_opening_another_connection():
    connection = FakeConnection()
    connector = FakeConnector(connection)
    manager = MarketStreamManager(
        connector,
        heartbeat_interval_seconds=0.001,
        heartbeat_timeout_seconds=0.1,
    )
    consumer = await manager.subscribe(["AAPL"])
    await manager.start()

    await eventually(lambda: connection.ping_count >= 1)

    assert connector.calls == 1
    assert manager.health.status == "connected"
    assert manager.health.last_heartbeat_at is not None
    await consumer.close()
    await manager.close()


@pytest.mark.asyncio
async def test_slow_consumer_drops_oldest_event_without_blocking_upstream():
    connection = FakeConnection(
        [
            quote("2026-07-22T18:00:00Z", 190.0),
            quote("2026-07-22T18:00:01Z", 191.0),
        ]
    )
    manager = MarketStreamManager(FakeConnector(connection), consumer_queue_size=1)
    consumer = await manager.subscribe(["AAPL"])
    await manager.start()

    await eventually(lambda: manager.health.dropped_events == 1)
    latest = await asyncio.wait_for(consumer.get(), timeout=1)

    assert latest.sequence == 2
    assert latest.payload["bid"] == 190.99
    await consumer.close()
    await manager.close()


@pytest.mark.asyncio
async def test_snapshot_session_routes_stock_and_crypto_without_rest_polling():
    stock_connection = FakeConnection()
    crypto_connection = FakeConnection()
    stock_manager = MarketStreamManager(FakeConnector(stock_connection))
    crypto_manager = MarketStreamManager(FakeConnector(crypto_connection))
    await stock_manager.start()
    await crypto_manager.start()
    provider = FakeSnapshotProvider()
    session = UpstreamSnapshotSession(
        provider=provider,
        managers={"stock": stock_manager, "crypto": crypto_manager},
        symbols=["AAPL", "BTC"],
    )

    initial = await session.start()
    await eventually(lambda: bool(stock_connection.sent and crypto_connection.sent))

    assert [item.snapshot.symbol for item in initial] == ["AAPL", "BTC"]
    assert [item.sequence for item in initial] == [1, 2]
    assert provider.calls == ["AAPL", "BTC"]
    assert stock_connection.sent[0]["quotes"] == ["AAPL"]
    assert crypto_connection.sent[0]["quotes"] == ["BTC/USD"]

    stock_connection.frames.put_nowait(quote("2026-07-22T18:00:01Z", 191.0))
    stock_update = await asyncio.wait_for(session.next_snapshot(), timeout=1)
    assert stock_update.sequence == 3
    assert stock_update.snapshot.symbol == "AAPL"
    assert stock_update.snapshot.last_price == Decimal("191.0")
    assert stock_update.snapshot.volume == Decimal("1000000")

    crypto_connection.frames.put_nowait(
        [
            {
                "T": "t",
                "S": "BTC/USD",
                "p": 64005,
                "s": 0.1,
                "t": "2026-07-22T18:00:02Z",
            }
        ]
    )
    crypto_update = await asyncio.wait_for(session.next_snapshot(), timeout=1)
    assert crypto_update.sequence == 4
    assert crypto_update.snapshot.symbol == "BTC"
    assert crypto_update.snapshot.last_price == Decimal("64005")
    assert provider.calls == ["AAPL", "BTC"]

    await session.close()
    await stock_manager.close()
    await crypto_manager.close()
