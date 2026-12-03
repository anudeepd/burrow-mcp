from __future__ import annotations

import io
import json
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from typing import Optional
from unittest.mock import patch

from burrow_mcp import cli
from burrow_mcp.errors import CredentialStoreError, SettingsError


class FakeStore:
    name = "test-store"

    def __init__(self, error: Optional[Exception] = None) -> None:
        self.error = error
        self.passwords = []

    def set(self, password: str) -> None:
        if self.error is not None:
            raise self.error
        self.passwords.append(password)


class SetupTests(unittest.TestCase):
    def setUp(self) -> None:
        self.gemini_dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.gemini_dir.cleanup)
        self.gemini_path = Path(self.gemini_dir.name) / ".gemini" / "settings.json"
        self.gemini_patch = patch(
            "burrow_mcp.cli.default_gemini_settings_file",
            return_value=self.gemini_path,
        )
        self.gemini_patch.start()
        self.addCleanup(self.gemini_patch.stop)

    def test_interactive_setup_with_basic_proxy(self) -> None:
        store = FakeStore()
        with tempfile.TemporaryDirectory() as directory:
            config_path = Path(directory) / "config.json"
            with (
                patch("burrow_mcp.cli.default_config_file", return_value=config_path),
                patch("burrow_mcp.gemini.default_config_file", return_value=config_path),
                patch("burrow_mcp.cli.native_store", return_value=store),
                patch(
                    "builtins.input",
                    side_effect=["https://burrow", "http://proxy:8080", "alice", ""],
                ),
                patch("burrow_mcp.cli.getpass.getpass", return_value="secret"),
                redirect_stdout(io.StringIO()) as output,
            ):
                args = cli._build_parser().parse_args(["setup"])
                self.assertEqual(cli._run_setup(args), 0)
            self.assertEqual(store.passwords, ["secret"])
            self.assertEqual(
                json.loads(config_path.read_text(encoding="utf-8")),
                {
                    "base_url": "https://burrow",
                    "proxy_auth": "basic",
                    "proxy_url": "http://proxy:8080",
                    "proxy_username": "alice",
                },
            )
            self.assertIn("Configuration saved", output.getvalue())
            self.assertIn("Gemini CLI MCP server added", output.getvalue())
            self.assertIn("Gemini extension installed", output.getvalue())
            gemini = json.loads(self.gemini_path.read_text(encoding="utf-8"))
            self.assertEqual(
                gemini["mcpServers"]["burrow"],
                {
                    "command": sys.executable,
                    "args": [
                        "-m",
                        "burrow_mcp",
                        "serve",
                        "--config",
                        str(config_path),
                    ],
                },
            )
            extension = self.gemini_path.parent / "extensions" / "burrow"
            self.assertTrue((extension / "skills" / "burrow-triage" / "SKILL.md").is_file())
            self.assertTrue((extension / "commands" / "burrow" / "doctor.toml").is_file())
            self.assertTrue((extension / "GEMINI.md").is_file())
            manifest = json.loads((extension / "gemini-extension.json").read_text(encoding="utf-8"))
            self.assertNotIn("mcpServers", manifest)

    def test_setup_preserves_other_gemini_settings(self) -> None:
        self.gemini_path.parent.mkdir(parents=True)
        self.gemini_path.write_text(
            json.dumps(
                {
                    "theme": "dark",
                    "mcpServers": {"other": {"command": "other"}},
                }
            ),
            encoding="utf-8",
        )
        with tempfile.TemporaryDirectory() as directory:
            config_path = Path(directory) / "config.json"
            with (
                patch("burrow_mcp.cli.default_config_file", return_value=config_path),
                patch("burrow_mcp.cli.native_store", side_effect=AssertionError),
                patch("builtins.input", side_effect=AssertionError("prompt")),
                patch("burrow_mcp.cli.getpass.getpass", side_effect=AssertionError),
            ):
                args = cli._build_parser().parse_args(
                    ["setup", "--base-url", "https://burrow", "--proxy-url", ""]
                )
                self.assertEqual(cli._run_setup(args), 0)
        gemini = json.loads(self.gemini_path.read_text(encoding="utf-8"))
        self.assertEqual(gemini["theme"], "dark")
        self.assertEqual(gemini["mcpServers"]["other"], {"command": "other"})
        self.assertEqual(gemini["mcpServers"]["burrow"]["command"], sys.executable)

    def test_setup_no_gemini_skips_settings(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            config_path = Path(directory) / "config.json"
            with (
                patch("burrow_mcp.cli.default_config_file", return_value=config_path),
                patch("burrow_mcp.cli.native_store", side_effect=AssertionError),
                patch("builtins.input", side_effect=AssertionError("prompt")),
                patch("burrow_mcp.cli.getpass.getpass", side_effect=AssertionError),
            ):
                args = cli._build_parser().parse_args(
                    [
                        "setup",
                        "--base-url",
                        "https://burrow",
                        "--proxy-url",
                        "",
                        "--no-gemini",
                    ]
                )
                self.assertEqual(cli._run_setup(args), 0)
        self.assertFalse(self.gemini_path.exists())
        self.assertFalse((self.gemini_path.parent / "extensions" / "burrow").exists())

    def test_extension_install_failure_returns_one(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            config_path = Path(directory) / "config.json"
            errors = io.StringIO()
            with (
                patch("burrow_mcp.cli.default_config_file", return_value=config_path),
                patch("burrow_mcp.cli.native_store", side_effect=AssertionError),
                patch("builtins.input", side_effect=AssertionError("prompt")),
                patch("burrow_mcp.cli.getpass.getpass", side_effect=AssertionError),
                patch(
                    "burrow_mcp.cli.install_extension",
                    side_effect=SettingsError("bad extension"),
                ),
                redirect_stderr(errors),
            ):
                args = cli._build_parser().parse_args(
                    ["setup", "--base-url", "https://burrow", "--proxy-url", ""]
                )
                self.assertEqual(cli._run_setup(args), 1)
            self.assertIn("bad extension", errors.getvalue())

    def test_invalid_gemini_settings_return_one(self) -> None:
        self.gemini_path.parent.mkdir(parents=True)
        self.gemini_path.write_text("{", encoding="utf-8")
        with tempfile.TemporaryDirectory() as directory:
            config_path = Path(directory) / "config.json"
            errors = io.StringIO()
            with (
                patch("burrow_mcp.cli.default_config_file", return_value=config_path),
                patch("burrow_mcp.cli.native_store", side_effect=AssertionError),
                patch("builtins.input", side_effect=AssertionError("prompt")),
                patch("burrow_mcp.cli.getpass.getpass", side_effect=AssertionError),
                redirect_stderr(errors),
            ):
                args = cli._build_parser().parse_args(
                    ["setup", "--base-url", "https://burrow", "--proxy-url", ""]
                )
                self.assertEqual(cli._run_setup(args), 1)
            self.assertTrue(config_path.exists())
            self.assertIn("not valid JSON", errors.getvalue())

    def test_flags_skip_prompts_and_store_ntlm_password(self) -> None:
        store = FakeStore()
        with tempfile.TemporaryDirectory() as directory:
            config_path = Path(directory) / "config.json"
            with (
                patch("burrow_mcp.cli.default_config_file", return_value=config_path),
                patch("burrow_mcp.cli.native_store", return_value=store),
                patch("builtins.input", side_effect=AssertionError("prompt")),
                patch("burrow_mcp.cli.getpass.getpass", return_value="secret"),
            ):
                args = cli._build_parser().parse_args(
                    [
                        "setup",
                        "--base-url",
                        "https://burrow",
                        "--proxy-url",
                        "http://proxy:8080",
                        "--proxy-username",
                        "alice",
                        "--proxy-auth",
                        "ntlm",
                        "--ca-bundle",
                        "/tmp/ca.pem",
                    ]
                )
                self.assertEqual(cli._run_setup(args), 0)
            self.assertEqual(store.passwords, ["secret"])
            self.assertEqual(
                json.loads(config_path.read_text(encoding="utf-8"))["ca_bundle"],
                "/tmp/ca.pem",
            )

    def test_no_proxy_skips_auth_and_password(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            config_path = Path(directory) / "config.json"
            with (
                patch("burrow_mcp.cli.default_config_file", return_value=config_path),
                patch("burrow_mcp.cli.native_store", side_effect=AssertionError("store")),
                patch("builtins.input", side_effect=AssertionError("prompt")),
                patch("burrow_mcp.cli.getpass.getpass", side_effect=AssertionError("password")),
            ):
                args = cli._build_parser().parse_args(
                    ["setup", "--base-url", "https://burrow", "--proxy-url", ""]
                )
                self.assertEqual(cli._run_setup(args), 0)
            self.assertEqual(
                json.loads(config_path.read_text(encoding="utf-8")),
                {"base_url": "https://burrow", "proxy_auth": "none"},
            )

    def test_interactive_no_proxy_asks_for_base_and_proxy_only(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            config_path = Path(directory) / "config.json"
            with (
                patch("burrow_mcp.cli.default_config_file", return_value=config_path),
                patch("burrow_mcp.cli.native_store", side_effect=AssertionError("store")),
                patch("builtins.input", side_effect=["https://burrow", ""]),
                patch("burrow_mcp.cli.getpass.getpass", side_effect=AssertionError("password")),
            ):
                args = cli._build_parser().parse_args(["setup"])
                self.assertEqual(cli._run_setup(args), 0)
            self.assertEqual(
                json.loads(config_path.read_text(encoding="utf-8"))["proxy_auth"],
                "none",
            )

    def test_negotiate_skips_password(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            config_path = Path(directory) / "config.json"
            with (
                patch("burrow_mcp.cli.default_config_file", return_value=config_path),
                patch("burrow_mcp.cli.native_store", side_effect=AssertionError("store")),
                patch("builtins.input", side_effect=AssertionError("prompt")),
                patch("burrow_mcp.cli.getpass.getpass", side_effect=AssertionError("password")),
            ):
                args = cli._build_parser().parse_args(
                    [
                        "setup",
                        "--base-url",
                        "https://burrow",
                        "--proxy-url",
                        "http://proxy:8080",
                        "--proxy-username",
                        "alice",
                        "--proxy-auth",
                        "negotiate",
                    ]
                )
                self.assertEqual(cli._run_setup(args), 0)

    def test_empty_base_url_is_rejected(self) -> None:
        with patch("builtins.input", return_value=""):
            args = cli._build_parser().parse_args(["setup"])
            with redirect_stderr(io.StringIO()):
                self.assertEqual(cli._run_setup(args), 2)

    def test_invalid_base_url_is_rejected(self) -> None:
        with redirect_stderr(io.StringIO()):
            args = cli._build_parser().parse_args(
                ["setup", "--base-url", "ftp://burrow", "--proxy-url", ""]
            )
            self.assertEqual(cli._run_setup(args), 2)

    def test_missing_native_store_is_rejected_without_fallback(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            config_path = Path(directory) / "config.json"
            with (
                patch("burrow_mcp.cli.default_config_file", return_value=config_path),
                patch("burrow_mcp.cli.native_store", return_value=None),
                patch("burrow_mcp.cli.getpass.getpass", return_value="secret"),
                redirect_stderr(io.StringIO()) as output,
            ):
                args = cli._build_parser().parse_args(
                    [
                        "setup",
                        "--base-url",
                        "https://burrow",
                        "--proxy-url",
                        "http://proxy:8080",
                        "--proxy-username",
                        "alice",
                        "--proxy-auth",
                        "basic",
                    ]
                )
                self.assertEqual(cli._run_setup(args), 2)
            self.assertIn("no encrypted credential store", output.getvalue())
            self.assertFalse(config_path.exists())

    def test_plaintext_fallback_uses_file_store(self) -> None:
        store = FakeStore()
        with tempfile.TemporaryDirectory() as directory:
            config_path = Path(directory) / "config.json"
            with (
                patch("burrow_mcp.cli.default_config_file", return_value=config_path),
                patch("burrow_mcp.cli.native_store", return_value=None),
                patch("burrow_mcp.cli.FileCredentialStore", return_value=store),
                patch("burrow_mcp.cli.getpass.getpass", return_value="secret"),
            ):
                args = cli._build_parser().parse_args(
                    [
                        "setup",
                        "--base-url",
                        "https://burrow",
                        "--proxy-url",
                        "http://proxy:8080",
                        "--proxy-username",
                        "alice",
                        "--proxy-auth",
                        "basic",
                        "--allow-plaintext-fallback",
                    ]
                )
                self.assertEqual(cli._run_setup(args), 0)
            self.assertEqual(store.passwords, ["secret"])

    def test_empty_password_is_rejected(self) -> None:
        with (
            patch("burrow_mcp.cli.getpass.getpass", return_value=""),
            redirect_stderr(io.StringIO()),
        ):
            args = cli._build_parser().parse_args(
                [
                    "setup",
                    "--base-url",
                    "https://burrow",
                    "--proxy-url",
                    "http://proxy:8080",
                    "--proxy-username",
                    "alice",
                    "--proxy-auth",
                    "basic",
                ]
            )
            self.assertEqual(cli._run_setup(args), 1)

    def test_native_store_failure_is_reported(self) -> None:
        store = FakeStore(CredentialStoreError("nope"))
        with tempfile.TemporaryDirectory() as directory:
            config_path = Path(directory) / "config.json"
            with (
                patch("burrow_mcp.cli.default_config_file", return_value=config_path),
                patch("burrow_mcp.cli.native_store", return_value=store),
                patch("burrow_mcp.cli.getpass.getpass", return_value="secret"),
                redirect_stderr(io.StringIO()),
            ):
                args = cli._build_parser().parse_args(
                    [
                        "setup",
                        "--base-url",
                        "https://burrow",
                        "--proxy-url",
                        "http://proxy:8080",
                        "--proxy-username",
                        "alice",
                        "--proxy-auth",
                        "basic",
                    ]
                )
                self.assertEqual(cli._run_setup(args), 1)
            self.assertFalse(config_path.exists())

    def test_config_write_failure_is_reported(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            config_path = Path(directory) / "config.json"
            with (
                patch("burrow_mcp.cli.default_config_file", return_value=config_path),
                patch("burrow_mcp.cli.native_store", return_value=None),
                patch("burrow_mcp.cli.write_config_file", side_effect=SettingsError("nope")),
                redirect_stderr(io.StringIO()),
            ):
                args = cli._build_parser().parse_args(
                    ["setup", "--base-url", "https://burrow", "--proxy-url", ""]
                )
                self.assertEqual(cli._run_setup(args), 1)

    def test_main_dispatches_setup(self) -> None:
        with patch("burrow_mcp.cli._run_setup", return_value=4):
            self.assertEqual(cli.main(["setup"]), 4)

    def test_ask_strips_input_and_uses_default(self) -> None:
        with patch("builtins.input", return_value="  value  "):
            self.assertEqual(cli._ask("Prompt"), "value")
        with patch("builtins.input", return_value=""):
            self.assertEqual(cli._ask("Prompt", "fallback"), "fallback")
        with patch("builtins.input", return_value=""):
            self.assertEqual(cli._ask("Prompt"), "")


if __name__ == "__main__":
    unittest.main()
