from __future__ import annotations

import unittest

from burrow_mcp.errors import SettingsError
from burrow_mcp.settings import Settings


class SettingsTests(unittest.TestCase):
    def test_base_url_path_and_defaults(self) -> None:
        settings = Settings.from_env({"BURROW_BASE_URL": "https://burrow.example.com/burrow/"})
        self.assertEqual(settings.base_url, "https://burrow.example.com/burrow")
        self.assertEqual(
            settings.url_for("/api/meta"),
            "https://burrow.example.com/burrow/api/meta",
        )
        self.assertEqual(settings.proxy_auth, "none")
        self.assertEqual(settings.timeout, 30.0)
        self.assertEqual(settings.max_log_bytes, 1024 * 1024)
        self.assertEqual(settings.credential_account, "proxy")

    def test_proxy_defaults_to_basic_with_username(self) -> None:
        settings = Settings.from_env(
            {
                "BURROW_BASE_URL": "https://burrow.example.com",
                "BURROW_PROXY_URL": "http://proxy.example.com:8080",
                "BURROW_PROXY_USERNAME": "alice",
            }
        )
        self.assertEqual(settings.proxy_auth, "basic")
        self.assertEqual(settings.credential_account, "proxy")

    def test_required_base_url(self) -> None:
        with self.assertRaises(SettingsError):
            Settings.from_env({})

    def test_invalid_base_url(self) -> None:
        with self.assertRaises(SettingsError):
            Settings.from_env({"BURROW_BASE_URL": "ftp://burrow"})
        with self.assertRaises(SettingsError):
            Settings.from_env({"BURROW_BASE_URL": "https://user:pass@burrow"})

    def test_proxy_url_rejects_credentials_and_path(self) -> None:
        common = {"BURROW_BASE_URL": "https://burrow"}
        with self.assertRaises(SettingsError):
            Settings.from_env(dict(common, BURROW_PROXY_URL="http://user:pass@proxy:8080"))
        with self.assertRaises(SettingsError):
            Settings.from_env(dict(common, BURROW_PROXY_URL="http://proxy:8080/path"))

    def test_basic_auth_requires_username(self) -> None:
        with self.assertRaises(SettingsError):
            Settings.from_env(
                {
                    "BURROW_BASE_URL": "https://burrow",
                    "BURROW_PROXY_URL": "http://proxy:8080",
                    "BURROW_PROXY_AUTH": "basic",
                }
            )

    def test_auth_modes_and_numbers(self) -> None:
        settings = Settings.from_env(
            {
                "BURROW_BASE_URL": "https://burrow",
                "BURROW_PROXY_URL": "http://proxy:8080",
                "BURROW_PROXY_AUTH": "negotiate",
                "BURROW_TIMEOUT_SECONDS": "12.5",
                "BURROW_MAX_LOG_BYTES": "4096",
            }
        )
        self.assertEqual(settings.proxy_auth, "negotiate")
        self.assertEqual(settings.timeout, 12.5)
        self.assertEqual(settings.max_log_bytes, 4096)

    def test_download_settings(self) -> None:
        settings = Settings.from_env(
            {
                "BURROW_BASE_URL": "https://burrow",
                "BURROW_DOWNLOAD_DIR": "/tmp/burrow-downloads",
                "BURROW_MAX_DOWNLOAD_BYTES": "12345",
                "BURROW_DOWNLOAD_TIMEOUT_SECONDS": "45",
            }
        )
        self.assertEqual(settings.download_dir, "/tmp/burrow-downloads")
        self.assertEqual(settings.max_download_bytes, 12345)
        self.assertEqual(settings.download_timeout, 45)

    def test_authorization_is_not_in_repr(self) -> None:
        settings = Settings.from_env(
            {
                "BURROW_BASE_URL": "https://burrow",
                "BURROW_AUTHORIZATION": "Bearer very-secret",
            }
        )
        self.assertNotIn("very-secret", repr(settings))

    def test_authorization_rejects_newlines(self) -> None:
        with self.assertRaises(SettingsError):
            Settings.from_env(
                {
                    "BURROW_BASE_URL": "https://burrow",
                    "BURROW_AUTHORIZATION": "Bearer x\r\nInjected: yes",
                }
            )


if __name__ == "__main__":
    unittest.main()
