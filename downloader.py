from __future__ import annotations

import os
import re
import subprocess
import threading
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable
from urllib.parse import urlparse

import imageio_ffmpeg
import yt_dlp
from yt_dlp.postprocessor import PostProcessor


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


def is_h264_codec(codec: str | None) -> bool:
    normalized = (codec or "").lower()
    return normalized.startswith(("avc1", "avc3", "h264"))


def selected_video_codec(info: dict[str, Any]) -> str:
    requested_formats = info.get("requested_formats") or ()
    for item in requested_formats:
        codec = str(item.get("vcodec") or "")
        if codec and codec != "none":
            return codec
    return str(info.get("vcodec") or "")


def video_format_selector(height: int, video_codec: str) -> str:
    source_selector = (
        f"bestvideo[height<={height}][ext=mp4]+bestaudio[ext=m4a]/"
        f"bestvideo[height<={height}]+bestaudio/best[height<={height}]"
    )
    if video_codec != "h264":
        return source_selector
    return (
        f"bestvideo[height={height}][ext=mp4][vcodec^=avc1]+bestaudio[ext=m4a]/"
        f"bestvideo[height={height}][ext=mp4][vcodec^=h264]+bestaudio[ext=m4a]/"
        f"best[height={height}][ext=mp4][vcodec^=avc1]/"
        f"best[height={height}][ext=mp4][vcodec^=h264]/"
        f"bestvideo[height={height}]+bestaudio/best[height={height}]/"
        f"{source_selector}"
    )


def _timestamp_seconds(value: str) -> float:
    try:
        hours, minutes, seconds = value.split(":", 2)
        return int(hours) * 3600 + int(minutes) * 60 + float(seconds)
    except (TypeError, ValueError):
        return 0.0


def _compatible_output_path(source: Path) -> Path:
    if source.suffix.lower() == ".mp4":
        return source
    target = source.with_suffix(".mp4")
    index = 2
    while target.exists():
        target = source.with_name(f"{source.stem} - H264 ({index}).mp4")
        index += 1
    return target


class PremiereCompatibilityPostProcessor(PostProcessor):
    def __init__(
        self,
        downloader: yt_dlp.YoutubeDL,
        ffmpeg_path: str,
        callback: ProgressCallback,
        cancel_event: threading.Event,
    ) -> None:
        super().__init__(downloader)
        self.ffmpeg_path = ffmpeg_path
        self.callback = callback
        self.cancel_event = cancel_event

    def run(self, info: dict[str, Any]) -> tuple[list[str], dict[str, Any]]:
        if is_h264_codec(selected_video_codec(info)):
            return [], info

        source = Path(info["filepath"])
        if not source.is_file():
            raise RuntimeError("没有找到需要转换的视频文件")
        duration = float(info.get("duration") or 0)
        target = _compatible_output_path(source)
        temporary = target.with_name(f".{target.stem}.streamsave-h264-{uuid.uuid4().hex}.mp4")
        creation_flags = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0
        command = [
            self.ffmpeg_path,
            "-hide_banner",
            "-loglevel", "error",
            "-y",
            "-i", str(source),
            "-map", "0:v:0",
            "-map", "0:a?",
            "-c:v", "libx264",
            "-preset", "medium",
            "-crf", "18",
            "-vf", "scale=trunc(iw/2)*2:trunc(ih/2)*2",
            "-pix_fmt", "yuv420p",
            "-c:a", "aac",
            "-b:a", "192k",
            "-movflags", "+faststart",
            "-progress", "pipe:1",
            "-nostats",
            str(temporary),
        ]
        self.callback({"status": "transcoding", "progress": 0.0})
        process = subprocess.Popen(
            command,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
            creationflags=creation_flags,
        )
        try:
            assert process.stdout is not None
            for line in process.stdout:
                if self.cancel_event.is_set():
                    process.terminate()
                    raise DownloadCancelled("下载已取消")
                key, separator, value = line.strip().partition("=")
                if separator and key == "out_time" and duration > 0:
                    progress = min(0.99, _timestamp_seconds(value) / duration)
                    self.callback({"status": "transcoding", "progress": progress})
            stderr = process.stderr.read() if process.stderr else ""
            return_code = process.wait()
            if self.cancel_event.is_set():
                raise DownloadCancelled("下载已取消")
            if return_code != 0 or not temporary.is_file() or temporary.stat().st_size == 0:
                detail = clean_error(RuntimeError(stderr)) if stderr.strip() else "FFmpeg 未生成兼容视频"
                raise RuntimeError(f"H.264 转换失败：{detail}")
            os.replace(temporary, target)
            if target != source:
                source.unlink()
                info["filepath"] = str(target)
                info["ext"] = "mp4"
            info["vcodec"] = "h264"
            self.callback({"status": "transcoding", "progress": 1.0})
            return [], info
        finally:
            if process.poll() is None:
                process.kill()
                process.wait()
            if process.stdout:
                process.stdout.close()
            if process.stderr:
                process.stderr.close()
            temporary.unlink(missing_ok=True)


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
        video_codec: str,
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
            "noprogress": True,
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
                    "format": video_format_selector(height, video_codec),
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
            if mode == "video" and video_codec == "h264":
                ydl.add_post_processor(
                    PremiereCompatibilityPostProcessor(
                        ydl,
                        self.ffmpeg_path,
                        callback,
                        cancel_event,
                    ),
                    when="after_move",
                )
            ydl.download([url])
