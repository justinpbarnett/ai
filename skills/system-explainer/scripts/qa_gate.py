#!/usr/bin/env python3
"""Check an explainer's rendered pixels and layout metadata at native resolution."""

from __future__ import annotations

import argparse
import io
import json
import math
import os
import sys
from contextlib import contextmanager
from itertools import combinations
from pathlib import Path

try:
    import numpy as np
    from PIL import Image, ImageDraw, ImageFont
    from playwright.sync_api import Error as PlaywrightError, sync_playwright
except ImportError:
    if __name__ != "__main__" or os.getenv("EXPLAINER_BOOTSTRAPPED"):
        raise
    os.execvpe(
        "uv",
        ["uv", "run", "--with", "playwright", "--with", "pillow", "--with", "numpy", "python3", *sys.argv],
        dict(os.environ, EXPLAINER_BOOTSTRAPPED="1"),
    )

SIZES = {"16:9": (1920, 1080), "9:16": (1080, 1920)}
BEATS = (0, 0.08, 0.20, 0.32, 0.42, 0.56, 0.77, 0.93)
# With the temporal noise floor below, an 8px shift of a 104x44 object
# at 1080p scores about 0.17. Full-frame random grain scores below 0.01.
HOOK_THRESHOLD = 0.12
STALL_THRESHOLD = 0.10


def normalize_aspect(aspect):
    aspect = aspect.replace("x", ":")
    if aspect not in SIZES:
        raise ValueError(f"Unsupported aspect {aspect}")
    return aspect


def aspects(value):
    return list(SIZES) if value == "both" else [normalize_aspect(value)]


def launch_chromium(playwright):
    # One local page per browser. Avoid macOS Mach port registration in restricted shells.
    args = ["--single-process"] if sys.platform == "darwin" else []
    try:
        return playwright.chromium.launch(headless=True, args=args)
    except PlaywrightError as error:
        if "Executable doesn't exist" not in str(error):
            raise
        patterns = (
            "chromium_headless_shell-*/chrome-headless-shell-*/chrome-headless-shell",
            "chromium_headless_shell-*/chrome-*/headless_shell",
            "chromium-*/chrome-mac-*/Google Chrome for Testing.app/Contents/MacOS/Google Chrome for Testing",
            "chromium-*/chrome-linux*/chrome",
        )
        for root in (Path.home() / "Library/Caches/ms-playwright", Path.home() / ".cache/ms-playwright"):
            for pattern in patterns:
                for path in sorted(root.glob(pattern), reverse=True):
                    if os.access(path, os.X_OK):
                        return playwright.chromium.launch(
                            headless=True, args=args, executable_path=str(path)
                        )
        raise


@contextmanager
def episode_page(html_path, aspect, w, h, calm=False):
    url = Path(html_path).resolve(strict=True).as_uri()
    url += f"?headless=1&aspect={normalize_aspect(aspect)}&w={w}&h={h}"
    with sync_playwright() as playwright:
        browser = launch_chromium(playwright)
        try:
            page = browser.new_page(viewport={"width": w, "height": h}, device_scale_factor=1)
            page.goto(url + ("&calm=1" if calm else ""), wait_until="load")
            page.wait_for_function(
                "() => typeof window.renderFrame === 'function' && !!window.EXPLAINER_META"
            )
            page.evaluate("() => document.fonts.ready.then(() => true)")
            meta = page.evaluate("window.EXPLAINER_META")
            if not math.isfinite(meta["duration"]) or meta["duration"] <= 0:
                raise ValueError("EXPLAINER_META.duration must be positive and finite")
            yield page, meta
        finally:
            browser.close()


def draw_frame(page, t, w, h):
    page.evaluate("([t,w,h]) => window.renderFrame(t,w,h)", [t, w, h])


def _edges(rgb):
    # Area averaging before the blur keeps isolated pixels from aliasing into edges.
    image = Image.fromarray(rgb).convert("L")
    image.thumbnail((480, 480), Image.Resampling.BOX)
    y = np.pad(np.asarray(image, dtype=np.float32), 2, mode="edge")
    x = y[:, :-2] + y[:, 1:-1] + y[:, 2:]
    b = (x[:-2] + x[1:-1] + x[2:]) / 9
    dx = b[:, 2:] - b[:, :-2]
    dy = b[2:] - b[:-2]
    gx = dx[:-2] + 2 * dx[1:-1] + dx[2:]
    gy = dy[:, :-2] + 2 * dy[:, 1:-1] + dy[:, 2:]
    return np.minimum(np.hypot(gx, gy), 255)


def _edge_diff(a, b):
    delta = np.abs(a - b)
    # Estimate the noise floor from temporal changes, even on textured backdrops.
    return float(np.maximum(delta - max(4, 6 * np.median(delta)), 0).mean())


def structural_edge_diff(rgb_a, rgb_b):
    """Mean change in blurred Sobel magnitude above the grain floor, in 8-bit units."""
    return _edge_diff(_edges(rgb_a), _edges(rgb_b))


def srgb_to_y(rgb):
    linear = (np.asarray(rgb, dtype=np.float64) / 255) ** 2.4
    return linear @ np.array([0.2126729, 0.7151522, 0.0721750])


def apca_lc(y_fg, y_bg):
    """Signed APCA 0.0.98G contrast from linear luminances."""
    fg, bg = np.broadcast_arrays(y_fg, y_bg)
    fg = fg + np.maximum(0.022 - fg, 0) ** 1.414
    bg = bg + np.maximum(0.022 - bg, 0) ** 1.414
    raw = 1.14 * np.where(bg > fg, bg**0.56 - fg**0.57, bg**0.65 - fg**0.62)
    return np.where((np.abs(bg - fg) < 0.0005) | (np.abs(raw) < 0.1), 0, 100 * (raw - np.sign(raw) * 0.027))


def box_contrast(rgb, box):
    h, w = rgb.shape[:2]
    x, y = box["x"], box["y"]
    left, top = max(0, math.floor(x)), max(0, math.floor(y))
    right = min(w, math.ceil(x + box["w"]))
    bottom = min(h, math.ceil(y + box["h"]))
    if right - left <= 2 or bottom - top <= 2:
        return 0.0
    pixels = srgb_to_y(rgb[top + 1 : bottom - 1, left + 1 : right - 1]).ravel()
    bg = np.median(pixels)
    k = min(pixels.size, max(3, math.ceil(0.02 * pixels.size)))
    indices = np.argpartition(np.abs(pixels - bg), -k)[-k:]
    return abs(float(apca_lc(pixels[indices].mean(), bg)))


def _fail(gate, **detail):
    gate["passed"] = False
    gate["details"].append(detail)


def _layout(gates, t, state, rgb, meta):
    boxes = [b for b in state["boxes"] if b.get("visible", True)]
    h, w = rgb.shape[:2]
    floor = 12 if w >= h else 13
    for a, b in combinations((b for b in boxes if b.get("checkCollision", True)), 2):
        ix = min(a["x"] + a["w"], b["x"] + b["w"]) - max(a["x"], b["x"])
        iy = min(a["y"] + a["h"], b["y"] + b["h"]) - max(a["y"], b["y"])
        if ix > 0.5 and iy > 0.5:
            intersection = ix * iy
            union = a["w"] * a["h"] + b["w"] * b["h"] - intersection
            _fail(gates["label_collision"], t=t, a=a, b=b, iou=intersection / union)

    budget = gates["word_budget"]
    callouts = [b for b in boxes if b.get("role") == "callout"]
    count = max(len(callouts), state.get("calloutCount", 0))
    words = sum(len(b.get("text", "").split()) for b in callouts)
    budget["max_callouts"] = max(budget["max_callouts"], count)
    budget["max_words"] = max(budget["max_words"], words, state.get("wordCount", 0))
    if count > meta.get("maxSimultaneousCallouts", 5):
        _fail(budget, t=t, count=count, limit=meta.get("maxSimultaneousCallouts", 5))
    for b in callouts:
        n = len(b.get("text", "").split())
        if n > meta.get("maxWordsPerCallout", 6):
            _fail(budget, t=t, box=b, words=n, limit=meta.get("maxWordsPerCallout", 6))

    for b in boxes:
        inside = (
            b["x"] >= 0.04 * w - 1
            and b["y"] >= 0.04 * h - 1
            and b["x"] + b["w"] <= 0.96 * w + 1
            and b["y"] + b["h"] <= 0.96 * h + 1
        )
        if not inside or b.get("fontPx", 0) < floor:
            _fail(gates["safe_area"], t=t, box=b, inside=inside, min_font_px=floor)
        primary = b.get("contrastTier") == "primary" or b.get("role") in ("headline", "callout")
        minimum = 60 if primary else 48
        lc = box_contrast(rgb, b)
        if lc < minimum:
            _fail(gates["apca_contrast"], t=t, box=b, lc=lc, minimum=minimum)


def contact_times(meta):
    duration = meta["duration"]
    times = meta.get("contactTimes", [f * duration for f in BEATS])
    if len(times) != 8 or not all(0 <= t <= duration for t in times):
        raise ValueError("contactTimes must contain eight timestamps in seconds within the episode")
    return times


def contact_sheet(path, tiles, status, failed=()):
    """Write four columns by two rows, preserving each tile's aspect ratio."""
    w, h = (480, 270) if tiles[0][1].width >= tiles[0][1].height else (270, 480)
    sheet = Image.new("RGB", (4 * (w + 12) + 12, 2 * (h + 44) + 56), "#080e15")
    draw = ImageDraw.Draw(sheet)
    font = ImageFont.load_default(size=17)
    for i, (t, tile) in enumerate(tiles):
        x, y = 12 + (i % 4) * (w + 12), 12 + (i // 4) * (h + 44)
        draw.rectangle((x, y, x + w - 1, y + 31), fill="#152535")
        draw.text((x + 10, y + 6), f"{i + 1:02d}     {t:.3f} s", fill="#e4edf5", font=font)
        sheet.paste(tile.resize((w, h), Image.Resampling.LANCZOS), (x, y + 32))
    color = {"PASS": "#66f2ca", "FAIL": "#ff7167"}.get(status, "#f2c200")
    label = "   ".join([status, *failed])
    while draw.textlength(label, font=font) > sheet.width - 48:
        font = ImageFont.load_default(size=font.size - 1)
    draw.rectangle((12, sheet.height - 43, sheet.width - 13, sheet.height - 9), fill=color)
    draw.text((24, sheet.height - 36), label, fill="#07080a", font=font)
    sheet.save(path, quality=95, subsampling=0)


def _motion(gates, edges, hook, windows, held, holds):
    score = _edge_diff(edges[0], edges[hook])
    gate = gates["frame0_hook"]
    gate.update(score=score, threshold=HOOK_THRESHOLD)
    if score < HOOK_THRESHOLD:
        _fail(gate, t=0, end=hook, score=score)
    gate = gates["motion_stall"]
    gate.update(threshold=STALL_THRESHOLD, windows_checked=0)
    for start, end in windows:
        if any(start <= t <= end for t in held) or any(a <= end and b >= start for a, b in holds):
            continue
        gate["windows_checked"] += 1
        score = _edge_diff(edges[start], edges[end])
        if score < STALL_THRESHOLD:
            _fail(gate, t=start, end=end, score=score)


def run_qa_gate(html_path, out_dir, aspect="16:9", calm=False, fps=60, emit_contact=True):
    aspect = normalize_aspect(aspect)
    if fps <= 0:
        raise ValueError("fps must be positive")
    w, h = SIZES[aspect]
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    tag = aspect.replace(":", "x")
    report = out / f"qa_report_{tag}.json"
    sheet = out / f"qa_contact_{tag}.jpg"
    gates = {
        name: {"passed": True, "details": []}
        for name in (
            "frame0_hook",
            "motion_stall",
            "label_collision",
            "safe_area",
            "apca_contrast",
            "word_budget",
        )
    }
    gates["word_budget"].update(max_callouts=0, max_words=0)
    edges, thumbs, held = {}, {}, set()
    with episode_page(html_path, aspect, w, h, calm) as (page, meta):
        duration = meta["duration"]
        beats = contact_times(meta)
        hook = min(duration, 12 / fps)
        last = max(0, duration - 1 / fps)
        grid = [i / 2 for i in range(math.floor(2 * (duration - 0.1)) + 1)]
        windows = list(zip(grid, grid[3:]))
        if duration >= 1.5 and (not windows or last > windows[-1][1]):
            windows.append((max(0, last - 1.5), last))
        motion_times = {0, hook, *(t for pair in windows for t in pair)}
        times = sorted({*motion_times, *grid, *beats, min(0.25, duration), min(0.5, duration), last})
        for t in times:
            draw_frame(page, t, w, h)
            state = page.evaluate("typeof window.__qaState === 'function' ? window.__qaState() : null")
            image = Image.open(io.BytesIO(page.screenshot(type="png"))).convert("RGB")
            rgb = np.asarray(image)
            if t in motion_times:
                edges[t] = _edges(rgb)
            if t in beats and emit_contact:
                image.thumbnail((480, 480), Image.Resampling.LANCZOS)
                thumbs[t] = image
            if not isinstance(state, dict) or not isinstance(state.get("boxes"), list):
                gate = gates.setdefault("qa_state", {"passed": True, "details": []})
                _fail(gate, t=t, error="Missing window.__qaState() or boxes array")
                continue
            if state.get("inHold"):
                held.add(t)
            _layout(gates, t, state, rgb, meta)

    _motion(gates, edges, hook, windows, held, meta.get("holds", []))
    failed = [key for key, gate in gates.items() if not gate["passed"]]
    if emit_contact:
        contact_sheet(sheet, [(t, thumbs[t]) for t in beats], "FAIL" if failed else "PASS", failed)
    result = dict(
        passed=not failed,
        aspect=aspect,
        gates=gates,
        calm=calm,
        fps=fps,
        sampled_times=times,
        contact_sheet=str(sheet) if emit_contact else None,
        report_json=str(report),
        meta=meta,
    )
    report.write_text(json.dumps(result, indent=2) + "\n", encoding="ascii")
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("html", type=Path)
    parser.add_argument("--out", required=True, type=Path)
    parser.add_argument("--aspect", default="16:9")
    parser.add_argument("--calm", action="store_true")
    parser.add_argument("--fps", type=int, default=60)
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args()
    try:
        results = [run_qa_gate(args.html, args.out, a, args.calm, args.fps) for a in aspects(args.aspect)]
    except (ValueError, OSError, PlaywrightError) as exc:
        print(json.dumps({"passed": False, "error": str(exc)}) if args.json else str(exc))
        return 1
    if args.json:
        print(json.dumps(results[0] if len(results) == 1 else results, indent=2))
    else:
        for result in results:
            print(result["aspect"], "PASS" if result["passed"] else "FAIL", result["report_json"])
            for name, gate in result["gates"].items():
                for failure in gate["details"]:
                    print(name, json.dumps(failure))
    return int(not all(r["passed"] for r in results))


if __name__ == "__main__":
    sys.exit(main())
