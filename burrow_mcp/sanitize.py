"""Secret-safe text helpers for errors and diagnostics."""

from __future__ import annotations

import re
from typing import Iterable, Optional

_URL_USERINFO = re.compile(r"(https?://)([^/\s@]+)@", re.IGNORECASE)
_PROXY_USER_LINE = re.compile(r"(proxy-user\s*=\s*).*", re.IGNORECASE)


def sanitize_text(
    value: object,
    secrets: Iterable[Optional[str]] = (),
    limit: int = 1200,
) -> str:
    if isinstance(value, bytes):
        text = value.decode("utf-8", "replace")
    else:
        text = str(value)

    variants = set()
    for secret in secrets:
        if secret:
            variants.add(secret)
            parts = secret.split(None, 1)
            if len(parts) == 2 and parts[1]:
                variants.add(parts[1])
    for secret in sorted(variants, key=len, reverse=True):
        text = text.replace(secret, "[redacted]")

    text = _URL_USERINFO.sub(r"\1[redacted]@", text)
    text = _PROXY_USER_LINE.sub(r"\1[redacted]", text)
    text = " ".join(text.split())
    if len(text) > limit:
        return text[:limit] + "..."
    return text
