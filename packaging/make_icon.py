"""Generate the CloseLoop app icon from the brand mark (dark rounded square, white 'C', green dot).

    python packaging/make_icon.py

Writes packaging/icon.ico (multi-size, used by PyInstaller for the exe, window and taskbar icon)
and packaging/icon.png (a preview). Re-run only if the brand mark changes; the outputs are committed.
The browser tab uses the inline SVG favicon in web/index.html, which already matches this mark.
"""

from __future__ import annotations

from pathlib import Path

from PIL import Image, ImageDraw

INK = (25, 25, 25, 255)       # --ink   #191919
WHITE = (255, 255, 255, 255)  # --surface
ACCENT = (56, 199, 147, 255)  # --accent #38c793
HERE = Path(__file__).resolve().parent


def render(size: int) -> Image.Image:
    # Supersample for smooth curves, then downscale.
    s = size * 4
    img = Image.new("RGBA", (s, s), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    radius = int(s * 0.22)
    d.rounded_rectangle([0, 0, s - 1, s - 1], radius=radius, fill=INK)

    # The "C": a thick arc that opens to the right (gap centred on 3 o'clock),
    # matching the brand mark. PIL angles are clockwise from 3 o'clock.
    import math

    pad = s * 0.29
    box = [pad, pad, s - pad, s - pad]
    width = int(s * 0.10)
    start, end = 38, 322  # leaves a gap on the right
    d.arc(box, start=start, end=end, fill=WHITE, width=width)

    # Green dot at the upper (top-right) end of the arc.
    cx, cy = s / 2, s / 2
    rad = (s - 2 * pad) / 2
    ang = math.radians(end)
    dx, dy = cx + rad * math.cos(ang), cy + rad * math.sin(ang)
    r = s * 0.075
    d.ellipse([dx - r, dy - r, dx + r, dy + r], fill=ACCENT)

    return img.resize((size, size), Image.LANCZOS)


def main() -> None:
    sizes = [16, 24, 32, 48, 64, 128, 256]
    imgs = [render(n) for n in sizes]
    ico = HERE / "icon.ico"
    imgs[-1].save(ico, format="ICO", sizes=[(n, n) for n in sizes])
    png = HERE / "icon.png"
    render(256).save(png, format="PNG")
    print(f"Wrote {ico}")
    print(f"Wrote {png}")


if __name__ == "__main__":
    main()
