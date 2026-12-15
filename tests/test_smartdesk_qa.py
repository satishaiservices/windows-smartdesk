"""Pre-build QA, cybersecurity hardening, and performance benchmark suite for SmartDesk."""

from __future__ import annotations

import re
import ssl
import sys
import time
import wave
from datetime import datetime
from pathlib import Path

import docx
import numpy as np
import pymupdf
from PIL import Image
from PySide6.QtCore import QThreadPool
from PySide6.QtGui import QColor
from PySide6.QtWidgets import QSizePolicy

from assets.generate_icons import ICON_SIZES, ICON_SPECS
from core.app_shell import SmartDeskWindow
from core.database import ALLOWED_TABLES, DatabaseManager
from core.security import (
    create_secure_ssl_context,
    decrypt_note_content,
    encrypt_note_content,
    enforce_https_url,
    harden_windows_dll_search,
    is_encrypted_note,
    sanitize_file_path,
    validate_sql_identifier,
)
from core.theme_manager import THEME_NAMES, THEMES, ThemeManager, resolve_auto_variant
from modules.calculator_module import (
    HISTORY_LIMIT,
    CalculatorModule,
    convert_number_base,
    safe_eval_expression,
)
from modules.ebook_module import EbookReaderModule, OfflineDictionaryService
from modules.notes_module import (
    NotesChecklistsModule,
    export_note_to_docx,
    export_note_to_txt,
)
from modules.recorder_module import convert_audio_file, generate_next_recording_stem


ROOT_DIR = Path(__file__).resolve().parent.parent
ICONS_DIR = ROOT_DIR / "assets" / "icons"


def test_qa_all_icons_and_multiresolution_layers() -> None:
    expected_sizes = set(ICON_SIZES)
    for name in ICON_SPECS:
        ico = ICONS_DIR / f"{name}.ico"
        png = ICONS_DIR / f"{name}.png"
        assert ico.exists(), f"Missing {ico}"
        assert png.exists(), f"Missing {png}"
        with Image.open(ico) as im:
            assert expected_sizes.issubset(set(im.info.get("sizes", ())))
        with Image.open(png) as im_png:
            assert im_png.size == (256, 256)


def test_qa_all_10_themes_and_auto_schedule(qapp, tmp_path: Path) -> None:  # noqa: ANN001
    _ = qapp
    assert len(THEME_NAMES) == 10
    for name in THEME_NAMES:
        tdef = THEMES[name]
        assert tdef.day.bg_primary.startswith("#")
        assert tdef.night.bg_primary.startswith("#")

    assert resolve_auto_variant(datetime(2026, 12, 14, 5, 59)) == "Night"
    assert resolve_auto_variant(datetime(2026, 12, 14, 6, 0)) == "Day"
    assert resolve_auto_variant(datetime(2026, 12, 14, 17, 59)) == "Day"
    assert resolve_auto_variant(datetime(2026, 12, 14, 18, 0)) == "Night"

    fake_now = [datetime(2026, 12, 14, 5, 59)]
    db = DatabaseManager(tmp_path / "qa_themes.db")
    try:
        tm = ThemeManager(db, clock_fn=lambda: fake_now[0])
        assert tm.active_variant == "Night"
        fake_now[0] = datetime(2026, 12, 14, 6, 0)
        assert tm.check_auto_schedule() is True
        assert tm.active_variant == "Day"
        fake_now[0] = datetime(2026, 12, 14, 18, 0)
        assert tm.check_auto_schedule() is True
        assert tm.active_variant == "Night"
        tm.stop()
    finally:
        db.flush_and_close()


def test_qa_parent_child_lifecycle_and_master_shutdown(qapp, tmp_path: Path) -> None:  # noqa: ANN001
    _ = qapp
    db = DatabaseManager(tmp_path / "qa_lifecycle.db")
    win = SmartDeskWindow(db=db, enable_multimedia=False, auto_fetch=False)
    try:
        win.open_module("radio")
        assert win.is_child_active()
        radio = win.modules["radio"]
        radio.start_playback()
        assert radio.background_status() == "Online Radio Playing"

        # Closing child returns to Parent while preserving background audio
        assert win.close() is False
        assert not win.is_child_active()
        assert radio.background_status() == "Online Radio Playing"
        assert "Online Radio Playing" in win._status_label.text()

        # Closing Parent triggers clean master shutdown
        assert win.close() is True
        assert radio.background_status() == ""
    finally:
        win.perform_master_shutdown()


def test_qa_calculator_scientific_and_100_history_persistence(qapp, tmp_path: Path) -> None:  # noqa: ANN001
    _ = qapp
    assert abs(safe_eval_expression("sin(30) + cos(60)", "DEG") - 1.0) < 1e-9
    assert abs(safe_eval_expression("log(1000) + ln(e)", "RAD") - 4.0) < 1e-9
    assert convert_number_base("101010", 2) == {"bin": "101010", "oct": "52", "dec": "42", "hex": "2A"}

    db_path = tmp_path / "qa_calc.db"
    db = DatabaseManager(db_path)
    calc = CalculatorModule(db)
    try:
        for i in range(105):
            calc._expr_input.setText(f"{i} * 2")
            calc.evaluate()
        QThreadPool.globalInstance().waitForDone(15000)
        qapp.processEvents()
        rows = db.query_all("SELECT id FROM calculator_history")
        assert len(rows) == HISTORY_LIMIT
    finally:
        calc.shutdown()
        QThreadPool.globalInstance().waitForDone(2000)
        db.flush_and_close()


def test_qa_sound_recorder_naming_and_conversion_pipeline(tmp_path: Path) -> None:
    today = datetime(2026, 12, 14)
    assert generate_next_recording_stem(tmp_path, today) == "20261214_REC001"
    (tmp_path / "20261214_REC001.ogg").write_bytes(b"0")
    assert generate_next_recording_stem(tmp_path, today) == "20261214_REC002"

    src_wav = tmp_path / "sample.wav"
    t = np.linspace(0, 0.2, int(48000 * 0.2), endpoint=False)
    samples = (0.25 * np.sin(2 * np.pi * 440.0 * t) * 32767.0).astype(np.int16)
    with wave.open(str(src_wav), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(48000)
        wf.writeframes(samples.tobytes())

    for ext in ("ogg", "m4a", "mp3"):
        out = convert_audio_file(src_wav, tmp_path / f"converted.{ext}", ext, bitrate="128k")
        assert out.exists() and out.stat().st_size > 100


def test_qa_ebook_dictionary_latency_modes_annotations_and_pdf_export(qapp, tmp_path: Path) -> None:  # noqa: ANN001
    _ = qapp
    svc = OfflineDictionaryService()
    # Warm SQLite page cache once, then benchmark cold/hot lookups strictly < 50ms
    _ = svc.lookup_offline("architecture")
    for word in ("ephemeral", "serendipity", "algorithm", "encryption", "luminous"):
        t0 = time.perf_counter()
        res = svc.lookup_offline(word)
        elapsed_ms = (time.perf_counter() - t0) * 1000.0
        assert res is not None, f"Missing offline dictionary entry for {word}"
        assert elapsed_ms < 50.0, f"Offline lookup for {word} took {elapsed_ms:.2f}ms (>= 50ms)"

    db_file = tmp_path / "qa_ebook.db"
    db1 = DatabaseManager(db_file)
    ebook1 = EbookReaderModule(db1, dictionary=svc)
    try:
        ebook1.set_reading_mode("B&W")
        assert ebook1.reading_mode == "B&W"
        ebook1.set_reading_mode("Sepia")
        assert ebook1.reading_mode == "Sepia"

        ebook1._on_highlight_added({"rect": [40.0, 40.0, 150.0, 62.0], "color": "#FFF176"})
        ebook1._on_ink_stroke_added(
            {"tool": "Pen", "points": [(50.0, 90.0), (140.0, 110.0)], "color": "#2563EB", "width": 3}
        )
        QThreadPool.globalInstance().waitForDone(2000)

        pdf_out = ebook1.export_annotated_pdf(tmp_path / "qa_annotated.pdf")
        assert pdf_out.exists()
        doc = pymupdf.open(str(pdf_out))
        assert len(list(doc[0].annots())) >= 2
        doc.close()
    finally:
        ebook1.shutdown()
        QThreadPool.globalInstance().waitForDone(2000)
        db1.flush_and_close()

    # Verify persistence across reopen
    db2 = DatabaseManager(db_file)
    ebook2 = EbookReaderModule(db2, dictionary=svc)
    try:
        QThreadPool.globalInstance().waitForDone(2000)
        qapp.processEvents()
        assert ebook2.reading_mode == "Sepia"
        assert len(ebook2._highlights.get("0", [])) == 1
        assert len(ebook2._inks.get("0", [])) == 1
    finally:
        ebook2.shutdown()
        QThreadPool.globalInstance().waitForDone(2000)
        db2.flush_and_close()


def test_qa_notes_resume_ink_encryption_and_exports(qapp, tmp_path: Path) -> None:  # noqa: ANN001
    _ = qapp
    db_file = tmp_path / "qa_notes.db"
    db1 = DatabaseManager(db_file)
    notes1 = NotesChecklistsModule(db1)
    try:
        QThreadPool.globalInstance().waitForDone(2000)
        qapp.processEvents()

        notes1._title_edit.setText("QA Verified Note")
        notes1._body_edit.setPlainText("Sensitive security checklist\nCursor resumes here.")
        cursor = notes1._body_edit.textCursor()
        cursor.setPosition(18)
        notes1._body_edit.setTextCursor(cursor)
        notes1._color_combo.setCurrentText("Mint Paper")
        notes1._ink_canvas.set_strokes(
            [
                {"tool": "Pen", "color": "#1F2937", "width": 3, "points": [(10.0, 10.0), (80.0, 40.0)]},
                {"tool": "Pencil", "color": "#2563EB", "width": 2, "points": [(15.0, 20.0), (90.0, 50.0)]},
                {"tool": "Highlighter", "color": "#FACC15", "width": 12, "points": [(20.0, 30.0), (110.0, 30.0)]},
            ]
        )
        notes1.flush_current_note_sync()

        payload = notes1._collect_current_payload()
        ink_png = notes1._ink_canvas.render_to_png_bytes()
        txt_file = export_note_to_txt(payload, tmp_path / "qa_note.txt")
        docx_file = export_note_to_docx(payload, tmp_path / "qa_note.docx", ink_png_bytes=ink_png)
        assert txt_file.exists() and "QA Verified Note" in txt_file.read_text(encoding="utf-8")
        assert docx_file.exists()
        doc = docx.Document(str(docx_file))
        assert any("QA Verified Note" in p.text for p in doc.paragraphs)

        # Lock with AES-256-GCM passphrase
        notes1.lock_current_note("Str0ng!Passphrase")
        row = db1.query_one("SELECT content FROM notes WHERE id = ?", (notes1._current_note_id,))
        assert row is not None and is_encrypted_note(row["content"])
        assert "Sensitive security checklist" not in row["content"]
    finally:
        notes1.shutdown()
        QThreadPool.globalInstance().waitForDone(2000)
        db1.flush_and_close()

    # Reopen and verify exact resume & AES-256-GCM unlock
    db2 = DatabaseManager(db_file)
    notes2 = NotesChecklistsModule(db2)
    try:
        QThreadPool.globalInstance().waitForDone(2000)
        qapp.processEvents()
        assert notes2._title_edit.text() == "QA Verified Note"
        assert notes2._current_page_color == "Mint Paper"
        assert len(notes2._ink_canvas.get_strokes()) == 3
        assert notes2._body_edit.isReadOnly() is True

        notes2.unlock_current_note("Str0ng!Passphrase")
        assert notes2._body_edit.isReadOnly() is False
        assert "Sensitive security checklist" in notes2._body_edit.toPlainText()
    finally:
        notes2.shutdown()
        QThreadPool.globalInstance().waitForDone(2000)
        db2.flush_and_close()


def test_qa_security_sql_injection_path_traversal_tls_and_secrets(tmp_path: Path) -> None:
    # 1. SQL injection parameterization
    db = DatabaseManager(tmp_path / "qa_sec.db")
    try:
        sqli_payload = "'; DROP TABLE notes; --"
        db.set_setting(sqli_payload, "1 OR 1=1")
        assert db.get_setting(sqli_payload) == "1 OR 1=1"
        assert db.query_all("SELECT name FROM sqlite_master WHERE type='table' AND name='notes'")

        # Unsafe DDL identifier rejected
        try:
            validate_sql_identifier("notes; DROP TABLE settings;", ALLOWED_TABLES)
            raise AssertionError("Expected ValueError for unsafe SQL identifier")
        except ValueError:
            pass
    finally:
        db.flush_and_close()

    # 2. Path traversal sanitization
    bad_paths = [
        "../../Windows/System32/cmd.exe",
        "subdir/../../secret.txt",
        "evil.txt\x00.pdf",
        "note.txt:ads_stream",
    ]
    for bad in bad_paths:
        try:
            sanitize_file_path(bad, base_dir=tmp_path)
            raise AssertionError(f"Expected ValueError for traversal path: {bad}")
        except ValueError:
            pass

    outside_file = tmp_path.parent / "outside.txt"
    try:
        sanitize_file_path(outside_file, base_dir=tmp_path)
        raise AssertionError("Expected ValueError for path escaping base_dir")
    except ValueError:
        pass

    try:
        sanitize_file_path(tmp_path / "script.exe", base_dir=tmp_path, allowed_extensions=(".pdf", ".txt"))
        raise AssertionError("Expected ValueError for disallowed extension")
    except ValueError:
        pass

    safe = sanitize_file_path(tmp_path / "valid.pdf", base_dir=tmp_path, allowed_extensions=(".pdf",))
    assert safe == (tmp_path / "valid.pdf").resolve()

    # 3. TLS 1.2+ & certifi verification + HTTPS enforcement
    ctx = create_secure_ssl_context()
    assert ctx.minimum_version == ssl.TLSVersion.TLSv1_2
    assert ctx.verify_mode == ssl.CERT_REQUIRED
    assert ctx.check_hostname is True
    assert enforce_https_url("https://api.open-meteo.com/v1/forecast").startswith("https://")
    try:
        enforce_https_url("http://insecure.example.com/data")
        raise AssertionError("Expected ValueError for non-HTTPS URL")
    except ValueError:
        pass

    # 4. AES-256-GCM encryption & wrong-passphrase rejection
    cipher = encrypt_note_content("Top Secret", "correct-horse-battery")
    assert is_encrypted_note(cipher)
    assert decrypt_note_content(cipher, "correct-horse-battery") == "Top Secret"
    try:
        decrypt_note_content(cipher, "wrong-passphrase")
        raise AssertionError("Expected ValueError for wrong passphrase")
    except ValueError:
        pass

    # 5. Windows DLL search hardening
    if sys.platform == "win32":
        assert harden_windows_dll_search() is True

    # 6. Static scan: zero hardcoded secrets in source files
    secret_patterns = (
        re.compile(r"ghp_[A-Za-z0-9]{20,}"),
        re.compile(r"github_pat_[A-Za-z0-9_]{20,}"),
        re.compile(r"AKIA[0-9A-Z]{16}"),
        re.compile(r"-----BEGIN (?:RSA |EC |OPENSSH )?PRIVATE KEY-----"),
    )
    for src in ROOT_DIR.rglob("*.py"):
        if any(p in {".venv", ".git", "__pycache__", "build", "dist", "Output"} for p in src.parts):
            continue
        if src.resolve() == Path(__file__).resolve():
            continue
        content = src.read_text(encoding="utf-8", errors="ignore")
        for pat in secret_patterns:
            assert pat.search(content) is None, f"Potential hardcoded secret in {src}"


def _relative_luminance(hex_col: str) -> float:
    h = hex_col.lstrip("#")
    r, g, b = (int(h[i : i + 2], 16) / 255.0 for i in (0, 2, 4))
    lin = lambda c: c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4
    return 0.2126 * lin(r) + 0.7152 * lin(g) + 0.0722 * lin(b)


def _contrast_ratio(fg_hex: str, bg_hex: str) -> float:
    l1, l2 = _relative_luminance(fg_hex), _relative_luminance(bg_hex)
    return (max(l1, l2) + 0.05) / (min(l1, l2) + 0.05)


def test_qa_theme_speed_contrast_and_all_6_module_fixes(qapp, tmp_path: Path, monkeypatch) -> None:  # noqa: ANN001
    from modules.ebook_module import HIGHLIGHT_COLORS, INK_COLORS
    from modules.notes_module import _ChecklistRowWidget
    from modules.radio_module import EQ_PRESETS
    from modules.recorder_module import SoundRecorderModule, format_storage_rate_label

    monkeypatch.setattr("modules.recorder_module.RECORDINGS_DIR", tmp_path / "qa_recs")

    db = DatabaseManager(tmp_path / "qa_all_fixes.db")
    win = SmartDeskWindow(db=db, enable_multimedia=False, auto_fetch=False)
    try:
        win.show()
        qapp.processEvents()

        # 1. All 10 themes x Day/Night: < 100ms switch + WCAG contrast + recolored icons
        for tname in THEME_NAMES:
            win.theme_manager.set_theme(tname)
            for mode in ("Day", "Night"):
                t0 = time.perf_counter()
                win.theme_manager.set_mode(mode)
                dt_ms = (time.perf_counter() - t0) * 1000.0
                assert dt_ms < 100.0, f"{tname} ({mode}) switch took {dt_ms:.1f} ms"
                pal = win.theme_manager.palette
                assert _contrast_ratio(pal.text_primary, pal.button_bg) >= 4.5
                assert _contrast_ratio(pal.accent_text, pal.accent) >= 4.5
                assert _contrast_ratio(pal.danger, pal.button_bg) >= 4.5
                about_pm = win.parent_about_btn.icon().pixmap(16, 16)
                assert not about_pm.isNull()
                about_img = about_pm.toImage()
                target_hex = QColor(pal.text_primary).name().lower()
                assert any(
                    about_img.pixelColor(x, y).alpha() > 200 and about_img.pixelColor(x, y).name().lower() == target_hex
                    for x in range(16)
                    for y in range(16)
                )

        # 2. Online Radio: Equalizer button left of [Day | Night | Auto] & all 10 presets apply cleanly
        win.open_module("radio")
        rc = win._child_containers["radio"]
        bar_l = rc.top_bar.layout()
        bar_widgets = [bar_l.itemAt(i).widget() for i in range(bar_l.count()) if bar_l.itemAt(i).widget() is not None]
        eq_idx = next(i for i, w in enumerate(bar_widgets) if w.objectName() == "RadioEqualizerButton")
        mode_idx = next(i for i, w in enumerate(bar_widgets) if w is rc.mode_toggle)
        assert eq_idx == mode_idx - 1
        radio = win.modules["radio"]
        radio.open_equalizer_dialog()
        assert radio._eq_dialog is not None
        for pname, expected_bands in EQ_PRESETS.items():
            radio._eq_dialog.preset_combo.setCurrentText(pname)
            assert radio._eq_preset == pname
            assert radio._eq_bands == expected_bands

        # 3. Sound Recorder: scrollable container, >=220px library in Basic & Advance, no converter overlap, timer reset
        win.open_module("recorder")
        rec = win.modules["recorder"]
        from PySide6.QtWidgets import QScrollArea
        assert isinstance(rec._body_scroll, QScrollArea)
        rec.set_recorder_mode("Basic")
        qapp.processEvents()
        assert rec._recordings_table.minimumHeight() >= 220
        for fmt in ("ogg", "m4a", "mp3", "wav"):
            assert "MB/min" in format_storage_rate_label(fmt, "128k")
        rec.set_recorder_mode("Advance")
        qapp.processEvents()
        assert rec._recordings_table.minimumHeight() >= 220
        assert not rec._conv_browse_btn.geometry().intersects(rec._conv_save_as_btn.geometry())
        assert not rec._conv_save_as_btn.geometry().intersects(rec._conv_run_btn.geometry())
        assert all("MB/min" in rec._format_combo.itemText(i) for i in range(rec._format_combo.count()))
        rec._is_recording = True
        rec._elapsed_seconds = 7
        rec._timer_label.setText("00:00:07")
        rec.stop_recording()
        QThreadPool.globalInstance().waitForDone(5000)
        qapp.processEvents()
        assert rec._timer_label.text() == "00:00:00"
        rec_mm = SoundRecorderModule(db, enable_multimedia=True)
        try:
            assert rec_mm._audio_output is not None or not hasattr(rec_mm, "_player")
        finally:
            rec_mm.shutdown()

        # 4. Ebook Reader: separated swatches, crisp font size, and all 5 display modes
        win.open_module("ebook")
        ec = win._child_containers["ebook"]
        ebook = win.modules["ebook"]
        assert HIGHLIGHT_COLORS != INK_COLORS
        assert len(ebook._hl_swatch_buttons) == 5 and len(ebook._ink_swatch_buttons) == 5
        ebook.set_font_size(20)
        assert ebook._font_size == 20
        for gmode in ("Day", "Night", "Auto"):
            win.theme_manager.set_mode(gmode)
            assert ec.mode_toggle.current_mode() == gmode
        ebook.set_reading_mode("B&W")
        assert ebook.reading_mode == "B&W"
        ebook.set_reading_mode("Sepia")
        assert ebook.reading_mode == "Sepia"

        # 5. Weather App: 6 metric cards below 7-day forecast, Last updated & My Location
        win.open_module("weather")
        weather = win.modules["weather"]
        assert weather._last_updated_lbl.text().startswith("Last updated:")
        assert weather._my_loc_btn.text() == "My Location"
        assert [c.title_lbl.text() for c in weather._metric_cards] == [
            "Wind",
            "Humidity",
            "UV Index",
            "Pressure",
            "Visibility",
            "Sun Path",
        ]
        # Verify 7-day forecast sits above the 6-card detail grid inside the scrollable weather layout
        scroll_area = weather._card_wind.parentWidget()
        body_v = scroll_area.layout()
        daily_idx = next(
            i for i in range(body_v.count())
            if body_v.itemAt(i).widget() is not None and body_v.itemAt(i).widget().findChildren(type(weather._card_wind)) == []
            and any(lbl.text() == "7-Day Forecast" for lbl in body_v.itemAt(i).widget().findChildren(type(weather._last_updated_lbl)))
        )
        grid_idx = body_v.count() - 1
        assert daily_idx < grid_idx

        # 6. Notes & Checklists: visible Edit & Delete buttons + expanding full-width inline editor
        win.open_module("notes")
        notes = win.modules["notes"]
        QThreadPool.globalInstance().waitForDone(2000)
        qapp.processEvents()
        notes._type_combo.setCurrentText("Checklist")
        notes._chk_input.setText("Verify checklist QA")
        notes.add_checklist_item()
        row_w = notes._checklist_widget.itemWidget(notes._checklist_widget.item(notes._checklist_widget.count() - 1))
        assert isinstance(row_w, _ChecklistRowWidget)
        assert row_w.edit_btn.text() == "Edit" and row_w.edit_btn.minimumWidth() >= 64
        assert row_w.del_btn.text() == "Delete" and row_w.del_btn.minimumWidth() >= 64
        row_w.begin_inline_edit()
        assert row_w.stack.currentIndex() == 1
        assert row_w.inline_edit.sizePolicy().horizontalPolicy() == QSizePolicy.Policy.Expanding
        assert row_w.save_edit_btn.text() == "Save" and row_w.cancel_edit_btn.text() == "Cancel"
    finally:
        win.perform_master_shutdown()
