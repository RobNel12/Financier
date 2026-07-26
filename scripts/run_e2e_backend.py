"""Run an isolated Financier API instance for Playwright.

The application is forced into deterministic demo/analysis mode, and all
runtime state is written beneath an operating-system temporary directory.
"""

from __future__ import annotations

import os
from pathlib import Path
from tempfile import TemporaryDirectory, gettempdir


SAFE_ENVIRONMENT = {
    "APP_ENV": "development",
    "DEMO_MODE": "true",
    "ENABLE_LIVE_TRADING": "false",
    "PERSIST_LOCAL_STATE": "false",
    "TRADING_MODE": "analysis",
}


def main() -> None:
    for name, value in SAFE_ENVIRONMENT.items():
        os.environ[name] = value

    import uvicorn

    from financier.app import create_app
    from financier.config import get_settings

    get_settings.cache_clear()
    temporary_root = Path(
        os.environ.get("FINANCIER_E2E_DATA_ROOT", gettempdir())
    ).resolve()
    temporary_root.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(
        prefix="financier-playwright-",
        dir=temporary_root,
    ) as directory:
        app = create_app(data_dir=Path(directory))
        uvicorn.run(
            app,
            host="127.0.0.1",
            port=8000,
            log_level="warning",
        )


if __name__ == "__main__":
    main()
