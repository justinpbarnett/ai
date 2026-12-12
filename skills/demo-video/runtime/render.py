#!/usr/bin/env python3
"""Universal deterministic 3D product demo renderer (Dolly + Three.js backends).

Usage:
    # Fast 60-second reel from any live URL or screenshot (auto-uses Dolly if installed):
    uv run --with playwright python render.py --dir build/demos/hero --url https://example.com --scored
    uv run --with playwright python render.py --dir build/demos/hero --image screenshot.png --preview --debug-passes

    # Deterministic virtual-clock HTML twin (app.html + scene.json):
    uv run --with playwright python render.py --dir <project_dir> --preview [--debug-passes] [--scored]
    uv run --with playwright python render.py --dir <project_dir> [--4k] [--fps 60] [--scored]
    uv run --with playwright python render.py --dir <project_dir> --serve
"""

from __future__ import annotations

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
from typing import Any

from sound_sheet import build_audio_and_sheet
from validate_scene import validate

RUNTIME_DIR = Path(__file__).resolve().parent
METAL_SRC_DIR = RUNTIME_DIR / "metal"
THREE_CACHE = Path.home() / ".cache" / "demo-video" / "three"
DOLLY_PRESETS = ("macro_reveal", "cinematic_orbit", "focus_rack", "hero_tilt")


def find_dolly_bin() -> Path | None:
    """Locate the native Dolly binary on PATH or in ~/.local/bin/dolly."""
    found = shutil.which("dolly")
    if found:
        return Path(found)
    candidate = Path.home() / ".local" / "bin" / "dolly"
    if candidate.is_file():
        return candidate
    return None


def find_metal_bin() -> Path | None:
    """Locate a prebuilt demo-metal binary in runtime/metal/ or on PATH."""
    local_bin = METAL_SRC_DIR / "demo-metal"
    if local_bin.is_file():
        return local_bin
    found = shutil.which("demo-metal")
    if found:
        return Path(found)
    return None


def find_capture_bin() -> Path | None:
    """Locate a prebuilt demo-capture (WKWebView) binary in runtime/metal/ or on PATH."""
    local_bin = METAL_SRC_DIR / "demo-capture"
    if local_bin.is_file():
        return local_bin
    found = shutil.which("demo-capture")
    if found:
        return Path(found)
    return None


def ensure_metal_bin() -> Path:
    """Locate or auto-build the clean-room C99 + Apple Metal demo-metal & demo-capture binaries."""
    if sys.platform != "darwin":
        raise RuntimeError("Requested --backend metal, which requires macOS with Apple Metal.")
    local_bin = METAL_SRC_DIR / "demo-metal"
    cap_bin = METAL_SRC_DIR / "demo-capture"
    makefile = METAL_SRC_DIR / "Makefile"
    if makefile.is_file():
        src_files = [
            p for p in METAL_SRC_DIR.iterdir()
            if p.is_file() and p.suffix in {".c", ".m", ".h"}
        ]
        needs_build = (not local_bin.is_file()) or (not cap_bin.is_file())
        if not needs_build and src_files:
            oldest_bin = min(local_bin.stat().st_mtime, cap_bin.stat().st_mtime)
            needs_build = any(p.stat().st_mtime > oldest_bin for p in src_files)
        if needs_build:
            print(f"Building clean-room C99 + Metal & WKWebView binaries in {METAL_SRC_DIR}...", flush=True)
            subprocess.run(["make", "-C", str(METAL_SRC_DIR), "release"], check=True)
        if local_bin.is_file():
            return local_bin
    found = find_metal_bin()
    if found:
        return found
    raise RuntimeError(
        f"Requested --backend metal, but could not locate or build demo-metal in {METAL_SRC_DIR}."
    )


def resolve_backend(
    requested: str,
    project_dir: Path,
    *,
    has_url_or_image: bool,
    dolly_bin: Path | None,
    metal_bin: Path | None = None,
    platform: str | None = None,
) -> str:
    """Choose between native 'metal' (macOS default), 'dolly', and Playwright/Three.js 'three'."""
    plat = platform or sys.platform
    if requested == "metal":
        if not metal_bin:
            raise RuntimeError(
                "Requested --backend metal, but no 'demo-metal' binary is available on this platform."
            )
        return "metal"
    if requested == "dolly":
        if not dolly_bin:
            raise RuntimeError(
                "Requested --backend dolly, but no 'dolly' binary was found on PATH or at ~/.local/bin/dolly."
            )
        return "dolly"
    if requested == "three":
        return "three"
    # Auto selection:
    # 1. Explicit Dolly project (stage.json present with dolly installed) -> dolly
    if dolly_bin and (project_dir / "stage.json").exists():
        return "dolly"
    # 2. On macOS, default to 100% clean-room C99 + Apple Metal (+ WKWebView capture)
    if plat == "darwin" and metal_bin:
        return "metal"
    # 3. Non-macOS fallback: Dolly for static URL/image fast path, else Three.js
    if dolly_bin and has_url_or_image and not (project_dir / "app.html").exists():
        return "dolly"
    return "three"


def default_fast_path_scene(
    *,
    source_image: str | None = None,
    source_url: str | None = None,
    fps: int = 30,
    duration: float = 6.0,
    surface: str = "oled",
    scored: bool = False,
) -> dict[str, Any]:
    """Generate a valid default scene.json for 60-second --url / --image reels."""
    scene: dict[str, Any] = {
        "theme": "dark",
        "surface": surface,
        "duration": duration,
        "fps": fps,
        "fov": 34,
        "output": "demo.mp4",
        "keyframes": [
            {"t": 0.0, "cam": [-2.2, 0.85, 16.0], "look": [0.0, 0.0, 0.0], "aperture": 0.36},
            {"t": round(duration * 0.45, 2), "cam": [1.8, 0.2, 10.6], "look": [0.6, -0.2, 0.0], "aperture": 0.82},
            {"t": duration, "cam": [1.6, 0.75, 16.0], "look": [0.0, 0.0, 0.0], "aperture": 0.36},
        ],
    }
    if source_image:
        scene["source_image"] = source_image
    if source_url:
        scene["source_url"] = source_url
    if scored:
        scene["audio"] = {
            "bed_gain": 0.012,
            "target_lufs": -16.0,
            "cues": [
                {"t": 0.15, "kind": "whoosh", "duration": 0.65},
                {"t": round(duration * 0.45, 2), "kind": "chime"},
                {"t": round(duration * 0.72, 2), "kind": "whoosh", "duration": 0.60},
            ],
        }
    return scene


def ensure_three_build() -> Path:
    build_dir = THREE_CACHE / "node_modules" / "three" / "build"
    if (build_dir / "three.module.js").exists():
        return build_dir
    THREE_CACHE.mkdir(parents=True, exist_ok=True)
    print(f"Bootstrapping Three.js into {THREE_CACHE} (one-time)...", flush=True)
    subprocess.run(
        ["npm", "init", "-y"],
        cwd=THREE_CACHE,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        check=True,
    )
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
                return str(three_build / clean[len("/three/") :])
            for prefix, target in mounts.items():
                if clean == prefix or clean.startswith(prefix.rstrip("/") + "/"):
                    rel = clean[len(prefix.rstrip("/")) :].lstrip("/")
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
    attempts = [
        {"args": ["--use-gl=angle", "--use-angle=metal", "--enable-webgl", "--ignore-gpu-blocklist"]},
        {"args": ["--enable-webgl", "--ignore-gpu-blocklist"]},
        {"channel": "chrome", "args": ["--use-gl=angle", "--use-angle=metal", "--enable-webgl", "--ignore-gpu-blocklist"]},
        {"channel": "chrome", "args": ["--enable-webgl", "--ignore-gpu-blocklist"]},
    ]
    for kwargs in attempts:
        try:
            b = p.chromium.launch(headless=True, **kwargs)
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


def compute_preview_indices(scene: dict[str, Any], fps: int, total_frames: int) -> list[int]:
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
    return [int(total_frames * f) for f in (0.0, 0.25, 0.5, 0.75, 0.95)]


def _run_dolly_backend(args: argparse.Namespace, project_dir: Path, dolly_bin: Path) -> int:
    t0 = time.time()
    project_dir.mkdir(parents=True, exist_ok=True)
    stage_path = project_dir / "stage.json"

    if not stage_path.exists():
        init_cmd = [str(dolly_bin), "init", str(project_dir), "--preset", args.preset]
        if args.scored:
            init_cmd.append("--scored")
        print(f"Initializing Dolly stage ({args.preset})...", flush=True)
        subprocess.run(init_cmd, check=True)

    if args.url:
        scale = "4" if args.four_k else "3"
        print(f"Capturing live URL via Dolly (@{scale}x): {args.url}", flush=True)
        subprocess.run(
            [str(dolly_bin), "capture", args.url, "--dir", str(project_dir), "--scale", scale],
            check=True,
        )
    elif args.image:
        src = Path(args.image).expanduser().resolve()
        if not src.is_file():
            raise FileNotFoundError(f"--image not found: {src}")
        frames_dir = project_dir / "frames"
        frames_dir.mkdir(parents=True, exist_ok=True)
        dst = frames_dir / f"01-hero{src.suffix.lower() or '.png'}"
        shutil.copy2(src, dst)
        stage = json.loads(stage_path.read_text(encoding="utf-8"))
        stage["states"] = [
            {
                "id": "hero",
                "label": "Hero",
                "t_sec": 0,
                "source": f"frames/{dst.name}",
                "transition": {"type": "cut", "duration_sec": 0},
            }
        ]
        stage_path.write_text(json.dumps(stage, indent=2), encoding="utf-8")

    stage = json.loads(stage_path.read_text(encoding="utf-8"))
    if args.fps:
        stage.setdefault("meta", {})["fps"] = int(args.fps)
        stage_path.write_text(json.dumps(stage, indent=2), encoding="utf-8")

    if args.serve:
        print(f"Opening interactive Dolly studio (MCP tip: dolly mcp {project_dir} --attach)...", flush=True)
        subprocess.run([str(dolly_bin), "open", str(project_dir)], check=True)
        return 0

    has_audio = bool(args.scored or stage.get("audio"))
    if has_audio:
        sheet_png = project_dir / "sound-sheet.png"
        master_wav = project_dir / "out" / "master.wav"
        print(f"Bouncing Dolly 48 kHz audio + Sound Sheet -> {sheet_png}", flush=True)
        subprocess.run(
            [str(dolly_bin), "bounce", str(project_dir), "--sound-sheet", str(sheet_png), "--out", str(master_wav)],
            check=True,
        )

    res_flag = "--4k" if args.four_k else "--1080p"
    mode_flag = "passes" if args.debug_passes else "film"

    if args.preview:
        frames_3d = project_dir / "frames3d"
        frames_3d.mkdir(parents=True, exist_ok=True)
        duration = float(stage.get("meta", {}).get("duration_sec", 4.0))
        stills = [0.0, round(duration * 0.45, 2), round(duration * 0.9, 2)]
        for idx, t_sec in enumerate(stills):
            out_png = frames_3d / f"still_{idx:02d}_{t_sec:.2f}s.png"
            subprocess.run(
                [
                    str(dolly_bin),
                    "render",
                    str(project_dir),
                    res_flag,
                    "--mode",
                    mode_flag,
                    "--still",
                    str(t_sec),
                    "--out",
                    str(out_png),
                ],
                check=True,
            )
        print(f"Dolly preview stills written to {frames_3d} ({len(stills)} stills in {time.time() - t0:.1f}s)")
        return 0

    out_name = args.out or "demo.mp4"
    out_mp4 = Path(out_name) if Path(out_name).is_absolute() else project_dir / out_name
    cmd = [
        str(dolly_bin),
        "render",
        str(project_dir),
        res_flag,
        "--mode",
        mode_flag,
        "--codec",
        args.codec,
        "--out",
        str(out_mp4),
        "--progress",
    ]
    if has_audio:
        cmd.append("--verify-cues")
    print(f"Rendering via Dolly ({res_flag}, codec={args.codec})...", flush=True)
    subprocess.run(cmd, check=True)
    print(f"Done: {out_mp4} ({out_mp4.stat().st_size / 1024 / 1024:.2f} MB) in {time.time() - t0:.1f}s")
    return 0


def _run_metal_backend(args: argparse.Namespace, project_dir: Path, metal_bin: Path) -> int:
    """100% clean-room macOS pipeline: native WKWebView capture + C99/Metal 3D + ffmpeg pipe.
    Zero Node, zero npm, zero Playwright, zero Chromium.
    """
    t0 = time.time()
    project_dir.mkdir(parents=True, exist_ok=True)
    frames_2d = project_dir / "frames2d"
    frames_3d = project_dir / "frames3d"
    frames_2d.mkdir(exist_ok=True)

    scene_path = project_dir / "scene.json"
    static_source_rel: str | None = None

    if args.image:
        src = Path(args.image).expanduser().resolve()
        if not src.is_file():
            raise FileNotFoundError(f"--image not found: {src}")
        dst = frames_2d / f"source{src.suffix.lower() or '.png'}"
        shutil.copy2(src, dst)
        static_source_rel = f"frames2d/{dst.name}"
        if not scene_path.exists():
            scene_obj = default_fast_path_scene(
                source_image=static_source_rel,
                fps=args.fps or 30,
                scored=args.scored,
            )
            scene_path.write_text(json.dumps(scene_obj, indent=2), encoding="utf-8")
    elif args.url and not scene_path.exists():
        scene_obj = default_fast_path_scene(
            source_image="frames2d/source.png",
            source_url=args.url,
            fps=args.fps or 30,
            scored=args.scored,
        )
        scene_path.write_text(json.dumps(scene_obj, indent=2), encoding="utf-8")

    if not args.skip_validate:
        errs = validate(project_dir)
        if errs:
            print("Pre-flight validation failed:", file=sys.stderr)
            for e in errs:
                print(f"  - {e}", file=sys.stderr)
            return 1

    scene = json.loads(scene_path.read_text(encoding="utf-8"))
    if static_source_rel is None and scene.get("source_image"):
        static_source_rel = str(scene["source_image"]).lstrip("/")
    source_url = args.url or scene.get("source_url")
    theme = str(scene.get("theme", "dark")).lower()

    width, height = (3840, 2160) if args.four_k else (int(scene.get("width", 1920)), int(scene.get("height", 1080)))
    fps = int(args.fps or scene.get("fps", 30))
    duration = float(scene.get("duration", 10.0))
    total_frames = int(round(fps * duration))
    frame_indices = compute_preview_indices(scene, fps, total_frames) if args.preview else list(range(total_frames))

    # Pass 1 via native macOS WKWebView (demo-capture) when URL or uncaptured app.html frames are needed
    need_url_cap = bool(
        source_url
        and not args.image
        and not (project_dir / (static_source_rel or "frames2d/source.png")).is_file()
    )
    missing_indices = [
        idx for idx in frame_indices if not (frames_2d / f"frame_{idx:04d}.png").is_file()
    ]
    need_app_cap = bool(
        not static_source_rel
        and not source_url
        and (project_dir / "app.html").is_file()
        and len(missing_indices) > 0
    )

    if need_url_cap or need_app_cap:
        cap_bin = find_capture_bin()
        if not cap_bin:
            ensure_metal_bin()
            cap_bin = find_capture_bin()
        if not cap_bin:
            raise RuntimeError("Native WKWebView capture binary 'demo-capture' not found.")

        if need_url_cap:
            capture_scale = 2 if args.four_k else 1
            out_src = frames_2d / "source.png"
            print(f"Pass 1 (native WKWebView URL capture @{capture_scale}x) -> {out_src}...", flush=True)
            subprocess.run(
                [
                    str(cap_bin),
                    "--url", source_url,
                    "--out", str(out_src),
                    "--width", "1920",
                    "--height", "1080",
                    "--scale", str(capture_scale),
                    "--theme", theme,
                ],
                check=True,
            )
            static_source_rel = "frames2d/source.png"
        else:
            mounts = parse_mounts(scene.get("asset_roots", []) + args.asset_root)
            server, port = start_server(project_dir, RUNTIME_DIR, mounts)
            base_url = f"http://127.0.0.1:{port}"
            try:
                print(
                    f"Pass 1 (native WKWebView): capturing {len(missing_indices)} 2D frames from app.html...",
                    flush=True,
                )
                cap_cmd = [
                    str(cap_bin),
                    "--url", f"{base_url}/app.html",
                    "--frames-dir", str(frames_2d),
                    "--fps", str(fps),
                    "--width", "1920",
                    "--height", "1080",
                    "--scale", "1",
                    "--theme", theme,
                    "--timeout", str(max(60, len(missing_indices) * 2)),
                ]
                if len(missing_indices) == total_frames and missing_indices == list(range(total_frames)):
                    cap_cmd.extend(["--total-frames", str(total_frames)])
                else:
                    cap_cmd.extend(["--indices", ",".join(str(i) for i in missing_indices)])
                subprocess.run(cap_cmd, check=True)
            finally:
                server.shutdown()

    # Interactive native NSWindow + MTKView studio (--serve)
    if args.serve:
        serve_cmd = [
            str(metal_bin),
            "--dir", str(project_dir),
            "--width", str(width),
            "--height", str(height),
            "--fps", str(fps),
            "--serve",
        ]
        if static_source_rel:
            serve_cmd.extend(["--image", str(project_dir / static_source_rel)])
        if args.debug_passes:
            serve_cmd.append("--debug-passes")
        if args.bloom is not None:
            serve_cmd.extend(["--bloom", str(args.bloom)])
        if args.serve_test_frames > 0:
            serve_cmd.extend(["--serve-test-frames", str(args.serve_test_frames)])
        subprocess.run(serve_cmd, check=True)
        return 0

    audio_info: dict[str, Any] | None = None
    if args.scored or scene.get("audio"):
        print("Audio pass: synthesizing 48 kHz cues + EBU R128 loudnorm + Sound Sheet PNG...", flush=True)
        audio_info = build_audio_and_sheet(project_dir, scene)
        print(
            f"  Sound Sheet: {audio_info['sound_sheet_png']} "
            f"(LUFS={audio_info['loudness'].get('output_i')}, cues={audio_info['synth']['cue_count']})",
            flush=True,
        )

    cmd = [
        str(metal_bin),
        "--dir", str(project_dir),
        "--width", str(width),
        "--height", str(height),
        "--fps", str(fps),
        "--codec", args.codec,
    ]
    if static_source_rel:
        cmd.extend(["--image", str(project_dir / static_source_rel)])
    if args.debug_passes:
        cmd.append("--debug-passes")
    if args.bloom is not None:
        cmd.extend(["--bloom", str(args.bloom)])
    if args.hdr:
        cmd.append("--hdr")

    if args.preview:
        frames_3d.mkdir(exist_ok=True)
        cmd.extend(["--preview", "--out-frames-dir", str(frames_3d)])
        subprocess.run(cmd, check=True)
        print(f"Metal preview frames written to {frames_3d} ({len(frame_indices)} frames in {time.time() - t0:.2f}s)")
        return 0

    out_name = args.out or scene.get("output", "demo.mp4")
    out_mp4 = Path(out_name) if Path(out_name).is_absolute() else project_dir / out_name
    cmd.extend(["--out", str(out_mp4)])
    if audio_info:
        cmd.extend(["--audio", audio_info["master_wav"]])
    if args.keep_3d:
        frames_3d.mkdir(exist_ok=True)
        cmd.extend(["--keep-3d", "--out-frames-dir", str(frames_3d)])

    print(
        f"Rendering via clean-room Metal ({width}x{height} @ {fps}fps, codec={args.codec}"
        f"{', HDR10-PQ' if args.hdr else ''}"
        f"{', passes' if args.debug_passes else ''})...",
        flush=True,
    )
    subprocess.run(cmd, check=True)
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="Render deterministic 3D product demo video")
    parser.add_argument("--dir", required=True, help="Project directory")
    parser.add_argument(
        "--backend",
        choices=("auto", "metal", "dolly", "three"),
        default="auto",
        help="Renderer backend: auto (metal on macOS), metal (clean-room C99+Metal+WKWebView), dolly, or three",
    )
    parser.add_argument("--url", default=None, help="Fast path: capture a live URL directly (skips app.html)")
    parser.add_argument("--image", default=None, help="Fast path: render a screenshot PNG/JPG directly (skips app.html)")
    parser.add_argument(
        "--preset",
        choices=DOLLY_PRESETS,
        default="macro_reveal",
        help="Dolly camera preset when initializing a new stage.json",
    )
    parser.add_argument("--4k", dest="four_k", action="store_true", help="Render at 3840x2160 instead of 1920x1080")
    parser.add_argument("--fps", type=int, default=None, help="Override frame rate (e.g. 30 or 60)")
    parser.add_argument(
        "--codec",
        choices=("h264", "hevc10", "prores4444"),
        default="h264",
        help="Output codec (metal & dolly backends support h264, hevc10, prores4444)",
    )
    parser.add_argument("--bloom", type=float, default=None, help="Subtle highlight bloom intensity (Metal backend, default 0.0)")
    parser.add_argument("--hdr", action="store_true", help="Enable HDR10 Rec.2020 PQ transfer with --codec hevc10 (Metal backend)")
    parser.add_argument("--scored", action="store_true", help="Synthesize EBU R128 48 kHz audio + inspectable Sound Sheet PNG")
    parser.add_argument("--debug-passes", action="store_true", help="Render 2x2 shader passes view (Scene/Depth/CoC/Final)")
    parser.add_argument("--preview", action="store_true", help="Render chapter preview keyframes only")
    parser.add_argument("--serve", action="store_true", help="Open native Metal studio (macOS) or browser/Dolly studio")
    parser.add_argument("--serve-test-frames", type=int, default=0, help=argparse.SUPPRESS)
    parser.add_argument("--port", type=int, default=0, help="Port for --serve (Three.js backend, default random)")
    parser.add_argument("--asset-root", action="append", default=[], help="Read-only static mount prefix=path")
    parser.add_argument("--out", default=None, help="Output MP4 filename (relative to --dir or absolute)")
    parser.add_argument("--keep-3d", action="store_true", help="Keep frames3d/ PNGs after MP4 encode")
    parser.add_argument("--skip-validate", action="store_true", help="Skip validate_scene.py pre-flight")
    args = parser.parse_args()

    project_dir = Path(args.dir).expanduser().resolve()
    dolly_bin = find_dolly_bin()
    want_metal_build = (
        args.backend == "metal"
        or (
            args.backend == "auto"
            and sys.platform == "darwin"
            and not (dolly_bin and (project_dir / "stage.json").exists())
        )
    )
    metal_bin = ensure_metal_bin() if want_metal_build else find_metal_bin()
    backend = resolve_backend(
        args.backend,
        project_dir,
        has_url_or_image=bool(args.url or args.image),
        dolly_bin=dolly_bin,
        metal_bin=metal_bin,
    )

    if backend == "metal":
        assert metal_bin is not None
        return _run_metal_backend(args, project_dir, metal_bin)

    if backend == "dolly":
        assert dolly_bin is not None
        return _run_dolly_backend(args, project_dir, dolly_bin)

    # --- Three.js / Playwright virtual-clock backend ---
    project_dir.mkdir(parents=True, exist_ok=True)
    frames_2d = project_dir / "frames2d"
    frames_3d = project_dir / "frames3d"
    frames_2d.mkdir(exist_ok=True)
    frames_3d.mkdir(exist_ok=True)

    scene_path = project_dir / "scene.json"
    static_source_rel: str | None = None

    if args.image:
        src = Path(args.image).expanduser().resolve()
        if not src.is_file():
            raise FileNotFoundError(f"--image not found: {src}")
        dst = frames_2d / f"source{src.suffix.lower() or '.png'}"
        shutil.copy2(src, dst)
        static_source_rel = f"frames2d/{dst.name}"
        if not scene_path.exists():
            scene_obj = default_fast_path_scene(
                source_image=static_source_rel,
                fps=args.fps or 30,
                scored=args.scored,
            )
            scene_path.write_text(json.dumps(scene_obj, indent=2), encoding="utf-8")
    elif args.url and not scene_path.exists():
        scene_obj = default_fast_path_scene(
            source_image="frames2d/source.png",
            source_url=args.url,
            fps=args.fps or 30,
            scored=args.scored,
        )
        scene_path.write_text(json.dumps(scene_obj, indent=2), encoding="utf-8")

    if not args.skip_validate:
        errs = validate(project_dir)
        if errs:
            print("Pre-flight validation failed:", file=sys.stderr)
            for e in errs:
                print(f"  - {e}", file=sys.stderr)
            return 1

    scene = json.loads(scene_path.read_text(encoding="utf-8"))
    if static_source_rel is None and scene.get("source_image"):
        static_source_rel = str(scene["source_image"]).lstrip("/")
    source_url = args.url or scene.get("source_url")

    width, height = (3840, 2160) if args.four_k else (int(scene.get("width", 1920)), int(scene.get("height", 1080)))
    fps = int(args.fps or scene.get("fps", 30))
    duration = float(scene.get("duration", 10.0))
    total_frames = int(round(fps * duration))
    out_name = args.out or scene.get("output", "demo.mp4")
    out_mp4 = Path(out_name) if Path(out_name).is_absolute() else project_dir / out_name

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

    audio_info: dict[str, Any] | None = None
    if args.scored or scene.get("audio"):
        print("Audio pass: synthesizing 48 kHz cues + EBU R128 loudnorm + Sound Sheet PNG...", flush=True)
        audio_info = build_audio_and_sheet(project_dir, scene)
        print(
            f"  Sound Sheet: {audio_info['sound_sheet_png']} "
            f"(LUFS={audio_info['loudness'].get('output_i')}, cues={audio_info['synth']['cue_count']})",
            flush=True,
        )

    from playwright.sync_api import sync_playwright

    frame_indices = compute_preview_indices(scene, fps, total_frames) if args.preview else list(range(total_frames))

    server, port = start_server(project_dir, three_build, mounts)
    base_url = f"http://127.0.0.1:{port}"
    t0 = time.time()

    with sync_playwright() as p:
        browser = launch_browser(p)

        # Pass 1: either single-shot URL/image capture or deterministic per-frame app.html capture
        if source_url and not args.image:
            capture_scale = 2 if args.four_k else 1
            ctx_cap = browser.new_context(viewport={"width": 1920, "height": 1080}, device_scale_factor=capture_scale)
            cap_page = ctx_cap.new_page()
            print(f"Pass 1 (fast path): capturing live URL @{capture_scale}x -> frames2d/source.png...", flush=True)
            cap_page.goto(source_url, wait_until="networkidle")
            cap_page.evaluate("() => document.fonts.ready")
            cap_page.screenshot(path=str(frames_2d / "source.png"))
            cap_page.close()
            ctx_cap.close()
            static_source_rel = "frames2d/source.png"
        elif static_source_rel:
            print(f"Pass 1 (fast path): reusing static texture /{static_source_rel}", flush=True)
        else:
            ctx_2d = browser.new_context(viewport={"width": 1920, "height": 1080}, device_scale_factor=1)
            page2d = ctx_2d.new_page()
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
            ctx_2d.close()

        # Pass 2: Three.js 3D optical DoF (+ optional RGB subpixel shader & 2x2 debug passes)
        ctx_3d = browser.new_context(viewport={"width": width, "height": height}, device_scale_factor=1)
        page3d = ctx_3d.new_page()
        errors: list[str] = []
        page3d.on("console", lambda msg: errors.append(f"[{msg.type}] {msg.text}") if msg.type == "error" else None)
        page3d.on("pageerror", lambda err: errors.append(f"[pageerror] {err}"))
        studio_qs = f"render=1&width={width}&height={height}"
        if args.debug_passes:
            studio_qs += "&mode=passes"
        page3d.goto(f"{base_url}/studio.html?{studio_qs}", wait_until="networkidle")
        print(
            f"Pass 2: rendering {len(frame_indices)} Three.js 3D DoF frames ({width}x{height}"
            f"{', passes' if args.debug_passes else ''})...",
            flush=True,
        )
        t1 = time.time()
        for count, idx in enumerate(frame_indices, 1):
            t = idx / fps
            tex_url = f"/{static_source_rel}" if static_source_rel else f"/frames2d/frame_{idx:04d}.png"
            page3d.evaluate("([t, url]) => window.renderFrame(t, url)", [t, tex_url])
            page3d.screenshot(path=str(frames_3d / f"frame_{idx:04d}.png"))
            if count % 60 == 0 or count == len(frame_indices):
                print(f"  3D: {count}/{len(frame_indices)} ({time.time() - t1:.1f}s)", flush=True)
        if errors:
            print("Studio console errors:", errors, file=sys.stderr)
        page3d.close()
        ctx_3d.close()
        browser.close()

    server.shutdown()

    if args.preview:
        print(f"Preview frames written to {frames_3d} ({len(frame_indices)} frames in {time.time() - t0:.1f}s)")
        return 0

    print("Pass 3: encoding H.264 MP4 with ffmpeg...", flush=True)
    maxrate, bufsize = ("35M", "70M") if args.four_k else ("14M", "28M")
    ffmpeg_cmd = [
        "ffmpeg",
        "-y",
        "-framerate",
        str(fps),
        "-i",
        str(frames_3d / "frame_%04d.png"),
    ]
    if audio_info:
        ffmpeg_cmd.extend(["-i", audio_info["master_wav"]])
    ffmpeg_cmd.extend(
        [
            "-c:v",
            "libx264",
            "-preset",
            "slow",
            "-crf",
            "20",
            "-maxrate",
            maxrate,
            "-bufsize",
            bufsize,
            "-pix_fmt",
            "yuv420p",
        ]
    )
    if audio_info:
        ffmpeg_cmd.extend(["-c:a", "aac", "-b:a", "192k", "-shortest"])
    ffmpeg_cmd.extend(["-movflags", "+faststart", str(out_mp4)])
    subprocess.run(ffmpeg_cmd, check=True)

    if not args.keep_3d:
        shutil.rmtree(frames_3d, ignore_errors=True)
    print(f"Done: {out_mp4} ({out_mp4.stat().st_size / 1024 / 1024:.2f} MB) in {time.time() - t0:.1f}s")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
