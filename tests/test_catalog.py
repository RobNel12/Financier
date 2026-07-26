"""Milestone 2 strategy and alert catalog durability tests."""

from __future__ import annotations

import json
from datetime import UTC, datetime, time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from financier.alerts import (
    AlertChannel,
    AlertCondition,
    AlertOperator,
    AlertRule,
    AlertSeverity,
)
from financier.app import create_app
from financier.catalog import (
    CatalogSnapshot,
    CatalogStateError,
    CatalogStore,
    JsonCatalogRepository,
    NullCatalogRepository,
)
from financier.config import get_settings
from financier.strategies import (
    PositionSizingRule,
    StrategyCondition,
    StrategyRiskControls,
    StrategyStatus,
    TradingStrategy,
)


def custom_strategy(
    strategy_id: str = "custom-strategy",
    *,
    status: StrategyStatus = StrategyStatus.draft,
) -> TradingStrategy:
    return TradingStrategy(
        id=strategy_id,
        name="Durable RSI strategy",
        version=2,
        symbols=["AAPL"],
        timeframe="1D",
        entry_conditions=[StrategyCondition("rsi_14", "below", 35.0)],
        exit_conditions=[StrategyCondition("rsi_14", "above", 65.0)],
        position_sizing=PositionSizingRule("fixed_notional", 2500.0, max_positions=3),
        risk_controls=StrategyRiskControls(
            stop_loss_pct=5.0,
            take_profit_pct=12.0,
            max_holding_bars=20,
            cooldown_bars=4,
        ),
        asset_types=["stock"],
        sessions=["regular"],
        backtest_assumptions={"slippage_bps": 5},
        status=status,
    )


def custom_alert(alert_id: str = "custom-alert") -> AlertRule:
    return AlertRule(
        id=alert_id,
        name="Durable AAPL threshold",
        symbols=["AAPL"],
        condition=AlertCondition(
            type="price",
            symbol="AAPL",
            operator=AlertOperator.above,
            threshold=250.0,
        ),
        evaluation_frequency_seconds=30,
        cooldown_seconds=120,
        channels=[AlertChannel("in_app")],
        enabled=True,
        severity=AlertSeverity.warning,
        quiet_hours=(time(21), time(6)),
        expires_at=datetime(2027, 1, 1, tzinfo=UTC),
    )


def test_json_catalog_round_trips_strategies_and_alerts(tmp_path: Path):
    repository = JsonCatalogRepository(tmp_path / "catalog-state.json")
    snapshot = CatalogSnapshot(
        strategies=(custom_strategy(),),
        alerts=(custom_alert(),),
    )

    repository.save(snapshot)
    restored = repository.load()

    assert restored is not None
    assert restored.strategies == snapshot.strategies
    assert restored.alerts == snapshot.alerts
    payload = json.loads(repository.path.read_text(encoding="utf-8"))
    assert payload["version"] == 1
    encoded = repository.path.read_text(encoding="utf-8").lower()
    assert "api_key" not in encoded
    assert "secret" not in encoded
    assert "live_authorized" not in encoded


def test_catalog_rejects_live_strategy_and_unknown_schema(tmp_path: Path):
    repository = JsonCatalogRepository(tmp_path / "catalog-state.json")

    with pytest.raises(CatalogStateError, match="snapshot is invalid"):
        repository.save(
            CatalogSnapshot(
                strategies=(custom_strategy(status=StrategyStatus.live),),
            )
        )

    repository.path.write_text(
        '{"version": 999, "strategies": [], "alerts": []}',
        encoding="utf-8",
    )
    with pytest.raises(CatalogStateError, match="startup stopped safely"):
        repository.load()


def test_catalog_store_does_not_publish_failed_mutation():
    class FailingRepository:
        def load(self):
            return CatalogSnapshot()

        def save(self, _snapshot):
            raise CatalogStateError("simulated storage failure")

    store = CatalogStore(FailingRepository())

    with pytest.raises(CatalogStateError, match="storage failure"):
        store.add_strategy(custom_strategy())

    assert store.list_strategies() == []


def test_strategy_alert_and_deletion_survive_application_restart(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
):
    monkeypatch.setenv("PERSIST_LOCAL_STATE", "true")
    get_settings.cache_clear()
    data_dir = tmp_path / "application-data"

    with TestClient(create_app(data_dir=data_dir)) as client:
        seeded_alerts = client.get("/api/v1/alerts").json()
        assert seeded_alerts
        deleted_alert_id = seeded_alerts[0]["id"]
        assert client.delete(f"/api/v1/alerts/{deleted_alert_id}").status_code == 200

        strategy = client.post(
            "/api/v1/strategies",
            json={
                "name": "Persistent API strategy",
                "symbols": ["aapl"],
                "entry_conditions": [
                    {"indicator": "rsi_14", "operator": "below", "value": 35}
                ],
                "exit_conditions": [
                    {"indicator": "rsi_14", "operator": "above", "value": 65}
                ],
                "position_sizing": {
                    "method": "fixed_notional",
                    "value": 1000,
                    "max_positions": 2,
                },
                "risk_controls": {"stop_loss_pct": 5, "cooldown_bars": 3},
            },
        )
        assert strategy.status_code == 201, strategy.text
        strategy_id = strategy.json()["id"]
        assert client.delete("/api/v1/strategies/rsi_reversion").status_code == 409

        alert = client.post(
            "/api/v1/alerts",
            json={
                "name": "Persistent API alert",
                "symbols": ["aapl"],
                "condition": {
                    "type": "price",
                    "symbol": "aapl",
                    "operator": "above",
                    "threshold": 250,
                },
            },
        )
        assert alert.status_code == 201, alert.text
        alert_id = alert.json()["id"]
        audit_events = client.get("/api/v1/audit?category=strategy").json()
        assert any(
            event["action"] == "created"
            and event["payload"]["strategy_id"] == strategy_id
            for event in audit_events
        )

        backtest = client.post(
            "/api/v1/backtest",
            json={"strategy_id": strategy_id, "symbol": "AAPL"},
        )
        assert backtest.status_code == 201, backtest.text
        assert backtest.json()["strategy_id"] == strategy_id

    with TestClient(create_app(data_dir=data_dir)) as client:
        strategies = client.get("/api/v1/strategies").json()
        alerts = client.get("/api/v1/alerts").json()

    assert any(item["id"] == strategy_id for item in strategies)
    assert any(item["id"] == alert_id for item in alerts)
    assert all(item["id"] != deleted_alert_id for item in alerts)
    assert (data_dir / "catalog-state.json").exists()


def test_strategy_api_rejects_non_executable_definition(tmp_path: Path):
    with TestClient(create_app(data_dir=tmp_path)) as client:
        response = client.post(
            "/api/v1/strategies",
            json={
                "name": "Invalid draft",
                "symbols": [],
                "entry_conditions": [
                    {"indicator": "imaginary_7", "operator": "roughly", "value": 5}
                ],
                "position_sizing": {"method": "unbounded", "value": 0},
                "risk_controls": {},
            },
        )
        alert_response = client.post(
            "/api/v1/alerts",
            json={
                "name": "Invalid alert",
                "symbols": ["AAPL"],
                "condition": {
                    "type": "imaginary_event",
                    "operator": "above",
                    "threshold": 1,
                },
            },
        )

    assert response.status_code == 422
    assert alert_response.status_code == 422


def test_catalog_write_failures_return_explicit_service_unavailable(tmp_path: Path):
    class FailingRepository:
        def load(self):
            return CatalogSnapshot()

        def save(self, _snapshot):
            raise CatalogStateError("simulated storage failure")

    store = CatalogStore(NullCatalogRepository())
    strategy = custom_strategy()
    store.add_strategy(strategy)
    store.repository = FailingRepository()

    with TestClient(create_app(data_dir=tmp_path)) as client:
        client.app.state.catalog_store = store
        deleted = client.delete(f"/api/v1/strategies/{strategy.id}")
        created_alert = client.post(
            "/api/v1/alerts",
            json={
                "name": "Cannot persist",
                "symbols": ["AAPL"],
                "condition": {
                    "type": "price",
                    "symbol": "AAPL",
                    "operator": "above",
                    "threshold": 250,
                },
            },
        )

    assert deleted.status_code == 503
    assert deleted.json()["detail"] == "Strategy catalog update failed"
    assert created_alert.status_code == 503
    assert created_alert.json()["detail"] == "Alert catalog update failed"
    assert store.get_strategy(strategy.id) == strategy


def test_ephemeral_app_instances_do_not_share_custom_catalog(tmp_path: Path):
    first = create_app(data_dir=tmp_path / "first")
    second = create_app(data_dir=tmp_path / "second")

    with TestClient(first) as client:
        created = client.post(
            "/api/v1/strategies",
            json={
                "name": "First app only",
                "symbols": ["AAPL"],
                "entry_conditions": [
                    {"indicator": "rsi_14", "operator": "below", "value": 30}
                ],
                "position_sizing": {"method": "fixed_notional", "value": 500},
                "risk_controls": {},
            },
        )
        assert created.status_code == 201
        strategy_id = created.json()["id"]

    with TestClient(second) as client:
        ids = {item["id"] for item in client.get("/api/v1/strategies").json()}

    assert strategy_id not in ids
