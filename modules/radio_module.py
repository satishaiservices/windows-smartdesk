"""Online Radio module with Radio Browser API mirror failover and background playback."""

from __future__ import annotations

import hashlib
import json
import socket
import ssl
import threading
import urllib.parse
import urllib.request
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Callable

import certifi
from PySide6.QtCore import (
    QAbstractTableModel,
    QModelIndex,
    QObject,
    QRectF,
    Qt,
    QTimer,
    QUrl,
    Signal,
)
from PySide6.QtGui import QColor, QFont, QPainter, QPen
from PySide6.QtWidgets import (
    QAbstractItemView,
    QComboBox,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QPushButton,
    QSlider,
    QStyledItemDelegate,
    QStyleOptionViewItem,
    QTableView,
    QVBoxLayout,
    QWidget,
)

from core.database import DatabaseManager
from core.security import create_secure_ssl_context, enforce_https_url
from core.theme_manager import ThemePalette, attach_themed_icon
from core.workers import submit_task
from modules.base import BaseModuleScreen

try:
    from PySide6.QtMultimedia import QAudioOutput, QMediaPlayer

    HAS_MULTIMEDIA = True
except Exception:  # noqa: BLE001
    QAudioOutput = None  # type: ignore[assignment]
    QMediaPlayer = None  # type: ignore[assignment]
    HAS_MULTIMEDIA = False


RADIO_BROWSER_MIRRORS: tuple[str, ...] = (
    "de1.api.radio-browser.info",
    "fi1.api.radio-browser.info",
    "at1.api.radio-browser.info",
)

GENRE_CHIPS: tuple[str, ...] = (
    "All",
    "Pop",
    "Rock",
    "Jazz",
    "Classical",
    "Ambient",
    "News",
    "Lo-Fi",
    "Electronic",
    "Chillout",
)

MAX_RECONNECT_ATTEMPTS = 3

SLEEP_TIMER_OPTIONS: list[tuple[str, int]] = [
    ("Off", 0),
    ("15m", 15 * 60),
    ("30m", 30 * 60),
    ("45m", 45 * 60),
    ("60m", 60 * 60),
]


@dataclass(frozen=True)
class RadioStation:
    """Normalized station record displayed in the virtualized table."""

    station_uuid: str
    name: str
    country: str
    genre: str
    codec: str
    bitrate: int
    stream_url: str


FALLBACK_STATIONS: list[RadioStation] = [
    RadioStation(
        station_uuid="fallback-somafm-groovesalad",
        name="SomaFM Groove Salad",
        country="United States",
        genre="Ambient",
        codec="MP3",
        bitrate=128,
        stream_url="https://ice1.somafm.com/groovesalad-128-mp3",
    ),
    RadioStation(
        station_uuid="fallback-somafm-dronezone",
        name="SomaFM Drone Zone",
        country="United States",
        genre="Ambient",
        codec="MP3",
        bitrate=128,
        stream_url="https://ice1.somafm.com/dronezone-128-mp3",
    ),
    RadioStation(
        station_uuid="fallback-somafm-lush",
        name="SomaFM Lush",
        country="United States",
        genre="Electronic",
        codec="MP3",
        bitrate=128,
        stream_url="https://ice1.somafm.com/lush-128-mp3",
    ),
    RadioStation(
        station_uuid="fallback-radioparadise",
        name="Radio Paradise Main",
        country="United States",
        genre="Rock",
        codec="MP3",
        bitrate=128,
        stream_url="https://stream.radioparadise.com/mp3-128",
    ),
    RadioStation(
        station_uuid="fallback-kusc",
        name="Classical KUSC",
        country="United States",
        genre="Classical",
        codec="MP3",
        bitrate=128,
        stream_url="https://kusc-ice.streamguys1.com/kusc-128k.mp3",
    ),
]


class RadioBrowserClient:
    """Serverless Radio Browser API client with DNS round-robin mirror failover and certifi TLS."""

    def __init__(
        self,
        mirrors: tuple[str, ...] = RADIO_BROWSER_MIRRORS,
        opener: Callable[..., Any] | None = None,
        dns_resolver: Callable[..., Any] | None = None,
    ) -> None:
        self.mirrors = mirrors
        self._lock = threading.Lock()
        self._rr_index = 0
        self._opener = opener or urllib.request.urlopen
        self._dns_resolver = dns_resolver or socket.getaddrinfo
        self._ssl_context = create_secure_ssl_context()
        self.last_mirror_used: str | None = None

    def _next_mirror_sequence(self) -> list[str]:
        with self._lock:
            start = self._rr_index % len(self.mirrors)
            self._rr_index = (self._rr_index + 1) % len(self.mirrors)
        return [self.mirrors[(start + i) % len(self.mirrors)] for i in range(len(self.mirrors))]

    def request_json(self, path: str, params: dict[str, Any] | None = None, timeout: float = 6.0) -> Any:
        query = urllib.parse.urlencode({k: v for k, v in (params or {}).items() if v not in ("", None)})
        suffix = f"?{query}" if query else ""
        errors: list[str] = []

        for mirror in self._next_mirror_sequence():
            try:
                # Verify DNS resolution before attempting HTTPS connection
                self._dns_resolver(mirror, 443, type=socket.SOCK_STREAM)
                url = enforce_https_url(f"https://{mirror}{path}{suffix}")
                req = urllib.request.Request(
                    url,
                    headers={
                        "User-Agent": "SmartDesk-OnlineRadio/1.0",
                        "Accept": "application/json",
                    },
                )
                with self._opener(req, context=self._ssl_context, timeout=timeout) as resp:
                    status = getattr(resp, "status", 200)
                    if status >= 400:
                        raise RuntimeError(f"HTTP {status} from {mirror}")
                    raw = resp.read().decode("utf-8")
                    self.last_mirror_used = mirror
                    return json.loads(raw)
            except Exception as exc:  # noqa: BLE001
                errors.append(f"{mirror}: {exc}")

        raise RuntimeError("All Radio Browser mirrors failed: " + " | ".join(errors))

    def fetch_countries(self, limit: int = 80) -> list[str]:
        data = self.request_json(
            "/json/countries",
            {"order": "stationcount", "reverse": "true", "limit": limit},
        )
        names = [str(row.get("name", "")).strip() for row in data if isinstance(row, dict)]
        return [n for n in names if n]

    def search_stations(
        self,
        query: str = "",
        country: str = "",
        genre: str = "",
        limit: int = 120,
    ) -> list[RadioStation]:
        if not query and not country and (not genre or genre == "All"):
            raw = self.request_json(
                f"/json/stations/topclick/{limit}",
                {"hidebroken": "true"},
            )
        else:
            params: dict[str, Any] = {
                "limit": limit,
                "hidebroken": "true",
                "order": "clickcount",
                "reverse": "true",
            }
            if query:
                params["name"] = query
            if country and country != "All Countries":
                params["country"] = country
            if genre and genre != "All":
                params["tag"] = genre.lower()
            raw = self.request_json("/json/stations/search", params)

        stations: list[RadioStation] = []
        for item in raw:
            if not isinstance(item, dict):
                continue
            stream_url = str(item.get("url_resolved") or item.get("url") or "").strip()
            if not stream_url:
                continue
            stations.append(
                RadioStation(
                    station_uuid=str(item.get("stationuuid") or stream_url),
                    name=str(item.get("name") or "Unknown Station").strip(),
                    country=str(item.get("country") or "Global").strip(),
                    genre=str(item.get("tags") or "General").split(",")[0].strip().title() or "General",
                    codec=str(item.get("codec") or "MP3").upper(),
                    bitrate=int(item.get("bitrate") or 0),
                    stream_url=stream_url,
                )
            )
        return stations


def validate_stream_url(url: str) -> str:
    """Validate that a user-supplied radio stream URL uses http:// or https:// with a host."""
    cleaned = url.strip()
    parsed = urllib.parse.urlparse(cleaned)
    if parsed.scheme.lower() not in ("http", "https") or not parsed.netloc:
        raise ValueError("Stream URL must start with http:// or https:// and include a valid host")
    return cleaned


class PlayButtonDelegate(QStyledItemDelegate):
    """Paints a crisp rounded Play/Playing pill button inside column 3."""

    def __init__(self, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._accent = QColor("#5C3A21")
        self._accent_text = QColor("#FFFDF9")
        self._btn_bg = QColor("#F9F3EA")
        self._btn_text = QColor("#2B1B10")
        self._border = QColor("#D8C5AE")

    def set_theme_colors(self, pal: ThemePalette) -> None:
        self._accent = QColor(pal.accent)
        self._accent_text = QColor(pal.accent_text)
        self._btn_bg = QColor(pal.button_bg)
        self._btn_text = QColor(pal.text_primary)
        self._border = QColor(pal.border)

    def paint(self, painter: QPainter, option: QStyleOptionViewItem, index: QModelIndex) -> None:
        painter.save()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        is_playing = bool(index.data(Qt.ItemDataRole.UserRole))
        pill = QRectF(option.rect.adjusted(6, 5, -6, -5))

        if is_playing:
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(self._accent)
            text_color = self._accent_text
            label = "❚❚ Playing"
        else:
            painter.setPen(QPen(self._border, 1.0))
            painter.setBrush(self._btn_bg)
            text_color = self._btn_text
            label = "▶ Play"

        painter.drawRoundedRect(pill, 10, 10)
        painter.setPen(text_color)
        f = QFont(option.font)
        f.setPointSize(9)
        f.setBold(True)
        painter.setFont(f)
        painter.drawText(pill, Qt.AlignmentFlag.AlignCenter, label)
        painter.restore()


class FavoriteStarDelegate(QStyledItemDelegate):
    """Paints a clickable gold/outline star icon inside column 4."""

    def __init__(self, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._muted = QColor("#7D5A40")

    def set_theme_colors(self, pal: ThemePalette) -> None:
        self._muted = QColor(pal.text_muted)

    def paint(self, painter: QPainter, option: QStyleOptionViewItem, index: QModelIndex) -> None:
        painter.save()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        is_fav = bool(index.data(Qt.ItemDataRole.UserRole))
        painter.setPen(QColor("#F59F00") if is_fav else self._muted)
        f = QFont(option.font)
        f.setPointSize(14)
        painter.setFont(f)
        painter.drawText(option.rect, Qt.AlignmentFlag.AlignCenter, "★" if is_fav else "☆")
        painter.restore()


class StationTableModel(QAbstractTableModel):
    """High-speed virtualized table model for Radio Browser station results."""

    HEADERS = ("Station", "Country", "Stream", "Play", "Fav")

    def __init__(self, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._stations: list[RadioStation] = []
        self._favorites: set[str] = set()
        self._playing_uuid: str | None = None

    def set_stations(self, stations: list[RadioStation]) -> None:
        self.beginResetModel()
        self._stations = list(stations)
        self.endResetModel()

    def set_favorites(self, fav_uuids: set[str]) -> None:
        self._favorites = set(fav_uuids)
        if self._stations:
            self.dataChanged.emit(
                self.index(0, 4),
                self.index(len(self._stations) - 1, 4),
            )

    def set_playing_uuid(self, uuid: str | None) -> None:
        self._playing_uuid = uuid
        if self._stations:
            self.dataChanged.emit(
                self.index(0, 3),
                self.index(len(self._stations) - 1, 3),
            )

    def station_at(self, row: int) -> RadioStation | None:
        if 0 <= row < len(self._stations):
            return self._stations[row]
        return None

    def rowCount(self, parent: QModelIndex = QModelIndex()) -> int:
        return 0 if parent.isValid() else len(self._stations)

    def columnCount(self, parent: QModelIndex = QModelIndex()) -> int:
        return 0 if parent.isValid() else len(self.HEADERS)

    def headerData(self, section: int, orientation: Qt.Orientation, role: int = Qt.ItemDataRole.DisplayRole) -> Any:
        if orientation == Qt.Orientation.Horizontal and role == Qt.ItemDataRole.DisplayRole:
            return self.HEADERS[section]
        return None

    def data(self, index: QModelIndex, role: int = Qt.ItemDataRole.DisplayRole) -> Any:
        if not index.isValid():
            return None
        station = self._stations[index.row()]
        col = index.column()

        if role == Qt.ItemDataRole.DisplayRole:
            if col == 0:
                return station.name
            if col == 1:
                return station.country or "Global"
            if col == 2:
                br = f"{station.bitrate} kbps" if station.bitrate else "Auto"
                return f"{station.codec} • {br}"
            if col == 3:
                return "Playing" if station.station_uuid == self._playing_uuid else "Play"
            if col == 4:
                return "★" if station.station_uuid in self._favorites else "☆"

        if role == Qt.ItemDataRole.UserRole:
            if col == 3:
                return station.station_uuid == self._playing_uuid
            if col == 4:
                return station.station_uuid in self._favorites

        if role == Qt.ItemDataRole.TextAlignmentRole and col in (2, 3, 4):
            return int(Qt.AlignmentFlag.AlignCenter)

        return None


class OnlineRadioModule(BaseModuleScreen):
    """Online Radio module with Radio Browser search, favorites, sleep timer, and auto-reconnect."""

    module_id = "radio"
    title = "Online Radio"
    subtitle = "Stream global internet radio stations with automatic failover & sleep timer"
    icon_name = "radio"

    def __init__(
        self,
        db: DatabaseManager,
        api_client: RadioBrowserClient | None = None,
        enable_multimedia: bool = True,
        auto_fetch: bool = True,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(db, parent)
        self.api_client = api_client or RadioBrowserClient()

        self._active_tab = "Browse"  # "Browse" | "Favorites"
        self._selected_genre = "All"
        self._selected_country = "All Countries"
        self._favorite_uuids: set[str] = set()

        self._current_station: RadioStation | None = None
        self._user_wants_play = False
        self._is_playing = False
        self._is_paused = False
        self._is_muted = False
        self._reconnect_attempts = 0
        self._sleep_remaining_secs = 0

        self._player = None
        self._audio_output = None
        if enable_multimedia and HAS_MULTIMEDIA and QMediaPlayer is not None and QAudioOutput is not None:
            try:
                self._audio_output = QAudioOutput(self)
                self._audio_output.setVolume(0.75)
                self._player = QMediaPlayer(self)
                self._player.setAudioOutput(self._audio_output)
                self._player.errorOccurred.connect(self._on_media_error)
                self._player.mediaStatusChanged.connect(self._on_media_status_changed)
            except Exception:  # noqa: BLE001
                self._player = None
                self._audio_output = None

        self._search_debounce = QTimer(self)
        self._search_debounce.setSingleShot(True)
        self._search_debounce.setInterval(350)
        self._search_debounce.timeout.connect(self.refresh_stations)

        self._reconnect_timer = QTimer(self)
        self._reconnect_timer.setSingleShot(True)
        self._reconnect_timer.setInterval(2000)
        self._reconnect_timer.timeout.connect(self._attempt_reconnect)

        self._sleep_timer = QTimer(self)
        self._sleep_timer.setInterval(1000)
        self._sleep_timer.timeout.connect(self._on_sleep_tick)

        self._build_ui()
        self._load_favorites_async()
        if auto_fetch:
            self._load_countries_async()
            self.refresh_stations()

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(20, 16, 20, 16)
        root.setSpacing(12)

        body = QHBoxLayout()
        body.setSpacing(14)

        # Left Sidebar: Browse / Favorites, Global Search, Country dropdown, Genre chips
        sidebar = QFrame()
        sidebar.setObjectName("PanelSurface")
        sidebar.setFixedWidth(265)
        sb_layout = QVBoxLayout(sidebar)
        sb_layout.setContentsMargins(14, 14, 14, 14)
        sb_layout.setSpacing(12)

        tab_row = QHBoxLayout()
        self._browse_tab_btn = QPushButton("Browse")
        self._browse_tab_btn.setObjectName("RadioTabBrowse")
        self._browse_tab_btn.setCheckable(True)
        self._browse_tab_btn.setChecked(True)
        self._browse_tab_btn.clicked.connect(lambda _c=False: self._switch_tab("Browse"))

        self._fav_tab_btn = QPushButton("Favorites")
        self._fav_tab_btn.setObjectName("RadioTabFavorites")
        self._fav_tab_btn.setCheckable(True)
        self._fav_tab_btn.clicked.connect(lambda _c=False: self._switch_tab("Favorites"))
        tab_row.addWidget(self._browse_tab_btn)
        tab_row.addWidget(self._fav_tab_btn)
        sb_layout.addLayout(tab_row)

        search_lbl = QLabel("Global Search")
        search_lbl.setObjectName("SecondaryLabel")
        sb_layout.addWidget(search_lbl)

        self._search_input = QLineEdit()
        self._search_input.setObjectName("RadioSearchInput")
        self._search_input.setPlaceholderText("Search station name...")
        self._search_input.textChanged.connect(lambda _t: self._search_debounce.start())
        sb_layout.addWidget(self._search_input)

        country_lbl = QLabel("Country")
        country_lbl.setObjectName("SecondaryLabel")
        sb_layout.addWidget(country_lbl)

        self._country_combo = QComboBox()
        self._country_combo.setObjectName("RadioCountryCombo")
        self._country_combo.addItem("All Countries")
        self._country_combo.currentTextChanged.connect(self._on_country_changed)
        sb_layout.addWidget(self._country_combo)

        genre_lbl = QLabel("Genre Filter")
        genre_lbl.setObjectName("SecondaryLabel")
        sb_layout.addWidget(genre_lbl)

        chips_grid = QGridLayout()
        chips_grid.setSpacing(6)
        self._genre_buttons: dict[str, QPushButton] = {}
        for idx, genre in enumerate(GENRE_CHIPS):
            chip = QPushButton(genre)
            chip.setCheckable(True)
            chip.setChecked(genre == "All")
            chip.setCursor(Qt.CursorShape.PointingHandCursor)
            chip.clicked.connect(lambda _c=False, g=genre: self._select_genre(g))
            self._genre_buttons[genre] = chip
            chips_grid.addWidget(chip, idx // 2, idx % 2)
        sb_layout.addLayout(chips_grid)

        sb_layout.addStretch(1)
        self._mirror_status_lbl = QLabel("API: Ready")
        self._mirror_status_lbl.setObjectName("MutedLabel")
        self._mirror_status_lbl.setWordWrap(True)
        sb_layout.addWidget(self._mirror_status_lbl)

        body.addWidget(sidebar)

        # Main Pane: Virtualized Station Table
        main_panel = QFrame()
        main_panel.setObjectName("PanelSurface")
        main_layout = QVBoxLayout(main_panel)
        main_layout.setContentsMargins(14, 14, 14, 14)
        main_layout.setSpacing(10)

        hdr_row = QHBoxLayout()
        self._pane_heading = QLabel("Top Global Stations")
        self._pane_heading.setObjectName("SecondaryLabel")
        self._add_stream_toggle_btn = QPushButton("+ Add Stream")
        self._add_stream_toggle_btn.setObjectName("RadioAddStreamToggle")
        self._add_stream_toggle_btn.setCheckable(True)
        self._add_stream_toggle_btn.clicked.connect(
            lambda checked: self._custom_stream_drawer.setVisible(checked)
        )
        self._count_lbl = QLabel("0 stations")
        self._count_lbl.setObjectName("MutedLabel")
        hdr_row.addWidget(self._pane_heading)
        hdr_row.addStretch(1)
        hdr_row.addWidget(self._add_stream_toggle_btn)
        hdr_row.addWidget(self._count_lbl)
        main_layout.addLayout(hdr_row)

        # Collapsible "+ Add Stream" custom station form
        self._custom_stream_drawer = QFrame()
        self._custom_stream_drawer.setObjectName("SegmentedSwitch")
        self._custom_stream_drawer.setVisible(False)
        cs_layout = QGridLayout(self._custom_stream_drawer)
        cs_layout.setContentsMargins(10, 10, 10, 10)
        cs_layout.setSpacing(8)

        self._custom_name_input = QLineEdit()
        self._custom_name_input.setObjectName("RadioCustomNameInput")
        self._custom_name_input.setPlaceholderText("Station Name (e.g. My Lo-Fi Stream)")

        self._custom_url_input = QLineEdit()
        self._custom_url_input.setObjectName("RadioCustomUrlInput")
        self._custom_url_input.setPlaceholderText("Stream URL (http:// or https://...)")

        self._custom_country_input = QLineEdit("Custom")
        self._custom_country_input.setObjectName("RadioCustomCountryInput")
        self._custom_country_input.setPlaceholderText("Country")

        self._custom_genre_input = QLineEdit("General")
        self._custom_genre_input.setObjectName("RadioCustomGenreInput")
        self._custom_genre_input.setPlaceholderText("Genre")

        save_stream_btn = QPushButton("Save & Add")
        save_stream_btn.setObjectName("AccentButton")
        attach_themed_icon(save_stream_btn, "save", role="accent_text")
        save_stream_btn.clicked.connect(self._on_add_custom_stream_clicked)

        self._custom_err_lbl = QLabel("")
        self._custom_err_lbl.setObjectName("MutedLabel")

        cs_layout.addWidget(self._custom_name_input, 0, 0)
        cs_layout.addWidget(self._custom_url_input, 0, 1, 1, 2)
        cs_layout.addWidget(self._custom_country_input, 1, 0)
        cs_layout.addWidget(self._custom_genre_input, 1, 1)
        cs_layout.addWidget(save_stream_btn, 1, 2)
        cs_layout.addWidget(self._custom_err_lbl, 2, 0, 1, 3)
        main_layout.addWidget(self._custom_stream_drawer)

        self._model = StationTableModel(self)
        self._table = QTableView()
        self._table.setObjectName("RadioStationTable")
        self._table.setModel(self._model)
        self._table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self._table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self._table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self._table.verticalHeader().setVisible(False)
        self._table.verticalHeader().setDefaultSectionSize(38)
        self._table.setShowGrid(False)
        self._table.setAlternatingRowColors(False)

        self._play_delegate = PlayButtonDelegate(self._table)
        self._fav_delegate = FavoriteStarDelegate(self._table)
        self._table.setItemDelegateForColumn(3, self._play_delegate)
        self._table.setItemDelegateForColumn(4, self._fav_delegate)

        header = self._table.horizontalHeader()
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        header.setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(2, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(3, QHeaderView.ResizeMode.Fixed)
        header.setSectionResizeMode(4, QHeaderView.ResizeMode.Fixed)
        self._table.setColumnWidth(3, 98)
        self._table.setColumnWidth(4, 54)

        self._table.clicked.connect(self._on_table_clicked)
        self._table.doubleClicked.connect(self._on_table_double_clicked)
        main_layout.addWidget(self._table, 1)

        body.addWidget(main_panel, 1)
        root.addLayout(body, 1)

        # Persistent Bottom Player Bar
        player_bar = QFrame()
        player_bar.setObjectName("PanelSurface")
        player_bar.setFixedHeight(78)
        pb_layout = QHBoxLayout(player_bar)
        pb_layout.setContentsMargins(16, 10, 16, 10)
        pb_layout.setSpacing(12)

        now_col = QVBoxLayout()
        now_col.setSpacing(2)
        self._now_title = QLabel("No station selected")
        self._now_title.setStyleSheet("font-size: 14px; font-weight: 700;")
        self._now_status = QLabel("Select a station to start streaming")
        self._now_status.setObjectName("MutedLabel")
        now_col.addWidget(self._now_title)
        now_col.addWidget(self._now_status)
        pb_layout.addLayout(now_col, 1)

        self._play_btn = QPushButton("Play")
        self._play_btn.setObjectName("AccentButton")
        attach_themed_icon(self._play_btn, "play", role="accent_text")
        self._play_btn.clicked.connect(self.play_current)

        self._pause_btn = QPushButton("Pause")
        attach_themed_icon(self._pause_btn, "pause")
        self._pause_btn.clicked.connect(self.pause_playback)

        self._stop_btn = QPushButton("Stop")
        attach_themed_icon(self._stop_btn, "stop")
        self._stop_btn.clicked.connect(self.stop_playback)

        self._mute_btn = QPushButton("Mute")
        self._mute_btn.setCheckable(True)
        self._mute_btn.clicked.connect(self._toggle_mute)

        self._volume_slider = QSlider(Qt.Orientation.Horizontal)
        self._volume_slider.setRange(0, 100)
        self._volume_slider.setValue(75)
        self._volume_slider.setFixedWidth(105)
        self._volume_slider.valueChanged.connect(self._on_volume_changed)

        sleep_lbl = QLabel("Sleep:")
        sleep_lbl.setObjectName("MutedLabel")
        self._sleep_combo = QComboBox()
        self._sleep_combo.setObjectName("RadioSleepCombo")
        self._sleep_combo.setMinimumWidth(85)
        for label, secs in SLEEP_TIMER_OPTIONS:
            self._sleep_combo.addItem(label, userData=secs)
        self._sleep_combo.currentIndexChanged.connect(self._on_sleep_selected)

        self._sleep_countdown_lbl = QLabel("")
        self._sleep_countdown_lbl.setObjectName("MutedLabel")

        pb_layout.addWidget(self._play_btn)
        pb_layout.addWidget(self._pause_btn)
        pb_layout.addWidget(self._stop_btn)
        pb_layout.addWidget(self._mute_btn)
        pb_layout.addWidget(self._volume_slider)
        pb_layout.addWidget(sleep_lbl)
        pb_layout.addWidget(self._sleep_combo)
        pb_layout.addWidget(self._sleep_countdown_lbl)

        root.addWidget(player_bar)

    def create_action_controls(self) -> list[QWidget]:
        refresh_btn = QPushButton("Refresh Stations")
        attach_themed_icon(refresh_btn, "refresh")
        refresh_btn.clicked.connect(self.refresh_stations)
        return [refresh_btn]

    def _switch_tab(self, tab: str) -> None:
        self._active_tab = tab
        self._browse_tab_btn.setChecked(tab == "Browse")
        self._fav_tab_btn.setChecked(tab == "Favorites")
        self._pane_heading.setText("Favorite Stations" if tab == "Favorites" else "Browse Stations")
        self.refresh_stations()

    def _on_country_changed(self, country: str) -> None:
        self._selected_country = country or "All Countries"
        if self._active_tab == "Browse":
            self.refresh_stations()

    def _select_genre(self, genre: str) -> None:
        self._selected_genre = genre
        for name, btn in self._genre_buttons.items():
            btn.setChecked(name == genre)
        if self._active_tab == "Browse":
            self.refresh_stations()

    def _load_countries_async(self) -> None:
        submit_task(
            self.api_client.fetch_countries,
            on_success=self._populate_countries,
            on_error=lambda _e: None,
        )

    def _populate_countries(self, countries: list[str]) -> None:
        current = self._country_combo.currentText()
        self._country_combo.blockSignals(True)
        self._country_combo.clear()
        self._country_combo.addItem("All Countries")
        for c in countries:
            self._country_combo.addItem(c)
        idx = self._country_combo.findText(current)
        self._country_combo.setCurrentIndex(max(0, idx))
        self._country_combo.blockSignals(False)

    def _load_favorites_async(self) -> None:
        submit_task(
            lambda: self.db.query_all(
                "SELECT station_uuid, name, country, genre, codec, bitrate, stream_url FROM radio_favorites ORDER BY name ASC"
            ),
            on_success=self._on_favorites_loaded,
        )

    def _on_favorites_loaded(self, rows: list[dict]) -> None:
        self._favorite_uuids.update(str(r["station_uuid"]) for r in rows)
        self._model.set_favorites(self._favorite_uuids)
        if self._active_tab == "Favorites":
            self._apply_favorite_rows(rows)

    def _apply_favorite_rows(self, rows: list[dict]) -> None:
        stations = [
            RadioStation(
                station_uuid=str(r["station_uuid"]),
                name=str(r["name"]),
                country=str(r.get("country", "")),
                genre=str(r.get("genre", "")),
                codec=str(r.get("codec", "MP3")),
                bitrate=int(r.get("bitrate", 0)),
                stream_url=str(r["stream_url"]),
            )
            for r in rows
        ]
        self._model.set_stations(stations)
        self._count_lbl.setText(f"{len(stations)} favorites")

    def refresh_stations(self) -> None:
        if self._active_tab == "Favorites":
            query = self._search_input.text().strip().lower()

            def _load_favs() -> list[dict]:
                rows = self.db.query_all(
                    "SELECT station_uuid, name, country, genre, codec, bitrate, stream_url FROM radio_favorites ORDER BY name ASC"
                )
                if query:
                    rows = [r for r in rows if query in str(r["name"]).lower()]
                return rows

            submit_task(_load_favs, on_success=self._apply_favorite_rows)
            return

        query = self._search_input.text().strip()
        country = self._selected_country
        genre = self._selected_genre
        self._mirror_status_lbl.setText("API: Fetching stations...")

        def _fetch() -> tuple[str | None, list[RadioStation]]:
            custom_rows = self._query_custom_stations(query, country, genre)
            stations = self.api_client.search_stations(query=query, country=country, genre=genre)
            merged = custom_rows + [s for s in stations if s.station_uuid not in {c.station_uuid for c in custom_rows}]
            return self.api_client.last_mirror_used, merged

        def _done(res: tuple[str | None, list[RadioStation]]) -> None:
            mirror, stations = res
            self._model.set_stations(stations)
            self._count_lbl.setText(f"{len(stations)} stations")
            self._mirror_status_lbl.setText(f"API: {mirror or 'Connected'}")

        def _err(_msg: str) -> None:
            # Offline / unreachable fallback (includes saved custom streams!)
            custom_rows = self._query_custom_stations(query, country, genre)
            filtered = list(FALLBACK_STATIONS)
            if query:
                filtered = [s for s in filtered if query.lower() in s.name.lower()]
            if genre and genre != "All":
                filtered = [s for s in filtered if genre.lower() in s.genre.lower()]
            merged = custom_rows + filtered
            self._model.set_stations(merged)
            self._count_lbl.setText(f"{len(merged)} fallback stations")
            self._mirror_status_lbl.setText("API: Offline (using local presets)")

        submit_task(_fetch, on_success=_done, on_error=_err)

    def _query_custom_stations(self, query: str, country: str, genre: str) -> list[RadioStation]:
        rows = self.db.query_all(
            "SELECT station_uuid, name, country, genre, codec, bitrate, stream_url FROM radio_stations ORDER BY id DESC"
        )
        out: list[RadioStation] = []
        for r in rows:
            name = str(r["name"])
            c_name = str(r.get("country") or "Custom")
            g_name = str(r.get("genre") or "General")
            if query and query.lower() not in name.lower():
                continue
            if country and country != "All Countries" and country.lower() != c_name.lower():
                continue
            if genre and genre != "All" and genre.lower() not in g_name.lower():
                continue
            out.append(
                RadioStation(
                    station_uuid=str(r.get("station_uuid") or f"custom-{r['stream_url']}"),
                    name=name,
                    country=c_name,
                    genre=g_name,
                    codec=str(r.get("codec") or "STREAM"),
                    bitrate=int(r.get("bitrate") or 0),
                    stream_url=str(r["stream_url"]),
                )
            )
        return out

    def _on_add_custom_stream_clicked(self) -> None:
        name = self._custom_name_input.text().strip()
        url = self._custom_url_input.text().strip()
        country = self._custom_country_input.text().strip() or "Custom"
        genre = self._custom_genre_input.text().strip() or "General"
        try:
            self.add_custom_stream(name=name, stream_url=url, country=country, genre=genre)
        except ValueError as exc:
            self._custom_err_lbl.setText(str(exc))
            return
        self._custom_name_input.clear()
        self._custom_url_input.clear()
        self._custom_err_lbl.setText(f"Added: {name}")

    def add_custom_stream(
        self,
        name: str,
        stream_url: str,
        country: str = "Custom",
        genre: str = "General",
    ) -> RadioStation:
        if not name.strip():
            raise ValueError("Station Name is required")
        valid_url = validate_stream_url(stream_url)
        clean_name = name.strip()
        clean_country = country.strip() or "Custom"
        clean_genre = genre.strip() or "General"
        digest = hashlib.sha256(f"{clean_name}|{valid_url}".encode("utf-8")).hexdigest()[:12]
        station_uuid = f"custom-{digest}"
        station = RadioStation(
            station_uuid=station_uuid,
            name=clean_name,
            country=clean_country,
            genre=clean_genre,
            codec="STREAM",
            bitrate=0,
            stream_url=valid_url,
        )
        self._favorite_uuids.add(station_uuid)
        self._model.set_favorites(self._favorite_uuids)
        now = datetime.now(timezone.utc).isoformat()

        def _persist() -> None:
            self.db.execute(
                """
                INSERT INTO radio_stations (station_uuid, name, country, genre, codec, bitrate, stream_url, is_favorite, created_at)
                VALUES (?, ?, ?, ?, 'STREAM', 0, ?, 1, ?)
                """,
                (station_uuid, clean_name, clean_country, clean_genre, valid_url, now),
            )
            self.db.execute(
                """
                INSERT INTO radio_favorites (station_uuid, name, country, genre, codec, bitrate, stream_url, created_at)
                VALUES (?, ?, ?, ?, 'STREAM', 0, ?, ?)
                ON CONFLICT(station_uuid) DO UPDATE SET
                    name = excluded.name,
                    country = excluded.country,
                    genre = excluded.genre,
                    stream_url = excluded.stream_url
                """,
                (station_uuid, clean_name, clean_country, clean_genre, valid_url, now),
            )

        submit_task(_persist, on_success=lambda _r: self.refresh_stations())
        return station

    def apply_theme(self, palette: ThemePalette) -> None:
        self._play_delegate.set_theme_colors(palette)
        self._fav_delegate.set_theme_colors(palette)
        self._table.viewport().update()

    def _on_table_clicked(self, index: QModelIndex) -> None:
        station = self._model.station_at(index.row())
        if station is None:
            return
        if index.column() == 3:
            if self._is_playing and self._current_station and self._current_station.station_uuid == station.station_uuid:
                self.stop_playback()
            else:
                self.play_station(station)
        elif index.column() == 4:
            self.toggle_favorite(station)

    def _on_table_double_clicked(self, index: QModelIndex) -> None:
        station = self._model.station_at(index.row())
        if station is not None:
            self.play_station(station)

    def toggle_favorite(self, station: RadioStation) -> None:
        is_fav = station.station_uuid in self._favorite_uuids
        if is_fav:
            self._favorite_uuids.discard(station.station_uuid)
            submit_task(
                self.db.execute,
                "DELETE FROM radio_favorites WHERE station_uuid = ?",
                (station.station_uuid,),
                on_success=lambda _r: self._after_fav_toggle(),
            )
        else:
            self._favorite_uuids.add(station.station_uuid)
            submit_task(
                self.db.execute,
                """
                INSERT INTO radio_favorites (station_uuid, name, country, genre, codec, bitrate, stream_url, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(station_uuid) DO UPDATE SET
                    name = excluded.name,
                    stream_url = excluded.stream_url
                """,
                (
                    station.station_uuid,
                    station.name,
                    station.country,
                    station.genre,
                    station.codec,
                    station.bitrate,
                    station.stream_url,
                    datetime.now(timezone.utc).isoformat(),
                ),
                on_success=lambda _r: self._after_fav_toggle(),
            )
        self._model.set_favorites(self._favorite_uuids)

    def _after_fav_toggle(self) -> None:
        if self._active_tab == "Favorites":
            self.refresh_stations()

    def play_station(self, station: RadioStation) -> None:
        self._current_station = station
        self._user_wants_play = True
        self._reconnect_attempts = 0
        self._reconnect_timer.stop()
        self._start_stream(station)

    def play_current(self) -> None:
        if self._current_station is not None:
            self._user_wants_play = True
            self._reconnect_attempts = 0
            if self._is_paused and self._player is not None:
                self._player.play()
                self._is_playing = True
                self._is_paused = False
                self._now_status.setText("Playing")
                self._model.set_playing_uuid(self._current_station.station_uuid)
                self.background_status_changed.emit(self.module_id, self.background_status())
            else:
                self._start_stream(self._current_station)
            return

        first = self._model.station_at(0) or (FALLBACK_STATIONS[0] if FALLBACK_STATIONS else None)
        if first is not None:
            self.play_station(first)

    def start_playback(self) -> None:
        """Compatibility helper for starting playback of selected/default station."""
        self.play_current()

    def _start_stream(self, station: RadioStation) -> None:
        if self._player is not None:
            self._player.setSource(QUrl(station.stream_url))
            self._player.play()

        self._is_playing = True
        self._is_paused = False
        self._now_title.setText(station.name)
        self._now_status.setText(f"Playing • {station.codec} {station.bitrate or ''} kbps".strip())
        self._model.set_playing_uuid(station.station_uuid)
        self.background_status_changed.emit(self.module_id, self.background_status())

    def pause_playback(self) -> None:
        if not self._is_playing:
            return
        if self._player is not None:
            self._player.pause()
        self._is_playing = False
        self._is_paused = True
        self._user_wants_play = False
        self._reconnect_timer.stop()
        self._now_status.setText("Paused")
        self.background_status_changed.emit(self.module_id, "")

    def stop_playback(self) -> None:
        self._user_wants_play = False
        self._reconnect_timer.stop()
        self._reconnect_attempts = 0
        if self._player is not None:
            self._player.stop()
        self._is_playing = False
        self._is_paused = False
        self._model.set_playing_uuid(None)
        if self._current_station is not None:
            self._now_status.setText("Stopped")
        self.background_status_changed.emit(self.module_id, "")

    def _toggle_mute(self, checked: bool) -> None:
        self._is_muted = checked
        self._mute_btn.setText("Unmute" if checked else "Mute")
        if self._audio_output is not None:
            self._audio_output.setMuted(checked)

    def _on_volume_changed(self, value: int) -> None:
        if self._audio_output is not None:
            self._audio_output.setVolume(max(0.0, min(1.0, value / 100.0)))

    def _on_sleep_selected(self, index: int) -> None:
        secs = self._sleep_combo.itemData(index)
        if not isinstance(secs, int) or secs <= 0:
            self._sleep_timer.stop()
            self._sleep_remaining_secs = 0
            self._sleep_countdown_lbl.setText("")
            return
        self._sleep_remaining_secs = secs
        self._update_sleep_label()
        self._sleep_timer.start()

    def _on_sleep_tick(self) -> None:
        if self._sleep_remaining_secs <= 1:
            self._sleep_timer.stop()
            self._sleep_remaining_secs = 0
            self._sleep_countdown_lbl.setText("")
            self._sleep_combo.blockSignals(True)
            self._sleep_combo.setCurrentIndex(0)
            self._sleep_combo.blockSignals(False)
            self.stop_playback()
            self._now_status.setText("Stopped by Sleep Timer")
            return
        self._sleep_remaining_secs -= 1
        self._update_sleep_label()

    def _update_sleep_label(self) -> None:
        mins, secs = divmod(self._sleep_remaining_secs, 60)
        self._sleep_countdown_lbl.setText(f"{mins:02d}:{secs:02d}")

    def _on_media_error(self, _error: object, error_string: str) -> None:
        self.handle_stream_drop(error_string)

    def _on_media_status_changed(self, status: object) -> None:
        if not self._user_wants_play or QMediaPlayer is None:
            return
        if status in (
            QMediaPlayer.MediaStatus.EndOfMedia,
            QMediaPlayer.MediaStatus.InvalidMedia,
        ):
            self.handle_stream_drop("Stream ended unexpectedly")

    def handle_stream_drop(self, reason: str = "Stream dropped") -> None:
        """Schedule up to 3 automatic reconnection attempts on unexpected stream drops."""
        if not self._user_wants_play or self._current_station is None:
            return
        if self._reconnect_attempts < MAX_RECONNECT_ATTEMPTS:
            self._reconnect_attempts += 1
            self._now_status.setText(
                f"Reconnecting ({self._reconnect_attempts}/{MAX_RECONNECT_ATTEMPTS})... ({reason})"
            )
            self._reconnect_timer.start()
        else:
            self._is_playing = False
            self._user_wants_play = False
            self._model.set_playing_uuid(None)
            self._now_status.setText(
                f"Stream disconnected after {MAX_RECONNECT_ATTEMPTS} retries"
            )
            self.background_status_changed.emit(self.module_id, "")

    def _attempt_reconnect(self) -> None:
        if self._user_wants_play and self._current_station is not None:
            if self._player is not None:
                self._player.setSource(QUrl(self._current_station.stream_url))
                self._player.play()
            self._is_playing = True
            self.background_status_changed.emit(self.module_id, self.background_status())

    def background_status(self) -> str:
        if self._is_playing:
            return "Online Radio Playing"
        return ""

    def shutdown(self) -> None:
        self._sleep_timer.stop()
        self._reconnect_timer.stop()
        self.stop_playback()
