$ErrorActionPreference = "Stop"
Set-StrictMode -Version Latest

$projectRoot = $PSScriptRoot
$frontendRoot = Join-Path $projectRoot "frontend"

if (-not (Get-Command uv -ErrorAction SilentlyContinue)) {
    throw "uv is required. Install it from https://docs.astral.sh/uv/ and run this script again."
}
if (-not (Get-Command npm -ErrorAction SilentlyContinue)) {
    throw "Node.js and npm are required. Install the current Node.js LTS release and run this script again."
}

Write-Host "Preparing Financier desktop..." -ForegroundColor Cyan
& uv sync --project $projectRoot --extra desktop
if ($LASTEXITCODE -ne 0) { throw "Python dependency installation failed." }

$nodeModules = Join-Path $frontendRoot "node_modules"
$packageLock = Join-Path $frontendRoot "package-lock.json"
$installStamp = Join-Path $nodeModules ".financier-package-lock.sha256"
$packageLockHash = (Get-FileHash -LiteralPath $packageLock -Algorithm SHA256).Hash
$installedHash = if (Test-Path -LiteralPath $installStamp) {
    (Get-Content -LiteralPath $installStamp -Raw).Trim()
} else {
    ""
}

$needsFrontendInstall = -not (Test-Path -LiteralPath $nodeModules)
if (-not $needsFrontendInstall -and -not $installedHash) {
    # Adopt a valid pre-existing installation without destructively reinstalling it.
    & npm ls --prefix $frontendRoot --depth=0 --silent
    $needsFrontendInstall = $LASTEXITCODE -ne 0
    if (-not $needsFrontendInstall) {
        Set-Content -LiteralPath $installStamp -Value $packageLockHash -NoNewline
        $installedHash = $packageLockHash
    }
}
if (-not $needsFrontendInstall -and $installedHash -ne $packageLockHash) {
    $needsFrontendInstall = $true
}

if ($needsFrontendInstall) {
    Write-Host "Installing frontend dependencies..." -ForegroundColor Cyan
    # Install in place so Windows can retain native modules held by a running preview.
    & npm install --prefix $frontendRoot --no-audit --no-fund
    if ($LASTEXITCODE -ne 0) { throw "Frontend dependency installation failed." }
    Set-Content -LiteralPath $installStamp -Value $packageLockHash -NoNewline
} else {
    Write-Host "Frontend dependencies are already current; skipping npm install." -ForegroundColor DarkGray
}

& npm run build --prefix $frontendRoot
if ($LASTEXITCODE -ne 0) { throw "Frontend build failed." }

Write-Host "Opening Financier..." -ForegroundColor Green
& uv run --project $projectRoot --extra desktop financier-desktop
if ($LASTEXITCODE -ne 0) { throw "Financier closed with an error." }
