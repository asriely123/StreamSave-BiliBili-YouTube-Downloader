import subprocess
import threading
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import imageio_ffmpeg

from downloader import (
    DownloadCancelled,
    MediaDownloader,
    PremiereCompatibilityPostProcessor,
    format_bytes,
    format_duration,
    is_h264_codec,
    is_supported_url,
    is_youtube_url,
    selected_video_codec,
    supported_platform,
    video_format_selector,
)


class UtilityTests(unittest.TestCase):
    def test_youtube_urls(self):
        self.assertTrue(is_youtube_url("https://www.youtube.com/watch?v=abc"))
        self.assertTrue(is_youtube_url("https://youtu.be/abc"))
        self.assertTrue(is_youtube_url("https://music.youtube.com/watch?v=abc"))
        self.assertFalse(is_youtube_url("https://example.com/video"))
        self.assertFalse(is_youtube_url("not a url"))

    def test_bilibili_urls(self):
        self.assertTrue(is_supported_url("https://www.bilibili.com/video/BV1xx411c7mD"))
        self.assertTrue(is_supported_url("https://b23.tv/abcdef"))
        self.assertTrue(is_supported_url("https://m.bilibili.com/video/BV1xx411c7mD"))
        self.assertEqual(supported_platform("https://www.bilibili.com/video/BV1xx411c7mD"), "Bilibili")
        self.assertFalse(is_supported_url("https://bilibili.com.example.org/video"))

    def test_duration(self):
        self.assertEqual(format_duration(0), "0:00")
        self.assertEqual(format_duration(65), "1:05")
        self.assertEqual(format_duration(3661), "1:01:01")

    def test_bytes(self):
        self.assertEqual(format_bytes(0), "0 B")
        self.assertEqual(format_bytes(1536), "1.5 KB")

    def test_h264_codec_detection(self):
        self.assertTrue(is_h264_codec("avc1.640028"))
        self.assertTrue(is_h264_codec("h264"))
        self.assertFalse(is_h264_codec("av01.0.08M.08"))
        self.assertFalse(is_h264_codec("vp9"))

    def test_selected_video_codec_prefers_video_stream(self):
        info = {
            "vcodec": "av01",
            "requested_formats": [
                {"vcodec": "none", "acodec": "mp4a.40.2"},
                {"vcodec": "avc1.640028", "acodec": "none"},
            ],
        }
        self.assertEqual(selected_video_codec(info), "avc1.640028")

    def test_h264_selector_prefers_same_height_before_source_fallback(self):
        selector = video_format_selector(1080, "h264")
        self.assertTrue(selector.startswith("bestvideo[height=1080][ext=mp4][vcodec^=avc1]"))
        self.assertIn("bestvideo[height=1080]+bestaudio", selector)
        self.assertIn("bestvideo[height<=1080][ext=mp4]+bestaudio[ext=m4a]", selector)

    def test_source_selector_does_not_restrict_codec(self):
        selector = video_format_selector(2160, "source")
        self.assertNotIn("vcodec", selector)
        self.assertIn("height<=2160", selector)

    def test_h264_postprocessor_skips_compatible_file(self):
        with TemporaryDirectory() as temporary_dir:
            source = Path(temporary_dir) / "already-compatible.mp4"
            original = b"unchanged"
            source.write_bytes(original)
            processor = PremiereCompatibilityPostProcessor(
                None, "unused-ffmpeg", lambda _: None, threading.Event()
            )
            processor.run({"filepath": str(source), "vcodec": "avc1.640028"})
            self.assertEqual(source.read_bytes(), original)

    def test_h264_postprocessor_transcodes_incompatible_video(self):
        with TemporaryDirectory() as temporary_dir:
            source = Path(temporary_dir) / "av1-source.mp4"
            source.write_bytes(
                b"P6\n2 2\n255\n"
                b"\xff\x75\xa9\xff\x75\xa9\xff\x75\xa9\xff\x75\xa9"
            )
            events = []
            ffmpeg = imageio_ffmpeg.get_ffmpeg_exe()
            processor = PremiereCompatibilityPostProcessor(
                None, ffmpeg, events.append, threading.Event()
            )

            processor.run({"filepath": str(source), "vcodec": "av01", "duration": 0.04})

            probe = subprocess.run(
                [ffmpeg, "-hide_banner", "-i", str(source), "-f", "null", "-"],
                capture_output=True,
                text=True,
            )
            self.assertEqual(probe.returncode, 0, probe.stderr)
            self.assertIn("Video: h264", probe.stderr)
            self.assertEqual(events[-1], {"status": "transcoding", "progress": 1.0})

    def test_h264_postprocessor_renames_non_mp4_source(self):
        with TemporaryDirectory() as temporary_dir:
            source = Path(temporary_dir) / "vp9-source.webm"
            source.write_bytes(
                b"P6\n2 2\n255\n"
                b"\xff\x75\xa9\xff\x75\xa9\xff\x75\xa9\xff\x75\xa9"
            )
            info = {"filepath": str(source), "vcodec": "vp9", "duration": 0.04}
            processor = PremiereCompatibilityPostProcessor(
                None, imageio_ffmpeg.get_ffmpeg_exe(), lambda _: None, threading.Event()
            )

            processor.run(info)

            self.assertFalse(source.exists())
            self.assertEqual(Path(info["filepath"]).suffix, ".mp4")
            self.assertTrue(Path(info["filepath"]).is_file())

    def test_h264_postprocessor_cancellation_keeps_source(self):
        with TemporaryDirectory() as temporary_dir:
            source = Path(temporary_dir) / "cancel-source.mp4"
            original = (
                b"P6\n2 2\n255\n"
                b"\xff\x75\xa9\xff\x75\xa9\xff\x75\xa9\xff\x75\xa9"
            )
            source.write_bytes(original)
            cancel_event = threading.Event()
            cancel_event.set()
            processor = PremiereCompatibilityPostProcessor(
                None, imageio_ffmpeg.get_ffmpeg_exe(), lambda _: None, cancel_event
            )

            with self.assertRaises(DownloadCancelled):
                processor.run({"filepath": str(source), "vcodec": "av01", "duration": 0.04})

            self.assertEqual(source.read_bytes(), original)
            self.assertFalse(any(Path(temporary_dir).glob(".*.streamsave-h264-*.mp4")))

    def test_download_disables_terminal_progress_for_windowed_build(self):
        captured_options = {}

        class FakeYoutubeDL:
            def __init__(self, options):
                captured_options.update(options)

            def __enter__(self):
                return self

            def __exit__(self, *_):
                return False

            def add_post_processor(self, *_, **__):
                return None

            def download(self, _):
                return None

        with TemporaryDirectory() as temporary_dir, patch(
            "downloader.yt_dlp.YoutubeDL", FakeYoutubeDL
        ):
            MediaDownloader().download(
                "https://youtu.be/example",
                Path(temporary_dir),
                "video",
                "720p",
                "MP3",
                "h264",
                lambda _: None,
                threading.Event(),
            )

        self.assertTrue(captured_options["noprogress"])


if __name__ == "__main__":
    unittest.main()
