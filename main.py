"""SmartDesk Windows 11 Desktop Application entry point."""

from __future__ import annotations

import ctypes
import sys

from PySide6.QtGui import QIcon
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


def main() -> int:
    harden_windows_dll_search()
    _configure_windows_app_id()
    app = QApplication(sys.argv)
    app.setApplicationName("SmartDesk")
    app.setOrganizationName("Satish Yadav")
    if PARENT_ICO.exists():
        app.setWindowIcon(QIcon(str(PARENT_ICO)))

    window = SmartDeskWindow()
    window.show()
    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())
