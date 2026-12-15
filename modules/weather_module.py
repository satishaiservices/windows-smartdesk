"""Weather App module with keyless Open-Meteo API, SQLite cache, and vector weather icons."""

from __future__ import annotations

import json
import math
import ssl
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from typing import Any, Callable

import certifi
from PySide6.QtCore import QPointF, QRectF, Qt, QTimer
from PySide6.QtGui import QColor, QLinearGradient, QPainter, QPainterPath, QPaintEvent, QPen
from PySide6.QtWidgets import (
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QPushButton,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)

from core.database import DatabaseManager
from core.security import create_secure_ssl_context, enforce_https_url
from core.theme_manager import DEFAULT_THEME_NAME, THEMES, ThemePalette, attach_themed_icon
from core.workers import submit_task
from modules.base import BaseModuleScreen


def format_forecast_weekday(date_str: str, index: int = 0) -> str:
    """Format an ISO YYYY-MM-DD date string into 'Today' or 'Mon, Dec 14'."""
    if index == 0:
        return "Today"
    try:
        dt = datetime.strptime(str(date_str).strip()[:10], "%Y-%m-%d")
        return f"{dt.strftime('%a, %b')} {dt.day}"
    except ValueError:
        return str(date_str)


def estimate_dew_point_c(temp_c: float | None, humidity_pct: float | None) -> float | None:
    """Approximate dew point (°C) using the Magnus-Tetens formula."""
    if temp_c is None or humidity_pct is None or float(humidity_pct) <= 0:
        return None
    t = float(temp_c)
    rh = max(1.0, min(100.0, float(humidity_pct)))
    a, b = 17.625, 243.04
    gamma = math.log(rh / 100.0) + (a * t) / (b + t)
    return (b * gamma) / (a - gamma)


def uv_severity_label(uv: float) -> str:
    if uv < 3.0:
        return "Low"
    if uv < 6.0:
        return "Moderate"
    if uv < 8.0:
        return "High"
    if uv < 11.0:
        return "Very High"
    return "Extreme"


def format_last_updated_label(iso_str: str | None) -> str:
    """Format an ISO timestamp into 'Last updated: HH:MM AM/PM' local time."""
    if not iso_str:
        dt = datetime.now()
    else:
        try:
            parsed = datetime.fromisoformat(str(iso_str).replace("Z", "+00:00"))
            dt = parsed.astimezone() if parsed.tzinfo is not None else parsed
        except ValueError:
            dt = datetime.now()
    hour12 = dt.strftime("%I:%M %p").lstrip("0")
    return f"Last updated: {hour12}"


def format_sun_time(iso_str: str | None, fallback: str = "--") -> str:
    if not iso_str:
        return fallback
    try:
        dt = datetime.fromisoformat(str(iso_str).replace("Z", "+00:00"))
        return dt.strftime("%I:%M %p").lstrip("0")
    except ValueError:
        return str(iso_str)[-5:] or fallback


def compute_sun_progress(sunrise_iso: str, sunset_iso: str, now_dt: datetime | None = None) -> float:
    """Return normalized [0.0..1.0] progress of sun between sunrise and sunset."""
    try:
        sr = datetime.fromisoformat(sunrise_iso.replace("Z", "+00:00")).replace(tzinfo=None)
        ss = datetime.fromisoformat(sunset_iso.replace("Z", "+00:00")).replace(tzinfo=None)
        cur = (now_dt or datetime.now()).replace(tzinfo=None)
        span = (ss - sr).total_seconds()
        if span <= 0:
            return 0.5
        return max(0.0, min(1.0, (cur - sr).total_seconds() / span))
    except Exception:  # noqa: BLE001
        return 0.5


def wmo_code_info(code: int, is_day: bool = True) -> tuple[str, str]:
    """Map WMO weather code to (description, icon_kind)."""
    if code == 0:
        return ("Clear Sky", "sun" if is_day else "moon")
    if code in (1, 2):
        return ("Partly Cloudy", "partly_cloudy")
    if code == 3:
        return ("Overcast", "cloudy")
    if code in (45, 48):
        return ("Foggy", "fog")
    if code in (51, 53, 55, 56, 57, 61, 63, 65, 66, 67, 80, 81, 82):
        return ("Rain / Showers", "rain")
    if code in (71, 73, 75, 77, 85, 86):
        return ("Snow", "snow")
    if code in (95, 96, 99):
        return ("Thunderstorm", "storm")
    return ("Cloudy", "cloudy")


def wind_direction_compass(degrees: float) -> str:
    dirs = ("N", "NE", "E", "SE", "S", "SW", "W", "NW")
    idx = int((degrees + 22.5) // 45) % 8
    return dirs[idx]


def c_to_f(temp_c: float) -> float:
    return (temp_c * 9.0 / 5.0) + 32.0


def format_temp(temp_c: float | None, unit: str) -> str:
    if temp_c is None:
        return "--"
    val = c_to_f(temp_c) if unit == "F" else temp_c
    return f"{val:.1f}°{unit}"


class VectorWeatherIcon(QWidget):
    """Custom QPainter vector weather icon adapting cleanly to WMO condition codes."""

    def __init__(self, size: int = 72, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._kind = "sun"
        self.setFixedSize(size, size)

    def set_condition(self, icon_kind: str) -> None:
        self._kind = icon_kind
        self.update()

    def paintEvent(self, _event: QPaintEvent) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        w, h = self.width(), self.height()
        s = min(w, h)

        def draw_sun(cx: float, cy: float, r: float) -> None:
            p.setPen(QPen(QColor("#F59F00"), max(2, int(s * 0.05)), Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
            for i in range(8):
                import math
                ang = i * math.pi / 4.0
                p.drawLine(
                    int(cx + math.cos(ang) * r * 1.25),
                    int(cy + math.sin(ang) * r * 1.25),
                    int(cx + math.cos(ang) * r * 1.65),
                    int(cy + math.sin(ang) * r * 1.65),
                )
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor("#FCC419"))
            p.drawEllipse(int(cx - r), int(cy - r), int(2 * r), int(2 * r))

        def draw_cloud(ox: float, oy: float, scale: float, color: str = "#E9ECEF") -> None:
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor(color))
            p.drawEllipse(int(ox + 8 * scale), int(oy + 18 * scale), int(26 * scale), int(26 * scale))
            p.drawEllipse(int(ox + 22 * scale), int(oy + 6 * scale), int(32 * scale), int(32 * scale))
            p.drawEllipse(int(ox + 42 * scale), int(oy + 16 * scale), int(24 * scale), int(24 * scale))
            p.drawRoundedRect(int(ox + 16 * scale), int(oy + 24 * scale), int(42 * scale), int(20 * scale), 8, 8)

        if self._kind == "sun":
            draw_sun(w * 0.5, h * 0.5, s * 0.24)
        elif self._kind == "moon":
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor("#FFD43B"))
            moon_path = QPainterPath()
            moon_path.addEllipse(w * 0.24, h * 0.22, s * 0.52, s * 0.52)
            cutout_path = QPainterPath()
            cutout_path.addEllipse(w * 0.38, h * 0.16, s * 0.45, s * 0.45)
            p.drawPath(moon_path.subtracted(cutout_path))
        elif self._kind == "partly_cloudy":
            draw_sun(w * 0.65, h * 0.34, s * 0.17)
            draw_cloud(w * 0.08, h * 0.22, s / 72.0, "#F1F3F5")
        elif self._kind == "rain":
            draw_cloud(w * 0.08, h * 0.10, s / 72.0, "#CED4DA")
            p.setPen(QPen(QColor("#339AF0"), max(2, int(s * 0.05)), Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
            for rx in (0.30, 0.50, 0.70):
                p.drawLine(int(w * rx), int(h * 0.68), int(w * (rx - 0.06)), int(h * 0.86))
        elif self._kind == "storm":
            draw_cloud(w * 0.08, h * 0.08, s / 72.0, "#ADB5BD")
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor("#FFD43B"))
            from PySide6.QtCore import QPoint
            p.drawPolygon(
                [
                    QPoint(int(w * 0.52), int(h * 0.52)),
                    QPoint(int(w * 0.38), int(h * 0.72)),
                    QPoint(int(w * 0.50), int(h * 0.72)),
                    QPoint(int(w * 0.44), int(h * 0.90)),
                    QPoint(int(w * 0.64), int(h * 0.66)),
                    QPoint(int(w * 0.52), int(h * 0.66)),
                ]
            )
        elif self._kind == "snow":
            draw_cloud(w * 0.08, h * 0.10, s / 72.0, "#DEE2E6")
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor("#A5D8FF"))
            for sx in (0.30, 0.50, 0.70):
                p.drawEllipse(int(w * sx - 3), int(h * 0.74), 6, 6)
        elif self._kind == "fog":
            draw_cloud(w * 0.08, h * 0.08, s / 72.0, "#CED4DA")
            p.setPen(QPen(QColor("#868E96"), max(2, int(s * 0.05)), Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
            p.drawLine(int(w * 0.2), int(h * 0.72), int(w * 0.8), int(h * 0.72))
            p.drawLine(int(w * 0.25), int(h * 0.84), int(w * 0.75), int(h * 0.84))
        else:
            draw_cloud(w * 0.08, h * 0.18, s / 72.0, "#DEE2E6")


class TempRangeBar(QWidget):
    """Visual min/max temperature range bar for the 7-day forecast."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._start_frac = 0.2
        self._end_frac = 0.8
        self.setFixedSize(140, 14)

    def set_range(self, day_min: float, day_max: float, week_min: float, week_max: float) -> None:
        span = max(0.1, week_max - week_min)
        self._start_frac = max(0.0, min(1.0, (day_min - week_min) / span))
        self._end_frac = max(self._start_frac + 0.06, min(1.0, (day_max - week_min) / span))
        self.update()

    def paintEvent(self, _event: QPaintEvent) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        w, h = self.width(), self.height()
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(128, 128, 128, 55))
        p.drawRoundedRect(0, 3, w, h - 6, 4, 4)

        x0 = int(self._start_frac * w)
        x1 = int(self._end_frac * w)
        p.setBrush(QColor("#F59F00"))
        p.drawRoundedRect(x0, 3, max(8, x1 - x0), h - 6, 4, 4)


class WindCompassGauge(QWidget):
    """Painted circular compass rose with directional wind arrow."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._deg = 0.0
        self._accent = QColor("#5C3A21")
        self._text = QColor("#2B1B10")
        self._ring = QColor("#C8B7A6")
        self.setFixedSize(64, 64)

    def set_value(self, deg: float) -> None:
        self._deg = float(deg) % 360.0
        self.update()

    def set_theme_colors(self, pal: ThemePalette) -> None:
        self._accent = QColor(pal.accent)
        self._text = QColor(pal.text_primary)
        self._ring = QColor(pal.border_hover)
        self.update()

    def paintEvent(self, _event: QPaintEvent) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        cx, cy = self.width() / 2.0, self.height() / 2.0
        r = min(self.width(), self.height()) * 0.40

        p.setPen(QPen(self._ring, 1.8))
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawEllipse(QPointF(cx, cy), r, r)

        p.setPen(self._text)
        f = p.font()
        f.setPointSize(7)
        f.setBold(True)
        p.setFont(f)
        p.drawText(QRectF(cx - 8, cy - r - 3, 16, 12), Qt.AlignmentFlag.AlignCenter, "N")

        rad = math.radians(self._deg - 90.0)
        tip = QPointF(cx + math.cos(rad) * (r * 0.78), cy + math.sin(rad) * (r * 0.78))
        tail = QPointF(cx - math.cos(rad) * (r * 0.55), cy - math.sin(rad) * (r * 0.55))
        p.setPen(QPen(self._accent, 2.4, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
        p.drawLine(tail, tip)
        p.setBrush(self._accent)
        p.setPen(Qt.PenStyle.NoPen)
        p.drawEllipse(tip, 3.2, 3.2)


class MetricBarGauge(QWidget):
    """Horizontal visual fill bar supporting solid fill or UV spectrum gradient."""

    def __init__(self, gradient_uv: bool = False, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._fraction = 0.0
        self._gradient_uv = gradient_uv
        self._fill = QColor("#0B72B9")
        self._track = QColor(128, 128, 128, 55)
        self.setFixedHeight(14)

    def set_fraction(self, frac: float, color_hex: str | None = None) -> None:
        self._fraction = max(0.0, min(1.0, float(frac)))
        if color_hex:
            self._fill = QColor(color_hex)
        self.update()

    def set_theme_colors(self, pal: ThemePalette) -> None:
        if not self._gradient_uv:
            self._fill = QColor(pal.accent)
        self._track = QColor(pal.bg_secondary)
        self.update()

    def paintEvent(self, _event: QPaintEvent) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        w, h = self.width(), self.height()
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(self._track)
        p.drawRoundedRect(0, 3, w, h - 6, 4, 4)

        if self._gradient_uv:
            grad = QLinearGradient(0, 0, w, 0)
            grad.setColorAt(0.0, QColor("#2FB344"))
            grad.setColorAt(0.35, QColor("#F59F00"))
            grad.setColorAt(0.65, QColor("#F76707"))
            grad.setColorAt(0.85, QColor("#E03131"))
            grad.setColorAt(1.0, QColor("#9C36B5"))
            p.setBrush(grad)
            p.drawRoundedRect(0, 3, w, h - 6, 4, 4)
            marker_x = max(5, min(w - 5, int(self._fraction * w)))
            p.setBrush(QColor("#FFFFFF"))
            p.setPen(QPen(QColor("#1A1A1A"), 1.5))
            p.drawEllipse(QPointF(marker_x, h / 2.0), 5.0, 5.0)
        else:
            p.setBrush(self._fill)
            fill_w = int(self._fraction * w)
            if fill_w > 0:
                p.drawRoundedRect(0, 3, max(8, fill_w), h - 6, 4, 4)


class BarometerArcGauge(QWidget):
    """Semicircular barometer dial displaying atmospheric pressure in 960..1050 hPa."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._pressure = 1013.0
        self._accent = QColor("#5C3A21")
        self._track = QColor("#C8B7A6")
        self.setFixedSize(78, 48)

    def set_pressure(self, hpa: float) -> None:
        self._pressure = float(hpa)
        self.update()

    def set_theme_colors(self, pal: ThemePalette) -> None:
        self._accent = QColor(pal.accent)
        self._track = QColor(pal.border_hover)
        self.update()

    def paintEvent(self, _event: QPaintEvent) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        rect = QRectF(8, 6, self.width() - 16, (self.height() - 10) * 2.0)
        p.setPen(QPen(self._track, 4.0, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
        p.drawArc(rect, 0, 180 * 16)

        frac = max(0.0, min(1.0, (self._pressure - 960.0) / 90.0))
        p.setPen(QPen(self._accent, 4.0, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
        p.drawArc(rect, 180 * 16, int(-frac * 180.0 * 16))

        cx, cy = self.width() / 2.0, self.height() - 6.0
        ang = math.radians(180.0 - frac * 180.0)
        r = (self.width() - 22) / 2.0
        tip = QPointF(cx + math.cos(ang) * r, cy - math.sin(ang) * r)
        p.setPen(QPen(self._accent, 2.2, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
        p.drawLine(QPointF(cx, cy), tip)


class SunPathArcGauge(QWidget):
    """Solar path arc diagram plotting current sun dot between sunrise and sunset."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._progress = 0.5
        self._arc_color = QColor("#F59F00")
        self._horizon = QColor("#B0A090")
        self.setFixedHeight(52)

    def set_progress(self, progress: float) -> None:
        self._progress = max(0.0, min(1.0, float(progress)))
        self.update()

    def set_theme_colors(self, pal: ThemePalette) -> None:
        self._arc_color = QColor(pal.warning)
        self._horizon = QColor(pal.border_hover)
        self.update()

    def paintEvent(self, _event: QPaintEvent) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        w, h = float(self.width()), float(self.height())
        base_y = h - 10.0
        p.setPen(QPen(self._horizon, 1.4, Qt.PenStyle.DashLine))
        p.drawLine(QPointF(8, base_y), QPointF(w - 8, base_y))

        arc_rect = QRectF(14.0, 8.0, max(20.0, w - 28.0), max(20.0, (base_y - 8.0) * 2.0))
        p.setPen(QPen(self._arc_color, 2.2))
        p.drawArc(arc_rect, 0, 180 * 16)

        cx = w / 2.0
        rx = arc_rect.width() / 2.0
        ry = arc_rect.height() / 2.0
        ang = math.radians(180.0 * (1.0 - self._progress))
        sun_x = cx + math.cos(ang) * rx
        sun_y = base_y - math.sin(ang) * ry
        p.setPen(QPen(QColor("#FFF3BF"), 1.5))
        p.setBrush(QColor("#FFD43B"))
        p.drawEllipse(QPointF(sun_x, sun_y), 5.5, 5.5)


class WeatherMetricCard(QFrame):
    """Dedicated interactive weather detail card with title, gauge, big readout & status."""

    def __init__(self, title: str, gauge: QWidget, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("PanelSurface")
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setMinimumHeight(124)
        self._gauge = gauge

        layout = QVBoxLayout(self)
        layout.setContentsMargins(14, 12, 14, 12)
        layout.setSpacing(6)

        hdr = QHBoxLayout()
        self.title_lbl = QLabel(title)
        self.title_lbl.setObjectName("SecondaryLabel")
        hdr.addWidget(self.title_lbl)
        hdr.addStretch(1)
        layout.addLayout(hdr)

        mid = QHBoxLayout()
        mid.setSpacing(10)
        text_col = QVBoxLayout()
        text_col.setSpacing(2)
        self.value_lbl = QLabel("--")
        self.value_lbl.setStyleSheet("font-size: 20px; font-weight: 800;")
        self.sub_lbl = QLabel("--")
        self.sub_lbl.setObjectName("MutedLabel")
        self.sub_lbl.setWordWrap(True)
        text_col.addWidget(self.value_lbl)
        text_col.addWidget(self.sub_lbl)
        mid.addLayout(text_col, 1)
        if not isinstance(gauge, (MetricBarGauge, SunPathArcGauge)):
            mid.addWidget(gauge, alignment=Qt.AlignmentFlag.AlignCenter)
        layout.addLayout(mid)
        if isinstance(gauge, (MetricBarGauge, SunPathArcGauge)):
            layout.addWidget(gauge)

    def apply_theme(self, palette: ThemePalette) -> None:
        if hasattr(self._gauge, "set_theme_colors"):
            self._gauge.set_theme_colors(palette)


class OpenMeteoClient:
    """Keyless Open-Meteo Geocoding + Forecast client using certifi HTTPS verification."""

    def __init__(self, opener: Callable[..., Any] | None = None) -> None:
        self._opener = opener or urllib.request.urlopen
        self._ssl_ctx = create_secure_ssl_context()

    def search_locations(self, query: str, count: int = 8) -> list[dict[str, Any]]:
        url = enforce_https_url(
            "https://geocoding-api.open-meteo.com/v1/search?"
            + urllib.parse.urlencode({"name": query, "count": count, "language": "en", "format": "json"})
        )
        req = urllib.request.Request(url, headers={"User-Agent": "SmartDesk-Weather/1.0"})
        with self._opener(req, context=self._ssl_ctx, timeout=6) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        return list(data.get("results") or [])

    def fetch_forecast(self, name: str, lat: float, lon: float, country: str = "") -> dict[str, Any]:
        url = enforce_https_url(
            "https://api.open-meteo.com/v1/forecast?"
            + urllib.parse.urlencode(
                {
                    "latitude": lat,
                    "longitude": lon,
                    "current": (
                        "temperature_2m,relative_humidity_2m,apparent_temperature,"
                        "dew_point_2m,pressure_msl,wind_speed_10m,wind_direction_10m,"
                        "wind_gusts_10m,uv_index,visibility,weather_code,is_day"
                    ),
                    "hourly": "temperature_2m,weather_code,uv_index,visibility,dew_point_2m",
                    "daily": "weather_code,temperature_2m_max,temperature_2m_min,uv_index_max,sunrise,sunset",
                    "timezone": "auto",
                    "forecast_days": 7,
                }
            )
        )
        req = urllib.request.Request(url, headers={"User-Agent": "SmartDesk-Weather/1.0"})
        with self._opener(req, context=self._ssl_ctx, timeout=6) as resp:
            data = json.loads(resp.read().decode("utf-8"))

        return {
            "city": f"{name}, {country}".strip(", "),
            "name": name,
            "country": country,
            "latitude": lat,
            "longitude": lon,
            "current": data.get("current", {}),
            "hourly": data.get("hourly", {}),
            "daily": data.get("daily", {}),
            "fetched_at": datetime.now(timezone.utc).isoformat(),
            "source": "Live",
        }

    def detect_location_by_ip(self) -> dict[str, Any]:
        """Detect approximate coordinates and city via HTTPS IP geolocation with failover."""
        endpoints = (
            ("https://ipapi.co/json/", "city", "country_name", "latitude", "longitude"),
            ("https://ipwho.is/", "city", "country", "latitude", "longitude"),
        )
        last_err: Exception | None = None
        for raw_url, city_k, country_k, lat_k, lon_k in endpoints:
            try:
                url = enforce_https_url(raw_url)
                req = urllib.request.Request(url, headers={"User-Agent": "SmartDesk-Weather/1.0"})
                with self._opener(req, context=self._ssl_ctx, timeout=5) as resp:
                    data = json.loads(resp.read().decode("utf-8"))
                lat = float(data[lat_k])
                lon = float(data[lon_k])
                city = str(data.get(city_k) or "Current Location")
                country = str(data.get(country_k) or "")
                return {"name": city, "country": country, "latitude": lat, "longitude": lon}
            except Exception as exc:  # noqa: BLE001
                last_err = exc
        raise RuntimeError(f"IP geolocation failed: {last_err}")


class WeatherAppModule(BaseModuleScreen):
    """Weather App with SQLite immediate-cache render, autocomplete, 24h & 7d forecasts."""

    module_id = "weather"
    title = "Weather App"
    subtitle = "Keyless Open-Meteo conditions, 24-hour & 7-day forecasts with SQLite cache"
    icon_name = "weather"

    def __init__(
        self,
        db: DatabaseManager,
        client: OpenMeteoClient | None = None,
        auto_fetch: bool = True,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(db, parent)
        self.client = client or OpenMeteoClient()
        self._unit = self.db.get_setting("weather_unit", "C") or "C"
        self._unit_btn: QPushButton | None = None
        self._active_city = {
            "name": "New Delhi",
            "country": "India",
            "latitude": 28.6139,
            "longitude": 77.2090,
        }
        self._last_payload: dict[str, Any] | None = None

        self._autocomplete_timer = QTimer(self)
        self._autocomplete_timer.setSingleShot(True)
        self._autocomplete_timer.setInterval(300)
        self._autocomplete_timer.timeout.connect(self._fetch_autocomplete_async)

        self._build_ui()
        self._load_saved_cities_async()
        if auto_fetch:
            self._load_cached_then_refresh()

    def create_action_controls(self) -> list[QWidget]:
        self._unit_btn = QPushButton(f"°{self._unit}")
        self._unit_btn.setObjectName("WeatherUnitBtn")
        self._unit_btn.setMinimumWidth(58)
        self._unit_btn.clicked.connect(self.toggle_unit)

        refresh_btn = QPushButton("Refresh")
        attach_themed_icon(refresh_btn, "refresh")
        refresh_btn.clicked.connect(self.refresh_active_weather)
        return [self._unit_btn, refresh_btn]

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(20, 16, 20, 16)
        root.setSpacing(12)

        # Search + Save City row
        search_row = QHBoxLayout()
        self._search_input = QLineEdit()
        self._search_input.setObjectName("WeatherSearchInput")
        self._search_input.setPlaceholderText("Search city or location (autocomplete)...")
        self._search_input.textEdited.connect(lambda _t: self._autocomplete_timer.start())
        self._search_input.returnPressed.connect(self._search_and_select_first)

        search_btn = QPushButton("Search")
        search_btn.setObjectName("AccentButton")
        attach_themed_icon(search_btn, "search", role="accent_text")
        search_btn.clicked.connect(self._search_and_select_first)

        self._my_loc_btn = QPushButton("My Location")
        self._my_loc_btn.setObjectName("WeatherMyLocationBtn")
        self._my_loc_btn.setToolTip("Detect approximate city via IP geolocation")
        self._my_loc_btn.clicked.connect(self.detect_my_location)

        save_city_btn = QPushButton("+ Save City")
        save_city_btn.setObjectName("WeatherSaveCityBtn")
        attach_themed_icon(save_city_btn, "save")
        save_city_btn.clicked.connect(self.save_current_city)

        search_row.addWidget(self._search_input, 1)
        search_row.addWidget(search_btn)
        search_row.addWidget(self._my_loc_btn)
        search_row.addWidget(save_city_btn)
        root.addLayout(search_row)

        # Autocomplete suggestions dropdown list
        self._suggestions_list = QListWidget()
        self._suggestions_list.setObjectName("WeatherAutocompleteList")
        self._suggestions_list.setMaximumHeight(130)
        self._suggestions_list.setVisible(False)
        self._suggestions_list.itemClicked.connect(self._on_suggestion_clicked)
        root.addWidget(self._suggestions_list)

        # Saved Cities strip
        saved_scroll = QScrollArea()
        saved_scroll.setWidgetResizable(True)
        saved_scroll.setFixedHeight(44)
        saved_scroll.setFrameShape(QFrame.Shape.NoFrame)
        self._saved_strip_widget = QWidget()
        self._saved_strip_layout = QHBoxLayout(self._saved_strip_widget)
        self._saved_strip_layout.setContentsMargins(0, 2, 0, 2)
        self._saved_strip_layout.setSpacing(8)
        self._saved_strip_layout.addStretch(1)
        saved_scroll.setWidget(self._saved_strip_widget)
        root.addWidget(saved_scroll)

        # Scrollable weather content body: Hero + 24h Hourly + 7-Day + 3x2 Detail Metric Cards
        body_scroll = QScrollArea()
        body_scroll.setWidgetResizable(True)
        body_scroll.setFrameShape(QFrame.Shape.NoFrame)
        body_widget = QWidget()
        body_layout = QVBoxLayout(body_widget)
        body_layout.setContentsMargins(0, 0, 4, 0)
        body_layout.setSpacing(12)

        # Current Weather Hero Card
        hero = QFrame()
        hero.setObjectName("PanelSurface")
        hero_layout = QHBoxLayout(hero)
        hero_layout.setContentsMargins(20, 16, 20, 16)
        hero_layout.setSpacing(18)

        self._hero_icon = VectorWeatherIcon(size=84)
        hero_layout.addWidget(self._hero_icon)

        left_info = QVBoxLayout()
        left_info.setSpacing(4)
        self._city_lbl = QLabel("New Delhi, India")
        self._city_lbl.setStyleSheet("font-size: 20px; font-weight: 700;")
        self._temp_lbl = QLabel("--")
        self._temp_lbl.setObjectName("WeatherTempLabel")
        self._temp_lbl.setStyleSheet("font-size: 38px; font-weight: 800;")
        self._cond_lbl = QLabel("Loading...")
        self._cond_lbl.setObjectName("MutedLabel")
        self._last_updated_lbl = QLabel("Last updated: --")
        self._last_updated_lbl.setObjectName("MutedLabel")
        left_info.addWidget(self._city_lbl)
        left_info.addWidget(self._temp_lbl)
        left_info.addWidget(self._cond_lbl)
        left_info.addWidget(self._last_updated_lbl)
        hero_layout.addLayout(left_info, 1)

        metrics_col = QVBoxLayout()
        metrics_col.setSpacing(4)
        self._feels_lbl = QLabel("Feels like: --")
        self._humidity_lbl = QLabel("Humidity: --")
        self._wind_lbl = QLabel("Wind: --")
        self._uv_pressure_lbl = QLabel("UV: --   •   Pressure: --")
        for lbl in (self._feels_lbl, self._humidity_lbl, self._wind_lbl, self._uv_pressure_lbl):
            lbl.setStyleSheet("font-size: 13px; font-weight: 600;")
            metrics_col.addWidget(lbl)
        hero_layout.addLayout(metrics_col)
        body_layout.addWidget(hero)

        # 24-Hour Scrollable Hourly Forecast
        hourly_card = QFrame()
        hourly_card.setObjectName("PanelSurface")
        hourly_card_layout = QVBoxLayout(hourly_card)
        hourly_card_layout.setContentsMargins(14, 10, 14, 10)
        hourly_card_layout.setSpacing(6)

        h_hdr = QLabel("24-Hour Forecast")
        h_hdr.setObjectName("SecondaryLabel")
        hourly_card_layout.addWidget(h_hdr)

        hourly_scroll = QScrollArea()
        hourly_scroll.setWidgetResizable(True)
        hourly_scroll.setFixedHeight(112)
        hourly_scroll.setFrameShape(QFrame.Shape.NoFrame)
        self._hourly_container = QWidget()
        self._hourly_layout = QHBoxLayout(self._hourly_container)
        self._hourly_layout.setContentsMargins(0, 0, 0, 0)
        self._hourly_layout.setSpacing(10)
        hourly_scroll.setWidget(self._hourly_container)
        hourly_card_layout.addWidget(hourly_scroll)
        body_layout.addWidget(hourly_card)

        # 7-Day Forecast with min/max bars
        daily_card = QFrame()
        daily_card.setObjectName("PanelSurface")
        daily_card_layout = QVBoxLayout(daily_card)
        daily_card_layout.setContentsMargins(14, 12, 14, 12)
        daily_card_layout.setSpacing(6)

        d_hdr = QLabel("7-Day Forecast")
        d_hdr.setObjectName("SecondaryLabel")
        daily_card_layout.addWidget(d_hdr)

        self._daily_rows_layout = QVBoxLayout()
        self._daily_rows_layout.setSpacing(6)
        daily_card_layout.addLayout(self._daily_rows_layout)
        body_layout.addWidget(daily_card)

        # 3x2 Responsive Grid of 6 Dedicated Interactive Detail Metric Cards
        details_grid = QGridLayout()
        details_grid.setHorizontalSpacing(12)
        details_grid.setVerticalSpacing(12)

        self._wind_gauge = WindCompassGauge()
        self._humidity_gauge = MetricBarGauge(gradient_uv=False)
        self._uv_gauge = MetricBarGauge(gradient_uv=True)
        self._pressure_gauge = BarometerArcGauge()
        self._visibility_gauge = MetricBarGauge(gradient_uv=False)
        self._sun_gauge = SunPathArcGauge()

        self._card_wind = WeatherMetricCard("Wind", self._wind_gauge)
        self._card_humidity = WeatherMetricCard("Humidity", self._humidity_gauge)
        self._card_uv = WeatherMetricCard("UV Index", self._uv_gauge)
        self._card_pressure = WeatherMetricCard("Pressure", self._pressure_gauge)
        self._card_visibility = WeatherMetricCard("Visibility", self._visibility_gauge)
        self._card_sun = WeatherMetricCard("Sun Path", self._sun_gauge)
        self._metric_cards = [
            self._card_wind,
            self._card_humidity,
            self._card_uv,
            self._card_pressure,
            self._card_visibility,
            self._card_sun,
        ]
        for idx, card in enumerate(self._metric_cards):
            details_grid.addWidget(card, idx // 3, idx % 3)

        body_layout.addLayout(details_grid)
        body_scroll.setWidget(body_widget)
        root.addWidget(body_scroll, 1)

    def toggle_unit(self) -> None:
        self._unit = "F" if self._unit == "C" else "C"
        if self._unit_btn is not None:
            self._unit_btn.setText(f"°{self._unit}")
        submit_task(self.db.set_setting, "weather_unit", self._unit)
        if self._last_payload is not None:
            self._render_payload(self._last_payload)

    def _city_cache_key(self, city: dict[str, Any]) -> str:
        return f"{city['name'].lower()}|{round(float(city['latitude']), 2)}|{round(float(city['longitude']), 2)}"

    def _load_cached_then_refresh(self) -> None:
        key = self._city_cache_key(self._active_city)

        def _read_cache() -> dict[str, Any] | None:
            row = self.db.query_one("SELECT payload_json FROM weather_cache WHERE city = ?", (key,))
            if not row:
                return None
            data = json.loads(row["payload_json"])
            data["source"] = "Cached"
            return data

        def _on_cache(data: dict[str, Any] | None) -> None:
            if data is not None:
                self._render_payload(data)
            self.refresh_active_weather()

        submit_task(_read_cache, on_success=_on_cache)

    def refresh_active_weather(self) -> None:
        city = dict(self._active_city)
        key = self._city_cache_key(city)

        def _fetch() -> dict[str, Any]:
            payload = self.client.fetch_forecast(
                city["name"],
                float(city["latitude"]),
                float(city["longitude"]),
                str(city.get("country", "")),
            )
            self.db.execute(
                """
                INSERT INTO weather_cache (city, payload_json, updated_at)
                VALUES (?, ?, ?)
                ON CONFLICT(city) DO UPDATE SET
                    payload_json = excluded.payload_json,
                    updated_at = excluded.updated_at
                """,
                (key, json.dumps(payload), datetime.now(timezone.utc).isoformat()),
            )
            return payload

        submit_task(
            _fetch,
            on_success=self._render_payload,
            on_error=lambda _e: self._on_fetch_error(),
        )

    def _on_fetch_error(self) -> None:
        if self._last_payload is None:
            self._cond_lbl.setText("Offline — no cached weather available for this location")

    def _fetch_autocomplete_async(self) -> None:
        q = self._search_input.text().strip()
        if len(q) < 2:
            self._suggestions_list.setVisible(False)
            return
        submit_task(
            self.client.search_locations,
            q,
            on_success=self._populate_autocomplete,
            on_error=lambda _e: self._suggestions_list.setVisible(False),
        )

    def _populate_autocomplete(self, results: list[dict[str, Any]]) -> None:
        self._suggestions_list.clear()
        if not results:
            self._suggestions_list.setVisible(False)
            return
        for loc in results:
            label = ", ".join(p for p in (loc.get("name"), loc.get("admin1"), loc.get("country")) if p)
            item = QListWidgetItem(label)
            item.setData(Qt.ItemDataRole.UserRole, loc)
            self._suggestions_list.addItem(item)
        self._suggestions_list.setVisible(True)

    def _on_suggestion_clicked(self, item: QListWidgetItem) -> None:
        loc = item.data(Qt.ItemDataRole.UserRole)
        self._suggestions_list.setVisible(False)
        if isinstance(loc, dict):
            self.select_city(
                str(loc.get("name", "")),
                float(loc.get("latitude", 0.0)),
                float(loc.get("longitude", 0.0)),
                str(loc.get("country", "")),
            )

    def _search_and_select_first(self) -> None:
        q = self._search_input.text().strip()
        if not q:
            return
        self._suggestions_list.setVisible(False)

        def _search() -> list[dict[str, Any]]:
            return self.client.search_locations(q, count=1)

        def _done(results: list[dict[str, Any]]) -> None:
            if results:
                loc = results[0]
                self.select_city(
                    str(loc.get("name", q)),
                    float(loc.get("latitude", 0.0)),
                    float(loc.get("longitude", 0.0)),
                    str(loc.get("country", "")),
                )

        submit_task(_search, on_success=_done)

    def select_city(self, name: str, lat: float, lon: float, country: str = "") -> None:
        self._active_city = {
            "name": name,
            "country": country,
            "latitude": lat,
            "longitude": lon,
        }
        self._city_lbl.setText(f"{name}, {country}".strip(", "))
        self._load_cached_then_refresh()

    def detect_my_location(self) -> None:
        """Detect local coordinates via HTTPS IP geolocation and fetch weather."""
        self._my_loc_btn.setEnabled(False)
        self._cond_lbl.setText("Detecting your location...")

        def _detect() -> dict[str, Any]:
            return self.client.detect_location_by_ip()

        def _done(loc: dict[str, Any]) -> None:
            self._my_loc_btn.setEnabled(True)
            self.select_city(
                str(loc["name"]),
                float(loc["latitude"]),
                float(loc["longitude"]),
                str(loc.get("country", "")),
            )

        def _err(_msg: str) -> None:
            self._my_loc_btn.setEnabled(True)
            self._cond_lbl.setText("Unable to detect location automatically")

        submit_task(_detect, on_success=_done, on_error=_err)

    def apply_theme(self, palette: ThemePalette) -> None:
        super().apply_theme(palette)
        for card in self._metric_cards:
            card.apply_theme(palette)

    def save_current_city(self) -> None:
        c = self._active_city

        def _insert() -> list[dict[str, Any]]:
            self.db.execute(
                """
                INSERT OR IGNORE INTO weather_saved_cities (name, latitude, longitude, country, created_at)
                VALUES (?, ?, ?, ?, ?)
                """,
                (c["name"], float(c["latitude"]), float(c["longitude"]), c.get("country", ""), datetime.now(timezone.utc).isoformat()),
            )
            return self.db.query_all(
                "SELECT id, name, latitude, longitude, country FROM weather_saved_cities ORDER BY id ASC"
            )

        submit_task(_insert, on_success=self._render_saved_cities)

    def _load_saved_cities_async(self) -> None:
        def _query() -> list[dict[str, Any]]:
            rows = self.db.query_all(
                "SELECT id, name, latitude, longitude, country FROM weather_saved_cities ORDER BY id ASC"
            )
            if not rows:
                now = datetime.now(timezone.utc).isoformat()
                defaults = [
                    ("New Delhi", 28.6139, 77.2090, "India"),
                    ("Bengaluru", 12.9716, 77.5946, "India"),
                    ("London", 51.5072, -0.1276, "United Kingdom"),
                ]
                for name, lat, lon, country in defaults:
                    self.db.execute(
                        "INSERT OR IGNORE INTO weather_saved_cities (name, latitude, longitude, country, created_at) VALUES (?, ?, ?, ?, ?)",
                        (name, lat, lon, country, now),
                    )
                rows = self.db.query_all(
                    "SELECT id, name, latitude, longitude, country FROM weather_saved_cities ORDER BY id ASC"
                )
            return rows

        submit_task(_query, on_success=self._render_saved_cities)

    def remove_saved_city(self, city_id: int) -> None:
        """Delete a city from the SQLite saved cities list and refresh chips."""
        def _delete() -> list[dict[str, Any]]:
            self.db.execute("DELETE FROM weather_saved_cities WHERE id = ?", (int(city_id),))
            return self.db.query_all(
                "SELECT id, name, latitude, longitude, country FROM weather_saved_cities ORDER BY id ASC"
            )

        submit_task(_delete, on_success=self._render_saved_cities)

    def _render_saved_cities(self, rows: list[dict[str, Any]]) -> None:
        while self._saved_strip_layout.count() > 0:
            item = self._saved_strip_layout.takeAt(0)
            if item.widget() is not None:
                item.widget().deleteLater()

        for row in rows:
            chip = QFrame()
            chip.setObjectName("SegmentedSwitch")
            chip_l = QHBoxLayout(chip)
            chip_l.setContentsMargins(6, 2, 4, 2)
            chip_l.setSpacing(2)

            btn = QPushButton(f"{row['name']}")
            btn.setObjectName("ChipCityButton")
            btn.setCursor(Qt.CursorShape.PointingHandCursor)
            btn.clicked.connect(
                lambda _c=False, r=row: self.select_city(
                    str(r["name"]), float(r["latitude"]), float(r["longitude"]), str(r.get("country", ""))
                )
            )
            rm_btn = QPushButton("×")
            rm_btn.setObjectName("ChipRemoveButton")
            rm_btn.setFixedSize(22, 22)
            rm_btn.setToolTip(f"Remove {row['name']}")
            rm_btn.setCursor(Qt.CursorShape.PointingHandCursor)
            cid = int(row["id"])
            rm_btn.clicked.connect(lambda _c=False, c_id=cid: self.remove_saved_city(c_id))

            chip_l.addWidget(btn)
            chip_l.addWidget(rm_btn)
            self._saved_strip_layout.addWidget(chip)
        self._saved_strip_layout.addStretch(1)

    def _render_payload(self, data: dict[str, Any]) -> None:
        self._last_payload = data
        cur = data.get("current", {})
        hourly = data.get("hourly", {})
        daily = data.get("daily", {})

        self._city_lbl.setText(str(data.get("city", self._active_city["name"])))
        temp_c = cur.get("temperature_2m")
        feels_c = cur.get("apparent_temperature")
        humidity = cur.get("relative_humidity_2m", "--")
        wind_spd = cur.get("wind_speed_10m", "--")
        wind_dir = cur.get("wind_direction_10m")
        uv = cur.get("uv_index", "--")
        pressure = cur.get("pressure_msl", "--")
        wmo = int(cur.get("weather_code", 0) or 0)
        is_day = bool(cur.get("is_day", 1))
        desc, icon_kind = wmo_code_info(wmo, is_day=is_day)

        self._hero_icon.set_condition(icon_kind)
        self._temp_lbl.setText(format_temp(temp_c, self._unit))
        self._cond_lbl.setText(f"{desc}   •   Source: {data.get('source', 'Live')}")
        self._last_updated_lbl.setText(format_last_updated_label(data.get("fetched_at")))
        self._feels_lbl.setText(f"Feels like: {format_temp(feels_c, self._unit)}")
        self._humidity_lbl.setText(f"Humidity: {humidity}%")
        compass = wind_direction_compass(float(wind_dir)) if wind_dir is not None else ""
        self._wind_lbl.setText(f"Wind: {wind_spd} km/h {compass}".strip())
        self._uv_pressure_lbl.setText(f"UV Index: {uv}   •   Pressure: {pressure} hPa")

        # Update 6 dedicated metric cards
        gusts = cur.get("wind_gusts_10m")
        self._card_wind.value_lbl.setText(f"{wind_spd} km/h" if wind_spd != "--" else "--")
        gust_txt = f" • Gusts {gusts} km/h" if gusts is not None else ""
        self._card_wind.sub_lbl.setText(f"Direction: {compass or '--'}{gust_txt}")
        if wind_dir is not None:
            self._wind_gauge.set_value(float(wind_dir))

        rh_val = float(humidity) if isinstance(humidity, (int, float)) else 0.0
        dew_c = cur.get("dew_point_2m")
        if dew_c is None:
            dew_c = estimate_dew_point_c(temp_c, rh_val if isinstance(humidity, (int, float)) else None)
        self._card_humidity.value_lbl.setText(f"{humidity}%")
        self._card_humidity.sub_lbl.setText(
            f"Dew point: {format_temp(dew_c, self._unit)}" if dew_c is not None else "Moisture level"
        )
        self._humidity_gauge.set_fraction(rh_val / 100.0)

        uv_val = float(uv) if isinstance(uv, (int, float)) else 0.0
        uv_sev = uv_severity_label(uv_val) if isinstance(uv, (int, float)) else "--"
        self._card_uv.value_lbl.setText(f"{uv}")
        self._card_uv.sub_lbl.setText(f"Severity: {uv_sev}")
        self._uv_gauge.set_fraction(min(1.0, uv_val / 11.0))

        press_val = float(pressure) if isinstance(pressure, (int, float)) else 1013.0
        p_status = "High" if press_val > 1018 else ("Low" if press_val < 1006 else "Normal")
        self._card_pressure.value_lbl.setText(f"{pressure} hPa" if pressure != "--" else "--")
        self._card_pressure.sub_lbl.setText(f"{p_status} ({round(press_val)} mb)" if pressure != "--" else "--")
        self._pressure_gauge.set_pressure(press_val)

        raw_vis = cur.get("visibility")
        if raw_vis is None and hourly.get("visibility"):
            raw_vis = hourly["visibility"][0]
        vis_km = (float(raw_vis) / 1000.0) if isinstance(raw_vis, (int, float)) else 10.0
        vis_status = (
            "Crystal Clear" if vis_km >= 16 else ("Good" if vis_km >= 8 else ("Hazy" if vis_km >= 3 else "Low / Fog"))
        )
        self._card_visibility.value_lbl.setText(f"{vis_km:.1f} km")
        self._card_visibility.sub_lbl.setText(f"Condition: {vis_status}")
        self._visibility_gauge.set_fraction(min(1.0, vis_km / 24.0))

        sr_list = daily.get("sunrise") or []
        ss_list = daily.get("sunset") or []
        sr_iso = str(sr_list[0]) if sr_list else ""
        ss_iso = str(ss_list[0]) if ss_list else ""
        sr_txt = format_sun_time(sr_iso, "06:15 AM")
        ss_txt = format_sun_time(ss_iso, "06:15 PM")
        self._card_sun.value_lbl.setText(f"{sr_txt} → {ss_txt}")
        self._card_sun.sub_lbl.setText("Sunrise to Sunset path")
        self._sun_gauge.set_progress(compute_sun_progress(sr_iso, ss_iso) if sr_iso and ss_iso else 0.5)

        # 24-Hour Hourly cards
        while self._hourly_layout.count() > 0:
            it = self._hourly_layout.takeAt(0)
            if it.widget() is not None:
                it.widget().deleteLater()

        h_times = hourly.get("time", [])[:24]
        h_temps = hourly.get("temperature_2m", [])[:24]
        h_codes = hourly.get("weather_code", [])[:24]
        for t_str, h_temp, h_code in zip(h_times, h_temps, h_codes):
            card = QFrame()
            card.setObjectName("SegmentedSwitch")
            card.setFixedWidth(74)
            cl = QVBoxLayout(card)
            cl.setContentsMargins(6, 6, 6, 6)
            cl.setSpacing(2)
            hour_lbl = QLabel(str(t_str)[-5:])
            hour_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
            hour_lbl.setObjectName("MutedLabel")
            mini_icon = VectorWeatherIcon(size=28)
            _, kind = wmo_code_info(int(h_code or 0), True)
            mini_icon.set_condition(kind)
            t_lbl = QLabel(format_temp(h_temp, self._unit))
            t_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
            t_lbl.setStyleSheet("font-weight: 700; font-size: 12px;")
            cl.addWidget(hour_lbl)
            cl.addWidget(mini_icon, alignment=Qt.AlignmentFlag.AlignCenter)
            cl.addWidget(t_lbl)
            self._hourly_layout.addWidget(card)
        self._hourly_layout.addStretch(1)

        # 7-Day Forecast rows
        while self._daily_rows_layout.count() > 0:
            it = self._daily_rows_layout.takeAt(0)
            if it.widget() is not None:
                it.widget().deleteLater()

        d_times = daily.get("time", [])[:7]
        d_mins = daily.get("temperature_2m_min", [])[:7]
        d_maxs = daily.get("temperature_2m_max", [])[:7]
        d_codes = daily.get("weather_code", [])[:7]
        if d_mins and d_maxs:
            week_min = min(float(x) for x in d_mins)
            week_max = max(float(x) for x in d_maxs)
            for idx, (dt_str, d_min, d_max, d_code) in enumerate(zip(d_times, d_mins, d_maxs, d_codes)):
                row_w = QWidget()
                rl = QHBoxLayout(row_w)
                rl.setContentsMargins(4, 2, 4, 2)
                rl.setSpacing(12)
                day_lbl = QLabel(format_forecast_weekday(str(dt_str), idx))
                day_lbl.setFixedWidth(108)
                d_icon = VectorWeatherIcon(size=22)
                d_desc, d_kind = wmo_code_info(int(d_code or 0), True)
                d_icon.set_condition(d_kind)
                cond_lbl = QLabel(d_desc)
                cond_lbl.setObjectName("MutedLabel")
                cond_lbl.setFixedWidth(115)
                min_lbl = QLabel(format_temp(float(d_min), self._unit))
                min_lbl.setFixedWidth(64)
                bar = TempRangeBar()
                bar.set_range(float(d_min), float(d_max), week_min, week_max)
                max_lbl = QLabel(format_temp(float(d_max), self._unit))
                max_lbl.setFixedWidth(64)
                max_lbl.setAlignment(Qt.AlignmentFlag.AlignRight)

                rl.addWidget(day_lbl)
                rl.addWidget(d_icon)
                rl.addWidget(cond_lbl)
                rl.addWidget(min_lbl)
                rl.addWidget(bar, 1)
                rl.addWidget(max_lbl)
                self._daily_rows_layout.addWidget(row_w)
