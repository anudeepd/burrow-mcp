from __future__ import annotations

import io
import json
import os
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from burrow_mcp import __version__, gemini
from burrow_mcp.doctor import (
    _event_command,
    _extension_check,
    _extension_enabled_for_path,
    _extension_enablement,
    _extension_path,
    _folder_trust,
    _gemini_report,
    _hooks_check,
    _is_subpath,
    _leading_trailing_slash,
    _mcp_server_enablement,
    _missing_assets,
    _normalized_path,
    _run_json_hook,
    _server_check,
    _trusted_level_for_path,
    build_doctor_report,
    doctor_json,
    print_doctor_human,
)
from burrow_mcp.errors import HttpError
from burrow_mcp.settings import Settings, default_config_file
from burrow_mcp.tools import build_tool_registry


class FakeBurrow:
    def __init__(self, fail_meta=False) -> None:
        self.fail_meta = fail_meta

    def meta(self):
        if self.fail_meta:
            raise HttpError(502, "upstream unavailable", "/api/meta")
        return {"name": "burrow"}

    def list_apps(self, limit=100, offset=0, **kwargs):
        return {"apps": {"app": []}, "limit": limit}


class DoctorTests(unittest.TestCase):
    def _settings(self) -> Settings:
        return Settings.from_env(
            {
                "BURROW_BASE_URL": "https://burrow.example.com",
                "BURROW_PROXY_URL": "http://proxy.example.com:8080",
                "BURROW_PROXY_USERNAME": "alice",
                "BURROW_PROXY_PASSWORD": "doctor-secret",
                "BURROW_AUTHORIZATION": "Bearer site-secret",
            }
        )

    def test_report_redacts_secrets_and_passes_valid_probes(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            gemini_settings = Path(directory) / "settings.json"
            with (
                patch("burrow_mcp.doctor.curl_version", return_value="curl 8.0"),
                patch(
                    "burrow_mcp.doctor._proxy_reachable",
                    return_value={"configured": True, "reachable": True},
                ),
            ):
                report = build_doctor_report(
                    self._settings(), FakeBurrow(), gemini_settings=gemini_settings
                )
        text = doctor_json(report)
        self.assertTrue(report["ok"])
        self.assertNotIn("doctor-secret", text)
        self.assertNotIn("site-secret", text)
        self.assertEqual(json.loads(text)["config"]["authorization"], "set")

    def test_http_probe_failure_sets_not_ok(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            gemini_settings = Path(directory) / "settings.json"
            with (
                patch("burrow_mcp.doctor.curl_version", return_value="curl 8.0"),
                patch(
                    "burrow_mcp.doctor._proxy_reachable",
                    return_value={"configured": True, "reachable": True},
                ),
            ):
                report = build_doctor_report(
                    self._settings(),
                    FakeBurrow(fail_meta=True),
                    gemini_settings=gemini_settings,
                )
        self.assertFalse(report["ok"])
        self.assertFalse(report["probes"][0]["ok"])
        self.assertTrue(report["gemini"]["ok"])


class GeminiDoctorTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)
        self.settings = self.root / "settings.json"
        self.settings.write_text(
            json.dumps({"security": {"folderTrust": {"enabled": False}}}),
            encoding="utf-8",
        )

    def _install(self, version: str = __version__) -> Path:
        gemini.add_server(self.settings)
        return gemini.install_extension(self.settings, sys.executable, version)

    def _report(self) -> dict:
        with (
            patch.dict(
                os.environ,
                {
                    "BURROW_BASE_URL": "http://127.0.0.1:9",
                    "BURROW_PROXY_AUTH": "none",
                    "BURROW_PROXY_URL": "",
                },
                clear=False,
            ),
            patch("burrow_mcp.doctor.curl_version", return_value="curl 8"),
            patch(
                "burrow_mcp.doctor._proxy_reachable",
                return_value={"configured": False},
            ),
        ):
            return build_doctor_report(
                Settings.from_env({"BURROW_BASE_URL": "https://burrow.example.com"}),
                FakeBurrow(),
                gemini_settings=self.settings,
            )

    def test_working_extension_passes_all_checks(self) -> None:
        installed = self._install()
        report = self._report()
        gemini_report = report["gemini"]
        self.assertTrue(report["ok"])
        self.assertTrue(gemini_report["configured"])
        self.assertTrue(gemini_report["server"]["ok"])
        self.assertEqual(gemini_report["server"]["command"], sys.executable)
        self.assertEqual(
            gemini_report["server"]["tools"],
            len(build_tool_registry(None).list()),
        )
        self.assertEqual(gemini_report["extension_path"], str(installed))
        self.assertTrue(gemini_report["extension"]["ok"])
        self.assertEqual(
            [hook["event"] for hook in gemini_report["hooks"]],
            ["SessionStart", "BeforeTool"],
        )
        self.assertTrue(all(hook["ok"] for hook in gemini_report["hooks"]))

    def test_not_configured_does_not_fail_the_report(self) -> None:
        report = self._report()
        gemini_report = report["gemini"]
        self.assertTrue(report["ok"])
        self.assertFalse(gemini_report["configured"])
        self.assertTrue(gemini_report["ok"])
        self.assertEqual(gemini_report["hooks"], [])
        self.assertEqual(gemini_report["server"]["detail"], "not configured")
        self.assertEqual(gemini_report["extension"]["detail"], "not installed")

    def test_invalid_settings_file_fails_the_gemini_check(self) -> None:
        self.settings.write_text("{", encoding="utf-8")
        report = self._report()
        self.assertFalse(report["ok"])
        self.assertTrue(report["gemini"]["configured"])
        self.assertFalse(report["gemini"]["ok"])
        self.assertIn("not valid JSON", report["gemini"]["detail"])

    def test_malformed_mcp_servers_fails_the_gemini_check(self) -> None:
        self.settings.write_text(json.dumps({"mcpServers": "bad"}), encoding="utf-8")
        report = self._report()
        self.assertFalse(report["ok"])
        self.assertTrue(report["gemini"]["configured"])
        self.assertFalse(report["gemini"]["server"]["ok"])

    def test_gemini_check_fails_when_one_hook_fails(self) -> None:
        installed = self._install()
        completed = SimpleNamespace(returncode=1, stdout="", stderr="boom")
        with patch("burrow_mcp.doctor.subprocess.run", return_value=completed):
            hooks = _hooks_check(gemini.extension_dir(self.settings))
        self.assertFalse(any(hook["ok"] for hook in hooks))
        self.assertIn("boom", hooks[0]["detail"])
        self.assertTrue(installed.is_dir())

    def test_server_check_reports_missing_and_mismatched_entries(self) -> None:
        cases = [
            (None, "missing or not an object"),
            ({}, "command is missing"),
            ({"command": 5, "args": ["-m", "burrow_mcp", "serve"]}, "command is missing"),
            ({"command": sys.executable, "args": []}, "args must"),
        ]
        for server, detail in cases:
            with self.subTest(server=server):
                result = _server_check(server)
                self.assertFalse(result["ok"])
                self.assertIn(detail, result["detail"])

    def test_server_check_reports_process_failures(self) -> None:
        server = {
            "command": sys.executable,
            "args": [
                "-m",
                "burrow_mcp",
                "serve",
                "--config",
                str(default_config_file()),
            ],
        }
        with patch("burrow_mcp.doctor.subprocess.run", side_effect=OSError("missing")):
            result = _server_check(server)
        self.assertIn("missing", result["detail"])
        with patch(
            "burrow_mcp.doctor.subprocess.run",
            return_value=SimpleNamespace(returncode=1, stdout="", stderr="boom"),
        ):
            self.assertIn("boom", _server_check(server)["detail"])
        with patch(
            "burrow_mcp.doctor.subprocess.run",
            return_value=SimpleNamespace(returncode=1, stdout="", stderr=""),
        ):
            self.assertEqual(_server_check(server)["detail"], "exit 1")
        with patch(
            "burrow_mcp.doctor.subprocess.run",
            return_value=SimpleNamespace(returncode=0, stdout=mcp_stdout(), stderr=""),
        ):
            self.assertTrue(_server_check(server)["ok"])

    def test_run_json_hook_covers_failure_modes(self) -> None:
        self.assertIn("missing", _run_json_hook("SessionStart", None, {})["detail"])
        with patch("burrow_mcp.doctor.subprocess.run", side_effect=OSError("no shell")):
            self.assertIn("no shell", _run_json_hook("SessionStart", "cmd", {})["detail"])
        with patch(
            "burrow_mcp.doctor.subprocess.run",
            return_value=SimpleNamespace(returncode=1, stdout="", stderr="boom"),
        ):
            self.assertIn("boom", _run_json_hook("SessionStart", "cmd", {})["detail"])
        with patch(
            "burrow_mcp.doctor.subprocess.run",
            return_value=SimpleNamespace(returncode=1, stdout="", stderr=""),
        ):
            self.assertEqual(_run_json_hook("SessionStart", "cmd", {})["detail"], "exit 1")
        with patch(
            "burrow_mcp.doctor.subprocess.run",
            return_value=SimpleNamespace(returncode=0, stdout="{", stderr=""),
        ):
            self.assertIn("not JSON", _run_json_hook("SessionStart", "cmd", {})["detail"])
        with patch(
            "burrow_mcp.doctor.subprocess.run",
            return_value=SimpleNamespace(returncode=0, stdout="[]", stderr=""),
        ):
            self.assertIn("not a JSON object", _run_json_hook("SessionStart", "cmd", {})["detail"])
        command = gemini._hook_command(sys.executable, "session-start")
        self.assertTrue(_run_json_hook("SessionStart", command, {})["ok"])

    def test_event_command_handles_missing_shapes(self) -> None:
        self.assertIsNone(_event_command(None, "SessionStart"))
        self.assertIsNone(_event_command({"hooks": {}}, "SessionStart"))
        self.assertIsNone(_event_command({"hooks": {"SessionStart": []}}, "SessionStart"))
        self.assertIsNone(
            _event_command({"hooks": {"SessionStart": [{"hooks": []}]}}, "SessionStart")
        )
        self.assertIsNone(
            _event_command(
                {"hooks": {"BeforeTool": [{"matcher": "nope", "hooks": [{"command": "c"}]}]}},
                "BeforeTool",
                "^mcp_burrow_",
            )
        )
        self.assertIsNone(
            _event_command(
                {"hooks": {"SessionStart": [{"hooks": [{"command": 5}]}]}},
                "SessionStart",
            )
        )
        self.assertEqual(
            _event_command(
                {"hooks": {"SessionStart": [{"hooks": [{"command": "c"}]}]}},
                "SessionStart",
            ),
            "c",
        )

    def test_extension_check_covers_failures(self) -> None:
        missing = _extension_check(self.root / "missing", __version__)
        self.assertFalse(missing["installed"])
        self.assertFalse(missing["ok"])

        broken = self.root / "broken"
        broken.mkdir()
        unreadable = _extension_check(broken, __version__)
        self.assertFalse(unreadable["ok"])
        self.assertIn("cannot read gemini-extension.json", unreadable["detail"])

        (broken / "gemini-extension.json").write_text("[]", encoding="utf-8")
        self.assertIn("not an object", _extension_check(broken, __version__)["detail"])

        installed = self._install("0.0.1")
        stale = _extension_check(installed, __version__)
        self.assertFalse(stale["ok"])
        self.assertIn("does not match", stale["detail"])

        manifest_path = installed / "gemini-extension.json"
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        manifest["mcpServers"] = {"burrow": {}}
        manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
        duplicate = _extension_check(installed, "0.0.1")
        self.assertIn("duplicates", duplicate["detail"])

        manifest.pop("mcpServers")
        manifest["version"] = __version__
        del manifest["name"]
        manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
        missing_name = _extension_check(installed, __version__)
        self.assertIn("extension name None does not match burrow", missing_name["detail"])

        (installed / "GEMINI.md").unlink()
        missing_asset = _extension_check(installed, "0.0.1")
        self.assertIn("GEMINI.md", missing_asset["missing_assets"])
        self.assertIn("missing assets", missing_asset["detail"])

    def test_missing_package_assets_fail_the_extension_check(self) -> None:
        installed = self._install()
        with patch("burrow_mcp.doctor.assets_dir", return_value=self.root / "no-assets"):
            self.assertEqual(
                _missing_assets(installed),
                ["extension assets are missing from the package"],
            )

    def test_hooks_check_reports_unreadable_and_missing_commands(self) -> None:
        unreadable = _hooks_check(self.root / "missing")
        self.assertEqual([hook["event"] for hook in unreadable], ["SessionStart", "BeforeTool"])
        self.assertIn("cannot read hooks/hooks.json", unreadable[0]["detail"])

        directory = self.root / "extension"
        (directory / "hooks").mkdir(parents=True)
        (directory / "hooks" / "hooks.json").write_text(
            json.dumps(
                {
                    "hooks": {
                        "SessionStart": [{"hooks": [{"command": None}]}],
                        "BeforeTool": [{"matcher": "nope", "hooks": [{"command": None}]}],
                    }
                }
            ),
            encoding="utf-8",
        )
        missing = _hooks_check(directory)
        self.assertTrue(all(not hook["ok"] for hook in missing))
        self.assertTrue(all("missing" in hook["detail"] for hook in missing))

    def test_gemini_report_aggregates_server_and_hook_failures(self) -> None:
        self._install()
        settings = {"mcpServers": {"burrow": {"command": "", "args": []}}}
        self.settings.write_text(json.dumps(settings), encoding="utf-8")
        report = _gemini_report(self.settings, __version__)
        self.assertTrue(report["configured"])
        self.assertFalse(report["server"]["ok"])
        self.assertFalse(report["ok"])

    def test_untrusted_folder_fails_the_report(self) -> None:
        self.settings.write_text(
            json.dumps({"security": {"folderTrust": {"enabled": True}}}),
            encoding="utf-8",
        )
        self._install()
        report = self._report()
        self.assertFalse(report["ok"])
        self.assertFalse(report["gemini"]["folder_trust"]["trusted"])
        self.assertIn("--skip-trust", report["gemini"]["folder_trust"]["detail"])

    def test_trusted_folder_passes_the_report(self) -> None:
        self.settings.write_text(
            json.dumps({"security": {"folderTrust": {"enabled": True}}}),
            encoding="utf-8",
        )
        self._install()
        (self.settings.parent / "trustedFolders.json").write_text(
            json.dumps({str(Path.cwd().resolve()): "TRUST_FOLDER"}),
            encoding="utf-8",
        )
        report = self._report()
        self.assertTrue(report["ok"])
        self.assertTrue(report["gemini"]["folder_trust"]["trusted"])

    def test_disabled_server_fails_the_report(self) -> None:
        self._install()
        gemini.mcp_server_enablement_file(self.settings).write_text(
            json.dumps({"burrow": {"enabled": False}}),
            encoding="utf-8",
        )
        report = self._report()
        self.assertFalse(report["ok"])
        self.assertFalse(report["gemini"]["enablement"]["server"]["enabled"])

    def test_disabled_extension_fails_the_report(self) -> None:
        self._install()
        path = gemini.extension_enablement_file(self.settings)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(
            json.dumps({"burrow": {"overrides": ["!{0}*".format(Path.cwd().resolve())]}}),
            encoding="utf-8",
        )
        report = self._report()
        self.assertFalse(report["ok"])
        self.assertFalse(report["gemini"]["enablement"]["extension"]["enabled"])

    def test_human_report_shows_gemini_details(self) -> None:
        report = {
            "config": {"base_url": "https://burrow"},
            "curl": {"path": "/curl", "ok": True, "version": "curl 8"},
            "proxy": {"configured": False},
            "gemini": {
                "settings_file": "/home/user/.gemini/settings.json",
                "configured": True,
                "ok": False,
                "server": {"ok": False, "detail": "server detail"},
                "extension": {"ok": False, "detail": "extension detail"},
                "hooks": [{"event": "SessionStart", "ok": False, "detail": "hook detail"}],
            },
            "probes": [{"label": "one", "ok": True}],
            "ok": False,
        }
        output = io.StringIO()
        with redirect_stdout(output):
            print_doctor_human(report)
        text = output.getvalue()
        self.assertIn("Gemini CLI", text)
        self.assertIn("server detail", text)
        self.assertIn("extension detail", text)
        self.assertIn("hook SessionStart: failed", text)
        self.assertIn("hook detail", text)
        self.assertIn("result: failed", text)

        report["gemini"] = {
            "settings_file": "/home/user/.gemini/settings.json",
            "configured": True,
            "ok": True,
            "server": {"ok": True, "tools": 3},
            "extension": {"ok": True},
            "hooks": [{"event": "BeforeTool", "ok": True}],
        }
        report["ok"] = True
        output = io.StringIO()
        with redirect_stdout(output):
            print_doctor_human(report)
        text = output.getvalue()
        self.assertIn("server: ok (3 tools)", text)
        self.assertIn("extension: ok", text)
        self.assertIn("hook BeforeTool: ok", text)
        self.assertIn("result: ok", text)


class GeminiTrustAndEnablementTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)
        self.settings = self.root / "settings.json"
        self.workspace = self.root / "workspace"
        self.workspace.mkdir()
        self.trust_file = self.root / "trustedFolders.json"
        self.env = patch.dict(
            os.environ,
            {
                "GEMINI_CLI_TRUST_WORKSPACE": "",
                "GEMINI_RESTRICTED_MODE": "",
                "GEMINI_CLI_TRUSTED_FOLDERS_PATH": "",
            },
            clear=False,
        )
        self.env.start()
        self.addCleanup(self.env.stop)
        self.cwd = patch("burrow_mcp.doctor.Path.cwd", return_value=self.workspace)
        self.cwd.start()
        self.addCleanup(self.cwd.stop)

    def _trust(self, settings=None):
        return _folder_trust(self.settings, settings if settings is not None else {})

    def test_untrusted_folder_fails_without_a_rule(self) -> None:
        result = self._trust({"security": {"folderTrust": {"enabled": True}}})
        self.assertFalse(result["trusted"])
        self.assertEqual(result["source"], "file")
        self.assertIn("--skip-trust", result["detail"])

    def test_trust_folder_and_parent_rules(self) -> None:
        self.trust_file.write_text(
            json.dumps({str(self.workspace.resolve()): "TRUST_FOLDER"}),
            encoding="utf-8",
        )
        result = self._trust({"security": {"folderTrust": {"enabled": True}}})
        self.assertTrue(result["trusted"])
        self.trust_file.write_text(
            json.dumps({str(self.workspace / "child"): "TRUST_PARENT"}),
            encoding="utf-8",
        )
        result = self._trust({"security": {"folderTrust": {"enabled": True}}})
        self.assertTrue(result["trusted"])

    def test_do_not_trust_wins_on_the_longest_path(self) -> None:
        self.trust_file.write_text(
            json.dumps(
                {
                    str(self.root): "TRUST_FOLDER",
                    str(self.workspace): "DO_NOT_TRUST",
                }
            ),
            encoding="utf-8",
        )
        result = self._trust({"security": {"folderTrust": {"enabled": True}}})
        self.assertFalse(result["trusted"])

    def test_environment_overrides(self) -> None:
        with patch.dict(os.environ, {"GEMINI_CLI_TRUST_WORKSPACE": "true"}):
            result = self._trust({"security": {"folderTrust": {"enabled": True}}})
        self.assertTrue(result["trusted"])
        self.assertEqual(result["source"], "env")
        with patch.dict(os.environ, {"GEMINI_CLI_TRUST_WORKSPACE": "false"}):
            result = self._trust({"security": {"folderTrust": {"enabled": True}}})
        self.assertFalse(result["trusted"])
        self.assertEqual(result["source"], "env")
        with patch.dict(os.environ, {"GEMINI_RESTRICTED_MODE": "true"}):
            result = self._trust({"security": {"folderTrust": {"enabled": True}}})
        self.assertFalse(result["trusted"])
        self.assertEqual(result["source"], "env")

    def test_folder_trust_disabled(self) -> None:
        result = self._trust({"security": {"folderTrust": {"enabled": False}}})
        self.assertTrue(result["trusted"])
        self.assertFalse(result["enabled"])

    def test_invalid_trust_file_and_level(self) -> None:
        self.trust_file.write_text("{", encoding="utf-8")
        result = self._trust({"security": {"folderTrust": {"enabled": True}}})
        self.assertFalse(result["trusted"])
        self.assertIn("not valid JSON", result["detail"])
        self.trust_file.write_text(
            json.dumps({str(self.workspace): "OTHER"}),
            encoding="utf-8",
        )
        result = self._trust({"security": {"folderTrust": {"enabled": True}}})
        self.assertFalse(result["trusted"])
        self.assertIn("invalid entries", result["detail"])

    def test_custom_trust_file_path(self) -> None:
        custom = self.root / "custom-trust.json"
        custom.write_text(
            json.dumps({str(self.workspace.resolve()): "TRUST_FOLDER"}),
            encoding="utf-8",
        )
        with patch.dict(os.environ, {"GEMINI_CLI_TRUSTED_FOLDERS_PATH": str(custom)}):
            result = self._trust({"security": {"folderTrust": {"enabled": True}}})
        self.assertTrue(result["trusted"])
        self.assertEqual(result["file"], str(custom))

    def test_is_subpath_catches_mixed_paths(self) -> None:
        self.assertFalse(_is_subpath("/tmp/a", "relative"))

    def test_normalized_path_matches_gemini_case_folding(self) -> None:
        original = os.path.normcase(str(Path.cwd().resolve()))
        with patch("burrow_mcp.doctor.sys.platform", "darwin"):
            self.assertEqual(_normalized_path(Path.cwd()), original.lower())
        with patch("burrow_mcp.doctor.sys.platform", "linux"):
            self.assertEqual(_normalized_path(Path.cwd()), original)

    def test_trusted_level_skips_invalid_and_unmatched_rules(self) -> None:
        rules = {
            "bad": "OTHER",
            str(self.workspace / "other"): "TRUST_FOLDER",
        }
        self.assertIsNone(_trusted_level_for_path(rules, self.workspace))

    def test_trust_file_rule_does_not_match(self) -> None:
        self.trust_file.write_text(
            json.dumps({str(self.root / "elsewhere"): "TRUST_FOLDER"}),
            encoding="utf-8",
        )
        result = self._trust({"security": {"folderTrust": {"enabled": True}}})
        self.assertFalse(result["trusted"])
        self.assertIn("--skip-trust", result["detail"])

    def test_unreadable_trust_file(self) -> None:
        with patch("burrow_mcp.doctor.Path.read_text", side_effect=OSError("bad")):
            result = self._trust({"security": {"folderTrust": {"enabled": True}}})
        self.assertFalse(result["trusted"])
        self.assertIn("cannot read trustedFolders.json", result["detail"])

    def test_trust_file_is_not_an_object(self) -> None:
        self.trust_file.write_text("[]", encoding="utf-8")
        result = self._trust({"security": {"folderTrust": {"enabled": True}}})
        self.assertFalse(result["trusted"])
        self.assertIn("must contain a JSON object", result["detail"])

    def test_leading_trailing_slash(self) -> None:
        self.assertEqual(_leading_trailing_slash("relative"), "/relative/")
        self.assertEqual(_leading_trailing_slash("/absolute/"), "/absolute/")
        self.assertEqual(
            _leading_trailing_slash("C:\\Users\\Alice\\Project"),
            "/C:/Users/Alice/Project/",
        )

    def test_mcp_server_enablement(self) -> None:
        self.assertTrue(_mcp_server_enablement(self.settings)["enabled"])
        path = gemini.mcp_server_enablement_file(self.settings)
        path.write_text(json.dumps({"burrow": {"enabled": False}}), encoding="utf-8")
        result = _mcp_server_enablement(self.settings)
        self.assertFalse(result["enabled"])
        self.assertIn("gemini mcp enable burrow", result["detail"])
        path.write_text(json.dumps({"burrow": {"enabled": True}}), encoding="utf-8")
        self.assertTrue(_mcp_server_enablement(self.settings)["enabled"])
        path.write_text("{", encoding="utf-8")
        self.assertFalse(_mcp_server_enablement(self.settings)["enabled"])

    def test_mcp_enablement_unreadable_and_not_object(self) -> None:
        with patch("burrow_mcp.doctor.Path.read_text", side_effect=OSError("bad")):
            result = _mcp_server_enablement(self.settings)
        self.assertFalse(result["enabled"])
        self.assertIn("cannot read mcp-server-enablement.json", result["detail"])
        path = gemini.mcp_server_enablement_file(self.settings)
        path.write_text("[]", encoding="utf-8")
        result = _mcp_server_enablement(self.settings)
        self.assertFalse(result["enabled"])
        self.assertIn("must contain a JSON object", result["detail"])

    def test_legacy_mcp_enablement_path_is_ignored(self) -> None:
        path = self.root / "extensions" / "mcp-server-enablement.json"
        path.parent.mkdir(parents=True)
        path.write_text(json.dumps({"burrow": {"enabled": False}}), encoding="utf-8")
        self.assertTrue(_mcp_server_enablement(self.settings)["enabled"])

    def test_extension_enablement(self) -> None:
        self.assertTrue(_extension_enablement(self.settings)["enabled"])
        path = gemini.extension_enablement_file(self.settings)
        path.parent.mkdir(parents=True, exist_ok=True)
        workspace = str(self.workspace.resolve())
        path.write_text(
            json.dumps({"burrow": {"overrides": ["!{0}*".format(workspace)]}}),
            encoding="utf-8",
        )
        result = _extension_enablement(self.settings)
        self.assertFalse(result["enabled"])
        self.assertIn("gemini extensions enable burrow", result["detail"])
        path.write_text(
            json.dumps({"burrow": {"overrides": ["{0}*".format(workspace)]}}),
            encoding="utf-8",
        )
        self.assertTrue(_extension_enablement(self.settings)["enabled"])

    @unittest.skipUnless(os.name == "nt", "Windows path matching")
    def test_extension_enablement_is_case_insensitive_on_windows(self) -> None:
        path = Path("/D:/a/workspace")
        with (
            patch("burrow_mcp.doctor.os.name", "nt"),
            patch("burrow_mcp.doctor.Path.resolve", return_value=path),
        ):
            self.assertFalse(_extension_enabled_for_path(["!/d:/a/workspace/*"], path))

    @unittest.skipUnless(os.name == "nt", "Windows path matching")
    def test_extension_path_keeps_unresolvable_windows_paths(self) -> None:
        with (
            patch("burrow_mcp.doctor.os.name", "nt"),
            patch("burrow_mcp.doctor.Path.resolve", side_effect=OSError("bad")),
        ):
            self.assertEqual(_extension_path("/D:/a/workspace"), "/d:/a/workspace/")

    def test_extension_disable_rule_for_another_path_is_ignored(self) -> None:
        path = gemini.extension_enablement_file(self.settings)
        path.parent.mkdir(parents=True)
        path.write_text(
            json.dumps({"burrow": {"overrides": ["!{0}*".format(self.root / "other")]}}),
            encoding="utf-8",
        )
        self.assertTrue(_extension_enablement(self.settings)["enabled"])

    def test_extension_enablement_unreadable_and_missing_entry(self) -> None:
        with patch("burrow_mcp.doctor.Path.read_text", side_effect=OSError("bad")):
            result = _extension_enablement(self.settings)
        self.assertFalse(result["enabled"])
        self.assertIn("cannot read extension-enablement.json", result["detail"])
        path = gemini.extension_enablement_file(self.settings)
        path.parent.mkdir(parents=True)
        path.write_text("[]", encoding="utf-8")
        result = _extension_enablement(self.settings)
        self.assertFalse(result["enabled"])
        self.assertIn("must contain a JSON object", result["detail"])
        path.write_text(json.dumps({"other": {"overrides": []}}), encoding="utf-8")
        self.assertTrue(_extension_enablement(self.settings)["enabled"])

    def test_extension_enablement_invalid_files(self) -> None:
        path = gemini.extension_enablement_file(self.settings)
        path.parent.mkdir(parents=True)
        path.write_text("{", encoding="utf-8")
        self.assertFalse(_extension_enablement(self.settings)["enabled"])
        path.write_text(json.dumps({"burrow": {"overrides": [1]}}), encoding="utf-8")
        self.assertFalse(_extension_enablement(self.settings)["enabled"])

    def test_human_report_shows_trust_and_enablement(self) -> None:
        report = {
            "config": {"base_url": "https://burrow"},
            "curl": {"path": "/curl", "ok": True, "version": "curl 8"},
            "proxy": {"configured": False},
            "gemini": {
                "settings_file": "/home/user/.gemini/settings.json",
                "configured": True,
                "ok": False,
                "folder_trust": {
                    "enabled": True,
                    "trusted": False,
                    "source": "file",
                    "detail": "trust detail",
                },
                "enablement": {
                    "server": {"enabled": False, "detail": "server enablement detail"},
                    "extension": {"enabled": False, "detail": "extension enablement detail"},
                },
                "server": {"ok": True, "tools": 16},
                "extension": {"ok": True},
                "hooks": [],
            },
            "probes": [{"label": "one", "ok": True}],
            "ok": False,
        }
        output = io.StringIO()
        with redirect_stdout(output):
            print_doctor_human(report)
        text = output.getvalue()
        self.assertIn("folder trust: untrusted (file)", text)
        self.assertIn("trust detail", text)
        self.assertIn("server enablement: disabled", text)
        self.assertIn("server enablement detail", text)
        self.assertIn("extension enablement: disabled", text)
        self.assertIn("extension enablement detail", text)

    def test_human_report_without_trust_or_enablement_details(self) -> None:
        report = {
            "config": {"base_url": "https://burrow"},
            "curl": {"path": "/curl", "ok": True, "version": "curl 8"},
            "proxy": {"configured": False},
            "gemini": {
                "settings_file": "/home/user/.gemini/settings.json",
                "configured": True,
                "ok": True,
                "folder_trust": {"enabled": False, "trusted": True, "source": "settings"},
                "enablement": {
                    "server": {"enabled": False},
                    "extension": {"enabled": False},
                },
                "server": {"ok": True, "tools": 16},
                "extension": {"ok": True},
                "hooks": [],
            },
            "probes": [],
            "ok": True,
        }
        output = io.StringIO()
        with redirect_stdout(output):
            print_doctor_human(report)
        text = output.getvalue()
        self.assertIn("folder trust: disabled (settings)", text)
        self.assertIn("server enablement: disabled", text)
        self.assertIn("extension enablement: disabled", text)


def mcp_stdout(
    tools=None, server_name: str = "burrow-mcp", server_version: str = __version__
) -> str:
    if tools is None:
        tools = [tool.mcp_definition() for tool in build_tool_registry(None).list()]
    responses = [
        {
            "jsonrpc": "2.0",
            "id": 1,
            "result": {
                "protocolVersion": "2025-11-25",
                "serverInfo": {"name": server_name, "version": server_version},
            },
        },
        {
            "jsonrpc": "2.0",
            "id": 2,
            "result": {"tools": tools},
        },
    ]
    return "\n[]\nnot json\n\n" + "".join(json.dumps(response) + "\n" for response in responses)


class McpServerCheckTests(unittest.TestCase):
    def setUp(self) -> None:
        self.server = {
            "command": sys.executable,
            "args": [
                "-m",
                "burrow_mcp",
                "serve",
                "--config",
                str(default_config_file()),
            ],
        }

    def test_accepts_a_valid_handshake(self) -> None:
        with patch(
            "burrow_mcp.doctor.subprocess.run",
            return_value=SimpleNamespace(returncode=0, stdout=mcp_stdout(), stderr=""),
        ):
            result = _server_check(self.server)
        self.assertTrue(result["ok"])
        self.assertEqual(result["protocol"], "2025-11-25")
        self.assertEqual(result["version"], __version__)
        self.assertEqual(result["tools"], len(build_tool_registry(None).list()))

    def test_rejects_bad_initialize_and_tools_responses(self) -> None:
        cases = [
            ("", "initialize response is missing or invalid"),
            (mcp_stdout(server_name="other"), "initialize response is missing or invalid"),
            (mcp_stdout(server_version="0.0.1"), "server version 0.0.1 does not match"),
            (
                json.dumps(
                    {
                        "jsonrpc": "2.0",
                        "id": 1,
                        "result": {
                            "serverInfo": {
                                "name": "burrow-mcp",
                                "version": __version__,
                            }
                        },
                    }
                )
                + "\n"
                + json.dumps({"jsonrpc": "2.0", "id": 2, "result": {}})
                + "\n",
                "tools/list response is missing or invalid",
            ),
            (
                mcp_stdout(tools=[build_tool_registry(None).list()[0].mcp_definition()]),
                "tool list mismatch",
            ),
        ]
        for stdout, detail in cases:
            with (
                self.subTest(stdout=stdout),
                patch(
                    "burrow_mcp.doctor.subprocess.run",
                    return_value=SimpleNamespace(returncode=0, stdout=stdout, stderr=""),
                ),
            ):
                result = _server_check(self.server)
            self.assertFalse(result["ok"])
            self.assertIn(detail, result["detail"])

    def test_rejects_a_tool_definition_mismatch(self) -> None:
        definitions = [tool.mcp_definition() for tool in build_tool_registry(None).list()]
        for definition in definitions:
            if definition["name"] == "burrow_list_apps":
                definition["inputSchema"] = {"type": "object", "properties": {}}
                break
        with patch(
            "burrow_mcp.doctor.subprocess.run",
            return_value=SimpleNamespace(
                returncode=0, stdout=mcp_stdout(tools=definitions), stderr=""
            ),
        ):
            result = _server_check(self.server)
        self.assertFalse(result["ok"])
        self.assertEqual(result["detail"], "tool definition mismatch: burrow_list_apps")


if __name__ == "__main__":
    unittest.main()
