"""Comprehensive tests for Module 1 (Online Radio), Module 2 (Calculator), and Module 3 (Sound Recorder)."""

from __future__ import annotations

import io
import json
import wave
from datetime import datetime
from pathlib import Path

import certifi
import numpy as np
from PySide6.QtCore import QThreadPool

from core.database import DatabaseManager
from modules.calculator_module import (
    HISTORY_LIMIT,
    CalculatorModule,
    calculate_emi,
    calculate_gst,
    calculate_interest,
    convert_number_base,
    convert_unit,
    decimal_to_dms,
    dms_to_decimal,
    safe_eval_expression,
)
from modules.radio_module import (
    MAX_RECONNECT_ATTEMPTS,
    RADIO_BROWSER_MIRRORS,
    FavoriteStarDelegate,
    OnlineRadioModule,
    PlayButtonDelegate,
    RadioBrowserClient,
    RadioStation,
    validate_stream_url,
)
from modules.recorder_module import (
    SoundRecorderModule,
    apply_highpass_noise_filter,
    convert_audio_file,
    generate_next_recording_stem,
)


class _DummyResponse:
    def __init__(self, payload: object, status: int = 200) -> None:
        self._buf = io.BytesIO(json.dumps(payload).encode("utf-8"))
        self.status = status

    def read(self) -> bytes:
        return self._buf.read()

    def __enter__(self) -> "_DummyResponse":
        return self

    def __exit__(self, *_args: object) -> None:
        return None


def test_radio_browser_round_robin_failover_and_certifi() -> None:
    attempted_hosts: list[str] = []

    def _fake_dns(host: str, _port: int, **_kwargs: object) -> list:
        return [(0, 0, 0, "", (host, 443))]

    def _fake_open(req, context=None, timeout=6.0):  # noqa: ANN001
        _ = timeout
        assert context is not None
        assert certifi.where()
        host = req.full_url.split("/")[2]
        attempted_hosts.append(host)
        if len(attempted_hosts) < 3:
            raise ConnectionError(f"Simulated mirror outage on {host}")
        return _DummyResponse(
            [
                {
                    "stationuuid": "uuid-1",
                    "name": "Test Jazz FM",
                    "country": "India",
                    "tags": "jazz,chill",
                    "codec": "MP3",
                    "bitrate": 128,
                    "url_resolved": "https://stream.example.com/jazz.mp3",
                }
            ]
        )

    client = RadioBrowserClient(opener=_fake_open, dns_resolver=_fake_dns)
    stations = client.search_stations(query="Jazz")
    assert len(attempted_hosts) == 3
    assert set(attempted_hosts) == set(RADIO_BROWSER_MIRRORS)
    assert client.last_mirror_used == attempted_hosts[-1]
    assert len(stations) == 1
    assert stations[0].name == "Test Jazz FM"
    assert stations[0].bitrate == 128


def test_radio_favorites_reconnect_and_sleep_timer(qapp, tmp_path: Path) -> None:  # noqa: ANN001
    _ = qapp
    db = DatabaseManager(tmp_path / "radio.db")
    fake_client = RadioBrowserClient(
        opener=lambda *_a, **_kw: _DummyResponse([]),
        dns_resolver=lambda host, *_a, **_kw: [(0, 0, 0, "", (host, 443))],
    )
    radio = OnlineRadioModule(db, api_client=fake_client, enable_multimedia=False, auto_fetch=False)
    try:
        QThreadPool.globalInstance().waitForDone(2000)
        station = RadioStation(
            station_uuid="st-101",
            name="Chill Station",
            country="Germany",
            genre="Ambient",
            codec="AAC",
            bitrate=192,
            stream_url="https://example.org/stream.aac",
        )
        radio.toggle_favorite(station)
        QThreadPool.globalInstance().waitForDone(2000)
        favs = db.query_all("SELECT station_uuid FROM radio_favorites")
        assert [f["station_uuid"] for f in favs] == ["st-101"]

        radio.play_station(station)
        assert radio.background_status() == "Online Radio Playing"

        # Simulate 3 stream drops -> schedules reconnect; 4th stops gracefully
        for i in range(1, MAX_RECONNECT_ATTEMPTS + 1):
            radio.handle_stream_drop("timeout")
            assert radio._reconnect_attempts == i
            assert f"Reconnecting ({i}/{MAX_RECONNECT_ATTEMPTS})" in radio._now_status.text()

        radio.handle_stream_drop("timeout")
        assert radio.background_status() == ""
        assert "disconnected" in radio._now_status.text().lower()

        # Sleep timer tick to 0 stops playback
        radio.play_station(station)
        radio._sleep_remaining_secs = 1
        radio._on_sleep_tick()
        assert radio.background_status() == ""
        assert "Sleep Timer" in radio._now_status.text()
    finally:
        radio.shutdown()
        qapp.processEvents()
        QThreadPool.globalInstance().waitForDone(2000)
        db.flush_and_close()


def test_calculator_scientific_converter_and_100_history_cap(qapp, tmp_path: Path) -> None:  # noqa: ANN001
    _ = qapp
    # Scientific evaluations
    assert abs(safe_eval_expression("sin(30)", "DEG") - 0.5) < 1e-9
    assert abs(safe_eval_expression("sinh(0)", "RAD") - 0.0) < 1e-9
    assert abs(safe_eval_expression("pow10(3) + cbrt(27) + fact(4)", "DEG") - 1027.0) < 1e-9

    # Converters
    assert abs(convert_unit("Length", 2.5, "Kilometer (km)", "Meter (m)") - 2500.0) < 1e-9
    assert abs(convert_unit("Weight / Mass", 1.0, "Kilogram (kg)", "Gram (g)") - 1000.0) < 1e-9
    assert abs(convert_unit("Temperature", 100.0, "Celsius (°C)", "Fahrenheit (°F)") - 212.0) < 1e-9
    assert abs(convert_unit("Area", 1.0, "Hectare (ha)", "Sq Meter (m²)") - 10000.0) < 1e-9
    assert abs(convert_unit("Digital Storage", 1.0, "Gigabyte (GB)", "Megabyte (MB)") - 1000.0) < 1e-9

    bases = convert_number_base("FF", 16)
    assert bases == {"bin": "11111111", "oct": "377", "dec": "255", "hex": "FF"}

    # India Financial Utilities
    gst = calculate_gst(1000.0, 18.0, inclusive=False)
    assert abs(gst["cgst"] - 90.0) < 1e-9
    assert abs(gst["gross"] - 1180.0) < 1e-9

    emi = calculate_emi(120000.0, 12.0, 12)
    assert emi["emi"] > 10000.0
    assert abs(emi["total_payment"] - emi["emi"] * 12) < 1e-6

    interest = calculate_interest(10000.0, 10.0, 2.0, compounds_per_year=1)
    assert abs(interest["simple_interest"] - 2000.0) < 1e-9
    assert abs(interest["compound_interest"] - 2100.0) < 1e-9

    # Widget mode switching & 100-entry SQLite history cap
    db = DatabaseManager(tmp_path / "calc.db")
    calc = CalculatorModule(db)
    try:
        calc.create_action_controls()
        calc.set_calculator_mode("Standard")
        assert calc.current_mode == "Standard"
        calc.set_calculator_mode("Converter")
        assert calc.current_mode == "Converter"
        calc.set_calculator_mode("Scientific")
        assert calc.current_mode == "Scientific"

        for i in range(105):
            calc._expr_input.setText(f"{i} + 1")
            calc.evaluate()
        QThreadPool.globalInstance().waitForDone(15000)
        qapp.processEvents()

        rows = db.query_all("SELECT id FROM calculator_history")
        assert len(rows) == HISTORY_LIMIT
    finally:
        calc.shutdown()
        QThreadPool.globalInstance().waitForDone(2000)
        db.flush_and_close()


def test_sound_recorder_naming_filter_and_ffmpeg_conversion(qapp, tmp_path: Path) -> None:  # noqa: ANN001
    _ = qapp
    today = datetime(2026, 12, 14)
    rec_dir = tmp_path / "recs"
    rec_dir.mkdir()
    assert generate_next_recording_stem(rec_dir, today) == "20261214_REC001"
    (rec_dir / "20261214_REC001.ogg").write_bytes(b"stub")
    (rec_dir / "20261214_REC002.m4a").write_bytes(b"stub")
    assert generate_next_recording_stem(rec_dir, today) == "20261214_REC003"

    # High-pass filter attenuates DC offset
    dc_signal = np.full(2048, 0.5, dtype=np.float32)
    filtered, _, _ = apply_highpass_noise_filter(dc_signal)
    assert abs(float(filtered[-1])) < 0.01

    # Real ffmpeg transcoding from WAV -> .ogg, .m4a, .mp3
    src_wav = tmp_path / "tone.wav"
    t = np.linspace(0, 0.25, int(48000 * 0.25), endpoint=False)
    tone = (0.3 * np.sin(2 * np.pi * 440.0 * t) * 32767.0).astype(np.int16)
    with wave.open(str(src_wav), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(48000)
        wf.writeframes(tone.tobytes())

    for ext in ("ogg", "m4a", "mp3"):
        out = convert_audio_file(src_wav, tmp_path / f"out.{ext}", ext, bitrate="96k")
        assert out.exists() and out.stat().st_size > 100

    # UI mode switch check
    db = DatabaseManager(tmp_path / "rec.db")
    rec = SoundRecorderModule(db, enable_multimedia=False)
    try:
        rec.create_action_controls()
        assert rec.recorder_mode == "Basic"
        rec.set_recorder_mode("Advance")
        assert rec.recorder_mode == "Advance"
        assert not rec._advance_panel.isHidden()
        rec.set_recorder_mode("Basic")
        assert rec._advance_panel.isHidden()
    finally:
        rec.shutdown()
        QThreadPool.globalInstance().waitForDone(2000)
        db.flush_and_close()


def test_radio_delegates_and_custom_stream_form(qapp, tmp_path: Path) -> None:  # noqa: ANN001
    _ = qapp
    assert validate_stream_url("http://stream.example.org:8000/live") == "http://stream.example.org:8000/live"
    assert validate_stream_url("https://stream.example.org/radio.mp3") == "https://stream.example.org/radio.mp3"
    for bad in ("ftp://example.org/stream", "not-a-url", ""):
        try:
            validate_stream_url(bad)
            raise AssertionError(f"Expected ValueError for {bad}")
        except ValueError:
            pass

    db = DatabaseManager(tmp_path / "radio_custom.db")
    fake_client = RadioBrowserClient(
        opener=lambda *_a, **_kw: _DummyResponse([]),
        dns_resolver=lambda host, *_a, **_kw: [(0, 0, 0, "", (host, 443))],
    )
    radio = OnlineRadioModule(db, api_client=fake_client, enable_multimedia=False, auto_fetch=False)
    try:
        assert isinstance(radio._table.itemDelegateForColumn(3), PlayButtonDelegate)
        assert isinstance(radio._table.itemDelegateForColumn(4), FavoriteStarDelegate)

        st = radio.add_custom_stream("Custom Lo-Fi", "https://example.org/lofi.mp3", country="India", genre="Lo-Fi")
        QThreadPool.globalInstance().waitForDone(3000)
        qapp.processEvents()

        assert st.station_uuid in radio._favorite_uuids
        rows = db.query_all("SELECT name, country, genre, stream_url FROM radio_stations")
        assert any(r["name"] == "Custom Lo-Fi" and r["country"] == "India" for r in rows)
    finally:
        radio.shutdown()
        QThreadPool.globalInstance().waitForDone(2000)
        db.flush_and_close()


def test_calculator_2nd_dms_combinatorics_and_converter_swap_copy(qapp, tmp_path: Path) -> None:  # noqa: ANN001
    _ = qapp
    assert abs(safe_eval_expression("nPr(5, 2)", "DEG") - 20.0) < 1e-9
    assert abs(safe_eval_expression("nCr(5, 2)", "DEG") - 10.0) < 1e-9
    assert abs(safe_eval_expression("asinh(0) + acosh(1) + atanh(0)", "RAD") - 0.0) < 1e-9

    dms = decimal_to_dms(45.5125)
    assert "45° 30′ 45″" == dms
    assert abs(dms_to_decimal(dms) - 45.5125) < 1e-9

    db = DatabaseManager(tmp_path / "calc_upg.db")
    calc = CalculatorModule(db)
    try:
        calc.create_action_controls()
        calc.toggle_second_mode(True)
        assert calc._shiftable_keys["sin"][0].text() == "asin"
        assert calc._shiftable_keys["log"][0].text() == "10^x"
        assert calc._shiftable_keys["sq"][0].text() == "√x"
        calc.toggle_second_mode(False)
        assert calc._shiftable_keys["sin"][0].text() == "sin"

        calc._expr_input.setText("45.5125")
        calc.toggle_dms()
        assert "45° 30′ 45″" == calc._result_label.text()
        calc.toggle_dms()
        assert abs(float(calc._result_label.text()) - 45.5125) < 1e-6

        calc.set_calculator_mode("Converter")
        before_from = calc._unit_from.currentText()
        before_to = calc._unit_to.currentText()
        calc.swap_units()
        assert calc._unit_from.currentText() == before_to
        assert calc._unit_to.currentText() == before_from

        calc.copy_converted_result()
        assert calc._unit_copy_btn.text() == "Copied!"
    finally:
        calc.shutdown()
        QThreadPool.globalInstance().waitForDone(2000)
        db.flush_and_close()


def test_sound_recorder_qaudiosource_fallback_converter_save_as_and_table_filter(
    qapp, tmp_path: Path, monkeypatch  # noqa: ANN001
) -> None:
    _ = qapp
    db = DatabaseManager(tmp_path / "rec_upg.db")
    rec = SoundRecorderModule(db, enable_multimedia=False)
    try:
        # Force sounddevice failure -> verifies QAudioSource fallback path runs cleanly without crashing
        def _boom(*_a, **_kw):
            raise RuntimeError("PortAudio unavailable")

        monkeypatch.setattr("modules.recorder_module.sd.InputStream", _boom)
        rec.start_recording()
        assert rec._is_recording is True
        rec.discard_recording()
        assert rec._is_recording is False

        # Audio Format Converter Save As + Add to Recordings Library + Search filter
        src_wav = tmp_path / "clip.wav"
        t = np.linspace(0, 0.25, int(48000 * 0.25), endpoint=False)
        tone = (0.3 * np.sin(2 * np.pi * 440.0 * t) * 32767.0).astype(np.int16)
        with wave.open(str(src_wav), "wb") as wf:
            wf.setnchannels(1)
            wf.setsampwidth(2)
            wf.setframerate(48000)
            wf.writeframes(tone.tobytes())

        custom_dst = tmp_path / "custom_out.ogg"
        rec.set_recorder_mode("Advance")
        rec._conv_src_input.setText(str(src_wav))
        rec._conv_dst_input.setText(str(custom_dst))
        rec._conv_target_fmt.setCurrentText("ogg")
        rec._conv_add_lib_chk.setChecked(True)
        rec.run_audio_conversion()
        QThreadPool.globalInstance().waitForDone(6000)
        qapp.processEvents()

        assert custom_dst.exists()
        assert rec._recordings_table.rowCount() >= 1
        assert rec._recordings_table.columnCount() == 5
        assert rec._recordings_table.item(0, 0).text() == "custom_out.ogg"
        assert rec._recordings_table.item(0, 1).text() == "OGG"

        # Filter search bar narrows table rows
        rec._lib_search_input.setText("nonexistent_xyz")
        assert rec._recordings_table.rowCount() == 0
        rec._lib_search_input.setText("custom_out")
        assert rec._recordings_table.rowCount() == 1
    finally:
        rec.shutdown()
        QThreadPool.globalInstance().waitForDone(2000)
        db.flush_and_close()
