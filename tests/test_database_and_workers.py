"""Tests for SQLite WAL persistence and QThreadPool async workers."""

from __future__ import annotations

import threading
from pathlib import Path

from PySide6.QtCore import QEventLoop, QTimer

from core.database import DatabaseManager
from core.workers import submit_task


def test_sqlite_wal_mode_and_settings_roundtrip(tmp_path: Path) -> None:
    db_file = tmp_path / "test_smartdesk.db"
    db = DatabaseManager(db_file)
    try:
        assert db.get_journal_mode() == "wal"
        assert db.query_one("PRAGMA cache_size;")["cache_size"] == -65536
        assert db.query_one("PRAGMA mmap_size;")["mmap_size"] >= 0
        db.set_setting("theme_name", "Aquatic Blue")
        assert db.get_setting("theme_name") == "Aquatic Blue"
        db.set_setting("theme_name", "Forest Emerald")
        assert db.get_setting("theme_name") == "Forest Emerald"
    finally:
        db.flush_and_close()


def test_qthreadpool_worker_executes_off_main_thread(qapp) -> None:  # noqa: ANN001
    _ = qapp
    result_holder: dict[str, object] = {}
    loop = QEventLoop()

    def _work() -> int:
        result_holder["worker_thread"] = threading.get_ident()
        return 42

    def _on_done(val: object) -> None:
        result_holder["value"] = val
        loop.quit()

    submit_task(_work, on_success=_on_done)
    QTimer.singleShot(3000, loop.quit)
    loop.exec()

    assert result_holder.get("value") == 42
    assert result_holder.get("worker_thread") != threading.get_ident()
