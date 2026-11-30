"""Platform-specific configuration paths."""

from __future__ import annotations

import os
import sys
from pathlib import Path


def default_config_dir() -> Path:
    if sys.platform == "win32":
        root = os.environ.get("APPDATA") or str(Path.home() / "AppData" / "Roaming")
    else:
        root = os.environ.get("XDG_CONFIG_HOME") or str(Path.home() / ".config")
    return Path(root) / "burrow-mcp"
