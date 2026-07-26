# ADR-0002: Persist standalone trading state behind a repository boundary

- **Status:** Proposed
- **Date:** 2026-07-25
- **Owners:** Financier maintainers
- **Milestone:** 2 — Durable application state

## Context

The standalone Windows application previously lost paper proposals, risk-policy
changes, mode state, the kill switch, the paper-test flag and the portfolio
drawdown high-water mark whenever its API process restarted. Requiring
PostgreSQL for every desktop or demo launch would undermine the zero-service
local experience, while coupling the deterministic trading engine directly to a
database would make its tests and future storage migration harder.

Live authorization and broker credentials must never become restorable from a
local state file.

## Decision drivers

- The standalone desktop must retain safety state across ordinary restarts.
- Demo mode must continue to work without PostgreSQL or Redis.
- Storage failures and invalid state must fail closed.
- The engine must depend on a narrow contract that a PostgreSQL adapter can
  implement later.
- Writes must not expose a partially written snapshot after a crash.

## Considered options

### Keep runtime state in memory until PostgreSQL is complete

This preserves simplicity but continues losing risk and proposal state on every
restart.

### Make PostgreSQL mandatory immediately

This advances the multi-worker target but adds an external service to the
standalone desktop and demo workflows before migrations, backup and operational
packaging are ready.

### Add a versioned local adapter behind a repository interface

The engine reads and writes a `TradingStateSnapshot` through a
`TradingStateRepository`. The first adapter stores versioned JSON using
same-directory temporary files, flush plus `fsync`, and atomic replacement.

## Decision

Adopt the repository interface and atomic local adapter as the first Milestone 2
slice.

The snapshot contains only:

- `analysis` or `paper` mode;
- paper-test and kill-switch flags;
- the complete deterministic risk policy;
- paper trade proposals; and
- the portfolio equity high-water mark.

The snapshot explicitly excludes API credentials, broker secrets, live mode,
live authorization and live activation timestamps. Invalid, corrupt, unknown-
version or live-bearing state stops startup safely. Persistence may be disabled
explicitly for isolated tests.

The local adapter is a single-process desktop durability mechanism. It does not
satisfy the PostgreSQL, multi-worker coordination, distributed locking, backup
or restore exit criteria.

## Consequences

### Positive

- Safety-critical desktop state survives application restarts now.
- The engine remains storage-independent and deterministically testable.
- Atomic replacement prevents readers from observing a partially written file.
- A future PostgreSQL repository can reuse the engine contract.

### Negative or accepted tradeoffs

- Concurrent API workers cannot safely share the local snapshot.
- The whole snapshot is rewritten after each state transition.
- Strategies and alerts remain outside this first repository slice.
- Schema evolution requires explicit snapshot-version migration.

## Validation

- Repository tests cover round trips, exact decimal values, symbol sets,
  proposal schemas and secret/live-field exclusion.
- Corrupt and live-bearing files fail closed.
- API restart tests create policy, proposal and mode changes in one application
  instance and verify them from a fresh instance.
- The default broker-isolated suite remains deterministic.

## Follow-up

- [ ] Review and accept or supersede this ADR.
- [ ] Add PostgreSQL migrations and a repository adapter.
- [ ] Persist strategies and alerts through their own repositories.
- [ ] Add multi-worker locks and deduplication through Redis/PostgreSQL.
- [ ] Exercise backup and restore in a disposable environment.
