from __future__ import annotations

import os
import stat
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from burrow_mcp.credentials import (
    CredentialResolver,
    FileCredentialStore,
    LinuxSecretServiceCredentialStore,
    MacSecurityCredentialStore,
    native_store,
    read_password_file,
    selected_store,
)
from burrow_mcp.credentials_model import CredentialTarget
from burrow_mcp.errors import CredentialStoreError, CredentialStoreUnavailable
from burrow_mcp.windows_credentials import WindowsCredentialStore


class FakeStore:
    name = "fake-native"

    def __init__(self, password=None, error=None) -> None:
        self.password = password
        self.error = error
        self.get_calls = 0

    def get(self):
        self.get_calls += 1
        if self.error:
            raise self.error
        return self.password


class CredentialTests(unittest.TestCase):
    def setUp(self) -> None:
        self.target = CredentialTarget()
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)

    def _password_file(self, value: str = "file-secret") -> Path:
        path = self.root / "password"
        path.write_text(value + "\n", encoding="utf-8")
        os.chmod(path, 0o600)
        return path

    def test_environment_password_precedes_every_other_source(self) -> None:
        store = FakeStore(password="native-secret")
        resolver = CredentialResolver(
            self.target,
            environ={"BURROW_PROXY_PASSWORD": "env-secret"},
            store=store,
        )
        self.assertEqual(resolver.resolve_with_source(), ("env-secret", "environment"))
        self.assertEqual(store.get_calls, 0)

    def test_empty_environment_password_falls_through(self) -> None:
        store = FakeStore(password="native-secret")
        resolver = CredentialResolver(
            self.target,
            environ={"BURROW_PROXY_PASSWORD": ""},
            store=store,
        )
        self.assertEqual(resolver.resolve_with_source(), ("native-secret", "fake-native"))

    def test_password_file_precedes_native_store(self) -> None:
        path = self._password_file()
        store = FakeStore(password="native-secret")
        resolver = CredentialResolver(
            self.target,
            environ={"BURROW_PROXY_PASSWORD_FILE": str(path)},
            store=store,
        )
        self.assertEqual(resolver.resolve_with_source(), ("file-secret", "password_file"))
        self.assertEqual(store.get_calls, 0)

    def test_native_store_precedes_fallback_config_file(self) -> None:
        fallback_path = self.root / "credentials.json"
        FileCredentialStore(self.target, fallback_path).set("fallback-secret")
        store = FakeStore(password="native-secret")
        resolver = CredentialResolver(self.target, environ={}, store=store, file_path=fallback_path)
        self.assertEqual(resolver.resolve_with_source(), ("native-secret", "fake-native"))

    def test_unavailable_native_store_uses_config_file(self) -> None:
        fallback_path = self.root / "credentials.json"
        FileCredentialStore(self.target, fallback_path).set("fallback-secret")
        store = FakeStore(error=CredentialStoreUnavailable("unavailable"))
        resolver = CredentialResolver(self.target, environ={}, store=store, file_path=fallback_path)
        self.assertEqual(resolver.resolve_with_source(), ("fallback-secret", "config-file"))

    def test_failed_native_read_uses_config_file(self) -> None:
        fallback_path = self.root / "credentials.json"
        FileCredentialStore(self.target, fallback_path).set("fallback-secret")
        store = FakeStore(error=CredentialStoreError("keychain locked"))
        resolver = CredentialResolver(self.target, environ={}, store=store, file_path=fallback_path)
        self.assertEqual(resolver.resolve_with_source(), ("fallback-secret", "config-file"))

    def test_config_file_round_trip_and_mode(self) -> None:
        path = self.root / "credentials.json"
        store = FileCredentialStore(self.target, path)
        store.set("config-secret")
        if os.name == "posix":
            self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)
        self.assertEqual(store.get(), "config-secret")
        self.assertTrue(store.delete())
        self.assertFalse(store.delete())

    @unittest.skipUnless(os.name == "posix", "POSIX file modes only")
    def test_open_config_file_is_rejected(self) -> None:
        path = self.root / "credentials.json"
        store = FileCredentialStore(self.target, path)
        store.set("config-secret")
        os.chmod(path, 0o644)
        with self.assertRaises(CredentialStoreError):
            store.get()

    @unittest.skipUnless(os.name == "posix", "POSIX file modes only")
    def test_open_password_file_is_rejected(self) -> None:
        path = self._password_file()
        os.chmod(path, 0o644)
        with self.assertRaises(CredentialStoreError):
            read_password_file(str(path))

    def test_darwin_selection_uses_native_store(self) -> None:
        with (
            patch("burrow_mcp.credentials.sys.platform", "darwin"),
            patch("burrow_mcp.credentials.os.path.exists", return_value=True),
        ):
            store = native_store(self.target)
        self.assertIsInstance(store, MacSecurityCredentialStore)

    def test_linux_selection_uses_secret_tool_when_available(self) -> None:
        with (
            patch("burrow_mcp.credentials.sys.platform", "linux"),
            patch("burrow_mcp.credentials.shutil.which", return_value="/usr/bin/secret-tool"),
        ):
            store = native_store(self.target)
        self.assertIsInstance(store, LinuxSecretServiceCredentialStore)

    def test_linux_secret_tool_round_trip(self) -> None:
        store = LinuxSecretServiceCredentialStore(
            self.target, secret_tool_path="/usr/bin/secret-tool"
        )
        with patch(
            "burrow_mcp.credentials.subprocess.run",
            return_value=subprocess.CompletedProcess([], 0, b"linux-secret\n", b""),
        ) as run:
            self.assertEqual(store.get(), "linux-secret")
        self.assertEqual(run.call_args[0][0][1], "lookup")

        with patch(
            "burrow_mcp.credentials.subprocess.run",
            return_value=subprocess.CompletedProcess([], 0, b"", b""),
        ) as run:
            store.set("secret")
        argv = run.call_args[0][0]
        self.assertEqual(argv[1], "store")
        self.assertEqual(run.call_args.kwargs["input"], b"secret")

        with patch(
            "burrow_mcp.credentials.subprocess.run",
            return_value=subprocess.CompletedProcess([], 1, b"", b""),
        ):
            self.assertIsNone(store.get())
            self.assertFalse(store.delete())

    def test_windows_selection_uses_windows_store_without_api_calls(self) -> None:
        with patch("burrow_mcp.credentials.sys.platform", "win32"):
            store = native_store(self.target)
        self.assertIsInstance(store, WindowsCredentialStore)

    def test_unsupported_platform_uses_file_store(self) -> None:
        with (
            patch("burrow_mcp.credentials.sys.platform", "linux"),
            patch("burrow_mcp.credentials.shutil.which", return_value=None),
        ):
            store = selected_store(self.target, self.root / "credentials.json")
        self.assertIsInstance(store, FileCredentialStore)

    def test_macos_missing_item_is_absence_not_error(self) -> None:
        proc = subprocess.CompletedProcess([], 44, b"", b"")
        store = MacSecurityCredentialStore(self.target)
        with patch("burrow_mcp.credentials.subprocess.run", return_value=proc):
            self.assertIsNone(store.get())

    def test_macos_store_set_uses_password_argument(self) -> None:
        proc = subprocess.CompletedProcess([], 0, b"", b"")
        store = MacSecurityCredentialStore(self.target)
        with patch("burrow_mcp.credentials.subprocess.run", return_value=proc) as run:
            store.set("secret")
        argv = run.call_args[0][0]
        self.assertEqual(argv[-2:], ["-w", "secret"])
        self.assertIsNone(run.call_args.kwargs.get("input"))

    def test_windows_store_imports_and_guards_platform(self) -> None:
        if os.name != "nt":
            with self.assertRaises(CredentialStoreUnavailable):
                WindowsCredentialStore(self.target)

    @unittest.skipUnless(sys.platform == "win32", "Windows DPAPI only")
    def test_windows_dpapi_round_trip(self) -> None:
        path = self.root / "credentials.dpapi"
        store = WindowsCredentialStore(self.target, path=path)
        store.set("windows-secret")
        self.assertEqual(store.get(), "windows-secret")
        self.assertTrue(store.delete())
        self.assertIsNone(store.get())


if __name__ == "__main__":
    unittest.main()
