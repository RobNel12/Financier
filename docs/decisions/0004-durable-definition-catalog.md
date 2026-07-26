# ADR-0004: Persist strategy and alert definitions in a separate catalog

- **Status:** Accepted
- **Date:** 2026-07-26
- **Owners:** Financier maintainers
- **Milestone:** 2 — Durable application state

## Context

Custom strategies and alert rules were held in API-module dictionaries. They were
shared accidentally at module scope, disappeared on every restart and could not be
used by the backtest API. The standalone desktop must preserve these definitions
without giving the catalog any broker authority or requiring PostgreSQL for demo
mode.

Trading safety state already has a narrow repository boundary. Strategy and alert
definitions have a different lifecycle from proposals, approvals, orders and
runtime worker state, so expanding the execution snapshot would couple unrelated
responsibilities.

## Decision drivers

- Custom definitions and deletions must survive an ordinary desktop restart.
- Demo and isolated test runtimes must remain dependency-free and deterministic.
- Invalid or unknown persisted schemas must stop startup safely.
- Only definitions belong in this store; credentials, approvals, live authority and
  runtime cooldown state do not.
- A later PostgreSQL adapter must be possible without changing API behavior.

## Considered options

### Keep module-level dictionaries

This is simple but loses state on restart, leaks state between application
instances and disconnects custom strategies from backtesting.

### Add definitions to the trading-state snapshot

This would gain durability but blur the boundary between execution safety state and
user-authored definitions, increasing migration and review risk.

### Add an app-scoped catalog repository

The application owns a `CatalogStore` backed by a narrow repository protocol. A
versioned local JSON adapter uses same-directory temporary files, `fsync` and atomic
replacement. A no-op adapter keeps isolated tests explicitly ephemeral.

## Decision

Adopt the separate app-scoped catalog repository.

The catalog contains:

- custom structured strategy definitions in draft, backtest, paper or paused state;
- alert definitions, including condition, delivery schema, quiet hours and expiry;
- durable absence when a definition is deleted.

Built-in starter strategies remain code-owned and are regenerated at startup.
Live strategy state, credentials, broker state, approvals, orders, worker leases,
trigger history and cooldown/deduplication state are excluded.

Catalog writes validate supported indicators, operators, position sizing, finite
values, timestamps and unique identifiers before the in-memory state is published.
Corrupt files, unknown versions and excluded live state fail startup closed.

The local adapter supports one process. It does not satisfy PostgreSQL,
multi-worker locking, distributed cooldown, backup or restore exit criteria.

## Consequences

### Positive

- Strategies, alerts and deletions survive standalone restarts.
- Independent app instances no longer share module globals.
- Custom strategies are available to evaluation and backtesting.
- Storage failures cannot publish a mutation only to memory.
- Broker authority remains outside the catalog boundary.

### Negative or accepted tradeoffs

- The complete catalog is rewritten for each mutation.
- Concurrent processes cannot safely share the local file.
- Strict schema changes require explicit version migration.
- Alert trigger history and cooldowns remain runtime-only until Redis/PostgreSQL
  coordination is implemented.

## Validation

- Repository tests cover round trips, deterministic encoding and secret/live-field
  exclusion.
- Invalid versions and live strategies fail closed.
- API integration tests create and delete definitions, restart the application and
  verify exact durable state.
- Custom strategies are exercised through the backtest endpoint after creation.
- Isolated application instances are verified not to share custom definitions.

## Follow-up

- [ ] Add PostgreSQL migrations and a catalog repository adapter.
- [ ] Add Redis-backed alert cooldowns, deduplication and worker leases.
- [ ] Exercise catalog backup and restore in a disposable environment.
