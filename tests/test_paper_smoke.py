"""Safety and order-construction tests for the opt-in real paper drill."""

from __future__ import annotations

import json
from decimal import Decimal

import httpx
import pytest

from financier.config import Settings
from financier.paper_smoke import (
    CONFIRMATION_PHRASE,
    PaperSmokeConfig,
    PaperSmokeError,
    _create_probe_order,
    validate_paper_smoke_settings,
)


def paper_settings(**overrides) -> Settings:
    values = {
        "demo_mode": False,
        "trading_mode": "paper",
        "enable_live_trading": False,
        "require_trade_approval": True,
        "alpaca_paper_api_key": "paper-key",
        "alpaca_paper_api_secret": "paper-secret",
        "alpaca_paper_trading_host": "https://paper-api.alpaca.markets",
        "alpaca_live_trading_host": "https://api.alpaca.markets",
    }
    values.update(overrides)
    return Settings(_env_file=None, **values)


def confirmed_config(**overrides) -> PaperSmokeConfig:
    values = {"confirmation": CONFIRMATION_PHRASE}
    values.update(overrides)
    return PaperSmokeConfig(**values)


def test_paper_smoke_accepts_only_explicit_safe_paper_configuration():
    validate_paper_smoke_settings(paper_settings(), confirmed_config())


@pytest.mark.parametrize(
    ("settings", "config", "message"),
    [
        (paper_settings(), PaperSmokeConfig(), "Explicit confirmation"),
        (paper_settings(demo_mode=True), confirmed_config(), "DEMO_MODE=false"),
        (paper_settings(trading_mode="analysis"), confirmed_config(), "TRADING_MODE"),
        (
            paper_settings(enable_live_trading=True),
            confirmed_config(),
            "ENABLE_LIVE_TRADING",
        ),
        (
            paper_settings(require_trade_approval=False),
            confirmed_config(),
            "REQUIRE_TRADE_APPROVAL",
        ),
        (
            paper_settings(alpaca_paper_api_secret=""),
            confirmed_config(),
            "credentials",
        ),
        (
            paper_settings(
                alpaca_paper_trading_host="https://paper-api.alpaca.markets.evil.example"
            ),
            confirmed_config(),
            "paper-api.alpaca.markets",
        ),
        (
            paper_settings(
                alpaca_paper_trading_host="http://paper-api.alpaca.markets"
            ),
            confirmed_config(),
            "paper-api.alpaca.markets",
        ),
        (
            paper_settings(
                alpaca_live_trading_host="https://paper-api.alpaca.markets"
            ),
            confirmed_config(),
            "remain separate",
        ),
        (paper_settings(), confirmed_config(symbol="SPY"), "restricted"),
        (paper_settings(), confirmed_config(budget=Decimal("24")), "budget must be"),
        (paper_settings(), confirmed_config(budget=Decimal("51")), "budget must be"),
    ],
)
def test_paper_smoke_fails_closed(settings, config, message):
    with pytest.raises(PaperSmokeError, match=message):
        validate_paper_smoke_settings(settings, config)


@pytest.mark.asyncio
async def test_probe_order_is_low_value_non_marketable_and_uses_approval_flow():
    requests: list[tuple[str, str, dict | None]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        payload = json.loads(request.content) if request.content else None
        requests.append((request.method, request.url.path, payload))
        if request.url.path.endswith("/market/quote/BTC"):
            return httpx.Response(
                200,
                json={"bid": 100, "ask": 102, "is_stale": False},
            )
        if request.url.path.endswith("/trading/proposals"):
            return httpx.Response(
                201,
                json={
                    "id": "proposal-1",
                    "status": "ready",
                    "risk_allowed": True,
                    "risk_reasons": [],
                },
            )
        if request.url.path.endswith("/trading/proposals/proposal-1/approve"):
            return httpx.Response(
                200,
                json={
                    "proposal": {"id": "proposal-1"},
                    "order": {
                        "id": "order-1",
                        "client_order_id": "client-1",
                        "status": "pending",
                    },
                },
            )
        raise AssertionError(f"Unexpected request: {request.method} {request.url}")

    async with httpx.AsyncClient(
        transport=httpx.MockTransport(handler),
        base_url="http://paper-smoke.local",
    ) as client:
        order = await _create_probe_order(
            client,
            symbol="BTC",
            budget=Decimal("25"),
            run_id="run-1",
        )

    proposal_payload = requests[1][2]
    assert order["id"] == "order-1"
    assert proposal_payload is not None
    assert proposal_payload["order_type"] == "limit"
    assert Decimal(proposal_payload["limit_price"]) == Decimal("50.00")
    assert Decimal(proposal_payload["qty"]) * Decimal("102") < Decimal("26")
    assert (
        Decimal(proposal_payload["qty"]) * Decimal(proposal_payload["limit_price"])
        >= Decimal("10")
    )
    assert proposal_payload["time_in_force"] == "gtc"
    assert proposal_payload["strategy_id"] == "paper-smoke-run-1"
    assert [request[:2] for request in requests] == [
        ("GET", "/api/v1/market/quote/BTC"),
        ("POST", "/api/v1/trading/proposals"),
        ("POST", "/api/v1/trading/proposals/proposal-1/approve"),
    ]


@pytest.mark.asyncio
async def test_probe_rejects_subminimum_cost_basis_before_creating_proposal():
    requests: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request.url.path)
        return httpx.Response(
            200,
            json={"bid": 100, "ask": 102, "is_stale": False},
        )

    async with httpx.AsyncClient(
        transport=httpx.MockTransport(handler),
        base_url="http://paper-smoke.local",
    ) as client:
        with pytest.raises(PaperSmokeError, match="Alpaca's \\$10 minimum"):
            await _create_probe_order(
                client,
                symbol="BTC",
                budget=Decimal("5"),
                run_id="run-1",
            )

    assert requests == ["/api/v1/market/quote/BTC"]
