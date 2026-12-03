from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from urllib.parse import urlsplit

from tests.support import MockBurrowServer, json_response

ROOT = Path(__file__).resolve().parents[1]


def process_handler(path: str, headers):
    path_only = urlsplit(path).path
    if path_only == "/api/meta":
        return json_response({"name": "burrow", "readOnly": True})
    if path_only == "/api/yarn/apps":
        return json_response({"apps": {"app": [{"id": "application_1_1", "name": "demo"}]}})
    return json_response({"error": {"message": "not found"}}, status=404)


def isolated_environment(config_root: Path) -> dict:
    env = {name: value for name, value in os.environ.items() if not name.startswith("BURROW_")}
    env["GEMINI_CLI_HOME"] = str(config_root)
    if sys.platform == "win32":
        env["APPDATA"] = str(config_root)
    else:
        env["XDG_CONFIG_HOME"] = str(config_root)
    env["NO_PROXY"] = "127.0.0.1,localhost"
    env["no_proxy"] = "127.0.0.1,localhost"
    env["PYTHONPATH"] = str(ROOT) + (
        os.pathsep + env["PYTHONPATH"] if env.get("PYTHONPATH") else ""
    )
    return env


def config_file(config_root: Path, base_url: str) -> Path:
    directory = config_root / "burrow-mcp"
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / "config.json"
    path.write_text(
        json.dumps({"base_url": base_url, "proxy_auth": "none"}),
        encoding="utf-8",
    )
    return path


def mcp_messages() -> str:
    messages = [
        {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "initialize",
            "params": {"protocolVersion": "2025-06-18"},
        },
        {"jsonrpc": "2.0", "method": "notifications/initialized"},
        {
            "jsonrpc": "2.0",
            "id": 2,
            "method": "tools/call",
            "params": {
                "name": "burrow_list_apps",
                "arguments": {"limit": 1},
            },
        },
    ]
    return "".join(json.dumps(message) + "\n" for message in messages)


class ProcessStdioTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.server = MockBurrowServer(process_handler)
        cls.server.__enter__()

    @classmethod
    def tearDownClass(cls) -> None:
        cls.server.__exit__(None, None, None)

    def test_real_stdio_process_calls_burrow(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            env = isolated_environment(Path(directory))
            env["BURROW_BASE_URL"] = self.server.base_url
            completed = subprocess.run(
                [sys.executable, "-m", "burrow_mcp"],
                input=mcp_messages(),
                text=True,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                env=env,
                timeout=15,
                check=False,
            )
        self.assertEqual(completed.returncode, 0, completed.stderr)
        responses = [json.loads(line) for line in completed.stdout.splitlines() if line]
        self.assertEqual([item["id"] for item in responses], [1, 2])
        tool_result = responses[1]["result"]
        self.assertFalse(tool_result["isError"])
        payload = json.loads(tool_result["content"][0]["text"])
        self.assertEqual(payload["apps"]["app"][0]["name"], "demo")

    def test_doctor_cli_checks_both_api_probes(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            env = isolated_environment(Path(directory))
            env["BURROW_BASE_URL"] = self.server.base_url
            completed = subprocess.run(
                [sys.executable, "-m", "burrow_mcp", "doctor", "--json"],
                text=True,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                env=env,
                timeout=15,
                check=False,
            )
        self.assertEqual(completed.returncode, 0, completed.stderr)
        report = json.loads(completed.stdout)
        self.assertTrue(report["ok"])
        self.assertEqual(
            [probe["label"] for probe in report["probes"]],
            ["GET /api/meta", "GET /api/yarn/apps?window=1&limit=1"],
        )

    def test_config_file_is_read_by_real_process(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            config_root = Path(directory)
            config_file(config_root, self.server.base_url)
            env = isolated_environment(config_root)
            completed = subprocess.run(
                [sys.executable, "-m", "burrow_mcp"],
                input=mcp_messages(),
                text=True,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                env=env,
                timeout=15,
                check=False,
            )
        self.assertEqual(completed.returncode, 0, completed.stderr)
        responses = [json.loads(line) for line in completed.stdout.splitlines() if line]
        tool_result = responses[1]["result"]
        self.assertFalse(tool_result["isError"])
        payload = json.loads(tool_result["content"][0]["text"])
        self.assertEqual(payload["apps"]["app"][0]["name"], "demo")

    def test_doctor_reads_config_file(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            config_root = Path(directory)
            config_file(config_root, self.server.base_url)
            env = isolated_environment(config_root)
            completed = subprocess.run(
                [sys.executable, "-m", "burrow_mcp", "doctor", "--json"],
                text=True,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                env=env,
                timeout=15,
                check=False,
            )
        self.assertEqual(completed.returncode, 0, completed.stderr)
        self.assertTrue(json.loads(completed.stdout)["ok"])


if __name__ == "__main__":
    unittest.main()
