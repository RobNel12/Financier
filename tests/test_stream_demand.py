"""Tests for application-owned prioritized market-stream demand."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from financier.alerts import AlertOperator
from financier.api.alerts import (
    AlertConditionRequest,
    AlertRuleRequest,
    create_alert,
    delete_alert,
)
from financier.audit import AuditStore
from financier.catalog import CatalogStore, NullCatalogRepository
from financier.market.demand import StreamDemandCoordinator
from financier.market.stream import SubscriptionPriority


class FakeConsumer:
    def __init__(self, symbols: list[str]) -> None:
        self.symbols = symbols
        self.closed = False

    async def close(self) -> None:
        self.closed = True


class FakeManager:
    def __init__(self) -> None:
        self.calls: list[tuple[list[str], SubscriptionPriority, FakeConsumer]] = []

    async def subscribe(
        self, symbols: list[str], *, priority: SubscriptionPriority
    ) -> FakeConsumer:
        consumer = FakeConsumer(symbols)
        self.calls.append((symbols, priority, consumer))
        return consumer


class CapturingCoordinator:
    def __init__(self) -> None:
        self.alert_updates: list[list[str]] = []

    async def update_alerts(self, symbols: list[str]) -> None:
        self.alert_updates.append(symbols)


@pytest.mark.asyncio
async def test_demand_sources_use_expected_priorities_and_asset_feeds():
    stock = FakeManager()
    crypto = FakeManager()
    coordinator = StreamDemandCoordinator(  # type: ignore[arg-type]
        {"stock": stock, "crypto": crypto}
    )

    await coordinator.update_watchlist(["SPY", "BTC"])
    await coordinator.update_alerts(["AAPL"])
    await coordinator.update_positions(["MSFT", "ETH/USD"])

    assert [(symbols, priority) for symbols, priority, _ in stock.calls] == [
        (["SPY"], SubscriptionPriority.WATCHLIST),
        (["AAPL"], SubscriptionPriority.ALERT),
        (["MSFT"], SubscriptionPriority.POSITION),
    ]
    assert [(symbols, priority) for symbols, priority, _ in crypto.calls] == [
        (["BTC/USD"], SubscriptionPriority.WATCHLIST),
        (["ETH/USD"], SubscriptionPriority.POSITION),
    ]
    assert coordinator.health.positions == ("MSFT", "ETH")
    assert coordinator.health.alerts == ("AAPL",)
    assert coordinator.health.watchlist == ("SPY", "BTC")


@pytest.mark.asyncio
async def test_replacing_demand_closes_old_consumers_without_duplicate_subscriptions():
    stock = FakeManager()
    crypto = FakeManager()
    coordinator = StreamDemandCoordinator(  # type: ignore[arg-type]
        {"stock": stock, "crypto": crypto}
    )

    await coordinator.update_positions(["AAPL"])
    original = stock.calls[0][2]
    await coordinator.update_positions(["AAPL"])
    assert len(stock.calls) == 1
    assert original.closed is False

    await coordinator.update_positions(["NVDA"])
    assert original.closed is True
    assert stock.calls[-1][0] == ["NVDA"]

    await coordinator.close()
    assert stock.calls[-1][2].closed is True
    assert coordinator.health.positions == ()


def test_demand_requires_both_market_stream_managers():
    with pytest.raises(ValueError, match="stock and crypto"):
        StreamDemandCoordinator({"stock": object()})  # type: ignore[dict-item]


@pytest.mark.asyncio
async def test_alert_create_and_delete_refresh_long_lived_stream_demand():
    coordinator = CapturingCoordinator()
    request = SimpleNamespace(
        app=SimpleNamespace(
            state=SimpleNamespace(
                stream_demand=coordinator,
                catalog_store=CatalogStore(NullCatalogRepository()),
                audit_store=AuditStore(),
            )
        )
    )
    created = await create_alert(
        AlertRuleRequest(
            name="Watch NVDA",
            symbols=["NVDA"],
            condition=AlertConditionRequest(
                type="price",
                symbol="NVDA",
                operator=AlertOperator.above,
                threshold=200,
            ),
        ),
        request,  # type: ignore[arg-type]
    )
    assert "NVDA" in coordinator.alert_updates[-1]

    await delete_alert(created.id, request)  # type: ignore[arg-type]
    assert "NVDA" not in coordinator.alert_updates[-1]

    class FailingCoordinator:
        async def update_alerts(self, _symbols: list[str]) -> None:
            raise ConnectionError("simulated stream outage")

    request.app.state.stream_demand = FailingCoordinator()
    persisted = await create_alert(
        AlertRuleRequest(
            name="Persist despite stream outage",
            symbols=["AAPL"],
            condition=AlertConditionRequest(
                type="price",
                symbol="AAPL",
                operator=AlertOperator.above,
                threshold=200,
            ),
        ),
        request,  # type: ignore[arg-type]
    )
    assert request.app.state.catalog_store.get_alert(persisted.id) is not None
    assert any(
        event.action == "alert_demand_sync_failed"
        for event in request.app.state.audit_store.all()
    )
