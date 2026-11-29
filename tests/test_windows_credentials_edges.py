from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import burrow_mcp.windows_credentials as windows_credentials
from burrow_mcp.credentials_model import CredentialTarget
from burrow_mcp.errors import CredentialStoreError
from burrow_mcp.windows_credentials import WindowsCredentialStore, windows_credential_path


@unittest.skipUnless(sys.platform == "win32", "Windows DPAPI only")
class WindowsCredentialEdgeTests(unittest.TestCase):
    def setUp(self) -> None:
        self.target = CredentialTarget()
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name) / "credentials.dpapi"

    def test_metadata_and_default_path(self) -> None:
        store = WindowsCredentialStore(self.target, self.path)
        self.assertTrue(WindowsCredentialStore.is_available())
        self.assertEqual(store.name, "windows-dpapi")
        self.assertEqual(store._blob(b"")[0].cbData, 0)
        self.assertEqual(WindowsCredentialStore().target, CredentialTarget())
        self.assertTrue(str(WindowsCredentialStore(self.target).path).endswith("credentials.dpapi"))
        with patch.dict(os.environ, {"APPDATA": "C:/appdata"}, clear=False):
            self.assertEqual(
                windows_credential_path(),
                Path("C:/appdata") / "burrow-mcp" / "credentials.dpapi",
            )
        with patch.dict(os.environ, {}, clear=True):
            with patch.object(Path, "home", return_value=Path("C:/Users/runner")):
                self.assertIn("AppData", str(windows_credential_path()))

    def test_get_payload_validation(self) -> None:
        store = WindowsCredentialStore(self.target, self.path)
        self.path.write_bytes(b"encrypted")
        with patch.object(store, "_unprotect", return_value=b"{"):
            with self.assertRaises(CredentialStoreError):
                store.get()
        payloads = (
            (b"[]", CredentialStoreError),
            (
                json.dumps({"service": "other", "account": "proxy"}).encode(),
                None,
            ),
            (
                json.dumps({"service": "burrow-mcp", "account": "other"}).encode(),
                None,
            ),
            (
                json.dumps({"service": "burrow-mcp", "account": "proxy"}).encode(),
                None,
            ),
            (
                json.dumps({"service": "burrow-mcp", "account": "proxy", "password": 1}).encode(),
                CredentialStoreError,
            ),
        )
        for payload, error in payloads:
            with self.subTest(payload=payload):
                with patch.object(store, "_unprotect", return_value=payload):
                    if error is None:
                        self.assertIsNone(store.get())
                    else:
                        with self.assertRaises(error):
                            store.get()
        with patch.object(
            store,
            "_unprotect",
            return_value=b'{"service":"burrow-mcp","account":"proxy","password":"secret"}',
        ):
            self.assertEqual(store.get(), "secret")
        with patch.object(Path, "read_bytes", side_effect=OSError("bad")):
            with self.assertRaises(CredentialStoreError):
                store.get()

    def test_dpapi_failure_paths(self) -> None:
        class FailingCrypt:
            def CryptProtectData(self, *args):
                return 0

            def CryptUnprotectData(self, *args):
                return 0

        store = WindowsCredentialStore(self.target, self.path)
        with patch.object(windows_credentials, "_CRYPT32", FailingCrypt()):
            with self.assertRaises(CredentialStoreError):
                store._protect(b"x")
            with self.assertRaises(CredentialStoreError):
                store._unprotect(b"x")

    def test_set_and_delete_errors(self) -> None:
        store = WindowsCredentialStore(self.target, self.path)
        with patch("burrow_mcp.windows_credentials.os.replace", side_effect=OSError("bad")):
            with self.assertRaises(CredentialStoreError):
                store.set("secret")
        with (
            patch("burrow_mcp.windows_credentials.os.replace", side_effect=OSError("bad")),
            patch.object(Path, "unlink", side_effect=OSError("cleanup")),
        ):
            with self.assertRaises(CredentialStoreError):
                store.set("secret")
        self.assertFalse(store.delete())
        self.path.write_bytes(b"x")
        with patch.object(Path, "unlink", side_effect=OSError("bad")):
            with self.assertRaises(CredentialStoreError):
                store.delete()

    def test_real_round_trip_and_absence(self) -> None:
        store = WindowsCredentialStore(self.target, self.path)
        self.assertIsNone(store.get())
        store.set("real-secret")
        self.assertEqual(store.get(), "real-secret")
        self.assertTrue(store.delete())
        self.assertFalse(store.delete())
