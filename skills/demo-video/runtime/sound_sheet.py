#!/usr/bin/env python3
"""Deterministic 48 kHz procedural audio bouncer + inspectable Sound Sheet PNG.

Zero external Python dependencies (stdlib + ffmpeg). Synthesizes clean UI clicks,
camera whooshes, chapter chimes, and subtle ambient bed synced to scene.json cues,
levels to EBU R128 via ffmpeg loudnorm, and draws a high-contrast Sound Sheet PNG
so agents can verify audio/cut alignment visually via read_file without listening.
"""

from __future__ import annotations

import argparse
import json
import math
import random
import re
import struct
import subprocess
import wave
import zlib
from pathlib import Path
from typing import Any

SAMPLE_RATE = 48000


def _mix_click(buf: list[float], start_idx: int, gain: float = 0.42) -> None:
    dur_samples = int(0.045 * SAMPLE_RATE)
    for i in range(dur_samples):
        idx = start_idx + i
        if idx >= len(buf):
            break
        t = i / SAMPLE_RATE
        env = math.exp(-t * 145.0)
        tone = math.sin(2 * math.pi * 1680.0 * t) * 0.55 + math.sin(2 * math.pi * 3420.0 * t) * 0.45
        buf[idx] += tone * env * gain


def _mix_chime(buf: list[float], start_idx: int, gain: float = 0.28) -> None:
    dur_samples = int(0.42 * SAMPLE_RATE)
    for i in range(dur_samples):
        idx = start_idx + i
        if idx >= len(buf):
            break
        t = i / SAMPLE_RATE
        env = min(1.0, t / 0.006) * math.exp(-t * 8.5)
        tone = 0.65 * math.sin(2 * math.pi * 587.33 * t) + 0.35 * math.sin(2 * math.pi * 880.0 * t)
        buf[idx] += tone * env * gain


def _mix_whoosh(buf: list[float], start_idx: int, dur_sec: float = 0.55, gain: float = 0.22) -> None:
    rng = random.Random(start_idx + 1337)
    dur_samples = max(1, int(dur_sec * SAMPLE_RATE))
    lp = 0.0
    for i in range(dur_samples):
        idx = start_idx + i
        if idx >= len(buf):
            break
        u = i / dur_samples
        env = math.sin(math.pi * u) ** 1.8
        alpha = 0.03 + 0.14 * env
        white = rng.uniform(-1.0, 1.0)
        lp = lp + alpha * (white - lp)
        buf[idx] += lp * env * gain


def synthesize_wav(
    duration: float,
    cues: list[dict[str, Any]],
    out_wav: Path,
    *,
    bed_gain: float = 0.012,
) -> dict[str, Any]:
    """Synthesize deterministic 48 kHz mono->stereo WAV from cue list."""
    total_samples = max(1, int(round(duration * SAMPLE_RATE)))
    buf = [0.0] * total_samples

    if bed_gain > 0:
        for i in range(total_samples):
            t = i / SAMPLE_RATE
            fade = min(1.0, t / 0.35, max(0.0, (duration - t) / 0.45))
            buf[i] += (
                0.7 * math.sin(2 * math.pi * 65.41 * t) + 0.3 * math.sin(2 * math.pi * 130.81 * t)
            ) * bed_gain * fade

    for cue in cues:
        t_sec = max(0.0, min(duration, float(cue.get("t", 0.0))))
        kind = str(cue.get("kind", "click")).lower()
        gain = float(cue.get("gain", 0.0) or 0.0)
        start_idx = int(round(t_sec * SAMPLE_RATE))
        if kind == "click":
            _mix_click(buf, start_idx, gain=gain or 0.42)
        elif kind == "chime":
            _mix_chime(buf, start_idx, gain=gain or 0.28)
        elif kind == "whoosh":
            _mix_whoosh(buf, start_idx, dur_sec=float(cue.get("duration", 0.55)), gain=gain or 0.22)

    peak = max((abs(x) for x in buf), default=0.0)
    scale = min(1.0, 0.89 / peak) if peak > 0.89 else 1.0

    pcm = bytearray()
    for sample in buf:
        val = max(-32767, min(32767, int(round(sample * scale * 32767.0))))
        pcm.extend(struct.pack("<hh", val, val))

    out_wav.parent.mkdir(parents=True, exist_ok=True)
    with wave.open(str(out_wav), "wb") as wf:
        wf.setnchannels(2)
        wf.setsampwidth(2)
        wf.setframerate(SAMPLE_RATE)
        wf.writeframes(bytes(pcm))

    return {"samples": total_samples, "duration": duration, "cue_count": len(cues), "raw_peak": round(peak, 4)}


def normalize_ebu_r128(in_wav: Path, out_wav: Path, target_lufs: float = -16.0) -> dict[str, Any]:
    """Level audio to EBU R128 broadcast loudness using ffmpeg loudnorm."""
    cmd = [
        "ffmpeg",
        "-y",
        "-i",
        str(in_wav),
        "-af",
        f"loudnorm=I={target_lufs}:TP=-1.5:LRA=11:print_format=json",
        "-ar",
        str(SAMPLE_RATE),
        "-ac",
        "2",
        "-c:a",
        "pcm_s16le",
        str(out_wav),
    ]
    proc = subprocess.run(cmd, capture_output=True, text=True, check=True)
    m = re.search(r"\{[\s\S]*\"input_i\"[\s\S]*?\}", proc.stderr)
    stats = json.loads(m.group(0)) if m else {}
    return {
        "target_lufs": target_lufs,
        "output_i": stats.get("output_i"),
        "output_tp": stats.get("output_tp"),
        "output_lra": stats.get("output_lra"),
    }


def _write_png_rgb(path: Path, width: int, height: int, pixels: bytearray) -> None:
    def chunk(tag: bytes, data: bytes) -> bytes:
        crc = zlib.crc32(tag + data) & 0xFFFFFFFF
        return struct.pack("!I", len(data)) + tag + data + struct.pack("!I", crc)

    raw_rows = bytearray()
    stride = width * 3
    for y in range(height):
        raw_rows.append(0)
        raw_rows.extend(pixels[y * stride : (y + 1) * stride])

    ihdr = struct.pack("!IIBBBBB", width, height, 8, 2, 0, 0, 0)
    png = b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", ihdr) + chunk(b"IDAT", zlib.compress(bytes(raw_rows), 6)) + chunk(b"IEND", b"")
    path.write_bytes(png)


def render_sound_sheet_png(
    wav_path: Path,
    cues: list[dict[str, Any]],
    chapters: list[dict[str, Any]],
    duration: float,
    out_png: Path,
    *,
    width: int = 1200,
    height: int = 320,
) -> None:
    """Render an inspectable dark Sound Sheet PNG (waveform + cue markers + chapters)."""
    with wave.open(str(wav_path), "rb") as wf:
        n_frames = wf.getnframes()
        n_ch = wf.getnchannels()
        raw = wf.readframes(n_frames)
    samples = struct.unpack(f"<{n_frames * n_ch}h", raw)[::n_ch]

    # Fill dark Pattern 26 ground (#0B0C0E)
    pixels = bytearray([11, 12, 14] * (width * height))

    def set_px(x: int, y: int, rgb: tuple[int, int, int]) -> None:
        if 0 <= x < width and 0 <= y < height:
            i = (y * width + x) * 3
            pixels[i : i + 3] = bytes(rgb)

    def fill_rect(x0: int, y0: int, x1: int, y1: int, rgb: tuple[int, int, int]) -> None:
        for y in range(max(0, y0), min(height, y1)):
            for x in range(max(0, x0), min(width, x1)):
                set_px(x, y, rgb)

    # Inner plane (#141517) + border (#2A2D34)
    pad_x, pad_top, pad_bot = 40, 36, 44
    fill_rect(pad_x, pad_top, width - pad_x, height - pad_bot, (20, 21, 23))
    for x in range(pad_x, width - pad_x):
        set_px(x, pad_top, (42, 45, 52))
        set_px(x, height - pad_bot, (42, 45, 52))
    mid_y = (pad_top + (height - pad_bot)) // 2
    for x in range(pad_x, width - pad_x, 4):
        set_px(x, mid_y, (55, 58, 66))

    plot_w = width - 2 * pad_x
    plot_h = (height - pad_top - pad_bot) // 2 - 12

    # Chapter boundary lines (muted cool ink)
    for ch in chapters:
        end_t = float(ch.get("end", 0.0))
        if 0 < end_t < duration:
            cx = pad_x + int((end_t / max(0.001, duration)) * plot_w)
            for y in range(pad_top + 2, height - pad_bot - 2, 3):
                set_px(cx, y, (80, 120, 160))

    # Waveform peak bars per x pixel
    step = max(1, len(samples) // max(1, plot_w))
    for px_i in range(plot_w):
        s0 = px_i * step
        chunk_s = samples[s0 : s0 + step]
        if not chunk_s:
            continue
        peak_val = max(abs(v) for v in chunk_s) / 32767.0
        bar_h = max(1, int(peak_val * plot_h))
        x = pad_x + px_i
        color = (242, 242, 240) if peak_val < 0.75 else (255, 214, 10)
        fill_rect(x, mid_y - bar_h, x + 1, mid_y + bar_h + 1, color)

    # Cue onset markers (yellow=click, cyan=chime, crimson=whoosh)
    cue_colors = {"click": (255, 214, 10), "chime": (56, 189, 248), "whoosh": (220, 20, 60)}
    for cue in cues:
        t_sec = float(cue.get("t", 0.0))
        cx = pad_x + int((t_sec / max(0.001, duration)) * plot_w)
        col = cue_colors.get(str(cue.get("kind", "click")).lower(), (255, 214, 10))
        fill_rect(cx - 1, pad_top + 2, cx + 1, height - pad_bot - 2, col)
        fill_rect(cx - 4, pad_top - 10, cx + 4, pad_top - 2, col)

    # Timeline ticks at bottom (every 1s)
    sec_step = 1 if duration <= 20 else 2
    for s in range(0, int(math.ceil(duration)) + 1, sec_step):
        tx = pad_x + int((s / max(0.001, duration)) * plot_w)
        fill_rect(tx, height - pad_bot + 1, tx + 1, height - pad_bot + 10, (140, 144, 152))

    out_png.parent.mkdir(parents=True, exist_ok=True)
    _write_png_rgb(out_png, width, height, pixels)


def build_audio_and_sheet(project_dir: Path, scene: dict[str, Any]) -> dict[str, Any]:
    """Generate normalized master.wav and inspectable sound-sheet.png for a demo project."""
    duration = float(scene.get("duration", 10.0))
    audio_cfg = scene.get("audio") or {}
    cues = list(audio_cfg.get("cues") or [])
    if not cues and audio_cfg.get("auto_chapter_cues", True):
        # Auto-seed subtle chimes on chapter transitions + whooshes on wide camera moves
        prev_end = 0.0
        for ch in scene.get("chapters") or []:
            if prev_end > 0:
                cues.append({"t": prev_end, "kind": "chime"})
            prev_end = float(ch.get("end", duration))
        kfs = scene.get("keyframes") or []
        for prev, curr in zip(kfs, kfs[1:]):
            if math.dist(prev["cam"], curr["cam"]) >= 3.0:
                cues.append({"t": float(prev["t"]), "kind": "whoosh", "duration": min(0.7, float(curr["t"]) - float(prev["t"]))})

    raw_wav = project_dir / "audio_raw.wav"
    master_wav = project_dir / "master.wav"
    sheet_png = project_dir / "sound-sheet.png"

    synth_info = synthesize_wav(
        duration,
        cues,
        raw_wav,
        bed_gain=float(audio_cfg.get("bed_gain", 0.012)),
    )
    loud_info = normalize_ebu_r128(raw_wav, master_wav, target_lufs=float(audio_cfg.get("target_lufs", -16.0)))
    raw_wav.unlink(missing_ok=True)

    render_sound_sheet_png(master_wav, cues, scene.get("chapters") or [], duration, sheet_png)
    return {
        "master_wav": str(master_wav),
        "sound_sheet_png": str(sheet_png),
        "synth": synth_info,
        "loudness": loud_info,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="Bounce deterministic audio + Sound Sheet PNG for demo-video.")
    parser.add_argument("--dir", required=True, help="Project directory containing scene.json")
    args = parser.parse_args()
    project_dir = Path(args.dir).expanduser().resolve()
    scene = json.loads((project_dir / "scene.json").read_text(encoding="utf-8"))
    info = build_audio_and_sheet(project_dir, scene)
    print(json.dumps(info, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
