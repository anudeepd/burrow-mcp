from __future__ import annotations

import importlib
import io
import json
import os
import runpy
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from burrow_mcp import cli
from burrow_mcp.doctor import _probe, _proxy_reachable, build_doctor_report, print_doctor_human
from burrow_mcp.errors import (
    BurrowMcpError,
    CredentialError,
    CredentialStoreError,
    HttpError,
    InvalidResponseError,
    SettingsError,
    TransportError,
    ValidationError,
)
from burrow_mcp.sanitize import sanitize_text
from burrow_mcp.server import McpServer, run_stdio
from burrow_mcp.settings import Settings, redact_url
from burrow_mcp.tools import (
    _validate_value,
    build_tool_registry,
    cap_tool_text,
    validate_arguments,
)


class SettingsEdgeTests(unittest.TestCase):
    def test_required_value_rejects_whitespace(self) -> None:
        with self.assertRaisesRegex(SettingsError, "required"):
            Settings.from_env({"BURROW_BASE_URL": "   "})

    def test_url_validation_rejects_each_invalid_shape(self) -> None:
        cases = (
            ("https://host:bad", "valid URL"),
            ("ftp://host", "http or https"),
            ("http:///path", "include a host"),
            ("https://user@host", "must not contain credentials"),
            ("https://host/path?x=1", "query or fragment"),
            ("https://host/path#fragment", "query or fragment"),
        )
        for value, message in cases:
            with self.subTest(value=value):
                with self.assertRaisesRegex(SettingsError, message):
                    Settings.from_env({"BURROW_BASE_URL": value})

    def test_positive_parsers_reject_invalid_and_nonpositive_values(self) -> None:
        for name, value, message in (
            ("BURROW_TIMEOUT_SECONDS", "nope", "number"),
            ("BURROW_TIMEOUT_SECONDS", "0", "greater than zero"),
            ("BURROW_MAX_LOG_BYTES", "nope", "integer"),
            ("BURROW_MAX_LOG_BYTES", "0", "greater than zero"),
            ("BURROW_MAX_DOWNLOAD_BYTES", "-2", "greater than zero"),
            ("BURROW_DOWNLOAD_TIMEOUT_SECONDS", "-1", "greater than zero"),
        ):
            with self.subTest(name=name, value=value):
                with self.assertRaisesRegex(SettingsError, message):
                    Settings.from_env({"BURROW_BASE_URL": "https://host", name: value})

    def test_auth_validation_and_header_controls(self) -> None:
        with self.assertRaisesRegex(SettingsError, "must be one of"):
            Settings.from_env({"BURROW_BASE_URL": "https://host", "BURROW_PROXY_AUTH": "digest"})
        with self.assertRaisesRegex(SettingsError, "required"):
            Settings.from_env(
                {
                    "BURROW_BASE_URL": "https://host",
                    "BURROW_PROXY_URL": "http://proxy:8080",
                    "BURROW_PROXY_AUTH": "ntlm",
                }
            )
        with self.assertRaisesRegex(SettingsError, "control characters"):
            Settings.from_env({"BURROW_BASE_URL": "https://host", "BURROW_AUTHORIZATION": "x\x00y"})

    def test_url_for_guard_and_redaction_paths(self) -> None:
        settings = Settings(base_url="https://host")
        with self.assertRaises(ValueError):
            settings.url_for("api/meta")
        self.assertIsNone(redact_url(None))
        self.assertEqual(redact_url(""), "")
        self.assertEqual(
            redact_url("https://[2001:db8::1]:8443/path?q=1"), "https://[2001:db8::1]:8443/path"
        )
        self.assertEqual(redact_url("https://[2001:db8::1]/path"), "https://[2001:db8::1]/path")
        self.assertEqual(redact_url("https://host:443/path"), "https://host:443/path")


class SanitizeAndErrorTests(unittest.TestCase):
    def test_sanitize_truncates_and_redacts(self) -> None:
        self.assertEqual(sanitize_text(b"a  b", ["a"]), "[redacted] b")
        self.assertTrue(sanitize_text("x" * 10, limit=4).endswith("..."))
        self.assertEqual(sanitize_text("https://user:pass@host/x"), "https://[redacted]@host/x")
        self.assertIn("proxy-user = [redacted]", sanitize_text("proxy-user = secret"))

    def test_http_error_json_omits_absent_path(self) -> None:
        self.assertNotIn("path", HttpError(500, "bad").as_json()["error"])
        self.assertEqual(HttpError(400, "bad", "/x").as_json()["error"]["path"], "/x")
        self.assertIn(
            "invalid_json",
            McpServer._tool_error_payload(InvalidResponseError(200, "bad"))["error"]["code"],
        )


class DoctorEdgeTests(unittest.TestCase):
    def _settings(self, **kwargs) -> Settings:
        return Settings(base_url="https://burrow", **kwargs)

    def test_proxy_reachability_branches(self) -> None:
        self.assertEqual(
            _proxy_reachable(self._settings()),
            {"configured": False, "reachable": None},
        )
        with patch("burrow_mcp.doctor.socket.create_connection") as connect:
            connection = connect.return_value
            result = _proxy_reachable(self._settings(proxy_url="http://proxy.example", timeout=30))
            self.assertTrue(result["reachable"])
            connection.close.assert_called_once()
        with patch("burrow_mcp.doctor.socket.create_connection", side_effect=OSError("down")):
            result = _proxy_reachable(
                self._settings(proxy_url="http://proxy.example:8080", authorization="Bearer secret")
            )
            self.assertFalse(result["reachable"])
            self.assertIn("down", result["error"])
        with patch("burrow_mcp.doctor.socket.create_connection") as connect:
            result = _proxy_reachable(self._settings(proxy_url="http://proxy.example"))
            self.assertTrue(result["reachable"])
            connect.assert_called_once_with(("proxy.example", 80), timeout=5.0)
        with patch("burrow_mcp.doctor.socket.create_connection") as connect:
            result = _proxy_reachable(self._settings(proxy_url="https://proxy.example"))
            self.assertTrue(result["reachable"])
            connect.assert_called_once_with(("proxy.example", 443), timeout=5.0)
        self.assertEqual(
            _proxy_reachable(self._settings(proxy_url="not-a-url"))["error"],
            "proxy URL has no host",
        )

    def test_probe_error_variants(self) -> None:
        self.assertEqual(_probe("ok", lambda: {"x": 1})["type"], "dict")
        http = _probe("http", lambda: (_ for _ in ()).throw(HttpError(502, "bad")))
        self.assertEqual(http["status"], 502)
        mcp = _probe("mcp", lambda: (_ for _ in ()).throw(BurrowMcpError("bad")))
        self.assertEqual(mcp["detail"], "bad")
        generic = _probe("generic", lambda: (_ for _ in ()).throw(ValueError("bad")))
        self.assertEqual(generic["detail"], "ValueError: bad")

    def test_report_handles_credentials_and_curl_failures(self) -> None:
        class Resolver:
            def resolve_with_source(self):
                raise CredentialStoreError("credential secret")

        class Client:
            def meta(self):
                return {}

            def list_apps(self, **kwargs):
                return {}

        settings = self._settings(
            proxy_url="http://proxy.example:8080",
            proxy_username="alice",
            proxy_auth="basic",
            authorization="Bearer auth-secret",
        )
        with tempfile.TemporaryDirectory() as directory:
            with (
                patch("burrow_mcp.doctor.CredentialResolver", return_value=Resolver()),
                patch("burrow_mcp.doctor.curl_version", side_effect=TransportError("no curl")),
                patch("burrow_mcp.doctor._proxy_reachable", return_value={"configured": True}),
            ):
                report = build_doctor_report(
                    settings,
                    Client(),
                    curl_path="/fake/curl",
                    gemini_settings=Path(directory) / "settings.json",
                )
        self.assertFalse(report["curl"]["ok"])
        self.assertEqual(report["config"]["proxy_password_error"], "credential secret")
        self.assertEqual(report["config"]["authorization"], "set")

    def test_report_no_proxy_uses_discovered_curl(self) -> None:
        class Client:
            def meta(self):
                return {}

            def list_apps(self, **kwargs):
                return {}

        with tempfile.TemporaryDirectory() as directory:
            with (
                patch("burrow_mcp.doctor.find_curl", return_value="/found/curl"),
                patch("burrow_mcp.doctor.curl_version", return_value="curl 8"),
                patch(
                    "burrow_mcp.doctor._proxy_reachable",
                    return_value={"configured": False},
                ),
            ):
                report = build_doctor_report(
                    self._settings(),
                    Client(),
                    gemini_settings=Path(directory) / "settings.json",
                )
        self.assertEqual(report["curl"]["path"], "/found/curl")
        self.assertTrue(report["curl"]["ok"])

    def test_human_report_all_branches(self) -> None:
        report = {
            "config": {"base_url": "https://burrow", "authorization": None},
            "curl": {"path": "/none", "ok": False, "error": "missing"},
            "proxy": {
                "configured": True,
                "address": "proxy:80",
                "reachable": False,
                "error": "down",
            },
            "gemini": {
                "settings_file": "/home/user/.gemini/settings.json",
                "configured": True,
                "ok": False,
                "server": {"ok": False, "detail": "server detail"},
                "extension": {"ok": False, "detail": "extension detail"},
                "hooks": [{"event": "SessionStart", "ok": False, "detail": "hook detail"}],
            },
            "probes": [{"label": "one", "ok": False, "detail": "failed"}],
            "ok": False,
        }
        output = io.StringIO()
        with redirect_stdout(output):
            print_doctor_human(report)
        text = output.getvalue()
        self.assertIn("error: missing", text)
        self.assertIn("reachable: no", text)
        self.assertIn("failed", text)
        self.assertIn("server detail", text)
        self.assertIn("extension detail", text)
        self.assertIn("hook detail", text)
        self.assertIn("result: failed", text)

        report = {
            "config": {"base_url": "https://burrow"},
            "curl": {"path": "/curl", "ok": True, "version": "curl 8"},
            "proxy": {"configured": False},
            "gemini": {
                "settings_file": "/home/user/.gemini/settings.json",
                "configured": False,
                "ok": True,
                "server": {"ok": True, "detail": "not configured"},
                "extension": {"installed": False, "ok": True, "detail": "not installed"},
                "hooks": [],
            },
            "probes": [{"label": "one", "ok": True}],
            "ok": True,
        }
        output = io.StringIO()
        with redirect_stdout(output):
            print_doctor_human(report)
        text = output.getvalue()
        self.assertIn("not configured", text)
        self.assertIn("version: curl 8", text)
        self.assertIn("result: ok", text)

        report = {
            "config": {"base_url": "https://burrow"},
            "curl": {"path": "/curl", "ok": True, "version": "curl 8"},
            "proxy": {"configured": True, "address": "proxy:80", "reachable": True},
            "gemini": {
                "settings_file": "/home/user/.gemini/settings.json",
                "configured": False,
                "ok": True,
                "server": {"ok": True, "detail": "not configured"},
                "extension": {"installed": False, "ok": True, "detail": "not installed"},
                "hooks": [],
            },
            "probes": [{"label": "one", "ok": True}],
            "ok": True,
        }
        output = io.StringIO()
        with redirect_stdout(output):
            print_doctor_human(report)
        self.assertIn("reachable: yes", output.getvalue())


class CliEdgeTests(unittest.TestCase):
    class Store:
        name = "test-store"

        def __init__(self, password="secret", error=None, removed=True) -> None:
            self.password = password
            self.error = error
            self.removed = removed

        def set(self, password):
            if self.error:
                raise self.error

        def get(self):
            if self.error:
                raise self.error
            return self.password

        def delete(self):
            if self.error:
                raise self.error
            return self.removed

    def test_store_selection_falls_back_when_native_is_unavailable(self) -> None:
        target = cli._target_from_env()
        fallback = object()
        with (
            patch(
                "burrow_mcp.cli.selected_store",
                side_effect=cli.CredentialStoreUnavailable("no"),
            ),
            patch("burrow_mcp.cli.FileCredentialStore", return_value=fallback),
        ):
            self.assertIs(cli._credential_store(target), fallback)

    def test_credentials_commands_success_and_store_failures(self) -> None:
        target = cli._target_from_env()
        with (
            patch("burrow_mcp.cli.getpass.getpass", return_value=""),
            redirect_stderr(io.StringIO()),
        ):
            self.assertEqual(cli._run_credentials_set(target), 1)

        store = self.Store()
        with (
            patch("burrow_mcp.cli.getpass.getpass", return_value="new"),
            patch("burrow_mcp.cli.native_store", return_value=store),
        ):
            self.assertEqual(cli._run_credentials_set(target), 0)

        with (
            patch("burrow_mcp.cli.getpass.getpass", return_value="new"),
            patch("burrow_mcp.cli.native_store", return_value=None),
            redirect_stderr(io.StringIO()),
        ):
            self.assertEqual(cli._run_credentials_set(target), 2)

        fallback = self.Store()
        with (
            patch("burrow_mcp.cli.getpass.getpass", return_value="new"),
            patch("burrow_mcp.cli.native_store", return_value=None),
            patch("burrow_mcp.cli.FileCredentialStore", return_value=fallback),
        ):
            self.assertEqual(cli._run_credentials_set(target, allow_plaintext=True), 0)

        failing = self.Store(error=CredentialStoreError("no"))
        with (
            patch("burrow_mcp.cli.getpass.getpass", return_value="new"),
            patch("burrow_mcp.cli.native_store", return_value=failing),
            redirect_stderr(io.StringIO()),
        ):
            self.assertEqual(cli._run_credentials_set(target), 1)

        with patch("burrow_mcp.cli._credential_store", return_value=store):
            self.assertEqual(cli._run_credentials_status(target), 0)
            self.assertEqual(cli._run_credentials_clear(target), 0)
        with patch("burrow_mcp.cli._credential_store", return_value=self.Store(password=None)):
            self.assertEqual(cli._run_credentials_status(target), 1)
        with patch("burrow_mcp.cli._credential_store", return_value=self.Store(removed=False)):
            self.assertEqual(cli._run_credentials_clear(target), 0)
        with (
            patch("burrow_mcp.cli._credential_store", return_value=failing),
            patch("burrow_mcp.cli.FileCredentialStore", return_value=fallback),
        ):
            self.assertEqual(cli._run_credentials_status(target), 0)
            self.assertEqual(cli._run_credentials_clear(target), 0)

    def test_doctor_and_serve_paths(self) -> None:
        settings = Settings(base_url="https://burrow")
        with patch("burrow_mcp.cli.build_doctor_report", return_value={"ok": True}):
            with patch("burrow_mcp.cli.doctor_json", return_value="{}") as output:
                self.assertEqual(cli._run_doctor(settings, True), 0)
                output.assert_called_once()
            with patch("burrow_mcp.cli.print_doctor_human") as output:
                self.assertEqual(cli._run_doctor(settings, False), 0)
                output.assert_called_once()
        with patch("burrow_mcp.cli.build_doctor_report", return_value={"ok": False}):
            with patch("burrow_mcp.cli.doctor_json", return_value="{}"):
                self.assertEqual(cli._run_doctor(settings, True), 1)
        with patch("burrow_mcp.cli.run_stdio", return_value=7):
            self.assertEqual(cli._run_serve(settings), 7)

    def test_main_dispatch_and_errors(self) -> None:
        with (
            patch("burrow_mcp.cli.Settings.load", return_value=Settings("https://burrow")),
            patch("burrow_mcp.cli._run_serve", return_value=0),
        ):
            self.assertEqual(cli.main([]), 0)
        with (
            patch("burrow_mcp.cli.Settings.load", side_effect=SettingsError("bad")),
            redirect_stderr(io.StringIO()),
        ):
            self.assertEqual(cli.main(["doctor"]), 2)
            self.assertEqual(cli.main(["serve", "--config", "/tmp/config.json"]), 2)
        with (
            patch(
                "burrow_mcp.cli.Settings.load",
                return_value=Settings("https://burrow"),
            ),
            patch("burrow_mcp.cli._run_doctor", return_value=0),
        ):
            self.assertEqual(cli.main(["doctor", "--json"]), 0)
        with (
            patch("burrow_mcp.cli.Settings.load", return_value=Settings("https://burrow")),
            patch("burrow_mcp.cli._run_serve", side_effect=BurrowMcpError("bad")),
        ):
            with redirect_stderr(io.StringIO()):
                self.assertEqual(cli.main(["serve"]), 1)
        with patch("burrow_mcp.cli._run_credentials_set", return_value=3):
            self.assertEqual(cli.main(["credentials", "set", "proxy"]), 3)
        with patch("burrow_mcp.cli._run_credentials_set", return_value=3) as run_set:
            self.assertEqual(
                cli.main(["credentials", "set", "proxy", "--allow-plaintext-fallback"]),
                3,
            )
            self.assertTrue(run_set.call_args.args[1])
        with patch("burrow_mcp.cli._run_credentials_status", return_value=3):
            self.assertEqual(cli.main(["credentials", "status", "proxy"]), 3)
        with patch("burrow_mcp.cli._run_credentials_clear", return_value=3):
            self.assertEqual(cli.main(["credentials", "clear", "proxy"]), 3)

    def test_serve_uses_an_explicit_config(self) -> None:
        with (
            patch(
                "burrow_mcp.cli.Settings.load",
                return_value=Settings("https://burrow"),
            ) as load,
            patch("burrow_mcp.cli._run_serve", return_value=0),
        ):
            self.assertEqual(cli.main(["serve", "--config", "/tmp/config.json"]), 0)
        self.assertEqual(load.call_args.args[0], os.environ)
        self.assertEqual(load.call_args.args[1], Path("/tmp/config.json"))

    def test_parser_errors_and_main_guard(self) -> None:
        importlib.import_module("burrow_mcp.__main__")
        with self.assertRaises(SystemExit):
            cli.main(["credentials"])
        parser = SimpleNamespace(
            parse_args=lambda argv: SimpleNamespace(
                command="mystery", json=False, credential_command=None
            ),
            error=lambda message: None,
        )
        with (
            patch("burrow_mcp.cli._build_parser", return_value=parser),
            patch("burrow_mcp.cli.Settings.load", return_value=Settings("https://burrow")),
        ):
            self.assertEqual(cli.main([]), 2)
        with patch(
            "burrow_mcp.cli._build_parser",
            return_value=SimpleNamespace(
                parse_args=lambda argv: SimpleNamespace(
                    command="credentials", json=False, credential_command=None
                ),
                error=lambda message: (_ for _ in ()).throw(SystemExit(2)),
            ),
        ):
            with self.assertRaises(SystemExit):
                cli.main([])
        with (
            patch("sys.argv", ["burrow-mcp"]),
            patch("burrow_mcp.cli.Settings.load", return_value=Settings("https://burrow")),
            patch("burrow_mcp.server.run_stdio", return_value=0),
        ):
            with self.assertRaises(SystemExit) as context:
                runpy.run_module("burrow_mcp.cli", run_name="__main__")
            self.assertEqual(context.exception.code, 0)
        with patch("burrow_mcp.cli.main", return_value=5):
            with self.assertRaises(SystemExit) as context:
                runpy.run_module("burrow_mcp.__main__", run_name="__main__")
            self.assertEqual(context.exception.code, 5)


class ServerAndToolsEdgeTests(unittest.TestCase):
    class Registry:
        def list(self):
            return ()

        def call(self, name, arguments):
            if name == "http":
                raise HttpError(500, "bad", "/x")
            if name == "invalid":
                raise InvalidResponseError(200, "bad")
            if name == "validation":
                raise ValidationError("bad")
            if name == "credential":
                raise CredentialError("bad")
            if name == "transport":
                raise TransportError("bad")
            raise RuntimeError("boom")

    def test_server_error_payload_variants(self) -> None:
        server = McpServer(self.Registry())
        for name, code in (
            ("http", "http_500"),
            ("invalid", "invalid_json"),
            ("validation", "invalid_argument"),
            ("credential", "credential_error"),
            ("transport", "transport_error"),
            ("other", "internal_error"),
        ):
            result = server._tool_result(1, {"name": name, "arguments": {}})
            payload = json.loads(result["result"]["content"][0]["text"])
            self.assertEqual(payload["error"]["code"], code)

    def test_server_protocol_edge_paths(self) -> None:
        server = McpServer(self.Registry())
        missing_name = server._tool_result(1, {"arguments": {}})
        self.assertEqual(
            json.loads(missing_name["result"]["content"][0]["text"])["error"]["code"],
            "invalid_argument",
        )
        invalid_arguments = server._tool_result(1, {"name": "validation", "arguments": []})
        self.assertEqual(
            json.loads(invalid_arguments["result"]["content"][0]["text"])["error"]["code"],
            "invalid_argument",
        )
        self.assertEqual(server.handle_message([])["error"]["code"], -32600)
        self.assertEqual(
            server.handle_message({"jsonrpc": "2.0", "id": 1, "method": "x", "params": 1})["error"][
                "code"
            ],
            -32602,
        )
        self.assertIsNone(server.handle_message({"jsonrpc": "2.0", "method": "x", "params": 1}))
        self.assertEqual(
            server.handle_message({"jsonrpc": "2.0", "id": 1, "method": 1})["error"]["code"],
            -32600,
        )
        self.assertIsNone(server.handle_message({"jsonrpc": "2.0", "method": 1}))
        self.assertIsNone(server.handle_message({"jsonrpc": "2.0", "method": "exit"}))
        self.assertIsNone(server.handle_line(""))
        self.assertEqual(
            json.loads(
                server.handle_line(json.dumps({"jsonrpc": "2.0", "id": 2, "method": "nope"}))
            )["error"]["code"],
            -32601,
        )
        self.assertEqual(
            server.handle_message({"jsonrpc": "2.0", "id": 1, "method": "shutdown"})["result"], None
        )

    def test_run_stops_on_exit_notification_and_stdio_handles_pipes(self) -> None:
        server = McpServer(self.Registry())
        output = io.StringIO()
        self.assertEqual(
            server.run(
                io.StringIO(
                    '{"jsonrpc":"2.0","method":"exit"}\n{"jsonrpc":"2.0","id":2,"method":"ping"}\n'
                ),
                output,
            ),
            0,
        )
        self.assertEqual(output.getvalue(), "")
        with patch("burrow_mcp.server.McpServer.run", return_value=4):
            self.assertEqual(run_stdio(self.Registry()), 4)
        with patch("burrow_mcp.server.McpServer.run", side_effect=BrokenPipeError):
            self.assertEqual(run_stdio(self.Registry()), 0)

    def test_tool_argument_type_validation(self) -> None:
        valid = (
            ({"type": "string"}, "x"),
            ({"type": "integer"}, 1),
            ({"type": "number"}, 1.5),
            ({"type": "boolean"}, True),
            ({"type": "object"}, {}),
            ({"type": "array"}, []),
            ({"type": "integer", "minimum": 2}, 2),
            ({"type": "integer", "maximum": 2}, 2),
        )
        for schema, value in valid:
            with self.subTest(schema=schema, value=value):
                validate_arguments(
                    {"properties": {"x": schema}, "additionalProperties": False},
                    {"x": value},
                )
        cases = (
            ({"type": "string"}, 1),
            ({"type": "integer"}, True),
            ({"type": "integer", "minimum": 2}, 1),
            ({"type": "integer", "maximum": 2}, 3),
            ({"type": "number"}, "x"),
            ({"type": "number"}, True),
            ({"type": "boolean"}, 1),
            ({"type": "object"}, []),
            ({"type": "array"}, {}),
        )
        for schema, value in cases:
            with self.subTest(schema=schema, value=value):
                with self.assertRaises(ValidationError):
                    validate_arguments(
                        {"properties": {"x": schema}, "additionalProperties": False},
                        {"x": value},
                    )
        with self.assertRaises(ValidationError):
            validate_arguments({"properties": {}}, [])
        with self.assertRaises(ValidationError):
            validate_arguments({"properties": {}, "additionalProperties": False}, {"a": 1, "b": 2})
        with self.assertRaises(ValidationError):
            validate_arguments({"properties": {}, "required": ["x"]}, {})
        with self.assertRaises(ValidationError):
            build_tool_registry(object()).call("missing", {})

    def test_tool_text_caps_cover_fit_and_wrapper_paths(self) -> None:
        fitted = cap_tool_text({"text": "x" * 300000})
        self.assertTrue(json.loads(fitted)["textTruncated"])
        wrapped = cap_tool_text("x" * 300000)
        self.assertTrue(json.loads(wrapped)["truncated"])
        oversized = cap_tool_text({"text": "x", "headers": {"x": "y" * 300000}})
        self.assertTrue(json.loads(oversized)["truncated"])
        non_text = cap_tool_text({"text": 1, "headers": {"x": "y" * 300000}})
        self.assertTrue(json.loads(non_text)["truncated"])
        _validate_value([], {"type": "array"}, "x")
        _validate_value("x", {"type": "unknown"}, "x")
