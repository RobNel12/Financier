"""Risk engine API endpoints."""

from datetime import datetime, timezone
from decimal import Decimal
from typing import Optional

from fastapi import APIRouter
from pydantic import BaseModel, Field

from ..models import (
    OrderSide,
    OrderType,
    Position,
    Quote,
    RiskDecision,
    TimeInForce,
    TradingAccount,
    ValidatedOrder,
)
from ..risk import RiskPolicy
from ..trading import get_engine

router = APIRouter()


class RiskPolicyResponse(BaseModel):
    max_order_notional: float
    max_position_percent: float
    max_daily_loss: float
    max_portfolio_drawdown_pct: float
    max_open_positions: int
    max_trades_per_day: int
    allow_short_selling: bool
    allow_extended_hours: bool
    require_stop_loss: bool
    stale_quote_threshold_seconds: int
    allowed_symbols: Optional[list[str]]
    denied_symbols: list[str]


class RiskPolicyUpdate(BaseModel):
    max_order_notional: Optional[float] = Field(None, gt=0)
    max_position_percent: Optional[float] = Field(None, gt=0, le=100)
    max_daily_loss: Optional[float] = Field(None, gt=0)
    max_portfolio_drawdown_pct: Optional[float] = Field(None, gt=0, le=100)
    max_open_positions: Optional[int] = Field(None, gt=0)
    max_trades_per_day: Optional[int] = Field(None, gt=0)
    allow_short_selling: Optional[bool] = None
    allow_extended_hours: Optional[bool] = None
    require_stop_loss: Optional[bool] = None
    stale_quote_threshold_seconds: Optional[int] = Field(None, gt=0)
    allowed_symbols: Optional[list[str]] = None
    denied_symbols: Optional[list[str]] = None


class RiskCheckRequest(BaseModel):
    symbol: str
    side: OrderSide
    order_type: OrderType
    qty: Optional[float] = None
    notional: Optional[float] = None
    limit_price: Optional[float] = None
    stop_price: Optional[float] = None
    time_in_force: TimeInForce = TimeInForce.day
    environment: str = "paper"
    strategy_id: Optional[str] = None


class RiskCheckResponse(BaseModel):
    allowed: bool
    reasons: list[str]
    checked_at: str


@router.get("/policy", response_model=RiskPolicyResponse)
async def get_risk_policy():
    policy = get_engine().risk_policy
    return _policy_response(policy)


def _policy_response(policy: RiskPolicy) -> RiskPolicyResponse:
    return RiskPolicyResponse(
        max_order_notional=float(policy.max_order_notional),
        max_position_percent=float(policy.max_position_percent),
        max_daily_loss=float(policy.max_daily_loss),
        max_portfolio_drawdown_pct=float(policy.max_portfolio_drawdown_pct),
        max_open_positions=policy.max_open_positions,
        max_trades_per_day=policy.max_trades_per_day,
        allow_short_selling=policy.allow_short_selling,
        allow_extended_hours=policy.allow_extended_hours,
        require_stop_loss=policy.require_stop_loss,
        stale_quote_threshold_seconds=policy.stale_quote_threshold_seconds,
        allowed_symbols=list(policy.allowed_symbols) if policy.allowed_symbols else None,
        denied_symbols=list(policy.denied_symbols),
    )


@router.post("/policy", response_model=RiskPolicyResponse)
async def update_risk_policy(req: RiskPolicyUpdate):
    engine = get_engine()
    policy = engine.risk_policy
    decimal_fields = {
        "max_order_notional",
        "max_position_percent",
        "max_daily_loss",
        "max_portfolio_drawdown_pct",
    }
    for name, value in req.model_dump(exclude_unset=True).items():
        if name in {"allowed_symbols", "denied_symbols"}:
            setattr(policy, name, {symbol.upper() for symbol in value or []})
        elif name in decimal_fields:
            setattr(policy, name, Decimal(str(value)))
        else:
            setattr(policy, name, value)
    engine.persist_state()
    return _policy_response(policy)


@router.post("/check", response_model=RiskCheckResponse)
async def check_risk(req: RiskCheckRequest):
    engine = get_engine()
    order = ValidatedOrder(
        client_order_id=f"check-{datetime.now(timezone.utc).timestamp()}",
        symbol=req.symbol.upper(),
        side=req.side,
        order_type=req.order_type,
        qty=Decimal(str(req.qty)) if req.qty is not None else None,
        notional=Decimal(str(req.notional)) if req.notional is not None else None,
        limit_price=Decimal(str(req.limit_price)) if req.limit_price is not None else None,
        stop_price=Decimal(str(req.stop_price)) if req.stop_price is not None else None,
        time_in_force=req.time_in_force,
        environment=req.environment,
        strategy_id=req.strategy_id,
    )

    decision = await engine.preview_order(order)

    return RiskCheckResponse(
        allowed=decision.allowed,
        reasons=decision.reasons,
        checked_at=decision.checked_at.isoformat(),
    )
