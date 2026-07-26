"""Strategy engine.

Deterministic starter strategies + a structured schema that AI-generated
strategies must also be converted into before they can run. Natural-language
strategy descriptions are never executed directly.

Each strategy declares:
* required data, entry/exit rules, position sizing, stop-loss/take-profit logic,
  max holding period, cooldown, supported asset types and sessions, and
  backtest assumptions.

The signal generator walks historical bars and emits deterministic
`StrategySignal`s that downstream backtests and the paper-trading worker both
consume. No language model touches the arithmetic.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from enum import Enum
from typing import Optional
from uuid import uuid4

from .indicators import _closes, ema, rsi, sma, bollinger_bands, relative_volume
from .models import PriceBar


class StrategyStatus(str, Enum):
    draft = "draft"
    backtest = "backtest"
    paper = "paper"
    paused = "paused"
    live = "live"


@dataclass(frozen=True)
class StrategyCondition:
    """A declared rule referencing one indicator/threshold."""
    indicator: str        # e.g. "sma_50"
    operator: str         # "crosses_above" | "crosses_below" | "above" | "below"
    value: float | str    # numeric threshold or another indicator name


@dataclass(frozen=True)
class PositionSizingRule:
    method: str                       # "fixed_notional" | "percent_equity" | "fixed_shares"
    value: float                      # notional USD, percent of equity, or share count
    max_positions: int = 5


@dataclass(frozen=True)
class StrategyRiskControls:
    stop_loss_pct: Optional[float] = None
    take_profit_pct: Optional[float] = None
    max_holding_bars: Optional[int] = None
    cooldown_bars: int = 5


@dataclass(frozen=True)
class TradingStrategy:
    id: str
    name: str
    version: int
    symbols: list[str]
    timeframe: str
    entry_conditions: list[StrategyCondition]
    exit_conditions: list[StrategyCondition]
    position_sizing: PositionSizingRule
    risk_controls: StrategyRiskControls
    asset_types: list[str]
    sessions: list[str]           # ["regular", "extended"]
    backtest_assumptions: dict
    status: StrategyStatus = StrategyStatus.draft


@dataclass(frozen=True)
class StrategySignal:
    strategy_id: str
    symbol: str
    side: str            # "buy" | "sell" | "exit" | "hold"
    timestamp: datetime
    price: Decimal
    reason: str          # human-readable deterministic reason


def _detect_cross(prev: Optional[float], cur: Optional[float], target: float, mode: str) -> bool:
    """Detect `crosses_above` or `crosses_below` against a constant target."""
    if prev is None or cur is None:
        return False
    if mode == "crosses_above":
        return prev <= target < cur
    if mode == "crosses_below":
        return prev >= target > cur
    return False


def _evaluate_condition_list(
    bars: list[PriceBar], conditions: list[StrategyCondition]
) -> Optional[str]:
    """Return a human-readable reason string if any entry condition fired at the last bar."""
    if not bars or not conditions:
        return None
    closes = _closes(bars)

    # Pre-compute the indicators the conditions reference. Only compute what's needed.
    cache: dict[str, list[Optional[float]]] = {}

    def series(name: str) -> list[Optional[float]]:
        if name in cache:
            return cache[name]
        if name == "sma_20":
            cache[name] = sma(closes, 20)
        elif name == "sma_50":
            cache[name] = sma(closes, 50)
        elif name == "ema_12":
            cache[name] = ema(closes, 12)
        elif name == "ema_26":
            cache[name] = ema(closes, 26)
        elif name == "rsi_14":
            cache[name] = rsi(closes, 14)
        elif name == "rvol_20":
            cache[name] = relative_volume(bars, 20)
        elif name == "close":
            cache[name] = closes
        elif name == "bb_lower_20":
            cache[name] = [p.lower for p in bollinger_bands(closes, 20)]
        elif name == "bb_upper_20":
            cache[name] = [p.upper for p in bollinger_bands(closes, 20)]
        elif name == "high_20_prev":
            cache[name] = [
                max(float(b.high) for b in bars[max(0, i - 20):i]) if i >= 20 else None
                for i in range(len(bars))
            ]
        elif name == "low_20_prev":
            cache[name] = [
                min(float(b.low) for b in bars[max(0, i - 20):i]) if i >= 20 else None
                for i in range(len(bars))
            ]
        else:
            # Unknown indicator — treat as never-firing rather than crashing.
            cache[name] = [None] * len(bars)
        return cache[name]

    for cond in conditions:
        s = series(cond.indicator)
        if len(s) < 2:
            continue
        prev, cur = s[-2], s[-1]
        target_series = series(cond.value) if isinstance(cond.value, str) else None
        target_prev = target_series[-2] if target_series else cond.value
        target_cur = target_series[-1] if target_series else cond.value
        if cond.operator in ("crosses_above", "crosses_below"):
            fired = False
            if prev is not None and cur is not None and target_prev is not None and target_cur is not None:
                if cond.operator == "crosses_above":
                    fired = prev <= target_prev and cur > target_cur
                else:
                    fired = prev >= target_prev and cur < target_cur
            if fired:
                return f"{cond.indicator} {cond.operator} {cond.value}"
        elif cond.operator == "above":
            if cur is not None and target_cur is not None and cur > target_cur:
                return f"{cond.indicator} above {cond.value} (val={cur})"
        elif cond.operator == "below":
            if cur is not None and target_cur is not None and cur < target_cur:
                return f"{cond.indicator} below {cond.value} (val={cur})"
    return None


def evaluate(strategy: TradingStrategy, bars: list[PriceBar]) -> Optional[StrategySignal]:
    """Evaluate one strategy against one symbol's bar series.

    Returns a signal at the most recent bar if any entry/exit condition fired.
    """
    if not bars:
        return None
    last = bars[-1]

    if strategy.id == "scheduled_dca":
        if (len(bars) - 1) % max(strategy.risk_controls.cooldown_bars, 1) != 0:
            return None
        return StrategySignal(
            strategy_id=strategy.id, symbol=last.symbol, side="buy",
            timestamp=last.timestamp, price=last.close, reason="entry: scheduled interval",
        )

    exit_reason = _evaluate_condition_list(bars, strategy.exit_conditions)
    if exit_reason:
        return StrategySignal(
            strategy_id=strategy.id, symbol=last.symbol, side="exit",
            timestamp=last.timestamp, price=last.close, reason=f"exit: {exit_reason}",
        )

    entry_reason = _evaluate_condition_list(bars, strategy.entry_conditions)
    if entry_reason:
        return StrategySignal(
            strategy_id=strategy.id, symbol=last.symbol, side="buy",
            timestamp=last.timestamp, price=last.close, reason=f"entry: {entry_reason}",
        )
    return None


# ----- 7 deterministic starter strategies -----


def _new_id() -> str:
    return str(uuid4())


def make_moving_average_crossover() -> TradingStrategy:
    return TradingStrategy(
        id="ma_crossover", name="MA Crossover (20/50)", version=1,
        symbols=[], timeframe="1D",
        entry_conditions=[StrategyCondition("sma_20", "crosses_above", "sma_50")],
        exit_conditions=[StrategyCondition("sma_20", "crosses_below", "sma_50")],
        position_sizing=PositionSizingRule("percent_equity", 20.0),
        risk_controls=StrategyRiskControls(stop_loss_pct=8.0, take_profit_pct=20.0, max_holding_bars=60),
        asset_types=["stock", "etf"],
        sessions=["regular"],
        backtest_assumptions={"slippage_bps": 5, "fee_bps": 1},
    )


def make_rsi_mean_reversion() -> TradingStrategy:
    return TradingStrategy(
        id="rsi_reversion", name="RSI Mean Reversion (14)", version=1,
        symbols=[], timeframe="1D",
        entry_conditions=[StrategyCondition("rsi_14", "below", 30.0)],
        exit_conditions=[StrategyCondition("rsi_14", "above", 70.0)],
        position_sizing=PositionSizingRule("percent_equity", 15.0),
        risk_controls=StrategyRiskControls(stop_loss_pct=10.0, max_holding_bars=30),
        asset_types=["stock", "etf"],
        sessions=["regular"],
        backtest_assumptions={"slippage_bps": 5, "fee_bps": 1},
    )


def make_price_breakout() -> TradingStrategy:
    return TradingStrategy(
        id="price_breakout", name="Price Breakout (20-bar high)", version=1,
        symbols=[], timeframe="1D",
        entry_conditions=[StrategyCondition("close", "crosses_above", "high_20_prev")],
        exit_conditions=[StrategyCondition("close", "crosses_below", "low_20_prev")],
        position_sizing=PositionSizingRule("fixed_notional", 10000.0),
        risk_controls=StrategyRiskControls(stop_loss_pct=7.0, max_holding_bars=20),
        asset_types=["stock", "etf", "crypto"],
        sessions=["regular"],
        backtest_assumptions={"slippage_bps": 10, "fee_bps": 2},
    )


def make_volume_breakout() -> TradingStrategy:
    return TradingStrategy(
        id="volume_breakout", name="Volume Breakout (rvol>2 + price up)", version=1,
        symbols=[], timeframe="1D",
        entry_conditions=[StrategyCondition("rvol_20", "above", 2.0)],
        exit_conditions=[StrategyCondition("rvol_20", "below", 1.0)],
        position_sizing=PositionSizingRule("fixed_notional", 5000.0),
        risk_controls=StrategyRiskControls(stop_loss_pct=6.0, max_holding_bars=10),
        asset_types=["stock", "etf"],
        sessions=["regular"],
        backtest_assumptions={"slippage_bps": 15, "fee_bps": 2},
    )


def make_bollinger_reversion() -> TradingStrategy:
    return TradingStrategy(
        id="bb_reversion", name="Bollinger Band Reversion (20,2)", version=1,
        symbols=[], timeframe="1D",
        entry_conditions=[StrategyCondition("close", "below", "bb_lower_20")],
        exit_conditions=[StrategyCondition("close", "above", "bb_upper_20")],
        position_sizing=PositionSizingRule("percent_equity", 12.0),
        risk_controls=StrategyRiskControls(stop_loss_pct=5.0, max_holding_bars=15),
        asset_types=["stock", "etf"],
        sessions=["regular"],
        backtest_assumptions={"slippage_bps": 5, "fee_bps": 1},
    )


def make_trend_following() -> TradingStrategy:
    return TradingStrategy(
        id="trend_follow", name="EMA Trend Follow (12/26)", version=1,
        symbols=[], timeframe="1D",
        entry_conditions=[StrategyCondition("ema_12", "above", "ema_26")],
        exit_conditions=[StrategyCondition("ema_12", "below", "ema_26")],
        position_sizing=PositionSizingRule("percent_equity", 25.0),
        risk_controls=StrategyRiskControls(stop_loss_pct=12.0, max_holding_bars=120),
        asset_types=["stock", "etf", "crypto"],
        sessions=["regular", "extended"],
        backtest_assumptions={"slippage_bps": 5, "fee_bps": 1},
    )


def make_dca() -> TradingStrategy:
    return TradingStrategy(
        id="scheduled_dca", name="Scheduled Dollar-Cost Averaging", version=1,
        symbols=[], timeframe="1D",
        entry_conditions=[StrategyCondition("close", "above", 0.0)],  # always "fires" on schedule
        exit_conditions=[],
        position_sizing=PositionSizingRule("fixed_notional", 500.0),
        risk_controls=StrategyRiskControls(cooldown_bars=30, max_holding_bars=None),
        asset_types=["stock", "etf", "crypto"],
        sessions=["regular"],
        backtest_assumptions={"slippage_bps": 5, "fee_bps": 0, "schedule": "monthly"},
    )


def starter_strategies() -> list[TradingStrategy]:
    """All seven deterministic starter strategies for demo/test purposes."""
    return [
        make_moving_average_crossover(),
        make_rsi_mean_reversion(),
        make_price_breakout(),
        make_volume_breakout(),
        make_bollinger_reversion(),
        make_trend_following(),
        make_dca(),
    ]
