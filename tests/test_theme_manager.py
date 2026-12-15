"""Tests for the 10-theme engine and Day / Night / Auto switching."""

from __future__ import annotations

from datetime import datetime
from pathlib import Path
import time

from PySide6.QtCore import QThreadPool
from PySide6.QtGui import QColor, QFont, QPalette, QPixmapCache

from core.app_shell import SmartDeskWindow
from core.database import DatabaseManager
from core.theme_manager import (
    AUTO_CHECK_INTERVAL_MS,
    REQUIRED_PALETTE_KEYS,
    THEMES,
    THEME_NAMES,
    ThemeManager,
    recolor_icon,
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
    assert QPixmapCache.cacheLimit() == 512 * 1024

    emitted_payloads: list[dict] = []
    fake_now = [datetime(2026, 12, 14, 10, 0)]
    db = DatabaseManager(tmp_path / "themes.db")
    try:
        tm = ThemeManager(db, clock_fn=lambda: fake_now[0])
        assert len(tm._compiled_cache) == 20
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

        # Switch theme and mode to Day -> verify debounced persistence + immediate UI palette/QSS
        tm.set_theme("Royal Lavender")
        tm.set_mode("Day")
        assert tm._persist_timer.isActive()
        tm.flush_pending_persistence()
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


def test_precompiled_cache_recolor_icon_and_fast_switch_latency(qapp, tmp_path: Path) -> None:  # noqa: ANN001
    configure_application_style_and_fonts(qapp)

    # Verify recolor_icon tints monochrome glyph accurately via SourceIn
    tinted = recolor_icon("play", "#FF3366", size=24)
    pm = tinted.pixmap(24, 24)
    assert not pm.isNull()
    img = pm.toImage()
    opaque_colors = {
        img.pixelColor(x, y).name().lower()
        for x in range(24)
        for y in range(24)
        if img.pixelColor(x, y).alpha() > 200
    }
    assert "#ff3366" in opaque_colors

    db = DatabaseManager(tmp_path / "fast_switch.db")
    win = SmartDeskWindow(db=db, enable_multimedia=False, auto_fetch=False)
    try:
        win.show()
        qapp.processEvents()

        # Measure theme + Day/Night switching while Parent screen is visible (< 50 ms per switch)
        t0 = time.perf_counter()
        win.theme_manager.set_mode("Night")
        t1 = time.perf_counter()
        win.theme_manager.set_theme("Aquatic Blue")
        t2 = time.perf_counter()
        win.theme_manager.set_mode("Day")
        t3 = time.perf_counter()

        assert (t1 - t0) * 1000.0 < 50.0, f"Night switch took {(t1 - t0) * 1000.0:.1f} ms"
        assert (t2 - t1) * 1000.0 < 50.0, f"Theme switch took {(t2 - t1) * 1000.0:.1f} ms"
        assert (t3 - t2) * 1000.0 < 50.0, f"Day switch took {(t3 - t2) * 1000.0:.1f} ms"

        # Inactive child screens sync lazily when opened
        win.open_module("notes")
        notes_container = win._child_containers["notes"]
        assert notes_container.mode_toggle.current_mode() == "Day"
        assert win._module_theme_epoch["notes"] == win._theme_epoch

        # Switching to Night while child is active propagates immediately in < 50 ms
        t4 = time.perf_counter()
        win.theme_manager.set_mode("Night")
        t5 = time.perf_counter()
        assert (t5 - t4) * 1000.0 < 50.0, f"Child Night switch took {(t5 - t4) * 1000.0:.1f} ms"
        assert notes_container.mode_toggle.current_mode() == "Night"
    finally:
        win.perform_master_shutdown()
