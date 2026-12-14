"""Reusable UI widgets for SmartDesk."""

from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import QSize, Qt, Signal
from PySide6.QtGui import QColor, QIcon, QMouseEvent, QPainter, QPixmap
from PySide6.QtWidgets import (
    QButtonGroup,
    QComboBox,
    QFrame,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from core.theme_manager import THEMES, THEME_NAMES, VALID_MODES


class ModeSegmentedToggle(QFrame):
    """3-state [Day | Night | Auto] segmented switch."""

    mode_selected = Signal(str)

    def __init__(self, initial_mode: str = "Auto", parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("SegmentedSwitch")
        self._buttons: dict[str, QPushButton] = {}
        self._group = QButtonGroup(self)
        self._group.setExclusive(True)

        layout = QHBoxLayout(self)
        layout.setContentsMargins(3, 3, 3, 3)
        layout.setSpacing(2)

        for mode in VALID_MODES:
            btn = QPushButton(mode)
            btn.setCheckable(True)
            btn.setProperty("segmented", True)
            btn.setCursor(Qt.CursorShape.PointingHandCursor)
            btn.setObjectName(f"ModeBtn_{mode}")
            btn.clicked.connect(lambda _checked=False, m=mode: self.mode_selected.emit(m))
            self._group.addButton(btn)
            self._buttons[mode] = btn
            layout.addWidget(btn)

        self.set_mode(initial_mode)

    def set_mode(self, mode: str) -> None:
        btn = self._buttons.get(mode)
        if btn is not None:
            btn.blockSignals(True)
            btn.setChecked(True)
            btn.blockSignals(False)

    def current_mode(self) -> str:
        for mode, btn in self._buttons.items():
            if btn.isChecked():
                return mode
        return "Auto"


def _make_theme_swatch_icon(bg_hex: str, accent_hex: str) -> QIcon:
    """Render a dual-tone color preview swatch for the 10-theme dropdown."""
    size = 18
    pixmap = QPixmap(size, size)
    pixmap.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pixmap)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)

    painter.setPen(QColor("#888888"))
    painter.setBrush(QColor(bg_hex))
    painter.drawRoundedRect(1, 1, size - 2, size - 2, 4, 4)

    painter.setPen(Qt.PenStyle.NoPen)
    painter.setBrush(QColor(accent_hex))
    painter.drawRoundedRect(size // 2, 3, size // 2 - 3, size - 6, 3, 3)

    painter.end()
    return QIcon(pixmap)


class ThemeSelectorCombo(QComboBox):
    """Dropdown listing all 10 SmartDesk themes with color preview swatches."""

    theme_selected = Signal(str)

    def __init__(self, initial_theme: str = "Dark Coffee & Latte", parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("ThemeSelectorCombo")
        self.setIconSize(QSize(18, 18))
        self.setCursor(Qt.CursorShape.PointingHandCursor)

        for name in THEME_NAMES:
            theme = THEMES[name]
            swatch = _make_theme_swatch_icon(theme.day.bg_primary, theme.day.accent)
            self.addItem(swatch, name, userData=name)

        self.set_theme(initial_theme)
        self.currentIndexChanged.connect(self._on_index_changed)

    def _on_index_changed(self, index: int) -> None:
        name = self.itemData(index)
        if isinstance(name, str):
            self.theme_selected.emit(name)

    def set_theme(self, theme_name: str) -> None:
        idx = self.findData(theme_name)
        if idx >= 0:
            self.blockSignals(True)
            self.setCurrentIndex(idx)
            self.blockSignals(False)


class ModuleCard(QFrame):
    """Interactive dashboard card for one of the 6 SmartDesk modules."""

    clicked = Signal(str)

    def __init__(
        self,
        module_id: str,
        title: str,
        subtitle: str,
        icon_png_path: Path,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.module_id = module_id
        self.setObjectName("ModuleCard")
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setMinimumSize(220, 175)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(20, 18, 20, 18)
        layout.setSpacing(10)

        top_row = QHBoxLayout()
        self._icon_label = QLabel()
        self._icon_label.setFixedSize(56, 56)
        if icon_png_path.exists():
            pixmap = QPixmap(str(icon_png_path)).scaled(
                56, 56, Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation
            )
            self._icon_label.setPixmap(pixmap)
        top_row.addWidget(self._icon_label)
        top_row.addStretch(1)

        self._badge_label = QLabel("")
        self._badge_label.setObjectName("StatusPill")
        self._badge_label.hide()
        top_row.addWidget(self._badge_label, alignment=Qt.AlignmentFlag.AlignTop)
        layout.addLayout(top_row)

        layout.addStretch(1)

        self._title_label = QLabel(title)
        self._title_label.setObjectName("CardTitle")
        self._title_label.setStyleSheet("font-size: 16px; font-weight: 700;")
        layout.addWidget(self._title_label)

        self._subtitle_label = QLabel(subtitle)
        self._subtitle_label.setObjectName("MutedLabel")
        self._subtitle_label.setWordWrap(True)
        layout.addWidget(self._subtitle_label)

    def set_badge(self, text: str | None) -> None:
        if text:
            self._badge_label.setText(text)
            self._badge_label.show()
        else:
            self._badge_label.clear()
            self._badge_label.hide()

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self.clicked.emit(self.module_id)
        super().mouseReleaseEvent(event)
