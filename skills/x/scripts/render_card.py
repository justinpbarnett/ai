#!/usr/bin/env python3
"""Pattern 26 x Dot-Matrix Visual Card & Carousel Renderer for /x.

Renders crisp retina PNGs (16:9 scorecards, 16:9 two-lane comparisons, or
1080x1920 vertical swipeable carousel decks) fusing Pattern 26 tokens
(#0B0C0E ground, #F2F2F0 ink, #70706E dim, #FFD60A act, #DC143C alert)
with RAVEN-style dot-matrix display typography, dotted dividers, dot-strip
gauges, and subtle dot-lattice halftone geometry.

Zero Python third-party dependencies (stdlib + headless Chrome/Chromium).
"""

from __future__ import annotations

import argparse
import base64
import threading
import functools
import html
import json
import math
import os
import queue
import re
import select
import shutil
import signal
import socket
import struct
import subprocess
import tempfile
import time
from pathlib import Path
from typing import Any

# Crisp 5x7 dot-matrix bitmap font for hero numbers, badges, and uppercase labels.
_FONT_5X7: dict[str, tuple[str, ...]] = {
    "0": (".###.", "#...#", "#..##", "#.#.#", "##..#", "#...#", ".###."),
    "1": ("..#..", ".##..", "..#..", "..#..", "..#..", "..#..", ".###."),
    "2": (".###.", "#...#", "....#", "..##.", ".#...", "#....", "#####"),
    "3": (".###.", "#...#", "....#", "..##.", "....#", "#...#", ".###."),
    "4": ("...#.", "..##.", ".#.#.", "#..#.", "#####", "...#.", "...#."),
    "5": ("#####", "#....", "####.", "....#", "....#", "#...#", ".###."),
    "6": (".###.", "#....", "####.", "#...#", "#...#", "#...#", ".###."),
    "7": ("#####", "....#", "...#.", "..#..", ".#...", ".#...", ".#..."),
    "8": (".###.", "#...#", "#...#", ".###.", "#...#", "#...#", ".###."),
    "9": (".###.", "#...#", "#...#", ".####", "....#", "....#", ".###."),
    "A": ("..#..", ".#.#.", "#...#", "#...#", "#####", "#...#", "#...#"),
    "B": ("####.", "#...#", "#...#", "####.", "#...#", "#...#", "####."),
    "C": (".###.", "#...#", "#....", "#....", "#....", "#...#", ".###."),
    "D": ("####.", "#...#", "#...#", "#...#", "#...#", "#...#", "####."),
    "E": ("#####", "#....", "#....", "####.", "#....", "#....", "#####"),
    "F": ("#####", "#....", "#....", "####.", "#....", "#....", "#...."),
    "G": (".###.", "#...#", "#....", "#..##", "#...#", "#...#", ".###."),
    "H": ("#...#", "#...#", "#...#", "#####", "#...#", "#...#", "#...#"),
    "I": (".###.", "..#..", "..#..", "..#..", "..#..", "..#..", ".###."),
    "J": ("..###", "...#.", "...#.", "...#.", "#..#.", "#..#.", ".##.."),
    "K": ("#...#", "#..#.", "#.#..", "##...", "#.#..", "#..#.", "#...#"),
    "L": ("#....", "#....", "#....", "#....", "#....", "#....", "#####"),
    "M": ("#...#", "##.##", "#.#.#", "#...#", "#...#", "#...#", "#...#"),
    "N": ("#...#", "##..#", "#.#.#", "#..##", "#...#", "#...#", "#...#"),
    "O": (".###.", "#...#", "#...#", "#...#", "#...#", "#...#", ".###."),
    "P": ("####.", "#...#", "#...#", "####.", "#....", "#....", "#...."),
    "Q": (".###.", "#...#", "#...#", "#...#", "#.#.#", "#..#.", ".##.#"),
    "R": ("####.", "#...#", "#...#", "####.", "#.#..", "#..#.", "#...#"),
    "S": (".####", "#....", "#....", ".###.", "....#", "....#", "####."),
    "T": ("#####", "..#..", "..#..", "..#..", "..#..", "..#..", "..#.."),
    "U": ("#...#", "#...#", "#...#", "#...#", "#...#", "#...#", ".###."),
    "V": ("#...#", "#...#", "#...#", "#...#", "#...#", ".#.#.", "..#.."),
    "W": ("#...#", "#...#", "#...#", "#...#", "#.#.#", "##.##", "#...#"),
    "X": ("#...#", "#...#", ".#.#.", "..#..", ".#.#.", "#...#", "#...#"),
    "Y": ("#...#", "#...#", ".#.#.", "..#..", "..#..", "..#..", "..#.."),
    "Z": ("#####", "....#", "...#.", "..#..", ".#...", "#....", "#####"),
    "+": (".....", "..#..", "..#..", "#####", "..#..", "..#..", "....."),
    "-": (".....", ".....", ".....", "#####", ".....", ".....", "....."),
    ".": (".....", ".....", ".....", ".....", ".....", "..##.", "..##."),
    ",": (".....", ".....", ".....", ".....", ".....", "..#..", ".#..."),
    "%": ("##..#", "##.#.", "..#..", ".#...", "#..##", "#..##", "....."),
    "/": ("....#", "...#.", "...#.", "..#..", ".#...", ".#...", "#...."),
    "$": ("..#..", ".####", "#.#..", ".###.", "..#.#", "####.", "..#.."),
    ":": (".....", "..#..", "..#..", ".....", "..#..", "..#..", "....."),
    "x": (".....", ".....", "#...#", ".#.#.", "..#..", ".#.#.", "#...#"),
    " ": ("...", "...", "...", "...", "...", "...", "..."),
}

_CHROME_COMMON_FLAGS: tuple[str, ...] = (
    "--headless=new",
    "--disable-gpu",
    "--hide-scrollbars",
    "--force-device-scale-factor=2",
    "--no-first-run",
    "--no-default-browser-check",
    "--use-mock-keychain",
    "--disable-extensions",
    "--disable-background-networking",
    "--disable-sync",
    "--metrics-recording-only",
    "--disable-default-apps",
    "--disable-component-update",
    "--disable-crash-reporter",
    "--disable-breakpad",
    "--mute-audio",
)

_DEFAULT_POOL_SIZE = 3
_WS_URL_RE = re.compile(r"(ws://127\.0\.0\.1:\d+/devtools/browser/\S+)")


@functools.lru_cache(maxsize=1)
def _find_chrome() -> str:
    candidates = [
        "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
        "/Applications/Chromium.app/Contents/MacOS/Chromium",
        shutil.which("google-chrome") or "",
        shutil.which("chromium") or "",
        shutil.which("chromium-browser") or "",
    ]
    for path in candidates:
        if path and os.path.isfile(path) and os.access(path, os.X_OK):
            return path
    raise RuntimeError("No headless Chrome/Chromium binary found.")


def _fmt10(val_10: int) -> str:
    """Format an integer tenths-of-a-pixel coordinate compactly."""
    if val_10 % 10 == 0:
        return str(val_10 // 10)
    if val_10 < 0:
        q, r = divmod(-val_10, 10)
        return f"-{q}.{r}"
    q, r = divmod(val_10, 10)
    return f"{q}.{r}"


def _fmt_num(val: float, digits: int = 3) -> str:
    """Format a float cleanly without redundant trailing zeros."""
    s = f"{val:.{digits}f}".rstrip("0").rstrip(".")
    return "0" if s in ("", "-0") else s


def _encode_dot_path_d(coords_10: list[tuple[int, int]]) -> str:
    """Encode integer-tenths dot centers as zero-length subpaths for round linecaps."""
    if not coords_10:
        return ""
    px, py = coords_10[0]
    segs: list[str] = [f"M{_fmt10(px)}{'' if py < 0 else ' '}{_fmt10(py)}z"]
    for x, y in coords_10[1:]:
        dx = x - px
        dy = y - py
        rel = f"m{_fmt10(dx)}{'' if dy < 0 else ' '}{_fmt10(dy)}z"
        abs_ = f"M{_fmt10(x)}{'' if y < 0 else ' '}{_fmt10(y)}z"
        segs.append(rel if len(rel) <= len(abs_) else abs_)
        px, py = x, y
    return "".join(segs)


def _encode_grid_path_d(cells: list[tuple[int, int]]) -> str:
    """Encode integer (col, row) grid centers as minimal zero-length subpaths."""
    if not cells:
        return ""
    px, py = cells[0]
    segs: list[str] = [f"M{px} {py}z"]
    for x, y in cells[1:]:
        dx = x - px
        dy = y - py
        rel = f"m{dx}{'' if dy < 0 else ' '}{dy}z"
        abs_ = f"M{x} {y}z"
        segs.append(rel if len(rel) <= len(abs_) else abs_)
        px, py = x, y
    return "".join(segs)


def _dots_to_paths(
    buckets: dict[tuple[str, str, str], list[tuple[int, int]]],
    *,
    grid_units: bool = False,
) -> str:
    """Render grouped (fill, opacity, stroke_width) dot buckets as compact SVG <path> elements."""
    encoder = _encode_grid_path_d if grid_units else _encode_dot_path_d
    out: list[str] = []
    for (fill, op, sw), coords in buckets.items():
        if not coords:
            continue
        d = encoder(coords)
        op_attr = f' opacity="{op}"' if op else ""
        out.append(f'<path stroke="{fill}" stroke-width="{sw}"{op_attr} d="{d}"/>')
    return "".join(out)


@functools.lru_cache(maxsize=64)
def dot_text_svg(
    text: str,
    *,
    pitch: float = 8.0,
    radius: float = 2.8,
    color: str = "#FFD60A",
    dim_color: str = "#262624",
    show_grid: bool = True,
) -> str:
    """Render short text/numbers as a RAVEN-style 5x7 dot-matrix SVG."""
    chars = list(text.strip())
    if not chars:
        return ""
    glyphs: list[tuple[str, ...]] = []
    for ch in chars:
        key = ch if ch in _FONT_5X7 else ch.upper()
        glyphs.append(_FONT_5X7.get(key, _FONT_5X7[" "]))

    cols = sum(len(g[0]) for g in glyphs) + max(0, len(glyphs) - 1)
    rows = 7
    width = cols * pitch
    height = rows * pitch
    on_pts: list[tuple[int, int]] = []
    dim_pts: list[tuple[int, int]] = []
    x_offset = 0
    for g in glyphs:
        gw = len(g[0])
        for r in range(rows):
            row_str = g[r]
            for c in range(gw):
                if row_str[c] == "#":
                    on_pts.append((x_offset + c, r))
                elif show_grid:
                    dim_pts.append((x_offset + c, r))
        x_offset += gw + 1

    buckets: dict[tuple[str, str, str], list[tuple[int, int]]] = {}
    if dim_pts:
        buckets[(dim_color, "", _fmt_num((radius * 0.42 * 2.0) / pitch, 4))] = dim_pts
    if on_pts:
        buckets[(color, "", _fmt_num((radius * 2.0) / pitch, 4))] = on_pts

    return (
        f'<svg class="dot-svg" width="{width:.0f}" height="{height:.0f}" '
        f'viewBox="-0.5 -0.5 {cols} {rows}" fill="none" stroke-linecap="round" '
        f'xmlns="http://www.w3.org/2000/svg">'
        + _dots_to_paths(buckets, grid_units=True)
        + "</svg>"
    )


def dot_strip_html(filled: int, total: int, *, tone: str = "bright") -> str:
    """Render a RAVEN-style dot progress strip (filled dots + hollow dim rings)."""
    total = max(1, total)
    filled = max(0, min(total, filled))
    cls = {"act": "on act", "alert": "on alert"}.get(tone, "on")
    dots = [f'<i class="{cls}"></i>' for _ in range(filled)]
    dots.extend('<i class="ring"></i>' for _ in range(total - filled))
    return f'<span class="dot-strip">{"".join(dots)}</span>'


def halftone_from_map(
    map_path: str | Path,
    *,
    target_width: int = 560,
    target_height: int = 320,
    accent: str = "#FFD60A",
    accent_level: int = 9,
) -> str:
    """Render a 1-9 continuous halftone .map.txt (from ascii-art/photo_halftone.py) as crisp SVG dots."""
    lines = [ln.rstrip("\r\n") for ln in Path(map_path).read_text(encoding="utf-8").splitlines()]
    lines = [ln for ln in lines if ln.strip() != ""]
    if not lines:
        return ""
    rows = len(lines)
    cols = max(len(ln) for ln in lines)
    pitch = min(target_width / max(1, cols), target_height / max(1, rows))
    w = cols * pitch
    h = rows * pitch
    max_r = pitch * 0.48
    buckets: dict[tuple[str, str, str], list[tuple[int, int]]] = {}
    for r, ln in enumerate(lines):
        for c, ch in enumerate(ln):
            if ch == " " or not ch.isdigit():
                continue
            lvl = int(ch)
            if lvl <= 0:
                continue
            frac = lvl / 9.0
            rad = max(0.55, max_r * (0.22 + 0.78 * (frac**0.82)))
            if lvl >= accent_level:
                fill = accent
                op = "0.96"
            elif lvl >= 7:
                fill = "#FFFFFF"
                op = "0.94"
            elif lvl >= 4:
                fill = "#F2F2F0"
                op = f"{0.45 + 0.45 * frac:.2f}"
            else:
                fill = "#70706E"
                op = f"{0.35 + 0.45 * frac:.2f}"
            key = (fill, op, _fmt_num((rad * 2.0) / pitch, 3))
            buckets.setdefault(key, []).append((c, r))
    return (
        f'<svg class="art-svg" width="{w:.0f}" height="{h:.0f}" '
        f'viewBox="-0.5 -0.5 {cols} {rows}" fill="none" stroke-linecap="round" '
        f'xmlns="http://www.w3.org/2000/svg">{_dots_to_paths(buckets, grid_units=True)}</svg>'
    )


@functools.lru_cache(maxsize=64)
def procedural_dot_art_svg(
    subject: str = "torus",
    *,
    width: int = 560,
    height: int = 340,
    pitch: float = 5.5,
    accent: str = "#FFD60A",
) -> str:
    """Render high-res (~6,000 dot) 3D-shaded ASCII halftone subjects in pure stdlib Python."""
    cols = max(20, int(width / pitch))
    rows = max(16, int(height / pitch))
    w = cols * pitch
    h = rows * pitch
    max_r = pitch * 0.46
    inv_pitch = 1.0 / pitch
    buckets: dict[tuple[str, str, str], list[tuple[int, int]]] = {}

    if subject == "torus":
        # Lit 3D torus rendered via analytic ray-surface normal approximation on high-res dot lattice.
        # Light direction from upper-left-front.
        lx, ly, lz = -0.55, -0.58, 0.60
        r_major, r_tube = 0.62, 0.28
        # Build z-buffer of shaded intensities across the dot grid.
        zbuf: list[list[float]] = [[-1e9] * cols for _ in range(rows)]
        ibuf: list[list[float]] = [[0.0] * cols for _ in range(rows)]
        aspect = w / h
        cos_a, sin_a = math.cos(0.68), math.sin(0.68)
        cos_b, sin_b = math.cos(0.42), math.sin(0.42)
        u_steps, v_steps = 220, 120
        v_vals = [
            (math.cos(2.0 * math.pi * iv / v_steps), math.sin(2.0 * math.pi * iv / v_steps))
            for iv in range(v_steps)
        ]
        for iu in range(u_steps):
            u = 2.0 * math.pi * iu / u_steps
            cu, su = math.cos(u), math.sin(u)
            for cv, sv in v_vals:
                r_ring = r_major + r_tube * cv
                x0 = r_ring * cu
                y0 = r_ring * su
                z0 = r_tube * sv
                # Rotate X then Y
                y1 = y0 * cos_a - z0 * sin_a
                z1 = y0 * sin_a + z0 * cos_a
                x2 = x0 * cos_b + z1 * sin_b
                z2 = -x0 * sin_b + z1 * cos_b
                persp = 2.6 / (2.9 - z2)
                ci = int(((x2 * persp / aspect) * 0.46 + 0.50) * cols)
                ri = int(((y1 * persp) * 0.46 + 0.50) * rows)
                if 0 <= ci < cols and 0 <= ri < rows and z2 > zbuf[ri][ci]:
                    zbuf[ri][ci] = z2
                    nx0, ny0, nz0 = cv * cu, cv * su, sv
                    ny1 = ny0 * cos_a - nz0 * sin_a
                    nz1 = ny0 * sin_a + nz0 * cos_a
                    nx2 = nx0 * cos_b + nz1 * sin_b
                    nz2 = -nx0 * sin_b + nz1 * cos_b
                    diff = max(0.0, nx2 * lx + ny1 * ly + nz2 * lz)
                    spec = diff**5
                    rim = (1.0 - max(0.0, nz2)) ** 2.2 * 0.35
                    ibuf[ri][ci] = min(1.0, 0.14 + 0.78 * diff + 0.45 * spec + rim)
        for r in range(rows):
            row_i = ibuf[r]
            for c in range(cols):
                val = row_i[c]
                if val < 0.12:
                    continue
                rad = max(0.55, max_r * (0.20 + 0.80 * (val**0.85)))
                sw_px = round(rad * 10.0) / 5.0
                sw = _fmt_num(sw_px * inv_pitch, 3)
                if val > 0.90:
                    fill, op = accent, "0.96"
                elif val > 0.68:
                    fill, op = "#FFFFFF", "0.92"
                elif val > 0.36:
                    fill, op = "#F2F2F0", f"{0.45 + 0.45 * val:.2f}"
                else:
                    fill, op = "#70706E", f"{0.35 + 0.45 * val:.2f}"
                buckets.setdefault((fill, op, sw), []).append((c, r))
    else:
        # High-res 3D topographic Pareto ridge relief.
        col_div = max(1, cols - 1)
        row_div = max(1, rows - 1)
        nxs = [c / col_div for c in range(cols)]
        env_x = [math.sin(nx * math.pi) ** 0.55 for nx in nxs]
        for r in range(rows):
            ny = r / row_div
            ey = math.sin(ny * math.pi) ** 0.55
            ny_31 = ny * 3.1
            ny_48 = ny * 4.8
            ny2 = ny * ny
            ny_9 = ny * 9.0
            for c in range(cols):
                nx = nxs[c]
                ridge = (
                    0.50 * math.sin(nx * 7.5 + ny_31) * math.cos(ny_48 - nx * 2.2)
                    + 0.30 * math.sin((nx * nx + ny2) * 10.0)
                    + 0.20 * math.cos(nx * 14.0 - ny_9)
                )
                val = max(0.0, min(1.0, (0.52 + 0.52 * ridge) * env_x[c] * ey))
                if val < 0.14:
                    continue
                rad = max(0.55, max_r * (0.20 + 0.80 * val))
                sw_px = round(rad * 10.0) / 5.0
                sw = _fmt_num(sw_px * inv_pitch, 3)
                if val > 0.83:
                    fill, op = accent, "0.96"
                elif val > 0.58:
                    fill, op = "#F2F2F0", f"{0.55 + 0.40 * val:.2f}"
                else:
                    fill, op = "#70706E", f"{0.35 + 0.45 * val:.2f}"
                buckets.setdefault((fill, op, sw), []).append((c, r))

    return (
        f'<svg class="art-svg" width="{w:.0f}" height="{h:.0f}" '
        f'viewBox="-0.5 -0.5 {cols} {rows}" fill="none" stroke-linecap="round" '
        f'xmlns="http://www.w3.org/2000/svg">{_dots_to_paths(buckets, grid_units=True)}</svg>'
    )


def _resolve_art_svg(spec: dict[str, Any], *, width: int, height: int) -> str:
    art_map = spec.get("art_map")
    if art_map and Path(str(art_map)).is_file():
        return halftone_from_map(
            str(art_map),
            target_width=width,
            target_height=height,
            accent=str(spec.get("art_accent", "#FFD60A")),
            accent_level=int(spec.get("art_accent_level", 9)),
        )
    art_subject = str(spec.get("art_subject", "")).strip().lower()
    if art_subject:
        return procedural_dot_art_svg(
            art_subject,
            width=width,
            height=height,
            pitch=float(spec.get("art_pitch", 5.5)),
            accent=str(spec.get("art_accent", "#FFD60A")),
        )
    return ""


@functools.lru_cache(maxsize=64)
def ambient_dot_backdrop_svg(width: int = 1500, height: int = 820) -> str:
    """Subtle full-bleed abstract dot-contour & stipple background layer behind card content."""
    pitch = 16
    cols = width // pitch
    rows = height // pitch
    col_div = max(1, cols - 1)
    row_div = max(1, rows - 1)
    nxs = [c / col_div for c in range(cols)]
    inv_pitch = 1.0 / pitch
    buckets: dict[tuple[str, str, str], list[tuple[int, int]]] = {}
    for r in range(rows):
        ny = r / row_div
        ny_38 = ny * 3.8
        ny_74 = ny * 7.4
        ny_18_sq = (ny - 0.18) ** 2 * 18.0
        ny_14_sq = (ny - 0.14) ** 2
        ny_88_sq = (ny - 0.88) ** 2
        for c in range(cols):
            nx = nxs[c]
            # Soft multi-frequency topographic contour ribbons + radial fade from corners
            field = (
                0.50 * math.sin(nx * 6.4 + ny_38)
                + 0.32 * math.cos(nx * 11.2 - ny_74)
                + 0.18 * math.sin((nx - 0.82) ** 2 * 18.0 + ny_18_sq)
            )
            # Emphasize gentle contour bands (like thin iso-lines in dots)
            band = math.exp(-((abs(field) - 0.35) ** 2) / 0.018)
            corner_boost = max(
                math.exp(-((nx - 0.92) ** 2 + ny_14_sq) / 0.11),
                math.exp(-((nx - 0.10) ** 2 + ny_88_sq) / 0.10),
            )
            intensity = min(1.0, 0.55 * band + 0.65 * corner_boost)
            if intensity < 0.22:
                continue
            rad = 0.85 + 1.45 * intensity
            sw_px = round(rad * 4.0) / 2.0
            sw = _fmt_num(sw_px * inv_pitch, 3)
            if intensity > 0.88:
                fill, op = "#FFD60A", "0.22"
            elif intensity > 0.55:
                fill, op = "#F2F2F0", f"{0.06 + 0.10 * intensity:.2f}"
            else:
                fill, op = "#70706E", f"{0.05 + 0.08 * intensity:.2f}"
            buckets.setdefault((fill, op, sw), []).append((c, r))
    vb_w = _fmt_num(width * inv_pitch, 4)
    vb_h = _fmt_num(height * inv_pitch, 4)
    return (
        f'<svg class="bg-dots" width="{width}" height="{height}" viewBox="-0.5 -0.5 {vb_w} {vb_h}" '
        f'preserveAspectRatio="xMidYMid slice" fill="none" stroke-linecap="round" '
        f'xmlns="http://www.w3.org/2000/svg">{_dots_to_paths(buckets, grid_units=True)}</svg>'
    )


@functools.lru_cache(maxsize=64)
def halftone_wave_svg(width: int = 320, height: int = 120, *, accent: str = "#FFD60A") -> str:
    """Generate a subtle RAVEN-inspired dot-lattice topographic halftone accent."""
    pitch = 12
    cols = width // pitch
    rows = height // pitch
    col_div = max(1, cols - 1)
    row_div = max(1, rows - 1)
    inv_pitch = 1.0 / pitch
    k_acc = (accent, "", _fmt_num(5.2 * inv_pitch, 4))
    k_mid = ("#f2f2f0", "0.62", _fmt_num(4.2 * inv_pitch, 4))
    k_dim = ("#70706e", "0.55", _fmt_num(2.4 * inv_pitch, 4))
    buckets: dict[tuple[str, str, str], list[tuple[int, int]]] = {
        k_acc: [],
        k_mid: [],
        k_dim: [],
    }
    for r in range(rows):
        ny = r / row_div
        y_fade = 0.25 + 0.75 * ny
        for c in range(cols):
            nx = c / col_div
            wave = 0.5 + 0.5 * math.sin(nx * 5.2 + ny * 2.1) * math.cos(ny * 3.4 - nx * 1.6)
            val = wave * (1.0 - nx * 0.15) * y_fade
            if val < 0.24:
                continue
            if val > 0.82:
                buckets[k_acc].append((c, r))
            elif val > 0.56:
                buckets[k_mid].append((c, r))
            else:
                buckets[k_dim].append((c, r))
    vb_w = _fmt_num(width * inv_pitch, 4)
    vb_h = _fmt_num(height * inv_pitch, 4)
    return (
        f'<svg width="{width}" height="{height}" viewBox="-0.5 -0.5 {vb_w} {vb_h}" '
        f'fill="none" stroke-linecap="round" '
        f'xmlns="http://www.w3.org/2000/svg">{_dots_to_paths(buckets, grid_units=True)}</svg>'
    )


_BASE_CSS = """
:root {
  --bg: #0B0C0E;
  --plane: #141517;
  --lift: #1C1D20;
  --bright: #F2F2F0;
  --ink: #E7E5DF;
  --ink2: #A9A9A5;
  --dim: #70706E;
  --edge: #2B2C31;
  --act: #FFD60A;
  --alert: #DC143C;
  --mono: 'JetBrainsMono Nerd Font', 'JetBrains Mono', 'SF Mono', Menlo, monospace;
  --sans: 'Inter', -apple-system, BlinkMacSystemFont, 'SF Pro Display', 'Helvetica Neue', sans-serif;
}
* { box-sizing: border-box; margin: 0; padding: 0; }
html, body {
  background: var(--bg);
  color: var(--ink);
  font-family: var(--sans);
  -webkit-font-smoothing: antialiased;
  overflow: hidden;
}
.mono { font-family: var(--mono); font-variant-numeric: tabular-nums; }
.dot-svg { display: block; }
.board-dots {
  position: relative;
  overflow: hidden;
  background-color: var(--plane);
  background-image: radial-gradient(circle, rgba(242, 242, 240, 0.048) 1px, transparent 1.25px);
  background-size: 16px 16px;
}
.bg-dots {
  position: absolute;
  inset: 0;
  width: 100%;
  height: 100%;
  pointer-events: none;
  z-index: 0;
}
.fg-layer {
  position: relative;
  z-index: 1;
  display: flex;
  flex-direction: column;
  flex: 1;
  min-height: 0;
}
.rule {
  height: 3px;
  width: 100%;
  background: radial-gradient(circle, var(--dim) 0 1px, transparent 1.4px) 0 50% / 9px 3px repeat-x;
}
.rule-v {
  width: 3px;
  height: 100%;
  background: radial-gradient(circle, var(--dim) 0 1px, transparent 1.4px) 50% 0 / 3px 9px repeat-y;
}
.dot-strip {
  display: inline-flex;
  gap: 5px;
  align-items: center;
  vertical-align: middle;
}
.dot-strip i {
  display: block;
  width: 8px;
  height: 8px;
  border-radius: 50%;
}
.dot-strip i.on { background: var(--bright); }
.dot-strip i.on.act { background: var(--act); }
.dot-strip i.on.alert { background: var(--alert); }
.dot-strip i.ring { background: none; box-shadow: inset 0 0 0 1.4px var(--dim); }
.eyebrow {
  font-size: 13px;
  letter-spacing: 0.14em;
  text-transform: uppercase;
  color: var(--dim);
}
.watermark {
  font-size: 15px;
  letter-spacing: 0.05em;
  color: var(--ink2);
}
"""


def _esc(val: Any) -> str:
    return html.escape(str(val or ""))


def _render_scorecard_html(spec: dict[str, Any]) -> str:
    eyebrow = _esc(spec.get("eyebrow", "BENCHMARK SCORECARD"))
    title = _esc(spec.get("title", ""))
    subtitle = _esc(spec.get("subtitle", ""))
    hero_stat = str(spec.get("hero_stat", ""))
    hero_label = _esc(spec.get("hero_label", ""))
    watermark = _esc(spec.get("watermark", "@justinpbarnett"))
    footer_kicker = _esc(spec.get("footer_kicker", "KEY TAKEAWAY"))
    footer_text = _esc(spec.get("footer_text", ""))
    headers = [str(h) for h in spec.get("headers", [])]
    rows = spec.get("rows", [])

    hero_svg = dot_text_svg(hero_stat, pitch=8.5, radius=3.0, color="#FFD60A") if hero_stat else ""
    art_svg = _resolve_art_svg(spec, width=420, height=440)
    wave = halftone_wave_svg(260, 74)

    head_cells = "".join(
        f'<th class="mono {"num" if i > 0 else ""}">{_esc(h)}</th>' for i, h in enumerate(headers)
    )
    body_rows: list[str] = []
    for row in rows:
        cells = row.get("cells", [])
        highlight = row.get("highlight", "")  # "act" | "alert" | ""
        strip = row.get("strip")  # optional {"filled": 10, "total": 12, "tone": "act"}
        tds: list[str] = []
        for idx, val in enumerate(cells):
            extra = ""
            if idx == 0 and strip:
                extra = f' <span style="margin-left:12px">{dot_strip_html(int(strip["filled"]), int(strip["total"]), tone=str(strip.get("tone", "bright")))}</span>'
            cls = "mono num" if idx > 0 else "metric-name"
            if idx == len(cells) - 1 and highlight == "act":
                cls += " tone-act"
            elif idx == len(cells) - 1 and highlight == "alert":
                cls += " tone-alert"
            tds.append(f'<td class="{cls}">{_esc(val)}{extra}</td>')
        row_cls = "row-emph" if highlight else ""
        body_rows.append(f'<tr class="{row_cls}">{"".join(tds)}</tr>')

    return f"""<!doctype html>
<html lang="en">
<head><meta charset="utf-8" /><style>
{_BASE_CSS}
html, body {{ width: 1600px; height: 900px; }}
.frame {{
  width: 1600px; height: 900px; padding: 38px 46px; background: var(--bg);
  display: flex; flex-direction: column;
}}
.board {{
  flex: 1; background: var(--plane); border: 1px solid var(--edge);
  display: flex; flex-direction: column; position: relative;
}}
.header {{
  display: flex; justify-content: space-between; align-items: flex-end;
  padding: 32px 42px 26px 42px;
}}
.title {{ font-size: 38px; font-weight: 700; letter-spacing: -0.02em; color: var(--bright); margin: 10px 0 8px; }}
.subtitle {{ font-size: 19px; color: var(--ink2); }}
.hero-box {{
  display: flex; flex-direction: column; align-items: flex-end; gap: 10px;
  padding-left: 34px; border-left: 1px solid var(--edge);
}}
.hero-label {{ font-size: 12px; letter-spacing: 0.14em; text-transform: uppercase; color: var(--dim); }}
.table-wrap {{ flex: 1; padding: 24px 42px 20px 42px; display: flex; flex-direction: column; justify-content: center; }}
.body-split {{
  flex: 1; display: grid; grid-template-columns: 1fr 390px; min-height: 0;
}}
.art-pane {{
  border-left: 1px dotted var(--edge);
  background: #0E0F11;
  display: flex; flex-direction: column; align-items: center; justify-content: center;
  padding: 20px; gap: 12px;
}}
.art-caption {{ font-size: 11px; letter-spacing: 0.14em; text-transform: uppercase; color: var(--dim); }}
.art-svg {{ display: block; max-width: 100%; height: auto; }}
table {{ width: 100%; border-collapse: collapse; }}
th {{
  text-align: left; font-size: 13px; letter-spacing: 0.12em; text-transform: uppercase;
  color: var(--dim); padding: 0 12px 14px 12px;
  border-bottom: 1px solid var(--edge);
}}
th.num, td.num {{ text-align: right; }}
td {{
  padding: 17px 12px; font-size: 21px; color: var(--ink);
  border-bottom: 1px dotted #2B2C31;
}}
tr:last-child td {{ border-bottom: 0; }}
td.metric-name {{ font-weight: 500; color: var(--bright); }}
td.tone-act {{ color: var(--act); font-weight: 700; }}
td.tone-alert {{ color: var(--alert); font-weight: 700; }}
tr.row-emph {{ background: rgba(255, 255, 255, 0.018); }}
.footer {{
  background: var(--bg); padding: 18px 42px;
  display: flex; justify-content: space-between; align-items: center; gap: 24px;
}}
.footer-left {{ display: flex; align-items: center; gap: 18px; min-width: 0; }}
.kicker {{
  font-size: 12px; letter-spacing: 0.14em; text-transform: uppercase; color: var(--act);
  padding-right: 16px; border-right: 1px solid var(--edge); white-space: nowrap;
}}
.footer-text {{ font-size: 17px; color: var(--ink); }}
.footer-right {{ display: flex; align-items: center; gap: 22px; flex-shrink: 0; }}
.wave-box {{ opacity: 0.9; line-height: 0; }}
</style></head>
<body>
  <div class="frame">
    <div class="board">
      <div class="header">
        <div>
          <div class="eyebrow mono">{eyebrow}</div>
          <div class="title">{title}</div>
          <div class="subtitle">{subtitle}</div>
        </div>
        <div class="hero-box">
          {hero_svg}
          <div class="hero-label mono">{hero_label}</div>
        </div>
      </div>
      <div class="rule"></div>
      {
          f'<div class="body-split"><div class="table-wrap"><table><thead><tr>{head_cells}</tr></thead><tbody>{"".join(body_rows)}</tbody></table></div><div class="art-pane">{art_svg}<div class="art-caption mono">{_esc(spec.get("art_caption", ""))}</div></div></div>'
          if art_svg
          else f'<div class="table-wrap"><table><thead><tr>{head_cells}</tr></thead><tbody>{"".join(body_rows)}</tbody></table></div>'
      }
      <div class="rule"></div>
      <div class="footer">
        <div class="footer-left">
          <span class="kicker mono">{footer_kicker}</span>
          <span class="footer-text">{footer_text}</span>
        </div>
        <div class="footer-right">
          <div class="wave-box">{wave}</div>
          <div class="watermark mono">{watermark}</div>
        </div>
      </div>
    </div>
  </div>
</body></html>"""


def _render_deck_slide_html(
    slide: dict[str, Any],
    *,
    index: int,
    total: int,
    deck_eyebrow: str,
    watermark: str,
) -> str:
    kind = slide.get("kind", "step")
    eyebrow = _esc(slide.get("eyebrow", deck_eyebrow))
    title = _esc(slide.get("title", ""))
    subtitle = _esc(slide.get("subtitle", ""))
    hero_stat = str(slide.get("hero_stat", ""))
    hero_label = _esc(slide.get("hero_label", ""))
    bullets = [str(b) for b in slide.get("bullets", [])]
    bars = slide.get("bars", [])  # optional [{"label": "...", "value": "...", "filled": 8, "total": 10, "tone": "act"}]
    callout = _esc(slide.get("callout", ""))

    step_badge = dot_text_svg(f"{index:02d}/{total:02d}", pitch=6.0, radius=2.2, color="#FFD60A")
    progress = dot_strip_html(index, total, tone="act")
    hero_svg = dot_text_svg(hero_stat, pitch=14.5, radius=5.2, color="#FFD60A") if hero_stat else ""
    art_svg = _resolve_art_svg(slide, width=880, height=520)
    bg_svg = ambient_dot_backdrop_svg(980, 1820)
    top_wave = halftone_wave_svg(970, 150) if not art_svg else ""
    wave = halftone_wave_svg(320, 96)

    bullets_html = ""
    if bullets:
        items = "".join(
            f'<li><span class="step-idx mono">{i:02d}</span><span>{_esc(b)}</span></li>'
            for i, b in enumerate(bullets, start=1)
        )
        bullets_html = f'<ul class="bullets">{items}</ul>'

    bars_html = ""
    if bars:
        b_rows: list[str] = []
        for b in bars:
            b_rows.append(
                '<div class="bar-row">'
                f'<div class="bar-meta"><span class="bar-label">{_esc(b.get("label", ""))}</span>'
                f'<span class="bar-val mono">{_esc(b.get("value", ""))}</span></div>'
                f'{dot_strip_html(int(b.get("filled", 5)), int(b.get("total", 10)), tone=str(b.get("tone", "bright")))}'
                "</div>"
            )
        bars_html = f'<div class="bars">{"".join(b_rows)}</div>'

    callout_html = f'<div class="callout">{callout}</div>' if callout else ""
    slide_chart_svg = ""
    if slide.get("delta_chart"):
        slide_chart_svg = diverging_delta_chart_svg(slide["delta_chart"], width=860, row_height=74)
    elif slide.get("paired_bars"):
        slide_chart_svg = paired_dot_bars_svg(slide["paired_bars"], width=860)
    elif slide.get("scatter"):
        slide_chart_svg = pareto_scatter_svg(slide["scatter"], width=860, height=520)
    slide_chart_html = f'<div class="slide-chart">{slide_chart_svg}</div>' if slide_chart_svg else ""

    return f"""<!doctype html>
<html lang="en">
<head><meta charset="utf-8" /><style>
{_BASE_CSS}
html, body {{ width: 1080px; height: 1920px; }}
.frame {{
  width: 1080px; height: 1920px; padding: 52px; background: var(--bg);
  display: flex; flex-direction: column;
}}
.board {{
  flex: 1; background: var(--plane); border: 1px solid var(--edge);
  display: flex; flex-direction: column; justify-content: space-between;
}}
.top-bar {{
  padding: 40px 54px 32px;
  display: flex; justify-content: space-between; align-items: center;
}}
.main {{
  flex: 1; padding: 64px 54px; display: flex; flex-direction: column; justify-content: flex-start; gap: 44px;
}}
.top-wave {{
  padding: 20px 54px 0;
  opacity: 0.72;
  line-height: 0;
}}
.slide-art {{
  background: #0D0E10;
  border: 1px solid var(--edge);
  padding: 28px;
  display: flex;
  flex-direction: column;
  align-items: center;
  justify-content: center;
  gap: 14px;
}}
.art-svg {{ display: block; max-width: 100%; height: auto; }}
.art-caption {{ font-size: 14px; letter-spacing: 0.14em; text-transform: uppercase; color: var(--dim); }}
.cover-title {{ font-size: 78px; font-weight: 700; line-height: 1.06; letter-spacing: -0.025em; color: var(--bright); }}
.step-title {{ font-size: 60px; font-weight: 700; line-height: 1.1; letter-spacing: -0.02em; color: var(--bright); }}
.subtitle {{ font-size: 34px; line-height: 1.42; color: var(--ink2); }}
.hero-wrap {{
  padding: 36px 40px; background: var(--bg); border: 1px solid var(--edge);
  display: flex; flex-direction: column; gap: 18px;
}}
.hero-label {{ font-size: 18px; letter-spacing: 0.14em; text-transform: uppercase; color: var(--dim); }}
.bullets {{ list-style: none; display: flex; flex-direction: column; gap: 28px; }}
.bullets li {{
  display: grid; grid-template-columns: 58px 1fr; align-items: baseline;
  font-size: 32px; line-height: 1.42; color: var(--ink);
}}
.step-idx {{ font-size: 22px; color: var(--act); font-weight: 700; }}
.bars {{ display: flex; flex-direction: column; gap: 26px; padding: 32px 36px; background: var(--bg); border: 1px solid var(--edge); }}
.bar-row {{ display: flex; flex-direction: column; gap: 12px; }}
.bar-meta {{ display: flex; justify-content: space-between; align-items: baseline; font-size: 26px; }}
.bar-label {{ color: var(--bright); font-weight: 500; }}
.bar-val {{ color: var(--act); font-weight: 700; }}
.bars .dot-strip {{ gap: 10px; }}
.bars .dot-strip i {{ width: 16px; height: 16px; }}
.slide-chart {{
  background: var(--bg); border: 1px solid var(--edge); padding: 28px;
}}
.chart-svg {{ display: block; width: 100%; height: auto; }}
.callout {{
  padding: 28px 34px; background: var(--lift); border-left: 3px solid var(--act);
  font-size: 28px; line-height: 1.4; color: var(--bright);
}}
.footer {{
  background: var(--bg); padding: 30px 54px;
  display: flex; justify-content: space-between; align-items: center;
}}
.swipe {{ font-size: 18px; letter-spacing: 0.12em; text-transform: uppercase; color: var(--dim); }}
</style></head>
<body>
  <div class="frame">
    <div class="board board-dots">
      {bg_svg}
      <div class="fg-layer" style="justify-content:space-between">
      <div>
        <div class="top-bar">
          <div>
            <div class="eyebrow mono" style="margin-bottom:12px">{eyebrow}</div>
            {progress}
          </div>
          <div>{step_badge}</div>
        </div>
        <div class="rule"></div>
        {f'<div class="top-wave">{top_wave}</div>' if top_wave else ""}
      </div>

      <div class="main">
        {f'<div class="slide-art">{art_svg}<div class="art-caption mono">{_esc(slide.get("art_caption", ""))}</div></div>' if art_svg else ""}
        <div class="{"cover-title" if kind == "cover" else "step-title"}">{title}</div>
        {f'<div class="subtitle">{subtitle}</div>' if subtitle else ""}
        {f'<div class="hero-wrap">{hero_svg}<div class="hero-label mono">{hero_label}</div></div>' if hero_svg else ""}
        {bullets_html}
        {bars_html}
        {slide_chart_html}
        {callout_html}
      </div>

      <div>
        <div class="rule"></div>
        <div class="footer">
          <div class="swipe mono">{"SWIPE ->" if index < total else "END OF DECK"}</div>
          <div>{wave}</div>
          <div class="watermark mono" style="font-size:20px">{watermark}</div>
        </div>
      </div>
      </div>
    </div>
  </div>
</body></html>"""


def diverging_delta_chart_svg(
    items: list[dict[str, Any]],
    *,
    width: int = 860,
    row_height: int = 62,
) -> str:
    """Render a zero-centered diverging dot-matrix delta chart (+ right yellow, - left crimson)."""
    if not items:
        return ""
    label_w = 240
    val_w = 155
    plot_x0 = label_w
    plot_w = max(220, width - label_w - val_w)
    mid_x = plot_x0 + plot_w / 2.0
    max_abs = max(max(abs(float(it.get("pct", 0.0))) for it in items), 1.0)
    top_pad = 28
    h = top_pad + len(items) * row_height + 16
    half_dots = 14
    dot_step = (plot_w / 2.0 - 14) / half_dots
    r_on = max(2.8, min(4.2, dot_step * 0.36))
    sw_on = _fmt_num(r_on * 2.0, 2)

    parts: list[str] = [
        f'<line x1="{mid_x:.1f}" y1="10" x2="{mid_x:.1f}" y2="{h - 8}" '
        'stroke="#70706E" stroke-width="1.4" stroke-dasharray="2 6"/>',
        f'<text x="{mid_x:.1f}" y="16" text-anchor="middle" fill="#70706E" '
        'font-family="JetBrainsMono Nerd Font, JetBrains Mono, monospace" font-size="11" letter-spacing="1.5">0%</text>',
    ]
    dot_buckets: dict[tuple[str, str, str], list[tuple[int, int]]] = {}

    for idx, it in enumerate(items):
        cy = top_pad + idx * row_height + row_height * 0.5
        cy10 = round(cy * 10)
        label = _esc(it.get("label", ""))
        val_txt = _esc(it.get("value", ""))
        pct = float(it.get("pct", 0.0))
        good = bool(it.get("good", pct >= 0))
        color = "#FFD60A" if good else "#DC143C"
        n_dots = max(1, round((abs(pct) / max_abs) * half_dots)) if pct != 0 else 0

        # Row dotted baseline guide
        if idx > 0:
            gy = top_pad + idx * row_height
            parts.append(
                f'<line x1="0" y1="{gy:.1f}" x2="{width}" y2="{gy:.1f}" '
                'stroke="#232428" stroke-width="1" stroke-dasharray="2 6"/>'
            )

        # Left label
        parts.append(
            f'<text x="0" y="{cy + 6:.1f}" fill="#F2F2F0" '
            'font-family="Inter, -apple-system, sans-serif" font-size="19" font-weight="500">'
            f"{label}</text>"
        )

        # Background dim dot tracks on both sides
        for side in (-1, 1):
            for step in range(1, half_dots + 1):
                cx10 = round((mid_x + side * step * dot_step) * 10)
                is_active = (side > 0 and pct > 0 and step <= n_dots) or (
                    side < 0 and pct < 0 and step <= n_dots
                )
                key = (color, "", sw_on) if is_active else ("#2A2B2F", "", "2.8")
                dot_buckets.setdefault(key, []).append((cx10, cy10))

        # Right numeric delta
        parts.append(
            f'<text x="{width}" y="{cy + 6:.1f}" text-anchor="end" fill="{color}" '
            'font-family="JetBrainsMono Nerd Font, JetBrains Mono, monospace" font-size="18" font-weight="700">'
            f"{val_txt}</text>"
        )

    parts.append(f'<g fill="none" stroke-linecap="round">{_dots_to_paths(dot_buckets)}</g>')
    return (
        f'<svg class="chart-svg" width="{width}" height="{h}" viewBox="0 0 {width} {h}" '
        f'xmlns="http://www.w3.org/2000/svg">{"".join(parts)}</svg>'
    )


def paired_dot_bars_svg(
    spec: dict[str, Any],
    *,
    width: int = 860,
) -> str:
    """Render side-by-side paired dot-matrix bar comparisons (Series A vs Series B)."""
    groups = spec.get("groups", [])
    if not groups:
        return ""
    series_a = _esc(spec.get("series_a", "Baseline"))
    series_b = _esc(spec.get("series_b", "Candidate"))
    row_h = 84
    top_pad = 40
    label_w = 215
    val_w = 135
    bar_x0 = label_w
    bar_w = max(240, width - label_w - val_w)
    total_dots = 24
    dot_step = bar_w / total_dots
    h = top_pad + len(groups) * row_h + 10

    parts: list[str] = [
        # Legend
        '<circle cx="6" cy="14" r="4.5" fill="#FFD60A"/>',
        f'<text x="18" y="19" fill="#E7E5DF" font-family="JetBrainsMono Nerd Font, JetBrains Mono, monospace" font-size="13">{series_a}</text>',
        '<circle cx="290" cy="14" r="4.5" fill="#A9A9A5"/>',
        f'<text x="302" y="19" fill="#A9A9A5" font-family="JetBrainsMono Nerd Font, JetBrains Mono, monospace" font-size="13">{series_b}</text>',
    ]
    dot_buckets: dict[tuple[str, str, str], list[tuple[int, int]]] = {}
    cx10s = [round((bar_x0 + (d + 0.5) * dot_step) * 10) for d in range(total_dots)]

    for idx, g in enumerate(groups):
        y0 = top_pad + idx * row_h
        if idx > 0:
            parts.append(
                f'<line x1="0" y1="{y0:.1f}" x2="{width}" y2="{y0:.1f}" '
                'stroke="#232428" stroke-width="1" stroke-dasharray="2 6"/>'
            )
        label = _esc(g.get("label", ""))
        a_val = float(g.get("a_val", 0))
        b_val = float(g.get("b_val", 0))
        max_v = float(g.get("max", max(a_val, b_val, 1.0)))
        a_txt = _esc(g.get("a_text", str(a_val)))
        b_txt = _esc(g.get("b_text", str(b_val)))
        b_tone = "#DC143C" if g.get("b_alert") else "#A9A9A5"

        parts.append(
            f'<text x="0" y="{y0 + 48:.1f}" fill="#F2F2F0" '
            'font-family="Inter, -apple-system, sans-serif" font-size="19" font-weight="500">'
            f"{label}</text>"
        )

        for row_idx, (val, txt, col) in enumerate(((a_val, a_txt, "#FFD60A"), (b_val, b_txt, b_tone))):
            cy = y0 + (28 if row_idx == 0 else 56)
            cy10 = round(cy * 10)
            filled = max(1, round((val / max(max_v, 1e-6)) * total_dots)) if val > 0 else 0
            for d in range(total_dots):
                key = (col, "", "7.6") if d < filled else ("#2A2B2F", "", "2.8")
                dot_buckets.setdefault(key, []).append((cx10s[d], cy10))
            parts.append(
                f'<text x="{width}" y="{cy + 5:.1f}" text-anchor="end" fill="{col}" '
                'font-family="JetBrainsMono Nerd Font, JetBrains Mono, monospace" font-size="16" font-weight="700">'
                f"{txt}</text>"
            )

    parts.append(f'<g fill="none" stroke-linecap="round">{_dots_to_paths(dot_buckets)}</g>')
    return (
        f'<svg class="chart-svg" width="{width}" height="{h}" viewBox="0 0 {width} {h}" '
        f'xmlns="http://www.w3.org/2000/svg">{"".join(parts)}</svg>'
    )


def pareto_scatter_svg(
    spec: dict[str, Any],
    *,
    width: int = 860,
    height: int = 440,
) -> str:
    """Render a 2D dot-lattice scatter / Pareto frontier chart."""
    points = spec.get("points", [])
    if not points:
        return ""
    pad_l, pad_r, pad_t, pad_b = 76, 48, 34, 62
    pw = width - pad_l - pad_r
    ph = height - pad_t - pad_b
    x_min = float(spec.get("x_min", 0.0))
    x_max = float(spec.get("x_max", 100.0))
    y_min = float(spec.get("y_min", 0.0))
    y_max = float(spec.get("y_max", 100.0))
    x_label = _esc(spec.get("x_label", "X"))
    y_label = _esc(spec.get("y_label", "Y"))

    def px(x: float) -> float:
        return pad_l + ((x - x_min) / max(1e-6, x_max - x_min)) * pw

    def py(y: float) -> float:
        return pad_t + ph - ((y - y_min) / max(1e-6, y_max - y_min)) * ph

    # Dot-lattice coordinate grid collapsed into 13 dashed horizontal lines (1 path element)
    grid_cols, grid_rows = 24, 12
    col_step = pw / grid_cols
    grid_runs = "".join(
        f"M{pad_l} {_fmt_num(pad_t + (gy / grid_rows) * ph, 1)}h{_fmt_num(pw + 0.01, 2)}"
        for gy in range(grid_rows + 1)
    )
    parts: list[str] = [
        f'<path fill="none" stroke="#2A2B2F" stroke-width="2.4" stroke-linecap="round" '
        f'stroke-dasharray="0 {_fmt_num(col_step, 4)}" d="{grid_runs}"/>'
    ]

    # Crisp dotted axes
    parts.append(
        f'<line x1="{pad_l}" y1="{pad_t + ph}" x2="{pad_l + pw}" y2="{pad_t + ph}" '
        'stroke="#70706E" stroke-width="1.4" stroke-dasharray="3 5"/>'
    )
    parts.append(
        f'<line x1="{pad_l}" y1="{pad_t}" x2="{pad_l}" y2="{pad_t + ph}" '
        'stroke="#70706E" stroke-width="1.4" stroke-dasharray="3 5"/>'
    )

    # Axis ticks (min, mid, max)
    for frac in (0.0, 0.5, 1.0):
        xv = x_min + frac * (x_max - x_min)
        yv = y_min + frac * (y_max - y_min)
        parts.append(
            f'<text x="{px(xv):.1f}" y="{pad_t + ph + 24}" text-anchor="middle" fill="#70706E" '
            f'font-family="JetBrainsMono Nerd Font, JetBrains Mono, monospace" font-size="12">{xv:g}</text>'
        )
        parts.append(
            f'<text x="{pad_l - 14}" y="{py(yv) + 4:.1f}" text-anchor="end" fill="#70706E" '
            f'font-family="JetBrainsMono Nerd Font, JetBrains Mono, monospace" font-size="12">{yv:g}</text>'
        )

    # Axis titles
    parts.append(
        f'<text x="{pad_l + pw / 2:.1f}" y="{height - 10}" text-anchor="middle" fill="#A9A9A5" '
        'font-family="JetBrainsMono Nerd Font, JetBrains Mono, monospace" font-size="12" letter-spacing="1.8">'
        f"{x_label}</text>"
    )
    parts.append(
        f'<text x="18" y="{pad_t + ph / 2:.1f}" text-anchor="middle" fill="#A9A9A5" '
        f'transform="rotate(-90 18 {pad_t + ph / 2:.1f})" '
        'font-family="JetBrainsMono Nerd Font, JetBrains Mono, monospace" font-size="12" letter-spacing="1.8">'
        f"{y_label}</text>"
    )

    # Optional arrow vector from baseline -> candidate
    arrow = spec.get("arrow")
    if isinstance(arrow, dict):
        x1, y1 = px(float(arrow["x1"])), py(float(arrow["y1"]))
        x2, y2 = px(float(arrow["x2"])), py(float(arrow["y2"]))
        parts.append(
            f'<line x1="{x1:.1f}" y1="{y1:.1f}" x2="{x2:.1f}" y2="{y2:.1f}" '
            'stroke="#FFD60A" stroke-width="2" stroke-dasharray="4 5" opacity="0.8"/>'
        )

    # Points
    for pt in points:
        cx = px(float(pt["x"]))
        cy = py(float(pt["y"]))
        tone = str(pt.get("tone", "bright"))
        col = {"act": "#FFD60A", "alert": "#DC143C", "dim": "#70706E"}.get(tone, "#F2F2F0")
        dx = float(pt.get("dx", 14))
        dy = float(pt.get("dy", -12))
        anchor = str(pt.get("anchor", "start"))
        if tone in ("act", "alert"):
            parts.append(
                f'<circle cx="{cx:.1f}" cy="{cy:.1f}" r="14" fill="none" stroke="{col}" stroke-width="1.5" stroke-dasharray="2 3" opacity="0.85"/>'
            )
        parts.append(f'<circle cx="{cx:.1f}" cy="{cy:.1f}" r="6.5" fill="{col}"/>')
        parts.append(
            f'<text x="{cx + dx:.1f}" y="{cy + dy:.1f}" text-anchor="{anchor}" fill="{col}" '
            'font-family="JetBrainsMono Nerd Font, JetBrains Mono, monospace" font-size="15" font-weight="700">'
            f"{_esc(pt.get('label', ''))}</text>"
        )
        sub = pt.get("sub")
        if sub:
            parts.append(
                f'<text x="{cx + dx:.1f}" y="{cy + dy + 18:.1f}" text-anchor="{anchor}" fill="#A9A9A5" '
                'font-family="JetBrainsMono Nerd Font, JetBrains Mono, monospace" font-size="12">'
                f"{_esc(sub)}</text>"
            )

    return (
        f'<svg class="chart-svg" width="{width}" height="{height}" viewBox="0 0 {width} {height}" '
        f'xmlns="http://www.w3.org/2000/svg">{"".join(parts)}</svg>'
    )


def _render_charts_html(spec: dict[str, Any]) -> str:
    """Visual-first 16:9 board: dot-matrix charts + high-res ASCII halftone art + dot hero KPI."""
    eyebrow = _esc(spec.get("eyebrow", "DATA VISUALIZATION"))
    title = _esc(spec.get("title", ""))
    subtitle = _esc(spec.get("subtitle", ""))
    hero_stat = str(spec.get("hero_stat", ""))
    hero_label = _esc(spec.get("hero_label", ""))
    watermark = _esc(spec.get("watermark", "@justinpbarnett"))
    footer_kicker = _esc(spec.get("footer_kicker", "SIGNAL"))
    footer_text = _esc(spec.get("footer_text", ""))

    hero_svg = dot_text_svg(hero_stat, pitch=8.5, radius=3.0, color="#FFD60A") if hero_stat else ""
    art_svg = _resolve_art_svg(spec, width=420, height=440)
    bg_svg = ambient_dot_backdrop_svg(1500, 820)
    wave = halftone_wave_svg(240, 66)

    chart_width = 960 if art_svg else 1380
    chart_svg = ""
    chart_title = _esc(spec.get("chart_title", ""))
    if spec.get("delta_chart"):
        chart_svg = diverging_delta_chart_svg(spec["delta_chart"], width=chart_width, row_height=64)
    elif spec.get("paired_bars"):
        chart_svg = paired_dot_bars_svg(spec["paired_bars"], width=chart_width)
    elif spec.get("scatter"):
        chart_svg = pareto_scatter_svg(spec["scatter"], width=chart_width, height=450)

    body_inner = (
        f'<div class="body-split">'
        f'<div class="chart-pane">{f"<div class=chart-label>{chart_title}</div>" if chart_title else ""}{chart_svg}</div>'
        f'<div class="art-pane">{art_svg}<div class="art-caption mono">{_esc(spec.get("art_caption", ""))}</div></div>'
        f"</div>"
        if art_svg
        else f'<div class="chart-pane">{f"<div class=chart-label>{chart_title}</div>" if chart_title else ""}{chart_svg}</div>'
    )

    return f"""<!doctype html>
<html lang="en">
<head><meta charset="utf-8" /><style>
{_BASE_CSS}
html, body {{ width: 1600px; height: 900px; }}
.frame {{
  width: 1600px; height: 900px; padding: 38px 46px; background: var(--bg);
  display: flex; flex-direction: column;
}}
.board {{
  flex: 1; background: var(--plane); border: 1px solid var(--edge);
  display: flex; flex-direction: column;
}}
.header {{
  display: flex; justify-content: space-between; align-items: flex-end;
  padding: 30px 42px 24px 42px;
}}
.title {{ font-size: 38px; font-weight: 700; letter-spacing: -0.02em; color: var(--bright); margin: 8px 0 6px; }}
.subtitle {{ font-size: 18px; color: var(--ink2); }}
.hero-box {{
  display: flex; flex-direction: column; align-items: flex-end; gap: 10px;
  padding-left: 34px; border-left: 1px solid var(--edge);
}}
.hero-label {{ font-size: 12px; letter-spacing: 0.14em; text-transform: uppercase; color: var(--dim); }}
.body-split {{ flex: 1; display: grid; grid-template-columns: 1fr 410px; min-height: 0; }}
.chart-pane {{
  flex: 1; padding: 26px 42px; display: flex; flex-direction: column; justify-content: center; gap: 16px;
}}
.chart-label {{
  font-family: var(--mono); font-size: 12px; letter-spacing: 0.14em; text-transform: uppercase; color: var(--dim);
}}
.chart-svg {{ display: block; width: 100%; height: auto; }}
.art-pane {{
  border-left: 1px dotted var(--edge); background: #0E0F11;
  display: flex; flex-direction: column; align-items: center; justify-content: center;
  padding: 20px; gap: 14px;
}}
.art-svg {{ display: block; max-width: 100%; height: auto; }}
.art-caption {{ font-size: 11px; letter-spacing: 0.14em; text-transform: uppercase; color: var(--dim); }}
.footer {{
  background: var(--bg); padding: 16px 42px;
  display: flex; justify-content: space-between; align-items: center; gap: 24px;
}}
.footer-left {{ display: flex; align-items: center; gap: 18px; }}
.kicker {{
  font-size: 12px; letter-spacing: 0.14em; text-transform: uppercase; color: var(--act);
  padding-right: 16px; border-right: 1px solid var(--edge); white-space: nowrap;
}}
.footer-text {{ font-size: 17px; color: var(--ink); }}
.footer-right {{ display: flex; align-items: center; gap: 20px; }}
</style></head>
<body>
  <div class="frame">
    <div class="board board-dots">
      {bg_svg}
      <div class="fg-layer">
      <div class="header">
        <div>
          <div class="eyebrow mono">{eyebrow}</div>
          <div class="title">{title}</div>
          <div class="subtitle">{subtitle}</div>
        </div>
        <div class="hero-box">
          {hero_svg}
          <div class="hero-label mono">{hero_label}</div>
        </div>
      </div>
      <div class="rule"></div>
      {body_inner}
      <div class="rule"></div>
      <div class="footer">
        <div class="footer-left">
          <span class="kicker mono">{footer_kicker}</span>
          <span class="footer-text">{footer_text}</span>
        </div>
        <div class="footer-right">
          <div>{wave}</div>
          <div class="watermark mono">{watermark}</div>
        </div>
      </div>
      </div>
    </div>
  </div>
</body></html>"""


def _terminate_process_group(
    proc: subprocess.Popen[bytes], *, timeout: float = 2.0, force: bool = False
) -> None:
    """Terminate a Chrome subprocess and its entire process group cleanly."""
    if proc.poll() is None:
        first_sig = signal.SIGKILL if force else signal.SIGTERM
        try:
            if hasattr(os, "killpg"):
                os.killpg(proc.pid, first_sig)
            elif force:
                proc.kill()
            else:
                proc.terminate()
        except (ProcessLookupError, PermissionError):
            pass
        try:
            proc.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            try:
                if hasattr(os, "killpg"):
                    os.killpg(proc.pid, signal.SIGKILL)
                else:
                    proc.kill()
            except (ProcessLookupError, PermissionError):
                pass
            try:
                proc.wait(timeout=timeout)
            except subprocess.TimeoutExpired:
                pass
    # Ensure any remaining helper processes in the process group are also terminated.
    if hasattr(os, "killpg"):
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except (ProcessLookupError, PermissionError):
            pass


def _rmtree_reliable(path: Path) -> None:
    """Remove a temp directory reliably even if a departing Chrome helper briefly writes to it."""
    for attempt in range(5):
        if not path.exists():
            return
        try:
            shutil.rmtree(path)
            return
        except OSError:
            if attempt == 4:
                shutil.rmtree(path, ignore_errors=True)
                return
            time.sleep(0.02)


def _http_get_json(host: str, port: int, path: str, *, timeout: float = 5.0) -> Any:
    """Minimal stdlib HTTP/1.1 GET returning parsed JSON (avoids urllib.request import cost)."""
    with socket.create_connection((host, port), timeout=timeout) as sock:
        sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        req = f"GET {path} HTTP/1.1\r\nHost: {host}:{port}\r\nConnection: close\r\n\r\n"
        sock.sendall(req.encode("ascii"))
        buf = bytearray()
        while b"\r\n\r\n" not in buf:
            chunk = sock.recv(4096)
            if not chunk:
                break
            buf.extend(chunk)
        sep = buf.find(b"\r\n\r\n")
        if sep < 0:
            raise ConnectionError("Incomplete HTTP response from Chrome DevTools")
        headers = bytes(buf[:sep]).decode("ascii", errors="ignore")
        body = bytearray(buf[sep + 4 :])
        content_len: int | None = None
        for line in headers.splitlines()[1:]:
            if line.lower().startswith("content-length:"):
                content_len = int(line.split(":", 1)[1].strip())
                break
        if content_len is not None:
            while len(body) < content_len:
                chunk = sock.recv(min(65536, content_len - len(body)))
                if not chunk:
                    break
                body.extend(chunk)
        else:
            while True:
                chunk = sock.recv(65536)
                if not chunk:
                    break
                body.extend(chunk)
    return json.loads(bytes(body).decode("utf-8"))


class _CDPWebSocket:
    """Minimal RFC 6455 stdlib WebSocket client for localhost Chrome DevTools Protocol."""

    def __init__(self, ws_url: str, *, timeout: float = 30.0) -> None:
        match = re.match(r"ws://([^:/]+):(\d+)(/.*)", ws_url)
        if not match:
            raise ValueError(f"Invalid CDP WebSocket URL: {ws_url}")
        host, port, path = match.group(1), int(match.group(2)), match.group(3)
        self._sock = socket.create_connection((host, port), timeout=timeout)
        self._sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        self._buf = bytearray()
        self._next_id = 0
        key = base64.b64encode(os.urandom(16)).decode("ascii")
        handshake = (
            f"GET {path} HTTP/1.1\r\n"
            f"Host: {host}:{port}\r\n"
            "Upgrade: websocket\r\n"
            "Connection: Upgrade\r\n"
            f"Sec-WebSocket-Key: {key}\r\n"
            "Sec-WebSocket-Version: 13\r\n\r\n"
        )
        self._sock.sendall(handshake.encode("ascii"))
        while b"\r\n\r\n" not in self._buf:
            chunk = self._sock.recv(4096)
            if not chunk:
                self.close()
                raise ConnectionError("CDP WebSocket handshake closed unexpectedly")
            self._buf.extend(chunk)
        sep = self._buf.index(b"\r\n\r\n") + 4
        header = bytes(self._buf[:sep]).decode("ascii", errors="ignore")
        del self._buf[:sep]
        if " 101 " not in header.splitlines()[0]:
            self.close()
            raise ConnectionError(f"CDP WebSocket upgrade failed: {header.splitlines()[0]}")

    def _read_exact(self, n: int) -> bytes:
        while len(self._buf) < n:
            chunk = self._sock.recv(65536)
            if not chunk:
                raise EOFError("CDP WebSocket closed")
            self._buf.extend(chunk)
        out = bytes(self._buf[:n])
        del self._buf[:n]
        return out

    def _send_frame(self, opcode: int, payload: bytes) -> None:
        mask = os.urandom(4)
        length = len(payload)
        header = bytearray([0x80 | opcode])
        if length < 126:
            header.append(0x80 | length)
        elif length < 65536:
            header.append(0x80 | 126)
            header.extend(struct.pack("!H", length))
        else:
            header.append(0x80 | 127)
            header.extend(struct.pack("!Q", length))
        header.extend(mask)
        masked = bytes(b ^ mask[i & 3] for i, b in enumerate(payload))
        self._sock.sendall(bytes(header) + masked)

    def send_command(self, method: str, params: dict[str, Any] | None = None) -> int:
        self._next_id += 1
        cid = self._next_id
        msg: dict[str, Any] = {"id": cid, "method": method}
        if params:
            msg["params"] = params
        self._send_frame(0x1, json.dumps(msg, separators=(",", ":")).encode("utf-8"))
        return cid

    def recv_message(self) -> dict[str, Any]:
        fragments: list[bytes] = []
        while True:
            b0, b1 = self._read_exact(2)
            fin = (b0 & 0x80) != 0
            op = b0 & 0x0F
            masked = (b1 & 0x80) != 0
            length = b1 & 0x7F
            if length == 126:
                length = struct.unpack("!H", self._read_exact(2))[0]
            elif length == 127:
                length = struct.unpack("!Q", self._read_exact(8))[0]
            mask_key = self._read_exact(4) if masked else b""
            data = self._read_exact(length)
            if masked:
                data = bytes(b ^ mask_key[i & 3] for i, b in enumerate(data))
            if op == 0x9:  # Ping -> Pong
                self._send_frame(0xA, data)
                continue
            if op == 0xA:  # Pong
                continue
            if op == 0x8:  # Close
                raise EOFError("CDP WebSocket closed by browser")
            if op in (0x1, 0x0):
                fragments.append(data)
                if fin:
                    return json.loads(b"".join(fragments).decode("utf-8"))

    def call(self, method: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
        cid = self.send_command(method, params)
        while True:
            msg = self.recv_message()
            if msg.get("id") == cid:
                if "error" in msg:
                    raise RuntimeError(f"CDP {method} failed: {msg['error']}")
                return msg.get("result", {})

    def wait_navigate_and_load(self, nav_cid: int) -> None:
        nav_done = False
        loaded = False
        while not (nav_done and loaded):
            msg = self.recv_message()
            if msg.get("id") == nav_cid:
                if "error" in msg:
                    raise RuntimeError(f"CDP Page.navigate failed: {msg['error']}")
                nav_done = True
            elif msg.get("method") == "Page.loadEventFired":
                loaded = True

    def close(self) -> None:
        try:
            self._sock.close()
        except OSError:
            pass


def _wait_for_devtools_endpoint(proc: subprocess.Popen[bytes], *, timeout: float = 15.0) -> tuple[str, int]:
    """Read Chrome stderr until DevTools reports its localhost WebSocket port."""
    assert proc.stderr is not None
    fd = proc.stderr.fileno()
    deadline = time.monotonic() + timeout
    buf = b""
    while True:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise TimeoutError("Timed out waiting for headless Chrome DevTools endpoint")
        ready, _, _ = select.select([fd], [], [], min(remaining, 0.2))
        if not ready:
            if proc.poll() is not None:
                raise RuntimeError(f"Headless Chrome exited early with code {proc.returncode}")
            continue
        chunk = os.read(fd, 4096)
        if not chunk:
            raise RuntimeError("Headless Chrome closed stderr before DevTools was ready")
        buf += chunk
        match = _WS_URL_RE.search(buf.decode("utf-8", errors="ignore"))
        if match:
            url = match.group(1)
            hp = re.match(r"ws://([^:/]+):(\d+)/", url)
            assert hp is not None
            return hp.group(1), int(hp.group(2))


def _launch_cdp_chrome(chrome: str, user_data_dir: Path, *, width: int, height: int) -> subprocess.Popen[bytes]:
    cmd = [
        chrome,
        *_CHROME_COMMON_FLAGS,
        "--remote-debugging-port=0",
        f"--window-size={width},{height}",
        f"--user-data-dir={user_data_dir}",
        "about:blank",
    ]
    return subprocess.Popen(
        cmd,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.PIPE,
        start_new_session=True,
    )


def _get_initial_page_ws(host: str, port: int, *, timeout: float = 5.0) -> str:
    deadline = time.monotonic() + timeout
    while True:
        try:
            targets = _http_get_json(host, port, "/json/list", timeout=2.0)
            for target in targets:
                if target.get("type") == "page" and target.get("webSocketDebuggerUrl"):
                    return str(target["webSocketDebuggerUrl"])
        except (OSError, ValueError, KeyError):
            pass
        if time.monotonic() >= deadline:
            raise TimeoutError("Timed out waiting for headless Chrome page target")
        time.sleep(0.005)


def _screenshot_html(chrome: str, html_content: str, out_png: Path, *, width: int, height: int) -> None:
    out_png.parent.mkdir(parents=True, exist_ok=True)
    tmp_root = Path(tempfile.mkdtemp(prefix="render_card_one_"))
    try:
        tmp_path = tmp_root / "card.html"
        user_data_dir = tmp_root / "profile"
        tmp_path.write_text(html_content, encoding="utf-8")
        cmd = [
            chrome,
            *_CHROME_COMMON_FLAGS,
            f"--window-size={width},{height}",
            f"--user-data-dir={user_data_dir}",
            f"--screenshot={out_png}",
            tmp_path.as_uri(),
        ]
        proc = subprocess.Popen(
            cmd,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
        )
        try:
            rc = proc.wait(timeout=60)
            if rc != 0:
                raise subprocess.CalledProcessError(rc, cmd)
        finally:
            _terminate_process_group(proc)
    finally:
        _rmtree_reliable(tmp_root)


def _render_deck_with_pool(
    chrome: str,
    slides: list[dict[str, Any]],
    out_dir: Path,
    *,
    stem: str,
    deck_eyebrow: str,
    watermark: str,
    width: int = 1080,
    height: int = 1920,
) -> list[Path]:
    """Render a multi-slide deck using a concurrent pool of reusable headless Chrome browsers."""
    total = len(slides)
    out_paths = [out_dir / f"{stem}-{idx:02d}.png" for idx in range(1, total + 1)]
    n_workers = min(total, _DEFAULT_POOL_SIZE)

    tmp_root = Path(tempfile.mkdtemp(prefix="render_card_deck_"))
    try:
        # Launch Chrome workers first so browser boot overlaps with Python HTML/SVG generation.
        worker_specs: list[tuple[subprocess.Popen[bytes], Path]] = []
        for i in range(n_workers):
            profile_dir = tmp_root / f"profile_{i}"
            proc = _launch_cdp_chrome(chrome, profile_dir, width=width, height=height)
            worker_specs.append((proc, profile_dir))

        html_docs: list[str] = []
        jobs: list[tuple[int, int, str, Path]] = []
        work_queue: queue.Queue[tuple[int, str, Path]] = queue.Queue()
        try:
            for idx, slide in enumerate(slides, start=1):
                doc = _render_deck_slide_html(
                    slide,
                    index=idx,
                    total=total,
                    deck_eyebrow=deck_eyebrow,
                    watermark=watermark,
                )
                html_docs.append(doc)
                html_file = tmp_root / f"slide-{idx:02d}.html"
                html_file.write_text(doc, encoding="utf-8")
                jobs.append((len(doc), idx - 1, html_file.as_uri(), out_paths[idx - 1]))

            # Longest-Processing-Time-First (heaviest slides first) eliminates straggler tails.
            jobs.sort(key=lambda item: -item[0])
            for _size, idx0, uri, png_path in jobs:
                work_queue.put((idx0, uri, png_path))

            def run_browser_worker(spec_item: tuple[subprocess.Popen[bytes], Path]) -> None:
                proc, profile_dir = spec_item
                ws: _CDPWebSocket | None = None
                try:
                    host, port = _wait_for_devtools_endpoint(proc)
                    page_ws_url = _get_initial_page_ws(host, port)
                    ws = _CDPWebSocket(page_ws_url)
                    ws.call("Page.enable")
                    ws.call(
                        "Emulation.setDeviceMetricsOverride",
                        {
                            "width": width,
                            "height": height,
                            "deviceScaleFactor": 2,
                            "mobile": False,
                        },
                    )
                    shot_params = {"format": "png", "fromSurface": True}
                    try:
                        current_job = work_queue.get_nowait()
                    except queue.Empty:
                        return
                    nav_cid = ws.send_command("Page.navigate", {"url": current_job[1]})
                    while True:
                        ws.wait_navigate_and_load(nav_cid)
                        result = ws.call("Page.captureScreenshot", shot_params)
                        out_png = current_job[2]
                        # Start navigating to next slide before base64-decoding/writing current PNG.
                        try:
                            next_job = work_queue.get_nowait()
                        except queue.Empty:
                            next_job = None
                        if next_job is not None:
                            nav_cid = ws.send_command("Page.navigate", {"url": next_job[1]})
                        out_png.write_bytes(base64.b64decode(result["data"]))
                        if next_job is None:
                            break
                        current_job = next_job
                except Exception:
                    # Leave unfinished slides for the isolated CLI fallback path.
                    pass
                finally:
                    if ws is not None:
                        ws.close()
                    _terminate_process_group(proc, force=True)
                    if proc.stderr is not None:
                        proc.stderr.close()
                    _rmtree_reliable(profile_dir)

            threads = [
                threading.Thread(target=run_browser_worker, args=(ws_spec,), daemon=True)
                for ws_spec in worker_specs
            ]
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join()
        finally:
            for proc, _profile_dir in worker_specs:
                _terminate_process_group(proc, force=True)
                if proc.stderr is not None:
                    try:
                        proc.stderr.close()
                    except OSError:
                        pass

        # Fallback to isolated CLI --screenshot for any slide that failed under CDP.
        missing = [i for i, p in enumerate(out_paths) if not p.is_file() or p.stat().st_size == 0]
        if missing:
            fb_errors: list[BaseException] = []

            def fallback_one(i: int) -> None:
                try:
                    _screenshot_html(chrome, html_docs[i], out_paths[i], width=width, height=height)
                except BaseException as exc:
                    fb_errors.append(exc)

            fb_threads = [
                threading.Thread(target=fallback_one, args=(i,), daemon=True) for i in missing
            ]
            for thread in fb_threads:
                thread.start()
            for thread in fb_threads:
                thread.join()
            if fb_errors:
                raise fb_errors[0]
    finally:
        _rmtree_reliable(tmp_root)

    return out_paths


def render_from_spec(spec: dict[str, Any], out_path: Path) -> list[Path]:
    chrome = _find_chrome()
    template = str(spec.get("template", "scorecard")).strip().lower()
    created: list[Path] = []

    if template == "scorecard":
        html_doc = _render_scorecard_html(spec)
        _screenshot_html(chrome, html_doc, out_path, width=1600, height=900)
        created.append(out_path)
    elif template == "charts":
        html_doc = _render_charts_html(spec)
        _screenshot_html(chrome, html_doc, out_path, width=1600, height=900)
        created.append(out_path)
    elif template == "deck":
        slides = spec.get("slides", [])
        if not slides:
            raise ValueError("deck template requires a non-empty 'slides' list")
        out_dir = out_path if out_path.suffix == "" else out_path.parent
        out_dir.mkdir(parents=True, exist_ok=True)
        stem = out_path.stem if out_path.suffix else "slide"
        deck_eyebrow = str(spec.get("eyebrow", "PLAYBOOK"))
        watermark = str(spec.get("watermark", "@justinpbarnett"))
        if len(slides) == 1:
            html_doc = _render_deck_slide_html(
                slides[0],
                index=1,
                total=1,
                deck_eyebrow=deck_eyebrow,
                watermark=watermark,
            )
            slide_png = out_dir / f"{stem}-01.png"
            _screenshot_html(chrome, html_doc, slide_png, width=1080, height=1920)
            created.append(slide_png)
        else:
            created.extend(
                _render_deck_with_pool(
                    chrome,
                    slides,
                    out_dir,
                    stem=stem,
                    deck_eyebrow=deck_eyebrow,
                    watermark=watermark,
                )
            )
    else:
        raise ValueError(f"Unsupported template: {template!r} (use 'scorecard' or 'deck')")

    return created


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Render Pattern 26 x Dot-Matrix X cards/decks.")
    parser.add_argument("spec_json", help="Path to JSON card/deck specification")
    parser.add_argument("--out", required=True, help="Output PNG path (scorecard) or output dir/prefix (deck)")
    args = parser.parse_args(argv)

    spec = json.loads(Path(args.spec_json).read_text(encoding="utf-8"))
    outputs = render_from_spec(spec, Path(args.out))
    for path in outputs:
        print(path)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
