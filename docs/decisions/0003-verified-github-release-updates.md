# ADR 0003: Verified GitHub Release desktop updates

**Status:** Accepted
**Date:** 2026-07-26

## Context

Financier is distributed as a per-user Windows installer and a portable executable.
Users need a dependable path from an installed version to the current release without
manually watching the repository. Updating executable code is security-sensitive:
an untrusted URL, prerelease, renamed asset, or corrupted download must never execute.
The local web API also serves browser/mobile workflows that must not gain permission to
launch programs on a server.

## Decision

The packaged Windows desktop uses the repository's latest stable GitHub Release as its
single update channel.

- The frontend checks for updates after desktop startup and allows manual refresh.
- A newer stable semantic version is announced globally and in Settings.
- Download and installation require a separate explicit user confirmation.
- The backend selects the exact `Financier-Setup-<version>.exe` asset; callers cannot
  provide a version, filename, or URL.
- Release pages and asset URLs must use HTTPS and the exact
  `github.com/RobNel12/Financier` release path.
- The downloaded installer must match the exact entry in `SHA256SUMS.txt` and, when
  supplied, GitHub's independent asset digest.
- The installer is staged under `%LOCALAPPDATA%\Financier\updates`. Financier copies
  its frozen executable into that directory and starts the copy in supervisor mode
  without a command shell. The private copy leaves the installed executable unlocked
  for replacement and acknowledges a validated handoff before the main window closes.
- The supervisor waits for the main process to exit, runs Inno Setup synchronously,
  rechecks the staged installer's digest, checks Inno Setup's exit code, probes the
  newly installed executable for the exact release version, records a durable result,
  and only then relaunches the application.
- Failed updates display a Windows error and remain diagnosable through
  `%LOCALAPPDATA%\Financier\updates\update.log`. When an executable remains available,
  the supervisor relaunches it as a recovery path.
- Installer launch is disabled outside an Inno-managed frozen Windows desktop process.
  Portable, server, browser, mobile, and source-development runtimes receive status
  only.
- Network and metadata failures are controlled update errors; they do not stop trading
  services or become generic HTTP 500 responses.

## Consequences

The original v0.3.0-v0.4.0 handoff launched Inno Setup without supervising shutdown,
installation, verification, or restart. Those versions require a one-time manual
installer upgrade to v0.4.1. Updates initiated by v0.4.1 and later use the supervised
protocol. Releases remain coupled to the existing version-alignment test and tagged
GitHub Actions installer workflow.

SHA-256 validates release integrity but does not replace Authenticode publisher
identity. The installer remains subject to SmartScreen warnings until code signing is
configured. Automatic installation therefore remains user-approved, never unattended.
