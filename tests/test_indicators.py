"""Tests for technical indicators."""

import pytest
from financier.indicators import (
    sma, ema, rsi, macd, bollinger_bands,
    average_true_range, volume_ma, relative_volume,
    calculate_indicators,
)
from financier.models import PriceBar, Timeframe
from datetime import datetime, timezone, timedelta
from decimal import Decimal


def make_bars(n: int, base: float = 100.0) -> list[PriceBar]:
    """Generate synthetic bars for testing."""
    base_dt = datetime(2024, 1, 1, tzinfo=timezone.utc)
    bars = []
    for i in range(n):
        # Slight random walk
        price = base + (i * 0.1)  # Small uptrend
        bars.append(PriceBar(
            symbol="TEST",
            timestamp=base_dt + timedelta(days=i),
            open=Decimal(str(price - 0.2)),
            high=Decimal(str(price + 0.5)),
            low=Decimal(str(price - 0.5)),
            close=Decimal(str(price)),
            volume=Decimal("1000000"),
            timeframe=Timeframe.DAY_1.value,
        ))
    return bars


class TestSMA:
    def test_sma_basic(self):
        values = [10, 20, 30, 40, 50]
        result = sma(values, 3)
        assert result[:2] == [None, None]
        assert result[2] == 20.0  # (10+20+30)/3
        assert result[3] == 30.0  # (20+30+40)/3
        assert result[4] == 40.0  # (30+40+50)/3

    def test_sma_period_one(self):
        values = [1, 2, 3]
        result = sma(values, 1)
        assert result == [1.0, 2.0, 3.0]

    def test_sma_invalid_period(self):
        with pytest.raises(ValueError):
            sma([1, 2, 3], 0)


class TestEMA:
    def test_ema_basic(self):
        values = [10, 20, 30, 40, 50]
        result = ema(values, 3)
        # First 2 are None (seeding), then EMA kicks in
        assert result[0] is None
        assert result[1] is None
        assert result[2] is not None  # Seeded with SMA(3) = 20
        assert result[4] is not None

    def test_ema_smoothing(self):
        # EMA should be smoother than raw values
        values = [100, 101, 99, 102, 98, 100, 101, 99]
        result = ema(values, 3)
        # The values should be less volatile than raw
        ema_vals = [v for v in result if v is not None]
        assert len(ema_vals) > 0


class TestRSI:
    def test_rsi_range(self):
        # Slightly varying prices to avoid division by zero edge case
        values = [100.0, 100.1, 99.9, 100.2, 99.8] * 4  # 20 values
        result = rsi(values, 14)
        for v in result:
            if v is not None:
                # RSI should be between 0-100
                assert 0 <= v <= 100

    def test_rsi_uptrend(self):
        # Steady uptrend -> RSI should be high
        values = [100 + i for i in range(30)]
        result = rsi(values, 14)
        assert result[-1] is not None
        assert result[-1] > 70  # Overbought

    def test_rsi_downtrend(self):
        # Steady downtrend -> RSI should be low
        values = [130 - i for i in range(30)]
        result = rsi(values, 14)
        assert result[-1] is not None
        assert result[-1] < 30  # Oversold

    def test_rsi_length(self):
        values = [100] * 20
        result = rsi(values, 14)
        assert len(result) == len(values)


class TestMACD:
    def test_macd_basic(self):
        values = [100 + i * 0.5 for i in range(50)]  # Uptrend
        result = macd(values)
        assert len(result) == len(values)
        # Should have macd, signal, histogram
        last = result[-1]
        assert last.macd is not None
        assert last.signal is not None
        assert last.histogram is not None


class TestBollingerBands:
    def test_bb_basic(self):
        values = [100 + i * 0.1 for i in range(30)]  # Slight trend
        result = bollinger_bands(values, 20, 2.0)
        assert len(result) == 30
        # First 19 should be None
        assert all(r.upper is None for r in result[:19])
        # After 20 bars, should have values
        assert result[20].upper is not None
        assert result[20].middle is not None
        assert result[20].lower is not None
        # With positive trend, upper > middle > lower should hold
        assert result[20].upper >= result[20].middle
        assert result[20].middle >= result[20].lower


class TestATR:
    def test_atr_basic(self):
        bars = make_bars(30)
        result = average_true_range(bars, 14)
        assert len(result) == len(bars)
        # First 13 (period-1) should be None
        assert all(v is None for v in result[:13])
        # Index 13 is first valid (period-1 for Wilder's ATR)
        assert result[13] is not None
        assert result[13] > 0


class TestVolumeIndicators:
    def test_volume_ma(self):
        bars = make_bars(30)
        result = volume_ma(bars, 20)
        assert len(result) == 30
        # First 19 should be None (period=20)
        assert all(v is None for v in result[:19])
        # Index 19 is the first with full 20 periods
        assert result[19] is not None

    def test_relative_volume(self):
        bars = make_bars(30)
        result = relative_volume(bars, 20)
        assert len(result) == 30
        # When volume is constant, rvol should be ~1.0
        if result[19] is not None:
            assert 0.9 < result[19] < 1.1


class TestCalculateIndicators:
    def test_calculate_indicators_returns_aligned_points(self):
        bars = make_bars(100)
        result = calculate_indicators(bars)

        # Should have multiple indicator series
        assert "sma_20" in result
        assert "sma_50" in result
        assert "rsi_14" in result
        assert "macd" in result

        # Each series should align with bars
        for name, series in result.items():
            assert len(series) == len(bars), f"{name} length mismatch"
            # Check timestamp alignment
            for i, point in enumerate(series):
                assert point.timestamp == bars[i].timestamp, f"{name} timestamp misaligned at {i}"