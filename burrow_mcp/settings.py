"""Environment-backed configuration for Burrow MCP."""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Mapping, Optional
from urllib.parse import urlsplit, urlunsplit

from .errors import SettingsError

DEFAULT_TIMEOUT_SECONDS = 30.0
DEFAULT_MAX_LOG_BYTES = 1024 * 1024
DEFAULT_DOWNLOAD_TIMEOUT_SECONDS = 300.0
DEFAULT_MAX_DOWNLOAD_BYTES = 500 * 1024 * 1024
PROXY_AUTH_MODES = ("basic", "none", "negotiate", "ntlm")


def _required(environ: Mapping[str, str], name: str) -> str:
    value = environ.get(name, "")
    if not value.strip():
        raise SettingsError("{0} is required".format(name))
    return value.strip()


def _optional(environ: Mapping[str, str], name: str) -> Optional[str]:
    value = environ.get(name)
    if value is None or value == "":
        return None
    return value


def _validate_http_url(value: str, name: str, allow_path: bool) -> str:
    try:
        parsed = urlsplit(value)
        _ = parsed.port
    except ValueError as exc:
        raise SettingsError("{0} is not a valid URL".format(name)) from exc
    if parsed.scheme not in ("http", "https"):
        raise SettingsError("{0} must use http or https".format(name))
    if not parsed.hostname:
        raise SettingsError("{0} must include a host".format(name))
    if parsed.username is not None or parsed.password is not None:
        raise SettingsError(
            "{0} must not contain credentials. Use BURROW_PROXY_USERNAME and the credential store.".format(
                name
            )
        )
    if parsed.query or parsed.fragment:
        raise SettingsError("{0} must not contain a query or fragment".format(name))
    if not allow_path and parsed.path not in ("", "/"):
        raise SettingsError("{0} must not contain a path".format(name))
    return value.rstrip("/")


def _parse_positive_float(environ: Mapping[str, str], name: str, default: float) -> float:
    raw = environ.get(name)
    if raw is None or raw == "":
        return default
    try:
        value = float(raw)
    except ValueError as exc:
        raise SettingsError("{0} must be a number".format(name)) from exc
    if value <= 0:
        raise SettingsError("{0} must be greater than zero".format(name))
    return value


def _parse_positive_int(environ: Mapping[str, str], name: str, default: int) -> int:
    raw = environ.get(name)
    if raw is None or raw == "":
        return default
    try:
        value = int(raw, 10)
    except ValueError as exc:
        raise SettingsError("{0} must be an integer".format(name)) from exc
    if value <= 0:
        raise SettingsError("{0} must be greater than zero".format(name))
    return value


def _validate_header_value(name: str, value: Optional[str]) -> Optional[str]:
    if value is None:
        return None
    if "\r" in value or "\n" in value or "\x00" in value:
        raise SettingsError("{0} must not contain control characters".format(name))
    return value


@dataclass(frozen=True)
class Settings:
    base_url: str
    proxy_url: Optional[str] = None
    proxy_username: Optional[str] = None
    proxy_auth: str = "none"
    ca_bundle: Optional[str] = None
    timeout: float = DEFAULT_TIMEOUT_SECONDS
    max_log_bytes: int = DEFAULT_MAX_LOG_BYTES
    download_dir: str = field(default_factory=lambda: str(Path.home() / "Downloads" / "burrow-mcp"))
    max_download_bytes: int = DEFAULT_MAX_DOWNLOAD_BYTES
    download_timeout: float = DEFAULT_DOWNLOAD_TIMEOUT_SECONDS
    authorization: Optional[str] = field(default=None, repr=False)
    credential_service: str = "burrow-mcp"
    credential_account: str = "proxy"

    @classmethod
    def from_env(cls, environ: Mapping[str, str]) -> "Settings":
        base_url = _validate_http_url(
            _required(environ, "BURROW_BASE_URL"), "BURROW_BASE_URL", allow_path=True
        )

        raw_proxy = _optional(environ, "BURROW_PROXY_URL")
        proxy_url = (
            _validate_http_url(raw_proxy, "BURROW_PROXY_URL", allow_path=False)
            if raw_proxy
            else None
        )

        raw_username = _optional(environ, "BURROW_PROXY_USERNAME")
        proxy_username = raw_username if raw_username is not None else None
        raw_auth = environ.get("BURROW_PROXY_AUTH", "").strip().lower()
        if raw_auth:
            proxy_auth = raw_auth
        else:
            proxy_auth = "basic" if proxy_username else "none"
        if proxy_auth not in PROXY_AUTH_MODES:
            raise SettingsError(
                "BURROW_PROXY_AUTH must be one of {0}".format(", ".join(PROXY_AUTH_MODES))
            )
        if proxy_url and proxy_auth in ("basic", "ntlm") and not proxy_username:
            raise SettingsError(
                "BURROW_PROXY_USERNAME is required for {0} proxy auth".format(proxy_auth)
            )

        ca_bundle = _optional(environ, "BURROW_CA_BUNDLE")
        authorization = _validate_header_value(
            "BURROW_AUTHORIZATION", _optional(environ, "BURROW_AUTHORIZATION")
        )
        return cls(
            base_url=base_url,
            proxy_url=proxy_url,
            proxy_username=proxy_username,
            proxy_auth=proxy_auth,
            ca_bundle=ca_bundle,
            timeout=_parse_positive_float(
                environ, "BURROW_TIMEOUT_SECONDS", DEFAULT_TIMEOUT_SECONDS
            ),
            max_log_bytes=_parse_positive_int(
                environ, "BURROW_MAX_LOG_BYTES", DEFAULT_MAX_LOG_BYTES
            ),
            download_dir=(
                os.path.expanduser(environ["BURROW_DOWNLOAD_DIR"])
                if environ.get("BURROW_DOWNLOAD_DIR")
                else str(Path.home() / "Downloads" / "burrow-mcp")
            ),
            max_download_bytes=_parse_positive_int(
                environ,
                "BURROW_MAX_DOWNLOAD_BYTES",
                DEFAULT_MAX_DOWNLOAD_BYTES,
            ),
            download_timeout=_parse_positive_float(
                environ,
                "BURROW_DOWNLOAD_TIMEOUT_SECONDS",
                DEFAULT_DOWNLOAD_TIMEOUT_SECONDS,
            ),
            authorization=authorization,
            credential_service="burrow-mcp",
            credential_account="proxy",
        )

    def url_for(self, path: str) -> str:
        if not path.startswith("/"):
            raise ValueError("path must start with /")
        return self.base_url + path


def redact_url(value: Optional[str]) -> Optional[str]:
    if not value:
        return value
    parsed = urlsplit(value)
    host = parsed.hostname or ""
    if ":" in host and not host.startswith("["):
        host = "[{0}]".format(host)
    if parsed.port is not None:
        host = "{0}:{1}".format(host, parsed.port)
    return urlunsplit((parsed.scheme, host, parsed.path, "", ""))
