$ErrorActionPreference = "Stop"
Set-StrictMode -Version Latest

$projectRoot = Split-Path -Parent $PSScriptRoot
$frontendRoot = Join-Path $projectRoot "frontend"

if ([System.Environment]::OSVersion.Platform -ne [System.PlatformID]::Win32NT) {
    throw "The Financier desktop executable must be built on Windows."
}
if (-not (Get-Command uv -ErrorAction SilentlyContinue)) {
    throw "uv is required. Install it from https://docs.astral.sh/uv/ and run this script again."
}
if (-not (Get-Command npm -ErrorAction SilentlyContinue)) {
    throw "Node.js and npm are required. Install the current Node.js LTS release and run this script again."
}

Write-Host "Preparing Financier desktop dependencies..." -ForegroundColor Cyan
& uv sync --project $projectRoot --extra desktop
if ($LASTEXITCODE -ne 0) { throw "Python dependency installation failed." }

& npm ci --prefix $frontendRoot
if ($LASTEXITCODE -ne 0) { throw "Frontend dependency installation failed." }

& npm run build --prefix $frontendRoot
if ($LASTEXITCODE -ne 0) { throw "Frontend build failed." }

Write-Host "Packaging Financier.exe..." -ForegroundColor Cyan
& uv run --project $projectRoot --extra desktop pyinstaller --clean --noconfirm (Join-Path $projectRoot "Financier.spec")
if ($LASTEXITCODE -ne 0) { throw "Windows packaging failed." }

Write-Host "Built: $(Join-Path $projectRoot 'dist\Financier.exe')" -ForegroundColor Green
