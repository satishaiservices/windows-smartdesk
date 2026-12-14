"""Notes & Checklists module with debounced QThreadPool SQLite auto-sync."""

from __future__ import annotations

import json
from datetime import datetime, timezone

from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QPushButton,
    QSplitter,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)

from core.database import DatabaseManager
from core.workers import submit_task
from modules.base import BaseModuleScreen


class NotesChecklistsModule(BaseModuleScreen):
    """Notes & interactive Checklists with background SQLite WAL auto-sync."""

    module_id = "notes"
    title = "Notes & Checklists"
    subtitle = "Markdown notes and interactive checklists with instant SQLite auto-sync"
    icon_name = "notes"

    def __init__(self, db: DatabaseManager, parent: QWidget | None = None) -> None:
        super().__init__(db, parent)
        self._current_note_id: int | None = None
        self._is_syncing = False
        self._suppress_dirty = False

        self._autosave_timer = QTimer(self)
        self._autosave_timer.setSingleShot(True)
        self._autosave_timer.setInterval(600)
        self._autosave_timer.timeout.connect(self.sync_current_note)

        self._build_ui()
        self._load_notes_async()

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(24, 20, 24, 20)
        root.setSpacing(12)

        splitter = QSplitter(Qt.Orientation.Horizontal)

        # Left sidebar: Notes list
        left_card = QFrame()
        left_card.setObjectName("PanelSurface")
        left_layout = QVBoxLayout(left_card)
        left_layout.setContentsMargins(14, 14, 14, 14)
        left_layout.setSpacing(8)

        left_hdr = QHBoxLayout()
        hdr_lbl = QLabel("All Notes")
        hdr_lbl.setObjectName("SecondaryLabel")
        new_btn = QPushButton("+ New")
        new_btn.setObjectName("AccentButton")
        new_btn.clicked.connect(self.create_new_note)
        left_hdr.addWidget(hdr_lbl)
        left_hdr.addStretch(1)
        left_hdr.addWidget(new_btn)
        left_layout.addLayout(left_hdr)

        self._notes_list = QListWidget()
        self._notes_list.currentItemChanged.connect(self._on_note_selected)
        left_layout.addWidget(self._notes_list, 1)
        splitter.addWidget(left_card)

        # Right editor: Title + Note body + Checklist items
        right_card = QFrame()
        right_card.setObjectName("PanelSurface")
        right_layout = QVBoxLayout(right_card)
        right_layout.setContentsMargins(16, 14, 16, 14)
        right_layout.setSpacing(10)

        title_row = QHBoxLayout()
        self._title_edit = QLineEdit()
        self._title_edit.setPlaceholderText("Note title...")
        self._title_edit.textChanged.connect(self._mark_dirty)
        self._sync_status = QLabel("Synced")
        self._sync_status.setObjectName("MutedLabel")
        title_row.addWidget(self._title_edit, 1)
        title_row.addWidget(self._sync_status)
        right_layout.addLayout(title_row)

        self._body_edit = QTextEdit()
        self._body_edit.setPlaceholderText("Write notes here...")
        self._body_edit.textChanged.connect(self._mark_dirty)
        right_layout.addWidget(self._body_edit, 2)

        chk_hdr = QLabel("Checklist Items")
        chk_hdr.setObjectName("SecondaryLabel")
        right_layout.addWidget(chk_hdr)

        self._checklist = QListWidget()
        self._checklist.itemChanged.connect(self._mark_dirty)
        right_layout.addWidget(self._checklist, 1)

        add_chk_row = QHBoxLayout()
        self._chk_input = QLineEdit()
        self._chk_input.setPlaceholderText("Add checklist task...")
        self._chk_input.returnPressed.connect(self._add_checklist_item)
        add_chk_btn = QPushButton("Add Item")
        add_chk_btn.clicked.connect(self._add_checklist_item)
        add_chk_row.addWidget(self._chk_input, 1)
        add_chk_row.addWidget(add_chk_btn)
        right_layout.addLayout(add_chk_row)

        splitter.addWidget(right_card)
        splitter.setSizes([240, 560])
        root.addWidget(splitter, 1)

    def create_action_controls(self) -> list[QWidget]:
        new_btn = QPushButton("New Note")
        new_btn.setObjectName("AccentButton")
        new_btn.clicked.connect(self.create_new_note)
        sync_btn = QPushButton("Sync Now")
        sync_btn.clicked.connect(self.sync_current_note)
        return [new_btn, sync_btn]

    def _load_notes_async(self) -> None:
        def _fetch() -> list[dict]:
            rows = self.db.query_all(
                "SELECT id, title, content, checklist_json, updated_at FROM notes ORDER BY id DESC"
            )
            if not rows:
                now = datetime.now(timezone.utc).isoformat()
                sample_items = json.dumps(
                    [
                        {"text": "Explore all 6 SmartDesk modules", "done": True},
                        {"text": "Try Day / Night / Auto theme modes", "done": False},
                    ]
                )
                self.db.execute(
                    "INSERT INTO notes (title, content, is_checklist, checklist_json, updated_at) VALUES (?, ?, ?, ?, ?)",
                    ("Welcome Note", "Your notes & checklists auto-sync cleanly via SQLite WAL.", 1, sample_items, now),
                )
                rows = self.db.query_all(
                    "SELECT id, title, content, checklist_json, updated_at FROM notes ORDER BY id DESC"
                )
            return rows

        submit_task(_fetch, on_success=self._populate_notes)

    def _populate_notes(self, rows: list[dict]) -> None:
        selected_id = self._current_note_id
        self._notes_list.blockSignals(True)
        self._notes_list.clear()
        target_row = 0
        for idx, row in enumerate(rows):
            item = QListWidgetItem(row["title"] or "Untitled")
            item.setData(Qt.ItemDataRole.UserRole, row)
            self._notes_list.addItem(item)
            if selected_id is not None and row["id"] == selected_id:
                target_row = idx
        self._notes_list.blockSignals(False)

        if self._notes_list.count() > 0:
            self._notes_list.setCurrentRow(target_row)

    def _on_note_selected(self, current: QListWidgetItem | None, _prev: QListWidgetItem | None) -> None:
        if current is None:
            return
        data = current.data(Qt.ItemDataRole.UserRole)
        if not isinstance(data, dict):
            return
        self._suppress_dirty = True
        self._current_note_id = int(data["id"])
        self._title_edit.setText(data.get("title", ""))
        self._body_edit.setPlainText(data.get("content", ""))
        self._checklist.clear()
        try:
            items = json.loads(data.get("checklist_json", "[]"))
        except json.JSONDecodeError:
            items = []
        for entry in items:
            chk = QListWidgetItem(str(entry.get("text", "")))
            chk.setFlags(chk.flags() | Qt.ItemFlag.ItemIsUserCheckable)
            chk.setCheckState(Qt.CheckState.Checked if entry.get("done") else Qt.CheckState.Unchecked)
            self._checklist.addItem(chk)
        self._suppress_dirty = False

    def create_new_note(self) -> None:
        now = datetime.now(timezone.utc).isoformat()

        def _insert() -> tuple[int, list[dict]]:
            new_id = self.db.execute(
                "INSERT INTO notes (title, content, is_checklist, checklist_json, updated_at) VALUES (?, ?, ?, ?, ?)",
                ("Untitled Note", "", 1, "[]", now),
            )
            rows = self.db.query_all(
                "SELECT id, title, content, checklist_json, updated_at FROM notes ORDER BY id DESC"
            )
            return new_id, rows

        def _on_created(res: tuple[int, list[dict]]) -> None:
            new_id, rows = res
            self._current_note_id = new_id
            self._populate_notes(rows)

        submit_task(_insert, on_success=_on_created)

    def _add_checklist_item(self) -> None:
        text = self._chk_input.text().strip()
        if not text:
            return
        self._chk_input.clear()
        chk = QListWidgetItem(text)
        chk.setFlags(chk.flags() | Qt.ItemFlag.ItemIsUserCheckable)
        chk.setCheckState(Qt.CheckState.Unchecked)
        self._checklist.addItem(chk)
        self._mark_dirty()

    def _mark_dirty(self) -> None:
        if self._suppress_dirty or self._current_note_id is None:
            return
        self._is_syncing = True
        self._sync_status.setText("Auto-syncing...")
        self.background_status_changed.emit(self.module_id, self.background_status())
        self._autosave_timer.start()

    def sync_current_note(self) -> None:
        if self._current_note_id is None:
            return
        note_id = self._current_note_id
        title = self._title_edit.text().strip() or "Untitled Note"
        content = self._body_edit.toPlainText()
        items = [
            {
                "text": self._checklist.item(i).text(),
                "done": self._checklist.item(i).checkState() == Qt.CheckState.Checked,
            }
            for i in range(self._checklist.count())
        ]
        items_json = json.dumps(items)
        now = datetime.now(timezone.utc).isoformat()

        def _update() -> list[dict]:
            self.db.execute(
                "UPDATE notes SET title = ?, content = ?, checklist_json = ?, updated_at = ? WHERE id = ?",
                (title, content, items_json, now, note_id),
            )
            return self.db.query_all(
                "SELECT id, title, content, checklist_json, updated_at FROM notes ORDER BY id DESC"
            )

        def _done(rows: list[dict]) -> None:
            self._is_syncing = False
            self._sync_status.setText("Synced")
            self.background_status_changed.emit(self.module_id, "")
            self._populate_notes(rows)

        submit_task(_update, on_success=_done)

    def background_status(self) -> str:
        if self._is_syncing:
            return "Notes Auto-Syncing"
        return ""

    def shutdown(self) -> None:
        if self._autosave_timer.isActive():
            self._autosave_timer.stop()
            # Perform immediate synchronous flush on final master exit
            if self._current_note_id is not None:
                title = self._title_edit.text().strip() or "Untitled Note"
                content = self._body_edit.toPlainText()
                items = [
                    {
                        "text": self._checklist.item(i).text(),
                        "done": self._checklist.item(i).checkState() == Qt.CheckState.Checked,
                    }
                    for i in range(self._checklist.count())
                ]
                self.db.execute(
                    "UPDATE notes SET title = ?, content = ?, checklist_json = ?, updated_at = ? WHERE id = ?",
                    (title, content, json.dumps(items), datetime.now(timezone.utc).isoformat(), self._current_note_id),
                )
