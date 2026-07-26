"""Verified GitHub Release update channel for the packaged Windows desktop."""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import threading
import time
from collections.abc import Callable
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from pathlib import Path
from urllib.parse import urlparse

import httpx

from .update_helper import UpdatePlan

REPOSITORY = "RobNel12/Financier"
LATEST_RELEASE_URL = f"https://api.github.com/repos/{REPOSITORY}/releases/latest"
RELEASE_DOWNLOAD_PREFIX = f"/{REPOSITORY}/releases/download/"
CHECKSUM_ASSET = "SHA256SUMS.txt"
CHECK_INTERVAL_SECONDS = 6 * 60 * 60
MAX_INSTALLER_BYTES = 250 * 1024 * 1024
MAX_CHECKSUM_BYTES = 64 * 1024
_STABLE_VERSION = re.compile(r"^v?(\d+)\.(\d+)\.(\d+)$")
_INSTALL_REGISTRY_KEY = r"Software\Financier"


class UpdateError(RuntimeError):
    """A controlled update-channel failure suitable for display to the user."""


@dataclass(frozen=True)
class ReleaseAsset:
    name: str
    url: str
    digest: str | None = None


@dataclass(frozen=True)
class UpdateStatus:
    supported: bool
    install_supported: bool
    channel: str
    current_version: str
    latest_version: str | None = None
    update_available: bool = False
    release_url: str | None = None
    published_at: str | None = None
    checked_at: str | None = None
    error: str | None = None
    last_install_status: str | None = None
    last_install_version: str | None = None
    last_install_message: str | None = None
    update_log_path: str | None = None

    def as_dict(self) -> dict[str, object]:
        return asdict(self)


@dataclass(frozen=True)
class AvailableUpdate:
    status: UpdateStatus
    installer: ReleaseAsset
    checksums: ReleaseAsset


Launcher = Callable[[Path], None]
Shutdown = Callable[[], None]


def parse_stable_version(value: str) -> tuple[int, int, int]:
    """Parse the stable release format accepted by the update channel."""
    match = _STABLE_VERSION.fullmatch(value.strip())
    if not match:
        raise UpdateError(f"Unsupported release version: {value!r}")
    return tuple(int(part) for part in match.groups())  # type: ignore[return-value]


def _validated_download_url(url: str, tag: str, filename: str) -> str:
    parsed = urlparse(url)
    expected_path = f"{RELEASE_DOWNLOAD_PREFIX}{tag}/{filename}"
    if (
        parsed.scheme != "https"
        or parsed.netloc != "github.com"
        or parsed.path != expected_path
        or parsed.query
        or parsed.fragment
    ):
        raise UpdateError(f"Release asset URL was outside the trusted update channel: {filename}")
    return url


def _asset_from_release(release: dict[str, object], name: str, tag: str) -> ReleaseAsset:
    assets = release.get("assets")
    if not isinstance(assets, list):
        raise UpdateError("The GitHub release did not contain an asset list")
    for raw in assets:
        if not isinstance(raw, dict) or raw.get("name") != name:
            continue
        url = raw.get("browser_download_url")
        if not isinstance(url, str):
            raise UpdateError(f"The {name} release asset did not contain a download URL")
        digest = raw.get("digest")
        return ReleaseAsset(
            name=name,
            url=_validated_download_url(url, tag, name),
            digest=digest if isinstance(digest, str) else None,
        )
    raise UpdateError(f"The latest release is missing {name}")


def _checksum_for(contents: str, filename: str) -> str:
    for raw_line in contents.splitlines():
        parts = raw_line.strip().split(maxsplit=1)
        if len(parts) != 2:
            continue
        digest, recorded_name = parts
        if recorded_name.lstrip("*") == filename and re.fullmatch(r"[0-9a-fA-F]{64}", digest):
            return digest.lower()
    raise UpdateError(f"{CHECKSUM_ASSET} did not contain a valid checksum for {filename}")


async def _bounded_download(
    client: httpx.AsyncClient, url: str, *, maximum: int, label: str
) -> bytes:
    payload = bytearray()
    async with client.stream("GET", url) as response:
        response.raise_for_status()
        async for chunk in response.aiter_bytes():
            payload.extend(chunk)
            if len(payload) > maximum:
                raise UpdateError(f"{label} exceeded the allowed size")
    if not payload:
        raise UpdateError(f"{label} was empty")
    return bytes(payload)


def _default_launcher(plan_path: Path) -> None:
    if os.name != "nt":  # pragma: no cover - guarded by install_supported
        raise UpdateError("Update supervision is only supported on Windows")
    flags = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
    ready_path = plan_path.with_suffix(".ready")
    supervisor = plan_path.parent / "Financier-Update-Supervisor.exe"
    supervisor_copy = supervisor.with_suffix(".exe.copying")
    ready_path.unlink(missing_ok=True)
    supervisor_copy.unlink(missing_ok=True)
    try:
        shutil.copyfile(sys.executable, supervisor_copy)
        os.replace(supervisor_copy, supervisor)
    except OSError as exc:
        supervisor_copy.unlink(missing_ok=True)
        raise UpdateError(f"Could not prepare the update supervisor: {exc}") from exc
    process = subprocess.Popen(  # noqa: S603 - private copy of packaged executable
        [
            str(supervisor),
            "--apply-update",
            str(plan_path),
        ],
        close_fds=True,
        creationflags=flags,
    )
    deadline = time.monotonic() + 30
    while time.monotonic() < deadline:
        if ready_path.is_file():
            return
        exit_code = process.poll()
        if exit_code is not None:
            raise UpdateError(
                f"The update supervisor exited before handoff (code {exit_code})"
            )
        time.sleep(0.05)
    raise UpdateError("The update supervisor did not become ready")


def _installed_desktop() -> bool:
    """Return true only when the frozen executable belongs to the Inno installation."""
    if os.name != "nt" or not getattr(sys, "frozen", False):
        return False
    executable_dir = Path(sys.executable).resolve().parent
    local_app_data = os.environ.get("LOCALAPPDATA")
    if local_app_data:
        default_dir = (Path(local_app_data) / "Programs" / "Financier").resolve()
        if executable_dir == default_dir:
            return True
    try:
        import winreg  # type: ignore[import-not-found]

        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, _INSTALL_REGISTRY_KEY) as key:
            install_location, _kind = winreg.QueryValueEx(key, "InstallLocation")
    except (ImportError, OSError):
        return False
    return executable_dir == Path(str(install_location)).resolve()


class UpdateService:
    """Check, download, verify, and launch the stable Windows installer."""

    def __init__(
        self,
        data_dir: Path,
        current_version: str,
        *,
        install_supported: bool | None = None,
        transport: httpx.AsyncBaseTransport | None = None,
        launcher: Launcher | None = None,
        shutdown: Shutdown | None = None,
        check_interval_seconds: int = CHECK_INTERVAL_SECONDS,
        launch_delay_seconds: float = 0.8,
        max_installer_bytes: int = MAX_INSTALLER_BYTES,
    ) -> None:
        parse_stable_version(current_version)
        self.data_dir = data_dir
        self.current_version = current_version
        self.install_supported = (
            _installed_desktop()
            if install_supported is None
            else install_supported
        )
        self.transport = transport
        self.launcher = launcher or _default_launcher
        self.shutdown = shutdown or (lambda: None)
        self.check_interval_seconds = check_interval_seconds
        self.launch_delay_seconds = launch_delay_seconds
        self.max_installer_bytes = max_installer_bytes
        self._available: AvailableUpdate | None = None
        self._checked_monotonic = 0.0
        self._install_lock = asyncio.Lock()
        self._installation_scheduled = False
        try:
            (self.data_dir / "updates" / "Financier-Update-Supervisor.exe").unlink(
                missing_ok=True
            )
        except OSError:
            # A just-completed supervisor can still be winding down. It is safely
            # replaced before the next update and never used as an installer.
            pass

    def _last_install_fields(self) -> dict[str, str | None]:
        result_path = self.data_dir / "updates" / "update-result.json"
        try:
            raw = json.loads(result_path.read_text(encoding="utf-8"))
        except (OSError, ValueError, json.JSONDecodeError):
            return {
                "last_install_status": None,
                "last_install_version": None,
                "last_install_message": None,
                "update_log_path": str(self.data_dir / "updates" / "update.log"),
            }
        return {
            "last_install_status": (
                raw.get("status")
                if raw.get("status") in {"succeeded", "failed"}
                else None
            ),
            "last_install_version": (
                raw.get("version") if isinstance(raw.get("version"), str) else None
            ),
            "last_install_message": (
                raw.get("message") if isinstance(raw.get("message"), str) else None
            ),
            "update_log_path": (
                raw.get("log_path")
                if isinstance(raw.get("log_path"), str)
                else str(self.data_dir / "updates" / "update.log")
            ),
        }

    def _client(self) -> httpx.AsyncClient:
        return httpx.AsyncClient(
            headers={
                "Accept": "application/vnd.github+json",
                "User-Agent": f"Financier/{self.current_version}",
                "X-GitHub-Api-Version": "2022-11-28",
            },
            follow_redirects=True,
            timeout=httpx.Timeout(30.0, connect=10.0),
            transport=self.transport,
        )

    async def check(self, *, force: bool = False) -> UpdateStatus:
        if (
            not force
            and self._available is not None
            and time.monotonic() - self._checked_monotonic < self.check_interval_seconds
        ):
            return self._available.status
        try:
            available = await self._fetch_latest()
        except (httpx.HTTPError, UpdateError, ValueError) as exc:
            return UpdateStatus(
                supported=True,
                install_supported=self.install_supported,
                channel="stable",
                current_version=self.current_version,
                checked_at=datetime.now(UTC).isoformat(),
                error=f"Update check failed: {exc}",
                **self._last_install_fields(),
            )
        self._available = available
        self._checked_monotonic = time.monotonic()
        return available.status

    async def _fetch_latest(self) -> AvailableUpdate:
        async with self._client() as client:
            response = await client.get(LATEST_RELEASE_URL)
        response.raise_for_status()
        release = response.json()
        if not isinstance(release, dict):
            raise UpdateError("GitHub returned an invalid release document")
        if release.get("draft") or release.get("prerelease"):
            raise UpdateError("The latest GitHub release was not a stable published release")
        tag = release.get("tag_name")
        if not isinstance(tag, str):
            raise UpdateError("The latest release did not contain a version tag")
        latest_tuple = parse_stable_version(tag)
        latest_version = ".".join(str(part) for part in latest_tuple)
        installer_name = f"Financier-Setup-{latest_version}.exe"
        installer = _asset_from_release(release, installer_name, tag)
        if not installer.digest or not re.fullmatch(
            r"sha256:[0-9a-fA-F]{64}", installer.digest
        ):
            raise UpdateError("The installer release asset did not contain a SHA-256 digest")
        checksums = _asset_from_release(release, CHECKSUM_ASSET, tag)
        html_url = release.get("html_url")
        if not isinstance(html_url, str):
            raise UpdateError("The latest release did not contain a release page")
        release_page = urlparse(html_url)
        if (
            release_page.scheme != "https"
            or release_page.netloc != "github.com"
            or release_page.path != f"/{REPOSITORY}/releases/tag/{tag}"
            or release_page.query
            or release_page.fragment
        ):
            raise UpdateError("The release page was outside the trusted update channel")
        published_at = release.get("published_at")
        status = UpdateStatus(
            supported=True,
            install_supported=self.install_supported,
            channel="stable",
            current_version=self.current_version,
            latest_version=latest_version,
            update_available=latest_tuple > parse_stable_version(self.current_version),
            release_url=html_url,
            published_at=published_at if isinstance(published_at, str) else None,
            checked_at=datetime.now(UTC).isoformat(),
            **self._last_install_fields(),
        )
        return AvailableUpdate(status=status, installer=installer, checksums=checksums)

    async def download_and_schedule(self) -> dict[str, object]:
        if self._install_lock.locked() or self._installation_scheduled:
            raise UpdateError("An update installation is already in progress")
        async with self._install_lock:
            return await self._download_and_schedule()

    async def _download_and_schedule(self) -> dict[str, object]:
        if not self.install_supported:
            raise UpdateError(
                "Automatic installation is only available in the packaged Windows app"
            )
        status = await self.check(force=True)
        if status.error:
            raise UpdateError(status.error)
        if not status.update_available or self._available is None or status.latest_version is None:
            raise UpdateError("Financier is already up to date")

        available = self._available
        update_dir = self.data_dir / "updates"
        update_dir.mkdir(parents=True, exist_ok=True)
        destination = update_dir / available.installer.name
        temporary = update_dir / f"{available.installer.name}.download"
        try:
            async with self._client() as client:
                checksum_payload = await _bounded_download(
                    client,
                    available.checksums.url,
                    maximum=MAX_CHECKSUM_BYTES,
                    label=CHECKSUM_ASSET,
                )
                expected = _checksum_for(
                    checksum_payload.decode("ascii"), available.installer.name
                )
                actual_hasher = hashlib.sha256()
                downloaded = 0
                async with client.stream("GET", available.installer.url) as response:
                    response.raise_for_status()
                    with temporary.open("wb") as stream:
                        async for chunk in response.aiter_bytes():
                            downloaded += len(chunk)
                            if downloaded > self.max_installer_bytes:
                                raise UpdateError("The downloaded installer size was invalid")
                            actual_hasher.update(chunk)
                            stream.write(chunk)
            if downloaded == 0:
                raise UpdateError("The downloaded installer size was invalid")
            actual = actual_hasher.hexdigest()
            if actual != expected:
                raise UpdateError("The downloaded installer failed SHA-256 verification")
            if available.installer.digest:
                if available.installer.digest.lower() != f"sha256:{actual}":
                    raise UpdateError("The installer did not match GitHub's release digest")
            os.replace(temporary, destination)
        except UpdateError:
            raise
        except (httpx.HTTPError, OSError, ValueError) as exc:
            raise UpdateError(f"Update download failed: {exc}") from exc
        finally:
            temporary.unlink(missing_ok=True)

        plan_path = update_dir / f"update-plan-{status.latest_version}.json"
        plan = UpdatePlan(
            schema_version=1,
            parent_pid=os.getpid(),
            installer=str(destination.resolve()),
            installer_sha256=actual,
            expected_version=status.latest_version,
            installed_executable=str(Path(sys.executable).resolve()),
            data_dir=str(self.data_dir.resolve()),
        )
        try:
            plan.write(plan_path)
        except OSError as exc:
            raise UpdateError(f"Could not prepare the update supervisor: {exc}") from exc
        self._installation_scheduled = True
        thread = threading.Thread(
            target=self._launch_after_response,
            args=(plan_path,),
            name="financier-update-launcher",
            daemon=True,
        )
        thread.start()
        return {
            "scheduled": True,
            "version": status.latest_version,
            "message": (
                "Financier will close now. The update supervisor will install, verify, "
                "and restart the application."
            ),
            "log_path": str(update_dir / "update.log"),
        }

    def _launch_after_response(self, plan_path: Path) -> None:
        time.sleep(self.launch_delay_seconds)
        try:
            self.launcher(plan_path)
            self.shutdown()
        except Exception as exc:  # pragma: no cover - post-response OS failure
            error_path = self.data_dir / "updates" / "update-error.log"
            error_path.write_text(f"Installer launch failed: {exc}\n", encoding="utf-8")
            self._installation_scheduled = False


def unsupported_update_status(current_version: str) -> UpdateStatus:
    return UpdateStatus(
        supported=False,
        install_supported=False,
        channel="stable",
        current_version=current_version,
        error="Automatic updates are available only in the Windows desktop app.",
    )
