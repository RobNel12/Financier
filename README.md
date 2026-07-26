# Financier — Windows Financial Intelligence Workstation

A native Windows 10/11 trading workstation backed by a production-quality Python service for market data, technical analysis, strategy backtesting, risk management, and paper/live trading via Alpaca. The desktop shell uses the installed Microsoft Edge WebView2 runtime; the FastAPI service remains available for Docker and server deployments.

## Features

- **Market Data** — Quotes, snapshots, historical bars, asset search (Alpaca IEX/SIP + WebSocket, or demo mock)
- **Technical Indicators** — SMA, EMA, RSI, MACD, Bollinger Bands, ATR, Volume MA, Relative Volume (pure Python, deterministic)
- **Strategy Engine** — 7 starter strategies (MA crossover, RSI mean reversion, price/volume breakout, Bollinger reversion, trend follow, DCA) + custom strategy schema
- **Backtesting** — Look-ahead safe, configurable slippage/fees, full metrics (Sharpe, Sortino, max DD, win rate, profit factor, monthly heatmap)
- **Risk Engine** — Deterministic pre-trade checks with human-readable reasons; fail-closed on missing data
- **Paper/Live Isolation** — Separate credentials, hosts, audit channels, confirmation flows
- **Alerts** — Rule-based + AI-assisted (price, %, volume, RSI, MA cross, BB, portfolio DD, etc.) with cooldown/quiet hours
- **Audit Trail** — Append-only JSONL with correlation IDs (proposal → approval → order → fill)
- **Kill Switch** — One call pauses all strategies, cancels orders, blocks new ones
- **Demo Mode** — Runs fully without API keys using deterministic synthetic data

## Quick Start

### Windows one-command start

```powershell
Set-ExecutionPolicy -Scope Process Bypass
.\Start-Financier.ps1
```

The launcher prepares dependencies, builds the UI, and opens Financier in its own
native window. Its loopback engine starts automatically on an available port and
stops when the window closes. Mutable desktop data is stored in
`%LOCALAPPDATA%\Financier`. Atomic `trading-state.json` and `catalog-state.json`
snapshots preserve paper safety state plus custom strategy and alert definitions;
credentials and live authority are never stored in either snapshot.

Desktop runtime logs are written to `%LOCALAPPDATA%\Financier\financier.log`.
If startup fails before the engine is available, the complete traceback is saved
to `%LOCALAPPDATA%\Financier\startup-error.log`.

Source-checkout launches read the repository-root `.env`. A packaged
`Financier.exe` reads `%LOCALAPPDATA%\Financier\.env`, keeping configuration and
credentials out of Program Files and independent of the process working directory.
Copy `.env.template` there before launching the packaged app when custom settings or
paper credentials are needed; the file may be omitted for deterministic demo mode.

Prerequisites for source launches are Python 3.11+, `uv`, Node.js LTS, and the
Microsoft Edge WebView2 runtime included with current Windows 10/11 releases.

### Build the standalone Windows executable

```powershell
Set-ExecutionPolicy -Scope Process Bypass
.\scripts\Build-Windows.ps1
```

The packaged application is written to `dist\Financier.exe`. The build script
compiles `frontend/dist`, synchronizes the desktop dependency group, and runs
PyInstaller. Build it on Windows; the executable does not require Node.js at runtime.

### Download or build the Windows installer

The GitHub **Windows installer** workflow produces two self-contained artifacts:

- `Financier-Setup-<version>.exe` — a per-user installer with Start Menu and optional
  desktop shortcuts.
- `Financier.exe` — the portable single-file application.

Run the workflow manually from GitHub Actions for an artifact build. Pushing a `v*`
tag also publishes both files and `SHA256SUMS.txt` to a GitHub Release. The installer
does not contain `.env` or brokerage credentials. It installs a safe `.env.template`
under `%LOCALAPPDATA%\Financier`; the application starts in deterministic demo mode
until the user creates `%LOCALAPPDATA%\Financier\.env` with paper credentials.

The build is currently unsigned, so Windows SmartScreen may show an unknown-publisher
warning. Code signing should be added before distributing the installer broadly.

### Automatic desktop updates

The installed Windows app checks the repository's latest stable GitHub Release at
startup. When a newer semantic version is available, a banner and the Settings page
offer a one-click update. Installation always requires explicit confirmation.

Before handoff, Financier restricts downloads to the exact
`RobNel12/Financier` release path and verifies the installer against both
`SHA256SUMS.txt` and GitHub's asset digest. A separate supervisor copy runs from the
updates directory so it cannot lock the installed executable. It confirms it started
successfully, waits for the main application to exit, runs the installer, checks the
installer exit code, probes the installed executable for the exact expected version,
and only then restarts Financier. Failures are shown to the user and recorded in
`%LOCALAPPDATA%\Financier\updates\update.log`; the existing application is restarted
when recovery is possible. Configuration, trading state, logs, and audit data remain
under `%LOCALAPPDATA%\Financier`. Installer-managed Windows builds can install the
update; portable, browser/server, and source-development sessions cannot launch it.

### Server prerequisites
- Python 3.11+
- Docker + Docker Compose (for Postgres/Redis)
- Alpaca account (paper keys free at [alpaca.markets](https://alpaca.markets))

### 1. Clone & Configure
```bash
cd financier-dashboard
cp .env.template .env
# Edit .env with your Alpaca paper credentials (or leave blank for demo mode)
```

### 2. Run with Docker
```bash
docker-compose up --build
# API at http://localhost:8000
# Interactive docs at http://localhost:8000/docs
```

### 3. Run Locally (no Docker)
```bash
# Install deps
pip install -e ".[dev]"

# Start Postgres + Redis (or use Docker for just these)
docker-compose up -d postgres redis

# Run API
uvicorn financier.app:app --reload --port 8000
```

In a second terminal, start the web development UI:

```powershell
cd frontend
npm install
npm run dev
```

This web workflow remains supported for frontend development. The API is available at `http://localhost:8000`, the dashboard at
`http://localhost:5173`, and interactive API documentation at
`http://localhost:8000/docs`.

### Enable real-time market information safely

Financier uses Alpaca paper credentials for real-time market information while
keeping order execution in the paper environment. Copy `.env.template` to `.env`,
store the paper key and secret locally, and use these settings:

```dotenv
ALPACA_PAPER_API_KEY=your-paper-key
ALPACA_PAPER_API_SECRET=your-paper-secret
ALPACA_DATA_FEED=iex
DEMO_MODE=false
TRADING_MODE=paper
ENABLE_LIVE_TRADING=false
```

Do not paste brokerage credentials into chat, commit them to Git, or place them in
frontend environment files. `.env` is ignored by Git. Restart Financier after changing
the file, then verify `GET /api/v1/market/readiness` reports `ready` and
`GET /api/v1/market/stream/health` reports healthy stock/crypto feeds. [Alpaca's free
Basic plan](https://docs.alpaca.markets/us/v1.1/docs/about-market-data-api) supplies
real-time IEX equities data; it is not the consolidated SIP tape.

### Run the paper restart/reconnect drill

Milestone 1 includes an opt-in operational drill against a real Alpaca paper
account. It creates one $25 non-marketable BTC limit order, forces the production
trade-update stream to reconnect, restarts the application twice, verifies that the
broker order remains unique and visible through the API, and cancels it. It cannot
select the live host and is never run by the default test suite or CI.

With the paper-only settings above configured in `.env`, run:

```powershell
uv run financier-paper-smoke --confirm PLACE_ONE_REVERSIBLE_PAPER_ORDER
```

The budget is constrained to $25-$50 so the discounted limit order remains above
Alpaca's $10 minimum cost basis. Supported probe symbols are BTC and ETH. Audit
evidence is retained under `data/paper-smoke/<run-id>/`. If the command
reports that cleanup failed, inspect the displayed broker order ID in the Alpaca
paper dashboard before running it again.

## Environment Variables

| Variable | Default | Description |
|----------|---------|-------------|
| `ALPACA_PAPER_API_KEY` | `` | Paper trading key |
| `ALPACA_PAPER_API_SECRET` | `` | Paper trading secret |
| `ALPACA_LIVE_API_KEY` | `` | Live trading key |
| `ALPACA_LIVE_API_SECRET` | `` | Live trading secret |
| `ALPACA_DATA_FEED` | `iex` | `iex` or `sip` |
| `TRADING_MODE` | `paper` | `analysis`, `paper`, `live` |
| `ENABLE_LIVE_TRADING` | `false` | Hard gate for live |
| `REQUIRE_TRADE_APPROVAL` | `true` | Require manual approval |
| `DEMO_MODE` | `true` | Use mock data (no creds needed) |
| `MOCK_SEED` | `42` | Deterministic mock data seed |
| `MARKET_DATA_WATCHLIST_SYMBOLS` | `SPY,QQQ,DIA,BTC,GLD` | Long-lived real-time watchlist demand |
| `DATABASE_URL` | `postgresql+psycopg://...` | Postgres DSN |
| `REDIS_URL` | `redis://localhost:6379/0` | Redis DSN |
| `PERSIST_LOCAL_STATE` | `true` | Atomically retain local trading state across restarts |
| `APP_ENV` | `development` | `development`, `staging`, `production` |
| `SECRET_KEY` | `change-me` | **Rotate in production** |

## API Endpoints

### Market Data
```
GET  /api/v1/market/quote/{symbol}
GET  /api/v1/market/snapshot/{symbol}
GET  /api/v1/market/bars/{symbol}?timeframe=1D&days=365
GET  /api/v1/market/search?q=AAPL
GET  /api/v1/market/overview
GET  /api/v1/market/readiness
GET  /api/v1/market/stream/health
WS   /api/v1/market/stream?symbols=SPY,QQQ,BTC,AAPL,NVDA
```

### Indicators
```
GET  /api/v1/indicators/{symbol}?timeframe=1D&days=200&indicators=sma_20,rsi_14,macd
```

### Strategies
```
GET    /api/v1/strategies
GET    /api/v1/strategies/starters
POST   /api/v1/strategies
GET    /api/v1/strategies/{id}
POST   /api/v1/strategies/{id}/evaluate/{symbol}
```

### Backtesting
```
POST   /api/v1/backtest
  body: {strategy_id, symbol, timeframe, start_date?, end_date?, initial_cash, slippage_bps, fee_bps}
```

### Risk
```
GET    /api/v1/risk/policy
POST   /api/v1/risk/policy
POST   /api/v1/risk/check
  body: {symbol, side, order_type, qty?, notional?, limit_price?, stop_price?, environment}
```

### Alerts
```
GET    /api/v1/alerts
POST   /api/v1/alerts
GET    /api/v1/alerts/{id}
DELETE /api/v1/alerts/{id}
POST   /api/v1/alerts/{id}/test
```

### Trading
```
GET    /api/v1/trading/account
GET    /api/v1/trading/positions
GET    /api/v1/trading/orders
POST   /api/v1/trading/order
DELETE /api/v1/trading/order/{id}
POST   /api/v1/trading/close/{symbol}
GET    /api/v1/trading/mode
POST   /api/v1/trading/mode/kill?reason=...
POST   /api/v1/trading/mode/kill/clear
POST   /api/v1/trading/mode/set/{mode}
POST   /api/v1/trading/mode/live/activate
  body: {confirmation_phrase: "I_UNDERSTAND_LIVE_RISK"}
POST   /api/v1/trading/paper/test/passed
```

### Audit
```
GET  /api/v1/audit?category=risk&limit=100
GET  /api/v1/audit/export?since=2024-01-01
GET  /api/v1/audit/categories
```

## Live Trading Activation Flow

**Never automatic.** All gates must pass:

1. Set `ENABLE_LIVE_TRADING=true` and configure live credentials
2. Complete at least one successful paper trade (`POST /trading/paper/test/passed`)
3. Configure risk limits (`POST /risk/policy`)
4. Call `POST /trading/mode/live/activate` with `confirmation_phrase: "I_UNDERSTAND_LIVE_RISK"`
5. UI shows persistent **"LIVE TRADING ACTIVE"** banner on every trading screen

## Project Structure

```
financier-dashboard/
├── Dockerfile
├── docker-compose.yml
├── pyproject.toml
├── .env.template
├── .gitignore
├── README.md
├── docs/
│   ├── architecture.md
│   ├── risk-policy.md
│   └── strategy-examples.md
├── financier/
│   ├── __init__.py
│   ├── config.py           # Settings from env
│   ├── logging.py          # Structured logging + secret redaction
│   ├── models.py           # Pydantic models (Asset, Quote, Order, etc.)
│   ├── market/
│   │   └── __init__.py     # MarketDataProvider, MockProvider
│   ├── indicators.py       # Pure indicator functions
│   ├── strategies.py       # TradingStrategy + 7 starters + evaluator
│   ├── backtest.py         # Look-ahead-safe backtest engine
│   ├── risk.py             # RiskPolicy + evaluate_order()
│   ├── alerts.py           # AlertRule + evaluator
│   ├── trading.py          # TradingEngine, OrderPipeline, mode gates
│   ├── audit.py            # AuditStore + emitters
│   ├── app.py              # FastAPI factory + lifespan
│   └── api/
│       ├── __init__.py
│       ├── market.py
│       ├── indicators.py
│       ├── strategies.py
│       ├── backtest.py
│       ├── risk.py
│       ├── alerts.py
│       ├── trading.py
│       └── audit.py
└── tests/
    ├── test_indicators.py
    ├── test_risk.py
    ├── test_backtest.py
    ├── test_alerts.py
    └── test_schemas.py
```

## Testing

```bash
# All tests (151 tests)
uv run pytest tests -q

# Specific module
pytest tests/test_indicators.py -v

# With coverage
pytest --cov=financier --cov-report=term-missing
```

**Never** run tests against live brokerage accounts. Integration tests use demo
providers or in-process HTTP mock transports.

## Risk Policy Reference

See [`docs/risk-policy.md`](docs/risk-policy.md) for the full `RiskPolicy` schema and each check's behavior.

## Strategy Examples

See [`docs/strategy-examples.md`](docs/strategy-examples.md) for the 7 starter strategies and custom strategy creation guide.

## Architecture

See [`docs/architecture.md`](docs/architecture.md) for layer diagram, data flows, and extensibility points.

## Security

- All API secrets server-side only
- Structured log redaction for `key`, `secret`, `token`, `password`
- Paper/Live environments fully isolated (different hosts, creds, audit channels)
- Live trading requires MFA + explicit confirmation phrase
- Kill switch fails closed
- Audit trail immutable (append-only JSONL; prod uses DB with triggers)
- Desktop launches use a cryptographically random per-launch token for every API
  and WebSocket request; `/health` alone remains unauthenticated for startup probing
- The desktop server binds only to `127.0.0.1`, uses an ephemeral port, and removes
  its bootstrap token from the visible URL after the UI captures it

## License

MIT
