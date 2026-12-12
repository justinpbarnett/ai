"""Tests for demo-video runtime: validation, Sound Sheet audio, backend routing, and OPSEC."""

from __future__ import annotations

import hashlib
import json
import re
import struct
import subprocess
import sys
import wave
import zlib
from pathlib import Path

import pytest

RUNTIME_DIR = Path(__file__).resolve().parent
SKILL_DIR = RUNTIME_DIR.parent
sys.path.insert(0, str(RUNTIME_DIR))

import render  # noqa: E402
import sound_sheet  # noqa: E402
import validate_scene  # noqa: E402


def _write_scene(project_dir: Path, scene: dict) -> None:
    (project_dir / "scene.json").write_text(json.dumps(scene, indent=2), encoding="utf-8")


def test_validate_static_fast_path_passes(tmp_path: Path) -> None:
    scene = render.default_fast_path_scene(source_image="frames2d/source.png", scored=True)
    _write_scene(tmp_path, scene)
    assert validate_scene.validate(tmp_path) == []


def test_validate_rejects_invalid_surface_and_oob_cue(tmp_path: Path) -> None:
    scene = render.default_fast_path_scene(source_image="frames2d/source.png", surface="crt")
    scene["audio"] = {"cues": [{"t": 99.0, "kind": "click"}]}
    _write_scene(tmp_path, scene)
    errs = validate_scene.validate(tmp_path)
    assert any("surface" in e for e in errs)
    assert any("Audio cue #1" in e for e in errs)


def test_validate_allow_macro_endpoints_flag(tmp_path: Path) -> None:
    scene = render.default_fast_path_scene(source_image="frames2d/source.png")
    scene["keyframes"][0]["cam"][2] = 6.0
    scene["keyframes"][-1]["cam"][2] = 6.0
    _write_scene(tmp_path, scene)
    errs = validate_scene.validate(tmp_path)
    assert len(errs) == 2

    scene["allow_macro_endpoints"] = True
    _write_scene(tmp_path, scene)
    assert validate_scene.validate(tmp_path) == []


def test_validate_animated_app_checks_clock_and_privacy(tmp_path: Path) -> None:
    scene = render.default_fast_path_scene()
    _write_scene(tmp_path, scene)
    (tmp_path / "app.html").write_text(
        "<html><script>setInterval(()=>{},100); const e='real@company.org';</script></html>",
        encoding="utf-8",
    )
    errs = validate_scene.validate(tmp_path)
    assert any("window.setTime" in e for e in errs)
    assert any("setInterval" in e for e in errs)
    assert any("non-placeholder email" in e for e in errs)


def test_backend_resolution_matrix(tmp_path: Path) -> None:
    fake_dolly = Path("/usr/local/bin/dolly")
    assert render.resolve_backend("auto", tmp_path, has_url_or_image=True, dolly_bin=fake_dolly) == "dolly"
    assert render.resolve_backend("auto", tmp_path, has_url_or_image=True, dolly_bin=None) == "three"
    assert render.resolve_backend("three", tmp_path, has_url_or_image=True, dolly_bin=fake_dolly) == "three"

    (tmp_path / "app.html").write_text("window.setTime = () => {};", encoding="utf-8")
    assert render.resolve_backend("auto", tmp_path, has_url_or_image=False, dolly_bin=fake_dolly) == "three"

    (tmp_path / "stage.json").write_text("{}", encoding="utf-8")
    assert render.resolve_backend("auto", tmp_path, has_url_or_image=False, dolly_bin=fake_dolly) == "dolly"

    with pytest.raises(RuntimeError, match="no 'dolly' binary"):
        render.resolve_backend("dolly", tmp_path, has_url_or_image=False, dolly_bin=None)


def test_sound_sheet_synthesizes_normalized_wav_and_valid_png(tmp_path: Path) -> None:
    scene = render.default_fast_path_scene(source_image="frames2d/source.png", duration=3.0, scored=True)
    scene["chapters"] = [
        {"end": 1.5, "text": "Intro"},
        {"end": 3.0, "text": "Reveal"},
    ]
    info = sound_sheet.build_audio_and_sheet(tmp_path, scene)

    master_wav = Path(info["master_wav"])
    sheet_png = Path(info["sound_sheet_png"])
    assert master_wav.is_file()
    assert sheet_png.is_file()

    with wave.open(str(master_wav), "rb") as wf:
        assert wf.getnchannels() == 2
        assert wf.getframerate() == 48000
        assert wf.getnframes() >= 48000 * 2

    raw_png = sheet_png.read_bytes()
    assert raw_png[:8] == b"\x89PNG\r\n\x1a\n"
    w, h = struct.unpack("!II", raw_png[16:24])
    assert (w, h) == (1200, 320)


def test_public_skill_contains_no_personal_or_internal_leaks() -> None:
    forbidden = re.compile(r"(/Users/[a-zA-Z0-9._-]+|@(?!example\.com|placeholder\.local)[a-z0-9.-]+\.[a-z]{2,})", re.IGNORECASE)
    offenders: list[str] = []
    for path in SKILL_DIR.rglob("*"):
        if not path.is_file() or "__pycache__" in path.parts or path.name == Path(__file__).name:
            continue
        if path.suffix.lower() not in {".md", ".py", ".html", ".json", ".txt", ".c", ".h", ".m"}:
            continue
        text = path.read_text(encoding="utf-8", errors="ignore")
        m = forbidden.search(text)
        if m:
            offenders.append(f"{path.relative_to(SKILL_DIR)}: {m.group(0)!r}")
    assert offenders == [], f"Personal or internal references leaked in public skill: {offenders}"


def _write_test_png(path: Path, width: int = 320, height: int = 180) -> None:
    def chunk(tag: bytes, data: bytes) -> bytes:
        crc = zlib.crc32(tag + data) & 0xFFFFFFFF
        return struct.pack("!I", len(data)) + tag + data + struct.pack("!I", crc)

    raw = bytearray()
    for y in range(height):
        raw.append(0)
        for x in range(width):
            r = (x * 255) // max(1, width - 1)
            g = (y * 255) // max(1, height - 1)
            b = 200 if ((x // 16 + y // 16) % 2 == 0) else 40
            raw.extend((r, g, b, 255))
    ihdr = struct.pack("!IIBBBBB", width, height, 8, 6, 0, 0, 0)
    png = b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", ihdr) + chunk(b"IDAT", zlib.compress(bytes(raw), 6)) + chunk(b"IEND", b"")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(png)


def test_backend_resolution_metal(tmp_path: Path) -> None:
    fake_metal = Path("/tmp/demo-metal")
    assert render.resolve_backend("metal", tmp_path, has_url_or_image=True, dolly_bin=None, metal_bin=fake_metal) == "metal"
    with pytest.raises(RuntimeError, match="no 'demo-metal' binary"):
        render.resolve_backend("metal", tmp_path, has_url_or_image=False, dolly_bin=None, metal_bin=None)


def test_metal_sources_forbid_unsafe_fork() -> None:
    """Prevent macOS Objective-C/Metal multi-threaded fork() deadlocks; require posix_spawn."""
    fork_re = re.compile(r"\bfork\s*\(")
    offenders: list[str] = []
    for path in render.METAL_SRC_DIR.iterdir():
        if path.is_file() and path.suffix in {".c", ".m", ".h"}:
            # Strip C comments before scanning
            text = re.sub(r"/\*.*?\*/", "", path.read_text(encoding="utf-8"), flags=re.DOTALL)
            text = re.sub(r"//.*", "", text)
            if fork_re.search(text):
                offenders.append(path.name)
    assert offenders == [], f"Unsafe fork() in Metal process sources (use posix_spawnp): {offenders}"


@pytest.mark.skipif(sys.platform != "darwin", reason="Apple Metal backend requires macOS")
def test_metal_c99_asan_ubsan_unit_tests() -> None:
    proc = subprocess.run(
        ["make", "-C", str(render.METAL_SRC_DIR), "test"],
        capture_output=True,
        text=True,
        check=True,
    )
    assert "All C99 scene/math/JSON unit tests passed!" in proc.stdout


@pytest.mark.skipif(sys.platform != "darwin", reason="Apple Metal backend requires macOS")
def test_metal_preview_debug_passes_and_determinism(tmp_path: Path) -> None:
    src_png = tmp_path / "input.png"
    _write_test_png(src_png, 640, 360)

    proj = tmp_path / "proj"
    (proj / "frames2d").mkdir(parents=True)
    (proj / "frames2d" / "source.png").write_bytes(src_png.read_bytes())
    scene = render.default_fast_path_scene(source_image="frames2d/source.png", duration=4.0, surface="oled")
    scene["width"] = 640
    scene["height"] = 360
    scene["preview_times"] = [0.0, 2.0]
    scene["chapters"] = [
        {"end": 2.0, "color": "#38bdf8", "tag": "MTL-1", "text": "Macro OLED Pass"},
        {"end": 4.0, "color": "#f59e0b", "tag": "MTL-2", "text": "Closing Settle"},
    ]
    scene["cursor"] = [
        {"t": 0.0, "x": 400, "y": 300, "opacity": 1.0},
        {"t": 4.0, "x": 1200, "y": 600, "opacity": 1.0},
    ]
    scene["clicks"] = [{"t": 1.85, "x": 800, "y": 450, "duration": 0.5, "color": "#38bdf8"}]
    _write_scene(proj, scene)

    # First render
    subprocess.run(
        [sys.executable, str(RUNTIME_DIR / "render.py"), "--dir", str(proj), "--backend", "metal", "--preview", "--debug-passes"],
        check=True,
    )
    f0 = proj / "frames3d" / "frame_0000.png"
    f1 = proj / "frames3d" / "frame_0060.png"
    assert f0.is_file() and f1.is_file()
    raw0 = f0.read_bytes()
    assert raw0[:8] == b"\x89PNG\r\n\x1a\n"
    assert struct.unpack("!II", raw0[16:24]) == (640, 360)
    hash0 = hashlib.sha256(raw0).hexdigest()
    hash1 = hashlib.sha256(f1.read_bytes()).hexdigest()
    assert hash0 != hash1

    # Second identical render must be bit-exact deterministic
    subprocess.run(
        [sys.executable, str(RUNTIME_DIR / "render.py"), "--dir", str(proj), "--backend", "metal", "--preview", "--debug-passes"],
        check=True,
    )
    assert hashlib.sha256(f0.read_bytes()).hexdigest() == hash0
    assert hashlib.sha256(f1.read_bytes()).hexdigest() == hash1


@pytest.mark.skipif(sys.platform != "darwin", reason="Apple Metal backend requires macOS")
def test_metal_scored_h264_hevc10_and_prores_ffprobe(tmp_path: Path) -> None:
    src_png = tmp_path / "hero.png"
    _write_test_png(src_png, 640, 360)

    proj = tmp_path / "scored_proj"
    (proj / "frames2d").mkdir(parents=True)
    (proj / "frames2d" / "source.png").write_bytes(src_png.read_bytes())
    scene = render.default_fast_path_scene(source_image="frames2d/source.png", duration=3.0, fps=30, scored=True)
    scene["width"] = 640
    scene["height"] = 360
    _write_scene(proj, scene)

    out_h264 = proj / "out_h264.mp4"
    subprocess.run(
        [
            sys.executable, str(RUNTIME_DIR / "render.py"),
            "--dir", str(proj),
            "--backend", "metal",
            "--codec", "h264",
            "--scored",
            "--out", str(out_h264),
        ],
        check=True,
    )
    assert out_h264.is_file()
    assert (proj / "sound-sheet.png").is_file()
    assert (proj / "master.wav").is_file()

    probe = subprocess.run(
        ["ffprobe", "-v", "error", "-show_streams", "-show_format", "-of", "json", str(out_h264)],
        capture_output=True,
        text=True,
        check=True,
    )
    info = json.loads(probe.stdout)
    v_streams = [s for s in info["streams"] if s["codec_type"] == "video"]
    a_streams = [s for s in info["streams"] if s["codec_type"] == "audio"]
    assert len(v_streams) == 1
    assert len(a_streams) == 1
    assert v_streams[0]["codec_name"] == "h264"
    assert (v_streams[0]["width"], v_streams[0]["height"]) == (640, 360)
    assert v_streams[0]["pix_fmt"] == "yuv420p"
    assert abs(float(info["format"]["duration"]) - 3.0) < 0.25

    # Verify 10-bit HEVC (RGBA16 pipe)
    out_hevc = proj / "out_hevc10.mp4"
    subprocess.run(
        [
            sys.executable, str(RUNTIME_DIR / "render.py"),
            "--dir", str(proj),
            "--backend", "metal",
            "--codec", "hevc10",
            "--out", str(out_hevc),
        ],
        check=True,
    )
    probe_hevc = subprocess.run(
        ["ffprobe", "-v", "error", "-show_streams", "-of", "json", str(out_hevc)],
        capture_output=True,
        text=True,
        check=True,
    )
    v_hevc = [s for s in json.loads(probe_hevc.stdout)["streams"] if s["codec_type"] == "video"][0]
    assert v_hevc["codec_name"] == "hevc"
    assert v_hevc["pix_fmt"] == "yuv420p10le"

    # Verify ProRes 4444 (RGBA16 pipe -> MOV)
    out_prores = proj / "out_prores.mov"
    subprocess.run(
        [
            sys.executable, str(RUNTIME_DIR / "render.py"),
            "--dir", str(proj),
            "--backend", "metal",
            "--codec", "prores4444",
            "--out", str(out_prores),
        ],
        check=True,
    )
    probe_pr = subprocess.run(
        ["ffprobe", "-v", "error", "-show_streams", "-of", "json", str(out_prores)],
        capture_output=True,
        text=True,
        check=True,
    )
    v_pr = [s for s in json.loads(probe_pr.stdout)["streams"] if s["codec_type"] == "video"][0]
    assert v_pr["codec_name"] == "prores"
    assert v_pr["pix_fmt"] in {"yuva444p10le", "yuva444p12le"}
