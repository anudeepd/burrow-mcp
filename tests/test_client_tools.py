from __future__ import annotations

import json
import os
import tempfile
import unittest
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from burrow_mcp.client import BurrowClient, _container_items
from burrow_mcp.errors import ValidationError
from burrow_mcp.server import McpServer
from burrow_mcp.settings import Settings
from burrow_mcp.tools import build_tool_registry
from burrow_mcp.transport import CurlTransport
from tests.support import MockBurrowServer, json_response, text_response


def burrow_handler(path: str, headers):
    split = urlsplit(path)
    path_only = split.path
    if path_only == "/api/healthz":
        return text_response(b"ok")
    if path_only == "/api/system":
        return json_response({"process": {"version": "0.1.0"}})
    if path_only == "/api/meta":
        return json_response({"name": "burrow", "readOnly": True})
    if path_only == "/api/yarn/metrics":
        return json_response({"clusterMetrics": {"appsRunning": 2}})
    if path_only == "/api/spark/application_1_1/jobs":
        return json_response([{"jobId": 1, "status": "SUCCEEDED"}])
    if path_only == "/api/spark/application_1_1/logs":
        return text_response(
            b"PK\x03\x04binary",
            headers={"Content-Type": "application/zip"},
        )
    if path_only == "/api/spark/application_1_1/logs-big":
        return text_response(
            b"Z" * 200000,
            headers={"Content-Type": "application/zip"},
        )
    if path_only == "/api/rm/stacks":
        return text_response(b"main thread\n")
    if path_only == "/api/nm/node1:8042/containers":
        return json_response({"containers": {"container": []}})
    if path_only == "/api/events":
        return text_response(
            b'event: hello\ndata: {"topics":["yarn/metrics"]}\n\n'
            b'event: invalidate\ndata: {"topic":"yarn/metrics"}\n\n'
            b": heartbeat\n\n",
            headers={"Content-Type": "text/event-stream"},
        )
    if path_only == "/api/yarn/apps":
        return json_response({"apps": {"app": []}, "path": path})
    if path_only == "/api/yarn/apps/application_1_1":
        return json_response({"id": "application_1_1"})
    if path_only == "/api/yarn/apps/application_404":
        return json_response(
            {"error": {"message": "Bearer super-secret should not leak"}},
            status=404,
        )
    if path_only == "/api/yarn/apps/application_1_1/appattempts":
        return json_response({"attempts": []})
    if path_only == ("/api/yarn/apps/application_1_1/appattempts/appattempt_1_1_000001/containers"):
        return json_response({"containers": []})
    if path_only == ("/api/yarn/apps/application_2_1/appattempts/appattempt_2_1_000001/containers"):
        return json_response(
            {
                "containers": {
                    "container": [
                        {"id": "container_2_1_01_000001"},
                        {"id": "container_2_1_01_000002"},
                        {"id": "container_2_1_01_000003"},
                    ]
                }
            }
        )
    if path_only == ("/api/yarn/apps/application_3_1/appattempts/appattempt_3_1_000001/containers"):
        return json_response(
            {"containers": [{"id": "container_3_1_01_000001"}, {"id": "container_3_1_01_000002"}]}
        )
    if path_only == ("/api/yarn/apps/application_4_1/appattempts/appattempt_4_1_000001/containers"):
        return json_response({"container": [{"id": "container_4_1_01_000001"}]})
    if path_only == "/api/logs/containers/container_1_1_01_000001":
        return json_response(
            {
                "source": "nm",
                "files": [{"name": "stdout"}, {"name": "stderr"}],
            }
        )
    if path_only == "/api/logs/containers/container_1_1_01_000001/files/stdout":
        return text_response(
            b"stdout text\n",
            headers={
                "x-burrow-log-size": "12",
                "x-burrow-log-start": "0",
                "x-burrow-log-end": "12",
                "x-burrow-log-source": "nm",
            },
        )
    if path_only == "/api/logs/containers/container_1_1_01_000001/files/stderr":
        return text_response(
            b"stderr text\n",
            headers={
                "x-burrow-log-size": "12",
                "x-burrow-log-start": "0",
                "x-burrow-log-end": "12",
                "x-burrow-log-source": "nm",
            },
        )
    if path_only == "/api/logs/containers/container_1_1_01_000001/files/big":
        return text_response(
            b"x" * 210000,
            headers={
                "x-burrow-log-size": "210000",
                "x-burrow-log-start": "0",
                "x-burrow-log-end": "210000",
            },
        )
    return json_response({"error": {"message": "not found"}}, status=404)


class ClientToolTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.server = MockBurrowServer(burrow_handler)
        cls.server.__enter__()

    @classmethod
    def tearDownClass(cls) -> None:
        cls.server.__exit__(None, None, None)

    def setUp(self) -> None:
        self.server.requests.clear()
        env = {
            "BURROW_BASE_URL": self.server.base_url,
            "BURROW_AUTHORIZATION": "Bearer super-secret",
        }
        self.settings = Settings.from_env(env)
        curl_env = dict(os.environ)
        curl_env["NO_PROXY"] = "127.0.0.1,localhost"
        curl_env["no_proxy"] = "127.0.0.1,localhost"
        self.client = BurrowClient(self.settings, transport=CurlTransport(environ=curl_env))
        self.registry = build_tool_registry(self.client)
        self.mcp = McpServer(self.registry)

    def _call(self, name: str, arguments: dict) -> dict:
        response = json.loads(
            self.mcp.handle_line(
                json.dumps(
                    {
                        "jsonrpc": "2.0",
                        "id": 1,
                        "method": "tools/call",
                        "params": {"name": name, "arguments": arguments},
                    }
                )
            )
        )
        return response["result"]

    def _payload(self, name: str, arguments: dict) -> dict:
        result = self._call(name, arguments)
        self.assertFalse(result["isError"], result["content"][0]["text"])
        return json.loads(result["content"][0]["text"])

    @staticmethod
    def _call_server(server: McpServer, name: str, arguments: dict) -> dict:
        response = json.loads(
            server.handle_line(
                json.dumps(
                    {
                        "jsonrpc": "2.0",
                        "id": 99,
                        "method": "tools/call",
                        "params": {"name": name, "arguments": arguments},
                    }
                )
            )
        )
        return response["result"]

    def test_app_list_clamps_limit_and_encodes_filters(self) -> None:
        payload = self._payload(
            "burrow_list_apps",
            {
                "limit": 5000,
                "offset": 2,
                "states": "RUNNING,ACCEPTED",
                "user": "alice bob",
                "queue": "default",
                "name": "job/name",
            },
        )
        self.assertEqual(payload["path"], payload["path"])
        raw_path = self.server.requests[-1]
        query = parse_qs(urlsplit(raw_path).query, keep_blank_values=True)
        self.assertEqual(query["window"], ["1"])
        self.assertEqual(query["limit"], ["1000"])
        self.assertEqual(query["offset"], ["2"])
        self.assertEqual(query["states"], ["RUNNING,ACCEPTED"])
        self.assertEqual(query["user"], ["alice bob"])
        self.assertIn("states=RUNNING%2CACCEPTED", raw_path)
        self.assertIn("user=alice%20bob", raw_path)

    def test_app_list_clamps_zero_to_one(self) -> None:
        self._payload("burrow_list_apps", {"limit": 0})
        query = parse_qs(urlsplit(self.server.requests[-1]).query)
        self.assertEqual(query["limit"], ["1"])

    def test_app_detail_attempts_and_containers(self) -> None:
        self.assertEqual(
            self._payload("burrow_get_app", {"app_id": "application_1_1"})["id"],
            "application_1_1",
        )
        self.assertEqual(
            self._payload("burrow_list_attempts", {"app_id": "application_1_1"})["attempts"],
            [],
        )
        containers = self._payload(
            "burrow_list_containers",
            {
                "app_id": "application_1_1",
                "attempt_id": "appattempt_1_1_000001",
            },
        )
        self.assertEqual(containers["containers"], [])
        self.assertEqual(containers["total"], 0)
        self.assertFalse(containers["hasMore"])

    def test_container_pages_report_total_and_has_more(self) -> None:
        first = self._payload(
            "burrow_list_containers",
            {
                "app_id": "application_2_1",
                "attempt_id": "appattempt_2_1_000001",
                "limit": 2,
                "offset": 0,
            },
        )
        self.assertEqual(first["limit"], 2)
        self.assertEqual(first["total"], 3)
        self.assertTrue(first["hasMore"])
        self.assertEqual(
            [item["id"] for item in first["containers"]],
            ["container_2_1_01_000001", "container_2_1_01_000002"],
        )

        second = self._payload(
            "burrow_list_containers",
            {
                "app_id": "application_2_1",
                "attempt_id": "appattempt_2_1_000001",
                "limit": 2,
                "offset": 2,
            },
        )
        self.assertEqual(second["offset"], 2)
        self.assertFalse(second["hasMore"])
        self.assertEqual(
            [item["id"] for item in second["containers"]],
            ["container_2_1_01_000003"],
        )

        clamped = self._payload(
            "burrow_list_containers",
            {
                "app_id": "application_2_1",
                "attempt_id": "appattempt_2_1_000001",
                "limit": 9999,
            },
        )
        self.assertEqual(clamped["limit"], 100)
        self.assertFalse(clamped["hasMore"])

        zero = self._payload(
            "burrow_list_containers",
            {
                "app_id": "application_2_1",
                "attempt_id": "appattempt_2_1_000001",
                "limit": 0,
            },
        )
        self.assertEqual(zero["limit"], 1)

        past = self._payload(
            "burrow_list_containers",
            {
                "app_id": "application_2_1",
                "attempt_id": "appattempt_2_1_000001",
                "offset": 99,
            },
        )
        self.assertEqual(past["containers"], [])
        self.assertFalse(past["hasMore"])

    def test_container_shapes(self) -> None:
        cases = [
            ([{"id": "a"}], [{"id": "a"}]),
            ("not a dict", []),
            ({"containers": {"container": [{"id": "a"}]}}, [{"id": "a"}]),
            ({"containers": {"container": "bad"}}, []),
            ({"containers": [{"id": "a"}]}, [{"id": "a"}]),
            ({"containers": None, "container": [{"id": "a"}]}, [{"id": "a"}]),
            ({"containers": None}, []),
            ({"container": "bad"}, []),
        ]
        for payload, expected in cases:
            with self.subTest(payload=payload):
                self.assertEqual(_container_items(payload), expected)

        listed = self._payload(
            "burrow_list_containers",
            {
                "app_id": "application_3_1",
                "attempt_id": "appattempt_3_1_000001",
            },
        )
        self.assertEqual(
            [item["id"] for item in listed["containers"]],
            ["container_3_1_01_000001", "container_3_1_01_000002"],
        )

        bare = self._payload(
            "burrow_list_containers",
            {
                "app_id": "application_4_1",
                "attempt_id": "appattempt_4_1_000001",
            },
        )
        self.assertEqual(
            [item["id"] for item in bare["containers"]],
            ["container_4_1_01_000001"],
        )

    def test_container_page_argument_validation(self) -> None:
        for arguments in (
            {"limit": True},
            {"offset": True},
            {"offset": -1},
        ):
            with self.assertRaises(ValidationError):
                self.client.list_containers("application_1_1", "appattempt_1_1_000001", **arguments)

    def test_log_listing(self) -> None:
        payload = self._payload(
            "burrow_list_log_files",
            {
                "container_id": "container_1_1_01_000001",
                "node": "node1:8042",
                "user": "alice",
                "app": "application_1_1",
            },
        )
        self.assertEqual(payload["source"], "nm")
        query = parse_qs(urlsplit(self.server.requests[-1]).query)
        self.assertEqual(query["node"], ["node1:8042"])
        self.assertEqual(query["user"], ["alice"])

    def test_health_system_and_all_surface_tools(self) -> None:
        health = self._payload("burrow_health", {})
        self.assertEqual(health["text"], "ok")
        system = self._payload("burrow_system", {})
        self.assertEqual(system["process"]["version"], "0.1.0")

        yarn = self._payload("burrow_yarn_get", {"path": "metrics"})
        self.assertEqual(yarn["json"]["clusterMetrics"]["appsRunning"], 2)
        spark = self._payload("burrow_spark_get", {"path": "application_1_1/jobs"})
        self.assertEqual(spark["json"][0]["jobId"], 1)
        archive = self._payload("burrow_spark_get", {"path": "application_1_1/logs"})
        self.assertTrue(archive["binary"])
        self.assertIn("base64", archive)
        rm = self._payload("burrow_rm_get", {"path": "stacks"})
        self.assertEqual(rm["text"], "main thread\n")
        nm = self._payload("burrow_nm_get", {"path": "node1:8042/containers"})
        self.assertEqual(nm["json"]["containers"]["container"], [])
        logs = self._payload(
            "burrow_logs_get",
            {"path": "containers/container_1_1_01_000001/files/stdout"},
        )
        self.assertEqual(logs["text"], "stdout text\n")

    def test_surface_query_values_are_encoded(self) -> None:
        self._payload(
            "burrow_yarn_get",
            {
                "path": "apps",
                "query": {"states": "RUNNING,ACCEPTED", "limit": 5},
            },
        )
        query = parse_qs(urlsplit(self.server.requests[-1]).query)
        self.assertEqual(query["states"], ["RUNNING,ACCEPTED"])
        self.assertEqual(query["limit"], ["5"])

    def test_download_tool_saves_binary_and_avoids_overwrite(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            settings = Settings.from_env(
                {
                    "BURROW_BASE_URL": self.server.base_url,
                    "BURROW_DOWNLOAD_DIR": directory,
                    "BURROW_MAX_DOWNLOAD_BYTES": "500000",
                }
            )
            curl_env = dict(os.environ)
            curl_env["NO_PROXY"] = "127.0.0.1,localhost"
            curl_env["no_proxy"] = "127.0.0.1,localhost"
            client = BurrowClient(settings, transport=CurlTransport(environ=curl_env))
            server = McpServer(build_tool_registry(client))
            first = self._call_server(
                server,
                "burrow_download",
                {
                    "surface": "spark",
                    "path": "application_1_1/logs-big",
                    "filename": "event-log.zip",
                },
            )
            self.assertFalse(first["isError"], first["content"][0]["text"])
            first_payload = json.loads(first["content"][0]["text"])
            first_path = Path(first_payload["file"])
            self.assertTrue(first_path.exists())
            self.assertEqual(first_path.read_bytes(), b"Z" * 200000)
            self.assertEqual(first_payload["size"], 200000)

            second = self._call_server(
                server,
                "burrow_download",
                {
                    "surface": "spark",
                    "path": "application_1_1/logs-big",
                    "filename": "event-log.zip",
                },
            )
            second_payload = json.loads(second["content"][0]["text"])
            self.assertNotEqual(first_payload["file"], second_payload["file"])
            self.assertTrue(Path(second_payload["file"]).exists())

    def test_download_rejects_path_filename(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            settings = Settings.from_env(
                {
                    "BURROW_BASE_URL": self.server.base_url,
                    "BURROW_DOWNLOAD_DIR": directory,
                }
            )
            curl_env = dict(os.environ)
            curl_env["NO_PROXY"] = "127.0.0.1,localhost"
            curl_env["no_proxy"] = "127.0.0.1,localhost"
            client = BurrowClient(settings, transport=CurlTransport(environ=curl_env))
            server = McpServer(build_tool_registry(client))
            result = self._call_server(
                server,
                "burrow_download",
                {
                    "surface": "spark",
                    "path": "application_1_1/logs-big",
                    "filename": "../event-log.zip",
                },
            )
            self.assertTrue(result["isError"])
            self.assertEqual(list(Path(directory).iterdir()), [])

    @unittest.skipUnless(os.name == "posix", "POSIX directory modes only")
    def test_download_preserves_existing_directory_mode(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            os.chmod(directory, 0o755)
            settings = Settings.from_env(
                {
                    "BURROW_BASE_URL": self.server.base_url,
                    "BURROW_DOWNLOAD_DIR": directory,
                }
            )
            curl_env = dict(os.environ)
            curl_env["NO_PROXY"] = "127.0.0.1,localhost"
            curl_env["no_proxy"] = "127.0.0.1,localhost"
            client = BurrowClient(settings, transport=CurlTransport(environ=curl_env))
            server = McpServer(build_tool_registry(client))
            result = self._call_server(
                server,
                "burrow_download",
                {
                    "surface": "spark",
                    "path": "application_1_1/logs-big",
                    "filename": "event-log.zip",
                },
            )
            self.assertFalse(result["isError"], result["content"][0]["text"])
            self.assertEqual(Path(directory).stat().st_mode & 0o777, 0o755)
            downloaded = Path(json.loads(result["content"][0]["text"])["file"])
            self.assertEqual(downloaded.stat().st_mode & 0o777, 0o600)

    def test_download_size_limit_leaves_no_partial_file(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            settings = Settings.from_env(
                {
                    "BURROW_BASE_URL": self.server.base_url,
                    "BURROW_DOWNLOAD_DIR": directory,
                    "BURROW_MAX_DOWNLOAD_BYTES": "1000",
                }
            )
            curl_env = dict(os.environ)
            curl_env["NO_PROXY"] = "127.0.0.1,localhost"
            curl_env["no_proxy"] = "127.0.0.1,localhost"
            client = BurrowClient(settings, transport=CurlTransport(environ=curl_env))
            server = McpServer(build_tool_registry(client))
            result = self._call_server(
                server,
                "burrow_download",
                {
                    "surface": "spark",
                    "path": "application_1_1/logs-big",
                    "filename": "event-log.zip",
                },
            )
            self.assertTrue(result["isError"])
            self.assertEqual(list(Path(directory).iterdir()), [])

    def test_events_tool_encodes_topics_and_limits_frames(self) -> None:
        payload = self._payload(
            "burrow_events",
            {
                "topics": ["yarn/metrics", "yarn/apps?states=RUNNING"],
                "timeout_seconds": 1,
                "max_events": 1,
            },
        )
        self.assertEqual(len(payload["events"]), 1)
        self.assertTrue(payload["truncated"])
        raw_path = self.server.requests[-1]
        self.assertIn(
            "topics=yarn%2Fmetrics,yarn%2Fapps%3Fstates%3DRUNNING",
            raw_path,
        )

    def test_surface_path_validation_rejects_traversal_and_queries(self) -> None:
        before = len(self.server.requests)
        for path in (
            "../etc",
            "/api/yarn/metrics",
            "metrics?debug=1",
            "metrics%2Fapps",
            "metrics\\apps",
            "metrics//apps",
        ):
            result = self._call("burrow_yarn_get", {"path": path})
            self.assertTrue(result["isError"], path)
        self.assertEqual(len(self.server.requests), before)

    def test_stdout_and_stderr_reads(self) -> None:
        stdout = self._payload(
            "burrow_read_log",
            {
                "container_id": "container_1_1_01_000001",
                "file": "stdout",
            },
        )
        self.assertEqual(stdout["text"], "stdout text\n")
        self.assertEqual(stdout["headers"]["x-burrow-log-size"], "12")
        stderr = self._payload(
            "burrow_read_log",
            {
                "container_id": "container_1_1_01_000001",
                "file": "stderr",
            },
        )
        self.assertEqual(stderr["text"], "stderr text\n")
        self.assertEqual(stderr["headers"]["x-burrow-log-source"], "nm")

    def test_default_tail_and_explicit_range(self) -> None:
        self._payload(
            "burrow_read_log",
            {
                "container_id": "container_1_1_01_000001",
                "file": "stdout",
            },
        )
        query = parse_qs(urlsplit(self.server.requests[-1]).query)
        self.assertEqual(query["tail"], ["20000"])
        self._payload(
            "burrow_read_log",
            {
                "container_id": "container_1_1_01_000001",
                "file": "stdout",
                "offset": 4,
                "length": 10,
            },
        )
        query = parse_qs(urlsplit(self.server.requests[-1]).query)
        self.assertEqual(query["offset"], ["4"])
        self.assertEqual(query["length"], ["10"])
        self.assertNotIn("tail", query)

    def test_tail_and_range_rules(self) -> None:
        before = len(self.server.requests)
        result = self._call(
            "burrow_read_log",
            {
                "container_id": "container_1_1_01_000001",
                "file": "stdout",
                "tail": 10,
                "offset": 0,
            },
        )
        self.assertTrue(result["isError"])
        result = self._call(
            "burrow_read_log",
            {
                "container_id": "container_1_1_01_000001",
                "file": "stdout",
                "offset": 0,
            },
        )
        self.assertTrue(result["isError"])
        result = self._call(
            "burrow_read_log",
            {
                "container_id": "container_1_1_01_000001",
                "file": "stdout",
                "length": 1048577,
            },
        )
        self.assertTrue(result["isError"])
        self.assertEqual(len(self.server.requests), before)

    def test_identifier_and_file_validation(self) -> None:
        before = len(self.server.requests)
        for arguments in (
            {"app_id": "../application"},
            {"app_id": "application with space"},
        ):
            result = self._call("burrow_get_app", arguments)
            self.assertTrue(result["isError"])
        result = self._call(
            "burrow_read_log",
            {"container_id": "container_1_1_01_000001", "file": "../stdout"},
        )
        self.assertTrue(result["isError"])
        result = self._call("burrow_list_log_files", {"container_id": "bad/container"})
        self.assertTrue(result["isError"])
        self.assertEqual(len(self.server.requests), before)

    def test_http_error_mapping_redacts_authorization(self) -> None:
        result = self._call("burrow_get_app", {"app_id": "application_404"})
        self.assertTrue(result["isError"])
        payload = json.loads(result["content"][0]["text"])
        self.assertEqual(payload["error"]["status"], 404)
        self.assertIn("detail", payload["error"])
        self.assertNotIn("super-secret", result["content"][0]["text"])

    def test_unknown_argument_is_rejected(self) -> None:
        result = self._call("burrow_meta", {"extra": True})
        self.assertTrue(result["isError"])
        payload = json.loads(result["content"][0]["text"])
        self.assertEqual(payload["error"]["code"], "invalid_argument")

    def test_large_log_text_is_capped_and_marked(self) -> None:
        result = self._call(
            "burrow_read_log",
            {
                "container_id": "container_1_1_01_000001",
                "file": "big",
            },
        )
        self.assertFalse(result["isError"])
        text = result["content"][0]["text"]
        self.assertLessEqual(len(text), 200000)
        payload = json.loads(text)
        self.assertTrue(payload["truncated"])
        self.assertTrue(payload["textTruncated"])
        self.assertEqual(payload["headers"]["x-burrow-log-size"], "210000")


if __name__ == "__main__":
    unittest.main()
