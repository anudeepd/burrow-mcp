from __future__ import annotations

import json
import unittest

from burrow_mcp.client import BurrowClient
from burrow_mcp.errors import (
    PROXY_AUTH_FAILED_MESSAGE,
    CredentialError,
    HttpError,
    InvalidResponseError,
)
from burrow_mcp.settings import Settings
from burrow_mcp.transport import HttpResponse


class FakeTransport:
    def __init__(self, responses):
        self.responses = list(responses)
        self.calls = []

    def request(
        self,
        settings,
        url,
        headers=None,
        proxy_password=None,
        max_time=None,
        allow_timeout_body=False,
    ):
        self.calls.append(
            {
                "url": url,
                "headers": headers,
                "proxy_password": proxy_password,
                "max_time": max_time,
                "allow_timeout_body": allow_timeout_body,
            }
        )
        if not self.responses:
            raise AssertionError("unexpected request")
        return self.responses.pop(0)


def proxy_settings() -> Settings:
    return Settings.from_env(
        {
            "BURROW_BASE_URL": "https://burrow.example.com",
            "BURROW_PROXY_URL": "http://proxy.example.com:8080",
            "BURROW_PROXY_USERNAME": "alice",
            "BURROW_PROXY_AUTH": "basic",
        }
    )


class ClientRetryTests(unittest.TestCase):
    def test_407_rereads_password_and_retries_once(self) -> None:
        passwords = ["old", "new"]
        calls = []

        def provider():
            calls.append("lookup")
            return passwords.pop(0)

        transport = FakeTransport(
            [
                HttpResponse(407, {}, b"denied"),
                HttpResponse(
                    200,
                    {"content-type": "application/json"},
                    json.dumps({"ok": True}).encode(),
                ),
            ]
        )
        client = BurrowClient(
            proxy_settings(),
            transport=transport,
            password_provider=provider,
        )
        self.assertEqual(client.meta(), {"ok": True})
        self.assertEqual(calls, ["lookup", "lookup"])
        self.assertEqual([call["proxy_password"] for call in transport.calls], ["old", "new"])

    def test_second_407_raises_http_error(self) -> None:
        lookups = []

        def provider():
            lookups.append(1)
            return "pw"

        transport = FakeTransport([HttpResponse(407, {}, b""), HttpResponse(407, {}, b"denied")])
        client = BurrowClient(
            proxy_settings(),
            transport=transport,
            password_provider=provider,
        )
        with self.assertRaises(HttpError) as context:
            client.meta()
        self.assertEqual(context.exception.status, 407)
        self.assertEqual(context.exception.detail, PROXY_AUTH_FAILED_MESSAGE)
        self.assertNotIn("denied", context.exception.detail)
        self.assertEqual(len(lookups), 2)

    def test_other_http_error_with_empty_body_keeps_default_detail(self) -> None:
        transport = FakeTransport([HttpResponse(500, {}, b"")])
        client = BurrowClient(
            Settings.from_env({"BURROW_BASE_URL": "https://burrow"}),
            transport=transport,
            password_provider=lambda: None,
        )
        with self.assertRaises(HttpError) as context:
            client.meta()
        self.assertEqual(context.exception.status, 500)
        self.assertEqual(context.exception.detail, "No response body")

    def test_missing_basic_password_fails_before_request(self) -> None:
        transport = FakeTransport([])
        client = BurrowClient(
            proxy_settings(),
            transport=transport,
            password_provider=lambda: None,
        )
        with self.assertRaises(CredentialError):
            client.meta()
        self.assertEqual(transport.calls, [])

    def test_http_error_detail_redacts_owned_secrets(self) -> None:
        settings = Settings.from_env(
            {
                "BURROW_BASE_URL": "https://burrow.example.com",
                "BURROW_PROXY_URL": "http://proxy.example.com:8080",
                "BURROW_PROXY_USERNAME": "alice",
                "BURROW_PROXY_PASSWORD": "proxy-secret",
                "BURROW_AUTHORIZATION": "Bearer site-secret",
            }
        )
        transport = FakeTransport(
            [
                HttpResponse(
                    500,
                    {},
                    b"proxy-secret and site-secret and Bearer site-secret",
                )
            ]
        )
        client = BurrowClient(
            settings,
            transport=transport,
            password_provider=lambda: "proxy-secret",
        )
        with self.assertRaises(HttpError) as context:
            client.meta()
        self.assertNotIn("proxy-secret", context.exception.detail)
        self.assertNotIn("site-secret", context.exception.detail)
        self.assertIn("[redacted]", context.exception.detail)

    def test_invalid_json_is_mapped(self) -> None:
        client = BurrowClient(
            Settings.from_env({"BURROW_BASE_URL": "https://burrow"}),
            transport=FakeTransport([HttpResponse(200, {}, b"{")]),
            password_provider=lambda: None,
        )
        with self.assertRaises(InvalidResponseError):
            client.meta()


if __name__ == "__main__":
    unittest.main()
