from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from burrow_mcp.client import (
    BurrowClient,
    _unique_download_path,
    _validate_hint,
    _validate_node,
    _validate_surface_path,
)
from burrow_mcp.errors import (
    PROXY_AUTH_FAILED_MESSAGE,
    HttpError,
    InvalidResponseError,
    ValidationError,
)
from burrow_mcp.settings import Settings
from burrow_mcp.transport import DownloadResponse, HttpResponse


class FakeTransport:
    def __init__(self, responses=None, downloads=None) -> None:
        self.responses = list(responses or [])
        self.downloads = list(downloads or [])
        self.requests = []
        self.download_calls = []

    def request(self, settings, url, **kwargs):
        self.requests.append((url, kwargs))
        if not self.responses:
            raise AssertionError("unexpected request")
        response = self.responses.pop(0)
        if isinstance(response, Exception):
            raise response
        return response

    def download(self, settings, url, destination, **kwargs):
        self.download_calls.append((url, destination, kwargs))
        if not self.downloads:
            raise AssertionError("unexpected download")
        response = self.downloads.pop(0)
        if isinstance(response, Exception):
            raise response
        return response


def settings(**overrides):
    values = {"BURROW_BASE_URL": "https://burrow.example.com"}
    values.update(overrides)
    return Settings.from_env(values)


def json_response(value, status=200, headers=None):
    return HttpResponse(
        status, {"content-type": "application/json", **(headers or {})}, json.dumps(value).encode()
    )


class ClientValidationTests(unittest.TestCase):
    def setUp(self) -> None:
        self.transport = FakeTransport([json_response({"ok": True})] * 20)
        self.client = BurrowClient(
            settings(), transport=self.transport, password_provider=lambda: None
        )

    def test_list_apps_optional_filters_and_argument_checks(self) -> None:
        self.assertEqual(self.client.list_apps(), {"ok": True})
        for kwargs in (
            {"limit": True},
            {"limit": "2"},
            {"offset": True},
            {"offset": "0"},
            {"offset": -1},
        ):
            with self.subTest(kwargs=kwargs):
                with self.assertRaises(ValidationError):
                    self.client.list_apps(**kwargs)
        for key in ("states", "user", "queue", "name"):
            with self.subTest(key=key):
                with self.assertRaises(ValidationError):
                    self.client.list_apps(**{key: ""})
                with self.assertRaises(ValidationError):
                    self.client.list_apps(**{key: 1})
                with self.assertRaises(ValidationError):
                    self.client.list_apps(**{key: "x" * 513})
                with self.assertRaises(ValidationError):
                    self.client.list_apps(**{key: "line\nbreak"})

    def test_log_hints_and_range_validation(self) -> None:
        self.assertEqual(_validate_hint(None, "x"), None)
        self.assertEqual(_validate_node(None), None)
        self.assertEqual(self.client.list_log_files("container_1"), {"ok": True})
        self.assertEqual(
            self.client.list_log_files(
                "container_1", node="node:8042", user="alice", app="application_1"
            ),
            {"ok": True},
        )
        result = self.client.read_log(
            "container_1",
            "stdout",
            node="node:8042",
            user="alice",
            app="application_1",
            tail=10,
        )
        self.assertEqual(result.status, 200)
        self.assertEqual(result.text, '{"ok": true}')
        for kwargs in (
            {"tail": True},
            {"tail": 0},
            {"tail": 1024 * 1024 + 1},
            {"offset": True, "length": 1},
            {"offset": -1, "length": 1},
            {"offset": 0, "length": True},
            {"offset": 0, "length": 0},
            {"offset": 0, "length": 1024 * 1024 + 1},
        ):
            with self.subTest(kwargs=kwargs):
                with self.assertRaises(ValidationError):
                    self.client.read_log("container_1", "stdout", **kwargs)
        with self.assertRaises(ValidationError):
            self.client.list_log_files("container_1", node="bad node")
        with self.assertRaises(ValidationError):
            self.client.list_log_files("container_1", user="a\nb")
        with self.assertRaises(ValidationError):
            self.client.list_log_files("container_1", app="bad/app")

    def test_surface_validation_and_query_handling(self) -> None:
        class EmptyAfterSlash(str):
            def startswith(self, prefix):
                return False

            def endswith(self, suffix):
                return True

            def rstrip(self, chars=None):
                return ""

        with self.assertRaises(ValidationError):
            _validate_surface_path("yarn", EmptyAfterSlash("x/"))
        for surface, path in (
            ("missing", "x"),
            ("yarn", ""),
            ("yarn", 1),
            ("yarn", "x" * 2049),
            ("yarn", "/x"),
            ("yarn", "foo/."),
            ("yarn", "foo/.."),
            ("yarn", "foo//bar"),
            ("yarn", "foo bar"),
        ):
            with self.subTest(surface=surface, path=path):
                with self.assertRaises(ValidationError):
                    self.client.surface_get(surface, path)
        self.assertEqual(self.client.surface_get("yarn", "metrics/")["json"], {"ok": True})
        self.assertEqual(
            self.client.surface_get(
                "yarn",
                "metrics",
                {"flag": True, "other": False, "number": 1.5, "text": "x"},
            )["json"],
            {"ok": True},
        )
        for query in (
            [],
            {"bad key": 1},
            {"x": object()},
            {"x": "line\nbreak"},
            {"x": "y" * 1001},
        ):
            with self.subTest(query=query):
                with self.assertRaises(ValidationError):
                    self.client.surface_get("yarn", "metrics", query)
        self.assertEqual(self.client.surface_get("yarn", "metrics", {})["json"], {"ok": True})

    def test_download_name_and_events_validation(self) -> None:
        for filename in ("../x", "", ".", "..", "x" * 201):
            with self.subTest(filename=filename):
                with self.assertRaises(ValidationError):
                    self.client.download_surface("yarn", "metrics", filename=filename)
        for topics in ([], ["x"] * 65):
            with self.subTest(topics=len(topics)):
                with self.assertRaises(ValidationError):
                    self.client.events(topics)
        for timeout in (0, -1, 31):
            with self.subTest(timeout=timeout):
                with self.assertRaises(ValidationError):
                    self.client.events(["x"], timeout_seconds=timeout)
        for count in (True, "1", 0, 201):
            with self.subTest(count=count):
                with self.assertRaises(ValidationError):
                    self.client.events(["x"], max_events=count)
        for topics in ([1], [""], ["x" * 2001], ["a\nb"]):
            with self.subTest(topics=topics):
                with self.assertRaises(ValidationError):
                    self.client.events(topics)

    def test_unique_path_exhaustion(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            with patch("pathlib.Path.exists", return_value=True):
                with self.assertRaisesRegex(ValidationError, "unique download"):
                    _unique_download_path(Path(directory), "x.bin")


class ClientBehaviorTests(unittest.TestCase):
    def test_invalid_json_and_binary_surface_shapes(self) -> None:
        invalid = HttpResponse(200, {"content-type": "application/json"}, b"{")
        client = BurrowClient(
            settings(), transport=FakeTransport([invalid]), password_provider=lambda: None
        )
        with self.assertRaises(InvalidResponseError):
            client.meta()
        client = BurrowClient(
            settings(),
            transport=FakeTransport([invalid]),
            password_provider=lambda: None,
        )
        with self.assertRaises(InvalidResponseError):
            client.surface_get("yarn", "metrics")

        binary = HttpResponse(200, {"content-type": "application/octet-stream"}, b"\xff\xfe")
        client = BurrowClient(
            settings(), transport=FakeTransport([binary]), password_provider=lambda: None
        )
        result = client.surface_get("yarn", "metrics")
        self.assertTrue(result["binary"])
        self.assertIn("base64", result)

        large = HttpResponse(200, {"content-type": "application/pdf"}, b"x" * 100001)
        client = BurrowClient(
            settings(), transport=FakeTransport([large]), password_provider=lambda: None
        )
        self.assertIn("note", client.surface_get("yarn", "metrics"))

    def test_text_and_json_fallbacks_and_binary_decode(self) -> None:
        text_json = HttpResponse(200, {"content-type": "text/plain"}, b'{"ok": true}')
        client = BurrowClient(
            settings(), transport=FakeTransport([text_json]), password_provider=lambda: None
        )
        self.assertEqual(client.surface_get("yarn", "metrics")["json"], {"ok": True})
        invalid_text_json = HttpResponse(200, {"content-type": "text/plain"}, b"{")
        client = BurrowClient(
            settings(), transport=FakeTransport([invalid_text_json]), password_provider=lambda: None
        )
        self.assertEqual(client.surface_get("yarn", "metrics")["text"], "{")
        plain = HttpResponse(200, {"content-type": "text/plain", "x-burrow-log-size": "2"}, b"hi")
        client = BurrowClient(
            settings(), transport=FakeTransport([plain]), password_provider=lambda: None
        )
        result = client.surface_get("yarn", "metrics")
        self.assertEqual(result["text"], "hi")
        self.assertEqual(result["headers"]["x-burrow-log-size"], "2")
        invalid_utf8 = HttpResponse(200, {}, b"\xff")
        client = BurrowClient(
            settings(),
            transport=FakeTransport([invalid_utf8]),
            password_provider=lambda: None,
        )
        self.assertTrue(client.surface_get("yarn", "metrics")["binary"])

    def test_health_and_request_with_empty_params(self) -> None:
        transport = FakeTransport([HttpResponse(200, {}, b"ok"), HttpResponse(200, {}, b"ok")])
        client = BurrowClient(settings(), transport=transport, password_provider=lambda: None)
        self.assertEqual(client.health(), {"status": 200, "text": "ok"})
        self.assertEqual(client._request("/api/meta", {"unused": None}).status, 200)

    def test_request_url_posts_body_with_extra_headers(self) -> None:
        transport = FakeTransport([HttpResponse(200, {}, b"ok")])
        client = BurrowClient(
            settings(),
            transport=transport,
            password_provider=lambda: None,
        )
        response = client._request_url(
            "http://mcp.example/mcp",
            method="POST",
            body=b"{}",
            extra_headers={"Content-Type": "application/json"},
        )
        self.assertEqual(response.status, 200)
        self.assertEqual(transport.requests[-1][1]["method"], "POST")
        self.assertEqual(transport.requests[-1][1]["body"], b"{}")
        self.assertEqual(
            transport.requests[-1][1]["headers"],
            {"Content-Type": "application/json"},
        )

    def test_download_success_query_and_retry(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            transport = FakeTransport(
                downloads=[
                    HttpError(407, "retry", "https://burrow/api"),
                    DownloadResponse(
                        200,
                        Path(directory) / "x.zip",
                        3,
                        "abc",
                        {"content-type": "application/zip"},
                    ),
                ]
            )
            client = BurrowClient(
                settings(
                    BURROW_PROXY_URL="http://proxy:8080",
                    BURROW_PROXY_USERNAME="alice",
                    BURROW_PROXY_AUTH="basic",
                    BURROW_DOWNLOAD_DIR=directory,
                ),
                transport=transport,
                password_provider=lambda: "secret",
            )
            result = client.download_surface("yarn", "metrics", {"x": 1})
        self.assertEqual(result["size"], 3)
        self.assertEqual(len(transport.download_calls), 2)
        self.assertIn("?x=1", transport.download_calls[1][0])

    def test_download_non_407_and_nonbasic_retry(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            transport = FakeTransport(downloads=[HttpError(500, "bad", "url")])
            client = BurrowClient(
                settings(BURROW_DOWNLOAD_DIR=directory),
                transport=transport,
                password_provider=lambda: None,
            )
            with self.assertRaises(HttpError):
                client.download_surface("yarn", "metrics")
            transport = FakeTransport(
                downloads=[
                    HttpError(407, "retry", "url"),
                    DownloadResponse(200, Path(directory) / "x", 1, "abc", {}),
                ]
            )
            client = BurrowClient(
                settings(
                    BURROW_PROXY_URL="http://proxy:8080",
                    BURROW_PROXY_AUTH="negotiate",
                    BURROW_DOWNLOAD_DIR=directory,
                ),
                transport=transport,
                password_provider=lambda: None,
            )
            self.assertEqual(client.download_surface("yarn", "metrics")["size"], 1)

    def test_proxy_password_resolution_paths(self) -> None:
        settings_with_proxy = settings(
            BURROW_PROXY_URL="http://proxy:8080",
            BURROW_PROXY_USERNAME="alice",
            BURROW_PROXY_AUTH="basic",
        )
        client = BurrowClient(
            settings_with_proxy,
            transport=FakeTransport([HttpResponse(200, {}, b"ok")]),
            credential_resolver=SimpleResolver(),
        )
        self.assertEqual(client._proxy_password(), "resolved")
        client = BurrowClient(
            settings_with_proxy, transport=FakeTransport(), password_provider=lambda: None
        )
        with self.assertRaisesRegex(Exception, "No proxy password"):
            client._proxy_password()

    def test_407_negotiate_and_no_retry(self) -> None:
        transport = FakeTransport([HttpResponse(407, {}, b"denied"), HttpResponse(200, {}, b"ok")])
        client = BurrowClient(
            settings(
                BURROW_PROXY_URL="http://proxy:8080",
                BURROW_PROXY_AUTH="negotiate",
            ),
            transport=transport,
            password_provider=lambda: None,
        )
        self.assertEqual(client._request_url("https://burrow/api").status, 200)
        self.assertEqual(len(transport.requests), 2)
        transport = FakeTransport([HttpResponse(407, {}, b"")])
        client = BurrowClient(settings(), transport=transport, password_provider=lambda: None)
        with self.assertRaises(HttpError) as context:
            client._request_url("https://burrow/api")
        self.assertEqual(context.exception.detail, PROXY_AUTH_FAILED_MESSAGE)

    def test_events_success_and_request_config(self) -> None:
        transport = FakeTransport(
            [HttpResponse(200, {"content-type": "text/event-stream"}, b"one\n\ntwo\r\n\r\n")]
        )
        client = BurrowClient(settings(), transport=transport, password_provider=lambda: None)
        result = client.events(["yarn/metrics"], timeout_seconds=1, max_events=1)
        self.assertEqual(result["events"], ["one"])
        self.assertTrue(result["truncated"])
        self.assertEqual(transport.requests[0][1]["max_time"], 1)
        self.assertTrue(transport.requests[0][1]["allow_timeout_body"])


class SimpleResolver:
    def resolve(self):
        return "resolved"
