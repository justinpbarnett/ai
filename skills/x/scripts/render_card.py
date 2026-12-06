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
import html
import json
import math
import os
import shutil
import subprocess
import tempfile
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
    circles: list[str] = []
    x_offset = 0
    for g in glyphs:
        gw = len(g[0])
        for r in range(rows):
            row_str = g[r]
            for c in range(gw):
                cx = (x_offset + c + 0.5) * pitch
                cy = (r + 0.5) * pitch
                if row_str[c] == "#":
                    circles.append(
                        f'<circle cx="{cx:.1f}" cy="{cy:.1f}" r="{radius:.2f}" fill="{color}"/>'
                    )
                elif show_grid:
                    circles.append(
                        f'<circle cx="{cx:.1f}" cy="{cy:.1f}" r="{radius * 0.42:.2f}" fill="{dim_color}"/>'
                    )
        x_offset += gw + 1

    return (
        f'<svg class="dot-svg" width="{width:.0f}" height="{height:.0f}" '
        f'viewBox="0 0 {width:.1f} {height:.1f}" xmlns="http://www.w3.org/2000/svg">'
        + "".join(circles)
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
    circles: list[str] = []
    for r, ln in enumerate(lines):
        cy = (r + 0.5) * pitch
        for c, ch in enumerate(ln):
            if ch == " " or not ch.isdigit():
                continue
            lvl = int(ch)
            if lvl <= 0:
                continue
            cx = (c + 0.5) * pitch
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
            circles.append(
                f'<circle cx="{cx:.1f}" cy="{cy:.1f}" r="{rad:.2f}" fill="{fill}" opacity="{op}"/>'
            )
    return (
        f'<svg class="art-svg" width="{w:.0f}" height="{h:.0f}" '
        f'viewBox="0 0 {w:.1f} {h:.1f}" xmlns="http://www.w3.org/2000/svg">{"".join(circles)}</svg>'
    )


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
    circles: list[str] = []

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
        for iu in range(u_steps):
            u = 2.0 * math.pi * iu / u_steps
            cu, su = math.cos(u), math.sin(u)
            for iv in range(v_steps):
                v = 2.0 * math.pi * iv / v_steps
                cv, sv = math.cos(v), math.sin(v)
                x0 = (r_major + r_tube * cv) * cu
                y0 = (r_major + r_tube * cv) * su
                z0 = r_tube * sv
                nx0, ny0, nz0 = cv * cu, cv * su, sv
                # Rotate X then Y
                y1 = y0 * cos_a - z0 * sin_a
                z1 = y0 * sin_a + z0 * cos_a
                x2 = x0 * cos_b + z1 * sin_b
                z2 = -x0 * sin_b + z1 * cos_b
                ny1 = ny0 * cos_a - nz0 * sin_a
                nz1 = ny0 * sin_a + nz0 * cos_a
                nx2 = nx0 * cos_b + nz1 * sin_b
                nz2 = -nx0 * sin_b + nz1 * cos_b
                persp = 2.6 / (2.9 - z2)
                sx = (x2 * persp / aspect) * 0.46 + 0.50
                sy = (y1 * persp) * 0.46 + 0.50
                ci = int(sx * cols)
                ri = int(sy * rows)
                if 0 <= ci < cols and 0 <= ri < rows and z2 > zbuf[ri][ci]:
                    zbuf[ri][ci] = z2
                    diff = max(0.0, nx2 * lx + ny1 * ly + nz2 * lz)
                    spec = max(0.0, diff) ** 5
                    rim = (1.0 - max(0.0, nz2)) ** 2.2 * 0.35
                    ibuf[ri][ci] = min(1.0, 0.14 + 0.78 * diff + 0.45 * spec + rim)
        for r in range(rows):
            cy = (r + 0.5) * pitch
            for c in range(cols):
                val = ibuf[r][c]
                if val < 0.12:
                    continue
                cx = (c + 0.5) * pitch
                rad = max(0.55, max_r * (0.20 + 0.80 * (val**0.85)))
                if val > 0.90:
                    fill, op = accent, "0.96"
                elif val > 0.68:
                    fill, op = "#FFFFFF", "0.92"
                elif val > 0.36:
                    fill, op = "#F2F2F0", f"{0.45 + 0.45 * val:.2f}"
                else:
                    fill, op = "#70706E", f"{0.35 + 0.45 * val:.2f}"
                circles.append(
                    f'<circle cx="{cx:.1f}" cy="{cy:.1f}" r="{rad:.2f}" fill="{fill}" opacity="{op}"/>'
                )
    else:
        # High-res 3D topographic Pareto ridge relief.
        for r in range(rows):
            ny = r / max(1, rows - 1)
            cy = (r + 0.5) * pitch
            for c in range(cols):
                nx = c / max(1, cols - 1)
                ridge = (
                    0.50 * math.sin(nx * 7.5 + ny * 3.1) * math.cos(ny * 4.8 - nx * 2.2)
                    + 0.30 * math.sin((nx * nx + ny * ny) * 10.0)
                    + 0.20 * math.cos(nx * 14.0 - ny * 9.0)
                )
                envelope = math.sin(nx * math.pi) ** 0.55 * math.sin(ny * math.pi) ** 0.55
                val = max(0.0, min(1.0, (0.52 + 0.52 * ridge) * envelope))
                if val < 0.14:
                    continue
                cx = (c + 0.5) * pitch
                rad = max(0.55, max_r * (0.20 + 0.80 * val))
                if val > 0.83:
                    fill, op = accent, "0.96"
                elif val > 0.58:
                    fill, op = "#F2F2F0", f"{0.55 + 0.40 * val:.2f}"
                else:
                    fill, op = "#70706E", f"{0.35 + 0.45 * val:.2f}"
                circles.append(
                    f'<circle cx="{cx:.1f}" cy="{cy:.1f}" r="{rad:.2f}" fill="{fill}" opacity="{op}"/>'
                )

    return (
        f'<svg class="art-svg" width="{w:.0f}" height="{h:.0f}" '
        f'viewBox="0 0 {w:.1f} {h:.1f}" xmlns="http://www.w3.org/2000/svg">{"".join(circles)}</svg>'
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


def halftone_wave_svg(width: int = 320, height: int = 120, *, accent: str = "#FFD60A") -> str:
    """Generate a subtle RAVEN-inspired dot-lattice topographic halftone accent."""
    pitch_x = 12
    pitch_y = 12
    cols = width // pitch_x
    rows = height // pitch_y
    circles: list[str] = []
    for r in range(rows):
        for c in range(cols):
            nx = c / max(1, cols - 1)
            ny = r / max(1, rows - 1)
            wave = 0.5 + 0.5 * math.sin(nx * 5.2 + ny * 2.1) * math.cos(ny * 3.4 - nx * 1.6)
            fade = (1.0 - nx * 0.15) * (0.25 + 0.75 * ny)
            val = wave * fade
            if val < 0.24:
                continue
            cx = (c + 0.5) * pitch_x
            cy = (r + 0.5) * pitch_y
            if val > 0.82:
                circles.append(f'<circle cx="{cx:.1f}" cy="{cy:.1f}" r="2.6" fill="{accent}"/>')
            elif val > 0.56:
                circles.append(f'<circle cx="{cx:.1f}" cy="{cy:.1f}" r="2.1" fill="#f2f2f0" opacity="0.62"/>')
            else:
                circles.append(f'<circle cx="{cx:.1f}" cy="{cy:.1f}" r="1.2" fill="#70706e" opacity="0.55"/>')
    return (
        f'<svg width="{width}" height="{height}" viewBox="0 0 {width} {height}" '
        f'xmlns="http://www.w3.org/2000/svg">{"".join(circles)}</svg>'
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
    <div class="board">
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
</body></html>"""


def _screenshot_html(chrome: str, html_content: str, out_png: Path, *, width: int, height: int) -> None:
    out_png.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile("w", suffix=".html", delete=False, encoding="utf-8") as tmp:
        tmp.write(html_content)
        tmp_path = Path(tmp.name)
    try:
        cmd = [
            chrome,
            "--headless=new",
            "--disable-gpu",
            "--hide-scrollbars",
            f"--window-size={width},{height}",
            "--force-device-scale-factor=2",
            f"--screenshot={out_png}",
            tmp_path.as_uri(),
        ]
        subprocess.run(cmd, check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    finally:
        tmp_path.unlink(missing_ok=True)


def render_from_spec(spec: dict[str, Any], out_path: Path) -> list[Path]:
    chrome = _find_chrome()
    template = str(spec.get("template", "scorecard")).strip().lower()
    created: list[Path] = []

    if template == "scorecard":
        html_doc = _render_scorecard_html(spec)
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
        for idx, slide in enumerate(slides, start=1):
            html_doc = _render_deck_slide_html(
                slide,
                index=idx,
                total=len(slides),
                deck_eyebrow=deck_eyebrow,
                watermark=watermark,
            )
            slide_png = out_dir / f"{stem}-{idx:02d}.png"
            _screenshot_html(chrome, html_doc, slide_png, width=1080, height=1920)
            created.append(slide_png)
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
