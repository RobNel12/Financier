# Financier — Agent Handoff Document

This document enables another AI agent to understand the project structure, design decisions, and continue development without re-discovering context.

## Project Overview

**Financier** is a production-quality financial intelligence dashboard backend built as a Python/FastAPI service. It provides market data, technical analysis, strategy backtesting, risk management, alerting, and paper/live trading via Alpaca — designed as the backend for a Next.js/React financial dashboard.

**Key Design Principles:**
- **Four-layer separation**: Market Data → Strategy/Signal → Risk/Policy → Execution
- **Deterministic core**: Indicators, strategies, risk, backtest are pure functions (no LLM arithmetic)
- **Paper/Live isolation**: Separate credentials, hosts, audit channels, confirmation flows
- **Fail-closed risk**: Missing quote/account/positions → order rejected with explicit reason
- **Demo-first**: Runs fully without external API keys using deterministic synthetic data
- **Audit trail**: Append-only JSONL with correlation IDs (proposal → approval → order → fill)

## Quick Start

```bash
cd D:/Vibe_Projects/financier-dashboard
cp .env.template .env
docker-compose up --build
# API: http://localhost:8000
# Docs: http://localhost:8000/docs
```

All tests pass in demo mode (no external credentials):
```bash
uv run pytest tests -q  # 144 tests pass
```

## Architecture

### Four Independent Layers

```
┌─────────────────────────────────────────────────────────────────┐
│                        API Layer (FastAPI)                       │
│  market | indicators | strategies | backtest | risk | alerts |  │
│         trading | audit                                          │
└─────────────────────────────────────────────────────────────────┘
                              │
        ┌─────────────────────┼─────────────────────┐
        ▼                     ▼                     ▼
┌───────────────┐    ┌─────────────────┐    ┌───────────────┐
│  Market Data  │    │  Strategy &     │    │   Risk &      │
│   Layer       │    │  Signal Layer   │    │   Policy Layer│
├───────────────┤    ├─────────────────┤    ├───────────────┤
│ • Providers   │    │ • Indicators    │    │ • RiskPolicy  │
│ • Streaming   │    │ • Strategies    │    │ • evaluate()  │
│ • Caching     │    │ • Backtest      │    │ • Limits      │
│ • Normalize   │    │ • Evaluation    │    │ • Reasons     │
└───────────────┘    └─────────────────┘    └───────────────┘
        │                     │                     │
        └─────────────────────┼─────────────────────┘
                              ▼
                   ┌─────────────────────┐
                   │  Execution Layer    │
                   ├─────────────────────┤
                   │ • Paper/Live split  │
                   │ • OrderPipeline     │
                   │ • Kill Switch       │
                   │ • Mode Gates        │
                   └─────────────────────┘
                              │
                              ▼
                   ┌─────────────────────┐
                   │   Cross-Cutting     │
                   ├─────────────────────┤
                   │ • Audit Trail       │
                   │ • Alerts            │
                   │ • Config            │
                   │ • Logging           │
                   └─────────────────────┘
```

### Layer Responsibilities

| Layer | Module | Responsibility | Key Files |
|-------|--------|----------------|-----------|
| Market Data | `financier/market/__init__.py` | Provider abstraction, mock impl, streaming | `MarketDataProvider`, `TradingProvider` |
| Strategy/Signal | `indicators.py`, `strategies.py`, `backtest.py` | Pure indicator math, 7 starters, event-driven backtest | `sma`, `rsi`, `macd`, `TradingStrategy`, `run_backtest` |
| Risk/Policy | `risk.py` | 15 pre-trade checks, human reasons, fail-closed | `RiskPolicy`, `evaluate_order()` |
| Execution | `trading.py` | Paper/Live split, order pipeline, kill switch, mode gates | `TradingEngine`, `OrderPipeline`, `TradingConfig` |
| Cross-Cutting | `audit.py`, `alerts.py`, `config.py` | Immutable audit, rule-based alerts, env config | `AuditStore`, `AlertRule`, `Settings` |

## Key Data Models (`financier/models.py`)

All models use Pydantic v2 with `Decimal` for money, frozen where immutable.

```python
# Core market models
Asset, Quote, Trade, PriceBar, MarketSnapshot, Timeframe

# Portfolio/trading
Position, TradingAccount, Order, Fill, ValidatedOrder

# Strategy
StrategyCondition, PositionSizingRule, StrategyRiskControls, TradingStrategy, StrategySignal

# Risk
RiskPolicy, RiskDecision

# Audit
AuditEvent
```

## Provider Abstraction

Two narrow interfaces — swap Alpaca for another broker without rewriting dashboard:

```python
# financier/market/__init__.py
class MarketDataProvider(ABC):
    async def get_quote(symbol: str) -> Quote
    async def get_snapshot(symbol: str) -> MarketSnapshot
    async def get_historical_bars(symbol, timeframe, start, end) -> list[PriceBar]
    async def search_assets(query) -> list[Asset]
    async def subscribe(symbols, handler) -> Subscription

class TradingProvider(ABC):
    async def get_account() -> TradingAccount
    async def get_positions() -> list[Position]
    async def get_orders() -> list[Order]
    async def submit_order(order: ValidatedOrder) -> Order
    async def cancel_order(order_id: str)
    async def close_position(symbol: str) -> Order
```

**Demo implementations** (`MockMarketDataProvider`, `MockTradingProvider`) use deterministic synthetic data (GBM-like price paths, seeded by `MOCK_SEED`).

## Technical Indicators (`financier/indicators.py`)

All pure functions, input `list[float]` → output `list[Optional[float]]` (aligned, `None` for warm-up).

| Indicator | Function | Parameters |
|-----------|----------|------------|
| SMA | `sma(values, period)` | period ≥ 1 |
| EMA | `ema(values, period)` | period ≥ 1 |
| RSI | `rsi(values, period=14)` | Wilder smoothing |
| MACD | `macd(values, fast=12, slow=26, signal=9)` | Returns `MACDPoint(macd, signal, histogram)` |
| Bollinger | `bollinger_bands(values, period=20, std_mult=2.0)` | Returns `BollingerPoint(upper, middle, lower)` |
| ATR | `average_true_range(bars, period=14)` | Wilder smoothing |
| Volume MA | `volume_ma(bars, period=20)` | SMA of volume |
| Relative Volume | `relative_volume(bars, period=20)` | Volume / Volume MA |

Convenience: `calculate_indicators(bars, chosen=None)` returns dict of `IndicatorPoint(timestamp, value)`.

## Strategies (`financier/strategies.py`)

Structured schema — **natural language never executes directly**. AI converts to `TradingStrategy` first.

```python
@dataclass
class TradingStrategy:
    id: str
    name: str
    version: int
    symbols: list[str]
    timeframe: str
    entry_conditions: list[StrategyCondition]  # indicator, operator, value
    exit_conditions: list[StrategyCondition]
    position_sizing: PositionSizingRule
    risk_controls: StrategyRiskControls
    asset_types: list[str]
    sessions: list[str]
    backtest_assumptions: dict
    status: StrategyStatus
```

### 7 Deterministic Starters

| ID | Name | Type | Entry | Exit | Size | Stop | Max Hold |
|----|------|------|-------|------|------|------|----------|
| `ma_crossover` | MA Crossover (20/50) | Trend | SMA20 ↑ SMA50 | SMA20 ↓ SMA50 | 20% equity | 8% | 60 bars |
| `rsi_reversion` | RSI Mean Reversion | Reversion | RSI14 < 30 | RSI14 > 70 | 15% equity | 10% | 30 bars |
| `price_breakout` | Price Breakout (20-bar) | Momentum | Close > 20-bar high | Close < 20-bar low | $10k | 7% | 20 bars |
| `volume_breakout` | Volume Breakout | Momentum | RVOL20 > 2 | RVOL20 < 1 | $5k | 6% | 10 bars |
| `bb_reversion` | Bollinger Reversion | Reversion | Close < Lower BB | Close > Upper BB | 12% equity | 5% | 15 bars |
| `trend_follow` | EMA Trend Follow (12/26) | Trend | EMA12 > EMA26 | EMA12 < EMA26 | 25% equity | 12% | 120 bars |
| `scheduled_dca` | Scheduled DCA | Passive | Every N bars | Never | $500 | None | None |

Evaluation: `evaluate(strategy, bars)` walks bars forward, only sees `bars[:i+1]` at step `i` (no look-ahead).

## Backtesting (`financier/backtest.py`)

Event-driven, look-ahead safe:

```python
result = run_backtest(strategy, symbol, bars, BacktestConfig(
    initial_cash=100_000,
    slippage_bps=5,
    fee_bps=1,
    benchmark_symbol=None
))
```

**Guarantees:**
- At bar `i`, only `bars[:i+1]` visible to strategy
- Fills simulated at next bar open with slippage + fees
- Stop-loss, take-profit, max-hold, cooldown enforced
- Reproducible: same inputs → identical results

**Output metrics:** Total/Annualized return, Benchmark, Max DD, Sharpe, Sortino, Win rate, Profit factor, Avg trade, Exposure, Turnover, Trade count, Equity/DD curves, Monthly heatmap.

**Warning on every response:** "Backtested performance does not guarantee future results."

## Risk Engine (`financier/risk.py`)

Single function `evaluate_order(order, account, positions, quote, policy, ...)` → `RiskDecision(allowed, reasons[], checked_at)`.

**15 Checks (short-circuit on first failure):**

1. Account exists & not blocked
2. Quote exists & fresh (≤ `stale_quote_threshold_seconds`)
3. Symbol not in deny list / in allow list
4. Order notional ≤ `max_order_notional`
5. Buying power sufficient (buys only)
6. Projected position % ≤ `max_position_percent`
7. Gross exposure ≤ `max_gross_exposure_pct`
8. Open positions < `max_open_positions` (new buys)
9. Daily trades < `max_trades_per_day`
10. Daily loss > `-max_daily_loss`
11. Portfolio drawdown < `max_portfolio_drawdown_pct`
12. Cash after order ≥ `min_available_cash`
13. Session allowed (RTH vs extended)
14. Short selling allowed
15. Quote mid > 0
16. Stop-loss required (if policy says)

**Fail-closed:** Any missing input → rejected with explicit reason.

## Paper/Live Isolation (`financier/trading.py`)

| Aspect | Paper | Live |
|--------|-------|------|
| API Key | `ALPACA_PAPER_*` | `ALPACA_LIVE_*` |
| Host | `paper-api.alpaca.markets` | `api.alpaca.markets` |
| Env var | `environment="paper"` | `environment="live"` |
| Audit | `environment="paper"` | `environment="live"` |
| Confirmation | Single click | Phrase + MFA + paper test passed |

**Live activation gates (ALL required):**
```python
ENABLE_LIVE_TRADING=true
Live credentials configured
paper_test_passed = True
Risk policy has non-zero limits
User enters "I_UNDERSTAND_LIVE_RISK"
```

**No automatic paper → live transition.**

**Kill switch:** `activate_kill_switch(actor, reason)` → pauses all strategies, cancels eligible orders, blocks new orders. Separate confirmation to close live positions.

## Alert System (`financier/alerts.py`)

Structured rules with cooldown, quiet hours, severity, multi-channel:

```python
AlertCondition(type, symbol?, operator, threshold, field?)
# Types: price, pct_move_from_open, volume_spike, rvol_spike,
#        sma_cross, rsi, bb_event, macd_cross, portfolio_loss,
#        position_drawdown, daily_loss, fill, rejection, stale_data,
#        feed_disconnect, risk_violation
```

Evaluator: `evaluate_alert(rule, now, snapshot?, bars?, portfolio_loss?, position_dd?, daily_loss?, within_cooldown?)`

**Features:** Deduplication, cooldown windows, severity (info/warning/critical), quiet hours, delivery retries, acknowledgment, trigger history, preview/test actions.

**Channels:** in_app, email, push, sms, slack, discord, webhook.

## Audit Trail (`financier/audit.py`)

Append-only JSONL (`AuditStore`). Each event: `id, ts, category, actor, action, payload, environment, correlation_id`.

**Categories:** `market_data`, `ai`, `strategy`, `alert`, `trade_proposal`, `risk`, `approval`, `order`, `emergency`, `trading_mode`, `config`.

**Redaction:** `key`, `secret`, `token`, `password` → `[REDACTED]` before write.

**Export:** `GET /api/v1/audit/export` streams JSONL for user download.

## Configuration (`financier/config.py`)

`pydantic-settings` from `.env`. Key variables:

| Variable | Default | Description |
|----------|---------|-------------|
| `ALPACA_PAPER_API_KEY/SECRET` | `` | Paper trading credentials |
| `ALPACA_LIVE_API_KEY/SECRET` | `` | Live trading credentials |
| `ALPACA_DATA_FEED` | `iex` | `iex` \| `sip` |
| `TRADING_MODE` | `paper` | `analysis` \| `paper` \| `live` |
| `ENABLE_LIVE_TRADING` | `false` | Hard gate for live |
| `REQUIRE_TRADE_APPROVAL` | `true` | Manual approval required |
| `DEMO_MODE` | `true` | Use mock providers |
| `MOCK_SEED` | `42` | Deterministic synthetic data |
| `MARKET_DATA_REST_REQUESTS_PER_MINUTE` | `200` | REST rate limit |
| `MARKET_DATA_STREAM_SYMBOL_LIMIT` | `30` | WebSocket symbol cap |
| `QUOTE_STALE_AFTER_SECONDS` | `15` | Stale quote threshold |
| `DATABASE_URL` | `postgresql://...` | Postgres DSN |
| `REDIS_URL` | `redis://localhost:6379/0` | Redis DSN |
| `APP_ENV` | `development` | `development` \| `staging` \| `production` |
| `SECRET_KEY` | `change-me` | Rotate in production |

## API Endpoints (9 routers)

| Router | Prefix | Key Endpoints |
|--------|--------|---------------|
| `market` | `/api/v1/market` | `GET /quote/{symbol}`, `/snapshot/{symbol}`, `/bars/{symbol}`, `/search`, `/overview` |
| `indicators` | `/api/v1/indicators` | `GET /{symbol}?timeframe=1D&days=200&indicators=sma_20,rsi_14,macd` |
| `strategies` | `/api/v1/strategies` | `GET/POST /`, `GET /starters`, `GET/DELETE /{id}`, `POST /{id}/evaluate/{symbol}` |
| `backtest` | `/api/v1/backtest` | `POST /` (full config) |
| `risk` | `/api/v1/risk` | `GET/POST /policy`, `POST /check` |
| `alerts` | `/api/v1/alerts` | `GET/POST/DELETE /`, `POST /{id}/test` |
| `trading` | `/api/v1/trading` | `GET /account,/positions,/orders`, `POST /order`, `DELETE /order/{id}`, `POST /close/{symbol}`, `GET/POST /mode/...`, `POST /mode/kill`, `POST /mode/live/activate`, `POST /paper/test/passed` |
| `audit` | `/api/v1/audit` | `GET /`, `GET /export`, `GET /categories` |
| `updates` | `/api/v1/updates` | `GET /`, `POST /install` |

## Testing

```bash
pytest tests/ -v              # All 144 tests
pytest tests/test_risk.py -v  # Specific module
pytest --cov=financier --cov-report=term-missing
```

**Test coverage:**
- Indicators: math properties, reproducibility, warm-up alignment
- Risk: each rule has pass/fail case with exact reason string
- Alerts: condition eval, cooldown, quiet hours, disabled/expired
- Backtest: reproducibility, min bars, stop-loss, metrics shape, warning
- Schemas: Pydantic validation, Paper/Live isolation, Decimal precision

**Never run tests against live brokerage accounts.**

## Deployment Checklist

- [ ] `APP_ENV=production`
- [ ] `SECRET_KEY` rotated, strong
- [ ] `ENABLE_LIVE_TRADING=false` (default)
- [ ] Postgres + Redis externalized
- [ ] Alpaca credentials in secret manager
- [ ] TLS termination at load balancer
- [ ] Health checks on `/health`
- [ ] Rate limiting on public endpoints
- [ ] Audit log shipped to immutable store
- [ ] Rate limiting on public endpoints
- [ ] Audit log shipped to immutable store

## Extending the System

### Add Market Data Provider
1. Implement `MarketDataProvider` interface
2. Register in `get_market_provider()` factory
3. Add credentials to `Settings` + `.env.template`

### Add Trading Provider
1. Implement `TradingProvider` interface
2. Register in `get_trading_provider()` factory
3. Paper/Live variants use different credentials/hosts

### Add Indicator
1. Pure function in `indicators.py` (input `list[float]` → aligned `list[Optional[float]]`)
2. Add to `calculate_indicators()` registry
3. Expose via `/api/v1/indicators/{symbol}`

### Add Alert Channel
1. Add `kind` to `AlertChannel`
2. Implement `send(trigger, channel)` in `api/alerts.py`
3. Register in channel registry

### Add Strategy
1. Create `TradingStrategy` instance (or AI → structured schema)
2. POST `/api/v1/strategies` or add to `starter_strategies()`
3. Backtest via `/api/v1/backtest`
4. Promote: `draft` → `backtest` → `paper` → `live` (manual gates)

## Design Decisions Log

| Decision | Rationale |
|----------|-----------|
| Pure Python indicators (no TA-Lib) | Zero C deps, reproducible, readable, fast enough |
| Decimal for money, float for indicators | Precision where it matters, speed for math |
| Four-layer separation | LLM can propose but risk engine has final authority |
| Paper/Live as separate providers | Impossible to accidentally promote |
| Append-only JSONL audit | Simple, portable, verifiable, no DB migration |
| Demo mode with seeded synthetic data | Zero-config dev, CI-friendly, reproducible |
| Risk policy as dataclass (not DB) | Versionable, testable, auditable, env-overridable |
| Kill switch fails closed | Blocks new orders immediately, requires separate confirm to close live |

## Known Limitations / Future Work

- [ ] Normalize provider errors and add bounded REST retry/rate-limit budgets
- [ ] Add an opt-in Alpaca paper disconnect/reconnect smoke test
- [ ] Postgres-backed audit store (currently JSONL)
- [ ] Redis-backed alert deduplication/cooldown (currently in-memory)
- [ ] Multi-user auth (currently single-user demo)
- [ ] Sector exposure enforcement (placeholder in `RiskPolicy`)
- [ ] Options/futures support (currently equity/ETF/crypto only)
- [ ] AI tool integration (structured `get_asset_snapshot`, `run_backtest`, `create_alert_draft`, etc.)

## File Tree

```
financier-dashboard/
├── .env.template
├── .gitignore
├── Dockerfile
├── docker-compose.yml
├── pyproject.toml
├── README.md
├── AGENTS.md           # ← THIS FILE
├── docs/
│   ├── architecture.md
│   ├── MILESTONES.md
│   ├── PROJECT_STATE.md
│   ├── risk-policy.md
│   └── strategy-examples.md
├── frontend/           # React/Vite dashboard
├── financier/
│   ├── __init__.py
│   ├── app.py
│   ├── config.py
│   ├── desktop.py
│   ├── logging.py
│   ├── models.py
│   ├── indicators.py
│   ├── strategies.py
│   ├── backtest.py
│   ├── risk.py
│   ├── alerts.py
│   ├── catalog.py
│   ├── trading.py
│   ├── updater.py
│   ├── trade_updates.py
│   ├── audit.py
│   ├── market/
│   │   ├── __init__.py
│   │   ├── alpaca.py
│   │   └── stream.py
│   └── api/
│       ├── __init__.py
│       ├── market.py
│       ├── indicators.py
│       ├── strategies.py
│       ├── backtest.py
│       ├── risk.py
│       ├── alerts.py
│       ├── trading.py
│       ├── audit.py
│       └── updates.py
└── tests/
    ├── test_indicators.py
    ├── test_risk.py
    ├── test_backtest.py
    ├── test_alerts.py
    ├── test_catalog.py
    ├── test_alpaca_provider.py
    ├── test_api_integration.py
    ├── test_market_stream.py
    ├── test_trade_updates.py
    ├── test_schemas.py
    └── test_updater.py
```

---

**This document + the codebase + 144 passing tests = complete context for continuation.**
