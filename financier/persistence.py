"""Versioned persistence for non-secret trading runtime state.

The deterministic trading engine depends only on ``TradingStateRepository``.
The local JSON adapter is the first Milestone 2 implementation for the
standalone desktop. It uses atomic replacement and never stores credentials or
live-trading authorization.
"""

from __future__ import annotations

import json
import os
from contextlib import suppress
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from threading import RLock
from typing import Protocol
from uuid import uuid4

from .models import TradeProposal
from .risk import RiskPolicy

STATE_VERSION = 1
SAFE_MODES = {"analysis", "paper"}
_DECIMAL_RISK_FIELDS = {
    "max_order_notional",
    "max_position_percent",
    "max_daily_loss",
    "max_portfolio_drawdown_pct",
    "max_gross_exposure_pct",
    "max_sector_exposure_pct",
    "min_available_cash",
    "max_price_deviation_pct",
}
_RISK_FIELDS = {
    "max_order_notional",
    "max_position_percent",
    "require_stop_loss",
    "max_daily_loss",
    "max_portfolio_drawdown_pct",
    "max_open_positions",
    "max_gross_exposure_pct",
    "max_sector_exposure_pct",
    "min_available_cash",
    "allow_short_selling",
    "allow_extended_hours",
    "market_hours_only",
    "max_trades_per_day",
    "stale_quote_threshold_seconds",
    "max_price_deviation_pct",
    "allowed_symbols",
    "denied_symbols",
}
_BOOLEAN_RISK_FIELDS = {
    "require_stop_loss",
    "allow_short_selling",
    "allow_extended_hours",
    "market_hours_only",
}
_INTEGER_RISK_FIELDS = {
    "max_open_positions",
    "max_trades_per_day",
    "stale_quote_threshold_seconds",
}


class TradingStateError(RuntimeError):
    """Raised when durable trading state is invalid or cannot be written."""


@dataclass(frozen=True)
class TradingStateSnapshot:
    mode: str
    paper_test_passed: bool
    kill_switch_active: bool
    risk_policy: RiskPolicy
    proposals: tuple[TradeProposal, ...] = ()
    portfolio_peak: Decimal | None = None


class TradingStateRepository(Protocol):
    def load(self) -> TradingStateSnapshot | None:
        """Return the last durable snapshot, or None when no state exists."""

    def save(self, snapshot: TradingStateSnapshot) -> None:
        """Atomically replace the durable snapshot."""


class NullTradingStateRepository:
    """No-op adapter used when persistence is explicitly disabled."""

    def load(self) -> TradingStateSnapshot | None:
        return None

    def save(self, snapshot: TradingStateSnapshot) -> None:
        del snapshot


class JsonTradingStateRepository:
    """Atomic, process-local JSON persistence for standalone desktop state."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self._lock = RLock()

    def load(self) -> TradingStateSnapshot | None:
        with self._lock:
            if not self.path.exists():
                return None
            try:
                payload = json.loads(self.path.read_text(encoding="utf-8"))
                return _snapshot_from_payload(payload)
            except TradingStateError:
                raise
            except Exception as exc:
                raise TradingStateError(
                    f"Trading state at {self.path} is invalid; startup stopped safely"
                ) from exc

    def save(self, snapshot: TradingStateSnapshot) -> None:
        payload = _snapshot_to_payload(snapshot)
        encoded = json.dumps(payload, indent=2, sort_keys=True) + "\n"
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
                raise TradingStateError(
                    f"Unable to persist trading state at {self.path}"
                ) from exc
            finally:
                with suppress(OSError):
                    temporary.unlink()


def _snapshot_to_payload(snapshot: TradingStateSnapshot) -> dict:
    if snapshot.mode not in SAFE_MODES:
        raise TradingStateError("Only analysis and paper modes may be persisted")
    if snapshot.portfolio_peak is not None and (
        not snapshot.portfolio_peak.is_finite() or snapshot.portfolio_peak < 0
    ):
        raise TradingStateError("Portfolio peak must be finite and non-negative")
    for proposal in snapshot.proposals:
        if proposal.order.environment != "paper":
            raise TradingStateError("Only paper proposals may be persisted")
    return {
        "version": STATE_VERSION,
        "updated_at": datetime.now(UTC).isoformat(),
        "mode": snapshot.mode,
        "paper_test_passed": snapshot.paper_test_passed,
        "kill_switch_active": snapshot.kill_switch_active,
        "portfolio_peak": (
            str(snapshot.portfolio_peak) if snapshot.portfolio_peak is not None else None
        ),
        "risk_policy": _risk_policy_to_payload(snapshot.risk_policy),
        "proposals": [
            proposal.model_dump(mode="json") for proposal in snapshot.proposals
        ],
    }


def _snapshot_from_payload(payload: object) -> TradingStateSnapshot:
    if not isinstance(payload, dict) or payload.get("version") != STATE_VERSION:
        raise TradingStateError("Unsupported or missing trading-state version")
    mode = payload.get("mode")
    if mode not in SAFE_MODES:
        raise TradingStateError("Persisted trading mode must be analysis or paper")
    raw_proposals = payload.get("proposals", [])
    if not isinstance(raw_proposals, list):
        raise TradingStateError("Persisted proposals must be a list")
    proposals = tuple(TradeProposal.model_validate(item) for item in raw_proposals)
    if any(proposal.order.environment != "paper" for proposal in proposals):
        raise TradingStateError("Persisted proposals must remain paper-only")
    raw_peak = payload.get("portfolio_peak")
    portfolio_peak = Decimal(str(raw_peak)) if raw_peak is not None else None
    if portfolio_peak is not None and (
        not portfolio_peak.is_finite() or portfolio_peak < 0
    ):
        raise TradingStateError(
            "Persisted portfolio peak must be finite and non-negative"
        )
    return TradingStateSnapshot(
        mode=mode,
        paper_test_passed=_required_bool(payload, "paper_test_passed"),
        kill_switch_active=_required_bool(payload, "kill_switch_active"),
        risk_policy=_risk_policy_from_payload(payload.get("risk_policy")),
        proposals=proposals,
        portfolio_peak=portfolio_peak,
    )


def _risk_policy_to_payload(policy: RiskPolicy) -> dict:
    payload = {}
    for name in _RISK_FIELDS:
        value = getattr(policy, name)
        if name in _DECIMAL_RISK_FIELDS:
            payload[name] = str(value)
        elif name in {"allowed_symbols", "denied_symbols"}:
            payload[name] = sorted(value)
        else:
            payload[name] = value
    return payload


def _risk_policy_from_payload(payload: object) -> RiskPolicy:
    if not isinstance(payload, dict) or set(payload) != _RISK_FIELDS:
        raise TradingStateError("Persisted risk policy has an invalid schema")
    values = dict(payload)
    for name in _DECIMAL_RISK_FIELDS:
        value = Decimal(str(values[name]))
        if not value.is_finite() or value < 0:
            raise TradingStateError(f"Persisted {name} must be a non-negative number")
        values[name] = value
    for name in _BOOLEAN_RISK_FIELDS:
        if not isinstance(values[name], bool):
            raise TradingStateError(f"Persisted {name} must be a boolean")
    for name in _INTEGER_RISK_FIELDS:
        if isinstance(values[name], bool) or not isinstance(values[name], int):
            raise TradingStateError(f"Persisted {name} must be an integer")
        if values[name] < 1:
            raise TradingStateError(f"Persisted {name} must be positive")
    for name in ("allowed_symbols", "denied_symbols"):
        raw_symbols = values[name]
        if not isinstance(raw_symbols, list) or not all(
            isinstance(symbol, str) and bool(symbol.strip()) for symbol in raw_symbols
        ):
            raise TradingStateError(f"Persisted {name} must be a list of symbols")
        values[name] = {symbol.strip().upper() for symbol in raw_symbols}
    try:
        return RiskPolicy(**values)
    except (TypeError, ValueError) as exc:
        raise TradingStateError("Persisted risk policy is invalid") from exc


def _required_bool(payload: dict, name: str) -> bool:
    value = payload.get(name)
    if not isinstance(value, bool):
        raise TradingStateError(f"Persisted {name} must be a boolean")
    return value
