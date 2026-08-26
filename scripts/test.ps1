[CmdletBinding()]
param(
    [string]$PythonPath
)

$ErrorActionPreference = "Stop"
$projectRoot = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
$python = if ($PythonPath) {
    if (-not (Test-Path -LiteralPath $PythonPath)) {
        throw "Python executable not found: $PythonPath"
    }
    (Resolve-Path -LiteralPath $PythonPath).Path
}
else {
    Join-Path $projectRoot ".venv\Scripts\python.exe"
}

if (-not $PythonPath -and -not (Test-Path -LiteralPath $python)) {
    py -3 -m venv (Join-Path $projectRoot ".venv")
    if ($LASTEXITCODE -ne 0) {
        throw "Failed to create the test virtual environment."
    }
    & $python -m pip install --disable-pip-version-check -r (Join-Path $projectRoot "requirements.txt")
    if ($LASTEXITCODE -ne 0) {
        throw "Failed to install test dependencies."
    }
}

Push-Location $projectRoot
try {
    & $python -m unittest discover -s tests -v
    if ($LASTEXITCODE -ne 0) {
        throw "Tests failed with exit code $LASTEXITCODE."
    }
}
finally {
    Pop-Location
}
