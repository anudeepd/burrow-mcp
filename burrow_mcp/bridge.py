"""stdio-to-HTTP bridge for clients that cannot proxy remote MCP connections."""

from __future__ import annotations

import json
import os
import sys
from typing import Mapping, Optional, TextIO

from .client import BurrowClient
from .errors import BurrowMcpError
from .settings import Settings
from .transport import CurlTransport


def _error(request_id: object, message: str) -> dict:
    return {
        "jsonrpc": "2.0",
        "id": request_id,
        "error": {"code": -32603, "message": message},
    }


def _responses(body: bytes, content_type: str) -> list:
    if "text/event-stream" not in content_type.lower():
        return [body.decode("utf-8")]
    messages = []
    for frame in body.decode("utf-8", "replace").replace("\r\n", "\n").split("\n\n"):
        data = [line[5:].strip() for line in frame.splitlines() if line.startswith("data:")]
        if data:
            messages.append("\n".join(data))
    return messages


def run_bridge(
    url: str,
    environ: Optional[Mapping[str, str]] = None,
    stdin: Optional[TextIO] = None,
    stdout: Optional[TextIO] = None,
    stderr: Optional[TextIO] = None,
) -> int:
    stdin = stdin or sys.stdin
    stdout = stdout or sys.stdout
    stderr = stderr or sys.stderr
    environment = dict(environ or os.environ)
    environment["BURROW_BASE_URL"] = url
    settings = Settings.from_env(environment)
    client = BurrowClient(settings, transport=CurlTransport())

    for line in stdin:
        stripped = line.strip()
        if not stripped:
            continue
        try:
            message = json.loads(stripped)
        except ValueError:
            stdout.write(json.dumps(_error(None, "Parse error"), separators=(",", ":")) + "\n")
            stdout.flush()
            continue
        request_id = message.get("id") if isinstance(message, dict) else None
        try:
            response = client._request_url(
                url,
                method="POST",
                body=json.dumps(message, separators=(",", ":")).encode("utf-8"),
                extra_headers={
                    "Content-Type": "application/json",
                    "Accept": "application/json, text/event-stream",
                },
            )
        except BurrowMcpError as exc:
            if request_id is not None:
                stdout.write(json.dumps(_error(request_id, str(exc)), separators=(",", ":")) + "\n")
                stdout.flush()
            else:
                print("burrow-mcp bridge: {0}".format(exc), file=stderr)
            continue
        if request_id is None:
            continue
        for response_text in _responses(
            response.body,
            response.headers.get("content-type", ""),
        ):
            if response_text.strip():
                stdout.write(response_text.strip() + "\n")
                stdout.flush()
    return 0
