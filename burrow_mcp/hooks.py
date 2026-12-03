"""Gemini extension hooks installed by the wheel."""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Optional, Sequence

from .errors import SettingsError
from .settings import Settings

SETUP_MESSAGE = "Burrow is not configured. Run `burrow-mcp setup`."


def _setup_problem(config_path: Optional[Path] = None) -> Optional[str]:
    try:
        Settings.load(config_path=config_path)
    except SettingsError:
        return SETUP_MESSAGE
    return None


def _write(payload: dict) -> None:
    sys.stdout.write(json.dumps(payload))
    sys.stdout.write("\n")
    sys.stdout.flush()


def session_start(config_path: Optional[Path] = None) -> int:
    problem = _setup_problem(config_path)
    if problem:
        _write({"systemMessage": problem, "suppressOutput": True})
    else:
        _write({"suppressOutput": True})
    return 0


# Gemini command hooks signal success with exit code 0. The JSON payload
# carries the deny decision, so every path returns 0.
def before_tool(config_path: Optional[Path] = None) -> int:  # NOSONAR
    try:
        message = json.load(sys.stdin)
    except ValueError:
        _write({})
        return 0
    tool_name = str(message.get("tool_name", ""))
    if not tool_name.startswith("mcp_burrow_"):
        _write({})
        return 0
    problem = _setup_problem(config_path)
    if problem:
        _write({"decision": "deny", "reason": problem})
    else:
        _write({})
    return 0


def main(argv: Optional[Sequence[str]] = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    config_path = None
    if "--config" in args:
        index = args.index("--config")
        if index + 1 < len(args):
            config_path = Path(args[index + 1])
        del args[index : index + 2]
    if args == ["session-start"]:
        return session_start(config_path)
    if args == ["before-tool"]:
        return before_tool(config_path)
    _write({})
    return 0


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
