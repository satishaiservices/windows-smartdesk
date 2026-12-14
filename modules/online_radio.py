"""Online Radio module with background playback and SQLite station persistence."""

from __future__ import annotations

from datetime import datetime, timezone

from PySide6.QtCore import Qt, QUrl
from PySide6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QPushButton,
    QSlider,
    QVBoxLayout,
    QWidget,
)

from core.database import DatabaseManager
from core.workers import submit_task
from modules.base import BaseModuleScreen

try:
    from PySide6.QtMultimedia import QAudioOutput, QMediaPlayer

    HAS_MULTIMEDIA = True
except Exception:  # noqa: BLE001
    QAudioOutput = None  # type: ignore[assignment]
    QMediaPlayer = None  # type: ignore[assignment]
    HAS_MULTIMEDIA = False


DEFAULT_STATIONS: list[tuple[str, str, str]] = [
    ("SomaFM Groove Salad", "Ambient / Chill", "https://ice1.somafm.com/groovesalad-128-mp3"),
    ("SomaFM Drone Zone", "Atmospheric", "https://ice1.somafm.com/dronezone-128-mp3"),
    ("SomaFM Lush", "Electronic / Vocal", "https://ice1.somafm.com/lush-128-mp3"),
    ("Radio Paradise Main", "Eclectic Mix", "https://stream.radioparadise.com/mp3-128"),
    ("Classical KUSC", "Classical", "https://kusc-ice.streamguys1.com/kusc-128k.mp3"),
]


class OnlineRadioModule(BaseModuleScreen):
    """Online Radio screen supporting uninterrupted background audio playback."""

    module_id = "radio"
    title = "Online Radio"
    subtitle = "Stream live internet radio stations in the background"
    icon_name = "radio"

    def __init__(self, db: DatabaseManager, parent: QWidget | None = None) -> None:
        super().__init__(db, parent)
        self._is_playing = False
        self._current_station_name = ""
        self._current_station_url = ""
        self._player = None
        self._audio_output = None

        if HAS_MULTIMEDIA and QMediaPlayer is not None and QAudioOutput is not None:
            try:
                self._audio_output = QAudioOutput(self)
                self._audio_output.setVolume(0.75)
                self._player = QMediaPlayer(self)
                self._player.setAudioOutput(self._audio_output)
                self._player.errorOccurred.connect(self._on_media_error)
            except Exception:  # noqa: BLE001
                self._player = None
                self._audio_output = None

        self._build_ui()
        self._load_stations_async()

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(24, 20, 24, 20)
        root.setSpacing(16)

        # Now-playing banner
        now_card = QFrame()
        now_card.setObjectName("PanelSurface")
        now_layout = QHBoxLayout(now_card)
        now_layout.setContentsMargins(18, 16, 18, 16)
        now_layout.setSpacing(14)

        info_col = QVBoxLayout()
        self._now_title = QLabel("No station selected")
        self._now_title.setStyleSheet("font-size: 17px; font-weight: 700;")
        self._now_sub = QLabel("Select a station below and press Play")
        self._now_sub.setObjectName("MutedLabel")
        info_col.addWidget(self._now_title)
        info_col.addWidget(self._now_sub)
        now_layout.addLayout(info_col, 1)

        self._play_btn = QPushButton("Play")
        self._play_btn.setObjectName("AccentButton")
        self._play_btn.setMinimumWidth(90)
        self._play_btn.clicked.connect(self.toggle_play)

        self._stop_btn = QPushButton("Stop")
        self._stop_btn.setMinimumWidth(80)
        self._stop_btn.clicked.connect(self.stop_playback)

        vol_label = QLabel("Vol")
        vol_label.setObjectName("MutedLabel")
        self._volume_slider = QSlider(Qt.Orientation.Horizontal)
        self._volume_slider.setRange(0, 100)
        self._volume_slider.setValue(75)
        self._volume_slider.setFixedWidth(120)
        self._volume_slider.valueChanged.connect(self._on_volume_changed)

        now_layout.addWidget(self._play_btn)
        now_layout.addWidget(self._stop_btn)
        now_layout.addWidget(vol_label)
        now_layout.addWidget(self._volume_slider)
        root.addWidget(now_card)

        # Station list + Add custom station
        list_card = QFrame()
        list_card.setObjectName("PanelSurface")
        list_layout = QVBoxLayout(list_card)
        list_layout.setContentsMargins(16, 14, 16, 14)
        list_layout.setSpacing(10)

        list_hdr = QLabel("Saved Stations")
        list_hdr.setObjectName("SecondaryLabel")
        list_layout.addWidget(list_hdr)

        self._station_list = QListWidget()
        self._station_list.itemDoubleClicked.connect(self._on_station_double_clicked)
        self._station_list.currentItemChanged.connect(self._on_station_selected)
        list_layout.addWidget(self._station_list, 1)

        add_row = QHBoxLayout()
        self._name_input = QLineEdit()
        self._name_input.setPlaceholderText("Station Name")
        self._url_input = QLineEdit()
        self._url_input.setPlaceholderText("Stream URL (https://...)")
        add_btn = QPushButton("Add Station")
        add_btn.clicked.connect(self._add_station)
        add_row.addWidget(self._name_input, 2)
        add_row.addWidget(self._url_input, 3)
        add_row.addWidget(add_btn)
        list_layout.addLayout(add_row)

        root.addWidget(list_card, 1)

    def create_action_controls(self) -> list[QWidget]:
        btn = QPushButton("Play / Pause")
        btn.setObjectName("AccentButton")
        btn.clicked.connect(self.toggle_play)
        return [btn]

    def _load_stations_async(self) -> None:
        def _fetch() -> list[dict]:
            rows = self.db.query_all("SELECT id, name, genre, stream_url FROM radio_stations ORDER BY id ASC")
            if not rows:
                now = datetime.now(timezone.utc).isoformat()
                for name, genre, url in DEFAULT_STATIONS:
                    self.db.execute(
                        "INSERT INTO radio_stations (name, genre, stream_url, created_at) VALUES (?, ?, ?, ?)",
                        (name, genre, url, now),
                    )
                rows = self.db.query_all("SELECT id, name, genre, stream_url FROM radio_stations ORDER BY id ASC")
            return rows

        submit_task(_fetch, on_success=self._populate_stations)

    def _populate_stations(self, rows: list[dict]) -> None:
        self._station_list.clear()
        for row in rows:
            item = QListWidgetItem(f"{row['name']}  —  {row['genre']}")
            item.setData(Qt.ItemDataRole.UserRole, row)
            self._station_list.addItem(item)
        if self._station_list.count() > 0 and self._station_list.currentRow() < 0:
            self._station_list.setCurrentRow(0)

    def _add_station(self) -> None:
        name = self._name_input.text().strip()
        url = self._url_input.text().strip()
        if not name or not url:
            return
        self._name_input.clear()
        self._url_input.clear()

        def _insert() -> list[dict]:
            self.db.execute(
                "INSERT INTO radio_stations (name, genre, stream_url, created_at) VALUES (?, ?, ?, ?)",
                (name, "Custom", url, datetime.now(timezone.utc).isoformat()),
            )
            return self.db.query_all("SELECT id, name, genre, stream_url FROM radio_stations ORDER BY id ASC")

        submit_task(_insert, on_success=self._populate_stations)

    def _on_station_selected(self, current: QListWidgetItem | None, _prev: QListWidgetItem | None) -> None:
        if current is None or self._is_playing:
            return
        data = current.data(Qt.ItemDataRole.UserRole)
        if isinstance(data, dict):
            self._current_station_name = data["name"]
            self._current_station_url = data["stream_url"]
            self._now_title.setText(self._current_station_name)
            self._now_sub.setText(f"Ready: {self._current_station_url}")

    def _on_station_double_clicked(self, item: QListWidgetItem) -> None:
        data = item.data(Qt.ItemDataRole.UserRole)
        if isinstance(data, dict):
            self._current_station_name = data["name"]
            self._current_station_url = data["stream_url"]
            self.start_playback()

    def start_playback(self) -> None:
        if not self._current_station_url and self._station_list.currentItem() is not None:
            data = self._station_list.currentItem().data(Qt.ItemDataRole.UserRole)
            if isinstance(data, dict):
                self._current_station_name = data["name"]
                self._current_station_url = data["stream_url"]

        if not self._current_station_url and DEFAULT_STATIONS:
            self._current_station_name = DEFAULT_STATIONS[0][0]
            self._current_station_url = DEFAULT_STATIONS[0][2]

        if not self._current_station_url:
            return

        if self._player is not None:
            self._player.setSource(QUrl(self._current_station_url))
            self._player.play()

        self._is_playing = True
        self._play_btn.setText("Pause")
        self._now_title.setText(self._current_station_name)
        self._now_sub.setText(f"Streaming live: {self._current_station_url}")
        self.background_status_changed.emit(self.module_id, self.background_status())

    def stop_playback(self) -> None:
        if self._player is not None:
            self._player.stop()
        self._is_playing = False
        self._play_btn.setText("Play")
        if self._current_station_name:
            self._now_sub.setText("Stopped")
        self.background_status_changed.emit(self.module_id, "")

    def toggle_play(self) -> None:
        if self._is_playing:
            self.stop_playback()
        else:
            self.start_playback()

    def _on_volume_changed(self, value: int) -> None:
        if self._audio_output is not None:
            self._audio_output.setVolume(max(0.0, min(1.0, value / 100.0)))

    def _on_media_error(self, _error: object, error_string: str) -> None:
        self._now_sub.setText(f"Stream notice: {error_string}")

    def background_status(self) -> str:
        if self._is_playing:
            return "Online Radio Playing"
        return ""

    def shutdown(self) -> None:
        self.stop_playback()
