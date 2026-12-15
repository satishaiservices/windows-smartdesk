"""Ebook Reader module with PyMuPDF rendering, Office parsers, markup tools, and 120K dictionary."""

from __future__ import annotations

import html
import io
import json
import re
import sqlite3
import ssl
import threading
import urllib.parse
import urllib.request
import zlib
from collections import OrderedDict
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

import certifi
import docx
import numpy as np
import openpyxl
import pptx
import pymupdf
from PySide6.QtCore import QPointF, QRectF, QSize, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QFont, QImage, QMouseEvent, QPainter, QPaintEvent, QPen, QPixmap
from PySide6.QtWidgets import (
    QApplication,
    QComboBox,
    QDialog,
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QInputDialog,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QPushButton,
    QScrollArea,
    QSpinBox,
    QSplitter,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)

from core.database import DatabaseManager
from core.paths import get_dictionary_db_path
from core.security import create_secure_ssl_context, enforce_https_url, sanitize_file_path
from core.theme_manager import DEFAULT_THEME_NAME, THEMES, ThemePalette, attach_themed_icon
from core.workers import submit_task
from modules.base import BaseModuleScreen


DICTIONARY_DB_PATH = get_dictionary_db_path()
MAX_PAGE_CACHE = 24
PDF_HIDPI_SUPERSAMPLE = 2.5
DEFAULT_FONT_SIZE_PX = 16
MIN_FONT_SIZE_PX = 12
MAX_FONT_SIZE_PX = 34

HIGHLIGHT_COLORS: list[tuple[str, str]] = [
    ("Yellow", "#FFF176"),
    ("Green", "#A5D6A7"),
    ("Blue", "#80DEEA"),
    ("Pink", "#F48FB1"),
    ("Orange", "#FFCC80"),
]

INK_COLORS: list[tuple[str, str]] = [
    ("Black", "#1F2937"),
    ("Crimson", "#DC2626"),
    ("Royal Blue", "#2563EB"),
    ("Emerald", "#059669"),
    ("Amber", "#D97706"),
]

WELCOME_HTML = """
<h1>Welcome to SmartDesk Ebook Reader</h1>
<p>Open any <b>PDF</b>, <b>EPUB</b>, <b>DOCX</b>, <b>XLSX</b>, <b>PPTX</b>, <b>TXT</b>, or <b>Markdown</b> file using <b>Open Book</b>.</p>
<h2>Key Features</h2>
<ul>
  <li><b>B&amp;W</b> and <b>Sepia</b> reading modes in the top bar alongside Day / Night / Auto.</li>
  <li><b>Markup Toolbar</b>: 5 translucent highlighter colors, Pen, Pencil, Eraser, Notes, Bookmarks, and PDF Export.</li>
  <li><b>120,000+ Word Offline Dictionary</b>: Double-click any word on a page (or search below) for instant definitions with silent online fallback.</li>
</ul>
<p>Try double-clicking words such as <i>ephemeral</i>, <i>serendipity</i>, <i>architecture</i>, or <i>luminous</i> to preview the offline dictionary card.</p>
"""


def _hex_to_rgb_tuple(hex_color: str) -> tuple[float, float, float]:
    c = QColor(hex_color)
    return (c.redF(), c.greenF(), c.blueF())


def _render_html_to_pdf_bytes(
    html_body: str,
    title: str = "Document",
    font_size_px: int = DEFAULT_FONT_SIZE_PX,
) -> bytes:
    """Convert clean HTML content into a paginated multi-page PDF byte stream via PyMuPDF Story."""
    clamped_px = max(MIN_FONT_SIZE_PX, min(MAX_FONT_SIZE_PX, int(font_size_px)))
    wrapped_html = f"""
    <html>
      <head>
        <style>
          body {{
              font-family: Georgia, "Times New Roman", serif;
              font-size: {clamped_px}px;
              line-height: 1.65;
              color: #1a1a1a;
          }}
          h1 {{ font-family: "Segoe UI", sans-serif; font-size: {round(clamped_px * 1.45)}px; margin-bottom: 12pt; line-height: 1.3; }}
          h2 {{ font-family: "Segoe UI", sans-serif; font-size: {round(clamped_px * 1.2)}px; margin-top: 14pt; margin-bottom: 6pt; line-height: 1.35; }}
          table {{ border-collapse: collapse; width: 100%; margin: 8pt 0; font-family: "Segoe UI", sans-serif; font-size: {max(10, clamped_px - 3)}px; }}
          th, td {{ border: 1px solid #999; padding: 5pt 7pt; text-align: left; }}
          th {{ background: #efefef; }}
          p, li {{ margin-bottom: 8pt; }}
        </style>
      </head>
      <body>{html_body}</body>
    </html>
    """
    story = pymupdf.Story(html=wrapped_html)
    mediabox = pymupdf.paper_rect("a4")
    where = mediabox + (44, 44, -44, -44)

    buf = io.BytesIO()
    writer = pymupdf.DocumentWriter(buf)
    more = True
    while more:
        dev = writer.begin_page(mediabox)
        more, _ = story.place(where)
        story.draw(dev, None)
        writer.end_page()
    writer.close()
    return buf.getvalue()


def extract_office_or_text_html(file_path: Path) -> str:
    """Extract clean HTML from DOCX, XLSX, PPTX, TXT, or MD documents."""
    file_path = sanitize_file_path(
        file_path,
        allowed_extensions=(".docx", ".xlsx", ".xlsm", ".pptx", ".txt", ".md"),
    )
    ext = file_path.suffix.lower()
    if ext == ".docx":
        doc = docx.Document(str(file_path))
        parts: list[str] = []
        for para in doc.paragraphs:
            txt = html.escape(para.text.strip())
            if not txt:
                continue
            style_name = (para.style.name or "").lower() if para.style else ""
            if "heading 1" in style_name:
                parts.append(f"<h1>{txt}</h1>")
            elif "heading" in style_name:
                parts.append(f"<h2>{txt}</h2>")
            else:
                parts.append(f"<p>{txt}</p>")
        for table in doc.tables:
            parts.append("<table>")
            for r_idx, row in enumerate(table.rows):
                tag = "th" if r_idx == 0 else "td"
                cells = "".join(f"<{tag}>{html.escape(c.text.strip())}</{tag}>" for c in row.cells)
                parts.append(f"<tr>{cells}</tr>")
            parts.append("</table>")
        return "\n".join(parts) or "<p>(Empty document)</p>"

    if ext in (".xlsx", ".xlsm"):
        wb = openpyxl.load_workbook(str(file_path), data_only=True, read_only=True)
        parts = []
        try:
            for sheet_name in wb.sheetnames:
                ws = wb[sheet_name]
                parts.append(f"<h2>Sheet: {html.escape(sheet_name)}</h2><table>")
                row_count = 0
                for row in ws.iter_rows(values_only=True):
                    if not any(v is not None for v in row):
                        continue
                    tag = "th" if row_count == 0 else "td"
                    cells = "".join(
                        f"<{tag}>{html.escape(str(v) if v is not None else '')}</{tag}>"
                        for v in row[:12]
                    )
                    parts.append(f"<tr>{cells}</tr>")
                    row_count += 1
                    if row_count >= 250:
                        break
                parts.append("</table>")
        finally:
            wb.close()
        return "\n".join(parts) or "<p>(Empty workbook)</p>"

    if ext == ".pptx":
        prs = pptx.Presentation(str(file_path))
        parts = []
        for idx, slide in enumerate(prs.slides, start=1):
            parts.append(f"<h2>Slide {idx}</h2>")
            for shape in slide.shapes:
                if getattr(shape, "has_text_frame", False):
                    for para in shape.text_frame.paragraphs:
                        txt = html.escape(para.text.strip())
                        if txt:
                            parts.append(f"<p>{txt}</p>")
                if getattr(shape, "has_table", False):
                    parts.append("<table>")
                    for r_idx, row in enumerate(shape.table.rows):
                        tag = "th" if r_idx == 0 else "td"
                        cells = "".join(f"<{tag}>{html.escape(c.text.strip())}</{tag}>" for c in row.cells)
                        parts.append(f"<tr>{cells}</tr>")
                    parts.append("</table>")
        return "\n".join(parts) or "<p>(Empty presentation)</p>"

    raw = file_path.read_text(encoding="utf-8", errors="replace")
    lines = [f"<p>{html.escape(line)}</p>" if line.strip() else "<br/>" for line in raw.splitlines()]
    return "\n".join(lines) or "<p>(Empty file)</p>"


def convert_office_or_text_to_pdf_bytes(
    file_path: Path,
    font_size_px: int = DEFAULT_FONT_SIZE_PX,
) -> bytes:
    """Parse DOCX, XLSX, PPTX, TXT, or MD natively and convert into paginated PDF bytes."""
    body_html = extract_office_or_text_html(file_path)
    return _render_html_to_pdf_bytes(body_html, file_path.stem, font_size_px=font_size_px)


class OfflineDictionaryService:
    """Fast 120K+ SQLite offline dictionary with silent dictionaryapi.dev fallback."""

    def __init__(
        self,
        db_path: Path = DICTIONARY_DB_PATH,
        opener: Callable[..., Any] | None = None,
    ) -> None:
        self.db_path = Path(db_path)
        self._opener = opener or urllib.request.urlopen
        self._ssl_ctx = create_secure_ssl_context()
        self._thread_local = threading.local()

    def _get_ro_conn(self) -> sqlite3.Connection:
        conn = getattr(self._thread_local, "conn", None)
        if conn is None:
            conn = sqlite3.connect(f"file:{self.db_path}?mode=ro", uri=True)
            self._thread_local.conn = conn
        return conn

    @staticmethod
    def normalize_word(raw: str) -> str:
        return re.sub(r"^[^a-zA-Z]+|[^a-zA-Z]+$", "", raw).lower().strip()

    def lookup_offline(self, word: str) -> dict[str, str] | None:
        clean = self.normalize_word(word)
        if not clean or not self.db_path.exists():
            return None

        candidates = [clean]
        if clean.endswith("ies") and len(clean) > 4:
            candidates.append(clean[:-3] + "y")
        if clean.endswith("es") and len(clean) > 3:
            candidates.append(clean[:-2])
        if clean.endswith("s") and len(clean) > 3:
            candidates.append(clean[:-1])
        if clean.endswith("ed") and len(clean) > 4:
            candidates.extend([clean[:-2], clean[:-1]])
        if clean.endswith("ing") and len(clean) > 5:
            candidates.extend([clean[:-3], clean[:-3] + "e"])

        conn = self._get_ro_conn()
        for cand in candidates:
            row = conn.execute(
                "SELECT headword, pos, def_zlib FROM entries WHERE word = ?",
                (cand,),
            ).fetchone()
            if row:
                definition = zlib.decompress(row[2]).decode("utf-8")
                return {
                    "word": str(row[0]),
                    "pos": str(row[1]),
                    "definition": definition,
                    "source": "Offline 120K",
                }
        return None

    def lookup_online(self, word: str) -> dict[str, str] | None:
        clean = self.normalize_word(word)
        if not clean:
            return None
        url = enforce_https_url(
            f"https://api.dictionaryapi.dev/api/v2/entries/en/{urllib.parse.quote(clean)}"
        )
        req = urllib.request.Request(url, headers={"User-Agent": "SmartDesk-Dictionary/1.0"})
        with self._opener(req, context=self._ssl_ctx, timeout=5) as resp:
            payload = json.loads(resp.read().decode("utf-8"))
        if not isinstance(payload, list) or not payload:
            return None
        entry = payload[0]
        meanings = entry.get("meanings") or []
        defs: list[str] = []
        primary_pos = ""
        for m in meanings[:3]:
            pos = str(m.get("partOfSpeech") or "")
            if not primary_pos:
                primary_pos = pos
            for d in (m.get("definitions") or [])[:2]:
                txt = str(d.get("definition") or "").strip()
                if txt:
                    defs.append(f"({pos}) {txt}" if pos else txt)
        if not defs:
            return None
        return {
            "word": str(entry.get("word") or clean),
            "pos": primary_pos or "entry",
            "definition": "; ".join(defs),
            "source": "Online Fallback",
        }

    def lookup(self, word: str) -> dict[str, str] | None:
        offline = self.lookup_offline(word)
        if offline is not None:
            return offline
        try:
            return self.lookup_online(word)
        except Exception:  # noqa: BLE001
            return None


def apply_reading_tint(qimg: QImage, reading_mode: str, night_mode: bool = False) -> QImage:
    """Apply crisp B&W, warm Sepia (#F4ECD8 / #3B2F2F), or subtle Night tint via numpy."""
    if reading_mode == "Standard" and not night_mode:
        return qimg

    rgb_img = qimg.convertToFormat(QImage.Format.Format_RGB888)
    w, h = rgb_img.width(), rgb_img.height()
    bpl = rgb_img.bytesPerLine()
    ptr = rgb_img.bits()
    arr = np.frombuffer(ptr, dtype=np.uint8, count=h * bpl).reshape((h, bpl))
    pixels = arr[:, : w * 3].reshape((h, w, 3)).astype(np.float32) / 255.0

    # Perceived luminance in [0, 1] where 0=black ink, 1=white paper
    lum = 0.299 * pixels[:, :, 0] + 0.587 * pixels[:, :, 1] + 0.114 * pixels[:, :, 2]

    if reading_mode == "B&W":
        # Crisp high-contrast black (#000000) on pure white (#FFFFFF)
        bw = np.clip((lum - 0.5) * 1.45 + 0.5, 0.0, 1.0)
        out_rgb = np.stack([bw, bw, bw], axis=-1)
    elif reading_mode == "Sepia":
        # Warm paper #F4ECD8 (244, 236, 216) with #3B2F2F (59, 47, 47) ink
        ink = np.array([59.0 / 255.0, 47.0 / 255.0, 47.0 / 255.0], dtype=np.float32)
        paper = np.array([244.0 / 255.0, 236.0 / 255.0, 216.0 / 255.0], dtype=np.float32)
        out_rgb = ink + lum[:, :, None] * (paper - ink)
    else:
        # Global Night theme when Standard reading mode is active
        ink = np.array([235.0 / 255.0, 226.0 / 255.0, 212.0 / 255.0], dtype=np.float32)
        paper = np.array([30.0 / 255.0, 24.0 / 255.0, 20.0 / 255.0], dtype=np.float32)
        out_rgb = ink + lum[:, :, None] * (paper - ink)

    out_u8 = np.clip(out_rgb * 255.0, 0, 255).astype(np.uint8)
    result = QImage(out_u8.tobytes(), w, h, w * 3, QImage.Format.Format_RGB888).copy()
    return result


class AnnotatedPageCanvas(QWidget):
    """Interactive page surface supporting word lookup, press-and-hold, highlights, pen/pencil ink, and comments."""

    word_double_clicked = Signal(float, float)
    word_held = Signal(float, float)
    highlight_added = Signal(dict)
    ink_stroke_added = Signal(dict)
    comment_requested = Signal(float, float)
    comment_clicked = Signal(int)
    erase_requested = Signal(float, float)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._pixmap: QPixmap | None = None
        self._scale = 1.0
        self._tool = "Select"  # "Select" | "Highlight" | "Pen" | "Pencil" | "Comment" | "Eraser"
        self._highlight_color = HIGHLIGHT_COLORS[0][1]
        self._ink_color = INK_COLORS[0][1]
        self._stroke_width = 3

        self._page_highlights: list[dict[str, Any]] = []
        self._page_inks: list[dict[str, Any]] = []
        self._page_comments: list[dict[str, Any]] = []

        self._dragging = False
        self._drag_start = QPointF()
        self._drag_end = QPointF()
        self._active_points: list[tuple[float, float]] = []

        self._hold_pos = QPointF()
        self._hold_timer = QTimer(self)
        self._hold_timer.setSingleShot(True)
        self._hold_timer.setInterval(500)
        self._hold_timer.timeout.connect(self._on_hold_timeout)

    def _on_hold_timeout(self) -> None:
        if self._tool == "Select":
            px, py = self._to_pdf_coords(self._hold_pos)
            self.word_held.emit(px, py)

    def _hit_test_comment(self, pt: QPointF) -> int | None:
        for idx, note in enumerate(self._page_comments):
            nx = float(note["x"]) * self._scale
            ny = float(note["y"]) * self._scale
            if abs(pt.x() - nx) <= 14 and abs(pt.y() - ny) <= 14:
                return idx
        return None

    def set_page_pixmap(self, pixmap: QPixmap, scale: float) -> None:
        self._pixmap = pixmap
        self._scale = max(0.1, scale)
        self.setFixedSize(pixmap.deviceIndependentSize().toSize())
        self.update()

    def set_annotations(
        self,
        highlights: list[dict[str, Any]],
        inks: list[dict[str, Any]],
        comments: list[dict[str, Any]],
    ) -> None:
        self._page_highlights = highlights
        self._page_inks = inks
        self._page_comments = comments
        self.update()

    def set_tool(self, tool: str) -> None:
        self._tool = tool

    def set_highlight_color(self, hex_color: str) -> None:
        self._highlight_color = hex_color

    def set_ink_color(self, hex_color: str) -> None:
        self._ink_color = hex_color

    def set_stroke_width(self, width: int) -> None:
        self._stroke_width = max(1, min(14, width))

    def _to_pdf_coords(self, pt: QPointF) -> tuple[float, float]:
        return (pt.x() / self._scale, pt.y() / self._scale)

    def mouseDoubleClickEvent(self, event: QMouseEvent) -> None:
        self._hold_timer.stop()
        if self._tool == "Select" and event.button() == Qt.MouseButton.LeftButton:
            px, py = self._to_pdf_coords(event.position())
            self.word_double_clicked.emit(px, py)
        super().mouseDoubleClickEvent(event)

    def mousePressEvent(self, event: QMouseEvent) -> None:
        if event.button() != Qt.MouseButton.LeftButton:
            return
        pt = event.position()
        px, py = self._to_pdf_coords(pt)
        if self._tool in ("Select", "Comment"):
            hit_idx = self._hit_test_comment(pt)
            if hit_idx is not None:
                self.comment_clicked.emit(hit_idx)
                return
        if self._tool == "Select":
            self._hold_pos = pt
            self._hold_timer.start()
            return
        if self._tool == "Comment":
            self.comment_requested.emit(px, py)
            return
        if self._tool == "Eraser":
            self.erase_requested.emit(px, py)
            return
        if self._tool in ("Highlight", "Pen", "Pencil"):
            self._dragging = True
            self._drag_start = pt
            self._drag_end = pt
            self._active_points = [(px, py)]
            self.update()

    def mouseMoveEvent(self, event: QMouseEvent) -> None:
        if self._hold_timer.isActive():
            if (event.position() - self._hold_pos).manhattanLength() > 6:
                self._hold_timer.stop()
        if not self._dragging:
            return
        pt = event.position()
        self._drag_end = pt
        if self._tool in ("Pen", "Pencil"):
            self._active_points.append(self._to_pdf_coords(pt))
        elif self._tool == "Eraser":
            px, py = self._to_pdf_coords(pt)
            self.erase_requested.emit(px, py)
        self.update()

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:
        self._hold_timer.stop()
        if not self._dragging or event.button() != Qt.MouseButton.LeftButton:
            return
        self._dragging = False
        self._drag_end = event.position()

        if self._tool == "Highlight":
            x0, y0 = self._to_pdf_coords(self._drag_start)
            x1, y1 = self._to_pdf_coords(self._drag_end)
            rect = [min(x0, x1), min(y0, y1), max(x0, x1), max(y0, y1)]
            if (rect[2] - rect[0]) > 4 and (rect[3] - rect[1]) > 4:
                self.highlight_added.emit({"rect": rect, "color": self._highlight_color})
        elif self._tool in ("Pen", "Pencil"):
            if len(self._active_points) >= 2:
                self.ink_stroke_added.emit(
                    {
                        "tool": self._tool,
                        "points": list(self._active_points),
                        "color": self._ink_color,
                        "width": self._stroke_width,
                    }
                )
        self._active_points.clear()
        self.update()

    def paintEvent(self, _event: QPaintEvent) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        if self._pixmap is not None:
            p.drawPixmap(0, 0, self._pixmap)

        # Saved highlights
        for hl in self._page_highlights:
            x0, y0, x1, y1 = hl["rect"]
            col = QColor(hl["color"])
            col.setAlpha(105)
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(col)
            p.drawRect(QRectF(x0 * self._scale, y0 * self._scale, (x1 - x0) * self._scale, (y1 - y0) * self._scale))

        # Active drag highlight preview
        if self._dragging and self._tool == "Highlight":
            col = QColor(self._highlight_color)
            col.setAlpha(105)
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(col)
            p.drawRect(QRectF(self._drag_start, self._drag_end).normalized())

        # Saved pen & pencil strokes
        for stroke in self._page_inks:
            pts = stroke.get("points", [])
            if len(pts) < 2:
                continue
            col = QColor(stroke["color"])
            if stroke.get("tool") == "Pencil":
                col.setAlpha(170)
            pen = QPen(
                col,
                max(1.0, float(stroke.get("width", 2)) * self._scale),
                Qt.PenStyle.SolidLine,
                Qt.PenCapStyle.RoundCap,
                Qt.PenJoinStyle.RoundJoin,
            )
            p.setPen(pen)
            for i in range(len(pts) - 1):
                p.drawLine(
                    QPointF(pts[i][0] * self._scale, pts[i][1] * self._scale),
                    QPointF(pts[i + 1][0] * self._scale, pts[i + 1][1] * self._scale),
                )

        # Active stroke preview
        if self._dragging and self._tool in ("Pen", "Pencil") and len(self._active_points) >= 2:
            col = QColor(self._ink_color)
            if self._tool == "Pencil":
                col.setAlpha(170)
            p.setPen(QPen(col, max(1.0, self._stroke_width * self._scale), Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
            for i in range(len(self._active_points) - 1):
                p.drawLine(
                    QPointF(self._active_points[i][0] * self._scale, self._active_points[i][1] * self._scale),
                    QPointF(self._active_points[i + 1][0] * self._scale, self._active_points[i + 1][1] * self._scale),
                )

        # Comments / sticky markers
        for note in self._page_comments:
            nx = float(note["x"]) * self._scale
            ny = float(note["y"]) * self._scale
            p.setPen(QPen(QColor("#B7791F"), 1.5))
            p.setBrush(QColor("#FFF3BF"))
            p.drawRoundedRect(QRectF(nx - 8, ny - 8, 20, 20), 5, 5)
            p.setPen(QColor("#5C3A21"))
            p.drawText(QRectF(nx - 8, ny - 8, 20, 20), Qt.AlignmentFlag.AlignCenter, "N")


class DictionaryCard(QFrame):
    """Floating offline/online dictionary card displaying headword, POS, and definition."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("PanelSurface")
        self.setMaximumHeight(150)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(14, 10, 14, 10)
        layout.setSpacing(4)

        hdr = QHBoxLayout()
        self._word_lbl = QLabel("")
        self._word_lbl.setStyleSheet("font-size: 15px; font-weight: 700;")
        self._pos_lbl = QLabel("")
        self._pos_lbl.setObjectName("StatusPill")
        self._src_lbl = QLabel("")
        self._src_lbl.setObjectName("MutedLabel")
        close_btn = QPushButton("×")
        close_btn.setFixedSize(24, 24)
        close_btn.clicked.connect(self.hide)
        hdr.addWidget(self._word_lbl)
        hdr.addWidget(self._pos_lbl)
        hdr.addStretch(1)
        hdr.addWidget(self._src_lbl)
        hdr.addWidget(close_btn)
        layout.addLayout(hdr)

        self._def_lbl = QLabel("")
        self._def_lbl.setWordWrap(True)
        layout.addWidget(self._def_lbl)
        self.hide()

    def show_result(self, entry: dict[str, str]) -> None:
        self._word_lbl.setText(entry.get("word", ""))
        self._pos_lbl.setText(entry.get("pos", ""))
        self._src_lbl.setText(entry.get("source", ""))
        self._def_lbl.setText(entry.get("definition", ""))
        self.show()

    def show_not_found(self, word: str) -> None:
        self._word_lbl.setText(word)
        self._pos_lbl.setText("not found")
        self._src_lbl.setText("Offline + Online")
        self._def_lbl.setText("No definition found in the 120K offline dictionary or online fallback.")
        self.show()


class EbookReaderModule(BaseModuleScreen):
    """Multi-format Ebook Reader (PDF/EPUB/DOCX/XLSX/PPTX) with markup, PDF export & 120K dictionary."""

    module_id = "ebook"
    title = "Ebook Reader"
    subtitle = "Fast PyMuPDF & Office reader with B&W/Sepia modes, markup & 120K dictionary"
    icon_name = "ebook"

    def __init__(
        self,
        db: DatabaseManager,
        dictionary: OfflineDictionaryService | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(db, parent)
        self.dictionary = dictionary or OfflineDictionaryService()

        self._doc: pymupdf.Document | None = None
        self._current_file = "builtin://welcome"
        self._current_title = "SmartDesk Quick Guide"
        self._current_page = 0
        self._zoom = 1.25
        self._font_size = DEFAULT_FONT_SIZE_PX
        self._reflowable_html: str | None = WELCOME_HTML
        self._reading_mode = "Standard"  # "Standard" | "B&W" | "Sepia"
        self._night_variant = False
        self._last_palette: ThemePalette = THEMES[DEFAULT_THEME_NAME].day

        ui_font = QFont("Segoe UI")
        ui_font.setPointSizeF(10.5)
        ui_font.setStyleStrategy(QFont.StyleStrategy.PreferAntialias)
        self.setFont(ui_font)

        self._page_cache: OrderedDict[tuple[int, int, str, bool], QPixmap] = OrderedDict()
        self._highlights: dict[str, list[dict[str, Any]]] = {}
        self._inks: dict[str, list[dict[str, Any]]] = {}
        self._comments: dict[str, list[dict[str, Any]]] = {}
        self._bookmarks: list[int] = []
        self._highlight_undo_stack: list[tuple[str, dict[str, Any]]] = []
        self._annotation_undo_stack: list[tuple[str, str, dict[str, Any]]] = []
        self._save_lock = threading.Lock()
        self._doc_lock = threading.RLock()
        self._save_seq = 0
        self._latest_written_seq = 0
        self._dirty_since_load = False
        self._doc_generation = 0

        self._bw_btn: QPushButton | None = None
        self._sepia_btn: QPushButton | None = None
        self._tool_buttons: dict[str, QPushButton] = {}
        self._hl_swatch_buttons: list[QPushButton] = []
        self._ink_swatch_buttons: list[QPushButton] = []

        # Row 1 controls (initialized here so standalone tests and ChildScreenContainer share them)
        self._open_btn = QPushButton("Open Book", self)
        self._open_btn.setObjectName("EbookOpenBtn")
        self._open_btn.clicked.connect(self.prompt_open_book)

        self._export_btn = QPushButton("Export", self)
        self._export_btn.setObjectName("AccentButton")
        self._export_btn.setToolTip("Export Annotated Copy (PDF)")
        attach_themed_icon(self._export_btn, "export", role="accent_text")
        self._export_btn.clicked.connect(self.prompt_export_annotated_pdf)

        self._toc_btn = QPushButton("TOC", self)
        self._toc_btn.setObjectName("EbookTocToggleBtn")
        self._toc_btn.setCheckable(True)
        self._toc_btn.setToolTip("Toggle Table of Contents")
        self._toc_btn.clicked.connect(lambda checked: self._toc_drawer.setVisible(checked))

        self._copy_page_btn = QPushButton("Copy", self)
        self._copy_page_btn.setObjectName("EbookCopyPageBtn")
        self._copy_page_btn.setToolTip("Copy current page text to clipboard")
        self._copy_page_btn.clicked.connect(self.copy_current_page_text)

        self._font_dec_btn = QPushButton("-", self)
        self._font_dec_btn.setObjectName("EbookFontDecBtn")
        self._font_dec_btn.setFixedWidth(30)
        self._font_dec_btn.setToolTip("Decrease reading font size")
        self._font_dec_btn.clicked.connect(lambda _c=False: self.adjust_font_size(-2))

        self._font_size_lbl = QLabel(f"{self._font_size}px", self)
        self._font_size_lbl.setObjectName("EbookFontSizeLabel")
        self._font_size_lbl.setMinimumWidth(40)
        self._font_size_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)

        self._font_inc_btn = QPushButton("+", self)
        self._font_inc_btn.setObjectName("EbookFontIncBtn")
        self._font_inc_btn.setFixedWidth(30)
        self._font_inc_btn.setToolTip("Increase reading font size")
        self._font_inc_btn.clicked.connect(lambda _c=False: self.adjust_font_size(2))

        self._build_ui()
        self._open_builtin_welcome()

    def create_action_controls(self) -> list[QWidget]:
        """Row 1 main reader controls placed in the Child top bar."""
        font_group = QWidget(self)
        fg_l = QHBoxLayout(font_group)
        fg_l.setContentsMargins(0, 0, 0, 0)
        fg_l.setSpacing(4)
        fg_l.addWidget(self._font_dec_btn)
        fg_l.addWidget(self._font_size_lbl)
        fg_l.addWidget(self._font_inc_btn)
        return [self._open_btn, self._export_btn, self._toc_btn, self._copy_page_btn, font_group]

    def copy_current_page_text(self) -> None:
        if self._doc is None or not (0 <= self._current_page < len(self._doc)):
            return
        txt = self._doc[self._current_page].get_text("text").strip()
        cb = QApplication.clipboard()
        if cb is not None and txt:
            cb.setText(txt)
            self._copy_page_btn.setText("Copied!")
            QTimer.singleShot(1400, lambda: self._copy_page_btn.setText("Copy"))

    def create_reading_mode_controls(self) -> list[QWidget]:
        """Exclusive B&W and Sepia toggles placed next to [Day | Night | Auto]."""
        bw_btn = QPushButton("B&W")
        bw_btn.setObjectName("EbookModeBW")
        bw_btn.setCheckable(True)
        bw_btn.setChecked(self._reading_mode == "B&W")
        bw_btn.clicked.connect(lambda checked: self.set_reading_mode("B&W" if checked else "Standard"))

        sepia_btn = QPushButton("Sepia")
        sepia_btn.setObjectName("EbookModeSepia")
        sepia_btn.setCheckable(True)
        sepia_btn.setChecked(self._reading_mode == "Sepia")
        sepia_btn.clicked.connect(lambda checked: self.set_reading_mode("Sepia" if checked else "Standard"))

        self._bw_btn = bw_btn
        self._sepia_btn = sepia_btn
        return [bw_btn, sepia_btn]

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(14, 8, 14, 10)
        root.setSpacing(8)

        # Single Compact Horizontal Markup & Navigation Toolbar (Row 2)
        toolbar_frame = QFrame()
        toolbar_frame.setObjectName("PanelSurface")
        tf_layout = QVBoxLayout(toolbar_frame)
        tf_layout.setContentsMargins(0, 0, 0, 0)
        tf_layout.setSpacing(0)

        self._toolbar_scroll = QScrollArea()
        self._toolbar_scroll.setObjectName("EbookToolbarScroll")
        self._toolbar_scroll.setWidgetResizable(True)
        self._toolbar_scroll.setFixedHeight(44)
        self._toolbar_scroll.setFrameShape(QFrame.Shape.NoFrame)
        self._toolbar_scroll.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self._toolbar_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)

        self._toolbar_bar = QWidget()
        self._toolbar_bar.setObjectName("EbookCompactToolbarBar")
        tb = QHBoxLayout(self._toolbar_bar)
        tb.setContentsMargins(8, 4, 8, 4)
        tb.setSpacing(6)

        def _make_vdiv() -> QFrame:
            div = QFrame()
            div.setObjectName("EbookToolbarDivider")
            div.setFrameShape(QFrame.Shape.VLine)
            div.setFixedWidth(1)
            div.setFixedHeight(22)
            return div

        def _style_compact_btn(b: QPushButton, min_w: int = 0) -> None:
            b.setMinimumHeight(28)
            b.setMaximumHeight(30)
            if min_w > 0:
                b.setMinimumWidth(min_w)

        for utility_name in ("Select", "Eraser"):
            btn = QPushButton(utility_name)
            btn.setCheckable(True)
            btn.setChecked(utility_name == "Select")
            _style_compact_btn(btn)
            btn.clicked.connect(lambda _c=False, t=utility_name: self._select_tool(t))
            self._tool_buttons[utility_name] = btn
            tb.addWidget(btn)

        tb.addWidget(_make_vdiv())

        # Group 1: [Highlighter] toggle + 5 compact round swatches (18x18px)
        hl_btn = QPushButton("Highlighter")
        hl_btn.setObjectName("EbookHighlighterBtn")
        hl_btn.setCheckable(True)
        _style_compact_btn(hl_btn)
        hl_btn.clicked.connect(lambda _c=False: self._select_tool("Highlight"))
        self._tool_buttons["Highlight"] = hl_btn
        tb.addWidget(hl_btn)

        for idx, (cname, chex) in enumerate(HIGHLIGHT_COLORS):
            sw = QPushButton("")
            sw.setObjectName(f"EbookHlSwatch_{idx}")
            sw.setCheckable(True)
            sw.setChecked(idx == 0)
            sw.setFixedSize(18, 18)
            sw.setToolTip(f"Highlight: {cname}")
            sw.setCursor(Qt.CursorShape.PointingHandCursor)
            sw.clicked.connect(lambda _c=False, c=chex, s_idx=idx: self._select_highlight_swatch(s_idx, c))
            self._hl_swatch_buttons.append(sw)
            tb.addWidget(sw)

        tb.addWidget(_make_vdiv())

        # Group 2: [Pen] + [Pencil] toggles + 5 compact round ink swatches (18x18px) + thickness
        for tool_name in ("Pen", "Pencil"):
            btn = QPushButton(tool_name)
            btn.setCheckable(True)
            _style_compact_btn(btn)
            btn.clicked.connect(lambda _c=False, t=tool_name: self._select_tool(t))
            self._tool_buttons[tool_name] = btn
            tb.addWidget(btn)

        for idx, (cname, chex) in enumerate(INK_COLORS):
            sw = QPushButton("")
            sw.setObjectName(f"EbookInkSwatch_{idx}")
            sw.setCheckable(True)
            sw.setChecked(idx == 0)
            sw.setFixedSize(18, 18)
            sw.setToolTip(f"Ink Color: {cname}")
            sw.setCursor(Qt.CursorShape.PointingHandCursor)
            sw.clicked.connect(lambda _c=False, c=chex, s_idx=idx: self._select_ink_swatch(s_idx, c))
            self._ink_swatch_buttons.append(sw)
            tb.addWidget(sw)

        self._thickness_spin = QSpinBox()
        self._thickness_spin.setRange(1, 12)
        self._thickness_spin.setValue(3)
        self._thickness_spin.setPrefix("px ")
        self._thickness_spin.setMinimumHeight(28)
        self._thickness_spin.setMaximumHeight(30)
        self._thickness_spin.valueChanged.connect(lambda v: self._canvas.set_stroke_width(v))
        tb.addWidget(self._thickness_spin)

        tb.addWidget(_make_vdiv())

        # Group 3: [Comment] + [Undo Highlight] + [Undo Markup] + quick dictionary box
        cmt_btn = QPushButton("Comment")
        cmt_btn.setObjectName("EbookCommentBtn")
        cmt_btn.setToolTip("Add sticky comment on page")
        cmt_btn.setCheckable(True)
        _style_compact_btn(cmt_btn)
        cmt_btn.clicked.connect(lambda _c=False: self._select_tool("Comment"))
        self._tool_buttons["Comment"] = cmt_btn
        tb.addWidget(cmt_btn)

        self._undo_hl_btn = QPushButton("Undo Highlight")
        self._undo_hl_btn.setObjectName("EbookUndoHighlightBtn")
        self._undo_hl_btn.setToolTip("Undo last highlight")
        _style_compact_btn(self._undo_hl_btn, min_w=126)
        attach_themed_icon(self._undo_hl_btn, "undo", size=14)
        self._undo_hl_btn.clicked.connect(self.undo_last_highlight)

        self._undo_ann_btn = QPushButton("Undo Markup")
        self._undo_ann_btn.setObjectName("EbookUndoMarkupBtn")
        self._undo_ann_btn.setToolTip("Undo last pen, pencil, or comment markup")
        _style_compact_btn(self._undo_ann_btn, min_w=118)
        attach_themed_icon(self._undo_ann_btn, "undo", size=14)
        self._undo_ann_btn.clicked.connect(self.undo_last_annotation)

        tb.addWidget(self._undo_hl_btn)
        tb.addWidget(self._undo_ann_btn)

        self._dict_input = QLineEdit()
        self._dict_input.setObjectName("EbookDictSearchInput")
        self._dict_input.setPlaceholderText("Define word...")
        self._dict_input.setFixedWidth(115)
        self._dict_input.setMinimumHeight(28)
        self._dict_input.setMaximumHeight(30)
        self._dict_input.returnPressed.connect(lambda: self.lookup_word(self._dict_input.text()))
        tb.addWidget(self._dict_input)

        tb.addWidget(_make_vdiv())
        tb.addStretch(1)

        # Group 4 (Right side): [Bookmark] + [< Prev] + Page X / Y + [Next >]
        self._bookmark_btn = QPushButton("☆ Bookmark")
        self._bookmark_btn.setObjectName("EbookBookmarkBtn")
        self._bookmark_btn.setCheckable(True)
        _style_compact_btn(self._bookmark_btn)
        self._bookmark_btn.clicked.connect(self.toggle_bookmark)

        self._prev_btn = QPushButton("< Prev")
        self._prev_btn.setObjectName("EbookPrevPageBtn")
        _style_compact_btn(self._prev_btn)
        self._prev_btn.clicked.connect(lambda _c=False: self.go_to_page(self._current_page - 1))

        page_lbl = QLabel("Page")
        page_lbl.setObjectName("MutedLabel")

        self._page_spin = QSpinBox()
        self._page_spin.setObjectName("EbookPageSpin")
        self._page_spin.setMinimum(1)
        self._page_spin.setMaximum(1)
        self._page_spin.setMinimumHeight(28)
        self._page_spin.setMaximumHeight(30)
        self._page_spin.valueChanged.connect(lambda v: self.go_to_page(v - 1))

        self._page_count_lbl = QLabel("/ 1")
        self._page_count_lbl.setObjectName("MutedLabel")

        self._next_btn = QPushButton("Next >")
        self._next_btn.setObjectName("EbookNextPageBtn")
        _style_compact_btn(self._next_btn)
        self._next_btn.clicked.connect(lambda _c=False: self.go_to_page(self._current_page + 1))

        tb.addWidget(self._bookmark_btn)
        tb.addWidget(self._prev_btn)
        tb.addWidget(page_lbl)
        tb.addWidget(self._page_spin)
        tb.addWidget(self._page_count_lbl)
        tb.addWidget(self._next_btn)

        self._toolbar_scroll.setWidget(self._toolbar_bar)
        tf_layout.addWidget(self._toolbar_scroll)
        root.addWidget(toolbar_frame)

        # Collapsible TOC Drawer (also holds book title & bookmark jump list) + Scrollable Page Canvas
        self._content_splitter = QSplitter(Qt.Orientation.Horizontal)

        self._toc_drawer = QFrame()
        self._toc_drawer.setObjectName("PanelSurface")
        self._toc_drawer.setMinimumWidth(200)
        self._toc_drawer.setMaximumWidth(280)
        self._toc_drawer.setVisible(False)
        toc_layout = QVBoxLayout(self._toc_drawer)
        toc_layout.setContentsMargins(10, 10, 10, 10)
        toc_layout.setSpacing(6)
        self._book_title_lbl = QLabel(self._current_title)
        self._book_title_lbl.setObjectName("SecondaryLabel")
        self._book_title_lbl.setWordWrap(True)
        toc_layout.addWidget(self._book_title_lbl)

        self._bookmark_combo = QComboBox()
        self._bookmark_combo.activated.connect(self._jump_to_selected_bookmark)
        toc_layout.addWidget(self._bookmark_combo)

        toc_hdr = QLabel("Table of Contents")
        toc_hdr.setObjectName("MutedLabel")
        toc_layout.addWidget(toc_hdr)
        self._toc_list = QListWidget()
        self._toc_list.setObjectName("EbookTocList")
        self._toc_list.itemClicked.connect(self._on_toc_item_clicked)
        toc_layout.addWidget(self._toc_list, 1)
        self._content_splitter.addWidget(self._toc_drawer)

        self._refresh_swatch_styles()

        self._scroll_area = QScrollArea()
        self._scroll_area.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._scroll_area.setWidgetResizable(False)

        self._canvas = AnnotatedPageCanvas()
        self._canvas.word_double_clicked.connect(self._on_page_word_double_clicked)
        self._canvas.word_held.connect(self._on_page_word_double_clicked)
        self._canvas.highlight_added.connect(self._on_highlight_added)
        self._canvas.ink_stroke_added.connect(self._on_ink_stroke_added)
        self._canvas.comment_requested.connect(self._on_comment_requested)
        self._canvas.comment_clicked.connect(self._on_comment_clicked)
        self._canvas.erase_requested.connect(self._on_erase_requested)
        self._scroll_area.setWidget(self._canvas)
        self._content_splitter.addWidget(self._scroll_area)
        self._content_splitter.setSizes([230, 760])
        root.addWidget(self._content_splitter, 1)

        # Floating Dictionary Card
        self._dict_card = DictionaryCard()
        root.addWidget(self._dict_card)

    def _refresh_swatch_styles(self) -> None:
        border_col = self._last_palette.border
        active_col = self._last_palette.accent
        for idx, (_name, chex) in enumerate(HIGHLIGHT_COLORS):
            if idx < len(self._hl_swatch_buttons):
                sw = self._hl_swatch_buttons[idx]
                ring = f"2px solid {active_col}" if sw.isChecked() else f"2px solid {border_col}"
                sw.setStyleSheet(
                    f"QPushButton {{ background-color: {chex}; border: {ring}; border-radius: 9px; "
                    f"padding: 0px; min-height: 14px; max-height: 14px; min-width: 14px; max-width: 14px; }}"
                )
        for idx, (_name, chex) in enumerate(INK_COLORS):
            if idx < len(self._ink_swatch_buttons):
                sw = self._ink_swatch_buttons[idx]
                ring = f"2px solid {active_col}" if sw.isChecked() else f"2px solid {border_col}"
                sw.setStyleSheet(
                    f"QPushButton {{ background-color: {chex}; border: {ring}; border-radius: 9px; "
                    f"padding: 0px; min-height: 14px; max-height: 14px; min-width: 14px; max-width: 14px; }}"
                )
        if hasattr(self, "_toolbar_bar"):
            self._toolbar_bar.setStyleSheet(
                f"""
                QFrame#EbookToolbarDivider {{ background-color: {self._last_palette.border}; border: none; }}
                QPushButton {{ min-height: 28px; padding: 3px 9px; }}
                QPushButton#EbookUndoHighlightBtn, QPushButton#EbookUndoMarkupBtn {{ padding: 3px 10px; }}
                """
            )

    def _select_highlight_swatch(self, selected_idx: int, hex_color: str) -> None:
        for idx, sw in enumerate(self._hl_swatch_buttons):
            sw.setChecked(idx == selected_idx)
        self._canvas.set_highlight_color(hex_color)
        self._select_tool("Highlight")
        self._refresh_swatch_styles()

    def _select_ink_swatch(self, selected_idx: int, hex_color: str) -> None:
        for idx, sw in enumerate(self._ink_swatch_buttons):
            sw.setChecked(idx == selected_idx)
        self._canvas.set_ink_color(hex_color)
        if self._canvas._tool not in ("Pen", "Pencil"):
            self._select_tool("Pen")
        self._refresh_swatch_styles()

    def adjust_font_size(self, delta: int) -> None:
        self.set_font_size(self._font_size + delta)

    def set_font_size(self, size_px: int) -> None:
        clamped = max(MIN_FONT_SIZE_PX, min(MAX_FONT_SIZE_PX, int(size_px)))
        if clamped == self._font_size:
            return
        self._font_size = clamped
        self._font_size_lbl.setText(f"{clamped}px")

        if self._reflowable_html is not None:
            ratio = self._current_page / max(1, len(self._doc) - 1) if self._doc and len(self._doc) > 1 else 0.0
            pdf_bytes = _render_html_to_pdf_bytes(
                self._reflowable_html, self._current_title, font_size_px=self._font_size
            )
            new_doc = pymupdf.open(stream=pdf_bytes, filetype="pdf")
            with self._doc_lock:
                if self._doc is not None:
                    self._doc.close()
                self._doc = new_doc
                self._doc_generation += 1
            total = max(1, len(new_doc))
            self._page_spin.blockSignals(True)
            self._page_spin.setMaximum(total)
            self._page_spin.blockSignals(False)
            self._page_count_lbl.setText(f"/ {total}")
            self._current_page = min(total - 1, max(0, int(round(ratio * max(0, total - 1)))))
        elif self._doc is not None and getattr(self._doc, "is_reflowable", False):
            with self._doc_lock:
                self._doc.layout(rect=pymupdf.Rect(0, 0, 507, 754), fontsize=float(clamped))
                self._doc_generation += 1
            total = max(1, len(self._doc))
            self._page_spin.blockSignals(True)
            self._page_spin.setMaximum(total)
            self._page_spin.blockSignals(False)
            self._page_count_lbl.setText(f"/ {total}")
            self._current_page = min(self._current_page, total - 1)
        else:
            self._zoom = round(1.25 * (clamped / float(DEFAULT_FONT_SIZE_PX)), 2)

        self._page_cache.clear()
        self._render_current_page()
        self._save_book_state_async()

    def _select_tool(self, tool_name: str) -> None:
        for name, btn in self._tool_buttons.items():
            btn.setChecked(name == tool_name)
        self._canvas.set_tool(tool_name)

    def _open_builtin_welcome(self) -> None:
        self._reflowable_html = WELCOME_HTML
        pdf_bytes = _render_html_to_pdf_bytes(WELCOME_HTML, "Welcome", font_size_px=self._font_size)
        self._open_pdf_bytes("builtin://welcome", "SmartDesk Quick Guide", pdf_bytes)

    def prompt_open_book(self) -> None:
        path_str, _ = QFileDialog.getOpenFileName(
            self,
            "Open Ebook or Document",
            "",
            "Supported Files (*.pdf *.epub *.docx *.xlsx *.xlsm *.pptx *.txt *.md);;All Files (*.*)",
        )
        if path_str:
            self.load_file(Path(path_str))

    def load_file(self, file_path: Path) -> None:
        safe_path = sanitize_file_path(
            file_path,
            allowed_extensions=(".pdf", ".epub", ".docx", ".xlsx", ".xlsm", ".pptx", ".txt", ".md"),
        )
        ext = safe_path.suffix.lower()
        self._book_title_lbl.setText(f"Loading {safe_path.name}...")
        cur_font = self._font_size

        def _load() -> tuple[str, str, str | None, bytes | None]:
            if ext in (".pdf", ".epub"):
                return str(safe_path), safe_path.name, None, None
            body_html = extract_office_or_text_html(safe_path)
            pdf_bytes = _render_html_to_pdf_bytes(body_html, safe_path.stem, font_size_px=cur_font)
            return str(safe_path), safe_path.name, body_html, pdf_bytes

        def _done(res: tuple[str, str, str | None, bytes | None]) -> None:
            path_s, title, body_html, pdf_bytes = res
            self._reflowable_html = body_html
            if pdf_bytes is None:
                doc = pymupdf.open(path_s)
                if getattr(doc, "is_reflowable", False):
                    doc.layout(rect=pymupdf.Rect(0, 0, 507, 754), fontsize=float(self._font_size))
                self._attach_document(path_s, title, doc)
            else:
                self._open_pdf_bytes(path_s, title, pdf_bytes)

        submit_task(_load, on_success=_done)

    def _open_pdf_bytes(self, file_key: str, title: str, pdf_bytes: bytes) -> None:
        doc = pymupdf.open(stream=pdf_bytes, filetype="pdf")
        self._attach_document(file_key, title, doc)

    def _attach_document(self, file_key: str, title: str, doc: pymupdf.Document) -> None:
        with self._doc_lock:
            if self._doc is not None:
                self._doc.close()
            self._doc = doc
            self._doc_generation += 1
        self._current_file = file_key
        self._current_title = title
        self._book_title_lbl.setText(title)
        self._page_cache.clear()
        self._highlights.clear()
        self._inks.clear()
        self._comments.clear()
        self._bookmarks.clear()
        self._highlight_undo_stack.clear()
        self._annotation_undo_stack.clear()
        self._dirty_since_load = False

        self._populate_toc(doc)

        total = max(1, len(doc))
        self._page_spin.blockSignals(True)
        self._page_spin.setMaximum(total)
        self._page_spin.setValue(1)
        self._page_spin.blockSignals(False)
        self._page_count_lbl.setText(f"/ {total}")
        self._current_page = 0

        self._load_book_state_async()
        self._render_current_page()

    def _populate_toc(self, doc: pymupdf.Document) -> None:
        self._toc_list.clear()
        try:
            toc = doc.get_toc(simple=True)
        except Exception:  # noqa: BLE001
            toc = []
        if not toc:
            empty_item = QListWidgetItem("(No Table of Contents)")
            empty_item.setFlags(Qt.ItemFlag.NoItemFlags)
            self._toc_list.addItem(empty_item)
            return
        for level, title, page_1based in toc:
            indent = "  " * max(0, int(level) - 1)
            item = QListWidgetItem(f"{indent}{title}  (p. {page_1based})")
            item.setData(Qt.ItemDataRole.UserRole, max(0, int(page_1based) - 1))
            self._toc_list.addItem(item)

    def _on_toc_item_clicked(self, item: QListWidgetItem) -> None:
        target = item.data(Qt.ItemDataRole.UserRole)
        if isinstance(target, int):
            self.go_to_page(target)

    @property
    def reading_mode(self) -> str:
        return self._reading_mode

    def set_reading_mode(self, mode: str) -> None:
        if mode not in ("Standard", "B&W", "Sepia"):
            mode = "Standard"
        self._reading_mode = mode
        if self._bw_btn is not None:
            self._bw_btn.blockSignals(True)
            self._bw_btn.setChecked(mode == "B&W")
            self._bw_btn.blockSignals(False)
        if self._sepia_btn is not None:
            self._sepia_btn.blockSignals(True)
            self._sepia_btn.setChecked(mode == "Sepia")
            self._sepia_btn.blockSignals(False)

        self._page_cache.clear()
        self._render_current_page()
        self._save_book_state_async()

    def apply_theme(self, palette: ThemePalette) -> None:
        self._last_palette = palette
        super().apply_theme(palette)
        self._refresh_swatch_styles()
        is_dark = QColor(palette.bg_primary).lightness() < 128
        if is_dark != self._night_variant:
            self._night_variant = is_dark
            self._page_cache.clear()
            self._render_current_page()

    def adjust_zoom(self, delta: float) -> None:
        self._zoom = max(0.6, min(3.0, round(self._zoom + delta, 2)))
        self._page_cache.clear()
        self._render_current_page()
        self._save_book_state_async()

    def go_to_page(self, page_idx: int) -> None:
        if self._doc is None or len(self._doc) == 0:
            return
        clamped = max(0, min(len(self._doc) - 1, page_idx))
        if clamped == self._current_page and self._canvas._pixmap is not None:
            return
        self._current_page = clamped
        self._page_spin.blockSignals(True)
        self._page_spin.setValue(clamped + 1)
        self._page_spin.blockSignals(False)
        self._render_current_page()
        self._update_bookmark_ui()
        self._save_book_state_async()

    def _render_page_qimage(
        self,
        page_idx: int,
        zoom: float,
        reading_mode: str,
        night_variant: bool,
        expected_gen: int | None = None,
    ) -> tuple[QImage, float] | None:
        render_scale = max(PDF_HIDPI_SUPERSAMPLE, float(zoom) * 2.0)
        with self._doc_lock:
            if self._doc is None or not (0 <= page_idx < len(self._doc)):
                return None
            if expected_gen is not None and self._doc_generation != expected_gen:
                return None
            page = self._doc[page_idx]
            pix = page.get_pixmap(matrix=pymupdf.Matrix(render_scale, render_scale), alpha=False)
            qimg = QImage(pix.samples, pix.width, pix.height, pix.stride, QImage.Format.Format_RGB888).copy()
        dpr = render_scale / max(0.1, float(zoom))
        return apply_reading_tint(qimg, reading_mode, night_mode=night_variant), dpr

    def _render_current_page(self) -> None:
        if self._doc is None or len(self._doc) == 0:
            return
        zoom_bucket = int(round(self._zoom * 100))
        cache_key = (self._current_page, zoom_bucket, self._reading_mode, self._night_variant)
        pixmap = self._page_cache.get(cache_key)
        if pixmap is not None:
            self._page_cache.move_to_end(cache_key)
        else:
            rendered = self._render_page_qimage(
                self._current_page, self._zoom, self._reading_mode, self._night_variant
            )
            if rendered is None:
                return
            tinted, dpr = rendered
            pixmap = QPixmap.fromImage(tinted)
            pixmap.setDevicePixelRatio(dpr)
            self._page_cache[cache_key] = pixmap
            while len(self._page_cache) > MAX_PAGE_CACHE:
                self._page_cache.popitem(last=False)

        pkey = str(self._current_page)
        self._canvas.set_page_pixmap(pixmap, self._zoom)
        self._canvas.set_annotations(
            self._highlights.get(pkey, []),
            self._inks.get(pkey, []),
            self._comments.get(pkey, []),
        )
        self._update_bookmark_ui()
        self._schedule_adjacent_prewarm(zoom_bucket)

    def _schedule_adjacent_prewarm(self, zoom_bucket: int) -> None:
        with self._doc_lock:
            if self._doc is None:
                return
            total = len(self._doc)
            gen = self._doc_generation
        zoom = self._zoom
        mode = self._reading_mode
        night = self._night_variant
        targets = [
            self._current_page + offset
            for offset in (-1, 1, -2, 2)
            if 0 <= self._current_page + offset < total
            and (self._current_page + offset, zoom_bucket, mode, night) not in self._page_cache
        ]
        if not targets:
            return

        def _prewarm() -> list[tuple[int, int, str, bool, QImage, float]]:
            rendered: list[tuple[int, int, str, bool, QImage, float]] = []
            for p_idx in targets:
                res = self._render_page_qimage(p_idx, zoom, mode, night, expected_gen=gen)
                if res is not None:
                    qimg, dpr = res
                    rendered.append((p_idx, zoom_bucket, mode, night, qimg, dpr))
            return rendered

        submit_task(_prewarm, on_success=self._on_prewarmed_pages)

    def _on_prewarmed_pages(self, items: list[tuple[int, int, str, bool, QImage, float]]) -> None:
        for p_idx, zb, mode, night, qimg, dpr in items:
            if zb != int(round(self._zoom * 100)) or mode != self._reading_mode or night != self._night_variant:
                continue
            key = (p_idx, zb, mode, night)
            if key not in self._page_cache:
                pm = QPixmap.fromImage(qimg)
                pm.setDevicePixelRatio(dpr)
                self._page_cache[key] = pm
                while len(self._page_cache) > MAX_PAGE_CACHE:
                    self._page_cache.popitem(last=False)

    # Annotations & Undo
    def _on_highlight_added(self, item: dict[str, Any]) -> None:
        pkey = str(self._current_page)
        self._highlights.setdefault(pkey, []).append(item)
        self._highlight_undo_stack.append((pkey, item))
        self._render_current_page()
        self._save_book_state_async()

    def _on_ink_stroke_added(self, stroke: dict[str, Any]) -> None:
        pkey = str(self._current_page)
        self._inks.setdefault(pkey, []).append(stroke)
        self._annotation_undo_stack.append(("ink", pkey, stroke))
        self._render_current_page()
        self._save_book_state_async()

    def _on_comment_requested(self, px: float, py: float) -> None:
        text, ok = QInputDialog.getText(self, "Add Page Note", "Comment:")
        if not ok or not text.strip():
            return
        pkey = str(self._current_page)
        note = {"x": px, "y": py, "text": text.strip()}
        self._comments.setdefault(pkey, []).append(note)
        self._annotation_undo_stack.append(("comment", pkey, note))
        self._render_current_page()
        self._save_book_state_async()

    def _on_comment_clicked(self, comment_idx: int) -> None:
        pkey = str(self._current_page)
        notes = self._comments.get(pkey, [])
        if not (0 <= comment_idx < len(notes)):
            return
        dlg = QDialog(self)
        dlg.setWindowTitle(f"Page {self._current_page + 1} Note")
        dlg.setMinimumWidth(360)
        dl = QVBoxLayout(dlg)
        editor = QTextEdit()
        editor.setPlainText(str(notes[comment_idx].get("text", "")))
        editor.setMaximumHeight(140)
        dl.addWidget(editor)

        btn_row = QHBoxLayout()
        del_btn = QPushButton("Delete Comment")
        del_btn.setProperty("danger", True)
        attach_themed_icon(del_btn, "delete", role="danger")
        cancel_btn = QPushButton("Cancel")
        save_btn = QPushButton("Save")
        save_btn.setObjectName("AccentButton")
        attach_themed_icon(save_btn, "save", role="accent_text")
        btn_row.addWidget(del_btn)
        btn_row.addStretch(1)
        btn_row.addWidget(cancel_btn)
        btn_row.addWidget(save_btn)
        dl.addLayout(btn_row)

        def _do_save() -> None:
            self.edit_comment(self._current_page, comment_idx, editor.toPlainText().strip())
            dlg.accept()

        def _do_delete() -> None:
            self.delete_comment(self._current_page, comment_idx)
            dlg.accept()

        save_btn.clicked.connect(_do_save)
        del_btn.clicked.connect(_do_delete)
        cancel_btn.clicked.connect(dlg.reject)
        dlg.exec()

    def edit_comment(self, page_idx: int, comment_idx: int, new_text: str) -> None:
        pkey = str(page_idx)
        notes = self._comments.get(pkey, [])
        if 0 <= comment_idx < len(notes) and new_text.strip():
            notes[comment_idx]["text"] = new_text.strip()
            self._render_current_page()
            self._save_book_state_async()

    def delete_comment(self, page_idx: int, comment_idx: int) -> None:
        pkey = str(page_idx)
        notes = self._comments.get(pkey, [])
        if 0 <= comment_idx < len(notes):
            notes.pop(comment_idx)
            self._render_current_page()
            self._save_book_state_async()

    def _on_erase_requested(self, px: float, py: float) -> None:
        pkey = str(self._current_page)
        changed = False
        hls = self._highlights.get(pkey, [])
        kept_hls = [h for h in hls if not (h["rect"][0] <= px <= h["rect"][2] and h["rect"][1] <= py <= h["rect"][3])]
        if len(kept_hls) != len(hls):
            self._highlights[pkey] = kept_hls
            changed = True

        inks = self._inks.get(pkey, [])
        kept_inks = [
            s for s in inks
            if not any(abs(pt[0] - px) <= 10 and abs(pt[1] - py) <= 10 for pt in s.get("points", []))
        ]
        if len(kept_inks) != len(inks):
            self._inks[pkey] = kept_inks
            changed = True

        comments = self._comments.get(pkey, [])
        kept_comments = [c for c in comments if abs(c["x"] - px) > 14 or abs(c["y"] - py) > 14]
        if len(kept_comments) != len(comments):
            self._comments[pkey] = kept_comments
            changed = True

        if changed:
            self._render_current_page()
            self._save_book_state_async()

    def undo_last_highlight(self) -> None:
        while self._highlight_undo_stack:
            pkey, target = self._highlight_undo_stack.pop()
            bucket = self._highlights.get(pkey, [])
            if target in bucket:
                bucket.remove(target)
                self._render_current_page()
                self._save_book_state_async()
                return

    def undo_last_annotation(self) -> None:
        while self._annotation_undo_stack:
            kind, pkey, target = self._annotation_undo_stack.pop()
            bucket = self._inks.get(pkey, []) if kind == "ink" else self._comments.get(pkey, [])
            if target in bucket:
                bucket.remove(target)
                self._render_current_page()
                self._save_book_state_async()
                return

    # Bookmarks
    def toggle_bookmark(self) -> None:
        if self._current_page in self._bookmarks:
            self._bookmarks.remove(self._current_page)
        else:
            self._bookmarks.append(self._current_page)
            self._bookmarks.sort()
        self._update_bookmark_ui()
        self._save_book_state_async()

    def _update_bookmark_ui(self) -> None:
        is_bm = self._current_page in self._bookmarks
        self._bookmark_btn.blockSignals(True)
        self._bookmark_btn.setChecked(is_bm)
        self._bookmark_btn.setText("★ Bookmarked" if is_bm else "☆ Bookmark")
        self._bookmark_btn.blockSignals(False)
        self._bookmark_combo.blockSignals(True)
        self._bookmark_combo.clear()
        self._bookmark_combo.addItem(f"Bookmarks ({len(self._bookmarks)})", userData=-1)
        for p_idx in self._bookmarks:
            self._bookmark_combo.addItem(f"Page {p_idx + 1}", userData=p_idx)
        self._bookmark_combo.blockSignals(False)

    def _jump_to_selected_bookmark(self, idx: int) -> None:
        p_idx = self._bookmark_combo.itemData(idx)
        if isinstance(p_idx, int) and p_idx >= 0:
            self.go_to_page(p_idx)

    # Export Annotated PDF
    def prompt_export_annotated_pdf(self) -> None:
        default_name = f"{Path(self._current_title).stem}_annotated.pdf"
        out_path, _ = QFileDialog.getSaveFileName(
            self,
            "Export Annotated Copy",
            default_name,
            "PDF Files (*.pdf)",
        )
        if out_path:
            self.export_annotated_pdf(Path(out_path))

    def export_annotated_pdf(self, dest_path: Path) -> Path:
        if self._doc is None:
            raise RuntimeError("No document loaded")
        safe_dest = sanitize_file_path(dest_path, allowed_extensions=(".pdf",))
        out_doc = pymupdf.open()
        out_doc.insert_pdf(self._doc)

        for pkey, hls in self._highlights.items():
            p_idx = int(pkey)
            if 0 <= p_idx < len(out_doc):
                page = out_doc[p_idx]
                for hl in hls:
                    rect = pymupdf.Rect(*hl["rect"])
                    annot = page.add_highlight_annot(rect)
                    annot.set_colors(stroke=_hex_to_rgb_tuple(hl["color"]))
                    annot.update(opacity=0.45)

        for pkey, strokes in self._inks.items():
            p_idx = int(pkey)
            if 0 <= p_idx < len(out_doc):
                page = out_doc[p_idx]
                for stroke in strokes:
                    pts = [tuple(pt) for pt in stroke.get("points", [])]
                    if len(pts) < 2:
                        continue
                    annot = page.add_ink_annot([pts])
                    annot.set_colors(stroke=_hex_to_rgb_tuple(stroke["color"]))
                    annot.set_border(width=max(1, int(stroke.get("width", 2))))
                    annot.update(opacity=0.65 if stroke.get("tool") == "Pencil" else 1.0)

        for pkey, notes in self._comments.items():
            p_idx = int(pkey)
            if 0 <= p_idx < len(out_doc):
                page = out_doc[p_idx]
                for note in notes:
                    annot = page.add_text_annot((note["x"], note["y"]), note["text"])
                    annot.update()

        safe_dest.parent.mkdir(parents=True, exist_ok=True)
        out_doc.save(str(safe_dest), deflate=True, garbage=3)
        out_doc.close()
        return safe_dest

    # 120K Dictionary Lookup
    def _on_page_word_double_clicked(self, px: float, py: float) -> None:
        if self._doc is None or not (0 <= self._current_page < len(self._doc)):
            return
        words = self._doc[self._current_page].get_text("words")
        hit_word = ""
        for x0, y0, x1, y1, w_text, *_rest in words:
            if x0 - 2 <= px <= x1 + 2 and y0 - 2 <= py <= y1 + 2:
                hit_word = str(w_text)
                break
        if hit_word:
            self.lookup_word(hit_word)

    def lookup_word(self, raw_word: str) -> None:
        clean = self.dictionary.normalize_word(raw_word)
        if not clean:
            return
        # Fast offline check first (<1ms); silent online fallback runs on QThreadPool if missing
        offline = self.dictionary.lookup_offline(clean)
        if offline is not None:
            self._dict_card.show_result(offline)
            return

        def _online() -> dict[str, str] | None:
            return self.dictionary.lookup_online(clean)

        submit_task(
            _online,
            on_success=lambda res: self._dict_card.show_result(res) if res else self._dict_card.show_not_found(clean),
            on_error=lambda _e: self._dict_card.show_not_found(clean),
        )

    # Persistence
    def _load_book_state_async(self) -> None:
        file_key = self._current_file

        def _query() -> dict[str, Any] | None:
            return self.db.query_one(
                """
                SELECT current_page, zoom, reading_mode, font_size, annotations_json, bookmarks_json
                FROM ebook_progress WHERE file_path = ?
                """,
                (file_key,),
            )

        def _apply(row: dict[str, Any] | None) -> None:
            if not row or file_key != self._current_file or self._dirty_since_load:
                return
            try:
                ann = json.loads(row.get("annotations_json") or "{}")
                self._highlights = ann.get("highlights", {})
                self._inks = ann.get("inks", {})
                self._comments = ann.get("comments", {})
                self._bookmarks = [int(p) for p in json.loads(row.get("bookmarks_json") or "[]")]
            except json.JSONDecodeError:
                pass
            self._zoom = float(row.get("zoom") or 1.25)
            self._reading_mode = str(row.get("reading_mode") or self._reading_mode)
            saved_fs = int(row.get("font_size") or DEFAULT_FONT_SIZE_PX)
            self._font_size = max(MIN_FONT_SIZE_PX, min(MAX_FONT_SIZE_PX, saved_fs))
            self._font_size_lbl.setText(f"{self._font_size}px")
            self.go_to_page(int(row.get("current_page") or 0))
            self._render_current_page()

        submit_task(_query, on_success=_apply)

    def _build_state_params(self) -> tuple[Any, ...]:
        return (
            self._current_file,
            self._current_title,
            self._current_page,
            self._zoom,
            self._reading_mode,
            self._font_size,
            json.dumps(
                {
                    "highlights": self._highlights,
                    "inks": self._inks,
                    "comments": self._comments,
                }
            ),
            json.dumps(self._bookmarks),
            datetime.now(timezone.utc).isoformat(),
        )

    def _write_book_state(self, seq: int, params: tuple[Any, ...]) -> None:
        with self._save_lock:
            if seq < self._latest_written_seq:
                return
            self.db.execute(
                """
                INSERT INTO ebook_progress (file_path, title, scroll_pos, current_page, zoom, reading_mode, font_size, annotations_json, bookmarks_json, updated_at)
                VALUES (?, ?, 0, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(file_path) DO UPDATE SET
                    title = excluded.title,
                    current_page = excluded.current_page,
                    zoom = excluded.zoom,
                    reading_mode = excluded.reading_mode,
                    font_size = excluded.font_size,
                    annotations_json = excluded.annotations_json,
                    bookmarks_json = excluded.bookmarks_json,
                    updated_at = excluded.updated_at
                """,
                params,
            )
            self._latest_written_seq = seq

    def _save_book_state_async(self) -> None:
        self._dirty_since_load = True
        with self._save_lock:
            self._save_seq += 1
            seq = self._save_seq
        params = self._build_state_params()
        submit_task(self._write_book_state, seq, params)

    def _save_book_state_sync(self) -> None:
        if not self._dirty_since_load:
            return
        with self._save_lock:
            self._save_seq += 1
            seq = self._save_seq
        params = self._build_state_params()
        self._write_book_state(seq, params)

    def shutdown(self) -> None:
        self._save_book_state_sync()
        if self._doc is not None:
            self._doc.close()
            self._doc = None
