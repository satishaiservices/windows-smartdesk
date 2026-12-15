"""Notes & Checklists module with 200ms auto-save, exact resume, ink sketches, sync, and export."""

from __future__ import annotations

import base64
import json
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import certifi
import docx
from docx.shared import Inches
import pymupdf
import requests
from PySide6.QtCore import QEvent, QPointF, QSize, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QFont, QImage, QMouseEvent, QPainter, QPaintEvent, QPen, QTextCursor
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QFileDialog,
    QFormLayout,
    QFrame,
    QHBoxLayout,
    QInputDialog,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMenu,
    QMessageBox,
    QPushButton,
    QSizePolicy,
    QSplitter,
    QStackedWidget,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)

from core.database import DatabaseManager
from core.security import (
    create_secure_ssl_context,
    decrypt_note_content,
    encrypt_note_content,
    enforce_https_url,
    is_encrypted_note,
    sanitize_file_path,
)
from core.theme_manager import DEFAULT_THEME_NAME, THEMES, ThemePalette, attach_themed_icon, recolor_widget_icons
from core.workers import submit_task
from modules.base import BaseModuleScreen


PAGE_COLORS: dict[str, tuple[str, str]] = {
    "Warm Cream": ("#FFFDF7", "#2D1D12"),
    "Pure White": ("#FFFFFF", "#1A1A1A"),
    "Soft Sepia": ("#F4ECD8", "#3B2F2F"),
    "Mint Paper": ("#EEF9F1", "#173322"),
    "Sky Tint": ("#EEF6FC", "#132B3D"),
    "Dark Charcoal": ("#1F242B", "#ECEFF4"),
}

INK_SWATCHES: list[tuple[str, str]] = [
    ("Ink", "#1F2937"),
    ("Crimson", "#DC2626"),
    ("Cobalt", "#2563EB"),
    ("Emerald", "#059669"),
    ("Amber", "#D97706"),
    ("Yellow HL", "#FACC15"),
]

PRIORITIES: tuple[str, ...] = ("High", "Medium", "Low")


class NoteInkCanvas(QWidget):
    """Freehand Pen, Pencil, Highlighter, and Eraser canvas with Undo/Redo attached to a note."""

    strokes_changed = Signal()

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setMinimumHeight(140)
        self._bg_hex = "#FFFDF7"
        self._tool = "Pen"  # "Pen" | "Pencil" | "Highlighter" | "Eraser"
        self._color_hex = "#1F2937"
        self._strokes: list[dict[str, Any]] = []
        self._redo_stack: list[dict[str, Any]] = []
        self._active_pts: list[tuple[float, float]] = []
        self._drawing = False

    def set_page_bg(self, bg_hex: str) -> None:
        self._bg_hex = bg_hex
        self.update()

    def set_tool(self, tool: str) -> None:
        self._tool = tool

    def set_color(self, color_hex: str) -> None:
        self._color_hex = color_hex

    def set_strokes(self, strokes: list[dict[str, Any]]) -> None:
        self._strokes = list(strokes)
        self._redo_stack.clear()
        self.update()

    def get_strokes(self) -> list[dict[str, Any]]:
        return list(self._strokes)

    def undo(self) -> None:
        if self._strokes:
            self._redo_stack.append(self._strokes.pop())
            self.update()
            self.strokes_changed.emit()

    def redo(self) -> None:
        if self._redo_stack:
            self._strokes.append(self._redo_stack.pop())
            self.update()
            self.strokes_changed.emit()

    def _erase_near(self, x: float, y: float) -> None:
        kept = [
            s for s in self._strokes
            if not any(abs(pt[0] - x) <= 12 and abs(pt[1] - y) <= 12 for pt in s.get("points", []))
        ]
        if len(kept) != len(self._strokes):
            self._strokes = kept
            self.update()
            self.strokes_changed.emit()

    def mousePressEvent(self, event: QMouseEvent) -> None:
        if event.button() != Qt.MouseButton.LeftButton:
            return
        pt = event.position()
        if self._tool == "Eraser":
            self._drawing = True
            self._erase_near(pt.x(), pt.y())
            return
        self._drawing = True
        self._active_pts = [(float(pt.x()), float(pt.y()))]
        self.update()

    def mouseMoveEvent(self, event: QMouseEvent) -> None:
        if not self._drawing:
            return
        pt = event.position()
        if self._tool == "Eraser":
            self._erase_near(pt.x(), pt.y())
            return
        self._active_pts.append((float(pt.x()), float(pt.y())))
        self.update()

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:
        if not self._drawing or event.button() != Qt.MouseButton.LeftButton:
            return
        self._drawing = False
        if self._tool != "Eraser" and len(self._active_pts) >= 2:
            width = 12 if self._tool == "Highlighter" else (2 if self._tool == "Pencil" else 3)
            self._strokes.append(
                {
                    "tool": self._tool,
                    "color": self._color_hex,
                    "width": width,
                    "points": list(self._active_pts),
                }
            )
            self._redo_stack.clear()
            self.strokes_changed.emit()
        self._active_pts.clear()
        self.update()

    def _paint_strokes(self, painter: QPainter, strokes: list[dict[str, Any]]) -> None:
        for s in strokes:
            pts = s.get("points", [])
            if len(pts) < 2:
                continue
            col = QColor(s.get("color", "#1F2937"))
            tool = s.get("tool", "Pen")
            if tool == "Highlighter":
                col.setAlpha(95)
            elif tool == "Pencil":
                col.setAlpha(170)
            pen = QPen(
                col,
                float(s.get("width", 3)),
                Qt.PenStyle.SolidLine,
                Qt.PenCapStyle.RoundCap,
                Qt.PenJoinStyle.RoundJoin,
            )
            painter.setPen(pen)
            for i in range(len(pts) - 1):
                painter.drawLine(QPointF(*pts[i]), QPointF(*pts[i + 1]))

    def paintEvent(self, _event: QPaintEvent) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setPen(QPen(QColor("#CBD5E1"), 1))
        p.setBrush(QColor(self._bg_hex))
        p.drawRoundedRect(self.rect().adjusted(0, 0, -1, -1), 8, 8)
        self._paint_strokes(p, self._strokes)
        if self._drawing and len(self._active_pts) >= 2:
            self._paint_strokes(
                p,
                [
                    {
                        "tool": self._tool,
                        "color": self._color_hex,
                        "width": 12 if self._tool == "Highlighter" else 3,
                        "points": self._active_pts,
                    }
                ],
            )

    def render_to_png_bytes(self) -> bytes | None:
        if not self._strokes:
            return None
        w = max(480, self.width())
        h = max(180, self.height())
        img = QImage(w, h, QImage.Format.Format_RGBA8888)
        img.fill(QColor(self._bg_hex))
        p = QPainter(img)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        self._paint_strokes(p, self._strokes)
        p.end()

        tmp = tempfile.NamedTemporaryFile(suffix=".png", delete=False)
        tmp_path = Path(tmp.name)
        tmp.close()
        try:
            img.save(str(tmp_path), "PNG")
            return tmp_path.read_bytes()
        finally:
            tmp_path.unlink(missing_ok=True)


def export_note_to_txt(note: dict[str, Any], dest_path: Path) -> Path:
    safe_dest = sanitize_file_path(dest_path, allowed_extensions=(".txt",))
    lines = [str(note.get("title") or "Untitled Note"), "=" * 40]
    if note.get("note_type") == "Checklist":
        for item in note.get("checklist", []):
            mark = "x" if item.get("done") else " "
            prio = item.get("priority", "Medium")
            lines.append(f"[{mark}] ({prio}) {item.get('text', '')}")
    else:
        lines.append(str(note.get("content") or ""))
    safe_dest.parent.mkdir(parents=True, exist_ok=True)
    safe_dest.write_text("\n".join(lines), encoding="utf-8")
    return safe_dest


def export_note_to_docx(
    note: dict[str, Any],
    dest_path: Path,
    ink_png_bytes: bytes | None = None,
) -> Path:
    safe_dest = sanitize_file_path(dest_path, allowed_extensions=(".docx",))
    document = docx.Document()
    document.add_heading(str(note.get("title") or "Untitled Note"), level=1)
    if note.get("note_type") == "Checklist":
        for item in note.get("checklist", []):
            mark = "☑" if item.get("done") else "☐"
            prio = item.get("priority", "Medium")
            document.add_paragraph(f"{mark} [{prio}] {item.get('text', '')}")
    else:
        for para in str(note.get("content") or "").splitlines():
            document.add_paragraph(para)

    if ink_png_bytes:
        document.add_heading("Attached Ink Sketch", level=2)
        tmp = tempfile.NamedTemporaryFile(suffix=".png", delete=False)
        tmp_path = Path(tmp.name)
        tmp.close()
        try:
            tmp_path.write_bytes(ink_png_bytes)
            document.add_picture(str(tmp_path), width=Inches(5.5))
        finally:
            tmp_path.unlink(missing_ok=True)

    safe_dest.parent.mkdir(parents=True, exist_ok=True)
    document.save(str(safe_dest))
    return safe_dest


def export_note_to_pdf(
    note: dict[str, Any],
    dest_path: Path,
    ink_png_bytes: bytes | None = None,
) -> Path:
    safe_dest = sanitize_file_path(dest_path, allowed_extensions=(".pdf",))
    doc = pymupdf.open()
    page = doc.new_page()
    y = 54.0
    title = str(note.get("title") or "Untitled Note")
    page.insert_text((48, y), title, fontsize=18)
    y += 28.0

    if note.get("note_type") == "Checklist":
        lines = [
            f"[{'x' if it.get('done') else ' '}] ({it.get('priority', 'Medium')}) {it.get('text', '')}"
            for it in note.get("checklist", [])
        ]
    else:
        lines = str(note.get("content") or "").splitlines()

    for line in lines:
        if y > 760:
            page = doc.new_page()
            y = 54.0
        page.insert_text((48, y), line, fontsize=11)
        y += 16.0

    if ink_png_bytes:
        if y > 560:
            page = doc.new_page()
            y = 54.0
        page.insert_image(pymupdf.Rect(48, y + 10, 540, y + 200), stream=ink_png_bytes)

    safe_dest.parent.mkdir(parents=True, exist_ok=True)
    doc.save(str(safe_dest), deflate=True)
    doc.close()
    return safe_dest


def sync_notes_remote(
    notes_payload: list[dict[str, Any]],
    provider: str,
    endpoint_or_gist_id: str,
    token_or_user: str,
    password: str = "",
) -> str:
    """Sync serialized notes to GitHub Gist or WebDAV endpoint in background thread."""
    body_text = json.dumps(
        {"synced_at": datetime.now(timezone.utc).isoformat(), "notes": notes_payload},
        indent=2,
    )

    if provider == "GitHub Gist":
        gist_id = endpoint_or_gist_id.strip()
        token = token_or_user.strip()
        if not token:
            raise ValueError("GitHub Gist token is required")
        payload = {
            "description": "SmartDesk Notes Sync",
            "public": False,
            "files": {"smartdesk_notes.json": {"content": body_text}},
        }
        raw_url = f"https://api.github.com/gists/{gist_id}" if gist_id else "https://api.github.com/gists"
        url = enforce_https_url(raw_url)
        headers = {
            "Authorization": f"Bearer {token}",
            "Accept": "application/vnd.github+json",
            "User-Agent": "SmartDesk-Notes/1.0",
        }
        resp = (
            requests.patch(url, json=payload, headers=headers, verify=certifi.where(), timeout=8)
            if gist_id
            else requests.post(url, json=payload, headers=headers, verify=certifi.where(), timeout=8)
        )
        resp.raise_for_status()
        res = resp.json()
        return f"Synced to Gist {res.get('id', gist_id)}"

    # Custom WebDAV PUT endpoint
    dav_url = enforce_https_url(endpoint_or_gist_id.strip())
    headers = {"Content-Type": "application/json", "User-Agent": "SmartDesk-Notes/1.0"}
    if token_or_user:
        creds = base64.b64encode(f"{token_or_user}:{password}".encode("utf-8")).decode("ascii")
        headers["Authorization"] = f"Basic {creds}"
    resp = requests.put(
        dav_url,
        data=body_text.encode("utf-8"),
        headers=headers,
        verify=certifi.where(),
        timeout=8,
    )
    resp.raise_for_status()
    return f"WebDAV Sync HTTP {resp.status_code}"


def pull_notes_remote(
    provider: str,
    endpoint_or_gist_id: str,
    token_or_user: str = "",
    password: str = "",
) -> list[dict[str, Any]]:
    """Pull serialized notes from a GitHub Gist or WebDAV endpoint with certifi TLS."""
    target = endpoint_or_gist_id.strip()
    if provider == "GitHub Gist":
        if not target:
            raise ValueError("GitHub Gist ID is required to pull remote notes")
        url = enforce_https_url(f"https://api.github.com/gists/{target}")
        headers = {
            "Accept": "application/vnd.github+json",
            "User-Agent": "SmartDesk-Notes/1.0",
        }
        if token_or_user.strip():
            headers["Authorization"] = f"Bearer {token_or_user.strip()}"
        resp = requests.get(url, headers=headers, verify=certifi.where(), timeout=8)
        resp.raise_for_status()
        gist_data = resp.json()
        file_obj = (gist_data.get("files") or {}).get("smartdesk_notes.json")
        if not isinstance(file_obj, dict) or "content" not in file_obj:
            raise ValueError("Remote Gist does not contain smartdesk_notes.json")
        raw_payload = json.loads(file_obj["content"])
    else:
        if not target:
            raise ValueError("WebDAV URL is required to pull remote notes")
        url = enforce_https_url(target)
        headers = {"Accept": "application/json", "User-Agent": "SmartDesk-Notes/1.0"}
        if token_or_user:
            creds = base64.b64encode(f"{token_or_user}:{password}".encode("utf-8")).decode("ascii")
            headers["Authorization"] = f"Basic {creds}"
        resp = requests.get(url, headers=headers, verify=certifi.where(), timeout=8)
        resp.raise_for_status()
        raw_payload = resp.json()

    notes = raw_payload.get("notes") if isinstance(raw_payload, dict) else raw_payload
    if not isinstance(notes, list):
        raise ValueError("Remote sync payload does not contain a valid notes list")
    return [dict(n) for n in notes if isinstance(n, dict)]


class _ChecklistRowWidget(QWidget):
    """Interactive checklist row supporting check toggle, responsive inline edit, and delete."""

    def __init__(
        self,
        index: int,
        text: str,
        priority: str,
        done: bool,
        on_toggle: Any,
        on_edit: Any,
        on_delete: Any,
        on_select: Any,
        palette: ThemePalette | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._index = index
        self._on_edit = on_edit
        self._on_select = on_select
        self._orig_text = text
        self._palette = palette or THEMES[DEFAULT_THEME_NAME].day

        outer = QVBoxLayout(self)
        outer.setContentsMargins(4, 3, 4, 3)
        outer.setSpacing(0)

        self.stack = QStackedWidget()
        outer.addWidget(self.stack)

        # Page 0: View mode with checkbox, priority badge, label, Edit button, Delete button
        view_page = QWidget()
        view_l = QHBoxLayout(view_page)
        view_l.setContentsMargins(4, 2, 4, 2)
        view_l.setSpacing(8)

        self.checkbox = QCheckBox()
        self.checkbox.setChecked(done)
        self.checkbox.toggled.connect(lambda checked: on_toggle(self._index, checked))
        view_l.addWidget(self.checkbox)

        self.prio_lbl = QLabel(f"[{priority}]")
        self.prio_lbl.setObjectName("MutedLabel")
        view_l.addWidget(self.prio_lbl)

        self.text_lbl = QLabel(text)
        lbl_font = QFont("Segoe UI")
        lbl_font.setPointSizeF(10.5)
        lbl_font.setStyleStrategy(QFont.StyleStrategy.PreferAntialias)
        lbl_font.setStrikeOut(done)
        self.text_lbl.setFont(lbl_font)
        self.text_lbl.setWordWrap(False)
        self.text_lbl.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        view_l.addWidget(self.text_lbl, 1)

        self.edit_btn = QPushButton("Edit")
        self.edit_btn.setObjectName("ChecklistRowEditBtn")
        self.edit_btn.setMinimumWidth(68)
        self.edit_btn.setFixedHeight(28)
        self.edit_btn.setToolTip("Edit checklist item inline")
        self.edit_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        attach_themed_icon(self.edit_btn, "edit", size=14, palette=self._palette)
        self.edit_btn.clicked.connect(self.begin_inline_edit)
        view_l.addWidget(self.edit_btn)

        self.del_btn = QPushButton("Delete")
        self.del_btn.setObjectName("DangerButton")
        self.del_btn.setProperty("danger", True)
        self.del_btn.setMinimumWidth(78)
        self.del_btn.setFixedHeight(28)
        self.del_btn.setToolTip("Delete checklist item")
        self.del_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        attach_themed_icon(self.del_btn, "delete", role="danger", size=14, palette=self._palette)
        self.del_btn.clicked.connect(lambda _c=False: on_delete(self._index))
        view_l.addWidget(self.del_btn)

        # Page 1: Responsive full-width inline editor + Save / Cancel
        edit_page = QWidget()
        edit_l = QHBoxLayout(edit_page)
        edit_l.setContentsMargins(4, 2, 4, 2)
        edit_l.setSpacing(6)

        self.inline_edit = QLineEdit(text)
        self.inline_edit.setObjectName("ChecklistInlineEdit")
        self.inline_edit.setMinimumHeight(32)
        self.inline_edit.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        edit_font = QFont("Segoe UI")
        edit_font.setPointSizeF(10.5)
        edit_font.setStyleStrategy(QFont.StyleStrategy.PreferAntialias)
        self.inline_edit.setFont(edit_font)
        self.inline_edit.returnPressed.connect(self.commit_inline_edit)
        self.inline_edit.installEventFilter(self)
        edit_l.addWidget(self.inline_edit, 1)

        self.save_edit_btn = QPushButton("Save")
        self.save_edit_btn.setObjectName("AccentButton")
        self.save_edit_btn.setMinimumWidth(68)
        self.save_edit_btn.setFixedHeight(30)
        self.save_edit_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        attach_themed_icon(self.save_edit_btn, "save", role="accent_text", size=14, palette=self._palette)
        self.save_edit_btn.clicked.connect(self.commit_inline_edit)
        edit_l.addWidget(self.save_edit_btn)

        self.cancel_edit_btn = QPushButton("Cancel")
        self.cancel_edit_btn.setObjectName("ChecklistCancelEditBtn")
        self.cancel_edit_btn.setMinimumWidth(72)
        self.cancel_edit_btn.setFixedHeight(30)
        self.cancel_edit_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        attach_themed_icon(self.cancel_edit_btn, "close", size=14, palette=self._palette)
        self.cancel_edit_btn.clicked.connect(self.cancel_inline_edit)
        edit_l.addWidget(self.cancel_edit_btn)

        self.stack.addWidget(view_page)
        self.stack.addWidget(edit_page)
        self.stack.setCurrentIndex(0)
        self.apply_theme(self._palette)

    def apply_theme(self, pal: ThemePalette) -> None:
        self._palette = pal
        self.edit_btn.setStyleSheet(
            f"QPushButton {{ background-color: {pal.button_bg}; color: {pal.text_primary}; "
            f"border: 1px solid {pal.border}; border-radius: 6px; padding: 4px 10px; font-weight: 600; }}"
            f"QPushButton:hover {{ background-color: {pal.card_hover}; border-color: {pal.border_hover}; }}"
        )
        self.del_btn.setStyleSheet(
            f"QPushButton {{ background-color: {pal.button_bg}; color: {pal.danger}; "
            f"border: 1.5px solid {pal.danger}; border-radius: 6px; padding: 4px 10px; font-weight: 700; }}"
            f"QPushButton:hover {{ background-color: {pal.danger}; color: #FFFFFF; border-color: {pal.danger}; }}"
        )
        self.inline_edit.setStyleSheet(
            f"QLineEdit {{ background-color: {pal.input_bg}; color: {pal.text_primary}; "
            f"border: 1.5px solid {pal.accent}; border-radius: 6px; padding: 4px 8px; "
            f'font-family: "Segoe UI", sans-serif; font-size: 10.5pt; }}'
        )
        self.save_edit_btn.setStyleSheet(
            f"QPushButton {{ background-color: {pal.accent}; color: {pal.accent_text}; "
            f"border: 1px solid {pal.accent}; border-radius: 6px; padding: 4px 10px; font-weight: 700; }}"
            f"QPushButton:hover {{ background-color: {pal.accent_hover}; border-color: {pal.accent_hover}; }}"
        )
        self.cancel_edit_btn.setStyleSheet(
            f"QPushButton {{ background-color: {pal.button_bg}; color: {pal.text_primary}; "
            f"border: 1px solid {pal.border}; border-radius: 6px; padding: 4px 10px; font-weight: 600; }}"
            f"QPushButton:hover {{ background-color: {pal.card_hover}; border-color: {pal.border_hover}; }}"
        )
        recolor_widget_icons(self, pal)

    def eventFilter(self, obj: Any, event: Any) -> bool:
        if obj is self.inline_edit and event.type() == QEvent.Type.KeyPress:
            if event.key() == Qt.Key.Key_Escape:
                self.cancel_inline_edit()
                return True
        return super().eventFilter(obj, event)

    def begin_inline_edit(self) -> None:
        self._on_select(self._index)
        self.inline_edit.setText(self._orig_text)
        self.stack.setCurrentIndex(1)
        self.inline_edit.setFocus()
        self.inline_edit.selectAll()

    def cancel_inline_edit(self) -> None:
        self.inline_edit.setText(self._orig_text)
        self.stack.setCurrentIndex(0)

    def commit_inline_edit(self) -> None:
        if self.stack.currentIndex() != 1:
            return
        self.stack.setCurrentIndex(0)
        new_text = self.inline_edit.text().strip()
        if new_text and new_text != self._orig_text:
            self._orig_text = new_text
            self.text_lbl.setText(new_text)
            self._on_edit(self._index, new_text)

    def mousePressEvent(self, event: Any) -> None:
        self._on_select(self._index)
        super().mousePressEvent(event)

    def mouseDoubleClickEvent(self, event: Any) -> None:
        self.begin_inline_edit()
        event.accept()


class NotesChecklistsModule(BaseModuleScreen):
    """Notes & Checklists with 200ms auto-save, exact resume, ink markup, sync, and export."""

    module_id = "notes"
    title = "Notes & Checklists"
    subtitle = "Instant auto-save notes, interactive checklists, ink sketches & DOCX/PDF export"
    icon_name = "notes"

    def __init__(self, db: DatabaseManager, parent: QWidget | None = None) -> None:
        super().__init__(db, parent)
        self._current_note_id: int | None = None
        self._current_note_type = "Text Note"
        self._current_page_color = "Warm Cream"
        self._checklist_items: list[dict[str, Any]] = []
        self._all_notes_rows: list[dict[str, Any]] = []
        self._suppress_dirty = False
        self._is_syncing = False
        self._locked_ciphertext: str | None = None
        self._pending_pull_notes: list[dict[str, Any]] | None = None
        self._last_palette: ThemePalette = THEMES[DEFAULT_THEME_NAME].day

        # 200ms debounced auto-save
        self._autosave_timer = QTimer(self)
        self._autosave_timer.setSingleShot(True)
        self._autosave_timer.setInterval(180)
        self._autosave_timer.timeout.connect(self.flush_current_note_async)

        self._build_ui()
        self._load_sync_settings()
        self._load_notes_async()

    def create_action_controls(self) -> list[QWidget]:
        new_btn = QPushButton("New Note")
        new_btn.setObjectName("AccentButton")
        attach_themed_icon(new_btn, "plus", role="accent_text")
        new_btn.clicked.connect(self.create_new_note)

        self._lock_btn = QPushButton("Lock")
        self._lock_btn.setObjectName("NotesLockBtn")
        self._lock_btn.clicked.connect(self._prompt_toggle_lock)

        export_btn = QPushButton("Export")
        attach_themed_icon(export_btn, "export")
        export_menu = QMenu(export_btn)
        export_menu.addAction("Plain Text (.txt)", lambda: self.prompt_export("txt"))
        export_menu.addAction("Microsoft Word (.docx)", lambda: self.prompt_export("docx"))
        export_menu.addAction("PDF Document (.pdf)", lambda: self.prompt_export("pdf"))
        export_btn.setMenu(export_menu)

        sync_drawer_btn = QPushButton("Online Sync")
        sync_drawer_btn.setCheckable(True)
        sync_drawer_btn.clicked.connect(lambda checked: self._sync_drawer.setVisible(checked))
        return [new_btn, self._lock_btn, export_btn, sync_drawer_btn]

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(16, 12, 16, 12)
        root.setSpacing(10)

        # Optional Online Sync Settings Drawer (collapsed by default)
        self._sync_drawer = QFrame()
        self._sync_drawer.setObjectName("PanelSurface")
        self._sync_drawer.setVisible(False)
        sd_layout = QFormLayout(self._sync_drawer)
        sd_layout.setContentsMargins(14, 10, 14, 10)

        self._sync_provider = QComboBox()
        self._sync_provider.addItems(["GitHub Gist", "WebDAV"])
        self._sync_endpoint = QLineEdit()
        self._sync_endpoint.setPlaceholderText("Gist ID (leave blank to create) or WebDAV URL")
        self._sync_token = QLineEdit()
        self._sync_token.setEchoMode(QLineEdit.EchoMode.Password)
        self._sync_token.setPlaceholderText("GitHub Token or WebDAV Username")
        self._sync_password = QLineEdit()
        self._sync_password.setEchoMode(QLineEdit.EchoMode.Password)
        self._sync_password.setPlaceholderText("WebDAV Password (optional for GitHub Gist)")

        sync_btn_row = QHBoxLayout()
        save_sync_btn = QPushButton("Save & Sync Now")
        save_sync_btn.setObjectName("AccentButton")
        attach_themed_icon(save_sync_btn, "save", role="accent_text")
        save_sync_btn.clicked.connect(self.trigger_online_sync)
        self._pull_sync_btn = QPushButton("Pull / Restore from Remote")
        self._pull_sync_btn.clicked.connect(lambda _c=False: self.pull_online_sync())
        self._remote_sync_lbl = QLabel("Offline ready")
        self._remote_sync_lbl.setObjectName("MutedLabel")
        sync_btn_row.addWidget(save_sync_btn)
        sync_btn_row.addWidget(self._pull_sync_btn)
        sync_btn_row.addWidget(self._remote_sync_lbl, 1)

        sd_layout.addRow("Sync Provider:", self._sync_provider)
        sd_layout.addRow("Gist ID / WebDAV URL:", self._sync_endpoint)
        sd_layout.addRow("Token / Username:", self._sync_token)
        sd_layout.addRow("WebDAV Password:", self._sync_password)
        sd_layout.addRow("", sync_btn_row)
        root.addWidget(self._sync_drawer)

        splitter = QSplitter(Qt.Orientation.Horizontal)

        # Left notes list
        left_card = QFrame()
        left_card.setObjectName("PanelSurface")
        left_layout = QVBoxLayout(left_card)
        left_layout.setContentsMargins(12, 12, 12, 12)
        left_layout.setSpacing(8)

        lhdr = QHBoxLayout()
        lbl = QLabel("Notes & Checklists")
        lbl.setObjectName("SecondaryLabel")
        del_btn = QPushButton("Delete")
        del_btn.setObjectName("DangerButton")
        del_btn.setProperty("danger", True)
        attach_themed_icon(del_btn, "delete", role="danger")
        del_btn.clicked.connect(self.delete_current_note)
        lhdr.addWidget(lbl)
        lhdr.addStretch(1)
        lhdr.addWidget(del_btn)
        left_layout.addLayout(lhdr)

        self._notes_search_input = QLineEdit()
        self._notes_search_input.setObjectName("NotesSidebarSearch")
        self._notes_search_input.setPlaceholderText("Search notes & checklists...")
        self._notes_search_input.setClearButtonEnabled(True)
        self._notes_search_input.textChanged.connect(lambda _t: self._render_filtered_notes_list())
        left_layout.addWidget(self._notes_search_input)

        self._notes_list = QListWidget()
        self._notes_list.setObjectName("NotesSidebarList")
        self._notes_list.currentItemChanged.connect(self._on_note_selected)
        left_layout.addWidget(self._notes_list, 1)
        splitter.addWidget(left_card)

        # Right workspace
        right_card = QFrame()
        right_card.setObjectName("PanelSurface")
        right_layout = QVBoxLayout(right_card)
        right_layout.setContentsMargins(14, 12, 14, 12)
        right_layout.setSpacing(10)

        # Title + Note Type + Page Color + Status
        top_controls = QHBoxLayout()
        self._title_edit = QLineEdit()
        self._title_edit.setObjectName("NoteTitleEdit")
        self._title_edit.setPlaceholderText("Note title...")
        self._title_edit.textChanged.connect(self._mark_dirty)

        self._type_combo = QComboBox()
        self._type_combo.setObjectName("NoteTypeCombo")
        self._type_combo.addItems(["Text Note", "Checklist"])
        self._type_combo.currentTextChanged.connect(self._on_note_type_changed)

        self._color_combo = QComboBox()
        self._color_combo.setObjectName("NotePageColorCombo")
        self._color_combo.addItems(list(PAGE_COLORS.keys()))
        self._color_combo.currentTextChanged.connect(self._on_page_color_changed)

        self._save_status_lbl = QLabel("Saved")
        self._save_status_lbl.setObjectName("MutedLabel")

        top_controls.addWidget(self._title_edit, 1)
        top_controls.addWidget(self._type_combo)
        top_controls.addWidget(self._color_combo)
        top_controls.addWidget(self._save_status_lbl)
        right_layout.addLayout(top_controls)

        # Note Type Stack: 0 = Text Note, 1 = Checklist
        self._editor_stack = QStackedWidget()

        # Text Note Page
        text_page = QWidget()
        tp_layout = QVBoxLayout(text_page)
        tp_layout.setContentsMargins(0, 0, 0, 0)
        tp_layout.setSpacing(6)

        self._body_edit = QTextEdit()
        self._body_edit.setObjectName("NoteTextEditor")
        self._body_edit.setPlaceholderText("Write your note here...")
        self._body_edit.textChanged.connect(self._on_text_changed)
        self._body_edit.cursorPositionChanged.connect(self._mark_dirty)
        self._body_edit.verticalScrollBar().valueChanged.connect(lambda _v: self._mark_dirty())
        tp_layout.addWidget(self._body_edit, 1)

        meta_row = QHBoxLayout()
        self._word_count_lbl = QLabel("0 words • 0 chars")
        self._word_count_lbl.setObjectName("MutedLabel")
        self._timestamps_lbl = QLabel("")
        self._timestamps_lbl.setObjectName("MutedLabel")
        meta_row.addWidget(self._word_count_lbl)
        meta_row.addStretch(1)
        meta_row.addWidget(self._timestamps_lbl)
        tp_layout.addLayout(meta_row)
        self._editor_stack.addWidget(text_page)

        # Checklist Page
        chk_page = QWidget()
        cp_layout = QVBoxLayout(chk_page)
        cp_layout.setContentsMargins(0, 0, 0, 0)
        cp_layout.setSpacing(8)

        chk_bar = QHBoxLayout()
        self._chk_input = QLineEdit()
        self._chk_input.setPlaceholderText("Add checklist item...")
        self._chk_input.returnPressed.connect(self.add_checklist_item)
        self._chk_prio = QComboBox()
        self._chk_prio.addItems(list(PRIORITIES))
        self._chk_prio.setCurrentText("Medium")
        add_chk_btn = QPushButton("Add")
        add_chk_btn.setObjectName("AccentButton")
        add_chk_btn.clicked.connect(self.add_checklist_item)
        chk_bar.addWidget(self._chk_input, 1)
        chk_bar.addWidget(self._chk_prio)
        chk_bar.addWidget(add_chk_btn)
        cp_layout.addLayout(chk_bar)

        self._checklist_widget = QListWidget()
        self._checklist_widget.setObjectName("NoteChecklistWidget")
        cp_layout.addWidget(self._checklist_widget, 1)

        chk_actions = QHBoxLayout()
        up_btn = QPushButton("Move Up")
        up_btn.clicked.connect(lambda _c=False: self.move_checklist_item(-1))
        down_btn = QPushButton("Move Down")
        down_btn.clicked.connect(lambda _c=False: self.move_checklist_item(1))
        self._move_done_chk = QCheckBox("Move completed to bottom")
        self._move_done_chk.toggled.connect(self._on_move_completed_toggled)
        reset_chk_btn = QPushButton("Reset All Checkboxes")
        reset_chk_btn.clicked.connect(self.reset_all_checkboxes)
        chk_actions.addWidget(up_btn)
        chk_actions.addWidget(down_btn)
        chk_actions.addWidget(self._move_done_chk)
        chk_actions.addStretch(1)
        chk_actions.addWidget(reset_chk_btn)
        cp_layout.addLayout(chk_actions)
        self._editor_stack.addWidget(chk_page)

        right_layout.addWidget(self._editor_stack, 2)

        # Ink Markup & Sketch Overlay Section
        ink_bar = QHBoxLayout()
        ink_lbl = QLabel("Ink Sketch:")
        ink_lbl.setObjectName("SecondaryLabel")
        ink_bar.addWidget(ink_lbl)

        self._ink_tool_buttons: dict[str, QPushButton] = {}
        for tool in ("Pen", "Pencil", "Highlighter", "Eraser"):
            b = QPushButton(tool)
            b.setCheckable(True)
            b.setChecked(tool == "Pen")
            b.clicked.connect(lambda _c=False, t=tool: self._select_ink_tool(t))
            self._ink_tool_buttons[tool] = b
            ink_bar.addWidget(b)

        self._ink_swatch_combo = QComboBox()
        for name, chex in INK_SWATCHES:
            self._ink_swatch_combo.addItem(name, userData=chex)
        self._ink_swatch_combo.currentIndexChanged.connect(
            lambda idx: self._ink_canvas.set_color(self._ink_swatch_combo.itemData(idx))
        )
        ink_bar.addWidget(self._ink_swatch_combo)

        undo_btn = QPushButton("Undo")
        attach_themed_icon(undo_btn, "undo")
        undo_btn.clicked.connect(lambda: self._ink_canvas.undo())
        redo_btn = QPushButton("Redo")
        attach_themed_icon(redo_btn, "redo")
        redo_btn.clicked.connect(lambda: self._ink_canvas.redo())
        ink_bar.addStretch(1)
        ink_bar.addWidget(undo_btn)
        ink_bar.addWidget(redo_btn)
        right_layout.addLayout(ink_bar)

        self._ink_canvas = NoteInkCanvas()
        self._ink_canvas.strokes_changed.connect(self._mark_dirty)
        right_layout.addWidget(self._ink_canvas, 1)

        splitter.addWidget(right_card)
        splitter.setSizes([240, 680])
        root.addWidget(splitter, 1)

    def apply_theme(self, palette: ThemePalette) -> None:
        self._last_palette = palette
        super().apply_theme(palette)
        for i in range(self._checklist_widget.count()):
            w = self._checklist_widget.itemWidget(self._checklist_widget.item(i))
            if isinstance(w, _ChecklistRowWidget):
                w.apply_theme(palette)

    def _select_ink_tool(self, tool: str) -> None:
        for name, btn in self._ink_tool_buttons.items():
            btn.setChecked(name == tool)
        self._ink_canvas.set_tool(tool)

    def _apply_page_color_style(self, color_name: str) -> None:
        bg, fg = PAGE_COLORS.get(color_name, PAGE_COLORS["Warm Cream"])
        self._body_edit.setStyleSheet(f"QTextEdit {{ background-color: {bg}; color: {fg}; }}")
        self._checklist_widget.setStyleSheet(f"QListWidget {{ background-color: {bg}; color: {fg}; }}")
        self._ink_canvas.set_page_bg(bg)

    def _on_page_color_changed(self, color_name: str) -> None:
        self._current_page_color = color_name
        self._apply_page_color_style(color_name)
        self._mark_dirty()

    def _on_note_type_changed(self, note_type: str) -> None:
        self._current_note_type = note_type
        self._editor_stack.setCurrentIndex(1 if note_type == "Checklist" else 0)
        self._mark_dirty()

    def _on_text_changed(self) -> None:
        self._update_word_count()
        self._mark_dirty()

    def _update_word_count(self) -> None:
        text = self._body_edit.toPlainText()
        words = len(text.split()) if text.strip() else 0
        self._word_count_lbl.setText(f"{words} words • {len(text)} chars")

    # Checklist manipulation
    def add_checklist_item(self) -> None:
        text = self._chk_input.text().strip()
        if not text:
            return
        self._chk_input.clear()
        self._checklist_items.append(
            {
                "text": text,
                "done": False,
                "priority": self._chk_prio.currentText(),
            }
        )
        self._render_checklist_items()
        self._mark_dirty()

    def _render_checklist_items(self) -> None:
        if self._move_done_chk.isChecked():
            self._checklist_items.sort(key=lambda item: bool(item.get("done")))

        self._checklist_widget.blockSignals(True)
        self._checklist_widget.clear()
        for idx, entry in enumerate(self._checklist_items):
            done = bool(entry.get("done"))
            prio = str(entry.get("priority", "Medium"))
            text = str(entry.get("text", ""))
            item = QListWidgetItem()
            item.setData(Qt.ItemDataRole.UserRole, idx)
            item.setToolTip(f"[{prio}] {text}")
            row_w = _ChecklistRowWidget(
                index=idx,
                text=text,
                priority=prio,
                done=done,
                on_toggle=self._set_checklist_item_done,
                on_edit=self.edit_checklist_item,
                on_delete=self.delete_checklist_item,
                on_select=lambda i: self._checklist_widget.setCurrentRow(i),
                palette=self._last_palette,
            )
            sh = row_w.sizeHint()
            item.setSizeHint(QSize(sh.width(), max(46, sh.height())))
            self._checklist_widget.addItem(item)
            self._checklist_widget.setItemWidget(item, row_w)
        self._checklist_widget.blockSignals(False)

    def _set_checklist_item_done(self, idx: int, done: bool) -> None:
        if 0 <= idx < len(self._checklist_items):
            self._checklist_items[idx]["done"] = bool(done)
            self._render_checklist_items()
            self._checklist_widget.setCurrentRow(min(idx, max(0, len(self._checklist_items) - 1)))
            self._mark_dirty()

    def edit_checklist_item(self, idx: int, new_text: str) -> bool:
        """Update the text of a checklist entry and mark note dirty."""
        clean = new_text.strip()
        if not clean or not (0 <= idx < len(self._checklist_items)):
            return False
        self._checklist_items[idx]["text"] = clean
        self._render_checklist_items()
        self._checklist_widget.setCurrentRow(idx)
        self._mark_dirty()
        return True

    def delete_checklist_item(self, idx: int) -> bool:
        """Delete a checklist item row by index and persist."""
        if not (0 <= idx < len(self._checklist_items)):
            return False
        self._checklist_items.pop(idx)
        self._render_checklist_items()
        if self._checklist_items:
            self._checklist_widget.setCurrentRow(min(idx, len(self._checklist_items) - 1))
        self._mark_dirty()
        return True

    def start_edit_checklist_row(self, idx: int) -> None:
        """Switch a specific checklist row into inline edit mode."""
        if 0 <= idx < self._checklist_widget.count():
            w = self._checklist_widget.itemWidget(self._checklist_widget.item(idx))
            if isinstance(w, _ChecklistRowWidget):
                w.begin_inline_edit()

    def move_checklist_item(self, delta: int) -> None:
        row = self._checklist_widget.currentRow()
        target = row + delta
        if not (0 <= row < len(self._checklist_items) and 0 <= target < len(self._checklist_items)):
            return
        self._checklist_items[row], self._checklist_items[target] = (
            self._checklist_items[target],
            self._checklist_items[row],
        )
        self._render_checklist_items()
        self._checklist_widget.setCurrentRow(target)
        self._mark_dirty()

    def _on_move_completed_toggled(self, _checked: bool) -> None:
        self._render_checklist_items()
        self._mark_dirty()

    def reset_all_checkboxes(self) -> None:
        for item in self._checklist_items:
            item["done"] = False
        self._render_checklist_items()
        self._mark_dirty()

    # DB loading & exact resume
    def _load_notes_async(self) -> None:
        def _fetch() -> tuple[int | None, list[dict[str, Any]]]:
            rows = self.db.query_all("SELECT * FROM notes ORDER BY id DESC")
            if not rows:
                now = datetime.now(timezone.utc).isoformat()
                sample = json.dumps(
                    [
                        {"text": "Review daily tasks", "done": False, "priority": "High"},
                        {"text": "Try page colors & ink sketches", "done": True, "priority": "Medium"},
                    ]
                )
                nid = self.db.execute(
                    """
                    INSERT INTO notes (title, content, note_type, is_checklist, checklist_json, page_color, ink_json, created_at, updated_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    ("Welcome Note", "Type here — auto-saves in 200ms and restores your exact cursor position.", "Text Note", 0, sample, "Warm Cream", "[]", now, now),
                )
                self.db.set_setting("notes_last_active_id", str(nid))
                rows = self.db.query_all("SELECT * FROM notes ORDER BY id DESC")
            last_raw = self.db.get_setting("notes_last_active_id")
            last_id = int(last_raw) if last_raw and last_raw.isdigit() else None
            return last_id, rows

        def _done(res: tuple[int | None, list[dict[str, Any]]]) -> None:
            last_id, rows = res
            self._current_note_id = last_id
            self._populate_notes_list(rows)

        submit_task(_fetch, on_success=_done)

    def _note_matches_query(self, row: dict[str, Any], q_lower: str) -> bool:
        if not q_lower:
            return True
        if q_lower in str(row.get("title") or "").lower():
            return True
        content = str(row.get("content") or "")
        if not is_encrypted_note(content) and q_lower in content.lower():
            return True
        try:
            chk_items = json.loads(row.get("checklist_json") or "[]")
            for entry in chk_items:
                if q_lower in str(entry.get("text", "")).lower():
                    return True
        except (json.JSONDecodeError, TypeError):
            pass
        return False

    def _populate_notes_list(self, rows: list[dict[str, Any]]) -> None:
        self._all_notes_rows = list(rows)
        self._render_filtered_notes_list(select_active=True)

    def _render_filtered_notes_list(self, select_active: bool = False) -> None:
        target_id = self._current_note_id
        q_lower = self._notes_search_input.text().strip().lower() if hasattr(self, "_notes_search_input") else ""
        filtered = [r for r in self._all_notes_rows if self._note_matches_query(r, q_lower)]

        self._notes_list.blockSignals(True)
        self._notes_list.clear()
        target_row = -1
        for idx, row in enumerate(filtered):
            badge = "☑" if row.get("note_type") == "Checklist" else "✎"
            item = QListWidgetItem(f"{badge}  {row.get('title') or 'Untitled'}")
            item.setData(Qt.ItemDataRole.UserRole, row)
            self._notes_list.addItem(item)
            if target_id is not None and int(row["id"]) == target_id:
                target_row = idx
        self._notes_list.blockSignals(False)

        if self._notes_list.count() > 0 and (select_active or target_row >= 0):
            chosen = target_row if target_row >= 0 else 0
            self._notes_list.setCurrentRow(chosen)
            if select_active:
                self._apply_note_row(self._notes_list.item(chosen).data(Qt.ItemDataRole.UserRole))

    def _on_note_selected(self, current: QListWidgetItem | None, _prev: QListWidgetItem | None) -> None:
        if current is None:
            return
        if self._autosave_timer.isActive():
            self._autosave_timer.stop()
            self.flush_current_note_sync()
        data = current.data(Qt.ItemDataRole.UserRole)
        if isinstance(data, dict):
            self._apply_note_row(data)
            submit_task(self.db.set_setting, "notes_last_active_id", str(data["id"]))

    def _apply_note_row(self, data: dict[str, Any]) -> None:
        self._suppress_dirty = True
        self._current_note_id = int(data["id"])
        self._title_edit.setText(str(data.get("title") or ""))

        note_type = str(data.get("note_type") or ("Checklist" if data.get("is_checklist") else "Text Note"))
        self._current_note_type = note_type
        self._type_combo.setCurrentText(note_type)
        self._editor_stack.setCurrentIndex(1 if note_type == "Checklist" else 0)

        color = str(data.get("page_color") or "Warm Cream")
        self._current_page_color = color
        self._color_combo.setCurrentText(color)
        self._apply_page_color_style(color)

        raw_content = str(data.get("content") or "")
        if is_encrypted_note(raw_content):
            self._locked_ciphertext = raw_content
            self._body_edit.setPlainText("[Locked with AES-256-GCM — Click 'Unlock' to decrypt]")
            self._body_edit.setReadOnly(True)
            if hasattr(self, "_lock_btn"):
                self._lock_btn.setText("Unlock")
        else:
            self._locked_ciphertext = None
            self._body_edit.setReadOnly(False)
            self._body_edit.setPlainText(raw_content)
            if hasattr(self, "_lock_btn"):
                self._lock_btn.setText("Lock")
        self._update_word_count()

        # Restore exact cursor & scroll offset
        cursor_pos = int(data.get("cursor_pos") or 0)
        cursor = self._body_edit.textCursor()
        cursor.setPosition(min(cursor_pos, len(self._body_edit.toPlainText())))
        self._body_edit.setTextCursor(cursor)
        self._body_edit.verticalScrollBar().setValue(int(data.get("scroll_pos") or 0))

        self._move_done_chk.setChecked(bool(data.get("move_completed_bottom")))
        try:
            self._checklist_items = json.loads(data.get("checklist_json") or "[]")
        except json.JSONDecodeError:
            self._checklist_items = []
        self._render_checklist_items()

        try:
            strokes = json.loads(data.get("ink_json") or "[]")
        except json.JSONDecodeError:
            strokes = []
        self._ink_canvas.set_strokes(strokes)

        created = str(data.get("created_at") or "")[:19].replace("T", " ")
        updated = str(data.get("updated_at") or "")[:19].replace("T", " ")
        self._timestamps_lbl.setText(f"Created: {created or '-'}   •   Updated: {updated or '-'}")
        self._suppress_dirty = False

    def create_new_note(self) -> None:
        if self._autosave_timer.isActive():
            self._autosave_timer.stop()
            self.flush_current_note_sync()
        now = datetime.now(timezone.utc).isoformat()

        def _insert() -> tuple[int, list[dict[str, Any]]]:
            nid = self.db.execute(
                """
                INSERT INTO notes (title, content, note_type, is_checklist, checklist_json, page_color, ink_json, created_at, updated_at)
                VALUES (?, '', 'Text Note', 0, '[]', 'Warm Cream', '[]', ?, ?)
                """,
                ("Untitled Note", now, now),
            )
            self.db.set_setting("notes_last_active_id", str(nid))
            rows = self.db.query_all("SELECT * FROM notes ORDER BY id DESC")
            return nid, rows

        def _done(res: tuple[int, list[dict[str, Any]]]) -> None:
            nid, rows = res
            self._current_note_id = nid
            self._populate_notes_list(rows)

        submit_task(_insert, on_success=_done)

    def delete_current_note(self) -> None:
        if self._current_note_id is None:
            return
        nid = self._current_note_id
        self._autosave_timer.stop()

        def _delete() -> list[dict[str, Any]]:
            self.db.execute("DELETE FROM notes WHERE id = ?", (nid,))
            return self.db.query_all("SELECT * FROM notes ORDER BY id DESC")

        def _done(rows: list[dict[str, Any]]) -> None:
            self._current_note_id = int(rows[0]["id"]) if rows else None
            self._populate_notes_list(rows)

        submit_task(_delete, on_success=_done)

    def _collect_current_payload(self) -> dict[str, Any]:
        content_val = (
            self._locked_ciphertext
            if self._locked_ciphertext is not None
            else self._body_edit.toPlainText()
        )
        return {
            "id": self._current_note_id,
            "title": self._title_edit.text().strip() or "Untitled Note",
            "content": content_val,
            "note_type": self._current_note_type,
            "is_checklist": 1 if self._current_note_type == "Checklist" else 0,
            "checklist": list(self._checklist_items),
            "checklist_json": json.dumps(self._checklist_items),
            "page_color": self._current_page_color,
            "ink_json": json.dumps(self._ink_canvas.get_strokes()),
            "cursor_pos": self._body_edit.textCursor().position(),
            "scroll_pos": self._body_edit.verticalScrollBar().value(),
            "move_completed_bottom": 1 if self._move_done_chk.isChecked() else 0,
        }

    def lock_current_note(self, passphrase: str) -> None:
        if self._current_note_id is None or self._locked_ciphertext is not None:
            return
        cipher = encrypt_note_content(self._body_edit.toPlainText(), passphrase)
        self._suppress_dirty = True
        self._locked_ciphertext = cipher
        self._body_edit.setPlainText("[Locked with AES-256-GCM — Click 'Unlock' to decrypt]")
        self._body_edit.setReadOnly(True)
        if hasattr(self, "_lock_btn"):
            self._lock_btn.setText("Unlock")
        self._suppress_dirty = False
        self.flush_current_note_sync()

    def unlock_current_note(self, passphrase: str) -> None:
        if self._locked_ciphertext is None:
            return
        plaintext = decrypt_note_content(self._locked_ciphertext, passphrase)
        self._suppress_dirty = True
        self._locked_ciphertext = None
        self._body_edit.setReadOnly(False)
        self._body_edit.setPlainText(plaintext)
        if hasattr(self, "_lock_btn"):
            self._lock_btn.setText("Lock")
        self._update_word_count()
        self._suppress_dirty = False
        self.flush_current_note_sync()

    def _prompt_toggle_lock(self) -> None:
        if self._current_note_id is None:
            return
        if self._locked_ciphertext is None:
            pwd, ok = QInputDialog.getText(
                self, "Encrypt Note (AES-256-GCM)", "Enter passphrase to lock note:", QLineEdit.EchoMode.Password
            )
            if ok and pwd:
                self.lock_current_note(pwd)
        else:
            pwd, ok = QInputDialog.getText(
                self, "Decrypt Note", "Enter passphrase to unlock note:", QLineEdit.EchoMode.Password
            )
            if ok and pwd:
                try:
                    self.unlock_current_note(pwd)
                except ValueError:
                    QMessageBox.warning(self, "Unlock Failed", "Incorrect passphrase.")

    def _mark_dirty(self) -> None:
        if self._suppress_dirty or self._current_note_id is None:
            return
        self._is_syncing = True
        self._save_status_lbl.setText("Saving...")
        self.background_status_changed.emit(self.module_id, self.background_status())
        self._autosave_timer.start()

    def flush_current_note_async(self) -> None:
        if self._current_note_id is None:
            return
        p = self._collect_current_payload()
        now = datetime.now(timezone.utc).isoformat()

        def _update() -> None:
            self._write_payload_to_db(p, now)

        def _done(_res: object) -> None:
            self._is_syncing = False
            self._save_status_lbl.setText("Saved")
            self.background_status_changed.emit(self.module_id, "")

        submit_task(_update, on_success=_done)

    def flush_current_note_sync(self) -> None:
        if self._current_note_id is None:
            return
        p = self._collect_current_payload()
        now = datetime.now(timezone.utc).isoformat()
        self._write_payload_to_db(p, now)
        self._is_syncing = False
        self._save_status_lbl.setText("Saved")
        self.background_status_changed.emit(self.module_id, "")

    def _write_payload_to_db(self, p: dict[str, Any], now: str) -> None:
        self.db.execute(
            """
            UPDATE notes SET
                title = ?,
                content = ?,
                note_type = ?,
                is_checklist = ?,
                checklist_json = ?,
                page_color = ?,
                ink_json = ?,
                cursor_pos = ?,
                scroll_pos = ?,
                move_completed_bottom = ?,
                updated_at = ?
            WHERE id = ?
            """,
            (
                p["title"],
                p["content"],
                p["note_type"],
                p["is_checklist"],
                p["checklist_json"],
                p["page_color"],
                p["ink_json"],
                p["cursor_pos"],
                p["scroll_pos"],
                p["move_completed_bottom"],
                now,
                p["id"],
            ),
        )
        self.db.set_setting("notes_last_active_id", str(p["id"]))
        for row in self._all_notes_rows:
            if int(row.get("id", -1)) == int(p["id"]):
                row.update(p)
                row["updated_at"] = now
                break

    # Online Sync & Export
    def _load_sync_settings(self) -> None:
        provider = self.db.get_setting("notes_sync_provider", "GitHub Gist") or "GitHub Gist"
        self._sync_provider.setCurrentText(provider)
        self._sync_endpoint.setText(self.db.get_setting("notes_sync_endpoint", "") or "")
        self._sync_token.setText(self.db.get_setting("notes_sync_token", "") or "")
        self._sync_password.setText(self.db.get_setting("notes_sync_password", "") or "")

    def trigger_online_sync(self) -> None:
        self.flush_current_note_sync()
        provider = self._sync_provider.currentText()
        endpoint = self._sync_endpoint.text().strip()
        token = self._sync_token.text().strip()
        password = self._sync_password.text()
        self._remote_sync_lbl.setText("Syncing in background...")

        def _sync() -> str:
            self.db.set_setting("notes_sync_provider", provider)
            self.db.set_setting("notes_sync_endpoint", endpoint)
            self.db.set_setting("notes_sync_token", token)
            self.db.set_setting("notes_sync_password", password)
            rows = self.db.query_all("SELECT * FROM notes ORDER BY id DESC")
            return sync_notes_remote(rows, provider, endpoint, token, password=password)

        submit_task(
            _sync,
            on_success=self._on_push_sync_done,
            on_error=self._on_sync_error,
        )

    def _on_push_sync_done(self, msg: str) -> None:
        self._remote_sync_lbl.setText(msg)

    def _on_sync_error(self, err: str) -> None:
        self._remote_sync_lbl.setText(f"Offline / Sync error: {err.splitlines()[0]}")

    def pull_online_sync(self, confirm: bool = True) -> None:
        """Pull notes from remote Gist or WebDAV into SQLite in a background worker."""
        self.flush_current_note_sync()
        provider = self._sync_provider.currentText()
        endpoint = self._sync_endpoint.text().strip()
        token = self._sync_token.text().strip()
        password = self._sync_password.text()
        self._remote_sync_lbl.setText("Fetching remote notes...")

        def _fetch() -> tuple[list[dict[str, Any]], bool]:
            self.db.set_setting("notes_sync_provider", provider)
            self.db.set_setting("notes_sync_endpoint", endpoint)
            self.db.set_setting("notes_sync_token", token)
            self.db.set_setting("notes_sync_password", password)
            remote_notes = pull_notes_remote(provider, endpoint, token, password=password)
            return remote_notes, confirm

        submit_task(
            _fetch,
            on_success=self._on_pull_fetched,
            on_error=self._on_sync_error,
        )

    def _on_pull_fetched(self, result: tuple[list[dict[str, Any]], bool]) -> None:
        remote_notes, confirm = result
        if not remote_notes:
            self._remote_sync_lbl.setText("Remote returned 0 notes")
            return
        if confirm:
            reply = QMessageBox.question(
                self,
                "Confirm Pull / Restore",
                f"Found {len(remote_notes)} note(s) on remote.\n\n"
                "Merge and restore them into your local notes library? "
                "(Existing notes with matching IDs will be updated.)",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.Yes,
            )
            if reply != QMessageBox.StandardButton.Yes:
                self._remote_sync_lbl.setText("Pull cancelled")
                return
        count = self.apply_remote_notes(remote_notes)
        self._remote_sync_lbl.setText(f"Restored {count} note(s) from remote")

    def apply_remote_notes(self, remote_notes: list[dict[str, Any]]) -> int:
        """Merge pulled remote notes into SQLite and refresh the sidebar."""
        applied = 0
        now = datetime.now(timezone.utc).isoformat()
        for rn in remote_notes:
            title = str(rn.get("title") or "Untitled Note")
            content = str(rn.get("content") or "")
            note_type = str(rn.get("note_type") or "Text Note")
            is_chk = int(bool(rn.get("is_checklist", note_type == "Checklist")))
            chk_json = rn.get("checklist_json") or "[]"
            if not isinstance(chk_json, str):
                chk_json = json.dumps(chk_json)
            page_color = str(rn.get("page_color") or "Warm Cream")
            if page_color not in PAGE_COLORS:
                page_color = "Warm Cream"
            ink_json = rn.get("ink_json") or "[]"
            if not isinstance(ink_json, str):
                ink_json = json.dumps(ink_json)
            cursor_pos = int(rn.get("cursor_pos") or 0)
            scroll_pos = int(rn.get("scroll_pos") or 0)
            move_done = int(bool(rn.get("move_completed_bottom", 0)))
            created_at = str(rn.get("created_at") or now)
            updated_at = str(rn.get("updated_at") or now)
            rid = rn.get("id")

            existing = self.db.query_one("SELECT id FROM notes WHERE id = ?", (int(rid),)) if rid is not None else None
            if existing is not None:
                self.db.execute(
                    """
                    UPDATE notes SET title=?, content=?, note_type=?, is_checklist=?,
                        checklist_json=?, page_color=?, ink_json=?, cursor_pos=?,
                        scroll_pos=?, move_completed_bottom=?, updated_at=?
                    WHERE id=?
                    """,
                    (
                        title, content, note_type, is_chk, chk_json, page_color,
                        ink_json, cursor_pos, scroll_pos, move_done, updated_at, int(rid),
                    ),
                )
            else:
                self.db.execute(
                    """
                    INSERT INTO notes (title, content, note_type, is_checklist, checklist_json,
                        page_color, ink_json, cursor_pos, scroll_pos, move_completed_bottom,
                        created_at, updated_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        title, content, note_type, is_chk, chk_json, page_color,
                        ink_json, cursor_pos, scroll_pos, move_done, created_at, updated_at,
                    ),
                )
            applied += 1

        rows = self.db.query_all("SELECT * FROM notes ORDER BY id DESC")
        if rows:
            self._current_note_id = int(rows[0]["id"])
        self._populate_notes_list(rows)
        return applied

    def prompt_export(self, fmt: str) -> None:
        payload = self._collect_current_payload()
        stem = payload["title"].replace(" ", "_")
        ext_map = {
            "txt": "Plain Text (*.txt)",
            "docx": "Word Document (*.docx)",
            "pdf": "PDF Document (*.pdf)",
        }
        out_path, _ = QFileDialog.getSaveFileName(
            self,
            f"Export Note as .{fmt}",
            f"{stem}.{fmt}",
            ext_map[fmt],
        )
        if not out_path:
            return
        ink_png = self._ink_canvas.render_to_png_bytes()
        dest = Path(out_path)
        if fmt == "txt":
            export_note_to_txt(payload, dest)
        elif fmt == "docx":
            export_note_to_docx(payload, dest, ink_png_bytes=ink_png)
        else:
            export_note_to_pdf(payload, dest, ink_png_bytes=ink_png)
        self._save_status_lbl.setText(f"Exported .{fmt}")

    def background_status(self) -> str:
        if self._is_syncing:
            return "Notes Auto-Syncing"
        return ""

    def on_deactivated(self) -> None:
        if self._autosave_timer.isActive():
            self._autosave_timer.stop()
        self.flush_current_note_sync()

    def shutdown(self) -> None:
        if self._autosave_timer.isActive():
            self._autosave_timer.stop()
        self.flush_current_note_sync()
