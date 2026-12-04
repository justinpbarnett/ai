#!/usr/bin/env python3
"""Pre-flight quality, pacing, cursor, and privacy checks for demo-video projects."""

import json
import math
import re
import sys
from pathlib import Path

MAX_CAM_SPEED = 7.5      # world units/sec between keyframes (blocks whip-pans / zoomies)
MIN_CHAPTER_SEC = 2.0    # minimum readable hold per chapter
MIN_WIDE_Z = 14.5        # prevents bezel/KPI clipping on establishing/closing shots


def validate(project_dir: Path) -> list[str]:
    errors: list[str] = []
    app_path = project_dir / "app.html"
    scene_path = project_dir / "scene.json"

    if not app_path.exists():
        return [f"Missing {app_path}"]
    if not scene_path.exists():
        return [f"Missing {scene_path}"]

    app_text = app_path.read_text(encoding="utf-8")
    scene = json.loads(scene_path.read_text(encoding="utf-8"))

    # 1. Deterministic virtual clock checks
    if "window.setTime" not in app_text:
        errors.append("app.html must define window.setTime(t) for deterministic virtual-clock rendering")
    if re.search(r"\bsetInterval\s*\(", app_text):
        errors.append("app.html contains setInterval(); drive all motion purely from window.setTime(t)")

    # 2. Privacy checks (prevent accidental live Rock / PII leaks in demos)
    if "GetImage.ashx" in app_text:
        errors.append("app.html references live Rock GetImage.ashx URLs; use synthetic initials/avatars instead")
    emails = re.findall(r"[A-Za-z0-9._%+-]+@(?!example\.com|placeholder\.local)[A-Za-z0-9.-]+\.[A-Za-z]{2,}", app_text)
    if emails:
        errors.append(f"app.html contains non-placeholder email(s): {sorted(set(emails))[:3]}")

    # 3. Camera pacing & framing checks (prevents "too fast and zoomie")
    duration = float(scene.get("duration", 0))
    if duration <= 0:
        errors.append("scene.json duration must be > 0")

    keyframes = scene.get("keyframes", [])
    if len(keyframes) < 2:
        errors.append("scene.json must define at least 2 camera keyframes")
    else:
        if keyframes[0]["cam"][2] < MIN_WIDE_Z:
            errors.append(f"Opening keyframe z={keyframes[0]['cam'][2]} is too close (< {MIN_WIDE_Z}); pull back to frame full slab cleanly")
        if keyframes[-1]["cam"][2] < MIN_WIDE_Z:
            errors.append(f"Closing keyframe z={keyframes[-1]['cam'][2]} is too close (< {MIN_WIDE_Z}); pull back to frame full slab cleanly")

        for prev, curr in zip(keyframes, keyframes[1:]):
            dt = float(curr["t"]) - float(prev["t"])
            if dt <= 0:
                errors.append(f"Non-increasing keyframe timestamps: {prev['t']} -> {curr['t']}")
                continue
            dist = math.dist(prev["cam"], curr["cam"])
            speed = dist / dt
            if speed > MAX_CAM_SPEED:
                errors.append(
                    f"Camera move {prev['t']}s->{curr['t']}s is too fast ({speed:.1f} u/s > {MAX_CAM_SPEED} u/s); slow down or reduce jump"
                )

    # 4. Chapter pacing checks
    chapters = scene.get("chapters", [])
    prev_end = 0.0
    for idx, ch in enumerate(chapters, 1):
        end = min(float(ch.get("end", duration)), duration)
        span = end - prev_end
        if span < MIN_CHAPTER_SEC:
            errors.append(
                f"Chapter {idx} ('{ch.get('text', '')}') is only {span:.2f}s (< {MIN_CHAPTER_SEC}s minimum to read)"
            )
        prev_end = end

    # 5. Cursor persistence heuristic (if cursor exists, verify it isn't gated by fade-in/fade-out hiding)
    if "cursorPointer" in app_text or "tickCursor" in app_text:
        if re.search(r"fadeIn\s*=|fadeOut\s*=", app_text) and "cAlpha = 1" not in app_text:
            errors.append("Cursor appears to fade in/out; keep the cursor continuously visible on screen from t=0 to duration")

    return errors


def main() -> int:
    if len(sys.argv) != 2:
        print("Usage: validate_scene.py <project_dir>", file=sys.stderr)
        return 2
    errs = validate(Path(sys.argv[1]).resolve())
    if errs:
        print("Scene validation failed:", file=sys.stderr)
        for e in errs:
            print(f"  - {e}", file=sys.stderr)
        return 1
    print("Scene validation passed.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
