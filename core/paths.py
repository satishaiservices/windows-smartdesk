"""Resource and writable user-data path resolution for dev and PyInstaller frozen builds."""

from __future__ import annotations

import os
import sys
from pathlib import Path


def get_resource_root() -> Path:
    """Return the root directory containing bundled assets (handles PyInstaller --onedir)."""
    if getattr(sys, "frozen", False) and hasattr(sys, "_MEIPASS"):
        return Path(getattr(sys, "_MEIPASS"))
    return Path(__file__).resolve().parent.parent


def get_icons_dir() -> Path:
    return get_resource_root() / "assets" / "icons"


def get_dictionary_db_path() -> Path:
    return get_resource_root() / "assets" / "dictionary_120k.db"


def get_user_data_dir() -> Path:
    """Return writable data directory (%LOCALAPPDATA%\\SmartDesk\\data when frozen)."""
    if getattr(sys, "frozen", False):
        local_app_data = os.environ.get("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")
        data_dir = Path(local_app_data) / "SmartDesk" / "data"
    else:
        data_dir = Path(__file__).resolve().parent.parent / "data"
    data_dir.mkdir(parents=True, exist_ok=True)
    return data_dir
