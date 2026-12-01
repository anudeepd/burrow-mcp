from __future__ import annotations

import io
import json
import unittest

from burrow_mcp.errors import HttpError, ValidationError
from burrow_mcp.server import McpServer
from burrow_mcp.tools import build_tool_registry


class FakeClient:
    def meta(self):
        return {"name": "burrow", "readOnly": True}

    def list_apps(self, **kwargs):
        return {"apps": {"app": []}, "kwargs": kwargs}

    def get_app(self, app_id):
        return {"id": app_id}

    def list_attempts(self, app_id):
        return {"attempts": []}

    def list_containers(self, app_id, attempt_id, limit=50, offset=0):
        return {
            "containers": [],
            "offset": offset,
            "limit": limit,
            "total": 0,
            "hasMore": False,
        }

    def list_log_files(self, container_id, **kwargs):
        return {"files": []}

    def read_log(self, *args, **kwargs):
        raise ValidationError("not used")

    def health(self):
        return {"status": 200, "text": "ok"}

    def system(self):
        return {"process": {"version": "0.1.0"}}

    def surface_get(self, surface, path, query=None):
        return {"surface": surface, "path": path, "json": {"ok": True}}

    def events(self, topics, timeout_seconds=10, max_events=50):
        return {"events": [], "truncated": False}

    def download_surface(self, surface, path, query=None, filename=None):
        return {"file": "/tmp/download", "size": 1, "sha256": "0" * 64}


class ErrorClient(FakeClient):
    def meta(self):
        raise HttpError(404, "not found without secrets", "/api/meta")


class McpTests(unittest.TestCase):
    def _server(self, client=None) -> McpServer:
        return McpServer(build_tool_registry(client or FakeClient()))

    def test_initialize_and_tools_list(self) -> None:
        server = self._server()
        initialize = json.loads(
            server.handle_line(
                json.dumps(
                    {
                        "jsonrpc": "2.0",
                        "id": 1,
                        "method": "initialize",
                        "params": {"protocolVersion": "2025-06-18"},
                    }
                )
            )
        )
        self.assertEqual(initialize["result"]["protocolVersion"], "2025-06-18")
        self.assertEqual(
            initialize["result"]["serverInfo"], {"name": "burrow-mcp", "version": "0.1.0"}
        )
        tools = json.loads(
            server.handle_line(json.dumps({"jsonrpc": "2.0", "id": 2, "method": "tools/list"}))
        )
        names = [tool["name"] for tool in tools["result"]["tools"]]
        self.assertEqual(
            names,
            [
                "burrow_health",
                "burrow_system",
                "burrow_meta",
                "burrow_list_apps",
                "burrow_get_app",
                "burrow_list_attempts",
                "burrow_list_containers",
                "burrow_list_log_files",
                "burrow_read_log",
                "burrow_yarn_get",
                "burrow_spark_get",
                "burrow_rm_get",
                "burrow_nm_get",
                "burrow_logs_get",
                "burrow_download",
                "burrow_events",
            ],
        )

    def test_unsupported_protocol_uses_latest(self) -> None:
        server = self._server()
        response = json.loads(
            server.handle_line(
                json.dumps(
                    {
                        "jsonrpc": "2.0",
                        "id": 1,
                        "method": "initialize",
                        "params": {"protocolVersion": "1999-01-01"},
                    }
                )
            )
        )
        self.assertEqual(response["result"]["protocolVersion"], "2025-11-25")

    def test_tool_call_returns_json_text(self) -> None:
        server = self._server()
        response = json.loads(
            server.handle_line(
                json.dumps(
                    {
                        "jsonrpc": "2.0",
                        "id": 4,
                        "method": "tools/call",
                        "params": {"name": "burrow_meta", "arguments": {}},
                    }
                )
            )
        )
        result = response["result"]
        self.assertFalse(result["isError"])
        self.assertEqual(json.loads(result["content"][0]["text"])["name"], "burrow")

    def test_tool_call_error_is_json(self) -> None:
        server = self._server(ErrorClient())
        response = json.loads(
            server.handle_line(
                json.dumps(
                    {
                        "jsonrpc": "2.0",
                        "id": 5,
                        "method": "tools/call",
                        "params": {"name": "burrow_meta", "arguments": {}},
                    }
                )
            )
        )
        result = response["result"]
        self.assertTrue(result["isError"])
        payload = json.loads(result["content"][0]["text"])
        self.assertEqual(payload["error"]["status"], 404)

    def test_run_writes_only_protocol_frames(self) -> None:
        server = self._server()
        messages = [
            {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}},
            {"jsonrpc": "2.0", "method": "notifications/initialized"},
            {"jsonrpc": "2.0", "id": 2, "method": "ping"},
            {"jsonrpc": "2.0", "id": 3, "method": "shutdown"},
        ]
        stdin = io.StringIO("".join(json.dumps(item) + "\n" for item in messages))
        stdout = io.StringIO()
        self.assertEqual(server.run(stdin, stdout), 0)
        lines = stdout.getvalue().splitlines()
        self.assertEqual(len(lines), 3)
        for line in lines:
            self.assertEqual(json.loads(line)["jsonrpc"], "2.0")

    def test_parse_error_and_unknown_method(self) -> None:
        server = self._server()
        parse = json.loads(server.handle_line("{"))
        self.assertEqual(parse["error"]["code"], -32700)
        unknown = json.loads(
            server.handle_line(json.dumps({"jsonrpc": "2.0", "id": 8, "method": "no/such"}))
        )
        self.assertEqual(unknown["error"]["code"], -32601)


if __name__ == "__main__":
    unittest.main()
