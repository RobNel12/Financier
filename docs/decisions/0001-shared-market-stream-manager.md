# ADR-0001: Share one upstream market stream per Alpaca endpoint

- **Status:** Accepted
- **Date:** 2026-07-22
- **Owners:** Financier maintainers
- **Milestone:** 1 — Paper trading alpha

## Context

The dashboard WebSocket currently polls REST snapshots. Opening one Alpaca
connection per browser would exceed the one-connection limit on common plans,
duplicate traffic, and make reconnect behavior depend on how many browser tabs
are open. The application also needs to reserve limited symbol capacity for
positions and alert evaluation before lower-value watchlist traffic.

## Decision drivers

- Alpaca commonly permits only one connection to a market-data endpoint.
- Reconnects must restore subscriptions without replaying duplicate events.
- Positions and alert rules must not be displaced by watchlist demand.
- The lifecycle and ordering rules must be deterministic without broker access.

## Considered options

### Connect each browser directly to Alpaca

This minimizes server code but exposes credentials, cannot enforce a shared
symbol budget, and violates the upstream connection constraint.

### Open one upstream connection per API WebSocket

This keeps credentials server-side but still duplicates connections and makes
reconnect storms proportional to the number of browser clients.

### Use one application-owned manager per Alpaca endpoint

The API owns one authenticated upstream connection, merges prioritized symbol
demand, and fans normalized events out through bounded consumer queues.

## Decision

Use `MarketStreamManager` as an application-owned component for each distinct
Alpaca endpoint (for example `v2/iex` and `v1beta3/crypto/us`). A manager:

- owns authentication, heartbeat and bounded exponential reconnect behavior;
- merges consumer demand using position, alert, viewed-symbol and watchlist
  priorities;
- sends only subscription deltas and restores the selected set after reconnect;
- assigns application-wide monotonic sequence numbers; and
- drops exact replay and timestamp-regressing frames per symbol and event kind.

The manager remains independent of FastAPI and broker SDK objects. Browser
snapshot aggregation and application lifecycle composition are a separate
Milestone 1 slice.

## Consequences

### Positive

- Browser count no longer needs to determine upstream connection count.
- Subscription limits and reconnect behavior are centralized and testable.
- Consumers are isolated by bounded queues, so one slow client cannot block the
  upstream receive loop.

### Negative or accepted tradeoffs

- A single-process manager does not fan out across multiple API workers; that
  requires the Redis stream work planned for Milestone 2.
- The application must compose separate managers for stock and crypto endpoints.
- Consumers that fall behind lose their oldest buffered event and must reconcile
  from the latest snapshot.

## Validation

- Connector tests cover successful authentication and fail-closed rejection.
- Manager tests cover prioritization, shared connection use, subscription deltas,
  heartbeat, reconnect/resubscribe, monotonic sequence values and replay drops.
- The full demo-mode suite must remain credential-free.

## Follow-up

- [x] Compose stock and crypto managers in the FastAPI lifespan.
- [x] Aggregate stream events into the existing browser snapshot contract.
- [ ] Add browser reconnect and slow-consumer integration tests.
- [ ] Add broker trade-update streaming and account/order reconciliation.
