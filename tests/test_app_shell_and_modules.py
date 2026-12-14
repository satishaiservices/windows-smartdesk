"""Tests for Parent-Child shell lifecycle, About dialog, and module behaviors."""

from __future__ import annotations

from pathlib import Path

from core.app_shell import SmartDeskWindow
from core.database import DatabaseManager
from modules.calculator_module import safe_eval_expression
from ui.about_dialog import AboutDialog
from ui.widgets import ThemeSelectorCombo


def test_parent_child_lifecycle_and_background_preservation(qapp, tmp_path: Path) -> None:  # noqa: ANN001
    _ = qapp
    db = DatabaseManager(tmp_path / "app.db")
    win = SmartDeskWindow(db=db, enable_multimedia=False, auto_fetch=False)
    try:
        assert win.windowTitle() == "SmartDesk"
        assert not win.is_child_active()

        # Verify all 6 dashboard cards exist with required titles
        titles = [win._cards[k]._title_label.text() for k in ("radio", "calculator", "recorder", "ebook", "weather", "notes")]
        assert titles == [
            "Online Radio",
            "Calculator",
            "Sound Recorder",
            "Ebook Reader",
            "Weather App",
            "Notes & Checklists",
        ]

        # Parent has 10-theme dropdown
        assert win.theme_dropdown.count() == 10

        # Open Online Radio child screen
        win.open_module("radio")
        assert win.is_child_active()
        assert win.active_module_id == "radio"
        assert win.windowTitle() == "SmartDesk — Online Radio"
        assert not win.windowIcon().isNull()

        # Child screen MUST NOT contain the 10-theme color dropdown
        radio_container = win._child_containers["radio"]
        assert radio_container.findChildren(ThemeSelectorCombo) == []

        # Start radio playback in background
        radio_mod = win.modules["radio"]
        radio_mod.start_playback()
        assert radio_mod.background_status() == "Online Radio Playing"

        # Clicking Close (X) inside Child Screen MUST NOT exit; returns to Parent with audio running
        closed = win.close()
        assert closed is False
        assert not win.is_child_active()
        assert win.windowTitle() == "SmartDesk"
        assert radio_mod.background_status() == "Online Radio Playing"
        assert "Background Active: Online Radio Playing" in win._status_label.text()

        # Open Ebook Reader -> verify exclusive B&W and Sepia buttons exist ONLY there
        win.open_module("ebook")
        ebook_container = win._child_containers["ebook"]
        assert ebook_container.findChild(type(ebook_container.back_btn), "EbookModeBW") is not None
        assert ebook_container.findChild(type(ebook_container.back_btn), "EbookModeSepia") is not None
        assert radio_container.findChild(type(radio_container.back_btn), "EbookModeBW") is None

        win.modules["ebook"].set_reading_mode("Sepia")
        assert win.modules["ebook"].reading_mode == "Sepia"

        # Back button returns to Parent
        ebook_container.back_btn.click()
        assert not win.is_child_active()

        # Master Close (X) on Parent performs clean shutdown
        assert win.close() is True
        assert radio_mod.background_status() == ""
    finally:
        win.perform_master_shutdown()


def test_about_dialog_contains_full_profile_and_links(qapp, tmp_path: Path) -> None:  # noqa: ANN001
    _ = qapp
    db = DatabaseManager(tmp_path / "about.db")
    win = SmartDeskWindow(db=db, enable_multimedia=False, auto_fetch=False)
    try:
        dlg = AboutDialog(win.theme_manager.palette, parent=win)
        links_lbl = dlg.findChild(type(win._status_label), "AboutLinksLabel")
        assert links_lbl is not None
        html = links_lbl.text()
        assert "https://www.satishyadav.in" in html
        assert "https://www.linkedin.com/in/satish-yadav-69133317a/" in html
        assert "mailto:hello@satishyadav.in" in html
        assert "+91-973-833-0729" in html
        assert links_lbl.openExternalLinks() is True
    finally:
        win.perform_master_shutdown()


def test_calculator_scientific_evaluation() -> None:
    assert abs(safe_eval_expression("sin(30)", "DEG") - 0.5) < 1e-9
    assert abs(safe_eval_expression("sqrt(16) + 2^3", "DEG") - 12.0) < 1e-9
    assert abs(safe_eval_expression("log(100)", "DEG") - 2.0) < 1e-9
