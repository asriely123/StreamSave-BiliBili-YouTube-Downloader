from __future__ import annotations

import os
import subprocess
import sys
import threading
import time
import urllib.parse
import urllib.request
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

# PyInstaller's windowed mode intentionally sets these streams to None. Some
# server/dependency logging code still checks them during startup.
if sys.stdout is None:
    sys.stdout = open(os.devnull, "w", encoding="utf-8")
if sys.stderr is None:
    sys.stderr = open(os.devnull, "w", encoding="utf-8")

import uvicorn
import webview
from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse, Response
from pydantic import BaseModel

from downloader import DownloadCancelled, MediaDownloader, clean_error, format_bytes, is_supported_url


BASE_DIR = Path(__file__).resolve().parent
DEFAULT_OUTPUT = Path.home() / "Downloads"
THUMBNAIL_HOST_SUFFIXES = (".hdslb.com", ".biliimg.com", ".ytimg.com", ".googleusercontent.com")
backend = MediaDownloader()
app = FastAPI(title="StreamSave", docs_url=None, redoc_url=None)


@dataclass
class TaskState:
    status: str = "queued"
    progress: float = 0.0
    progress_text: str = "等待开始"
    error: str = ""
    output_dir: str = ""
    cancel_event: threading.Event = field(default_factory=threading.Event, repr=False)


tasks: dict[str, TaskState] = {}
tasks_lock = threading.Lock()
desktop_window: webview.Window | None = None
web_server: uvicorn.Server | None = None


class UrlRequest(BaseModel):
    url: str


class DownloadRequest(BaseModel):
    url: str
    mode: str
    quality: str = "1080p"
    audio_format: str = "MP3"
    output_dir: str = str(DEFAULT_OUTPUT)


class FolderRequest(BaseModel):
    folder: str = str(DEFAULT_OUTPUT)


@app.get("/")
def index() -> FileResponse:
    return FileResponse(BASE_DIR / "index.html")


@app.post("/api/analyze")
def analyze(request: UrlRequest) -> dict[str, Any]:
    url = request.url.strip()
    if not is_supported_url(url):
        raise HTTPException(400, "请输入有效的 YouTube 或 Bilibili 视频链接")
    try:
        info = backend.analyze(url)
    except Exception as error:
        raise HTTPException(400, clean_error(error)) from error
    return {
        "title": info.title,
        "channel": info.channel,
        "duration": info.duration,
        "thumbnail": (
            f"/api/thumbnail?url={urllib.parse.quote(info.thumbnail_url, safe='')}"
            if info.thumbnail_url
            else ""
        ),
        "resolutions": list(info.resolutions),
        "url": info.webpage_url,
        "platform": info.platform,
    }


@app.get("/api/thumbnail")
def thumbnail(url: str) -> Response:
    """Fetch trusted video thumbnails server-side to handle CDN hotlink protection."""
    try:
        parsed = urllib.parse.urlparse(url)
    except ValueError as error:
        raise HTTPException(400, "封面地址无效") from error
    host = (parsed.hostname or "").lower()
    if parsed.scheme not in {"http", "https"} or not any(host.endswith(suffix) for suffix in THUMBNAIL_HOST_SUFFIXES):
        raise HTTPException(400, "不受信任的封面地址")

    # Bilibili metadata often returns an http:// image URL. Use HTTPS and the
    # platform referer so hdslb.com's anti-hotlink policy accepts the request.
    safe_url = urllib.parse.urlunparse(parsed._replace(scheme="https"))
    headers = {"User-Agent": "Mozilla/5.0 StreamSave/1.0"}
    if host.endswith((".hdslb.com", ".biliimg.com")):
        headers["Referer"] = "https://www.bilibili.com/"
    elif host.endswith((".ytimg.com", ".googleusercontent.com")):
        headers["Referer"] = "https://www.youtube.com/"

    try:
        request = urllib.request.Request(safe_url, headers=headers)
        with urllib.request.urlopen(request, timeout=15) as remote:
            content = remote.read(10 * 1024 * 1024 + 1)
            content_type = remote.headers.get_content_type()
    except Exception as error:
        raise HTTPException(502, "封面读取失败") from error
    if len(content) > 10 * 1024 * 1024 or not content_type.startswith("image/"):
        raise HTTPException(502, "封面文件无效")
    return Response(content=content, media_type=content_type, headers={"Cache-Control": "public, max-age=3600"})


@app.post("/api/download")
def start_download(request: DownloadRequest) -> dict[str, str]:
    if not is_supported_url(request.url):
        raise HTTPException(400, "视频链接无效")
    if request.mode not in {"video", "audio"}:
        raise HTTPException(400, "下载模式无效")
    output_dir = Path(request.output_dir or DEFAULT_OUTPUT).expanduser().resolve()
    try:
        output_dir.mkdir(parents=True, exist_ok=True)
    except OSError as error:
        raise HTTPException(400, f"无法使用保存位置：{error}") from error

    task_id = uuid.uuid4().hex
    state = TaskState(output_dir=str(output_dir))
    with tasks_lock:
        tasks[task_id] = state

    thread = threading.Thread(target=_download_worker, args=(task_id, request, output_dir), daemon=True)
    thread.start()
    return {"task_id": task_id}


def _download_worker(task_id: str, request: DownloadRequest, output_dir: Path) -> None:
    state = tasks[task_id]

    def callback(data: dict[str, Any]) -> None:
        status = data.get("status")
        if status == "starting":
            state.status = "starting"
            state.progress_text = "正在获取媒体流…"
        elif status == "downloading":
            downloaded = data.get("downloaded_bytes") or 0
            total = data.get("total_bytes") or data.get("total_bytes_estimate") or 0
            state.status = "downloading"
            state.progress = min(1.0, downloaded / total) if total else state.progress
            details = format_bytes(downloaded)
            if total:
                details += f" / {format_bytes(total)}"
            if data.get("speed"):
                details += f" · {format_bytes(data['speed'])}/s"
            if data.get("eta") is not None:
                details += f" · 剩余 {int(data['eta'])} 秒"
            state.progress_text = details
        elif status == "finished":
            state.status = "processing"
            state.progress = 1.0
            state.progress_text = "正在合并媒体或转换格式…"

    try:
        backend.download(
            url=request.url,
            output_dir=output_dir,
            mode=request.mode,
            quality=request.quality,
            audio_format=request.audio_format,
            callback=callback,
            cancel_event=state.cancel_event,
        )
        state.status = "complete"
        state.progress = 1.0
        state.progress_text = "下载完成"
    except DownloadCancelled:
        state.status = "cancelled"
        state.progress_text = "下载已取消"
    except Exception as error:
        if state.cancel_event.is_set():
            state.status = "cancelled"
            state.progress_text = "下载已取消"
        else:
            state.status = "error"
            state.error = clean_error(error)
            state.progress_text = "下载失败"


@app.get("/api/tasks/{task_id}")
def task_status(task_id: str) -> dict[str, Any]:
    with tasks_lock:
        state = tasks.get(task_id)
    if not state:
        raise HTTPException(404, "任务不存在")
    return {
        "status": state.status,
        "progress": state.progress,
        "progress_text": state.progress_text,
        "error": state.error,
        "output_dir": state.output_dir,
    }


@app.post("/api/tasks/{task_id}/cancel")
def cancel_task(task_id: str) -> dict[str, bool]:
    with tasks_lock:
        state = tasks.get(task_id)
    if not state:
        raise HTTPException(404, "任务不存在")
    state.cancel_event.set()
    state.progress_text = "正在安全停止下载…"
    return {"ok": True}


@app.post("/api/select-folder")
def select_folder(request: FolderRequest) -> dict[str, str]:
    start_folder = request.folder or str(DEFAULT_OUTPUT)
    if os.name != "nt":
        return {"folder": start_folder}
    script = r"""
Add-Type -AssemblyName System.Windows.Forms
$dialog = New-Object System.Windows.Forms.FolderBrowserDialog
$dialog.Description = '选择下载文件的保存位置'
$dialog.ShowNewFolderButton = $true
if (Test-Path -LiteralPath $env:STREAMSAVE_START) { $dialog.SelectedPath = $env:STREAMSAVE_START }
if ($dialog.ShowDialog() -eq [System.Windows.Forms.DialogResult]::OK) { Write-Output $dialog.SelectedPath }
"""
    environment = os.environ.copy()
    environment["STREAMSAVE_START"] = start_folder
    result = subprocess.run(
        ["powershell", "-NoProfile", "-STA", "-Command", script],
        capture_output=True,
        text=True,
        timeout=300,
        env=environment,
        creationflags=subprocess.CREATE_NO_WINDOW,
    )
    folder = result.stdout.strip()
    return {"folder": folder or start_folder}


@app.post("/api/open-folder")
def open_folder(request: FolderRequest) -> dict[str, bool]:
    folder = Path(request.folder or DEFAULT_OUTPUT).expanduser().resolve()
    folder.mkdir(parents=True, exist_ok=True)
    if os.name == "nt":
        os.startfile(folder)  # type: ignore[attr-defined]
    else:
        subprocess.Popen(["open" if os.sys.platform == "darwin" else "xdg-open", str(folder)])
    return {"ok": True}


@app.post("/api/shutdown")
def shutdown() -> dict[str, bool]:
    """Close the desktop window after the response reaches the UI."""
    def stop_later() -> None:
        time.sleep(0.6)
        if desktop_window:
            desktop_window.destroy()
        else:
            os._exit(0)

    threading.Thread(target=stop_later, daemon=True).start()
    return {"ok": True}


def _existing_instance() -> bool:
    try:
        with urllib.request.urlopen("http://127.0.0.1:8765", timeout=1) as response:
            return b"StreamSave" in response.read(4096)
    except Exception:
        return False


def _focus_existing_window() -> None:
    if os.name != "nt":
        return
    try:
        import ctypes

        user32 = ctypes.windll.user32
        handle = user32.FindWindowW(None, "StreamSave")
        if handle:
            user32.ShowWindow(handle, 9)  # SW_RESTORE
            user32.SetForegroundWindow(handle)
    except Exception:
        pass


def _serve() -> None:
    global web_server
    config = uvicorn.Config(
        app,
        host="127.0.0.1",
        port=8765,
        log_level="warning",
        loop="asyncio",
        http="h11",
    )
    web_server = uvicorn.Server(config)
    web_server.run()


def _wait_until_ready(timeout: float = 20.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if _existing_instance():
            return True
        time.sleep(0.1)
    return False


def _window_closed() -> None:
    if web_server:
        web_server.should_exit = True


if __name__ == "__main__":
    if _existing_instance():
        _focus_existing_window()
        sys.exit(0)

    server_thread = threading.Thread(target=_serve, daemon=True)
    server_thread.start()
    if not _wait_until_ready():
        os._exit(1)

    cache_root = Path(os.environ.get("LOCALAPPDATA", str(Path.home()))) / "StreamSave" / "WebView"
    cache_root.mkdir(parents=True, exist_ok=True)
    desktop_window = webview.create_window(
        "StreamSave",
        "http://127.0.0.1:8765",
        width=1160,
        height=790,
        min_size=(900, 650),
        background_color="#FFF5F9",
        confirm_close=False,
        text_select=True,
        hidden=os.environ.get("STREAMSAVE_HEADLESS") == "1",
    )
    if desktop_window:
        desktop_window.events.closed += _window_closed
    try:
        webview.start(gui="edgechromium", debug=False, private_mode=False, storage_path=str(cache_root))
    finally:
        if web_server:
            web_server.should_exit = True
        server_thread.join(timeout=3)
