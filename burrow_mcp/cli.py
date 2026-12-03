"""Command-line entry point."""

from __future__ import annotations

import argparse
import getpass
import os
import shlex
import sys
from pathlib import Path
from typing import Optional, Sequence

from . import __version__
from .client import BurrowClient
from .credentials import (
    FileCredentialStore,
    default_credential_file,
    native_store,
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
from .gemini import (
    add_server,
    install_extension,
    remove_extension,
    remove_server,
)
from .gemini import (
    default_settings_file as default_gemini_settings_file,
)
from .paths import default_config_dir
from .server import run_stdio
from .settings import (
    PROXY_AUTH_MODES,
    Settings,
    default_config_file,
    write_config_file,
)
from .tools import build_tool_registry
from .transport import CurlTransport

NO_ENCRYPTED_STORE_MESSAGE = (
    "burrow-mcp: no encrypted credential store is available. "
    "Install libsecret-tools, set BURROW_PROXY_PASSWORD_FILE, "
    "or pass --allow-plaintext-fallback."
)


def _target_from_env() -> CredentialTarget:
    return CredentialTarget(service="burrow-mcp", account="proxy")


def _credential_store(target: CredentialTarget):
    try:
        return selected_store(target)
    except CredentialStoreUnavailable:
        return FileCredentialStore(target)


def _run_credentials_set(target: CredentialTarget, allow_plaintext: bool = False) -> int:
    password = getpass.getpass("Proxy password: ")
    if not password:
        print("burrow-mcp: proxy password is empty", file=sys.stderr)
        return 1
    store = native_store(target)
    if store is None:
        if not allow_plaintext:
            print(NO_ENCRYPTED_STORE_MESSAGE, file=sys.stderr)
            return 2
        store = FileCredentialStore(target)
    try:
        store.set(password)
    except (CredentialStoreError, CredentialStoreUnavailable) as exc:
        print("burrow-mcp: {0}".format(exc), file=sys.stderr)
        return 1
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


def _venv_removal_hint() -> Optional[str]:
    if sys.prefix == sys.base_prefix:
        return None
    if os.name == "nt":
        return 'Remove-Item -Recurse -Force "{0}"'.format(sys.prefix)
    return "rm -rf {0}".format(shlex.quote(sys.prefix))


def _run_uninstall(args: argparse.Namespace) -> int:
    dry_run = bool(getattr(args, "dry_run", False))
    target = _target_from_env()
    failed = False

    config_path = default_config_file()
    if not config_path.exists():
        print("No configuration file at {0}.".format(config_path))
    elif dry_run:
        print("Would remove configuration: {0}".format(config_path))
    else:
        try:
            config_path.unlink()
            print("Removed configuration: {0}".format(config_path))
        except OSError as exc:
            print(
                "burrow-mcp: cannot remove {0}: {1}".format(config_path, exc),
                file=sys.stderr,
            )
            failed = True

    store = native_store(target)
    if store is None:
        print("No native credential store is available.")
    elif dry_run:
        print("Would remove proxy credential from {0}.".format(store.name))
    else:
        try:
            if store.delete():
                print("Removed proxy credential from {0}.".format(store.name))
            else:
                print("No proxy credential in {0}.".format(store.name))
        except CredentialStoreError as exc:
            print("burrow-mcp: {0}".format(exc), file=sys.stderr)
            failed = True

    fallback_path = default_credential_file()
    if not fallback_path.exists():
        print("No fallback credential file at {0}.".format(fallback_path))
    elif dry_run:
        print("Would remove fallback credential file: {0}".format(fallback_path))
    else:
        fallback = FileCredentialStore(target, fallback_path)
        try:
            if fallback.delete():
                print("Removed fallback credential file: {0}".format(fallback_path))
            else:
                print(
                    "Fallback credential file belongs to another target. Not removed: {0}".format(
                        fallback_path
                    )
                )
        except CredentialStoreError as exc:
            print("burrow-mcp: {0}".format(exc), file=sys.stderr)
            failed = True

    gemini_path = default_gemini_settings_file()
    if dry_run:
        if gemini_path.exists():
            print("Would remove Burrow MCP server from {0}.".format(gemini_path))
        else:
            print("No Gemini settings file at {0}.".format(gemini_path))
        extension = gemini_path.parent / "extensions" / "burrow"
        if extension.is_symlink() or extension.exists():
            print("Would remove Gemini extension: {0}.".format(extension))
    else:
        try:
            action = remove_server(gemini_path)
        except SettingsError as exc:
            print("burrow-mcp: {0}".format(exc), file=sys.stderr)
            failed = True
        else:
            if action == "removed":
                print("Removed Burrow MCP server from {0}.".format(gemini_path))
            elif action == "removed_empty":
                print("Removed Burrow MCP server and empty settings file {0}.".format(gemini_path))
            else:
                print("No Burrow MCP server in {0}.".format(gemini_path))

        try:
            removed = remove_extension()
        except SettingsError as exc:
            print("burrow-mcp: {0}".format(exc), file=sys.stderr)
            failed = True
        else:
            for path in removed:
                print("Removed Gemini extension: {0}.".format(path))

    if dry_run:
        print("Dry run. No files or credentials changed.")
        return 0

    try:
        default_config_dir().rmdir()
    except OSError:
        pass

    hint = _venv_removal_hint()
    if hint:
        print("To remove the Python environment, run: {0}".format(hint))
    return 1 if failed else 0


def _ask(prompt: str, default: Optional[str] = None) -> str:
    suffix = " [{0}]".format(default) if default else ""
    value = input("{0}{1}: ".format(prompt, suffix)).strip()
    if value:
        return value
    return default or ""


def _run_setup(args: argparse.Namespace) -> int:
    target = _target_from_env()
    base_url = getattr(args, "base_url", None) or _ask("Burrow base URL")
    if not base_url:
        print("burrow-mcp: Burrow base URL is required", file=sys.stderr)
        return 2

    proxy_url = getattr(args, "proxy_url", None)
    if proxy_url is None:
        proxy_url = _ask("Proxy URL (empty for no proxy)", "")
    proxy_username = getattr(args, "proxy_username", None)
    if proxy_url:
        if proxy_username is None:
            proxy_username = _ask("Proxy user name (empty for none)", "")
        default_auth = "basic" if proxy_username else "none"
        proxy_auth = getattr(args, "proxy_auth", None) or _ask(
            "Proxy auth mode ({0})".format("/".join(PROXY_AUTH_MODES)),
            default_auth,
        )
    else:
        proxy_username = None
        proxy_auth = "none"
    ca_bundle = getattr(args, "ca_bundle", None)

    environment = {
        "BURROW_BASE_URL": base_url,
        "BURROW_PROXY_AUTH": proxy_auth,
    }
    if proxy_url:
        environment["BURROW_PROXY_URL"] = proxy_url
    if proxy_username:
        environment["BURROW_PROXY_USERNAME"] = proxy_username
    if ca_bundle:
        environment["BURROW_CA_BUNDLE"] = ca_bundle
    try:
        settings = Settings.from_env(environment)
    except SettingsError as exc:
        print("burrow-mcp: {0}".format(exc), file=sys.stderr)
        return 2

    store = None
    if settings.proxy_url and settings.proxy_auth in ("basic", "ntlm"):
        password = getpass.getpass("Proxy password: ")
        if not password:
            print("burrow-mcp: proxy password is empty", file=sys.stderr)
            return 1
        store = native_store(target)
        if store is None:
            if not getattr(args, "allow_plaintext_fallback", False):
                print(NO_ENCRYPTED_STORE_MESSAGE, file=sys.stderr)
                return 2
            store = FileCredentialStore(target)
        try:
            store.set(password)
        except (CredentialStoreError, CredentialStoreUnavailable) as exc:
            print("burrow-mcp: {0}".format(exc), file=sys.stderr)
            return 1

    try:
        config_path = default_config_file()
        write_config_file(settings, config_path)
    except SettingsError as exc:
        print("burrow-mcp: {0}".format(exc), file=sys.stderr)
        return 1
    print("Configuration saved to {0}.".format(config_path))
    if store is not None:
        print("Proxy password stored in {0}.".format(store.name))

    if not getattr(args, "no_gemini", False):
        gemini_path = default_gemini_settings_file()
        try:
            action = add_server(gemini_path)
        except SettingsError as exc:
            print("burrow-mcp: {0}".format(exc), file=sys.stderr)
            return 1
        print(
            "Gemini CLI MCP server {0} in {1}.".format(
                "updated" if action == "updated" else "added", gemini_path
            )
        )
        try:
            extension = install_extension(gemini_path, sys.executable, __version__)
        except SettingsError as exc:
            print("burrow-mcp: {0}".format(exc), file=sys.stderr)
            return 1
        print("Gemini extension installed in {0}.".format(extension))
        print("Restart Gemini CLI to load it.")

    print("Run `burrow-mcp doctor` to verify.")
    return 0


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="burrow-mcp")
    parser.add_argument("--version", action="version", version="burrow-mcp {0}".format(__version__))
    subparsers = parser.add_subparsers(dest="command")

    serve = subparsers.add_parser("serve", help="Run the local stdio MCP server.")
    serve.add_argument("--config", default=None, help="Configuration file to load.")

    setup = subparsers.add_parser("setup", help="Save Burrow and proxy settings.")
    setup.add_argument("--base-url", default=None, help="Burrow base URL.")
    setup.add_argument("--proxy-url", default=None, help="HTTP or HTTPS proxy URL.")
    setup.add_argument("--proxy-username", default=None, help="Proxy user name.")
    setup.add_argument(
        "--proxy-auth",
        choices=PROXY_AUTH_MODES,
        default=None,
        help="Proxy authentication mode.",
    )
    setup.add_argument("--ca-bundle", default=None, help="CA bundle path for curl.")
    setup.add_argument(
        "--allow-plaintext-fallback",
        action="store_true",
        help="Store the proxy password in a private plaintext file when no native store exists.",
    )
    setup.add_argument(
        "--no-gemini",
        action="store_true",
        help="Do not add the MCP server to Gemini CLI settings.",
    )

    doctor = subparsers.add_parser("doctor", help="Check configuration and Burrow access.")
    doctor.add_argument("--json", action="store_true", help="Print JSON.")

    uninstall = subparsers.add_parser(
        "uninstall", help="Remove the configuration file and proxy credential."
    )
    uninstall.add_argument(
        "--dry-run",
        action="store_true",
        help="Show what would be removed without changing anything.",
    )

    credentials = subparsers.add_parser(
        "credentials", help="Manage the proxy password in the native store."
    )
    credential_commands = credentials.add_subparsers(dest="credential_command")
    set_parser = credential_commands.add_parser("set", help="Store a proxy password.")
    set_parser.add_argument("target", choices=["proxy"])
    set_parser.add_argument(
        "--allow-plaintext-fallback",
        action="store_true",
        help="Store the password in a private plaintext file when no native store exists.",
    )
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


def _run_serve(settings: Settings) -> int:
    client = BurrowClient(settings, transport=CurlTransport())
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
            return _run_credentials_set(
                target,
                bool(getattr(args, "allow_plaintext_fallback", False)),
            )
        if credential_command == "status":
            return _run_credentials_status(target)
        if credential_command == "clear":
            return _run_credentials_clear(target)
        parser.error("credentials requires set, status, or clear")

    if command == "setup":
        return _run_setup(args)

    if command == "uninstall":
        return _run_uninstall(args)

    if command == "serve":
        config = getattr(args, "config", None)
        try:
            settings = Settings.load(os.environ, Path(config) if config else None)
        except SettingsError as exc:
            print("burrow-mcp: {0}".format(exc), file=sys.stderr)
            return 2
        try:
            return _run_serve(settings)
        except BurrowMcpError as exc:
            print("burrow-mcp: {0}".format(exc), file=sys.stderr)
            return 1

    try:
        settings = Settings.load(os.environ)
    except SettingsError as exc:
        print("burrow-mcp: {0}".format(exc), file=sys.stderr)
        return 2

    if command == "doctor":
        return _run_doctor(settings, bool(args.json))
    parser.error("unknown command")
    return 2


if __name__ == "__main__":
    sys.exit(main())
