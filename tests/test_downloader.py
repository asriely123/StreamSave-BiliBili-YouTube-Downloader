import unittest

from downloader import format_bytes, format_duration, is_supported_url, is_youtube_url, supported_platform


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


if __name__ == "__main__":
    unittest.main()
