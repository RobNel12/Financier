"""Provider abstraction layer.

Two narrow interfaces:

* `MarketDataProvider` — read-only market data (quotes, snapshots, bars, search,
  streaming subscriptions).
* `TradingProvider` — account, positions, orders, cancels. Paper and live are
  completely separated: each environment has its own credentials, host, indicator,
  and audit channel. See `financier.trading.config`.

A `MockMarketDataProvider` and `MockTradingProvider` let the app run in demo
mode with no external credentials at all.
"""

from __future__ import annotations

import random
from abc import ABC, abstractmethod
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from typing import Callable, Literal, Optional

from ..models import (
    Asset,
    AssetClass,
    Fill,
    MarketEvent,
    MarketSnapshot,
    Order,
    OrderSide,
    OrderStatus,
    OrderType,
    Position,
    PriceBar,
    Quote,
    Subscription,
    Timeframe,
    TimeInForce,
    Trade,
    TradingAccount,
    ValidatedOrder,
)

SubscriptionHandler = Callable[[MarketEvent], None]


class MarketDataProvider(ABC):
    """Read-only market data interface."""

    feed_label: str = "Unknown"

    @abstractmethod
    async def get_quote(self, symbol: str) -> Quote: ...

    @abstractmethod
    async def get_snapshot(self, symbol: str) -> MarketSnapshot: ...

    @abstractmethod
    async def get_historical_bars(
        self, symbol: str, timeframe: Timeframe, start: datetime, end: datetime
    ) -> list[PriceBar]: ...

    @abstractmethod
    async def search_assets(self, query: str) -> list[Asset]: ...

    async def subscribe(
        self, symbols: list[str], handler: SubscriptionHandler
    ) -> Subscription:
        """Default: no streaming. Implementations override."""
        return Subscription(id="noop", symbols=symbols)

    async def unsubscribe(self, subscription_id: str) -> None:
        return None


class TradingProvider(ABC):
    """Account/positions/orders interface. Paper and live are isolated."""

    environment: str = "paper"

    @abstractmethod
    async def get_account(self) -> TradingAccount: ...

    @abstractmethod
    async def get_positions(self) -> list[Position]: ...

    @abstractmethod
    async def get_orders(self) -> list[Order]: ...

    @abstractmethod
    async def submit_order(self, order: ValidatedOrder) -> Order: ...

    @abstractmethod
    async def cancel_order(self, order_id: str) -> None: ...

    @abstractmethod
    async def close_position(self, symbol: str) -> Order: ...


# ----- Demo-mode mock providers -----


# Deterministic synthetic price path — geometric-Brownian-motion-ish, seeded
# so bars are reproducible across runs.
_SEED_PRICES: dict[str, Decimal] = {
    "SPY": Decimal("520.10"),
    "QQQ": Decimal("480.55"),
    "DIA": Decimal("398.20"),
    "BTC": Decimal("64200.00"),
    "GLD": Decimal("210.30"),
    "AAPL": Decimal("229.85"),
    "MSFT": Decimal("425.10"),
    "NVDA": Decimal("132.40"),
    "TSLA": Decimal("245.30"),
    "AMZN": Decimal("186.70"),
}


def _seed(symbol: str, base: int) -> int:
    return (base + sum(ord(c) * (i + 1) for i, c in enumerate(symbol))) % (1 << 31)


class MockMarketDataProvider(MarketDataProvider):
    feed_label = "Simulated data"

    def __init__(self, seed: int = 42):
        self._rng = random.Random(seed)
        self._stream_limits = 30
        self._subs: dict[str, list[SubscriptionHandler]] = {}

    async def get_quote(self, symbol: str) -> Quote:
        base = _SEED_PRICES.get(symbol, Decimal("100.00"))
        jitter = Decimal(str(round(self._rng.uniform(-0.01, 0.01), 4)))
        mid = base * (Decimal("1") + jitter)
        spread = max(mid * Decimal("0.0002"), Decimal("0.01"))
        return Quote(
            symbol=symbol,
            bid=round(mid - spread / 2, 4),
            ask=round(mid + spread / 2, 4),
            bid_size=Decimal("500"),
            ask_size=Decimal("500"),
            timestamp=datetime.now(timezone.utc),
            source="mock",
        )

    async def get_snapshot(self, symbol: str) -> MarketSnapshot:
        q = await self.get_quote(symbol)
        base = _SEED_PRICES.get(symbol, Decimal("100.00"))
        prev_close = base * Decimal("0.995")
        change = q.mid - prev_close
        pct = (change / prev_close) * Decimal("100")
        return MarketSnapshot(
            symbol=symbol,
            last_price=q.mid,
            prev_close=prev_close,
            change=change,
            change_pct=pct,
            day_high=base * Decimal("1.005"),
            day_low=base * Decimal("0.990"),
            volume=Decimal(str(self._rng.randint(1_000_000, 80_000_000))),
            timestamp=q.timestamp,
            source="mock",
        )

    async def get_historical_bars(
        self, symbol: str, timeframe: Timeframe, start: datetime, end: datetime
    ) -> list[PriceBar]:
        bars: list[PriceBar] = []
        base = _SEED_PRICES.get(symbol, Decimal("100.00"))
        rng = random.Random(_seed(symbol, 0))
        # Daily bars at 1 BTC increment; the engine only ever needs point-in-time
        # data, so synthetic continuity is sufficient for indicators/backtest.
        step_minutes = {
            Timeframe.MIN_1: 1, Timeframe.MIN_5: 5, Timeframe.MIN_15: 15,
            Timeframe.HOUR_1: 60, Timeframe.DAY_1: 24 * 60, Timeframe.WEEK_1: 7 * 24 * 60,
        }[timeframe]
        cur = start
        price = base
        if start.tzinfo is None:
            cur = cur.replace(tzinfo=timezone.utc)
        if end.tzinfo is None:
            end = end.replace(tzinfo=timezone.utc)
        while cur <= end:
            vol_drift = rng.uniform(-0.02, 0.02)
            o = price
            price = max(price * Decimal(str(round(1 + vol_drift, 6))), Decimal("0.01"))
            high = max(o, price) * Decimal(str(round(1 + rng.uniform(0, 0.01), 6)))
            low = min(o, price) * Decimal(str(round(1 - rng.uniform(0, 0.01), 6)))
            volume = Decimal(str(rng.randint(100_000, 5_000_000)))
            bars.append(PriceBar(
                symbol=symbol, timestamp=cur, open=round(o, 4), high=round(high, 4),
                low=round(low, 4), close=round(price, 4), volume=volume,
                timeframe=timeframe.value,
            ))
            cur = cur + timedelta(minutes=step_minutes)
        return bars

    async def search_assets(self, query: str) -> list[Asset]:
        q = query.upper().strip()
        known = {
            "SPY": ("SPDR S&P 500 ETF Trust", AssetClass.etf, "ARCA", "SPX"),
            "QQQ": ("Invesco QQQ Trust", AssetClass.etf, "NASDAQ", "NDX"),
            "DIA": ("SPDR Dow Jones ETF", AssetClass.etf, "ARCA", "DJI"),
            "BTC": ("Bitcoin", AssetClass.crypto, "mock", None),
            "GLD": ("SPDR Gold Trust", AssetClass.etf, "ARCA", None),
            "AAPL": ("Apple Inc.", AssetClass.stock, "NASDAQ", None),
            "MSFT": ("Microsoft Corp.", AssetClass.stock, "NASDAQ", None),
            "NVDA": ("NVIDIA Corp.", AssetClass.stock, "NASDAQ", None),
            "TSLA": ("Tesla Inc.", AssetClass.stock, "NASDAQ", None),
            "AMZN": ("Amazon.com Inc.", AssetClass.stock, "NASDAQ", None),
        }
        return [
            Asset(symbol=s, name=n, asset_class=c, exchange=e, proxy_for=p)
            for s, (n, c, e, p) in known.items()
            if q in s or q in n.upper()
        ]


class MockTradingProvider(TradingProvider):
    """In-memory paper broker for demo-mode paper trading."""

    environment = "paper"

    def __init__(self) -> None:
        self._account = TradingAccount(
            id="mock-paper",
            equity=Decimal("100000"),
            cash=Decimal("100000"),
            buying_power=Decimal("200000"),
            market_value=Decimal("0"),
            environment="paper",
            last_equity=Decimal("100000"),
        )
        self._positions: dict[str, Position] = {}
        self._orders: dict[str, Order] = {}

    async def get_account(self) -> TradingAccount:
        return self._account

    async def get_positions(self) -> list[Position]:
        return list(self._positions.values())

    async def get_orders(self) -> list[Order]:
        return list(self._orders.values())

    async def submit_order(self, order: ValidatedOrder) -> Order:
        if order.environment != "paper":
            raise PermissionError("Paper broker refuses live orders")
        now = datetime.now(timezone.utc)
        price = _SEED_PRICES.get(order.symbol, Decimal("100"))
        fill_qty = order.qty if order.qty is not None else order.notional / price
        o = Order(
            id=f"mock-{len(self._orders) + 1}", client_order_id=order.client_order_id,
            symbol=order.symbol, side=order.side, order_type=order.order_type,
            qty=order.qty, notional=order.notional, limit_price=order.limit_price,
            stop_price=order.stop_price, time_in_force=order.time_in_force,
            status=OrderStatus.filled, filled_qty=fill_qty,
            filled_avg_price=price,
            created_at=now, updated_at=now, environment="paper",
            strategy_id=order.strategy_id,
            proposal_id=order.proposal_id,
        )
        self._orders[o.id] = o
        self._apply_fill(order.symbol, order.side, fill_qty, price)
        return o

    def _apply_fill(
        self, symbol: str, side: OrderSide, qty: Decimal, price: Decimal
    ) -> None:
        """Update the demo ledger so account and position reads reflect fills."""
        existing = self._positions.get(symbol)
        if side == OrderSide.buy:
            old_qty = existing.qty if existing else Decimal("0")
            old_cost = existing.cost_basis if existing else Decimal("0")
            new_qty = old_qty + qty
            new_cost = old_cost + qty * price
            self._positions[symbol] = Position(
                symbol=symbol,
                qty=new_qty,
                avg_entry_price=new_cost / new_qty,
                market_value=new_qty * price,
                cost_basis=new_cost,
                unrealized_pl=Decimal("0"),
                unrealized_pl_pct=Decimal("0"),
                current_price=price,
                side="long",
            )
            self._account.cash -= qty * price
        else:
            if existing is None or existing.qty < qty:
                raise ValueError(f"Cannot sell {qty} {symbol}; position unavailable")
            proceeds = qty * price
            remaining = existing.qty - qty
            self._account.cash += proceeds
            if remaining == 0:
                del self._positions[symbol]
            else:
                remaining_cost = existing.avg_entry_price * remaining
                self._positions[symbol] = Position(
                    symbol=symbol,
                    qty=remaining,
                    avg_entry_price=existing.avg_entry_price,
                    market_value=remaining * price,
                    cost_basis=remaining_cost,
                    unrealized_pl=(price - existing.avg_entry_price) * remaining,
                    unrealized_pl_pct=(price / existing.avg_entry_price - 1) * Decimal("100"),
                    current_price=price,
                    side="long",
                )
        market_value = sum(position.market_value for position in self._positions.values())
        self._account.market_value = market_value
        self._account.equity = self._account.cash + market_value
        self._account.buying_power = max(self._account.cash * Decimal("2"), Decimal("0"))

    async def cancel_order(self, order_id: str) -> None:
        if order_id in self._orders:
            self._orders[order_id].status = OrderStatus.canceled
            self._orders[order_id].updated_at = datetime.now(timezone.utc)

    async def close_position(self, symbol: str) -> Order:
        position = self._positions.get(symbol)
        if position is None:
            raise ValueError(f"No open position for {symbol}")
        now = datetime.now(timezone.utc)
        price = _SEED_PRICES.get(symbol, position.current_price)
        o = Order(
            id=f"mock-close-{len(self._orders) + 1}", client_order_id=f"close-{symbol}-{now.timestamp()}",
            symbol=symbol, side=OrderSide.sell, order_type=OrderType.market, qty=position.qty,
            time_in_force=TimeInForce.day, status=OrderStatus.filled, filled_qty=position.qty,
            filled_avg_price=price,
            created_at=now, updated_at=now, environment="paper",
        )
        self._orders[o.id] = o
        self._apply_fill(symbol, OrderSide.sell, position.qty, price)
        return o


def get_demo_market_provider(seed: int = 42) -> MarketDataProvider:
    return MockMarketDataProvider(seed=seed)


def get_demo_trading_provider(environment: Optional[str] = None) -> TradingProvider:
    """Demo broker only does paper. Live requests are refused for safety."""
    return MockTradingProvider()


def get_provider(settings) -> MarketDataProvider:
    """Factory used by the API layer — switches demo vs Alpaca by config."""
    if settings.demo_mode:
        return MockMarketDataProvider(seed=settings.mock_seed)
    raise RuntimeError("No production market-data provider is configured")
