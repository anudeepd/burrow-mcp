"""Newline-delimited JSON-RPC MCP server."""

from __future__ import annotations

import json
import logging
import sys
import traceback
from typing import Any, Dict, Mapping, Optional, TextIO

from . import __version__
from .errors import (
    CredentialError,
    HttpError,
    InvalidResponseError,
    TransportError,
    ValidationError,
)
from .tools import ToolRegistry, cap_tool_text

LOGGER = logging.getLogger(__name__)
SUPPORTED_PROTOCOL_VERSIONS = (
    "2025-11-25",
    "2025-06-18",
    "2025-03-26",
    "2024-11-05",
    "2024-10-07",
)
LATEST_PROTOCOL_VERSION = SUPPORTED_PROTOCOL_VERSIONS[0]


class McpServer:
    def __init__(self, registry: ToolRegistry) -> None:
        self.registry = registry
        self.stop = False
        self.protocol_version: Optional[str] = None

    @staticmethod
    def _response(request_id: Any, result: Any) -> Dict[str, Any]:
        return {"jsonrpc": "2.0", "id": request_id, "result": result}

    @staticmethod
    def _error(request_id: Any, code: int, message: str) -> Dict[str, Any]:
        return {
            "jsonrpc": "2.0",
            "id": request_id,
            "error": {"code": code, "message": message},
        }

    @staticmethod
    def _tool_error_payload(exc: Exception) -> Dict[str, Any]:
        if isinstance(exc, HttpError):
            return exc.as_json()
        if isinstance(exc, InvalidResponseError):
            return {
                "error": {
                    "code": "invalid_json",
                    "message": "Burrow returned invalid JSON",
                    "status": exc.status,
                    "detail": exc.detail,
                }
            }
        if isinstance(exc, ValidationError):
            return {
                "error": {
                    "code": "invalid_argument",
                    "message": str(exc),
                }
            }
        if isinstance(exc, CredentialError):
            return {
                "error": {
                    "code": "credential_error",
                    "message": str(exc),
                }
            }
        if isinstance(exc, TransportError):
            return {
                "error": {
                    "code": "transport_error",
                    "message": str(exc),
                }
            }
        LOGGER.error("Unexpected tool failure\n%s", traceback.format_exc())
        return {
            "error": {
                "code": "internal_error",
                "message": "Internal tool error",
            }
        }

    def _tool_result(self, request_id: Any, params: Mapping[str, Any]) -> Dict[str, Any]:
        try:
            name = params.get("name")
            if not isinstance(name, str) or not name:
                raise ValidationError("tools/call requires a tool name")
            arguments = params.get("arguments", {})
            if not isinstance(arguments, dict):
                raise ValidationError("tools/call arguments must be an object")
            value = self.registry.call(name, arguments)
            text = cap_tool_text(value)
            is_error = False
        except Exception as exc:
            text = cap_tool_text(self._tool_error_payload(exc))
            is_error = True
        return self._response(
            request_id,
            {
                "content": [{"type": "text", "text": text}],
                "isError": is_error,
            },
        )

    def handle_message(self, message: Any) -> Optional[Dict[str, Any]]:
        if not isinstance(message, dict) or message.get("jsonrpc") != "2.0":
            return self._error(None, -32600, "Invalid Request")

        method = message.get("method")
        request_id_present = "id" in message
        request_id = message.get("id")
        params = message.get("params") or {}
        if not isinstance(params, dict):
            if request_id_present:
                return self._error(request_id, -32602, "Invalid params")
            return None

        if not isinstance(method, str):
            if request_id_present:
                return self._error(request_id, -32600, "Invalid Request")
            return None

        if not request_id_present:
            if method == "exit":
                self.stop = True
            return None

        if method == "initialize":
            requested = params.get("protocolVersion")
            version = (
                requested if requested in SUPPORTED_PROTOCOL_VERSIONS else LATEST_PROTOCOL_VERSION
            )
            self.protocol_version = version
            return self._response(
                request_id,
                {
                    "protocolVersion": version,
                    "capabilities": {"tools": {"listChanged": False}},
                    "serverInfo": {"name": "burrow-mcp", "version": __version__},
                    "instructions": (
                        "Read-only Burrow tools. Use burrow_list_apps for application "
                        "discovery, the application/attempt/container tools for the "
                        "common flow, and the burrow_*_get tools for any other "
                        "read-only Burrow API surface. Use burrow_download for "
                        "large or binary responses."
                    ),
                },
            )
        if method == "ping":
            return self._response(request_id, {})
        if method == "tools/list":
            return self._response(
                request_id,
                {"tools": [tool.mcp_definition() for tool in self.registry.list()]},
            )
        if method == "tools/call":
            return self._tool_result(request_id, params)
        if method == "shutdown":
            return self._response(request_id, None)
        return self._error(request_id, -32601, "Method not found")

    def handle_line(self, line: str) -> Optional[str]:
        stripped = line.rstrip("\r\n")
        if not stripped:
            return None
        try:
            message = json.loads(stripped)
        except ValueError:
            response: Optional[Dict[str, Any]] = self._error(None, -32700, "Parse error")
        else:
            response = self.handle_message(message)
        if response is None:
            return None
        return json.dumps(response, ensure_ascii=False, separators=(",", ":"))

    def run(self, stdin: TextIO, stdout: TextIO) -> int:
        for line in stdin:
            output = self.handle_line(line)
            if output is not None:
                stdout.write(output + "\n")
                stdout.flush()
            if self.stop:
                break
        return 0


def run_stdio(registry: ToolRegistry) -> int:
    server = McpServer(registry)
    try:
        return server.run(sys.stdin, sys.stdout)
    except BrokenPipeError:
        return 0
