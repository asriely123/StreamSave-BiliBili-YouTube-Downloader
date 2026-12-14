from __future__ import annotations

import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

import downloader as dl


class UrlNormalizationTests(unittest.TestCase):
    def test_youtube_urls(self):
        self.assertTrue(dl.is_youtube_url("https://www.youtube.com/watch?v=abc"))
        self.assertTrue(dl.is_youtube_url("https://youtu.be/abc"))
        self.assertTrue(dl.is_youtube_url("https://music.youtube.com/watch?v=abc"))
        self.assertEqual(dl.normalize_url("youtu.be/dQw4w9WgXcQ"), "https://youtu.be/dQw4w9WgXcQ")
        self.assertEqual(dl.normalize_url("youtube.com/shorts/abc123"), "https://youtube.com/shorts/abc123")
        self.assertEqual(dl.normalize_url("m.youtube.com/live/live123"), "https://m.youtube.com/live/live123")
        self.assertEqual(
            dl.normalize_url("www.youtube-nocookie.com/embed/abc123"),
            "https://www.youtube-nocookie.com/embed/abc123",
        )
        self.assertFalse(dl.is_youtube_url("https://example.com/video"))
        self.assertFalse(dl.is_youtube_url("not a url"))

    def test_bilibili_urls_and_share_copy(self):
        self.assertTrue(dl.is_supported_url("https://www.bilibili.com/video/BV1xx411c7mD"))
        self.assertTrue(dl.is_supported_url("https://b23.tv/abcdef"))
        self.assertTrue(dl.is_supported_url("https://m.bilibili.com/video/BV1xx411c7mD"))
        self.assertEqual(dl.supported_platform("https://www.bilibili.com/video/BV1xx411c7mD"), "Bilibili")

        self.assertEqual(
            dl.normalize_url("www.bilibili.com/video/BV1xx411c7mD?p=2"),
            "https://www.bilibili.com/video/BV1xx411c7mD?p=2",
        )
        self.assertEqual(dl.normalize_url("b23.tv/abcdef"), "https://b23.tv/abcdef")
        self.assertEqual(dl.normalize_url("bili2233.cn/xyz123"), "https://bili2233.cn/xyz123")
        self.assertEqual(dl.normalize_url("bilibili.tv/en/video/12345"), "https://bilibili.tv/en/video/12345")
        self.assertEqual(
            dl.normalize_url("【4K调色教程-哔哩哔哩】 https://b23.tv/abcdef"),
            "https://b23.tv/abcdef",
        )
        self.assertEqual(
            dl.normalize_url("【4K调色教程-哔哩哔哩】https://b23.tv/abcdef"),
            "https://b23.tv/abcdef",
        )
        self.assertEqual(
            dl.normalize_url("BV1xx411c7mD"),
            "https://www.bilibili.com/video/BV1xx411c7mD",
        )
        self.assertEqual(
            dl.normalize_url("av170001"),
            "https://www.bilibili.com/video/av170001",
        )
        self.assertEqual(
            dl.normalize_url("快看这个视频BV1xx411c7mD很棒"),
            "https://www.bilibili.com/video/BV1xx411c7mD",
        )

    def test_malicious_and_invalid_urls_rejected(self):
        invalid_inputs = [
            "",
            "   ",
            "https://bilibili.com.example.org/video",
            "bilibili.com.example.org/video",
            "https://evil-youtube.com/watch?v=1",
            "https://example.com/?next=https://youtube.com/watch?v=1",
            "javascript:alert('https://youtube.com/watch?v=1')",
            "file:///C:/youtube.com/watch?v=1",
            "ftp://youtube.com/watch?v=1",
            "https://youtube.com@evil.com/watch?v=1",
            "https://www.youtube.com:8443/watch?v=1",
            "我平时喜欢逛 bilibili.com 首页",
        ]
        for raw in invalid_inputs:
            with self.subTest(raw=raw):
                self.assertIsNone(dl.normalize_url(raw))
                self.assertFalse(dl.is_supported_url(raw))


class UtilityAndValidationTests(unittest.TestCase):
    def test_duration(self):
        self.assertEqual(dl.format_duration(0), "0:00")
        self.assertEqual(dl.format_duration(65), "1:05")
        self.assertEqual(dl.format_duration(3661), "1:01:01")

    def test_bytes(self):
        self.assertEqual(dl.format_bytes(0), "0 B")
        self.assertEqual(dl.format_bytes(1536), "1.5 KB")

    def test_clean_error(self):
        err = RuntimeError("ERROR: \x1b[31mVideo unavailable\x1b[0m")
        self.assertEqual(dl.clean_error(err), "Video unavailable")

    def test_parse_quality_height(self):
        self.assertEqual(dl.parse_quality_height("1080p"), 1080)
        self.assertEqual(dl.parse_quality_height("2160P"), 2160)
        for bad in ("", "best", "72p", "9999p", "-1080p", "1080p60"):
            with self.subTest(bad=bad):
                with self.assertRaises(ValueError):
                    dl.parse_quality_height(bad)

    def test_normalize_audio_format(self):
        self.assertEqual(dl.normalize_audio_format("mp3"), "MP3")
        self.assertEqual(dl.normalize_audio_format(" m4a "), "M4A")
        self.assertEqual(dl.normalize_audio_format("WAV"), "WAV")
        with self.assertRaises(ValueError):
            dl.normalize_audio_format("OGG")


class FormatSelectionAndAnalyzeTests(unittest.TestCase):
    def setUp(self):
        self.portrait_formats = [
            {"format_id": "v2160_av1", "width": 2160, "height": 3840, "vcodec": "av01.0.12M.08", "acodec": "none", "ext": "mp4", "fps": 60, "tbr": 12000},
            {"format_id": "v1080_av1", "width": 1080, "height": 1920, "vcodec": "av01.0.08M.08", "acodec": "none", "ext": "mp4", "fps": 60, "tbr": 5000},
            {"format_id": "v1080_h264", "width": 1080, "height": 1920, "vcodec": "avc1.64002a", "acodec": "none", "ext": "mp4", "fps": 60, "tbr": 4500},
            {"format_id": "v720_vp9", "width": 720, "height": 1280, "vcodec": "vp9", "acodec": "none", "ext": "webm", "fps": 30, "tbr": 2000},
            {"format_id": "a_opus", "vcodec": "none", "acodec": "opus", "ext": "webm", "abr": 160},
            {"format_id": "a_aac", "vcodec": "none", "acodec": "mp4a.40.2", "ext": "m4a", "abr": 128},
        ]

    def test_short_edge_resolution(self):
        self.assertEqual(dl._format_resolution({"width": 1080, "height": 1920, "vcodec": "avc1"}), 1080)
        self.assertEqual(dl._format_resolution({"width": 1920, "height": 1080, "vcodec": "avc1"}), 1080)
        self.assertEqual(dl._format_resolution({"height": 720, "vcodec": "avc1"}), 720)
        self.assertIsNone(dl._format_resolution({"height": 720, "vcodec": "none"}))

    def test_premiere_format_selector_native_h264_vs_transcode(self):
        selected, meta = dl._select_video_formats(self.portrait_formats, 1080, premiere_compat=True)
        self.assertEqual(selected[0]["format_id"], "v1080_h264+a_aac")
        self.assertEqual(meta["stream_count"], 2)
        self.assertFalse(meta["needs_video_transcode"])
        self.assertFalse(meta["needs_audio_transcode"])

        selected_4k, meta_4k = dl._select_video_formats(self.portrait_formats, 2160, premiere_compat=True)
        self.assertEqual(selected_4k[0]["format_id"], "v2160_av1+a_aac")
        self.assertTrue(meta_4k["needs_video_transcode"])
        self.assertFalse(meta_4k["needs_audio_transcode"])

    def test_standard_mode_prefers_highest_bitrate_mp4(self):
        selected, meta = dl._select_video_formats(self.portrait_formats, 1080, premiere_compat=False)
        self.assertEqual(selected[0]["format_id"], "v1080_av1+a_aac")
        self.assertFalse(meta["needs_video_transcode"])

    def test_needs_premiere_transcode_rejects_10bit_h264(self):
        self.assertEqual(
            dl._needs_premiere_transcode({"video_codec": "h264", "pix_fmt": "yuv420p", "audio_codec": "aac"}),
            (False, False),
        )
        self.assertEqual(
            dl._needs_premiere_transcode({"video_codec": "h264", "pix_fmt": "yuv420p10le", "audio_codec": "aac"}),
            (True, False),
        )
        self.assertEqual(
            dl._needs_premiere_transcode({"video_codec": "av1", "pix_fmt": "yuv420p", "audio_codec": "opus"}),
            (True, True),
        )

    def test_analyze_returns_short_edge_and_h264_resolutions(self):
        raw_entry = {
            "title": "竖屏测试",
            "uploader": "测试UP",
            "duration": 120,
            "thumbnail": "http://i0.hdslb.com/cover.jpg",
            "webpage_url": "https://www.bilibili.com/video/BV1xx411c7mD",
            "formats": self.portrait_formats,
        }

        class FakeYDL:
            def __init__(self, opts):
                self.opts = opts

            def __enter__(self):
                return self

            def __exit__(self, *args):
                pass

            def extract_info(self, url, download=False):
                self.seen_url = url
                return {"entries": [None, raw_entry]}

        with patch("downloader.imageio_ffmpeg.get_ffmpeg_exe", return_value="ffmpeg"), patch(
            "downloader.yt_dlp.YoutubeDL", FakeYDL
        ):
            backend = dl.MediaDownloader()
            info = backend.analyze("BV1xx411c7mD")

        self.assertEqual(info.title, "竖屏测试")
        self.assertEqual(info.channel, "测试UP")
        self.assertEqual(info.platform, "Bilibili")
        self.assertEqual(info.resolutions, (2160, 1080, 720))
        self.assertEqual(info.h264_resolutions, (1080,))


class DownloadFlowTests(unittest.TestCase):
    def test_premiere_native_skips_transcode_and_av1_triggers_transcode(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            out_dir = Path(tmpdir)
            created_file = out_dir / "demo [BV1xx411c7mD] [1080p-PR].mp4"
            created_file.write_bytes(b"fake")
            captured_opts: list[dict] = []

            class FakeYDL:
                def __init__(self, opts):
                    captured_opts.append(opts)
                    self.opts = opts

                def __enter__(self):
                    return self

                def __exit__(self, *args):
                    pass

                def extract_info(self, url, download=True):
                    for hook in self.opts.get("post_hooks", []):
                        hook(str(created_file))
                    return {"duration": 10, "requested_downloads": [{"filepath": str(created_file)}]}

            with patch("downloader.imageio_ffmpeg.get_ffmpeg_exe", return_value="ffmpeg"), patch(
                "downloader.yt_dlp.YoutubeDL", FakeYDL
            ):
                backend = dl.MediaDownloader()

                with patch(
                    "downloader._probe_media_info",
                    return_value={"video_codec": "h264", "pix_fmt": "yuv420p", "audio_codec": "aac", "duration": 10.0},
                ), patch("downloader._transcode_for_premiere") as mock_transcode:
                    result = backend.download(
                        url="b23.tv/abcdef",
                        output_dir=out_dir,
                        mode="video",
                        quality="1080p",
                        audio_format="MP3",
                        callback=lambda _: None,
                        cancel_event=threading.Event(),
                        premiere_compat=True,
                    )
                    self.assertEqual(result, created_file)
                    mock_transcode.assert_not_called()
                    self.assertIn("[1080p-PR]", captured_opts[-1]["outtmpl"])

                with patch(
                    "downloader._probe_media_info",
                    return_value={"video_codec": "av1", "pix_fmt": "yuv420p", "audio_codec": "opus", "duration": 10.0},
                ), patch("downloader._transcode_for_premiere", return_value=created_file) as mock_transcode:
                    backend.download(
                        url="b23.tv/abcdef",
                        output_dir=out_dir,
                        mode="video",
                        quality="2160p",
                        audio_format="MP3",
                        callback=lambda _: None,
                        cancel_event=threading.Event(),
                        premiere_compat=True,
                    )
                    mock_transcode.assert_called_once()
                    _, kwargs = mock_transcode.call_args
                    self.assertTrue(kwargs["transcode_video"])
                    self.assertTrue(kwargs["transcode_audio"])

    def test_audio_mode_options_and_cancellation(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            out_dir = Path(tmpdir)
            seen_opts: dict = {}

            class FakeYDL:
                def __init__(self, opts):
                    seen_opts.update(opts)

                def __enter__(self):
                    return self

                def __exit__(self, *args):
                    pass

                def extract_info(self, url, download=True):
                    for hook in seen_opts.get("progress_hooks", []):
                        hook({"status": "downloading", "downloaded_bytes": 10, "total_bytes": 100})
                    return {}

            with patch("downloader.imageio_ffmpeg.get_ffmpeg_exe", return_value="ffmpeg"), patch(
                "downloader.yt_dlp.YoutubeDL", FakeYDL
            ):
                backend = dl.MediaDownloader()
                cancel_event = threading.Event()
                cancel_event.set()
                with self.assertRaises(dl.DownloadCancelled):
                    backend.download(
                        url="youtu.be/abc",
                        output_dir=out_dir,
                        mode="audio",
                        quality="720p",
                        audio_format="MP3",
                        callback=lambda _: None,
                        cancel_event=cancel_event,
                    )
                pp = seen_opts["postprocessors"][0]
                self.assertEqual(pp["preferredcodec"], "mp3")
                self.assertEqual(pp["preferredquality"], "320")


if __name__ == "__main__":
    unittest.main()
