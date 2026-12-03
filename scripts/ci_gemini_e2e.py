#!/usr/bin/env python3
"""Run the installed Burrow MCP extension through a real Gemini CLI session."""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Dict, List

from burrow_mcp.gemini import extension_dir

MARKER = "ci-mock-burrow"
ANSI = re.compile(r"\x1b\[[0-9;]*m")
BURROW_HEALTH_TOOL = "mcp_burrow_burrow_health"


class MockBurrow:
    """Serve the Burrow endpoints that doctor and burrow_health use."""

    def __init__(self) -> None:
        outer = self
        self.paths: List[str] = []

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self) -> None:
                outer.paths.append(self.path)
                if self.path.startswith("/api/healthz"):
                    body = {"status": "ok", "marker": MARKER}
                elif self.path.startswith("/api/meta"):
                    body = {"name": "burrow", "version": "ci-mock", "marker": MARKER}
                elif self.path.startswith("/api/yarn/apps"):
                    body = {
                        "apps": {"app": []},
                        "limit": 1,
                        "offset": 0,
                        "marker": MARKER,
                    }
                elif self.path.startswith("/api/system"):
                    body = {"services": [], "marker": MARKER}
                else:
                    self.send_error(404)
                    return
                payload = json.dumps(body).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)

            def log_message(self, format: str, *args: object) -> None:
                return

        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)

    @property
    def base_url(self) -> str:
        host, port = self.httpd.server_address
        return "http://{0}:{1}".format(host, port)

    def __enter__(self) -> "MockBurrow":
        self.thread.start()
        return self

    def __exit__(self, exc_type: object, exc: object, tb: object) -> None:
        self.httpd.shutdown()
        self.httpd.server_close()
        self.thread.join(timeout=5)


def section(name: str) -> None:
    print("\n== {0} ==".format(name), flush=True)


def require(condition: bool, message: str, output: str = "") -> None:
    if condition:
        return
    if output:
        message = "{0}\n{1}".format(message, output[-4000:])
    raise AssertionError(message)


def run(
    argv: List[str],
    cwd: Path,
    env: Dict[str, str],
    check: bool = True,
    timeout: int = 180,
) -> Any:
    completed = subprocess.run(
        argv,
        cwd=str(cwd),
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout,
    )
    output = ANSI.sub("", completed.stdout or "")
    if check and completed.returncode != 0:
        raise AssertionError(
            "command failed with exit {0}: {1}\n{2}".format(
                completed.returncode, " ".join(argv), output[-4000:]
            )
        )
    return completed.returncode, output


def gemini_command(gemini: str, args: List[str]) -> List[str]:
    if os.name == "nt" and gemini.lower().endswith((".cmd", ".bat")):
        return [os.environ.get("ComSpec", "cmd.exe"), "/c", gemini, *args]
    return [gemini, *args]


def doctor(python: str, cwd: Path, env: Dict[str, str]) -> Any:
    code, output = run([python, "-m", "burrow_mcp", "doctor", "--json"], cwd, env, check=False)
    try:
        report = json.loads(output)
    except ValueError as exc:
        raise AssertionError(
            "doctor did not print JSON: {0}\n{1}".format(exc, output[-4000:])
        ) from exc
    return code, report


def main() -> int:
    gemini = shutil.which("gemini")
    require(gemini is not None, "gemini is not on PATH")
    python = sys.executable
    root = Path(tempfile.mkdtemp(prefix="burrow-gemini-e2e-"))
    home = root / "home"
    workspace = root / "workspace"
    untrusted = root / "untrusted"
    for path in (home, workspace, untrusted):
        path.mkdir(parents=True)

    env = dict(os.environ)
    env.update(
        {
            "GEMINI_CLI_HOME": str(home),
            "HOME": str(home),
            "USERPROFILE": str(home),
            "XDG_CONFIG_HOME": str(root / "config"),
            "APPDATA": str(root / "appdata"),
            "NO_PROXY": "127.0.0.1,localhost",
            "no_proxy": "127.0.0.1,localhost",
            "GEMINI_API_KEY": env.get("GEMINI_API_KEY") or "ci-invalid-key",
            "NO_COLOR": "1",
        }
    )
    for name in (
        "GEMINI_CLI_TRUST_WORKSPACE",
        "GEMINI_RESTRICTED_MODE",
        "GEMINI_CLI_TRUSTED_FOLDERS_PATH",
    ):
        env.pop(name, None)

    settings_path = home / ".gemini" / "settings.json"
    trust_file = home / ".gemini" / "trustedFolders.json"
    mcp_enablement = home / ".gemini" / "mcp-server-enablement.json"
    extension_enablement = home / ".gemini" / "extensions" / "extension-enablement.json"

    with MockBurrow() as burrow:
        section("setup")
        code, output = run(
            [
                python,
                "-m",
                "burrow_mcp",
                "setup",
                "--base-url",
                burrow.base_url,
                "--proxy-url",
                "",
            ],
            workspace,
            env,
        )
        require(settings_path.is_file(), "setup did not write Gemini settings", output)
        installed = extension_dir(settings_path)
        require(installed.is_dir(), "setup did not install the extension", output)
        print("setup: ok")

        trust_file.parent.mkdir(parents=True, exist_ok=True)
        trust_file.write_text(
            json.dumps({str(workspace.resolve()): "TRUST_FOLDER"}, indent=2) + "\n",
            encoding="utf-8",
        )

        section("doctor trusted folder")
        code, report = doctor(python, workspace, env)
        require(code == 0, "doctor should pass in a trusted folder", json.dumps(report))
        require(report["ok"], "doctor report should be ok", json.dumps(report))
        require(
            report["gemini"]["folder_trust"]["trusted"],
            "doctor should trust the workspace",
            json.dumps(report["gemini"]["folder_trust"]),
        )
        require(
            report["gemini"]["folder_trust"]["source"] == "file",
            "doctor should read trustedFolders.json",
            json.dumps(report["gemini"]["folder_trust"]),
        )
        require(
            report["gemini"]["enablement"]["server"]["enabled"],
            "the MCP server should be enabled",
        )
        require(
            report["gemini"]["enablement"]["extension"]["enabled"],
            "the extension should be enabled",
        )
        require(report["gemini"]["server"]["ok"], "the MCP server should handshake")
        require(report["gemini"]["server"]["tools"] == 16, "the MCP server should list 16 tools")
        require(report["gemini"]["extension"]["ok"], "the extension should match the wheel")
        require(all(hook["ok"] for hook in report["gemini"]["hooks"]), "both hooks should pass")
        require(all(probe["ok"] for probe in report["probes"]), "both API probes should pass")
        print("doctor trusted folder: ok")

        section("doctor untrusted folder")
        code, report = doctor(python, untrusted, env)
        require(code == 1, "doctor should fail in an untrusted folder")
        require(not report["ok"], "doctor should report the untrusted folder")
        require(
            not report["gemini"]["folder_trust"]["trusted"],
            "doctor should detect the untrusted folder",
        )
        require(
            "--skip-trust" in report["gemini"]["folder_trust"]["detail"],
            "doctor should explain how to trust the folder",
        )
        print("doctor untrusted folder: detected")

        section("Gemini extension validation")
        code, output = run(
            gemini_command(gemini, ["extensions", "validate", str(installed)]),
            workspace,
            env,
        )
        require(
            "successfully validated" in output.lower(),
            "Gemini should validate the extension",
            output,
        )
        code, output = run(
            gemini_command(gemini, ["extensions", "list", "-o", "json"]),
            workspace,
            env,
        )
        start = output.find("[")
        end = output.rfind("]")
        require(start != -1 and end != -1, "Gemini should print the extension list", output)
        extensions = json.loads(output[start : end + 1])
        names = [entry.get("name") for entry in extensions if isinstance(entry, dict)]
        require("burrow" in names, "Gemini should list the burrow extension", output)
        print("Gemini extension validation: ok")

        section("Gemini MCP server registration")
        code, output = run(gemini_command(gemini, ["mcp", "list"]), workspace, env)
        require("burrow:" in output, "Gemini should list the burrow MCP server", output)
        require(
            "Connected" in output,
            "Gemini should connect to the server in a trusted folder",
            output,
        )
        require(
            "Disabled" not in output,
            "Gemini should not disable the server in a trusted folder",
            output,
        )
        code, output = run(gemini_command(gemini, ["mcp", "list"]), untrusted, env)
        require(
            "burrow:" in output,
            "Gemini should still list the server in an untrusted folder",
            output,
        )
        require(
            "Disabled" in output, "Gemini should disable the server in an untrusted folder", output
        )
        print("Gemini MCP server registration: ok")

        section("SessionStart hook")
        code, output = run(
            gemini_command(
                gemini,
                [
                    "-p",
                    "say hi",
                    "--skip-trust",
                    "--debug",
                    "--output-format",
                    "json",
                ],
            ),
            workspace,
            env,
            check=False,
        )
        require(
            "Hook registry initialized with 2 hook entries" in output,
            "Gemini should load two hooks",
            output,
        )
        require(
            "Hook execution for SessionStart: 1 hooks executed successfully" in output,
            "the SessionStart hook should run",
            output,
        )
        require(
            "ParserError" not in output, "the SessionStart hook should not fail to parse", output
        )
        require(
            not re.search(r"Hook execution (failed|error)", output),
            "the SessionStart hook should not report an error",
            output,
        )
        require(
            "already registered. Overwriting" not in output,
            "the MCP server should be defined only once",
            output,
        )
        print("SessionStart hook: ok")

        section("BeforeTool hook and tool call")
        fake = root / "fake-tool-call.jsonl"
        responses = [
            {
                "method": "generateContent",
                "response": {
                    "candidates": [
                        {
                            "content": {"role": "model", "parts": [{"text": "{}"}]},
                            "finishReason": "STOP",
                            "index": 0,
                        }
                    ]
                },
            },
            {
                "method": "generateContent",
                "response": {
                    "candidates": [
                        {
                            "content": {"role": "model", "parts": [{"text": "{}"}]},
                            "finishReason": "STOP",
                            "index": 0,
                        }
                    ]
                },
            },
            {
                "method": "generateContent",
                "response": {
                    "candidates": [
                        {
                            "content": {"role": "model", "parts": [{"text": "{}"}]},
                            "finishReason": "STOP",
                            "index": 0,
                        }
                    ]
                },
            },
            {
                "method": "generateContentStream",
                "response": [
                    {
                        "candidates": [
                            {
                                "content": {
                                    "role": "model",
                                    "parts": [
                                        {
                                            "functionCall": {
                                                "name": BURROW_HEALTH_TOOL,
                                                "args": {},
                                            }
                                        }
                                    ],
                                },
                                "finishReason": "STOP",
                                "index": 0,
                            }
                        ]
                    }
                ],
            },
            {
                "method": "generateContentStream",
                "response": [
                    {
                        "candidates": [
                            {
                                "content": {"role": "model", "parts": [{"text": "done"}]},
                                "finishReason": "STOP",
                                "index": 0,
                            }
                        ]
                    }
                ],
            },
        ]
        fake.write_text(
            "\n".join(json.dumps(response) for response in responses) + "\n",
            encoding="utf-8",
        )
        burrow.paths.clear()
        code, output = run(
            gemini_command(
                gemini,
                [
                    "-p",
                    "call burrow health",
                    "--skip-trust",
                    "--debug",
                    "--output-format",
                    "json",
                    "--fake-responses-non-strict",
                    str(fake),
                    "--approval-mode",
                    "yolo",
                ],
            ),
            workspace,
            env,
            check=False,
        )
        require(
            "Hook execution for BeforeTool: 1 hooks executed successfully" in output,
            "the BeforeTool hook should run",
            output,
        )
        require(BURROW_HEALTH_TOOL in output, "Gemini should call burrow_health", output)
        require(MARKER in output, "the tool result should come from the mock Burrow server", output)
        require("burrow-triage" in output, "the burrow-triage skill should load", output)
        require(
            "burrow-cluster-health" in output,
            "the burrow-cluster-health skill should load",
            output,
        )
        require("ParserError" not in output, "the BeforeTool hook should not fail to parse", output)
        require(
            not re.search(r"Hook execution (failed|error)", output),
            "the BeforeTool hook should not report an error",
            output,
        )
        require(
            any("healthz" in path for path in burrow.paths),
            "the mock Burrow server should receive /api/healthz",
        )
        print("BeforeTool hook and tool call: ok")

        section("MCP server enablement")
        mcp_enablement.write_text(
            json.dumps({"burrow": {"enabled": False}}, indent=2) + "\n",
            encoding="utf-8",
        )
        code, report = doctor(python, workspace, env)
        require(code == 1, "doctor should fail when the MCP server is disabled")
        require(
            not report["gemini"]["enablement"]["server"]["enabled"],
            "doctor should report the disabled MCP server",
        )
        code, output = run(gemini_command(gemini, ["mcp", "list"]), workspace, env)
        require(
            "burrow:" in output and "Disabled" in output, "Gemini should disable the server", output
        )
        mcp_enablement.unlink()
        print("MCP server enablement: ok")

        section("Extension enablement")
        code, output = run(
            gemini_command(gemini, ["extensions", "disable", "burrow", "--scope", "workspace"]),
            workspace,
            env,
        )
        require("disabled" in output.lower(), "Gemini should disable the extension", output)
        print("extension enablement:", extension_enablement.read_text(encoding="utf-8").strip())
        print("workspace:", workspace.resolve())
        code, report = doctor(python, workspace, env)
        require(code == 1, "doctor should fail when the extension is disabled")
        require(
            not report["gemini"]["enablement"]["extension"]["enabled"],
            "doctor should report the disabled extension: {0}".format(
                json.dumps(report["gemini"]["enablement"]["extension"])
            ),
        )
        code, output = run(
            gemini_command(gemini, ["extensions", "enable", "burrow", "--scope", "workspace"]),
            workspace,
            env,
        )
        require("enabled" in output.lower(), "Gemini should enable the extension", output)
        code, report = doctor(python, workspace, env)
        require(code == 0, "doctor should pass after the extension is enabled")
        print("Extension enablement: ok")

        section("setup re-enables the extension and server")
        mcp_enablement.write_text(
            json.dumps({"burrow": {"enabled": False}, "other": {"enabled": False}}, indent=2)
            + "\n",
            encoding="utf-8",
        )
        extension_enablement.write_text(
            json.dumps(
                {
                    "burrow": {"overrides": ["!{0}/*".format(workspace.resolve())]},
                    "other": {"overrides": []},
                },
                indent=2,
            )
            + "\n",
            encoding="utf-8",
        )
        code, output = run(
            [
                python,
                "-m",
                "burrow_mcp",
                "setup",
                "--base-url",
                burrow.base_url,
                "--proxy-url",
                "",
            ],
            workspace,
            env,
        )
        mcp_data = json.loads(mcp_enablement.read_text(encoding="utf-8"))
        extension_data = json.loads(extension_enablement.read_text(encoding="utf-8"))
        require("burrow" not in mcp_data, "setup should clear the MCP server disable", output)
        require("other" in mcp_data, "setup should preserve other MCP server state", output)
        require("burrow" not in extension_data, "setup should clear the extension disable", output)
        require("other" in extension_data, "setup should preserve other extension state", output)
        code, report = doctor(python, workspace, env)
        require(code == 0, "doctor should pass after setup re-enables the install")
        print("setup re-enables the extension and server: ok")

    print("\nall Gemini install checks passed")
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except AssertionError as exc:
        print("\nFAILED: {0}".format(exc), file=sys.stderr)
        sys.exit(1)
