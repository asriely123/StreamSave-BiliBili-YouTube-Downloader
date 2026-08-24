[CmdletBinding()]
param(
    [switch]$SkipInstall,
    [string]$PythonPath
)

$ErrorActionPreference = "Stop"
$projectRoot = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
$buildEnv = Join-Path $projectRoot ".venv-build"
$python = if ($PythonPath) {
    if (-not (Test-Path -LiteralPath $PythonPath)) {
        throw "Python executable not found: $PythonPath"
    }
    (Resolve-Path -LiteralPath $PythonPath).Path
}
else {
    Join-Path $buildEnv "Scripts\python.exe"
}

if (-not $PythonPath -and -not (Test-Path -LiteralPath $python)) {
    py -3 -m venv $buildEnv
    if ($LASTEXITCODE -ne 0) {
        throw "Failed to create the build virtual environment."
    }
}

if (-not $SkipInstall) {
    & $python -m pip install --disable-pip-version-check -r (Join-Path $projectRoot "requirements-build.txt")
    if ($LASTEXITCODE -ne 0) {
        throw "Failed to install build dependencies."
    }
}

& $python -m PyInstaller `
    --noconfirm `
    --clean `
    --distpath (Join-Path $projectRoot "dist") `
    --workpath (Join-Path $projectRoot "build") `
    (Join-Path $projectRoot "packaging\StreamSave.spec")

if ($LASTEXITCODE -ne 0) {
    throw "PyInstaller failed with exit code $LASTEXITCODE."
}

Write-Host "Built: $(Join-Path $projectRoot 'dist\StreamSave.exe')"
