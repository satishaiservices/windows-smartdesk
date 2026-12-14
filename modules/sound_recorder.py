"""Sound Recorder module with background audio capture and SQLite indexing."""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path

from PySide6.QtCore import Qt, QTimer, QUrl
from PySide6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from core.database import DatabaseManager
from core.workers import submit_task
from modules.base import BaseModuleScreen

try:
    from PySide6.QtMultimedia import (
        QAudioInput,
        QAudioOutput,
        QMediaCaptureSession,
        QMediaPlayer,
        QMediaRecorder,
    )

    HAS_RECORDER_MULTIMEDIA = True
except Exception:  # noqa: BLE001
    QAudioInput = None  # type: ignore[assignment]
    QAudioOutput = None  # type: ignore[assignment]
    QMediaCaptureSession = None  # type: ignore[assignment]
    QMediaPlayer = None  # type: ignore[assignment]
    QMediaRecorder = None  # type: ignore[assignment]
    HAS_RECORDER_MULTIMEDIA = False


RECORDINGS_DIR = Path(__file__).resolve().parent.parent / "data" / "recordings"


class SoundRecorderModule(BaseModuleScreen):
    """Sound Recorder supporting uninterrupted background capture."""

    module_id = "recorder"
    title = "Sound Recorder"
    subtitle = "Record voice memos & audio clips cleanly in the background"
    icon_name = "recorder"

    def __init__(self, db: DatabaseManager, parent: QWidget | None = None) -> None:
        super().__init__(db, parent)
        self._is_recording = False
        self._elapsed_seconds = 0
        self._active_file_path: Path | None = None

        self._capture_session = None
        self._audio_input = None
        self._recorder = None
        self._player = None
        self._audio_output = None

        if HAS_RECORDER_MULTIMEDIA:
            try:
                self._capture_session = QMediaCaptureSession(self)
                self._audio_input = QAudioInput(self)
                self._capture_session.setAudioInput(self._audio_input)
                self._recorder = QMediaRecorder(self)
                self._capture_session.setRecorder(self._recorder)

                self._audio_output = QAudioOutput(self)
                self._player = QMediaPlayer(self)
                self._player.setAudioOutput(self._audio_output)
            except Exception:  # noqa: BLE001
                self._recorder = None
                self._player = None

        self._tick_timer = QTimer(self)
        self._tick_timer.setInterval(1000)
        self._tick_timer.timeout.connect(self._on_tick)

        self._build_ui()
        self._load_recordings_async()

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(24, 20, 24, 20)
        root.setSpacing(16)

        rec_card = QFrame()
        rec_card.setObjectName("PanelSurface")
        rec_layout = QHBoxLayout(rec_card)
        rec_layout.setContentsMargins(20, 18, 20, 18)
        rec_layout.setSpacing(16)

        left = QVBoxLayout()
        self._timer_label = QLabel("00:00")
        self._timer_label.setStyleSheet("font-size: 32px; font-weight: 700;")
        self._state_label = QLabel("Ready to record")
        self._state_label.setObjectName("MutedLabel")
        left.addWidget(self._timer_label)
        left.addWidget(self._state_label)
        rec_layout.addLayout(left, 1)

        self._record_btn = QPushButton("Start Recording")
        self._record_btn.setObjectName("AccentButton")
        self._record_btn.clicked.connect(self.toggle_recording)

        self._stop_btn = QPushButton("Stop & Save")
        self._stop_btn.setEnabled(False)
        self._stop_btn.clicked.connect(self.stop_recording)

        self._play_btn = QPushButton("Play Selected")
        self._play_btn.clicked.connect(self._play_selected)

        rec_layout.addWidget(self._record_btn)
        rec_layout.addWidget(self._stop_btn)
        rec_layout.addWidget(self._play_btn)
        root.addWidget(rec_card)

        list_card = QFrame()
        list_card.setObjectName("PanelSurface")
        list_layout = QVBoxLayout(list_card)
        list_layout.setContentsMargins(16, 14, 16, 14)
        list_layout.setSpacing(10)

        hdr = QLabel("Saved Recordings")
        hdr.setObjectName("SecondaryLabel")
        list_layout.addWidget(hdr)

        self._recordings_list = QListWidget()
        list_layout.addWidget(self._recordings_list, 1)
        root.addWidget(list_card, 1)

    def create_action_controls(self) -> list[QWidget]:
        btn = QPushButton("Record / Stop")
        btn.setObjectName("AccentButton")
        btn.clicked.connect(self.toggle_recording)
        return [btn]

    def toggle_recording(self) -> None:
        if self._is_recording:
            self.stop_recording()
        else:
            self.start_recording()

    def start_recording(self) -> None:
        if self._is_recording:
            return
        RECORDINGS_DIR.mkdir(parents=True, exist_ok=True)
        stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        self._active_file_path = RECORDINGS_DIR / f"recording_{stamp}.m4a"
        self._elapsed_seconds = 0
        self._timer_label.setText("00:00")

        if self._recorder is not None:
            try:
                self._recorder.setOutputLocation(QUrl.fromLocalFile(str(self._active_file_path)))
                self._recorder.record()
            except Exception:  # noqa: BLE001
                pass

        self._is_recording = True
        self._tick_timer.start()
        self._record_btn.setText("Recording...")
        self._record_btn.setEnabled(False)
        self._stop_btn.setEnabled(True)
        self._state_label.setText(f"Recording to {self._active_file_path.name}")
        self.background_status_changed.emit(self.module_id, self.background_status())

    def stop_recording(self) -> None:
        if not self._is_recording:
            return
        self._tick_timer.stop()
        if self._recorder is not None:
            try:
                self._recorder.stop()
            except Exception:  # noqa: BLE001
                pass

        self._is_recording = False
        self._record_btn.setText("Start Recording")
        self._record_btn.setEnabled(True)
        self._stop_btn.setEnabled(False)
        self._state_label.setText("Saved recording")
        self.background_status_changed.emit(self.module_id, "")

        if self._active_file_path is not None:
            path_str = str(self._active_file_path)
            title = self._active_file_path.name
            dur = float(self._elapsed_seconds)

            def _save() -> list[dict]:
                self.db.execute(
                    "INSERT INTO recordings (title, file_path, duration_seconds, created_at) VALUES (?, ?, ?, ?)",
                    (title, path_str, dur, datetime.now(timezone.utc).isoformat()),
                )
                return self.db.query_all(
                    "SELECT id, title, file_path, duration_seconds FROM recordings ORDER BY id DESC"
                )

            submit_task(_save, on_success=self._populate_recordings)

    def _on_tick(self) -> None:
        self._elapsed_seconds += 1
        mins, secs = divmod(self._elapsed_seconds, 60)
        self._timer_label.setText(f"{mins:02d}:{secs:02d}")

    def _load_recordings_async(self) -> None:
        submit_task(
            lambda: self.db.query_all(
                "SELECT id, title, file_path, duration_seconds FROM recordings ORDER BY id DESC"
            ),
            on_success=self._populate_recordings,
        )

    def _populate_recordings(self, rows: list[dict]) -> None:
        self._recordings_list.clear()
        for row in rows:
            dur = int(row["duration_seconds"])
            item = QListWidgetItem(f"{row['title']}  ({dur // 60:02d}:{dur % 60:02d})")
            item.setData(Qt.ItemDataRole.UserRole, row)
            self._recordings_list.addItem(item)

    def _play_selected(self) -> None:
        item = self._recordings_list.currentItem()
        if item is None or self._player is None:
            return
        data = item.data(Qt.ItemDataRole.UserRole)
        if isinstance(data, dict) and Path(data["file_path"]).exists():
            self._player.setSource(QUrl.fromLocalFile(data["file_path"]))
            self._player.play()
            self._state_label.setText(f"Playing {data['title']}")

    def background_status(self) -> str:
        if self._is_recording:
            return "Sound Recorder Recording"
        return ""

    def shutdown(self) -> None:
        if self._is_recording:
            self.stop_recording()
        if self._player is not None:
            self._player.stop()
