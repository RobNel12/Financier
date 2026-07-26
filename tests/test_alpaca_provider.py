"""Contract tests for Alpaca adapters using an in-process HTTP transport."""

import json
from decimal import Decimal

import httpx
import pytest

from financier.market.alpaca import (
    AlpacaMarketDataProvider,
    AlpacaTradingProvider,
    ProviderAPIError,
)
from financier.models import OrderSide, OrderType, TimeInForce, ValidatedOrder


@pytest.mark.asyncio
async def test_stock_quote_mapping():
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/v2/stocks/AAPL/quotes/latest"
        assert request.url.params["feed"] == "iex"
        return httpx.Response(
            200,
            json={
                "quote": {
                    "bp": 189.10,
                    "ap": 189.14,
                    "bs": 4,
                    "as": 7,
                    "t": "2026-07-22T18:00:00Z",
                }
            },
        )

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    provider = AlpacaMarketDataProvider(
        "key", "secret", "https://data.example", "https://paper.example", client=client
    )
    quote = await provider.get_quote("AAPL")
    assert quote.mid == Decimal("189.12")
    assert quote.source == "alpaca_iex"
    await provider.aclose()


@pytest.mark.asyncio
async def test_paper_account_mapping_is_environment_bound():
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/v2/account"
        return httpx.Response(
            200,
            json={
                "id": "acct-1",
                "equity": "101250.50",
                "cash": "51250.50",
                "buying_power": "102501.00",
                "long_market_value": "50000",
                "short_market_value": "0",
                "currency": "USD",
                "trading_blocked": False,
                "last_equity": "100000.00",
            },
        )

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    provider = AlpacaTradingProvider(
        "key", "secret", "https://paper.example", "paper", client=client
    )
    account = await provider.get_account()
    assert account.environment == "paper"
    assert account.equity == Decimal("101250.50")
    assert account.last_equity == Decimal("100000.00")
    assert account.market_value == Decimal("50000")
    await provider.aclose()


@pytest.mark.asyncio
async def test_paper_order_submit_cancel_and_close_contract():
    requests: list[tuple[str, str]] = []

    def order_payload(*, order_id: str, client_order_id: str, side: str, status: str):
        return {
            "id": order_id,
            "client_order_id": client_order_id,
            "symbol": "AAPL",
            "side": side,
            "type": "market",
            "qty": "2",
            "notional": None,
            "limit_price": None,
            "stop_price": None,
            "time_in_force": "day",
            "status": status,
            "filled_qty": "2" if status == "filled" else "0",
            "filled_avg_price": "190.25" if status == "filled" else None,
            "created_at": "2026-07-22T18:00:00Z",
            "updated_at": "2026-07-22T18:00:01Z",
        }

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append((request.method, request.url.path))
        if request.method == "POST" and request.url.path == "/v2/orders":
            body = json.loads(request.content)
            assert body == {
                "symbol": "AAPL",
                "side": "buy",
                "type": "market",
                "time_in_force": "day",
                "client_order_id": "client-1",
                "qty": "2",
            }
            return httpx.Response(
                200,
                json=order_payload(
                    order_id="order-1",
                    client_order_id="client-1",
                    side="buy",
                    status="accepted",
                ),
            )
        if request.method == "DELETE" and request.url.path == "/v2/orders/order-1":
            return httpx.Response(204)
        if request.method == "DELETE" and request.url.path == "/v2/positions/AAPL":
            return httpx.Response(
                200,
                json=order_payload(
                    order_id="close-1",
                    client_order_id="close-client-1",
                    side="sell",
                    status="filled",
                ),
            )
        return httpx.Response(404)

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    provider = AlpacaTradingProvider(
        "key", "secret", "https://paper.example", "paper", client=client
    )
    submitted = await provider.submit_order(
        ValidatedOrder(
            client_order_id="client-1",
            symbol="AAPL",
            side=OrderSide.buy,
            order_type=OrderType.market,
            qty=Decimal("2"),
            time_in_force=TimeInForce.day,
            environment="paper",
            strategy_id="strategy-1",
            proposal_id="prp-1",
        )
    )
    assert submitted.status.value == "pending"
    assert submitted.strategy_id == "strategy-1"
    assert submitted.proposal_id == "prp-1"

    await provider.cancel_order(submitted.id)
    closed = await provider.close_position("AAPL")
    assert closed.status.value == "filled"
    assert closed.side.value == "sell"
    assert requests == [
        ("POST", "/v2/orders"),
        ("DELETE", "/v2/orders/order-1"),
        ("DELETE", "/v2/positions/AAPL"),
    ]
    await provider.aclose()


@pytest.mark.asyncio
async def test_provider_reads_have_a_bounded_retry_budget():
    attempts = 0

    def handler(_request: httpx.Request) -> httpx.Response:
        nonlocal attempts
        attempts += 1
        return httpx.Response(503, json={"message": "temporary outage"})

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    provider = AlpacaTradingProvider(
        "key", "secret", "https://paper.example", "paper", client=client
    )
    with pytest.raises(ProviderAPIError) as captured:
        await provider.get_account()

    assert attempts == 3
    assert captured.value.code == "provider_unavailable"
    assert captured.value.retryable is True
    await provider.aclose()
