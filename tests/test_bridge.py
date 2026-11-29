from __future__ import annotations

import io
import unittest
from unittest.mock import patch

from burrow_mcp.bridge import _responses, run_bridge
from burrow_mcp.errors import HttpError
from burrow_mcp.transport import HttpResponse


class FakeClient:
    def __init__(self, responses):
        self.responses = list(responses)
        self.calls = []

    def _request_url(self, url, **kwargs):
        self.calls.append((url, kwargs))
        response = self.responses.pop(0)
        if isinstance(response, Exception):
            raise response
        return response


class BridgeTests(unittest.TestCase):
    def test_run_bridge_posts_and_writes_response(self) -> None:
        client = FakeClient(
            [
                HttpResponse(
                    200,
                    {"content-type": "application/json"},
                    b'{"jsonrpc":"2.0","id":1,"result":{"ok":true}}',
                ),
                HttpResponse(202, {}, b""),
                HttpResponse(200, {}, b""),
            ]
        )
        stdin = io.StringIO(
            "\n"
            '{"jsonrpc":"2.0","id":1,"method":"initialize"}\n'
            '{"jsonrpc":"2.0","method":"notifications/initialized"}\n'
            '{"jsonrpc":"2.0","id":2,"method":"empty"}\n'
        )
        stdout = io.StringIO()
        stderr = io.StringIO()
        with (
            patch("burrow_mcp.bridge.BurrowClient", return_value=client),
            patch("burrow_mcp.bridge.CurlTransport"),
        ):
            self.assertEqual(
                run_bridge(
                    "http://mcp.example/mcp",
                    environ={"BURROW_BASE_URL": "http://mcp.example/mcp"},
                    stdin=stdin,
                    stdout=stdout,
                    stderr=stderr,
                ),
                0,
            )
        self.assertEqual(
            stdout.getvalue(),
            '{"jsonrpc":"2.0","id":1,"result":{"ok":true}}\n',
        )
        self.assertEqual(client.calls[0][1]["method"], "POST")
        self.assertIn(b"initialize", client.calls[0][1]["body"])
        self.assertEqual(client.calls[1][1]["method"], "POST")
        self.assertEqual(client.calls[2][1]["method"], "POST")
        self.assertEqual(stderr.getvalue(), "")

    def test_run_bridge_parse_error_and_request_error(self) -> None:
        client = FakeClient([HttpError(502, "bad", "http://mcp.example")])
        stdin = io.StringIO('{"jsonrpc":"2.0","id":1,"method":"x"}\n{bad}\n')
        stdout = io.StringIO()
        stderr = io.StringIO()
        with (
            patch("burrow_mcp.bridge.BurrowClient", return_value=client),
            patch("burrow_mcp.bridge.CurlTransport"),
        ):
            run_bridge(
                "http://mcp.example/mcp",
                environ={"BURROW_BASE_URL": "http://mcp.example/mcp"},
                stdin=stdin,
                stdout=stdout,
                stderr=stderr,
            )
        outputs = stdout.getvalue().splitlines()
        self.assertEqual(len(outputs), 2)
        self.assertIn("502", outputs[0])
        self.assertIn("-32603", outputs[1])

    def test_run_bridge_notification_error_goes_to_stderr(self) -> None:
        client = FakeClient([HttpError(502, "bad", "http://mcp.example")])
        stdin = io.StringIO('{"jsonrpc":"2.0","method":"notifications/initialized"}\n')
        stdout = io.StringIO()
        stderr = io.StringIO()
        with (
            patch("burrow_mcp.bridge.BurrowClient", return_value=client),
            patch("burrow_mcp.bridge.CurlTransport"),
        ):
            run_bridge(
                "http://mcp.example/mcp",
                environ={"BURROW_BASE_URL": "http://mcp.example/mcp"},
                stdin=stdin,
                stdout=stdout,
                stderr=stderr,
            )
        self.assertEqual(stdout.getvalue(), "")
        self.assertIn("502", stderr.getvalue())

    def test_sse_and_empty_responses(self) -> None:
        self.assertEqual(
            _responses(b"", "application/json"),
            [""],
        )
        self.assertEqual(
            _responses(
                b'event: message\ndata: {"id":1}\n\nevent: message\ndata: {"id":2}\n\n',
                "text/event-stream",
            ),
            ['{"id":1}', '{"id":2}'],
        )
        self.assertEqual(_responses(b": heartbeat\n\n", "text/event-stream"), [])
