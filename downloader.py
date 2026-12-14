from __future__ import annotations

import os
import re
import subprocess
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable
from urllib.parse import urlparse

import imageio_ffmpeg
import yt_dlp


ProgressCallback = Callable[[dict[str, Any]], None]

ALLOWED_MODES = frozenset({"video", "audio"})
ALLOWED_AUDIO_FORMATS = frozenset({"MP3", "M4A", "WAV"})
QUALITY_PATTERN = re.compile(r"^(\d{3,4})p$", re.IGNORECASE)
BV_ONLY_PATTERN = re.compile(r"^(BV[0-9A-Za-z]{10})$")
AV_ONLY_PATTERN = re.compile(r"^(av\d+)$", re.IGNORECASE)
BV_TOKEN_PATTERN = re.compile(r"(?<![0-9A-Za-z])(BV[0-9A-Za-z]{10})(?![0-9A-Za-z])")
HTTP_URL_PATTERN = re.compile(r"https?://[^\s<>'\"，。！？、）】』」]+", re.IGNORECASE)
BARE_SUPPORTED_URL_PATTERN = re.compile(
    r"(?<![0-9A-Za-z.-])"
    r"((?:[0-9A-Za-z-]+\.)?"
    r"(?:youtube\.com|youtu\.be|youtube-nocookie\.com|bilibili\.com|bilibili\.tv|b23\.tv|bili2233\.cn)"
    r"/[^\s<>'\"，。！？、）】』」]+)",
    re.IGNORECASE,
)
SCHEME_PREFIX_PATTERN = re.compile(r"^[A-Za-z][A-Za-z0-9+.-]*:")
TRAILING_PUNCTUATION = ".,;:!?)]}>\"'，。；：！？）】』」》"

SUBPROCESS_FLAGS = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0


class DownloadCancelled(Exception):
    """Raised when the user cancels a download or post-processing step."""


@dataclass(frozen=True)
class VideoInfo:
    title: str
    channel: str
    duration: int
    thumbnail_url: str
    resolutions: tuple[int, ...]
    webpage_url: str
    platform: str
    h264_resolutions: tuple[int, ...] = ()


def _platform_for_host(host: str) -> str | None:
    normalized = host.lower().rstrip(".")
    if not normalized:
        return None
    if (
        normalized in {"youtu.be", "youtube.com", "youtube-nocookie.com"}
        or normalized.endswith(".youtube.com")
        or normalized.endswith(".youtube-nocookie.com")
    ):
        return "YouTube"
    if (
        normalized in {"b23.tv", "bili2233.cn", "bilibili.com", "bilibili.tv"}
        or normalized.endswith(".bilibili.com")
        or normalized.endswith(".bilibili.tv")
    ):
        return "Bilibili"
    return None


def _validate_normalized_url(candidate: str) -> tuple[str, str] | None:
    cleaned = candidate.strip().rstrip(TRAILING_PUNCTUATION)
    if not cleaned:
        return None
    try:
        parsed = urlparse(cleaned)
        port = parsed.port
    except ValueError:
        return None
    if parsed.scheme not in {"http", "https"}:
        return None
    if parsed.username is not None or parsed.password is not None:
        return None
    if port not in {None, 80, 443}:
        return None
    platform = _platform_for_host(parsed.hostname or "")
    if not platform:
        return None
    return cleaned, platform


def _normalize_with_platform(value: str) -> tuple[str, str] | None:
    raw = (value or "").strip()
    if not raw:
        return None

    unwrapped = raw.strip("<>()[]【】「」『』\"' ")
    if not unwrapped:
        return None

    bv_match = BV_ONLY_PATTERN.match(unwrapped)
    if bv_match:
        return f"https://www.bilibili.com/video/{bv_match.group(1)}", "Bilibili"

    av_match = AV_ONLY_PATTERN.match(unwrapped)
    if av_match:
        return f"https://www.bilibili.com/video/{av_match.group(1).lower()}", "Bilibili"

    has_whitespace = any(ch.isspace() for ch in unwrapped)
    if not has_whitespace:
        lower = unwrapped.lower()
        if lower.startswith(("http://", "https://")):
            return _validate_normalized_url(unwrapped)
        if SCHEME_PREFIX_PATTERN.match(unwrapped):
            # Reject explicit non-HTTP schemes like javascript:, file:, mailto:, ftp:
            host_part, _, rest = unwrapped.partition(":")
            if not (rest and rest.split("/", 1)[0].isdigit() and _platform_for_host(host_part)):
                return None
        if "://" not in unwrapped:
            direct = _validate_normalized_url(f"https://{unwrapped}")
            if direct:
                return direct

    # Mixed share text (with or without spaces, e.g. "【标题】https://b23.tv/xxx"): extract URL.
    for match in HTTP_URL_PATTERN.finditer(raw):
        validated = _validate_normalized_url(match.group(0))
        if validated:
            return validated

    for match in BARE_SUPPORTED_URL_PATTERN.finditer(raw):
        validated = _validate_normalized_url(f"https://{match.group(1)}")
        if validated:
            return validated

    bv_in_text = BV_TOKEN_PATTERN.search(raw)
    if bv_in_text:
        return f"https://www.bilibili.com/video/{bv_in_text.group(1)}", "Bilibili"

    return None


def normalize_url(value: str) -> str | None:
    """Normalize supported YouTube/Bilibili inputs (bare domains, short links, share copy, BV IDs)."""
    result = _normalize_with_platform(value)
    return result[0] if result else None


def supported_platform(value: str) -> str | None:
    """Identify supported YouTube and Bilibili links, including short URLs and schemeless inputs."""
    result = _normalize_with_platform(value)
    return result[1] if result else None


def is_supported_url(value: str) -> bool:
    return supported_platform(value) is not None


def is_youtube_url(value: str) -> bool:
    """Backward-compatible helper retained for callers of older versions."""
    return supported_platform(value) == "YouTube"


def parse_quality_height(quality: str) -> int:
    match = QUALITY_PATTERN.match((quality or "").strip())
    if not match:
        raise ValueError("清晰度参数无效，请使用如 1080p 或 720p 的格式")
    height = int(match.group(1))
    if not 144 <= height <= 4320:
        raise ValueError("清晰度超出支持范围（144p–4320p）")
    return height


def normalize_audio_format(audio_format: str) -> str:
    fmt = (audio_format or "").strip().upper()
    if fmt not in ALLOWED_AUDIO_FORMATS:
        raise ValueError("音频格式无效，仅支持 MP3、M4A 或 WAV")
    return fmt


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


def _format_resolution(item: dict[str, Any]) -> int | None:
    if item.get("vcodec") in {None, "none"}:
        return None
    width = item.get("width")
    height = item.get("height")
    w = int(width) if isinstance(width, (int, float)) and width > 0 else 0
    h = int(height) if isinstance(height, (int, float)) and height > 0 else 0
    if w and h:
        return min(w, h)
    if h:
        return h
    return None


def _is_h264_vcodec(vcodec: str | None) -> bool:
    code = (vcodec or "").lower()
    return code.startswith(("avc", "h264", "x264"))


def _is_aac_acodec(acodec: str | None) -> bool:
    code = (acodec or "").lower()
    return code.startswith(("mp4a", "aac"))


def _has_audio(item: dict[str, Any]) -> bool:
    return item.get("acodec") not in {None, "none"}


def _video_rank(item: dict[str, Any], *, prefer_h264: bool) -> tuple[Any, ...]:
    is_h264 = _is_h264_vcodec(item.get("vcodec"))
    is_mp4 = (item.get("ext") or "").lower() == "mp4"
    fps = float(item.get("fps") or 0)
    tbr = float(item.get("vbr") or item.get("tbr") or 0)
    if prefer_h264:
        return (1 if is_h264 else 0, 1 if is_mp4 else 0, fps, tbr)
    return (1 if is_mp4 else 0, fps, tbr)


def _audio_rank(item: dict[str, Any], *, prefer_aac: bool) -> tuple[Any, ...]:
    is_aac = _is_aac_acodec(item.get("acodec"))
    is_m4a = (item.get("ext") or "").lower() == "m4a"
    abr = float(item.get("abr") or item.get("tbr") or 0)
    if prefer_aac:
        return (1 if is_aac else 0, 1 if is_m4a else 0, abr)
    return (1 if is_m4a else 0, abr)


def _select_video_formats(
    formats: list[dict[str, Any]],
    target_height: int,
    *,
    premiere_compat: bool,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Select video/audio streams by short-edge resolution and codec preference."""
    video_candidates: list[tuple[int, dict[str, Any]]] = []
    audio_candidates: list[dict[str, Any]] = []

    for fmt in formats:
        res = _format_resolution(fmt)
        if res is not None:
            video_candidates.append((res, fmt))
        elif _has_audio(fmt):
            audio_candidates.append(fmt)

    if not video_candidates:
        if formats:
            chosen = formats[-1]
            return [chosen], {
                "stream_count": 1,
                "needs_video_transcode": premiere_compat and not _is_h264_vcodec(chosen.get("vcodec")),
                "needs_audio_transcode": premiere_compat and _has_audio(chosen) and not _is_aac_acodec(chosen.get("acodec")),
            }
        return [], {"stream_count": 0, "needs_video_transcode": False, "needs_audio_transcode": False}

    within_limit = [(res, f) for res, f in video_candidates if res <= target_height]
    if within_limit:
        chosen_res = max(res for res, _ in within_limit)
        pool = [f for res, f in within_limit if res == chosen_res]
    else:
        chosen_res = min(res for res, _ in video_candidates)
        pool = [f for res, f in video_candidates if res == chosen_res]

    # Prefer separate video stream when audio streams exist (higher quality on YT/Bilibili),
    # unless a combined stream at the same resolution is the only option.
    separate_videos = [f for f in pool if not _has_audio(f)]
    combined_videos = [f for f in pool if _has_audio(f)]

    best_audio = max(audio_candidates, key=lambda a: _audio_rank(a, prefer_aac=premiere_compat)) if audio_candidates else None

    if separate_videos and best_audio is not None:
        if premiere_compat:
            h264_pool = [f for f in pool if _is_h264_vcodec(f.get("vcodec"))]
            if h264_pool:
                h264_sep = [f for f in h264_pool if not _has_audio(f)]
                h264_comb = [f for f in h264_pool if _has_audio(f)]
                if h264_sep:
                    best_video = max(h264_sep, key=lambda f: _video_rank(f, prefer_h264=True))
                else:
                    best_combined = max(h264_comb, key=lambda f: _video_rank(f, prefer_h264=True))
                    return [best_combined], {
                        "stream_count": 1,
                        "needs_video_transcode": False,
                        "needs_audio_transcode": not _is_aac_acodec(best_combined.get("acodec")),
                    }
            else:
                best_video = max(separate_videos, key=lambda f: _video_rank(f, prefer_h264=True))
        else:
            best_video = max(separate_videos, key=lambda f: _video_rank(f, prefer_h264=False))

        merged = {
            "format_id": f"{best_video['format_id']}+{best_audio['format_id']}",
            "ext": "mp4",
            "requested_formats": [best_video, best_audio],
            "protocol": f"{best_video.get('protocol', '')}+{best_audio.get('protocol', '')}",
        }
        return [merged], {
            "stream_count": 2,
            "needs_video_transcode": premiere_compat and not _is_h264_vcodec(best_video.get("vcodec")),
            "needs_audio_transcode": premiere_compat and not _is_aac_acodec(best_audio.get("acodec")),
        }

    chosen_pool = combined_videos or pool
    best_single = max(chosen_pool, key=lambda f: _video_rank(f, prefer_h264=premiere_compat))
    return [best_single], {
        "stream_count": 1,
        "needs_video_transcode": premiere_compat and not _is_h264_vcodec(best_single.get("vcodec")),
        "needs_audio_transcode": premiere_compat and _has_audio(best_single) and not _is_aac_acodec(best_single.get("acodec")),
    }


def _probe_media_info(ffmpeg_path: str, file_path: Path) -> dict[str, Any]:
    """Probe actual codecs, pixel format, and duration using bundled ffmpeg."""
    result = subprocess.run(
        [ffmpeg_path, "-hide_banner", "-i", str(file_path)],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=30,
        creationflags=SUBPROCESS_FLAGS,
    )
    output = result.stderr or ""
    duration_sec: float | None = None
    dur_match = re.search(r"Duration:\s*(\d+):(\d+):(\d+(?:\.\d+)?)", output)
    if dur_match:
        duration_sec = int(dur_match.group(1)) * 3600 + int(dur_match.group(2)) * 60 + float(dur_match.group(3))

    video_codec: str | None = None
    pix_fmt: str | None = None
    vid_match = re.search(r"Stream #[^\n]*?Video:\s*([0-9A-Za-z_+-]+)(?:[^\n]*?,\s*([a-z0-9_]+)(?:\([^)]*\))?,\s*\d+x\d+)?", output)
    if vid_match:
        video_codec = vid_match.group(1).lower()
        if vid_match.group(2):
            pix_fmt = vid_match.group(2).lower()

    audio_codec: str | None = None
    aud_match = re.search(r"Stream #[^\n]*?Audio:\s*([0-9A-Za-z_+-]+)", output)
    if aud_match:
        audio_codec = aud_match.group(1).lower()

    return {
        "video_codec": video_codec,
        "pix_fmt": pix_fmt,
        "audio_codec": audio_codec,
        "duration": duration_sec,
    }


def _needs_premiere_transcode(probe: dict[str, Any]) -> tuple[bool, bool]:
    """Return (needs_video_transcode, needs_audio_transcode) from probed media info."""
    vcodec = probe.get("video_codec")
    pix_fmt = probe.get("pix_fmt")
    acodec = probe.get("audio_codec")

    video_ok = vcodec == "h264" and (pix_fmt is None or pix_fmt in {"yuv420p", "yuvj420p"})
    audio_ok = acodec is None or acodec == "aac"
    return (not video_ok), (not audio_ok)


def _transcode_for_premiere(
    ffmpeg_path: str,
    source_path: Path,
    *,
    transcode_video: bool,
    transcode_audio: bool,
    duration_sec: float | None,
    callback: ProgressCallback,
    cancel_event: threading.Event,
) -> Path:
    """Transcode or remux a video file into Premiere-compatible H.264 (yuv420p) + AAC MP4."""
    if cancel_event.is_set():
        raise DownloadCancelled("下载已取消")

    target_path = source_path.with_suffix(".mp4")
    tmp_path = target_path.with_name(f"{target_path.stem}.pr_tmp.mp4")

    cmd: list[str] = [
        ffmpeg_path,
        "-hide_banner",
        "-y",
        "-i",
        str(source_path),
        "-map",
        "0:v:0",
        "-map",
        "0:a:0?",
    ]
    if transcode_video:
        cmd.extend(["-c:v", "libx264", "-pix_fmt", "yuv420p", "-preset", "medium", "-crf", "18"])
    else:
        cmd.extend(["-c:v", "copy"])

    if transcode_audio:
        cmd.extend(["-c:a", "aac", "-b:a", "192k"])
    else:
        cmd.extend(["-c:a", "copy"])

    cmd.extend(["-movflags", "+faststart", "-progress", "pipe:1", "-nostats", str(tmp_path)])

    stage_label = "正在转码为 H.264（Premiere 兼容）…" if transcode_video else "正在转换音频为 AAC（Premiere 兼容）…"
    callback({"status": "transcoding", "progress": 0.0, "detail": stage_label})

    proc = subprocess.Popen(
        cmd,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
        errors="replace",
        creationflags=SUBPROCESS_FLAGS,
    )
    stderr_lines: list[str] = []

    def _drain_stderr() -> None:
        if not proc.stderr:
            return
        for line in proc.stderr:
            stderr_lines.append(line.strip())
            if len(stderr_lines) > 30:
                stderr_lines.pop(0)

    def _read_progress() -> None:
        if not proc.stdout:
            return
        for raw_line in proc.stdout:
            line = raw_line.strip()
            if line.startswith(("out_time_us=", "out_time_ms=")):
                _, _, val = line.partition("=")
                try:
                    micros = int(val)
                except ValueError:
                    continue
                if duration_sec and duration_sec > 0 and micros >= 0:
                    ratio = min(0.99, (micros / 1_000_000.0) / duration_sec)
                    callback({"status": "transcoding", "progress": ratio, "detail": stage_label})

    stderr_thread = threading.Thread(target=_drain_stderr, daemon=True)
    stdout_thread = threading.Thread(target=_read_progress, daemon=True)
    stderr_thread.start()
    stdout_thread.start()

    try:
        while proc.poll() is None:
            if cancel_event.is_set():
                proc.terminate()
                try:
                    proc.wait(timeout=2)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    proc.wait(timeout=2)
                raise DownloadCancelled("下载已取消")
            time.sleep(0.1)

        stdout_thread.join(timeout=2)
        stderr_thread.join(timeout=2)

        if cancel_event.is_set():
            raise DownloadCancelled("下载已取消")
        if proc.returncode != 0 or not tmp_path.exists():
            tail = " | ".join(line for line in stderr_lines[-4:] if line)
            raise RuntimeError(f"Premiere 兼容转码失败：{tail or f'FFmpeg 退出码 {proc.returncode}'}")

        tmp_path.replace(target_path)
        if source_path != target_path and source_path.exists():
            try:
                source_path.unlink()
            except OSError:
                pass
        return target_path
    except BaseException:
        if tmp_path.exists():
            try:
                tmp_path.unlink()
            except OSError:
                pass
        raise


class MediaDownloader:
    def __init__(self) -> None:
        self.ffmpeg_path = imageio_ffmpeg.get_ffmpeg_exe()

    def analyze(self, url: str) -> VideoInfo:
        normalized = normalize_url(url)
        if not normalized:
            raise ValueError("请输入有效的 YouTube 或 Bilibili 视频链接")

        options: dict[str, Any] = {
            "quiet": True,
            "no_warnings": True,
            "noplaylist": True,
            "skip_download": True,
            "ffmpeg_location": self.ffmpeg_path,
        }
        with yt_dlp.YoutubeDL(options) as ydl:
            raw = ydl.extract_info(normalized, download=False)

        if not raw:
            raise RuntimeError("没有读取到视频信息")
        if raw.get("entries"):
            raw = next((entry for entry in raw["entries"] if entry), raw)

        resolutions: set[int] = set()
        h264_resolutions: set[int] = set()
        for item in raw.get("formats", []):
            res = _format_resolution(item)
            if res is None:
                continue
            resolutions.add(res)
            if _is_h264_vcodec(item.get("vcodec")):
                h264_resolutions.add(res)

        webpage_url = str(raw.get("webpage_url") or normalized)
        return VideoInfo(
            title=str(raw.get("title") or "未命名视频"),
            channel=str(raw.get("channel") or raw.get("uploader") or "未知频道"),
            duration=int(raw.get("duration") or 0),
            thumbnail_url=str(raw.get("thumbnail") or ""),
            resolutions=tuple(sorted(resolutions, reverse=True)),
            webpage_url=webpage_url,
            platform=supported_platform(webpage_url) or supported_platform(normalized) or str(raw.get("extractor_key") or "视频网站"),
            h264_resolutions=tuple(sorted(h264_resolutions, reverse=True)),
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
        *,
        premiere_compat: bool = False,
    ) -> Path | None:
        normalized = normalize_url(url)
        if not normalized:
            raise ValueError("视频链接无效")
        if mode not in ALLOWED_MODES:
            raise ValueError("下载模式无效")

        output_dir.mkdir(parents=True, exist_ok=True)

        selection_meta: dict[str, Any] = {
            "stream_count": 1,
            "needs_video_transcode": False,
            "needs_audio_transcode": False,
        }
        stream_state = {"completed": 0}
        final_paths: list[Path] = []

        def progress_hook(data: dict[str, Any]) -> None:
            if cancel_event.is_set():
                raise DownloadCancelled("下载已取消")
            payload = dict(data)
            total_streams = max(1, int(selection_meta.get("stream_count") or 1))
            if payload.get("status") == "finished":
                stream_state["completed"] += 1
            payload["stream_index"] = min(stream_state["completed"] + (0 if payload.get("status") == "finished" else 1), total_streams)
            payload["stream_count"] = total_streams
            callback(payload)

        def postprocessor_hook(data: dict[str, Any]) -> None:
            if cancel_event.is_set():
                raise DownloadCancelled("下载已取消")
            if data.get("status") == "started":
                callback({"status": "processing", "detail": "正在合并媒体或转换格式…"})

        def post_hook(filepath: str) -> None:
            if filepath:
                final_paths.append(Path(filepath))

        options: dict[str, Any] = {
            "quiet": True,
            "no_warnings": True,
            "noplaylist": True,
            "continuedl": True,
            "overwrites": False,
            "windowsfilenames": True,
            "progress_hooks": [progress_hook],
            "postprocessor_hooks": [postprocessor_hook],
            "post_hooks": [post_hook],
            "ffmpeg_location": self.ffmpeg_path,
        }

        if mode == "video":
            target_height = parse_quality_height(quality)
            tag = f"{target_height}p-PR" if premiere_compat else f"{target_height}p"
            options["outtmpl"] = str(output_dir / f"%(title).120B [%(id)s] [{tag}].%(ext)s")
            options["merge_output_format"] = "mp4"

            def format_selector(ctx: dict[str, Any]) -> list[dict[str, Any]]:
                selected, meta = _select_video_formats(
                    ctx.get("formats", []),
                    target_height,
                    premiere_compat=premiere_compat,
                )
                selection_meta.update(meta)
                return selected

            options["format"] = format_selector
        else:
            codec = normalize_audio_format(audio_format).lower()
            options["outtmpl"] = str(output_dir / "%(title).120B [%(id)s].%(ext)s")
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
            info = ydl.extract_info(normalized, download=True)

        if cancel_event.is_set():
            raise DownloadCancelled("下载已取消")

        output_file = _extract_final_filepath(info, final_paths)

        if mode == "video" and premiere_compat and output_file is not None and output_file.exists():
            probe = _probe_media_info(self.ffmpeg_path, output_file)
            need_video, need_audio = _needs_premiere_transcode(probe)
            if need_video or need_audio or output_file.suffix.lower() != ".mp4":
                duration_sec = probe.get("duration") or (float(info.get("duration")) if isinstance(info, dict) and info.get("duration") else None)
                output_file = _transcode_for_premiere(
                    self.ffmpeg_path,
                    output_file,
                    transcode_video=need_video,
                    transcode_audio=need_audio,
                    duration_sec=duration_sec,
                    callback=callback,
                    cancel_event=cancel_event,
                )

        if cancel_event.is_set():
            raise DownloadCancelled("下载已取消")
        return output_file


def _extract_final_filepath(info: Any, post_hook_paths: list[Path]) -> Path | None:
    for candidate in reversed(post_hook_paths):
        if candidate.exists():
            return candidate
    if isinstance(info, dict):
        requested = info.get("requested_downloads") or []
        for entry in reversed(requested):
            fp = entry.get("filepath") or entry.get("_filename")
            if fp and Path(fp).exists():
                return Path(fp)
        for key in ("filepath", "_filename"):
            fp = info.get(key)
            if fp and Path(fp).exists():
                return Path(fp)
    return post_hook_paths[-1] if post_hook_paths else None
