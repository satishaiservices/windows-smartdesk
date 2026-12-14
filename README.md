# SmartDesk

**SmartDesk** is a unified 6-in-1 Windows 11 desktop productivity suite built with Python, **PySide6 (Qt 6)**, **SQLite3 (WAL mode)**, and **`QThreadPool`** background workers so disk and network operations never block the UI.

---

## Architecture Highlights

### Parent-Child Window Lifecycle
- **Screen 1 — Home Dashboard (Parent)**: Displays `smartdesk_parent.ico` and `"SmartDesk"`, a 3-state `[Day | Night | Auto]` switcher, the 10-theme color dropdown, an `"i"` About dialog (Satish Yadav's full profile & clickable links), a Close (`X`) master exit button, a 3x2 grid of 6 module cards, and a live bottom status strip for active background tasks.
- **Screens 2–7 — Child Modules**: Opening any module dynamically switches the `QMainWindow` title bar and taskbar icon to that module's dedicated `.ico`. Child top bars contain only `<- Home`, the module icon + title, module-specific controls, `[Day | Night | Auto]` (plus `B&W` and `Sepia` modes exclusively in Ebook Reader), and `"i"` About.
- **Background Persistence**: Clicking `<- Home` or the top-right `X` inside any Child screen returns immediately to the Parent Dashboard while keeping background playback, recording, and auto-sync running uninterrupted. Clicking `X` on the Parent screen performs a clean master shutdown and SQLite WAL checkpoint.

### 10-Theme Engine (`Day` / `Night` / `Auto`)
- Includes 10 complete Day & Night color palettes: **Dark Coffee & Latte** *(default)*, **Aquatic Blue**, **Forest Emerald**, **Royal Lavender**, **Slate Monochrome**, **Midnight Indigo**, **Terracotta Clay**, **Nordic Sage**, **Crimson Velvet**, and **Amber Gold**.
- `Auto` mode automatically switches to `Day` (`06:00–17:59`) and `Night` (`18:00–05:59`), checked every 30 seconds and persisted in SQLite.

---

## The 6 Integrated Modules

1. **Online Radio (`modules/radio_module.py`)**
   - Serverless Radio Browser API client with DNS round-robin mirror failover (`de1`, `fi1`, `at1.api.radio-browser.info`) and `certifi` TLS 1.2+ verification.
   - Country filter, genre chips, instant global search, persistent Favorites, virtualized station table, `QMediaPlayer` + `QAudioOutput` bottom player bar, Sleep Timer (`Off`, `15m`, `30m`, `45m`, `60m`), and automatic 3-retry stream-drop reconnection.
2. **Calculator (`modules/calculator_module.py`)**
   - Three internal modes: **Standard**, **Scientific** (DEG/RAD, trig, hyperbolic, log/ln, roots, factorial, fractions `F↔D`, constants, memory registers `M+/M-/MR/MC`, keyboard shortcuts, one-click Copy Result), and **Converter** (Length, Weight/Mass, Temperature, Area, Digital Storage, Number Bases, and India Financial Utilities: GST, EMI, Simple/Compound Interest).
   - 100-entry persistent SQLite calculation history.
3. **Sound Recorder (`modules/recorder_module.py`)**
   - **Basic** & **Advance** modes with `sounddevice` low-latency capture, live `QPainter` waveform visualizer, `00:00:00` timer, and automatic `YYYYMMDD_REC0xx.ogg` (Opus) naming.
   - Advance mode adds microphone selection, 80 Hz High-Pass / Noise Suppression filter, `.ogg`/`.m4a`/`.mp3` format + bitrate selectors, and an **Audio Format Converter** powered by bundled `imageio-ffmpeg`.
   - Built-in Recordings Library with inline scrub playback, Rename, Reveal in Folder, and Delete.
4. **Ebook Reader (`modules/ebook_module.py`)**
   - Fast multi-format reader powered by `PyMuPDF` (PDF & EPUB) and native parsers (`python-docx`, `openpyxl`, `python-pptx`, TXT, Markdown) with lazy LRU page caching.
   - Ebook-exclusive **B&W** (`#000000` on `#FFFFFF`) and **Sepia** (`#3B2F2F` on `#F4ECD8`) display modes.
   - Markup toolbar (5-color Highlighter, Pen, Pencil, Comment, Eraser, Undo Highlight/Annotation, Bookmarks, Go-To Page, Zoom) and **Export Annotated Copy** to PDF.
   - Compressed **120,000+ word offline SQLite dictionary** (`assets/dictionary_120k.db`, 147,306 headwords) with silent background online fallback (`dictionaryapi.dev`).
5. **Weather App (`modules/weather_module.py`)**
   - Keyless Open-Meteo integration with immediate SQLite cache rendering before async refresh, city search autocomplete, Saved Cities strip, `°C`/`°F` toggle, custom `QPainter` vector weather icons, 24-hour scrollable forecast, and 7-day forecast with min/max temperature bars.
6. **Notes & Checklists (`modules/notes_module.py`)**
   - 200ms auto-save with exact cursor, scroll, and active-note resume across restarts.
   - Switchable **Text Note** & **Checklist** (reorder, strikethrough, move completed to bottom, priority badges, Reset All Checkboxes), 6 per-note Page Colors, freehand Pen/Pencil/Highlighter/Eraser ink canvas with Undo/Redo, optional AES-256-GCM passphrase lock, optional GitHub Gist / WebDAV online sync, and `.txt`, `.docx`, `.pdf` export.

---

## Downloading `SmartDeskSetup.exe` (GitHub Actions)

Every push to `main` (and any manual trigger) automatically runs Bandit, `pip-audit`, the full `pytest` QA suite, PyInstaller compilation, and Inno Setup packaging on `windows-latest`:

1. Open the repository on GitHub and click the **Actions** tab.
2. Select the latest successful **Build Windows Installer** workflow run.
3. Scroll down to **Artifacts** and download **`SmartDeskSetup-Windows-x64`**.
4. Extract the zip to obtain `SmartDeskSetup.exe` and `SmartDeskSetup.exe.sha256`.
   - *(On version tags like `v1.0.0`, `SmartDeskSetup.exe` and its SHA-256 checksum are also attached directly to the **GitHub Releases** page.)*

---

## Local Development & Verification

```powershell
python -m venv .venv
.venv\Scripts\python.exe -m pip install -r requirements.txt
.venv\Scripts\python.exe assets\generate_icons.py
.venv\Scripts\python.exe assets\build_dictionary.py
.venv\Scripts\bandit.exe -r core modules ui main.py -ll
.venv\Scripts\python.exe -m pytest -v
.venv\Scripts\python.exe main.py
```
