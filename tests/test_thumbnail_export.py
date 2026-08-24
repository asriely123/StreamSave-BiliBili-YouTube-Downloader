import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from fastapi import HTTPException

from app import (
    ThumbnailExportRequest,
    _TrustedThumbnailRedirectHandler,
    _available_thumbnail_path,
    _is_trusted_thumbnail_url,
    _safe_thumbnail_stem,
    export_thumbnail,
)


PPM_IMAGE = b"P6\n2 2\n255\n" + bytes(
    [244, 160, 192, 255, 211, 227, 229, 124, 166, 255, 245, 249]
)


class ThumbnailUtilityTests(unittest.TestCase):
    def test_thumbnail_host_allowlist(self):
        self.assertTrue(_is_trusted_thumbnail_url("https://i0.hdslb.com/bfs/archive/cover.jpg"))
        self.assertTrue(_is_trusted_thumbnail_url("http://i.ytimg.com/vi/example/maxresdefault.jpg"))
        self.assertFalse(_is_trusted_thumbnail_url("https://i0.hdslb.com.example.org/cover.jpg"))
        self.assertFalse(_is_trusted_thumbnail_url("file:///C:/Windows/win.ini"))
        self.assertFalse(_is_trusted_thumbnail_url("https://127.0.0.1/cover.jpg"))

    def test_thumbnail_redirect_is_rejected_before_following(self):
        handler = _TrustedThumbnailRedirectHandler()
        with self.assertRaises(HTTPException) as context:
            handler.redirect_request(
                None,
                None,
                302,
                "Found",
                {},
                "http://127.0.0.1/private-image",
            )
        self.assertEqual(context.exception.status_code, 502)

    def test_windows_thumbnail_filename_cleanup(self):
        self.assertEqual(_safe_thumbnail_stem('  A:<bad>|name?.  '), "A__bad__name_")
        self.assertEqual(_safe_thumbnail_stem("CON"), "_CON")
        self.assertEqual(_safe_thumbnail_stem("CON.txt"), "_CON.txt")
        self.assertEqual(_safe_thumbnail_stem("..."), "视频封面")

    def test_existing_thumbnail_is_not_overwritten(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            output_dir = Path(temp_dir)
            first = output_dir / "演示 - 封面.jpg"
            first.write_bytes(b"existing")
            self.assertEqual(
                _available_thumbnail_path(output_dir, "演示", ".jpg").name,
                "演示 - 封面 (2).jpg",
            )


class ThumbnailExportTests(unittest.TestCase):
    @patch("app._fetch_thumbnail", return_value=(PPM_IMAGE, "image/x-portable-pixmap"))
    def test_exports_jpg_png_and_webp(self, fetch_thumbnail):
        signatures = {
            "jpg": lambda data: data.startswith(b"\xff\xd8\xff"),
            "png": lambda data: data.startswith(b"\x89PNG\r\n\x1a\n"),
            "webp": lambda data: data.startswith(b"RIFF") and data[8:12] == b"WEBP",
        }
        with tempfile.TemporaryDirectory() as temp_dir:
            for image_format, matches in signatures.items():
                result = export_thumbnail(
                    ThumbnailExportRequest(
                        thumbnail_url="https://i.ytimg.com/vi/example/cover.jpg",
                        title="封面格式测试",
                        image_format=image_format,
                        output_dir=temp_dir,
                    )
                )
                output = Path(result["file"])
                self.assertTrue(output.is_file())
                self.assertEqual(output.suffix, f".{image_format}")
                self.assertTrue(matches(output.read_bytes()))
        self.assertEqual(fetch_thumbnail.call_count, 3)

    def test_rejects_unknown_format_before_fetching(self):
        with self.assertRaises(HTTPException) as context:
            export_thumbnail(
                ThumbnailExportRequest(
                    thumbnail_url="https://i.ytimg.com/vi/example/cover.jpg",
                    image_format="gif",
                )
            )
        self.assertEqual(context.exception.status_code, 400)


if __name__ == "__main__":
    unittest.main()
