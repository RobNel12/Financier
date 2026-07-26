"""Strategies API endpoints."""

from datetime import datetime, timedelta, timezone
from decimal import Decimal
from typing import Optional
from uuid import uuid4

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel

from ..config import get_settings
from ..market import MarketDataProvider
from ..models import PriceBar, Timeframe
from ..strategies import (
    StrategyCondition,
    StrategyRiskControls,
    TradingStrategy,
    PositionSizingRule,
    StrategyStatus,
    starter_strategies,
    evaluate as evaluate_trading_strategy,
)

router = APIRouter()


def get_market_provider(request: Request) -> MarketDataProvider:
    return request.app.state.market_provider


class ConditionRequest(BaseModel):
    indicator: str
    operator: str
    value: float | str


class PositionSizingRequest(BaseModel):
    method: str
    value: float
    max_positions: int = 5


class RiskControlsRequest(BaseModel):
    stop_loss_pct: Optional[float] = None
    take_profit_pct: Optional[float] = None
    max_holding_bars: Optional[int] = None
    cooldown_bars: int = 5


class StrategyCreate(BaseModel):
    name: str
    symbols: list[str]
    timeframe: Timeframe = Timeframe.DAY_1
    entry_conditions: list[ConditionRequest]
    exit_conditions: list[ConditionRequest] = []
    position_sizing: PositionSizingRequest
    risk_controls: RiskControlsRequest
    asset_types: list[str] = ["stock", "etf"]
    sessions: list[str] = ["regular"]
    backtest_assumptions: dict = {}


class StrategyResponse(BaseModel):
    id: str
    name: str
    version: int
    symbols: list[str]
    timeframe: str
    entry_conditions: list[ConditionRequest]
    exit_conditions: list[ConditionRequest]
    position_sizing: PositionSizingRequest
    risk_controls: RiskControlsRequest
    asset_types: list[str]
    sessions: list[str]
    backtest_assumptions: dict
    status: str


# In-memory store for demo
_strategies: dict[str, TradingStrategy] = {}


def _to_response(s: TradingStrategy) -> StrategyResponse:
    return StrategyResponse(
        id=s.id,
        name=s.name,
        version=s.version,
        symbols=s.symbols,
        timeframe=s.timeframe,
        entry_conditions=[
            ConditionRequest(indicator=c.indicator, operator=c.operator, value=c.value)
            for c in s.entry_conditions
        ],
        exit_conditions=[
            ConditionRequest(indicator=c.indicator, operator=c.operator, value=c.value)
            for c in s.exit_conditions
        ],
        position_sizing=PositionSizingRequest(
            method=s.position_sizing.method,
            value=s.position_sizing.value,
            max_positions=s.position_sizing.max_positions,
        ),
        risk_controls=RiskControlsRequest(
            stop_loss_pct=s.risk_controls.stop_loss_pct,
            take_profit_pct=s.risk_controls.take_profit_pct,
            max_holding_bars=s.risk_controls.max_holding_bars,
            cooldown_bars=s.risk_controls.cooldown_bars,
        ),
        asset_types=s.asset_types,
        sessions=s.sessions,
        backtest_assumptions=s.backtest_assumptions,
        status=s.status.value,
    )


@router.get("", response_model=list[StrategyResponse])
async def list_strategies():
    # Include starter strategies + user-created
    all_strats = list(_strategies.values()) + starter_strategies()
    return [_to_response(s) for s in all_strats]


@router.get("/starters", response_model=list[StrategyResponse])
async def get_starters():
    return [_to_response(s) for s in starter_strategies()]


@router.get("/{strategy_id}", response_model=StrategyResponse)
async def get_strategy(strategy_id: str):
    if strategy_id in _strategies:
        return _to_response(_strategies[strategy_id])
    for s in starter_strategies():
        if s.id == strategy_id:
            return _to_response(s)
    raise HTTPException(404, "Strategy not found")


@router.post("", response_model=StrategyResponse, status_code=201)
async def create_strategy(req: StrategyCreate):
    s = TradingStrategy(
        id=str(uuid4()),
        name=req.name,
        version=1,
        symbols=req.symbols,
        timeframe=req.timeframe.value,
        entry_conditions=[
            StrategyCondition(c.indicator, c.operator, c.value) for c in req.entry_conditions
        ],
        exit_conditions=[
            StrategyCondition(c.indicator, c.operator, c.value) for c in req.exit_conditions
        ],
        position_sizing=PositionSizingRule(
            method=req.position_sizing.method,
            value=req.position_sizing.value,
            max_positions=req.position_sizing.max_positions,
        ),
        risk_controls=StrategyRiskControls(
            stop_loss_pct=req.risk_controls.stop_loss_pct,
            take_profit_pct=req.risk_controls.take_profit_pct,
            max_holding_bars=req.risk_controls.max_holding_bars,
            cooldown_bars=req.risk_controls.cooldown_bars,
        ),
        asset_types=req.asset_types,
        sessions=req.sessions,
        backtest_assumptions=req.backtest_assumptions,
        status=StrategyStatus.draft,
    )
    _strategies[s.id] = s
    return _to_response(s)


@router.post("/{strategy_id}/evaluate/{symbol}")
async def evaluate_strategy(
    strategy_id: str,
    symbol: str,
    days: int = 300,
    provider: MarketDataProvider = Depends(get_market_provider),
):
    # Get strategy
    strat = _strategies.get(strategy_id)
    if not strat:
        for s in starter_strategies():
            if s.id == strategy_id:
                strat = s
                break
    if not strat:
        raise HTTPException(404, "Strategy not found")

    end = datetime.now(timezone.utc)
    start = end - timedelta(days=days)
    bars = await provider.get_historical_bars(symbol.upper(), Timeframe(strat.timeframe), start, end)

    if len(bars) < 60:
        raise HTTPException(400, "Insufficient bars for evaluation")

    signal = evaluate_trading_strategy(strat, bars)
    if signal is None:
        return {"signal": None, "message": "No signal at last bar"}

    return {
        "signal": {
            "strategy_id": signal.strategy_id,
            "symbol": signal.symbol,
            "side": signal.side,
            "timestamp": signal.timestamp.isoformat(),
            "price": float(signal.price),
            "reason": signal.reason,
        }
    }
