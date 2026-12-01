"""Gemini extension hooks installed by the wheel."""

from __future__ import annotations

import json
import sys
from typing import Optional, Sequence

from .errors import SettingsError
from .settings import Settings

SETUP_MESSAGE = "Burrow is not configured. Run `burrow-mcp setup`."


def _setup_problem() -> Optional[str]:
    try:
        Settings.load()
    except SettingsError:
        return SETUP_MESSAGE
    return None


def _write(payload: dict) -> None:
    sys.stdout.write(json.dumps(payload))
    sys.stdout.write("\n")
    sys.stdout.flush()


def session_start() -> int:
    problem = _setup_problem()
    if problem:
        _write({"systemMessage": problem, "suppressOutput": True})
    else:
        _write({"suppressOutput": True})
    return 0


def before_tool() -> int:
    try:
        message = json.load(sys.stdin)
    except ValueError:
        _write({})
        return 0
    tool_name = str(message.get("tool_name", ""))
    if not tool_name.startswith("mcp_burrow_"):
        _write({})
        return 0
    problem = _setup_problem()
    if problem:
        _write({"decision": "deny", "reason": problem})
    else:
        _write({})
    return 0


def main(argv: Optional[Sequence[str]] = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    if args == ["session-start"]:
        return session_start()
    if args == ["before-tool"]:
        return before_tool()
    _write({})
    return 0


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
