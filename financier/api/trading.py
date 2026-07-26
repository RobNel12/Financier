"""Trading API endpoints."""

from decimal import Decimal
from typing import Optional
from uuid import uuid4

from fastapi import APIRouter, HTTPException, Request
from fastapi.encoders import jsonable_encoder
from pydantic import BaseModel, model_validator

from ..config import get_settings
from ..market import TradingProvider
from ..models import (
    Order,
    OrderSide,
    OrderType,
    TimeInForce,
    TradeProposal,
    ValidatedOrder,
)
from ..trading import get_engine

router = APIRouter()


def get_trading_provider() -> TradingProvider:
    from ..app import app
    return app.state.trading_provider


class AccountResponse(BaseModel):
    id: str
    equity: float
    cash: float
    buying_power: float
    market_value: float
    currency: str
    environment: str
    trading_blocked: bool
    last_equity: Optional[float] = None


class PositionResponse(BaseModel):
    symbol: str
    qty: float
    avg_entry_price: float
    market_value: float
    cost_basis: float
    unrealized_pl: float
    unrealized_pl_pct: float
    current_price: float
    side: str


class OrderRequest(BaseModel):
    symbol: str
    side: OrderSide
    order_type: OrderType
    qty: Optional[float] = None
    notional: Optional[float] = None
    limit_price: Optional[float] = None
    stop_price: Optional[float] = None
    time_in_force: TimeInForce = TimeInForce.day
    strategy_id: Optional[str] = None

    @model_validator(mode="after")
    def validate_shape(self) -> "OrderRequest":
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


class OrderResponse(BaseModel):
    id: str
    client_order_id: str
    symbol: str
    side: str
    order_type: str
    qty: Optional[float] = None
    notional: Optional[float] = None
    limit_price: Optional[float] = None
    stop_price: Optional[float] = None
    time_in_force: str
    status: str
    filled_qty: float
    filled_avg_price: Optional[float] = None
    created_at: str
    updated_at: str
    environment: str
    strategy_id: Optional[str] = None
    proposal_id: Optional[str] = None
    rejection_reason: Optional[str] = None


class ProposalResponse(BaseModel):
    id: str
    correlation_id: str
    status: str
    risk_allowed: Optional[bool]
    risk_reasons: list[str]
    created_at: str
    updated_at: str
    created_by: str
    approved_by: Optional[str]
    order_id: Optional[str]
    order: dict


class ProposalApprovalResponse(BaseModel):
    proposal: ProposalResponse
    order: Optional[OrderResponse]


class ModeResponse(BaseModel):
    mode: str
    live_authorized: bool
    kill_switch_active: bool
    paper_test_passed: bool


class LiveActivationRequest(BaseModel):
    confirmation_phrase: str


@router.get("/account", response_model=AccountResponse)
async def get_account():
    acct = await get_engine().get_account()
    return AccountResponse(
        id=acct.id,
        equity=float(acct.equity),
        cash=float(acct.cash),
        buying_power=float(acct.buying_power),
        market_value=float(acct.market_value),
        currency=acct.currency,
        environment=acct.environment,
        trading_blocked=acct.trading_blocked,
        last_equity=float(acct.last_equity) if acct.last_equity is not None else None,
    )


@router.get("/positions", response_model=list[PositionResponse])
async def get_positions():
    positions = await get_engine().get_positions()
    return [
        PositionResponse(
            symbol=p.symbol,
            qty=float(p.qty),
            avg_entry_price=float(p.avg_entry_price),
            market_value=float(p.market_value),
            cost_basis=float(p.cost_basis),
            unrealized_pl=float(p.unrealized_pl),
            unrealized_pl_pct=float(p.unrealized_pl_pct),
            current_price=float(p.current_price),
            side=p.side,
        )
        for p in positions
    ]


@router.get("/orders", response_model=list[OrderResponse])
async def get_orders():
    orders = await get_engine().get_orders()
    return [_order_response(order) for order in orders]


def _order_response(order: Order) -> OrderResponse:
    return OrderResponse(
        id=order.id,
        client_order_id=order.client_order_id,
        symbol=order.symbol,
        side=order.side.value,
        order_type=order.order_type.value,
        qty=float(order.qty) if order.qty is not None else None,
        notional=float(order.notional) if order.notional is not None else None,
        limit_price=float(order.limit_price) if order.limit_price is not None else None,
        stop_price=float(order.stop_price) if order.stop_price is not None else None,
        time_in_force=order.time_in_force.value,
        status=order.status.value,
        filled_qty=float(order.filled_qty),
        filled_avg_price=(
            float(order.filled_avg_price) if order.filled_avg_price is not None else None
        ),
        created_at=order.created_at.isoformat(),
        updated_at=order.updated_at.isoformat(),
        environment=order.environment,
        strategy_id=order.strategy_id,
        proposal_id=order.proposal_id,
        rejection_reason=order.rejection_reason,
    )


def _proposal_response(proposal: TradeProposal) -> ProposalResponse:
    return ProposalResponse(
        id=proposal.id,
        correlation_id=proposal.correlation_id,
        status=proposal.status.value,
        risk_allowed=proposal.risk_allowed,
        risk_reasons=proposal.risk_reasons,
        created_at=proposal.created_at.isoformat(),
        updated_at=proposal.updated_at.isoformat(),
        created_by=proposal.created_by,
        approved_by=proposal.approved_by,
        order_id=proposal.order_id,
        order=proposal.order.model_dump(mode="json"),
    )


@router.get("/stream/health")
async def get_trade_update_stream_health(request: Request):
    manager = request.app.state.trade_update_stream
    if manager is None:
        return {
            "mode": "demo",
            "environment": "paper",
            "status": "simulated",
            "stream": None,
        }
    return jsonable_encoder(
        {
            "mode": "broker",
            "environment": "paper",
            "status": manager.health.status,
            "stream": manager.health,
        }
    )


@router.post("/order", response_model=OrderResponse, status_code=201)
async def submit_order(req: OrderRequest):
    engine = get_engine()
    if get_settings().require_trade_approval:
        raise HTTPException(
            403,
            "Direct order submission is disabled; create and approve a trade proposal",
        )
    if engine.config.kill_switch_active:
        raise HTTPException(403, "Kill switch active — no orders allowed")
    if engine.config.mode == "analysis":
        raise HTTPException(403, "Analysis mode does not permit order submission")

    order = ValidatedOrder(
        client_order_id=str(uuid4()),
        symbol=req.symbol.upper(),
        side=req.side,
        order_type=req.order_type,
        qty=Decimal(str(req.qty)) if req.qty is not None else None,
        notional=Decimal(str(req.notional)) if req.notional is not None else None,
        limit_price=Decimal(str(req.limit_price)) if req.limit_price is not None else None,
        stop_price=Decimal(str(req.stop_price)) if req.stop_price is not None else None,
        time_in_force=req.time_in_force,
        environment=engine.config.mode,
        strategy_id=req.strategy_id,
    )

    allowed, reasons, submitted = await engine.validate_and_submit(order, actor="api_user")
    if not allowed:
        raise HTTPException(400, "; ".join(reasons))

    return _order_response(submitted)


def _validated_order(req: OrderRequest, *, proposal_id: str | None = None) -> ValidatedOrder:
    return ValidatedOrder(
        client_order_id=str(uuid4()),
        symbol=req.symbol.upper(),
        side=req.side,
        order_type=req.order_type,
        qty=Decimal(str(req.qty)) if req.qty is not None else None,
        notional=Decimal(str(req.notional)) if req.notional is not None else None,
        limit_price=Decimal(str(req.limit_price)) if req.limit_price is not None else None,
        stop_price=Decimal(str(req.stop_price)) if req.stop_price is not None else None,
        time_in_force=req.time_in_force,
        environment="paper",
        strategy_id=req.strategy_id,
        proposal_id=proposal_id,
    )


@router.get("/proposals", response_model=list[ProposalResponse])
async def get_proposals():
    return [_proposal_response(item) for item in get_engine().get_proposals()]


@router.post("/proposals", response_model=ProposalResponse, status_code=201)
async def create_proposal(req: OrderRequest):
    engine = get_engine()
    if engine.config.kill_switch_active:
        raise HTTPException(403, "Kill switch active — no proposals allowed")
    if engine.config.mode != "paper":
        raise HTTPException(403, "Trade proposals require paper mode")
    try:
        proposal = await engine.create_proposal(_validated_order(req), actor="api_user")
    except (PermissionError, ValueError) as exc:
        raise HTTPException(400, str(exc)) from exc
    return _proposal_response(proposal)


@router.post(
    "/proposals/{proposal_id}/approve",
    response_model=ProposalApprovalResponse,
)
async def approve_proposal(proposal_id: str):
    engine = get_engine()
    if engine.config.kill_switch_active:
        raise HTTPException(403, "Kill switch active — no orders allowed")
    try:
        proposal, order = await engine.approve_proposal(proposal_id, actor="api_user")
    except KeyError as exc:
        raise HTTPException(404, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc
    if order is None:
        raise HTTPException(400, "; ".join(proposal.risk_reasons) or "Risk check failed")
    return ProposalApprovalResponse(
        proposal=_proposal_response(proposal),
        order=_order_response(order),
    )


@router.post("/proposals/{proposal_id}/reject", response_model=ProposalResponse)
async def reject_proposal(proposal_id: str):
    try:
        proposal = get_engine().reject_proposal(proposal_id, actor="api_user")
    except KeyError as exc:
        raise HTTPException(404, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc
    return _proposal_response(proposal)


@router.delete("/order/{order_id}")
async def cancel_order(order_id: str):
    engine = get_engine()
    try:
        await engine.cancel_order(order_id)
    except KeyError as exc:
        raise HTTPException(404, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc
    return {"status": "canceled"}


@router.post("/close/{symbol}")
async def close_position(symbol: str):
    engine = get_engine()
    if engine.config.kill_switch_active:
        raise HTTPException(403, "Kill switch active")
    if engine.config.mode != "paper":
        raise HTTPException(403, "Position closing requires paper mode")
    try:
        order = await engine.close_position(symbol.upper())
    except ValueError as exc:
        raise HTTPException(404, str(exc)) from exc
    except PermissionError as exc:
        raise HTTPException(400, str(exc)) from exc
    return {"status": "closed", "order_id": order.id}


@router.get("/mode", response_model=ModeResponse)
async def get_trading_mode():
    engine = get_engine()
    return ModeResponse(
        mode=engine.config.mode,
        live_authorized=engine.config.live_authorized,
        kill_switch_active=engine.config.kill_switch_active,
        paper_test_passed=engine.config.paper_test_passed,
    )


@router.post("/mode/kill")
async def activate_kill_switch(reason: str = "Manual kill switch"):
    engine = get_engine()
    canceled = await engine.activate_kill_switch(actor="api_user", reason=reason)
    return {"status": "kill_switch_activated", "reason": reason, "orders_canceled": canceled}


@router.post("/mode/kill/clear")
async def clear_kill_switch():
    engine = get_engine()
    engine.deactivate_kill_switch()
    return {"status": "kill_switch_cleared"}


@router.post("/mode/set/{new_mode}")
async def set_trading_mode(new_mode: str):
    engine = get_engine()
    if new_mode not in ("analysis", "paper", "live"):
        raise HTTPException(400, "Invalid mode")
    ok = engine.set_mode(new_mode, actor="api_user")
    if not ok:
        raise HTTPException(400, "Cannot change to requested mode — check preconditions")
    return {"mode": engine.config.mode, "live_authorized": engine.config.live_authorized}


@router.post("/mode/live/activate", response_model=ModeResponse)
async def activate_live(req: LiveActivationRequest):
    engine = get_engine()
    if req.confirmation_phrase != "I_UNDERSTAND_LIVE_RISK":
        raise HTTPException(400, "Invalid confirmation phrase")
    ok = engine.set_mode("live", actor="api_user")
    if not ok:
        raise HTTPException(400, "Live activation preconditions not met")
    return ModeResponse(
        mode=engine.config.mode,
        live_authorized=engine.config.live_authorized,
        kill_switch_active=engine.config.kill_switch_active,
        paper_test_passed=engine.config.paper_test_passed,
    )


@router.post("/paper/test/passed")
async def record_paper_test():
    engine = get_engine()
    orders = await engine.get_orders()
    if not any(order.status.value == "filled" for order in orders):
        raise HTTPException(400, "Complete a filled paper order before recording the test")
    engine.record_paper_test_passed()
    return {"status": "paper_test_recorded"}
