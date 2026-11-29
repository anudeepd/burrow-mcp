from __future__ import annotations

import http.client
import json
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch
from urllib.parse import urlsplit

from burrow_mcp.client import BurrowClient
from burrow_mcp.errors import HttpError, TransportError, ValidationError
from burrow_mcp.http_server import (
    DEFAULT_DOWNLOAD_TTL_SECONDS,
    MAX_REQUEST_BYTES,
    DownloadService,
    McpHttpServer,
    run_http,
)
from burrow_mcp.settings import Settings
from burrow_mcp.transport import DownloadResponse


class FakeClient:
    def meta(self):
        return {"name": "burrow"}

    def health(self):
        return {"status": 200, "text": "ok"}

    def system(self):
        return {"process": "ok"}

    def list_apps(self, **kwargs):
        return {"apps": []}

    def get_app(self, app_id):
        return {"id": app_id}

    def list_attempts(self, app_id):
        return {"attempts": []}

    def list_containers(self, app_id, attempt_id):
        return {"containers": []}

    def list_log_files(self, container_id, **kwargs):
        return {"files": []}

    def read_log(self, *args, **kwargs):
        return type("Result", (), {"text": "log", "headers": {}, "status": 200})()

    def surface_get(self, surface, path, query=None):
        return {"surface": surface, "path": path}

    def events(self, topics, timeout_seconds=10, max_events=50):
        return {"events": [], "truncated": False}

    def download_surface(self, surface, path, query=None, filename=None):
        return {
            "file": "/tmp/file",
            "size": 1,
            "sha256": "0" * 64,
            "status": 200,
            "content_type": "application/zip",
        }


class FakeDownloadTransport:
    def __init__(self, body=b"zip-bytes", error=None):
        self.body = body
        self.error = error

    def download(self, settings, url, destination, **kwargs):
        if self.error:
            raise self.error
        path = Path(destination)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(self.body)
        return DownloadResponse(
            status=200,
            path=path,
            size=len(self.body),
            sha256="a" * 64,
            headers={"content-type": "application/zip"},
        )


class HTTPTestCase(unittest.TestCase):
    def setUp(self) -> None:
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.settings = Settings.from_env(
            {
                "BURROW_BASE_URL": "https://burrow",
                "BURROW_DOWNLOAD_DIR": self.directory.name,
            }
        )
        self.transport = FakeDownloadTransport()
        self.client = BurrowClient(
            self.settings,
            transport=self.transport,
            password_provider=lambda: None,
        )
        self.service = DownloadService(
            self.settings,
            self.client,
            secret=b"test-secret",
        )
        self.server = McpHttpServer(
            ("127.0.0.1", 0),
            FakeClient(),
            self.service,
            public_url="https://public.example/burrow-mcp",
        )
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.addCleanup(self.thread.join, 2)
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)

    def request(self, method, path, body=None, headers=None):
        connection = http.client.HTTPConnection("127.0.0.1", self.server.server_port, timeout=5)
        connection.request(method, path, body=body, headers=headers or {})
        response = connection.getresponse()
        data = response.read()
        connection.close()
        return response.status, dict(response.getheaders()), data

    def mcp(self, message):
        return self.request(
            "POST",
            "/mcp",
            json.dumps(message),
            {"Content-Type": "application/json"},
        )


class McpHttpTests(HTTPTestCase):
    def test_initialize_tools_and_health(self) -> None:
        status, headers, body = self.mcp(
            {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "initialize",
                "params": {"protocolVersion": "2025-06-18"},
            }
        )
        self.assertEqual(status, 200)
        self.assertEqual(headers["Content-Type"], "application/json")
        self.assertEqual(json.loads(body)["result"]["protocolVersion"], "2025-06-18")
        status, _, body = self.mcp({"jsonrpc": "2.0", "id": 2, "method": "tools/list"})
        self.assertEqual(status, 200)
        self.assertIn("burrow_download", body.decode())
        status, _, body = self.request("GET", "/healthz")
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(body), {"status": "ok"})

    def test_notifications_and_protocol_errors(self) -> None:
        status, _, body = self.mcp({"jsonrpc": "2.0", "method": "notifications/initialized"})
        self.assertEqual(status, 202)
        self.assertEqual(body, b"")
        status, _, body = self.mcp({"jsonrpc": "2.0", "id": 2, "method": "nope"})
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(body)["error"]["code"], -32601)
        status, _, body = self.mcp({"jsonrpc": "2.0", "id": 3, "method": "ping"})
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(body)["result"], {})
        status, _, body = self.request(
            "POST",
            "/mcp",
            "{",
            {"Content-Type": "application/json"},
        )
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(body)["error"]["code"], -32700)

    def test_http_method_and_validation_errors(self) -> None:
        status, _, _ = self.request("GET", "/mcp")
        self.assertEqual(status, 405)
        status, _, _ = self.request("DELETE", "/mcp")
        self.assertEqual(status, 204)
        status, _, _ = self.request("DELETE", "/other")
        self.assertEqual(status, 404)
        status, _, _ = self.request("OPTIONS", "/mcp")
        self.assertEqual(status, 204)
        status, _, _ = self.request("GET", "/missing")
        self.assertEqual(status, 404)
        status, _, _ = self.request("POST", "/mcp", "{}", {"Content-Type": "text/plain"})
        self.assertEqual(status, 415)
        status, _, _ = self.request("POST", "/other", "{}", {"Content-Type": "application/json"})
        self.assertEqual(status, 404)

    def test_request_size_and_missing_length(self) -> None:
        connection = http.client.HTTPConnection("127.0.0.1", self.server.server_port)
        connection.putrequest("POST", "/mcp")
        connection.putheader("Content-Type", "application/json")
        connection.endheaders()
        response = connection.getresponse()
        self.assertEqual(response.status, 411)
        response.read()
        connection.close()

        connection = http.client.HTTPConnection("127.0.0.1", self.server.server_port)
        connection.putrequest("POST", "/mcp")
        connection.putheader("Content-Type", "application/json")
        connection.putheader("Content-Length", str(MAX_REQUEST_BYTES + 1))
        connection.endheaders()
        response = connection.getresponse()
        self.assertEqual(response.status, 413)
        response.read()
        connection.close()

    def test_download_tool_returns_link_and_endpoint_streams(self) -> None:
        status, _, body = self.mcp(
            {
                "jsonrpc": "2.0",
                "id": 9,
                "method": "tools/call",
                "params": {
                    "name": "burrow_download",
                    "arguments": {"surface": "spark", "path": "application_1_1/logs"},
                },
            }
        )
        self.assertEqual(status, 200)
        result = json.loads(json.loads(body)["result"]["content"][0]["text"])
        self.assertEqual(result["filename"], "logs")
        self.assertIn("https://public.example/burrow-mcp/download?token=", result["url"])
        token = urlsplit(result["url"]).query.split("token=", 1)[1]
        status, headers, payload = self.request("GET", "/download?token=" + token)
        self.assertEqual(status, 200)
        self.assertEqual(payload, b"zip-bytes")
        self.assertEqual(headers["Content-Disposition"], 'attachment; filename="logs"')
        self.assertEqual(headers["X-Burrow-Sha256"], "a" * 64)

    def test_download_errors(self) -> None:
        status, _, _ = self.request("GET", "/download")
        self.assertEqual(status, 400)
        status, _, _ = self.request("GET", "/download?token=bad")
        self.assertEqual(status, 400)
        with patch.object(
            self.service,
            "prepare",
            side_effect=TransportError("upstream down"),
        ):
            status, _, body = self.request("GET", "/download?token=x")
        self.assertEqual(status, 502)
        self.assertIn("upstream down", body.decode())

    def test_server_path_validation_and_derived_public_url(self) -> None:
        with self.assertRaises(ValidationError):
            McpHttpServer(
                ("127.0.0.1", 0),
                self.client,
                self.service,
                path="mcp",
            )
        derived = McpHttpServer(
            ("127.0.0.1", 0),
            self.client,
            self.service,
            path="/burrow-mcp/mcp",
        )
        self.assertEqual(derived.mcp_path, "/burrow-mcp/mcp")
        self.assertEqual(derived.download_path, "/burrow-mcp/download")
        derived.server_close()

    def test_connection_reset_noise_is_suppressed(self) -> None:
        with patch(
            "burrow_mcp.http_server.sys.exc_info",
            return_value=(None, ConnectionResetError(), None),
        ):
            self.server.handle_error(None, None)
        with (
            patch(
                "burrow_mcp.http_server.sys.exc_info",
                return_value=(None, RuntimeError(), None),
            ),
            patch("socketserver.TCPServer.handle_error") as handle_error,
        ):
            self.server.handle_error(None, None)
        handle_error.assert_called_once()

    def test_download_service_expiry_and_prepare_failure(self) -> None:
        token = self.service._encode(
            {
                "surface": "spark",
                "path": "application_1_1/logs",
                "query": {},
                "filename": "logs",
                "expires": int(time.time()) - 1,
            }
        )
        with self.assertRaises(ValidationError):
            self.service.prepare(token)
        self.transport.error = HttpError(500, "bad", "url")
        link = self.service.make_url(
            {"surface": "spark", "path": "application_1_1/logs"},
            "https://public.example",
        )
        token = urlsplit(link["url"]).query.split("token=", 1)[1]
        with self.assertRaises(HttpError):
            self.service.prepare(token)

    def test_download_token_signature_and_payload_errors(self) -> None:
        with self.assertRaises(ValidationError):
            self.service.prepare("not-a-token")
        with self.assertRaises(ValidationError):
            self.service.prepare("payload.bad-signature")
        with self.assertRaises(ValidationError):
            self.service._decode(self.service._encode([]))

    def test_download_link_uses_request_host_when_public_url_is_absent(self) -> None:
        server = McpHttpServer(
            ("127.0.0.1", 0),
            FakeClient(),
            self.service,
        )
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            connection = http.client.HTTPConnection("127.0.0.1", server.server_port, timeout=5)
            connection.request(
                "POST",
                "/mcp",
                body=json.dumps(
                    {
                        "jsonrpc": "2.0",
                        "id": 10,
                        "method": "tools/call",
                        "params": {
                            "name": "burrow_download",
                            "arguments": {
                                "surface": "spark",
                                "path": "application_1_1/logs",
                            },
                        },
                    }
                ),
                headers={
                    "Content-Type": "application/json",
                    "X-Forwarded-Proto": "http",
                },
            )
            response = connection.getresponse()
            body = response.read()
            connection.close()
            result = json.loads(json.loads(body)["result"]["content"][0]["text"])
            self.assertIn(
                "http://127.0.0.1:{0}/download?token=".format(server.server_port),
                result["url"],
            )
        finally:
            server.shutdown()
            server.server_close()
            thread.join(2)

    def test_ttl_default(self) -> None:
        self.assertEqual(DEFAULT_DOWNLOAD_TTL_SECONDS, 300)

    def test_run_http_stops_on_keyboard_interrupt(self) -> None:
        class FakeServer:
            server_port = 9000

            def serve_forever(self):
                raise KeyboardInterrupt

            def server_close(self):
                pass

        with patch("burrow_mcp.http_server.McpHttpServer", return_value=FakeServer()):
            self.assertEqual(run_http(self.settings, self.client), 0)

    def test_run_http_returns_after_normal_shutdown(self) -> None:
        class FakeServer:
            server_port = 9000

            def serve_forever(self):
                return None

            def server_close(self):
                pass

        with patch("burrow_mcp.http_server.McpHttpServer", return_value=FakeServer()):
            self.assertEqual(run_http(self.settings, self.client), 0)
