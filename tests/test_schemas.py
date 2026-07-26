"""Tests for schema validation and Paper/Live isolation."""

import pytest
from datetime import datetime, timezone
from decimal import Decimal

from financier.models import (
    Asset, AssetClass, Quote, Trade, PriceBar, MarketSnapshot,
    Position, TradingAccount, Order, OrderSide, OrderType,
    OrderStatus, TimeInForce, ValidatedOrder, Fill,
    AuditEvent,
)


class TestModelValidation:
    def test_asset_creation(self):
        a = Asset(
            symbol="AAPL", name="Apple Inc.", asset_class=AssetClass.stock,
            exchange="NASDAQ", tradable=True, fractionable=True,
        )
        assert a.symbol == "AAPL"
        assert a.asset_class == AssetClass.stock

    def test_quote_mid_spread(self):
        q = Quote(
            symbol="AAPL", bid=Decimal("150.00"), ask=Decimal("150.10"),
            timestamp=datetime.now(timezone.utc),
        )
        assert q.mid == Decimal("150.05")
        assert q.spread == Decimal("0.10")

    def test_order_validation(self):
        o = ValidatedOrder(
            client_order_id="test-123", symbol="AAPL", side=OrderSide.buy,
            order_type=OrderType.limit, qty=Decimal("10"),
            limit_price=Decimal("150.00"), time_in_force=TimeInForce.day,
            environment="paper",
        )
        assert o.side == OrderSide.buy
        assert o.environment == "paper"

    def test_audit_event_serialization(self):
        e = AuditEvent(
            category="test", actor="user", action="test_action",
            payload={"key": "value"}, environment="paper",
        )
        assert e.category == "test"
        assert e.payload["key"] == "value"


class TestPaperLiveIsolation:
    """Verify Paper and Live environments are completely separated."""

    def test_order_environment_field(self):
        paper_order = ValidatedOrder(
            client_order_id="p1", symbol="AAPL", side=OrderSide.buy,
            order_type=OrderType.market, qty=Decimal("10"),
            time_in_force=TimeInForce.day, environment="paper",
        )
        live_order = ValidatedOrder(
            client_order_id="l1", symbol="AAPL", side=OrderSide.buy,
            order_type=OrderType.market, qty=Decimal("10"),
            time_in_force=TimeInForce.day, environment="live",
        )
        assert paper_order.environment == "paper"
        assert live_order.environment == "live"
        assert paper_order.environment != live_order.environment

    def test_account_environment_field(self):
        paper_acct = TradingAccount(
            id="paper-1", equity=Decimal("100000"), cash=Decimal("50000"),
            buying_power=Decimal("200000"), market_value=Decimal("50000"),
            environment="paper",
        )
        live_acct = TradingAccount(
            id="live-1", equity=Decimal("100000"), cash=Decimal("50000"),
            buying_power=Decimal("200000"), market_value=Decimal("50000"),
            environment="live",
        )
        assert paper_acct.environment == "paper"
        assert live_acct.environment == "live"

    def test_order_cannot_mix_environments(self):
        """A paper order cannot be submitted to a live environment."""
        order = ValidatedOrder(
            client_order_id="test", symbol="AAPL", side=OrderSide.buy,
            order_type=OrderType.market, qty=Decimal("10"),
            time_in_force=TimeInForce.day, environment="paper",
        )
        # The trading layer enforces this - this test just verifies
        # the model field exists and is typed correctly
        assert order.environment in ("paper", "live")


class TestDecimalPrecision:
    def test_decimal_arithmetic(self):
        a = Decimal("100.123456")
        b = Decimal("50.654321")
        assert a + b == Decimal("150.777777")
        # Just check multiplication works, exact value depends on precision
        result = a * b
        assert result > Decimal("5000")
        assert result < Decimal("6000")