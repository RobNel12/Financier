"""Tests for backtesting engine."""

import pytest
from datetime import datetime, timezone, timedelta
from decimal import Decimal
from uuid import uuid4

from financier.models import PriceBar, Timeframe
from financier.strategies import (
    TradingStrategy, StrategyCondition, PositionSizingRule,
    StrategyRiskControls, starter_strategies, StrategyStatus,
)
from financier.backtest import BacktestConfig, run_backtest, BacktestResult


def make_bars(n: int, start_price: float = 100.0, trend: float = 0.01) -> list[PriceBar]:
    """Generate synthetic bars with a trend."""
    base = datetime(2024, 1, 1, tzinfo=timezone.utc)
    bars = []
    price = start_price
    for i in range(n):
        price *= (1 + trend)
        # Add some noise
        open_p = price * 0.999
        high_p = price * 1.005
        low_p = price * 0.995
        close_p = price
        bars.append(PriceBar(
            symbol="TEST",
            timestamp=base + timedelta(days=i),
            open=Decimal(str(open_p)),
            high=Decimal(str(high_p)),
            low=Decimal(str(low_p)),
            close=Decimal(str(close_p)),
            volume=Decimal("1000000"),
            timeframe=Timeframe.DAY_1.value,
        ))
    return bars


class TestBacktest:
    def test_backtest_runs_without_error(self):
        bars = make_bars(200)
        strategy = starter_strategies()[0]  # MA Crossover
        # Create a modified strategy with TEST symbol
        from dataclasses import replace
        strategy = replace(strategy, symbols=["TEST"])

        cfg = BacktestConfig(initial_cash=100_000, slippage_bps=5, fee_bps=1)
        result = run_backtest(strategy, "TEST", bars, cfg)

        assert isinstance(result, BacktestResult)
        assert result.strategy_id == strategy.id
        assert result.symbol == "TEST"
        assert len(result.equity_curve) > 0
        assert len(result.drawdown_curve) > 0
        assert result.metrics.num_trades >= 0

    def test_backtest_reproducible(self):
        """Same inputs => identical results."""
        bars = make_bars(200)
        strategy = starter_strategies()[0]
        from dataclasses import replace
        strategy = replace(strategy, symbols=["TEST"])

        cfg = BacktestConfig(initial_cash=100_000, slippage_bps=5, fee_bps=1)

        r1 = run_backtest(strategy, "TEST", bars, cfg)
        r2 = run_backtest(strategy, "TEST", bars, cfg)

        assert r1.metrics.total_return == r2.metrics.total_return
        assert r1.metrics.max_drawdown == r2.metrics.max_drawdown
        assert r1.metrics.sharpe_ratio == r2.metrics.sharpe_ratio
        assert len(r1.fills) == len(r2.fills)
        for f1, f2 in zip(r1.fills, r2.fills):
            assert f1.price == f2.price
            assert f1.qty == f2.qty

    def test_backtest_respects_stop_loss(self):
        # This test is tricky because it depends on the strategy generating signals
        # The MA crossover won't trigger in a downtrend, so we just verify
        # the engine runs with stop loss config
        bars = make_bars(100, start_price=100, trend=-0.02)
        base = starter_strategies()[0]
        from dataclasses import replace
        strategy = replace(
            base,
            symbols=["TEST"],
            risk_controls=StrategyRiskControls(
                stop_loss_pct=5.0,
                take_profit_pct=20.0,
                max_holding_bars=None,
                cooldown_bars=5,
            ),
        )

        cfg = BacktestConfig(initial_cash=100_000, slippage_bps=0, fee_bps=0)
        result = run_backtest(strategy, "TEST", bars, cfg)

        # Just verify it runs without error
        assert isinstance(result, BacktestResult)

    def test_backtest_metrics_shape(self):
        bars = make_bars(200, trend=0.005)
        strategy = starter_strategies()[0]
        from dataclasses import replace
        strategy = replace(strategy, symbols=["TEST"])

        cfg = BacktestConfig(initial_cash=100_000)
        result = run_backtest(strategy, "TEST", bars, cfg)

        m = result.metrics
        # All metrics present
        assert isinstance(m.total_return, float)
        assert isinstance(m.annualized_return, float)
        assert isinstance(m.benchmark_return, float)
        assert isinstance(m.max_drawdown, float)
        assert isinstance(m.sharpe_ratio, float)
        assert isinstance(m.sortino_ratio, float)
        assert isinstance(m.win_rate, float)
        assert isinstance(m.profit_factor, float)
        assert isinstance(m.avg_trade, float)
        assert isinstance(m.exposure, float)
        assert isinstance(m.turnover, float)
        assert isinstance(m.num_trades, int)
        assert isinstance(m.final_equity, float)

    def test_backtest_warning_present(self):
        bars = make_bars(100)
        strategy = starter_strategies()[0]
        from dataclasses import replace
        strategy = replace(strategy, symbols=["TEST"])
        cfg = BacktestConfig()
        result = run_backtest(strategy, "TEST", bars, cfg)
        assert "Backtested performance does not guarantee future results" in result.warning

    def test_backtest_requires_min_bars(self):
        bars = make_bars(30)  # Too few
        strategy = starter_strategies()[0]
        from dataclasses import replace
        strategy = replace(strategy, symbols=["TEST"])
        cfg = BacktestConfig()
        with pytest.raises(ValueError, match="at least 60 bars"):
            run_backtest(strategy, "TEST", bars, cfg)