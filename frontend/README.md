# Financier frontend

React + TypeScript overview dashboard for Financier. The interface connects to the FastAPI account, positions, trading-mode, and live market-stream contracts. If the backend is unavailable, it remains usable with clearly labeled deterministic demo data.

## Native Windows app

From the repository root:

```powershell
.\Start-Financier.ps1
```

The launcher installs source dependencies, builds this Vite application, and opens
it in the native Financier window. The local FastAPI engine and WebSocket feed share
the same loopback origin and stop with the window.

Source launches read `.env` from the repository root. Packaged launches read
`%LOCALAPPDATA%\Financier\.env`; this path remains writable when the executable is
installed under Program Files and does not depend on its working directory.

## Web development mode

Open two PowerShell windows from the repository root. In the first, start the backend:

```powershell
.\.venv\Scripts\Activate.ps1
uvicorn financier.app:app --reload --host 127.0.0.1 --port 8000
```

In the second, start the frontend:

```powershell
Set-Location .\frontend
npm install
npm run dev
```

Open [http://localhost:5173](http://localhost:5173).

### Mobile browser on a trusted network

There is no native iOS or Android application yet. The responsive web interface can
be opened from a phone on the same trusted Wi-Fi network while the web development
stack is running:

1. Start the backend and frontend using the commands above.
2. Run `ipconfig` and find the PC's IPv4 address on that Wi-Fi network.
3. On the phone, open `http://<PC-IP>:5173` (for example,
   `http://192.168.1.25:5173`).
4. If Windows prompts, allow Node.js on **private networks only**.

The Vite server proxies both HTTP and WebSocket traffic to the loopback backend, so
port 8000 does not need to be exposed to the LAN. This is a development convenience,
not a production remote-access design: do not use it on public Wi-Fi, port-forward
it, or expose it to the internet. Multi-user authentication is not implemented yet.

## Production build

```powershell
Set-Location .\frontend
npm install
npm run build
npm run preview
```

The static production output is written to `frontend/dist`.

## End-to-end tests

The Playwright suite starts an isolated FastAPI process and the Vite development
server automatically. The API is forced into deterministic demo/analysis mode,
live trading is disabled, and test state is stored in an operating-system
temporary directory.

```powershell
Set-Location .\frontend
npm run test:e2e
```

Useful variants:

```powershell
npm run test:e2e:headed
npm run test:e2e:debug
npm run test:e2e:report
```

The suite covers API health, every workspace route, browser/runtime errors,
market-to-ticket navigation, analysis-mode execution safeguards, strategy and
alert lifecycle operations, and mobile navigation. Failure screenshots, video,
traces, and diagnostics are written to `frontend/test-results`.

The `Playwright end-to-end` GitHub Actions workflow also runs on matching pull
requests, pushes to `master`, manual dispatches, and weekday schedules. Scheduled
or manual failures upload a 30-day evidence artifact and create or update a
fingerprinted GitHub Issue labeled `automated-e2e` and `needs-codex-fix`.

## Configuration

HTTP and WebSocket requests use the current origin by default. Set `VITE_API_URL`
and `VITE_WS_URL` only when developing against a backend on another origin. The
desktop bootstrap token is captured from the launch URL, removed from browser
history, and attached to REST headers and WebSocket query parameters automatically.

Account, position, and market numeric fields are normalized at this boundary because
Pydantic may serialize `Decimal` values as JSON strings.

The emergency kill-switch interaction is wired to the backend and requires typed confirmation. The environment control is deliberately informational on this overview page: paper/live changes must go through the backend's gated activation workflow.
