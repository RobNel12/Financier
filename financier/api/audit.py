"""Audit API endpoints."""

from datetime import datetime, timezone
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel

from ..audit import AuditEvent, AuditStore

router = APIRouter()


class AuditEventResponse(BaseModel):
    id: str
    ts: str
    category: str
    actor: str
    action: str
    payload: dict
    environment: Optional[str]
    correlation_id: Optional[str]


def get_audit_store_dep(request: Request) -> AuditStore:
    return request.app.state.audit_store


@router.get("", response_model=list[AuditEventResponse])
async def list_audit(
    category: Optional[str] = None,
    actor: Optional[str] = None,
    environment: Optional[str] = None,
    since: Optional[str] = None,
    limit: int = Query(100, le=1000),
    store: AuditStore = Depends(get_audit_store_dep),
):
    since_dt = datetime.fromisoformat(since.replace("Z", "+00:00")) if since else None
    events = store.query(
        category=category,
        actor=actor,
        environment=environment,
        since=since_dt,
        limit=limit,
    )
    return [
        AuditEventResponse(
            id=str(e.id),
            ts=e.ts.isoformat(),
            category=e.category,
            actor=e.actor,
            action=e.action,
            payload=e.payload,
            environment=e.environment,
            correlation_id=e.correlation_id,
        )
        for e in events
    ]


@router.get("/export")
async def export_audit(
    since: Optional[str] = None,
    store: AuditStore = Depends(get_audit_store_dep),
):
    since_dt = datetime.fromisoformat(since.replace("Z", "+00:00")) if since else None
    data = store.export(since=since_dt)

    def iter_data():
        yield data

    return StreamingResponse(
        iter_data(),
        media_type="application/x-ndjson",
        headers={"Content-Disposition": f'attachment; filename="audit-export-{datetime.now(timezone.utc).isoformat()}.jsonl"'},
    )


@router.get("/categories")
async def audit_categories(store: AuditStore = Depends(get_audit_store_dep)):
    events = store.all(limit=10000)
    cats = set(e.category for e in events)
    return {"categories": sorted(cats)}