"""Regression tests for trading-session classification."""

from datetime import UTC, datetime

from financier.trading import _market_session


def test_market_session_uses_new_york_daylight_saving_time():
    # 13:45 UTC is 09:45 EDT in July and therefore inside regular trading hours.
    assert _market_session("SPY", datetime(2026, 7, 22, 13, 45, tzinfo=UTC)) == "regular"


def test_market_session_keeps_crypto_open_on_weekends():
    saturday = datetime(2026, 7, 25, 13, 45, tzinfo=UTC)

    assert _market_session("BTC/USD", saturday) == "regular"
    assert _market_session("SPY", saturday) == "closed"
