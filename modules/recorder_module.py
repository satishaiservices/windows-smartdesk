"""Sound Recorder module with sounddevice capture, live waveform, and ffmpeg converter."""

from __future__ import annotations

import os
import subprocess
import sys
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
    QButtonGroup,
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
    QPushButton,
    QSlider,
    QVBoxLayout,
    QWidget,
)

from core.database import DatabaseManager
from core.paths import get_user_data_dir
from core.security import sanitize_file_path
from core.theme_manager import ThemePalette
from core.workers import submit_task
from modules.base import BaseModuleScreen

try:
    from PySide6.QtMultimedia import QAudioOutput, QMediaPlayer

    HAS_MULTIMEDIA = True
except Exception:  # noqa: BLE001
    QAudioOutput = None  # type: ignore[assignment]
    QMediaPlayer = None  # type: ignore[assignment]
    HAS_MULTIMEDIA = False


RECORDINGS_DIR = get_user_data_dir() / "recordings"
SAMPLE_RATE = 48_000
CHANNELS = 1

CODEC_ARGS: dict[str, list[str]] = {
    "ogg": ["-c:a", "libopus"],
    "m4a": ["-c:a", "aac"],
    "mp3": ["-c:a", "libmp3lame"],
}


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
        allowed_extensions=(".ogg", ".m4a", ".mp3"),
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
        "-b:a",
        bitrate,
        str(safe_dst),
    ]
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
        self._latest_rms = 0.02
        self._hp_prev_x = 0.0
        self._hp_prev_y = 0.0
        self._stream: sd.InputStream | None = None

        self._player = None
        self._audio_output = None
        self._scrubbing = False
        if enable_multimedia and HAS_MULTIMEDIA and QMediaPlayer is not None and QAudioOutput is not None:
            try:
                self._audio_output = QAudioOutput(self)
                self._audio_output.setVolume(0.85)
                self._player = QMediaPlayer(self)
                self._player.setAudioOutput(self._audio_output)
                self._player.positionChanged.connect(self._on_playback_position)
                self._player.durationChanged.connect(self._on_playback_duration)
                self._player.playbackStateChanged.connect(self._on_playback_state)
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
        self._refresh_input_devices()
        self._load_recordings_async()

    def create_action_controls(self) -> list[QWidget]:
        """Internal mode switcher: Basic and Advance."""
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
            btn.clicked.connect(lambda _c=False, m=mode_name: self.set_recorder_mode(m))
            self._mode_group.addButton(btn)
            self._mode_buttons[mode_name] = btn
            row.addWidget(btn)

        return [wrap]

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(20, 16, 20, 16)
        root.setSpacing(12)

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
        time_col.addWidget(self._timer_label)
        time_col.addWidget(self._state_label)
        ctrl_row.addLayout(time_col, 1)

        self._record_btn = QPushButton("Record")
        self._record_btn.setObjectName("AccentButton")
        self._record_btn.clicked.connect(self.start_recording)

        self._pause_btn = QPushButton("Pause")
        self._pause_btn.setEnabled(False)
        self._pause_btn.clicked.connect(self.toggle_pause)

        self._stop_btn = QPushButton("Stop & Save")
        self._stop_btn.setEnabled(False)
        self._stop_btn.clicked.connect(self.stop_recording)

        self._discard_btn = QPushButton("Discard")
        self._discard_btn.setEnabled(False)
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
        adv_layout = QHBoxLayout(self._advance_panel)
        adv_layout.setContentsMargins(16, 14, 16, 14)
        adv_layout.setSpacing(18)

        # Left half: Capture Settings
        cap_settings_box = QWidget()
        cs_form = QFormLayout(cap_settings_box)
        cs_form.setSpacing(8)

        self._mic_combo = QComboBox()
        self._mic_combo.setObjectName("RecorderMicCombo")
        self._noise_filter_chk = QCheckBox("Noise Suppression / High-Pass Filter (80 Hz)")
        self._noise_filter_chk.setObjectName("RecorderNoiseFilterChk")

        self._format_combo = QComboBox()
        self._format_combo.setObjectName("RecorderFormatCombo")
        self._format_combo.addItems(["ogg", "m4a", "mp3"])

        self._bitrate_combo = QComboBox()
        self._bitrate_combo.setObjectName("RecorderBitrateCombo")
        self._bitrate_combo.addItems(["64k", "96k", "128k", "192k", "256k", "320k"])
        self._bitrate_combo.setCurrentText("128k")

        cs_hdr = QLabel("Capture Settings")
        cs_hdr.setObjectName("SecondaryLabel")
        cs_form.addRow(cs_hdr)
        cs_form.addRow("Microphone:", self._mic_combo)
        cs_form.addRow("Format:", self._format_combo)
        cs_form.addRow("Bitrate:", self._bitrate_combo)
        cs_form.addRow("", self._noise_filter_chk)
        adv_layout.addWidget(cap_settings_box, 1)

        # Right half: Audio Format Converter
        conv_box = QWidget()
        conv_form = QFormLayout(conv_box)
        conv_form.setSpacing(8)

        conv_hdr = QLabel("Audio Format Converter")
        conv_hdr.setObjectName("SecondaryLabel")
        conv_form.addRow(conv_hdr)

        src_row = QHBoxLayout()
        self._conv_src_input = QLineEdit()
        self._conv_src_input.setPlaceholderText("Select .wav, .ogg, .mp3, .m4a, .flac...")
        browse_btn = QPushButton("Browse")
        browse_btn.clicked.connect(self._browse_convert_source)
        src_row.addWidget(self._conv_src_input, 1)
        src_row.addWidget(browse_btn)
        conv_form.addRow("Source File:", src_row)

        self._conv_target_fmt = QComboBox()
        self._conv_target_fmt.addItems(["ogg", "m4a", "mp3"])
        self._conv_bitrate = QComboBox()
        self._conv_bitrate.addItems(["96k", "128k", "192k", "256k", "320k"])
        self._conv_bitrate.setCurrentText("128k")

        conv_btn_row = QHBoxLayout()
        self._conv_run_btn = QPushButton("Convert Audio")
        self._conv_run_btn.setObjectName("AccentButton")
        self._conv_run_btn.clicked.connect(self.run_audio_conversion)
        self._conv_status_lbl = QLabel("Ready")
        self._conv_status_lbl.setObjectName("MutedLabel")
        conv_btn_row.addWidget(self._conv_run_btn)
        conv_btn_row.addWidget(self._conv_status_lbl, 1)

        conv_form.addRow("Target Format:", self._conv_target_fmt)
        conv_form.addRow("Target Bitrate:", self._conv_bitrate)
        conv_form.addRow("", conv_btn_row)
        adv_layout.addWidget(conv_box, 1)

        self._advance_panel.setVisible(False)
        root.addWidget(self._advance_panel)

        # Recordings Library + Inline Playback Scrub Bar
        lib_card = QFrame()
        lib_card.setObjectName("PanelSurface")
        lib_layout = QVBoxLayout(lib_card)
        lib_layout.setContentsMargins(16, 14, 16, 14)
        lib_layout.setSpacing(10)

        lib_hdr_row = QHBoxLayout()
        lib_hdr = QLabel("Recordings Library")
        lib_hdr.setObjectName("SecondaryLabel")
        rename_btn = QPushButton("Rename")
        rename_btn.clicked.connect(self.rename_selected_recording)
        reveal_btn = QPushButton("Reveal in Folder")
        reveal_btn.clicked.connect(self.reveal_selected_recording)
        delete_btn = QPushButton("Delete")
        delete_btn.clicked.connect(self.delete_selected_recording)
        lib_hdr_row.addWidget(lib_hdr)
        lib_hdr_row.addStretch(1)
        lib_hdr_row.addWidget(rename_btn)
        lib_hdr_row.addWidget(reveal_btn)
        lib_hdr_row.addWidget(delete_btn)
        lib_layout.addLayout(lib_hdr_row)

        self._recordings_list = QListWidget()
        self._recordings_list.setObjectName("RecordingsList")
        self._recordings_list.itemDoubleClicked.connect(lambda _i: self.play_selected_recording())
        lib_layout.addWidget(self._recordings_list, 1)

        # Inline Audio Playback Scrub Bar
        scrub_row = QHBoxLayout()
        scrub_row.setSpacing(10)
        self._lib_play_btn = QPushButton("Play")
        self._lib_play_btn.setObjectName("AccentButton")
        self._lib_play_btn.clicked.connect(self.play_selected_recording)

        self._lib_stop_btn = QPushButton("Stop")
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

    def set_recorder_mode(self, mode: str) -> None:
        if mode not in ("Basic", "Advance"):
            return
        self._mode = mode
        for name, btn in self._mode_buttons.items():
            btn.blockSignals(True)
            btn.setChecked(name == mode)
            btn.blockSignals(False)
        self._advance_panel.setVisible(mode == "Advance")

    @property
    def recorder_mode(self) -> str:
        return self._mode

    def apply_theme(self, palette: ThemePalette) -> None:
        self._waveform.set_colors(palette.bg_secondary, palette.accent)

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

    def _audio_callback(self, indata: np.ndarray, _frames: int, _time_info: object, _status: object) -> None:
        if not self._is_recording or self._is_paused:
            return
        chunk = np.array(indata[:, 0], dtype=np.float32, copy=True)
        if self._mode == "Advance" and self._noise_filter_chk.isChecked():
            chunk, self._hp_prev_x, self._hp_prev_y = apply_highpass_noise_filter(
                chunk,
                self._hp_prev_x,
                self._hp_prev_y,
            )
        rms = float(np.sqrt(np.mean(np.square(chunk)))) if chunk.size else 0.0
        with self._pcm_lock:
            self._pcm_chunks.append(chunk)
            self._latest_rms = min(1.0, rms * 6.0)

    def start_recording(self) -> None:
        if self._is_recording:
            return
        RECORDINGS_DIR.mkdir(parents=True, exist_ok=True)
        with self._pcm_lock:
            self._pcm_chunks.clear()
            self._latest_rms = 0.02
        self._hp_prev_x = 0.0
        self._hp_prev_y = 0.0
        self._elapsed_seconds = 0
        self._timer_label.setText("00:00:00")
        self._waveform.reset()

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
            # Graceful fallback when running without an audio input device
            self._stream = None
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
        return self._format_combo.currentText() or "ogg"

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

    def discard_recording(self) -> None:
        if not self._is_recording:
            return
        self._stop_capture_stream()
        self._waveform.reset()
        self._timer_label.setText("00:00:00")
        self._state_label.setText("Recording discarded")

    def stop_recording(self) -> None:
        if not self._is_recording:
            return
        duration = float(self._elapsed_seconds)
        fmt = self._selected_output_format()
        bitrate = self._selected_bitrate()
        chunks = self._stop_capture_stream()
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

            self.db.execute(
                "INSERT INTO recordings (title, file_path, duration_seconds, created_at) VALUES (?, ?, ?, ?)",
                (final_path.name, str(final_path), duration, datetime.now(timezone.utc).isoformat()),
            )
            return self.db.query_all(
                "SELECT id, title, file_path, duration_seconds FROM recordings ORDER BY id DESC"
            )

        def _done(rows: list[dict]) -> None:
            self._state_label.setText("Saved recording")
            self._populate_recordings(rows)

        submit_task(
            _encode_and_store,
            on_success=_done,
            on_error=lambda err: self._state_label.setText(f"Save error: {err.splitlines()[0]}"),
        )

    def _on_elapsed_tick(self) -> None:
        if self._is_recording and not self._is_paused:
            self._elapsed_seconds += 1
            self._timer_label.setText(_format_hms(self._elapsed_seconds))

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
        dst_path = src_path.with_name(f"{src_path.stem}_converted.{fmt}")
        self._conv_run_btn.setEnabled(False)
        self._conv_status_lbl.setText(f"Converting to .{fmt}...")

        def _convert() -> str:
            out = convert_audio_file(src_path, dst_path, fmt, bitrate=bitrate)
            return out.name

        def _done(out_name: str) -> None:
            self._conv_run_btn.setEnabled(True)
            self._conv_status_lbl.setText(f"Done: {out_name}")

        def _err(msg: str) -> None:
            self._conv_run_btn.setEnabled(True)
            self._conv_status_lbl.setText(f"Error: {msg.splitlines()[0]}")

        submit_task(_convert, on_success=_done, on_error=_err)

    # Recordings Library & Playback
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
            item = QListWidgetItem(f"{row['title']}   ({_format_hms(dur)})")
            item.setData(Qt.ItemDataRole.UserRole, row)
            self._recordings_list.addItem(item)

    def _selected_recording(self) -> dict | None:
        item = self._recordings_list.currentItem()
        if item is None:
            return None
        data = item.data(Qt.ItemDataRole.UserRole)
        return data if isinstance(data, dict) else None

    def play_selected_recording(self) -> None:
        data = self._selected_recording()
        if data is None or self._player is None:
            return
        fpath = Path(str(data["file_path"]))
        if not fpath.exists():
            self._state_label.setText(f"File missing: {fpath.name}")
            return
        self._player.setSource(QUrl.fromLocalFile(str(fpath)))
        self._player.play()
        self._state_label.setText(f"Playing {fpath.name}")

    def stop_library_playback(self) -> None:
        if self._player is not None:
            self._player.stop()
        self._scrub_slider.setValue(0)
        self._scrub_time_lbl.setText("00:00 / 00:00")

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
            self._scrub_slider.setValue(0)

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
            return self.db.query_all(
                "SELECT id, title, file_path, duration_seconds FROM recordings ORDER BY id DESC"
            )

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
            return self.db.query_all(
                "SELECT id, title, file_path, duration_seconds FROM recordings ORDER BY id DESC"
            )

        submit_task(_delete, on_success=self._populate_recordings)

    def background_status(self) -> str:
        if self._is_recording:
            return "Sound Recorder Paused" if self._is_paused else "Sound Recorder Recording"
        return ""

    def shutdown(self) -> None:
        if self._is_recording:
            self._stop_capture_stream()
        self.stop_library_playback()
