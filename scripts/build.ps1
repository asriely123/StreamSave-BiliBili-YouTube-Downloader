[CmdletBinding()]
param(
    [switch]$SkipInstall
)

$ErrorActionPreference = "Stop"
$projectRoot = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
$buildEnv = Join-Path $projectRoot ".venv-build"
$python = Join-Path $buildEnv "Scripts\python.exe"

if (-not (Test-Path -LiteralPath $python)) {
    py -3 -m venv $buildEnv
}

if (-not $SkipInstall) {
    & $python -m pip install --disable-pip-version-check -r (Join-Path $projectRoot "requirements-build.txt")
}

& $python -m PyInstaller `
    --noconfirm `
    --clean `
    --distpath (Join-Path $projectRoot "dist") `
    --workpath (Join-Path $projectRoot "build") `
    (Join-Path $projectRoot "packaging\StreamSave.spec")

Write-Host "Built: $(Join-Path $projectRoot 'dist\StreamSave.exe')"

