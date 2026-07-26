"""Alerts API endpoints."""

from collections.abc import Iterable
from datetime import UTC, datetime, time, timedelta
from typing import Annotated, Literal
from uuid import uuid4

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field

from ..alerts import (
    AlertChannel,
    AlertCondition,
    AlertOperator,
    AlertRule,
    AlertSeverity,
    evaluate_alert,
)
from ..audit import emit
from ..catalog import CatalogStateError, CatalogStore
from ..logging import get_logger
from ..market import MarketDataProvider
from ..models import MarketSnapshot, PriceBar, Timeframe

router = APIRouter()
log = get_logger(__name__)


def get_market_provider(request: Request) -> MarketDataProvider:
    return request.app.state.market_provider


def get_catalog_store(request: Request) -> CatalogStore:
    return request.app.state.catalog_store


def active_alert_symbols(rules: Iterable[AlertRule]) -> list[str]:
    """Return normalized symbols required by enabled market-data alert rules."""
    symbols: list[str] = []
    for rule in rules:
        if not rule.enabled:
            continue
        symbols.extend(rule.symbols)
        if rule.condition.symbol:
            symbols.append(rule.condition.symbol)
    return list(dict.fromkeys(symbol.strip().upper() for symbol in symbols if symbol.strip()))


class AlertChannelRequest(BaseModel):
    kind: str
    target: str = ""


class AlertConditionRequest(BaseModel):
    type: Literal[
        "price",
        "pct_move_from_open",
        "volume_spike",
        "rvol_spike",
        "sma_cross",
        "rsi",
        "bb_event",
        "macd_cross",
        "portfolio_loss",
        "position_drawdown",
        "daily_loss",
        "fill",
        "rejection",
        "stale_data",
        "feed_disconnect",
        "risk_violation",
    ]
    symbol: str | None = None
    operator: AlertOperator
    threshold: float = Field(default=0.0, allow_inf_nan=False)
    field: str | None = None


class AlertRuleRequest(BaseModel):
    name: str = Field(min_length=1, max_length=160)
    symbols: list[str] = Field(default_factory=list)
    condition: AlertConditionRequest
    evaluation_frequency_seconds: int = Field(default=60, ge=1)
    cooldown_seconds: int = Field(default=300, ge=0)
    channels: list[AlertChannelRequest] = Field(
        default_factory=lambda: [AlertChannelRequest(kind="in_app")]
    )
    enabled: bool = True
    severity: AlertSeverity = AlertSeverity.info
    quiet_hours_start: str | None = None
    quiet_hours_end: str | None = None
    expires_at: str | None = None


class AlertRuleResponse(BaseModel):
    id: str
    name: str
    symbols: list[str]
    condition: AlertConditionRequest
    evaluation_frequency_seconds: int
    cooldown_seconds: int
    channels: list[AlertChannelRequest]
    enabled: bool
    severity: str
    quiet_hours_start: str | None
    quiet_hours_end: str | None
    expires_at: str | None


class AlertTriggerResponse(BaseModel):
    rule_id: str
    rule_name: str
    symbol: str | None
    fired_at: str
    severity: str
    observed_value: float
    message: str


async def refresh_alert_stream_demand(request: Request, store: CatalogStore) -> None:
    """Best-effort stream refresh after the catalog commit is authoritative."""
    coordinator = request.app.state.stream_demand
    if coordinator is None:
        return
    try:
        await coordinator.update_alerts(active_alert_symbols(store.list_alerts()))
    except Exception as exc:
        log.warning("Alert stream demand refresh failed", error=str(exc))
        emit(
            request.app.state.audit_store,
            category="market_data",
            action="alert_demand_sync_failed",
            actor="system",
            payload={"error_type": type(exc).__name__},
            environment="paper",
        )


@router.get("", response_model=list[AlertRuleResponse])
async def list_alerts(request: Request):
    return [
        AlertRuleResponse(
            id=r.id,
            name=r.name,
            symbols=r.symbols,
            condition=AlertConditionRequest(
                type=r.condition.type,
                symbol=r.condition.symbol,
                operator=r.condition.operator,
                threshold=r.condition.threshold,
                field=r.condition.field,
            ),
            evaluation_frequency_seconds=r.evaluation_frequency_seconds,
            cooldown_seconds=r.cooldown_seconds,
            channels=[AlertChannelRequest(kind=c.kind, target=c.target) for c in r.channels],
            enabled=r.enabled,
            severity=r.severity.value,
            quiet_hours_start=r.quiet_hours[0].strftime("%H:%M") if r.quiet_hours else None,
            quiet_hours_end=r.quiet_hours[1].strftime("%H:%M") if r.quiet_hours else None,
            expires_at=r.expires_at.isoformat() if r.expires_at else None,
        )
        for r in get_catalog_store(request).list_alerts()
    ]


@router.post("", response_model=AlertRuleResponse, status_code=201)
async def create_alert(req: AlertRuleRequest, request: Request):
    quiet = None
    if bool(req.quiet_hours_start) != bool(req.quiet_hours_end):
        raise HTTPException(422, "Alert quiet hours require both start and end")
    try:
        if req.quiet_hours_start and req.quiet_hours_end:
            quiet = (
                time.fromisoformat(req.quiet_hours_start),
                time.fromisoformat(req.quiet_hours_end),
            )
        expires_at = datetime.fromisoformat(req.expires_at) if req.expires_at else None
    except ValueError as exc:
        raise HTTPException(422, "Alert time values must use ISO format") from exc
    if expires_at is not None and (
        expires_at.tzinfo is None or expires_at.utcoffset() is None
    ):
        raise HTTPException(422, "Alert expiry must include a timezone")
    r = AlertRule(
        id=str(uuid4()),
        name=req.name,
        symbols=[symbol.strip().upper() for symbol in req.symbols],
        condition=AlertCondition(
            type=req.condition.type,
            symbol=req.condition.symbol.strip().upper() if req.condition.symbol else None,
            operator=req.condition.operator,
            threshold=req.condition.threshold,
            field=req.condition.field,
        ),
        evaluation_frequency_seconds=req.evaluation_frequency_seconds,
        cooldown_seconds=req.cooldown_seconds,
        channels=[AlertChannel(kind=c.kind, target=c.target) for c in req.channels],
        enabled=req.enabled,
        severity=req.severity,
        quiet_hours=quiet,
        expires_at=expires_at,
    )
    store = get_catalog_store(request)
    try:
        store.add_alert(r)
    except CatalogStateError as exc:
        raise HTTPException(503, "Alert catalog update failed") from exc
    emit(
        request.app.state.audit_store,
        category="alert",
        action="created",
        actor="desktop_user",
        payload={"alert_id": r.id, "enabled": r.enabled},
        environment="paper",
    )
    await refresh_alert_stream_demand(request, store)
    return _to_response(r)


def _to_response(r: AlertRule) -> AlertRuleResponse:
    return AlertRuleResponse(
        id=r.id,
        name=r.name,
        symbols=r.symbols,
        condition=AlertConditionRequest(
            type=r.condition.type,
            symbol=r.condition.symbol,
            operator=r.condition.operator,
            threshold=r.condition.threshold,
            field=r.condition.field,
        ),
        evaluation_frequency_seconds=r.evaluation_frequency_seconds,
        cooldown_seconds=r.cooldown_seconds,
        channels=[AlertChannelRequest(kind=c.kind, target=c.target) for c in r.channels],
        enabled=r.enabled,
        severity=r.severity.value,
        quiet_hours_start=r.quiet_hours[0].strftime("%H:%M") if r.quiet_hours else None,
        quiet_hours_end=r.quiet_hours[1].strftime("%H:%M") if r.quiet_hours else None,
        expires_at=r.expires_at.isoformat() if r.expires_at else None,
    )


@router.get("/{alert_id}", response_model=AlertRuleResponse)
async def get_alert(alert_id: str, request: Request):
    alert = get_catalog_store(request).get_alert(alert_id)
    if alert is None:
        raise HTTPException(404, "Alert not found")
    return _to_response(alert)


@router.delete("/{alert_id}")
async def delete_alert(alert_id: str, request: Request):
    store = get_catalog_store(request)
    try:
        deleted = store.delete_alert(alert_id)
    except CatalogStateError as exc:
        raise HTTPException(503, "Alert catalog update failed") from exc
    if not deleted:
        raise HTTPException(404, "Alert not found")
    emit(
        request.app.state.audit_store,
        category="alert",
        action="deleted",
        actor="desktop_user",
        payload={"alert_id": alert_id},
        environment="paper",
    )
    await refresh_alert_stream_demand(request, store)
    return {"status": "deleted"}


@router.post("/{alert_id}/test", response_model=AlertTriggerResponse | None)
async def test_alert(
    alert_id: str,
    request: Request,
    provider: Annotated[MarketDataProvider, Depends(get_market_provider)],
):
    rule = get_catalog_store(request).get_alert(alert_id)
    if rule is None:
        raise HTTPException(404, "Alert not found")

    # Fetch data for test
    snapshot: MarketSnapshot | None = None
    bars: list[PriceBar] | None = None
    symbol = rule.condition.symbol or (rule.symbols[0] if rule.symbols else None)
    if symbol:
        try:
            snapshot = await provider.get_snapshot(symbol)
            end = datetime.now(UTC)
            start = end - timedelta(days=60)
            bars = await provider.get_historical_bars(symbol, Timeframe.DAY_1, start, end)
        except Exception:
            pass

    trigger = evaluate_alert(
        rule,
        now=datetime.now(UTC),
        snapshot=snapshot,
        bars=bars,
    )
    if trigger is None:
        return None
    return AlertTriggerResponse(
        rule_id=trigger.rule_id,
        rule_name=trigger.rule_name,
        symbol=trigger.symbol,
        fired_at=trigger.fired_at.isoformat(),
        severity=trigger.severity.value,
        observed_value=trigger.observed_value,
        message=trigger.message,
    )
