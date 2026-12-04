#!/usr/bin/env python3
"""Universal virtual-clock HTML -> Three.js 3D DoF -> H.264 MP4 renderer.

Usage:
    uv run --with playwright python render.py --dir <project_dir> [--preview]
    uv run --with playwright python render.py --dir <project_dir> --serve
"""

import argparse
import http.server
import json
import shutil
import subprocess
import sys
import threading
import time
import webbrowser
from pathlib import Path

from validate_scene import validate

RUNTIME_DIR = Path(__file__).resolve().parent
THREE_CACHE = Path.home() / ".cache" / "demo-video" / "three"


def ensure_three_build() -> Path:
    build_dir = THREE_CACHE / "node_modules" / "three" / "build"
    if (build_dir / "three.module.js").exists():
        return build_dir
    THREE_CACHE.mkdir(parents=True, exist_ok=True)
    print(f"Bootstrapping Three.js into {THREE_CACHE} (one-time)...", flush=True)
    subprocess.run(["npm", "init", "-y"], cwd=THREE_CACHE, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=True)
    subprocess.run(["npm", "install", "--no-audit", "--no-fund", "three"], cwd=THREE_CACHE, check=True)
    return build_dir


def make_handler(project_dir: Path, three_build: Path, mounts: dict[str, Path]):
    class Handler(http.server.SimpleHTTPRequestHandler):
        def translate_path(self, path: str) -> str:
            clean = path.split("?", 1)[0].split("#", 1)[0]
            if clean == "/studio.html":
                local_studio = project_dir / "studio.html"
                return str(local_studio if local_studio.exists() else RUNTIME_DIR / "studio.html")
            if clean.startswith("/three/"):
                return str(three_build / clean[len("/three/"):])
            for prefix, target in mounts.items():
                if clean == prefix or clean.startswith(prefix.rstrip("/") + "/"):
                    rel = clean[len(prefix.rstrip("/")):].lstrip("/")
                    return str(target / rel) if rel else str(target)
            return str(project_dir / clean.lstrip("/"))

        def log_message(self, format, *args):
            pass

    return Handler


def start_server(project_dir: Path, three_build: Path, mounts: dict[str, Path], port: int = 0):
    server = http.server.ThreadingHTTPServer(("127.0.0.1", port), make_handler(project_dir, three_build, mounts))
    actual_port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server, actual_port


def launch_browser(p):
    for args in [
        ["--use-gl=angle", "--use-angle=metal", "--enable-webgl", "--ignore-gpu-blocklist"],
        ["--enable-webgl", "--ignore-gpu-blocklist"],
    ]:
        try:
            b = p.chromium.launch(headless=True, args=args)
            page = b.new_page(viewport={"width": 320, "height": 180})
            ok = page.evaluate("() => !!(document.createElement('canvas').getContext('webgl2'))")
            page.close()
            if ok:
                return b
            b.close()
        except Exception:
            pass
    raise RuntimeError("Could not launch Chromium with WebGL2")


def parse_mounts(raw_mounts: list[str]) -> dict[str, Path]:
    mounts: dict[str, Path] = {}
    for item in raw_mounts:
        if "=" not in item:
            raise ValueError(f"--asset-root must be mount=path (got {item!r})")
        prefix, target = item.split("=", 1)
        if not prefix.startswith("/"):
            prefix = "/" + prefix
        mounts[prefix] = Path(target).expanduser().resolve()
    return mounts


def compute_preview_indices(scene: dict, fps: int, total_frames: int) -> list[int]:
    if "preview_times" in scene:
        return [min(total_frames - 1, max(0, int(round(float(t) * fps)))) for t in scene["preview_times"]]
    chapters = scene.get("chapters", [])
    if chapters:
        indices = []
        prev = 0.0
        for ch in chapters:
            end = min(float(ch["end"]), float(scene["duration"]))
            mid = prev + (end - prev) * 0.65
            indices.append(min(total_frames - 1, max(0, int(round(mid * fps)))))
            prev = end
        return indices
    return [int(total_frames * f) for f in (0.0, 0.2, 0.4, 0.6, 0.8, 0.95)]


def main() -> int:
    parser = argparse.ArgumentParser(description="Render deterministic 3D product demo video")
    parser.add_argument("--dir", required=True, help="Project directory containing app.html and scene.json")
    parser.add_argument("--preview", action="store_true", help="Render chapter preview keyframes only")
    parser.add_argument("--serve", action="store_true", help="Serve interactive Blender-lite studio in browser")
    parser.add_argument("--port", type=int, default=0, help="Port for --serve (default random)")
    parser.add_argument("--asset-root", action="append", default=[], help="Read-only static mount prefix=path")
    parser.add_argument("--out", default=None, help="Output MP4 filename (relative to --dir or absolute)")
    parser.add_argument("--keep-3d", action="store_true", help="Keep frames3d/ PNGs after MP4 encode")
    parser.add_argument("--skip-validate", action="store_true", help="Skip validate_scene.py pre-flight")
    args = parser.parse_args()

    project_dir = Path(args.dir).expanduser().resolve()
    if not args.skip_validate:
        errs = validate(project_dir)
        if errs:
            print("Pre-flight validation failed:", file=sys.stderr)
            for e in errs:
                print(f"  - {e}", file=sys.stderr)
            return 1

    scene = json.loads((project_dir / "scene.json").read_text(encoding="utf-8"))
    fps = int(scene.get("fps", 30))
    duration = float(scene.get("duration", 10.0))
    total_frames = int(round(fps * duration))
    out_name = args.out or scene.get("output", "demo.mp4")
    out_mp4 = Path(out_name) if Path(out_name).is_absolute() else project_dir / out_name

    # Merge scene.json asset_roots with CLI --asset-root overrides
    mounts = parse_mounts(scene.get("asset_roots", []) + args.asset_root)
    three_build = ensure_three_build()

    if args.serve:
        server, port = start_server(project_dir, three_build, mounts, port=args.port or 4173)
        url = f"http://127.0.0.1:{port}/studio.html"
        print(f"Interactive studio live at {url} (Ctrl+C to stop)", flush=True)
        webbrowser.open(url)
        try:
            while True:
                time.sleep(1)
        except KeyboardInterrupt:
            server.shutdown()
        return 0

    from playwright.sync_api import sync_playwright

    frames_2d = project_dir / "frames2d"
    frames_3d = project_dir / "frames3d"
    frames_2d.mkdir(exist_ok=True)
    frames_3d.mkdir(exist_ok=True)

    frame_indices = compute_preview_indices(scene, fps, total_frames) if args.preview else list(range(total_frames))

    server, port = start_server(project_dir, three_build, mounts)
    base_url = f"http://127.0.0.1:{port}"
    t0 = time.time()

    with sync_playwright() as p:
        browser = launch_browser(p)
        context = browser.new_context(viewport={"width": 1920, "height": 1080}, device_scale_factor=1)

        page2d = context.new_page()
        page2d.goto(f"{base_url}/app.html", wait_until="networkidle")
        page2d.evaluate("() => document.fonts.ready")
        print(f"Pass 1: capturing {len(frame_indices)} 2D frames...", flush=True)
        for count, idx in enumerate(frame_indices, 1):
            t = idx / fps
            page2d.evaluate("(t) => window.setTime(t)", t)
            page2d.screenshot(path=str(frames_2d / f"frame_{idx:04d}.png"))
            if count % 60 == 0 or count == len(frame_indices):
                print(f"  2D: {count}/{len(frame_indices)} ({time.time() - t0:.1f}s)", flush=True)
        page2d.close()

        page3d = context.new_page()
        errors = []
        page3d.on("console", lambda msg: errors.append(f"[{msg.type}] {msg.text}") if msg.type == "error" else None)
        page3d.on("pageerror", lambda err: errors.append(f"[pageerror] {err}"))
        page3d.goto(f"{base_url}/studio.html?render=1", wait_until="networkidle")
        print(f"Pass 2: rendering {len(frame_indices)} Three.js 3D DoF frames...", flush=True)
        t1 = time.time()
        for count, idx in enumerate(frame_indices, 1):
            t = idx / fps
            page3d.evaluate("([t, url]) => window.renderFrame(t, url)", [t, f"/frames2d/frame_{idx:04d}.png"])
            page3d.screenshot(path=str(frames_3d / f"frame_{idx:04d}.png"))
            if count % 60 == 0 or count == len(frame_indices):
                print(f"  3D: {count}/{len(frame_indices)} ({time.time() - t1:.1f}s)", flush=True)
        if errors:
            print("Studio console errors:", errors, file=sys.stderr)
        page3d.close()
        browser.close()

    server.shutdown()

    if args.preview:
        print(f"Preview frames written to {frames_3d} ({len(frame_indices)} frames in {time.time() - t0:.1f}s)")
        return 0

    print("Pass 3: encoding H.264 MP4 with ffmpeg...", flush=True)
    subprocess.run(
        [
            "ffmpeg", "-y",
            "-framerate", str(fps),
            "-i", str(frames_3d / "frame_%04d.png"),
            "-c:v", "libx264",
            "-preset", "slow",
            "-crf", "20",
            "-maxrate", "14M",
            "-bufsize", "28M",
            "-pix_fmt", "yuv420p",
            "-movflags", "+faststart",
            str(out_mp4),
        ],
        check=True,
    )
    if not args.keep_3d:
        shutil.rmtree(frames_3d, ignore_errors=True)
    print(f"Done: {out_mp4} ({out_mp4.stat().st_size / 1024 / 1024:.2f} MB) in {time.time() - t0:.1f}s")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
