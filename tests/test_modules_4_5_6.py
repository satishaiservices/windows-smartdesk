"""Comprehensive tests for Module 4 (Ebook Reader), Module 5 (Weather App), and Module 6 (Notes)."""

from __future__ import annotations

import io
import json
import sqlite3
from pathlib import Path

import docx
import openpyxl
import pptx
import pymupdf
from PySide6.QtCore import QThreadPool
from PySide6.QtGui import QColor, QImage

from core.database import DatabaseManager
from modules.ebook_module import (
    DICTIONARY_DB_PATH,
    EbookReaderModule,
    OfflineDictionaryService,
    apply_reading_tint,
    convert_office_or_text_to_pdf_bytes,
)
from modules.notes_module import (
    PAGE_COLORS,
    NotesChecklistsModule,
    export_note_to_docx,
    export_note_to_pdf,
    export_note_to_txt,
)
from modules.weather_module import (
    OpenMeteoClient,
    WeatherAppModule,
    c_to_f,
    wind_direction_compass,
    wmo_code_info,
)


class _DummyHTTPResp:
    def __init__(self, payload: object) -> None:
        self._buf = io.BytesIO(json.dumps(payload).encode("utf-8"))

    def read(self) -> bytes:
        return self._buf.read()

    def __enter__(self) -> "_DummyHTTPResp":
        return self

    def __exit__(self, *_args: object) -> None:
        return None


def test_offline_120k_dictionary_and_online_fallback() -> None:
    assert DICTIONARY_DB_PATH.exists()
    conn = sqlite3.connect(str(DICTIONARY_DB_PATH))
    try:
        count = conn.execute("SELECT COUNT(*) FROM entries").fetchone()[0]
        assert count >= 120_000
    finally:
        conn.close()

    def _fake_open(req, context=None, timeout=5):  # noqa: ANN001
        _ = (context, timeout)
        assert "api.dictionaryapi.dev/api/v2/entries/en/" in req.full_url
        return _DummyHTTPResp(
            [
                {
                    "word": "neologismx",
                    "meanings": [
                        {
                            "partOfSpeech": "noun",
                            "definitions": [{"definition": "A newly coined test term."}],
                        }
                    ],
                }
            ]
        )

    svc = OfflineDictionaryService(opener=_fake_open)
    hit = svc.lookup_offline("ephemeral")
    assert hit is not None
    assert hit["source"] == "Offline 120K"
    assert len(hit["definition"]) > 5

    # Inflected word fallback
    assert svc.lookup_offline("architectures") is not None

    # Online fallback for missing word
    online_hit = svc.lookup("neologismx")
    assert online_hit is not None
    assert online_hit["source"] == "Online Fallback"
    assert "newly coined" in online_hit["definition"]


def test_ebook_office_parsers_tints_annotations_and_pdf_export(qapp, tmp_path: Path) -> None:  # noqa: ANN001
    _ = qapp
    # Build sample DOCX, XLSX, PPTX, PDF
    docx_p = tmp_path / "sample.docx"
    d = docx.Document()
    d.add_heading("Sample Heading", level=1)
    d.add_paragraph("Body paragraph for SmartDesk reader.")
    d.save(str(docx_p))
    assert len(pymupdf.open(stream=convert_office_or_text_to_pdf_bytes(docx_p), filetype="pdf")) >= 1

    xlsx_p = tmp_path / "sample.xlsx"
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.append(["Item", "Value"])
    ws.append(["SmartDesk", 100])
    wb.save(str(xlsx_p))
    assert len(pymupdf.open(stream=convert_office_or_text_to_pdf_bytes(xlsx_p), filetype="pdf")) >= 1

    pptx_p = tmp_path / "sample.pptx"
    prs = pptx.Presentation()
    slide = prs.slides.add_slide(prs.slide_layouts[1])
    slide.shapes.title.text = "Slide One"
    prs.save(str(pptx_p))
    assert len(pymupdf.open(stream=convert_office_or_text_to_pdf_bytes(pptx_p), filetype="pdf")) >= 1

    # Tint verification (Sepia background #F4ECD8)
    white_img = QImage(20, 20, QImage.Format.Format_RGB888)
    white_img.fill(QColor("#FFFFFF"))
    sepia_img = apply_reading_tint(white_img, "Sepia")
    px = sepia_img.pixelColor(10, 10)
    assert (px.red(), px.green(), px.blue()) == (244, 236, 216)

    # Module annotation & PDF export
    db = DatabaseManager(tmp_path / "ebook.db")
    ebook = EbookReaderModule(db)
    try:
        ebook._on_highlight_added({"rect": [50.0, 50.0, 180.0, 72.0], "color": "#FFF176"})
        ebook._on_ink_stroke_added(
            {"tool": "Pen", "points": [(60.0, 100.0), (140.0, 120.0)], "color": "#DC2626", "width": 3}
        )
        ebook.toggle_bookmark()
        assert 0 in ebook._bookmarks

        exported = ebook.export_annotated_pdf(tmp_path / "annotated_out.pdf")
        assert exported.exists()
        reopened = pymupdf.open(str(exported))
        annots = list(reopened[0].annots())
        assert len(annots) >= 2
        reopened.close()

        ebook.undo_last_highlight()
        assert ebook._highlights.get("0") == []
        ebook.undo_last_annotation()
        assert ebook._inks.get("0") == []
    finally:
        ebook.shutdown()
        QThreadPool.globalInstance().waitForDone(2000)
        db.flush_and_close()


def test_weather_app_cache_units_and_forecasts(qapp, tmp_path: Path) -> None:  # noqa: ANN001
    _ = qapp
    assert abs(c_to_f(0.0) - 32.0) < 1e-9
    assert wind_direction_compass(90.0) == "E"
    assert wmo_code_info(0, True)[1] == "sun"

    def _fake_open(req, context=None, timeout=6):  # noqa: ANN001
        _ = (context, timeout)
        if "geocoding-api.open-meteo.com" in req.full_url:
            return _DummyHTTPResp(
                {"results": [{"name": "Bengaluru", "country": "India", "latitude": 12.97, "longitude": 77.59}]}
            )
        return _DummyHTTPResp(
            {
                "current": {
                    "temperature_2m": 24.5,
                    "apparent_temperature": 25.0,
                    "relative_humidity_2m": 62,
                    "wind_speed_10m": 12.0,
                    "wind_direction_10m": 180,
                    "uv_index": 5.2,
                    "pressure_msl": 1012.0,
                    "weather_code": 1,
                    "is_day": 1,
                },
                "hourly": {
                    "time": [f"2026-12-14T{h:02d}:00" for h in range(24)],
                    "temperature_2m": [20.0 + h * 0.2 for h in range(24)],
                    "weather_code": [1] * 24,
                },
                "daily": {
                    "time": [f"2026-12-{14 + d:02d}" for d in range(7)],
                    "temperature_2m_min": [16.0] * 7,
                    "temperature_2m_max": [27.0] * 7,
                    "weather_code": [1] * 7,
                },
            }
        )

    db = DatabaseManager(tmp_path / "weather.db")
    weather = WeatherAppModule(db, client=OpenMeteoClient(opener=_fake_open))
    try:
        QThreadPool.globalInstance().waitForDone(3000)
        qapp.processEvents()
        QThreadPool.globalInstance().waitForDone(3000)
        qapp.processEvents()
        assert "24.5" in weather._temp_lbl.text()

        weather.toggle_unit()
        assert "°F" in weather._temp_lbl.text()
        weather.save_current_city()
        QThreadPool.globalInstance().waitForDone(2000)
    finally:
        weather.shutdown()
        QThreadPool.globalInstance().waitForDone(2000)
        db.flush_and_close()


def test_notes_autosave_exact_resume_checklist_ink_and_exports(qapp, tmp_path: Path) -> None:  # noqa: ANN001
    _ = qapp
    assert len(PAGE_COLORS) == 6
    db_file = tmp_path / "notes.db"
    db1 = DatabaseManager(db_file)
    notes1 = NotesChecklistsModule(db1)
    try:
        QThreadPool.globalInstance().waitForDone(2000)
        qapp.processEvents()

        notes1._title_edit.setText("Architecture Plan")
        notes1._body_edit.setPlainText("Line one\nLine two exact cursor")
        cursor = notes1._body_edit.textCursor()
        cursor.setPosition(12)
        notes1._body_edit.setTextCursor(cursor)
        notes1._color_combo.setCurrentText("Soft Sepia")
        notes1._ink_canvas.set_strokes(
            [{"tool": "Pen", "color": "#2563EB", "width": 3, "points": [(10.0, 10.0), (120.0, 60.0)]}]
        )
        notes1.flush_current_note_sync()
        saved_id = notes1._current_note_id

        # Export TXT, DOCX, PDF with embedded ink
        payload = notes1._collect_current_payload()
        ink_png = notes1._ink_canvas.render_to_png_bytes()
        assert ink_png is not None
        assert export_note_to_txt(payload, tmp_path / "note.txt").exists()
        assert export_note_to_docx(payload, tmp_path / "note.docx", ink_png_bytes=ink_png).exists()
        assert export_note_to_pdf(payload, tmp_path / "note.pdf", ink_png_bytes=ink_png).exists()
    finally:
        notes1.shutdown()
        QThreadPool.globalInstance().waitForDone(2000)
        db1.flush_and_close()

    # Reopen on fresh instance and verify exact resume
    db2 = DatabaseManager(db_file)
    notes2 = NotesChecklistsModule(db2)
    try:
        QThreadPool.globalInstance().waitForDone(2000)
        qapp.processEvents()
        assert notes2._current_note_id == saved_id
        assert notes2._title_edit.text() == "Architecture Plan"
        assert notes2._body_edit.textCursor().position() == 12
        assert notes2._current_page_color == "Soft Sepia"
        assert len(notes2._ink_canvas.get_strokes()) == 1

        # Checklist controls + Reset All Checkboxes
        notes2._type_combo.setCurrentText("Checklist")
        notes2._chk_input.setText("First task")
        notes2.add_checklist_item()
        notes2._checklist_items[-1]["done"] = True
        notes2.reset_all_checkboxes()
        assert all(not item["done"] for item in notes2._checklist_items)
    finally:
        notes2.shutdown()
        QThreadPool.globalInstance().waitForDone(2000)
        db2.flush_and_close()
