@echo off
setlocal
cd /d "%~dp0"

set "NEED_INSTALL=0"

if not exist ".venv\Scripts\python.exe" (
    echo [1/3] Creating local Python environment...
    py -3 -m venv .venv 2>nul || python -m venv .venv
    if errorlevel 1 goto :error
    set "NEED_INSTALL=1"
)

if "%NEED_INSTALL%"=="0" (
    ".venv\Scripts\python.exe" -c "import fastapi, uvicorn, webview, yt_dlp, imageio_ffmpeg" >nul 2>&1
    if errorlevel 1 set "NEED_INSTALL=1"
)

if "%NEED_INSTALL%"=="1" (
    echo [2/3] Installing dependencies...
    ".venv\Scripts\python.exe" -m pip install --disable-pip-version-check -q -r requirements.txt
    if errorlevel 1 goto :error
) else (
    echo [2/3] Dependencies ready.
)

echo [3/3] Starting StreamSave...
start "StreamSave" /b ".venv\Scripts\pythonw.exe" app.py
exit /b 0

:error
echo.
echo Startup failed. Make sure Python 3.10 or newer is installed.
echo If dependencies are not yet installed, an internet connection is required for first launch.
pause
exit /b 1
