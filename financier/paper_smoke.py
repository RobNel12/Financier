"""Opt-in Alpaca paper-account restart and reconnect drill.

This module is deliberately outside the default test suite. It creates one
low-value, non-marketable crypto limit order in an Alpaca paper account,
forces the production trade-update stream through its reconnect path, restarts
the FastAPI lifespan twice, proves that the client order remains unique, and
cancels the probe order.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
import time
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import asdict, dataclass
from decimal import ROUND_DOWN, Decimal
from pathlib import Path
from typing import Any
from urllib.parse import urlparse
from uuid import uuid4

import httpx
from fastapi import FastAPI

from .app import create_app
from .config import Settings, get_settings

CONFIRMATION_PHRASE = "PLACE_ONE_REVERSIBLE_PAPER_ORDER"
PAPER_TRADING_HOST = "paper-api.alpaca.markets"
SUPPORTED_SYMBOLS = {"BTC", "ETH"}
MINIMUM_ORDER_COST_BASIS = Decimal("10")
MINIMUM_PROBE_BUDGET = Decimal("25")
MAXIMUM_PROBE_BUDGET = Decimal("50")
OPEN_ORDER_STATUSES = {"new", "pending", "partially_filled"}
TERMINAL_ORDER_STATUSES = {"canceled", "expired", "rejected"}


class PaperSmokeError(RuntimeError):
    """A safe, human-readable failure from the opt-in paper drill."""


@dataclass(frozen=True)
class PaperSmokeConfig:
    symbol: str = "BTC"
    budget: Decimal = MINIMUM_PROBE_BUDGET
    timeout_seconds: float = 45.0
    confirmation: str = ""


@dataclass(frozen=True)
class PaperSmokeResult:
    run_id: str
    symbol: str
    broker_order_id: str
    client_order_id: str
    reconnect_count: int
    restarts_verified: int
    final_status: str
    evidence_dir: str


def validate_paper_smoke_settings(settings: Settings, config: PaperSmokeConfig) -> None:
    """Fail closed unless this is an explicitly confirmed Alpaca paper run."""
    if config.confirmation != CONFIRMATION_PHRASE:
        raise PaperSmokeError(
            f"Explicit confirmation required: --confirm {CONFIRMATION_PHRASE}"
        )
    if settings.demo_mode:
        raise PaperSmokeError("Set DEMO_MODE=false to run the real paper-account drill")
    if settings.trading_mode != "paper":
        raise PaperSmokeError("TRADING_MODE must be paper")
    if settings.enable_live_trading:
        raise PaperSmokeError("ENABLE_LIVE_TRADING must be false")
    if not settings.require_trade_approval:
        raise PaperSmokeError("REQUIRE_TRADE_APPROVAL must be true")
    if not settings.paper_host_configured:
        raise PaperSmokeError("Alpaca paper credentials are not configured")
    paper_host = urlparse(settings.alpaca_paper_trading_host)
    if paper_host.scheme != "https" or paper_host.hostname != PAPER_TRADING_HOST:
        raise PaperSmokeError(
            "ALPACA_PAPER_TRADING_HOST must be https://paper-api.alpaca.markets"
        )
    if urlparse(settings.alpaca_live_trading_host).hostname == PAPER_TRADING_HOST:
        raise PaperSmokeError("Paper and live trading hosts must remain separate")
    symbol = config.symbol.upper().removesuffix("/USD")
    if symbol not in SUPPORTED_SYMBOLS:
        allowed = ", ".join(sorted(SUPPORTED_SYMBOLS))
        raise PaperSmokeError(f"Smoke symbols are restricted to: {allowed}")
    if not MINIMUM_PROBE_BUDGET <= config.budget <= MAXIMUM_PROBE_BUDGET:
        raise PaperSmokeError(
            "Paper smoke budget must be between "
            f"${MINIMUM_PROBE_BUDGET} and ${MAXIMUM_PROBE_BUDGET}"
        )
    if config.timeout_seconds < 5 or config.timeout_seconds > 180:
        raise PaperSmokeError("Timeout must be between 5 and 180 seconds")


@asynccontextmanager
async def _application_session(
    data_dir: Path,
) -> AsyncIterator[tuple[FastAPI, httpx.AsyncClient]]:
    app = create_app(data_dir=data_dir)
    async with app.router.lifespan_context(app):
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(
            transport=transport,
            base_url="http://paper-smoke.local",
            timeout=20,
        ) as client:
            yield app, client


async def _request_json(
    client: httpx.AsyncClient,
    method: str,
    path: str,
    **kwargs: Any,
) -> Any:
    response = await client.request(method, path, **kwargs)
    if response.is_error:
        try:
            detail = response.json()
        except ValueError:
            detail = response.text[:500]
        raise PaperSmokeError(f"{method} {path} failed ({response.status_code}): {detail}")
    if response.status_code == 204 or not response.content:
        return None
    return response.json()


async def _wait_for_stream(
    client: httpx.AsyncClient,
    *,
    timeout_seconds: float,
    minimum_reconnects: int = 0,
) -> dict[str, Any]:
    deadline = time.monotonic() + timeout_seconds
    last: dict[str, Any] = {}
    while time.monotonic() < deadline:
        last = await _request_json(client, "GET", "/api/v1/trading/stream/health")
        stream = last.get("stream") or {}
        reconciliation = stream.get("reconciliation") or {}
        if (
            last.get("status") == "connected"
            and int(stream.get("reconnect_count", 0)) >= minimum_reconnects
            and reconciliation.get("status") == "ready"
        ):
            return last
        await asyncio.sleep(0.25)
    raise PaperSmokeError(
        "Timed out waiting for the paper trade-update stream: "
        f"status={last.get('status')!r}"
    )


async def _orders_for_client(
    client: httpx.AsyncClient,
    client_order_id: str,
) -> list[dict[str, Any]]:
    orders = await _request_json(client, "GET", "/api/v1/trading/orders")
    return [order for order in orders if order["client_order_id"] == client_order_id]


def _require_unique_order(
    orders: list[dict[str, Any]],
    *,
    client_order_id: str,
    broker_order_id: str,
    phase: str,
) -> dict[str, Any]:
    if len(orders) != 1:
        raise PaperSmokeError(
            f"{phase}: expected exactly one order for {client_order_id}, found {len(orders)}"
        )
    order = orders[0]
    if order["id"] != broker_order_id:
        raise PaperSmokeError(
            f"{phase}: broker order identity changed from {broker_order_id} to {order['id']}"
        )
    return order


async def _wait_for_terminal_order(
    client: httpx.AsyncClient,
    *,
    client_order_id: str,
    broker_order_id: str,
    timeout_seconds: float,
) -> dict[str, Any]:
    deadline = time.monotonic() + timeout_seconds
    last: dict[str, Any] | None = None
    while time.monotonic() < deadline:
        matches = await _orders_for_client(client, client_order_id)
        last = _require_unique_order(
            matches,
            client_order_id=client_order_id,
            broker_order_id=broker_order_id,
            phase="cancel cleanup",
        )
        if last["status"] in TERMINAL_ORDER_STATUSES:
            return last
        if last["status"] == "filled":
            raise PaperSmokeError(
                "The non-marketable paper probe unexpectedly filled; "
                f"review paper order {broker_order_id} manually"
            )
        await asyncio.sleep(0.5)
    status = last["status"] if last else "missing"
    raise PaperSmokeError(
        f"Paper order {broker_order_id} did not reach a terminal state; last status={status}"
    )


async def _create_probe_order(
    client: httpx.AsyncClient,
    *,
    symbol: str,
    budget: Decimal,
    run_id: str,
) -> dict[str, Any]:
    quote = await _request_json(client, "GET", f"/api/v1/market/quote/{symbol}")
    if quote.get("is_stale"):
        raise PaperSmokeError(f"{symbol} quote is stale; no paper order was created")
    bid = Decimal(str(quote["bid"]))
    ask = Decimal(str(quote["ask"]))
    mid = (bid + ask) / Decimal("2")
    if bid <= 0 or mid <= 0:
        raise PaperSmokeError(f"{symbol} quote is not tradeable")

    # Half the current bid is intentionally non-marketable. The quantity targets
    # only a few paper dollars at the current midpoint.
    limit_price = (bid * Decimal("0.50")).quantize(Decimal("0.01"), rounding=ROUND_DOWN)
    qty = (budget / mid).quantize(Decimal("0.00000001"), rounding=ROUND_DOWN)
    if qty <= 0 or limit_price <= 0:
        raise PaperSmokeError("Unable to construct the low-value paper probe order")
    cost_basis = qty * limit_price
    if cost_basis < MINIMUM_ORDER_COST_BASIS:
        raise PaperSmokeError(
            "Paper probe cost basis would be below Alpaca's $10 minimum; "
            "increase --budget"
        )

    proposal = await _request_json(
        client,
        "POST",
        "/api/v1/trading/proposals",
        json={
            "symbol": symbol,
            "side": "buy",
            "order_type": "limit",
            "qty": str(qty),
            "limit_price": str(limit_price),
            "time_in_force": "gtc",
            "strategy_id": f"paper-smoke-{run_id}",
        },
    )
    if proposal["status"] != "ready" or not proposal["risk_allowed"]:
        reasons = "; ".join(proposal.get("risk_reasons") or ["unknown risk rejection"])
        raise PaperSmokeError(f"Paper probe was rejected before submission: {reasons}")

    approved = await _request_json(
        client,
        "POST",
        f"/api/v1/trading/proposals/{proposal['id']}/approve",
    )
    order = approved.get("order")
    if not order:
        raise PaperSmokeError("Paper proposal approval returned no broker order")
    return order


async def _cancel_probe_if_open(
    client: httpx.AsyncClient,
    *,
    order: dict[str, Any],
    timeout_seconds: float,
) -> dict[str, Any]:
    if order["status"] in TERMINAL_ORDER_STATUSES:
        return order
    if order["status"] == "filled":
        raise PaperSmokeError(
            "The paper probe filled before cleanup; no automatic position close was attempted"
        )
    if order["status"] not in OPEN_ORDER_STATUSES:
        raise PaperSmokeError(f"Paper probe has unexpected status {order['status']!r}")
    await _request_json(client, "DELETE", f"/api/v1/trading/order/{order['id']}")
    return await _wait_for_terminal_order(
        client,
        client_order_id=order["client_order_id"],
        broker_order_id=order["id"],
        timeout_seconds=timeout_seconds,
    )


async def run_paper_smoke(
    settings: Settings,
    config: PaperSmokeConfig,
    *,
    evidence_root: Path = Path("data") / "paper-smoke",
) -> PaperSmokeResult:
    """Execute the guarded paper drill and retain its audit evidence locally."""
    validate_paper_smoke_settings(settings, config)
    run_id = uuid4().hex[:12]
    symbol = config.symbol.upper().removesuffix("/USD")
    evidence_dir = (evidence_root / run_id).resolve()
    evidence_dir.mkdir(parents=True, exist_ok=False)
    broker_order_id = ""
    client_order_id = ""
    reconnect_count = 0

    try:
        async with _application_session(evidence_dir) as (app, client):
            initial_health = await _wait_for_stream(
                client, timeout_seconds=config.timeout_seconds
            )
            initial_reconnects = int(
                (initial_health.get("stream") or {}).get("reconnect_count", 0)
            )
            order = await _create_probe_order(
                client,
                symbol=symbol,
                budget=config.budget,
                run_id=run_id,
            )
            broker_order_id = order["id"]
            client_order_id = order["client_order_id"]
            manager = app.state.trade_update_stream
            if manager is None:
                raise PaperSmokeError("Real paper trade-update manager was not created")
            await manager.request_reconnect(reason=f"paper_smoke_{run_id}")
            reconnected = await _wait_for_stream(
                client,
                timeout_seconds=config.timeout_seconds,
                minimum_reconnects=initial_reconnects + 1,
            )
            reconnect_count = int(
                (reconnected.get("stream") or {}).get("reconnect_count", 0)
            )
            _require_unique_order(
                await _orders_for_client(client, client_order_id),
                client_order_id=client_order_id,
                broker_order_id=broker_order_id,
                phase="stream reconnect",
            )

        async with _application_session(evidence_dir) as (_app, client):
            await _wait_for_stream(client, timeout_seconds=config.timeout_seconds)
            await _request_json(client, "GET", "/api/v1/trading/account")
            await _request_json(client, "GET", "/api/v1/trading/positions")
            restarted_order = _require_unique_order(
                await _orders_for_client(client, client_order_id),
                client_order_id=client_order_id,
                broker_order_id=broker_order_id,
                phase="application restart",
            )
            await _cancel_probe_if_open(
                client,
                order=restarted_order,
                timeout_seconds=config.timeout_seconds,
            )

        async with _application_session(evidence_dir) as (_app, client):
            await _wait_for_stream(client, timeout_seconds=config.timeout_seconds)
            final_order = _require_unique_order(
                await _orders_for_client(client, client_order_id),
                client_order_id=client_order_id,
                broker_order_id=broker_order_id,
                phase="cleanup restart",
            )
            if final_order["status"] not in TERMINAL_ORDER_STATUSES:
                raise PaperSmokeError(
                    f"Paper probe cleanup was not durable: status={final_order['status']}"
                )
    except Exception:
        if broker_order_id and client_order_id:
            try:
                async with _application_session(evidence_dir) as (_app, client):
                    matches = await _orders_for_client(client, client_order_id)
                    if len(matches) == 1:
                        await _cancel_probe_if_open(
                            client,
                            order=matches[0],
                            timeout_seconds=config.timeout_seconds,
                        )
            except Exception as cleanup_error:
                print(
                    "WARNING: automatic paper-order cleanup failed; "
                    f"review broker order {broker_order_id}: {cleanup_error}",
                    file=sys.stderr,
                )
        raise

    return PaperSmokeResult(
        run_id=run_id,
        symbol=symbol,
        broker_order_id=broker_order_id,
        client_order_id=client_order_id,
        reconnect_count=reconnect_count,
        restarts_verified=2,
        final_status=final_order["status"],
        evidence_dir=str(evidence_dir),
    )


def _parse_args(argv: list[str] | None = None) -> PaperSmokeConfig:
    parser = argparse.ArgumentParser(
        description=(
            "Place and cancel one low-value Alpaca paper order while verifying "
            "stream reconnect and application restart reconciliation."
        )
    )
    parser.add_argument("--confirm", default="")
    parser.add_argument("--symbol", default="BTC", choices=sorted(SUPPORTED_SYMBOLS))
    parser.add_argument("--budget", type=Decimal, default=MINIMUM_PROBE_BUDGET)
    parser.add_argument("--timeout", type=float, default=45.0)
    args = parser.parse_args(argv)
    return PaperSmokeConfig(
        symbol=args.symbol,
        budget=args.budget,
        timeout_seconds=args.timeout,
        confirmation=args.confirm,
    )


def main(argv: list[str] | None = None) -> int:
    config = _parse_args(argv)
    get_settings.cache_clear()
    settings = get_settings()
    try:
        result = asyncio.run(run_paper_smoke(settings, config))
    except PaperSmokeError as exc:
        print(f"Paper smoke drill failed safely: {exc}", file=sys.stderr)
        return 2
    print(json.dumps(asdict(result), indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
