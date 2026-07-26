"""Durable, app-scoped strategy and alert catalog.

The catalog is deliberately separate from execution state. It persists structured
definitions only; it never contains credentials, approvals, orders, live authorization,
or runtime cooldown/worker state.
"""

from __future__ import annotations

import math
import os
from collections.abc import Iterable
from contextlib import suppress
from dataclasses import dataclass
from datetime import datetime, time
from pathlib import Path
from threading import RLock
from typing import Literal, Protocol
from uuid import uuid4

from pydantic import BaseModel, ConfigDict, field_validator, model_validator

from .alerts import (
    AlertChannel,
    AlertCondition,
    AlertOperator,
    AlertRule,
    AlertSeverity,
)
from .models import Timeframe
from .strategies import (
    PositionSizingRule,
    StrategyCondition,
    StrategyRiskControls,
    StrategyStatus,
    TradingStrategy,
)

CATALOG_VERSION = 1
SAFE_STRATEGY_STATUSES = {
    StrategyStatus.draft,
    StrategyStatus.backtest,
    StrategyStatus.paper,
    StrategyStatus.paused,
}
SUPPORTED_STRATEGY_INDICATORS = {
    "sma_20",
    "sma_50",
    "ema_12",
    "ema_26",
    "rsi_14",
    "rvol_20",
    "close",
    "bb_lower_20",
    "bb_upper_20",
    "high_20_prev",
    "low_20_prev",
}
SUPPORTED_STRATEGY_OPERATORS = {
    "crosses_above",
    "crosses_below",
    "above",
    "below",
}
SUPPORTED_SIZING_METHODS = {
    "fixed_notional",
    "percent_equity",
    "fixed_shares",
}
SUPPORTED_ALERT_TYPES = {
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
}


class CatalogStateError(RuntimeError):
    """Raised when catalog state is invalid or cannot be persisted."""


@dataclass(frozen=True)
class CatalogSnapshot:
    strategies: tuple[TradingStrategy, ...] = ()
    alerts: tuple[AlertRule, ...] = ()


class CatalogRepository(Protocol):
    def load(self) -> CatalogSnapshot | None:
        """Return the durable catalog, or None when none has been created."""

    def save(self, snapshot: CatalogSnapshot) -> None:
        """Atomically replace the durable catalog."""


class NullCatalogRepository:
    """No-op adapter used by isolated tests and explicitly ephemeral servers."""

    def load(self) -> CatalogSnapshot | None:
        return None

    def save(self, snapshot: CatalogSnapshot) -> None:
        del snapshot


class _StateModel(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class _StrategyConditionState(_StateModel):
    indicator: str
    operator: str
    value: float | str

    @field_validator("indicator", "operator")
    @classmethod
    def nonempty_text(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("strategy condition text must not be empty")
        return value

    @field_validator("value")
    @classmethod
    def finite_condition_value(cls, value: float | str) -> float | str:
        if isinstance(value, float) and not math.isfinite(value):
            raise ValueError("strategy condition value must be finite")
        if isinstance(value, str) and not value.strip():
            raise ValueError("strategy condition value must not be empty")
        return value

    @model_validator(mode="after")
    def supported_condition(self):
        if self.indicator not in SUPPORTED_STRATEGY_INDICATORS:
            raise ValueError("strategy indicator is not supported")
        if self.operator not in SUPPORTED_STRATEGY_OPERATORS:
            raise ValueError("strategy operator is not supported")
        if (
            isinstance(self.value, str)
            and self.value not in SUPPORTED_STRATEGY_INDICATORS
        ):
            raise ValueError("strategy target indicator is not supported")
        return self


class _PositionSizingState(_StateModel):
    method: str
    value: float
    max_positions: int

    @model_validator(mode="after")
    def valid_sizing(self):
        if self.method not in SUPPORTED_SIZING_METHODS:
            raise ValueError("position sizing method is not supported")
        if not math.isfinite(self.value) or self.value <= 0:
            raise ValueError("position sizing value must be finite and positive")
        if self.max_positions < 1:
            raise ValueError("max_positions must be positive")
        return self


class _RiskControlsState(_StateModel):
    stop_loss_pct: float | None
    take_profit_pct: float | None
    max_holding_bars: int | None
    cooldown_bars: int

    @model_validator(mode="after")
    def valid_controls(self):
        for value in (self.stop_loss_pct, self.take_profit_pct):
            if value is not None and (not math.isfinite(value) or value <= 0):
                raise ValueError("percentage risk controls must be finite and positive")
        if self.max_holding_bars is not None and self.max_holding_bars < 1:
            raise ValueError("max_holding_bars must be positive")
        if self.cooldown_bars < 0:
            raise ValueError("cooldown_bars must be non-negative")
        return self


class _StrategyState(_StateModel):
    id: str
    name: str
    version: int
    symbols: list[str]
    timeframe: str
    entry_conditions: list[_StrategyConditionState]
    exit_conditions: list[_StrategyConditionState]
    position_sizing: _PositionSizingState
    risk_controls: _RiskControlsState
    asset_types: list[str]
    sessions: list[str]
    backtest_assumptions: dict
    status: str

    @model_validator(mode="after")
    def valid_strategy(self):
        if not self.id.strip() or not self.name.strip():
            raise ValueError("strategy id and name must not be empty")
        if self.version < 1:
            raise ValueError("strategy version must be positive")
        Timeframe(self.timeframe)
        status = StrategyStatus(self.status)
        if status not in SAFE_STRATEGY_STATUSES:
            raise ValueError("live strategy state may not be persisted")
        for values, label in (
            (self.symbols, "symbols"),
            (self.asset_types, "asset_types"),
            (self.sessions, "sessions"),
        ):
            if not all(isinstance(value, str) and value.strip() for value in values):
                raise ValueError(f"strategy {label} must contain non-empty strings")
            if not values:
                raise ValueError(f"strategy {label} must not be empty")
        if not self.entry_conditions:
            raise ValueError("strategy entry_conditions must not be empty")
        return self

    @classmethod
    def from_domain(cls, strategy: TradingStrategy) -> _StrategyState:
        return cls(
            id=strategy.id,
            name=strategy.name,
            version=strategy.version,
            symbols=list(strategy.symbols),
            timeframe=strategy.timeframe,
            entry_conditions=[
                _StrategyConditionState(
                    indicator=item.indicator,
                    operator=item.operator,
                    value=item.value,
                )
                for item in strategy.entry_conditions
            ],
            exit_conditions=[
                _StrategyConditionState(
                    indicator=item.indicator,
                    operator=item.operator,
                    value=item.value,
                )
                for item in strategy.exit_conditions
            ],
            position_sizing=_PositionSizingState(
                method=strategy.position_sizing.method,
                value=strategy.position_sizing.value,
                max_positions=strategy.position_sizing.max_positions,
            ),
            risk_controls=_RiskControlsState(
                stop_loss_pct=strategy.risk_controls.stop_loss_pct,
                take_profit_pct=strategy.risk_controls.take_profit_pct,
                max_holding_bars=strategy.risk_controls.max_holding_bars,
                cooldown_bars=strategy.risk_controls.cooldown_bars,
            ),
            asset_types=list(strategy.asset_types),
            sessions=list(strategy.sessions),
            backtest_assumptions=dict(strategy.backtest_assumptions),
            status=strategy.status.value,
        )

    def to_domain(self) -> TradingStrategy:
        return TradingStrategy(
            id=self.id,
            name=self.name,
            version=self.version,
            symbols=[symbol.strip().upper() for symbol in self.symbols],
            timeframe=self.timeframe,
            entry_conditions=[
                StrategyCondition(item.indicator, item.operator, item.value)
                for item in self.entry_conditions
            ],
            exit_conditions=[
                StrategyCondition(item.indicator, item.operator, item.value)
                for item in self.exit_conditions
            ],
            position_sizing=PositionSizingRule(
                method=self.position_sizing.method,
                value=self.position_sizing.value,
                max_positions=self.position_sizing.max_positions,
            ),
            risk_controls=StrategyRiskControls(
                stop_loss_pct=self.risk_controls.stop_loss_pct,
                take_profit_pct=self.risk_controls.take_profit_pct,
                max_holding_bars=self.risk_controls.max_holding_bars,
                cooldown_bars=self.risk_controls.cooldown_bars,
            ),
            asset_types=list(self.asset_types),
            sessions=list(self.sessions),
            backtest_assumptions=dict(self.backtest_assumptions),
            status=StrategyStatus(self.status),
        )


class _AlertConditionState(_StateModel):
    type: str
    symbol: str | None
    operator: str
    threshold: float
    field: str | None

    @model_validator(mode="after")
    def valid_condition(self):
        if self.type not in SUPPORTED_ALERT_TYPES:
            raise ValueError("alert condition type is not supported")
        AlertOperator(self.operator)
        if not math.isfinite(self.threshold):
            raise ValueError("alert threshold must be finite")
        if self.symbol is not None and not self.symbol.strip():
            raise ValueError("alert symbol must not be empty")
        return self


class _AlertChannelState(_StateModel):
    kind: str
    target: str

    @field_validator("kind")
    @classmethod
    def nonempty_kind(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("alert channel kind must not be empty")
        return value


class _AlertState(_StateModel):
    id: str
    name: str
    symbols: list[str]
    condition: _AlertConditionState
    evaluation_frequency_seconds: int
    cooldown_seconds: int
    channels: list[_AlertChannelState]
    enabled: bool
    severity: str
    quiet_hours_start: str | None
    quiet_hours_end: str | None
    expires_at: str | None

    @model_validator(mode="after")
    def valid_alert(self):
        if not self.id.strip() or not self.name.strip():
            raise ValueError("alert id and name must not be empty")
        if self.evaluation_frequency_seconds < 1 or self.cooldown_seconds < 0:
            raise ValueError("alert frequency must be positive and cooldown non-negative")
        if not all(symbol.strip() for symbol in self.symbols):
            raise ValueError("alert symbols must not be empty")
        AlertSeverity(self.severity)
        if (self.quiet_hours_start is None) != (self.quiet_hours_end is None):
            raise ValueError("alert quiet hours require both start and end")
        if self.quiet_hours_start is not None:
            time.fromisoformat(self.quiet_hours_start)
            time.fromisoformat(self.quiet_hours_end or "")
        if self.expires_at is not None:
            expires = datetime.fromisoformat(self.expires_at)
            if expires.tzinfo is None or expires.utcoffset() is None:
                raise ValueError("alert expiry must include a timezone")
        return self

    @classmethod
    def from_domain(cls, alert: AlertRule) -> _AlertState:
        return cls(
            id=alert.id,
            name=alert.name,
            symbols=list(alert.symbols),
            condition=_AlertConditionState(
                type=alert.condition.type,
                symbol=alert.condition.symbol,
                operator=alert.condition.operator.value,
                threshold=alert.condition.threshold,
                field=alert.condition.field,
            ),
            evaluation_frequency_seconds=alert.evaluation_frequency_seconds,
            cooldown_seconds=alert.cooldown_seconds,
            channels=[
                _AlertChannelState(kind=item.kind, target=item.target)
                for item in alert.channels
            ],
            enabled=alert.enabled,
            severity=alert.severity.value,
            quiet_hours_start=(
                alert.quiet_hours[0].isoformat() if alert.quiet_hours else None
            ),
            quiet_hours_end=(
                alert.quiet_hours[1].isoformat() if alert.quiet_hours else None
            ),
            expires_at=alert.expires_at.isoformat() if alert.expires_at else None,
        )

    def to_domain(self) -> AlertRule:
        quiet_hours = (
            (
                time.fromisoformat(self.quiet_hours_start),
                time.fromisoformat(self.quiet_hours_end),
            )
            if self.quiet_hours_start and self.quiet_hours_end
            else None
        )
        return AlertRule(
            id=self.id,
            name=self.name,
            symbols=[symbol.strip().upper() for symbol in self.symbols],
            condition=AlertCondition(
                type=self.condition.type,
                symbol=(
                    self.condition.symbol.strip().upper()
                    if self.condition.symbol
                    else None
                ),
                operator=AlertOperator(self.condition.operator),
                threshold=self.condition.threshold,
                field=self.condition.field,
            ),
            evaluation_frequency_seconds=self.evaluation_frequency_seconds,
            cooldown_seconds=self.cooldown_seconds,
            channels=[
                AlertChannel(kind=item.kind, target=item.target)
                for item in self.channels
            ],
            enabled=self.enabled,
            severity=AlertSeverity(self.severity),
            quiet_hours=quiet_hours,
            expires_at=(
                datetime.fromisoformat(self.expires_at) if self.expires_at else None
            ),
        )


class _CatalogFile(_StateModel):
    version: Literal[CATALOG_VERSION]
    strategies: list[_StrategyState]
    alerts: list[_AlertState]

    @model_validator(mode="after")
    def unique_ids(self):
        strategy_ids = [item.id for item in self.strategies]
        alert_ids = [item.id for item in self.alerts]
        if len(strategy_ids) != len(set(strategy_ids)):
            raise ValueError("strategy ids must be unique")
        if len(alert_ids) != len(set(alert_ids)):
            raise ValueError("alert ids must be unique")
        return self


class JsonCatalogRepository:
    """Atomic single-process JSON adapter for standalone and demo runtimes."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self._lock = RLock()

    def load(self) -> CatalogSnapshot | None:
        with self._lock:
            if not self.path.exists():
                return None
            try:
                state = _CatalogFile.model_validate_json(
                    self.path.read_text(encoding="utf-8")
                )
                return CatalogSnapshot(
                    strategies=tuple(item.to_domain() for item in state.strategies),
                    alerts=tuple(item.to_domain() for item in state.alerts),
                )
            except CatalogStateError:
                raise
            except Exception as exc:
                raise CatalogStateError(
                    f"Catalog state at {self.path} is invalid; startup stopped safely"
                ) from exc

    def save(self, snapshot: CatalogSnapshot) -> None:
        try:
            state = _CatalogFile(
                version=CATALOG_VERSION,
                strategies=[
                    _StrategyState.from_domain(item)
                    for item in sorted(snapshot.strategies, key=lambda value: value.id)
                ],
                alerts=[
                    _AlertState.from_domain(item)
                    for item in sorted(snapshot.alerts, key=lambda value: value.id)
                ],
            )
        except Exception as exc:
            raise CatalogStateError("Catalog snapshot is invalid") from exc
        encoded = state.model_dump_json(indent=2) + "\n"
        with self._lock:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            temporary = self.path.with_name(f".{self.path.name}.{uuid4().hex}.tmp")
            try:
                with temporary.open("x", encoding="utf-8", newline="\n") as handle:
                    handle.write(encoded)
                    handle.flush()
                    os.fsync(handle.fileno())
                os.replace(temporary, self.path)
            except Exception as exc:
                raise CatalogStateError(
                    f"Unable to persist catalog state at {self.path}"
                ) from exc
            finally:
                with suppress(OSError):
                    temporary.unlink()


class CatalogStore:
    """Thread-safe catalog service with commit-before-publish mutation semantics."""

    def __init__(
        self,
        repository: CatalogRepository,
        *,
        seed_alerts: Iterable[AlertRule] = (),
    ) -> None:
        self.repository = repository
        self._lock = RLock()
        restored = repository.load()
        if restored is None:
            restored = CatalogSnapshot(alerts=tuple(seed_alerts))
            repository.save(restored)
        self._strategies = {item.id: item for item in restored.strategies}
        self._alerts = {item.id: item for item in restored.alerts}

    def snapshot(self) -> CatalogSnapshot:
        with self._lock:
            return CatalogSnapshot(
                strategies=tuple(self._strategies.values()),
                alerts=tuple(self._alerts.values()),
            )

    def list_strategies(self) -> list[TradingStrategy]:
        with self._lock:
            return list(self._strategies.values())

    def get_strategy(self, strategy_id: str) -> TradingStrategy | None:
        with self._lock:
            return self._strategies.get(strategy_id)

    def add_strategy(self, strategy: TradingStrategy) -> None:
        with self._lock:
            if strategy.id in self._strategies:
                raise CatalogStateError(f"Strategy {strategy.id} already exists")
            strategies = {**self._strategies, strategy.id: strategy}
            self._commit(strategies, self._alerts)

    def delete_strategy(self, strategy_id: str) -> bool:
        with self._lock:
            if strategy_id not in self._strategies:
                return False
            strategies = dict(self._strategies)
            del strategies[strategy_id]
            self._commit(strategies, self._alerts)
            return True

    def list_alerts(self) -> list[AlertRule]:
        with self._lock:
            return list(self._alerts.values())

    def get_alert(self, alert_id: str) -> AlertRule | None:
        with self._lock:
            return self._alerts.get(alert_id)

    def add_alert(self, alert: AlertRule) -> None:
        with self._lock:
            if alert.id in self._alerts:
                raise CatalogStateError(f"Alert {alert.id} already exists")
            alerts = {**self._alerts, alert.id: alert}
            self._commit(self._strategies, alerts)

    def delete_alert(self, alert_id: str) -> bool:
        with self._lock:
            if alert_id not in self._alerts:
                return False
            alerts = dict(self._alerts)
            del alerts[alert_id]
            self._commit(self._strategies, alerts)
            return True

    def _commit(
        self,
        strategies: dict[str, TradingStrategy],
        alerts: dict[str, AlertRule],
    ) -> None:
        snapshot = CatalogSnapshot(
            strategies=tuple(strategies.values()),
            alerts=tuple(alerts.values()),
        )
        self.repository.save(snapshot)
        self._strategies = strategies
        self._alerts = alerts
