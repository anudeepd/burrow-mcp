"""Command-line entry point."""

from __future__ import annotations

import argparse
import getpass
import os
import sys
from typing import Optional, Sequence

from . import __version__
from .bridge import run_bridge
from .client import BurrowClient
from .credentials import (
    FileCredentialStore,
    selected_store,
)
from .credentials_model import CredentialTarget
from .doctor import build_doctor_report, doctor_json, print_doctor_human
from .errors import (
    BurrowMcpError,
    CredentialStoreError,
    CredentialStoreUnavailable,
    SettingsError,
)
from .http_server import run_http
from .server import run_stdio
from .settings import Settings
from .tools import build_tool_registry
from .transport import CurlTransport


def _target_from_env() -> CredentialTarget:
    return CredentialTarget(service="burrow-mcp", account="proxy")


def _credential_store(target: CredentialTarget):
    try:
        return selected_store(target)
    except CredentialStoreUnavailable:
        return FileCredentialStore(target)


def _run_credentials_set(target: CredentialTarget) -> int:
    password = getpass.getpass("Proxy password: ")
    if not password:
        print("burrow-mcp: proxy password is empty", file=sys.stderr)
        return 1
    store = _credential_store(target)
    try:
        store.set(password)
    except (CredentialStoreError, CredentialStoreUnavailable):
        store = FileCredentialStore(target)
        store.set(password)
    print("Stored proxy credential in {0}.".format(store.name))
    return 0


def _run_credentials_status(target: CredentialTarget) -> int:
    store = _credential_store(target)
    try:
        password = store.get()
    except (CredentialStoreError, CredentialStoreUnavailable):
        store = FileCredentialStore(target)
        password = store.get()
    if password is None:
        print("Proxy credential: absent")
        return 1
    print("Proxy credential: present")
    return 0


def _run_credentials_clear(target: CredentialTarget) -> int:
    store = _credential_store(target)
    try:
        removed = store.delete()
    except (CredentialStoreError, CredentialStoreUnavailable):
        store = FileCredentialStore(target)
        removed = store.delete()
    print("Proxy credential: {0}".format("cleared" if removed else "absent"))
    return 0


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="burrow-mcp")
    parser.add_argument("--version", action="version", version="burrow-mcp {0}".format(__version__))
    subparsers = parser.add_subparsers(dest="command")

    serve = subparsers.add_parser("serve", help="Run the MCP server (stdio by default).")
    serve.add_argument(
        "--http",
        action="store_true",
        help="Run the remote Streamable HTTP server instead of stdio.",
    )
    serve.add_argument("--host", default="127.0.0.1", help="HTTP bind host.")
    serve.add_argument("--port", type=int, default=8090, help="HTTP bind port.")
    serve.add_argument("--path", default="/mcp", help="HTTP MCP endpoint path.")
    serve.add_argument(
        "--public-url",
        default=None,
        help="External base URL for streamed download links.",
    )

    bridge = subparsers.add_parser(
        "bridge",
        help="Forward local stdio MCP traffic to a remote HTTP MCP server.",
    )
    bridge.add_argument("--url", default=None, help="Remote MCP endpoint URL.")

    doctor = subparsers.add_parser("doctor", help="Check configuration and Burrow access.")
    doctor.add_argument("--json", action="store_true", help="Print JSON.")

    credentials = subparsers.add_parser(
        "credentials", help="Manage the proxy password in the native store."
    )
    credential_commands = credentials.add_subparsers(dest="credential_command")
    set_parser = credential_commands.add_parser("set", help="Store a proxy password.")
    set_parser.add_argument("target", choices=["proxy"])
    status_parser = credential_commands.add_parser(
        "status", help="Report whether a proxy password is stored."
    )
    status_parser.add_argument("target", choices=["proxy"])
    clear_parser = credential_commands.add_parser("clear", help="Delete the stored proxy password.")
    clear_parser.add_argument("target", choices=["proxy"])
    return parser


def _run_doctor(settings: Settings, as_json: bool) -> int:
    client = BurrowClient(settings, transport=CurlTransport())
    report = build_doctor_report(settings, client)
    if as_json:
        print(doctor_json(report))
    else:
        print_doctor_human(report)
    return 0 if report["ok"] else 1


def _run_serve(
    settings: Settings,
    http: bool = False,
    host: str = "127.0.0.1",
    port: int = 8090,
    path: str = "/mcp",
    public_url: Optional[str] = None,
) -> int:
    client = BurrowClient(settings, transport=CurlTransport())
    if http:
        return run_http(
            settings,
            client,
            host=host,
            port=port,
            path=path,
            public_url=public_url,
        )
    registry = build_tool_registry(client)
    return run_stdio(registry)


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = _build_parser()
    args = parser.parse_args(argv)
    command = args.command or "serve"

    if command == "credentials":
        target = _target_from_env()
        credential_command = getattr(args, "credential_command", None)
        if credential_command == "set":
            return _run_credentials_set(target)
        if credential_command == "status":
            return _run_credentials_status(target)
        if credential_command == "clear":
            return _run_credentials_clear(target)
        parser.error("credentials requires set, status, or clear")

    if command == "bridge":
        bridge_url = getattr(args, "url", None) or os.environ.get("BURROW_MCP_URL")
        if not bridge_url:
            parser.error("bridge requires --url or BURROW_MCP_URL")
        try:
            return run_bridge(bridge_url)
        except SettingsError as exc:
            print("burrow-mcp: {0}".format(exc), file=sys.stderr)
            return 2
        except BurrowMcpError as exc:
            print("burrow-mcp: {0}".format(exc), file=sys.stderr)
            return 1

    try:
        settings = Settings.from_env(os.environ)
    except SettingsError as exc:
        print("burrow-mcp: {0}".format(exc), file=sys.stderr)
        return 2

    if command == "doctor":
        return _run_doctor(settings, bool(args.json))
    if command == "serve":
        try:
            return _run_serve(
                settings,
                bool(getattr(args, "http", False)),
                getattr(args, "host", "127.0.0.1"),
                getattr(args, "port", 8090),
                getattr(args, "path", "/mcp"),
                getattr(args, "public_url", None),
            )
        except BurrowMcpError as exc:
            print("burrow-mcp: {0}".format(exc), file=sys.stderr)
            return 1
    parser.error("unknown command")
    return 2


if __name__ == "__main__":
    sys.exit(main())
