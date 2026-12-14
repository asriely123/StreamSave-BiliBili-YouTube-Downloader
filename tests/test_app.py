from __future__ import annotations

import asyncio
import json
import tempfile
import unittest
import urllib.error
import urllib.request
from pathlib import Path
from unittest.mock import patch

import app as app_mod
from downloader import VideoInfo


async def _call_asgi(
    method: str,
    path: str,
    *,
    headers: dict[str, str] | None = None,
    json_body: dict | None = None,
) -> tuple[int, dict[str, str], bytes]:
    req_headers: list[tuple[bytes, bytes]] = []
    provided = {k.lower(): v for k, v in (headers or {}).items()}
    if "host" not in provided:
        provided["host"] = f"127.0.0.1:{app_mod.server_port}"
    body = b""
    if json_body is not None:
        body = json.dumps(json_body).encode("utf-8")
        provided.setdefault("content-type", "application/json")
    for k, v in provided.items():
        req_headers.append((k.encode("latin-1"), v.encode("latin-1")))

    query_string = b""
    if "?" in path:
        path, qs = path.split("?", 1)
        query_string = qs.encode("latin-1")

    scope = {
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "method": method,
        "scheme": "http",
        "path": path,
        "raw_path": path.encode("latin-1"),
        "query_string": query_string,
        "headers": req_headers,
        "client": ("127.0.0.1", 51234),
        "server": ("127.0.0.1", app_mod.server_port),
    }
    sent: list[dict] = []
    received = False

    async def receive() -> dict:
        nonlocal received
        if not received:
            received = True
            return {"type": "http.request", "body": body, "more_body": False}
        return {"type": "http.disconnect"}

    async def send(message: dict) -> None:
        sent.append(message)

    await app_mod.app(scope, receive, send)
    start = next(m for m in sent if m["type"] == "http.response.start")
    payload = b"".join(m.get("body", b"") for m in sent if m["type"] == "http.response.body")
    resp_headers = {k.decode("latin-1").lower(): v.decode("latin-1") for k, v in start.get("headers", [])}
    return int(start["status"]), resp_headers, payload


def call_api(
    method: str,
    path: str,
    *,
    headers: dict[str, str] | None = None,
    json_body: dict | None = None,
) -> tuple[int, dict[str, str], bytes]:
    return asyncio.run(_call_asgi(method, path, headers=headers, json_body=json_body))


def auth_headers(**extra: str) -> dict[str, str]:
    base = {app_mod.TOKEN_HEADER: app_mod.API_TOKEN}
    base.update(extra)
    return base


class SecurityAndAuthTests(unittest.TestCase):
    def test_index_injects_token_and_disables_cache(self):
        status, headers, body = call_api("GET", "/")
        self.assertEqual(status, 200)
        self.assertEqual(headers.get("cache-control"), "no-store")
        html = body.decode("utf-8")
        self.assertIn(f'<meta name="streamsave-token" content="{app_mod.API_TOKEN}">', html)
        self.assertIn('href="/favicon.ico"', html)

    def test_favicon_serves_streamsave_ico(self):
        status, headers, body = call_api("GET", "/favicon.ico")
        self.assertEqual(status, 200)
        self.assertEqual(headers.get("content-type"), "image/x-icon")
        self.assertEqual(body[:4], b"\x00\x00\x01\x00")

    def test_openapi_docs_disabled(self):
        for path in ("/openapi.json", "/docs", "/redoc"):
            status, _, _ = call_api("GET", path)
            self.assertEqual(status, 404)

    def test_health_and_config_auth_guards(self):
        status, _, body = call_api("GET", "/api/health")
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(body), {"app": "StreamSave", "ok": True})

        # Missing or wrong token
        self.assertEqual(call_api("GET", "/api/config")[0], 403)
        self.assertEqual(call_api("GET", "/api/config", headers={app_mod.TOKEN_HEADER: "invalid"})[0], 403)

        # Cross-origin, null origin, bad referer, and bad Host
        self.assertEqual(call_api("GET", "/api/config", headers=auth_headers(Origin="https://evil.example"))[0], 403)
        self.assertEqual(call_api("GET", "/api/config", headers=auth_headers(Origin="null"))[0], 403)
        self.assertEqual(call_api("GET", "/api/config", headers=auth_headers(Referer="https://evil.example/a"))[0], 403)
        self.assertEqual(call_api("GET", "/api/config", headers=auth_headers(Host="evil.example:8765"))[0], 403)

        # Authorized local request
        status, _, body = call_api(
            "GET",
            "/api/config",
            headers=auth_headers(Origin=f"http://127.0.0.1:{app_mod.server_port}"),
        )
        self.assertEqual(status, 200)
        data = json.loads(body)
        self.assertEqual(data["default_output_dir"], str(app_mod.DEFAULT_OUTPUT))


class ThumbnailProxyTests(unittest.TestCase):
    def test_thumbnail_requires_token_and_rejects_untrusted_targets(self):
        tok = app_mod.API_TOKEN
        self.assertEqual(call_api("GET", "/api/thumbnail?url=https://i0.hdslb.com/a.jpg")[0], 403)
        for bad_url in (
            "https://evil.example/a.jpg",
            "https://hdslb.com.evil.example/a.jpg",
            "http://127.0.0.1:8765/api/health",
            "https://user@i0.hdslb.com/a.jpg",
            "https://i0.hdslb.com:8443/a.jpg",
            "file:///C:/Windows/win.ini",
        ):
            with self.subTest(bad_url=bad_url):
                status, _, _ = call_api("GET", f"/api/thumbnail?url={bad_url}&token={tok}")
                self.assertEqual(status, 400)

    def test_redirect_handler_blocks_untrusted_redirect_and_switches_referer(self):
        handler = app_mod._SafeThumbnailRedirectHandler()
        start_req = urllib.request.Request("https://i0.hdslb.com/start.jpg")

        for bad_target in ("http://127.0.0.1:8765/api/health", "https://evil.example/x.jpg"):
            with self.subTest(bad_target=bad_target):
                with self.assertRaises(urllib.error.HTTPError) as ctx:
                    handler.redirect_request(start_req, None, 302, "Found", {}, bad_target)
                self.assertEqual(ctx.exception.code, 403)

        yt_req = handler.redirect_request(start_req, None, 302, "Found", {}, "http://i.ytimg.com/vi/abc/hqdefault.jpg")
        self.assertEqual(yt_req.full_url, "https://i.ytimg.com/vi/abc/hqdefault.jpg")
        self.assertEqual(yt_req.get_header("Referer"), "https://www.youtube.com/")

    def test_thumbnail_rejects_svg_oversize_and_accepts_valid_image(self):
        tok = app_mod.API_TOKEN

        class FakeResp:
            def __init__(self, url: str, content_type: str, data: bytes):
                self._url = url
                self._ctype = content_type
                self._data = data
                self.headers = self

            def geturl(self) -> str:
                return self._url

            def get_content_type(self) -> str:
                return self._ctype

            def read(self, limit: int = -1) -> bytes:
                return self._data[:limit] if limit > 0 else self._data

            def __enter__(self):
                return self

            def __exit__(self, *args):
                pass

        class FakeOpener:
            def __init__(self, resp: FakeResp):
                self._resp = resp

            def open(self, req, timeout=15):
                return self._resp

        with patch(
            "urllib.request.build_opener",
            return_value=FakeOpener(FakeResp("https://i0.hdslb.com/a.svg", "image/svg+xml", b"<svg/>")),
        ):
            self.assertEqual(call_api("GET", f"/api/thumbnail?url=https://i0.hdslb.com/a.svg&token={tok}")[0], 502)

        with patch(
            "urllib.request.build_opener",
            return_value=FakeOpener(FakeResp("https://i0.hdslb.com/a.html", "text/html", b"<html>")),
        ):
            self.assertEqual(call_api("GET", f"/api/thumbnail?url=https://i0.hdslb.com/a.html&token={tok}")[0], 502)

        oversize = b"x" * (app_mod.THUMBNAIL_MAX_BYTES + 1)
        with patch(
            "urllib.request.build_opener",
            return_value=FakeOpener(FakeResp("https://i0.hdslb.com/big.jpg", "image/jpeg", oversize)),
        ):
            self.assertEqual(call_api("GET", f"/api/thumbnail?url=https://i0.hdslb.com/big.jpg&token={tok}")[0], 502)

        with patch(
            "urllib.request.build_opener",
            return_value=FakeOpener(FakeResp("https://i0.hdslb.com/ok.png", "image/png", b"\x89PNG\r\n")),
        ):
            status, headers, payload = call_api("GET", f"/api/thumbnail?url=https://i0.hdslb.com/ok.png&token={tok}")
            self.assertEqual(status, 200)
            self.assertEqual(payload, b"\x89PNG\r\n")
            self.assertEqual(headers.get("x-content-type-options"), "nosniff")
            self.assertEqual(headers.get("content-security-policy"), "sandbox")
            self.assertEqual(headers.get("cache-control"), "private, max-age=3600")


class ApiEndpointsAndTaskLifecycleTests(unittest.TestCase):
    def test_analyze_normalizes_url_and_returns_h264_resolutions(self):
        seen_urls: list[str] = []

        class FakeBackend:
            def analyze(self, url: str) -> VideoInfo:
                seen_urls.append(url)
                return VideoInfo(
                    title="演示视频",
                    channel="作者",
                    duration=90,
                    thumbnail_url="http://i0.hdslb.com/pic.jpg",
                    resolutions=(2160, 1080),
                    webpage_url="https://www.bilibili.com/video/BV1xx411c7mD",
                    platform="Bilibili",
                    h264_resolutions=(1080,),
                )

        with patch.object(app_mod, "_backend", FakeBackend()):
            status, _, body = call_api(
                "POST",
                "/api/analyze",
                headers=auth_headers(),
                json_body={"url": "BV1xx411c7mD"},
            )
            self.assertEqual(status, 200)
            data = json.loads(body)
            self.assertEqual(seen_urls, ["https://www.bilibili.com/video/BV1xx411c7mD"])
            self.assertEqual(data["resolutions"], [2160, 1080])
            self.assertEqual(data["h264_resolutions"], [1080])
            self.assertIn(f"token={app_mod.API_TOKEN}", data["thumbnail"])

            bad_status, _, _ = call_api(
                "POST",
                "/api/analyze",
                headers=auth_headers(),
                json_body={"url": "https://example.com/nope"},
            )
            self.assertEqual(bad_status, 400)

    def test_download_validation_and_output_dir_resolution(self):
        for payload in (
            {"url": "https://example.com/v", "mode": "video", "quality": "1080p"},
            {"url": "b23.tv/abc", "mode": "gif", "quality": "1080p"},
            {"url": "b23.tv/abc", "mode": "video", "quality": "best"},
            {"url": "b23.tv/abc", "mode": "video", "quality": "9999p"},
            {"url": "b23.tv/abc", "mode": "audio", "audio_format": "FLAC"},
        ):
            with self.subTest(payload=payload):
                status, _, _ = call_api("POST", "/api/download", headers=auth_headers(), json_body=payload)
                self.assertEqual(status, 400)

        self.assertEqual(app_mod._resolve_output_dir("   "), app_mod.DEFAULT_OUTPUT.resolve())
        with tempfile.TemporaryDirectory() as tmpdir:
            named_default = Path(tmpdir) / "默认下载目录"
            self.assertEqual(app_mod._resolve_output_dir(str(named_default)), named_default.resolve())

    def test_worker_two_stream_monotonic_progress_transcode_and_cancel(self):
        tid = "task_stream_check"
        recorded: list[tuple[str, float, str]] = []

        class FakeBackend:
            def download(self, *, url, output_dir, mode, quality, audio_format, callback, cancel_event, premiere_compat=False):
                for event in (
                    {"status": "starting"},
                    {"status": "downloading", "downloaded_bytes": 50, "total_bytes": 100, "stream_index": 1, "stream_count": 2},
                    {"status": "finished", "stream_index": 1, "stream_count": 2},
                    {"status": "downloading", "downloaded_bytes": 50, "total_bytes": 100, "stream_index": 2, "stream_count": 2},
                    {"status": "finished", "stream_index": 2, "stream_count": 2},
                    {"status": "transcoding", "progress": 0.5, "detail": "正在转码为 H.264（Premiere 兼容）…"},
                ):
                    callback(event)
                    with app_mod.tasks_lock:
                        st = app_mod.tasks[tid]
                        recorded.append((st.status, st.progress, st.progress_text))
                return output_dir / "clip [BV1xx411c7mD] [2160p-PR].mp4"

        with app_mod.tasks_lock:
            app_mod.tasks[tid] = app_mod.TaskState(output_dir=".")
        try:
            with patch.object(app_mod, "_backend", FakeBackend()):
                req = app_mod.DownloadRequest(
                    url="https://www.bilibili.com/video/BV1xx411c7mD",
                    mode="video",
                    quality="2160p",
                    premiere_compat=True,
                )
                app_mod._download_worker(tid, req, Path("."))

            # Download phases (indices 0..4) must be strictly non-decreasing
            download_progress = [p for _, p, _ in recorded[:5]]
            self.assertEqual(download_progress, sorted(download_progress))
            # Finishing stream 1 of 2 keeps downloading status (not jumping to 1.0 processing)
            self.assertEqual(recorded[2][0], "downloading")
            self.assertLess(recorded[2][1], 0.95)
            # Transcoding event reflected accurately
            self.assertEqual(recorded[5][0], "transcoding")
            self.assertIn("50%", recorded[5][2])

            status, _, body = call_api("GET", f"/api/tasks/{tid}", headers=auth_headers())
            self.assertEqual(status, 200)
            data = json.loads(body)
            self.assertEqual(data["status"], "complete")
            self.assertTrue(data["output_file"].endswith("[2160p-PR].mp4"))
        finally:
            with app_mod.tasks_lock:
                app_mod.tasks.pop(tid, None)

    def test_cancel_during_postprocessing_stays_cancelled_and_prunes_history(self):
        tid = "task_cancel_late"

        class LateCancelBackend:
            def download(self, *, cancel_event, **kwargs):
                cancel_event.set()
                return Path("ignored.mp4")

        with app_mod.tasks_lock:
            app_mod.tasks[tid] = app_mod.TaskState(output_dir=".")
        try:
            with patch.object(app_mod, "_backend", LateCancelBackend()):
                req = app_mod.DownloadRequest(url="https://youtu.be/abc", mode="video", quality="720p")
                app_mod._download_worker(tid, req, Path("."))
            status, _, body = call_api("GET", f"/api/tasks/{tid}", headers=auth_headers())
            self.assertEqual(status, 200)
            self.assertEqual(json.loads(body)["status"], "cancelled")

            cancel_status, _, _ = call_api("POST", f"/api/tasks/{tid}/cancel", headers=auth_headers())
            self.assertEqual(cancel_status, 200)
        finally:
            with app_mod.tasks_lock:
                app_mod.tasks.pop(tid, None)

        # Verify task history pruning retains active tasks and caps completed ones
        saved_tasks = dict(app_mod.tasks)
        try:
            with app_mod.tasks_lock:
                app_mod.tasks.clear()
                app_mod.tasks["active"] = app_mod.TaskState(status="downloading")
                for i in range(app_mod.MAX_TASK_HISTORY + 10):
                    app_mod.tasks[f"done_{i}"] = app_mod.TaskState(status="complete")
                app_mod._prune_old_tasks()
                self.assertIn("active", app_mod.tasks)
                self.assertLessEqual(len(app_mod.tasks), app_mod.MAX_TASK_HISTORY)
        finally:
            with app_mod.tasks_lock:
                app_mod.tasks.clear()
                app_mod.tasks.update(saved_tasks)


if __name__ == "__main__":
    unittest.main()
