# Strategy Examples

This document describes the 7 built-in deterministic starter strategies. All strategies share the same schema (`TradingStrategy`) and are evaluated by the same engine. AI-generated strategies must be converted to this schema before execution.

## Schema Reference

```python
@dataclass
class TradingStrategy:
    id: str
    name: str
    version: int
    symbols: list[str]
    timeframe: str                    # "1D", "1H", etc.
    entry_conditions: list[StrategyCondition]
    exit_conditions: list[StrategyCondition]
    position_sizing: PositionSizingRule
    risk_controls: StrategyRiskControls
    asset_types: list[str]            # ["stock", "etf", "crypto"]
    sessions: list[str]               # ["regular", "extended"]
    backtest_assumptions: dict        # slippage_bps, fee_bps, etc.
    status: StrategyStatus            # draft | backtest | paper | paused | live
```

```python
@dataclass
class StrategyCondition:
    indicator: str        # e.g. "sma_20", "rsi_14", "close"
    operator: str         # "crosses_above", "crosses_below", "above", "below"
    value: float          # threshold or reference indicator value
```

```python
@dataclass
class PositionSizingRule:
    method: str           # "fixed_notional", "percent_equity", "fixed_shares"
    value: float          # $ notional, % equity, or share count
    max_positions: int = 5
```

```python
@dataclass
class StrategyRiskControls:
    stop_loss_pct: float | None = None
    take_profit_pct: float | None = None
    max_holding_bars: int | None = None
    cooldown_bars: int = 5
```

---

## 1. Moving Average Crossover (20/50)

**ID:** `ma_crossover`  
**Type:** Trend following  
**Timeframe:** 1D  
**Assets:** Stocks, ETFs

### Logic
- **Entry:** 20-day SMA crosses above 50-day SMA
- **Exit:** 20-day SMA crosses below 50-day SMA
- **Stop Loss:** 8% from entry
- **Take Profit:** 20% from entry
- **Max Hold:** 60 bars
- **Position Size:** 20% of equity per trade

### Backtest Assumptions
- Slippage: 5 bps
- Fee: 1 bp per side

### When It Works
Strong trending markets with clear directional moves.

### When It Fails
Choppy/sideways markets (whipsaws).

---

## 2. RSI Mean Reversion (14)

**ID:** `rsi_reversion`  
**Type:** Mean reversion  
**Timeframe:** 1D  
**Assets:** Stocks, ETFs

### Logic
- **Entry:** RSI(14) drops below 30
- **Exit:** RSI(14) rises above 70
- **Stop Loss:** 10%
- **Max Hold:** 30 bars
- **Position Size:** 15% of equity

### Backtest Assumptions
- Slippage: 5 bps
- Fee: 1 bp

### When It Works
Range-bound markets, oversold bounces in uptrends.

### When It Fails
Strong trending markets (RSI can stay overbought/oversold for extended periods).

---

## 3. Price Breakout (20-bar High)

**ID:** `price_breakout`  
**Type:** Momentum breakout  
**Timeframe:** 1D  
**Assets:** Stocks, ETFs, Crypto

### Logic
- **Entry:** Close breaks above 20-bar highest high
- **Exit:** Close falls below 20-bar lowest low (or stop)
- **Stop Loss:** 7%
- **Max Hold:** 20 bars
- **Position Size:** $10,000 fixed notional

### Backtest Assumptions
- Slippage: 10 bps (breakouts often gap)
- Fee: 2 bps

### When It Works
Volatility expansion after consolidation.

### When It Fails
False breakouts in low-volume environments.

---

## 4. Volume Breakout (Relative Volume > 2x)

**ID:** `volume_breakout`  
**Type:** Volume surge + price confirmation  
**Timeframe:** 1D  
**Assets:** Stocks, ETFs

### Logic
- **Entry:** Relative Volume (20-day) > 2.0 AND price up on the day
- **Exit:** Relative Volume drops below 1.0
- **Stop Loss:** 6%
- **Max Hold:** 10 bars
- **Position Size:** $5,000 fixed notional

### Backtest Assumptions
- Slippage: 15 bps
- Fee: 2 bps

### When It Works
Earnings surprises, news-driven moves, institutional accumulation.

### When It Fails
High volume on down days (distribution), thin markets.

---

## 5. Bollinger Band Reversion (20, 2)

**ID:** `bb_reversion`  
**Type:** Mean reversion  
**Timeframe:** 1D  
**Assets:** Stocks, ETFs

### Logic
- **Entry:** Close pierces below lower band (20, 2)
- **Exit:** Close pierces above upper band
- **Stop Loss:** 5%
- **Max Hold:** 15 bars
- **Position Size:** 12% of equity

### Backtest Assumptions
- Slippage: 5 bps
- Fee: 1 bp

### When It Works
Range-bound markets with defined support/resistance.

### When It Fails
Strong trends where price "rides the bands."

---

## 6. EMA Trend Follow (12/26)

**ID:** `trend_follow`  
**Type:** Trend following  
**Timeframe:** 1D  
**Assets:** Stocks, ETFs, Crypto

### Logic
- **Entry:** EMA(12) > EMA(26) (golden cross equivalent)
- **Exit:** EMA(12) < EMA(26)
- **Stop Loss:** 12%
- **Max Hold:** 120 bars
- **Position Size:** 25% of equity

### Backtest Assumptions
- Slippage: 5 bps
- Fee: 1 bp

### When It Works
Long, sustained trends in either direction.

### When It Fails
Whipsaw markets; late entries/exits due to lag.

---

## 7. Scheduled Dollar-Cost Averaging

**ID:** `scheduled_dca`  
**Type:** Passive accumulation  
**Timeframe:** 1D  
**Assets:** Stocks, ETFs, Crypto

### Logic
- **Entry:** Every N bars (configurable, default monthly) — always "fires"
- **Exit:** Never (hold indefinitely)
- **Stop Loss:** None
- **Cooldown:** 30 bars (enforces schedule)
- **Position Size:** $500 fixed notional per interval

### Backtest Assumptions
- Slippage: 5 bps
- Fee: 0 bps (many brokers offer zero-commission for DCA)

### When It Works
Long-term investors building positions regardless of timing.

### When It Fails
Not a "strategy" in the tactical sense — no alpha, just beta exposure.

---

## Creating Custom Strategies

### Via API

```json
POST /api/v1/strategies
{
  "name": "My Custom Strategy",
  "symbols": ["AAPL", "MSFT"],
  "timeframe": "1D",
  "entry_conditions": [
    {"indicator": "rsi_14", "operator": "below", "value": 25},
    {"indicator": "sma_20", "operator": "above", "value": 0}
  ],
  "exit_conditions": [
    {"indicator": "rsi_14", "operator": "above", "value": 75}
  ],
  "position_sizing": {"method": "percent_equity", "value": 10, "max_positions": 5},
  "risk_controls": {"stop_loss_pct": 8, "take_profit_pct": 15, "max_holding_bars": 20, "cooldown_bars": 5},
  "asset_types": ["stock", "etf"],
  "sessions": ["regular"],
  "backtest_assumptions": {"slippage_bps": 5, "fee_bps": 1}
}
```

### AI-Assisted Creation

The AI can convert natural language to the structured schema:

> **User:** "Buy when RSI is below 30 and price is above the 200-day MA. Sell when RSI goes above 70. Risk 2% per trade."

> **AI Output:** Structured `TradingStrategy` with:
> - Entry: `rsi_14 below 30` AND `close above sma_200`
> - Exit: `rsi_14 above 70`
> - Position sizing: `percent_equity` with 2% value
> - Risk controls: stop loss calculated from 2% risk per trade

The user reviews and approves the interpreted rules before activation.

---

## Backtesting All Starters

```bash
# Via API
POST /api/v1/backtest
{
  "strategy_id": "ma_crossover",
  "symbol": "SPY",
  "timeframe": "1D",
  "initial_cash": 100000,
  "slippage_bps": 5,
  "fee_bps": 1
}
```

The response includes the mandatory warning:
> **"Backtested performance does not guarantee future results."**

---

## Strategy Status Lifecycle

```
DRAFT → BACKTEST → PAPER → (PAUSED) → LIVE
  ↓         ↓        ↓
  └─────────┴────────┴──→ Rejected/Archived
```

- **DRAFT:** Created, not yet tested
- **BACKTEST:** Completed at least one backtest
- **PAPER:** Approved for paper trading (auto-executes after risk check)
- **LIVE:** Only after explicit activation flow (see Live Trading docs)
- **PAUSED:** Temporarily halted by user or kill switch