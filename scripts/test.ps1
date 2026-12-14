[CmdletBinding()]
param()

$ErrorActionPreference = "Stop"
$projectRoot = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
$python = Join-Path $projectRoot ".venv\Scripts\python.exe"

if (-not (Test-Path -LiteralPath $python)) {
    if (Get-Command py -ErrorAction SilentlyContinue) {
        py -3 -m venv (Join-Path $projectRoot ".venv")
    }
    else {
        python -m venv (Join-Path $projectRoot ".venv")
    }
    & $python -m pip install --disable-pip-version-check -r (Join-Path $projectRoot "requirements.txt")
}

Push-Location $projectRoot
try {
    & $python -m unittest discover -s tests -v
}
finally {
    Pop-Location
}
