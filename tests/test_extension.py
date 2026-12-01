from __future__ import annotations

import configparser
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from typing import Optional

ROOT = Path(__file__).resolve().parents[1]
NODE = shutil.which("node")


def base_env() -> dict:
    env = dict(os.environ)
    env["BURROW_MCP_PYTHON"] = sys.executable
    for key in (
        "BURROW_BASE_URL",
        "BURROW_PROXY_URL",
        "BURROW_PROXY_USERNAME",
        "BURROW_PROXY_AUTH",
        "BURROW_PROXY_PASSWORD",
        "BURROW_AUTHORIZATION",
        "BURROW_CA_BUNDLE",
    ):
        env.pop(key, None)
    return env


@unittest.skipIf(NODE is None, "node is required for extension tests")
class ExtensionTests(unittest.TestCase):
    def run_node(self, script: str, stdin: str = "", env: Optional[dict] = None):
        return subprocess.run(
            [NODE, str(ROOT / "scripts" / script)],
            input=stdin,
            text=True,
            capture_output=True,
            cwd=ROOT,
            env=env or base_env(),
            timeout=30,
        )

    def isolated_env(self, directory: str) -> dict:
        env = base_env()
        env["HOME"] = directory
        env["XDG_CONFIG_HOME"] = directory
        env["APPDATA"] = directory
        return env

    def test_manifest_matches_package_and_lists_setup_fields(self) -> None:
        manifest = json.loads((ROOT / "gemini-extension.json").read_text(encoding="utf-8"))
        parser = configparser.ConfigParser()
        parser.read(ROOT / "setup.cfg")
        self.assertEqual(manifest["name"], "burrow")
        self.assertEqual(manifest["version"], parser["metadata"]["version"])
        self.assertEqual(manifest["contextFileName"], "GEMINI.md")

        settings = {item["envVar"]: item for item in manifest["settings"]}
        for name in (
            "BURROW_BASE_URL",
            "BURROW_PROXY_URL",
            "BURROW_PROXY_USERNAME",
            "BURROW_PROXY_AUTH",
            "BURROW_PROXY_PASSWORD",
            "BURROW_AUTHORIZATION",
            "BURROW_CA_BUNDLE",
        ):
            self.assertIn(name, settings)
        self.assertTrue(settings["BURROW_PROXY_PASSWORD"]["sensitive"])
        self.assertTrue(settings["BURROW_AUTHORIZATION"]["sensitive"])

        server = manifest["mcpServers"]["burrow"]
        self.assertEqual(server["command"], "node")
        self.assertEqual(server["args"], ["${extensionPath}/scripts/launcher.mjs"])
        self.assertEqual(server["cwd"], "${extensionPath}")

        for relative in (
            "GEMINI.md",
            "hooks/hooks.json",
            "commands/burrow/doctor.toml",
            "commands/burrow/triage.toml",
            "commands/burrow/uninstall.toml",
            "skills/burrow-triage/SKILL.md",
            "skills/burrow-cluster-health/SKILL.md",
            "policies/burrow.toml",
        ):
            self.assertTrue((ROOT / relative).is_file(), relative)

    def test_hooks_cover_session_start_and_burrow_tools(self) -> None:
        hooks = json.loads((ROOT / "hooks" / "hooks.json").read_text(encoding="utf-8"))
        session = hooks["hooks"]["SessionStart"][0]["hooks"][0]
        guard = hooks["hooks"]["BeforeTool"][0]
        self.assertIn("session-start.mjs", session["command"])
        self.assertEqual(guard["matcher"], "^mcp_burrow_")
        self.assertIn("before-tool.mjs", guard["hooks"][0]["command"])

    def test_session_start_reports_missing_configuration(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            result = self.run_node("session-start.mjs", env=self.isolated_env(directory))
        self.assertEqual(result.returncode, 0)
        payload = json.loads(result.stdout)
        self.assertIn("not configured", payload["systemMessage"])

    def test_session_start_accepts_a_base_url(self) -> None:
        env = base_env()
        env["BURROW_BASE_URL"] = "http://127.0.0.1:9"
        result = self.run_node("session-start.mjs", env=env)
        self.assertEqual(result.returncode, 0)
        self.assertEqual(json.loads(result.stdout), {"suppressOutput": True})

    def test_before_tool_denies_unconfigured_burrow_calls(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            result = self.run_node(
                "before-tool.mjs",
                stdin=json.dumps({"tool_name": "mcp_burrow_burrow_health", "tool_input": {}}),
                env=self.isolated_env(directory),
            )
        self.assertEqual(result.returncode, 0)
        payload = json.loads(result.stdout)
        self.assertEqual(payload["decision"], "deny")
        self.assertIn("not configured", payload["reason"])

    def test_before_tool_ignores_other_tools(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            result = self.run_node(
                "before-tool.mjs",
                stdin=json.dumps({"tool_name": "run_shell_command", "tool_input": {}}),
                env=self.isolated_env(directory),
            )
        self.assertEqual(result.returncode, 0)
        self.assertEqual(json.loads(result.stdout), {})

    def initialize_request(self) -> str:
        return (
            json.dumps(
                {
                    "jsonrpc": "2.0",
                    "id": 1,
                    "method": "initialize",
                    "params": {"protocolVersion": "2025-11-25"},
                }
            )
            + "\n"
            + json.dumps({"jsonrpc": "2.0", "method": "exit"})
            + "\n"
        )

    def test_launcher_starts_the_mcp_server(self) -> None:
        env = base_env()
        env["BURROW_BASE_URL"] = "http://127.0.0.1:9"
        result = self.run_node("launcher.mjs", stdin=self.initialize_request(), env=env)
        self.assertEqual(result.returncode, 0, result.stderr)
        response = json.loads(result.stdout.splitlines()[0])
        self.assertEqual(response["result"]["serverInfo"]["name"], "burrow-mcp")

    def test_session_start_hook_command_handles_a_path_with_spaces(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / "burrow extension"
            shutil.copytree(ROOT / "scripts", root / "scripts")
            shutil.copytree(
                ROOT / "burrow_mcp",
                root / "burrow_mcp",
                ignore=shutil.ignore_patterns("__pycache__"),
            )
            hooks = json.loads((ROOT / "hooks" / "hooks.json").read_text(encoding="utf-8"))
            command = hooks["hooks"]["SessionStart"][0]["hooks"][0]["command"]
            env = base_env()
            env["BURROW_BASE_URL"] = "http://127.0.0.1:9"
            result = subprocess.run(
                command.replace("${extensionPath}", str(root)),
                shell=True,
                input="",
                text=True,
                capture_output=True,
                env=env,
                timeout=30,
            )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout), {"suppressOutput": True})

    def test_launcher_handles_a_path_with_spaces(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / "burrow extension"
            shutil.copytree(ROOT / "scripts", root / "scripts")
            shutil.copytree(
                ROOT / "burrow_mcp",
                root / "burrow_mcp",
                ignore=shutil.ignore_patterns("__pycache__"),
            )
            env = base_env()
            env["BURROW_BASE_URL"] = "http://127.0.0.1:9"
            result = subprocess.run(
                [NODE, str(root / "scripts" / "launcher.mjs")],
                input=self.initialize_request(),
                text=True,
                capture_output=True,
                cwd=root,
                env=env,
                timeout=30,
            )
        self.assertEqual(result.returncode, 0, result.stderr)
        response = json.loads(result.stdout.splitlines()[0])
        self.assertEqual(response["result"]["serverInfo"]["name"], "burrow-mcp")


if __name__ == "__main__":
    unittest.main()
