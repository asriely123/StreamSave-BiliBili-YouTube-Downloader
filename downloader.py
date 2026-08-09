from __future__ import annotations

import re
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable
from urllib.parse import urlparse

import imageio_ffmpeg
import yt_dlp


ProgressCallback = Callable[[dict[str, Any]], None]


class DownloadCancelled(Exception):
    """Raised inside a yt-dlp progress hook when the user cancels."""


@dataclass(frozen=True)
class VideoInfo:
    title: str
    channel: str
    duration: int
    thumbnail_url: str
    resolutions: tuple[int, ...]
    webpage_url: str
    platform: str


def supported_platform(value: str) -> str | None:
    """Identify supported YouTube and Bilibili links, including short URLs."""
    try:
        parsed = urlparse(value.strip())
    except ValueError:
        return None
    if parsed.scheme not in {"http", "https"}:
        return None
    host = (parsed.hostname or "").lower()
    if host == "youtu.be" or host == "youtube.com" or host.endswith(".youtube.com"):
        return "YouTube"
    if (
        host in {"b23.tv", "bilibili.com", "bilibili.tv"}
        or host.endswith(".bilibili.com")
        or host.endswith(".bilibili.tv")
    ):
        return "Bilibili"
    return None


def is_supported_url(value: str) -> bool:
    return supported_platform(value) is not None


def is_youtube_url(value: str) -> bool:
    """Backward-compatible helper retained for callers of older versions."""
    return supported_platform(value) == "YouTube"


def format_duration(seconds: int | float | None) -> str:
    total = max(0, int(seconds or 0))
    hours, remainder = divmod(total, 3600)
    minutes, secs = divmod(remainder, 60)
    return f"{hours}:{minutes:02d}:{secs:02d}" if hours else f"{minutes}:{secs:02d}"


def format_bytes(value: int | float | None) -> str:
    size = float(value or 0)
    units = ("B", "KB", "MB", "GB", "TB")
    for unit in units:
        if size < 1024 or unit == units[-1]:
            return f"{size:.0f} {unit}" if unit == "B" else f"{size:.1f} {unit}"
        size /= 1024
    return "0 B"


def clean_error(error: BaseException) -> str:
    message = str(error).strip() or error.__class__.__name__
    message = re.sub(r"^ERROR:\s*", "", message, flags=re.IGNORECASE)
    message = re.sub(r"\x1b\[[0-9;]*m", "", message)
    return message


class MediaDownloader:
    def __init__(self) -> None:
        self.ffmpeg_path = imageio_ffmpeg.get_ffmpeg_exe()

    def analyze(self, url: str) -> VideoInfo:
        options: dict[str, Any] = {
            "quiet": True,
            "no_warnings": True,
            "noplaylist": True,
            "skip_download": True,
            "ffmpeg_location": self.ffmpeg_path,
        }
        with yt_dlp.YoutubeDL(options) as ydl:
            raw = ydl.extract_info(url, download=False)

        if not raw:
            raise RuntimeError("没有读取到视频信息")
        if raw.get("entries"):
            raw = next((entry for entry in raw["entries"] if entry), raw)

        heights = {
            int(item["height"])
            for item in raw.get("formats", [])
            if item.get("height") and item.get("vcodec") not in {None, "none"}
        }
        return VideoInfo(
            title=str(raw.get("title") or "未命名视频"),
            channel=str(raw.get("channel") or raw.get("uploader") or "未知频道"),
            duration=int(raw.get("duration") or 0),
            thumbnail_url=str(raw.get("thumbnail") or ""),
            resolutions=tuple(sorted(heights, reverse=True)),
            webpage_url=str(raw.get("webpage_url") or url),
            platform=supported_platform(str(raw.get("webpage_url") or url)) or str(raw.get("extractor_key") or "视频网站"),
        )

    def download(
        self,
        url: str,
        output_dir: Path,
        mode: str,
        quality: str,
        audio_format: str,
        callback: ProgressCallback,
        cancel_event: threading.Event,
    ) -> None:
        output_dir.mkdir(parents=True, exist_ok=True)

        def progress_hook(data: dict[str, Any]) -> None:
            if cancel_event.is_set():
                raise DownloadCancelled("下载已取消")
            callback(data)

        options: dict[str, Any] = {
            "quiet": True,
            "no_warnings": True,
            "noplaylist": True,
            "continuedl": True,
            "overwrites": False,
            "windowsfilenames": True,
            "outtmpl": str(output_dir / "%(title).180B [%(id)s].%(ext)s"),
            "progress_hooks": [progress_hook],
            "ffmpeg_location": self.ffmpeg_path,
        }

        if mode == "video":
            height = int(quality.rstrip("p"))
            options.update(
                {
                    "format": (
                        f"bestvideo[height<={height}][ext=mp4]+bestaudio[ext=m4a]/"
                        f"bestvideo[height<={height}]+bestaudio/best[height<={height}]"
                    ),
                    "merge_output_format": "mp4",
                }
            )
        else:
            codec = audio_format.lower()
            options.update(
                {
                    "format": "bestaudio[ext=m4a]/bestaudio/best",
                    "postprocessors": [
                        {
                            "key": "FFmpegExtractAudio",
                            "preferredcodec": codec,
                            "preferredquality": "320" if codec == "mp3" else "0",
                        }
                    ],
                }
            )

        callback({"status": "starting"})
        with yt_dlp.YoutubeDL(options) as ydl:
            ydl.download([url])
