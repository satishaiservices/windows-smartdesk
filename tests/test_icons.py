"""Tests for generated icons and codebase naming constraints."""

from __future__ import annotations

from pathlib import Path

from PIL import Image

from assets.generate_icons import ICON_SIZES, ICON_SPECS


ROOT_DIR = Path(__file__).resolve().parent.parent
ICONS_DIR = ROOT_DIR / "assets" / "icons"


def test_all_ico_and_png_assets_exist_with_all_resolutions() -> None:
    expected_sizes = set(ICON_SIZES)
    for name in ICON_SPECS:
        ico_path = ICONS_DIR / f"{name}.ico"
        png_path = ICONS_DIR / f"{name}.png"
        assert ico_path.exists(), f"Missing icon: {ico_path}"
        assert png_path.exists(), f"Missing PNG: {png_path}"

        with Image.open(ico_path) as ico_img:
            embedded = set(ico_img.info.get("sizes", ()))
            assert expected_sizes.issubset(embedded), f"{name}.ico missing sizes: {expected_sizes - embedded}"

        with Image.open(png_path) as png_img:
            assert png_img.size == (256, 256)

        for w, h in ICON_SIZES:
            sized_png = ICONS_DIR / "png" / f"{name}_{w}x{h}.png"
            assert sized_png.exists()
            with Image.open(sized_png) as s_img:
                assert s_img.size == (w, h)


def test_zero_forbidden_brand_or_model_names() -> None:
    forbidden = ("casio", "fx-991ms")
    for path in ROOT_DIR.rglob("*"):
        if not path.is_file():
            continue
        if any(part in {".venv", ".git", "__pycache__", ".pytest_cache", "build", "dist", "Output"} for part in path.parts):
            continue
        if path.suffix.lower() not in {".py", ".md", ".toml", ".txt"}:
            continue
        # Exclude this test file itself from matching the literal assertion tuple
        if path.resolve() == Path(__file__).resolve():
            continue
        text = path.read_text(encoding="utf-8", errors="ignore").lower()
        for word in forbidden:
            assert word not in text, f"Forbidden term '{word}' found in {path}"
