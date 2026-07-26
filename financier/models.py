"""Typed financial models — the shared contract across all layers.

These are intentionally framework-agnostic (plain Pydantic). They're the
boundary between the market-data layer, the strategy/signal layer, the risk
engine, the execution layer, the audit store, and the API surface.
"""

from __future__ import annotations

from datetime import datetime, timezone
from decimal import Decimal
from enum import Enum
from typing import Literal, Optional
from uuid import UUID, uuid4

from pydantic import BaseModel, ConfigDict, Field, model_validator


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


class AssetClass(str, Enum):
    stock = "stock"
    etf = "etf"
    crypto = "crypto"
    index = "index"
    forex = "forex"


class Asset(BaseModel):
    model_config = ConfigDict(frozen=True)
    symbol: str
    name: str
    asset_class: AssetClass
    exchange: str = ""
    tradable: bool = True
    fractionable: bool = True
    proxy_for: Optional[str] = None  # e.g. "SPX" for the "SPY" ETF proxy


class Quote(BaseModel):
    model_config = ConfigDict(frozen=True)
    symbol: str
    bid: Decimal
    ask: Decimal
    bid_size: Decimal = Decimal("0")
    ask_size: Decimal = Decimal("0")
    timestamp: datetime
    source: str = ""

    @property
    def mid(self) -> Decimal:
        return (self.bid + self.ask) / 2

    @property
    def spread(self) -> Decimal:
        return self.ask - self.bid


class Trade(BaseModel):
    model_config = ConfigDict(frozen=True)
    symbol: str
    price: Decimal
    size: Decimal
    timestamp: datetime
    exchange: str = ""


class PriceBar(BaseModel):
    model_config = ConfigDict(frozen=True)
    symbol: str
    timestamp: datetime
    open: Decimal
    high: Decimal
    low: Decimal
    close: Decimal
    volume: Decimal
    timeframe: str = "1D"


class MarketSnapshot(BaseModel):
    model_config = ConfigDict(frozen=True)
    symbol: str
    last_price: Decimal
    prev_close: Decimal
    change: Decimal
    change_pct: Decimal
    day_high: Decimal
    day_low: Decimal
    volume: Decimal
    timestamp: datetime
    source: str = ""


class Timeframe(str, Enum):
    MIN_1 = "1Min"
    MIN_5 = "5Min"
    MIN_15 = "15Min"
    HOUR_1 = "1H"
    DAY_1 = "1D"
    WEEK_1 = "1W"


class MarketEvent(BaseModel):
    """Normalized streaming event (quote / trade / bar)."""
    model_config = ConfigDict(frozen=True)
    kind: Literal["quote", "trade", "bar"]
    symbol: str
    payload: dict
    timestamp: datetime
    sequence: int = 0


class Subscription(BaseModel):
    id: str
    symbols: list[str]


# ----- Portfolio / trading -----


class Position(BaseModel):
    symbol: str
    qty: Decimal
    avg_entry_price: Decimal
    market_value: Decimal
    cost_basis: Decimal
    unrealized_pl: Decimal
    unrealized_pl_pct: Decimal
    current_price: Decimal
    side: Literal["long", "short"] = "long"


class TradingAccount(BaseModel):
    id: str
    equity: Decimal
    cash: Decimal
    buying_power: Decimal
    market_value: Decimal
    currency: str = "USD"
    environment: Literal["paper", "live"]
    trading_blocked: bool = False
    last_equity: Optional[Decimal] = None


class OrderSide(str, Enum):
    buy = "buy"
    sell = "sell"


class OrderType(str, Enum):
    market = "market"
    limit = "limit"
    stop = "stop"
    stop_limit = "stop_limit"


class TimeInForce(str, Enum):
    day = "day"
    gtc = "gtc"


class OrderStatus(str, Enum):
    new = "new"
    pending = "pending"
    filled = "filled"
    partially_filled = "partially_filled"
    rejected = "rejected"
    canceled = "canceled"
    expired = "expired"


class Order(BaseModel):
    id: str
    client_order_id: str
    symbol: str
    side: OrderSide
    order_type: OrderType
    qty: Optional[Decimal] = None
    notional: Optional[Decimal] = None
    limit_price: Optional[Decimal] = None
    stop_price: Optional[Decimal] = None
    time_in_force: TimeInForce = TimeInForce.day
    status: OrderStatus = OrderStatus.new
    filled_qty: Decimal = Decimal("0")
    filled_avg_price: Optional[Decimal] = None
    created_at: datetime
    updated_at: datetime
    environment: Literal["paper", "live"]
    strategy_id: Optional[str] = None
    proposal_id: Optional[str] = None
    rejection_reason: Optional[str] = None


class Fill(BaseModel):
    order_id: str
    symbol: str
    side: OrderSide
    qty: Decimal
    price: Decimal
    timestamp: datetime


class TradeUpdate(BaseModel):
    """Normalized broker event used by reconciliation and audit layers."""

    model_config = ConfigDict(frozen=True)
    event: str
    order: Order
    timestamp: datetime
    execution_id: Optional[str] = None
    event_id: Optional[str] = None
    price: Optional[Decimal] = None
    qty: Optional[Decimal] = None
    position_qty: Optional[Decimal] = None


class ValidatedOrder(BaseModel):
    client_order_id: str
    symbol: str
    side: OrderSide
    order_type: OrderType
    qty: Optional[Decimal] = None
    notional: Optional[Decimal] = None
    limit_price: Optional[Decimal] = None
    stop_price: Optional[Decimal] = None
    time_in_force: TimeInForce
    environment: Literal["paper", "live"]
    strategy_id: Optional[str] = None
    proposal_id: Optional[str] = None

    @model_validator(mode="after")
    def validate_order_shape(self) -> "ValidatedOrder":
        if (self.qty is None) == (self.notional is None):
            raise ValueError("exactly one of qty or notional is required")
        amount = self.qty if self.qty is not None else self.notional
        if amount is None or amount <= 0:
            raise ValueError("order quantity or notional must be positive")
        if self.order_type in (OrderType.limit, OrderType.stop_limit):
            if self.limit_price is None or self.limit_price <= 0:
                raise ValueError("limit orders require a positive limit_price")
        if self.order_type in (OrderType.stop, OrderType.stop_limit):
            if self.stop_price is None or self.stop_price <= 0:
                raise ValueError("stop orders require a positive stop_price")
        return self


class ProposalStatus(str, Enum):
    pending = "pending"
    ready = "ready"
    blocked = "blocked"
    approved = "approved"
    rejected = "rejected"
    submitted = "submitted"


class TradeProposal(BaseModel):
    """A user-reviewable paper order intent with an auditable lifecycle."""

    id: str
    correlation_id: str
    order: ValidatedOrder
    status: ProposalStatus = ProposalStatus.pending
    risk_allowed: Optional[bool] = None
    risk_reasons: list[str] = Field(default_factory=list)
    created_at: datetime = Field(default_factory=utcnow)
    updated_at: datetime = Field(default_factory=utcnow)
    created_by: str = "api_user"
    approved_by: Optional[str] = None
    order_id: Optional[str] = None


# ----- Risk -----


class RiskDecision(BaseModel):
    allowed: bool
    reasons: list[str] = Field(default_factory=list)
    checked_at: datetime


# ----- Audit -----


class AuditEvent(BaseModel):
    """Immutable audit record. See `financier.audit`."""
    model_config = ConfigDict(frozen=True)
    id: UUID = Field(default_factory=uuid4)
    ts: datetime = Field(default_factory=utcnow)
    category: str
    actor: str = "system"
    action: str
    payload: dict
    environment: Optional[Literal["paper", "live", None]] = None
    correlation_id: Optional[str] = None
