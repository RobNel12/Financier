# Engineering Notes

This is a living notebook for implementation constraints and open technical choices. Stable decisions belong in `docs/decisions/`.

## Working conventions

- Use Python 3.11+, FastAPI, Pydantic v2 and async I/O at provider boundaries.
- Use `Decimal` for money and quantities; convert to `float` only for indicator math or API presentation.
- Normalize symbols and timestamps at provider boundaries. Internal timestamps are timezone-aware UTC.
- Keep indicators, strategy evaluation, risk checks and backtests deterministic and side-effect free.
- Keep broker and model SDK objects out of shared domain models.
- Production configuration must fail closed. Only demo mode may intentionally fall back to synthetic data.
- An AI result is untrusted structured input until schema, policy and user-approval checks pass.

## Commands

```powershell
# Entire backend suite
uv run pytest tests -q

# One backend module
uv run pytest tests/test_risk.py -q

# Python lint and type checks
uv run --extra dev ruff check financier tests
uv run --extra dev mypy financier

# Frontend
npm install --prefix frontend
npm run build --prefix frontend

# Local Windows application
.\Start-Financier.ps1

# Opt-in real Alpaca paper restart/reconnect drill
uv run financier-paper-smoke --confirm PLACE_ONE_REVERSIBLE_PAPER_ORDER
```

## Testing boundaries

- Pure financial functions receive direct unit tests with deterministic fixtures.
- HTTP adapters use `httpx.MockTransport`; they do not require broker credentials.
- API integration tests use FastAPI `TestClient` and the demo providers.
- Provider smoke tests must be opt-in, paper-only and excluded from default CI.
- The real paper drill must retain its explicit confirmation, low-value order cap,
  exact paper-host validation and best-effort cancellation.
- WebSocket tests should cover reconnects, stale data, ordering and slow clients.

## Documentation discipline

Update:

- `architecture.md` when a runtime boundary or data flow changes.
- `PROJECT_STATE.md` when a capability becomes implemented or a gap is closed.
- `MILESTONES.md` when scope or exit criteria change.
- `docs/decisions/` before adopting a durable cross-cutting choice.
- `AGENTS.md` only when contributor commands or core handoff facts materially change.

## Open decisions

1. SQLAlchemy/SQLModel versus a narrower async repository implementation.
2. Background execution model: in-process scheduler, task queue or dedicated worker service.
3. Event delivery: Redis Streams, Pub/Sub or database outbox plus WebSocket fan-out.
4. Windows packaging: PWA, Tauri or Electron.
5. AI provider abstraction and whether tool execution runs in the API process or an isolated worker.
6. Strategy versioning and migration rules after a strategy has generated proposals.

Record each resolved item as an ADR instead of silently encoding it in implementation.

## Commit style

Repository history is currently small. Prefer the established concise pattern where applicable: `docs: ...`, `feat: ...`, `fix: ...`, `test: ...`, `refactor: ...`, or `chore: ...`. Keep each commit scoped to one coherent milestone slice.
