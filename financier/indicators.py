"""Deterministic technical indicators.

Every indicator is a pure function of the input series: no I/O, no randomness,
no look-ahead. They're computed on the backend deliberately — never ask a
language model to do this arithmetic.

All return lists aligned to the input length (with `None` for the warm-up
period where not enough data exists), which makes them safe to overlay on
charts and to compose in strategy conditions.

The implementations use float throughout for speed; downstream code that
needs Decimal precision (orders, risk) converts at the boundary.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Optional

from .models import PriceBar


# A typed indicator value — alignment point for the strategy layer and charts.
@dataclass(frozen=True)
class IndicatorPoint:
    timestamp: object  # datetime
    value: Optional[float]


def _closes(bars: list[PriceBar]) -> list[float]:
    return [float(b.close) for b in bars]


def _highs(bars: list[PriceBar]) -> list[float]:
    return [float(b.high) for b in bars]


def _lows(bars: list[PriceBar]) -> list[float]:
    return [float(b.low) for b in bars]


def _volumes(bars: list[PriceBar]) -> list[float]:
    return [float(b.volume) for b in bars]


def sma(values: list[float], period: int) -> list[Optional[float]]:
    """Simple moving average. Returns None until `period` values available."""
    if period < 1:
        raise ValueError("period must be >= 1")
    out: list[Optional[float]] = []
    window: list[float] = []
    for v in values:
        window.append(v)
        if len(window) > period:
            window.pop(0)
        out.append(sum(window) / len(window) if len(window) == period else None)
    return out


def ema(values: list[float], period: int) -> list[Optional[float]]:
    """Exponential moving average seeded with an SMA of the first `period`."""
    if period < 1:
        raise ValueError("period must be >= 1")
    k = 2 / (period + 1)
    out: list[Optional[float]] = [None] * len(values)
    prev: Optional[float] = None
    seed_count = 0
    seed_sum = 0.0
    for i, v in enumerate(values):
        if prev is None:
            seed_count += 1
            seed_sum += v
            if seed_count == period:
                prev = seed_sum / period
                out[i] = prev
            continue
        prev = v * k + prev * (1 - k)
        out[i] = prev
    return out


def rsi(values: list[float], period: int = 14) -> list[Optional[float]]:
    """Relative Strength Index (Wilder smoothing). 0..100."""
    if period < 1:
        raise ValueError("period must be >= 1")
    out: list[Optional[float]] = [None] * len(values)
    if len(values) < period + 1:
        return out
    gains = 0.0
    losses = 0.0
    for i in range(1, period + 1):
        d = values[i] - values[i - 1]
        if d >= 0:
            gains += d
        else:
            losses -= d
    avg_gain = gains / period
    avg_loss = losses / period
    rs = avg_gain / avg_loss if avg_loss != 0 else float("inf")
    out[period] = 100 - (100 / (1 + rs))
    for i in range(period + 1, len(values)):
        d = values[i] - values[i - 1]
        g = d if d >= 0 else 0.0
        l = -d if d < 0 else 0.0
        avg_gain = (avg_gain * (period - 1) + g) / period
        avg_loss = (avg_loss * (period - 1) + l) / period
        rs = avg_gain / avg_loss if avg_loss != 0 else float("inf")
        out[i] = 100 - (100 / (1 + rs))
    return out


@dataclass(frozen=True)
class MACDPoint:
    macd: Optional[float]
    signal: Optional[float]
    histogram: Optional[float]


def macd(
    values: list[float], fast: int = 12, slow: int = 26, signal: int = 9
) -> list[MACDPoint]:
    """MACD line, signal line, and histogram."""
    ema_fast = ema(values, fast)
    ema_slow = ema(values, slow)
    macd_line: list[Optional[float]] = []
    for f, s in zip(ema_fast, ema_slow):
        if f is None or s is None:
            macd_line.append(None)
        else:
            macd_line.append(f - s)

    # Signal line is an EMA of the MACD line. EMA needs the leading None
    # values skipped, since its seeding heuristic uses SMA-of-first-period.
    valid = [(i, v) for i, v in enumerate(macd_line) if v is not None]
    sig = ema([v for _, v in valid], signal)
    signal_line: list[Optional[float]] = [None] * len(values)
    for (idx, _), s in zip(valid, sig):
        signal_line[idx] = s

    out: list[MACDPoint] = []
    for m, s in zip(macd_line, signal_line):
        if m is None or s is None:
            out.append(MACDPoint(None, None, None))
        else:
            out.append(MACDPoint(m, s, m - s))
    return out


@dataclass(frozen=True)
class BollingerPoint:
    upper: Optional[float]
    middle: Optional[float]
    lower: Optional[float]


def bollinger_bands(
    values: list[float], period: int = 20, std_mult: float = 2.0
) -> list[BollingerPoint]:
    """Bollinger bands using SMA middle and population std."""
    out: list[BollingerPoint] = []
    window: list[float] = []
    for v in values:
        window.append(v)
        if len(window) > period:
            window.pop(0)
        if len(window) != period:
            out.append(BollingerPoint(None, None, None))
            continue
        mean = sum(window) / period
        var = sum((x - mean) ** 2 for x in window) / period
        sd = var ** 0.5
        out.append(BollingerPoint(
            upper=mean + std_mult * sd,
            middle=mean,
            lower=mean - std_mult * sd,
        ))
    return out


def average_true_range(bars: list[PriceBar], period: int = 14) -> list[Optional[float]]:
    """Average True Range (Wilder smoothing)."""
    if len(bars) < 1 or period < 1:
        return [None] * len(bars)
    trs: list[float] = []
    prev_close = float(bars[0].close)
    for i, b in enumerate(bars):
        if i == 0:
            tr = float(b.high) - float(b.low)
        else:
            th = float(b.high) - float(b.low)
            hc = abs(float(b.high) - prev_close)
            lc = abs(float(b.low) - prev_close)
            tr = max(th, hc, lc)
        trs.append(tr)
        prev_close = float(b.close)
    if len(trs) < period:
        return [None] * len(bars)
    atr_start = sum(trs[:period]) / period
    out: list[Optional[float]] = [None] * len(bars)
    out[period - 1] = atr_start
    prev = atr_start
    for i in range(period, len(bars)):
        prev = (prev * (period - 1) + trs[i]) / period
        out[i] = prev
    return out


def volume_ma(bars: list[PriceBar], period: int = 20) -> list[Optional[float]]:
    """Moving average of volume."""
    return sma(_volumes(bars), period)


def relative_volume(bars: list[PriceBar], period: int = 20) -> list[Optional[float]]:
    """Current volume divided by its moving average."""
    vols = _volumes(bars)
    vma = sma(vols, period)
    out: list[Optional[float]] = []
    for v, m in zip(vols, vma):
        out.append(v / m if m not in (None, 0) else None)
    return out


def calculate_indicators(
    bars: list[PriceBar], chosen: list[str] | None = None
) -> dict[str, list[IndicatorPoint]]:
    """Convenience wrapper the AI tool layer & API call.

    `chosen` is an optional list of indicator names; if None, computes a sensible default.
    """
    closes = _closes(bars)
    ts = [b.timestamp for b in bars]
    available = {
        "sma_20": sma(closes, 20),
        "sma_50": sma(closes, 50),
        "ema_12": ema(closes, 12),
        "ema_26": ema(closes, 26),
        "rsi_14": rsi(closes, 14),
        "vol_ma_20": volume_ma(bars, 20),
        "rvol_20": relative_volume(bars, 20),
        "atr_14": average_true_range(bars, 14),
    }
    # Bollinger & MACD yield composite points — flatten to named sub-fields.
    bb = bollinger_bands(closes, 20)
    available["bb_upper_20"] = [p.upper for p in bb]
    available["bb_middle_20"] = [p.middle for p in bb]
    available["bb_lower_20"] = [p.lower for p in bb]
    mac = macd(closes)
    available["macd"] = [p.macd for p in mac]
    available["macd_signal"] = [p.signal for p in mac]
    available["macd_hist"] = [p.histogram for p in mac]

    selections = chosen or list(available.keys())
    result: dict[str, list[IndicatorPoint]] = {}
    for name in selections:
        series = available.get(name)
        if series is None:
            continue
        result[name] = [
            IndicatorPoint(timestamp=t, value=v) for t, v in zip(ts, series)
        ]
    return result
