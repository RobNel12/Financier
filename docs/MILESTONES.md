# Product Milestones

Milestones are ordered by safety and dependency, not by visual appeal. A milestone is complete only when its exit criteria are demonstrated.

## Milestone 0 — Reliable local foundation

**Status:** Complete for the current development scope.

Delivered:

- Shared FastAPI provider and trading-engine state.
- Deterministic demo market and paper ledger.
- Corrected starter strategies and backtest execution.
- Market WebSocket contract for the dashboard.
- React/Vite Windows-first dashboard and PowerShell launcher.
- Alpaca REST adapter contract tests.
- 62 passing Python tests and a successful frontend production build.

## Milestone 1 — Paper trading alpha

**Status:** Complete. The guarded real paper drill was successfully exercised
against Alpaca paper on 2026-07-25. Retained evidence demonstrates one proposal
and approval, one broker submission, forced reconnect reconciliation, API restart
reconciliation, cancellation and a final clean restart without a duplicate order.

**Objective:** Use real-time market data and Alpaca paper trading safely for daily evaluation.

Deliverables:

- One upstream Alpaca WebSocket per feed with reconnect, heartbeat and sequence handling.
  Implemented for separate stock and crypto endpoints.
- Subscription prioritization for positions, viewed symbols, alerts and watchlists.
  Implemented with browser-view demand plus application-owned watchlist, enabled-alert
  and reconciled-position producers; priority order is position, alert, viewed, watchlist.
- Broker trade-update stream and account/order reconciliation. Implemented as a
  paper-host-only binary JSON stream with startup/reconnect REST reconciliation,
  atomic account/position/order snapshots and audit-backed replay suppression.
- Normalized provider errors, bounded idempotent-read retry budgets and rate-limit handling.
  Implemented; order mutations are intentionally never retried automatically.
- Complete paper proposal, approval, order, partial-fill, fill and cancellation audit chain.
  Implemented with proposal correlation IDs and direct-order blocking when approval is required.
- UI order ticket, order history, connection-health and stale-data states.
  Implemented alongside functional Markets, Portfolio, Strategies, Agent Lab, Alerts,
  Audit and Settings workspaces; verified in desktop and mobile browser acceptance.
- Opt-in real paper restart/reconnect drill. Implemented as a paper-host-only,
  explicit-confirmation command that places one low-value non-marketable crypto
  limit order, forces the production reconnect path, verifies uniqueness across
  two application restarts, cancels the probe and retains local audit evidence.

Exit criteria:

- A scripted paper-account smoke test survives disconnect/reconnect without duplicate orders.
- Browser state reconciles to broker state after an API restart.
- No automated test or CI job can select the live host.

## Milestone 2 — Durable application state

**Status:** In progress. A storage-independent trading-state repository and atomic
standalone adapter now preserve proposals, risk policy, analysis/paper mode,
kill-switch and paper-test flags, and the portfolio high-water mark across restarts.
A separate app-scoped catalog repository now preserves custom strategies, alert
definitions and deletions across restarts while keeping execution authority out of
the catalog. PostgreSQL, Redis coordination and multi-worker guarantees remain.

**Objective:** Make restarts and multiple workers safe.

Deliverables:

- PostgreSQL migrations and repositories for users, strategies, alerts, proposals, approvals, orders and portfolio snapshots.
- Append-only database audit store with export compatibility.
- Redis-backed alert cooldowns, deduplication, distributed locks and stream fan-out.
- Background worker for alert and scheduled-strategy evaluation.
- Repository interfaces so deterministic tests remain database-independent.
  Implemented for trading state and the strategy/alert definition catalog with
  versioned atomic local adapters; PostgreSQL repositories are still open.

Exit criteria:

- Strategies, alerts, risk policies and proposals survive restart. Demonstrated
  for the supported single-process standalone runtime.
- Two API workers do not duplicate an alert, evaluation or order proposal.
- Backup and restore are exercised in a disposable environment.

## Milestone 3 — Accountable AI agent layer

**Objective:** Let AI assist with research and structured proposals without gaining execution authority.

Deliverables:

- Read-only tools for snapshots, bars, indicators, portfolio exposure and audit history.
- Draft-only tools for strategies, alerts and trade proposals.
- Strict schemas, symbol validation, bounded quantities and tool-call budgets.
- Prompt-injection defenses for external text and clear source provenance.
- Human-readable evidence, uncertainty and assumptions on every proposal.
- Audit records for prompts hashes, tools, outputs and presented conclusions.

Exit criteria:

- The model cannot call a trading provider or mutate an approved proposal.
- Every proposal can be reproduced from stored structured inputs.
- Adversarial tool and prompt tests fail closed.

## Milestone 4 — Security and live-trading readiness

**Objective:** Make a limited live beta operationally defensible.

Deliverables:

- Authentication, secure sessions, authorization and MFA.
- CSRF protection, configurable CORS, rate limiting and security headers.
- Separate paper and live provider instances with explicit runtime switching.
- Secret-manager integration and credential rotation procedure.
- Real daily P&L, drawdown and trade-count inputs to the risk engine.
- Kill switch that blocks proposals, pauses workers and cancels eligible orders.
- Reconciliation, idempotency keys, incident runbooks and health metrics.

Exit criteria:

- Threat model and live-readiness checklist are reviewed.
- Recovery and kill-switch drills pass in paper mode.
- Live mode cannot activate without MFA, a recent paper test and a versioned risk policy.

## Milestone 5 — Windows desktop beta

**Objective:** Deliver a signed, updateable Windows application experience.

Deliverables:

- ADR selecting PWA, Tauri or Electron packaging.
- Stable GitHub Release update channel with automatic checks, explicit installation
  approval, repository URL pinning, SHA-256 verification, supervised shutdown,
  installer exit-code checking, installed-version verification, failure recovery and
  relaunch. Initial channel implemented in v0.3.0 and hardened in v0.4.1; installer
  signing and crash reporting remain.
- Windows notifications, deep links and accessible keyboard navigation.
- Secure local session storage; broker credentials remain server-side.
- First-run setup, diagnostics export and service-health screen.

Exit criteria:

- Clean install/uninstall succeeds on supported Windows versions.
- Upgrade preserves settings without exposing credentials.
- Desktop and responsive browser workflows pass accessibility checks.

## Milestone 6 — Multi-asset expansion

**Objective:** Expand beyond US equities without weakening risk controls.

Sequence:

1. Harden crypto pairs, 24/7 sessions and asset-specific sizing.
2. Add a provider capability matrix and asset metadata service.
3. Add options, futures or forex only after dedicated pricing, margin and risk models exist.

Exit criteria:

- Each asset class has explicit session, precision, fee, liquidity and exposure policies.
- Unsupported order types are rejected before provider submission.
- Backtest assumptions reflect the selected asset class.

## Cross-milestone quality gates

- Update [PROJECT_STATE.md](PROJECT_STATE.md) after material implementation changes.
- Add or update an ADR when a decision changes deployment, security, persistence or provider boundaries.
- Keep demo mode functional without credentials.
- Preserve deterministic unit tests and add integration tests at every I/O boundary.
