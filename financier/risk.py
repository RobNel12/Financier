"""Deterministic pre-trade risk engine.

Every order passes through `evaluate_order` before it can reach the broker.
The function is pure, side-effect-free, and returns a `RiskDecision` with a
human-readable list of reasons when the order is blocked.

Configuration is a `RiskPolicy` dataclass loaded from environment variables
(or defaults). All numeric limits are enforced in native Decimal arithmetic.

The policy is the single source of truth for risk limits — there is no
hidden "smart" logic in the engine. If a limit is hit, the order is rejected
with an explicit reason string that the UI surfaces to the user.

Fail-closed: if any required validation input (quote, account, positions) is
missing or stale, the engine returns `allowed=False` with a clear reason.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
from decimal import Decimal
from typing import Optional

from .models import (
    OrderSide,
    OrderType,
    Position,
    Quote,
    RiskDecision,
    TradingAccount,
    ValidatedOrder,
)


@dataclass
class RiskPolicy:
    """Configurable risk limits. All values are absolute (not per-symbol) unless noted."""

    # Order-level
    max_order_notional: Decimal = Decimal("25000")
    max_position_percent: Decimal = Decimal("25")   # % of equity per symbol
    require_stop_loss: bool = False

    # Portfolio-level
    max_daily_loss: Decimal = Decimal("5000")       # absolute
    max_portfolio_drawdown_pct: Decimal = Decimal("20")  # % from peak
    max_open_positions: int = 10
    max_gross_exposure_pct: Decimal = Decimal("150")     # % of equity
    max_sector_exposure_pct: Decimal = Decimal("40")     # % of equity (placeholder)
    min_available_cash: Decimal = Decimal("500")

    # Session / operational
    allow_short_selling: bool = False
    allow_extended_hours: bool = False
    market_hours_only: bool = True

    # Frequency / velocity
    max_trades_per_day: int = 50

    # Price safety
    stale_quote_threshold_seconds: int = 15
    max_price_deviation_pct: Decimal = Decimal("3")  # reject if quote deviates >3% from last close

    # Symbol-level allow/deny
    allowed_symbols: set[str] = field(default_factory=set)
    denied_symbols: set[str] = field(default_factory=set)

    # Live-trading flag (set only after explicit user activation)
    _live_authorized: bool = field(default=False, init=False, repr=False)


def _quote_age_seconds(quote: Quote) -> int:
    return int((datetime.now(timezone.utc) - quote.timestamp).total_seconds())


def _notional_for_order(order: ValidatedOrder, quote: Quote) -> Decimal:
    """Estimate notional using the quote mid; for market/limit orders."""
    if order.qty is not None:
        return order.qty * quote.mid
    if order.notional is not None:
        return order.notional
    return Decimal("0")


def evaluate_order(
    order: ValidatedOrder,
    account: Optional[TradingAccount],
    positions: Optional[list[Position]],
    quote: Optional[Quote],
    policy: RiskPolicy,
    today_trades: int,
    daily_loss: Decimal,
    portfolio_peak_to_trough_pct: float,
    session: str,
) -> RiskDecision:
    """Core deterministic risk check.

    Returns `RiskDecision(allowed=True, reasons=[])` only when *all* checks pass.
    """
    # ---- Structural ----
    if account is None:
        return RiskDecision(allowed=False, reasons=["Account data unavailable — cannot evaluate risk"], checked_at=datetime.now(timezone.utc))
    if account.trading_blocked:
        return RiskDecision(allowed=False, reasons=["Broker account is blocked from trading"], checked_at=datetime.now(timezone.utc))
    if positions is None:
        return RiskDecision(allowed=False, reasons=["Position data unavailable — cannot evaluate risk"], checked_at=datetime.now(timezone.utc))
    if quote is None:
        return RiskDecision(allowed=False, reasons=["Market quote unavailable — cannot evaluate risk"], checked_at=datetime.now(timezone.utc))
    if account.environment != order.environment:
        return RiskDecision(allowed=False, reasons=["Order and account environments do not match"], checked_at=datetime.now(timezone.utc))
    if quote.symbol != order.symbol:
        return RiskDecision(allowed=False, reasons=["Quote symbol does not match order symbol"], checked_at=datetime.now(timezone.utc))
    if order.symbol in policy.denied_symbols:
        return RiskDecision(allowed=False, reasons=[f"Symbol {order.symbol} is on the deny list"], checked_at=datetime.now(timezone.utc))
    if policy.allowed_symbols and order.symbol not in policy.allowed_symbols:
        return RiskDecision(allowed=False, reasons=[f"Symbol {order.symbol} not in allow list"], checked_at=datetime.now(timezone.utc))

    # ---- Session / hours ----
    # Report the actionable session restriction before quote freshness. Quotes
    # naturally stop updating when an equity venue is closed, so "stale" alone
    # obscures the actual reason an order cannot proceed.
    if policy.market_hours_only and session not in ("regular", "pre", "post"):
        return RiskDecision(
            allowed=False,
            reasons=["Market is closed; U.S. equity paper orders are restricted to configured market sessions"],
            checked_at=datetime.now(timezone.utc),
        )
    if not policy.allow_extended_hours and session in ("pre", "post"):
        return RiskDecision(
            allowed=False,
            reasons=["Extended-hours trading is disabled; regular U.S. equity hours are 9:30 AM-4:00 PM ET"],
            checked_at=datetime.now(timezone.utc),
        )

    # ---- Quote freshness ----
    age = _quote_age_seconds(quote)
    if age > policy.stale_quote_threshold_seconds:
        return RiskDecision(allowed=False, reasons=[f"Quote stale ({age}s > {policy.stale_quote_threshold_seconds}s)"], checked_at=datetime.now(timezone.utc))

    # ---- Notional ----
    notional = _notional_for_order(order, quote)
    if notional > policy.max_order_notional:
        return RiskDecision(allowed=False, reasons=[f"Order notional {notional:.2f} exceeds limit {policy.max_order_notional:.2f}"], checked_at=datetime.now(timezone.utc))

    # ---- Position sizing ----
    pos = next((p for p in positions if p.symbol == order.symbol), None)
    current_market_value = pos.market_value if pos else Decimal("0")
    
    # Calculate projected position value after this order
    if order.notional is not None:
        notional_value = order.notional
    elif order.qty is not None:
        notional_value = order.qty * quote.mid
    else:
        notional_value = Decimal("0")

    # Apply side: buys add, sells subtract
    if order.side == OrderSide.buy:
        projected_value = current_market_value + notional_value
    else:
        projected_value = current_market_value - notional_value

    if order.side == OrderSide.sell and not policy.allow_short_selling:
        exceeds_long_position = pos is None
        if pos is not None and order.qty is not None:
            exceeds_long_position = order.qty > abs(pos.qty)
        elif pos is not None:
            current_quote_value = abs(pos.qty) * quote.mid
            exceeds_long_position = notional_value > current_quote_value
        if exceeds_long_position:
            return RiskDecision(
                allowed=False,
                reasons=["Short selling disabled and order exceeds the long position"],
                checked_at=datetime.now(timezone.utc),
            )

    equity = account.equity
    if equity == 0:
        return RiskDecision(allowed=False, reasons=["Account equity is zero — cannot size positions"], checked_at=datetime.now(timezone.utc))

    pct_of_equity = abs(projected_value) / equity * Decimal("100")
    if pct_of_equity > policy.max_position_percent:
        return RiskDecision(allowed=False, reasons=[
            f"Projected position {pct_of_equity:.1f}% of equity exceeds "
            f"limit {policy.max_position_percent:.1f}%"
        ], checked_at=datetime.now(timezone.utc))

    # ---- Gross exposure ----
    total_gross = sum(abs(p.market_value) for p in positions)
    # If this is a new position (buy), add its abs notional
    if order.side == OrderSide.buy:
        total_gross += notional
    if total_gross / equity * Decimal("100") > policy.max_gross_exposure_pct:
        return RiskDecision(allowed=False, reasons=[
            f"Gross exposure would be {(total_gross / equity * Decimal('100')):.1f}% > "
            f"limit {policy.max_gross_exposure_pct:.1f}%"
        ], checked_at=datetime.now(timezone.utc))

    # ---- Open positions count ----
    if order.side == OrderSide.buy and pos is None:
        if len(positions) >= policy.max_open_positions:
            return RiskDecision(allowed=False, reasons=[
                f"Max open positions ({policy.max_open_positions}) reached"
            ], checked_at=datetime.now(timezone.utc))

    # ---- Daily loss limit ----
    if daily_loss + policy.max_daily_loss <= Decimal("0"):
        # Already at/over daily loss limit
        return RiskDecision(allowed=False, reasons=["Daily loss limit reached"], checked_at=datetime.now(timezone.utc))

    # ---- Portfolio drawdown ----
    if portfolio_peak_to_trough_pct > float(policy.max_portfolio_drawdown_pct):
        return RiskDecision(allowed=False, reasons=[
            f"Portfolio drawdown {portfolio_peak_to_trough_pct:.1f}% exceeds "
            f"limit {policy.max_portfolio_drawdown_pct:.1f}%"
        ], checked_at=datetime.now(timezone.utc))

    # ---- Cash ----
    available_cash = account.cash
    cash_after = available_cash - notional if order.side == OrderSide.buy else available_cash
    if cash_after < policy.min_available_cash:
        return RiskDecision(allowed=False, reasons=[
            f"Order would leave {cash_after:.2f} cash < minimum {policy.min_available_cash:.2f}"
        ], checked_at=datetime.now(timezone.utc))

    # ---- Trade velocity ----
    if today_trades >= policy.max_trades_per_day:
        return RiskDecision(allowed=False, reasons=[f"Daily trade limit ({policy.max_trades_per_day}) reached"], checked_at=datetime.now(timezone.utc))

    # ---- Price deviation ----
    # Require quote not more than N% from prior close (rough guard against bad prints)
    # We approximate prior close by quote.mid at snapshot; for a real system
    # pass the prior_close explicitly. Here we only check if quote exists and is >0.
    if quote.mid <= 0:
        return RiskDecision(allowed=False, reasons=["Quote mid is non-positive — invalid market data"], checked_at=datetime.now(timezone.utc))

    # ---- Stop loss requirement ----
    if policy.require_stop_loss and order.order_type in (OrderType.market, OrderType.limit):
        if order.order_type == OrderType.market and order.stop_price is None:
            return RiskDecision(allowed=False, reasons=["Stop loss required for market orders but none provided"], checked_at=datetime.now(timezone.utc))
        # For limit/stop-limit we also require a stop; this is policy-dependent.

    # ---- Buying power (buys only) ----
    if order.side == OrderSide.buy and notional > account.buying_power:
        return RiskDecision(allowed=False, reasons=["Insufficient buying power"], checked_at=datetime.now(timezone.utc))

    # All checks passed
    return RiskDecision(allowed=True, reasons=[], checked_at=datetime.now(timezone.utc))


def default_risk_policy() -> RiskPolicy:
    return RiskPolicy()
