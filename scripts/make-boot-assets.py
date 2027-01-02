#!/usr/bin/env python3
"""Generate the MiraOS boot assets (Plymouth splash + GRUB theme) in pure Python.

No imaging libraries are required: PNG files are encoded with zlib + struct.
The artwork mirrors assets/icons/miraos-logo.svg (navy sphere, luminous cyan
orbital arc and M monogram) so the boot splash matches the desktop brand.

Outputs (committed build assets):
  packaging/archiso/airootfs/usr/share/plymouth/themes/miraos/miraos-logo.png
  packaging/archiso/airootfs/usr/share/plymouth/themes/miraos/ray.png
  packaging/archiso/airootfs/usr/share/miraos/grub-theme/background.png
  packaging/archiso/airootfs/usr/share/miraos/grub-theme/logo.png
  packaging/archiso/airootfs/usr/share/miraos/grub-theme/select-box.png

Run:  python3 scripts/make-boot-assets.py
"""

from __future__ import annotations

import math
import struct
import zlib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PLYMOUTH_DIR = ROOT / "packaging/archiso/airootfs/usr/share/plymouth/themes/miraos"
GRUB_DIR = ROOT / "packaging/archiso/airootfs/usr/share/miraos/grub-theme"

# Brand palette (from miraos-logo.svg).
NAVY_LIGHT = (0x13, 0x4E, 0x8E)
NAVY_MID = (0x0A, 0x36, 0x66)
NAVY_DEEP = (0x05, 0x1E, 0x3B)
NAVY_VOID = (0x02, 0x0B, 0x17)
CYAN_DEEP = (0x02, 0x84, 0xC7)
CYAN_MID = (0x38, 0xBD, 0xF8)
CYAN_LIGHT = (0x7D, 0xD3, 0xFC)
WHITE = (0xFF, 0xFF, 0xFF)


# --------------------------------------------------------------------------
# Minimal PNG writer (8-bit RGBA, filter 0 per scanline).
# --------------------------------------------------------------------------
def write_png(path: Path, width: int, height: int, pixels: bytearray) -> None:
    """pixels: width*height*4 bytes, row-major, RGBA."""

    def chunk(tag: bytes, data: bytes) -> bytes:
        body = tag + data
        return (struct.pack(">I", len(data)) + body
                + struct.pack(">I", zlib.crc32(body) & 0xFFFFFFFF))

    stride = width * 4
    raw = bytearray()
    for y in range(height):
        raw.append(0)  # filter type 0 (None)
        raw += pixels[y * stride:(y + 1) * stride]
    png = (b"\x89PNG\r\n\x1a\n"
           + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 6, 0, 0, 0))
           + chunk(b"IDAT", zlib.compress(bytes(raw), 9))
           + chunk(b"IEND", b""))
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(png)
    print(f"wrote {path.relative_to(ROOT)} ({width}x{height})")


def lerp(a: tuple, b: tuple, t: float) -> tuple:
    return (a[0] + (b[0] - a[0]) * t,
            a[1] + (b[1] - a[1]) * t,
            a[2] + (b[2] - a[2]) * t)


def lerp3(stops: list[tuple], t: float) -> tuple:
    """Interpolate across a list of (position, color) stops."""
    if t <= stops[0][0]:
        return stops[0][1]
    for i in range(len(stops) - 1):
        p0, c0 = stops[i]
        p1, c1 = stops[i + 1]
        if t <= p1:
            return lerp(c0, c1, (t - p0) / (p1 - p0))
    return stops[-1][1]


def blend(dst: bytearray, index: int, color: tuple, alpha: float) -> None:
    """Source-over blend one RGBA pixel."""
    if alpha <= 0.0:
        return
    if alpha > 1.0:
        alpha = 1.0
    r, g, b = color
    inv = 1.0 - alpha
    dst[index] = int(r * alpha + dst[index] * inv)
    dst[index + 1] = int(g * alpha + dst[index + 1] * inv)
    dst[index + 2] = int(b * alpha + dst[index + 2] * inv)
    dst[index + 3] = min(255, int(255 * alpha + dst[index + 3] * inv))


# --------------------------------------------------------------------------
# Stroke rasterizer: anti-aliased round-cap polylines on a 512x512 grid.
# --------------------------------------------------------------------------
def stroke_bbox(points: list[tuple], half: float) -> tuple[int, int, int, int]:
    xs = [p[0] for p in points]
    ys = [p[1] for p in points]
    return (max(0, int(min(xs) - half - 1)), max(0, int(min(ys) - half - 1)),
            int(max(xs) + half + 2), int(max(ys) + half + 2))


def point_segment_distance(px: float, py: float,
                           ax: float, ay: float, bx: float, by: float) -> float:
    dx, dy = bx - ax, by - ay
    if dx == 0.0 and dy == 0.0:
        return math.hypot(px - ax, py - ay)
    t = ((px - ax) * dx + (py - ay) * dy) / (dx * dx + dy * dy)
    t = max(0.0, min(1.0, t))
    return math.hypot(px - (ax + t * dx), py - (ay + t * dy))


def draw_stroke(pixels: bytearray, size: int, points: list[tuple],
                half_width: float, color_fn) -> None:
    x0, y0, x1, y1 = stroke_bbox(points, half_width)
    x1 = min(x1, size)
    y1 = min(y1, size)
    segments = list(zip(points, points[1:]))
    for y in range(y0, y1):
        row = y * size * 4
        for x in range(x0, x1):
            best = min(point_segment_distance(x + 0.5, y + 0.5, ax, ay, bx, by)
                       for ax, ay, bx, by in
                       ((a[0], a[1], b[0], b[1]) for a, b in segments))
            coverage = max(0.0, min(1.0, half_width - best + 0.75))
            if coverage > 0.0:
                blend(pixels, row + x * 4, color_fn(x, y), coverage)


def bezier(p0: tuple, p1: tuple, p2: tuple, p3: tuple, steps: int) -> list[tuple]:
    out = []
    for i in range(1, steps + 1):
        t = i / steps
        u = 1.0 - t
        x = (u ** 3 * p0[0] + 3 * u * u * t * p1[0]
             + 3 * u * t * t * p2[0] + t ** 3 * p3[0])
        y = (u ** 3 * p0[1] + 3 * u * u * t * p1[1]
             + 3 * u * t * t * p2[1] + t ** 3 * p3[1])
        out.append((x, y))
    return out


def logo_pixels(size: int) -> bytearray:
    """Render the MiraOS logo (navy sphere + cyan orbital M) at `size`."""
    pixels = bytearray(size * size * 4)
    scale = size / 512.0
    cx, cy = 256.0 * scale, 256.0 * scale
    radius = 242.0 * scale
    grad_cx, grad_cy = 179.0 * scale, 154.0 * scale
    grad_r = 358.0 * scale

    # Sphere with radial gradient + anti-aliased edge.
    for y in range(size):
        row = y * size * 4
        dy = y + 0.5 - cy
        for x in range(size):
            dx = x + 0.5 - cx
            dist = math.hypot(dx, dy)
            coverage = max(0.0, min(1.0, radius - dist + 0.5))
            if coverage <= 0.0:
                continue
            t = max(0.0, min(1.0, math.hypot(x + 0.5 - grad_cx,
                                             y + 0.5 - grad_cy) / grad_r))
            color = lerp3([(0.0, NAVY_LIGHT), (0.65, NAVY_MID),
                           (1.0, NAVY_DEEP)], t)
            blend(pixels, row + x * 4, color, coverage)

    # Luminous rim ring (r=236, width 4, 22% cyan).
    rim_r = 236.0 * scale
    for y in range(size):
        row = y * size * 4
        dy = y + 0.5 - cy
        for x in range(size):
            d = abs(math.hypot(x + 0.5 - cx, dy) - rim_r)
            coverage = max(0.0, min(1.0, 2.0 * scale - d + 0.5)) * 0.22
            if coverage > 0.0:
                blend(pixels, row + x * 4, CYAN_MID, coverage)

    # Cyan energy gradient along the monogram (SVG linearGradient 15%,85% -> 85%,15%).
    p0 = (77.0 * scale, 435.0 * scale)
    p1 = (435.0 * scale, 77.0 * scale)
    vx, vy = p1[0] - p0[0], p1[1] - p0[1]
    vv = vx * vx + vy * vy

    def energy_color(x: int, y: int) -> tuple:
        t = ((x - p0[0]) * vx + (y - p0[1]) * vy) / vv
        t = max(0.0, min(1.0, t))
        return lerp3([(0.0, CYAN_DEEP), (0.5, CYAN_MID), (1.0, CYAN_LIGHT)], t)

    def scaled(points: list[tuple]) -> list[tuple]:
        return [(x * scale, y * scale) for x, y in points]

    # Orbital arc: circle r=174 centered (256,256), long way from -35.2 deg
    # through 180 deg to +35.2 deg (the open "C" around the monogram).
    arc = []
    start = math.atan2(156.0 - 256.0, 398.0 - 256.0)   # ~ -0.614 rad
    end = math.atan2(356.0 - 256.0, 398.0 - 256.0)     # ~ +0.614 rad
    sweep = 2.0 * math.pi - (end - start)              # long way around
    steps = 96
    for i in range(steps + 1):
        ang = start - sweep * (i / steps)
        arc.append((256.0 + 174.0 * math.cos(ang),
                    256.0 + 174.0 * math.sin(ang)))
    draw_stroke(pixels, size, scaled(arc), 16.0 * scale, energy_color)

    # Left pillar with the rounded dip of the M (cubic approximated).
    dip = [(162.0, 174.0)] + bezier((162, 174), (162, 162), (176, 156),
                                    (185, 165), 8)
    left = [(162.0, 348.0), (162.0, 174.0)] + dip + [(246.0, 232.0)]
    draw_stroke(pixels, size, scaled(left), 16.0 * scale, energy_color)

    # Rising arrow diagonal, head and right pillar.
    draw_stroke(pixels, size, scaled([(218.0, 282.0), (336.0, 164.0)]),
                16.0 * scale, energy_color)
    draw_stroke(pixels, size,
                scaled([(274.0, 160.0), (340.0, 160.0), (340.0, 226.0)]),
                16.0 * scale, energy_color)
    draw_stroke(pixels, size, scaled([(340.0, 272.0), (340.0, 348.0)]),
                16.0 * scale, energy_color)
    return pixels


def ray_pixels(width: int = 260, height: int = 80) -> bytearray:
    """Soft diagonal light streak (cyan halo, white core) for the sweep."""
    pixels = bytearray(width * height * 4)
    angle = math.radians(-28.0)
    ca, sa = math.cos(angle), math.sin(angle)
    cx, cy = width / 2.0, height / 2.0
    for y in range(height):
        row = y * width * 4
        for x in range(width):
            # Coordinates in the rotated frame: u along the ray, v across.
            dx, dy = x + 0.5 - cx, y + 0.5 - cy
            u = dx * ca + dy * sa
            v = -dx * sa + dy * ca
            # Fade the ends and soften the edges.
            edge = max(0.0, 1.0 - (abs(u) / (width / 2.0)) ** 2)
            core = math.exp(-(v / 3.2) ** 2)
            halo = math.exp(-(v / 8.5) ** 2)
            alpha = max(0.0, min(1.0, (core * 0.9 + halo * 0.35) * edge))
            if alpha > 0.01:
                color = lerp(CYAN_LIGHT, WHITE, core)
                blend(pixels, row + x * 4, color, alpha)
    return pixels


def grub_background(width: int = 1920, height: int = 1080) -> bytearray:
    """Navy vertical gradient with a cyan glow behind the menu center."""
    pixels = bytearray(width * height * 4)
    glow_cx, glow_cy = width / 2.0, height * 0.42
    glow_r = width * 0.34
    for y in range(height):
        row = y * width * 4
        t = y / (height - 1)
        base = lerp(NAVY_DEEP, NAVY_VOID, t)
        for x in range(width):
            r, g, b = base
            a = 1.0
            # Additive cyan glow (cheap radial falloff).
            dist = math.hypot(x - glow_cx, y - glow_cy)
            if dist < glow_r:
                falloff = (1.0 - dist / glow_r) ** 2
                r = min(255, r + int(0x38 * falloff * 0.30))
                g = min(255, g + int(0xBD * falloff * 0.30))
                b = min(255, b + int(0xF8 * falloff * 0.34))
            # Subtle vignette in the corners.
            vx = abs(x - width / 2.0) / (width / 2.0)
            vy = abs(y - height / 2.0) / (height / 2.0)
            vig = 1.0 - 0.22 * (vx * vx + vy * vy)
            index = row + x * 4
            pixels[index] = int(r * vig)
            pixels[index + 1] = int(g * vig)
            pixels[index + 2] = int(b * vig)
            pixels[index + 3] = int(a * 255)
    return pixels


def select_box(width: int = 460, height: int = 44, radius: int = 10) -> bytearray:
    """Rounded highlight box for the GRUB selected menu item."""
    pixels = bytearray(width * height * 4)
    for y in range(height):
        row = y * width * 4
        for x in range(width):
            # Rounded-rectangle coverage.
            dx = max(0.0, abs(x + 0.5 - width / 2.0) - (width / 2.0 - radius))
            dy = max(0.0, abs(y + 0.5 - height / 2.0) - (height / 2.0 - radius))
            dist = math.hypot(dx, dy)
            inside = max(0.0, min(1.0, radius - dist + 0.5))
            border = max(0.0, min(1.0, abs(dist - (radius - 1.0)) + 0.5)) * inside
            fill = inside * 0.14
            if fill > 0.0:
                blend(pixels, row + x * 4, CYAN_MID, fill)
            if border > 0.0:
                blend(pixels, row + x * 4, CYAN_LIGHT, border * 0.55)
    return pixels


def bar_dot(size: int = 8) -> bytearray:
    """Small rounded cyan dot; the splash scales it into the progress bar."""
    pixels = bytearray(size * size * 4)
    c = (size - 1) / 2.0
    radius = size / 2.0 - 0.5
    for y in range(size):
        row = y * size * 4
        for x in range(size):
            dist = math.hypot(x + 0.5 - c - 0.5, y + 0.5 - c - 0.5)
            coverage = max(0.0, min(1.0, radius - dist + 0.5))
            if coverage > 0.0:
                blend(pixels, row + x * 4, CYAN_LIGHT, coverage)
    return pixels


def main() -> None:
    # Plymouth splash assets.
    write_png(PLYMOUTH_DIR / "miraos-logo.png", 512, 512, logo_pixels(512))
    write_png(PLYMOUTH_DIR / "ray.png", 260, 80, ray_pixels())
    write_png(PLYMOUTH_DIR / "bar.png", 8, 8, bar_dot())
    # GRUB theme assets.
    write_png(GRUB_DIR / "background.png", 1920, 1080, grub_background())
    write_png(GRUB_DIR / "logo.png", 160, 160, logo_pixels(160))
    write_png(GRUB_DIR / "select-box.png", 460, 44, select_box())
    print("boot assets ready")


if __name__ == "__main__":
    main()