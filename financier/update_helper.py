"""Out-of-process Windows update supervisor for the packaged desktop app."""

from __future__ import annotations

import ctypes
import hashlib
import json
import os
import re
import subprocess
import sys
from ctypes import wintypes
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from pathlib import Path

_STABLE_VERSION = re.compile(r"^\d+\.\d+\.\d+$")
_INSTALLER_TIMEOUT_SECONDS = 15 * 60
_PARENT_EXIT_TIMEOUT_SECONDS = 60
_VERSION_PROBE_TIMEOUT_SECONDS = 60
_WAIT_OBJECT_0 = 0
_WAIT_TIMEOUT = 258
_SYNCHRONIZE = 0x00100000


class UpdateSupervisorError(RuntimeError):
    """A controlled update failure that can be recorded and shown to the user."""


@dataclass(frozen=True)
class UpdatePlan:
    """The immutable handoff from the running app to its update supervisor."""

    schema_version: int
    parent_pid: int
    installer: str
    installer_sha256: str
    expected_version: str
    installed_executable: str
    data_dir: str

    def write(self, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        temporary = path.with_suffix(f"{path.suffix}.writing")
        temporary.write_text(
            json.dumps(asdict(self), indent=2, sort_keys=True),
            encoding="utf-8",
        )
        os.replace(temporary, path)

    @classmethod
    def read_and_validate(cls, path: Path) -> UpdatePlan:
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
            plan = cls(**raw)
        except (OSError, TypeError, ValueError, json.JSONDecodeError) as exc:
            raise UpdateSupervisorError(f"The update plan was invalid: {exc}") from exc

        if plan.schema_version != 1:
            raise UpdateSupervisorError("The update plan version was unsupported")
        if (
            plan.parent_pid <= 0
            or not _STABLE_VERSION.fullmatch(plan.expected_version)
            or not re.fullmatch(r"[0-9a-f]{64}", plan.installer_sha256)
        ):
            raise UpdateSupervisorError("The update plan contained invalid process or version data")

        data_dir = Path(plan.data_dir).resolve()
        update_dir = (data_dir / "updates").resolve()
        installer = Path(plan.installer).resolve()
        executable = Path(plan.installed_executable).resolve()
        expected_installer = f"Financier-Setup-{plan.expected_version}.exe"
        if path.resolve().parent != update_dir:
            raise UpdateSupervisorError("The update plan was outside Financier's update directory")
        if installer.parent != update_dir or installer.name != expected_installer:
            raise UpdateSupervisorError("The installer path did not match the verified update")
        if executable.name.casefold() != "financier.exe":
            raise UpdateSupervisorError("The installed executable path was invalid")
        return plan


def _timestamp() -> str:
    return datetime.now(UTC).isoformat()


def _append_log(path: Path, message: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as stream:
        stream.write(f"{_timestamp()} {message}\n")


def _write_result(
    path: Path,
    *,
    status: str,
    version: str,
    message: str,
    log_path: Path,
) -> None:
    payload = {
        "status": status,
        "version": version,
        "message": message,
        "log_path": str(log_path),
        "recorded_at": _timestamp(),
    }
    temporary = path.with_suffix(f"{path.suffix}.writing")
    temporary.write_text(json.dumps(payload, indent=2, sort_keys=True), encoding="utf-8")
    os.replace(temporary, path)


def _wait_for_windows_process(pid: int, timeout_seconds: int) -> bool:
    if os.name != "nt":  # pragma: no cover - helper only runs in the Windows package
        raise UpdateSupervisorError("The update supervisor is only supported on Windows")
    kernel32 = ctypes.windll.kernel32  # type: ignore[attr-defined]
    kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    kernel32.OpenProcess.restype = wintypes.HANDLE
    kernel32.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
    kernel32.WaitForSingleObject.restype = wintypes.DWORD
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    kernel32.CloseHandle.restype = wintypes.BOOL
    handle = kernel32.OpenProcess(_SYNCHRONIZE, False, pid)
    if not handle:
        # The process already exited between the handoff and this call.
        return True
    try:
        result = kernel32.WaitForSingleObject(handle, int(timeout_seconds * 1000))
    finally:
        kernel32.CloseHandle(handle)
    if result == _WAIT_OBJECT_0:
        return True
    if result == _WAIT_TIMEOUT:
        return False
    raise UpdateSupervisorError(f"Windows could not wait for Financier (result {result})")


def _run_installer(installer: Path) -> int:
    flags = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
    completed = subprocess.run(  # noqa: S603 - verified release asset, exact path
        [
            str(installer),
            "/SILENT",
            "/SUPPRESSMSGBOXES",
            "/NORESTART",
            "/CLOSEAPPLICATIONS",
        ],
        close_fds=True,
        creationflags=flags,
        timeout=_INSTALLER_TIMEOUT_SECONDS,
        check=False,
    )
    return completed.returncode


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _probe_installed_version(executable: Path, update_dir: Path) -> str:
    probe_path = update_dir / "installed-version.txt"
    probe_path.unlink(missing_ok=True)
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    completed = subprocess.run(  # noqa: S603 - fixed installed executable path
        [str(executable), "--write-version", str(probe_path)],
        close_fds=True,
        creationflags=flags,
        timeout=_VERSION_PROBE_TIMEOUT_SECONDS,
        check=False,
    )
    if completed.returncode != 0:
        raise UpdateSupervisorError(
            f"The installed application version probe exited with code {completed.returncode}"
        )
    try:
        version = probe_path.read_text(encoding="ascii").strip()
    except OSError as exc:
        raise UpdateSupervisorError("The installed application did not report its version") from exc
    finally:
        probe_path.unlink(missing_ok=True)
    return version


def _relaunch(executable: Path) -> None:
    flags = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
    subprocess.Popen(  # noqa: S603 - fixed installed executable path
        [str(executable)],
        cwd=str(executable.parent),
        close_fds=True,
        creationflags=flags,
    )


def _show_failure(message: str) -> None:
    if os.name != "nt":  # pragma: no cover - helper only runs in the Windows package
        return
    try:
        ctypes.windll.user32.MessageBoxW(  # type: ignore[attr-defined]
            None,
            message,
            "Financier update failed",
            0x00000010,
        )
    except Exception:
        pass


def run_update_supervisor(plan_path: Path) -> int:
    """Apply one verified update, validate it, and relaunch the installed app."""
    plan: UpdatePlan | None = None
    update_dir = plan_path.resolve().parent
    log_path = update_dir / "update.log"
    result_path = update_dir / "update-result.json"
    current_executable = Path(sys.executable).resolve()
    executable: Path | None = (
        current_executable
        if current_executable.name.casefold() == "financier.exe"
        else None
    )
    ready_path = plan_path.with_suffix(".ready")
    try:
        plan = UpdatePlan.read_and_validate(plan_path)
        installer = Path(plan.installer).resolve()
        executable = Path(plan.installed_executable).resolve()
        if not installer.is_file():
            raise UpdateSupervisorError("The verified installer was no longer available")
        if _sha256_file(installer) != plan.installer_sha256:
            raise UpdateSupervisorError(
                "The staged installer changed after download verification"
            )
        ready_path.write_text(_timestamp(), encoding="ascii")
        _append_log(
            log_path,
            f"Starting supervised update to {plan.expected_version}; parent PID "
            f"{plan.parent_pid}.",
        )
        if not _wait_for_windows_process(
            plan.parent_pid, _PARENT_EXIT_TIMEOUT_SECONDS
        ):
            raise UpdateSupervisorError(
                "Financier did not close within 60 seconds; installation was not started"
            )
        _append_log(log_path, "Main application exited; starting the verified installer.")
        installer_exit_code = _run_installer(installer)
        _append_log(log_path, f"Installer exited with code {installer_exit_code}.")
        if installer_exit_code != 0:
            raise UpdateSupervisorError(
                f"The Windows installer exited with code {installer_exit_code}"
            )
        if not executable.is_file():
            raise UpdateSupervisorError("The installed Financier executable was missing")
        installed_version = _probe_installed_version(executable, update_dir)
        if installed_version != plan.expected_version:
            raise UpdateSupervisorError(
                f"Installed version {installed_version!r} did not match "
                f"{plan.expected_version!r}"
            )
        message = (
            f"Financier {plan.expected_version} was installed, verified, and restarted."
        )
        _write_result(
            result_path,
            status="succeeded",
            version=plan.expected_version,
            message=message,
            log_path=log_path,
        )
        _append_log(log_path, message)
        _relaunch(executable)
        return 0
    except (OSError, subprocess.SubprocessError, UpdateSupervisorError) as exc:
        version = plan.expected_version if plan is not None else "unknown"
        message = f"Update to Financier {version} failed: {exc}"
        try:
            _append_log(log_path, message)
            _write_result(
                result_path,
                status="failed",
                version=version,
                message=message,
                log_path=log_path,
            )
        except OSError:
            pass
        _show_failure(f"{message}\n\nDetails: {log_path}")
        if executable is not None and executable.is_file():
            try:
                _relaunch(executable)
            except OSError:
                pass
        return 1
    finally:
        for cleanup_path in (ready_path, plan_path):
            try:
                cleanup_path.unlink(missing_ok=True)
            except OSError:
                pass
