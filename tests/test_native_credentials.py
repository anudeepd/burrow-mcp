from __future__ import annotations

import os
import sys
import unittest
import uuid

from burrow_mcp.credentials import (
    LinuxSecretServiceCredentialStore,
    MacSecurityCredentialStore,
)
from burrow_mcp.credentials_model import CredentialTarget

RUN_NATIVE = os.environ.get("BURROW_RUN_NATIVE_CREDENTIAL_TESTS") == "1"


@unittest.skipUnless(RUN_NATIVE, "native credential tests require explicit opt-in")
class NativeCredentialTests(unittest.TestCase):
    def _target(self) -> CredentialTarget:
        return CredentialTarget(
            service="burrow-mcp-ci-{0}".format(uuid.uuid4().hex),
            account="proxy",
        )

    @unittest.skipUnless(sys.platform == "darwin", "macOS Keychain only")
    def test_macos_keychain_round_trip(self) -> None:
        target = self._target()
        store = MacSecurityCredentialStore(target)
        if not store.is_available():
            self.skipTest("macOS security command is unavailable")
        try:
            store.set("macos-ci-secret")
            self.assertEqual(store.get(), "macos-ci-secret")
        finally:
            store.delete()

    @unittest.skipUnless(sys.platform.startswith("linux"), "Linux Secret Service only")
    def test_linux_secret_service_round_trip(self) -> None:
        target = self._target()
        store = LinuxSecretServiceCredentialStore(target)
        try:
            store.set("linux-ci-secret")
            self.assertEqual(store.get(), "linux-ci-secret")
        finally:
            store.delete()


if __name__ == "__main__":
    unittest.main()
