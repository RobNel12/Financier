# Changelog

All notable changes to Financier are documented here.

## [0.1.0] - 2026-07-21

### Added
- **Core Architecture**: Four-layer separation (Market Data, Strategy/Signal, Risk/Policy, Execution)
- **Typed Models**: Pydantic v2 models for all financial entities (Asset, Quote, Order, Position, Strategy, etc.)
- **Provider Abstraction**: `MarketDataProvider` and `TradingProvider` interfaces with mock implementations
- **Technical Indicators**: SMA, EMA, RSI, MACD, Bollinger Bands, ATR, Volume MA, Relative Volume (pure Python, deterministic)
- **Strategy Engine**: 7 deterministic starter strategies + structured schema for custom strategies
- **Backtesting Engine**: Look-ahead safe, configurable slippage/fees, full metrics (Sharpe, Sortino, max DD, win rate, profit factor, monthly heatmap)
- **Risk Engine**: 15 pre-trade checks with human-readable rejection reasons, fail-closed behavior
- **Paper/Live Isolation**: Separate credentials, hosts, audit channels, confirmation flows
- **Alert System**: 18+ condition types, cooldown, quiet hours, severity, multi-channel delivery
- **Audit Trail**: Append-only JSONL with correlation IDs, secret redaction
- **FastAPI Application**: 8 routers, CORS, lifespan management, health checks
- **Demo Mode**: Runs fully without external credentials using seeded synthetic data
- **Docker Support**: Dockerfile + docker-compose.yml with Postgres + Redis
- **Test Suite**: 56 tests covering indicators, risk rules, alerts, backtest reproducibility, schemas

### Technical Details
- **Language**: Python 3.11+
- **Framework**: FastAPI 0.115+
- **Validation**: Pydantic v2
- **Async**: uvicorn, httpx, websockets
- **Testing**: pytest, pytest-asyncio
- **Code Quality**: ruff, mypy

### Documentation
- README.md: Quick start, environment variables, API endpoints, live trading gates
- docs/architecture.md: Layer diagram, data flows, extensibility guide
- docs/risk-policy.md: All 15 checks with rejection reasons
- docs/strategy-examples.md: 7 starter strategies + custom creation guide
- AGENTS.md: This handoff document for AI agents

### Security
- Server-side only API secrets
- Structured log redaction for keys/secrets/tokens
- Paper/Live environments fully isolated
- Live trading requires MFA + explicit confirmation phrase
- Kill switch fails closed
- Audit trail immutable (append-only)

### Known Limitations
- Real Alpaca WebSocket integration pending (currently mock)
- Postgres-backed audit store pending (currently JSONL)
- Redis-backed alert deduplication pending (currently in-memory)
- Multi-user auth not implemented (single-user demo)
- Sector exposure enforcement placeholder
- Options/futures not supported (equity/ETF/crypto only)