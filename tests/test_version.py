"""Keep source, API, frontend, and installer release versions aligned."""

from __future__ import annotations

import json
import re
import tomllib
from pathlib import Path

from financier import __version__
from financier.app import create_app

ROOT = Path(__file__).resolve().parents[1]


def test_release_version_is_consistent_across_packaging_surfaces():
    project = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    frontend = json.loads(
        (ROOT / "frontend" / "package.json").read_text(encoding="utf-8")
    )
    frontend_lock = json.loads(
        (ROOT / "frontend" / "package-lock.json").read_text(encoding="utf-8")
    )
    installer = (ROOT / "scripts" / "Financier.iss").read_text(encoding="utf-8")
    installer_match = re.search(r'#define MyAppVersion "([^"]+)"', installer)

    assert installer_match is not None
    assert {
        __version__,
        project["project"]["version"],
        frontend["version"],
        frontend_lock["version"],
        frontend_lock["packages"][""]["version"],
        installer_match.group(1),
        create_app().version,
    } == {"0.4.1"}
