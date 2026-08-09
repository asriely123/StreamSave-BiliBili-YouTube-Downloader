@echo off
setlocal
cd /d "%~dp0"

if not exist ".venv\Scripts\python.exe" (
    echo [1/3] Creating local Python environment...
    py -3 -m venv .venv 2>nul || python -m venv .venv
    if errorlevel 1 goto :error
)

echo [2/3] Checking dependencies...
".venv\Scripts\python.exe" -m pip install --disable-pip-version-check -q -r requirements.txt
if errorlevel 1 goto :error

echo [3/3] Starting StreamSave...
start "StreamSave" /b ".venv\Scripts\pythonw.exe" app.py
exit /b 0

:error
echo.
echo Startup failed. Make sure Python 3.10 or newer and internet access are available.
pause
exit /b 1

