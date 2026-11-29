"""Configuration and connectivity diagnostics."""

from __future__ import annotations

import json
import socket
from typing import Any, Callable, Dict, Optional
from urllib.parse import urlsplit

from .client import BurrowClient
from .credentials import CredentialResolver
from .credentials_model import CredentialTarget
from .errors import BurrowMcpError, HttpError
from .sanitize import sanitize_text
from .settings import Settings, redact_url
from .transport import TransportError, curl_version, find_curl


def _proxy_reachable(settings: Settings) -> Dict[str, Any]:
    if not settings.proxy_url:
        return {"configured": False, "reachable": None}
    parsed = urlsplit(settings.proxy_url)
    host = parsed.hostname
    port = parsed.port or (443 if parsed.scheme == "https" else 80)
    if not host:
        return {
            "configured": True,
            "reachable": False,
            "error": "proxy URL has no host",
        }
    timeout = min(settings.timeout, 5.0)
    try:
        connection = socket.create_connection((host, port), timeout=timeout)
        connection.close()
        return {"configured": True, "reachable": True, "address": "{0}:{1}".format(host, port)}
    except OSError as exc:
        return {
            "configured": True,
            "reachable": False,
            "address": "{0}:{1}".format(host, port),
            "error": sanitize_text(exc, [settings.authorization]),
        }


def _probe(label: str, call: Callable[[], Any], secrets: Optional[list] = None) -> Dict[str, Any]:
    try:
        value = call()
        return {
            "label": label,
            "ok": True,
            "valid_json": True,
            "type": type(value).__name__,
        }
    except HttpError as exc:
        return {
            "label": label,
            "ok": False,
            "valid_json": False,
            "status": exc.status,
            "detail": exc.detail,
        }
    except BurrowMcpError as exc:
        return {
            "label": label,
            "ok": False,
            "valid_json": False,
            "detail": sanitize_text(exc, secrets or []),
        }
    except Exception as exc:
        return {
            "label": label,
            "ok": False,
            "valid_json": False,
            "detail": sanitize_text("{0}: {1}".format(type(exc).__name__, exc), secrets or []),
        }


def build_doctor_report(
    settings: Settings,
    client: BurrowClient,
    curl_path: Optional[str] = None,
) -> Dict[str, Any]:
    target = CredentialTarget(
        service=settings.credential_service, account=settings.credential_account
    )
    resolver = CredentialResolver(target)
    credential_error = None
    source = None
    password = None
    if settings.proxy_url and settings.proxy_auth != "none":
        try:
            password, source = resolver.resolve_with_source()
        except BurrowMcpError as exc:
            credential_error = sanitize_text(exc, [settings.authorization])

    path = curl_path or find_curl()
    curl_info: Dict[str, Any] = {"path": path}
    try:
        curl_info["version"] = curl_version(path, timeout=min(settings.timeout, 5.0))
        curl_info["ok"] = True
    except TransportError as exc:
        curl_info["ok"] = False
        curl_info["error"] = str(exc)

    config = {
        "base_url": settings.base_url,
        "proxy_url": redact_url(settings.proxy_url),
        "proxy_username": settings.proxy_username,
        "proxy_auth": settings.proxy_auth,
        "ca_bundle": settings.ca_bundle,
        "timeout_seconds": settings.timeout,
        "max_log_bytes": settings.max_log_bytes,
        "download_dir": settings.download_dir,
        "max_download_bytes": settings.max_download_bytes,
        "download_timeout_seconds": settings.download_timeout,
        "authorization": "set" if settings.authorization else "not_set",
        "credential_service": settings.credential_service,
        "credential_account": settings.credential_account,
        "proxy_password_source": source,
        "proxy_password_configured": password is not None,
    }
    if credential_error:
        config["proxy_password_error"] = credential_error

    secrets = [password, settings.authorization]
    probes = [
        _probe("GET /api/meta", client.meta, secrets),
        _probe(
            "GET /api/yarn/apps?window=1&limit=1",
            lambda: client.list_apps(limit=1, offset=0),
            secrets,
        ),
    ]
    return {
        "config": config,
        "curl": curl_info,
        "proxy": _proxy_reachable(settings),
        "probes": probes,
        "ok": all(probe["ok"] and probe["valid_json"] for probe in probes),
    }


def print_doctor_human(report: Dict[str, Any]) -> None:
    config = report["config"]
    print("Burrow MCP configuration")
    for key in (
        "base_url",
        "proxy_url",
        "proxy_username",
        "proxy_auth",
        "ca_bundle",
        "timeout_seconds",
        "max_log_bytes",
        "download_dir",
        "max_download_bytes",
        "download_timeout_seconds",
        "authorization",
        "credential_service",
        "credential_account",
        "proxy_password_source",
        "proxy_password_configured",
        "proxy_password_error",
    ):
        if config.get(key) is not None:
            print("  {0}: {1}".format(key, config[key]))
    print("curl")
    print("  path: {0}".format(report["curl"].get("path")))
    if report["curl"].get("ok"):
        print("  version: {0}".format(report["curl"].get("version")))
    else:
        print("  error: {0}".format(report["curl"].get("error")))
    print("proxy")
    proxy = report["proxy"]
    if not proxy["configured"]:
        print("  not configured")
    else:
        print("  address: {0}".format(proxy.get("address")))
        print("  reachable: {0}".format("yes" if proxy.get("reachable") else "no"))
        if proxy.get("error"):
            print("  error: {0}".format(proxy["error"]))
    print("API probes")
    for probe in report["probes"]:
        state = "ok" if probe["ok"] else "failed"
        print("  {0}: {1}".format(probe["label"], state))
        if probe.get("detail"):
            print("    {0}".format(probe["detail"]))
    print("result: {0}".format("ok" if report["ok"] else "failed"))


def doctor_json(report: Dict[str, Any]) -> str:
    return json.dumps(report, ensure_ascii=False, indent=2, sort_keys=True)
