"""FastAPI application factory and main entry point."""

from __future__ import annotations

import hmac
import json
from contextlib import asynccontextmanager
from pathlib import Path
from urllib.parse import parse_qs

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles
from starlette.types import ASGIApp, Receive, Scope, Send

from . import __version__
from .alerts import make_samples
from .audit import AuditStore
from .catalog import CatalogStore, JsonCatalogRepository, NullCatalogRepository
from .config import Settings, get_settings
from .logging import configure_logging, get_logger
from .market import get_demo_market_provider, get_demo_trading_provider
from .market.alpaca import AlpacaMarketDataProvider, AlpacaTradingProvider, ProviderAPIError
from .market.demand import StreamDemandCoordinator
from .market.stream import AlpacaStreamConnector, MarketStreamManager
from .persistence import JsonTradingStateRepository, NullTradingStateRepository
from .trade_updates import (
    AlpacaTradeUpdateConnector,
    BrokerReconciliationService,
    TradeUpdateStreamManager,
)
from .trading import TradingConfig, TradingEngine, set_engine
from .updater import UpdateService

log = get_logger(__name__)


class DesktopSessionMiddleware:
    """Require the per-launch desktop token for every API HTTP/WS request."""

    def __init__(self, app: ASGIApp, token: str) -> None:
        self.app = app
        self.token = token

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] not in {"http", "websocket"} or not scope.get("path", "").startswith(
            "/api/v1"
        ):
            await self.app(scope, receive, send)
            return

        supplied = self._token_from_scope(scope)
        if supplied and hmac.compare_digest(supplied, self.token):
            await self.app(scope, receive, send)
            return

        if scope["type"] == "websocket":
            await send(
                {
                    "type": "websocket.close",
                    "code": 1008,
                    "reason": "Invalid desktop session",
                }
            )
            return

        body = json.dumps({"detail": "Invalid desktop session"}).encode("utf-8")
        await send(
            {
                "type": "http.response.start",
                "status": 401,
                "headers": [
                    (b"content-type", b"application/json"),
                    (b"content-length", str(len(body)).encode("ascii")),
                    (b"cache-control", b"no-store"),
                ],
            }
        )
        await send({"type": "http.response.body", "body": body})

    @staticmethod
    def _token_from_scope(scope: Scope) -> str | None:
        if scope["type"] == "websocket":
            values = parse_qs(scope.get("query_string", b"").decode("ascii", "ignore")).get(
                "desktop_token"
            )
            return values[0] if values else None
        headers = {key.lower(): value for key, value in scope.get("headers", [])}
        raw = headers.get(b"x-financier-session")
        return raw.decode("ascii", "ignore") if raw else None


def create_market_stream_managers(settings: Settings) -> dict[str, MarketStreamManager]:
    """Build one lazy upstream connection manager for each Alpaca data endpoint."""
    common = {
        "api_key": settings.alpaca_paper_api_key,
        "api_secret": settings.alpaca_paper_api_secret,
        "stream_host": settings.alpaca_stream_host,
    }
    return {
        "stock": MarketStreamManager(
            AlpacaStreamConnector(endpoint=f"v2/{settings.alpaca_data_feed}", **common),
            symbol_limit=settings.market_data_stream_symbol_limit,
        ),
        "crypto": MarketStreamManager(
            AlpacaStreamConnector(endpoint="v1beta3/crypto/us", **common),
            symbol_limit=settings.market_data_stream_symbol_limit,
        ),
    }


def create_trade_update_stream_manager(
    settings: Settings,
    reconciliation: BrokerReconciliationService,
) -> TradeUpdateStreamManager:
    """Build the paper-only broker stream used for order reconciliation."""
    connector = AlpacaTradeUpdateConnector(
        api_key=settings.alpaca_paper_api_key,
        api_secret=settings.alpaca_paper_api_secret,
        trading_host=settings.alpaca_paper_trading_host,
        environment="paper",
    )
    return TradeUpdateStreamManager(connector, reconciliation)


@asynccontextmanager
async def lifespan(app: FastAPI):
    # Startup
    settings = get_settings()
    if settings.trading_mode == "live" or settings.enable_live_trading:
        raise RuntimeError(
            "Live execution is unavailable until a separate live provider is implemented; "
            "use TRADING_MODE=paper and ENABLE_LIVE_TRADING=false for real-time data"
        )
    data_dir = Path(getattr(app.state, "data_dir", Path("./data")))
    data_dir.mkdir(parents=True, exist_ok=True)
    if app.state.desktop_mode and app.state.update_service is None:
        app.state.update_service = UpdateService(data_dir, __version__)
    configure_logging(
        settings.log_level,
        settings.app_env,
        log_path=data_dir / "financier.log" if app.state.desktop_mode else None,
    )

    # Initialize audit store
    audit_path = data_dir / "audit.log"
    app.state.audit_store = AuditStore(path=audit_path)
    app.state.trading_state_repository = (
        JsonTradingStateRepository(data_dir / "trading-state.json")
        if settings.persist_local_state
        else NullTradingStateRepository()
    )
    # Validate durable state before opening any upstream connection. Corrupt or
    # unsafe state stops startup rather than silently resetting risk controls.
    app.state.trading_state_repository.load()
    app.state.catalog_repository = (
        JsonCatalogRepository(data_dir / "catalog-state.json")
        if settings.persist_local_state
        else NullCatalogRepository()
    )
    app.state.catalog_store = CatalogStore(
        app.state.catalog_repository,
        seed_alerts=make_samples(),
    )

    # Providers are constructed once and shared by every API path. This keeps
    # account/order state consistent and prevents an execution path from using
    # a different broker instance than the read APIs.
    if settings.demo_mode:
        log.info("Starting in DEMO MODE", seed=settings.mock_seed)
        app.state.market_provider = get_demo_market_provider(seed=settings.mock_seed)
        app.state.trading_provider = get_demo_trading_provider()
        app.state.market_stream_managers = {}
        app.state.stream_demand = None
        app.state.broker_reconciliation = None
        app.state.trade_update_stream = None
    else:
        if not settings.paper_host_configured:
            raise RuntimeError("DEMO_MODE=false requires Alpaca paper credentials")
        log.info("Starting with Alpaca paper providers", feed=settings.alpaca_data_feed)
        app.state.market_provider = AlpacaMarketDataProvider(
            api_key=settings.alpaca_paper_api_key,
            api_secret=settings.alpaca_paper_api_secret,
            data_host=settings.alpaca_data_host,
            trading_host=settings.alpaca_paper_trading_host,
            feed=settings.alpaca_data_feed,
        )
        app.state.trading_provider = AlpacaTradingProvider(
            api_key=settings.alpaca_paper_api_key,
            api_secret=settings.alpaca_paper_api_secret,
            host=settings.alpaca_paper_trading_host,
            environment="paper",
        )
        app.state.market_stream_managers = create_market_stream_managers(settings)
        app.state.stream_demand = StreamDemandCoordinator(app.state.market_stream_managers)
        from .api.alerts import active_alert_symbols

        await app.state.stream_demand.update_watchlist(settings.watchlist_symbols())
        await app.state.stream_demand.update_alerts(
            active_alert_symbols(app.state.catalog_store.list_alerts())
        )
        for manager in app.state.market_stream_managers.values():
            await manager.start()
        app.state.broker_reconciliation = BrokerReconciliationService(
            app.state.trading_provider,
            app.state.audit_store,
            environment="paper",
            position_symbols_changed=app.state.stream_demand.update_positions,
        )
        await app.state.broker_reconciliation.reconcile(reason="application_startup")
        app.state.trade_update_stream = create_trade_update_stream_manager(
            settings, app.state.broker_reconciliation
        )
        await app.state.trade_update_stream.start()

    app.state.trading_engine = TradingEngine(
        market_provider=app.state.market_provider,
        trading_provider=app.state.trading_provider,
        config=TradingConfig(mode=settings.trading_mode),
        audit_store=app.state.audit_store,
        reconciliation=app.state.broker_reconciliation,
        state_repository=app.state.trading_state_repository,
    )
    set_engine(app.state.trading_engine)

    yield

    # Shutdown
    if app.state.trade_update_stream is not None:
        await app.state.trade_update_stream.close()
    if app.state.stream_demand is not None:
        await app.state.stream_demand.close()
    for manager in app.state.market_stream_managers.values():
        await manager.close()
    for provider_name in ("market_provider", "trading_provider"):
        provider = getattr(app.state, provider_name, None)
        close = getattr(provider, "aclose", None)
        if close:
            await close()
    log.info("Shutting down")


def create_app(
    *,
    desktop_mode: bool = False,
    desktop_token: str | None = None,
    data_dir: Path | None = None,
    static_dir: Path | None = None,
    update_service: UpdateService | None = None,
) -> FastAPI:
    if desktop_mode and not desktop_token:
        raise ValueError("desktop_token is required in desktop mode")

    app = FastAPI(
        title="Financier API",
        description="Financial intelligence dashboard backend",
        version=__version__,
        lifespan=lifespan,
    )
    app.state.desktop_mode = desktop_mode
    app.state.data_dir = data_dir or Path("./data")
    app.state.update_service = update_service if desktop_mode else None

    @app.exception_handler(ProviderAPIError)
    async def provider_api_error_handler(_request, exc: ProviderAPIError):
        return JSONResponse(
            status_code=exc.status_code,
            content={
                "detail": {
                    "code": exc.code,
                    "message": str(exc),
                    "retryable": exc.retryable,
                }
            },
        )

    if desktop_token:
        app.add_middleware(DesktopSessionMiddleware, token=desktop_token)

    # CORS
    app.add_middleware(
        CORSMiddleware,
        allow_origins=[
            "http://localhost:3000",
            "http://127.0.0.1:3000",
            "http://localhost:5173",
            "http://127.0.0.1:5173",
        ],
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    # Import routers after app creation to avoid circular imports
    from .api import alerts, audit, backtest, indicators, market, risk, strategies, trading, updates

    app.include_router(market.router, prefix="/api/v1/market", tags=["market"])
    app.include_router(indicators.router, prefix="/api/v1/indicators", tags=["indicators"])
    app.include_router(strategies.router, prefix="/api/v1/strategies", tags=["strategies"])
    app.include_router(backtest.router, prefix="/api/v1/backtest", tags=["backtest"])
    app.include_router(risk.router, prefix="/api/v1/risk", tags=["risk"])
    app.include_router(alerts.router, prefix="/api/v1/alerts", tags=["alerts"])
    app.include_router(trading.router, prefix="/api/v1/trading", tags=["trading"])
    app.include_router(audit.router, prefix="/api/v1/audit", tags=["audit"])
    app.include_router(updates.router, prefix="/api/v1/updates", tags=["updates"])

    @app.get("/api/v1/runtime")
    async def runtime_status():
        settings = get_settings()
        return {
            "runtime": "desktop" if desktop_mode else "server",
            "version": __version__,
            "environment": settings.trading_mode,
            "demo_mode": settings.demo_mode,
        }

    @app.get("/health")
    async def health():
        return {"status": "ok", "mode": get_settings().trading_mode, "version": __version__}

    if static_dir is not None:
        index_path = static_dir / "index.html"
        if not index_path.is_file():
            raise FileNotFoundError(f"Built frontend was not found at {index_path}")
        app.mount("/", StaticFiles(directory=static_dir, html=True), name="desktop-frontend")

    return app


app = create_app()
