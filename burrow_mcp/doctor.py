"""Configuration and connectivity diagnostics."""

from __future__ import annotations

import json
import os
import re
import socket
import subprocess
import sys
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional
from urllib.parse import urlsplit

from . import __version__
from .client import BurrowClient
from .credentials import CredentialResolver
from .credentials_model import CredentialTarget
from .errors import BurrowMcpError, HttpError
from .gemini import (
    SERVER_NAME,
    assets_dir,
    default_settings_file,
    extension_dir,
    extension_enablement_file,
    hook_shell_argv,
    mcp_server_enablement_file,
    read_settings,
)
from .sanitize import sanitize_text
from .server import LATEST_PROTOCOL_VERSION
from .settings import Settings, default_config_file, redact_url
from .tools import build_tool_registry
from .transport import TransportError, curl_version, find_curl

HOOK_TIMEOUT = 15
TRUST_LEVELS = ("TRUST_FOLDER", "TRUST_PARENT", "DO_NOT_TRUST")
FOLDER_TRUST_DETAIL = (
    "Gemini CLI disables the Burrow MCP server in an untrusted folder. "
    "Trust this folder in Gemini CLI or run it with --skip-trust."
)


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


def _run_json_hook(event: str, command: Optional[str], payload: Dict[str, Any]) -> Dict[str, Any]:
    result: Dict[str, Any] = {"event": event, "command": command}
    if not command:
        result.update(ok=False, detail="hook command is missing")
        return result
    try:
        completed = subprocess.run(
            hook_shell_argv(command),
            input=json.dumps(payload),
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            timeout=HOOK_TIMEOUT,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        result.update(ok=False, detail="{0}: {1}".format(type(exc).__name__, exc))
        return result
    if completed.returncode != 0:
        detail = (completed.stderr or completed.stdout).strip()
        result.update(ok=False, detail=detail[:300] or "exit {0}".format(completed.returncode))
        return result
    try:
        output = json.loads(completed.stdout)
    except ValueError:
        result.update(ok=False, detail="hook output is not JSON")
        return result
    if not isinstance(output, dict):
        result.update(ok=False, detail="hook output is not a JSON object")
        return result
    result["ok"] = True
    return result


def _event_command(hooks: Any, event: str, matcher: Optional[str] = None) -> Optional[str]:
    try:
        group = hooks["hooks"][event][0]
        if matcher is not None and group.get("matcher") != matcher:
            return None
        command = group["hooks"][0]["command"]
    except (KeyError, IndexError, TypeError):
        return None
    return command if isinstance(command, str) else None


def _mcp_handshake() -> str:
    messages = [
        {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "initialize",
            "params": {
                "protocolVersion": LATEST_PROTOCOL_VERSION,
                "capabilities": {},
                "clientInfo": {"name": "burrow-mcp-doctor", "version": __version__},
            },
        },
        {"jsonrpc": "2.0", "method": "notifications/initialized"},
        {"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}},
    ]
    return "".join(json.dumps(message) + "\n" for message in messages)


def _server_responses(output: str) -> Dict[Any, Dict[str, Any]]:
    responses: Dict[Any, Dict[str, Any]] = {}
    for line in output.splitlines():
        if not line.strip():
            continue
        try:
            message = json.loads(line)
        except ValueError:
            continue
        if isinstance(message, dict) and "id" in message:
            responses[message["id"]] = message
    return responses


def _server_check(server: Any) -> Dict[str, Any]:
    result: Dict[str, Any] = {"ok": False, "configured": True}
    if not isinstance(server, dict):
        result["detail"] = "mcpServers.burrow is missing or not an object"
        return result
    command = server.get("command")
    args = server.get("args")
    result["command"] = command
    result["args"] = args
    if not isinstance(command, str) or not command:
        result["detail"] = "mcpServers.burrow.command is missing"
        return result
    expected_args = [
        "-m",
        "burrow_mcp",
        "serve",
        "--config",
        str(default_config_file()),
    ]
    if args != expected_args:
        result["detail"] = (
            "mcpServers.burrow.args must run -m burrow_mcp serve --config {0}; "
            "run burrow-mcp setup".format(default_config_file())
        )
        return result
    expected = {tool.name: tool.mcp_definition() for tool in build_tool_registry(None).list()}
    try:
        completed = subprocess.run(
            [command, *args],
            input=_mcp_handshake(),
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            timeout=HOOK_TIMEOUT,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        result["detail"] = "{0}: {1}".format(type(exc).__name__, exc)
        return result
    if completed.returncode != 0:
        detail = (completed.stderr or completed.stdout).strip()
        result["detail"] = detail[:300] or "exit {0}".format(completed.returncode)
        return result
    responses = _server_responses(completed.stdout)
    initialized = responses.get(1, {}).get("result")
    server_info = initialized.get("serverInfo") if isinstance(initialized, dict) else None
    if not isinstance(server_info, dict) or server_info.get("name") != "burrow-mcp":
        result["detail"] = "MCP initialize response is missing or invalid"
        return result
    server_version = server_info.get("version")
    if server_version != __version__:
        result["detail"] = "server version {0} does not match {1}; run burrow-mcp setup".format(
            server_version, __version__
        )
        return result
    listed = responses.get(2, {}).get("result")
    if not isinstance(listed, dict) or not isinstance(listed.get("tools"), list):
        result["detail"] = "MCP tools/list response is missing or invalid"
        return result
    actual = {
        item.get("name"): item
        for item in listed["tools"]
        if isinstance(item, dict) and isinstance(item.get("name"), str)
    }
    missing = sorted(set(expected) - set(actual))
    extra = sorted(set(actual) - set(expected))
    if missing or extra:
        result["detail"] = "tool list mismatch; missing: {0}; extra: {1}".format(missing, extra)
        return result
    mismatched = sorted(
        name
        for name, definition in expected.items()
        if actual[name].get("inputSchema") != definition["inputSchema"]
        or actual[name].get("description") != definition["description"]
    )
    if mismatched:
        result["detail"] = "tool definition mismatch: {0}".format(", ".join(mismatched))
        return result
    result["protocol"] = initialized.get("protocolVersion")
    result["version"] = server_version
    result["tools"] = len(actual)
    result["ok"] = True
    return result


def _missing_assets(directory: Path) -> List[str]:
    source = assets_dir()
    if not source.is_dir():
        return ["extension assets are missing from the package"]
    missing = []
    for path in source.rglob("*"):
        if not path.is_file():
            continue
        relative = path.relative_to(source)
        if not (directory / relative).is_file():
            missing.append(str(relative))
    return sorted(missing)


def _extension_check(directory: Path, version: str) -> Dict[str, Any]:
    result: Dict[str, Any] = {"installed": directory.is_dir(), "ok": False}
    if not result["installed"]:
        result["detail"] = "extension is not installed"
        return result
    problems: List[str] = []
    try:
        manifest = json.loads((directory / "gemini-extension.json").read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        manifest = None
        problems.append("cannot read gemini-extension.json: {0}".format(exc))
    if isinstance(manifest, dict):
        installed_name = manifest.get("name")
        installed_version = manifest.get("version")
        result["version"] = installed_version
        result["expected_version"] = version
        if installed_name != SERVER_NAME:
            problems.append(
                "extension name {0} does not match {1}".format(installed_name, SERVER_NAME)
            )
        if installed_version != version:
            problems.append(
                "installed version {0} does not match {1}; run burrow-mcp setup".format(
                    installed_version, version
                )
            )
        servers = manifest.get("mcpServers")
        if isinstance(servers, dict) and SERVER_NAME in servers:
            problems.append("extension manifest duplicates the burrow MCP server")
    elif manifest is not None:
        problems.append("gemini-extension.json is not an object")
    missing = _missing_assets(directory)
    result["missing_assets"] = missing
    if missing:
        problems.append("missing assets: {0}".format(", ".join(missing)))
    if problems:
        result["detail"] = "; ".join(problems)
        return result
    result["ok"] = True
    return result


def _hooks_check(directory: Path) -> List[Dict[str, Any]]:
    try:
        hooks = json.loads((directory / "hooks" / "hooks.json").read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        detail = "cannot read hooks/hooks.json: {0}".format(exc)
        return [
            {"event": "SessionStart", "command": None, "ok": False, "detail": detail},
            {"event": "BeforeTool", "command": None, "ok": False, "detail": detail},
        ]
    return [
        _run_json_hook("SessionStart", _event_command(hooks, "SessionStart"), {}),
        _run_json_hook(
            "BeforeTool",
            _event_command(hooks, "BeforeTool", "^mcp_burrow_"),
            {"tool_name": "mcp_burrow_burrow_health"},
        ),
    ]


def _normalized_path(path: Path) -> str:
    value = os.path.normcase(str(path.resolve()))
    if sys.platform == "darwin":
        value = value.lower()
    return value


def _is_subpath(root: str, path: str) -> bool:
    try:
        return os.path.commonpath([root, path]) == root
    except ValueError:
        return False


def _trusted_level_for_path(rules: Dict[str, Any], path: Path) -> Optional[bool]:
    current = _normalized_path(path)
    best_length = -1
    best_level = None
    for raw_path, level in rules.items():
        if not isinstance(raw_path, str) or level not in TRUST_LEVELS:
            continue
        rule_path = Path(raw_path)
        effective_path = rule_path.parent if level == "TRUST_PARENT" else rule_path
        if _is_subpath(_normalized_path(effective_path), current) and len(raw_path) > best_length:
            best_length = len(raw_path)
            best_level = level
    if best_level == "DO_NOT_TRUST":
        return False
    if best_level in ("TRUST_FOLDER", "TRUST_PARENT"):
        return True
    return None


def _folder_trust(settings_path: Path, settings: Dict[str, Any]) -> Dict[str, Any]:
    current = Path.cwd()
    trust_path = Path(
        os.environ.get("GEMINI_CLI_TRUSTED_FOLDERS_PATH")
        or str(settings_path.parent / "trustedFolders.json")
    )
    result: Dict[str, Any] = {
        "path": str(current),
        "file": str(trust_path),
        "enabled": True,
        "trusted": True,
        "source": "settings",
    }
    if os.environ.get("GEMINI_RESTRICTED_MODE") == "true":
        result.update(
            trusted=False,
            source="env",
            detail="GEMINI_RESTRICTED_MODE is true. {0}".format(FOLDER_TRUST_DETAIL),
        )
        return result
    if os.environ.get("GEMINI_CLI_TRUST_WORKSPACE") == "false":
        result.update(
            trusted=False,
            source="env",
            detail="GEMINI_CLI_TRUST_WORKSPACE is false. {0}".format(FOLDER_TRUST_DETAIL),
        )
        return result
    if os.environ.get("GEMINI_CLI_TRUST_WORKSPACE") == "true":
        result.update(trusted=True, source="env")
        return result
    security = settings.get("security")
    folder = security.get("folderTrust") if isinstance(security, dict) else None
    if isinstance(folder, dict) and folder.get("enabled") is False:
        result.update(enabled=False, trusted=True, source="settings")
        return result
    try:
        raw = trust_path.read_text(encoding="utf-8")
    except FileNotFoundError:
        result.update(trusted=False, source="file", detail=FOLDER_TRUST_DETAIL)
        return result
    except OSError as exc:
        result.update(
            trusted=False,
            source="file",
            detail="cannot read trustedFolders.json: {0}".format(exc),
        )
        return result
    try:
        rules = json.loads(raw)
    except ValueError:
        result.update(trusted=False, source="file", detail="trustedFolders.json is not valid JSON")
        return result
    if not isinstance(rules, dict):
        result.update(
            trusted=False,
            source="file",
            detail="trustedFolders.json must contain a JSON object",
        )
        return result
    invalid = [
        "{0}: {1}".format(key, value)
        for key, value in rules.items()
        if not isinstance(key, str) or value not in TRUST_LEVELS
    ]
    if invalid:
        result.update(
            trusted=False,
            source="file",
            detail="trustedFolders.json has invalid entries: {0}".format(", ".join(invalid)),
        )
        return result
    trusted = _trusted_level_for_path(rules, current)
    if trusted is None:
        result.update(trusted=False, source="file", detail=FOLDER_TRUST_DETAIL)
    else:
        result.update(trusted=trusted, source="file")
        if not trusted:
            result["detail"] = FOLDER_TRUST_DETAIL
    return result


def _mcp_server_enablement(settings_path: Path) -> Dict[str, Any]:
    path = mcp_server_enablement_file(settings_path)
    result: Dict[str, Any] = {"path": str(path), "enabled": True}
    try:
        raw = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return result
    except OSError as exc:
        result.update(
            enabled=False,
            detail="cannot read mcp-server-enablement.json: {0}".format(exc),
        )
        return result
    try:
        data = json.loads(raw)
    except ValueError:
        result.update(enabled=False, detail="mcp-server-enablement.json is not valid JSON")
        return result
    if not isinstance(data, dict):
        result.update(
            enabled=False,
            detail="mcp-server-enablement.json must contain a JSON object",
        )
        return result
    state = data.get(SERVER_NAME)
    if isinstance(state, dict) and state.get("enabled") is False:
        result.update(enabled=False, detail="MCP server is disabled; run gemini mcp enable burrow")
    return result


def _leading_trailing_slash(value: str) -> str:
    normalized = value.replace("\\", "/")
    if not normalized.startswith("/"):
        normalized = "/" + normalized
    if not normalized.endswith("/"):
        normalized += "/"
    return normalized


def _glob_to_regex(value: str) -> Any:
    special = ".+?^${}()|[]\\"
    escaped = "".join("\\" + char if char in special else char for char in value)
    escaped = re.sub(r"(/?)\*", r"(\1.*)?", escaped)
    return re.compile("^" + escaped + "$")


def _extension_path(value: str) -> str:
    normalized = _leading_trailing_slash(value)
    if os.name == "nt":
        try:
            normalized = str(Path(normalized.lstrip("/")).resolve())
        except OSError:
            pass
        normalized = _leading_trailing_slash(normalized).lower()
    return normalized


def _extension_enabled_for_path(overrides: List[str], path: Path) -> bool:
    enabled = True
    current = _extension_path(str(path.resolve()))
    for rule in overrides:
        disable = rule.startswith("!")
        body = rule[1:] if disable else rule
        include_subdirs = body.endswith("*")
        base = body[:-1] if include_subdirs else body
        base = _extension_path(base)
        pattern = _glob_to_regex(base + ("*" if include_subdirs else ""))
        if pattern.match(current):
            enabled = not disable
    return enabled


def _extension_enablement(settings_path: Path) -> Dict[str, Any]:
    path = extension_enablement_file(settings_path)
    result: Dict[str, Any] = {"path": str(path), "enabled": True}
    try:
        raw = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return result
    except OSError as exc:
        result.update(
            enabled=False,
            detail="cannot read extension-enablement.json: {0}".format(exc),
        )
        return result
    try:
        data = json.loads(raw)
    except ValueError:
        result.update(enabled=False, detail="extension-enablement.json is not valid JSON")
        return result
    if not isinstance(data, dict):
        result.update(
            enabled=False,
            detail="extension-enablement.json must contain a JSON object",
        )
        return result
    entry = data.get(SERVER_NAME)
    if entry is None:
        return result
    overrides = entry.get("overrides") if isinstance(entry, dict) else None
    if not isinstance(overrides, list) or not all(isinstance(rule, str) for rule in overrides):
        result.update(
            enabled=False,
            detail="extension-enablement.json entry for burrow is invalid",
        )
        return result
    if not _extension_enabled_for_path(overrides, Path.cwd()):
        result.update(
            enabled=False,
            detail="extension is disabled for this folder; run gemini extensions enable burrow",
        )
    return result


def _gemini_report(settings_path: Path, version: str) -> Dict[str, Any]:
    directory = extension_dir(settings_path)
    report: Dict[str, Any] = {
        "settings_file": str(settings_path),
        "extension_path": str(directory),
    }
    try:
        settings = read_settings(settings_path)
    except BurrowMcpError as exc:
        report.update(
            configured=True,
            ok=False,
            detail=sanitize_text(exc, []),
            folder_trust={
                "path": str(Path.cwd()),
                "enabled": True,
                "trusted": False,
                "source": "settings",
                "detail": "cannot read Gemini settings",
            },
            enablement={
                "server": _mcp_server_enablement(settings_path),
                "extension": _extension_enablement(settings_path),
            },
            server={"ok": False, "configured": True},
            extension={"installed": directory.is_dir(), "ok": False},
            hooks=[],
        )
        return report
    folder_trust = _folder_trust(settings_path, settings)
    enablement = {
        "server": _mcp_server_enablement(settings_path),
        "extension": _extension_enablement(settings_path),
    }
    report["folder_trust"] = folder_trust
    report["enablement"] = enablement
    servers = settings.get("mcpServers")
    malformed = "mcpServers" in settings and not isinstance(servers, dict)
    server = servers.get(SERVER_NAME) if isinstance(servers, dict) else None
    installed = directory.is_dir()
    if server is None and not installed and not malformed:
        report.update(
            configured=False,
            ok=True,
            server={"ok": True, "configured": False, "detail": "not configured"},
            extension={"installed": False, "ok": True, "detail": "not installed"},
            hooks=[],
        )
        return report
    report["configured"] = True
    report["server"] = _server_check(server)
    report["extension"] = _extension_check(directory, version)
    report["hooks"] = _hooks_check(directory)
    report["ok"] = (
        report["server"]["ok"]
        and report["extension"]["ok"]
        and all(hook["ok"] for hook in report["hooks"])
        and folder_trust["trusted"]
        and enablement["server"]["enabled"]
        and enablement["extension"]["enabled"]
    )
    return report


def build_doctor_report(
    settings: Settings,
    client: BurrowClient,
    curl_path: Optional[str] = None,
    gemini_settings: Optional[Path] = None,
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
    gemini = _gemini_report(gemini_settings or default_settings_file(), __version__)
    return {
        "config": config,
        "curl": curl_info,
        "proxy": _proxy_reachable(settings),
        "gemini": gemini,
        "probes": probes,
        "ok": gemini["ok"] and all(probe["ok"] and probe["valid_json"] for probe in probes),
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
    gemini = report["gemini"]
    print("Gemini CLI")
    print("  settings: {0}".format(gemini["settings_file"]))
    trust = gemini.get("folder_trust")
    if trust:
        if not trust.get("enabled", True):
            state = "disabled"
        else:
            state = "trusted" if trust.get("trusted") else "untrusted"
        print("  folder trust: {0} ({1})".format(state, trust.get("source", "settings")))
        if trust.get("detail"):
            print("    {0}".format(trust["detail"]))
    if not gemini["configured"]:
        print("  not configured")
    else:
        enablement = gemini.get("enablement", {})
        server_enablement = enablement.get("server", {})
        if not server_enablement.get("enabled", True):
            print("  server enablement: disabled")
            if server_enablement.get("detail"):
                print("    {0}".format(server_enablement["detail"]))
        extension_enablement = enablement.get("extension", {})
        if not extension_enablement.get("enabled", True):
            print("  extension enablement: disabled")
            if extension_enablement.get("detail"):
                print("    {0}".format(extension_enablement["detail"]))
        server = gemini["server"]
        state = "ok" if server["ok"] else "failed"
        if server.get("tools") is not None:
            state += " ({0} tools)".format(server["tools"])
        print("  server: {0}".format(state))
        if server.get("detail"):
            print("    {0}".format(server["detail"]))
        extension = gemini["extension"]
        print("  extension: {0}".format("ok" if extension["ok"] else "failed"))
        if extension.get("detail"):
            print("    {0}".format(extension["detail"]))
        for hook in gemini["hooks"]:
            state = "ok" if hook["ok"] else "failed"
            print("  hook {0}: {1}".format(hook["event"], state))
            if hook.get("detail"):
                print("    {0}".format(hook["detail"]))
    print("result: {0}".format("ok" if report["ok"] else "failed"))


def doctor_json(report: Dict[str, Any]) -> str:
    return json.dumps(report, ensure_ascii=False, indent=2, sort_keys=True)
