# Project State

**Snapshot date:** 2026-07-26
**Application version:** 0.4.1
**Default mode:** Demo market data with paper execution semantics

## Verified baseline

| Check | Result |
|---|---|
| Backend suite | `uv run pytest tests -q` — 144 passing tests |
| Frontend production build | `npm run build` — successful |
| Browser acceptance | Playwright — all 9 workspaces and staged paper order/close flow pass |
| PowerShell launcher syntax | Successful parser check |
| Diff hygiene | `git diff --check` passes; Windows line-ending notices may appear |

## Implemented

- FastAPI API for market data, indicators, strategies, backtests, risk, alerts, trading and audit.
- Deterministic synthetic data, demo account ledger and browser market WebSocket.
- Alpaca stock/crypto REST market adapter and paper trading adapter.
- Shared Alpaca market-stream core with authentication, priority-based subscription
  budgets, heartbeat health, reconnect/resubscribe and replay suppression.
- Application-owned stock and crypto stream managers feeding the browser snapshot
  contract without continuous REST polling, including health and stale status events.
- Long-lived watchlist, enabled-alert and reconciled-position stream demand, sharing
  the provider symbol budget with browser views under deterministic priorities.
- Credential-safe real-time readiness and stream-health contracts, plus dashboard
  preflight states that never label simulated prices as live information.
- Paper-only Alpaca trade-update stream using binary JSON frames, authenticated
  `trade_updates` subscription, heartbeat monitoring and bounded reconnect backoff.
- Explicit operator reconnect hook plus an opt-in real paper drill that creates one
  capped non-marketable crypto order, verifies broker uniqueness through reconnect
  and two application restarts, cancels it and retains audit evidence.
- Versioned trading-state repository with atomic local replacement, fail-closed
  schema loading and restart durability for paper proposals, risk policy,
  analysis/paper mode, kill-switch and paper-test flags, and portfolio peak.
- Versioned app-scoped strategy/alert catalog with atomic local replacement,
  fail-closed schema loading, durable definitions and deletions, executable-schema
  validation, and explicit exclusion of credentials and live authority.
- Atomic broker reconciliation cache seeded at startup and refreshed on every stream
  reconnect, with idempotent order/fill handling across reconnects and API restarts.
- Deterministic indicators, seven starter strategies and next-bar backtesting.
- Fail-closed risk engine and mutable runtime policy endpoint.
- Server-enforced paper proposal lifecycle with risk preview, explicit approval,
  broker submission, rejection and correlation IDs across the audit chain.
- Account-aware daily loss, intraprocess drawdown peak, current-day trade count and
  quantity-safe full-position sell validation in the execution risk context.
- Normalized Alpaca REST failures with bounded retry budgets for idempotent reads.
- Kill switch cancellation of eligible open paper orders before execution remains halted.
- JSONL audit persistence with nested secret redaction.
- Responsive React workspace with functional Overview, Markets, Trading, Portfolio,
  Strategies, Agent Lab, Alerts, Audit and Settings menus.
- Strategy workspace creation, evaluation and protected deletion controls for durable
  custom drafts; custom definitions are also available to the backtest API.
- Order ticket/history UI covering market, limit, stop and stop-limit intents, quantity
  or notional sizing, deterministic risk review, explicit approval and paper status.
- Windows launcher that starts the API and dashboard together.
- Stable desktop update channel with startup checks, explicit user approval, pinned
  GitHub Release assets, SHA-256 verification, and an external supervisor that waits
  for shutdown, checks installer completion, verifies the installed version, records
  failures, and relaunches the application.

## Known gaps and technical debt

| Priority | Gap | Consequence |
|---|---|---|
| P0 | Live mode has gates but no separate live-provider switch | Live execution is not operational and must remain disabled |
| P1 | No authentication, authorization, MFA, CSRF or rate limiting | Service is suitable only for trusted local development |
| P1 | Local trading/catalog persistence is single-process | Multiple API workers can race until PostgreSQL/locking is implemented |
| P1 | Agent Lab has structured proposal drafting but no server-side model tools | AI research/evidence generation is still illustrative |
| P2 | Alert delivery channels are schemas only | Alerts can be evaluated/tested but not reliably delivered |
| P2 | Sector exposure and price-deviation policy are incomplete | Two documented risk controls are not fully enforced |
| P2 | Windows installer is not code-signed | SmartScreen can warn until a trusted signing certificate is configured |

## Next-session starting point

1. Read [architecture.md](architecture.md) and [MILESTONES.md](MILESTONES.md).
2. Run both verification commands from the table above.
3. Add PostgreSQL migrations and adapters behind the trading-state and catalog
   repository contracts.
4. Add Redis coordination and deduplication for alerts and scheduled evaluation.
5. Exercise backup and restore in a disposable environment.
6. Add authentication/CSRF/rate limiting before any non-local deployment.
7. Keep `ENABLE_LIVE_TRADING=false` throughout development.

## Safety notes

- Never run automated tests against live credentials.
- Never place Alpaca credentials in frontend environment files.
- Treat provider timeouts, missing positions and stale quotes as execution failures.
- Do not describe demo or fallback data as live market data.
