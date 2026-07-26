"""Native Windows host for the Financier dashboard."""

from __future__ import annotations

import os
import secrets
import socket
import sys
import threading
import time
import traceback
from pathlib import Path
from urllib.error import URLError
from urllib.request import urlopen

import uvicorn

APP_NAME = "Financier"
SETTINGS_FILE_ENV = "FINANCIER_ENV_FILE"
SMOKE_TEST_ENV = "FINANCIER_DESKTOP_SMOKE_TEST"
DEFAULT_WINDOW_SIZE = (1440, 920)
MINIMUM_WINDOW_SIZE = (1100, 720)
STARTUP_TIMEOUT_SECONDS = 20.0


def _maintenance_command() -> int | None:
    """Handle updater-only commands before importing the desktop UI stack."""
    if len(sys.argv) == 3 and sys.argv[1] == "--apply-update":
        from financier.update_helper import run_update_supervisor

        return run_update_supervisor(Path(sys.argv[2]))
    if len(sys.argv) == 3 and sys.argv[1] == "--write-version":
        from financier import __version__

        destination = Path(sys.argv[2])
        destination.parent.mkdir(parents=True, exist_ok=True)
        temporary = destination.with_suffix(f"{destination.suffix}.writing")
        temporary.write_text(__version__, encoding="ascii")
        os.replace(temporary, destination)
        return 0
    return None


def desktop_data_dir() -> Path:
    """Return the writable per-user data directory used by the desktop build."""
    local_app_data = os.environ.get("LOCALAPPDATA")
    if local_app_data:
        return Path(local_app_data) / APP_NAME
    return Path.home() / "AppData" / "Local" / APP_NAME


def bundled_frontend_dir() -> Path:
    """Resolve Vite assets in source checkouts and PyInstaller bundles."""
    bundle_root = getattr(sys, "_MEIPASS", None)
    if bundle_root:
        return Path(bundle_root) / "frontend" / "dist"
    return Path(__file__).resolve().parents[1] / "frontend" / "dist"


def desktop_settings_file(data_dir: Path | None = None) -> Path:
    """Resolve configuration independently of the process working directory."""
    if getattr(sys, "frozen", False) or getattr(sys, "_MEIPASS", None):
        return (data_dir or desktop_data_dir()) / ".env"
    return Path(__file__).resolve().parents[1] / ".env"


def configure_desktop_settings(data_dir: Path) -> Path:
    """Select the settings file before importing the FastAPI application."""
    settings_file = desktop_settings_file(data_dir)
    os.environ[SETTINGS_FILE_ENV] = str(settings_file)
    return settings_file


def record_startup_failure() -> Path:
    """Persist a fatal packaged-startup traceback where the user can find it."""
    failure_path = desktop_data_dir() / "startup-error.log"
    failure_path.parent.mkdir(parents=True, exist_ok=True)
    failure_path.write_text(traceback.format_exc(), encoding="utf-8")
    return failure_path


def _server_socket() -> tuple[socket.socket, int]:
    server_socket = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    server_socket.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    server_socket.bind(("127.0.0.1", 0))
    server_socket.listen(128)
    return server_socket, int(server_socket.getsockname()[1])


def _wait_until_healthy(
    url: str,
    thread: threading.Thread,
    *,
    diagnostic_log: Path | None = None,
) -> None:
    deadline = time.monotonic() + STARTUP_TIMEOUT_SECONDS
    last_error: Exception | None = None
    while time.monotonic() < deadline:
        if not thread.is_alive():
            message = "The local Financier engine stopped during startup."
            if diagnostic_log is not None:
                message += f" Details were written to {diagnostic_log}"
            raise RuntimeError(message)
        try:
            with urlopen(url, timeout=0.5) as response:  # noqa: S310 - loopback probe only
                if response.status == 200:
                    return
        except (OSError, URLError) as exc:
            last_error = exc
        time.sleep(0.05)
    raise RuntimeError("The local Financier engine did not become ready") from last_error


def main() -> None:
    """Start the loopback engine, show the native window, then stop cleanly."""
    maintenance_exit = _maintenance_command()
    if maintenance_exit is not None:
        raise SystemExit(maintenance_exit)
    data_dir = desktop_data_dir()
    configure_desktop_settings(data_dir)
    smoke_test = os.environ.get(SMOKE_TEST_ENV) == "1"

    try:
        import webview
    except ImportError as exc:  # pragma: no cover - installation error path
        raise RuntimeError(
            'Desktop dependencies are missing. Run: uv sync --extra desktop'
        ) from exc

    # Import after selecting FINANCIER_ENV_FILE. financier.app imports the
    # Settings module and may initialize settings during application startup.
    from financier import __version__
    from financier.app import create_app
    from financier.updater import UpdateService

    static_dir = bundled_frontend_dir()
    if not (static_dir / "index.html").is_file():
        raise RuntimeError(
            f"The desktop frontend is not built ({static_dir}). Run npm run build in frontend."
        )

    data_dir.mkdir(parents=True, exist_ok=True)
    session_token = secrets.token_urlsafe(32)
    update_shutdown = threading.Event()
    update_service = UpdateService(
        data_dir,
        __version__,
        shutdown=update_shutdown.set,
    )
    local_socket, port = _server_socket()
    application = create_app(
        desktop_mode=True,
        desktop_token=session_token,
        data_dir=data_dir,
        static_dir=static_dir,
        update_service=update_service,
    )
    server = uvicorn.Server(
        uvicorn.Config(
            application,
            host="127.0.0.1",
            port=port,
            log_level="warning",
            log_config=None,
            access_log=False,
        )
    )
    server_thread = threading.Thread(
        target=server.run,
        kwargs={"sockets": [local_socket]},
        name="financier-local-engine",
        daemon=True,
    )
    server_thread.start()

    base_url = f"http://127.0.0.1:{port}"
    try:
        _wait_until_healthy(
            f"{base_url}/health",
            server_thread,
            diagnostic_log=data_dir / "financier.log",
        )
        if smoke_test:
            return
        window = webview.create_window(
            APP_NAME,
            f"{base_url}/?desktop_token={session_token}",
            width=DEFAULT_WINDOW_SIZE[0],
            height=DEFAULT_WINDOW_SIZE[1],
            min_size=MINIMUM_WINDOW_SIZE,
            background_color="#091015",
        )
        def close_for_update() -> None:
            update_shutdown.wait()
            try:
                window.destroy()
            except Exception:
                server.should_exit = True

        threading.Thread(
            target=close_for_update,
            name="financier-update-shutdown",
            daemon=True,
        ).start()
        webview.start(gui="edgechromium", debug=False)
    finally:
        server.should_exit = True
        server_thread.join(timeout=5)
        local_socket.close()


if __name__ == "__main__":  # pragma: no cover
    try:
        main()
    except Exception:
        record_startup_failure()
        if os.environ.get(SMOKE_TEST_ENV) == "1":
            raise SystemExit(1) from None
        raise
