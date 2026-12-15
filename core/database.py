"""SQLite3 persistence layer configured in WAL mode for sub-millisecond operations."""

from __future__ import annotations

import sqlite3
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from core.paths import get_user_data_dir
from core.security import validate_sql_identifier


DEFAULT_DB_PATH = get_user_data_dir() / "smartdesk.db"
ALLOWED_TABLES = frozenset(
    {
        "settings",
        "radio_stations",
        "radio_favorites",
        "calculator_history",
        "recordings",
        "ebook_progress",
        "weather_cache",
        "weather_saved_cities",
        "notes",
    }
)


class DatabaseManager:
    """Thread-safe SQLite3 manager running in WAL (Write-Ahead Logging) mode."""

    def __init__(self, db_path: Path | str = DEFAULT_DB_PATH) -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._closed = False
        self._conn = self._open_connection()
        self._init_schema()

    def _open_connection(self) -> sqlite3.Connection:
        conn = sqlite3.connect(
            str(self.db_path),
            timeout=10.0,
            check_same_thread=False,
        )
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL;")
        conn.execute("PRAGMA synchronous=NORMAL;")
        conn.execute("PRAGMA foreign_keys=ON;")
        conn.execute("PRAGMA busy_timeout=5000;")
        conn.execute("PRAGMA temp_store=MEMORY;")
        conn.execute("PRAGMA cache_size=-65536;")
        conn.execute("PRAGMA mmap_size=268435456;")
        return conn

    def _init_schema(self) -> None:
        with self._lock:
            self._conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS settings (
                    key TEXT PRIMARY KEY,
                    value TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS radio_stations (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    name TEXT NOT NULL,
                    genre TEXT NOT NULL DEFAULT 'General',
                    stream_url TEXT NOT NULL,
                    is_favorite INTEGER NOT NULL DEFAULT 0,
                    created_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS radio_favorites (
                    station_uuid TEXT PRIMARY KEY,
                    name TEXT NOT NULL,
                    country TEXT NOT NULL DEFAULT '',
                    genre TEXT NOT NULL DEFAULT '',
                    codec TEXT NOT NULL DEFAULT '',
                    bitrate INTEGER NOT NULL DEFAULT 0,
                    stream_url TEXT NOT NULL,
                    created_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS calculator_history (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    expression TEXT NOT NULL,
                    result TEXT NOT NULL,
                    created_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS recordings (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    title TEXT NOT NULL,
                    file_path TEXT NOT NULL,
                    duration_seconds REAL NOT NULL DEFAULT 0.0,
                    created_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS ebook_progress (
                    file_path TEXT PRIMARY KEY,
                    title TEXT NOT NULL,
                    scroll_pos INTEGER NOT NULL DEFAULT 0,
                    current_page INTEGER NOT NULL DEFAULT 0,
                    zoom REAL NOT NULL DEFAULT 1.0,
                    reading_mode TEXT NOT NULL DEFAULT 'Standard',
                    font_size INTEGER NOT NULL DEFAULT 15,
                    annotations_json TEXT NOT NULL DEFAULT '{}',
                    bookmarks_json TEXT NOT NULL DEFAULT '[]',
                    updated_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS weather_cache (
                    city TEXT PRIMARY KEY,
                    payload_json TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS weather_saved_cities (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    name TEXT NOT NULL,
                    latitude REAL NOT NULL,
                    longitude REAL NOT NULL,
                    country TEXT NOT NULL DEFAULT '',
                    created_at TEXT NOT NULL,
                    UNIQUE(name, latitude, longitude)
                );

                CREATE TABLE IF NOT EXISTS notes (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    title TEXT NOT NULL,
                    content TEXT NOT NULL DEFAULT '',
                    note_type TEXT NOT NULL DEFAULT 'Text Note',
                    is_checklist INTEGER NOT NULL DEFAULT 0,
                    checklist_json TEXT NOT NULL DEFAULT '[]',
                    page_color TEXT NOT NULL DEFAULT 'Warm Cream',
                    ink_json TEXT NOT NULL DEFAULT '[]',
                    cursor_pos INTEGER NOT NULL DEFAULT 0,
                    scroll_pos INTEGER NOT NULL DEFAULT 0,
                    move_completed_bottom INTEGER NOT NULL DEFAULT 0,
                    created_at TEXT NOT NULL DEFAULT '',
                    updated_at TEXT NOT NULL
                );
                """
            )
            self._ensure_columns(
                "radio_stations",
                {
                    "station_uuid": "TEXT NOT NULL DEFAULT ''",
                    "country": "TEXT NOT NULL DEFAULT ''",
                    "codec": "TEXT NOT NULL DEFAULT 'STREAM'",
                    "bitrate": "INTEGER NOT NULL DEFAULT 0",
                },
            )
            self._ensure_columns(
                "recordings",
                {
                    "format": "TEXT NOT NULL DEFAULT 'ogg'",
                    "size_bytes": "INTEGER NOT NULL DEFAULT 0",
                },
            )
            self._ensure_columns(
                "ebook_progress",
                {
                    "current_page": "INTEGER NOT NULL DEFAULT 0",
                    "zoom": "REAL NOT NULL DEFAULT 1.0",
                    "annotations_json": "TEXT NOT NULL DEFAULT '{}'",
                    "bookmarks_json": "TEXT NOT NULL DEFAULT '[]'",
                },
            )
            self._ensure_columns(
                "notes",
                {
                    "note_type": "TEXT NOT NULL DEFAULT 'Text Note'",
                    "page_color": "TEXT NOT NULL DEFAULT 'Warm Cream'",
                    "ink_json": "TEXT NOT NULL DEFAULT '[]'",
                    "cursor_pos": "INTEGER NOT NULL DEFAULT 0",
                    "scroll_pos": "INTEGER NOT NULL DEFAULT 0",
                    "move_completed_bottom": "INTEGER NOT NULL DEFAULT 0",
                    "created_at": "TEXT NOT NULL DEFAULT ''",
                },
            )
            self._conn.commit()

    def _ensure_columns(self, table: str, columns: dict[str, str]) -> None:
        safe_table = validate_sql_identifier(table, ALLOWED_TABLES)
        existing = {
            str(row["name"])
            for row in self._conn.execute(f"PRAGMA table_info({safe_table});").fetchall()
        }
        for col_name, col_def in columns.items():
            safe_col = validate_sql_identifier(col_name)
            if safe_col not in existing:
                self._conn.execute(f"ALTER TABLE {safe_table} ADD COLUMN {safe_col} {col_def};")

    @staticmethod
    def _utc_now() -> str:
        return datetime.now(timezone.utc).isoformat()

    def get_journal_mode(self) -> str:
        with self._lock:
            row = self._conn.execute("PRAGMA journal_mode;").fetchone()
            return str(row[0]).lower() if row else ""

    def get_setting(self, key: str, default: str | None = None) -> str | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT value FROM settings WHERE key = ?",
                (key,),
            ).fetchone()
            return str(row["value"]) if row else default

    def set_setting(self, key: str, value: str) -> None:
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO settings (key, value, updated_at)
                VALUES (?, ?, ?)
                ON CONFLICT(key) DO UPDATE SET
                    value = excluded.value,
                    updated_at = excluded.updated_at
                """,
                (key, value, self._utc_now()),
            )
            self._conn.commit()

    def execute(self, sql: str, params: tuple[Any, ...] = ()) -> int:
        with self._lock:
            cur = self._conn.execute(sql, params)
            self._conn.commit()
            return cur.lastrowid or 0

    def query_all(self, sql: str, params: tuple[Any, ...] = ()) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute(sql, params).fetchall()
            return [dict(r) for r in rows]

    def query_one(self, sql: str, params: tuple[Any, ...] = ()) -> dict[str, Any] | None:
        with self._lock:
            row = self._conn.execute(sql, params).fetchone()
            return dict(row) if row else None

    def run_in_transaction(self, fn: Any) -> Any:
        """Execute a multi-statement unit of work atomically under the DB lock."""
        with self._lock:
            result = fn(self._conn)
            self._conn.commit()
            return result

    def flush_and_close(self) -> None:
        """Checkpoint the WAL log and cleanly close the SQLite connection."""
        with self._lock:
            if self._closed:
                return
            try:
                self._conn.commit()
                self._conn.execute("PRAGMA wal_checkpoint(TRUNCATE);")
            finally:
                self._conn.close()
                self._closed = True
