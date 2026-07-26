"""Financier — financial intelligence dashboard backend.

The package is organized in four independent layers, mirroring the product
spec's decision separation:

1. Market-data layer  — `financier.market`
2. Strategy/signal     — `financier.indicators`, `financier.strategies`
3. Risk/policy         — `financier.risk`
4. Execution          — `financier.trading`

Cross-cutting: `financier.models` (typed contracts), `financier.config`
(env-based configuration), `financier.audit` (immutable audit trail),
`financier.alerts` (rule evaluation), `financier.backtest` (reproducible
backtesting), and `financier.app` (FastAPI surface).
"""

__version__ = "0.4.1"
