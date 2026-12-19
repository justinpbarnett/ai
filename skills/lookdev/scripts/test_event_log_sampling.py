#!/usr/bin/env python3
"""Unit tests for event-log transient sampling and quantitative video telemetry."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory

from PIL import Image, ImageDraw

SCRIPTS = Path(__file__).resolve().parent
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

from lookdev_common import (  # noqa: E402
    compute_event_log_indices,
    extract_video_keyframes_with_telemetry,
)


def make_synthetic_flash_clip(
    out_mp4: Path,
    *,
    total_frames: int = 60,
    flash_frame: int = 17,
    fps: int = 30,
    width: int = 160,
    height: int = 120,
) -> Path:
    """Create a 60-frame hard-vacuum clip with a 1-frame white flash and radial cooling."""
    cx, cy = width // 2, height // 2
    cmd = [
        "ffmpeg",
        "-v",
        "error",
        "-nostdin",
        "-y",
        "-f",
        "rawvideo",
        "-pix_fmt",
        "rgb24",
        "-s",
        f"{width}x{height}",
        "-r",
        str(fps),
        "-i",
        "-",
        "-c:v",
        "libx264",
        "-crf",
        "0",
        "-pix_fmt",
        "yuv444p",
        str(out_mp4),
    ]
    proc = subprocess.Popen(cmd, stdin=subprocess.PIPE, stderr=subprocess.PIPE)
    assert proc.stdin is not None and proc.stderr is not None

    for idx in range(total_frames):
        img = Image.new("RGB", (width, height), (0, 0, 0))
        draw = ImageDraw.Draw(img)
        if idx == flash_frame:
            r = 8
            draw.ellipse((cx - r, cy - r, cx + r, cy + r), fill=(255, 255, 255))
        elif flash_frame < idx <= flash_frame + 24:
            dt = idx - flash_frame
            r = min(48, 10 + dt * 2)
            # Blackbody cooling curve: hot yellow -> orange -> deep red -> faint ember
            red = max(40, int(230 - dt * 6))
            green = max(8, int(195 - dt * 10))
            blue = max(0, int(120 - dt * 12))
            draw.ellipse((cx - r, cy - r, cx + r, cy + r), fill=(red, green, blue))
        proc.stdin.write(img.tobytes())

    proc.stdin.close()
    stderr = proc.stderr.read().decode("utf-8", errors="replace")
    proc.stderr.close()
    if proc.wait() != 0:
        raise RuntimeError(f"Failed to encode synthetic clip: {stderr.strip()}")
    return out_mp4


def test_event_log_hits_single_frame_flash_where_uniform_misses() -> None:
    with TemporaryDirectory() as tmp:
        root = Path(tmp)
        clip = make_synthetic_flash_clip(root / "flash_60f.mp4", total_frames=60, flash_frame=17)

        event_frames, event_tel = extract_video_keyframes_with_telemetry(
            clip, root / "event_frames", sampling="event-log"
        )
        uniform_frames, uniform_tel = extract_video_keyframes_with_telemetry(
            clip, root / "uniform_frames", frames=6, sampling="uniform"
        )

        assert len(event_frames) == 9
        assert len(uniform_frames) == 6
        assert event_tel["sampling_mode"] == "event-log"
        assert event_tel["total_frames"] == 60
        assert event_tel["peak_frame_idx"] == 17
        assert event_tel["sampled_frame_indices"] == [15, 16, 17, 18, 19, 21, 25, 33, 49]

        by_idx = {row["frame_idx"]: row for row in event_tel["sampled_frames"]}
        assert 17 in by_idx
        flash = by_idx[17]
        assert flash["peak_luma"] >= 250.0
        assert flash["clip_pct_250"] > 0.0
        assert flash["shadow_p05"] <= 2.0

        # Uniform 6-frame sampling misses the 1-frame flash at index 17.
        assert uniform_tel["summary"]["peak_clip_pct_250"] == 0.0
        assert event_tel["summary"]["peak_clip_pct_250"] > 0.0

        # Radial expansion r(t) grows monotonically across post-flash cooling frames.
        assert by_idx[17]["bright_radius_px"] > 0.0
        assert by_idx[18]["bright_radius_px"] > by_idx[17]["bright_radius_px"]
        assert by_idx[21]["bright_radius_px"] > by_idx[18]["bright_radius_px"]
        assert by_idx[25]["bright_radius_px"] > by_idx[21]["bright_radius_px"]
        assert event_tel["summary"]["r_t_expansion_ratio"] > 2.0

        # Blackbody chromaticity shifts from neutral white at t0 to red-dominant during cooling.
        r0, g0, b0 = by_idx[17]["dominant_kelvin_rgb"]
        r_cool, g_cool, b_cool = by_idx[25]["dominant_kelvin_rgb"]
        assert abs(r0 - b0) < 0.05
        assert r_cool > r0 + 0.15
        assert b_cool < b0 - 0.15


def test_event_log_clamping_and_short_clips() -> None:
    assert compute_event_log_indices(0, 60)[0] == 0
    assert len(compute_event_log_indices(0, 60)) == 9
    assert 59 in compute_event_log_indices(59, 60)
    assert len(compute_event_log_indices(59, 60)) == 9
    assert compute_event_log_indices(2, 5) == [0, 1, 2, 3, 4]


def test_cli_event_log_no_opus_writes_telemetry_and_strip() -> None:
    with TemporaryDirectory() as tmp:
        root = Path(tmp)
        oracle_dir = root / "ref_oracles"
        oracle_dir.mkdir()
        clip = make_synthetic_flash_clip(oracle_dir / "hvit_synth.mp4", total_frames=60, flash_frame=17)

        work_dir = root / "work"
        out_spec = work_dir / "spec.json"
        out_strip = work_dir / "hvit_synth_strip.png"
        proc = subprocess.run(
            [
                sys.executable,
                str(SCRIPTS / "deconstruct_oracle.py"),
                "--oracle",
                str(clip),
                "--asset-type",
                "vfx",
                "--sampling",
                "event-log",
                "--no-opus",
                "--out",
                str(out_spec),
                "--strip-out",
                str(out_strip),
            ],
            capture_output=True,
            text=True,
            check=True,
        )
        result = json.loads(proc.stdout)
        telemetry_path = Path(result["telemetry_out"])
        assert result["no_opus"] is True
        assert result["sampling_mode"] == "event-log"
        assert telemetry_path.is_file()
        assert out_strip.is_file()

        telemetry = json.loads(telemetry_path.read_text(encoding="utf-8"))
        assert telemetry["peak_frame_idx"] == 17
        assert telemetry["summary"]["peak_clip_pct_250"] > 0.0
        assert len(telemetry["sampled_frames"]) == 9
        with Image.open(out_strip) as strip_img:
            assert strip_img.format == "PNG"
            assert strip_img.width > 2000


if __name__ == "__main__":
    test_event_log_hits_single_frame_flash_where_uniform_misses()
    test_event_log_clamping_and_short_clips()
    test_cli_event_log_no_opus_writes_telemetry_and_strip()
    print("PASS: all event-log sampling tests succeeded")
