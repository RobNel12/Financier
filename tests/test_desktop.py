"""Desktop host security and path-resolution smoke tests."""

import logging
import os
import sys
from pathlib import Path

import pytest
import structlog
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from financier.app import create_app
from financier.config import get_settings
from financier.desktop import (
    SETTINGS_FILE_ENV,
    bundled_frontend_dir,
    configure_desktop_settings,
    desktop_data_dir,
    desktop_settings_file,
)
from financier.logging import configure_logging, get_logger
from financier.trading import reset_engine

SESSION_TOKEN = "test-desktop-session-token"


def desktop_app(tmp_path: Path):
    static_dir = tmp_path / "frontend"
    static_dir.mkdir()
    (static_dir / "index.html").write_text("<main>Financier desktop</main>", encoding="utf-8")
    return create_app(
        desktop_mode=True,
        desktop_token=SESSION_TOKEN,
        data_dir=tmp_path / "local-data",
        static_dir=static_dir,
    )


def test_desktop_health_and_static_shell_do_not_require_session_header(tmp_path: Path):
    reset_engine()
    with TestClient(desktop_app(tmp_path)) as client:
        assert client.get("/health").status_code == 200
        shell = client.get("/")

    assert shell.status_code == 200
    assert "Financier desktop" in shell.text


def test_desktop_api_requires_per_launch_session_header(tmp_path: Path):
    reset_engine()
    with TestClient(desktop_app(tmp_path)) as client:
        assert client.get("/api/v1/runtime").status_code == 401
        assert (
            client.get(
                "/api/v1/runtime", headers={"X-Financier-Session": "wrong-token"}
            ).status_code
            == 401
        )
        response = client.get(
            "/api/v1/runtime", headers={"X-Financier-Session": SESSION_TOKEN}
        )

    assert response.status_code == 200
    assert response.json()["runtime"] == "desktop"


def test_server_runtime_reports_desktop_updates_as_unsupported():
    reset_engine()
    with TestClient(create_app()) as client:
        response = client.get("/api/v1/updates")

    assert response.status_code == 200
    assert response.json()["supported"] is False
    assert response.json()["install_supported"] is False


def test_desktop_websocket_requires_token_query_parameter(tmp_path: Path):
    reset_engine()
    with TestClient(desktop_app(tmp_path)) as client:
        with pytest.raises(WebSocketDisconnect) as rejected:
            with client.websocket_connect("/api/v1/market/stream?symbols=AAPL"):
                pass
        assert rejected.value.code == 1008

        with client.websocket_connect(
            f"/api/v1/market/stream?symbols=AAPL&desktop_token={SESSION_TOKEN}"
        ) as websocket:
            event = websocket.receive_json()

    assert event["kind"] == "snapshot"
    assert event["symbol"] == "AAPL"


def test_desktop_uses_local_app_data(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    assert desktop_data_dir() == tmp_path / "Financier"


def test_frontend_path_resolves_inside_pyinstaller_bundle(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
):
    monkeypatch.setattr(sys, "_MEIPASS", str(tmp_path), raising=False)
    assert bundled_frontend_dir() == tmp_path / "frontend" / "dist"


def test_source_desktop_reads_repository_settings(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.delattr(sys, "_MEIPASS", raising=False)
    monkeypatch.delattr(sys, "frozen", raising=False)

    assert desktop_settings_file() == Path(__file__).resolve().parents[1] / ".env"


def test_frozen_desktop_reads_settings_from_local_app_data(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
):
    monkeypatch.setattr(sys, "frozen", True, raising=False)

    selected = configure_desktop_settings(tmp_path)

    assert selected == tmp_path / ".env"
    assert os.environ[SETTINGS_FILE_ENV] == str(tmp_path / ".env")


def test_settings_factory_honors_explicit_desktop_env_file(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
):
    settings_file = tmp_path / ".env"
    settings_file.write_text("APP_PORT=43123\nMOCK_SEED=9173\n", encoding="utf-8")
    monkeypatch.delenv("APP_PORT", raising=False)
    monkeypatch.delenv("MOCK_SEED", raising=False)
    monkeypatch.setenv(SETTINGS_FILE_ENV, str(settings_file))
    get_settings.cache_clear()

    try:
        settings = get_settings()
        assert settings.app_port == 43123
        assert settings.mock_seed == 9173
    finally:
        get_settings.cache_clear()


def test_desktop_logging_does_not_require_console_streams(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
):
    log_path = tmp_path / "financier.log"
    monkeypatch.setattr(sys, "stdout", None)
    monkeypatch.setattr(sys, "stderr", None)

    configure_logging("INFO", "development", log_path=log_path)
    get_logger("desktop-test").info("desktop engine ready")
    logging.shutdown()
    structlog.reset_defaults()

    assert "desktop engine ready" in log_path.read_text(encoding="utf-8")
