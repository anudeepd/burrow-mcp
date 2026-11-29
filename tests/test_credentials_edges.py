from __future__ import annotations

import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from burrow_mcp.credentials import (
    CredentialResolver,
    FileCredentialStore,
    LinuxSecretServiceCredentialStore,
    MacSecurityCredentialStore,
    _require_private_file,
    default_credential_file,
    read_password_file,
    selected_store,
)
from burrow_mcp.credentials_model import CredentialTarget
from burrow_mcp.errors import CredentialError, CredentialStoreError, CredentialStoreUnavailable


class FakeStore:
    name = "fake"

    def __init__(self, password=None, error=None):
        self.password = password
        self.error = error

    def get(self):
        if self.error:
            raise self.error
        return self.password


class CredentialEdgeTests(unittest.TestCase):
    def setUp(self) -> None:
        self.target = CredentialTarget()
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)

    def test_default_paths_for_windows_and_xdg(self) -> None:
        with (
            patch("burrow_mcp.credentials.sys.platform", "win32"),
            patch.dict(os.environ, {"APPDATA": "/appdata"}, clear=True),
        ):
            self.assertEqual(
                default_credential_file(),
                Path("/appdata") / "burrow-mcp" / "credentials.json",
            )
        with (
            patch("burrow_mcp.credentials.sys.platform", "win32"),
            patch.dict(os.environ, {}, clear=True),
        ):
            with patch.object(Path, "home", return_value=Path("C:/Users/runner")):
                self.assertIn("AppData", str(default_credential_file()))
        with (
            patch("burrow_mcp.credentials.sys.platform", "linux"),
            patch.dict(os.environ, {"XDG_CONFIG_HOME": "/xdg"}, clear=True),
        ):
            self.assertEqual(default_credential_file(), Path("/xdg/burrow-mcp/credentials.json"))
        with (
            patch("burrow_mcp.credentials.sys.platform", "linux"),
            patch.dict(os.environ, {}, clear=True),
        ):
            with patch.object(Path, "home", return_value=Path("/home/runner")):
                self.assertIn(".config", str(default_credential_file()))

    def test_private_file_skips_on_non_posix(self) -> None:
        path = self.root / "x"
        path.write_text("x")
        with patch("burrow_mcp.credentials.os.name", "nt"):
            _require_private_file(path)

    def test_password_file_errors(self) -> None:
        with self.assertRaises(CredentialError):
            read_password_file(str(self.root / "missing"))
        path = self.root / "password"
        path.write_text("secret")
        os.chmod(path, 0o600)
        with patch.object(Path, "read_text", side_effect=PermissionError):
            with self.assertRaises(CredentialError):
                read_password_file(str(path))
        with patch.object(Path, "read_text", side_effect=OSError("bad")):
            with self.assertRaises(CredentialError):
                read_password_file(str(path))

    def test_mac_store_subprocess_errors_and_success(self) -> None:
        store = MacSecurityCredentialStore(self.target)
        self.assertEqual(store.name, "macos-keychain")
        with patch("burrow_mcp.credentials.subprocess.run", side_effect=OSError("no")):
            with self.assertRaises(CredentialStoreUnavailable):
                store._run([])
        self.assertEqual(
            store._stderr_detail(subprocess.CompletedProcess([], 1, b"", b"a\nb")), "a b"
        )
        self.assertEqual(store._stderr_detail(subprocess.CompletedProcess([], 1, b"", None)), "")
        with patch(
            "burrow_mcp.credentials.subprocess.run",
            return_value=subprocess.CompletedProcess([], 2, b"", b"bad"),
        ):
            with self.assertRaises(CredentialStoreError):
                store.get()
        with patch(
            "burrow_mcp.credentials.subprocess.run",
            return_value=subprocess.CompletedProcess([], 2, b"", b""),
        ):
            with self.assertRaises(CredentialStoreError):
                store.get()
        with patch(
            "burrow_mcp.credentials.subprocess.run",
            return_value=subprocess.CompletedProcess([], 0, b"secret\n", b""),
        ):
            self.assertEqual(store.get(), "secret")
        with patch(
            "burrow_mcp.credentials.subprocess.run",
            return_value=subprocess.CompletedProcess([], 2, b"", b"bad"),
        ):
            with self.assertRaises(CredentialStoreError):
                store.set("x")
        with patch(
            "burrow_mcp.credentials.subprocess.run",
            return_value=subprocess.CompletedProcess([], 2, b"", b""),
        ):
            with self.assertRaises(CredentialStoreError):
                store.set("x")
        with patch(
            "burrow_mcp.credentials.subprocess.run",
            return_value=subprocess.CompletedProcess([], 0, b"", b""),
        ):
            self.assertTrue(store.delete())
        with patch(
            "burrow_mcp.credentials.subprocess.run",
            return_value=subprocess.CompletedProcess([], 44, b"", b""),
        ):
            self.assertFalse(store.delete())
        with patch(
            "burrow_mcp.credentials.subprocess.run",
            return_value=subprocess.CompletedProcess([], 2, b"", b"bad"),
        ):
            with self.assertRaises(CredentialStoreError):
                store.delete()
        with patch(
            "burrow_mcp.credentials.subprocess.run",
            return_value=subprocess.CompletedProcess([], 2, b"", b""),
        ):
            with self.assertRaises(CredentialStoreError):
                store.delete()

    def test_linux_store_subprocess_errors_and_success(self) -> None:
        with patch("burrow_mcp.credentials.shutil.which", return_value=None):
            with self.assertRaises(CredentialStoreUnavailable):
                LinuxSecretServiceCredentialStore(self.target)
        store = LinuxSecretServiceCredentialStore(self.target, secret_tool_path="/secret-tool")
        self.assertEqual(store.name, "linux-secret-service")
        with patch("burrow_mcp.credentials.subprocess.run", side_effect=OSError("no")):
            with self.assertRaises(CredentialStoreUnavailable):
                store._run([])
        self.assertEqual(
            store._stderr_detail(subprocess.CompletedProcess([], 1, b"", b"a\nb")), "a b"
        )
        self.assertEqual(store._stderr_detail(subprocess.CompletedProcess([], 1, b"", None)), "")
        with patch(
            "burrow_mcp.credentials.subprocess.run",
            return_value=subprocess.CompletedProcess([], 2, b"", b"bad"),
        ):
            with self.assertRaises(CredentialStoreError):
                store.get()
        with patch(
            "burrow_mcp.credentials.subprocess.run",
            return_value=subprocess.CompletedProcess([], 2, b"", b""),
        ):
            with self.assertRaises(CredentialStoreError):
                store.get()
        with patch(
            "burrow_mcp.credentials.subprocess.run",
            return_value=subprocess.CompletedProcess([], 2, b"", b"bad"),
        ):
            with self.assertRaises(CredentialStoreError):
                store.set("x")
        with patch(
            "burrow_mcp.credentials.subprocess.run",
            return_value=subprocess.CompletedProcess([], 2, b"", b""),
        ):
            with self.assertRaises(CredentialStoreError):
                store.set("x")
        with patch(
            "burrow_mcp.credentials.subprocess.run",
            return_value=subprocess.CompletedProcess([], 0, b"", b""),
        ):
            self.assertTrue(store.delete())
        with patch(
            "burrow_mcp.credentials.subprocess.run",
            return_value=subprocess.CompletedProcess([], 2, b"", b"bad"),
        ):
            with self.assertRaises(CredentialStoreError):
                store.delete()
        with patch(
            "burrow_mcp.credentials.subprocess.run",
            return_value=subprocess.CompletedProcess([], 2, b"", b""),
        ):
            with self.assertRaises(CredentialStoreError):
                store.delete()

    def test_file_store_invalid_json_and_payload_shapes(self) -> None:
        path = self.root / "credentials.json"
        path.write_text("{", encoding="utf-8")
        os.chmod(path, 0o600)
        store = FileCredentialStore(self.target, path)
        with self.assertRaises(CredentialStoreError):
            store.get()
        path.write_text("[]", encoding="utf-8")
        with self.assertRaises(CredentialStoreError):
            store.get()
        path.write_text(json.dumps({"service": "other", "account": "proxy"}), encoding="utf-8")
        self.assertIsNone(store.get())
        path.write_text(json.dumps({"service": "burrow-mcp", "account": "other"}), encoding="utf-8")
        self.assertIsNone(store.get())
        path.write_text(json.dumps({"service": "burrow-mcp", "account": "proxy"}), encoding="utf-8")
        self.assertIsNone(store.get())
        path.write_text(
            json.dumps({"service": "burrow-mcp", "account": "proxy", "password": 1}),
            encoding="utf-8",
        )
        with self.assertRaises(CredentialStoreError):
            store.get()

    def test_file_store_set_and_delete_os_errors(self) -> None:
        path = self.root / "credentials.json"
        store = FileCredentialStore(self.target, path)
        with patch.object(Path, "mkdir", side_effect=OSError("bad")):
            with self.assertRaises(CredentialStoreError):
                store.set("secret")
        path.write_text(json.dumps({"service": "other", "account": "proxy"}), encoding="utf-8")
        os.chmod(path, 0o600)
        self.assertFalse(store.delete())
        FileCredentialStore(self.target, path).set("secret")
        with patch.object(Path, "unlink", side_effect=OSError("bad")):
            with self.assertRaises(CredentialStoreError):
                store.delete()
        with patch.object(Path, "unlink", side_effect=FileNotFoundError):
            with self.assertRaises(CredentialStoreError):
                store.delete()

    def test_store_selection_and_resolver_fallbacks(self) -> None:
        path = self.root / "credentials.json"
        FileCredentialStore(self.target, path).set("fallback")
        with patch("burrow_mcp.credentials.native_store", return_value=None):
            self.assertIsInstance(selected_store(self.target, path), FileCredentialStore)
        self.assertIsInstance(
            selected_store(self.target, path, prefer_native=False), FileCredentialStore
        )
        with patch("burrow_mcp.credentials.native_store", return_value=FakeStore("native")):
            resolver = CredentialResolver(self.target, environ={}, file_path=path)
            self.assertEqual(resolver.resolve_with_source(), ("native", "fake"))
        with patch(
            "burrow_mcp.credentials.native_store",
            return_value=FakeStore(error=CredentialStoreError("bad")),
        ):
            resolver = CredentialResolver(self.target, environ={}, file_path=path)
            self.assertEqual(resolver.resolve_with_source(), ("fallback", "config-file"))
        with patch("burrow_mcp.credentials.native_store", return_value=None):
            resolver = CredentialResolver(self.target, environ={}, file_path=path)
            self.assertEqual(resolver.resolve_with_source(), ("fallback", "config-file"))
        self.assertEqual(
            CredentialResolver(self.target, environ={"BURROW_PROXY_PASSWORD": "env"}).resolve(),
            "env",
        )

    def test_credentials_file_write_closes_fd_on_failure(self) -> None:
        path = self.root / "credentials.json"
        store = FileCredentialStore(self.target, path)
        original_chmod = os.chmod

        def chmod(value, mode):
            if str(value).endswith(".json"):
                raise OSError("bad")
            return original_chmod(value, mode)

        with patch("burrow_mcp.credentials.os.chmod", side_effect=chmod):
            with self.assertRaises(CredentialStoreError):
                store.set("secret")

    def test_file_store_skips_posix_chmod_on_windows(self) -> None:
        path = self.root / "credentials.json"
        store = FileCredentialStore(self.target, path)
        with patch("burrow_mcp.credentials.os.name", "nt"):
            store.set("secret")
        self.assertEqual(store.get(), "secret")

    def test_selected_store_native_branch(self) -> None:
        with patch("burrow_mcp.credentials.native_store", return_value=FakeStore("native")):
            self.assertEqual(selected_store(self.target).name, "fake")
