"""End-to-end API checks for shared state and live dashboard contracts."""

from collections import deque
from datetime import UTC, datetime
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from financier.api import market as market_api
from financier.app import app, create_app, create_market_stream_managers
from financier.config import Settings, get_settings
from financier.market.stream import BrowserSnapshot
from financier.models import MarketSnapshot
from financier.trading import reset_engine


def test_market_history_and_backtest_contracts():
    reset_engine()
    with TestClient(app) as client:
        bars = client.get("/api/v1/market/bars/AAPL", params={"days": 90})
        assert bars.status_code == 200
        assert len(bars.json()) >= 60

        result = client.post(
            "/api/v1/backtest",
            json={"strategy_id": "rsi_reversion", "symbol": "AAPL"},
        )
        assert result.status_code == 201
        payload = result.json()
        assert payload["warning"].startswith("Backtested performance")
        assert payload["monthly_returns"]


def test_quote_contract_reports_freshness_metadata():
    reset_engine()
    with TestClient(app) as client:
        response = client.get("/api/v1/market/quote/SPY")

    assert response.status_code == 200
    payload = response.json()
    assert payload["age_seconds"] >= 0
    assert payload["stale_after_seconds"] > 0
    assert payload["is_stale"] is False


def test_strategy_evaluation_endpoint_calls_the_deterministic_evaluator():
    with TestClient(app) as client:
        response = client.post(
            "/api/v1/strategies/ma_crossover/evaluate/SPY",
            params={"days": 300},
        )

    assert response.status_code == 200, response.text
    payload = response.json()
    assert "signal" in payload
    assert payload["signal"] is None or payload["signal"]["strategy_id"] == "ma_crossover"


def test_order_fill_updates_shared_account_and_positions():
    with TestClient(app) as client:
        before = client.get("/api/v1/trading/account").json()
        proposal_response = client.post(
            "/api/v1/trading/proposals",
            json={
                "symbol": "AAPL",
                "side": "buy",
                "order_type": "market",
                "qty": 10,
            },
        )
        assert proposal_response.status_code == 201, proposal_response.text
        proposal = proposal_response.json()
        assert proposal["status"] == "ready"
        assert proposal["risk_allowed"] is True

        approval = client.post(
            f"/api/v1/trading/proposals/{proposal['id']}/approve"
        )
        assert approval.status_code == 200, approval.text
        assert approval.json()["proposal"]["status"] == "submitted"
        assert approval.json()["order"]["proposal_id"] == proposal["id"]

        orders = client.get("/api/v1/trading/orders").json()
        positions = client.get("/api/v1/trading/positions").json()
        after = client.get("/api/v1/trading/account").json()
        audit = client.get("/api/v1/audit", params={"limit": 20}).json()

        assert len(orders) == 1
        assert positions[0]["symbol"] == "AAPL"
        assert positions[0]["qty"] == 10
        assert after["cash"] < before["cash"]
        correlated = [
            event for event in audit if event["correlation_id"] == proposal["id"]
        ]
        assert {event["category"] for event in correlated} >= {
            "trade_proposal",
            "risk_decision",
            "user_approval",
            "order",
        }


def test_direct_order_submission_requires_server_side_approval():
    with TestClient(app) as client:
        response = client.post(
            "/api/v1/trading/order",
            json={
                "symbol": "AAPL",
                "side": "buy",
                "order_type": "market",
                "qty": 1,
            },
        )

    assert response.status_code == 403
    assert "create and approve a trade proposal" in response.json()["detail"]


def test_blocked_proposal_cannot_reach_the_demo_broker():
    with TestClient(app) as client:
        proposed = client.post(
            "/api/v1/trading/proposals",
            json={
                "symbol": "AAPL",
                "side": "buy",
                "order_type": "market",
                "qty": 1000,
            },
        )
        assert proposed.status_code == 201
        proposal = proposed.json()
        assert proposal["status"] == "blocked"
        assert proposal["risk_allowed"] is False
        assert "exceeds limit" in proposal["risk_reasons"][0]

        approval = client.post(
            f"/api/v1/trading/proposals/{proposal['id']}/approve"
        )
        assert approval.status_code == 400
        assert client.get("/api/v1/trading/orders").json() == []


def test_user_can_reject_a_trade_proposal_before_submission():
    with TestClient(app) as client:
        proposed = client.post(
            "/api/v1/trading/proposals",
            json={
                "symbol": "AAPL",
                "side": "buy",
                "order_type": "market",
                "qty": 1,
            },
        ).json()
        rejected = client.post(
            f"/api/v1/trading/proposals/{proposed['id']}/reject"
        )

        assert rejected.status_code == 200
        assert rejected.json()["status"] == "rejected"
        assert client.get("/api/v1/trading/orders").json() == []


def test_invalid_order_shape_is_rejected():
    reset_engine()
    with TestClient(app) as client:
        response = client.post(
            "/api/v1/trading/order",
            json={"symbol": "AAPL", "side": "buy", "order_type": "market"},
        )
        assert response.status_code == 422


def test_market_websocket_emits_normalized_snapshot():
    reset_engine()
    with TestClient(app) as client:
        with client.websocket_connect("/api/v1/market/stream?symbols=AAPL") as socket:
            event = socket.receive_json()
            assert event["kind"] == "snapshot"
            assert event["symbol"] == "AAPL"
            assert event["sequence"] == 1
            assert event["payload"]["last_price"] > 0


@pytest.mark.asyncio
async def test_upstream_browser_stream_marks_seed_connecting_then_first_event_connected(
    monkeypatch,
):
    def snapshot(price: str, source: str) -> MarketSnapshot:
        value = Decimal(price)
        return MarketSnapshot(
            symbol="AAPL",
            last_price=value,
            prev_close=Decimal("189"),
            change=value - Decimal("189"),
            change_pct=Decimal("1"),
            day_high=value + Decimal("1"),
            day_low=value - Decimal("1"),
            volume=Decimal("1000000"),
            timestamp=datetime(2026, 7, 22, 18, tzinfo=UTC),
            source=source,
        )

    class CapturingWebSocket:
        def __init__(self) -> None:
            self.events: list[dict] = []

        async def send_json(self, event: dict) -> None:
            self.events.append(event)

    sessions = []

    class FakeSession:
        def __init__(self, **_kwargs) -> None:
            self.updates = deque(
                [
                    BrowserSnapshot(sequence=2, snapshot=snapshot("191", "alpaca_iex")),
                    BrowserSnapshot(sequence=3, snapshot=snapshot("192", "alpaca_iex")),
                ]
            )
            self.closed = False
            sessions.append(self)

        async def start(self) -> list[BrowserSnapshot]:
            return [BrowserSnapshot(sequence=1, snapshot=snapshot("190", "alpaca_rest"))]

        async def next_snapshot(self) -> BrowserSnapshot:
            if self.updates:
                return self.updates.popleft()
            raise WebSocketDisconnect()

        async def close(self) -> None:
            self.closed = True

    monkeypatch.setattr(market_api, "UpstreamSnapshotSession", FakeSession)
    websocket = CapturingWebSocket()

    with pytest.raises(WebSocketDisconnect):
        await market_api._stream_upstream_snapshots(
            websocket,
            provider=object(),
            managers={},
            symbols=["AAPL"],
            stale_after_seconds=1,
        )

    assert [event["kind"] for event in websocket.events] == [
        "snapshot",
        "status",
        "status",
        "snapshot",
        "snapshot",
    ]
    assert [
        event["payload"]["state"]
        for event in websocket.events
        if event["kind"] == "status"
    ] == ["connecting", "connected"]
    assert sessions[0].closed is True


def test_market_stream_health_is_explicitly_simulated_in_demo_mode():
    reset_engine()
    with TestClient(app) as client:
        response = client.get("/api/v1/market/stream/health")

    assert response.status_code == 200
    assert response.json() == {"mode": "demo", "status": "simulated", "feeds": {}}


def test_market_data_readiness_lists_only_missing_configuration_names(monkeypatch, tmp_path):
    monkeypatch.setenv("FINANCIER_ENV_FILE", str(tmp_path / "missing.env"))
    get_settings.cache_clear()
    reset_engine()
    try:
        with TestClient(app) as client:
            response = client.get("/api/v1/market/readiness")
    finally:
        get_settings.cache_clear()

    assert response.status_code == 200
    payload = response.json()
    assert payload["status"] == "configuration_required"
    assert payload["market_data"]["mode"] == "simulated"
    assert payload["market_data"]["credentials_configured"] is False
    assert payload["execution"] == {"mode": "paper", "live_enabled": False}
    assert payload["requirements"] == [
        "ALPACA_PAPER_API_KEY",
        "ALPACA_PAPER_API_SECRET",
    ]
    assert "key" not in payload and "secret" not in payload


def test_trade_update_stream_health_is_explicitly_simulated_in_demo_mode():
    reset_engine()
    with TestClient(app) as client:
        response = client.get("/api/v1/trading/stream/health")

    assert response.status_code == 200
    assert response.json() == {
        "mode": "demo",
        "environment": "paper",
        "status": "simulated",
        "stream": None,
    }


def test_market_stream_lifecycle_uses_separate_stock_and_crypto_endpoints(monkeypatch):
    connectors = []

    class CapturingConnector:
        def __init__(self, **kwargs):
            self.options = kwargs
            connectors.append(self)

    class CapturingManager:
        def __init__(self, connector, **kwargs):
            self.connector = connector
            self.options = kwargs

    monkeypatch.setattr("financier.app.AlpacaStreamConnector", CapturingConnector)
    monkeypatch.setattr("financier.app.MarketStreamManager", CapturingManager)
    settings = Settings(
        _env_file=None,
        demo_mode=False,
        alpaca_paper_api_key="paper-key",
        alpaca_paper_api_secret="paper-secret",
        alpaca_data_feed="iex",
        market_data_stream_symbol_limit=17,
    )

    managers = create_market_stream_managers(settings)

    assert set(managers) == {"stock", "crypto"}
    assert [connector.options["endpoint"] for connector in connectors] == [
        "v2/iex",
        "v1beta3/crypto/us",
    ]
    assert all(manager.options["symbol_limit"] == 17 for manager in managers.values())
    assert all(connector.options["api_key"] == "paper-key" for connector in connectors)


def test_application_startup_refuses_live_execution_configuration(monkeypatch, tmp_path):
    unsafe = Settings(
        _env_file=None,
        demo_mode=False,
        trading_mode="live",
        enable_live_trading=True,
        alpaca_paper_api_key="paper-key",
        alpaca_paper_api_secret="paper-secret",
    )
    monkeypatch.setattr("financier.app.get_settings", lambda: unsafe)
    live_configured_app = create_app(data_dir=tmp_path)

    with pytest.raises(RuntimeError, match="Live execution is unavailable"):
        with TestClient(live_configured_app):
            pass
