"""Loopback HTTP server helpers for tests."""

from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Callable, Dict, List, Optional, Tuple

Response = Tuple[int, Dict[str, str], bytes]
HandlerFunction = Callable[[str, Dict[str, str]], Response]


def json_response(
    value: object, status: int = 200, headers: Optional[Dict[str, str]] = None
) -> Response:
    body = json.dumps(value, ensure_ascii=False).encode("utf-8")
    response_headers = {"Content-Type": "application/json"}
    if headers:
        response_headers.update(headers)
    return status, response_headers, body


def text_response(
    value: bytes, status: int = 200, headers: Optional[Dict[str, str]] = None
) -> Response:
    response_headers = {"Content-Type": "text/plain; charset=utf-8"}
    if headers:
        response_headers.update(headers)
    return status, response_headers, value


class MockBurrowServer:
    def __init__(self, handler: HandlerFunction) -> None:
        self.handler = handler
        self.requests: List[str] = []
        outer = self

        class RequestHandler(BaseHTTPRequestHandler):
            def do_GET(self) -> None:
                outer.requests.append(self.path)
                status, headers, body = outer.handler(
                    self.path, {key.lower(): value for key, value in self.headers.items()}
                )
                self.send_response(status)
                for key, value in headers.items():
                    self.send_header(key, value)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, format: str, *args: object) -> None:
                return

        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), RequestHandler)
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)

    @property
    def base_url(self) -> str:
        host, port = self.httpd.server_address
        return "http://{0}:{1}".format(host, port)

    def __enter__(self) -> "MockBurrowServer":
        self.thread.start()
        return self

    def __exit__(self, exc_type: object, exc: object, tb: object) -> None:
        self.httpd.shutdown()
        self.httpd.server_close()
        self.thread.join(timeout=5)
