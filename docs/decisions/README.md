# Architecture Decision Records

Use an ADR for decisions that are difficult to reverse or affect multiple layers, such as persistence, worker topology, authentication, provider selection, event delivery, AI isolation and Windows packaging.

## Process

1. Copy [0000-template.md](0000-template.md) to the next numbered filename.
2. Set status to `Proposed` while alternatives are still open.
3. Record the constraints, decision and consequences before implementation merges.
4. Change status to `Accepted`, `Rejected` or `Superseded` after review.
5. Never rewrite an accepted ADR to hide a changed decision; supersede it with a new record.

## Existing design baseline

The original choices—four-layer separation, deterministic risk authority, structured strategies, `Decimal` money and paper/live isolation—are recorded in [`DESIGN.md`](../../DESIGN.md). New ADRs should refine or supersede those choices rather than duplicate them.

Recorded decisions:

- [ADR-0001](0001-shared-market-stream-manager.md) — shared Alpaca market streams.
- [ADR-0002](0002-local-trading-state-repository.md) — repository-backed local trading state.

## Proposed ADR queue

- Persistence library and migration strategy.
- Background worker and scheduler topology.
- Redis event-delivery pattern.
- AI tool-execution isolation.
- Windows packaging technology.
- Live-provider activation and credential lifecycle.
