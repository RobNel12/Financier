# Financier Architecture

This document describes the system that exists in the repository today. Future work is tracked separately in [MILESTONES.md](MILESTONES.md).

## System context

```mermaid
flowchart LR
    U["Windows user"] --> HOST["pywebview native host"]
    HOST --> UI["React + Vite dashboard"]
    HOST --> ENGINE["In-process Uvicorn on loopback"]
    ENGINE --> API["FastAPI application"]
    UI -->|"same-origin REST"| API["FastAPI application"]
    API -->|"WebSocket snapshots"| UI

    API --> MD["Market data layer"]
    API --> SS["Strategy and signal layer"]
    API --> RP["Risk and policy layer"]
    API --> EX["Execution layer"]

    MD --> MOCK["Deterministic demo provider"]
    MD --> ALPACA["Alpaca REST adapters and stream core"]
    SS --> IND["Indicators and backtests"]
    EX --> RP
    EX --> BROKER["Demo or Alpaca paper broker"]
    BROKER --> BSTREAM["Paper trade-update stream"]
    BSTREAM --> RECON["Atomic reconciliation cache"]
    RECON --> EX
    EX --> AUDIT["Append-only JSONL audit"]

    PG[("PostgreSQL")]
    REDIS[("Redis")]
    API -. "planned persistence" .-> PG
    API -. "planned coordination" .-> REDIS
```

## Runtime components

| Component | Location | Current state |
|---|---|---|
| Windows host | `financier/desktop.py` | Native WebView2 window, ephemeral loopback server lifecycle, LocalAppData storage and per-launch session token |
| Dashboard | `frontend/` | Implemented; API-backed account, positions, mode and shared market stream with labeled demo, stale and reconnecting states |
| API composition | `financier/app.py`, `financier/api/` | Implemented; nine REST routers, one market WebSocket route and broker-stream health |
| Market providers | `financier/market/` | Demo provider, Alpaca stock/crypto REST adapter, shared upstream managers and prioritized demand coordinator implemented |
| Indicators and strategies | `indicators.py`, `strategies.py` | Deterministic implementation with seven starter strategies |
| Backtesting | `backtest.py` | Look-ahead-safe strategy evaluation and next-bar signal execution |
| Risk policy | `risk.py` | Synchronous, deterministic, fail-closed pre-trade gate |
| Execution | `trading.py`, `trade_updates.py` | Shared engine, demo ledger, Alpaca paper adapter, paper trade-update stream and reconciled broker state |
| Audit | `audit.py` | Thread-safe JSONL store with nested secret redaction |
| Alerts and custom strategies | `catalog.py`, `alerts.py`, API modules | App-scoped definitions persist atomically in standalone mode |
| PostgreSQL and Redis | `docker-compose.yml` | Services declared but not connected to application repositories |
| AI agents | Dashboard concept and audit helpers | No model runtime or server-side AI tool layer yet |

## Layer boundaries

1. **Market data** returns normalized immutable models. It does not decide whether to trade.
2. **Strategy and signal** performs deterministic calculations over supplied bars. It has no broker access.
3. **Risk and policy** is the final deterministic gate. Missing account, position or quote state must reject an order.
4. **Execution** coordinates providers, risk and audit. It may submit only a validated, allowed order.
5. **AI tooling**, when added, must remain outside the deterministic core and produce reviewable structured proposals.

Money crosses layer boundaries as `Decimal`; statistical indicator values use `float`. Timestamps are UTC. Every paper or live trading model carries its environment explicitly.

## Important flows

### Live dashboard data

The browser opens `/api/v1/market/stream`. In demo mode the server emits clearly labeled synthetic snapshots every second. In non-demo mode, the application owns separate stock and crypto `MarketStreamManager` instances. Each manager authenticates lazily on first demand, merges prioritized subscriptions, maintains heartbeat and reconnect state, restores subscriptions, sequences events and suppresses replays. `StreamDemandCoordinator` keeps watchlist, enabled-alert and reconciled-position subscriptions active while each browser contributes viewed-symbol demand. The deterministic priority order is position, alert, viewed symbol, then watchlist. A per-browser `UpstreamSnapshotSession` subscribes before seeding daily context from one REST snapshot per symbol, then converts upstream quotes, trades and bars into the existing browser snapshot contract. Stale intervals produce status events instead of silently presenting old data as healthy. `/api/v1/market/readiness` reports configuration names and feed provenance without returning credentials.

### Order submission

```mermaid
sequenceDiagram
    participant UI as Dashboard/API client
    participant E as TradingEngine
    participant M as Market provider
    participant B as Trading provider
    participant R as Risk engine
    participant A as Audit store

    UI->>E: ValidatedOrder
    E->>B: account and positions
    E->>M: fresh quote
    E->>R: evaluate_order(...)
    R-->>E: RiskDecision
    E->>A: record decision
    alt allowed
        E->>B: submit_order
        E->>A: record submitted order
        E-->>UI: Order
    else rejected
        E-->>UI: explicit reasons
    end
```

### Paper broker reconciliation

In non-demo mode the application completes a REST reconciliation of the Alpaca paper
account, positions and orders before exposing broker state through `TradingEngine`.
It then opens `wss://paper-api.alpaca.markets/stream`, authenticates, and listens only
to `trade_updates`. Fill, partial-fill, cancellation, rejection and lifecycle events
update the cached order by broker ID, refresh account and positions from REST, and
append one correlated audit event. Event fingerprints are restored from the JSONL
audit log so a replay after reconnect or process restart does not duplicate the
transition.

Every broker-stream reconnect performs another full REST reconciliation before new
events are accepted. This makes REST the recovery source of truth while preserving
the lower-latency order updates recommended for normal operation. The connector
rejects any host other than Alpaca's paper host, and demo mode exposes an explicitly
simulated broker-stream health response without opening a network connection.

### AI-assisted trading target

The intended flow is `research -> structured proposal -> deterministic backtest/risk checks -> user approval -> execution`. An AI model must never receive broker credentials or call a trading provider directly.

## Runtime modes

- **Demo:** fully local synthetic market data and an in-memory paper ledger.
- **Paper:** Alpaca REST market and paper-trading adapters using paper credentials,
  plus a paper-only trade-update stream and restart-safe in-process reconciliation cache.
- **Live:** deliberately incomplete. Activation gates exist, but switching the engine to a separate live provider is not implemented. Live execution must remain disabled until Milestone 4 is complete.

## Windows desktop runtime

`financier-desktop` binds a pre-created socket to `127.0.0.1` on an available
ephemeral port, starts Uvicorn in-process, and waits on the public `/health` probe
before creating the native WebView2 window. Closing the final window signals Uvicorn
to shut down and joins the engine thread.

Desktop mode serves the compiled `frontend/dist` tree from FastAPI, so HTML, REST,
and WebSocket traffic remain same-origin. Each launch generates a cryptographically
random token. The bootstrap URL passes it once to the frontend, which moves it into
session storage and removes it from the visible URL. ASGI middleware then requires
the token in `X-Financier-Session` for `/api/v1` HTTP requests and in the
`desktop_token` query parameter for WebSockets. This middleware is installed only by
the desktop factory; the normal `financier.app:app` server contract is unchanged.

Desktop audit data is written beneath `%LOCALAPPDATA%\Financier`. Static assets are
resolved from the source checkout during development and from PyInstaller's
`_MEIPASS` directory in packaged builds. `Financier.spec` produces the windowed
executable after `scripts/Build-Windows.ps1` compiles the Vite frontend.

Packaged Windows builds also initialize `UpdateService`. The frontend checks the
latest stable GitHub Release through the session-protected `/api/v1/updates` route.
The service—not the browser—selects the exact versioned installer, pins its repository
URL, verifies `SHA256SUMS.txt` plus the GitHub asset digest, stages it in LocalAppData,
and launches Inno Setup only after explicit confirmation. Only an Inno-managed frozen
Windows installation can launch the updater; portable and server/browser runtimes
cannot.

## Persistence and process model

The standalone application persists versioned, non-secret trading state through
narrow repository contracts. The trading adapter atomically replaces a local JSON
snapshot containing paper proposals, risk policy, analysis/paper mode, kill-switch
and paper-test flags, and the portfolio equity high-water mark. A separate catalog
adapter atomically preserves custom strategy and alert definitions. Corrupt,
unknown-version, non-executable or live-bearing state fails startup closed.
Credentials and live authorization are never serialized. Audit events continue to
persist separately as append-only JSONL.

These adapters make ordinary single-process desktop restarts durable; they are not
a multi-worker database. PostgreSQL repositories, Redis coordination, scheduled
evaluation, distributed cooldowns, backup and restore remain Milestone 2 work.

## Non-negotiable invariants

- Demo, paper and live state must be visibly labeled and never silently substituted.
- No order bypasses `evaluate_order`.
- No automatic paper-to-live promotion.
- Missing or stale risk inputs reject execution.
- Backtests never expose future bars to strategy evaluation.
- Tests never contact a live brokerage account.
- Consequential AI, risk, approval and execution events share correlation IDs in the target design.
