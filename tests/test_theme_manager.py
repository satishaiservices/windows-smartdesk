"""Tests for the 10-theme engine and Day / Night / Auto switching."""

from __future__ import annotations

from datetime import datetime
from pathlib import Path

from PySide6.QtCore import QThreadPool
from PySide6.QtGui import QColor, QFont, QPalette

from core.database import DatabaseManager
from core.theme_manager import (
    AUTO_CHECK_INTERVAL_MS,
    REQUIRED_PALETTE_KEYS,
    THEMES,
    THEME_NAMES,
    ThemeManager,
    resolve_auto_variant,
)
from main import configure_application_style_and_fonts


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

    for name in THEME_NAMES:
        tdef = THEMES[name]
        day_dict = tdef.day.to_dict()
        night_dict = tdef.night.to_dict()
        for key in REQUIRED_PALETTE_KEYS:
            assert key in day_dict and day_dict[key].startswith("#")
            assert key in night_dict and night_dict[key].startswith("#")
        # Day backgrounds must be genuinely light with high-contrast dark text
        assert QColor(tdef.day.bg_primary).lightness() > 200, f"{name} Day bg not light enough"
        assert QColor(tdef.day.text_primary).lightness() < 70, f"{name} Day text not dark enough"
        assert QColor(tdef.night.bg_primary).lightness() < 60, f"{name} Night bg not dark enough"
        assert QColor(tdef.night.text_primary).lightness() > 200, f"{name} Night text not light enough"

    coffee = THEMES["Dark Coffee & Latte"]
    assert coffee.day.bg_primary == "#F7F1E8"
    assert coffee.day.text_primary == "#2B1B10"
    assert coffee.day.accent == "#5C3A21"
    assert coffee.night.bg_primary == "#1A120D"
    assert coffee.night.accent == "#D4A373"


def test_auto_mode_boundaries() -> None:
    assert resolve_auto_variant(datetime(2026, 12, 14, 5, 59)) == "Night"
    assert resolve_auto_variant(datetime(2026, 12, 14, 6, 0)) == "Day"
    assert resolve_auto_variant(datetime(2026, 12, 14, 17, 59)) == "Day"
    assert resolve_auto_variant(datetime(2026, 12, 14, 18, 0)) == "Night"


def test_theme_manager_auto_timer_and_persistence(qapp, tmp_path: Path) -> None:  # noqa: ANN001
    qapp.setStyleSheet("")
    configure_application_style_and_fonts(qapp)
    assert qapp.style().name().lower() == "fusion"
    assert qapp.font().family() == "Segoe UI"
    assert qapp.font().pointSize() == 10
    assert qapp.font().styleStrategy() == QFont.StyleStrategy.PreferAntialias

    emitted_payloads: list[dict] = []
    fake_now = [datetime(2026, 12, 14, 10, 0)]
    db = DatabaseManager(tmp_path / "themes.db")
    try:
        tm = ThemeManager(db, clock_fn=lambda: fake_now[0])
        tm.theme_changed.connect(emitted_payloads.append)
        assert tm.theme_name == "Dark Coffee & Latte"
        assert tm.mode == "Auto"
        assert tm.active_variant == "Day"
        assert tm._auto_timer.interval() == AUTO_CHECK_INTERVAL_MS
        assert tm._auto_timer.isActive()

        # Simulate clock crossing 18:00 -> Night
        fake_now[0] = datetime(2026, 12, 14, 18, 5)
        assert tm.check_auto_schedule() is True
        assert tm.active_variant == "Night"
        assert qapp.palette().color(QPalette.ColorRole.Window).name().lower() == "#1a120d"

        # Switch theme and mode to Day -> verify dict signal, app palette, and SQLite persistence
        tm.set_theme("Royal Lavender")
        tm.set_mode("Day")
        QThreadPool.globalInstance().waitForDone(2000)

        assert emitted_payloads
        last = emitted_payloads[-1]
        assert isinstance(last, dict)
        assert last["theme_name"] == "Royal Lavender"
        assert last["active_variant"] == "Day"
        assert qapp.palette().color(QPalette.ColorRole.Window).name().lower() == "#f5f2fb"
        assert "#F5F2FB" in qapp.styleSheet()

        assert db.get_setting("theme_name") == "Royal Lavender"
        assert db.get_setting("theme_mode") == "Day"
        tm.stop()
    finally:
        db.flush_and_close()
