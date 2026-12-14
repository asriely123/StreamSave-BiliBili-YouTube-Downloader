[CmdletBinding()]
param(
    [switch]$SkipInstall
)

$ErrorActionPreference = "Stop"
$projectRoot = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
$buildEnv = Join-Path $projectRoot ".venv-build"
$python = Join-Path $buildEnv "Scripts\python.exe"

if (-not (Test-Path -LiteralPath $python)) {
    if (Get-Command py -ErrorAction SilentlyContinue) {
        py -3 -m venv $buildEnv
    }
    else {
        python -m venv $buildEnv
    }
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

$exePath = Join-Path $projectRoot "dist\StreamSave.exe"
$fileInfo = Get-Item -LiteralPath $exePath
$hash = (Get-FileHash -LiteralPath $exePath -Algorithm SHA256).Hash
Write-Host "Built: $exePath"
Write-Host ("Size:  {0:N2} MB ({1} bytes)" -f ($fileInfo.Length / 1MB), $fileInfo.Length)
Write-Host "SHA256: $hash"
