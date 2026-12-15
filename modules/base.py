"""Base class for all SmartDesk child module screens."""

from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import Signal
from PySide6.QtWidgets import QWidget

from core.database import DatabaseManager
from core.paths import get_icons_dir
from core.theme_manager import ThemePalette, recolor_widget_icons


ICONS_DIR = get_icons_dir()


class BaseModuleScreen(QWidget):
    """Abstract base widget shared by the 6 SmartDesk child screens."""

    background_status_changed = Signal(str, str)  # module_id, status_text ("" if idle)

    module_id: str = "base"
    title: str = "Module"
    subtitle: str = ""
    icon_name: str = "smartdesk_parent"

    def __init__(self, db: DatabaseManager, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.db = db

    @property
    def ico_path(self) -> Path:
        return ICONS_DIR / f"{self.icon_name}.ico"

    @property
    def png_path(self) -> Path:
        return ICONS_DIR / f"{self.icon_name}.png"

    def create_action_controls(self) -> list[QWidget]:
        """Return module-specific action widgets to place in the Child top bar."""
        return []

    def create_right_bar_controls(self) -> list[QWidget]:
        """Return module-specific controls placed immediately left of [Day | Night | Auto]."""
        return []

    def background_status(self) -> str:
        """Return a short indicator string if active in background, else ''."""
        return ""

    def apply_theme(self, palette: ThemePalette) -> None:
        """Apply custom inline palette updates and dynamically recolor toolbar button icons."""
        recolor_widget_icons(self, palette)

    def on_activated(self) -> None:
        """Hook invoked whenever the user opens this child screen."""

    def on_deactivated(self) -> None:
        """Hook invoked when returning to the Parent screen (background work stays alive)."""

    def shutdown(self) -> None:
        """Stop all active streams, recordings, or timers before master exit."""
