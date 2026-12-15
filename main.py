"""SmartDesk Windows 11 Desktop Application entry point."""

from __future__ import annotations

import ctypes
import sys

from PySide6.QtCore import Qt
from PySide6.QtGui import QFont, QIcon, QPixmapCache
from PySide6.QtWidgets import QApplication

from core.app_shell import PARENT_ICO, SmartDeskWindow
from core.security import harden_windows_dll_search


def _configure_windows_app_id() -> None:
    """Set explicit AppUserModelID so Windows 11 taskbar dynamically tracks module icons."""
    if sys.platform == "win32":
        try:
            ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(
                "SatishYadav.SmartDesk.Desktop.1"
            )
        except Exception:  # noqa: BLE001
            pass


def configure_application_style_and_fonts(app: QApplication) -> None:
    """Force Fusion style, crisp Segoe UI typography, and 512 MB QPixmapCache."""
    app.setStyle("Fusion")
    QPixmapCache.setCacheLimit(512 * 1024)
    default_font = QFont("Segoe UI", 10)
    default_font.setStyleStrategy(QFont.StyleStrategy.PreferAntialias)
    app.setFont(default_font)


def main() -> int:
    harden_windows_dll_search()
    _configure_windows_app_id()

    QApplication.setHighDpiScaleFactorRoundingPolicy(
        Qt.HighDpiScaleFactorRoundingPolicy.PassThrough
    )
    app = QApplication(sys.argv)
    configure_application_style_and_fonts(app)
    app.setApplicationName("SmartDesk")
    app.setOrganizationName("Satish Yadav")
    if PARENT_ICO.exists():
        app.setWindowIcon(QIcon(str(PARENT_ICO)))

    window = SmartDeskWindow()
    window.show()
    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())
