"""Alpaca REST adapters for production paper trading and market data.

The adapters intentionally implement the narrow provider interfaces used by
the rest of Financier. Credentials and hosts are injected so paper and live
instances can never silently share a transport.
"""

from __future__ import annotations

import asyncio
from datetime import datetime
from decimal import Decimal
from typing import Any, Literal

import httpx

from ..models import (
    Asset,
    AssetClass,
    MarketSnapshot,
    Order,
    OrderSide,
    OrderStatus,
    OrderType,
    Position,
    PriceBar,
    Quote,
    Timeframe,
    TimeInForce,
    TradingAccount,
    ValidatedOrder,
)
from . import MarketDataProvider, TradingProvider
from .stream import alpaca_crypto_symbol, is_crypto_symbol

_TIMEFRAMES = {
    Timeframe.MIN_1: "1Min",
    Timeframe.MIN_5: "5Min",
    Timeframe.MIN_15: "15Min",
    Timeframe.HOUR_1: "1Hour",
    Timeframe.DAY_1: "1Day",
    Timeframe.WEEK_1: "1Week",
}


class ProviderAPIError(RuntimeError):
    """Sanitized, normalized provider failure safe for API responses and logs."""

    def __init__(self, message: str, *, code: str, status_code: int, retryable: bool):
        super().__init__(message)
        self.code = code
        self.status_code = status_code
        self.retryable = retryable


async def _request_json(
    client: httpx.AsyncClient,
    method: str,
    url: str,
    **kwargs: Any,
) -> Any:
    """Run a bounded request; only idempotent reads are retried."""
    attempts = 3 if method.upper() == "GET" else 1
    for attempt in range(attempts):
        try:
            response = await client.request(method, url, **kwargs)
        except (httpx.TimeoutException, httpx.TransportError) as exc:
            if attempt + 1 < attempts:
                await asyncio.sleep(0.1 * 2**attempt)
                continue
            raise ProviderAPIError(
                "The paper broker is temporarily unavailable",
                code="provider_unavailable",
                status_code=503,
                retryable=True,
            ) from exc

        if response.status_code == 429 or response.status_code >= 500:
            if attempt + 1 < attempts:
                await asyncio.sleep(0.1 * 2**attempt)
                continue
            limited = response.status_code == 429
            raise ProviderAPIError(
                "The paper broker rate limit was reached"
                if limited
                else "The paper broker is temporarily unavailable",
                code="provider_rate_limited" if limited else "provider_unavailable",
                status_code=429 if limited else 503,
                retryable=True,
            )

        if response.is_error:
            try:
                payload = response.json()
                message = str(payload.get("message") or payload.get("code") or "request rejected")
            except Exception:
                message = "request rejected"
            raise ProviderAPIError(
                f"The paper broker rejected the request: {message}",
                code="provider_rejected",
                status_code=422,
                retryable=False,
            )
        return response.json() if response.content else None
    raise AssertionError("provider request loop exited unexpectedly")


def _decimal(value: Any, default: str = "0") -> Decimal:
    if value is None or value == "":
        return Decimal(default)
    return Decimal(str(value))


def _timestamp(value: str) -> datetime:
    return datetime.fromisoformat(value.replace("Z", "+00:00"))


def _crypto_symbol(symbol: str) -> str:
    return alpaca_crypto_symbol(symbol)


def _is_crypto(symbol: str) -> bool:
    return is_crypto_symbol(symbol)


def normalize_alpaca_order(
    data: dict[str, Any], environment: Literal["paper", "live"]
) -> Order:
    """Map an Alpaca REST or trade-update order into the domain contract."""
    raw_status = data.get("status", "new")
    status_map = {
        "new": OrderStatus.new,
        "accepted": OrderStatus.pending,
        "pending_new": OrderStatus.pending,
        "pending_cancel": OrderStatus.pending,
        "pending_replace": OrderStatus.pending,
        "partially_filled": OrderStatus.partially_filled,
        "filled": OrderStatus.filled,
        "canceled": OrderStatus.canceled,
        "expired": OrderStatus.expired,
        "rejected": OrderStatus.rejected,
    }
    created = _timestamp(data["created_at"])
    updated = _timestamp(data.get("updated_at") or data["created_at"])
    return Order(
        id=data["id"],
        client_order_id=data["client_order_id"],
        symbol=data["symbol"],
        side=OrderSide(data["side"]),
        order_type=OrderType(data.get("type") or data["order_type"]),
        qty=_decimal(data["qty"]) if data.get("qty") else None,
        notional=_decimal(data["notional"]) if data.get("notional") else None,
        limit_price=_decimal(data["limit_price"]) if data.get("limit_price") else None,
        stop_price=_decimal(data["stop_price"]) if data.get("stop_price") else None,
        time_in_force=TimeInForce(data.get("time_in_force", "day")),
        status=status_map.get(raw_status, OrderStatus.pending),
        filled_qty=_decimal(data.get("filled_qty")),
        filled_avg_price=(
            _decimal(data["filled_avg_price"]) if data.get("filled_avg_price") else None
        ),
        created_at=created,
        updated_at=updated,
        environment=environment,
        strategy_id=None,
        rejection_reason=data.get("reject_reason") or data.get("rejected_reason"),
    )


class AlpacaMarketDataProvider(MarketDataProvider):
    """Authenticated Alpaca stock/crypto market-data REST provider."""

    def __init__(
        self,
        api_key: str,
        api_secret: str,
        data_host: str,
        trading_host: str,
        feed: str = "iex",
        client: httpx.AsyncClient | None = None,
    ) -> None:
        self.feed = feed
        self.feed_label = "Live IEX feed" if feed == "iex" else "Consolidated SIP feed"
        self._data_host = data_host.rstrip("/")
        self._trading_host = trading_host.rstrip("/")
        self._client = client or httpx.AsyncClient(
            timeout=15,
            headers={
                "APCA-API-KEY-ID": api_key,
                "APCA-API-SECRET-KEY": api_secret,
            },
        )

    async def _get(self, url: str, params: dict[str, Any] | None = None) -> Any:
        return await _request_json(self._client, "GET", url, params=params)

    async def aclose(self) -> None:
        await self._client.aclose()

    async def get_quote(self, symbol: str) -> Quote:
        symbol = symbol.upper()
        if _is_crypto(symbol):
            pair = _crypto_symbol(symbol)
            data = await self._get(
                f"{self._data_host}/v1beta3/crypto/us/latest/quotes",
                {"symbols": pair},
            )
            raw = data["quotes"][pair]
            return Quote(
                symbol=symbol,
                bid=_decimal(raw.get("bp")),
                ask=_decimal(raw.get("ap")),
                bid_size=_decimal(raw.get("bs")),
                ask_size=_decimal(raw.get("as")),
                timestamp=_timestamp(raw["t"]),
                source="alpaca_crypto",
            )

        data = await self._get(
            f"{self._data_host}/v2/stocks/{symbol}/quotes/latest",
            {"feed": self.feed},
        )
        raw = data["quote"]
        return Quote(
            symbol=symbol,
            bid=_decimal(raw.get("bp")),
            ask=_decimal(raw.get("ap")),
            bid_size=_decimal(raw.get("bs")),
            ask_size=_decimal(raw.get("as")),
            timestamp=_timestamp(raw["t"]),
            source=f"alpaca_{self.feed}",
        )

    async def get_snapshot(self, symbol: str) -> MarketSnapshot:
        symbol = symbol.upper()
        if _is_crypto(symbol):
            pair = _crypto_symbol(symbol)
            data = await self._get(
                f"{self._data_host}/v1beta3/crypto/us/snapshots",
                {"symbols": pair},
            )
            raw = data["snapshots"][pair]
        else:
            raw = await self._get(
                f"{self._data_host}/v2/stocks/{symbol}/snapshot",
                {"feed": self.feed},
            )

        latest = raw.get("latestTrade") or raw.get("latestQuote") or {}
        daily = raw.get("dailyBar") or raw.get("minuteBar") or {}
        previous = raw.get("prevDailyBar") or {}
        last_price = _decimal(latest.get("p") or daily.get("c"))
        previous_close = _decimal(previous.get("c"), str(last_price))
        change = last_price - previous_close
        change_pct = change / previous_close * Decimal("100") if previous_close else Decimal("0")
        observed_at = latest.get("t") or daily.get("t")
        if not isinstance(observed_at, str):
            raise ValueError(f"Snapshot for {symbol} is missing a timestamp")
        return MarketSnapshot(
            symbol=symbol,
            last_price=last_price,
            prev_close=previous_close,
            change=change,
            change_pct=change_pct,
            day_high=_decimal(daily.get("h"), str(last_price)),
            day_low=_decimal(daily.get("l"), str(last_price)),
            volume=_decimal(daily.get("v")),
            timestamp=_timestamp(observed_at),
            source="alpaca_crypto" if _is_crypto(symbol) else f"alpaca_{self.feed}",
        )

    async def get_historical_bars(
        self, symbol: str, timeframe: Timeframe, start: datetime, end: datetime
    ) -> list[PriceBar]:
        symbol = symbol.upper()
        params = {
            "timeframe": _TIMEFRAMES[timeframe],
            "start": start.isoformat(),
            "end": end.isoformat(),
            "limit": 10_000,
        }
        if _is_crypto(symbol):
            pair = _crypto_symbol(symbol)
            params["symbols"] = pair
            data = await self._get(f"{self._data_host}/v1beta3/crypto/us/bars", params)
            raw_bars = data.get("bars", {}).get(pair, [])
        else:
            params["feed"] = self.feed
            data = await self._get(f"{self._data_host}/v2/stocks/{symbol}/bars", params)
            raw_bars = data.get("bars", [])
        return [
            PriceBar(
                symbol=symbol,
                timestamp=_timestamp(bar["t"]),
                open=_decimal(bar["o"]),
                high=_decimal(bar["h"]),
                low=_decimal(bar["l"]),
                close=_decimal(bar["c"]),
                volume=_decimal(bar["v"]),
                timeframe=timeframe.value,
            )
            for bar in raw_bars
        ]

    async def search_assets(self, query: str) -> list[Asset]:
        data = await self._get(
            f"{self._trading_host}/v2/assets",
            {"status": "active", "asset_class": "us_equity"},
        )
        needle = query.upper().strip()
        matches = [
            asset for asset in data
            if needle in asset.get("symbol", "").upper()
            or needle in asset.get("name", "").upper()
        ][:25]
        return [
            Asset(
                symbol=asset["symbol"],
                name=asset.get("name", asset["symbol"]),
                asset_class=(
                    AssetClass.etf
                    if "ETF" in asset.get("name", "").upper()
                    else AssetClass.stock
                ),
                exchange=asset.get("exchange", ""),
                tradable=bool(asset.get("tradable", False)),
                fractionable=bool(asset.get("fractionable", False)),
            )
            for asset in matches
        ]


class AlpacaTradingProvider(TradingProvider):
    """Alpaca Trading API adapter bound to exactly one environment/host."""

    def __init__(
        self,
        api_key: str,
        api_secret: str,
        host: str,
        environment: str,
        client: httpx.AsyncClient | None = None,
    ) -> None:
        if environment not in {"paper", "live"}:
            raise ValueError("environment must be paper or live")
        self.environment: Literal["paper", "live"] = environment
        self._host = host.rstrip("/")
        self._client = client or httpx.AsyncClient(
            timeout=15,
            headers={
                "APCA-API-KEY-ID": api_key,
                "APCA-API-SECRET-KEY": api_secret,
            },
        )

    async def _request(self, method: str, path: str, **kwargs: Any) -> Any:
        return await _request_json(self._client, method, f"{self._host}{path}", **kwargs)

    async def aclose(self) -> None:
        await self._client.aclose()

    async def get_account(self) -> TradingAccount:
        data = await self._request("GET", "/v2/account")
        return TradingAccount(
            id=data["id"],
            equity=_decimal(data.get("equity")),
            cash=_decimal(data.get("cash")),
            buying_power=_decimal(data.get("buying_power")),
            market_value=(
                _decimal(data.get("long_market_value"))
                + _decimal(data.get("short_market_value"))
            ),
            currency=data.get("currency", "USD"),
            environment=self.environment,
            trading_blocked=bool(data.get("trading_blocked", False)),
            last_equity=_decimal(data.get("last_equity")) if data.get("last_equity") else None,
        )

    async def get_positions(self) -> list[Position]:
        data = await self._request("GET", "/v2/positions")
        return [
            Position(
                symbol=item["symbol"],
                qty=_decimal(item["qty"]),
                avg_entry_price=_decimal(item["avg_entry_price"]),
                market_value=_decimal(item["market_value"]),
                cost_basis=_decimal(item["cost_basis"]),
                unrealized_pl=_decimal(item["unrealized_pl"]),
                unrealized_pl_pct=_decimal(item["unrealized_plpc"]) * Decimal("100"),
                current_price=_decimal(item["current_price"]),
                side="short" if item.get("side") == "short" else "long",
            )
            for item in data
        ]

    @staticmethod
    def _order(data: dict[str, Any], environment: str) -> Order:
        return normalize_alpaca_order(data, environment)

    async def get_orders(self) -> list[Order]:
        data = await self._request("GET", "/v2/orders", params={"status": "all", "limit": 500})
        return [self._order(item, self.environment) for item in data]

    async def submit_order(self, order: ValidatedOrder) -> Order:
        if order.environment != self.environment:
            raise PermissionError("Order environment does not match Alpaca provider")
        payload: dict[str, Any] = {
            "symbol": (
                _crypto_symbol(order.symbol).replace("/", "")
                if _is_crypto(order.symbol)
                else order.symbol
            ),
            "side": order.side.value,
            "type": order.order_type.value,
            "time_in_force": order.time_in_force.value,
            "client_order_id": order.client_order_id,
        }
        for name in ("qty", "notional", "limit_price", "stop_price"):
            value = getattr(order, name)
            if value is not None:
                payload[name] = str(value)
        data = await self._request("POST", "/v2/orders", json=payload)
        result = self._order(data, self.environment)
        result.strategy_id = order.strategy_id
        result.proposal_id = order.proposal_id
        return result

    async def cancel_order(self, order_id: str) -> None:
        await self._request("DELETE", f"/v2/orders/{order_id}")

    async def close_position(self, symbol: str) -> Order:
        data = await self._request("DELETE", f"/v2/positions/{symbol}")
        return self._order(data, self.environment)
