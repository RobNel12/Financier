# Risk Policy Documentation

## Overview

The risk engine is the final gatekeeper for every order. It is deterministic, side-effect-free, and rejects orders with explicit human-readable reasons. The language model may propose trades, but the risk engine has **final authority**.

## Configuration (`RiskPolicy`)

All limits are absolute (not per-symbol) unless noted.

### Order-Level Limits

| Parameter | Default | Description |
|-----------|---------|-------------|
| `max_order_notional` | $25,000 | Maximum dollar value of any single order |
| `max_position_percent` | 25% | Maximum position size as % of equity |
| `require_stop_loss` | false | If true, market/limit buys need a stop price |

### Portfolio-Level Limits

| Parameter | Default | Description |
|-----------|---------|-------------|
| `max_daily_loss` | $5,000 | Max realized+unrealized loss per day |
| `max_portfolio_drawdown_pct` | 20% | Max peak-to-trough drawdown |
| `max_open_positions` | 10 | Max concurrent positions |
| `max_gross_exposure_pct` | 150% | Sum of absolute position values / equity |
| `max_sector_exposure_pct` | 40% | Per-sector cap (placeholder) |
| `min_available_cash` | $500 | Cash floor after order |

### Session / Operational

| Parameter | Default | Description |
|-----------|---------|-------------|
| `allow_short_selling` | false | Disabled by default |
| `allow_extended_hours` | false | Pre/Post market disabled |
| `market_hours_only` | true | Reject outside RTH |
| `max_trades_per_day` | 50 | Velocity limit |

### Price Safety

| Parameter | Default | Description |
|-----------|---------|-------------|
| `stale_quote_threshold_seconds` | 15 | Reject if quote older |
| `max_price_deviation_pct` | 3% | Reject if quote deviates from prior close |

### Symbol Lists

- `allowed_symbols`: If set, only these symbols may be traded
- `denied_symbols`: These symbols are never tradable

## Decision Flow

```
Order → ValidatedOrder
  ↓
Fetch: Account, Positions, Quote
  ↓
For each check (short-circuits on first failure):
  1. Account exists & not blocked
  2. Quote exists & fresh
  3. Symbol not denied / in allowlist
  4. Notional ≤ max_order_notional
  5. Buying power sufficient (buys only)
  6. Projected position % ≤ max_position_percent
  7. Gross exposure ≤ max_gross_exposure_pct
  8. Open positions < max_open_positions (new buys)
  9. Daily trades < max_trades_per_day
  10. Daily loss > -max_daily_loss
  11. Portfolio drawdown < max_portfolio_drawdown_pct
  12. Cash after order ≥ min_available_cash
  13. Session allowed (RTH only unless extended_hours)
  14. Short selling allowed (if sell-to-open)
  15. Quote mid > 0
  16. Stop loss present (if required)
  ↓
RiskDecision(allowed: bool, reasons: list[str], checked_at: datetime)
```

## Rejection Reasons (Examples)

- `"Account data unavailable — cannot evaluate risk"`
- `"Market quote unavailable — cannot evaluate risk"`
- `"Quote stale (22s > 15s threshold)"`
- `"Symbol MEME is on the deny list"`
- `"Symbol TSLA not in allow list"`
- `"Order notional 75000.00 exceeds limit 25000.00"`
- `"Insufficient buying power (need 75000.00, have 50000.00)"`
- `"Projected position 32.5% of equity exceeds limit 25.0%"`
- `"Gross exposure would be 180.0% > limit 150.0%"`
- `"Max open positions (10) reached"`
- `"Daily trade limit (50) reached"`
- `"Daily loss limit reached"`
- `"Portfolio drawdown 22.5% exceeds limit 20.0%"`
- `"Order would leave 200.00 cash < minimum 500.00"`
- `"Market hours restriction: order not allowed in this session"`
- `"Extended-hours trading disabled"`
- `"Short selling disabled"`
- `"Stop loss required for market orders but none provided"`

## Fail-Closed Behavior

If **any** required input is missing (account, quote, positions), the order is rejected with a clear reason. The engine never "optimistically" allows an order.

## Live Trading Additional Gates

Even if `evaluate_order` returns `allowed=True`, live trading requires:

1. `ENABLE_LIVE_TRADING=true`
2. Live credentials configured
3. `TradingConfig.live_authorized == True`
4. Paper test recorded (`paper_test_passed`)
5. Risk policy has non-zero limits
6. User entered confirmation phrase

The `TradingEngine.set_mode("live")` enforces all of the above.

## Testing Risk Rules

Run the test suite:

```bash
pytest tests/test_risk.py -v
```

Each rule has a dedicated test case verifying the rejection reason string.