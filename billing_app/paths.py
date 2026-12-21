"""Platform-appropriate persistent data paths."""

from __future__ import annotations

import os
import sys
from pathlib import Path


def data_directory() -> Path:
    if sys.platform == "win32":
        base = os.environ.get("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")
        return Path(base) / "BillingSystem"
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Application Support" / "BillingSystem"
    base = os.environ.get("XDG_DATA_HOME")
    return (Path(base) if base else Path.home() / ".local" / "share") / "billing-system"


def database_path() -> Path:
    return data_directory() / "billing.sqlite3"
