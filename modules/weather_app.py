"""Weather App module performing async QThreadPool network lookups and SQLite caching."""

from __future__ import annotations

import json
import urllib.parse
import urllib.request
from datetime import datetime, timezone

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from core.database import DatabaseManager
from core.workers import submit_task
from modules.base import BaseModuleScreen


def _fetch_open_meteo(city: str) -> dict:
    """Fetch geocoding + current weather + 3-day forecast via Open-Meteo."""
    geo_url = (
        "https://geocoding-api.open-meteo.com/v1/search?"
        + urllib.parse.urlencode({"name": city, "count": 1, "language": "en", "format": "json"})
    )
    with urllib.request.urlopen(geo_url, timeout=6) as resp:
        geo_data = json.loads(resp.read().decode("utf-8"))

    results = geo_data.get("results") or []
    if not results:
        raise ValueError(f"City not found: {city}")

    loc = results[0]
    lat = loc["latitude"]
    lon = loc["longitude"]
    resolved_name = f"{loc.get('name', city)}, {loc.get('country', '')}".strip(", ")

    forecast_url = (
        "https://api.open-meteo.com/v1/forecast?"
        + urllib.parse.urlencode(
            {
                "latitude": lat,
                "longitude": lon,
                "current": "temperature_2m,relative_humidity_2m,wind_speed_10m,weather_code",
                "daily": "temperature_2m_max,temperature_2m_min",
                "timezone": "auto",
                "forecast_days": 3,
            }
        )
    )
    with urllib.request.urlopen(forecast_url, timeout=6) as resp:
        weather_data = json.loads(resp.read().decode("utf-8"))

    return {
        "city": resolved_name,
        "current": weather_data.get("current", {}),
        "daily": weather_data.get("daily", {}),
        "source": "Live",
    }


class WeatherAppModule(BaseModuleScreen):
    """Weather App with non-blocking QThreadPool network fetches and SQLite cache."""

    module_id = "weather"
    title = "Weather App"
    subtitle = "Live local conditions & forecast powered by non-blocking background workers"
    icon_name = "weather"

    def __init__(self, db: DatabaseManager, parent: QWidget | None = None) -> None:
        super().__init__(db, parent)
        self._current_city = "New Delhi"
        self._build_ui()
        self._load_cached_async(self._current_city)

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(24, 20, 24, 20)
        root.setSpacing(16)

        search_row = QHBoxLayout()
        self._city_input = QLineEdit(self._current_city)
        self._city_input.setPlaceholderText("Enter city name (e.g., Bengaluru, London, Tokyo)")
        self._city_input.returnPressed.connect(self.refresh_weather)

        search_btn = QPushButton("Check Weather")
        search_btn.setObjectName("AccentButton")
        search_btn.clicked.connect(self.refresh_weather)

        search_row.addWidget(self._city_input, 1)
        search_row.addWidget(search_btn)
        root.addLayout(search_row)

        hero = QFrame()
        hero.setObjectName("PanelSurface")
        hero_layout = QVBoxLayout(hero)
        hero_layout.setContentsMargins(24, 22, 24, 22)
        hero_layout.setSpacing(8)

        self._city_label = QLabel("New Delhi")
        self._city_label.setStyleSheet("font-size: 22px; font-weight: 700;")

        self._temp_label = QLabel("-- °C")
        self._temp_label.setStyleSheet("font-size: 42px; font-weight: 800;")

        self._details_label = QLabel("Press 'Check Weather' to fetch live conditions.")
        self._details_label.setObjectName("MutedLabel")

        hero_layout.addWidget(self._city_label)
        hero_layout.addWidget(self._temp_label)
        hero_layout.addWidget(self._details_label)
        root.addWidget(hero)

        forecast_card = QFrame()
        forecast_card.setObjectName("PanelSurface")
        f_layout = QVBoxLayout(forecast_card)
        f_layout.setContentsMargins(18, 16, 18, 16)
        f_layout.setSpacing(8)

        f_hdr = QLabel("3-Day Outlook")
        f_hdr.setObjectName("SecondaryLabel")
        f_layout.addWidget(f_hdr)

        self._forecast_label = QLabel("No cached forecast yet.")
        self._forecast_label.setWordWrap(True)
        self._forecast_label.setAlignment(Qt.AlignmentFlag.AlignTop | Qt.AlignmentFlag.AlignLeft)
        f_layout.addWidget(self._forecast_label, 1)

        root.addWidget(forecast_card, 1)

    def create_action_controls(self) -> list[QWidget]:
        refresh_btn = QPushButton("Refresh")
        refresh_btn.clicked.connect(self.refresh_weather)
        return [refresh_btn]

    def refresh_weather(self) -> None:
        city = self._city_input.text().strip() or self._current_city
        self._current_city = city
        self._details_label.setText(f"Fetching weather for {city} in background...")

        def _fetch_and_cache() -> dict:
            data = _fetch_open_meteo(city)
            self.db.execute(
                """
                INSERT INTO weather_cache (city, payload_json, updated_at)
                VALUES (?, ?, ?)
                ON CONFLICT(city) DO UPDATE SET
                    payload_json = excluded.payload_json,
                    updated_at = excluded.updated_at
                """,
                (city.lower(), json.dumps(data), datetime.now(timezone.utc).isoformat()),
            )
            return data

        submit_task(
            _fetch_and_cache,
            on_success=self._render_weather,
            on_error=lambda _err: self._load_cached_async(city, offline_fallback=True),
        )

    def _load_cached_async(self, city: str, offline_fallback: bool = False) -> None:
        def _query() -> tuple[bool, dict | None]:
            row = self.db.query_one(
                "SELECT payload_json FROM weather_cache WHERE city = ?",
                (city.lower(),),
            )
            if not row:
                return offline_fallback, None
            payload = json.loads(row["payload_json"])
            payload["source"] = "Cached"
            return offline_fallback, payload

        submit_task(_query, on_success=self._on_cache_loaded)

    def _on_cache_loaded(self, result: tuple[bool, dict | None]) -> None:
        offline_fallback, payload = result
        if payload is not None:
            self._render_weather(payload)
        elif offline_fallback:
            self._details_label.setText("Offline or unreachable — no cached forecast saved for this city yet.")

    def _render_weather(self, data: dict) -> None:
        cur = data.get("current", {})
        daily = data.get("daily", {})
        self._city_label.setText(data.get("city", self._current_city))

        temp = cur.get("temperature_2m", "--")
        humidity = cur.get("relative_humidity_2m", "--")
        wind = cur.get("wind_speed_10m", "--")
        source = data.get("source", "Live")

        self._temp_label.setText(f"{temp} °C")
        self._details_label.setText(f"Humidity: {humidity}%   •   Wind: {wind} km/h   •   Source: {source}")

        dates = daily.get("time", [])
        highs = daily.get("temperature_2m_max", [])
        lows = daily.get("temperature_2m_min", [])
        lines = [
            f"{d}:  Low {lo}°C  /  High {hi}°C"
            for d, lo, hi in zip(dates, lows, highs)
        ]
        self._forecast_label.setText("\n".join(lines) if lines else "Forecast details unavailable.")
