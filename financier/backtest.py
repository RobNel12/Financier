"""Backtesting engine.

The non-negotiable invariants here:

* **No look-ahead**: a signal at bar $t$ can only read indicator values up to
  and including bar $t$. We slice `bars[:i+1]` per evaluation step.
* **Reproducible**: same bars + strategy + fees + slippage => identical result,
  because indicators are pure functions and fills are deterministic.
* **Realistic friction**: configurable slippage (bps) and per-trade fees.
* **Saved provenance**: result carries the strategy id/version, dataset period,
  and the assumptions used — so a backtest can always be replayed.

Produces the metrics the spec requires: total/annualized return, max drawdown,
Sharpe, Sortino, win rate, profit factor, avg trade, exposure, turnover,
number of trades, equity & drawdown curves, monthly return heatmap.

The spec front-loads a warning everywhere these numbers appear: backtested
performance does not guarantee future results. The API surface echoes that
warning verbatim on every response.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from decimal import Decimal
from typing import Optional
from uuid import uuid4

from .indicators import _closes
from .models import PriceBar
from .strategies import (
    StrategyRiskControls,
    TradingStrategy,
    evaluate as evaluate_strategy,
)


@dataclass(frozen=True)
class BacktestConfig:
    initial_cash: float = 100_000.0
    slippage_bps: float = 5.0   # 5 bps = 0.05%
    fee_bps: float = 1.0        # 1 bp per side
    benchmark_symbol: Optional[str] = None


@dataclass
class SimulatedFill:
    timestamp: datetime
    symbol: str
    side: str            # "buy" | "sell"
    qty: float
    price: float
    cost: float          # slippage + fees


@dataclass(frozen=True)
class BacktestMetrics:
    total_return: float
    annualized_return: float
    benchmark_return: float
    max_drawdown: float
    sharpe_ratio: float
    sortino_ratio: float
    win_rate: float
    profit_factor: float
    avg_trade: float
    exposure: float
    turnover: float
    num_trades: int
    final_equity: float


@dataclass(frozen=True)
class BacktestResult:
    id: str
    strategy_id: str
    strategy_version: int
    symbol: str
    started_at: datetime
    ended_at: datetime
    config: BacktestConfig
    equity_curve: list[tuple[datetime, float]]
    drawdown_curve: list[tuple[datetime, float]]
    monthly_returns: dict[str, float]                # "YYYY-MM" -> pct
    fills: list[SimulatedFill]
    metrics: BacktestMetrics
    warning: str = "Backtested performance does not guarantee future results."


def _apply_friction(
    price: float, side: str, qty: float, cfg: BacktestConfig
) -> tuple[float, float]:
    """Apply slippage in the unfavorable direction then per-side fee."""
    slip = price * (cfg.slippage_bps / 10000.0)
    px = price + slip if side == "buy" else price - slip
    notional = px * qty
    fee = notional * (cfg.fee_bps / 10000.0)
    return px, fee


def _metrics(
    equity_curve: list[tuple[datetime, float]],
    trades: list[tuple[float, float]],   # (entry_notional, pnl)
    cfg: BacktestConfig,
    bars: list[PriceBar],
    final_equity: float,
    initial_cash: float,
    bar_count: int,
) -> BacktestMetrics:
    # Returns
    total_ret = (final_equity - initial_cash) / initial_cash if initial_cash else 0.0
    n_years = max((bars[-1].timestamp - bars[0].timestamp).days / 365.25, 1e-6)
    ann_ret = (1 + total_ret) ** (1 / n_years) - 1 if total_ret > -1 else total_ret

    # Benchmark: buy-and-hold the symbol (or the configured benchmark) over the window
    closes = _closes(bars)
    bench_ret = (closes[-1] - closes[0]) / closes[0] if closes else 0.0

    # Per-step returns for Sharpe/Sortino
    eq_values = [v for _, v in equity_curve]
    rets: list[float] = []
    for i in range(1, len(eq_values)):
        prev = eq_values[i - 1]
        if prev:
            rets.append((eq_values[i] - prev) / prev)
    rf = 0.0
    sharpe = 0.0
    sortino = 0.0
    if rets:
        mean = sum(rets) / len(rets)
        var = sum((r - mean) ** 2 for r in rets) / len(rets)
        std = var ** 0.5
        if std:
            sharpe = (mean - rf) / std * (252 ** 0.5)
        downside = [r for r in rets if r < 0]
        if downside:
            dvar = sum(r * r for r in downside) / len(rets)
            dstd = dvar ** 0.5
            if dstd:
                sortino = (mean - rf) / dstd * (252 ** 0.5)

    # Drawdown (max)
    max_eq = 0.0
    max_dd = 0.0
    for v in eq_values:
        max_eq = max(max_eq, v)
        dd = (v - max_eq) / max_eq if max_eq else 0.0
        max_dd = min(max_dd, dd)
    max_dd_pct = max_dd * 100.0

    # Win rate / profit factor / avg trade / exposure / turnover
    win_trade_returns = [pnl for _, pnl in trades if pnl > 0]
    loss_trade_returns = [pnl for _, pnl in trades if pnl <= 0]
    wins = len(win_trade_returns)
    num = len(trades)
    win_rate = wins / num if num else 0.0
    gross_profit = sum(win_trade_returns)
    gross_loss = abs(sum(loss_trade_returns))
    profit_factor = (gross_profit / gross_loss) if gross_loss else (float("inf") if gross_profit > 0 else 0.0)
    avg_trade = (sum(pnl for _, pnl in trades) / num) if num else 0.0
    # Number of bars where we held a position.
    exposure = 0.0
    if bar_count:
        # Crude approximation: held bar for each fill pair; we count non-zero-PnL spans below.
        exposure = (sum(1 for v in eq_values if v != initial_cash) / len(eq_values) * 100) if eq_values else 0.0

    # Turnover (sum of |trade notional| / avg equity)
    total_notional = sum(abs(n) for n, _ in trades)
    avg_eq = sum(eq_values) / len(eq_values) if eq_values else initial_cash
    turnover = total_notional / avg_eq if avg_eq else 0.0

    return BacktestMetrics(
        total_return=total_ret,
        annualized_return=ann_ret,
        benchmark_return=bench_ret,
        max_drawdown=max_dd_pct,
        sharpe_ratio=sharpe,
        sortino_ratio=sortino,
        win_rate=win_rate,
        profit_factor=profit_factor if profit_factor != float("inf") else 0.0,
        avg_trade=avg_trade,
        exposure=exposure,
        turnover=turnover,
        num_trades=num,
        final_equity=final_equity,
    )


def _monthly_returns(equity_curve: list[tuple[datetime, float]]) -> dict[str, float]:
    """Calculate portfolio returns from the first to last observation each month."""
    grouped: dict[str, list[float]] = {}
    for timestamp, equity in equity_curve:
        grouped.setdefault(timestamp.strftime("%Y-%m"), []).append(equity)
    return {
        month: ((values[-1] / values[0]) - 1) * 100 if values and values[0] else 0.0
        for month, values in grouped.items()
    }


def run_backtest(
    strategy: TradingStrategy,
    symbol: str,
    bars: list[PriceBar],
    cfg: BacktestConfig,
) -> BacktestResult:
    """Event-driven, look-ahead-safe backtest.

    At each bar i, the engine only ever passes `bars[:i+1]` to the strategy
    evaluator — never the full series. The signal at bar i, if any, is then
    simulated on bar i+1's open (effectively a one-bar execution lag) to keep
    results honest.
    """
    if len(bars) < 60:
        raise ValueError("need at least 60 bars to backtest safely")

    cash = cfg.initial_cash
    position = 0.0        # shares held
    entry_price = 0.0
    equity_curve: list[tuple[datetime, float]] = []
    fills: list[SimulatedFill] = []
    trades: list[tuple[float, float]] = []
    highest_equity = cash
    drawdown_curve: list[tuple[datetime, float]] = []

    rc = strategy.risk_controls
    bars_since_entry = 0
    last_exit_index: int | None = None

    for i in range(60, len(bars) - 1):
        # Walk forward; never leak future bars to the strategy.
        slice_bars = bars[: i + 1]
        last = bars[i]
        price = float(last.close)

        # Mark-to-market equity
        equity = cash + position * price
        equity_curve.append((last.timestamp, equity))
        highest_equity = max(highest_equity, equity)
        dd = (equity - highest_equity) / highest_equity * 100 if highest_equity else 0.0
        drawdown_curve.append((last.timestamp, dd))

        bars_since_entry += 1 if position != 0 else 0

        # Exit logic — stop-loss, take-profit, max holding, then strategy exits
        if position != 0:
            stop_pct_val = rc.stop_loss_pct or 0
            tp_pct_val = rc.take_profit_pct or 0
            if stop_pct_val and price <= entry_price * (1 - stop_pct_val / 100):
                fill_px, fee = _apply_friction(price, "sell", position, cfg)
                proceeds = position * fill_px - fee
                pnl = proceeds - position * entry_price
                trades.append((position * entry_price, pnl))
                fills.append(SimulatedFill(last.timestamp, symbol, "sell", position, fill_px, fee))
                cash += proceeds
                position = 0
                bars_since_entry = 0
                last_exit_index = i
                continue
            if tp_pct_val and price >= entry_price * (1 + tp_pct_val / 100):
                fill_px, fee = _apply_friction(price, "sell", position, cfg)
                proceeds = position * fill_px - fee
                pnl = proceeds - position * entry_price
                trades.append((position * entry_price, pnl))
                fills.append(SimulatedFill(last.timestamp, symbol, "sell", position, fill_px, fee))
                cash += proceeds
                position = 0
                bars_since_entry = 0
                last_exit_index = i
                continue
            if rc.max_holding_bars and bars_since_entry >= rc.max_holding_bars:
                fill_px, fee = _apply_friction(price, "sell", position, cfg)
                proceeds = position * fill_px - fee
                pnl = proceeds - position * entry_price
                trades.append((position * entry_price, pnl))
                fills.append(SimulatedFill(last.timestamp, symbol, "sell", position, fill_px, fee))
                cash += proceeds
                position = 0
                bars_since_entry = 0
                last_exit_index = i
                continue

        sig = evaluate_strategy(strategy, slice_bars)
        if sig is None:
            continue

        sizing_value = strategy.position_sizing.value
        notional_budget = (
            sizing_value if strategy.position_sizing.method == "fixed_notional"
            else equity * (sizing_value / 100) if strategy.position_sizing.method == "percent_equity"
            else 0.0
        )
        if strategy.position_sizing.method == "fixed_shares" and notional_budget == 0.0:
            notional_budget = sizing_value * price

        # Cooldown: avoid re-entry for the configured number of bars.
        if last_exit_index is not None and i - last_exit_index <= rc.cooldown_bars:
            continue

        next_bar = bars[i + 1]
        execution_price = float(next_bar.open)

        if sig.side == "buy" and position == 0:
            if notional_budget <= 0 or notional_budget > cash:
                continue
            qty = notional_budget / execution_price
            fill_px, fee = _apply_friction(execution_price, "buy", qty, cfg)
            cost = qty * fill_px + fee
            if cost > cash:
                continue
            cash -= cost
            position = qty
            entry_price = fill_px
            fills.append(SimulatedFill(next_bar.timestamp, symbol, "buy", qty, fill_px, fee))
        elif sig.side in ("sell", "exit") and position != 0:
            fill_px, fee = _apply_friction(execution_price, "sell", position, cfg)
            proceeds = position * fill_px - fee
            pnl = proceeds - position * entry_price
            trades.append((position * entry_price, pnl))
            fills.append(SimulatedFill(next_bar.timestamp, symbol, "sell", position, fill_px, fee))
            cash += proceeds
            position = 0
            bars_since_entry = 0
            last_exit_index = i + 1

    final_equity = cash + position * (float(bars[-1].close) if bars else 0.0)
    if not equity_curve or equity_curve[-1][0] != bars[-1].timestamp:
        equity_curve.append((bars[-1].timestamp, final_equity))
        highest_equity = max(highest_equity, final_equity)
        final_drawdown = (
            (final_equity - highest_equity) / highest_equity * 100 if highest_equity else 0.0
        )
        drawdown_curve.append((bars[-1].timestamp, final_drawdown))

    metrics = _metrics(
        equity_curve, trades, cfg, bars, final_equity, cfg.initial_cash, len(bars)
    )

    return BacktestResult(
        id=str(uuid4()),
        strategy_id=strategy.id,
        strategy_version=strategy.version,
        symbol=symbol,
        started_at=bars[0].timestamp,
        ended_at=bars[-1].timestamp,
        config=cfg,
        equity_curve=equity_curve,
        drawdown_curve=drawdown_curve,
        monthly_returns=_monthly_returns(equity_curve),
        fills=fills,
        metrics=metrics,
    )
