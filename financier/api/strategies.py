"""App-scoped strategy catalog endpoints."""

from datetime import UTC, datetime, timedelta
from typing import Annotated, Literal
from uuid import uuid4

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field, field_validator, model_validator

from ..audit import emit
from ..catalog import CatalogStateError, CatalogStore
from ..market import MarketDataProvider
from ..models import Timeframe
from ..strategies import (
    PositionSizingRule,
    StrategyCondition,
    StrategyRiskControls,
    StrategyStatus,
    TradingStrategy,
    starter_strategies,
)
from ..strategies import (
    evaluate as evaluate_trading_strategy,
)

router = APIRouter()


def get_market_provider(request: Request) -> MarketDataProvider:
    return request.app.state.market_provider


def get_catalog_store(request: Request) -> CatalogStore:
    return request.app.state.catalog_store


class ConditionRequest(BaseModel):
    indicator: Literal[
        "sma_20",
        "sma_50",
        "ema_12",
        "ema_26",
        "rsi_14",
        "rvol_20",
        "close",
        "bb_lower_20",
        "bb_upper_20",
        "high_20_prev",
        "low_20_prev",
    ]
    operator: Literal["crosses_above", "crosses_below", "above", "below"]
    value: float | str

    @model_validator(mode="after")
    def supported_target(self):
        if isinstance(self.value, str) and self.value not in {
            "sma_20",
            "sma_50",
            "ema_12",
            "ema_26",
            "rsi_14",
            "rvol_20",
            "close",
            "bb_lower_20",
            "bb_upper_20",
            "high_20_prev",
            "low_20_prev",
        }:
            raise ValueError("condition target must be a supported indicator")
        return self


class PositionSizingRequest(BaseModel):
    method: Literal["fixed_notional", "percent_equity", "fixed_shares"]
    value: float = Field(gt=0)
    max_positions: int = Field(default=5, ge=1)


class RiskControlsRequest(BaseModel):
    stop_loss_pct: float | None = Field(default=None, gt=0)
    take_profit_pct: float | None = Field(default=None, gt=0)
    max_holding_bars: int | None = Field(default=None, ge=1)
    cooldown_bars: int = Field(default=5, ge=0)


class StrategyCreate(BaseModel):
    name: str = Field(min_length=1, max_length=160)
    symbols: list[str] = Field(min_length=1)
    timeframe: Timeframe = Timeframe.DAY_1
    entry_conditions: list[ConditionRequest] = Field(min_length=1)
    exit_conditions: list[ConditionRequest] = Field(default_factory=list)
    position_sizing: PositionSizingRequest
    risk_controls: RiskControlsRequest
    asset_types: list[str] = Field(default_factory=lambda: ["stock", "etf"])
    sessions: list[str] = Field(default_factory=lambda: ["regular"])
    backtest_assumptions: dict = Field(default_factory=dict)

    @field_validator("symbols")
    @classmethod
    def valid_symbols(cls, values: list[str]) -> list[str]:
        normalized = [value.strip().upper() for value in values]
        if any(not value for value in normalized):
            raise ValueError("symbols must not be empty")
        return normalized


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


def find_strategy(store: CatalogStore, strategy_id: str) -> TradingStrategy | None:
    strategy = store.get_strategy(strategy_id)
    if strategy is not None:
        return strategy
    return next(
        (item for item in starter_strategies() if item.id == strategy_id),
        None,
    )


@router.get("", response_model=list[StrategyResponse])
async def list_strategies(request: Request):
    # Include starter strategies + user-created
    all_strats = get_catalog_store(request).list_strategies() + starter_strategies()
    return [_to_response(s) for s in all_strats]


@router.get("/starters", response_model=list[StrategyResponse])
async def get_starters():
    return [_to_response(s) for s in starter_strategies()]


@router.get("/{strategy_id}", response_model=StrategyResponse)
async def get_strategy(strategy_id: str, request: Request):
    strategy = find_strategy(get_catalog_store(request), strategy_id)
    if strategy is None:
        raise HTTPException(404, "Strategy not found")
    return _to_response(strategy)


@router.post("", response_model=StrategyResponse, status_code=201)
async def create_strategy(req: StrategyCreate, request: Request):
    s = TradingStrategy(
        id=str(uuid4()),
        name=req.name,
        version=1,
        symbols=[symbol.strip().upper() for symbol in req.symbols],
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
    try:
        get_catalog_store(request).add_strategy(s)
    except CatalogStateError as exc:
        raise HTTPException(503, "Strategy catalog update failed") from exc
    emit(
        request.app.state.audit_store,
        category="strategy",
        action="created",
        actor="desktop_user",
        payload={"strategy_id": s.id, "version": s.version, "status": s.status.value},
        environment="paper",
    )
    return _to_response(s)


@router.delete("/{strategy_id}")
async def delete_strategy(strategy_id: str, request: Request):
    store = get_catalog_store(request)
    if any(item.id == strategy_id for item in starter_strategies()):
        raise HTTPException(409, "Built-in starter strategies cannot be deleted")
    try:
        deleted = store.delete_strategy(strategy_id)
    except CatalogStateError as exc:
        raise HTTPException(503, "Strategy catalog update failed") from exc
    if not deleted:
        raise HTTPException(404, "Strategy not found")
    emit(
        request.app.state.audit_store,
        category="strategy",
        action="deleted",
        actor="desktop_user",
        payload={"strategy_id": strategy_id},
        environment="paper",
    )
    return {"status": "deleted"}


@router.post("/{strategy_id}/evaluate/{symbol}")
async def evaluate_strategy(
    strategy_id: str,
    symbol: str,
    request: Request,
    provider: Annotated[MarketDataProvider, Depends(get_market_provider)],
    days: int = 300,
):
    strat = find_strategy(get_catalog_store(request), strategy_id)
    if not strat:
        raise HTTPException(404, "Strategy not found")

    end = datetime.now(UTC)
    start = end - timedelta(days=days)
    bars = await provider.get_historical_bars(
        symbol.upper(),
        Timeframe(strat.timeframe),
        start,
        end,
    )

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
