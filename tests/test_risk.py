"""Tests for risk engine."""

import pytest
from datetime import datetime, timezone
from decimal import Decimal
from uuid import uuid4

from financier.models import (
    OrderSide, OrderType, TimeInForce, Position,
    Quote, TradingAccount, ValidatedOrder, RiskDecision,
)
from financier.risk import RiskPolicy, evaluate_order


def default_risk_policy() -> RiskPolicy:
    return RiskPolicy()


def make_quote(symbol="AAPL", bid=150.0, ask=150.1) -> Quote:
    return Quote(
        symbol=symbol,
        bid=Decimal(str(bid)),
        ask=Decimal(str(ask)),
        bid_size=Decimal("100"),
        ask_size=Decimal("100"),
        timestamp=datetime.now(timezone.utc),
        source="test",
    )


def make_account(equity=100_000, cash=50_000, buying_power=200_000) -> TradingAccount:
    return TradingAccount(
        id="test",
        equity=Decimal(str(equity)),
        cash=Decimal(str(cash)),
        buying_power=Decimal(str(buying_power)),
        market_value=Decimal(str(equity - cash)),
        environment="paper",
    )


def make_order(
    symbol="AAPL",
    side=OrderSide.buy,
    order_type=OrderType.market,
    qty=None,
    notional=None,
    limit_price=None,
    stop_price=None,
) -> ValidatedOrder:
    if qty is None and notional is None:
        qty = 1
    return ValidatedOrder(
        client_order_id=str(uuid4()),
        symbol=symbol,
        side=side,
        order_type=order_type,
        qty=Decimal(str(qty)) if qty is not None else None,
        notional=Decimal(str(notional)) if notional is not None else None,
        limit_price=Decimal(str(limit_price)) if limit_price is not None else None,
        stop_price=Decimal(str(stop_price)) if stop_price is not None else None,
        time_in_force=TimeInForce.day,
        environment="paper",
    )


class TestRiskPolicy:
    def test_default_policy(self):
        policy = default_risk_policy()
        assert policy.max_order_notional == Decimal("25000")
        assert policy.max_position_percent == Decimal("25")
        assert policy.max_daily_loss == Decimal("5000")
        assert policy.max_portfolio_drawdown_pct == Decimal("20")
        assert policy.max_open_positions == 10
        assert policy.max_trades_per_day == 50
        assert policy.allow_short_selling is False
        assert policy.allow_extended_hours is False
        assert policy.require_stop_loss is False
        assert policy.stale_quote_threshold_seconds == 15


class TestEvaluateOrder:
    def test_allows_valid_buy(self):
        policy = default_risk_policy()
        order = make_order(symbol="AAPL", side=OrderSide.buy, qty=100)
        account = make_account()
        quote = make_quote()
        positions = []

        decision = evaluate_order(
            order, account=account, positions=positions, quote=quote, policy=policy,
            daily_loss=Decimal("0"), today_trades=0, portfolio_peak_to_trough_pct=0.0, session="regular"
        )
        assert decision.allowed is True
        assert decision.reasons == []

    def test_full_quantity_sell_is_not_mistaken_for_a_short_after_price_move(self):
        policy = default_risk_policy()
        order = make_order(symbol="AAPL", side=OrderSide.sell, qty=1)
        account = make_account()
        quote = make_quote(bid=150.0, ask=150.1)
        positions = [
            Position(
                symbol="AAPL",
                qty=Decimal("1"),
                avg_entry_price=Decimal("149"),
                market_value=Decimal("149"),
                cost_basis=Decimal("149"),
                unrealized_pl=Decimal("0"),
                unrealized_pl_pct=Decimal("0"),
                current_price=Decimal("149"),
            )
        ]

        decision = evaluate_order(
            order,
            account=account,
            positions=positions,
            quote=quote,
            policy=policy,
            daily_loss=Decimal("0"),
            today_trades=0,
            portfolio_peak_to_trough_pct=0.0,
            session="regular",
        )

        assert decision.allowed is True

    def test_blocks_when_quote_stale(self):
        policy = default_risk_policy()
        policy.stale_quote_threshold_seconds = 10
        order = make_order()
        account = make_account()
        positions = []
        # Create an old quote
        from datetime import timedelta
        old_ts = datetime.now(timezone.utc) - timedelta(seconds=20)
        quote = Quote(
            symbol="AAPL",
            bid=Decimal("150.00"),
            ask=Decimal("150.10"),
            bid_size=Decimal("100"),
            ask_size=Decimal("100"),
            timestamp=old_ts,
            source="test",
        )

        decision = evaluate_order(
            order, account=account, positions=positions, quote=quote, policy=policy,
            daily_loss=Decimal("0"), today_trades=0, portfolio_peak_to_trough_pct=0.0, session="regular"
        )
        assert decision.allowed is False
        assert any("stale" in r.lower() for r in decision.reasons)

    def test_closed_session_is_reported_before_expected_stale_quote(self):
        policy = default_risk_policy()
        old_quote = make_quote().model_copy(
            update={"timestamp": datetime(2026, 7, 22, 16, tzinfo=timezone.utc)}
        )

        decision = evaluate_order(
            make_order(), account=make_account(), positions=[], quote=old_quote, policy=policy,
            daily_loss=Decimal("0"), today_trades=0,
            portfolio_peak_to_trough_pct=0.0, session="closed",
        )

        assert decision.allowed is False
        assert decision.reasons == [
            "Market is closed; U.S. equity paper orders are restricted to configured market sessions"
        ]

    def test_disabled_extended_hours_is_reported_before_expected_stale_quote(self):
        policy = default_risk_policy()
        old_quote = make_quote().model_copy(
            update={"timestamp": datetime(2026, 7, 22, 16, tzinfo=timezone.utc)}
        )

        decision = evaluate_order(
            make_order(), account=make_account(), positions=[], quote=old_quote, policy=policy,
            daily_loss=Decimal("0"), today_trades=0,
            portfolio_peak_to_trough_pct=0.0, session="post",
        )

        assert decision.allowed is False
        assert decision.reasons == [
            "Extended-hours trading is disabled; regular U.S. equity hours are 9:30 AM-4:00 PM ET"
        ]

    def test_blocks_when_notional_exceeds_limit(self):
        policy = default_risk_policy()
        order = make_order(notional=100_000)  # Exceeds 50k default
        account = make_account()
        quote = make_quote()
        positions = []

        decision = evaluate_order(
            order, account=account, positions=positions, quote=quote, policy=policy,
            daily_loss=Decimal("0"), today_trades=0, portfolio_peak_to_trough_pct=0.0, session="regular"
        )
        assert decision.allowed is False
        assert any("notional" in r.lower() for r in decision.reasons)

    def test_blocks_when_buying_power_insufficient(self):
        policy = default_risk_policy()
        # Use notional within max_order_notional (25k) but exceeds buying power (10k)
        # Need enough cash (50k) but low buying power (10k)
        order = make_order(notional=20_000)
        account = make_account(cash=50_000, buying_power=10_000)  # High cash, low buying power
        quote = make_quote()
        positions = []

        decision = evaluate_order(
            order, account=account, positions=positions, quote=quote, policy=policy,
            daily_loss=Decimal("0"), today_trades=0, portfolio_peak_to_trough_pct=0.0, session="regular"
        )
        assert decision.allowed is False
        assert any("buying power" in r.lower() for r in decision.reasons)

    def test_blocks_when_position_concentration_exceeded(self):
        policy = default_risk_policy()
        # Already have a large position
        positions = [
            Position(
                symbol="AAPL", qty=Decimal("500"), avg_entry_price=Decimal("150"),
                market_value=Decimal("75000"), cost_basis=Decimal("75000"),
                unrealized_pl=Decimal("0"), unrealized_pl_pct=Decimal("0"),
                current_price=Decimal("150"), side="long",
            )
        ]
        order = make_order(symbol="AAPL", side=OrderSide.buy, qty=100)  # Would add 15k
        account = make_account(equity=100_000, cash=50_000)
        quote = make_quote()

        decision = evaluate_order(
            order, account=account, positions=positions, quote=quote, policy=policy,
            daily_loss=Decimal("0"), today_trades=0, portfolio_peak_to_trough_pct=0.0, session="regular"
        )
        # 75k + 15k = 90k > 20% of 100k equity = 20k
        assert decision.allowed is False
        assert any("position" in r.lower() for r in decision.reasons)

    def test_blocks_when_max_positions_reached(self):
        policy = default_risk_policy()
        policy.max_open_positions = 2
        positions = [
            Position(symbol="A", qty=1, avg_entry_price=100, market_value=100, cost_basis=100,
                     unrealized_pl=0, unrealized_pl_pct=0, current_price=100, side="long"),
            Position(symbol="B", qty=1, avg_entry_price=100, market_value=100, cost_basis=100,
                     unrealized_pl=0, unrealized_pl_pct=0, current_price=100, side="long"),
        ]
        order = make_order(symbol="C", side=OrderSide.buy, qty=1)
        account = make_account()
        quote = make_quote("C")

        decision = evaluate_order(
            order, account=account, positions=positions, quote=quote, policy=policy,
            daily_loss=Decimal("0"), today_trades=0, portfolio_peak_to_trough_pct=0.0, session="regular"
        )
        assert decision.allowed is False
        assert any("max open positions" in r.lower() for r in decision.reasons)

    def test_blocks_when_daily_loss_limit_reached(self):
        policy = default_risk_policy()
        policy.max_daily_loss = Decimal("1000")
        order = make_order()
        account = make_account()
        quote = make_quote()
        positions = []

        decision = evaluate_order(
            order, account=account, positions=positions, quote=quote, policy=policy,
            daily_loss=Decimal("-1500"), today_trades=0, portfolio_peak_to_trough_pct=0.0, session="regular"
        )
        assert decision.allowed is False
        assert any("daily loss" in r.lower() for r in decision.reasons)

    def test_blocks_when_portfolio_drawdown_exceeded(self):
        policy = default_risk_policy()
        policy.max_portfolio_drawdown_pct = Decimal("10")
        order = make_order()
        account = make_account()
        quote = make_quote()
        positions = []

        decision = evaluate_order(
            order, account=account, positions=positions, quote=quote, policy=policy,
            daily_loss=Decimal("0"), today_trades=0, portfolio_peak_to_trough_pct=15.0, session="regular"
        )
        assert decision.allowed is False
        assert any("drawdown" in r.lower() for r in decision.reasons)

    def test_blocks_when_symbol_denied(self):
        policy = default_risk_policy()
        policy.denied_symbols = {"MEME", "GME"}
        order = make_order(symbol="MEME")
        account = make_account()
        quote = make_quote("MEME")
        positions = []

        decision = evaluate_order(
            order, account=account, positions=positions, quote=quote, policy=policy,
            daily_loss=Decimal("0"), today_trades=0, portfolio_peak_to_trough_pct=0.0, session="regular"
        )
        assert decision.allowed is False
        assert any("deny" in r.lower() for r in decision.reasons)

    def test_allows_when_symbol_in_allowlist(self):
        policy = default_risk_policy()
        policy.allowed_symbols = {"AAPL", "MSFT", "GOOGL"}
        order = make_order(symbol="AAPL")
        account = make_account()
        quote = make_quote("AAPL")
        positions = []

        decision = evaluate_order(
            order, account=account, positions=positions, quote=quote, policy=policy,
            daily_loss=Decimal("0"), today_trades=0, portfolio_peak_to_trough_pct=0.0, session="regular"
        )
        assert decision.allowed is True

    def test_blocks_when_symbol_not_in_allowlist(self):
        policy = default_risk_policy()
        policy.allowed_symbols = {"AAPL", "MSFT"}
        order = make_order(symbol="TSLA")
        account = make_account()
        quote = make_quote("TSLA")
        positions = []

        decision = evaluate_order(
            order, account=account, positions=positions, quote=quote, policy=policy,
            daily_loss=Decimal("0"), today_trades=0, portfolio_peak_to_trough_pct=0.0, session="regular"
        )
        assert decision.allowed is False
        assert any("allow" in r.lower() for r in decision.reasons)

    def test_fails_closed_when_account_missing(self):
        policy = default_risk_policy()
        order = make_order()
        quote = make_quote()
        positions = []

        decision = evaluate_order(
            order, account=None, positions=positions, quote=quote, policy=policy,
            daily_loss=Decimal("0"), today_trades=0, portfolio_peak_to_trough_pct=0.0, session="regular"
        )
        assert decision.allowed is False
        assert any("account" in r.lower() for r in decision.reasons)

    def test_fails_closed_when_quote_missing(self):
        policy = default_risk_policy()
        order = make_order()
        account = make_account()
        positions = []

        decision = evaluate_order(
            order, account=account, positions=positions, quote=None, policy=policy,
            daily_loss=Decimal("0"), today_trades=0, portfolio_peak_to_trough_pct=0.0, session="regular"
        )
        assert decision.allowed is False
        assert any("quote" in r.lower() for r in decision.reasons)
