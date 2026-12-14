"""Programmatic multi-resolution icon generator for SmartDesk.

Generates crisp .ico (16, 24, 32, 48, 64, 128, 256) and .png icon files
for the parent application and all six child modules using Pillow.
"""

from __future__ import annotations

from pathlib import Path
from typing import Callable

from PIL import Image, ImageDraw

ICON_SIZES: list[tuple[int, int]] = [
    (16, 16),
    (24, 24),
    (32, 32),
    (48, 48),
    (64, 64),
    (128, 128),
    (256, 256),
]

CANVAS_SIZE = 512
ICONS_DIR = Path(__file__).resolve().parent / "icons"
PNG_SIZES_DIR = ICONS_DIR / "png"


def _lerp_color(c1: tuple[int, int, int], c2: tuple[int, int, int], t: float) -> tuple[int, int, int]:
    return (
        int(c1[0] + (c2[0] - c1[0]) * t),
        int(c1[1] + (c2[1] - c1[1]) * t),
        int(c1[2] + (c2[2] - c1[2]) * t),
    )


def _make_rounded_badge(
    top_color: tuple[int, int, int],
    bottom_color: tuple[int, int, int],
    border_color: tuple[int, int, int, int] = (255, 255, 255, 70),
    margin: int = 24,
    radius: int = 104,
) -> Image.Image:
    """Create a 512x512 RGBA rounded squircle badge with vertical gradient."""
    img = Image.new("RGBA", (CANVAS_SIZE, CANVAS_SIZE), (0, 0, 0, 0))
    grad = Image.new("RGBA", (CANVAS_SIZE, CANVAS_SIZE), (0, 0, 0, 0))
    grad_draw = ImageDraw.Draw(grad)

    for y in range(margin, CANVAS_SIZE - margin):
        t = (y - margin) / max(1, (CANVAS_SIZE - 2 * margin - 1))
        col = _lerp_color(top_color, bottom_color, t)
        grad_draw.line([(margin, y), (CANVAS_SIZE - margin, y)], fill=(*col, 255))

    mask = Image.new("L", (CANVAS_SIZE, CANVAS_SIZE), 0)
    mask_draw = ImageDraw.Draw(mask)
    mask_draw.rounded_rectangle(
        [margin, margin, CANVAS_SIZE - margin, CANVAS_SIZE - margin],
        radius=radius,
        fill=255,
    )
    img.paste(grad, (0, 0), mask)

    border_draw = ImageDraw.Draw(img)
    border_draw.rounded_rectangle(
        [margin + 2, margin + 2, CANVAS_SIZE - margin - 2, CANVAS_SIZE - margin - 2],
        radius=radius - 2,
        outline=border_color,
        width=6,
    )
    return img


def _draw_parent_emblem() -> Image.Image:
    """Unified 6-in-1 Parent App emblem: Espresso & Caramel badge with 3x2 module tiles."""
    img = _make_rounded_badge((92, 58, 33), (38, 23, 14), border_color=(212, 163, 115, 160))
    draw = ImageDraw.Draw(img)

    # Subtle inner plate
    draw.rounded_rectangle([72, 72, 440, 440], radius=64, fill=(26, 18, 13, 180), outline=(212, 163, 115, 90), width=4)

    # 3x2 grid of 6 module color tiles representing the 6-in-1 suite
    tile_colors = [
        (34, 184, 207),   # Online Radio (Teal)
        (92, 124, 250),   # Calculator (Indigo)
        (250, 82, 82),    # Sound Recorder (Coral)
        (245, 159, 0),    # Ebook Reader (Amber)
        (51, 154, 240),   # Weather App (Sky)
        (64, 192, 87),    # Notes & Checklists (Emerald)
    ]

    cols, rows = 3, 2
    tile_w, tile_h = 84, 112
    gap_x, gap_y = 22, 26
    total_w = cols * tile_w + (cols - 1) * gap_x
    total_h = rows * tile_h + (rows - 1) * gap_y
    start_x = (CANVAS_SIZE - total_w) // 2
    start_y = (CANVAS_SIZE - total_h) // 2

    for idx, color in enumerate(tile_colors):
        r = idx // cols
        c = idx % cols
        x0 = start_x + c * (tile_w + gap_x)
        y0 = start_y + r * (tile_h + gap_y)
        x1 = x0 + tile_w
        y1 = y0 + tile_h
        draw.rounded_rectangle([x0, y0, x1, y1], radius=20, fill=(*color, 255))
        # Crisp highlight strip inside each tile
        draw.rounded_rectangle([x0 + 12, y0 + 14, x1 - 12, y0 + 28], radius=6, fill=(255, 255, 255, 160))

    return img


def _draw_radio_icon() -> Image.Image:
    """Online Radio icon: broadcast tower / concentric signal waves."""
    img = _make_rounded_badge((16, 152, 173), (11, 94, 122))
    draw = ImageDraw.Draw(img)

    cx, cy = 256, 224
    # Broadcast arcs
    for r, w in [(148, 22), (98, 22)]:
        draw.arc([cx - r, cy - r, cx + r, cy + r], start=140, end=220, fill=(255, 255, 255, 235), width=w)
        draw.arc([cx - r, cy - r, cx + r, cy + r], start=320, end=40, fill=(255, 255, 255, 235), width=w)

    # Center emitter circle
    draw.ellipse([cx - 34, cy - 34, cx + 34, cy + 34], fill=(255, 243, 191, 255))

    # Antenna mast
    draw.polygon([(cx - 14, cy + 34), (cx + 14, cy + 34), (cx + 42, 416), (cx - 42, 416)], fill=(255, 255, 255, 245))
    draw.rounded_rectangle([cx - 78, 400, cx + 78, 428], radius=14, fill=(255, 255, 255, 245))
    return img


def _draw_calculator_icon() -> Image.Image:
    """Scientific Calculator icon: clean bezel, display, and button grid."""
    img = _make_rounded_badge((66, 99, 235), (43, 58, 166))
    draw = ImageDraw.Draw(img)

    # Calculator body
    draw.rounded_rectangle([120, 76, 392, 436], radius=38, fill=(248, 249, 252, 255))
    # Display screen
    draw.rounded_rectangle([152, 108, 360, 186], radius=18, fill=(33, 37, 41, 255))
    draw.rounded_rectangle([244, 134, 340, 160], radius=8, fill=(116, 192, 252, 255))

    # 3x3 button matrix (bottom-right tall equals key)
    btn_size = 54
    gap = 18
    bx0 = 152
    by0 = 214
    for row in range(3):
        for col in range(3):
            if col == 2 and row == 2:
                continue
            x0 = bx0 + col * (btn_size + gap)
            y0 = by0 + row * (btn_size + gap)
            if col == 2 and row == 1:
                # Tall accent button spanning rows 1 & 2
                draw.rounded_rectangle(
                    [x0, y0, x0 + btn_size, y0 + btn_size * 2 + gap],
                    radius=16,
                    fill=(247, 103, 7, 255),
                )
            else:
                draw.rounded_rectangle(
                    [x0, y0, x0 + btn_size, y0 + btn_size],
                    radius=16,
                    fill=(206, 212, 218, 255),
                )
    return img


def _draw_recorder_icon() -> Image.Image:
    """Sound Recorder icon: studio microphone with stand & audio bars."""
    img = _make_rounded_badge((235, 68, 76), (166, 30, 52))
    draw = ImageDraw.Draw(img)

    # Microphone capsule
    draw.rounded_rectangle([204, 104, 308, 286], radius=52, fill=(255, 255, 255, 255))
    # Grille slots
    for y in (146, 182, 218):
        draw.rounded_rectangle([226, y, 286, y + 14], radius=7, fill=(201, 42, 42, 210))

    # U-shaped cradle arc
    draw.arc([164, 174, 348, 338], start=0, end=180, fill=(255, 255, 255, 245), width=22)
    # Stand stem & base
    draw.rounded_rectangle([244, 330, 268, 404], radius=10, fill=(255, 255, 255, 245))
    draw.rounded_rectangle([188, 392, 324, 418], radius=13, fill=(255, 255, 255, 245))

    # Side waveform bars
    for x, h in [(108, 76), (138, 120), (374, 120), (404, 76)]:
        y0 = 230 - h // 2
        draw.rounded_rectangle([x - 10, y0, x + 10, y0 + h], radius=10, fill=(255, 230, 230, 210))
    return img


def _draw_ebook_icon() -> Image.Image:
    """Ebook Reader icon: open book with dual pages and spine."""
    img = _make_rounded_badge((230, 138, 21), (168, 86, 12))
    draw = ImageDraw.Draw(img)

    # Outer cover shadow
    draw.rounded_rectangle([84, 126, 428, 392], radius=28, fill=(92, 58, 33, 255))

    # Left & right open pages
    draw.rounded_rectangle([100, 118, 250, 372], radius=22, fill=(255, 249, 238, 255))
    draw.rounded_rectangle([262, 118, 412, 372], radius=22, fill=(250, 240, 224, 255))

    # Center spine crease
    draw.rectangle([246, 122, 266, 370], fill=(212, 163, 115, 255))

    # Crisp text lines on left and right pages
    for y in (162, 202, 242, 282, 322):
        draw.rounded_rectangle([126, y, 228, y + 14], radius=7, fill=(140, 102, 72, 210))
        right_w = 386 if y != 322 else 348
        draw.rounded_rectangle([284, y, right_w, y + 14], radius=7, fill=(140, 102, 72, 210))
    return img


def _draw_weather_icon() -> Image.Image:
    """Weather App icon: warm sun peeking behind a crisp white cloud."""
    img = _make_rounded_badge((51, 154, 240), (24, 100, 171))
    draw = ImageDraw.Draw(img)

    # Sun
    sun_cx, sun_cy = 324, 184
    draw.ellipse([sun_cx - 72, sun_cy - 72, sun_cx + 72, sun_cy + 72], fill=(255, 212, 59, 255))
    draw.ellipse([sun_cx - 54, sun_cy - 54, sun_cx + 54, sun_cy + 54], fill=(255, 232, 102, 255))

    # Cloud foreground
    draw.ellipse([104, 246, 224, 366], fill=(255, 255, 255, 255))
    draw.ellipse([168, 194, 316, 342], fill=(255, 255, 255, 255))
    draw.ellipse([276, 238, 396, 358], fill=(255, 255, 255, 255))
    draw.rounded_rectangle([144, 274, 360, 366], radius=46, fill=(255, 255, 255, 255))
    return img


def _draw_notes_icon() -> Image.Image:
    """Notes & Checklists icon: crisp notepad with checkmarks and pen."""
    img = _make_rounded_badge((47, 158, 68), (28, 107, 50))
    draw = ImageDraw.Draw(img)

    # Notepad sheet
    draw.rounded_rectangle([118, 88, 356, 424], radius=28, fill=(255, 255, 255, 255))
    # Header binder strip
    draw.rounded_rectangle([118, 88, 356, 146], radius=28, fill=(233, 250, 238, 255))
    draw.rectangle([118, 126, 356, 146], fill=(233, 250, 238, 255))

    # Checklist rows
    for idx, y in enumerate((182, 256, 330)):
        # Checkbox
        draw.rounded_rectangle([146, y, 186, y + 40], radius=10, fill=(64, 192, 87, 255) if idx < 2 else (206, 212, 218, 255))
        if idx < 2:
            draw.line([(155, y + 20), (164, y + 30), (179, y + 11)], fill=(255, 255, 255, 255), width=6)
        # Line
        draw.rounded_rectangle([206, y + 12, 326, y + 28], radius=8, fill=(134, 142, 150, 220))

    # Angled stylus / pen overlay on the right
    pen_poly = [(394, 174), (428, 208), (324, 390), (280, 404), (290, 356)]
    draw.polygon(pen_poly, fill=(255, 192, 20, 255))
    draw.polygon([(290, 356), (324, 390), (280, 404)], fill=(52, 58, 64, 255))
    return img


ICON_SPECS: dict[str, Callable[[], Image.Image]] = {
    "smartdesk_parent": _draw_parent_emblem,
    "radio": _draw_radio_icon,
    "calculator": _draw_calculator_icon,
    "recorder": _draw_recorder_icon,
    "ebook": _draw_ebook_icon,
    "weather": _draw_weather_icon,
    "notes": _draw_notes_icon,
}


def generate_all_icons(output_dir: Path = ICONS_DIR) -> list[Path]:
    """Generate multi-resolution .ico and .png files for all SmartDesk icons."""
    output_dir.mkdir(parents=True, exist_ok=True)
    png_sizes_dir = output_dir / "png"
    png_sizes_dir.mkdir(parents=True, exist_ok=True)

    generated: list[Path] = []
    for name, builder in ICON_SPECS.items():
        master = builder()

        # Save 256x256 canonical PNG at assets/icons/<name>.png
        png_main_path = output_dir / f"{name}.png"
        img_256 = master.resize((256, 256), Image.Resampling.LANCZOS)
        img_256.save(png_main_path, format="PNG")
        generated.append(png_main_path)

        # Save per-resolution PNGs for explicit inspection / packaging
        for w, h in ICON_SIZES:
            resized = master.resize((w, h), Image.Resampling.LANCZOS)
            sized_path = png_sizes_dir / f"{name}_{w}x{h}.png"
            resized.save(sized_path, format="PNG")
            generated.append(sized_path)

        # Save multi-resolution ICO with all 7 target sizes
        ico_path = output_dir / f"{name}.ico"
        master.save(ico_path, format="ICO", sizes=ICON_SIZES)
        generated.append(ico_path)

    return generated


if __name__ == "__main__":
    paths = generate_all_icons()
    print(f"Generated {len(paths)} icon assets in {ICONS_DIR}")
