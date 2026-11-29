from __future__ import annotations

import json
import unittest
from unittest.mock import patch

from burrow_mcp.doctor import build_doctor_report, doctor_json
from burrow_mcp.errors import HttpError
from burrow_mcp.settings import Settings


class FakeBurrow:
    def __init__(self, fail_meta=False) -> None:
        self.fail_meta = fail_meta

    def meta(self):
        if self.fail_meta:
            raise HttpError(502, "upstream unavailable", "/api/meta")
        return {"name": "burrow"}

    def list_apps(self, limit=100, offset=0, **kwargs):
        return {"apps": {"app": []}, "limit": limit}


class DoctorTests(unittest.TestCase):
    def _settings(self) -> Settings:
        return Settings.from_env(
            {
                "BURROW_BASE_URL": "https://burrow.example.com",
                "BURROW_PROXY_URL": "http://proxy.example.com:8080",
                "BURROW_PROXY_USERNAME": "alice",
                "BURROW_PROXY_PASSWORD": "doctor-secret",
                "BURROW_AUTHORIZATION": "Bearer site-secret",
            }
        )

    def test_report_redacts_secrets_and_passes_valid_probes(self) -> None:
        with (
            patch("burrow_mcp.doctor.curl_version", return_value="curl 8.0"),
            patch(
                "burrow_mcp.doctor._proxy_reachable",
                return_value={"configured": True, "reachable": True},
            ),
        ):
            report = build_doctor_report(self._settings(), FakeBurrow())
        text = doctor_json(report)
        self.assertTrue(report["ok"])
        self.assertNotIn("doctor-secret", text)
        self.assertNotIn("site-secret", text)
        self.assertEqual(json.loads(text)["config"]["authorization"], "set")

    def test_http_probe_failure_sets_not_ok(self) -> None:
        with (
            patch("burrow_mcp.doctor.curl_version", return_value="curl 8.0"),
            patch(
                "burrow_mcp.doctor._proxy_reachable",
                return_value={"configured": True, "reachable": True},
            ),
        ):
            report = build_doctor_report(self._settings(), FakeBurrow(fail_meta=True))
        self.assertFalse(report["ok"])
        self.assertFalse(report["probes"][0]["ok"])


if __name__ == "__main__":
    unittest.main()
