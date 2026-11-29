"""Streamable HTTP MCP transport and remote download links."""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import logging
import secrets
import shutil
import sys
import tempfile
import time
from dataclasses import dataclass, replace
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Dict, Mapping, Optional
from urllib.parse import parse_qs, quote, urlsplit

from .client import BurrowClient, DownloadRequest
from .errors import BurrowMcpError, ValidationError
from .server import McpServer
from .settings import Settings
from .tools import ToolRegistry, build_tool_registry

LOGGER = logging.getLogger(__name__)
DEFAULT_DOWNLOAD_TTL_SECONDS = 300
MAX_REQUEST_BYTES = 10 * 1024 * 1024


@dataclass
class PreparedDownload:
    temporary: tempfile.TemporaryDirectory
    path: Path
    filename: str
    content_type: str
    size: int
    sha256: str

    def close(self) -> None:
        self.temporary.cleanup()


class DownloadService:
    """Validates download requests and streams prepared files."""

    def __init__(
        self,
        settings: Settings,
        client: BurrowClient,
        secret: Optional[bytes] = None,
        ttl_seconds: int = DEFAULT_DOWNLOAD_TTL_SECONDS,
    ) -> None:
        self.settings = settings
        self.client = client
        self.secret = secret or secrets.token_bytes(32)
        self.ttl_seconds = ttl_seconds

    def make_url(self, arguments: Mapping[str, Any], public_base: str) -> Dict[str, Any]:
        request = self.client.download_request(
            arguments["surface"],
            arguments["path"],
            arguments.get("query"),
            arguments.get("filename"),
        )
        payload = {
            "surface": request.surface,
            "path": request.path,
            "query": request.query,
            "filename": request.filename,
            "expires": int(time.time()) + self.ttl_seconds,
        }
        token = self._encode(payload)
        return {
            "url": "{0}/download?token={1}".format(
                public_base.rstrip("/"),
                quote(token, safe=""),
            ),
            "filename": request.filename,
            "expires_in_seconds": self.ttl_seconds,
        }

    def prepare(self, token: str) -> PreparedDownload:
        request = self._decode(token)
        temporary = tempfile.TemporaryDirectory(prefix="burrow-mcp-download-")
        temporary_settings = replace(self.settings, download_dir=temporary.name)
        client = BurrowClient(
            temporary_settings,
            transport=self.client.transport,
            credential_resolver=self.client.credential_resolver,
            password_provider=self.client.password_provider,
        )
        try:
            result = client.download_surface(
                request.surface,
                request.path,
                request.query,
                request.filename,
            )
        except Exception:
            temporary.cleanup()
            raise
        return PreparedDownload(
            temporary=temporary,
            path=Path(result["file"]),
            filename=request.filename,
            content_type=result["content_type"] or "application/octet-stream",
            size=result["size"],
            sha256=result["sha256"],
        )

    def _encode(self, payload: Mapping[str, Any]) -> str:
        body = json.dumps(payload, separators=(",", ":"), sort_keys=True).encode("utf-8")
        encoded = base64.urlsafe_b64encode(body).rstrip(b"=").decode("ascii")
        signature = hmac.new(self.secret, encoded.encode("ascii"), hashlib.sha256).hexdigest()
        return "{0}.{1}".format(encoded, signature)

    def _decode(self, token: str) -> DownloadRequest:
        try:
            encoded, signature = token.rsplit(".", 1)
            expected = hmac.new(
                self.secret,
                encoded.encode("ascii"),
                hashlib.sha256,
            ).hexdigest()
            if not hmac.compare_digest(signature, expected):
                raise ValueError("signature")
            padding = "=" * (-len(encoded) % 4)
            payload = json.loads(base64.urlsafe_b64decode(encoded + padding).decode("utf-8"))
            if not isinstance(payload, dict):
                raise ValueError("payload")
            if int(payload["expires"]) < int(time.time()):
                raise ValueError("expired")
            return self.client.download_request(
                payload["surface"],
                payload["path"],
                payload.get("query"),
                payload.get("filename"),
            )
        except (KeyError, TypeError, ValueError, UnicodeError, json.JSONDecodeError) as exc:
            raise ValidationError("Invalid or expired download URL") from exc


class McpHttpServer(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(
        self,
        address: tuple,
        client: BurrowClient,
        download_service: DownloadService,
        path: str = "/mcp",
        public_url: Optional[str] = None,
    ) -> None:
        if not path.startswith("/"):
            raise ValidationError("MCP path must start with /")
        self.client = client
        self.download_service = download_service
        self.mcp_path = path.rstrip("/") or "/mcp"
        self.download_path = self.mcp_path.rsplit("/", 1)[0] + "/download"
        self.public_url = public_url.rstrip("/") if public_url else None
        super().__init__(address, McpHttpRequestHandler)

    def handle_error(self, request: object, client_address: object) -> None:
        if isinstance(sys.exc_info()[1], (BrokenPipeError, ConnectionResetError)):
            return
        super().handle_error(request, client_address)


class McpHttpRequestHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = "burrow-mcp"

    @property
    def mcp_server(self) -> McpHttpServer:
        return self.server

    def do_OPTIONS(self) -> None:
        self.send_response(204)
        self.send_header("Allow", "POST, GET, DELETE, OPTIONS")
        self.send_header("Content-Length", "0")
        self.end_headers()

    def do_GET(self) -> None:
        path = urlsplit(self.path).path
        if path == "/healthz":
            self._send_json(200, {"status": "ok"})
            return
        if path == self.mcp_server.mcp_path:
            self._send_json(405, {"error": "Use POST for MCP requests"})
            return
        if path == self.mcp_server.download_path:
            self._download()
            return
        self._send_json(404, {"error": "Not found"})

    def do_POST(self) -> None:
        if urlsplit(self.path).path != self.mcp_server.mcp_path:
            self._send_json(404, {"error": "Not found"})
            return
        content_type = self.headers.get("Content-Type", "")
        if "application/json" not in content_type.lower():
            self._send_json(415, {"error": "Content-Type must be application/json"})
            return
        try:
            length = int(self.headers.get("Content-Length", ""))
        except ValueError:
            self._send_json(411, {"error": "Content-Length is required"})
            return
        if length < 0 or length > MAX_REQUEST_BYTES:
            self._send_json(413, {"error": "Request body is too large"})
            return
        body = self.rfile.read(length)
        registry = self._registry()
        server = McpServer(registry)
        try:
            message = json.loads(body.decode("utf-8"))
        except (UnicodeDecodeError, ValueError):
            response = McpServer._error(None, -32700, "Parse error")
        else:
            response = server.handle_message(message)
        if response is None:
            self._send_empty(202)
        else:
            self._send_json(200, response)

    def do_DELETE(self) -> None:
        if urlsplit(self.path).path == self.mcp_server.mcp_path:
            self._send_empty(204)
        else:
            self._send_json(404, {"error": "Not found"})

    def _registry(self) -> ToolRegistry:
        public_base = self.mcp_server.public_url or self._request_base()
        return build_tool_registry(
            self.mcp_server.client,
            download_handler=lambda arguments: self.mcp_server.download_service.make_url(
                arguments,
                public_base,
            ),
        )

    def _request_base(self) -> str:
        scheme = self.headers.get("X-Forwarded-Proto", "https").split(",", 1)[0].strip()
        host = self.headers.get("Host", "127.0.0.1:{0}".format(self.server.server_port))
        prefix = self.headers.get("X-Forwarded-Prefix", "").rstrip("/")
        return "{0}://{1}{2}".format(scheme, host, prefix)

    def _download(self) -> None:
        query = parse_qs(urlsplit(self.path).query)
        tokens = query.get("token", [])
        if len(tokens) != 1:
            self._send_json(400, {"error": "One download token is required"})
            return
        try:
            artifact = self.mcp_server.download_service.prepare(tokens[0])
        except ValidationError as exc:
            self._send_json(400, {"error": str(exc)})
            return
        except BurrowMcpError as exc:
            self._send_json(502, {"error": str(exc)})
            return
        try:
            self.send_response(200)
            self.send_header("Content-Type", artifact.content_type)
            self.send_header(
                "Content-Disposition",
                'attachment; filename="{0}"'.format(artifact.filename),
            )
            self.send_header("Content-Length", str(artifact.size))
            self.send_header("X-Burrow-Sha256", artifact.sha256)
            self.end_headers()
            with artifact.path.open("rb") as handle:
                shutil.copyfileobj(handle, self.wfile)
        finally:
            artifact.close()

    def _send_empty(self, status: int) -> None:
        self.send_response(status)
        self.send_header("Content-Length", "0")
        self.end_headers()

    def _send_json(self, status: int, payload: Mapping[str, Any]) -> None:
        body = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, format: str, *args: object) -> None:
        LOGGER.info("%s - %s", self.address_string(), format % args)


def run_http(
    settings: Settings,
    client: BurrowClient,
    host: str = "127.0.0.1",
    port: int = 8090,
    path: str = "/mcp",
    public_url: Optional[str] = None,
) -> int:
    service = DownloadService(settings, client)
    server = McpHttpServer((host, port), client, service, path=path, public_url=public_url)
    LOGGER.info("Burrow MCP listening on %s:%s%s", host, server.server_port, path)
    try:
        # This listener is loopback-only; the authenticated reverse proxy terminates TLS.
        server.serve_forever()  # NOSONAR
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return 0
