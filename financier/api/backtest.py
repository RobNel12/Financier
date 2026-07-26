"""Backtesting API endpoints."""

from datetime import UTC, datetime, timedelta
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel

from ..backtest import BacktestConfig, run_backtest
from ..catalog import CatalogStore
from ..market import MarketDataProvider
from ..models import Timeframe
from ..strategies import starter_strategies

router = APIRouter()


def get_market_provider(request: Request) -> MarketDataProvider:
    return request.app.state.market_provider


class BacktestRequest(BaseModel):
    strategy_id: str
    symbol: str
    timeframe: Timeframe = Timeframe.DAY_1
    start_date: str | None = None  # ISO date
    end_date: str | None = None
    initial_cash: float = 100_000
    slippage_bps: float = 5.0
    fee_bps: float = 1.0


class BacktestMetrics(BaseModel):
    total_return: float
    annualized_return: float
    benchmark_return: float
    max_drawdown: float
    sharpe_ratio: float
    sortino_ratio: float
    win_rate: float
    profit_factor: float
    avg_trade: float
    exposure: float
    turnover: float
    num_trades: int
    final_equity: float


class BacktestResponse(BaseModel):
    id: str
    strategy_id: str
    strategy_version: int
    symbol: str
    started_at: str
    ended_at: str
    config: dict
    equity_curve: list[dict]
    drawdown_curve: list[dict]
    monthly_returns: dict[str, float]
    fills: list[dict]
    metrics: BacktestMetrics
    warning: str


@router.post("", response_model=BacktestResponse, status_code=201)
async def run_backtest_endpoint(
    req: BacktestRequest,
    request: Request,
    provider: Annotated[MarketDataProvider, Depends(get_market_provider)],
):
    catalog: CatalogStore = request.app.state.catalog_store
    strategy = catalog.get_strategy(req.strategy_id)
    if strategy is None:
        strategy = next(
            (item for item in starter_strategies() if item.id == req.strategy_id),
            None,
        )
    if not strategy:
        raise HTTPException(404, "Strategy not found")

    end = (
        datetime.fromisoformat(req.end_date.replace("Z", "+00:00"))
        if req.end_date
        else datetime.now(UTC)
    )
    start = (
        datetime.fromisoformat(req.start_date.replace("Z", "+00:00"))
        if req.start_date
        else end - timedelta(days=365)
    )

    bars = await provider.get_historical_bars(req.symbol.upper(), req.timeframe, start, end)
    if len(bars) < 60:
        raise HTTPException(400, "Need at least 60 bars for backtest")

    cfg = BacktestConfig(
        initial_cash=req.initial_cash,
        slippage_bps=req.slippage_bps,
        fee_bps=req.fee_bps,
    )

    result = run_backtest(strategy, req.symbol.upper(), bars, cfg)

    return BacktestResponse(
        id=result.id,
        strategy_id=result.strategy_id,
        strategy_version=result.strategy_version,
        symbol=result.symbol,
        started_at=result.started_at.isoformat(),
        ended_at=result.ended_at.isoformat(),
        config={
            "initial_cash": cfg.initial_cash,
            "slippage_bps": cfg.slippage_bps,
            "fee_bps": cfg.fee_bps,
        },
        equity_curve=[{"timestamp": t.isoformat(), "equity": v} for t, v in result.equity_curve],
        drawdown_curve=[
            {"timestamp": t.isoformat(), "drawdown": v}
            for t, v in result.drawdown_curve
        ],
        monthly_returns=result.monthly_returns,
        fills=[{
            "timestamp": f.timestamp.isoformat(),
            "symbol": f.symbol,
            "side": f.side,
            "qty": f.qty,
            "price": f.price,
            "cost": f.cost,
        } for f in result.fills],
        metrics=BacktestMetrics(**result.metrics.__dict__),
        warning=result.warning,
    )
