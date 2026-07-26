"""Desktop update-channel security and installation tests."""

from __future__ import annotations

import hashlib
import sys
import threading
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient

from financier.app import create_app
from financier.updater import (
    LATEST_RELEASE_URL,
    UpdateError,
    UpdateService,
    parse_stable_version,
)

INSTALLER = b"verified Financier installer"
DIGEST = hashlib.sha256(INSTALLER).hexdigest()
TAG = "v0.3.0"
INSTALLER_NAME = "Financier-Setup-0.3.0.exe"
DOWNLOAD_ROOT = f"https://github.com/RobNel12/Financier/releases/download/{TAG}"


def release_document(*, installer_digest: str = DIGEST) -> dict[str, object]:
    return {
        "tag_name": TAG,
        "draft": False,
        "prerelease": False,
        "html_url": f"https://github.com/RobNel12/Financier/releases/tag/{TAG}",
        "published_at": "2026-07-26T12:00:00Z",
        "assets": [
            {
                "name": INSTALLER_NAME,
                "browser_download_url": f"{DOWNLOAD_ROOT}/{INSTALLER_NAME}",
                "digest": f"sha256:{installer_digest}",
            },
            {
                "name": "SHA256SUMS.txt",
                "browser_download_url": f"{DOWNLOAD_ROOT}/SHA256SUMS.txt",
                "digest": None,
            },
        ],
    }


def update_transport(
    *,
    release: dict[str, object] | None = None,
    installer: bytes = INSTALLER,
    checksum: str = DIGEST,
) -> httpx.MockTransport:
    document = release or release_document()

    def handler(request: httpx.Request) -> httpx.Response:
        if str(request.url) == LATEST_RELEASE_URL:
            return httpx.Response(200, json=document)
        if request.url.path.endswith("/SHA256SUMS.txt"):
            return httpx.Response(200, text=f"{checksum}  {INSTALLER_NAME}\n")
        if request.url.path.endswith(f"/{INSTALLER_NAME}"):
            return httpx.Response(200, content=installer)
        return httpx.Response(404)

    return httpx.MockTransport(handler)


def test_stable_version_parser_is_strict():
    assert parse_stable_version("v1.2.3") == (1, 2, 3)
    assert parse_stable_version("1.2.3") == (1, 2, 3)
    with pytest.raises(UpdateError):
        parse_stable_version("v1.2.3-beta")


def test_default_installer_support_recognizes_inno_default_directory(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
):
    install_dir = tmp_path / "Programs" / "Financier"
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "executable", str(install_dir / "Financier.exe"))

    service = UpdateService(tmp_path / "data", "0.3.0")

    assert service.install_supported is True


@pytest.mark.asyncio
async def test_update_check_finds_exact_stable_installer(tmp_path: Path):
    service = UpdateService(
        tmp_path,
        "0.2.0",
        install_supported=True,
        transport=update_transport(),
    )

    status = await service.check()

    assert status.current_version == "0.2.0"
    assert status.latest_version == "0.3.0"
    assert status.update_available is True
    assert status.error is None


@pytest.mark.asyncio
async def test_update_check_rejects_asset_outside_repository(tmp_path: Path):
    release = release_document()
    assets = release["assets"]
    assert isinstance(assets, list)
    assert isinstance(assets[0], dict)
    assets[0]["browser_download_url"] = (
        f"https://example.com/RobNel12/Financier/releases/download/{TAG}/{INSTALLER_NAME}"
    )
    service = UpdateService(tmp_path, "0.2.0", transport=update_transport(release=release))

    status = await service.check()

    assert status.update_available is False
    assert status.error is not None
    assert "trusted update channel" in status.error


@pytest.mark.asyncio
async def test_verified_installer_is_saved_and_scheduled(tmp_path: Path):
    launched = threading.Event()
    launched_paths: list[Path] = []

    def launcher(path: Path) -> None:
        launched_paths.append(path)
        launched.set()

    service = UpdateService(
        tmp_path,
        "0.2.0",
        install_supported=True,
        transport=update_transport(),
        launcher=launcher,
        launch_delay_seconds=0,
    )

    result = await service.download_and_schedule()

    assert result["scheduled"] is True
    assert launched.wait(timeout=1)
    assert launched_paths == [tmp_path / "updates" / INSTALLER_NAME]
    assert launched_paths[0].read_bytes() == INSTALLER


@pytest.mark.asyncio
async def test_installer_checksum_mismatch_fails_closed(tmp_path: Path):
    service = UpdateService(
        tmp_path,
        "0.2.0",
        install_supported=True,
        transport=update_transport(checksum="0" * 64),
        launch_delay_seconds=0,
    )

    with pytest.raises(UpdateError, match="SHA-256 verification"):
        await service.download_and_schedule()

    assert not (tmp_path / "updates" / INSTALLER_NAME).exists()


@pytest.mark.asyncio
async def test_oversized_installer_is_stopped_and_removed(tmp_path: Path):
    service = UpdateService(
        tmp_path,
        "0.2.0",
        install_supported=True,
        transport=update_transport(),
        max_installer_bytes=len(INSTALLER) - 1,
    )

    with pytest.raises(UpdateError, match="installer size"):
        await service.download_and_schedule()

    assert not (tmp_path / "updates" / INSTALLER_NAME).exists()
    assert not (tmp_path / "updates" / f"{INSTALLER_NAME}.download").exists()


@pytest.mark.asyncio
async def test_source_runtime_cannot_install_update(tmp_path: Path):
    service = UpdateService(
        tmp_path,
        "0.2.0",
        install_supported=False,
        transport=update_transport(),
    )

    with pytest.raises(UpdateError, match="packaged Windows app"):
        await service.download_and_schedule()


def test_desktop_update_api_requires_session_and_explicit_confirmation(tmp_path: Path):
    static_dir = tmp_path / "frontend"
    static_dir.mkdir()
    (static_dir / "index.html").write_text("<main>Financier</main>", encoding="utf-8")
    service = UpdateService(
        tmp_path,
        "0.2.0",
        install_supported=False,
        transport=update_transport(),
    )
    app = create_app(
        desktop_mode=True,
        desktop_token="desktop-test-token",
        data_dir=tmp_path,
        static_dir=static_dir,
        update_service=service,
    )
    headers = {"X-Financier-Session": "desktop-test-token"}

    with TestClient(app) as client:
        assert client.get("/api/v1/updates").status_code == 401
        status = client.get("/api/v1/updates?refresh=true", headers=headers)
        missing_confirmation = client.post(
            "/api/v1/updates/install", headers=headers, json={}
        )
        source_install = client.post(
            "/api/v1/updates/install",
            headers=headers,
            json={"confirmation": "INSTALL_VERIFIED_UPDATE"},
        )

    assert status.status_code == 200
    assert status.json()["latest_version"] == "0.3.0"
    assert status.json()["update_available"] is True
    assert missing_confirmation.status_code == 422
    assert source_install.status_code == 409
