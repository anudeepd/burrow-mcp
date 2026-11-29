from __future__ import annotations

import hashlib
import os
import re
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from burrow_mcp.errors import HttpError, TransportError
from burrow_mcp.settings import Settings
from burrow_mcp.transport import (
    CurlTransport,
    _curl_quote,
    _parse_header_file,
    _write_private_file,
    curl_version,
)


def settings(**values):
    base = {"BURROW_BASE_URL": "https://burrow.example.com"}
    base.update(values)
    return Settings.from_env(base)


def config_path(args):
    return Path(args[args.index("--config") + 1])


def config_paths(args):
    text = config_path(args).read_text(encoding="utf-8")
    result = {}
    for key in ("output", "dump-header"):
        match = re.search(r"^{0} = (.*)$".format(re.escape(key)), text, re.MULTILINE)
        if match:
            value = match.group(1).strip()[1:-1]
            value = value.replace("\\\\", "\\").replace('\\"', '"')
            result[key] = Path(value)
    return result


def write_response(args, status=200, headers=b"Content-Type: application/json\r\n", body=b"{}"):
    paths = config_paths(args)
    paths["dump-header"].write_bytes(
        b"HTTP/1.1 " + str(status).encode() + b" X\r\n" + headers + b"\r\n"
    )
    paths["output"].write_bytes(body)


class TransportHelperTests(unittest.TestCase):
    def test_curl_quote_and_header_parser(self) -> None:
        with self.assertRaises(TransportError):
            _curl_quote("a\x00b")
        self.assertEqual(_curl_quote('a\\b"c\r\n\t'), '"a\\\\b\\"c\\r\\n\\t"')
        status, headers = _parse_header_file(
            b"HTTP/1.1 200 OK\r\n"
            b"X-One: first\r\n"
            b"\tcontinued\r\n"
            b"X-One: second\r\n"
            b"BadLine\r\n"
            b": empty-name\r\n"
            b"\r\n"
            b"HTTP/2 404 Nope\r\n"
            b"X-Two: value\r\n"
        )
        self.assertEqual(status, 404)
        self.assertEqual(headers, {"x-two": "value"})
        status, headers = _parse_header_file(
            b"HTTP/1.1 nothing\r\n"
            b" leading-no-name\r\n"
            b"BadLine\r\n"
            b": empty-name\r\n"
            b"X: one\r\n"
            b"X: two\r\n"
        )
        self.assertIsNone(status)
        self.assertEqual(headers, {"x": "one, two"})

    def test_private_file_write_fallback_and_close(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "file"
            if hasattr(os, "fchmod"):
                with patch("burrow_mcp.transport.os.fchmod", side_effect=AttributeError):
                    _write_private_file(path, "value")
            else:
                _write_private_file(path, "value")
            self.assertEqual(path.read_text(), "value")
            another = Path(directory) / "another"
            if hasattr(os, "fchmod"):
                with patch("burrow_mcp.transport.os.fchmod", side_effect=OSError):
                    _write_private_file(another, "value")
            else:
                _write_private_file(another, "value")
            self.assertEqual(another.read_text(), "value")
            third = Path(directory) / "third"
            with patch("burrow_mcp.transport.os.fdopen", side_effect=OSError("bad")):
                with self.assertRaises(OSError):
                    _write_private_file(third, "value")

    def test_curl_version_success_and_errors(self) -> None:
        with patch(
            "burrow_mcp.transport.subprocess.run",
            return_value=subprocess.CompletedProcess([], 0, b"curl 8\nmore", b""),
        ):
            self.assertEqual(curl_version("/curl"), "curl 8")
        with patch(
            "burrow_mcp.transport.subprocess.run",
            return_value=subprocess.CompletedProcess([], 0, b"", b""),
        ):
            self.assertEqual(curl_version("/curl"), "curl (version unknown)")
        with patch(
            "burrow_mcp.transport.subprocess.run",
            return_value=subprocess.CompletedProcess([], 2, b"", b""),
        ):
            with self.assertRaises(TransportError):
                curl_version("/curl")
        with patch("burrow_mcp.transport.subprocess.run", side_effect=OSError("no")):
            with self.assertRaises(TransportError):
                curl_version("/curl")
        with patch(
            "burrow_mcp.transport.subprocess.run",
            side_effect=subprocess.TimeoutExpired("curl", 1),
        ):
            with self.assertRaises(TransportError):
                curl_version("/curl")
        with patch("burrow_mcp.transport.find_curl", return_value="/found/curl"):
            with patch(
                "burrow_mcp.transport.subprocess.run",
                return_value=subprocess.CompletedProcess([], 0, b"curl\n", b""),
            ):
                self.assertEqual(curl_version(), "curl")

    def test_config_branches(self) -> None:
        transport = CurlTransport(curl_path="/curl")
        basic = transport._config(
            settings(
                BURROW_PROXY_URL="http://proxy:8080",
                BURROW_PROXY_USERNAME="alice",
                BURROW_PROXY_AUTH="basic",
                BURROW_CA_BUNDLE="/ca.pem",
            ),
            "https://burrow/x",
            {"X-Test": "value"},
            "password",
            Path("headers"),
            Path("body"),
            max_time=2,
            max_filesize=10,
        )
        self.assertIn("proxy-basic", basic)
        self.assertIn("max-filesize", basic)
        self.assertIn("cacert", basic)
        ntlm = transport._config(
            settings(
                BURROW_PROXY_URL="http://proxy:8080",
                BURROW_PROXY_USERNAME="alice",
                BURROW_PROXY_AUTH="ntlm",
            ),
            "https://burrow/x",
            {},
            None,
            Path("headers"),
            Path("body"),
        )
        self.assertIn("proxy-ntlm", ntlm)
        self.assertNotIn("proxy-user", ntlm)
        none = transport._config(
            settings(BURROW_PROXY_URL="http://proxy:8080", BURROW_PROXY_AUTH="none"),
            "https://burrow/x",
            {},
            None,
            Path("headers"),
            Path("body"),
        )
        self.assertNotIn("proxy-ntlm", none)
        self.assertNotIn("proxy-basic", none)
        negotiate = transport._config(
            settings(
                BURROW_PROXY_URL="http://proxy:8080",
                BURROW_PROXY_USERNAME="alice",
                BURROW_PROXY_AUTH="negotiate",
            ),
            "https://burrow/x",
            {},
            "password",
            Path("headers"),
            Path("body"),
        )
        self.assertIn("proxy-negotiate", negotiate)
        with self.assertRaises(TransportError):
            transport._config(
                settings(),
                "https://burrow/x",
                {"X": "a\r\nb"},
                None,
                Path("headers"),
                Path("body"),
            )


class TransportRequestTests(unittest.TestCase):
    def setUp(self) -> None:
        self.transport = CurlTransport(curl_path="/curl")
        self.settings = settings()

    def test_request_success_and_missing_status(self) -> None:
        def success(args, **kwargs):
            write_response(args, body=b"hello")
            return subprocess.CompletedProcess(args, 0, b"", b"")

        with patch("burrow_mcp.transport.subprocess.run", side_effect=success):
            response = self.transport.request(self.settings, "https://burrow/x")
        self.assertEqual(response.body, b"hello")
        with patch(
            "burrow_mcp.transport.subprocess.run",
            return_value=subprocess.CompletedProcess([], 0, b"", b""),
        ):
            with self.assertRaises(TransportError):
                self.transport.request(self.settings, "https://burrow/x")

    def test_request_subprocess_exceptions(self) -> None:
        for error in (
            FileNotFoundError("missing"),
            subprocess.TimeoutExpired("curl", 1),
            OSError("bad"),
        ):
            with self.subTest(error=type(error).__name__):
                with patch("burrow_mcp.transport.subprocess.run", side_effect=error):
                    with self.assertRaises(TransportError):
                        self.transport.request(self.settings, "https://burrow/x")

    def test_request_error_response_variants(self) -> None:
        def status_200(args, **kwargs):
            write_response(args, status=200, body=b"body")
            return subprocess.CompletedProcess(args, 28, b"", b"")

        with patch("burrow_mcp.transport.subprocess.run", side_effect=status_200):
            response = self.transport.request(
                self.settings,
                "https://burrow/x",
                allow_timeout_body=True,
            )
        self.assertEqual(response.status, 200)
        with patch(
            "burrow_mcp.transport.subprocess.run",
            return_value=subprocess.CompletedProcess([], 7, b"", b""),
        ):
            with self.assertRaisesRegex(TransportError, "curl exited"):
                self.transport.request(self.settings, "https://burrow/x")
        with patch(
            "burrow_mcp.transport.subprocess.run",
            return_value=subprocess.CompletedProcess([], 7, b"", b"bad"),
        ):
            with self.assertRaises(TransportError):
                self.transport.request(self.settings, "https://burrow/x")

    def test_request_407_response(self) -> None:
        def proxy_denied(args, **kwargs):
            write_response(args, status=407, body=b"denied")
            return subprocess.CompletedProcess(args, 1, b"", b"")

        with patch("burrow_mcp.transport.subprocess.run", side_effect=proxy_denied):
            response = self.transport.request(self.settings, "https://burrow/x")
        self.assertEqual(response.status, 407)

    def test_post_request_sends_body_from_config(self) -> None:
        captured = {}

        def success(args, **kwargs):
            config = config_path(args).read_text(encoding="utf-8")
            captured["config"] = config
            write_response(args, body=b'{"ok":true}')
            return subprocess.CompletedProcess(args, 0, b"", b"")

        with patch("burrow_mcp.transport.subprocess.run", side_effect=success):
            response = self.transport.request(
                self.settings,
                "https://burrow/mcp",
                headers={"Content-Type": "application/json"},
                method="POST",
                body=b'{"jsonrpc":"2.0"}',
            )
        self.assertEqual(response.body, b'{"ok":true}')
        self.assertIn('request = "POST"', captured["config"])
        self.assertIn("data-binary =", captured["config"])


class TransportDownloadTests(unittest.TestCase):
    def setUp(self) -> None:
        self.transport = CurlTransport(curl_path="/curl")
        self.settings = settings()

    def _download(self, side_effect, destination):
        with patch("burrow_mcp.transport.subprocess.run", side_effect=side_effect):
            return self.transport.download(self.settings, "https://burrow/x", destination)

    def test_download_success_and_dir_modes(self) -> None:
        def success(args, **kwargs):
            write_response(args, headers=b"Content-Type: application/zip\r\n", body=b"data")
            return subprocess.CompletedProcess(args, 0, b"", b"")

        with tempfile.TemporaryDirectory() as directory:
            destination = Path(directory) / "nested" / "x.zip"
            result = self._download(success, destination)
            self.assertEqual(result.size, 4)
            self.assertEqual(result.sha256, hashlib.sha256(b"data").hexdigest())
            self.assertTrue(destination.exists())
            self.assertEqual(list(Path(directory).glob(".burrow-download-*")), [])

    def test_download_uses_proxy_environment(self) -> None:
        def success(args, **kwargs):
            write_response(args, body=b"data")
            return subprocess.CompletedProcess(args, 0, b"", b"")

        with tempfile.TemporaryDirectory() as directory:
            destination = Path(directory) / "x.zip"
            proxy = settings(
                BURROW_PROXY_URL="http://proxy:8080",
                BURROW_PROXY_USERNAME="alice",
                BURROW_PROXY_AUTH="basic",
            )
            with patch("burrow_mcp.transport.subprocess.run", side_effect=success) as run:
                self.assertEqual(
                    self.transport.download(proxy, "https://burrow/x", destination).size,
                    4,
                )
            self.assertEqual(run.call_args.kwargs["env"]["NO_PROXY"], "")

    def test_download_setup_failures(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            destination = Path(directory) / "nested" / "x.zip"
            with patch("burrow_mcp.transport.Path.mkdir", side_effect=OSError("bad")):
                with self.assertRaises(TransportError):
                    self.transport.download(self.settings, "https://burrow/x", destination)
            with patch("burrow_mcp.transport.tempfile.mkstemp", side_effect=OSError("bad")):
                with self.assertRaises(TransportError):
                    self.transport.download(self.settings, "https://burrow/x", destination)
            with patch("burrow_mcp.transport.os.chmod", side_effect=OSError("bad")):
                destination = Path(directory) / "other" / "x.zip"

                def success(args, **kwargs):
                    write_response(args, body=b"x")
                    return subprocess.CompletedProcess(args, 0, b"", b"")

                self.assertEqual(self._download(success, destination).size, 1)

    def test_download_config_failure_cleans_temp(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            destination = Path(directory) / "x.zip"
            with self.assertRaises(TransportError):
                self.transport.download(
                    self.settings,
                    "https://burrow/x",
                    destination,
                    headers={"X": "a\nb"},
                )
            self.assertEqual(list(Path(directory).iterdir()), [])

    def test_download_subprocess_exceptions(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            destination = Path(directory) / "x.zip"
            for error in (
                FileNotFoundError("missing"),
                subprocess.TimeoutExpired("curl", 1),
                OSError("bad"),
            ):
                with self.subTest(error=type(error).__name__):
                    with self.assertRaises(TransportError):
                        self._download(error, destination)
                    self.assertFalse(destination.exists())

    def test_download_http_and_curl_failures(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            destination = Path(directory) / "x.zip"

            def denied(args, **kwargs):
                write_response(args, status=407, body=b"denied")
                return subprocess.CompletedProcess(args, 1, b"", b"")

            with self.assertRaises(HttpError):
                self._download(denied, destination)

            def nonzero_with_body(args, **kwargs):
                write_response(args, status=200, body=b"curl-error")
                return subprocess.CompletedProcess(args, 7, b"", b"")

            with self.assertRaisesRegex(TransportError, "curl-error"):
                self._download(nonzero_with_body, destination)

            def nonzero_without_body(args, **kwargs):
                write_response(args, status=200, body=b"")
                return subprocess.CompletedProcess(args, 7, b"", b"")

            with self.assertRaisesRegex(TransportError, "curl exited"):
                self._download(nonzero_without_body, destination)

            def too_large(args, **kwargs):
                write_response(args, status=200, body=b"x")
                return subprocess.CompletedProcess(args, 63, b"", b"")

            with self.assertRaisesRegex(TransportError, "byte limit"):
                self._download(too_large, destination)

            def no_status(args, **kwargs):
                return subprocess.CompletedProcess(args, 0, b"", b"")

            with self.assertRaises(TransportError):
                self._download(no_status, destination)

            def not_found(args, **kwargs):
                write_response(args, status=404, body=b"missing")
                return subprocess.CompletedProcess(args, 0, b"", b"")

            with self.assertRaises(HttpError) as context:
                self._download(not_found, destination)
            self.assertEqual(context.exception.detail, "missing")

            def not_found_empty(args, **kwargs):
                write_response(args, status=404, body=b"")
                return subprocess.CompletedProcess(args, 0, b"", b"")

            with self.assertRaises(HttpError) as context:
                self._download(not_found_empty, destination)
            self.assertEqual(context.exception.detail, "Download failed.")

            def not_found_read_error(args, **kwargs):
                write_response(args, status=404, body=b"x")
                return subprocess.CompletedProcess(args, 0, b"", b"")

            with patch(
                "burrow_mcp.transport.Path.read_bytes",
                side_effect=[b"HTTP/1.1 404 Not Found\r\n\r\n", OSError("bad")],
            ):
                with self.assertRaises(HttpError) as context:
                    self._download(not_found_read_error, destination)
            self.assertEqual(context.exception.detail, "Download failed.")

    def test_download_read_and_finalize_errors(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            destination = Path(directory) / "x.zip"

            def success(args, **kwargs):
                write_response(args, body=b"x")
                return subprocess.CompletedProcess(args, 0, b"", b"")

            def failed_read(args, **kwargs):
                write_response(args, body=b"x")
                return subprocess.CompletedProcess(args, 7, b"", b"")

            with patch(
                "burrow_mcp.transport.Path.read_bytes",
                side_effect=[b"HTTP/1.1 200 OK\r\n\r\n", OSError("bad")],
            ):
                with self.assertRaisesRegex(TransportError, "curl exited"):
                    self._download(failed_read, destination)
            with patch("burrow_mcp.transport.os.replace", side_effect=OSError("bad")):
                with self.assertRaisesRegex(TransportError, "finalize"):
                    self._download(success, destination)
