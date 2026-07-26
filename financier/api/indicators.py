"""Indicators API endpoints."""

from datetime import datetime, timezone, timedelta
from typing import Optional

from fastapi import APIRouter, Depends, Query, Request
from pydantic import BaseModel

from ..indicators import calculate_indicators
from ..market import MarketDataProvider
from ..models import PriceBar, Timeframe
from ..config import get_settings

router = APIRouter()


def get_market_provider(request: Request) -> MarketDataProvider:
    return request.app.state.market_provider


class IndicatorPoint(BaseModel):
    timestamp: str
    value: Optional[float] = None


class IndicatorSeries(BaseModel):
    name: str
    points: list[IndicatorPoint]


@router.get("/{symbol}", response_model=list[IndicatorSeries])
async def get_indicators(
    symbol: str,
    timeframe: Timeframe = Timeframe.DAY_1,
    days: int = Query(200, ge=50, le=2500),
    indicators: Optional[str] = Query(None, description="Comma-separated: sma_20,sma_50,ema_12,ema_26,rsi_14,bb_upper_20,bb_middle_20,bb_lower_20,macd,macd_signal,macd_hist,vol_ma_20,rvol_20,atr_14"),
    provider: MarketDataProvider = Depends(get_market_provider),
):
    end = datetime.now(timezone.utc)
    start = end - timedelta(days=days)
    bars = await provider.get_historical_bars(symbol.upper(), timeframe, start, end)

    if not bars:
        return []

    chosen = indicators.split(",") if indicators else None
    result = calculate_indicators(bars, chosen)

    return [
        IndicatorSeries(
            name=name,
            points=[IndicatorPoint(timestamp=p.timestamp.isoformat(), value=p.value) for p in series],
        )
        for name, series in result.items()
    ]
