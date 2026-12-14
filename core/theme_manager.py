"""10-Theme Engine with Day, Night, and Auto (06:00-17:59) switching."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Any, Callable

from PySide6.QtCore import QObject, QTimer, Signal
from PySide6.QtGui import QColor, QPalette
from PySide6.QtWidgets import QApplication

from core.database import DatabaseManager
from core.workers import submit_task


AUTO_CHECK_INTERVAL_MS = 30_000
DEFAULT_THEME_NAME = "Dark Coffee & Latte"
DEFAULT_MODE = "Auto"
VALID_MODES = ("Day", "Night", "Auto")

REQUIRED_PALETTE_KEYS: tuple[str, ...] = (
    "bg_primary",
    "bg_secondary",
    "card_bg",
    "card_hover",
    "border",
    "text_primary",
    "text_secondary",
    "accent",
    "accent_text",
    "input_bg",
    "button_bg",
)


@dataclass(frozen=True)
class ThemePalette:
    """Color tokens for either a Day or Night variant of a theme."""

    bg_primary: str
    bg_secondary: str
    card_bg: str
    card_hover: str
    bg_topbar: str
    bg_statusbar: str
    input_bg: str
    button_bg: str
    text_primary: str
    text_secondary: str
    text_muted: str
    accent: str
    accent_hover: str
    accent_text: str
    border: str
    border_hover: str
    badge_bg: str
    badge_text: str
    danger: str
    success: str
    warning: str

    # Backward-compatible attribute aliases
    @property
    def bg_card(self) -> str:
        return self.card_bg

    @property
    def bg_card_hover(self) -> str:
        return self.card_hover

    @property
    def bg_input(self) -> str:
        return self.input_bg

    def to_dict(self) -> dict[str, str]:
        return {
            "bg_primary": self.bg_primary,
            "bg_secondary": self.bg_secondary,
            "card_bg": self.card_bg,
            "card_hover": self.card_hover,
            "bg_topbar": self.bg_topbar,
            "bg_statusbar": self.bg_statusbar,
            "input_bg": self.input_bg,
            "button_bg": self.button_bg,
            "text_primary": self.text_primary,
            "text_secondary": self.text_secondary,
            "text_muted": self.text_muted,
            "accent": self.accent,
            "accent_hover": self.accent_hover,
            "accent_text": self.accent_text,
            "border": self.border,
            "border_hover": self.border_hover,
            "badge_bg": self.badge_bg,
            "badge_text": self.badge_text,
            "danger": self.danger,
            "success": self.success,
            "warning": self.warning,
        }


@dataclass(frozen=True)
class ThemeDefinition:
    """Named theme containing both Day and Night palettes."""

    name: str
    day: ThemePalette
    night: ThemePalette


def _make_theme(
    name: str,
    day: dict[str, str],
    night: dict[str, str],
) -> ThemeDefinition:
    return ThemeDefinition(
        name=name,
        day=ThemePalette(**day),
        night=ThemePalette(**night),
    )


THEMES: dict[str, ThemeDefinition] = {
    "Dark Coffee & Latte": _make_theme(
        "Dark Coffee & Latte",
        day={
            "bg_primary": "#F7F1E8",
            "bg_secondary": "#EFE5D6",
            "card_bg": "#FFFDF9",
            "card_hover": "#F4EADF",
            "bg_topbar": "#EDE0CE",
            "bg_statusbar": "#E7D7C1",
            "input_bg": "#FFFFFF",
            "button_bg": "#F9F3EA",
            "text_primary": "#2B1B10",
            "text_secondary": "#5C3A21",
            "text_muted": "#7D5A40",
            "accent": "#5C3A21",
            "accent_hover": "#744A2B",
            "accent_text": "#FFFDF9",
            "border": "#D8C5AE",
            "border_hover": "#8C5E3C",
            "badge_bg": "#E6D2BC",
            "badge_text": "#4A2E1A",
            "danger": "#B83B3B",
            "success": "#2F7D4A",
            "warning": "#B7791F",
        },
        night={
            "bg_primary": "#1A120D",
            "bg_secondary": "#241912",
            "card_bg": "#2C1F17",
            "card_hover": "#38281E",
            "bg_topbar": "#221711",
            "bg_statusbar": "#140D09",
            "input_bg": "#211711",
            "button_bg": "#34241B",
            "text_primary": "#F5ECE2",
            "text_secondary": "#D4A373",
            "text_muted": "#A98970",
            "accent": "#D4A373",
            "accent_hover": "#E2B88C",
            "accent_text": "#1A120D",
            "border": "#463326",
            "border_hover": "#D4A373",
            "badge_bg": "#3D2B1F",
            "badge_text": "#EAC49B",
            "danger": "#E06C75",
            "success": "#5FB878",
            "warning": "#E5B567",
        },
    ),
    "Aquatic Blue": _make_theme(
        "Aquatic Blue",
        day={
            "bg_primary": "#EFF7FB",
            "bg_secondary": "#E1F0F8",
            "card_bg": "#FFFFFF",
            "card_hover": "#E6F4FA",
            "bg_topbar": "#DCEEF8",
            "bg_statusbar": "#CFE7F4",
            "input_bg": "#FFFFFF",
            "button_bg": "#F2F9FD",
            "text_primary": "#0D2B3E",
            "text_secondary": "#155E8A",
            "text_muted": "#4A7A96",
            "accent": "#0B72B9",
            "accent_hover": "#095D97",
            "accent_text": "#FFFFFF",
            "border": "#BBDCEB",
            "border_hover": "#0B72B9",
            "badge_bg": "#D2EAF7",
            "badge_text": "#0B4F7A",
            "danger": "#C93B3B",
            "success": "#1E8759",
            "warning": "#C47F17",
        },
        night={
            "bg_primary": "#0B1924",
            "bg_secondary": "#102332",
            "card_bg": "#152D40",
            "card_hover": "#1C3B54",
            "bg_topbar": "#0F2130",
            "bg_statusbar": "#08131B",
            "input_bg": "#112536",
            "button_bg": "#19354B",
            "text_primary": "#E6F4FA",
            "text_secondary": "#56B6E8",
            "text_muted": "#8CB4C9",
            "accent": "#38BDF8",
            "accent_hover": "#60CAF9",
            "accent_text": "#081924",
            "border": "#244761",
            "border_hover": "#38BDF8",
            "badge_bg": "#1B3A52",
            "badge_text": "#93DCFC",
            "danger": "#F87171",
            "success": "#34D399",
            "warning": "#FBBF24",
        },
    ),
    "Forest Emerald": _make_theme(
        "Forest Emerald",
        day={
            "bg_primary": "#EFF6F1",
            "bg_secondary": "#E1EFE5",
            "card_bg": "#FFFFFF",
            "card_hover": "#E6F3EA",
            "bg_topbar": "#DAEBE0",
            "bg_statusbar": "#CEE4D5",
            "input_bg": "#FFFFFF",
            "button_bg": "#F2F8F4",
            "text_primary": "#132A1C",
            "text_secondary": "#1F623B",
            "text_muted": "#4E785D",
            "accent": "#217A4B",
            "accent_hover": "#1A633C",
            "accent_text": "#FFFFFF",
            "border": "#BDD9C6",
            "border_hover": "#217A4B",
            "badge_bg": "#D1EAD9",
            "badge_text": "#165131",
            "danger": "#C23B3B",
            "success": "#1B7A43",
            "warning": "#BD7B19",
        },
        night={
            "bg_primary": "#0D1A13",
            "bg_secondary": "#13251B",
            "card_bg": "#193023",
            "card_hover": "#213E2E",
            "bg_topbar": "#112219",
            "bg_statusbar": "#09120D",
            "input_bg": "#13261C",
            "button_bg": "#1E392A",
            "text_primary": "#E7F4EC",
            "text_secondary": "#5DD39E",
            "text_muted": "#8AB39C",
            "accent": "#4ADE80",
            "accent_hover": "#6EE79D",
            "accent_text": "#0B1911",
            "border": "#294D38",
            "border_hover": "#4ADE80",
            "badge_bg": "#1F3E2C",
            "badge_text": "#A7F3C2",
            "danger": "#F87171",
            "success": "#4ADE80",
            "warning": "#FACC15",
        },
    ),
    "Royal Lavender": _make_theme(
        "Royal Lavender",
        day={
            "bg_primary": "#F5F2FB",
            "bg_secondary": "#EAE4F7",
            "card_bg": "#FFFFFF",
            "card_hover": "#F0EBFA",
            "bg_topbar": "#E4DCF5",
            "bg_statusbar": "#D9CEF0",
            "input_bg": "#FFFFFF",
            "button_bg": "#F6F3FC",
            "text_primary": "#24193B",
            "text_secondary": "#5D3FA3",
            "text_muted": "#756199",
            "accent": "#6D4AFF",
            "accent_hover": "#5938E5",
            "accent_text": "#FFFFFF",
            "border": "#CFC3EB",
            "border_hover": "#6D4AFF",
            "badge_bg": "#E1D7FA",
            "badge_text": "#462A91",
            "danger": "#C93B4B",
            "success": "#248255",
            "warning": "#C27C1A",
        },
        night={
            "bg_primary": "#161124",
            "bg_secondary": "#1F1833",
            "card_bg": "#271F40",
            "card_hover": "#322852",
            "bg_topbar": "#1B152D",
            "bg_statusbar": "#100C1A",
            "input_bg": "#1E1731",
            "button_bg": "#2E244A",
            "text_primary": "#F1ECFA",
            "text_secondary": "#B79CED",
            "text_muted": "#9D8DC0",
            "accent": "#A78BFA",
            "accent_hover": "#BFA8FC",
            "accent_text": "#161124",
            "border": "#3F3366",
            "border_hover": "#A78BFA",
            "badge_bg": "#342954",
            "badge_text": "#DDD0FE",
            "danger": "#FB7185",
            "success": "#4ADE80",
            "warning": "#FBBF24",
        },
    ),
    "Slate Monochrome": _make_theme(
        "Slate Monochrome",
        day={
            "bg_primary": "#F3F5F7",
            "bg_secondary": "#E7EBEF",
            "card_bg": "#FFFFFF",
            "card_hover": "#EDF1F5",
            "bg_topbar": "#E2E7EC",
            "bg_statusbar": "#D6DDE4",
            "input_bg": "#FFFFFF",
            "button_bg": "#F4F6F8",
            "text_primary": "#1C232B",
            "text_secondary": "#43505E",
            "text_muted": "#677685",
            "accent": "#34404D",
            "accent_hover": "#232C35",
            "accent_text": "#FFFFFF",
            "border": "#CBD3DC",
            "border_hover": "#43505E",
            "badge_bg": "#DCE2E8",
            "badge_text": "#2A343F",
            "danger": "#BD3A3A",
            "success": "#2B7A4E",
            "warning": "#B5781C",
        },
        night={
            "bg_primary": "#121519",
            "bg_secondary": "#1A1E24",
            "card_bg": "#22272F",
            "card_hover": "#2B323C",
            "bg_topbar": "#171B20",
            "bg_statusbar": "#0D0F12",
            "input_bg": "#1B2027",
            "button_bg": "#282E38",
            "text_primary": "#ECEFF3",
            "text_secondary": "#B2BCC7",
            "text_muted": "#8793A1",
            "accent": "#94A3B8",
            "accent_hover": "#B0BDCE",
            "accent_text": "#111519",
            "border": "#363E4A",
            "border_hover": "#94A3B8",
            "badge_bg": "#2D343F",
            "badge_text": "#DCE3EC",
            "danger": "#F87171",
            "success": "#4ADE80",
            "warning": "#FBBF24",
        },
    ),
    "Midnight Indigo": _make_theme(
        "Midnight Indigo",
        day={
            "bg_primary": "#F0F3FA",
            "bg_secondary": "#E2E8F5",
            "card_bg": "#FFFFFF",
            "card_hover": "#EAEFFA",
            "bg_topbar": "#DCE3F3",
            "bg_statusbar": "#CFD9EE",
            "input_bg": "#FFFFFF",
            "button_bg": "#F2F5FC",
            "text_primary": "#141D38",
            "text_secondary": "#2E468A",
            "text_muted": "#5C6D99",
            "accent": "#364FC7",
            "accent_hover": "#2B41A8",
            "accent_text": "#FFFFFF",
            "border": "#C2CCE6",
            "border_hover": "#364FC7",
            "badge_bg": "#D9E2F8",
            "badge_text": "#22348A",
            "danger": "#C93B3B",
            "success": "#238053",
            "warning": "#BD7918",
        },
        night={
            "bg_primary": "#0D1121",
            "bg_secondary": "#131930",
            "card_bg": "#192240",
            "card_hover": "#212D54",
            "bg_topbar": "#11172B",
            "bg_statusbar": "#080B17",
            "input_bg": "#141B34",
            "button_bg": "#1E294D",
            "text_primary": "#E9EEFA",
            "text_secondary": "#8DA4F7",
            "text_muted": "#7D8EC2",
            "accent": "#748FFC",
            "accent_hover": "#91A7FF",
            "accent_text": "#0C1124",
            "border": "#2B3966",
            "border_hover": "#748FFC",
            "badge_bg": "#232F57",
            "badge_text": "#C5D2FE",
            "danger": "#F87171",
            "success": "#4ADE80",
            "warning": "#FBBF24",
        },
    ),
    "Terracotta Clay": _make_theme(
        "Terracotta Clay",
        day={
            "bg_primary": "#FAF2EE",
            "bg_secondary": "#F2E2DA",
            "card_bg": "#FFFDFB",
            "card_hover": "#F7EAE3",
            "bg_topbar": "#EEDBD1",
            "bg_statusbar": "#E5CDC1",
            "input_bg": "#FFFFFF",
            "button_bg": "#FBF4F0",
            "text_primary": "#331A12",
            "text_secondary": "#8C3B24",
            "text_muted": "#8E5E4F",
            "accent": "#C05638",
            "accent_hover": "#A3452A",
            "accent_text": "#FFFFFF",
            "border": "#DFC2B5",
            "border_hover": "#C05638",
            "badge_bg": "#F1D8CC",
            "badge_text": "#7C311B",
            "danger": "#B83232",
            "success": "#2D7A4D",
            "warning": "#B57219",
        },
        night={
            "bg_primary": "#1C110E",
            "bg_secondary": "#261713",
            "card_bg": "#301E19",
            "card_hover": "#3D2620",
            "bg_topbar": "#231511",
            "bg_statusbar": "#140B09",
            "input_bg": "#241612",
            "button_bg": "#38231D",
            "text_primary": "#F8ECE8",
            "text_secondary": "#E58B6E",
            "text_muted": "#B5897B",
            "accent": "#E07A5F",
            "accent_hover": "#EA937B",
            "accent_text": "#1C110E",
            "border": "#4D3129",
            "border_hover": "#E07A5F",
            "badge_bg": "#402720",
            "badge_text": "#F5B8A7",
            "danger": "#FB7185",
            "success": "#5FB878",
            "warning": "#FBBF24",
        },
    ),
    "Nordic Sage": _make_theme(
        "Nordic Sage",
        day={
            "bg_primary": "#F1F5F2",
            "bg_secondary": "#E3EBE5",
            "card_bg": "#FCFDFC",
            "card_hover": "#E8F0EA",
            "bg_topbar": "#DCE6DF",
            "bg_statusbar": "#CFDCD3",
            "input_bg": "#FFFFFF",
            "button_bg": "#F4F8F5",
            "text_primary": "#1E2A23",
            "text_secondary": "#436350",
            "text_muted": "#667F70",
            "accent": "#4A785E",
            "accent_hover": "#3A614B",
            "accent_text": "#FFFFFF",
            "border": "#C5D4CA",
            "border_hover": "#4A785E",
            "badge_bg": "#D5E4DA",
            "badge_text": "#30503E",
            "danger": "#BA3C3C",
            "success": "#2A7A4D",
            "warning": "#B3771B",
        },
        night={
            "bg_primary": "#121916",
            "bg_secondary": "#19231E",
            "card_bg": "#202D27",
            "card_hover": "#293932",
            "bg_topbar": "#17201C",
            "bg_statusbar": "#0D1210",
            "input_bg": "#19231F",
            "button_bg": "#26352E",
            "text_primary": "#EAF1EC",
            "text_secondary": "#8FB9A1",
            "text_muted": "#7D9B8A",
            "accent": "#81B29A",
            "accent_hover": "#9AC4AF",
            "accent_text": "#101814",
            "border": "#33473E",
            "border_hover": "#81B29A",
            "badge_bg": "#283A31",
            "badge_text": "#C3DFD0",
            "danger": "#F87171",
            "success": "#6EE7B7",
            "warning": "#FBBF24",
        },
    ),
    "Crimson Velvet": _make_theme(
        "Crimson Velvet",
        day={
            "bg_primary": "#FBF1F3",
            "bg_secondary": "#F3E1E5",
            "card_bg": "#FFFFFF",
            "card_hover": "#F8EAEF",
            "bg_topbar": "#EED9DF",
            "bg_statusbar": "#E5CBD2",
            "input_bg": "#FFFFFF",
            "button_bg": "#FCF4F6",
            "text_primary": "#33141C",
            "text_secondary": "#8A243B",
            "text_muted": "#8D5A66",
            "accent": "#B42B49",
            "accent_hover": "#96213B",
            "accent_text": "#FFFFFF",
            "border": "#DFBEC7",
            "border_hover": "#B42B49",
            "badge_bg": "#F2D4DC",
            "badge_text": "#7A1C32",
            "danger": "#B42B49",
            "success": "#267A4F",
            "warning": "#B57519",
        },
        night={
            "bg_primary": "#1B0E12",
            "bg_secondary": "#26141A",
            "card_bg": "#311921",
            "card_hover": "#3E212B",
            "bg_topbar": "#221117",
            "bg_statusbar": "#13090C",
            "input_bg": "#241218",
            "button_bg": "#391E27",
            "text_primary": "#FAECEF",
            "text_secondary": "#F07A94",
            "text_muted": "#B57D89",
            "accent": "#F45B7A",
            "accent_hover": "#F77E97",
            "accent_text": "#1B0E12",
            "border": "#4F2935",
            "border_hover": "#F45B7A",
            "badge_bg": "#42212C",
            "badge_text": "#FBB6C4",
            "danger": "#FB7185",
            "success": "#4ADE80",
            "warning": "#FBBF24",
        },
    ),
    "Amber Gold": _make_theme(
        "Amber Gold",
        day={
            "bg_primary": "#FAF6EA",
            "bg_secondary": "#F2EAD4",
            "card_bg": "#FFFDF7",
            "card_hover": "#F6EED9",
            "bg_topbar": "#ECE1C6",
            "bg_statusbar": "#E3D5B3",
            "input_bg": "#FFFFFF",
            "button_bg": "#FCF8EE",
            "text_primary": "#2E230B",
            "text_secondary": "#7D5A10",
            "text_muted": "#867144",
            "accent": "#B87D0E",
            "accent_hover": "#986609",
            "accent_text": "#FFFFFF",
            "border": "#DECFA8",
            "border_hover": "#B87D0E",
            "badge_bg": "#EFE1BE",
            "badge_text": "#6B4C0B",
            "danger": "#BC3939",
            "success": "#2A7A4C",
            "warning": "#B87D0E",
        },
        night={
            "bg_primary": "#191409",
            "bg_secondary": "#241D0E",
            "card_bg": "#2E2512",
            "card_hover": "#3A2E17",
            "bg_topbar": "#20190C",
            "bg_statusbar": "#120E06",
            "input_bg": "#221B0D",
            "button_bg": "#352B15",
            "text_primary": "#FAF3E1",
            "text_secondary": "#F0B941",
            "text_muted": "#B09A6A",
            "accent": "#F5B731",
            "accent_hover": "#F7C85E",
            "accent_text": "#191409",
            "border": "#4D3D1E",
            "border_hover": "#F5B731",
            "badge_bg": "#3F3116",
            "badge_text": "#FCE09B",
            "danger": "#F87171",
            "success": "#4ADE80",
            "warning": "#F5B731",
        },
    ),
}

THEME_NAMES: list[str] = list(THEMES.keys())


def resolve_auto_variant(now: datetime | None = None) -> str:
    """Return 'Day' between 06:00 and 17:59, otherwise 'Night'."""
    current = now or datetime.now()
    return "Day" if 6 <= current.hour < 18 else "Night"


class ThemeManager(QObject):
    """Manages 10 themes, Day/Night/Auto modes, 30s auto timer, QPalette & QSS sync."""

    theme_changed = Signal(dict)  # Emits full theme payload dict on every theme/mode change

    def __init__(
        self,
        db: DatabaseManager,
        clock_fn: Callable[[], datetime] | None = None,
        parent: QObject | None = None,
    ) -> None:
        super().__init__(parent)
        self._db = db
        self._clock_fn = clock_fn or datetime.now

        saved_theme = self._db.get_setting("theme_name", DEFAULT_THEME_NAME) or DEFAULT_THEME_NAME
        saved_mode = self._db.get_setting("theme_mode", DEFAULT_MODE) or DEFAULT_MODE

        self._theme_name = saved_theme if saved_theme in THEMES else DEFAULT_THEME_NAME
        self._mode = saved_mode if saved_mode in VALID_MODES else DEFAULT_MODE
        self._active_variant = self._compute_variant()

        self._auto_timer = QTimer(self)
        self._auto_timer.setInterval(AUTO_CHECK_INTERVAL_MS)
        self._auto_timer.timeout.connect(self._on_auto_tick)
        if self._mode == "Auto":
            self._auto_timer.start()

    @property
    def theme_name(self) -> str:
        return self._theme_name

    @property
    def mode(self) -> str:
        return self._mode

    @property
    def active_variant(self) -> str:
        return self._active_variant

    @property
    def palette(self) -> ThemePalette:
        theme = THEMES[self._theme_name]
        return theme.day if self._active_variant == "Day" else theme.night

    def current_payload(self) -> dict[str, Any]:
        pal = self.palette
        return {
            "theme_name": self._theme_name,
            "mode": self._mode,
            "active_variant": self._active_variant,
            "palette": pal,
            **pal.to_dict(),
        }

    def _compute_variant(self) -> str:
        if self._mode == "Auto":
            return resolve_auto_variant(self._clock_fn())
        return self._mode

    def set_theme(self, theme_name: str, persist: bool = True) -> None:
        if theme_name not in THEMES:
            raise ValueError(f"Unknown theme: {theme_name}")
        if theme_name == self._theme_name:
            return
        self._theme_name = theme_name
        if persist:
            submit_task(self._db.set_setting, "theme_name", theme_name)
        self._emit_change()

    def set_mode(self, mode: str, persist: bool = True) -> None:
        if mode not in VALID_MODES:
            raise ValueError(f"Invalid theme mode: {mode}")
        self._mode = mode
        if mode == "Auto":
            if not self._auto_timer.isActive():
                self._auto_timer.start()
        else:
            self._auto_timer.stop()

        self._active_variant = self._compute_variant()
        if persist:
            submit_task(self._db.set_setting, "theme_mode", mode)
        self._emit_change()

    def check_auto_schedule(self) -> bool:
        """Re-evaluate Auto mode against current clock; emit signal if variant flipped."""
        if self._mode != "Auto":
            return False
        new_variant = self._compute_variant()
        if new_variant != self._active_variant:
            self._active_variant = new_variant
            self._emit_change()
            return True
        return False

    def _on_auto_tick(self) -> None:
        self.check_auto_schedule()

    def _emit_change(self) -> None:
        self.apply_to_app()
        self.theme_changed.emit(self.current_payload())

    def stop(self) -> None:
        self._auto_timer.stop()

    def build_qpalette(self, p: ThemePalette | None = None) -> QPalette:
        """Construct an explicit QPalette so Windows 11 OS dark mode cannot bleed through."""
        pal = p or self.palette
        qp = QPalette()

        c_bg = QColor(pal.bg_primary)
        c_sec = QColor(pal.bg_secondary)
        c_card = QColor(pal.card_bg)
        c_input = QColor(pal.input_bg)
        c_btn = QColor(pal.button_bg)
        c_text = QColor(pal.text_primary)
        c_muted = QColor(pal.text_muted)
        c_accent = QColor(pal.accent)
        c_accent_text = QColor(pal.accent_text)

        for group in (QPalette.ColorGroup.Active, QPalette.ColorGroup.Inactive):
            qp.setColor(group, QPalette.ColorRole.Window, c_bg)
            qp.setColor(group, QPalette.ColorRole.WindowText, c_text)
            qp.setColor(group, QPalette.ColorRole.Base, c_input)
            qp.setColor(group, QPalette.ColorRole.AlternateBase, c_sec)
            qp.setColor(group, QPalette.ColorRole.ToolTipBase, c_card)
            qp.setColor(group, QPalette.ColorRole.ToolTipText, c_text)
            qp.setColor(group, QPalette.ColorRole.Text, c_text)
            qp.setColor(group, QPalette.ColorRole.Button, c_btn)
            qp.setColor(group, QPalette.ColorRole.ButtonText, c_text)
            qp.setColor(group, QPalette.ColorRole.BrightText, c_accent_text)
            qp.setColor(group, QPalette.ColorRole.Link, c_accent)
            qp.setColor(group, QPalette.ColorRole.Highlight, c_accent)
            qp.setColor(group, QPalette.ColorRole.HighlightedText, c_accent_text)
            qp.setColor(group, QPalette.ColorRole.PlaceholderText, c_muted)

        qp.setColor(QPalette.ColorGroup.Disabled, QPalette.ColorRole.Window, c_bg)
        qp.setColor(QPalette.ColorGroup.Disabled, QPalette.ColorRole.WindowText, c_muted)
        qp.setColor(QPalette.ColorGroup.Disabled, QPalette.ColorRole.Base, c_sec)
        qp.setColor(QPalette.ColorGroup.Disabled, QPalette.ColorRole.Text, c_muted)
        qp.setColor(QPalette.ColorGroup.Disabled, QPalette.ColorRole.Button, c_sec)
        qp.setColor(QPalette.ColorGroup.Disabled, QPalette.ColorRole.ButtonText, c_muted)
        return qp

    def apply_to_app(self, app: QApplication | None = None, p: ThemePalette | None = None) -> None:
        """Apply both QPalette and QSS across QApplication and every open top-level window."""
        target_app = app or QApplication.instance()
        if not isinstance(target_app, QApplication):
            return
        pal = p or self.palette
        target_app.setPalette(self.build_qpalette(pal))
        qss = self.build_stylesheet(pal)
        target_app.setStyleSheet(qss)
        for widget in target_app.topLevelWidgets():
            widget.setPalette(self.build_qpalette(pal))
            widget.update()

    def build_stylesheet(self, p: ThemePalette | None = None) -> str:
        """Generate a comprehensive Windows 11 stylesheet covering all widgets."""
        pal = p or self.palette
        return f"""
        QMainWindow, QWidget#SmartDeskRoot, QDialog, QMessageBox {{
            background-color: {pal.bg_primary};
            color: {pal.text_primary};
            font-family: "Segoe UI", sans-serif;
            font-size: 10pt;
        }}

        QWidget, QScrollArea, QSplitter, QSplitter::handle {{
            color: {pal.text_primary};
            font-family: "Segoe UI", sans-serif;
        }}

        QScrollArea, QScrollArea > QWidget > QWidget {{
            background-color: transparent;
        }}

        QFrame#TopBar {{
            background-color: {pal.bg_topbar};
            border-bottom: 1px solid {pal.border};
        }}

        QFrame#StatusStrip {{
            background-color: {pal.bg_statusbar};
            border-top: 1px solid {pal.border};
        }}

        QLabel {{
            background-color: transparent;
            color: {pal.text_primary};
        }}

        QLabel#AppTitleLabel {{
            color: {pal.text_primary};
            font-size: 17px;
            font-weight: 700;
        }}

        QLabel#SectionHeading {{
            color: {pal.text_primary};
            font-size: 20px;
            font-weight: 700;
        }}

        QLabel#MutedLabel {{
            color: {pal.text_muted};
            font-size: 12px;
        }}

        QLabel#SecondaryLabel {{
            color: {pal.text_secondary};
            font-size: 13px;
            font-weight: 600;
        }}

        QFrame#ModuleCard {{
            background-color: {pal.card_bg};
            border: 1.5px solid {pal.border};
            border-radius: 16px;
        }}

        QFrame#ModuleCard:hover {{
            background-color: {pal.card_hover};
            border: 1.5px solid {pal.border_hover};
        }}

        QFrame#PanelSurface {{
            background-color: {pal.card_bg};
            border: 1px solid {pal.border};
            border-radius: 12px;
        }}

        QPushButton {{
            background-color: {pal.button_bg};
            color: {pal.text_primary};
            border: 1px solid {pal.border};
            border-radius: 8px;
            padding: 6px 12px;
            font-weight: 600;
        }}

        QPushButton:hover {{
            background-color: {pal.card_hover};
            border-color: {pal.border_hover};
        }}

        QPushButton:pressed {{
            background-color: {pal.bg_secondary};
        }}

        QPushButton:checked {{
            background-color: {pal.accent};
            color: {pal.accent_text};
            border-color: {pal.accent};
        }}

        QPushButton:disabled {{
            background-color: {pal.bg_secondary};
            color: {pal.text_muted};
            border-color: {pal.border};
        }}

        QPushButton#AccentButton {{
            background-color: {pal.accent};
            color: {pal.accent_text};
            border: 1px solid {pal.accent};
        }}

        QPushButton#AccentButton:hover {{
            background-color: {pal.accent_hover};
            border-color: {pal.accent_hover};
        }}

        QPushButton#CloseButton {{
            background-color: transparent;
            color: {pal.text_primary};
            border: 1px solid {pal.border};
            border-radius: 8px;
            font-weight: 700;
            padding: 4px 10px;
        }}

        QPushButton#CloseButton:hover {{
            background-color: {pal.danger};
            color: #FFFFFF;
            border-color: {pal.danger};
        }}

        QPushButton#IconCircleButton {{
            background-color: {pal.button_bg};
            color: {pal.text_secondary};
            border: 1px solid {pal.border};
            border-radius: 15px;
            min-width: 30px;
            max-width: 30px;
            min-height: 30px;
            max-height: 30px;
            padding: 0px;
            font-weight: 700;
        }}

        QPushButton#IconCircleButton:hover {{
            background-color: {pal.accent};
            color: {pal.accent_text};
            border-color: {pal.accent};
        }}

        QFrame#SegmentedSwitch {{
            background-color: {pal.bg_secondary};
            border: 1px solid {pal.border};
            border-radius: 9px;
        }}

        QPushButton[segmented="true"] {{
            background-color: transparent;
            color: {pal.text_secondary};
            border: none;
            border-radius: 7px;
            padding: 4px 10px;
            font-size: 12px;
            font-weight: 600;
        }}

        QPushButton[segmented="true"]:hover {{
            background-color: {pal.card_hover};
        }}

        QPushButton[segmented="true"]:checked {{
            background-color: {pal.accent};
            color: {pal.accent_text};
        }}

        QComboBox {{
            background-color: {pal.input_bg};
            color: {pal.text_primary};
            border: 1px solid {pal.border};
            border-radius: 8px;
            padding: 5px 10px;
            min-width: 140px;
        }}

        QComboBox:hover {{
            border-color: {pal.border_hover};
        }}

        QComboBox QAbstractItemView {{
            background-color: {pal.card_bg};
            color: {pal.text_primary};
            border: 1px solid {pal.border};
            selection-background-color: {pal.accent};
            selection-color: {pal.accent_text};
        }}

        QLineEdit, QTextEdit, QPlainTextEdit, QListWidget, QSpinBox, QDoubleSpinBox {{
            background-color: {pal.input_bg};
            color: {pal.text_primary};
            border: 1px solid {pal.border};
            border-radius: 8px;
            padding: 6px 8px;
            selection-background-color: {pal.accent};
            selection-color: {pal.accent_text};
        }}

        QLineEdit:focus, QTextEdit:focus, QPlainTextEdit:focus, QSpinBox:focus, QDoubleSpinBox:focus {{
            border: 1.5px solid {pal.accent};
        }}

        QLineEdit#CalcExprInput, QLabel#CalcResultLabel, QLabel#RecorderTimerLabel {{
            font-family: Consolas, "Cascadia Mono", monospace;
        }}

        QTableView {{
            background-color: {pal.input_bg};
            color: {pal.text_primary};
            border: 1px solid {pal.border};
            border-radius: 8px;
            gridline-color: {pal.border};
            selection-background-color: {pal.accent};
            selection-color: {pal.accent_text};
        }}

        QHeaderView::section {{
            background-color: {pal.bg_secondary};
            color: {pal.text_secondary};
            border: none;
            border-bottom: 1px solid {pal.border};
            padding: 6px 8px;
            font-weight: 600;
        }}

        QListWidget::item {{
            padding: 6px 8px;
            border-radius: 6px;
        }}

        QListWidget::item:selected {{
            background-color: {pal.accent};
            color: {pal.accent_text};
        }}

        QCheckBox {{
            color: {pal.text_primary};
            spacing: 6px;
        }}

        QMenu {{
            background-color: {pal.card_bg};
            color: {pal.text_primary};
            border: 1px solid {pal.border};
            padding: 4px;
        }}

        QMenu::item:selected {{
            background-color: {pal.accent};
            color: {pal.accent_text};
        }}

        QToolTip {{
            background-color: {pal.card_bg};
            color: {pal.text_primary};
            border: 1px solid {pal.border};
        }}

        QLabel#StatusPill {{
            background-color: {pal.badge_bg};
            color: {pal.badge_text};
            border: 1px solid {pal.border};
            border-radius: 10px;
            padding: 3px 10px;
            font-size: 12px;
            font-weight: 600;
        }}

        QSlider::groove:horizontal {{
            height: 6px;
            background: {pal.bg_secondary};
            border-radius: 3px;
        }}

        QSlider::handle:horizontal {{
            background: {pal.accent};
            width: 14px;
            height: 14px;
            margin: -4px 0;
            border-radius: 7px;
        }}

        QScrollBar:vertical, QScrollBar:horizontal {{
            background: {pal.bg_secondary};
            border: none;
            width: 10px;
            height: 10px;
            border-radius: 5px;
        }}

        QScrollBar::handle:vertical, QScrollBar::handle:horizontal {{
            background: {pal.border};
            border-radius: 5px;
            min-height: 24px;
            min-width: 24px;
        }}

        QScrollBar::add-line, QScrollBar::sub-line {{
            width: 0px;
            height: 0px;
        }}
        """
