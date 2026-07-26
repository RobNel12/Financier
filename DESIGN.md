# Design Decisions & Rationale

This document captures the "why" behind key architectural choices for future maintainers and AI agents.

## 1. Four-Layer Separation

### Decision
Separate the system into four independent layers:
1. **Market Data Layer** — read-only quotes, bars, snapshots
2. **Strategy/Signal Layer** — indicators, strategies, backtesting
3. **Risk/Policy Layer** — deterministic pre-trade checks
4. **Execution Layer** — order submission, Paper/Live isolation

### Rationale
- **LLM Safety**: The language model may propose trades or strategies, but the deterministic Risk Engine (Layer 3) has *final authority*. No LLM output reaches the broker without passing through `evaluate_order()`.
- **Testability**: Each layer has pure functions with no I/O. Unit tests verify mathematical correctness without mocks.
- **Replaceability**: Swap Alpaca for another broker by implementing `TradingProvider`. Swap indicators by replacing pure functions in `indicators.py`.
- **Auditability**: Every layer writes to the audit trail with its own category (`market_data`, `ai`, `strategy`, `risk`, `order`, `emergency`).

### Alternative Considered
Single monolithic service with LLM tools directly calling broker APIs.
**Rejected**: Too dangerous. LLM hallucinations on order quantities, symbols, or prices would execute.

---

## 2. Pure Python Indicators (No TA-Lib)

### Decision
Implement all indicators as pure Python functions in `indicators.py` using only `list[float]` → `list[Optional[float]]`.

### Rationale
| Factor | TA-Lib | Pure Python |
|--------|--------|-------------|
| Dependencies | C extension, hard to install on Windows | Zero deps, pure Python |
| Reproducibility | Version-dependent behavior | Deterministic, version-controlled |
| Readability | Opaque C code | 50 lines of readable math per indicator |
| Speed | Very fast | Fast enough (microseconds per 1000 bars) |
| Debugging | Hard | Step through in Python debugger |

Performance is acceptable: 1000 bars × 14 indicators ≈ 2ms on modern hardware.

### Implementation Pattern
```python
def sma(values: list[float], period: int) -> list[Optional[float]]:
    # Returns None for warm-up period, then aligned values
```

All indicators return `list[Optional[float]]` aligned to input length. Warm-up period = `None` values.

---

## 3. Decimal for Money, Float for Indicators

### Decision
- **Decimal**: All monetary values (prices, quantities, notional, cash, equity, P&L)
- **Float**: Indicator calculations (SMA, RSI, MACD, etc.)

### Rationale
- **Decimal**: Prevents floating-point errors in accounting. $100.00 + $0.01 = $100.01 exactly.
- **Float**: Indicators are statistical approximations; 15-digit precision is overkill. Float math is 10-100x faster.

### Boundary Conversion
```python
# In risk engine
notional = order.qty * quote.mid  # Decimal * Decimal → Decimal

# In indicators
closes = [float(bar.close) for bar in bars]  # Decimal → float
sma_values = sma(closes, 20)  # float → list[Optional[float]]
```

---

## 4. Paper/Live as Separate Provider Instances

### Decision
`TradingProvider` interface implemented twice:
- `MockTradingProvider` (demo mode)
- `AlpacaTradingProvider` (production, paper host + live host)

Each environment has:
- Separate API credentials (`ALPACA_PAPER_*` vs `ALPACA_LIVE_*`)
- Separate API hosts (`paper-api.alpaca.markets` vs `api.alpaca.markets`)
- Separate `environment` field on every model (`"paper"` | `"live"`)
- Separate audit channel (`environment` on every `AuditEvent`)

### Rationale
- **Impossible to accidentally promote**: Code path for paper trading literally cannot reach live endpoints.
- **Audit trail**: Every order, fill, rejection tagged with `environment`.
- **Testing**: Paper trading tests use the same code path as production paper.

### Live Activation Gates (ALL must pass)
1. `ENABLE_LIVE_TRADING=true`
2. Live credentials configured
3. `TradingConfig.paper_test_passed == True`
4. Risk policy has non-zero limits
5. User enters `I_UNDERSTAND_LIVE_RISK`

No automatic promotion path exists.

---

## 5. Fail-Closed Risk Engine

### Decision
`evaluate_order()` returns `RiskDecision(allowed=False, reasons=[...])` if **any** required input is missing or stale.

### Checks That Fail Closed
| Missing Input | Rejection Reason |
|---------------|------------------|
| Account | `"Account data unavailable — cannot evaluate risk"` |
| Quote | `"Market quote unavailable — cannot evaluate risk"` |
| Quote stale (>15s) | `"Quote stale (22s > 15s threshold)"` |
| Positions | N/A (empty list allowed) |

### Rationale
In financial systems, **silent failure is worse than visible failure**. If the quote feed drops, we reject orders rather than executing on stale prices.

### Implementation
```python
if account is None:
    return RiskDecision(False, ["Account data unavailable — cannot evaluate risk"])
if quote is None:
    return RiskDecision(False, ["Market quote unavailable — cannot evaluate risk"])
```

---

## 6. Deterministic Backtesting (No Look-Ahead)

### Decision
Backtest engine walks bars forward; at bar `i`, only `bars[:i+1]` visible to strategy evaluator.

### Implementation
```python
for i in range(60, len(bars)):  # Start after indicator warm-up
    slice_bars = bars[:i+1]  # Never includes future
    signal = evaluate_strategy(strategy, slice_bars)
    if signal:
        # Execute on NEXT bar's open (execution lag)
        fill_price = bars[i+1].open
```

### Key Properties
- **Reproducible**: Same bars + strategy + config = identical results
- **No look-ahead**: Strategy never sees `bars[i+1]` when deciding at `i`
- **Execution lag**: Signal at bar `i` fills at bar `i+1` open (conservative)
- **Full metrics**: Sharpe, Sortino, max DD, win rate, profit factor, monthly heatmap

### Warning on Every Result
```python
warning = "Backtested performance does not guarantee future results."
```

---

## 7. Structured Strategy Schema (Not Natural Language)

### Decision
Strategies are `TradingStrategy` dataclasses with explicit conditions, not natural language prompts.

### Schema
```python
@dataclass
class StrategyCondition:
    indicator: str      # "sma_20", "rsi_14", "close"
    operator: str       # "crosses_above", "crosses_below", "above", "below"
    value: float        # threshold or reference indicator

@dataclass
class TradingStrategy:
    entry_conditions: list[StrategyCondition]
    exit_conditions: list[StrategyCondition]
    position_sizing: PositionSizingRule
    risk_controls: StrategyRiskControls
    # ...
```

### Rationale
- **Executable**: Engine evaluates conditions deterministically (`evaluate()` function)
- **Auditable**: Every condition logged with indicator values at trigger time
- **Testable**: Unit tests for each condition type
- **AI-Compatible**: LLM converts natural language → this schema → user reviews → activates

### Anti-Pattern Avoided
```python
# NEVER DO THIS
prompt = "Buy when RSI is low and price is above 200 MA"
execute_natural_language(prompt)  # ❌ Unbounded, untestable, unauditable
```

---

## 8. Alert Conditions Reuse Indicator Functions

### Decision
Alert evaluator imports and calls the same indicator functions as strategies.

### Example
```python
# In alerts.py
from .indicators import sma, rsi, relative_volume, bollinger_bands

def evaluate_alert(rule, snapshot, bars):
    if rule.condition.type == "sma_cross":
        s20 = sma(_closes(bars), 20)
        s50 = sma(_closes(bars), 50)
        # detect cross...
```

### Rationale
- **Single source of truth**: RSI calculation identical in strategy, backtest, alert
- **Consistency**: If RSI formula changes, alerts and strategies change together
- **Test coverage**: Indicator tests cover alert evaluation paths

---

## 9. Append-Only JSONL Audit Trail

### Decision
`AuditStore` writes one JSON line per event to `data/audit.log`. No UPDATE/DELETE.

### Event Schema
```json
{
  "id": "uuid",
  "ts": "2026-07-21T18:00:00Z",
  "category": "risk|order|approval|ai|strategy|alert|emergency",
  "actor": "user|system|ai|risk_engine|broker",
  "action": "evaluated|submitted|filled|rejected|approved|kill_switch",
  "payload": {...},
  "environment": "paper|live|null",
  "correlation_id": "uuid"
}
```

### Rationale
- **Immutability**: Financial regulators expect append-only logs
- **Portability**: JSONL works with any log shipper (Filebeat, Fluentd, CloudWatch)
- **Correlation**: `correlation_id` links proposal → approval → order → fill
- **Redaction**: Secrets stripped before write (`key`, `secret`, `token`, `password`)

### Production Note
Swap `AuditStore` for PostgreSQL with triggers preventing UPDATE/DELETE.

---

## 10. Demo Mode with Seeded Synthetic Data

### Decision
`DEMO_MODE=true` (default) uses `MockMarketDataProvider` with deterministic synthetic prices.

### Implementation
```python
_SEED_PRICES = {"SPY": 520.10, "AAPL": 229.85, ...}

def _seed(symbol, base):
    return (base + sum(ord(c) * (i+1) for i, c in enumerate(symbol))) % (1<<31)

# Same seed → same price path every run
```

### Rationale
- **Zero-config dev**: Clone → run → works
- **CI/CD friendly**: No secrets, no network, deterministic
- **Reproducible bugs**: Same seed = same price path = same indicator values
- **Showcase**: Stakeholders can demo without Alpaca account

### Production Switch
Set `DEMO_MODE=false` and provide Alpaca credentials in `.env`.

---

## 11. Kill Switch Design

### Decision
Single `kill_switch_active` flag on `TradingConfig`. When active:
- All new orders rejected (`"Kill switch active — no orders allowed"`)
- Eligible open orders cancelled
- Live positions require separate confirmation to close
- Audit event: `category=emergency, action=kill_switch_activated`

### Rationale
- **Speed**: One boolean check blocks everything instantly
- **Auditability**: Who, when, why recorded
- **Safety**: Live position closure requires separate confirmation (prevents panic selling)

---

## 12. Environment-Based Configuration (pydantic-settings)

### Decision
All config via `.env` → `Settings` class with `pydantic-settings`.

### Key Settings
```python
class Settings(BaseSettings):
    alpaca_paper_api_key: str = ""
    alpaca_live_api_key: str = ""
    alpaca_data_feed: Literal["iex", "sip"] = "iex"
    trading_mode: Literal["analysis", "paper", "live"] = "paper"
    enable_live_trading: bool = False
    require_trade_approval: bool = True
    demo_mode: bool = True
    mock_seed: int = 42
    # ...
```

### Rationale
- **Type safety**: Pydantic validates on startup
- **Environment override**: Docker/K8s inject via env vars
- **Documentation**: Field descriptions → `--help` output
- **No config files**: Single source of truth (`.env`)

---

## 13. Structured Logging with Secret Redaction

### Decision
`structlog` + custom processor redacts `key`, `secret`, `token`, `password` from all log output.

### Implementation
```python
_SECRET_PATTERNS = [
    re.compile(r"(?i)(api[_-]?key|secret|token|password|secret[_-]?key)\s*[:=]\s*\S+"),
]

def _redact(obj):
    if isinstance(obj, str):
        for pat in _SECRET_PATTERNS:
            obj = pat.sub(lambda m: f"{m.group(1)}=[REDACTED]", obj)
        return obj
    # ... recurse into dict/list
```

### Rationale
- **Accidental leaks**: Devs log request/response dicts containing auth headers
- **Compliance**: PCI-DSS, SOC2 require secret handling
- **Zero friction**: Works automatically on all structured log fields

---

## 14. WebSocket vs REST for Market Data

### Decision
- **Quotes/Snapshots**: REST (polling or on-demand)
- **Streaming**: Alpaca WebSocket (when not in demo mode)

### Architecture
```
MarketDataProvider.subscribe(symbols, handler)
    → Single upstream connection per provider
    → Symbol subscription manager prioritizes:
      1. Open positions
      2. Currently viewed asset
      3. Active alerts
      4. Visible watchlist
    → REST fallback for lower-priority symbols
```

### Rationale
- **Provider limits**: Alpaca free tier = 30 symbols stream
- **Efficiency**: One connection serves all browser tabs
- **Graceful degradation**: REST snapshots when stream limit exceeded

---

## 15. Testing Philosophy

### Decision
- **Unit tests**: Pure functions (indicators, risk rules, alert eval, backtest math)
- **Integration tests**: API contract with mocked providers
- **NO live broker tests**: Never in CI/CD

### Coverage Targets
| Module | Test Type | Key Properties |
|--------|-----------|----------------|
| Indicators | Unit | Math correctness, warm-up alignment, reproducibility |
| Risk | Unit | Each rule has pass/fail case with exact reason string |
| Alerts | Unit | Condition eval, cooldown, quiet hours, disabled/expired |
| Backtest | Unit | Reproducibility, min bars, stop-loss, metrics shape |
| Schemas | Unit | Pydantic validation, Paper/Live isolation, Decimal precision |

### Running Tests
```bash
pytest tests/ -v              # All 56 tests
pytest tests/test_risk.py -v  # Single module
pytest --cov=financier        # With coverage
```

---

## Future Design Considerations

| Area | Current | Potential Evolution |
|------|---------|---------------------|
| Audit Store | JSONL file | PostgreSQL with triggers |
| Alert Dedupe | In-memory | Redis with TTL |
| Market Data | Mock / REST | Alpaca WebSocket + SIP feed |
| Auth | None | OAuth2 + MFA for live |
| Multi-user | Single-user | Role-based (admin/trader/viewer) |
| Assets | Equity/ETF/Crypto | Options, futures, forex |
| AI Tools | Not yet | `get_asset_snapshot`, `run_backtest`, `create_alert_draft`, `validate_trade_proposal` |

---

*This document should be updated when design decisions change. The code is the ultimate source of truth; this file captures intent.*