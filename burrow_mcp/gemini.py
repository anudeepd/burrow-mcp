"""Merge the Burrow MCP server into Gemini CLI settings."""

from __future__ import annotations

import json
import os
import shutil
import sys
import tempfile
from pathlib import Path
from typing import Any, Dict, List, Optional

from .errors import SettingsError
from .settings import default_config_file

SERVER_NAME = "burrow"
SETTINGS_DIR = ".gemini"


def default_settings_file() -> Path:
    root = os.environ.get("GEMINI_CLI_HOME") or str(Path.home())
    return Path(root) / SETTINGS_DIR / "settings.json"


def server_entry() -> Dict[str, Any]:
    return {
        "command": sys.executable,
        "args": [
            "-m",
            "burrow_mcp",
            "serve",
            "--config",
            str(default_config_file()),
        ],
    }


def read_settings(path: Path) -> Dict[str, Any]:
    try:
        raw = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return {}
    except OSError as exc:
        raise SettingsError("Cannot read Gemini settings file {0}".format(path)) from exc
    if not raw.strip():
        return {}
    try:
        data = json.loads(raw)
    except ValueError as exc:
        raise SettingsError("Gemini settings file {0} is not valid JSON".format(path)) from exc
    if not isinstance(data, dict):
        raise SettingsError("Gemini settings file {0} must contain a JSON object".format(path))
    return data


def _servers(data: Dict[str, Any], path: Path) -> Dict[str, Any]:
    servers = data.get("mcpServers")
    if servers is None:
        return {}
    if not isinstance(servers, dict):
        raise SettingsError(
            "Gemini settings file {0} key mcpServers must be an object".format(path)
        )
    return servers


def _write(path: Path, data: Dict[str, Any]) -> None:
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        if os.name == "posix":
            os.chmod(path.parent, 0o700)
        fd, temporary = tempfile.mkstemp(prefix=".settings-", suffix=".json", dir=str(path.parent))
        try:
            os.chmod(temporary, 0o600)
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                fd = -1
                json.dump(data, handle, indent=2)
                handle.write("\n")
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(temporary, path)
            if os.name == "posix":
                os.chmod(path, 0o600)
        finally:
            if fd >= 0:
                os.close(fd)
            try:
                os.unlink(temporary)
            except FileNotFoundError:
                pass
    except OSError as exc:
        raise SettingsError("Cannot write Gemini settings file {0}".format(path)) from exc


def extension_dir(settings_path: Optional[Path] = None) -> Path:
    parent = (settings_path or default_settings_file()).parent
    return parent / "extensions" / SERVER_NAME


def assets_dir() -> Path:
    return Path(__file__).parent / "assets" / "gemini"


def extension_enablement_file(settings_path: Path) -> Path:
    return settings_path.parent / "extensions" / "extension-enablement.json"


def mcp_server_enablement_file(settings_path: Path) -> Path:
    return settings_path.parent / "mcp-server-enablement.json"


def _legacy_mcp_server_enablement_file(settings_path: Path) -> Path:
    return settings_path.parent / "extensions" / "mcp-server-enablement.json"


def _enablement_files(settings_path: Path) -> List[Path]:
    return [
        extension_enablement_file(settings_path),
        mcp_server_enablement_file(settings_path),
        _legacy_mcp_server_enablement_file(settings_path),
    ]


def _remove_directory(path: Path) -> None:
    if path.is_symlink() or path.is_file():
        path.unlink()
    elif path.exists():
        shutil.rmtree(path)


def _enable_extension(settings_path: Path) -> None:
    for path in _enablement_files(settings_path):
        try:
            _remove_key(path, SERVER_NAME)
        except SettingsError:
            continue


def hook_shell_argv(command: str) -> List[str]:
    if os.name == "nt":
        comspec = os.environ.get("ComSpec", "")
        if comspec.lower().endswith(("powershell.exe", "pwsh.exe")):
            executable = comspec
        else:
            executable = shutil.which("pwsh") or "powershell.exe"
        suffix = "; if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }"
        return [executable, "-NoProfile", "-NonInteractive", "-Command", command + suffix]
    return ["bash", "-c", command]


def _hook_command(python: str, action: str) -> str:
    command = '"{0}" -m burrow_mcp.hooks {1} --config "{2}"'.format(
        python, action, default_config_file()
    )
    if os.name == "nt":
        # Gemini CLI runs command hooks through PowerShell on Windows. Without
        # the call operator, PowerShell parses a quoted path in command position
        # as a string expression and the hook fails with a ParserError.
        return "& " + command
    return command


def install_extension(settings_path: Path, python: str, version: str) -> Path:
    source = assets_dir()
    if not source.is_dir():
        raise SettingsError("Burrow extension assets are missing from the package")
    directory = extension_dir(settings_path)
    try:
        _remove_directory(directory)
        directory.parent.mkdir(parents=True, exist_ok=True)
        shutil.copytree(source, directory)
    except OSError as exc:
        raise SettingsError("Cannot install Gemini extension {0}".format(directory)) from exc

    manifest = {
        "name": SERVER_NAME,
        "version": version,
        "description": "Read-only Burrow, YARN, and Spark diagnostics.",
        "contextFileName": "GEMINI.md",
    }
    _write(directory / "gemini-extension.json", manifest)

    hooks = {
        "hooks": {
            "SessionStart": [
                {
                    "hooks": [
                        {
                            "name": "burrow-setup-check",
                            "type": "command",
                            "command": _hook_command(python, "session-start"),
                            "timeout": 15000,
                        }
                    ]
                }
            ],
            "BeforeTool": [
                {
                    "matcher": "^mcp_burrow_",
                    "hooks": [
                        {
                            "name": "burrow-config-guard",
                            "type": "command",
                            "command": _hook_command(python, "before-tool"),
                            "timeout": 15000,
                        }
                    ],
                }
            ],
        }
    }
    _write(directory / "hooks" / "hooks.json", hooks)
    _enable_extension(settings_path)
    return directory


def _remove_key(path: Path, key: str) -> bool:
    data = read_settings(path)
    if key not in data:
        return False
    del data[key]
    if data:
        _write(path, data)
    else:
        path.unlink(missing_ok=True)
    return True


def remove_extension() -> List[str]:
    removed: List[str] = []
    directory = extension_dir()
    if directory.is_symlink() or directory.exists():
        try:
            _remove_directory(directory)
        except OSError as exc:
            raise SettingsError("Cannot remove Gemini extension {0}".format(directory)) from exc
        removed.append(str(directory))

    settings_path = default_settings_file()
    for path in _enablement_files(settings_path):
        try:
            if _remove_key(path, SERVER_NAME):
                removed.append(str(path))
        except SettingsError:
            continue
    return removed


def add_server(path: Path) -> str:
    data = read_settings(path)
    servers = _servers(data, path)
    existed = SERVER_NAME in servers
    servers[SERVER_NAME] = server_entry()
    data["mcpServers"] = servers
    _write(path, data)
    return "updated" if existed else "added"


def remove_server(path: Path) -> str:
    data = read_settings(path)
    servers = _servers(data, path)
    if SERVER_NAME not in servers:
        return "absent"
    del servers[SERVER_NAME]
    if servers:
        data["mcpServers"] = servers
    else:
        data.pop("mcpServers", None)
    if data:
        _write(path, data)
        return "removed"
    try:
        path.unlink()
    except FileNotFoundError:
        pass
    except OSError as exc:
        raise SettingsError("Cannot remove Gemini settings file {0}".format(path)) from exc
    return "removed_empty"
