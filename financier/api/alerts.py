"""Alerts API endpoints."""

from datetime import datetime, time, timedelta, timezone
from typing import Optional
from uuid import uuid4

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel

from ..alerts import (
    AlertChannel,
    AlertCondition,
    AlertOperator,
    AlertRule,
    AlertSeverity,
    evaluate_alert,
    make_samples,
)
from ..market import MarketDataProvider
from ..models import MarketSnapshot, PriceBar, Timeframe

router = APIRouter()


def get_market_provider(request: Request) -> MarketDataProvider:
    return request.app.state.market_provider


# In-memory store
_alert_rules: dict[str, AlertRule] = {}
for r in make_samples():
    _alert_rules[r.id] = r


def active_alert_symbols() -> list[str]:
    """Return normalized symbols required by enabled market-data alert rules."""
    symbols: list[str] = []
    for rule in _alert_rules.values():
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
    type: str
    symbol: Optional[str] = None
    operator: AlertOperator
    threshold: float = 0.0
    field: Optional[str] = None


class AlertRuleRequest(BaseModel):
    name: str
    symbols: list[str] = []
    condition: AlertConditionRequest
    evaluation_frequency_seconds: int = 60
    cooldown_seconds: int = 300
    channels: list[AlertChannelRequest] = [AlertChannelRequest(kind="in_app")]
    enabled: bool = True
    severity: AlertSeverity = AlertSeverity.info
    quiet_hours_start: Optional[str] = None
    quiet_hours_end: Optional[str] = None
    expires_at: Optional[str] = None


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
    quiet_hours_start: Optional[str]
    quiet_hours_end: Optional[str]
    expires_at: Optional[str]


class AlertTriggerResponse(BaseModel):
    rule_id: str
    rule_name: str
    symbol: Optional[str]
    fired_at: str
    severity: str
    observed_value: float
    message: str


@router.get("", response_model=list[AlertRuleResponse])
async def list_alerts():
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
        for r in _alert_rules.values()
    ]


@router.post("", response_model=AlertRuleResponse, status_code=201)
async def create_alert(req: AlertRuleRequest, request: Request):
    quiet = None
    if req.quiet_hours_start and req.quiet_hours_end:
        quiet = (time.fromisoformat(req.quiet_hours_start), time.fromisoformat(req.quiet_hours_end))
    r = AlertRule(
        id=str(uuid4()),
        name=req.name,
        symbols=req.symbols,
        condition=AlertCondition(
            type=req.condition.type,
            symbol=req.condition.symbol,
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
        expires_at=datetime.fromisoformat(req.expires_at) if req.expires_at else None,
    )
    _alert_rules[r.id] = r
    coordinator = request.app.state.stream_demand
    if coordinator is not None:
        await coordinator.update_alerts(active_alert_symbols())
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
async def get_alert(alert_id: str):
    if alert_id not in _alert_rules:
        raise HTTPException(404, "Alert not found")
    return _to_response(_alert_rules[alert_id])


@router.delete("/{alert_id}")
async def delete_alert(alert_id: str, request: Request):
    if alert_id not in _alert_rules:
        raise HTTPException(404, "Alert not found")
    del _alert_rules[alert_id]
    coordinator = request.app.state.stream_demand
    if coordinator is not None:
        await coordinator.update_alerts(active_alert_symbols())
    return {"status": "deleted"}


@router.post("/{alert_id}/test", response_model=Optional[AlertTriggerResponse])
async def test_alert(
    alert_id: str,
    provider: MarketDataProvider = Depends(get_market_provider),
):
    if alert_id not in _alert_rules:
        raise HTTPException(404, "Alert not found")
    rule = _alert_rules[alert_id]

    # Fetch data for test
    snapshot: MarketSnapshot | None = None
    bars: list[PriceBar] | None = None
    symbol = rule.condition.symbol or (rule.symbols[0] if rule.symbols else None)
    if symbol:
        try:
            snapshot = await provider.get_snapshot(symbol)
            end = datetime.now(timezone.utc)
            start = end - timedelta(days=60)
            bars = await provider.get_historical_bars(symbol, Timeframe.DAY_1, start, end)
        except Exception:
            pass

    trigger = evaluate_alert(
        rule,
        now=datetime.now(timezone.utc),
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
