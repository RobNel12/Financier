"""Milestone 2 restart durability and fail-closed persistence tests."""

from __future__ import annotations

import json
from decimal import Decimal
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from financier.app import create_app
from financier.audit import AuditStore
from financier.config import get_settings
from financier.market import get_demo_market_provider, get_demo_trading_provider
from financier.models import (
    OrderSide,
    OrderType,
    ProposalStatus,
    TimeInForce,
    TradeProposal,
    ValidatedOrder,
)
from financier.persistence import (
    JsonTradingStateRepository,
    TradingStateError,
    TradingStateSnapshot,
)
from financier.risk import RiskPolicy
from financier.trading import TradingConfig, TradingEngine


def proposal(proposal_id: str = "proposal-1") -> TradeProposal:
    return TradeProposal(
        id=proposal_id,
        correlation_id=proposal_id,
        order=ValidatedOrder(
            client_order_id="client-1",
            symbol="AAPL",
            side=OrderSide.buy,
            order_type=OrderType.market,
            qty=Decimal("1"),
            time_in_force=TimeInForce.day,
            environment="paper",
            proposal_id=proposal_id,
        ),
        status=ProposalStatus.ready,
        risk_allowed=True,
    )


def test_json_repository_round_trips_versioned_non_secret_state(tmp_path: Path):
    path = tmp_path / "trading-state.json"
    repository = JsonTradingStateRepository(path)
    policy = RiskPolicy(
        max_order_notional=Decimal("1234.56"),
        allowed_symbols={"AAPL", "MSFT"},
        denied_symbols={"GME"},
    )
    snapshot = TradingStateSnapshot(
        mode="analysis",
        paper_test_passed=True,
        kill_switch_active=True,
        risk_policy=policy,
        proposals=(proposal(),),
        portfolio_peak=Decimal("101234.56"),
    )

    repository.save(snapshot)
    restored = repository.load()

    assert restored is not None
    assert restored.mode == "analysis"
    assert restored.paper_test_passed is True
    assert restored.kill_switch_active is True
    assert restored.risk_policy.max_order_notional == Decimal("1234.56")
    assert restored.risk_policy.allowed_symbols == {"AAPL", "MSFT"}
    assert restored.proposals[0].order.qty == Decimal("1")
    assert restored.portfolio_peak == Decimal("101234.56")
    encoded = path.read_text(encoding="utf-8")
    assert '"version": 1' in encoded
    assert "live_authorized" not in encoded
    assert "api_key" not in encoded
    assert "secret" not in encoded


def test_json_repository_rejects_live_or_corrupt_state(tmp_path: Path):
    repository = JsonTradingStateRepository(tmp_path / "trading-state.json")
    with pytest.raises(TradingStateError, match="analysis and paper"):
        repository.save(
            TradingStateSnapshot(
                mode="live",
                paper_test_passed=True,
                kill_switch_active=False,
                risk_policy=RiskPolicy(),
            )
        )

    repository.path.write_text('{"version": 1, "mode": "live"}', encoding="utf-8")
    with pytest.raises(TradingStateError, match="analysis or paper"):
        repository.load()


def test_json_repository_rejects_untyped_risk_values(tmp_path: Path):
    repository = JsonTradingStateRepository(tmp_path / "trading-state.json")
    repository.save(
        TradingStateSnapshot(
            mode="paper",
            paper_test_passed=False,
            kill_switch_active=False,
            risk_policy=RiskPolicy(),
        )
    )
    payload = json.loads(repository.path.read_text(encoding="utf-8"))
    payload["risk_policy"]["allow_short_selling"] = "false"
    repository.path.write_text(json.dumps(payload), encoding="utf-8")

    with pytest.raises(TradingStateError, match="allow_short_selling must be a boolean"):
        repository.load()


@pytest.mark.asyncio
async def test_engine_restores_policy_proposals_mode_kill_switch_and_peak(tmp_path: Path):
    repository = JsonTradingStateRepository(tmp_path / "trading-state.json")
    engine = TradingEngine(
        market_provider=get_demo_market_provider(),
        trading_provider=get_demo_trading_provider(),
        config=TradingConfig(mode="paper"),
        audit_store=AuditStore(),
        state_repository=repository,
    )
    engine.risk_policy = RiskPolicy(max_order_notional=Decimal("4321"))
    created = await engine.create_proposal(proposal().order)
    engine.record_paper_test_passed()
    await engine.activate_kill_switch("test", "restart drill")
    assert engine.set_mode("analysis", actor="test") is True

    restarted = TradingEngine(
        market_provider=get_demo_market_provider(),
        trading_provider=get_demo_trading_provider(),
        config=TradingConfig(mode="paper"),
        audit_store=AuditStore(),
        state_repository=repository,
    )

    assert restarted.config.mode == "analysis"
    assert restarted.config.paper_test_passed is True
    assert restarted.config.kill_switch_active is True
    assert restarted.config.live_authorized is False
    assert restarted.risk_policy.max_order_notional == Decimal("4321")
    assert restarted.get_proposal(created.id) is not None
    restored_snapshot = repository.load()
    assert restored_snapshot is not None
    assert restored_snapshot.portfolio_peak == Decimal("100000")


def test_api_state_survives_application_restart(monkeypatch, tmp_path: Path):
    monkeypatch.setenv("PERSIST_LOCAL_STATE", "true")
    get_settings.cache_clear()
    data_dir = tmp_path / "application-data"

    with TestClient(create_app(data_dir=data_dir)) as client:
        policy = client.post(
            "/api/v1/risk/policy",
            json={"max_order_notional": 1234},
        )
        assert policy.status_code == 200
        created = client.post(
            "/api/v1/trading/proposals",
            json={
                "symbol": "AAPL",
                "side": "buy",
                "order_type": "market",
                "qty": 1,
            },
        )
        assert created.status_code == 201
        proposal_id = created.json()["id"]
        mode = client.post("/api/v1/trading/mode/set/analysis")
        assert mode.status_code == 200

    with TestClient(create_app(data_dir=data_dir)) as client:
        assert client.get("/api/v1/risk/policy").json()["max_order_notional"] == 1234
        proposals = client.get("/api/v1/trading/proposals").json()
        assert [item["id"] for item in proposals] == [proposal_id]
        restored_mode = client.get("/api/v1/trading/mode").json()
        assert restored_mode["mode"] == "analysis"
        assert restored_mode["live_authorized"] is False

    assert (data_dir / "trading-state.json").exists()
