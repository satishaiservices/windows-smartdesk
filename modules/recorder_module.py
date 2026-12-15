"""Sound Recorder module with sounddevice capture, live waveform, and ffmpeg converter."""

from __future__ import annotations

import os
import subprocess
import sys
import tempfile
import threading
import wave
from collections import deque
from datetime import datetime, timezone
from pathlib import Path

import imageio_ffmpeg
import numpy as np
import sounddevice as sd
from PySide6.QtCore import Qt, QTimer, QUrl
from PySide6.QtGui import QColor, QFont, QPainter, QPaintEvent
from PySide6.QtWidgets import (
    QAbstractItemView,
    QButtonGroup,
    QCheckBox,
    QComboBox,
    QFileDialog,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QHeaderView,
    QInputDialog,
    QLabel,
    QLineEdit,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QSlider,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from core.database import DatabaseManager
from core.paths import get_user_data_dir
from core.security import sanitize_file_path
from core.theme_manager import (
    DEFAULT_THEME_NAME,
    THEMES,
    ThemePalette,
    attach_themed_icon,
    recolor_widget_icons,
)
from core.workers import submit_task
from modules.base import BaseModuleScreen

try:
    from PySide6.QtMultimedia import (
        QAudioFormat,
        QAudioOutput,
        QAudioSource,
        QMediaDevices,
        QMediaPlayer,
    )

    HAS_MULTIMEDIA = True
except Exception:  # noqa: BLE001
    QAudioFormat = None  # type: ignore[assignment]
    QAudioOutput = None  # type: ignore[assignment]
    QAudioSource = None  # type: ignore[assignment]
    QMediaDevices = None  # type: ignore[assignment]
    QMediaPlayer = None  # type: ignore[assignment]
    HAS_MULTIMEDIA = False


RECORDINGS_DIR = get_user_data_dir() / "recordings"
SAMPLE_RATE = 48_000
CHANNELS = 1

CODEC_ARGS: dict[str, list[str]] = {
    "ogg": ["-c:a", "libopus"],
    "m4a": ["-c:a", "aac"],
    "mp3": ["-c:a", "libmp3lame"],
    "wav": ["-c:a", "pcm_s16le"],
}

RECORDER_FORMAT_LABELS: dict[str, str] = {
    "ogg": ".ogg (Opus)",
    "m4a": ".m4a (AAC)",
    "mp3": ".mp3 (LAME)",
    "wav": ".wav (PCM)",
}

RECORDER_FONT_SCALES: dict[str, tuple[int, int]] = {
    "Small": (9, 24),
    "Medium": (10, 28),
    "Large": (12, 34),
}


def estimate_mb_per_min(fmt: str, bitrate: str = "128k") -> float:
    """Return estimated storage consumption in MB/min for the given audio format and bitrate."""
    clean_fmt = fmt.lower().lstrip(".")
    if clean_fmt == "wav":
        return 10.1
    digits = "".join(ch for ch in str(bitrate) if ch.isdigit())
    kbps = float(digits) if digits else 128.0
    factor = kbps / 128.0
    base_rates = {
        "ogg": 0.17,
        "m4a": 0.48,
        "mp3": 0.96,
    }
    rate = base_rates.get(clean_fmt, 0.96) * factor
    return round(rate, 2)


def format_storage_rate_label(fmt: str, bitrate: str = "128k") -> str:
    """Format e.g. '.ogg (Opus) — ~0.17 MB/min' for UI badges and dropdowns."""
    clean_fmt = fmt.lower().lstrip(".")
    title = RECORDER_FORMAT_LABELS.get(clean_fmt, f".{clean_fmt}")
    rate = estimate_mb_per_min(clean_fmt, bitrate)
    rate_str = f"{rate:.1f}" if clean_fmt == "wav" else f"{rate:.2f}"
    return f"{title} — ~{rate_str} MB/min"


def decode_to_temp_wav(src_path: Path, dst_wav: Path | None = None) -> Path:
    """Decode any supported audio recording (.ogg/.m4a/.mp3/.wav/.flac) to PCM .wav for reliable playback."""
    safe_src = sanitize_file_path(
        src_path,
        allowed_extensions=(".wav", ".ogg", ".opus", ".mp3", ".m4a", ".flac"),
    )
    if dst_wav is None:
        fd, tmp_name = tempfile.mkstemp(prefix="smartdesk_play_", suffix=".wav")
        os.close(fd)
        target = Path(tmp_name)
    else:
        target = sanitize_file_path(dst_wav, allowed_extensions=(".wav",))

    ffmpeg_exe = imageio_ffmpeg.get_ffmpeg_exe()
    cmd = [
        ffmpeg_exe,
        "-y",
        "-i",
        str(safe_src),
        "-vn",
        "-acodec",
        "pcm_s16le",
        "-ar",
        "44100",
        "-ac",
        "2",
        str(target),
    ]
    proc = subprocess.run(
        cmd,
        capture_output=True,
        text=True,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    if proc.returncode != 0:
        raise RuntimeError(f"ffmpeg decode failed ({proc.returncode}): {proc.stderr.strip()}")
    return target


def generate_next_recording_stem(target_dir: Path, today: datetime | None = None) -> str:
    """Return the next YYYYMMDD_REC0xx filename stem for today's recordings."""
    day_prefix = (today or datetime.now()).strftime("%Y%m%d") + "_REC"
    max_seq = 0
    if target_dir.exists():
        for entry in target_dir.iterdir():
            if not entry.is_file():
                continue
            stem = entry.stem
            if stem.startswith(day_prefix):
                tail = stem[len(day_prefix):]
                if tail.isdigit():
                    max_seq = max(max_seq, int(tail))
    return f"{day_prefix}{max_seq + 1:03d}"


def apply_highpass_noise_filter(
    samples: np.ndarray,
    prev_x: float = 0.0,
    prev_y: float = 0.0,
    alpha: float = 0.985,
    gate_threshold: float = 0.004,
) -> tuple[np.ndarray, float, float]:
    """Apply a fast 1st-order high-pass filter (~80 Hz) plus soft noise gate."""
    if samples.size == 0:
        return samples, prev_x, prev_y

    out = np.empty_like(samples, dtype=np.float32)
    x_prev = prev_x
    y_prev = prev_y
    for i in range(samples.shape[0]):
        x = float(samples[i])
        y = alpha * (y_prev + x - x_prev)
        x_prev = x
        y_prev = y
        out[i] = 0.0 if abs(y) < gate_threshold else y
    return out, x_prev, y_prev


def convert_audio_file(
    src_path: Path,
    dst_path: Path,
    target_format: str,
    bitrate: str = "128k",
) -> Path:
    """Transcode a local audio file into .ogg (Opus), .m4a (AAC), or .mp3 using bundled ffmpeg."""
    safe_src = sanitize_file_path(
        src_path,
        allowed_extensions=(".wav", ".ogg", ".mp3", ".m4a", ".flac"),
    )
    safe_dst = sanitize_file_path(
        dst_path,
        allowed_extensions=(".ogg", ".m4a", ".mp3", ".wav"),
    )
    fmt = target_format.lower().lstrip(".")
    if fmt not in CODEC_ARGS:
        raise ValueError(f"Unsupported target format: {target_format}")

    safe_dst.parent.mkdir(parents=True, exist_ok=True)
    ffmpeg_exe = imageio_ffmpeg.get_ffmpeg_exe()
    cmd = [
        ffmpeg_exe,
        "-y",
        "-i",
        str(safe_src),
        "-vn",
        *CODEC_ARGS[fmt],
    ]
    if fmt != "wav":
        cmd.extend(["-b:a", bitrate])
    cmd.append(str(safe_dst))
    proc = subprocess.run(
        cmd,
        capture_output=True,
        text=True,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    if proc.returncode != 0:
        raise RuntimeError(f"ffmpeg failed ({proc.returncode}): {proc.stderr.strip()}")
    return safe_dst


def _format_hms(seconds: int) -> str:
    hrs, rem = divmod(max(0, seconds), 3600)
    mins, secs = divmod(rem, 60)
    return f"{hrs:02d}:{mins:02d}:{secs:02d}"


def _format_mmss(seconds: float) -> str:
    total = max(0, int(round(seconds)))
    mins, secs = divmod(total, 60)
    return f"{mins:02d}:{secs:02d}"


def _format_size(size_bytes: int) -> str:
    if size_bytes <= 0:
        return "0 KB"
    if size_bytes < 1024 * 1024:
        return f"{max(1, size_bytes // 1024)} KB"
    return f"{size_bytes / (1024 * 1024):.1f} MB"


def _probe_audio_duration(file_path: Path) -> float:
    """Estimate audio duration in seconds via wave or bundled ffmpeg stderr."""
    if file_path.suffix.lower() == ".wav":
        try:
            with wave.open(str(file_path), "rb") as wf:
                frames = wf.getnframes()
                rate = wf.getframerate() or SAMPLE_RATE
                return float(frames) / float(rate)
        except Exception:  # noqa: BLE001
            pass
    try:
        ffmpeg_exe = imageio_ffmpeg.get_ffmpeg_exe()
        proc = subprocess.run(
            [ffmpeg_exe, "-i", str(file_path)],
            capture_output=True,
            text=True,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        for line in proc.stderr.splitlines():
            if "Duration:" in line:
                part = line.split("Duration:", 1)[1].split(",", 1)[0].strip()
                hms = part.split(":")
                if len(hms) == 3:
                    return int(hms[0]) * 3600 + int(hms[1]) * 60 + float(hms[2])
    except Exception:  # noqa: BLE001
        pass
    return 0.0


class WaveformVisualizer(QWidget):
    """Real-time vertical bar waveform display painted with QPainter."""

    def __init__(self, max_bars: int = 80, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._bars: deque[float] = deque([0.02] * max_bars, maxlen=max_bars)
        self._accent = QColor("#5C3A21")
        self._bg = QColor("#EFE5D6")
        self.setMinimumHeight(88)
        self.setMaximumHeight(110)

    def set_colors(self, bg_hex: str, accent_hex: str) -> None:
        self._bg = QColor(bg_hex)
        self._accent = QColor(accent_hex)
        self.update()

    def push_amplitude(self, level: float) -> None:
        clamped = max(0.02, min(1.0, float(level)))
        self._bars.append(clamped)
        self.update()

    def reset(self) -> None:
        self._bars = deque([0.02] * self._bars.maxlen, maxlen=self._bars.maxlen)
        self.update()

    def paintEvent(self, _event: QPaintEvent) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)

        rect = self.rect()
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(self._bg)
        painter.drawRoundedRect(rect, 10, 10)

        bars = list(self._bars)
        if not bars:
            return
        w = max(1, rect.width() - 16)
        h = max(1, rect.height() - 16)
        step = w / len(bars)
        bar_w = max(2.0, step * 0.62)
        cy = rect.height() / 2.0

        painter.setBrush(self._accent)
        for idx, amp in enumerate(bars):
            bar_h = max(4.0, amp * h)
            x = 8.0 + idx * step
            y = cy - bar_h / 2.0
            painter.drawRoundedRect(int(x), int(y), int(bar_w), int(bar_h), 2, 2)


class SoundRecorderModule(BaseModuleScreen):
    """Sound Recorder with Basic/Advance modes, live waveform, ffmpeg converter, and playback."""

    module_id = "recorder"
    title = "Sound Recorder"
    subtitle = "Low-latency voice capture, live waveform & audio format converter"
    icon_name = "recorder"

    def __init__(
        self,
        db: DatabaseManager,
        enable_multimedia: bool = True,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(db, parent)
        self._mode = "Basic"  # "Basic" | "Advance"
        self._is_recording = False
        self._is_paused = False
        self._elapsed_seconds = 0

        self._pcm_lock = threading.Lock()
        self._pcm_chunks: list[np.ndarray] = []
        self._captured_pcm_bytes = 0
        self._latest_rms = 0.02
        self._hp_prev_x = 0.0
        self._hp_prev_y = 0.0
        self._stream: sd.InputStream | None = None
        self._qt_audio_source = None
        self._qt_audio_io = None
        self._enable_multimedia = enable_multimedia
        self._all_recording_rows: list[dict] = []

        saved_font_size = self.db.get_setting("recorder_font_size", "Medium") or "Medium"
        self._font_size_preset = saved_font_size if saved_font_size in RECORDER_FONT_SCALES else "Medium"
        self._last_palette: ThemePalette = THEMES[DEFAULT_THEME_NAME].day

        self._player = None
        self._audio_output = None
        self._scrubbing = False
        self._playing_path: str | None = None
        self._playing_raw_path: str | None = None
        self._active_playback_temp_wav: Path | None = None
        self._tried_wav_fallback = False
        self._playback_gen = 0
        self._font_size_combo: QComboBox | None = None
        if enable_multimedia and HAS_MULTIMEDIA and QMediaPlayer is not None and QAudioOutput is not None:
            try:
                self._audio_output = QAudioOutput(self)
                self._audio_output.setVolume(0.85)
                self._player = QMediaPlayer(self)
                self._player.setAudioOutput(self._audio_output)
                self._player.positionChanged.connect(self._on_playback_position)
                self._player.durationChanged.connect(self._on_playback_duration)
                self._player.playbackStateChanged.connect(self._on_playback_state)
                self._player.errorOccurred.connect(self._on_player_error)
                self._player.mediaStatusChanged.connect(self._on_player_media_status)
            except Exception:  # noqa: BLE001
                self._player = None
                self._audio_output = None

        self._mode_buttons: dict[str, QPushButton] = {}
        self._mode_group = QButtonGroup(self)
        self._mode_group.setExclusive(True)

        self._elapsed_timer = QTimer(self)
        self._elapsed_timer.setInterval(1000)
        self._elapsed_timer.timeout.connect(self._on_elapsed_tick)

        self._wave_timer = QTimer(self)
        self._wave_timer.setInterval(40)
        self._wave_timer.timeout.connect(self._on_wave_tick)

        self._build_ui()
        self._apply_recorder_font_scale(self._font_size_preset)
        self._refresh_input_devices()
        self._load_recordings_async()

    def create_action_controls(self) -> list[QWidget]:
        """Internal mode switcher (Basic/Advance) plus Font Size selector."""
        wrap = QFrame(self)
        wrap.setObjectName("SegmentedSwitch")
        row = QHBoxLayout(wrap)
        row.setContentsMargins(3, 3, 3, 3)
        row.setSpacing(2)

        for mode_name in ("Basic", "Advance"):
            btn = QPushButton(mode_name)
            btn.setObjectName(f"RecorderMode_{mode_name}")
            btn.setCheckable(True)
            btn.setProperty("segmented", True)
            btn.setChecked(mode_name == self._mode)
            btn.setCursor(Qt.CursorShape.PointingHandCursor)
            if mode_name == "Advance":
                attach_themed_icon(btn, "equalizer", size=14)
            btn.clicked.connect(lambda _c=False, m=mode_name: self.set_recorder_mode(m))
            self._mode_group.addButton(btn)
            self._mode_buttons[mode_name] = btn
            row.addWidget(btn)

        font_lbl = QLabel("Font Size:")
        font_lbl.setObjectName("MutedLabel")
        self._font_size_combo = QComboBox(self)
        self._font_size_combo.setObjectName("RecorderFontSizeCombo")
        self._font_size_combo.setMinimumWidth(95)
        self._font_size_combo.addItems(list(RECORDER_FONT_SCALES.keys()))
        self._font_size_combo.setCurrentText(self._font_size_preset)
        self._font_size_combo.currentTextChanged.connect(self.set_font_size_preset)

        return [wrap, font_lbl, self._font_size_combo]

    def _build_ui(self) -> None:
        outer_root = QVBoxLayout(self)
        outer_root.setContentsMargins(0, 0, 0, 0)
        outer_root.setSpacing(0)

        self._body_scroll = QScrollArea()
        self._body_scroll.setObjectName("RecorderBodyScroll")
        self._body_scroll.setWidgetResizable(True)
        self._body_scroll.setFrameShape(QFrame.Shape.NoFrame)
        self._body_scroll.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        self._body_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)

        scroll_content = QWidget()
        root = QVBoxLayout(scroll_content)
        root.setContentsMargins(20, 16, 20, 20)
        root.setSpacing(14)

        # Top capture panel
        cap_card = QFrame()
        cap_card.setObjectName("PanelSurface")
        cap_layout = QVBoxLayout(cap_card)
        cap_layout.setContentsMargins(18, 16, 18, 16)
        cap_layout.setSpacing(12)

        self._waveform = WaveformVisualizer()
        cap_layout.addWidget(self._waveform)

        ctrl_row = QHBoxLayout()
        ctrl_row.setSpacing(10)

        time_col = QVBoxLayout()
        time_col.setSpacing(2)
        timer_font = QFont("Consolas", 22, QFont.Weight.Bold)
        timer_font.setStyleHint(QFont.StyleHint.Monospace)
        timer_font.setStyleStrategy(QFont.StyleStrategy.PreferAntialias)
        self._timer_label = QLabel("00:00:00")
        self._timer_label.setObjectName("RecorderTimerLabel")
        self._timer_label.setFont(timer_font)
        self._timer_label.setStyleSheet('font-size: 28px; font-weight: 800; font-family: Consolas, "Cascadia Mono", monospace;')
        self._state_label = QLabel("Ready (.ogg Opus)")
        self._state_label.setObjectName("MutedLabel")
        self._storage_rate_lbl = QLabel("Format: OGG Opus (~0.17 MB/min)   •   Captured: 0.0 KB")
        self._storage_rate_lbl.setObjectName("StatusPill")
        time_col.addWidget(self._timer_label)
        time_col.addWidget(self._state_label)
        time_col.addWidget(self._storage_rate_lbl, alignment=Qt.AlignmentFlag.AlignLeft)
        ctrl_row.addLayout(time_col, 1)

        self._record_btn = QPushButton("Record")
        self._record_btn.setObjectName("AccentButton")
        attach_themed_icon(self._record_btn, "play", role="accent_text")
        self._record_btn.clicked.connect(self.start_recording)

        self._pause_btn = QPushButton("Pause")
        self._pause_btn.setEnabled(False)
        attach_themed_icon(self._pause_btn, "pause")
        self._pause_btn.clicked.connect(self.toggle_pause)

        self._stop_btn = QPushButton("Stop & Save")
        self._stop_btn.setEnabled(False)
        attach_themed_icon(self._stop_btn, "stop")
        self._stop_btn.clicked.connect(self.stop_recording)

        self._discard_btn = QPushButton("Discard")
        self._discard_btn.setObjectName("DangerButton")
        self._discard_btn.setProperty("danger", True)
        self._discard_btn.setEnabled(False)
        attach_themed_icon(self._discard_btn, "delete", role="danger")
        self._discard_btn.clicked.connect(self.discard_recording)

        ctrl_row.addWidget(self._record_btn)
        ctrl_row.addWidget(self._pause_btn)
        ctrl_row.addWidget(self._stop_btn)
        ctrl_row.addWidget(self._discard_btn)
        cap_layout.addLayout(ctrl_row)
        root.addWidget(cap_card)

        # Advance Mode panel (hidden in Basic mode)
        self._advance_panel = QFrame()
        self._advance_panel.setObjectName("PanelSurface")
        adv_layout = QVBoxLayout(self._advance_panel)
        adv_layout.setContentsMargins(18, 14, 18, 16)
        adv_layout.setSpacing(12)

        # Top section: Capture Settings
        cap_settings_box = QWidget()
        cs_grid = QGridLayout(cap_settings_box)
        cs_grid.setContentsMargins(0, 0, 0, 0)
        cs_grid.setHorizontalSpacing(12)
        cs_grid.setVerticalSpacing(10)

        self._mic_combo = QComboBox()
        self._mic_combo.setObjectName("RecorderMicCombo")
        self._mic_combo.setMinimumHeight(32)
        self._noise_filter_chk = QCheckBox("Noise Suppression / High-Pass Filter (80 Hz)")
        self._noise_filter_chk.setObjectName("RecorderNoiseFilterChk")

        self._format_combo = QComboBox()
        self._format_combo.setObjectName("RecorderFormatCombo")
        self._format_combo.setMinimumHeight(32)
        self._bitrate_combo = QComboBox()
        self._bitrate_combo.setObjectName("RecorderBitrateCombo")
        self._bitrate_combo.setMinimumHeight(32)
        self._bitrate_combo.addItems(["64k", "96k", "128k", "192k", "256k", "320k"])
        self._bitrate_combo.setCurrentText("128k")
        self._populate_format_combo()
        self._format_combo.currentIndexChanged.connect(lambda _i: self._update_storage_rate_label())
        self._bitrate_combo.currentTextChanged.connect(self._on_bitrate_changed)

        cs_hdr = QLabel("Capture Settings")
        cs_hdr.setObjectName("SecondaryLabel")
        cs_grid.addWidget(cs_hdr, 0, 0, 1, 4)
        cs_grid.addWidget(QLabel("Microphone:"), 1, 0)
        cs_grid.addWidget(self._mic_combo, 1, 1)
        cs_grid.addWidget(QLabel("Format:"), 1, 2)
        cs_grid.addWidget(self._format_combo, 1, 3)
        cs_grid.addWidget(QLabel("Bitrate:"), 2, 0)
        cs_grid.addWidget(self._bitrate_combo, 2, 1)
        cs_grid.addWidget(self._noise_filter_chk, 2, 2, 1, 2)
        cs_grid.setColumnStretch(1, 1)
        cs_grid.setColumnStretch(3, 1)
        adv_layout.addWidget(cap_settings_box)

        adv_div = QFrame()
        adv_div.setFrameShape(QFrame.Shape.HLine)
        adv_div.setFrameShadow(QFrame.Shadow.Sunken)
        adv_layout.addWidget(adv_div)

        # Bottom section: Responsive Audio Format Converter QGridLayout (zero overlap)
        conv_box = QWidget()
        conv_grid = QGridLayout(conv_box)
        conv_grid.setContentsMargins(0, 2, 0, 14)
        conv_grid.setHorizontalSpacing(12)
        conv_grid.setVerticalSpacing(10)

        conv_hdr_row = QHBoxLayout()
        conv_hdr = QLabel("Audio Format Converter")
        conv_hdr.setObjectName("SecondaryLabel")
        self._conv_status_lbl = QLabel("Ready")
        self._conv_status_lbl.setObjectName("MutedLabel")
        conv_hdr_row.addWidget(conv_hdr)
        conv_hdr_row.addStretch(1)
        conv_hdr_row.addWidget(self._conv_status_lbl)
        conv_grid.addLayout(conv_hdr_row, 0, 0, 1, 3)

        # Row 1: Source File
        self._conv_src_input = QLineEdit()
        self._conv_src_input.setObjectName("RecorderConvertSrcInput")
        self._conv_src_input.setReadOnly(True)
        self._conv_src_input.setMinimumHeight(32)
        self._conv_src_input.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self._conv_src_input.setPlaceholderText("Select .wav, .ogg, .mp3, .m4a, .flac...")
        self._conv_src_input.textChanged.connect(self._sync_default_convert_dest)

        self._conv_browse_btn = QPushButton("Browse Source...")
        self._conv_browse_btn.setObjectName("RecorderBrowseSourceBtn")
        self._conv_browse_btn.setMinimumWidth(135)
        self._conv_browse_btn.setMinimumHeight(32)
        self._conv_browse_btn.setStyleSheet("padding: 6px 14px;")
        self._conv_browse_btn.clicked.connect(self._browse_convert_source)

        conv_grid.addWidget(QLabel("Source File:"), 1, 0)
        conv_grid.addWidget(self._conv_src_input, 1, 1)
        conv_grid.addWidget(self._conv_browse_btn, 1, 2)

        # Row 2: Destination
        self._conv_dst_input = QLineEdit()
        self._conv_dst_input.setObjectName("RecorderConvertDestInput")
        self._conv_dst_input.setReadOnly(True)
        self._conv_dst_input.setMinimumHeight(32)
        self._conv_dst_input.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self._conv_dst_input.setPlaceholderText("Output file path (auto-filled or Save As...)")

        self._conv_save_as_btn = QPushButton("Save As...")
        self._conv_save_as_btn.setObjectName("RecorderSaveAsBtn")
        self._conv_save_as_btn.setMinimumWidth(135)
        self._conv_save_as_btn.setMinimumHeight(32)
        self._conv_save_as_btn.setStyleSheet("padding: 6px 14px;")
        self._conv_save_as_btn.clicked.connect(self._browse_convert_dest)

        conv_grid.addWidget(QLabel("Destination:"), 2, 0)
        conv_grid.addWidget(self._conv_dst_input, 2, 1)
        conv_grid.addWidget(self._conv_save_as_btn, 2, 2)

        # Row 3: Target Format + Target Bitrate + Add to Library + Convert Audio
        self._conv_target_fmt = QComboBox()
        self._conv_target_fmt.setMinimumHeight(32)
        self._conv_target_fmt.addItems(["ogg", "m4a", "mp3", "wav"])
        self._conv_target_fmt.currentTextChanged.connect(lambda _t: self._sync_default_convert_dest())
        self._conv_bitrate = QComboBox()
        self._conv_bitrate.setMinimumHeight(32)
        self._conv_bitrate.addItems(["96k", "128k", "192k", "256k", "320k"])
        self._conv_bitrate.setCurrentText("128k")

        self._conv_add_lib_chk = QCheckBox("Add to Recordings Library")
        self._conv_add_lib_chk.setObjectName("RecorderAddLibChk")
        self._conv_add_lib_chk.setChecked(True)

        fmt_opts_row = QHBoxLayout()
        fmt_opts_row.setSpacing(10)
        fmt_opts_row.addWidget(self._conv_target_fmt)
        fmt_opts_row.addWidget(QLabel("Bitrate:"))
        fmt_opts_row.addWidget(self._conv_bitrate)
        fmt_opts_row.addWidget(self._conv_add_lib_chk)
        fmt_opts_row.addStretch(1)

        self._conv_run_btn = QPushButton("Convert Audio")
        self._conv_run_btn.setObjectName("AccentButton")
        self._conv_run_btn.setMinimumWidth(155)
        self._conv_run_btn.setMinimumHeight(34)
        self._conv_run_btn.setStyleSheet("padding: 6px 16px;")
        attach_themed_icon(self._conv_run_btn, "convert", role="accent_text")
        self._conv_run_btn.clicked.connect(self.run_audio_conversion)

        conv_grid.addWidget(QLabel("Target Format:"), 3, 0)
        conv_grid.addLayout(fmt_opts_row, 3, 1)
        conv_grid.addWidget(self._conv_run_btn, 3, 2)
        conv_grid.setColumnStretch(1, 1)

        adv_layout.addWidget(conv_box)

        self._advance_panel.setVisible(False)
        root.addWidget(self._advance_panel)

        # Recordings Library + Search Bar + Structured Table + Inline Playback Scrub Bar
        lib_card = QFrame()
        lib_card.setObjectName("PanelSurface")
        lib_layout = QVBoxLayout(lib_card)
        lib_layout.setContentsMargins(16, 14, 16, 14)
        lib_layout.setSpacing(10)

        lib_hdr_row = QHBoxLayout()
        lib_hdr = QLabel("Recordings Library")
        lib_hdr.setObjectName("SecondaryLabel")
        self._lib_search_input = QLineEdit()
        self._lib_search_input.setObjectName("RecorderLibrarySearch")
        self._lib_search_input.setPlaceholderText("Search recordings...")
        self._lib_search_input.setMaximumWidth(230)
        self._lib_search_input.textChanged.connect(self._filter_recordings_table)

        rename_btn = QPushButton("Rename")
        attach_themed_icon(rename_btn, "edit")
        rename_btn.clicked.connect(self.rename_selected_recording)
        reveal_btn = QPushButton("Reveal in Folder")
        reveal_btn.clicked.connect(self.reveal_selected_recording)
        delete_btn = QPushButton("Delete")
        delete_btn.setObjectName("DangerButton")
        delete_btn.setProperty("danger", True)
        attach_themed_icon(delete_btn, "delete", role="danger")
        delete_btn.clicked.connect(self.delete_selected_recording)
        lib_hdr_row.addWidget(lib_hdr)
        lib_hdr_row.addSpacing(12)
        lib_hdr_row.addWidget(self._lib_search_input)
        lib_hdr_row.addStretch(1)
        lib_hdr_row.addWidget(rename_btn)
        lib_hdr_row.addWidget(reveal_btn)
        lib_hdr_row.addWidget(delete_btn)
        lib_layout.addLayout(lib_hdr_row)

        self._recordings_table = QTableWidget(0, 6)
        self._recordings_table.setObjectName("RecordingsTable")
        self._recordings_table.setMinimumHeight(240)
        self._recordings_table.setVerticalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
        self._recordings_table.setHorizontalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
        self._recordings_table.setHorizontalHeaderLabels(["Filename", "Format", "Duration", "Size", "Date", "Action"])
        self._recordings_table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self._recordings_table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self._recordings_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self._recordings_table.verticalHeader().setVisible(False)
        self._recordings_table.setShowGrid(False)
        tbl_hdr = self._recordings_table.horizontalHeader()
        tbl_hdr.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        for col_idx in (1, 2, 3, 4, 5):
            tbl_hdr.setSectionResizeMode(col_idx, QHeaderView.ResizeMode.ResizeToContents)
        self._recordings_table.itemDoubleClicked.connect(lambda _i: self.toggle_library_playback())
        lib_layout.addWidget(self._recordings_table, 1)

        # Inline Audio Playback Scrub Bar
        scrub_row = QHBoxLayout()
        scrub_row.setSpacing(10)
        self._lib_play_btn = QPushButton("Play")
        self._lib_play_btn.setObjectName("AccentButton")
        attach_themed_icon(self._lib_play_btn, "play", role="accent_text")
        self._lib_play_btn.clicked.connect(self.toggle_library_playback)

        self._lib_stop_btn = QPushButton("Stop")
        attach_themed_icon(self._lib_stop_btn, "stop")
        self._lib_stop_btn.clicked.connect(self.stop_library_playback)

        self._scrub_slider = QSlider(Qt.Orientation.Horizontal)
        self._scrub_slider.setRange(0, 0)
        self._scrub_slider.sliderPressed.connect(lambda: setattr(self, "_scrubbing", True))
        self._scrub_slider.sliderReleased.connect(self._on_scrub_released)

        self._scrub_time_lbl = QLabel("00:00 / 00:00")
        self._scrub_time_lbl.setObjectName("MutedLabel")

        scrub_row.addWidget(self._lib_play_btn)
        scrub_row.addWidget(self._lib_stop_btn)
        scrub_row.addWidget(self._scrub_slider, 1)
        scrub_row.addWidget(self._scrub_time_lbl)
        lib_layout.addLayout(scrub_row)

        root.addWidget(lib_card, 1)
        self._body_scroll.setWidget(scroll_content)
        outer_root.addWidget(self._body_scroll, 1)

    def set_recorder_mode(self, mode: str) -> None:
        if mode not in ("Basic", "Advance"):
            return
        self._mode = mode
        for name, btn in self._mode_buttons.items():
            btn.blockSignals(True)
            btn.setChecked(name == mode)
            btn.blockSignals(False)
        self._advance_panel.setVisible(mode == "Advance")
        self._update_storage_rate_label()

    @property
    def recorder_mode(self) -> str:
        return self._mode

    def _populate_format_combo(self) -> None:
        selected_fmt = self._format_combo.currentData() or "ogg"
        bitrate = self._bitrate_combo.currentText() or "128k"
        self._format_combo.blockSignals(True)
        self._format_combo.clear()
        for fmt in ("ogg", "m4a", "mp3", "wav"):
            self._format_combo.addItem(format_storage_rate_label(fmt, bitrate), userData=fmt)
        idx = self._format_combo.findData(selected_fmt)
        self._format_combo.setCurrentIndex(max(0, idx))
        self._format_combo.blockSignals(False)

    def _on_bitrate_changed(self, _text: str) -> None:
        self._populate_format_combo()
        self._update_storage_rate_label()

    def _update_storage_rate_label(self) -> None:
        fmt = self._selected_output_format()
        bitrate = self._selected_bitrate()
        rate = estimate_mb_per_min(fmt, bitrate)
        rate_str = f"{rate:.1f}" if fmt == "wav" else f"{rate:.2f}"
        if fmt == "ogg":
            badge = f"Format: OGG Opus (~{rate_str} MB/min)"
        else:
            badge = f"Format: {RECORDER_FORMAT_LABELS.get(fmt, fmt)} (~{rate_str} MB/min)"

        # Live estimated captured bytes based on elapsed capture or PCM buffer
        est_bytes = int((rate * 1024.0 * 1024.0 / 60.0) * float(self._elapsed_seconds))
        if self._captured_pcm_bytes > 0 and fmt == "wav":
            est_bytes = max(est_bytes, self._captured_pcm_bytes // 2)
        if est_bytes <= 0:
            cap_str = "0.0 KB"
        elif est_bytes < 1024 * 1024:
            cap_str = f"{est_bytes / 1024.0:.1f} KB"
        else:
            cap_str = f"{est_bytes / (1024.0 * 1024.0):.2f} MB"
        self._storage_rate_lbl.setText(f"{badge}   •   Captured: {cap_str}")

    def set_font_size_preset(self, preset: str) -> None:
        """Apply readable Segoe UI / Consolas font scaling across Sound Recorder."""
        if preset not in RECORDER_FONT_SCALES:
            return
        self._font_size_preset = preset
        self._apply_recorder_font_scale(preset)
        submit_task(self.db.set_setting, "recorder_font_size", preset)

    def _apply_recorder_font_scale(self, preset: str) -> None:
        body_pt, timer_px = RECORDER_FONT_SCALES.get(preset, (10, 28))
        ui_font = QFont("Segoe UI", body_pt)
        ui_font.setStyleStrategy(QFont.StyleStrategy.PreferAntialias)
        self.setFont(ui_font)
        for child in self.findChildren(QWidget):
            if child is self._timer_label:
                continue
            f = QFont(ui_font)
            if child.objectName() in ("SecondaryLabel",):
                f.setWeight(QFont.Weight.DemiBold)
                f.setPointSize(body_pt + 1)
            elif child.objectName() == "MutedLabel":
                f.setPointSize(max(9, body_pt - 1))
            child.setFont(f)

        t_font = QFont("Consolas", timer_px)
        t_font.setStyleHint(QFont.StyleHint.Monospace)
        t_font.setStyleStrategy(QFont.StyleStrategy.PreferAntialias)
        t_font.setBold(True)
        self._timer_label.setFont(t_font)
        self._timer_label.setStyleSheet(
            f'font-size: {timer_px}px; font-weight: 800; font-family: Consolas, "Cascadia Mono", monospace;'
        )
        self._recordings_table.verticalHeader().setDefaultSectionSize(max(36, body_pt * 3 + 8))

    def apply_theme(self, palette: ThemePalette) -> None:
        self._last_palette = palette
        super().apply_theme(palette)
        self._waveform.set_colors(palette.bg_secondary, palette.accent)
        self._timer_label.setStyleSheet(
            f'color: {palette.text_primary}; font-size: {RECORDER_FONT_SCALES[self._font_size_preset][1]}px; '
            f'font-weight: 800; font-family: Consolas, "Cascadia Mono", monospace;'
        )

    def _refresh_input_devices(self) -> None:
        self._mic_combo.clear()
        self._mic_combo.addItem("System Default", userData=None)
        try:
            devices = sd.query_devices()
            for idx, dev in enumerate(devices):
                if int(dev.get("max_input_channels", 0)) > 0:
                    self._mic_combo.addItem(f"{dev['name']}", userData=idx)
        except Exception:  # noqa: BLE001
            pass

    def _process_pcm_chunk(self, chunk: np.ndarray) -> None:
        if not self._is_recording or self._is_paused or chunk.size == 0:
            return
        if self._mode == "Advance" and self._noise_filter_chk.isChecked():
            chunk, self._hp_prev_x, self._hp_prev_y = apply_highpass_noise_filter(
                chunk,
                self._hp_prev_x,
                self._hp_prev_y,
            )
        rms = float(np.sqrt(np.mean(np.square(chunk)))) if chunk.size else 0.0
        with self._pcm_lock:
            self._pcm_chunks.append(chunk)
            self._captured_pcm_bytes += int(chunk.nbytes)
            self._latest_rms = min(1.0, rms * 6.0)

    def _audio_callback(self, indata: np.ndarray, _frames: int, _time_info: object, _status: object) -> None:
        chunk = np.array(indata[:, 0], dtype=np.float32, copy=True)
        self._process_pcm_chunk(chunk)

    def _start_qaudiosource_fallback(self) -> bool:
        """Fallback to PySide6 QAudioSource if sounddevice/PortAudio fails."""
        if not (self._enable_multimedia and HAS_MULTIMEDIA and QAudioSource and QAudioFormat and QMediaDevices):
            return False
        try:
            devices = QMediaDevices.audioInputs()
            if not devices:
                return False
            dev = QMediaDevices.defaultAudioInput()
            fmt = QAudioFormat()
            fmt.setSampleRate(SAMPLE_RATE)
            fmt.setChannelCount(CHANNELS)
            fmt.setSampleFormat(QAudioFormat.SampleFormat.Int16)
            if not dev.isFormatSupported(fmt):
                fmt = dev.preferredFormat()
            self._qt_audio_source = QAudioSource(dev, fmt, self)
            self._qt_audio_io = self._qt_audio_source.start()
            if self._qt_audio_io is None:
                self._qt_audio_source = None
                return False
            self._qt_audio_io.readyRead.connect(self._on_qt_audio_ready_read)
            return True
        except Exception:  # noqa: BLE001
            self._qt_audio_source = None
            self._qt_audio_io = None
            return False

    def _on_qt_audio_ready_read(self) -> None:
        if self._qt_audio_io is None:
            return
        raw = bytes(self._qt_audio_io.readAll())
        if not raw:
            return
        arr = np.frombuffer(raw, dtype=np.int16).astype(np.float32) / 32768.0
        self._process_pcm_chunk(arr)

    def start_recording(self) -> None:
        if self._is_recording:
            return
        RECORDINGS_DIR.mkdir(parents=True, exist_ok=True)
        with self._pcm_lock:
            self._pcm_chunks.clear()
            self._latest_rms = 0.02
        self._hp_prev_x = 0.0
        self._hp_prev_y = 0.0
        self._reset_capture_display()

        device_idx = self._mic_combo.currentData() if self._mode == "Advance" else None
        try:
            self._stream = sd.InputStream(
                samplerate=SAMPLE_RATE,
                channels=CHANNELS,
                dtype="float32",
                device=device_idx,
                blocksize=1024,
                callback=self._audio_callback,
            )
            self._stream.start()
            mic_note = ""
        except Exception:  # noqa: BLE001
            self._stream = None
            if self._start_qaudiosource_fallback():
                mic_note = " (QtAudioSource)"
            else:
                mic_note = " (no hardware mic detected)"

        self._is_recording = True
        self._is_paused = False
        self._elapsed_timer.start()
        self._wave_timer.start()

        self._record_btn.setEnabled(False)
        self._pause_btn.setEnabled(True)
        self._pause_btn.setText("Pause")
        self._stop_btn.setEnabled(True)
        self._discard_btn.setEnabled(True)
        fmt = self._selected_output_format()
        self._state_label.setText(f"Recording (.{fmt}){mic_note}")
        self.background_status_changed.emit(self.module_id, self.background_status())

    def toggle_pause(self) -> None:
        if not self._is_recording:
            return
        if self._is_paused:
            self._is_paused = False
            self._pause_btn.setText("Pause")
            self._state_label.setText(f"Recording (.{self._selected_output_format()})")
        else:
            self._is_paused = True
            self._pause_btn.setText("Resume")
            self._state_label.setText("Paused")
        self.background_status_changed.emit(self.module_id, self.background_status())

    def _selected_output_format(self) -> str:
        if self._mode == "Basic":
            return "ogg"
        data = self._format_combo.currentData()
        if isinstance(data, str) and data:
            return data
        txt = self._format_combo.currentText().strip()
        for fmt in ("ogg", "m4a", "mp3", "wav"):
            if txt.startswith(f".{fmt}") or txt == fmt:
                return fmt
        return "ogg"

    def _selected_bitrate(self) -> str:
        if self._mode == "Basic":
            return "128k"
        return self._bitrate_combo.currentText() or "128k"

    def _stop_capture_stream(self) -> list[np.ndarray]:
        self._elapsed_timer.stop()
        self._wave_timer.stop()
        if self._stream is not None:
            try:
                self._stream.stop()
                self._stream.close()
            except Exception:  # noqa: BLE001
                pass
            self._stream = None
        if self._qt_audio_source is not None:
            try:
                self._qt_audio_source.stop()
            except Exception:  # noqa: BLE001
                pass
            self._qt_audio_source = None
            self._qt_audio_io = None
        self._is_recording = False
        self._is_paused = False
        self._record_btn.setEnabled(True)
        self._pause_btn.setEnabled(False)
        self._pause_btn.setText("Pause")
        self._stop_btn.setEnabled(False)
        self._discard_btn.setEnabled(False)
        self.background_status_changed.emit(self.module_id, "")
        with self._pcm_lock:
            chunks = list(self._pcm_chunks)
            self._pcm_chunks.clear()
        return chunks

    def _reset_capture_display(self) -> None:
        self._elapsed_seconds = 0
        self._captured_pcm_bytes = 0
        self._timer_label.setText("00:00:00")
        self._waveform.reset()
        self._update_storage_rate_label()

    def discard_recording(self) -> None:
        if not self._is_recording:
            return
        self._stop_capture_stream()
        self._reset_capture_display()
        self._state_label.setText("Recording discarded")

    def stop_recording(self) -> None:
        if not self._is_recording:
            return
        duration = float(self._elapsed_seconds)
        fmt = self._selected_output_format()
        bitrate = self._selected_bitrate()
        chunks = self._stop_capture_stream()
        self._reset_capture_display()
        self._state_label.setText("Encoding & saving in background...")

        def _encode_and_store() -> list[dict]:
            RECORDINGS_DIR.mkdir(parents=True, exist_ok=True)
            stem = generate_next_recording_stem(RECORDINGS_DIR)
            tmp_wav = RECORDINGS_DIR / f".{stem}_tmp.wav"
            final_path = RECORDINGS_DIR / f"{stem}.{fmt}"

            if chunks:
                pcm = np.concatenate(chunks)
            else:
                # Ensure valid silent audio frame if no mic device produced samples
                pcm = np.zeros(int(SAMPLE_RATE * max(0.2, min(duration, 1.0))), dtype=np.float32)

            int16_pcm = np.clip(pcm * 32767.0, -32768.0, 32767.0).astype(np.int16)
            with wave.open(str(tmp_wav), "wb") as wf:
                wf.setnchannels(CHANNELS)
                wf.setsampwidth(2)
                wf.setframerate(SAMPLE_RATE)
                wf.writeframes(int16_pcm.tobytes())

            try:
                convert_audio_file(tmp_wav, final_path, fmt, bitrate=bitrate)
            finally:
                if tmp_wav.exists():
                    tmp_wav.unlink(missing_ok=True)

            size_bytes = final_path.stat().st_size if final_path.exists() else 0
            self.db.execute(
                "INSERT INTO recordings (title, file_path, duration_seconds, format, size_bytes, created_at) VALUES (?, ?, ?, ?, ?, ?)",
                (final_path.name, str(final_path), duration, fmt, size_bytes, datetime.now(timezone.utc).isoformat()),
            )
            return self._query_all_recordings()

        def _done(rows: list[dict]) -> None:
            self._reset_capture_display()
            self._state_label.setText("Saved recording")
            self._populate_recordings(rows)
            if self._recordings_table.rowCount() > 0:
                self._recordings_table.scrollToTop()
                self._recordings_table.selectRow(0)

        submit_task(
            _encode_and_store,
            on_success=_done,
            on_error=lambda err: self._state_label.setText(f"Save error: {err.splitlines()[0]}"),
        )

    def _on_elapsed_tick(self) -> None:
        if self._is_recording and not self._is_paused:
            self._elapsed_seconds += 1
            self._timer_label.setText(_format_hms(self._elapsed_seconds))
            self._update_storage_rate_label()

    def _on_wave_tick(self) -> None:
        if not self._is_recording or self._is_paused:
            return
        with self._pcm_lock:
            lvl = self._latest_rms
        self._waveform.push_amplitude(lvl)

    # Audio Format Converter (Advance mode)
    def _browse_convert_source(self) -> None:
        path, _ = QFileDialog.getOpenFileName(
            self,
            "Select Audio File to Convert",
            str(RECORDINGS_DIR),
            "Audio Files (*.wav *.ogg *.mp3 *.m4a *.flac);;All Files (*.*)",
        )
        if path:
            self._conv_src_input.setText(path)
            self._sync_default_convert_dest()

    def _sync_default_convert_dest(self) -> None:
        src_txt = self._conv_src_input.text().strip()
        if not src_txt:
            return
        src_path = Path(src_txt)
        fmt = self._conv_target_fmt.currentText() or "ogg"
        self._conv_dst_input.setText(str(src_path.with_name(f"{src_path.stem}_converted.{fmt}")))

    def _browse_convert_dest(self) -> None:
        fmt = self._conv_target_fmt.currentText() or "ogg"
        suggested = self._conv_dst_input.text().strip() or str(RECORDINGS_DIR / f"converted.{fmt}")
        out_path, _ = QFileDialog.getSaveFileName(
            self,
            "Save Converted Audio As",
            suggested,
            f"Audio File (*.{fmt});;All Files (*.*)",
        )
        if out_path:
            self._conv_dst_input.setText(out_path)

    def run_audio_conversion(self) -> None:
        src_txt = self._conv_src_input.text().strip()
        if not src_txt:
            return
        src_path = Path(src_txt)
        if not src_path.exists():
            self._conv_status_lbl.setText("Source file not found")
            return

        fmt = self._conv_target_fmt.currentText()
        bitrate = self._conv_bitrate.currentText()
        dst_txt = self._conv_dst_input.text().strip()
        dst_path = Path(dst_txt) if dst_txt else src_path.with_name(f"{src_path.stem}_converted.{fmt}")
        add_to_library = self._conv_add_lib_chk.isChecked()
        self._conv_run_btn.setEnabled(False)
        self._conv_status_lbl.setText(f"Converting to .{fmt}...")

        def _convert() -> tuple[str, list[dict] | None]:
            out = convert_audio_file(src_path, dst_path, fmt, bitrate=bitrate)
            if add_to_library:
                dur = _probe_audio_duration(out)
                size_bytes = out.stat().st_size if out.exists() else 0
                self.db.execute(
                    "INSERT INTO recordings (title, file_path, duration_seconds, format, size_bytes, created_at) VALUES (?, ?, ?, ?, ?, ?)",
                    (out.name, str(out), dur, fmt, size_bytes, datetime.now(timezone.utc).isoformat()),
                )
                return out.name, self._query_all_recordings()
            return out.name, None

        def _done(res: tuple[str, list[dict] | None]) -> None:
            out_name, rows = res
            self._conv_run_btn.setEnabled(True)
            self._conv_status_lbl.setText(f"Done: {out_name}")
            if rows is not None:
                self._populate_recordings(rows)
                if self._recordings_table.rowCount() > 0:
                    self._recordings_table.scrollToTop()
                    self._recordings_table.selectRow(0)

        def _err(msg: str) -> None:
            self._conv_run_btn.setEnabled(True)
            self._conv_status_lbl.setText(f"Error: {msg.splitlines()[0]}")

        submit_task(_convert, on_success=_done, on_error=_err)

    # Recordings Library & Playback
    def _query_all_recordings(self) -> list[dict]:
        return self.db.query_all(
            "SELECT id, title, file_path, duration_seconds, format, size_bytes, created_at FROM recordings ORDER BY id DESC"
        )

    def _load_recordings_async(self) -> None:
        submit_task(self._query_all_recordings, on_success=self._populate_recordings)

    def _populate_recordings(self, rows: list[dict]) -> None:
        self._all_recording_rows = list(rows)
        self._filter_recordings_table()

    def _filter_recordings_table(self) -> None:
        query = self._lib_search_input.text().strip().lower()
        filtered = [
            r for r in self._all_recording_rows
            if not query or query in str(r.get("title", "")).lower() or query in str(r.get("format", "")).lower()
        ]
        self._recordings_table.setRowCount(0)
        for row_idx, row in enumerate(filtered):
            self._recordings_table.insertRow(row_idx)
            fpath = Path(str(row["file_path"]))
            fmt = str(row.get("format") or fpath.suffix.lstrip(".") or "ogg").upper()
            dur_str = _format_mmss(float(row.get("duration_seconds") or 0.0))
            size_bytes = int(row.get("size_bytes") or (fpath.stat().st_size if fpath.exists() else 0))
            date_str = str(row.get("created_at") or "")[:10] or "-"

            name_item = QTableWidgetItem(str(row["title"]))
            name_item.setData(Qt.ItemDataRole.UserRole, row)
            fmt_item = QTableWidgetItem(fmt)
            fmt_item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
            dur_item = QTableWidgetItem(dur_str)
            dur_item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
            size_item = QTableWidgetItem(_format_size(size_bytes))
            size_item.setTextAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
            date_item = QTableWidgetItem(date_str)
            date_item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)

            self._recordings_table.setItem(row_idx, 0, name_item)
            self._recordings_table.setItem(row_idx, 1, fmt_item)
            self._recordings_table.setItem(row_idx, 2, dur_item)
            self._recordings_table.setItem(row_idx, 3, size_item)
            self._recordings_table.setItem(row_idx, 4, date_item)

            is_active = self._playing_raw_path == str(fpath) and self._is_player_playing()
            row_play_btn = QPushButton("Pause" if is_active else "Play")
            row_play_btn.setObjectName("AccentButton" if is_active else "CompactButton")
            attach_themed_icon(
                row_play_btn,
                "pause" if is_active else "play",
                role="accent_text" if is_active else "text_primary",
                size=14,
                palette=self._last_palette,
            )
            row_play_btn.clicked.connect(
                lambda _c=False, r_idx=row_idx, r_data=row: self._on_row_play_clicked(r_idx, r_data)
            )
            self._recordings_table.setCellWidget(row_idx, 5, row_play_btn)

    def _is_player_playing(self) -> bool:
        return bool(
            self._player is not None
            and QMediaPlayer is not None
            and self._player.playbackState() == QMediaPlayer.PlaybackState.PlayingState
        )

    def _refresh_row_play_buttons(self) -> None:
        is_playing = self._is_player_playing()
        for r_idx in range(self._recordings_table.rowCount()):
            item = self._recordings_table.item(r_idx, 0)
            btn = self._recordings_table.cellWidget(r_idx, 5)
            if item is None or not isinstance(btn, QPushButton):
                continue
            data = item.data(Qt.ItemDataRole.UserRole) or {}
            active = is_playing and self._playing_raw_path == str(data.get("file_path", ""))
            btn.setText("Pause" if active else "Play")
            btn.setObjectName("AccentButton" if active else "CompactButton")
            attach_themed_icon(
                btn,
                "pause" if active else "play",
                role="accent_text" if active else "text_primary",
                size=14,
                palette=self._last_palette,
            )

    def _on_row_play_clicked(self, row_idx: int, row_data: dict) -> None:
        self._recordings_table.selectRow(row_idx)
        if self._playing_raw_path == str(row_data.get("file_path", "")) and self._player is not None and QMediaPlayer is not None:
            if self._player.playbackState() in (
                QMediaPlayer.PlaybackState.PlayingState,
                QMediaPlayer.PlaybackState.PausedState,
            ):
                self.toggle_library_playback()
                return
        self.play_recording_data(row_data)

    def _cleanup_temp_playback_wav(self) -> None:
        tmp = self._active_playback_temp_wav
        self._active_playback_temp_wav = None
        if tmp is not None:
            try:
                tmp.unlink(missing_ok=True)
            except Exception:  # noqa: BLE001
                pass

    def _selected_recording(self) -> dict | None:
        row = self._recordings_table.currentRow()
        if row < 0:
            return None
        item = self._recordings_table.item(row, 0)
        if item is None:
            return None
        data = item.data(Qt.ItemDataRole.UserRole)
        return data if isinstance(data, dict) else None

    def toggle_library_playback(self) -> None:
        selected = self._selected_recording()
        if self._player is None:
            return
        if selected is not None and str(selected.get("file_path", "")) != self._playing_raw_path:
            self.play_recording_data(selected)
            return
        if QMediaPlayer is not None and self._player.playbackState() == QMediaPlayer.PlaybackState.PlayingState:
            self._player.pause()
            self._lib_play_btn.setText("Play")
            attach_themed_icon(self._lib_play_btn, "play", role="accent_text")
            self._state_label.setText("Playback paused")
            self._refresh_row_play_buttons()
            return
        if QMediaPlayer is not None and self._player.playbackState() == QMediaPlayer.PlaybackState.PausedState:
            self._player.play()
            self._lib_play_btn.setText("Pause")
            attach_themed_icon(self._lib_play_btn, "pause", role="accent_text")
            if self._playing_raw_path:
                self._state_label.setText(f"Playing {Path(self._playing_raw_path).name}")
            self._refresh_row_play_buttons()
            return
        self.play_selected_recording()

    def play_selected_recording(self) -> None:
        data = self._selected_recording()
        if data is None and self._recordings_table.rowCount() > 0:
            self._recordings_table.selectRow(0)
            data = self._selected_recording()
        if data is None:
            return
        self.play_recording_data(data)

    def play_recording_data(self, data: dict) -> None:
        fpath = Path(str(data["file_path"]))
        if not fpath.exists():
            self._state_label.setText(f"File missing: {fpath.name}")
            return
        self._playback_gen += 1
        gen = self._playback_gen
        self._cleanup_temp_playback_wav()
        self._playing_raw_path = str(fpath)
        self._tried_wav_fallback = False

        if self._player is None:
            return
        # On Windows Media Foundation, .ogg/.opus often lacks a native codec; play decoded temp WAV cleanly
        if fpath.suffix.lower() in (".ogg", ".opus", ".flac"):
            self._tried_wav_fallback = True
            self._trigger_wav_playback_fallback(fpath, gen)
            return

        self._playing_path = str(fpath)
        self._player.stop()
        self._player.setSource(QUrl.fromLocalFile(str(fpath)))
        self._player.play()
        self._lib_play_btn.setText("Pause")
        attach_themed_icon(self._lib_play_btn, "pause", role="accent_text")
        self._state_label.setText(f"Playing {fpath.name}")
        self._refresh_row_play_buttons()

    def _trigger_wav_playback_fallback(self, fpath: Path, expected_gen: int) -> None:
        self._state_label.setText(f"Decoding {fpath.name}...")

        def _decode() -> tuple[int, Path, str]:
            wav_path = decode_to_temp_wav(fpath)
            return expected_gen, wav_path, fpath.name

        def _ready(res: tuple[int, Path, str]) -> None:
            gen, wav_path, orig_name = res
            if gen != self._playback_gen or self._player is None:
                wav_path.unlink(missing_ok=True)
                return
            self._active_playback_temp_wav = wav_path
            self._playing_path = str(wav_path)
            self._player.stop()
            self._player.setSource(QUrl.fromLocalFile(str(wav_path)))
            self._player.play()
            self._lib_play_btn.setText("Pause")
            attach_themed_icon(self._lib_play_btn, "pause", role="accent_text")
            self._state_label.setText(f"Playing {orig_name}")
            self._refresh_row_play_buttons()

        submit_task(
            _decode,
            on_success=_ready,
            on_error=lambda err: self._state_label.setText(f"Playback decode error: {err.splitlines()[0]}"),
        )

    def _on_player_error(self, _error: object, error_string: str) -> None:
        if not self._tried_wav_fallback and self._playing_raw_path:
            self._tried_wav_fallback = True
            self._trigger_wav_playback_fallback(Path(self._playing_raw_path), self._playback_gen)
            return
        self._state_label.setText(f"Playback error: {error_string}")

    def _on_player_media_status(self, status: object) -> None:
        if QMediaPlayer is None:
            return
        if status == QMediaPlayer.MediaStatus.InvalidMedia and not self._tried_wav_fallback and self._playing_raw_path:
            self._tried_wav_fallback = True
            self._trigger_wav_playback_fallback(Path(self._playing_raw_path), self._playback_gen)

    def stop_library_playback(self) -> None:
        self._playback_gen += 1
        if self._player is not None:
            self._player.stop()
        self._cleanup_temp_playback_wav()
        self._playing_path = None
        self._playing_raw_path = None
        self._lib_play_btn.setText("Play")
        attach_themed_icon(self._lib_play_btn, "play", role="accent_text")
        self._scrub_slider.setValue(0)
        self._scrub_time_lbl.setText("00:00 / 00:00")
        self._refresh_row_play_buttons()

    def _on_playback_position(self, pos_ms: int) -> None:
        if not self._scrubbing:
            self._scrub_slider.setValue(pos_ms)
        dur_ms = self._scrub_slider.maximum()
        self._scrub_time_lbl.setText(
            f"{pos_ms // 60000:02d}:{(pos_ms // 1000) % 60:02d} / "
            f"{dur_ms // 60000:02d}:{(dur_ms // 1000) % 60:02d}"
        )

    def _on_playback_duration(self, dur_ms: int) -> None:
        self._scrub_slider.setRange(0, max(0, dur_ms))

    def _on_playback_state(self, state: object) -> None:
        if QMediaPlayer is not None and state == QMediaPlayer.PlaybackState.StoppedState:
            self._lib_play_btn.setText("Play")
            attach_themed_icon(self._lib_play_btn, "play", role="accent_text")
            self._scrub_slider.setValue(0)
            self._refresh_row_play_buttons()

    def _on_scrub_released(self) -> None:
        self._scrubbing = False
        if self._player is not None:
            self._player.setPosition(self._scrub_slider.value())

    def rename_selected_recording(self) -> None:
        data = self._selected_recording()
        if data is None:
            return
        old_path = Path(str(data["file_path"]))
        new_stem, ok = QInputDialog.getText(
            self,
            "Rename Recording",
            "Enter new file name:",
            text=old_path.stem,
        )
        if not ok or not new_stem.strip():
            return
        clean_name = f"{new_stem.strip()}{old_path.suffix}"
        new_path = sanitize_file_path(old_path.with_name(clean_name), base_dir=old_path.parent)
        rec_id = int(data["id"])

        def _rename() -> list[dict]:
            if old_path.exists() and old_path != new_path:
                old_path.rename(new_path)
            self.db.execute(
                "UPDATE recordings SET title = ?, file_path = ? WHERE id = ?",
                (clean_name, str(new_path), rec_id),
            )
            return self._query_all_recordings()

        submit_task(_rename, on_success=self._populate_recordings)

    def reveal_selected_recording(self) -> None:
        data = self._selected_recording()
        if data is None:
            return
        fpath = Path(str(data["file_path"]))
        if sys.platform == "win32" and fpath.exists():
            subprocess.Popen(["explorer", f"/select,{fpath}"])
        elif fpath.parent.exists():
            os.startfile(str(fpath.parent))

    def delete_selected_recording(self) -> None:
        data = self._selected_recording()
        if data is None:
            return
        fpath = Path(str(data["file_path"]))
        rec_id = int(data["id"])
        self.stop_library_playback()

        def _delete() -> list[dict]:
            if fpath.exists():
                fpath.unlink(missing_ok=True)
            self.db.execute("DELETE FROM recordings WHERE id = ?", (rec_id,))
            return self._query_all_recordings()

        submit_task(_delete, on_success=self._populate_recordings)

    def background_status(self) -> str:
        if self._is_recording:
            return "Sound Recorder Paused" if self._is_paused else "Sound Recorder Recording"
        return ""

    def shutdown(self) -> None:
        if self._is_recording:
            self._stop_capture_stream()
        self.stop_library_playback()
