#!/usr/bin/env python3
"""Pre-flight quality, pacing, cursor, audio, and privacy checks for demo-video projects."""

from __future__ import annotations

import json
import math
import re
import sys
from pathlib import Path

MAX_CAM_SPEED = 7.5      # world units/sec between keyframes (blocks whip-pans / zoomies)
MIN_CHAPTER_SEC = 2.0    # minimum readable hold per chapter
MAX_IDLE_HOLD_SEC = 4.0
MIN_WIDE_Z = 14.5        # prevents bezel/KPI clipping on establishing/closing shots
VALID_SURFACES = {"none", "lcd", "oled"}
_EPS = 1e-3


def _has_state_change(scene: dict, t0: float, t1: float) -> bool:
    if any(t0 <= float(click["t"]) <= t1 for click in scene.get("clicks", [])):
        return True
    if any(t0 < float(ch["end"]) < t1 for ch in scene.get("chapters", []) if "end" in ch):
        return True

    # Interpolated motion can span the entire hold with both waypoints outside it.
    cursor = scene.get("cursor", [])
    for a, b in zip(cursor, cursor[1:]):
        if float(a["t"]) >= t1 or float(b["t"]) <= t0:
            continue
        for key, default in (("x", 960), ("y", 540), ("opacity", 1.0)):
            if abs(float(a.get(key, default)) - float(b.get(key, default))) > _EPS:
                return True

    active = None
    for tint in scene.get("tints", []):
        t = float(tint["t"])
        color = tint["color"].strip().lower().lstrip("#")
        if t <= t0:
            active = color
        elif t < t1 and color != active:
            return True
    return False


def validate(project_dir: Path) -> list[str]:
    errors: list[str] = []
    app_path = project_dir / "app.html"
    scene_path = project_dir / "scene.json"

    if not scene_path.exists():
        return [f"Missing {scene_path}"]

    scene = json.loads(scene_path.read_text(encoding="utf-8"))
    is_static_fast_path = bool(scene.get("source_image") or scene.get("source_url"))

    if not is_static_fast_path:
        if not app_path.exists():
            return [f"Missing {app_path} (or set source_image / source_url in scene.json for fast path)"]

        app_text = app_path.read_text(encoding="utf-8")

        # 1. Deterministic virtual clock checks
        if "window.setTime" not in app_text:
            errors.append("app.html must define window.setTime(t) for deterministic virtual-clock rendering")
        if re.search(r"\bsetInterval\s*\(", app_text):
            errors.append("app.html contains setInterval(); drive all motion purely from window.setTime(t)")

        # 2. Privacy checks (prevent accidental live internal avatar / PII leaks in demos)
        if re.search(r"/api/users/\d+/avatar|/internal/avatars?/|/profile-photos/", app_text, re.IGNORECASE):
            errors.append("app.html references live internal user photo URLs; use synthetic initials/avatars instead")
        emails = re.findall(r"[A-Za-z0-9._%+-]+@(?!example\.com|placeholder\.local)[A-Za-z0-9.-]+\.[A-Za-z]{2,}", app_text)
        if emails:
            errors.append(f"app.html contains non-placeholder email(s): {sorted(set(emails))[:3]}")

        # 3. Cursor persistence heuristic
        if "cursorPointer" in app_text or "tickCursor" in app_text:
            if re.search(r"fadeIn\s*=|fadeOut\s*=", app_text) and "cAlpha = 1" not in app_text:
                errors.append("Cursor appears to fade in/out; keep the cursor continuously visible from t=0 to duration")

    # 4. Camera pacing & framing checks (prevents "too fast and zoomie")
    duration = float(scene.get("duration", 0))
    if duration <= 0:
        errors.append("scene.json duration must be > 0")

    surface = str(scene.get("surface", "none")).lower()
    if surface not in VALID_SURFACES:
        errors.append(f"scene.json surface must be one of {sorted(VALID_SURFACES)}, got {surface!r}")

    keyframes = scene.get("keyframes", [])
    if len(keyframes) < 2:
        errors.append("scene.json must define at least 2 camera keyframes")
    else:
        if not scene.get("allow_macro_endpoints", False):
            if keyframes[0]["cam"][2] < MIN_WIDE_Z:
                errors.append(
                    f"Opening keyframe z={keyframes[0]['cam'][2]} is too close (< {MIN_WIDE_Z}); "
                    "pull back to frame full slab cleanly (or set allow_macro_endpoints: true for macro reels)"
                )
            if keyframes[-1]["cam"][2] < MIN_WIDE_Z:
                errors.append(
                    f"Closing keyframe z={keyframes[-1]['cam'][2]} is too close (< {MIN_WIDE_Z}); "
                    "pull back to frame full slab cleanly (or set allow_macro_endpoints: true for macro reels)"
                )

        for prev, curr in zip(keyframes, keyframes[1:]):
            dt = float(curr["t"]) - float(prev["t"])
            if dt <= 0:
                errors.append(f"Non-increasing keyframe timestamps: {prev['t']} -> {curr['t']}")
                continue
            cam_dist = math.dist(prev["cam"], curr["cam"])
            look_dist = math.dist(prev.get("look", [0.0, 0.0, 0.0]), curr.get("look", [0.0, 0.0, 0.0]))
            aperture_delta = abs(float(curr.get("aperture", 0.0)) - float(prev.get("aperture", 0.0)))
            if (
                dt > MAX_IDLE_HOLD_SEC
                and max(cam_dist, look_dist, aperture_delta) <= _EPS
                and not _has_state_change(scene, float(prev["t"]), float(curr["t"]))
            ):
                errors.append(
                    f"Idle hold {prev['t']}s->{curr['t']}s lasts {dt:.2f}s (> {MAX_IDLE_HOLD_SEC}s max) "
                    "with zero camera or UI state change (dead frame)"
                )
            speed = cam_dist / dt
            if speed > MAX_CAM_SPEED:
                errors.append(
                    f"Camera move {prev['t']}s->{curr['t']}s is too fast ({speed:.1f} u/s > {MAX_CAM_SPEED} u/s); slow down or reduce jump"
                )

    # 5. Chapter pacing checks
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

    # 6. Audio cue bounds check
    audio = scene.get("audio") or {}
    for idx, cue in enumerate(audio.get("cues") or [], 1):
        t_val = float(cue.get("t", -1))
        if t_val < 0 or t_val > duration:
            errors.append(f"Audio cue #{idx} timestamp t={t_val} outside [0, {duration}]")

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
