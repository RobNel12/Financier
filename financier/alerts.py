"""Alert system.

Rule-based and AI-assisted alerts. Each `AlertRule` has a structured
`AlertCondition`; the AI (when configured) converts natural-language prompts
into a draft alert and shows the user the interpreted rule before activation.

The evaluator is deterministic and uses only application-supplied numbers.
Supports: price threshold, % movement, volume spike, relative-volume,
MA crossover, RSI threshold, MACD crossover, Bollinger event, portfolio P/L,
position drawdown, daily-loss threshold, and data-feed / stale-data events.

Dedup/cooldown/quiet-hours/severity are enforced here — delivery channel
pluggability lives in `AlertChannel` (a thin interface; concrete adapters
are wired up in the API layer).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, time, timezone
from decimal import Decimal
from enum import Enum
from typing import Any, Optional
from uuid import uuid4

from .indicators import _closes, _volumes, relative_volume, bollinger_bands, ema, rsi, sma, macd
from .models import MarketSnapshot, PriceBar


class AlertSeverity(str, Enum):
    info = "info"
    warning = "warning"
    critical = "critical"


class AlertOperator(str, Enum):
    above = "above"
    below = "below"
    crosses_above = "crosses_above"
    crosses_below = "crosses_below"
    spikes = "spikes"


@dataclass(frozen=True)
class AlertCondition:
    """A scoped condition over a single indicator type."""
    type: str    # "price" | "pct_move_from_open" | "volume_spike" | "rvol_spike"
                 #        | "sma_cross" | "rsi" | "macd_cross" | "bb_event"
                 #        | "portfolio_loss" | "position_drawdown" | "daily_loss"
                 #        | "fill" | "rejection" | "stale_data" | "feed_disconnect" | "risk_violation"
    symbol: Optional[str] = None
    operator: AlertOperator = AlertOperator.above
    threshold: float = 0.0
    field: Optional[str] = None     # for composite types


@dataclass
class AlertChannel:
    """Pluggable delivery channel declaration."""
    kind: str   # "in_app" | "email" | "push" | "sms" | "slack" | "discord" | "webhook"
    target: str = ""


@dataclass(frozen=True)
class AlertRule:
    id: str
    name: str
    symbols: list[str]
    condition: AlertCondition
    evaluation_frequency_seconds: int = 60
    cooldown_seconds: int = 300
    channels: list[AlertChannel] = field(default_factory=lambda: [AlertChannel("in_app")])
    enabled: bool = True
    severity: AlertSeverity = AlertSeverity.info
    quiet_hours: Optional[tuple[time, time]] = None
    expires_at: Optional[datetime] = None


@dataclass(frozen=True)
class AlertTrigger:
    rule_id: str
    rule_name: str
    symbol: Optional[str]
    fired_at: datetime
    severity: AlertSeverity
    condition: AlertCondition
    observed_value: float
    message: str


def _in_quiet_hours(now: datetime, quiet: Optional[tuple[time, time]]) -> bool:
    if not quiet:
        return False
    start, end = quiet
    t = now.astimezone(timezone.utc).time()
    if start <= end:
        return start <= t <= end
    # Overnight window crossing midnight
    return t >= start or t <= end


def evaluate_alert(
    rule: AlertRule,
    *,
    now: datetime,
    snapshot: Optional[MarketSnapshot] = None,
    bars: Optional[list[PriceBar]] = None,
    portfolio_loss: Optional[float] = None,
    position_drawdown: Optional[float] = None,
    daily_loss: Optional[float] = None,
    within_cooldown: bool = False,
) -> Optional[AlertTrigger]:
    """Eval one rule against current data. Cooldown/quiet-hours enforced here.

    Returns an AlertTrigger only when the condition actually fires and
    we're outside quiet hours / cooldown — otherwise None.
    """
    if not rule.enabled or (rule.expires_at and now > rule.expires_at):
        return None
    if within_cooldown:
        return None
    if _in_quiet_hours(now, rule.quiet_hours):
        return None

    cond = rule.condition
    c_symbol = cond.symbol or (rule.symbols[0] if rule.symbols else None)

    def _to_float(v: Any) -> Optional[float]:
        if v is None:
            return None
        if isinstance(v, Decimal):
            return float(v)
        return float(v)

    fired = False
    observed: Optional[float] = None
    msg = ""

    if rule.name == "":
        # Construct helpers below — keep one branch per condition type.
        pass

    if cond.type == "price":
        if snapshot is None:
            return None
        v = _to_float(snapshot.last_price)
        observed = v
        if cond.operator == AlertOperator.above:
            fired = v is not None and v > cond.threshold
        elif cond.operator == AlertOperator.below:
            fired = v is not None and v < cond.threshold
        msg = f"{c_symbol} price {v} {cond.operator} {cond.threshold}" if fired else ""

    elif cond.type == "pct_move_from_open":
        if snapshot is None:
            return None
        pct = _to_float(snapshot.change_pct)
        observed = pct
        if cond.operator == AlertOperator.above:
            fired = pct is not None and pct > cond.threshold
            msg = f"{c_symbol} moved {pct:.2f}% (>{cond.threshold}%)" if fired else ""
        elif cond.operator == AlertOperator.below:
            fired = pct is not None and pct < -cond.threshold
            msg = f"{c_symbol} moved {pct:.2f}% (< -{cond.threshold}%)" if fired else ""

    elif cond.type == "volume_spike":
        if snapshot is None:
            return None
        v = _to_float(snapshot.volume)
        observed = v
        if cond.operator == AlertOperator.above:
            fired = v is not None and v > cond.threshold
            msg = f"{c_symbol} volume {v} > {cond.threshold}"

    elif cond.type == "rvol_spike":
        if bars is None or len(bars) < 22:
            return None
        rvs = relative_volume(bars, 20)
        rv = rvs[-1]
        observed = rv
        if rv is not None and rv > cond.threshold:
            fired = True
            msg = f"{c_symbol} relative volume {rv:.2f}x > {cond.threshold}"

    elif cond.type == "sma_cross":
        if bars is None or len(bars) < 52:
            return None
        s20 = sma(_closes(bars), 20)
        s50 = sma(_closes(bars), 50)
        prev_pairs = [(s20[i - 1], s50[i - 1]) for i in range(max(1, len(bars) - 1), len(bars))]
        s20_last, s50_last = s20[-1], s50[-1]
        s20_prev, s50_prev = (prev_pairs[-1] if prev_pairs else (None, None))
        observed = (s20_last - s50_last) if (s20_last is not None and s50_last is not None) else None
        if cond.operator == AlertOperator.crosses_above:
            if s20_prev is not None and s50_prev is not None and s20_last is not None and s50_last is not None:
                fired = s20_prev <= s50_prev < s20_last
                msg = f"{c_symbol} 20SMA crossed above 50SMA"
        elif cond.operator == AlertOperator.crosses_below:
            if s20_prev is not None and s50_prev is not None and s20_last is not None and s50_last is not None:
                fired = s20_prev >= s50_prev > s20_last
                msg = f"{c_symbol} 20SMA crossed below 50SMA"

    elif cond.type == "rsi":
        if bars is None or len(bars) < 16:
            return None
        rs = rsi(_closes(bars), 14)
        last = rs[-1]
        observed = last
        if last is None:
            return None
        if cond.operator == AlertOperator.above:
            fired = last > cond.threshold
            msg = f"{c_symbol} RSI14 {last:.1f} > {cond.threshold}"
        elif cond.operator == AlertOperator.below:
            fired = last < cond.threshold
            msg = f"{c_symbol} RSI14 {last:.1f} < {cond.threshold}"

    elif cond.type == "bb_event":
        if bars is None or len(bars) < 21:
            return None
        bb = bollinger_bands(_closes(bars), 20)
        last_close = float(bars[-1].close)
        last = bb[-1]
        if last.upper is None:
            return None
        observed = last_close
        if cond.operator == AlertOperator.above and last_close > last.upper:
            fired = True
            msg = f"{c_symbol} close {last_close} broke above upper BB {last.upper:.2f}"
        elif cond.operator == AlertOperator.below and last_close < last.lower:
            fired = True
            msg = f"{c_symbol} close {last_close} broke below lower BB {last.lower:.2f}"

    elif cond.type == "macd_cross":
        if bars is None or len(bars) < 36:
            return None
        m = macd(_closes(bars))
        last = m[-1]
        prev = m[-2]
        if last.macd is None or prev.macd is None:
            return None
        if cond.operator == AlertOperator.crosses_above:
            fired = prev.macd <= prev.signal < last.macd
            msg = f"{c_symbol} MACD crossed above signal"
        elif cond.operator == AlertOperator.crosses_below:
            fired = prev.macd >= prev.signal > last.macd
            msg = f"{c_symbol} MACD crossed below signal"
        observed = last.macd

    elif cond.type == "portfolio_loss":
        if portfolio_loss is None:
            return None
        observed = portfolio_loss
        if cond.operator == AlertOperator.below and portfolio_loss < -cond.threshold:
            fired = True
            msg = f"Portfolio loss {portfolio_loss:.2f} exceeds -{cond.threshold}"

    elif cond.type == "position_drawdown":
        if position_drawdown is None:
            return None
        observed = position_drawdown
        if cond.operator == AlertOperator.above and position_drawdown > cond.threshold:
            fired = True
            msg = f"Position {c_symbol} drawdown {position_drawdown:.2f}% > {cond.threshold}%"

    elif cond.type == "daily_loss":
        if daily_loss is None:
            return None
        observed = daily_loss
        if daily_loss < -cond.threshold:
            fired = True
            msg = f"Daily loss {daily_loss:.2f} exceeds -{cond.threshold}"

    elif cond.type == "stale_data":
        if snapshot is None:
            return None
        age = (now - snapshot.timestamp).total_seconds()
        observed = age
        if age > cond.threshold:
            fired = True
            msg = f"{c_symbol} data stale by {int(age)}s"

    elif cond.type == "feed_disconnect":
        # Evaluated by the stream manager, not here, but accept being called
        # with snapshot=None as the signal itself.
        return None

    elif cond.type == "fill":
        # Evaluated by the order pipeline as each fill lands.
        return None

    elif cond.type == "rejection":
        return None

    elif cond.type == "risk_violation":
        # Evaluated directly in the risk layer.
        return None

    if not fired or observed is None:
        return None

    return AlertTrigger(
        rule_id=rule.id,
        rule_name=rule.name,
        symbol=c_symbol,
        fired_at=now,
        severity=rule.severity,
        condition=cond,
        observed_value=observed,
        message=msg,
    )


def make_samples() -> list[AlertRule]:
    """Demo seed alerts mirroring spec examples."""
    return [
        AlertRule(
            id=str(uuid4()),
            name="AAPL down 3% from open",
            symbols=["AAPL"],
            condition=AlertCondition(
                type="pct_move_from_open", symbol="AAPL",
                operator=AlertOperator.below, threshold=3.0,
            ),
            evaluation_frequency_seconds=60,
            cooldown_seconds=900,
            severity=AlertSeverity.warning,
        ),
        AlertRule(
            id=str(uuid4()),
            name="MSFT 20SMA crosses above 50SMA",
            symbols=["MSFT"],
            condition=AlertCondition(
                type="sma_cross", symbol="MSFT",
                operator=AlertOperator.crosses_above, threshold=0.0,
            ),
            evaluation_frequency_seconds=300,
            cooldown_seconds=86400,
            severity=AlertSeverity.info,
        ),
        AlertRule(
            id=str(uuid4()),
            name="Any holding down >5% intraday",
            symbols=[],
            condition=AlertCondition(
                type="position_drawdown",
                operator=AlertOperator.above, threshold=5.0,
            ),
            evaluation_frequency_seconds=60,
            cooldown_seconds=900,
            severity=AlertSeverity.warning,
        ),
        AlertRule(
            id=str(uuid4()),
            name="Portfolio drawdown exceeds 8%",
            symbols=[],
            condition=AlertCondition(
                type="portfolio_loss",
                operator=AlertOperator.below, threshold=8.0,
            ),
            evaluation_frequency_seconds=60,
            cooldown_seconds=1800,
            severity=AlertSeverity.critical,
        ),
    ]
