from __future__ import annotations

import io
import json
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

from burrow_mcp import hooks
from burrow_mcp.errors import SettingsError


def run_hook(function, stdin: str = "", configured: bool = True):
    output = io.StringIO()
    with (
        patch(
            "burrow_mcp.hooks.Settings.load",
            return_value=object(),
            side_effect=None if configured else SettingsError("missing"),
        ),
        patch("burrow_mcp.hooks.sys.stdin", io.StringIO(stdin)),
        redirect_stdout(output),
    ):
        code = function()
    return code, json.loads(output.getvalue())


class HookTests(unittest.TestCase):
    def test_session_start_is_silent_when_configured(self) -> None:
        self.assertEqual(run_hook(hooks.session_start), (0, {"suppressOutput": True}))

    def test_session_start_reports_missing_configuration(self) -> None:
        code, payload = run_hook(hooks.session_start, configured=False)
        self.assertEqual(code, 0)
        self.assertIn("burrow-mcp setup", payload["systemMessage"])

    def test_before_tool_allows_a_configured_burrow_call(self) -> None:
        stdin = json.dumps({"tool_name": "mcp_burrow_burrow_health"})
        self.assertEqual(run_hook(hooks.before_tool, stdin), (0, {}))

    def test_before_tool_denies_an_unconfigured_burrow_call(self) -> None:
        stdin = json.dumps({"tool_name": "mcp_burrow_burrow_health"})
        code, payload = run_hook(hooks.before_tool, stdin, configured=False)
        self.assertEqual(code, 0)
        self.assertEqual(payload["decision"], "deny")
        self.assertIn("burrow-mcp setup", payload["reason"])

    def test_before_tool_ignores_other_tools(self) -> None:
        stdin = json.dumps({"tool_name": "run_shell_command"})
        self.assertEqual(run_hook(hooks.before_tool, stdin), (0, {}))

    def test_before_tool_ignores_invalid_input(self) -> None:
        self.assertEqual(run_hook(hooks.before_tool, "{"), (0, {}))

    def test_main_dispatches_and_defaults_to_an_empty_object(self) -> None:
        self.assertEqual(
            run_hook(lambda: hooks.main(["session-start"])),
            (0, {"suppressOutput": True}),
        )
        self.assertEqual(
            run_hook(lambda: hooks.main(["before-tool"]), "{}"),
            (0, {}),
        )
        self.assertEqual(run_hook(lambda: hooks.main([])), (0, {}))

    def test_main_passes_a_config_path(self) -> None:
        output = io.StringIO()
        with (
            patch("burrow_mcp.hooks.Settings.load", return_value=object()) as load,
            redirect_stdout(output),
        ):
            self.assertEqual(
                hooks.main(["session-start", "--config", "/tmp/config.json"]),
                0,
            )
        load.assert_called_once_with(config_path=Path("/tmp/config.json"))

    def test_main_ignores_a_config_flag_without_a_value(self) -> None:
        self.assertEqual(
            run_hook(lambda: hooks.main(["session-start", "--config"])),
            (0, {"suppressOutput": True}),
        )


if __name__ == "__main__":
    unittest.main()
