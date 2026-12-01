from __future__ import annotations

import io
import json
import os
import tempfile
import unittest
from argparse import Namespace
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from typing import Optional
from unittest.mock import patch

from burrow_mcp import cli
from burrow_mcp.errors import CredentialStoreError, SettingsError


class FakeStore:
    name = "test-store"

    def __init__(self, removed: bool = True, error: Optional[Exception] = None) -> None:
        self.removed = removed
        self.error = error
        self.deleted = 0

    def delete(self) -> bool:
        self.deleted += 1
        if self.error is not None:
            raise self.error
        return self.removed


def write_fallback(path: Path, service: str = "burrow-mcp") -> None:
    path.write_text(
        json.dumps({"service": service, "account": "proxy", "password": "secret"}),
        encoding="utf-8",
    )
    if os.name == "posix":
        os.chmod(path, 0o600)


class UninstallTests(unittest.TestCase):
    def setUp(self) -> None:
        self.gemini_dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.gemini_dir.cleanup)
        self.gemini_path = Path(self.gemini_dir.name) / ".gemini" / "settings.json"
        for target in (
            "burrow_mcp.cli.default_gemini_settings_file",
            "burrow_mcp.gemini.default_settings_file",
        ):
            patcher = patch(target, return_value=self.gemini_path)
            patcher.start()
            self.addCleanup(patcher.stop)

    def write_gemini(self, data) -> None:
        self.gemini_path.parent.mkdir(parents=True, exist_ok=True)
        self.gemini_path.write_text(json.dumps(data), encoding="utf-8")

    def run_uninstall(self, root: Path, dry_run: bool, store):
        config_path = root / "config.json"
        fallback_path = root / "credentials.json"
        output = io.StringIO()
        errors = io.StringIO()
        with (
            patch("burrow_mcp.cli.default_config_file", return_value=config_path),
            patch("burrow_mcp.cli.default_credential_file", return_value=fallback_path),
            patch("burrow_mcp.cli.default_config_dir", return_value=root),
            patch("burrow_mcp.cli.native_store", return_value=store),
            redirect_stdout(output),
            redirect_stderr(errors),
        ):
            code = cli._run_uninstall(Namespace(dry_run=dry_run))
        return code, output.getvalue(), errors.getvalue(), config_path, fallback_path

    def test_removes_config_native_and_fallback(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            config_path = root / "config.json"
            fallback_path = root / "credentials.json"
            config_path.write_text("{}", encoding="utf-8")
            write_fallback(fallback_path)
            self.write_gemini(
                {
                    "theme": "dark",
                    "mcpServers": {
                        "burrow": {"command": "old"},
                        "other": {"command": "other"},
                    },
                }
            )
            extension = self.gemini_path.parent / "extensions" / "burrow"
            extension.mkdir(parents=True)
            (extension / "marker").write_text("x", encoding="utf-8")
            enablement = self.gemini_path.parent / "extensions" / "extension-enablement.json"
            enablement.write_text(
                json.dumps({"burrow": {"overrides": []}, "other": {"overrides": []}}),
                encoding="utf-8",
            )
            store = FakeStore()
            code, output, errors, config_path, fallback_path = self.run_uninstall(
                root, dry_run=False, store=store
            )
            self.assertEqual(code, 0)
            self.assertEqual(errors, "")
            self.assertFalse(config_path.exists())
            self.assertFalse(fallback_path.exists())
            self.assertEqual(store.deleted, 1)
            self.assertIn("Removed configuration", output)
            self.assertIn("Removed proxy credential from test-store", output)
            self.assertIn("Removed fallback credential file", output)
            self.assertIn("Removed Burrow MCP server", output)
            self.assertIn("Removed legacy Gemini extension state", output)
            gemini = json.loads(self.gemini_path.read_text(encoding="utf-8"))
            self.assertEqual(gemini["theme"], "dark")
            self.assertEqual(gemini["mcpServers"], {"other": {"command": "other"}})
            self.assertFalse(extension.exists())
            self.assertEqual(
                json.loads(enablement.read_text(encoding="utf-8")),
                {"other": {"overrides": []}},
            )

    def test_removes_an_empty_gemini_settings_file(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            self.write_gemini({"mcpServers": {"burrow": {"command": "old"}}})
            code, output, errors, _, _ = self.run_uninstall(root, dry_run=False, store=None)
            self.assertEqual(code, 0)
            self.assertEqual(errors, "")
            self.assertFalse(self.gemini_path.exists())
            self.assertIn("empty settings file", output)

    def test_invalid_gemini_settings_return_one(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            self.gemini_path.parent.mkdir(parents=True)
            self.gemini_path.write_text("{", encoding="utf-8")
            code, _, errors, _, _ = self.run_uninstall(root, dry_run=False, store=None)
            self.assertEqual(code, 1)
            self.assertIn("not valid JSON", errors)

    def test_dry_run_changes_nothing(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            config_path = root / "config.json"
            fallback_path = root / "credentials.json"
            config_path.write_text("{}", encoding="utf-8")
            write_fallback(fallback_path)
            self.write_gemini({"mcpServers": {"burrow": {"command": "old"}}})
            extension = self.gemini_path.parent / "extensions" / "burrow"
            extension.mkdir(parents=True)
            store = FakeStore()
            code, output, _, config_path, fallback_path = self.run_uninstall(
                root, dry_run=True, store=store
            )
            self.assertEqual(code, 0)
            self.assertTrue(config_path.exists())
            self.assertTrue(fallback_path.exists())
            self.assertTrue(self.gemini_path.exists())
            self.assertTrue(extension.exists())
            self.assertEqual(store.deleted, 0)
            self.assertIn("Would remove configuration", output)
            self.assertIn("Would remove proxy credential from test-store", output)
            self.assertIn("Would remove fallback credential file", output)
            self.assertIn("Would remove Burrow MCP server", output)
            self.assertIn("Would remove legacy Gemini extension", output)
            self.assertIn("Dry run", output)

    def test_extension_cleanup_failure_returns_one(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            with patch(
                "burrow_mcp.cli.remove_extension",
                side_effect=SettingsError("cannot remove extension"),
            ):
                code, _, errors, _, _ = self.run_uninstall(root, dry_run=False, store=None)
            self.assertEqual(code, 1)
            self.assertIn("cannot remove extension", errors)

    def test_prints_the_posix_venv_removal_command(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            with (
                patch("burrow_mcp.cli.sys.prefix", "/tmp/venv with space"),
                patch("burrow_mcp.cli.sys.base_prefix", "/usr"),
                patch("burrow_mcp.cli.os.name", "posix"),
            ):
                code, output, _, _, _ = self.run_uninstall(root, dry_run=False, store=None)
            self.assertEqual(code, 0)
            self.assertIn(
                "To remove the Python environment, run: rm -rf '/tmp/venv with space'",
                output,
            )

    def test_prints_the_windows_venv_removal_command(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            with (
                patch("burrow_mcp.cli.sys.prefix", "C:\\venv with space"),
                patch("burrow_mcp.cli.sys.base_prefix", "C:\\Python"),
                patch("burrow_mcp.cli.os.name", "nt"),
            ):
                code, output, _, _, _ = self.run_uninstall(root, dry_run=False, store=None)
            self.assertEqual(code, 0)
            self.assertIn(
                'To remove the Python environment, run: Remove-Item -Recurse -Force "C:\\venv with space"',
                output,
            )

    def test_omits_the_venv_command_outside_a_venv(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            with (
                patch("burrow_mcp.cli.sys.prefix", "/usr"),
                patch("burrow_mcp.cli.sys.base_prefix", "/usr"),
            ):
                code, output, _, _, _ = self.run_uninstall(root, dry_run=False, store=None)
            self.assertEqual(code, 0)
            self.assertNotIn("To remove the Python environment", output)

    def test_dry_run_without_gemini_state(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            code, output, _, _, _ = self.run_uninstall(root, dry_run=True, store=None)
            self.assertEqual(code, 0)
            self.assertIn("No Gemini settings file", output)
            self.assertNotIn("Would remove legacy Gemini extension", output)

    def test_missing_paths_and_native_store(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            code, output, errors, _, _ = self.run_uninstall(root, dry_run=False, store=None)
            self.assertEqual(code, 0)
            self.assertEqual(errors, "")
            self.assertIn("No configuration file", output)
            self.assertIn("No native credential store", output)
            self.assertIn("No fallback credential file", output)

    def test_native_store_without_credential(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            store = FakeStore(removed=False)
            code, output, _, _, _ = self.run_uninstall(root, dry_run=False, store=store)
            self.assertEqual(code, 0)
            self.assertIn("No proxy credential in test-store", output)

    def test_fallback_for_another_target_is_kept(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            fallback_path = root / "credentials.json"
            write_fallback(fallback_path, service="another-service")
            code, output, _, _, fallback_path = self.run_uninstall(root, dry_run=False, store=None)
            self.assertEqual(code, 0)
            self.assertTrue(fallback_path.exists())
            self.assertIn("belongs to another target", output)

    def test_removal_failures_return_one(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            config_path = root / "config.json"
            config_path.mkdir()
            fallback_path = root / "credentials.json"
            fallback_path.write_text("{}", encoding="utf-8")
            store = FakeStore(error=CredentialStoreError("native failed"))
            with patch(
                "burrow_mcp.cli.FileCredentialStore.delete",
                side_effect=CredentialStoreError("fallback failed"),
            ):
                code, _, errors, _, _ = self.run_uninstall(root, dry_run=False, store=store)
            self.assertEqual(code, 1)
            self.assertIn("cannot remove", errors)
            self.assertIn("native failed", errors)
            self.assertIn("fallback failed", errors)

    def test_main_dispatches_uninstall_without_loading_settings(self) -> None:
        with patch("burrow_mcp.cli._run_uninstall", return_value=0) as run:
            self.assertEqual(cli.main(["uninstall", "--dry-run"]), 0)
        run.assert_called_once()


if __name__ == "__main__":
    unittest.main()
