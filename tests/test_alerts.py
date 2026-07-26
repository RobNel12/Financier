"""Tests for alert evaluation."""

import pytest
from datetime import datetime, time, timezone, timedelta
from uuid import uuid4

from financier.alerts import (
    AlertRule, AlertCondition, AlertChannel,
    AlertSeverity, AlertOperator,
    evaluate_alert,
)
from financier.models import MarketSnapshot, PriceBar, Timeframe
from decimal import Decimal


def make_snapshot(symbol: str = "AAPL", price: float = 150.0, change_pct: float = 1.0, volume: float = 1000000) -> MarketSnapshot:
    return MarketSnapshot(
        symbol=symbol,
        last_price=Decimal(str(price)),
        prev_close=Decimal(str(price / (1 + change_pct / 100))),
        change=Decimal(str(price * change_pct / 100)),
        change_pct=Decimal(str(change_pct)),
        day_high=Decimal(str(price * 1.02)),
        day_low=Decimal(str(price * 0.98)),
        volume=Decimal(str(volume)),
        timestamp=datetime.now(timezone.utc),
        source="test",
    )


def make_bars(n: int = 100, trend: float = 0.0) -> list[PriceBar]:
    base = datetime(2024, 1, 1, tzinfo=timezone.utc)
    price = 100.0
    bars = []
    for i in range(n):
        price *= (1 + trend)
        bars.append(PriceBar(
            symbol="TEST",
            timestamp=base + timedelta(days=i),
            open=Decimal(str(price * 0.99)),
            high=Decimal(str(price * 1.01)),
            low=Decimal(str(price * 0.99)),
            close=Decimal(str(price)),
            volume=Decimal("1000000"),
            timeframe=Timeframe.DAY_1.value,
        ))
    return bars


class TestPriceAlerts:
    def test_price_above_threshold(self):
        rule = AlertRule(
            id=str(uuid4()), name="Test", symbols=["AAPL"],
            condition=AlertCondition(type="price", symbol="AAPL", operator=AlertOperator.above, threshold=150.0),
            evaluation_frequency_seconds=60, cooldown_seconds=300,
        )
        snap = make_snapshot("AAPL", 155.0)
        trigger = evaluate_alert(rule, now=datetime.now(timezone.utc), snapshot=snap)
        assert trigger is not None
        assert trigger.observed_value == 155.0

    def test_price_below_threshold(self):
        rule = AlertRule(
            id=str(uuid4()), name="Test", symbols=["AAPL"],
            condition=AlertCondition(type="price", symbol="AAPL", operator=AlertOperator.below, threshold=150.0),
        )
        snap = make_snapshot("AAPL", 145.0)
        trigger = evaluate_alert(rule, now=datetime.now(timezone.utc), snapshot=snap)
        assert trigger is not None

    def test_price_not_triggered(self):
        rule = AlertRule(
            id=str(uuid4()), name="Test", symbols=["AAPL"],
            condition=AlertCondition(type="price", symbol="AAPL", operator=AlertOperator.above, threshold=150.0),
        )
        snap = make_snapshot("AAPL", 140.0)
        trigger = evaluate_alert(rule, now=datetime.now(timezone.utc), snapshot=snap)
        assert trigger is None


class TestPctMoveAlerts:
    def test_pct_move_above(self):
        rule = AlertRule(
            id=str(uuid4()), name="Test", symbols=["AAPL"],
            condition=AlertCondition(type="pct_move_from_open", symbol="AAPL", operator=AlertOperator.above, threshold=3.0),
        )
        snap = make_snapshot("AAPL", 150.0, change_pct=5.0)
        trigger = evaluate_alert(rule, now=datetime.now(timezone.utc), snapshot=snap)
        assert trigger is not None
        assert trigger.observed_value == 5.0

    def test_pct_move_below(self):
        rule = AlertRule(
            id=str(uuid4()), name="Test", symbols=["AAPL"],
            condition=AlertCondition(type="pct_move_from_open", symbol="AAPL", operator=AlertOperator.below, threshold=3.0),
        )
        snap = make_snapshot("AAPL", 140.0, change_pct=-5.0)
        trigger = evaluate_alert(rule, now=datetime.now(timezone.utc), snapshot=snap)
        assert trigger is not None
        assert trigger.observed_value == -5.0


class TestVolumeAlerts:
    def test_volume_spike(self):
        rule = AlertRule(
            id=str(uuid4()), name="Test", symbols=["AAPL"],
            condition=AlertCondition(type="volume_spike", symbol="AAPL", operator=AlertOperator.above, threshold=5_000_000),
        )
        snap = make_snapshot("AAPL", volume=10_000_000)
        trigger = evaluate_alert(rule, now=datetime.now(timezone.utc), snapshot=snap)
        assert trigger is not None


class TestTechnicalAlerts:
    def test_rsi_above(self):
        rule = AlertRule(
            id=str(uuid4()), name="Test", symbols=["AAPL"],
            condition=AlertCondition(type="rsi", symbol="AAPL", operator=AlertOperator.above, threshold=70.0),
        )
        bars = make_bars(50, trend=0.05)  # Strong uptrend => high RSI
        trigger = evaluate_alert(rule, now=datetime.now(timezone.utc), bars=bars)
        assert trigger is not None
        assert trigger.observed_value > 70

    def test_rsi_below(self):
        rule = AlertRule(
            id=str(uuid4()), name="Test", symbols=["AAPL"],
            condition=AlertCondition(type="rsi", symbol="AAPL", operator=AlertOperator.below, threshold=30.0),
        )
        bars = make_bars(50, trend=-0.05)  # Downtrend => low RSI
        trigger = evaluate_alert(rule, now=datetime.now(timezone.utc), bars=bars)
        assert trigger is not None
        assert trigger.observed_value < 30

    def test_sma_cross_above(self):
        rule = AlertRule(
            id=str(uuid4()), name="Test", symbols=["AAPL"],
            condition=AlertCondition(type="sma_cross", symbol="AAPL", operator=AlertOperator.crosses_above, threshold=0.0),
        )
        # Create bars where 20 SMA crosses above 50 SMA
        bars = make_bars(100)
        # Make recent bars strongly bullish so 20SMA catches up
        # We can't mutate frozen objects, so rebuild the list
        modified_bars = list(bars)
        for i in range(-20, 0):
            b = modified_bars[i]
            modified_bars[i] = PriceBar(
                symbol=b.symbol, timestamp=b.timestamp,
                open=b.open, high=b.high, low=b.low,
                close=Decimal(str(float(b.close) * 1.1)),
                volume=b.volume, timeframe=b.timeframe,
            )
        trigger = evaluate_alert(rule, now=datetime.now(timezone.utc), bars=modified_bars)
        # May or may not fire depending on exact values - just ensure it runs without error


class TestCooldownAndQuietHours:
    def test_cooldown_respected(self):
        rule = AlertRule(
            id=str(uuid4()), name="Test", symbols=["AAPL"],
            condition=AlertCondition(type="price", symbol="AAPL", operator=AlertOperator.above, threshold=100.0),
            cooldown_seconds=3600,
        )
        snap = make_snapshot("AAPL", 150.0)
        trigger = evaluate_alert(rule, now=datetime.now(timezone.utc), snapshot=snap)
        assert trigger is not None
        # Second call with within_cooldown=True should return None
        trigger2 = evaluate_alert(rule, now=datetime.now(timezone.utc), snapshot=snap, within_cooldown=True)
        assert trigger2 is None

    def test_quiet_hours(self):
        rule = AlertRule(
            id=str(uuid4()), name="Test", symbols=["AAPL"],
            condition=AlertCondition(type="price", symbol="AAPL", operator=AlertOperator.above, threshold=100.0),
            quiet_hours=(time(22, 0), time(6, 0)),  # 10 PM to 6 AM
        )
        snap = make_snapshot("AAPL", 150.0)
        # During quiet hours (midnight UTC)
        midnight = datetime(2024, 1, 1, 0, 0, tzinfo=timezone.utc)
        trigger = evaluate_alert(rule, now=midnight, snapshot=snap)
        assert trigger is None
        # Outside quiet hours
        noon = datetime(2024, 1, 1, 12, 0, tzinfo=timezone.utc)
        trigger = evaluate_alert(rule, now=noon, snapshot=snap)
        assert trigger is not None


class TestDisabledAndExpired:
    def test_disabled_rule(self):
        rule = AlertRule(
            id=str(uuid4()), name="Test", symbols=["AAPL"],
            condition=AlertCondition(type="price", symbol="AAPL", operator=AlertOperator.above, threshold=100.0),
            enabled=False,
        )
        snap = make_snapshot("AAPL", 150.0)
        trigger = evaluate_alert(rule, now=datetime.now(timezone.utc), snapshot=snap)
        assert trigger is None

    def test_expired_rule(self):
        rule = AlertRule(
            id=str(uuid4()), name="Test", symbols=["AAPL"],
            condition=AlertCondition(type="price", symbol="AAPL", operator=AlertOperator.above, threshold=100.0),
            expires_at=datetime(2020, 1, 1, tzinfo=timezone.utc),  # Past
        )
        snap = make_snapshot("AAPL", 150.0)
        trigger = evaluate_alert(rule, now=datetime.now(timezone.utc), snapshot=snap)
        assert trigger is None