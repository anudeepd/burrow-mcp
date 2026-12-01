"""Error types shared by the Burrow MCP package."""

from __future__ import annotations

from typing import Any, Dict, Optional

PROXY_AUTH_FAILED_MESSAGE = (
    "Proxy authentication failed. Check the proxy user name and password. "
    "For Gemini CLI, run `gemini extensions config burrow`. "
    "For a standalone install, run `burrow-mcp credentials set proxy`."
)


class BurrowMcpError(Exception):
    """Base error for expected Burrow MCP failures."""


class SettingsError(BurrowMcpError):
    """Raised when environment configuration is invalid."""


class CredentialError(BurrowMcpError):
    """Raised when a proxy credential cannot be resolved."""


class CredentialStoreError(CredentialError):
    """Raised when a credential store operation fails."""


class CredentialStoreUnavailable(CredentialStoreError):
    """Raised when the selected native credential store is unavailable."""


class ValidationError(BurrowMcpError):
    """Raised when a tool argument or Burrow identifier is invalid."""


class TransportError(BurrowMcpError):
    """Raised when curl cannot complete a request."""


class InvalidResponseError(BurrowMcpError):
    """Raised when a successful HTTP response is not valid JSON."""

    def __init__(self, status: int, detail: str) -> None:
        super().__init__("Burrow returned invalid JSON")
        self.status = status
        self.detail = detail


class HttpError(BurrowMcpError):
    """Raised for a non-2xx HTTP response."""

    def __init__(self, status: int, detail: str, path: Optional[str] = None) -> None:
        message = "Burrow returned HTTP {0}".format(status)
        super().__init__(message)
        self.status = status
        self.detail = detail
        self.path = path

    def as_json(self) -> Dict[str, Any]:
        payload = {
            "error": {
                "code": "http_{0}".format(self.status),
                "message": str(self),
                "status": self.status,
                "detail": self.detail,
            }
        }
        if self.path:
            payload["error"]["path"] = self.path
        return payload
