"""Immutable audit trail.

An append-only store of `AuditEvent` records. In production this would be
an append-only table (e.g., PostgreSQL with triggers preventing UPDATE/DELETE,
or a dedicated event store). For the demo we use an in-memory list with a
file-backed JSONL for persistence across restarts.

Every consequential action writes exactly one event:
* Market-data timestamps (provider name, symbol, observed time, feed label)
* AI prompts, tool inputs, tool outputs, and structured conclusions
* Strategy version commits
* Alert creation/modification/firing
* Trade proposals, risk decisions, user approvals/rejections
* Orders submitted, broker responses, fills, cancellations
* Kill-switch activations, trading-mode changes

Hidden LLM reasoning is NOT stored — only the inputs, tool outputs, and
the final structured conclusions the user actually saw.
"""

from __future__ import annotations

import json
import os
import threading
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional
from uuid import UUID, uuid4

from .models import AuditEvent


_SECRET_FRAGMENTS = ("key", "secret", "token", "password")


def _redact(value: Any) -> Any:
    """Remove credentials from nested audit payloads before persistence."""
    if isinstance(value, dict):
        return {
            key: "[REDACTED]"
            if any(fragment in str(key).lower() for fragment in _SECRET_FRAGMENTS)
            else _redact(item)
            for key, item in value.items()
        }
    if isinstance(value, list):
        return [_redact(item) for item in value]
    return value


@dataclass
class AuditStore:
    """Thread-safe append-only store with optional JSONL persistence."""
    path: Optional[Path] = None
    _events: list[AuditEvent] = None  # type: ignore[assignment]
    _lock: threading.Lock = field(default_factory=threading.Lock)

    def __post_init__(self):
        if self._events is None:
            self._events = []
        if self.path:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            self._load()

    def _load(self):
        if not self.path.exists():
            return
        with self.path.open("r") as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                try:
                    data = json.loads(line)
                    # Reconstruct datetime from ISO string
                    data["ts"] = datetime.fromisoformat(data["ts"])
                    self._events.append(AuditEvent(**data))
                except Exception:
                    # Silently skip corrupt lines in demo mode
                    pass

    def append(self, event: AuditEvent) -> None:
        with self._lock:
            self._events.append(event)
            if self.path:
                # Persist immediately (append-only JSONL)
                with self.path.open("a") as f:
                    data = event.model_dump(mode="json")
                    f.write(json.dumps(data) + "\n")

    def query(
        self,
        category: Optional[str] = None,
        actor: Optional[str] = None,
        environment: Optional[str] = None,
        since: Optional[datetime] = None,
        limit: int = 1000,
    ) -> list[AuditEvent]:
        with self._lock:
            results = list(reversed(self._events))
        if category:
            results = [e for e in results if e.category == category]
        if actor:
            results = [e for e in results if e.actor == actor]
        if environment:
            results = [e for e in results if e.environment == environment]
        if since:
            results = [e for e in results if e.ts >= since]
        return results[:limit]

    def all(self, limit: int = 1000) -> list[AuditEvent]:
        with self._lock:
            return list(reversed(self._events))[:limit]

    def export(self, since: Optional[datetime] = None) -> str:
        """Export as JSONL string for user download."""
        evs = self.query(since=since, limit=100_000)
        lines = []
        for e in reversed(evs):  # chronological
            d = e.model_dump(mode="json")
            lines.append(json.dumps(d))
        return "\n".join(lines)


# Convenience emitters used by the API layer


def emit(
    store: AuditStore,
    category: str,
    action: str,
    payload: dict,
    actor: str = "system",
    environment: Optional[str] = None,
    correlation_id: Optional[str] = None,
) -> AuditEvent:
    ev = AuditEvent(
        id=uuid4(),
        ts=datetime.now(timezone.utc),
        category=category,
        actor=actor,
        action=action,
        payload=_redact(payload),
        environment=environment,
        correlation_id=correlation_id,
    )
    store.append(ev)
    return ev


def emit_ai_analysis(store: AuditStore, prompt: str, tools: list[dict], conclusion: dict, actor: str = "ai"):
    """Record an AI analysis cycle (prompt, tool calls, structured conclusion)."""
    return emit(
        store,
        category="ai_analysis",
        action="completed",
        payload={
            "prompt_hash": hash(prompt),  # never store raw prompt with secrets
            "tools_called": [t["name"] for t in tools],
            "tool_outputs": {t["name"]: t["output"] for t in tools},
            "conclusion": conclusion,
        },
        actor=actor,
    )


def emit_trade_proposal(store: AuditStore, proposal: dict, environment: str, correlation_id: str):
    return emit(
        store,
        category="trade_proposal",
        action="created",
        payload=proposal,
        environment=environment,
        correlation_id=correlation_id,
    )


def emit_risk_decision(
    store: AuditStore,
    order_id: str,
    decision: dict,
    environment: str,
    correlation_id: Optional[str] = None,
):
    return emit(
        store,
        category="risk_decision",
        action="evaluated",
        payload={"order_id": order_id, "decision": decision},
        environment=environment,
        correlation_id=correlation_id or order_id,
    )


def emit_user_approval(store: AuditStore, proposal_id: str, approved: bool, actor: str, environment: str):
    return emit(
        store,
        category="user_approval",
        action="approved" if approved else "rejected",
        payload={"proposal_id": proposal_id},
        actor=actor,
        environment=environment,
        correlation_id=proposal_id,
    )


def emit_order_submitted(
    store: AuditStore,
    order: dict,
    environment: str,
    correlation_id: Optional[str] = None,
):
    return emit(
        store,
        category="order",
        action="submitted",
        payload=order,
        environment=environment,
        correlation_id=correlation_id or order.get("proposal_id") or order.get("client_order_id"),
    )


def emit_order_fill(store: AuditStore, fill: dict, environment: str):
    return emit(
        store,
        category="order",
        action="filled",
        payload=fill,
        environment=environment,
    )


def emit_kill_switch(store: AuditStore, actor: str, reason: str, environment: str):
    return emit(
        store,
        category="emergency",
        action="kill_switch_activated",
        payload={"reason": reason},
        actor=actor,
        environment=environment,
    )


def emit_trading_mode_change(store: AuditStore, old_mode: str, new_mode: str, actor: str):
    return emit(
        store,
        category="config",
        action="trading_mode_changed",
        payload={"from": old_mode, "to": new_mode},
        actor=actor,
    )


# Default singleton for the demo app
def get_audit_store() -> AuditStore:
    path = Path(os.getenv("AUDIT_LOG_PATH", "./data/audit.jsonl"))
    return AuditStore(path=path)


from dataclasses import field  # noqa: E402
