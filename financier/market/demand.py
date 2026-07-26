"""Application-owned producers for prioritized upstream market subscriptions."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from typing import Iterable, Literal

from .stream import (
    MarketStreamManager,
    StreamConsumer,
    SubscriptionPriority,
    alpaca_crypto_symbol,
    dashboard_symbol,
    is_crypto_symbol,
)

DemandSource = Literal["position", "alert", "watchlist"]


@dataclass(frozen=True)
class StreamDemandHealth:
    positions: tuple[str, ...]
    alerts: tuple[str, ...]
    watchlist: tuple[str, ...]


class StreamDemandCoordinator:
    """Keep long-lived stream subscriptions synchronized with application state."""

    _PRIORITIES = {
        "position": SubscriptionPriority.POSITION,
        "alert": SubscriptionPriority.ALERT,
        "watchlist": SubscriptionPriority.WATCHLIST,
    }

    def __init__(self, managers: dict[str, MarketStreamManager]) -> None:
        if set(managers) != {"stock", "crypto"}:
            raise ValueError("Stream demand requires stock and crypto managers")
        self._managers = managers
        self._lock = asyncio.Lock()
        self._consumers: dict[DemandSource, list[StreamConsumer]] = {
            "position": [],
            "alert": [],
            "watchlist": [],
        }
        self._symbols: dict[DemandSource, tuple[str, ...]] = {
            "position": (),
            "alert": (),
            "watchlist": (),
        }

    @property
    def health(self) -> StreamDemandHealth:
        return StreamDemandHealth(
            positions=self._symbols["position"],
            alerts=self._symbols["alert"],
            watchlist=self._symbols["watchlist"],
        )

    async def update_positions(self, symbols: Iterable[str]) -> None:
        await self._replace("position", symbols)

    async def update_alerts(self, symbols: Iterable[str]) -> None:
        await self._replace("alert", symbols)

    async def update_watchlist(self, symbols: Iterable[str]) -> None:
        await self._replace("watchlist", symbols)

    async def close(self) -> None:
        async with self._lock:
            consumers = [
                consumer
                for source_consumers in self._consumers.values()
                for consumer in source_consumers
            ]
            for source in self._consumers:
                self._consumers[source] = []
                self._symbols[source] = ()
        await asyncio.gather(*(consumer.close() for consumer in consumers))

    async def _replace(self, source: DemandSource, symbols: Iterable[str]) -> None:
        normalized = tuple(
            dict.fromkeys(
                dashboard_symbol(symbol.strip())
                for symbol in symbols
                if symbol and symbol.strip()
            )
        )
        async with self._lock:
            if normalized == self._symbols[source]:
                return
            new_consumers: list[StreamConsumer] = []
            stock_symbols = [symbol for symbol in normalized if not is_crypto_symbol(symbol)]
            crypto_symbols = [
                alpaca_crypto_symbol(symbol) for symbol in normalized if is_crypto_symbol(symbol)
            ]
            try:
                if stock_symbols:
                    new_consumers.append(
                        await self._managers["stock"].subscribe(
                            stock_symbols, priority=self._PRIORITIES[source]
                        )
                    )
                if crypto_symbols:
                    new_consumers.append(
                        await self._managers["crypto"].subscribe(
                            crypto_symbols, priority=self._PRIORITIES[source]
                        )
                    )
            except Exception:
                await asyncio.gather(
                    *(consumer.close() for consumer in new_consumers),
                    return_exceptions=True,
                )
                raise
            old_consumers = self._consumers[source]
            self._consumers[source] = new_consumers
            self._symbols[source] = normalized
        await asyncio.gather(*(consumer.close() for consumer in old_consumers))
