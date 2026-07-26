"""Market data API endpoints."""

import asyncio
from datetime import UTC, datetime, timedelta

from fastapi import APIRouter, Depends, Query, Request, WebSocket, WebSocketDisconnect
from pydantic import BaseModel

from ..config import get_settings
from ..market import MarketDataProvider
from ..market.stream import MarketStreamManager, UpstreamSnapshotSession
from ..models import MarketSnapshot, Timeframe

router = APIRouter()


def get_market_provider(request: Request) -> MarketDataProvider:
    return request.app.state.market_provider


def get_market_stream_managers(request: Request) -> dict[str, MarketStreamManager]:
    return request.app.state.market_stream_managers


class QuoteResponse(BaseModel):
    symbol: str
    bid: float
    ask: float
    bid_size: float
    ask_size: float
    mid: float
    spread: float
    timestamp: str
    source: str
    age_seconds: int
    stale_after_seconds: int
    is_stale: bool


class SnapshotResponse(BaseModel):
    symbol: str
    last_price: float
    prev_close: float
    change: float
    change_pct: float
    day_high: float
    day_low: float
    volume: float
    timestamp: str
    source: str
    feed_label: str
    stale_after_seconds: int


class BarResponse(BaseModel):
    timestamp: str
    open: float
    high: float
    low: float
    close: float
    volume: float


class AssetResponse(BaseModel):
    symbol: str
    name: str
    asset_class: str
    exchange: str
    tradable: bool
    fractionable: bool
    proxy_for: str | None = None


class SearchResponse(BaseModel):
    query: str
    results: list[AssetResponse]


@router.get("/quote/{symbol}", response_model=QuoteResponse)
async def get_quote(symbol: str, provider: MarketDataProvider = Depends(get_market_provider)):
    settings = get_settings()
    q = await provider.get_quote(symbol.upper())
    age_seconds = max(0, int((datetime.now(UTC) - q.timestamp.astimezone(UTC)).total_seconds()))
    return QuoteResponse(
        symbol=q.symbol,
        bid=float(q.bid),
        ask=float(q.ask),
        bid_size=float(q.bid_size),
        ask_size=float(q.ask_size),
        mid=float(q.mid),
        spread=float(q.spread),
        timestamp=q.timestamp.isoformat(),
        source=q.source,
        age_seconds=age_seconds,
        stale_after_seconds=settings.quote_stale_after_seconds,
        is_stale=age_seconds > settings.quote_stale_after_seconds,
    )


@router.get("/snapshot/{symbol}", response_model=SnapshotResponse)
async def get_snapshot(symbol: str, provider: MarketDataProvider = Depends(get_market_provider)):
    settings = get_settings()
    snap = await provider.get_snapshot(symbol.upper())
    return SnapshotResponse(
        symbol=snap.symbol,
        last_price=float(snap.last_price),
        prev_close=float(snap.prev_close),
        change=float(snap.change),
        change_pct=float(snap.change_pct),
        day_high=float(snap.day_high),
        day_low=float(snap.day_low),
        volume=float(snap.volume),
        timestamp=snap.timestamp.isoformat(),
        source=snap.source,
        feed_label=settings.feed_label(),
        stale_after_seconds=settings.quote_stale_after_seconds,
    )


@router.get("/bars/{symbol}", response_model=list[BarResponse])
async def get_bars(
    symbol: str,
    timeframe: Timeframe = Timeframe.DAY_1,
    days: int = Query(365, ge=1, le=2500),
    provider: MarketDataProvider = Depends(get_market_provider),
):
    end = datetime.now(UTC)
    start = end - timedelta(days=days)
    bars = await provider.get_historical_bars(symbol.upper(), timeframe, start, end)
    return [
        BarResponse(
            timestamp=b.timestamp.isoformat(),
            open=float(b.open),
            high=float(b.high),
            low=float(b.low),
            close=float(b.close),
            volume=float(b.volume),
        )
        for b in bars
    ]


@router.get("/search", response_model=SearchResponse)
async def search_assets(
    q: str = Query(..., min_length=1),
    provider: MarketDataProvider = Depends(get_market_provider),
):
    assets = await provider.search_assets(q)
    return SearchResponse(
        query=q,
        results=[
            AssetResponse(
                symbol=a.symbol,
                name=a.name,
                asset_class=a.asset_class.value,
                exchange=a.exchange,
                tradable=a.tradable,
                fractionable=a.fractionable,
                proxy_for=a.proxy_for,
            )
            for a in assets
        ],
    )


@router.get("/overview")
async def market_overview(provider: MarketDataProvider = Depends(get_market_provider)):
    """Summary cards for major indices/proxies."""
    symbols = ["SPY", "QQQ", "DIA", "BTC", "GLD"]
    results = []
    for sym in symbols:
        try:
            snap = await provider.get_snapshot(sym)
            results.append(SnapshotResponse(
                symbol=snap.symbol,
                last_price=float(snap.last_price),
                prev_close=float(snap.prev_close),
                change=float(snap.change),
                change_pct=float(snap.change_pct),
                day_high=float(snap.day_high),
                day_low=float(snap.day_low),
                volume=float(snap.volume),
                timestamp=snap.timestamp.isoformat(),
                source=snap.source,
                feed_label=get_settings().feed_label(),
                stale_after_seconds=get_settings().quote_stale_after_seconds,
            ))
        except Exception:
            pass
    return {"symbols": results}


@router.get("/readiness")
async def market_data_readiness(request: Request):
    """Report whether real-time data can be enabled without exposing credentials."""
    settings = get_settings()
    missing = []
    if not settings.alpaca_paper_api_key:
        missing.append("ALPACA_PAPER_API_KEY")
    if not settings.alpaca_paper_api_secret:
        missing.append("ALPACA_PAPER_API_SECRET")
    if settings.demo_mode:
        status = "configuration_required" if missing else "simulated"
        stream_status = "simulated"
    else:
        health = await market_stream_health(request)
        stream_status = health["status"]
        status = "ready" if stream_status == "ok" else "connecting"
    return {
        "status": status,
        "market_data": {
            "mode": "simulated" if settings.demo_mode else "realtime",
            "provider": "mock" if settings.demo_mode else "alpaca",
            "feed": settings.alpaca_data_feed,
            "feed_label": settings.feed_label(),
            "credentials_configured": settings.paper_host_configured,
            "stream_status": stream_status,
        },
        "execution": {
            "mode": settings.trading_mode,
            "live_enabled": settings.enable_live_trading,
        },
        "requirements": missing,
        "activation": {
            "demo_mode": False,
            "trading_mode": "paper",
            "enable_live_trading": False,
        },
    }


@router.get("/stream/health")
async def market_stream_health(request: Request):
    settings = get_settings()
    if settings.demo_mode:
        return {"mode": "demo", "status": "simulated", "feeds": {}}
    now = datetime.now(UTC)
    feeds = {}
    for name, manager in get_market_stream_managers(request).items():
        health = manager.health
        observed_at = health.last_message_at or health.connected_at
        stale = bool(
            health.active_symbols
            and (
                observed_at is None
                or (now - observed_at).total_seconds() > settings.quote_stale_after_seconds
            )
        )
        feeds[name] = {
            "status": health.status,
            "active_symbols": list(health.active_symbols),
            "connected_at": health.connected_at.isoformat() if health.connected_at else None,
            "last_message_at": (
                health.last_message_at.isoformat() if health.last_message_at else None
            ),
            "last_heartbeat_at": (
                health.last_heartbeat_at.isoformat() if health.last_heartbeat_at else None
            ),
            "reconnect_count": health.reconnect_count,
            "dropped_events": health.dropped_events,
            "last_error": health.last_error,
            "stale": stale,
        }
    degraded = any(
        feed["stale"]
        or bool(feed["active_symbols"] and feed["status"] != "connected")
        for feed in feeds.values()
    )
    status = "degraded" if degraded else "ok"
    demand = request.app.state.stream_demand.health
    return {
        "mode": "alpaca",
        "status": status,
        "feeds": feeds,
        "demand": {
            "positions": list(demand.positions),
            "alerts": list(demand.alerts),
            "watchlist": list(demand.watchlist),
        },
    }


@router.websocket("/stream")
async def stream_market(websocket: WebSocket):
    """Stream normalized snapshots without opening a broker socket per browser."""
    await websocket.accept()
    settings = get_settings()
    raw_symbols = websocket.query_params.get("symbols", "SPY,QQQ,BTC,AAPL,NVDA")
    symbols = list(
        dict.fromkeys(s.strip().upper() for s in raw_symbols.split(",") if s.strip())
    )[: settings.market_data_stream_symbol_limit]
    provider = websocket.app.state.market_provider
    try:
        if settings.demo_mode:
            await _stream_demo_snapshots(websocket, provider, symbols)
        else:
            await _stream_upstream_snapshots(
                websocket,
                provider,
                websocket.app.state.market_stream_managers,
                symbols,
                stale_after_seconds=settings.quote_stale_after_seconds,
            )
    except (WebSocketDisconnect, RuntimeError):
        return


async def _stream_demo_snapshots(
    websocket: WebSocket, provider: MarketDataProvider, symbols: list[str]
) -> None:
    sequence = 0
    while True:
        for symbol in symbols:
            snapshot = await provider.get_snapshot(symbol)
            sequence += 1
            await websocket.send_json(_snapshot_event(sequence, snapshot))
        try:
            message = await asyncio.wait_for(websocket.receive(), timeout=1)
        except TimeoutError:
            continue
        if message["type"] == "websocket.disconnect":
            return


async def _stream_upstream_snapshots(
    websocket: WebSocket,
    provider: MarketDataProvider,
    managers: dict[str, MarketStreamManager],
    symbols: list[str],
    *,
    stale_after_seconds: int,
) -> None:
    session = UpstreamSnapshotSession(
        provider=provider,
        managers=managers,
        symbols=symbols,
    )
    try:
        for item in await session.start():
            await websocket.send_json(_snapshot_event(item.sequence, item.snapshot))
        last_status_state = "connecting"
        await websocket.send_json(
            _stream_status_event(last_status_state, _active_feed_statuses(managers))
        )
        while True:
            try:
                item = await asyncio.wait_for(
                    session.next_snapshot(), timeout=stale_after_seconds
                )
            except TimeoutError:
                health = _active_feed_statuses(managers)
                state = (
                    "stale"
                    if health and all(status == "connected" for status in health.values())
                    else "reconnecting"
                )
                if state != last_status_state:
                    await websocket.send_json(_stream_status_event(state, health))
                    last_status_state = state
                continue
            if last_status_state != "connected":
                await websocket.send_json(
                    _stream_status_event("connected", _active_feed_statuses(managers))
                )
                last_status_state = "connected"
            await websocket.send_json(_snapshot_event(item.sequence, item.snapshot))
    finally:
        await session.close()


def _active_feed_statuses(
    managers: dict[str, MarketStreamManager],
) -> dict[str, str]:
    return {
        name: manager.health.status
        for name, manager in managers.items()
        if manager.health.active_symbols
    }


def _stream_status_event(state: str, feeds: dict[str, str]) -> dict:
    return {
        "kind": "status",
        "timestamp": datetime.now(UTC).isoformat(),
        "payload": {"state": state, "feeds": feeds},
    }


def _snapshot_event(sequence: int, snapshot: MarketSnapshot) -> dict:
    return {
        "kind": "snapshot",
        "symbol": snapshot.symbol,
        "sequence": sequence,
        "timestamp": snapshot.timestamp.isoformat(),
        "payload": {
            "last_price": float(snapshot.last_price),
            "prev_close": float(snapshot.prev_close),
            "change": float(snapshot.change),
            "change_pct": float(snapshot.change_pct),
            "day_high": float(snapshot.day_high),
            "day_low": float(snapshot.day_low),
            "volume": float(snapshot.volume),
            "source": snapshot.source,
        },
    }
