# -*- mode: python ; coding: utf-8 -*-
"""PyInstaller specification for SmartDesk (--onedir, --windowed)."""

from __future__ import annotations

from pathlib import Path
from PyInstaller.utils.hooks import collect_data_files, collect_dynamic_libs

SPEC_DIR = Path(SPECPATH).resolve()
ROOT_DIR = SPEC_DIR.parent

datas = [
    (str(ROOT_DIR / "assets" / "icons"), "assets/icons"),
    (str(ROOT_DIR / "assets" / "dictionary_120k.db"), "assets"),
]
datas += collect_data_files("certifi")
datas += collect_data_files("imageio_ffmpeg")

binaries = []
binaries += collect_dynamic_libs("imageio_ffmpeg")

hiddenimports = [
    "core.paths",
    "core.security",
    "core.workers",
    "core.database",
    "core.theme_manager",
    "core.app_shell",
    "modules.radio_module",
    "modules.calculator_module",
    "modules.recorder_module",
    "modules.ebook_module",
    "modules.weather_module",
    "modules.notes_module",
    "ui.about_dialog",
    "ui.widgets",
]

a = Analysis(
    [str(ROOT_DIR / "main.py")],
    pathex=[str(ROOT_DIR)],
    binaries=binaries,
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=["nltk", "tkinter"],
    noarchive=False,
    optimize=0,
)

pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="SmartDesk",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    icon=str(ROOT_DIR / "assets" / "icons" / "smartdesk_parent.ico"),
    version=str(SPEC_DIR / "version_info.txt"),
)

coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=False,
    upx_exclude=[],
    name="SmartDesk",
)
