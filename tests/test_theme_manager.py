"""Tests for the 10-theme engine and Day / Night / Auto switching."""

from __future__ import annotations

from datetime import datetime
from pathlib import Path

from PySide6.QtCore import QThreadPool

from core.database import DatabaseManager
from core.theme_manager import (
    AUTO_CHECK_INTERVAL_MS,
    THEMES,
    THEME_NAMES,
    ThemeManager,
    resolve_auto_variant,
)


EXPECTED_THEMES = [
    "Dark Coffee & Latte",
    "Aquatic Blue",
    "Forest Emerald",
    "Royal Lavender",
    "Slate Monochrome",
    "Midnight Indigo",
    "Terracotta Clay",
    "Nordic Sage",
    "Crimson Velvet",
    "Amber Gold",
]


def test_all_10_themes_and_default_coffee_colors() -> None:
    assert THEME_NAMES == EXPECTED_THEMES
    assert len(THEMES) == 10

    coffee = THEMES["Dark Coffee & Latte"]
    assert coffee.day.bg_primary == "#F7F1E8"
    assert coffee.day.accent == "#5C3A21"
    assert coffee.night.bg_primary == "#1A120D"
    assert coffee.night.accent == "#D4A373"


def test_auto_mode_boundaries() -> None:
    assert resolve_auto_variant(datetime(2026, 12, 14, 5, 59)) == "Night"
    assert resolve_auto_variant(datetime(2026, 12, 14, 6, 0)) == "Day"
    assert resolve_auto_variant(datetime(2026, 12, 14, 17, 59)) == "Day"
    assert resolve_auto_variant(datetime(2026, 12, 14, 18, 0)) == "Night"


def test_theme_manager_auto_timer_and_persistence(qapp, tmp_path: Path) -> None:  # noqa: ANN001
    _ = qapp
    fake_now = [datetime(2026, 12, 14, 10, 0)]
    db = DatabaseManager(tmp_path / "themes.db")
    try:
        tm = ThemeManager(db, clock_fn=lambda: fake_now[0])
        assert tm.theme_name == "Dark Coffee & Latte"
        assert tm.mode == "Auto"
        assert tm.active_variant == "Day"
        assert tm._auto_timer.interval() == AUTO_CHECK_INTERVAL_MS
        assert tm._auto_timer.isActive()

        # Simulate clock crossing 18:00 -> Night
        fake_now[0] = datetime(2026, 12, 14, 18, 5)
        assert tm.check_auto_schedule() is True
        assert tm.active_variant == "Night"

        # Switch theme and mode and verify SQLite persistence
        tm.set_theme("Royal Lavender")
        tm.set_mode("Day")
        QThreadPool.globalInstance().waitForDone(2000)

        assert db.get_setting("theme_name") == "Royal Lavender"
        assert db.get_setting("theme_mode") == "Day"
        tm.stop()
    finally:
        db.flush_and_close()
