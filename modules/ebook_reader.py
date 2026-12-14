"""Ebook Reader module with exclusive B&W and Sepia reading modes."""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QTextBrowser,
    QVBoxLayout,
    QWidget,
)

from core.database import DatabaseManager
from core.theme_manager import ThemePalette
from core.workers import submit_task
from modules.base import BaseModuleScreen


WELCOME_BOOK_TEXT = """# Welcome to SmartDesk Ebook Reader

Use **Open Book** in the top bar to open `.txt`, `.md`, or `.html` files from your computer.

## Reading Modes
- **Standard**: Inherits your active SmartDesk Day/Night theme.
- **B&W**: High-contrast crisp Black & White ink reading mode.
- **Sepia**: Warm paper-tone reading mode engineered for long sessions.

Your font size and reading mode preferences are persisted asynchronously to SQLite (WAL mode).
"""


class EbookReaderModule(BaseModuleScreen):
    """Document & Ebook Reader with exclusive B&W and Sepia modes."""

    module_id = "ebook"
    title = "Ebook Reader"
    subtitle = "Distraction-free book & document reader with B&W and Sepia modes"
    icon_name = "ebook"

    def __init__(self, db: DatabaseManager, parent: QWidget | None = None) -> None:
        super().__init__(db, parent)
        self._reading_mode = "Standard"  # "Standard" | "B&W" | "Sepia"
        self._font_size = 15
        self._current_file = "builtin://welcome"
        self._last_palette: ThemePalette | None = None

        self._bw_btn: QPushButton | None = None
        self._sepia_btn: QPushButton | None = None

        self._build_ui()
        self._load_preferences_async()

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(24, 20, 24, 20)
        root.setSpacing(12)

        meta_bar = QHBoxLayout()
        self._book_title_lbl = QLabel("SmartDesk Quick Guide")
        self._book_title_lbl.setObjectName("SecondaryLabel")
        self._mode_status_lbl = QLabel("Mode: Standard")
        self._mode_status_lbl.setObjectName("MutedLabel")
        meta_bar.addWidget(self._book_title_lbl)
        meta_bar.addStretch(1)
        meta_bar.addWidget(self._mode_status_lbl)
        root.addLayout(meta_bar)

        surface = QFrame()
        surface.setObjectName("PanelSurface")
        s_layout = QVBoxLayout(surface)
        s_layout.setContentsMargins(16, 16, 16, 16)

        self._reader = QTextBrowser()
        self._reader.setOpenExternalLinks(True)
        self._reader.setMarkdown(WELCOME_BOOK_TEXT)
        s_layout.addWidget(self._reader)

        root.addWidget(surface, 1)

    def create_action_controls(self) -> list[QWidget]:
        open_btn = QPushButton("Open Book")
        open_btn.clicked.connect(self._open_file)

        smaller_btn = QPushButton("A-")
        smaller_btn.setFixedWidth(38)
        smaller_btn.clicked.connect(lambda _c=False: self._adjust_font(-1))

        larger_btn = QPushButton("A+")
        larger_btn.setFixedWidth(38)
        larger_btn.clicked.connect(lambda _c=False: self._adjust_font(1))

        return [open_btn, smaller_btn, larger_btn]

    def create_reading_mode_controls(self) -> list[QWidget]:
        """Exclusive B&W and Sepia toggles displayed alongside [Day | Night | Auto]."""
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

        self._mode_status_lbl.setText(f"Mode: {mode}")
        self._apply_reader_style()
        self._save_progress_async()

    def _adjust_font(self, delta: int) -> None:
        self._font_size = max(10, min(32, self._font_size + delta))
        self._apply_reader_style()
        self._save_progress_async()

    def _apply_reader_style(self) -> None:
        if self._reading_mode == "B&W":
            bg, fg, border = "#FFFFFF", "#000000", "#111111"
        elif self._reading_mode == "Sepia":
            bg, fg, border = "#F4ECD8", "#433422", "#D3C2A3"
        elif self._last_palette is not None:
            bg = self._last_palette.bg_input
            fg = self._last_palette.text_primary
            border = self._last_palette.border
        else:
            bg, fg, border = "#FFFFFF", "#1F1F1F", "#D0D0D0"

        self._reader.setStyleSheet(
            f"QTextBrowser {{ background-color: {bg}; color: {fg}; border: 1px solid {border}; "
            f"border-radius: 10px; padding: 18px; font-size: {self._font_size}px; line-height: 1.6; }}"
        )

    def apply_theme(self, palette: ThemePalette) -> None:
        self._last_palette = palette
        self._apply_reader_style()

    def _open_file(self) -> None:
        file_path, _ = QFileDialog.getOpenFileName(
            self,
            "Open Book or Document",
            "",
            "Books & Text (*.txt *.md *.html *.htm);;All Files (*.*)",
        )
        if not file_path:
            return
        self._current_file = file_path
        self._book_title_lbl.setText(Path(file_path).name)

        def _read() -> tuple[str, str]:
            p = Path(file_path)
            content = p.read_text(encoding="utf-8", errors="replace")
            return p.suffix.lower(), content

        submit_task(_read, on_success=self._display_loaded_file)

    def _display_loaded_file(self, payload: tuple[str, str]) -> None:
        ext, content = payload
        if ext in (".html", ".htm"):
            self._reader.setHtml(content)
        elif ext == ".md":
            self._reader.setMarkdown(content)
        else:
            self._reader.setPlainText(content)
        self._save_progress_async()

    def _load_preferences_async(self) -> None:
        submit_task(
            lambda: self.db.query_one(
                "SELECT reading_mode, font_size FROM ebook_progress ORDER BY updated_at DESC LIMIT 1"
            ),
            on_success=self._on_prefs_loaded,
        )

    def _on_prefs_loaded(self, row: dict | None) -> None:
        if not row:
            return
        self._font_size = int(row.get("font_size", 15))
        self.set_reading_mode(str(row.get("reading_mode", "Standard")))

    def _save_progress_async(self) -> None:
        file_path = self._current_file
        title = self._book_title_lbl.text()
        scroll_pos = self._reader.verticalScrollBar().value()
        mode = self._reading_mode
        font_size = self._font_size
        now = datetime.now(timezone.utc).isoformat()

        submit_task(
            self.db.execute,
            """
            INSERT INTO ebook_progress (file_path, title, scroll_pos, reading_mode, font_size, updated_at)
            VALUES (?, ?, ?, ?, ?, ?)
            ON CONFLICT(file_path) DO UPDATE SET
                title = excluded.title,
                scroll_pos = excluded.scroll_pos,
                reading_mode = excluded.reading_mode,
                font_size = excluded.font_size,
                updated_at = excluded.updated_at
            """,
            (file_path, title, scroll_pos, mode, font_size, now),
        )
