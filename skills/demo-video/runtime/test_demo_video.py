"""Tests for demo-video runtime: validation, Sound Sheet audio, backend routing, and OPSEC."""

from __future__ import annotations

import json
import re
import struct
import sys
import wave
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
        if path.suffix.lower() not in {".md", ".py", ".html", ".json", ".txt"}:
            continue
        text = path.read_text(encoding="utf-8", errors="ignore")
        m = forbidden.search(text)
        if m:
            offenders.append(f"{path.relative_to(SKILL_DIR)}: {m.group(0)!r}")
    assert offenders == [], f"Personal or internal references leaked in public skill: {offenders}"
