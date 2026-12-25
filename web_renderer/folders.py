"""Where the program keeps its files on this system: settings and browser profiles in CONFIG, what can be fetched again in CACHE."""

import os
import sys
from pathlib import Path

NAME = "agent-web-renderer"

if sys.platform == "win32":
    _LOCAL = Path(os.environ.get("LOCALAPPDATA") or Path.home() / "AppData" / "Local")
    CONFIG, CACHE = _LOCAL / NAME, _LOCAL / NAME / "cache"
elif sys.platform == "darwin":
    CONFIG, CACHE = Path.home() / "Library" / "Application Support" / NAME, Path.home() / "Library" / "Caches" / NAME
else:
    CONFIG = Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config") / NAME
    CACHE = Path(os.environ.get("XDG_CACHE_HOME") or Path.home() / ".cache") / NAME
