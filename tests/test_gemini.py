from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from burrow_mcp import gemini
from burrow_mcp.errors import SettingsError


class GeminiTests(unittest.TestCase):
    def test_default_settings_file_uses_gemini_home(self) -> None:
        with patch.dict(os.environ, {"GEMINI_CLI_HOME": "/tmp/custom"}, clear=False):
            self.assertEqual(
                gemini.default_settings_file(),
                Path("/tmp/custom/.gemini/settings.json"),
            )
        with (
            patch.dict(os.environ, {}, clear=True),
            patch("burrow_mcp.gemini.Path.home", return_value=Path("/home/user")),
        ):
            self.assertEqual(
                gemini.default_settings_file(),
                Path("/home/user/.gemini/settings.json"),
            )

    def test_server_entry_uses_current_python(self) -> None:
        with patch(
            "burrow_mcp.gemini.default_config_file",
            return_value="/config/burrow.json",
        ):
            self.assertEqual(
                gemini.server_entry(),
                {
                    "command": sys.executable,
                    "args": [
                        "-m",
                        "burrow_mcp",
                        "serve",
                        "--config",
                        "/config/burrow.json",
                    ],
                },
            )

    def test_add_creates_file_and_preserves_settings(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / ".gemini" / "settings.json"
            path.parent.mkdir(parents=True)
            path.write_text(
                json.dumps(
                    {
                        "theme": "dark",
                        "mcpServers": {"other": {"command": "other"}},
                    }
                ),
                encoding="utf-8",
            )
            self.assertEqual(gemini.add_server(path), "added")
            data = json.loads(path.read_text(encoding="utf-8"))
            self.assertEqual(data["theme"], "dark")
            self.assertEqual(data["mcpServers"]["other"], {"command": "other"})
            self.assertEqual(data["mcpServers"]["burrow"], gemini.server_entry())
            if os.name == "posix":
                self.assertEqual(path.stat().st_mode & 0o777, 0o600)
                self.assertEqual(path.parent.stat().st_mode & 0o777, 0o700)

    def test_add_updates_existing_entry(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "settings.json"
            path.write_text(
                json.dumps({"mcpServers": {"burrow": {"command": "old"}}}),
                encoding="utf-8",
            )
            self.assertEqual(gemini.add_server(path), "updated")
            self.assertEqual(
                json.loads(path.read_text(encoding="utf-8"))["mcpServers"]["burrow"],
                gemini.server_entry(),
            )

    def test_add_treats_empty_file_as_empty_settings(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "settings.json"
            path.write_text("", encoding="utf-8")
            self.assertEqual(gemini.add_server(path), "added")
            self.assertIn("burrow", json.loads(path.read_text(encoding="utf-8"))["mcpServers"])

    def test_add_rejects_invalid_json(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "settings.json"
            path.write_text("{", encoding="utf-8")
            with self.assertRaises(SettingsError):
                gemini.add_server(path)

    def test_add_rejects_non_object_settings(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "settings.json"
            path.write_text("[]", encoding="utf-8")
            with self.assertRaises(SettingsError):
                gemini.add_server(path)

    def test_add_rejects_non_object_mcp_servers(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "settings.json"
            path.write_text('{"mcpServers": []}', encoding="utf-8")
            with self.assertRaises(SettingsError):
                gemini.add_server(path)

    def test_add_rejects_a_directory(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "settings.json"
            path.mkdir()
            with self.assertRaises(SettingsError):
                gemini.add_server(path)

    def test_add_skips_posix_chmod_on_windows(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "settings.json"
            with (
                patch("burrow_mcp.gemini.os.name", "nt"),
                patch("burrow_mcp.gemini.default_config_file", return_value="/config.json"),
            ):
                self.assertEqual(gemini.add_server(path), "added")
            self.assertIn("burrow", json.loads(path.read_text(encoding="utf-8"))["mcpServers"])

    def test_add_closes_the_descriptor_when_fdopen_fails(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "settings.json"
            with patch("burrow_mcp.gemini.os.fdopen", side_effect=OSError("bad")):
                with self.assertRaises(SettingsError):
                    gemini.add_server(path)

    def test_remove_treats_a_vanished_file_as_removed(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "settings.json"
            path.write_text(
                json.dumps({"mcpServers": {"burrow": {"command": "python"}}}),
                encoding="utf-8",
            )
            with patch("burrow_mcp.gemini.Path.unlink", side_effect=FileNotFoundError):
                self.assertEqual(gemini.remove_server(path), "removed_empty")

    def test_add_reports_a_write_failure(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "settings.json"
            with patch("burrow_mcp.gemini.tempfile.mkstemp", side_effect=OSError("bad")):
                with self.assertRaises(SettingsError):
                    gemini.add_server(path)

    def test_remove_keeps_other_servers_and_settings(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "settings.json"
            path.write_text(
                json.dumps(
                    {
                        "theme": "dark",
                        "mcpServers": {
                            "burrow": {"command": "python"},
                            "other": {"command": "other"},
                        },
                    }
                ),
                encoding="utf-8",
            )
            self.assertEqual(gemini.remove_server(path), "removed")
            data = json.loads(path.read_text(encoding="utf-8"))
            self.assertEqual(data["theme"], "dark")
            self.assertNotIn("burrow", data["mcpServers"])
            self.assertIn("other", data["mcpServers"])

    def test_remove_drops_an_empty_mcp_servers_key(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "settings.json"
            path.write_text(
                json.dumps(
                    {
                        "theme": "dark",
                        "mcpServers": {"burrow": {"command": "python"}},
                    }
                ),
                encoding="utf-8",
            )
            self.assertEqual(gemini.remove_server(path), "removed")
            data = json.loads(path.read_text(encoding="utf-8"))
            self.assertEqual(data, {"theme": "dark"})

    def test_remove_deletes_an_empty_settings_file(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "settings.json"
            path.write_text(
                json.dumps({"mcpServers": {"burrow": {"command": "python"}}}),
                encoding="utf-8",
            )
            self.assertEqual(gemini.remove_server(path), "removed_empty")
            self.assertFalse(path.exists())

    def test_remove_absent_file_does_nothing(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "settings.json"
            self.assertEqual(gemini.remove_server(path), "absent")
            self.assertFalse(path.exists())

    def test_remove_absent_entry_does_nothing(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "settings.json"
            path.write_text(
                json.dumps({"mcpServers": {"other": {"command": "other"}}}),
                encoding="utf-8",
            )
            before = path.read_text(encoding="utf-8")
            self.assertEqual(gemini.remove_server(path), "absent")
            self.assertEqual(path.read_text(encoding="utf-8"), before)

    def test_remove_rejects_invalid_json(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "settings.json"
            path.write_text("{", encoding="utf-8")
            with self.assertRaises(SettingsError):
                gemini.remove_server(path)

    def test_remove_reports_an_unlink_failure(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "settings.json"
            path.write_text(
                json.dumps({"mcpServers": {"burrow": {"command": "python"}}}),
                encoding="utf-8",
            )
            with patch("burrow_mcp.gemini.Path.unlink", side_effect=OSError("bad")):
                with self.assertRaises(SettingsError):
                    gemini.remove_server(path)

    def test_remove_extension_removes_directory_and_enablement_keys(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / ".gemini"
            settings = root / "settings.json"
            extension = root / "extensions" / "burrow"
            extension.mkdir(parents=True)
            (extension / "marker").write_text("x", encoding="utf-8")
            enablement = root / "extensions" / "extension-enablement.json"
            enablement.write_text(
                json.dumps(
                    {
                        "burrow": {"overrides": []},
                        "other": {"overrides": []},
                    }
                ),
                encoding="utf-8",
            )
            mcp_enablement = root / "mcp-server-enablement.json"
            mcp_enablement.write_text(json.dumps({"burrow": {"enabled": False}}), encoding="utf-8")
            legacy = root / "extensions" / "mcp-server-enablement.json"
            legacy.write_text(json.dumps({"burrow": {"enabled": False}}), encoding="utf-8")
            with patch("burrow_mcp.gemini.default_settings_file", return_value=settings):
                removed = gemini.remove_extension()
            self.assertFalse(extension.exists())
            self.assertFalse(mcp_enablement.exists())
            self.assertFalse(legacy.exists())
            self.assertEqual(
                json.loads(enablement.read_text(encoding="utf-8")),
                {"other": {"overrides": []}},
            )
            self.assertIn(str(extension), removed)
            self.assertIn(str(enablement), removed)
            self.assertIn(str(mcp_enablement), removed)
            self.assertIn(str(legacy), removed)

    def test_remove_extension_removes_a_symlink_without_the_target(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            target = root / "linked-extension"
            target.mkdir()
            settings = root / ".gemini" / "settings.json"
            extension = root / ".gemini" / "extensions" / "burrow"
            extension.parent.mkdir(parents=True)
            extension.symlink_to(target, target_is_directory=True)
            with patch("burrow_mcp.gemini.default_settings_file", return_value=settings):
                gemini.remove_extension()
            self.assertFalse(extension.exists())
            self.assertTrue(target.exists())

    def test_remove_extension_removes_a_file_path(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            settings = root / ".gemini" / "settings.json"
            extension = root / ".gemini" / "extensions" / "burrow"
            extension.parent.mkdir(parents=True)
            extension.write_text("not a directory", encoding="utf-8")
            with patch("burrow_mcp.gemini.default_settings_file", return_value=settings):
                gemini.remove_extension()
            self.assertFalse(extension.exists())

    def test_remove_extension_reports_a_rmtree_failure(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            settings = root / ".gemini" / "settings.json"
            extension = root / ".gemini" / "extensions" / "burrow"
            extension.mkdir(parents=True)
            with (
                patch("burrow_mcp.gemini.default_settings_file", return_value=settings),
                patch("burrow_mcp.gemini.shutil.rmtree", side_effect=OSError("bad")),
            ):
                with self.assertRaises(SettingsError):
                    gemini.remove_extension()

    def test_remove_extension_reports_a_symlink_unlink_failure(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            settings = root / ".gemini" / "settings.json"
            extension = root / ".gemini" / "extensions" / "burrow"
            extension.parent.mkdir(parents=True)
            extension.symlink_to(root / "missing", target_is_directory=True)
            with (
                patch("burrow_mcp.gemini.default_settings_file", return_value=settings),
                patch("burrow_mcp.gemini.Path.unlink", side_effect=OSError("bad")),
            ):
                with self.assertRaises(SettingsError):
                    gemini.remove_extension()

    def test_install_extension_copies_assets_and_writes_manifest(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / ".gemini"
            settings = root / "settings.json"
            enablement = root / "extensions" / "extension-enablement.json"
            enablement.parent.mkdir(parents=True)
            enablement.write_text(
                json.dumps({"burrow": {"overrides": []}, "other": {"overrides": []}}),
                encoding="utf-8",
            )
            mcp_enablement = root / "mcp-server-enablement.json"
            mcp_enablement.write_text(json.dumps({"burrow": {"enabled": False}}), encoding="utf-8")
            legacy = root / "extensions" / "mcp-server-enablement.json"
            legacy.write_text(json.dumps({"burrow": {"enabled": False}}), encoding="utf-8")
            with patch("burrow_mcp.gemini.default_settings_file", return_value=settings):
                installed = gemini.install_extension(settings, "/venv/bin/python", "9.9.9")
            self.assertEqual(installed, root / "extensions" / "burrow")
            manifest = json.loads((installed / "gemini-extension.json").read_text(encoding="utf-8"))
            self.assertEqual(manifest["name"], "burrow")
            self.assertEqual(manifest["version"], "9.9.9")
            self.assertEqual(
                manifest,
                {
                    "name": "burrow",
                    "version": "9.9.9",
                    "description": "Read-only Burrow, YARN, and Spark diagnostics.",
                    "contextFileName": "GEMINI.md",
                },
            )
            self.assertTrue((installed / "GEMINI.md").is_file())
            self.assertTrue((installed / "skills" / "burrow-triage" / "SKILL.md").is_file())
            self.assertTrue((installed / "skills" / "burrow-cluster-health" / "SKILL.md").is_file())
            self.assertTrue((installed / "commands" / "burrow" / "doctor.toml").is_file())
            self.assertTrue((installed / "policies" / "burrow.toml").is_file())
            hooks = json.loads((installed / "hooks" / "hooks.json").read_text(encoding="utf-8"))
            self.assertIn(
                "/venv/bin/python",
                hooks["hooks"]["SessionStart"][0]["hooks"][0]["command"],
            )
            self.assertEqual(hooks["hooks"]["BeforeTool"][0]["matcher"], "^mcp_burrow_")
            self.assertEqual(
                json.loads(enablement.read_text(encoding="utf-8")),
                {"other": {"overrides": []}},
            )
            self.assertFalse(mcp_enablement.exists())
            self.assertFalse(legacy.exists())

    def test_install_extension_replaces_an_existing_directory(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / ".gemini"
            settings = root / "settings.json"
            target = root / "extensions" / "burrow"
            target.mkdir(parents=True)
            (target / "stale.txt").write_text("old", encoding="utf-8")
            with patch("burrow_mcp.gemini.default_settings_file", return_value=settings):
                gemini.install_extension(settings, "/venv/bin/python", "9.9.9")
            self.assertFalse((target / "stale.txt").exists())
            self.assertTrue((target / "GEMINI.md").is_file())

    def test_install_extension_reports_missing_assets(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            settings = Path(directory) / ".gemini" / "settings.json"
            with patch("burrow_mcp.gemini.assets_dir", return_value=Path(directory) / "missing"):
                with self.assertRaises(SettingsError):
                    gemini.install_extension(settings, "/venv/bin/python", "9.9.9")

    def test_install_extension_reports_a_copy_failure(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            settings = Path(directory) / ".gemini" / "settings.json"
            with patch("burrow_mcp.gemini.shutil.copytree", side_effect=OSError("bad")):
                with self.assertRaises(SettingsError):
                    gemini.install_extension(settings, "/venv/bin/python", "9.9.9")

    def test_install_extension_ignores_invalid_enablement(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / ".gemini"
            settings = root / "settings.json"
            enablement = root / "extensions" / "extension-enablement.json"
            enablement.parent.mkdir(parents=True)
            enablement.write_text("{", encoding="utf-8")
            with patch("burrow_mcp.gemini.default_settings_file", return_value=settings):
                installed = gemini.install_extension(settings, "/venv/bin/python", "9.9.9")
            self.assertTrue((installed / "GEMINI.md").is_file())

    def test_remove_extension_ignores_invalid_enablement(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            settings = root / ".gemini" / "settings.json"
            enablement = root / ".gemini" / "extensions" / "extension-enablement.json"
            enablement.parent.mkdir(parents=True)
            enablement.write_text("{", encoding="utf-8")
            with patch("burrow_mcp.gemini.default_settings_file", return_value=settings):
                self.assertEqual(gemini.remove_extension(), [])


class GeminiHookExecutionTests(unittest.TestCase):
    def test_installed_hooks_run_under_the_gemini_shell(self) -> None:
        # Gemini CLI runs command hooks through PowerShell on Windows and bash
        # elsewhere. Execute the installed command the way it does, including
        # the PowerShell exit-code suffix, so a hook that only parses on paper
        # fails this test.
        with tempfile.TemporaryDirectory() as directory:
            settings = Path(directory) / ".gemini" / "settings.json"
            with patch("burrow_mcp.gemini.default_settings_file", return_value=settings):
                installed = gemini.install_extension(settings, sys.executable, "9.9.9")
            hooks = json.loads((installed / "hooks" / "hooks.json").read_text(encoding="utf-8"))
            for event in ("SessionStart", "BeforeTool"):
                command = hooks["hooks"][event][0]["hooks"][0]["command"]
                completed = subprocess.run(
                    gemini.hook_shell_argv(command),
                    input=json.dumps({"tool_name": "mcp_burrow_burrow_health"}),
                    capture_output=True,
                    text=True,
                )
                self.assertEqual(completed.returncode, 0, completed.stderr)
                self.assertIsInstance(json.loads(completed.stdout), dict)


class HookCommandTests(unittest.TestCase):
    def test_posix_command_calls_the_interpreter_directly(self) -> None:
        with (
            patch("burrow_mcp.gemini.os.name", "posix"),
            patch(
                "burrow_mcp.gemini.default_config_file",
                return_value="/config/burrow.json",
            ),
        ):
            self.assertEqual(
                gemini._hook_command("/venv/bin/python", "session-start"),
                '"/venv/bin/python" -m burrow_mcp.hooks session-start '
                '--config "/config/burrow.json"',
            )
            self.assertEqual(gemini.hook_shell_argv("echo hi"), ["bash", "-c", "echo hi"])

    def test_windows_command_uses_the_call_operator(self) -> None:
        with (
            patch("burrow_mcp.gemini.os.name", "nt"),
            patch(
                "burrow_mcp.gemini.default_config_file",
                return_value="/config/burrow.json",
            ),
        ):
            self.assertEqual(
                gemini._hook_command("C:\\venv\\python.exe", "before-tool"),
                '& "C:\\venv\\python.exe" -m burrow_mcp.hooks before-tool '
                '--config "/config/burrow.json"',
            )

    def test_windows_shell_prefers_powershell_from_comspec(self) -> None:
        with (
            patch("burrow_mcp.gemini.os.name", "nt"),
            patch.dict(
                os.environ,
                {"ComSpec": "C:\\Windows\\System32\\WindowsPowerShell\\v1.0\\powershell.exe"},
            ),
        ):
            argv = gemini.hook_shell_argv("cmd")
        self.assertEqual(
            argv[:4],
            [
                "C:\\Windows\\System32\\WindowsPowerShell\\v1.0\\powershell.exe",
                "-NoProfile",
                "-NonInteractive",
                "-Command",
            ],
        )
        self.assertEqual(argv[4], "cmd; if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }")

    def test_windows_shell_falls_back_to_pwsh_then_windows_powershell(self) -> None:
        with (
            patch("burrow_mcp.gemini.os.name", "nt"),
            patch.dict(os.environ, {"ComSpec": "C:\\Windows\\System32\\cmd.exe"}),
            patch("burrow_mcp.gemini.shutil.which", return_value="C:\\pwsh.exe"),
        ):
            self.assertEqual(gemini.hook_shell_argv("cmd")[0], "C:\\pwsh.exe")
        with (
            patch("burrow_mcp.gemini.os.name", "nt"),
            patch.dict(os.environ, {"ComSpec": "C:\\Windows\\System32\\cmd.exe"}),
            patch("burrow_mcp.gemini.shutil.which", return_value=None),
        ):
            self.assertEqual(gemini.hook_shell_argv("cmd")[0], "powershell.exe")


if __name__ == "__main__":
    unittest.main()
