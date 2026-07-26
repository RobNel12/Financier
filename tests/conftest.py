"""Global test safety fixtures.

The developer's local `.env` may contain valid Alpaca paper credentials.  The
default suite must never inherit those settings or contact a broker.
"""

import pytest

from financier.config import get_settings
from financier.trading import reset_engine


@pytest.fixture(autouse=True)
def isolate_tests_from_local_broker_configuration(monkeypatch, tmp_path):
    monkeypatch.setenv("FINANCIER_ENV_FILE", str(tmp_path / "no-local-env-file"))
    monkeypatch.setenv("PERSIST_LOCAL_STATE", "false")
    get_settings.cache_clear()
    reset_engine()
    yield
    reset_engine()
    get_settings.cache_clear()
