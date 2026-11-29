from __future__ import annotations

import json
import os
import subprocess
import sys
import unittest
from pathlib import Path
from urllib.parse import urlsplit

from tests.support import MockBurrowServer, json_response


def process_handler(path: str, headers):
    path_only = urlsplit(path).path
    if path_only == "/api/meta":
        return json_response({"name": "burrow", "readOnly": True})
    if path_only == "/api/yarn/apps":
        return json_response({"apps": {"app": [{"id": "application_1_1", "name": "demo"}]}})
    return json_response({"error": {"message": "not found"}}, status=404)


class ProcessStdioTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.server = MockBurrowServer(process_handler)
        cls.server.__enter__()

    @classmethod
    def tearDownClass(cls) -> None:
        cls.server.__exit__(None, None, None)

    def test_real_stdio_process_calls_burrow(self) -> None:
        root = Path(__file__).resolve().parents[1]
        env = dict(os.environ)
        env.update(
            {
                "BURROW_BASE_URL": self.server.base_url,
                "NO_PROXY": "127.0.0.1,localhost",
                "no_proxy": "127.0.0.1,localhost",
                "PYTHONPATH": str(root)
                + (os.pathsep + env["PYTHONPATH"] if env.get("PYTHONPATH") else ""),
            }
        )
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
        stdin = "".join(json.dumps(message) + "\n" for message in messages)
        completed = subprocess.run(
            [sys.executable, "-m", "burrow_mcp"],
            input=stdin,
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
        root = Path(__file__).resolve().parents[1]
        env = dict(os.environ)
        env.update(
            {
                "BURROW_BASE_URL": self.server.base_url,
                "NO_PROXY": "127.0.0.1,localhost",
                "no_proxy": "127.0.0.1,localhost",
                "PYTHONPATH": str(root)
                + (os.pathsep + env["PYTHONPATH"] if env.get("PYTHONPATH") else ""),
            }
        )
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


if __name__ == "__main__":
    unittest.main()
