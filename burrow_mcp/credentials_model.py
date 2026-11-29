"""Credential target types kept free of platform imports."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class CredentialTarget:
    service: str = "burrow-mcp"
    account: str = "proxy"
