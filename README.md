# SmartDesk

Unified 6-in-1 Windows 11 desktop productivity suite built with Python, PySide6 (Qt 6), SQLite3 (WAL mode), and `QThreadPool` background workers.

## Features
- **Parent-Child Shell (`core/app_shell.py`, `main.py`)**:
  - Unified Home Dashboard with a 3x2 grid of 6 modules, live background task status strip, 3-state `[Day | Night | Auto]` toggle, 10-theme selector with color swatches, About dialog, and master exit.
  - Child Screens dynamically update the active window/taskbar icon and title bar to match the active module.
  - Closing (`X`) or clicking `<- Home` from any Child Screen returns to the Parent Dashboard while keeping background tasks (Online Radio, Sound Recorder, Notes auto-sync) running uninterrupted.
- **10-Theme Engine (`core/theme_manager.py`)**:
  - Full Day & Night palettes across 10 themes (*Dark Coffee & Latte* default, *Aquatic Blue*, *Forest Emerald*, *Royal Lavender*, *Slate Monochrome*, *Midnight Indigo*, *Terracotta Clay*, *Nordic Sage*, *Crimson Velvet*, *Amber Gold*).
  - Auto mode switches to Day (`06:00–17:59`) and Night (`18:00–05:59`), checked every 30 seconds, persisted in SQLite.
- **6 Integrated Modules (`modules/`)**:
  1. Online Radio
  2. Calculator (Scientific Calculator)
  3. Sound Recorder
  4. Ebook Reader (with exclusive B&W and Sepia reading modes)
  5. Weather App
  6. Notes & Checklists
- **Programmatic Multi-Resolution Icons (`assets/generate_icons.py`)**:
  - Generates `.ico` (16x16 through 256x256) and `.png` assets in `assets/icons/`.

## Setup & Run

```powershell
python -m venv .venv
.venv\Scripts\python.exe -m pip install -r requirements.txt
.venv\Scripts\python.exe assets\generate_icons.py
.venv\Scripts\python.exe main.py
```

## Run Tests

```powershell
.venv\Scripts\python.exe -m pytest -v
```
