"""Parent-Child Window & Lifecycle Controller for SmartDesk."""

from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import QCoreApplication, QThreadPool, Qt
from PySide6.QtGui import QCloseEvent, QIcon, QPixmap
from PySide6.QtWidgets import (
    QApplication,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QMainWindow,
    QPushButton,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from core.database import DatabaseManager
from core.paths import get_icons_dir
from core.theme_manager import (
    ThemeManager,
    ThemePalette,
    attach_themed_icon,
    recolor_widget_icons,
)
from modules.base import BaseModuleScreen
from modules.calculator_module import CalculatorModule
from modules.ebook_module import EbookReaderModule
from modules.notes_module import NotesChecklistsModule
from modules.radio_module import OnlineRadioModule
from modules.recorder_module import SoundRecorderModule
from modules.weather_module import WeatherAppModule
from ui.about_dialog import AboutDialog
from ui.widgets import ModeSegmentedToggle, ModuleCard, ThemeSelectorCombo


ICONS_DIR = get_icons_dir()
PARENT_ICO = ICONS_DIR / "smartdesk_parent.ico"
PARENT_PNG = ICONS_DIR / "smartdesk_parent.png"


class ChildScreenContainer(QWidget):
    """Wrapper hosting a Child Screen with the strict Child Top Bar specification."""

    def __init__(
        self,
        module: BaseModuleScreen,
        theme_manager: ThemeManager,
        on_home: callable,
        on_about: callable,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.module = module
        self._theme_manager = theme_manager
        self.setObjectName("SmartDeskScreen")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)

        # Child Top Bar:
        # ONLY: Back/Home ("<- Home"), module icon + module title,
        # module-specific action controls, [Day | Night | Auto] (+ B&W/Sepia for Ebook), "i" About button.
        # NO 10-theme color dropdown!
        self.top_bar = QFrame()
        self.top_bar.setObjectName("TopBar")
        self.top_bar.setFixedHeight(60)
        bar_layout = QHBoxLayout(self.top_bar)
        bar_layout.setContentsMargins(16, 8, 16, 8)
        bar_layout.setSpacing(10)

        self.back_btn = QPushButton("Home")
        self.back_btn.setObjectName("BackHomeButton")
        self.back_btn.setToolTip("Back to Home")
        self.back_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        attach_themed_icon(self.back_btn, "back")
        self.back_btn.clicked.connect(on_home)
        bar_layout.addWidget(self.back_btn)

        icon_lbl = QLabel()
        icon_lbl.setFixedSize(28, 28)
        if module.png_path.exists():
            icon_lbl.setPixmap(
                QPixmap(str(module.png_path)).scaled(
                    28, 28, Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation
                )
            )
        bar_layout.addWidget(icon_lbl)

        title_lbl = QLabel(module.title)
        title_lbl.setObjectName("AppTitleLabel")
        bar_layout.addWidget(title_lbl)

        bar_layout.addSpacing(12)

        for ctrl in module.create_action_controls():
            bar_layout.addWidget(ctrl)

        bar_layout.addStretch(1)

        # Exclusive B&W & Sepia controls ONLY inside Ebook Reader
        if isinstance(module, EbookReaderModule):
            for mode_ctrl in module.create_reading_mode_controls():
                bar_layout.addWidget(mode_ctrl)

        for right_ctrl in module.create_right_bar_controls():
            bar_layout.addWidget(right_ctrl)

        self.mode_toggle = ModeSegmentedToggle(initial_mode=theme_manager.mode)
        self.mode_toggle.mode_selected.connect(theme_manager.set_mode)
        bar_layout.addWidget(self.mode_toggle)

        self.about_btn = QPushButton("")
        self.about_btn.setObjectName("IconCircleButton")
        self.about_btn.setAccessibleName("i")
        self.about_btn.setToolTip("About Satish Yadav & SmartDesk")
        self.about_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        attach_themed_icon(self.about_btn, "info", size=16)
        self.about_btn.clicked.connect(on_about)
        bar_layout.addWidget(self.about_btn)

        layout.addWidget(self.top_bar)
        layout.addWidget(module, 1)

    def apply_theme(self, palette: ThemePalette) -> None:
        qss = self._theme_manager.build_stylesheet(palette)
        if self.styleSheet() != qss:
            self.setStyleSheet(qss)
        recolor_widget_icons(self.top_bar, palette)
        self.module.apply_theme(palette)


class SmartDeskWindow(QMainWindow):
    """Main SmartDesk Parent-Child QMainWindow and lifecycle controller."""

    def __init__(
        self,
        db: DatabaseManager | None = None,
        enable_multimedia: bool = True,
        auto_fetch: bool = True,
    ) -> None:
        super().__init__()
        self.db = db or DatabaseManager()
        self.theme_manager = ThemeManager(self.db, parent=self)
        self.theme_manager.set_scoped_mode(True)
        app = QApplication.instance()
        if isinstance(app, QApplication) and app.styleSheet():
            app.setStyleSheet("")
        self._active_module_id: str | None = None
        self._shutdown_completed = False

        self.setObjectName("SmartDeskRoot")
        self.setMinimumSize(1024, 680)
        self.resize(1160, 760)

        self._stack = QStackedWidget()
        self.setCentralWidget(self._stack)

        # Instantiate all 6 modules
        self.modules: dict[str, BaseModuleScreen] = {
            "radio": OnlineRadioModule(self.db, enable_multimedia=enable_multimedia, auto_fetch=auto_fetch),
            "calculator": CalculatorModule(self.db),
            "recorder": SoundRecorderModule(self.db, enable_multimedia=enable_multimedia),
            "ebook": EbookReaderModule(self.db),
            "weather": WeatherAppModule(self.db, auto_fetch=auto_fetch),
            "notes": NotesChecklistsModule(self.db),
        }

        self._cards: dict[str, ModuleCard] = {}
        self._child_containers: dict[str, ChildScreenContainer] = {}
        self._background_statuses: dict[str, str] = {}
        self._theme_epoch: int = 0
        self._parent_theme_epoch: int = -1
        self._module_theme_epoch: dict[str, int] = {}

        # Build Screen 1 (Parent Screen - Home Dashboard)
        self._parent_screen = self._build_parent_screen()
        self._stack.addWidget(self._parent_screen)

        # Build Screens 2 to 7 (Child Screens)
        for mod_id, module in self.modules.items():
            module.background_status_changed.connect(self._on_background_status_changed)
            container = ChildScreenContainer(
                module=module,
                theme_manager=self.theme_manager,
                on_home=self.return_to_home,
                on_about=self.show_about_dialog,
            )
            self._child_containers[mod_id] = container
            self._stack.addWidget(container)

        self.theme_manager.theme_changed.connect(self._on_theme_changed)
        self.theme_manager.apply_to_app()
        self._apply_theme(self.theme_manager.palette)
        self._set_parent_window_chrome()
        self._refresh_status_strip()

    def _build_parent_screen(self) -> QWidget:
        page = QWidget()
        page.setObjectName("SmartDeskScreen")
        page.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        page_layout = QVBoxLayout(page)
        page_layout.setContentsMargins(0, 0, 0, 0)
        page_layout.setSpacing(0)

        # Parent Top Bar:
        # Brand icon + "SmartDesk", [Day | Night | Auto], 10-Theme selector, "i" About, Close (X)
        self.parent_top_bar = QFrame()
        self.parent_top_bar.setObjectName("TopBar")
        self.parent_top_bar.setFixedHeight(64)
        top_layout = QHBoxLayout(self.parent_top_bar)
        top_layout.setContentsMargins(20, 10, 20, 10)
        top_layout.setSpacing(12)

        brand_icon = QLabel()
        brand_icon.setFixedSize(32, 32)
        if PARENT_PNG.exists():
            brand_icon.setPixmap(
                QPixmap(str(PARENT_PNG)).scaled(
                    32, 32, Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation
                )
            )
        top_layout.addWidget(brand_icon)

        brand_title = QLabel("SmartDesk")
        brand_title.setObjectName("AppTitleLabel")
        top_layout.addWidget(brand_title)

        top_layout.addStretch(1)

        self.parent_mode_toggle = ModeSegmentedToggle(initial_mode=self.theme_manager.mode)
        self.parent_mode_toggle.mode_selected.connect(self.theme_manager.set_mode)
        top_layout.addWidget(self.parent_mode_toggle)

        self.theme_dropdown = ThemeSelectorCombo(initial_theme=self.theme_manager.theme_name)
        self.theme_dropdown.theme_selected.connect(self.theme_manager.set_theme)
        top_layout.addWidget(self.theme_dropdown)

        self.parent_about_btn = QPushButton("")
        self.parent_about_btn.setObjectName("IconCircleButton")
        self.parent_about_btn.setAccessibleName("i")
        self.parent_about_btn.setToolTip("About Satish Yadav & SmartDesk")
        self.parent_about_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        attach_themed_icon(self.parent_about_btn, "info", size=16)
        self.parent_about_btn.clicked.connect(self.show_about_dialog)
        top_layout.addWidget(self.parent_about_btn)

        self.parent_close_btn = QPushButton("")
        self.parent_close_btn.setObjectName("CloseButton")
        self.parent_close_btn.setAccessibleName("X")
        self.parent_close_btn.setToolTip("Exit SmartDesk")
        self.parent_close_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        attach_themed_icon(self.parent_close_btn, "close", size=16)
        self.parent_close_btn.clicked.connect(self.close)
        top_layout.addWidget(self.parent_close_btn)

        page_layout.addWidget(self.parent_top_bar)

        # Center area: Clean, spacious 3x2 grid of 6 large interactive cards
        center_wrap = QWidget()
        center_layout = QVBoxLayout(center_wrap)
        center_layout.setContentsMargins(36, 28, 36, 24)
        center_layout.setSpacing(18)

        heading_row = QHBoxLayout()
        heading_col = QVBoxLayout()
        heading_col.setSpacing(2)
        heading = QLabel("Workspace Modules")
        heading.setObjectName("SectionHeading")
        subheading = QLabel("Choose a tool to launch. Background audio and sync remain active when returning Home.")
        subheading.setObjectName("MutedLabel")
        heading_col.addWidget(heading)
        heading_col.addWidget(subheading)
        heading_row.addLayout(heading_col)
        heading_row.addStretch(1)

        self._theme_variant_badge = QLabel("")
        self._theme_variant_badge.setObjectName("StatusPill")
        heading_row.addWidget(self._theme_variant_badge)
        center_layout.addLayout(heading_row)

        grid = QGridLayout()
        grid.setHorizontalSpacing(22)
        grid.setVerticalSpacing(22)

        ordered_ids = ["radio", "calculator", "recorder", "ebook", "weather", "notes"]
        for idx, mod_id in enumerate(ordered_ids):
            module = self.modules[mod_id]
            card = ModuleCard(
                module_id=mod_id,
                title=module.title,
                subtitle=module.subtitle,
                icon_png_path=module.png_path,
            )
            card.clicked.connect(self.open_module)
            self._cards[mod_id] = card
            grid.addWidget(card, idx // 3, idx % 3)

        center_layout.addLayout(grid, 1)
        page_layout.addWidget(center_wrap, 1)

        # Bottom status strip displaying live background task indicators
        self.status_strip = QFrame()
        self.status_strip.setObjectName("StatusStrip")
        self.status_strip.setFixedHeight(38)
        status_layout = QHBoxLayout(self.status_strip)
        status_layout.setContentsMargins(20, 4, 20, 4)
        status_layout.setSpacing(12)

        self._status_label = QLabel("Ready — No background tasks active")
        self._status_label.setObjectName("MutedLabel")
        status_layout.addWidget(self._status_label, 1)

        self._wal_badge = QLabel("SQLite WAL Ready")
        self._wal_badge.setObjectName("MutedLabel")
        status_layout.addWidget(self._wal_badge)

        page_layout.addWidget(self.status_strip)
        return page

    def is_child_active(self) -> bool:
        return self._stack.currentIndex() != 0

    @property
    def active_module_id(self) -> str | None:
        return self._active_module_id

    def open_module(self, module_id: str) -> None:
        container = self._child_containers.get(module_id)
        module = self.modules.get(module_id)
        if container is None or module is None:
            return

        self.setUpdatesEnabled(False)
        try:
            self._active_module_id = module_id
            if self._module_theme_epoch.get(module_id, -1) != self._theme_epoch:
                container.mode_toggle.set_mode(self.theme_manager.mode)
                container.apply_theme(self.theme_manager.palette)
                self._module_theme_epoch[module_id] = self._theme_epoch
            self._stack.setCurrentWidget(container)
            self.setWindowTitle(f"SmartDesk — {module.title}")
            if module.ico_path.exists():
                self.setWindowIcon(QIcon(str(module.ico_path)))
            module.on_activated()
        finally:
            self.setUpdatesEnabled(True)
            self.update()

    def return_to_home(self) -> None:
        self.setUpdatesEnabled(False)
        try:
            if self._active_module_id is not None:
                module = self.modules.get(self._active_module_id)
                if module is not None:
                    module.on_deactivated()
            self._active_module_id = None
            if self._parent_theme_epoch != self._theme_epoch:
                pal = self.theme_manager.palette
                qss = self.theme_manager.build_stylesheet(pal)
                if self._parent_screen.styleSheet() != qss:
                    self._parent_screen.setStyleSheet(qss)
                recolor_widget_icons(self.parent_top_bar, pal)
                self._parent_theme_epoch = self._theme_epoch
            self._stack.setCurrentWidget(self._parent_screen)
            self._set_parent_window_chrome()
            self._refresh_status_strip()
        finally:
            self.setUpdatesEnabled(True)
            self.update()

    def _set_parent_window_chrome(self) -> None:
        self.setWindowTitle("SmartDesk")
        if PARENT_ICO.exists():
            self.setWindowIcon(QIcon(str(PARENT_ICO)))

    def show_about_dialog(self) -> None:
        dlg = AboutDialog(self.theme_manager.palette, parent=self)
        dlg.exec()

    def _on_background_status_changed(self, module_id: str, status_text: str) -> None:
        if status_text:
            self._background_statuses[module_id] = status_text
        else:
            self._background_statuses.pop(module_id, None)

        card = self._cards.get(module_id)
        if card is not None:
            card.set_badge("Active" if status_text else None)

        self._refresh_status_strip()

    def _refresh_status_strip(self) -> None:
        if self._background_statuses:
            joined = "  |  ".join(self._background_statuses.values())
            self._status_label.setText(f"Background Active: {joined}")
        else:
            self._status_label.setText("Ready — No background tasks active")

    def _on_theme_changed(self, payload: dict) -> None:
        theme_name = str(payload.get("theme_name", self.theme_manager.theme_name))
        mode = str(payload.get("mode", self.theme_manager.mode))
        active_variant = str(payload.get("active_variant", self.theme_manager.active_variant))
        palette = payload.get("palette")
        if not isinstance(palette, ThemePalette):
            palette = self.theme_manager.palette

        self._theme_epoch += 1
        self.parent_mode_toggle.set_mode(mode)
        self.theme_dropdown.set_theme(theme_name)
        self._apply_theme(palette)
        self._theme_variant_badge.setText(f"{theme_name} • {active_variant} ({mode})")

    def _apply_theme(self, palette: ThemePalette) -> None:
        self.setUpdatesEnabled(False)
        try:
            self.setPalette(self.theme_manager.build_qpalette(palette))
            self._theme_variant_badge.setText(
                f"{self.theme_manager.theme_name} • {self.theme_manager.active_variant} ({self.theme_manager.mode})"
            )
            active_id = self._active_module_id
            if active_id is not None and active_id in self._child_containers:
                container = self._child_containers[active_id]
                container.mode_toggle.set_mode(self.theme_manager.mode)
                container.apply_theme(palette)
                self._module_theme_epoch[active_id] = self._theme_epoch
            else:
                qss = self.theme_manager.build_stylesheet(palette)
                if self._parent_screen.styleSheet() != qss:
                    self._parent_screen.setStyleSheet(qss)
                recolor_widget_icons(self.parent_top_bar, palette)
                self._parent_theme_epoch = self._theme_epoch
        finally:
            self.setUpdatesEnabled(True)
            self.update()

    def perform_master_shutdown(self) -> None:
        """Stop all active streams/recordings, drain worker pool, and flush SQLite WAL."""
        if self._shutdown_completed:
            return
        self._shutdown_completed = True
        self.theme_manager.stop()
        for module in self.modules.values():
            module.shutdown()
        QThreadPool.globalInstance().waitForDone(3000)
        if QCoreApplication.instance() is not None:
            QCoreApplication.processEvents()
        self.db.flush_and_close()

    def closeEvent(self, event: QCloseEvent) -> None:
        """Close (X) on Child Screen returns to Parent; Close (X) on Parent performs master exit."""
        if self.is_child_active():
            event.ignore()
            self.return_to_home()
            return

        self.perform_master_shutdown()
        event.accept()
