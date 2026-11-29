from __future__ import annotations

import os
import stat
import subprocess
import tempfile
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Thread
from unittest.mock import patch

from burrow_mcp.settings import Settings
from burrow_mcp.transport import CurlTransport


class TransportTests(unittest.TestCase):
    def _settings(self) -> Settings:
        return Settings.from_env(
            {
                "BURROW_BASE_URL": "https://burrow.example.com/base",
                "BURROW_PROXY_URL": "http://proxy.example.com:8080",
                "BURROW_PROXY_USERNAME": "alice",
                "BURROW_PROXY_AUTH": "ntlm",
                "BURROW_CA_BUNDLE": "/tmp/ca.pem",
                "BURROW_TIMEOUT_SECONDS": "7",
                "BURROW_AUTHORIZATION": "Bearer site-secret",
            }
        )

    def test_request_config_and_final_header_block(self) -> None:
        captured = {}

        def fake_run(args, **kwargs):
            config_path = Path(args[args.index("--config") + 1])
            config = config_path.read_text(encoding="utf-8")
            captured["args"] = list(args)
            captured["config"] = config
            captured["env"] = kwargs["env"]
            if os.name == "posix":
                captured["mode"] = stat.S_IMODE(config_path.stat().st_mode)
            (config_path.parent / "headers.txt").write_bytes(
                b"HTTP/1.1 407 Proxy Authentication Required\r\n"
                b"Proxy-Authenticate: NTLM\r\n\r\n"
                b"HTTP/1.1 200 OK\r\n"
                b"Content-Type: application/json\r\n"
                b"x-burrow-log-size: 5\r\n\r\n"
            )
            (config_path.parent / "body.bin").write_bytes(b"hello")
            return subprocess.CompletedProcess(args, 0, b"", b"")

        transport = CurlTransport(curl_path="/fake/curl")
        with patch("burrow_mcp.transport.subprocess.run", side_effect=fake_run):
            response = transport.request(
                self._settings(),
                "https://burrow.example.com/base/api/meta",
                headers={"Authorization": "Bearer site-secret"},
                proxy_password="proxy-secret",
            )

        self.assertEqual(response.status, 200)
        self.assertEqual(response.body, b"hello")
        self.assertEqual(response.headers["x-burrow-log-size"], "5")
        self.assertNotIn("proxy-authenticate", response.headers)
        argv = captured["args"]
        self.assertEqual(argv[:2], ["/fake/curl", "-q"])
        self.assertNotIn("proxy-secret", " ".join(argv))
        self.assertNotIn("site-secret", " ".join(argv))
        self.assertIn('proxy-user = "alice:proxy-secret"', captured["config"])
        self.assertIn("proxy-ntlm", captured["config"])
        self.assertIn('noproxy = ""', captured["config"])
        self.assertIn('cacert = "/tmp/ca.pem"', captured["config"])
        self.assertIn('max-time = "7"', captured["config"])
        self.assertIn('header = "Authorization: Bearer site-secret"', captured["config"])
        self.assertEqual(captured["env"]["NO_PROXY"], "")
        self.assertEqual(captured["env"]["no_proxy"], "")
        if os.name == "posix":
            self.assertEqual(captured["mode"], 0o600)

    def test_curl_proxy_407_exit_still_returns_407(self) -> None:
        def fake_run(args, **kwargs):
            config_path = Path(args[args.index("--config") + 1])
            (config_path.parent / "headers.txt").write_bytes(
                b"HTTP/1.1 407 Proxy Authentication Required\r\nProxy-Authenticate: NTLM\r\n\r\n"
            )
            (config_path.parent / "body.bin").write_bytes(b"denied")
            return subprocess.CompletedProcess(
                args, 56, b"", b"CONNECT tunnel failed, response 407"
            )

        transport = CurlTransport(curl_path="/fake/curl")
        with patch("burrow_mcp.transport.subprocess.run", side_effect=fake_run):
            response = transport.request(
                self._settings(),
                "https://burrow.example.com/api/meta",
                proxy_password="proxy-secret",
            )
        self.assertEqual(response.status, 407)
        self.assertEqual(response.body, b"denied")

    def test_curl_error_is_sanitized(self) -> None:
        def fake_run(args, **kwargs):
            return subprocess.CompletedProcess(args, 7, b"", b"failed proxy-secret and site-secret")

        transport = CurlTransport(curl_path="/fake/curl")
        with patch("burrow_mcp.transport.subprocess.run", side_effect=fake_run):
            with self.assertRaisesRegex(Exception, "redacted") as context:
                transport.request(
                    self._settings(),
                    "https://burrow.example.com/api/meta",
                    proxy_password="proxy-secret",
                )
        text = str(context.exception)
        self.assertNotIn("proxy-secret", text)
        self.assertNotIn("site-secret", text)

    def test_negotiate_does_not_send_proxy_password(self) -> None:
        settings = Settings.from_env(
            {
                "BURROW_BASE_URL": "https://burrow.example.com",
                "BURROW_PROXY_URL": "http://proxy.example.com:8080",
                "BURROW_PROXY_AUTH": "negotiate",
                "BURROW_PROXY_USERNAME": "alice",
            }
        )
        transport = CurlTransport(curl_path="/fake/curl")
        body = transport._config(
            settings,
            "https://burrow.example.com/api/meta",
            {},
            "unused-password",
            Path("/tmp/headers"),
            Path("/tmp/body"),
        )
        self.assertIn("proxy-negotiate", body)
        self.assertNotIn("proxy-user", body)

    def test_real_curl_proxy_basic_auth(self) -> None:
        seen = {}

        class ProxyHandler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def do_GET(self) -> None:
                seen["path"] = self.path
                seen["proxy_authorization"] = self.headers.get("Proxy-Authorization")
                body = b'{"name":"burrow"}'
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, format: str, *args: object) -> None:
                return

        server = ThreadingHTTPServer(("127.0.0.1", 0), ProxyHandler)
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(server.shutdown)
        self.addCleanup(server.server_close)
        self.addCleanup(thread.join, 2)

        settings = Settings.from_env(
            {
                "BURROW_BASE_URL": "http://burrow.invalid",
                "BURROW_PROXY_URL": "http://127.0.0.1:{0}".format(server.server_port),
                "BURROW_PROXY_USERNAME": "alice",
                "BURROW_PROXY_AUTH": "basic",
            }
        )
        response = CurlTransport().request(
            settings,
            "http://burrow.invalid/api/meta",
            proxy_password="proxy-secret",
        )
        self.assertEqual(response.status, 200)
        self.assertIn("Basic ", seen["proxy_authorization"])
        self.assertIn("burrow.invalid", seen["path"])

    def test_download_timeout_does_not_leave_partial_file(self) -> None:
        def fake_run(args, **kwargs):
            config_path = Path(args[args.index("--config") + 1])
            (config_path.parent / "headers.txt").write_bytes(
                b"HTTP/1.1 200 OK\r\nContent-Type: application/zip\r\n\r\n"
            )
            return subprocess.CompletedProcess(args, 28, b"", b"timed out")

        transport = CurlTransport(curl_path="/fake/curl")
        with tempfile.TemporaryDirectory() as directory:
            destination = Path(directory) / "event-log.zip"
            with patch("burrow_mcp.transport.subprocess.run", side_effect=fake_run):
                with self.assertRaisesRegex(Exception, "timed out"):
                    transport.download(
                        Settings.from_env({"BURROW_BASE_URL": "https://burrow.example.com"}),
                        "https://burrow.example.com/api/spark/a/logs",
                        destination,
                    )
            self.assertFalse(destination.exists())
            self.assertEqual(list(Path(directory).iterdir()), [])


if __name__ == "__main__":
    unittest.main()
