"""Desktop update-channel security and installation tests."""

from __future__ import annotations

import hashlib
import json
import sys
import threading
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient

from financier.app import create_app
from financier.update_helper import (
    UpdatePlan,
    UpdateSupervisorError,
    run_update_supervisor,
)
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


def test_default_launcher_uses_private_supervisor_copy(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
):
    import financier.updater as updater

    source = tmp_path / "Programs" / "Financier" / "Financier.exe"
    source.parent.mkdir(parents=True)
    source.write_bytes(b"packaged application")
    update_dir = tmp_path / "data" / "updates"
    update_dir.mkdir(parents=True)
    plan_path = update_dir / "update-plan-0.3.0.json"
    plan_path.write_text("{}", encoding="utf-8")
    launched: list[list[str]] = []

    class Process:
        @staticmethod
        def poll() -> None:
            return None

    def popen(arguments: list[str], **_kwargs) -> Process:
        launched.append(arguments)
        plan_path.with_suffix(".ready").write_text("ready", encoding="ascii")
        return Process()

    monkeypatch.setattr(updater.sys, "executable", str(source))
    monkeypatch.setattr(updater.subprocess, "Popen", popen)

    updater._default_launcher(plan_path)

    supervisor = update_dir / "Financier-Update-Supervisor.exe"
    assert supervisor.read_bytes() == source.read_bytes()
    assert launched == [[str(supervisor), "--apply-update", str(plan_path)]]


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
async def test_update_status_reports_previous_supervisor_result(tmp_path: Path):
    update_dir = tmp_path / "updates"
    update_dir.mkdir()
    log_path = update_dir / "update.log"
    (update_dir / "update-result.json").write_text(
        json.dumps(
            {
                "status": "failed",
                "version": "0.3.0",
                "message": "Installer exited with code 7",
                "log_path": str(log_path),
            }
        ),
        encoding="utf-8",
    )
    service = UpdateService(
        tmp_path,
        "0.2.0",
        install_supported=True,
        transport=update_transport(),
    )

    status = await service.check()

    assert status.last_install_status == "failed"
    assert status.last_install_version == "0.3.0"
    assert status.last_install_message == "Installer exited with code 7"
    assert status.update_log_path == str(log_path)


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
    shutdown = threading.Event()
    launched_plans: list[Path] = []

    def launcher(path: Path) -> None:
        launched_plans.append(path)
        launched.set()

    service = UpdateService(
        tmp_path,
        "0.2.0",
        install_supported=True,
        transport=update_transport(),
        launcher=launcher,
        shutdown=shutdown.set,
        launch_delay_seconds=0,
    )

    result = await service.download_and_schedule()

    assert result["scheduled"] is True
    assert launched.wait(timeout=1)
    assert shutdown.wait(timeout=1)
    assert launched_plans == [tmp_path / "updates" / "update-plan-0.3.0.json"]
    plan = json.loads(launched_plans[0].read_text(encoding="utf-8"))
    assert Path(plan["installer"]).read_bytes() == INSTALLER
    assert plan["installer_sha256"] == DIGEST
    assert plan["expected_version"] == "0.3.0"
    assert plan["parent_pid"] > 0


@pytest.mark.asyncio
async def test_update_is_not_scheduled_twice(tmp_path: Path):
    launched = threading.Event()
    service = UpdateService(
        tmp_path,
        "0.2.0",
        install_supported=True,
        transport=update_transport(),
        launcher=lambda _path: launched.set(),
        launch_delay_seconds=0,
    )

    await service.download_and_schedule()

    assert launched.wait(timeout=1)
    with pytest.raises(UpdateError, match="already in progress"):
        await service.download_and_schedule()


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


def test_update_plan_rejects_untrusted_installer_path(tmp_path: Path):
    update_dir = tmp_path / "updates"
    plan_path = update_dir / "update-plan-0.3.0.json"
    UpdatePlan(
        schema_version=1,
        parent_pid=123,
        installer=str(tmp_path / "Financier-Setup-0.3.0.exe"),
        installer_sha256=DIGEST,
        expected_version="0.3.0",
        installed_executable=str(tmp_path / "Programs" / "Financier" / "Financier.exe"),
        data_dir=str(tmp_path),
    ).write(plan_path)

    with pytest.raises(UpdateSupervisorError, match="installer path"):
        UpdatePlan.read_and_validate(plan_path)


def test_supervisor_waits_installs_verifies_and_relaunches(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
):
    import financier.update_helper as helper

    update_dir = tmp_path / "updates"
    update_dir.mkdir()
    installer = update_dir / "Financier-Setup-0.3.0.exe"
    installer.write_bytes(INSTALLER)
    executable = tmp_path / "Programs" / "Financier" / "Financier.exe"
    executable.parent.mkdir(parents=True)
    executable.write_bytes(b"installed app")
    plan_path = update_dir / "update-plan-0.3.0.json"
    UpdatePlan(
        schema_version=1,
        parent_pid=123,
        installer=str(installer),
        installer_sha256=DIGEST,
        expected_version="0.3.0",
        installed_executable=str(executable),
        data_dir=str(tmp_path),
    ).write(plan_path)
    events: list[str] = []
    monkeypatch.setattr(
        helper,
        "_wait_for_windows_process",
        lambda pid, timeout: events.append(f"wait:{pid}:{timeout}") or True,
    )
    monkeypatch.setattr(
        helper, "_run_installer", lambda path: events.append(f"install:{path.name}") or 0
    )
    monkeypatch.setattr(
        helper,
        "_probe_installed_version",
        lambda path, _dir: events.append(f"verify:{path.name}") or "0.3.0",
    )
    monkeypatch.setattr(
        helper, "_relaunch", lambda path: events.append(f"relaunch:{path.name}")
    )

    exit_code = run_update_supervisor(plan_path)

    assert exit_code == 0
    assert events == [
        "wait:123:60",
        f"install:{INSTALLER_NAME}",
        "verify:Financier.exe",
        "relaunch:Financier.exe",
    ]
    result = json.loads((update_dir / "update-result.json").read_text(encoding="utf-8"))
    assert result["status"] == "succeeded"
    assert result["version"] == "0.3.0"
    assert not plan_path.exists()


def test_supervisor_records_failure_and_restores_app(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
):
    import financier.update_helper as helper

    update_dir = tmp_path / "updates"
    update_dir.mkdir()
    installer = update_dir / "Financier-Setup-0.3.0.exe"
    installer.write_bytes(INSTALLER)
    executable = tmp_path / "Programs" / "Financier" / "Financier.exe"
    executable.parent.mkdir(parents=True)
    executable.write_bytes(b"installed app")
    plan_path = update_dir / "update-plan-0.3.0.json"
    UpdatePlan(
        schema_version=1,
        parent_pid=123,
        installer=str(installer),
        installer_sha256=DIGEST,
        expected_version="0.3.0",
        installed_executable=str(executable),
        data_dir=str(tmp_path),
    ).write(plan_path)
    relaunched: list[Path] = []
    shown: list[str] = []
    monkeypatch.setattr(helper, "_wait_for_windows_process", lambda _pid, _timeout: True)
    monkeypatch.setattr(helper, "_run_installer", lambda _path: 7)
    monkeypatch.setattr(helper, "_relaunch", relaunched.append)
    monkeypatch.setattr(helper, "_show_failure", shown.append)

    exit_code = run_update_supervisor(plan_path)

    assert exit_code == 1
    result = json.loads((update_dir / "update-result.json").read_text(encoding="utf-8"))
    assert result["status"] == "failed"
    assert "code 7" in result["message"]
    assert relaunched == [executable]
    assert shown and "Details:" in shown[0]


def test_supervisor_rechecks_installer_digest_before_shutdown(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
):
    import financier.update_helper as helper

    update_dir = tmp_path / "updates"
    update_dir.mkdir()
    installer = update_dir / "Financier-Setup-0.3.0.exe"
    installer.write_bytes(b"installer changed after verification")
    executable = tmp_path / "Programs" / "Financier" / "Financier.exe"
    executable.parent.mkdir(parents=True)
    executable.write_bytes(b"installed app")
    plan_path = update_dir / "update-plan-0.3.0.json"
    UpdatePlan(
        schema_version=1,
        parent_pid=123,
        installer=str(installer),
        installer_sha256=DIGEST,
        expected_version="0.3.0",
        installed_executable=str(executable),
        data_dir=str(tmp_path),
    ).write(plan_path)
    waited = False

    def wait_for_parent(_pid: int, _timeout: int) -> bool:
        nonlocal waited
        waited = True
        return True

    monkeypatch.setattr(helper, "_wait_for_windows_process", wait_for_parent)
    monkeypatch.setattr(helper, "_relaunch", lambda _path: None)
    monkeypatch.setattr(helper, "_show_failure", lambda _message: None)

    exit_code = run_update_supervisor(plan_path)

    assert exit_code == 1
    assert waited is False
    result = json.loads((update_dir / "update-result.json").read_text(encoding="utf-8"))
    assert "changed after download verification" in result["message"]
