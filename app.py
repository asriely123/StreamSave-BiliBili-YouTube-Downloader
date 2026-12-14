from __future__ import annotations

import hmac
import json
import logging
from logging.handlers import RotatingFileHandler
import os
import secrets
import socket
import subprocess
import sys
import threading
import time
import urllib.error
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
from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.responses import HTMLResponse, Response
from pydantic import BaseModel

from downloader import (
    ALLOWED_MODES,
    DownloadCancelled,
    MediaDownloader,
    clean_error,
    format_bytes,
    normalize_audio_format,
    normalize_url,
    parse_quality_height,
)


SERVER_HOST = "127.0.0.1"
DEFAULT_PORT = 8765
LOCAL_HOSTS = frozenset({"127.0.0.1", "localhost"})
APP_USER_MODEL_ID = "StreamSave.Desktop"
MUTEX_NAME = "Local\\StreamSave_SingleInstance_Mutex"
ERROR_ALREADY_EXISTS = 183
THUMBNAIL_HOST_SUFFIXES = (".hdslb.com", ".biliimg.com", ".ytimg.com", ".googleusercontent.com")
THUMBNAIL_MAX_BYTES = 10 * 1024 * 1024
THUMBNAIL_MAX_REDIRECTS = 3
TOKEN_HEADER = "X-StreamSave-Token"
DEFAULT_OUTPUT = Path.home() / "Downloads"
APP_DATA_DIR = Path(os.environ.get("LOCALAPPDATA", str(Path.home()))) / "StreamSave"
INSTANCE_FILE = APP_DATA_DIR / "instance.json"
LOG_FILE = APP_DATA_DIR / "streamsave.log"

logger = logging.getLogger("streamsave")


def _resource_dir() -> Path:
    if getattr(sys, "frozen", False) and hasattr(sys, "_MEIPASS"):
        return Path(sys._MEIPASS)
    return Path(__file__).resolve().parent


def _configure_logging() -> None:
    if logger.handlers:
        return
    logger.setLevel(logging.INFO)
    try:
        APP_DATA_DIR.mkdir(parents=True, exist_ok=True)
        handler = RotatingFileHandler(
            LOG_FILE,
            maxBytes=512 * 1024,
            backupCount=1,
            encoding="utf-8",
        )
        handler.setFormatter(logging.Formatter("%(asctime)s [%(levelname)s] %(message)s"))
        logger.addHandler(handler)
    except OSError:
        logger.addHandler(logging.NullHandler())


BASE_DIR = _resource_dir()
ICON_PATH = BASE_DIR / "streamsave.ico"
API_TOKEN = secrets.token_urlsafe(32)
server_port = DEFAULT_PORT

_backend: MediaDownloader | None = None
_backend_lock = threading.Lock()
_folder_dialog_lock = threading.Lock()
_instance_mutex_handle: int | None = None
_server_startup_error: BaseException | None = None
_tray_icon: Any = None
_tray_icon_image: Any = None
_native_icon_handles: list[int] = []

app = FastAPI(title="StreamSave", docs_url=None, redoc_url=None, openapi_url=None)


def get_backend() -> MediaDownloader:
    global _backend
    with _backend_lock:
        if _backend is None:
            _backend = MediaDownloader()
        return _backend


MAX_TASK_HISTORY = 50
TERMINAL_TASK_STATUSES = frozenset({"complete", "cancelled", "error"})


@dataclass
class TaskState:
    status: str = "queued"
    progress: float = 0.0
    progress_text: str = "等待开始"
    error: str = ""
    output_dir: str = ""
    output_file: str = ""
    cancel_event: threading.Event = field(default_factory=threading.Event, repr=False)


tasks: dict[str, TaskState] = {}
tasks_lock = threading.Lock()
desktop_window: webview.Window | None = None
web_server: uvicorn.Server | None = None


def _update_task(task_id: str, **updates: Any) -> None:
    with tasks_lock:
        state = tasks.get(task_id)
        if state is None:
            return
        for key, value in updates.items():
            setattr(state, key, value)


def _prune_old_tasks() -> None:
    if len(tasks) <= MAX_TASK_HISTORY:
        return
    removable = [tid for tid, st in tasks.items() if st.status in TERMINAL_TASK_STATUSES]
    excess = len(tasks) - MAX_TASK_HISTORY
    for tid in removable[:excess]:
        tasks.pop(tid, None)


class UrlRequest(BaseModel):
    url: str


class DownloadRequest(BaseModel):
    url: str
    mode: str
    quality: str = "1080p"
    audio_format: str = "MP3"
    output_dir: str = ""
    premiere_compat: bool = False


class FolderRequest(BaseModel):
    folder: str = ""


def _resolve_output_dir(raw_folder: str | None) -> Path:
    cleaned = (raw_folder or "").strip()
    return Path(cleaned or DEFAULT_OUTPUT).expanduser().resolve()


def _parse_host_header(host_header: str) -> tuple[str, int | None]:
    raw = host_header.strip()
    if not raw:
        return "", None
    parsed = urllib.parse.urlparse(f"http://{raw}")
    try:
        port = parsed.port
    except ValueError:
        return "", None
    return (parsed.hostname or "").lower().rstrip("."), port


def _is_allowed_host(host_header: str) -> bool:
    host, _ = _parse_host_header(host_header)
    return host in LOCAL_HOSTS


def _is_allowed_origin(origin_or_referer: str, expected_port: int | None = None) -> bool:
    raw = origin_or_referer.strip()
    if not raw:
        return True
    if raw.lower() == "null":
        return False
    try:
        parsed = urllib.parse.urlparse(raw)
        port = parsed.port
    except ValueError:
        return False
    host = (parsed.hostname or "").lower().rstrip(".")
    if parsed.scheme != "http" or host not in LOCAL_HOSTS:
        return False
    if expected_port is not None and port is not None and port != expected_port:
        return False
    return True


def _verify_local_request(request: Request, *, require_token: bool = True, query_token: str | None = None) -> None:
    if not _is_allowed_host(request.headers.get("host", "")):
        raise HTTPException(403, "不允许的主机头")

    origin = request.headers.get("origin", "")
    if origin and not _is_allowed_origin(origin, expected_port=server_port):
        raise HTTPException(403, "不允许的跨站请求来源")

    referer = request.headers.get("referer", "")
    if referer and not _is_allowed_origin(referer, expected_port=server_port):
        raise HTTPException(403, "不允许的引用来源")

    if require_token:
        supplied = request.headers.get(TOKEN_HEADER) if query_token is None else query_token
        if not supplied or not hmac.compare_digest(supplied, API_TOKEN):
            raise HTTPException(403, "请求未授权")


def require_api_auth(request: Request) -> None:
    _verify_local_request(request, require_token=True)


def require_local_host(request: Request) -> None:
    _verify_local_request(request, require_token=False)


def _is_allowed_thumbnail_host(host: str) -> bool:
    normalized = host.lower().rstrip(".")
    if not normalized:
        return False
    for suffix in THUMBNAIL_HOST_SUFFIXES:
        bare = suffix.lstrip(".")
        if normalized == bare or normalized.endswith(suffix):
            return True
    return False


def _validate_thumbnail_url(url: str) -> tuple[urllib.parse.ParseResult, str]:
    try:
        parsed = urllib.parse.urlparse(url.strip())
        port = parsed.port
    except ValueError as error:
        raise HTTPException(400, "封面地址无效") from error

    host = (parsed.hostname or "").lower().rstrip(".")
    if (
        parsed.scheme not in {"http", "https"}
        or parsed.username is not None
        or parsed.password is not None
        or port not in {None, 80, 443}
        or not _is_allowed_thumbnail_host(host)
    ):
        raise HTTPException(400, "不受信任的封面地址")
    return parsed, host


def _thumbnail_headers_for_host(host: str) -> dict[str, str]:
    headers = {"User-Agent": "Mozilla/5.0 StreamSave/1.0"}
    if host == "hdslb.com" or host == "biliimg.com" or host.endswith((".hdslb.com", ".biliimg.com")):
        headers["Referer"] = "https://www.bilibili.com/"
    elif host == "ytimg.com" or host == "googleusercontent.com" or host.endswith((".ytimg.com", ".googleusercontent.com")):
        headers["Referer"] = "https://www.youtube.com/"
    return headers


class _SafeThumbnailRedirectHandler(urllib.request.HTTPRedirectHandler):
    max_redirections = THUMBNAIL_MAX_REDIRECTS

    def redirect_request(
        self,
        req: urllib.request.Request,
        fp: Any,
        code: int,
        msg: str,
        headers: Any,
        newurl: str,
    ) -> urllib.request.Request | None:
        resolved_url = urllib.parse.urljoin(req.full_url, newurl)
        try:
            parsed, host = _validate_thumbnail_url(resolved_url)
        except HTTPException as error:
            raise urllib.error.HTTPError(
                resolved_url,
                403,
                "Redirect target not allowed",
                headers,
                fp,
            ) from error
        safe_url = urllib.parse.urlunparse(parsed._replace(scheme="https"))
        return urllib.request.Request(safe_url, headers=_thumbnail_headers_for_host(host))


def _inject_token_into_html(html: str, token: str) -> str:
    meta_tag = f'<meta name="streamsave-token" content="{token}">'
    if "</head>" in html:
        return html.replace("</head>", f"  {meta_tag}\n</head>", 1)
    return f"{meta_tag}\n{html}"


@app.get("/", dependencies=[Depends(require_local_host)])
def index() -> HTMLResponse:
    html = (BASE_DIR / "index.html").read_text(encoding="utf-8")
    return HTMLResponse(
        content=_inject_token_into_html(html, API_TOKEN),
        headers={"Cache-Control": "no-store"},
    )


@app.get("/favicon.ico", dependencies=[Depends(require_local_host)])
def favicon() -> Response:
    if not ICON_PATH.is_file():
        raise HTTPException(404, "图标文件不存在")
    return Response(
        content=ICON_PATH.read_bytes(),
        media_type="image/x-icon",
        headers={"Cache-Control": "public, max-age=86400"},
    )


@app.get("/api/health", dependencies=[Depends(require_local_host)])
def health() -> dict[str, Any]:
    return {"app": "StreamSave", "ok": True}


@app.get("/api/config", dependencies=[Depends(require_api_auth)])
def get_config() -> dict[str, Any]:
    return {
        "default_output_dir": str(DEFAULT_OUTPUT),
        "port": server_port,
    }


@app.post("/api/analyze", dependencies=[Depends(require_api_auth)])
def analyze(request: UrlRequest) -> dict[str, Any]:
    normalized_url = normalize_url(request.url)
    if not normalized_url:
        raise HTTPException(400, "请输入有效的 YouTube 或 Bilibili 视频链接")
    try:
        info = get_backend().analyze(normalized_url)
    except Exception as error:
        logger.warning("Analyze failed for %s: %s", normalized_url, error)
        raise HTTPException(400, clean_error(error)) from error
    return {
        "title": info.title,
        "channel": info.channel,
        "duration": info.duration,
        "thumbnail": (
            f"/api/thumbnail?url={urllib.parse.quote(info.thumbnail_url, safe='')}"
            f"&token={urllib.parse.quote(API_TOKEN, safe='')}"
            if info.thumbnail_url
            else ""
        ),
        "resolutions": list(info.resolutions),
        "h264_resolutions": list(info.h264_resolutions),
        "url": info.webpage_url,
        "platform": info.platform,
    }


@app.get("/api/thumbnail")
def thumbnail(url: str, request: Request, token: str = "") -> Response:
    """Fetch trusted video thumbnails server-side to handle CDN hotlink protection."""
    _verify_local_request(request, require_token=True, query_token=token)
    parsed, host = _validate_thumbnail_url(url)

    # Bilibili metadata often returns an http:// image URL. Use HTTPS and the
    # platform referer so hdslb.com's anti-hotlink policy accepts the request.
    safe_url = urllib.parse.urlunparse(parsed._replace(scheme="https"))
    opener = urllib.request.build_opener(_SafeThumbnailRedirectHandler())

    try:
        remote_request = urllib.request.Request(safe_url, headers=_thumbnail_headers_for_host(host))
        with opener.open(remote_request, timeout=15) as remote:
            _validate_thumbnail_url(remote.geturl())
            content = remote.read(THUMBNAIL_MAX_BYTES + 1)
            content_type = remote.headers.get_content_type()
    except HTTPException:
        raise
    except urllib.error.HTTPError as error:
        if error.code == 403 and "Redirect target not allowed" in str(error.reason):
            raise HTTPException(400, "不受信任的封面跳转地址") from error
        raise HTTPException(502, "封面读取失败") from error
    except Exception as error:
        raise HTTPException(502, "封面读取失败") from error

    if len(content) > THUMBNAIL_MAX_BYTES or not content_type.startswith("image/") or content_type == "image/svg+xml":
        raise HTTPException(502, "封面文件无效")
    return Response(
        content=content,
        media_type=content_type,
        headers={
            "Cache-Control": "private, max-age=3600",
            "X-Content-Type-Options": "nosniff",
            "Content-Security-Policy": "sandbox",
        },
    )


@app.post("/api/download", dependencies=[Depends(require_api_auth)])
def start_download(request: DownloadRequest) -> dict[str, str]:
    normalized_url = normalize_url(request.url)
    if not normalized_url:
        raise HTTPException(400, "视频链接无效")
    if request.mode not in ALLOWED_MODES:
        raise HTTPException(400, "下载模式无效")

    validated_quality = request.quality
    validated_audio = request.audio_format
    try:
        if request.mode == "video":
            validated_quality = f"{parse_quality_height(request.quality)}p"
        else:
            validated_audio = normalize_audio_format(request.audio_format)
    except ValueError as error:
        raise HTTPException(400, str(error)) from error

    output_dir = _resolve_output_dir(request.output_dir)
    try:
        output_dir.mkdir(parents=True, exist_ok=True)
    except OSError as error:
        raise HTTPException(400, f"无法使用保存位置：{error}") from error

    normalized_request = DownloadRequest(
        url=normalized_url,
        mode=request.mode,
        quality=validated_quality,
        audio_format=validated_audio,
        output_dir=str(output_dir),
        premiere_compat=bool(request.premiere_compat) if request.mode == "video" else False,
    )

    task_id = uuid.uuid4().hex
    state = TaskState(output_dir=str(output_dir))
    with tasks_lock:
        tasks[task_id] = state
        _prune_old_tasks()

    thread = threading.Thread(target=_download_worker, args=(task_id, normalized_request, output_dir), daemon=True)
    thread.start()
    return {"task_id": task_id}


def _download_worker(task_id: str, request: DownloadRequest, output_dir: Path) -> None:
    with tasks_lock:
        state = tasks.get(task_id)
    if state is None:
        return
    cancel_event = state.cancel_event

    def callback(data: dict[str, Any]) -> None:
        status = data.get("status")
        stream_count = max(1, int(data.get("stream_count") or 1))
        stream_index = max(1, int(data.get("stream_index") or 1))

        if status == "starting":
            _update_task(task_id, status="starting", progress=0.0, progress_text="正在获取媒体流…")
        elif status == "downloading":
            downloaded = data.get("downloaded_bytes") or 0
            total = data.get("total_bytes") or data.get("total_bytes_estimate") or 0
            raw_ratio = min(1.0, downloaded / total) if total else None

            if stream_count >= 2:
                if stream_index == 1:
                    base, span, prefix = 0.0, 0.80, "视频流 · "
                else:
                    base, span, prefix = 0.80, 0.15, "音频流 · "
            else:
                base, span, prefix = 0.0, 0.95, ""

            details = prefix + format_bytes(downloaded)
            if total:
                details += f" / {format_bytes(total)}"
            if data.get("speed"):
                details += f" · {format_bytes(data['speed'])}/s"
            if data.get("eta") is not None:
                details += f" · 剩余 {int(data['eta'])} 秒"

            updates: dict[str, Any] = {"status": "downloading", "progress_text": details}
            if raw_ratio is not None:
                updates["progress"] = min(0.95, base + raw_ratio * span)
            _update_task(task_id, **updates)
        elif status == "finished":
            if stream_count >= 2 and stream_index < stream_count:
                _update_task(
                    task_id,
                    status="downloading",
                    progress=0.80,
                    progress_text="视频流已就绪，正在获取音频流…",
                )
            else:
                _update_task(
                    task_id,
                    status="processing",
                    progress=0.96,
                    progress_text="正在合并音视频…" if request.mode == "video" else "正在转换音频格式…",
                )
        elif status == "processing":
            _update_task(
                task_id,
                status="processing",
                progress=0.96,
                progress_text=str(data.get("detail") or "正在合并媒体或转换格式…"),
            )
        elif status == "transcoding":
            ratio = max(0.0, min(0.99, float(data.get("progress") or 0.0)))
            detail = str(data.get("detail") or "正在转码为 H.264（Premiere 兼容）…")
            text = f"{detail} {int(round(ratio * 100))}%" if ratio > 0 else detail
            _update_task(task_id, status="transcoding", progress=ratio, progress_text=text)

    try:
        output_file = get_backend().download(
            url=request.url,
            output_dir=output_dir,
            mode=request.mode,
            quality=request.quality,
            audio_format=request.audio_format,
            callback=callback,
            cancel_event=cancel_event,
            premiere_compat=request.premiere_compat,
        )
        if cancel_event.is_set():
            _update_task(task_id, status="cancelled", progress_text="下载已取消")
        else:
            _update_task(
                task_id,
                status="complete",
                progress=1.0,
                progress_text="下载完成",
                output_file=str(output_file) if output_file else "",
            )
    except DownloadCancelled:
        _update_task(task_id, status="cancelled", progress_text="下载已取消")
    except Exception as error:
        if cancel_event.is_set():
            _update_task(task_id, status="cancelled", progress_text="下载已取消")
        else:
            logger.exception("Download task %s failed", task_id)
            _update_task(
                task_id,
                status="error",
                error=clean_error(error),
                progress_text="下载失败",
            )


@app.get("/api/tasks/{task_id}", dependencies=[Depends(require_api_auth)])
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
            "output_file": state.output_file,
        }


@app.post("/api/tasks/{task_id}/cancel", dependencies=[Depends(require_api_auth)])
def cancel_task(task_id: str) -> dict[str, bool]:
    with tasks_lock:
        state = tasks.get(task_id)
        if not state:
            raise HTTPException(404, "任务不存在")
        state.cancel_event.set()
        if state.status not in TERMINAL_TASK_STATUSES:
            state.progress_text = "正在安全停止下载…"
    return {"ok": True}


def _select_folder_native(start_folder: str) -> str | None:
    window = desktop_window
    if window is None:
        return None

    dialog_type = getattr(getattr(webview, "FileDialog", None), "FOLDER", getattr(webview, "FOLDER_DIALOG", 20))
    initial_dir = start_folder if os.path.isdir(start_folder) else ""

    def _run_dialog() -> str | None:
        result = window.create_file_dialog(dialog_type, directory=initial_dir)
        if result and len(result) > 0:
            return str(result[0])
        return None

    if os.name == "nt":
        try:
            from System import Func, Type  # type: ignore[import-not-found]
            from webview.platforms.winforms import BrowserView

            form = BrowserView.instances.get(window.uid)
            if form is not None and getattr(form, "InvokeRequired", False):
                selected: list[str | None] = [None]
                errors: list[BaseException] = []

                def _on_ui_thread() -> None:
                    try:
                        selected[0] = _run_dialog()
                    except BaseException as exc:  # noqa: BLE001
                        errors.append(exc)

                form.Invoke(Func[Type](_on_ui_thread))
                if errors:
                    raise errors[0]
                return selected[0]
        except Exception as error:
            logger.warning("WinForms STA invoke failed for folder dialog; falling back directly: %s", error)

    return _run_dialog()


@app.post("/api/select-folder", dependencies=[Depends(require_api_auth)])
def select_folder(request: FolderRequest) -> dict[str, str]:
    start_folder = str(_resolve_output_dir(request.folder))
    if not _folder_dialog_lock.acquire(blocking=False):
        return {"folder": start_folder}
    try:
        chosen = _select_folder_native(start_folder)
        return {"folder": chosen or start_folder}
    except Exception as error:
        logger.warning("Folder dialog failed: %s", error)
        raise HTTPException(500, "无法打开文件夹选择器") from error
    finally:
        _folder_dialog_lock.release()


@app.post("/api/open-folder", dependencies=[Depends(require_api_auth)])
def open_folder(request: FolderRequest) -> dict[str, bool]:
    folder = _resolve_output_dir(request.folder)
    try:
        folder.mkdir(parents=True, exist_ok=True)
        if os.name == "nt":
            os.startfile(folder)  # type: ignore[attr-defined]
        else:
            subprocess.Popen(["open" if sys.platform == "darwin" else "xdg-open", str(folder)])
    except OSError as error:
        raise HTTPException(400, f"无法打开文件夹：{error}") from error
    return {"ok": True}


def _focus_own_window() -> None:
    window = desktop_window
    if window is None:
        return
    try:
        window.restore()
        window.show()
    except Exception as error:
        logger.warning("pywebview restore/show failed: %s", error)

    if os.name != "nt":
        return
    try:
        import ctypes
        from webview.platforms.winforms import BrowserView

        form = BrowserView.instances.get(window.uid)
        if form is not None:
            hwnd = int(form.Handle.ToInt64())
            user32 = ctypes.windll.user32
            user32.ShowWindow(hwnd, 9)  # SW_RESTORE
            user32.SetForegroundWindow(hwnd)
    except Exception as error:
        logger.warning("Native window focus failed: %s", error)


@app.post("/api/focus", dependencies=[Depends(require_api_auth)])
def focus_window() -> dict[str, bool]:
    threading.Thread(target=_focus_own_window, daemon=True).start()
    return {"ok": True}


@app.post("/api/shutdown", dependencies=[Depends(require_api_auth)])
def shutdown() -> dict[str, bool]:
    """Close the desktop window after the response reaches the UI."""
    def stop_later() -> None:
        time.sleep(0.4)
        if desktop_window:
            desktop_window.destroy()
        else:
            os._exit(0)

    threading.Thread(target=stop_later, daemon=True).start()
    return {"ok": True}


def _show_error_dialog(message: str, title: str = "StreamSave 启动失败") -> None:
    logger.error("%s: %s", title, message)
    if os.name == "nt":
        try:
            import ctypes

            ctypes.windll.user32.MessageBoxW(0, message, title, 0x10)  # MB_ICONERROR
        except Exception:
            pass


_local_opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def _is_streamsave_healthy(port: int, timeout: float = 1.0) -> bool:
    try:
        req = urllib.request.Request(f"http://{SERVER_HOST}:{port}/api/health")
        with _local_opener.open(req, timeout=timeout) as response:
            payload = json.loads(response.read(1024).decode("utf-8"))
            return payload.get("app") == "StreamSave" and payload.get("ok") is True
    except Exception:
        return False


def _read_instance_state() -> dict[str, Any] | None:
    try:
        return json.loads(INSTANCE_FILE.read_text(encoding="utf-8"))
    except Exception:
        return None


def _write_instance_state(port: int, token: str) -> None:
    try:
        APP_DATA_DIR.mkdir(parents=True, exist_ok=True)
        payload = {"pid": os.getpid(), "port": port, "token": token}
        INSTANCE_FILE.write_text(json.dumps(payload), encoding="utf-8")
    except OSError as error:
        logger.warning("Failed to write instance state: %s", error)


def _clear_instance_state() -> None:
    try:
        data = _read_instance_state()
        if data and data.get("pid") == os.getpid() and INSTANCE_FILE.exists():
            INSTANCE_FILE.unlink()
    except OSError:
        pass


def _request_existing_focus() -> bool:
    deadline = time.monotonic() + 3.0
    while time.monotonic() < deadline:
        state = _read_instance_state()
        if state and isinstance(state.get("port"), int) and isinstance(state.get("token"), str):
            port = state["port"]
            token = state["token"]
            try:
                req = urllib.request.Request(
                    f"http://{SERVER_HOST}:{port}/api/focus",
                    data=b"{}",
                    method="POST",
                    headers={
                        "Content-Type": "application/json",
                        TOKEN_HEADER: token,
                    },
                )
                with _local_opener.open(req, timeout=1.5) as response:
                    if response.status == 200:
                        return True
            except Exception:
                pass
        time.sleep(0.15)
    return False


def _acquire_single_instance() -> bool:
    """Return True if this process owns the single-instance lock, False if another instance exists."""
    global _instance_mutex_handle
    if os.name != "nt":
        return not _is_streamsave_healthy(DEFAULT_PORT)

    import ctypes

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    handle = kernel32.CreateMutexW(None, False, MUTEX_NAME)
    last_error = ctypes.get_last_error()
    if not handle:
        logger.warning("CreateMutexW failed with error %s; falling back to health check", last_error)
        return not _is_streamsave_healthy(DEFAULT_PORT)

    if last_error == ERROR_ALREADY_EXISTS:
        kernel32.CloseHandle(handle)
        return False

    _instance_mutex_handle = int(handle)
    return True


def _release_single_instance() -> None:
    global _instance_mutex_handle
    if os.name == "nt" and _instance_mutex_handle is not None:
        try:
            import ctypes

            ctypes.WinDLL("kernel32", use_last_error=True).CloseHandle(_instance_mutex_handle)
        except Exception:
            pass
        _instance_mutex_handle = None


def _select_listen_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        try:
            probe.bind((SERVER_HOST, DEFAULT_PORT))
            return DEFAULT_PORT
        except OSError:
            logger.warning("Default port %s is occupied; selecting an available loopback port", DEFAULT_PORT)

    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        probe.bind((SERVER_HOST, 0))
        return int(probe.getsockname()[1])


def _serve(port: int) -> None:
    global web_server, _server_startup_error
    try:
        config = uvicorn.Config(
            app,
            host=SERVER_HOST,
            port=port,
            log_level="warning",
            loop="asyncio",
            http="h11",
        )
        web_server = uvicorn.Server(config)
        web_server.run()
    except BaseException as exc:  # noqa: BLE001
        _server_startup_error = exc
        logger.exception("Local server failed on %s:%s", SERVER_HOST, port)


def _wait_until_ready(port: int, server_thread: threading.Thread, timeout: float = 20.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if _server_startup_error is not None or not server_thread.is_alive():
            return False
        if _is_streamsave_healthy(port, timeout=0.5):
            return True
        time.sleep(0.1)
    return False


def _set_windows_app_id() -> None:
    if os.name != "nt":
        return
    try:
        import ctypes

        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(APP_USER_MODEL_ID)
    except Exception as error:
        logger.warning("Failed to set AppUserModelID: %s", error)


def _apply_window_icon_and_tray(*, headless: bool) -> None:
    global _tray_icon, _tray_icon_image
    if os.name != "nt" or desktop_window is None or not ICON_PATH.is_file():
        return
    try:
        import ctypes
        import System.Windows.Forms as WinForms  # type: ignore[import-not-found]
        from System import Func, Type  # type: ignore[import-not-found]
        from System.Drawing import Icon  # type: ignore[import-not-found]
        from webview.platforms.winforms import BrowserView

        form = BrowserView.instances.get(desktop_window.uid)
        if form is None:
            return

        icon_str = str(ICON_PATH)

        def _setup_on_ui() -> None:
            global _tray_icon, _tray_icon_image
            form.Icon = Icon(icon_str)

            # Explicitly set both small (title bar / Task Manager) and big (taskbar / Alt-Tab) HICONs.
            from ctypes import wintypes

            user32 = ctypes.WinDLL("user32", use_last_error=True)
            user32.LoadImageW.argtypes = [
                wintypes.HINSTANCE,
                wintypes.LPCWSTR,
                wintypes.UINT,
                ctypes.c_int,
                ctypes.c_int,
                wintypes.UINT,
            ]
            user32.LoadImageW.restype = wintypes.HANDLE
            user32.SendMessageW.argtypes = [
                wintypes.HWND,
                wintypes.UINT,
                wintypes.WPARAM,
                wintypes.LPARAM,
            ]
            user32.SendMessageW.restype = ctypes.c_ssize_t

            hwnd = int(form.Handle.ToInt64())
            image_icon = 1
            lr_loadfromfile = 0x0010
            wm_seticon = 0x0080
            sm_cxicon, sm_cyicon = 11, 12
            sm_cxsmicon, sm_cysmicon = 49, 50

            big_w = user32.GetSystemMetrics(sm_cxicon)
            big_h = user32.GetSystemMetrics(sm_cyicon)
            small_w = user32.GetSystemMetrics(sm_cxsmicon)
            small_h = user32.GetSystemMetrics(sm_cysmicon)

            hicon_big = user32.LoadImageW(None, icon_str, image_icon, big_w, big_h, lr_loadfromfile)
            hicon_small = user32.LoadImageW(None, icon_str, image_icon, small_w, small_h, lr_loadfromfile)
            if hicon_big:
                user32.SendMessageW(hwnd, wm_seticon, 1, int(hicon_big))
                _native_icon_handles.append(int(hicon_big))
            if hicon_small:
                user32.SendMessageW(hwnd, wm_seticon, 0, int(hicon_small))
                _native_icon_handles.append(int(hicon_small))

            if headless:
                return

            tray = WinForms.NotifyIcon()
            tray_img = Icon(icon_str)
            tray.Icon = tray_img
            tray.Text = "StreamSave"

            menu = WinForms.ContextMenuStrip()
            open_item = menu.Items.Add("打开 StreamSave")
            exit_item = menu.Items.Add("退出程序")
            open_item.Click += lambda _s, _e: threading.Thread(target=_focus_own_window, daemon=True).start()
            exit_item.Click += lambda _s, _e: form.Close()
            tray.ContextMenuStrip = menu

            def _on_tray_click(_sender: Any, args: Any) -> None:
                if args.Button == WinForms.MouseButtons.Left:
                    threading.Thread(target=_focus_own_window, daemon=True).start()

            tray.MouseClick += _on_tray_click
            tray.Visible = True
            _tray_icon = tray
            _tray_icon_image = tray_img

        if getattr(form, "InvokeRequired", False):
            form.Invoke(Func[Type](_setup_on_ui))
        else:
            _setup_on_ui()
    except Exception as error:
        logger.warning("Failed to apply native window icon/tray: %s", error)


def _cleanup_tray_and_icons() -> None:
    global _tray_icon, _tray_icon_image
    tray = _tray_icon
    tray_img = _tray_icon_image
    _tray_icon = None
    _tray_icon_image = None
    if tray is not None:
        try:
            tray.Visible = False
            tray.Dispose()
        except Exception:
            pass
    if tray_img is not None:
        try:
            tray_img.Dispose()
        except Exception:
            pass
    if os.name == "nt" and _native_icon_handles:
        try:
            import ctypes
            from ctypes import wintypes

            user32 = ctypes.WinDLL("user32", use_last_error=True)
            user32.DestroyIcon.argtypes = [wintypes.HICON]
            user32.DestroyIcon.restype = wintypes.BOOL
            while _native_icon_handles:
                handle = _native_icon_handles.pop()
                user32.DestroyIcon(handle)
        except Exception:
            _native_icon_handles.clear()


def _window_closed() -> None:
    _cleanup_tray_and_icons()
    if web_server:
        web_server.should_exit = True


def main() -> int:
    global desktop_window, server_port, _server_startup_error
    _configure_logging()
    _set_windows_app_id()

    if not _acquire_single_instance():
        logger.info("Existing StreamSave instance detected; requesting focus")
        if _request_existing_focus():
            return 0
        if _is_streamsave_healthy(DEFAULT_PORT):
            return 0
        _show_error_dialog("检测到已有 StreamSave 正在运行或尚未完全退出，请稍后再试。")
        return 1

    try:
        try:
            server_port = _select_listen_port()
        except OSError as error:
            _show_error_dialog(f"无法在本地回环地址绑定端口：{error}\n\n请检查本机防火墙或网络配置。")
            return 1

        _server_startup_error = None
        server_thread = threading.Thread(target=_serve, args=(server_port,), daemon=True)
        server_thread.start()
        if not _wait_until_ready(server_port, server_thread):
            reason = str(_server_startup_error) if _server_startup_error else "本地服务启动超时"
            _show_error_dialog(f"本地服务未能正常启动：{reason}\n\n日志文件：{LOG_FILE}")
            return 1

        _write_instance_state(server_port, API_TOKEN)
        logger.info("StreamSave started on http://%s:%s", SERVER_HOST, server_port)

        headless = os.environ.get("STREAMSAVE_HEADLESS") == "1"
        cache_root = APP_DATA_DIR / "WebView"
        cache_root.mkdir(parents=True, exist_ok=True)
        desktop_window = webview.create_window(
            "StreamSave",
            f"http://{SERVER_HOST}:{server_port}",
            width=1160,
            height=790,
            min_size=(900, 650),
            background_color="#FFF5F9",
            confirm_close=False,
            text_select=True,
            hidden=headless,
        )
        if desktop_window:
            desktop_window.events.shown += lambda: _apply_window_icon_and_tray(headless=headless)
            desktop_window.events.closed += _window_closed
        try:
            webview.start(
                gui="edgechromium",
                debug=False,
                private_mode=False,
                storage_path=str(cache_root),
                icon=str(ICON_PATH) if ICON_PATH.is_file() else None,
            )
        finally:
            _cleanup_tray_and_icons()
            if web_server:
                web_server.should_exit = True
            server_thread.join(timeout=3)
            _clear_instance_state()
        return 0
    finally:
        _release_single_instance()


if __name__ == "__main__":
    sys.exit(main())
