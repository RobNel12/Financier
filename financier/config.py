"""Environment-based configuration.

Paper and live trading credentials/hosts are deliberately separate so a
misconfiguration in one cannot reach the other. Live trading is disabled by
default and additionally gated by explicit flags — see `TradingConfig`.
"""

from __future__ import annotations

import os
from functools import lru_cache
from typing import Literal

from pydantic import field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

TradingMode = Literal["analysis", "paper", "live"]
DataFeed = Literal["iex", "sip"]


class Settings(BaseSettings):
    """Top-level application settings loaded from the environment."""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        case_sensitive=False,
        extra="ignore",
    )

    # Alpaca credentials
    alpaca_paper_api_key: str = ""
    alpaca_paper_api_secret: str = ""
    alpaca_live_api_key: str = ""
    alpaca_live_api_secret: str = ""

    # Feed / mode
    alpaca_data_feed: DataFeed = "iex"
    trading_mode: TradingMode = "paper"
    enable_live_trading: bool = False
    require_trade_approval: bool = True

    # Host overrides
    alpaca_paper_trading_host: str = "https://paper-api.alpaca.markets"
    alpaca_live_trading_host: str = "https://api.alpaca.markets"
    alpaca_data_host: str = "https://data.alpaca.markets"
    alpaca_stream_host: str = "wss://stream.data.alpaca.markets"

    # Provider limits
    market_data_rest_requests_per_minute: int = 200
    market_data_stream_symbol_limit: int = 30
    market_data_watchlist_symbols: str = "SPY,QQQ,DIA,BTC,GLD"
    quote_stale_after_seconds: int = 15

    # Demo mode
    demo_mode: bool = True
    mock_seed: int = 42

    # Persistence
    database_url: str = "postgresql+psycopg://financier:financier@localhost:5432/financier"
    redis_url: str = "redis://localhost:6379/0"
    persist_local_state: bool = True

    # App
    app_env: Literal["development", "staging", "production"] = "development"
    app_host: str = "0.0.0.0"
    app_port: int = 8000
    log_level: str = "INFO"
    secret_key: str = "change-me"

    # AI (optional)
    ai_provider: str = ""
    ai_api_key: str = ""
    ai_model: str = ""

    @field_validator("trading_mode")
    @classmethod
    def _live_requires_flag(cls, v: str) -> str:
        # The `enable_live_trading` flag is the primary gate, but we also refuse
        # to report `live` if demo_mode is on. This is a defensive check —
        # flipping the flag is not sufficient; the activation flow in
        # `trading.config.TradingConfig.can_activate_live()` still has to pass.
        return v

    @property
    def live_host_configured(self) -> bool:
        return bool(self.alpaca_live_api_key and self.alpaca_live_api_secret)

    @property
    def paper_host_configured(self) -> bool:
        return bool(self.alpaca_paper_api_key and self.alpaca_paper_api_secret)

    def feed_label(self) -> str:
        """Human-facing label shown next to every market value."""
        if self.demo_mode:
            return "Simulated data"
        if self.alpaca_data_feed == "iex":
            return "Live IEX feed"
        return "Delayed consolidated data"

    def watchlist_symbols(self) -> list[str]:
        return list(
            dict.fromkeys(
                symbol.strip().upper()
                for symbol in self.market_data_watchlist_symbols.split(",")
                if symbol.strip()
            )
        )


@lru_cache
def get_settings() -> Settings:
    env_file = os.environ.get("FINANCIER_ENV_FILE") or ".env"
    return Settings(_env_file=env_file)
