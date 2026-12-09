"""Render FlinchTV's app icons: the "Slice" F, in each app-icon variant.

    python frontend/scripts/make_icons.py      (needs Pillow and NumPy)

The mark is drawn here rather than exported from a design tool so the icons can
be regenerated exactly: the F is nothing but rectangles, and the background is
the same radial gradient the SVG favicon declares. Everything is drawn at 4x
and scaled down, which is all the anti-aliasing straight edges need.

Writes into frontend/public (served as the app's icons) and copies the default
variant's set to backend/app/icons (the README's image). Every other variant
also gets manifest-<key>.webmanifest, the default manifest with that variant's
icons and theme colour: the app swaps the page's manifest link to it when that
icon is chosen in Settings, so an install from then on uses it.
"""

from __future__ import annotations

import io
import json
import shutil
from dataclasses import dataclass
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw

ROOT = Path(__file__).resolve().parents[2]
PUBLIC = ROOT / "frontend" / "public"
README_ICONS = ROOT / "backend" / "app" / "icons"

SUPERSAMPLE = 4
# Gradient centre, as fractions of the tile, and the corner rounding of the
# icons that are not masked by the platform (desktop installs, the favicon).
CENTRE = (0.5, 0.42)
CORNER = 0.225

# The F, on a 512 grid: a block letter whose middle band (the slice) is jolted
# sideways, with a faint afterimage where the band was.
F_SHIFT_X = -11
F_GHOST = (178, 252, 144, 32)
F_RECTS = [
    (178, 120, 172, 76),  # top bar
    (178, 120, 80, 132),  # stem, above the slice
    (178, 238, 144, 14),  # middle bar, above the slice
    (212, 252, 144, 32),  # the slice, shifted right
    (178, 284, 144, 18),  # middle bar, below the slice
    (178, 284, 80, 108),  # stem, below the slice
]


@dataclass(frozen=True)
class Variant:
    key: str  # "" for the default set, else the infix in every file name
    stops: tuple[tuple[float, str], ...]
    ghost: str
    ghost_alpha: float
    theme: str  # the manifest's theme_color: the title bar of the installed app
    letter: str = "#ffffff"


VARIANTS = [
    Variant(
        key="",
        stops=((0.0, "#9146ff"), (0.28, "#7a35ec"), (0.64, "#451596"), (1.0, "#1c0744")),
        ghost="#d9c4ff",
        ghost_alpha=0.22,
        theme="#9146ff",
    ),
    Variant(
        key="dark",
        stops=((0.0, "#40177f"), (0.3, "#291049"), (0.66, "#151218"), (1.0, "#0a0a0c")),
        ghost="#b892ff",
        ghost_alpha=0.26,
        theme="#08090d",
    ),
]


def _rgb(hex_colour: str) -> np.ndarray:
    value = hex_colour.lstrip("#")
    return np.array([int(value[i : i + 2], 16) for i in (0, 2, 4)], dtype=np.float64)


def _gradient(size: int, stops) -> Image.Image:
    """CSS `radial-gradient(circle at 50% 42%, ...)`: farthest-corner radius."""
    cx, cy = CENTRE
    radius = max(
        np.hypot(cx - x, cy - y) for x in (0.0, 1.0) for y in (0.0, 1.0)
    )
    coords = (np.arange(size) + 0.5) / size
    xs, ys = np.meshgrid(coords, coords)
    t = np.clip(np.hypot(xs - cx, ys - cy) / radius, 0.0, 1.0)
    positions = [p for p, _ in stops]
    colours = np.stack([_rgb(c) for _, c in stops])
    rgb = np.stack([np.interp(t, positions, colours[:, ch]) for ch in range(3)], axis=-1)
    alpha = np.full((size, size, 1), 255.0)
    return Image.fromarray(np.concatenate([rgb, alpha], axis=-1).round().astype(np.uint8), "RGBA")


def _draw_rects(size: int, rects, colour: str, alpha: float, scale: float) -> Image.Image:
    layer = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    draw = ImageDraw.Draw(layer)
    unit = size / 512
    r, g, b = (int(v) for v in _rgb(colour))
    fill = (r, g, b, round(alpha * 255))
    for x, y, w, h in rects:
        # Scaled about the centre, so a smaller letter stays centred.
        x0 = 256 + (x + F_SHIFT_X - 256) * scale
        y0 = 256 + (y - 256) * scale
        draw.rectangle(
            [x0 * unit, y0 * unit, (x0 + w * scale) * unit - 1, (y0 + h * scale) * unit - 1],
            fill=fill,
        )
    return layer


def render(variant: Variant, size: int, *, rounded: bool, scale: float = 1.0) -> Image.Image:
    """One icon, `size` px square. `rounded` cuts transparent corners."""
    big = size * SUPERSAMPLE
    image = _gradient(big, variant.stops)
    image.alpha_composite(_draw_rects(big, [F_GHOST], variant.ghost, variant.ghost_alpha, scale))
    image.alpha_composite(_draw_rects(big, F_RECTS, variant.letter, 1.0, scale))
    if rounded:
        mask = Image.new("L", (big, big), 0)
        ImageDraw.Draw(mask).rounded_rectangle([0, 0, big - 1, big - 1], radius=round(big * CORNER), fill=255)
        image.putalpha(mask)
    return image.resize((size, size), Image.Resampling.LANCZOS)


def svg(variant: Variant) -> str:
    """The favicon as a vector: the same gradient and rectangles."""
    cx, cy = CENTRE
    radius = max(np.hypot(cx - x, cy - y) for x in (0.0, 1.0) for y in (0.0, 1.0))
    stops = "".join(f'<stop offset="{p:g}" stop-color="{c}"/>' for p, c in variant.stops)
    rects = "".join(f'<rect x="{x}" y="{y}" width="{w}" height="{h}"/>' for x, y, w, h in F_RECTS)
    gx, gy, gw, gh = F_GHOST
    return (
        '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 512 512">'
        f'<defs><radialGradient id="g" cx="{cx}" cy="{cy}" r="{radius:.4f}">{stops}</radialGradient></defs>'
        f'<rect width="512" height="512" rx="{round(512 * CORNER)}" fill="url(#g)"/>'
        f'<g transform="translate({F_SHIFT_X} 0)">'
        f'<rect x="{gx}" y="{gy}" width="{gw}" height="{gh}" fill="{variant.ghost}" opacity="{variant.ghost_alpha}"/>'
        f'<g fill="{variant.letter}">{rects}</g></g></svg>\n'
    )


def name(variant: Variant, stem: str, suffix: str = "") -> str:
    """icon-192.png / icon-dark-192.png; apple-touch-icon-dark.png; favicon-dark.svg."""
    infix = f"-{variant.key}" if variant.key else ""
    if stem == "icon":
        return f"icon{infix}-{suffix}"
    return f"{stem}{infix}{suffix}"


def write_manifest(variant: Variant) -> None:
    """manifest-<key>.webmanifest: the default manifest, re-pointed at this variant's icons.

    The `id` is left alone on purpose: it is what makes both manifests the same
    app, so switching icons never installs a second FlinchTV.
    """
    manifest = json.loads((PUBLIC / "manifest.webmanifest").read_text(encoding="utf-8"))
    default = VARIANTS[0]
    renames = {
        f"/{name(default, stem, suffix)}": f"/{name(variant, stem, suffix)}"
        for stem, suffix in [("favicon", ".svg"), ("apple-touch-icon", ".png")]
        + [("icon", f"{size}{kind}.png") for size in (192, 512) for kind in ("", "-maskable")]
    }

    def repoint(node):
        if isinstance(node, dict):
            return {k: renames.get(v, v) if k == "src" else repoint(v) for k, v in node.items()}
        if isinstance(node, list):
            return [repoint(item) for item in node]
        return node

    manifest = repoint(manifest)
    manifest["theme_color"] = variant.theme
    path = PUBLIC / f"manifest-{variant.key}.webmanifest"
    path.write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")


def main() -> None:
    for variant in VARIANTS:
        for size in (192, 512):
            render(variant, size, rounded=True).save(PUBLIC / name(variant, "icon", f"{size}.png"), optimize=True)
            # Maskable: full bleed, letter inside the 80% safe circle with room to spare.
            render(variant, size, rounded=False, scale=0.88).save(
                PUBLIC / name(variant, "icon", f"{size}-maskable.png"), optimize=True
            )
        # iOS rounds the corners itself, and fills any transparency with black.
        render(variant, 180, rounded=False, scale=0.92).convert("RGB").save(
            PUBLIC / name(variant, "apple-touch-icon", ".png"), optimize=True
        )
        (PUBLIC / name(variant, "favicon", ".svg")).write_text(svg(variant), encoding="utf-8")
        sizes = [16, 32, 48]
        frames = [render(variant, s, rounded=True) for s in sizes]
        buffer = io.BytesIO()
        frames[-1].save(buffer, format="ICO", sizes=[(s, s) for s in sizes], append_images=frames[:-1])
        (PUBLIC / name(variant, "favicon", ".ico")).write_bytes(buffer.getvalue())
        if variant.key:
            write_manifest(variant)

    default = VARIANTS[0]
    for file in (
        name(default, "icon", "192.png"),
        name(default, "icon", "512.png"),
        name(default, "icon", "192-maskable.png"),
        name(default, "icon", "512-maskable.png"),
        name(default, "apple-touch-icon", ".png"),
        name(default, "favicon", ".ico"),
    ):
        shutil.copyfile(PUBLIC / file, README_ICONS / file)
    print("icons written to", PUBLIC, "and", README_ICONS)


if __name__ == "__main__":
    main()
