from __future__ import annotations

import json
import os
import stat
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from burrow_mcp.errors import SettingsError
from burrow_mcp.paths import default_config_dir
from burrow_mcp.settings import (
    Settings,
    default_config_file,
    load_config_file,
    write_config_file,
)


class ConfigPathTests(unittest.TestCase):
    def test_posix_path_uses_xdg_config_home(self) -> None:
        with (
            patch("burrow_mcp.paths.sys.platform", "linux"),
            patch.dict(os.environ, {"XDG_CONFIG_HOME": "/tmp/xdg"}, clear=True),
        ):
            self.assertEqual(default_config_dir(), Path("/tmp/xdg/burrow-mcp"))

    def test_posix_path_falls_back_to_home(self) -> None:
        with (
            patch("burrow_mcp.paths.sys.platform", "linux"),
            patch.dict(os.environ, {}, clear=True),
            patch("burrow_mcp.paths.Path.home", return_value=Path("/home/user")),
        ):
            self.assertEqual(
                default_config_dir(),
                Path("/home/user") / ".config" / "burrow-mcp",
            )

    def test_windows_path_uses_appdata(self) -> None:
        with (
            patch("burrow_mcp.paths.sys.platform", "win32"),
            patch.dict(os.environ, {"APPDATA": "/tmp/appdata"}, clear=True),
        ):
            self.assertEqual(default_config_dir(), Path("/tmp/appdata/burrow-mcp"))

    def test_windows_path_falls_back_to_home(self) -> None:
        with (
            patch("burrow_mcp.paths.sys.platform", "win32"),
            patch.dict(os.environ, {}, clear=True),
            patch("burrow_mcp.paths.Path.home", return_value=Path("C:/Users/runner")),
        ):
            self.assertEqual(
                default_config_dir(),
                Path("C:/Users/runner") / "AppData" / "Roaming" / "burrow-mcp",
            )

    def test_default_config_file(self) -> None:
        with patch("burrow_mcp.settings.default_config_dir", return_value=Path("/tmp/cfg")):
            self.assertEqual(default_config_file(), Path("/tmp/cfg/config.json"))


class LoadConfigFileTests(unittest.TestCase):
    def test_missing_file_returns_empty_mapping(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            self.assertEqual(load_config_file(Path(directory) / "missing.json"), {})

    def test_valid_file_maps_each_key(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "config.json"
            path.write_text(
                json.dumps(
                    {
                        "base_url": "https://burrow",
                        "proxy_url": "http://proxy:8080",
                        "proxy_username": "alice",
                        "proxy_auth": "basic",
                        "ca_bundle": "/tmp/ca.pem",
                    }
                ),
                encoding="utf-8",
            )
            self.assertEqual(
                load_config_file(path),
                {
                    "BURROW_BASE_URL": "https://burrow",
                    "BURROW_PROXY_URL": "http://proxy:8080",
                    "BURROW_PROXY_USERNAME": "alice",
                    "BURROW_PROXY_AUTH": "basic",
                    "BURROW_CA_BUNDLE": "/tmp/ca.pem",
                },
            )

    def test_null_value_is_skipped(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "config.json"
            path.write_text(
                json.dumps({"base_url": "https://burrow", "proxy_url": None}),
                encoding="utf-8",
            )
            self.assertEqual(load_config_file(path), {"BURROW_BASE_URL": "https://burrow"})

    def test_invalid_json_is_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "config.json"
            path.write_text("{", encoding="utf-8")
            with self.assertRaisesRegex(SettingsError, "not valid JSON"):
                load_config_file(path)

    def test_non_object_is_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "config.json"
            path.write_text("[]", encoding="utf-8")
            with self.assertRaisesRegex(SettingsError, "JSON object"):
                load_config_file(path)

    def test_unknown_key_is_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "config.json"
            path.write_text('{"mystery": "value"}', encoding="utf-8")
            with self.assertRaisesRegex(SettingsError, "unknown key"):
                load_config_file(path)

    def test_non_string_value_is_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "config.json"
            path.write_text('{"base_url": 3}', encoding="utf-8")
            with self.assertRaisesRegex(SettingsError, "must be a string"):
                load_config_file(path)

    def test_read_error_is_reported(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            with self.assertRaisesRegex(SettingsError, "Cannot read"):
                load_config_file(Path(directory))


class LoadSettingsTests(unittest.TestCase):
    def test_config_file_supplies_settings(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "config.json"
            path.write_text(
                json.dumps(
                    {
                        "base_url": "https://burrow",
                        "proxy_url": "http://proxy:8080",
                        "proxy_username": "alice",
                        "proxy_auth": "basic",
                    }
                ),
                encoding="utf-8",
            )
            settings = Settings.load({}, path)
            self.assertEqual(settings.base_url, "https://burrow")
            self.assertEqual(settings.proxy_url, "http://proxy:8080")
            self.assertEqual(settings.proxy_username, "alice")
            self.assertEqual(settings.proxy_auth, "basic")

    def test_environment_overrides_config_file(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "config.json"
            path.write_text(
                json.dumps(
                    {
                        "base_url": "https://file",
                        "proxy_url": "http://file-proxy:8080",
                        "proxy_auth": "basic",
                        "proxy_username": "file-user",
                    }
                ),
                encoding="utf-8",
            )
            settings = Settings.load(
                {
                    "BURROW_BASE_URL": "https://environment",
                    "BURROW_PROXY_AUTH": "none",
                },
                path,
            )
            self.assertEqual(settings.base_url, "https://environment")
            self.assertEqual(settings.proxy_auth, "none")

    def test_missing_file_and_empty_environment_is_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            with self.assertRaises(SettingsError):
                Settings.load({}, Path(directory) / "missing.json")

    def test_invalid_config_file_is_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "config.json"
            path.write_text("{", encoding="utf-8")
            with self.assertRaises(SettingsError):
                Settings.load({}, path)


class WriteConfigFileTests(unittest.TestCase):
    def test_writes_values_with_private_modes(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "nested" / "config.json"
            settings = Settings(
                base_url="https://burrow",
                proxy_url="http://proxy:8080",
                proxy_username="alice",
                proxy_auth="basic",
                ca_bundle="/tmp/ca.pem",
            )
            write_config_file(settings, path)
            payload = json.loads(path.read_text(encoding="utf-8"))
            self.assertEqual(
                payload,
                {
                    "base_url": "https://burrow",
                    "ca_bundle": "/tmp/ca.pem",
                    "proxy_auth": "basic",
                    "proxy_url": "http://proxy:8080",
                    "proxy_username": "alice",
                },
            )
            if os.name == "posix":
                self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)
                self.assertEqual(stat.S_IMODE(path.parent.stat().st_mode), 0o700)

    def test_omits_unset_optional_values(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "config.json"
            write_config_file(Settings(base_url="https://burrow"), path)
            self.assertEqual(
                json.loads(path.read_text(encoding="utf-8")),
                {"base_url": "https://burrow", "proxy_auth": "none"},
            )

    def test_windows_skips_mode_changes(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "config.json"
            with patch("burrow_mcp.settings.sys.platform", "win32"):
                write_config_file(Settings(base_url="https://burrow"), path)
            self.assertTrue(path.exists())

    def test_round_trip_through_load(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "config.json"
            original = Settings(
                base_url="https://burrow",
                proxy_url="http://proxy:8080",
                proxy_username="alice",
                proxy_auth="ntlm",
            )
            write_config_file(original, path)
            loaded = Settings.load({}, path)
            self.assertEqual(loaded.base_url, original.base_url)
            self.assertEqual(loaded.proxy_url, original.proxy_url)
            self.assertEqual(loaded.proxy_username, original.proxy_username)
            self.assertEqual(loaded.proxy_auth, original.proxy_auth)

    def test_default_path_is_used(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "config.json"
            with patch("burrow_mcp.settings.default_config_file", return_value=path):
                write_config_file(Settings(base_url="https://burrow"))
            self.assertTrue(path.exists())

    def test_replace_error_is_reported_and_temp_file_is_removed(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "config.json"
            with patch("burrow_mcp.settings.os.replace", side_effect=OSError("nope")):
                with self.assertRaisesRegex(SettingsError, "Cannot write"):
                    write_config_file(Settings(base_url="https://burrow"), path)
            self.assertEqual(list(Path(directory).glob(".config-*.json")), [])

    def test_missing_temp_file_during_cleanup_is_ignored(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "config.json"
            with (
                patch("burrow_mcp.settings.os.replace", side_effect=OSError("nope")),
                patch("burrow_mcp.settings.os.unlink", side_effect=FileNotFoundError),
            ):
                with self.assertRaisesRegex(SettingsError, "Cannot write"):
                    write_config_file(Settings(base_url="https://burrow"), path)

    def test_file_open_error_is_reported(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "config.json"
            with patch("burrow_mcp.settings.os.fdopen", side_effect=OSError("nope")):
                with self.assertRaisesRegex(SettingsError, "Cannot write"):
                    write_config_file(Settings(base_url="https://burrow"), path)


if __name__ == "__main__":
    unittest.main()
