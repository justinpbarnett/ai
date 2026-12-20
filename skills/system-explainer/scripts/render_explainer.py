#!/usr/bin/env python3
"""Render deterministic explainer frames in parallel, silent unless --audio is set."""

from __future__ import annotations

import argparse
import io
import json
import multiprocessing
import os
import subprocess
import sys
import tempfile
import time
import wave
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

try:
    if __package__:
        from . import qa_gate as qa
    else:
        import qa_gate as qa
except ImportError:
    if __name__ != "__main__" or os.getenv("EXPLAINER_BOOTSTRAPPED"):
        raise
    os.execvpe(
        "uv",
        ["uv", "run", "--with", "playwright", "--with", "pillow", "--with", "numpy", "python3", *sys.argv],
        dict(os.environ, EXPLAINER_BOOTSTRAPPED="1"),
    )

import numpy as np
from PIL import Image

FFMPEG = ["ffmpeg", "-nostdin", "-y", "-v", "error"]
FASTSTART = ["-movflags", "+faststart"]
SR = 48000
FADE = 0.35


def compute_ssim(rgb_a, rgb_b):
    """Mean RGB SSIM using local 11x11 box statistics and 8-bit dynamic range."""
    a, b = np.asarray(rgb_a), np.asarray(rgb_b)
    if a.shape != b.shape:
        raise ValueError("SSIM inputs must have identical dimensions")
    # Bound working memory by processing the three channels independently.
    if a.ndim == 3:
        return float(np.mean([compute_ssim(a[..., i], b[..., i]) for i in range(a.shape[-1])]))
    a, b = a.astype(np.float64), b.astype(np.float64)

    def mean(image):
        for axis in (0, 1):
            padding = [(0, 0)] * image.ndim
            padding[axis] = (6, 5)
            sums = np.pad(image, padding, mode="reflect").cumsum(axis=axis)
            if axis == 0:
                image = (sums[11:] - sums[:-11]) / 11
            else:
                image = (sums[:, 11:] - sums[:, :-11]) / 11
        return image

    x, y = mean(a), mean(b)
    c1, c2 = (255 * 0.01) ** 2, (255 * 0.03) ** 2
    luminance = (2 * x * y + c1) / (x * x + y * y + c1)
    covariance = mean(a * b) - x * y
    variance_sum = mean(a * a + b * b) - x * x - y * y
    return float((luminance * (2 * covariance + c2) / (variance_sum + c2)).mean())


def _encoder(fps):
    return [
        "-c:v",
        "libx264",
        "-preset",
        "medium",
        "-crf",
        "17",
        "-pix_fmt",
        "yuv420p",
        "-g",
        str(fps),
        "-keyint_min",
        str(fps),
        "-sc_threshold",
        "0",
    ]


def render_shard_frames(
    html_path, aspect, w, h, fps, start_frame, end_frame, out_mp4, calm=False, capture_format="png"
):
    """Encode exactly [start_frame, end_frame), seeking by absolute episode time."""
    if not 0 <= start_frame < end_frame:
        raise ValueError("Empty or invalid shard")
    capture = {"type": "png"} if capture_format == "png" else {"type": "jpeg", "quality": 96}
    codec = "png" if capture_format == "png" else "mjpeg"
    cmd = [
        *FFMPEG,
        "-f",
        "image2pipe",
        "-vcodec",
        codec,
        "-framerate",
        str(fps),
        "-i",
        "pipe:0",
        "-an",
        *_encoder(fps),
        *FASTSTART,
        str(out_mp4),
    ]
    with qa.episode_page(html_path, aspect, w, h, calm) as (page, _):
        with subprocess.Popen(cmd, stdin=subprocess.PIPE) as proc:
            for i in range(start_frame, end_frame):
                qa.draw_frame(page, i / fps, w, h)
                proc.stdin.write(page.screenshot(**capture))
        if proc.returncode:
            raise subprocess.CalledProcessError(proc.returncode, cmd)


def _encode_shards(args, aspect, w, h, frames, shards, tmp):
    paths = [tmp / f"part-{i}.mp4" for i in range(shards)]
    boundaries = [frames * i // shards for i in range(shards + 1)]
    with ProcessPoolExecutor(max_workers=shards, mp_context=multiprocessing.get_context("spawn")) as pool:
        jobs = [
            pool.submit(
                render_shard_frames,
                args.html,
                aspect,
                w,
                h,
                args.fps,
                boundaries[i],
                boundaries[i + 1],
                path,
                args.calm,
                args.capture_format,
            )
            for i, path in enumerate(paths)
        ]
        for job in jobs:
            job.result()

    manifest = tmp / "concat.txt"
    # MP4 container durations can be rounded to milliseconds. Use exact frame
    # boundaries so concat does not introduce a timestamp jump at each cut.
    with manifest.open("w", encoding="ascii") as stream:
        for i, path in enumerate(paths):
            duration = (boundaries[i + 1] - boundaries[i]) / args.fps
            stream.write(f"file '{path.name}'\nduration {duration:.9f}\n")
    video = tmp / "joined.mp4"
    subprocess.run(
        [
            *FFMPEG,
            "-f",
            "concat",
            "-safe",
            "0",
            "-i",
            str(manifest),
            "-c",
            "copy",
            "-an",
            *FASTSTART,
            str(video),
        ],
        check=True,
    )
    return video


def synth_audio(duration, events, path):
    """Mix stereo procedural cues over a quiet harmonic bed at 48 kHz."""
    # Each voice has a duration, start and end frequency, amplitude and decay.
    voices = {
        "click": (0.045, 920, 620, 0.22, 55),
        "bid": (0.04, 1320, 1780, 0.14, 65),
        "saturated": (0.18, 660, 660, 0.18, 16),
        "salvo_rail": (0.18, 175, 44, 0.34, 18),
        "salvo_ac": (0.055, 420, 140, 0.16, 42),
        "impact": (0.15, 110, 34, 0.26, 22),
        "overkill": (0.14, 240, 70, 0.24, 26),
        "kill": (0.32, 95, 26, 0.38, 10),
        "focus_lock": (0.09, 880, 880, 0.22, 22),
        "wipe": (0.22, 320, 520, 0.15, 14),
    }
    voices["endcard"] = voices["wipe"]
    t = np.arange(round(duration * SR)) / SR
    bed = 0.01 * np.sin(2 * np.pi * 55 * t) + 0.005 * np.sin(2 * np.pi * 110 * t)
    mix = np.column_stack((bed, bed))

    def tone(start, pan, length, f0, f1, gain, decay):
        i = round(start * SR)
        if not 0 <= i < len(t):
            return
        u = t[: min(len(t) - i, round(length * SR))]
        phase = 2 * np.pi * (f0 * u + (f1 - f0) * u * u / (2 * length))
        signal = gain * np.sin(phase) * np.exp(-decay * u) * np.minimum(1, u / 0.004)
        mix[i : i + len(u)] += signal[:, None] * np.sqrt([0.5 * (1 - pan), 0.5 * (1 + pan)])

    for event in events:
        start, kind = event["t"], event["type"]
        pan = np.clip(event.get("pan", 0), -1, 1)
        tone(start, pan, *voices.get(kind, voices["click"]))
        if kind == "focus_lock":
            tone(start + 0.08, pan, 0.14, 1320, 1320, 0.24, 16)
        elif kind == "saturated":
            tone(start, pan, 0.18, 990, 990, 0.14, 16)

    mix /= max(1, np.abs(mix).max() / 0.9)
    with wave.open(str(path), "wb") as wav:
        wav.setparams((2, 2, SR, 0, "NONE", "NONE"))
        wav.writeframes((mix * 32767).astype("<i2").tobytes())


def _probe(path):
    data = subprocess.check_output(
        ["ffprobe", "-v", "error", "-show_streams", "-show_format", "-of", "json", str(path)]
    )
    return json.loads(data)


def _normalize_audio(inputs, filters, source):
    target = "loudnorm=I=-16:TP=-1.5:LRA=9"
    graph = ";".join([*filters, f"[{source}]{target}:print_format=json[measure]"])
    measured = subprocess.run(
        [
            "ffmpeg",
            "-nostdin",
            "-hide_banner",
            *inputs,
            "-filter_complex",
            graph,
            "-map",
            "[measure]",
            "-f",
            "null",
            "-",
        ],
        check=True,
        capture_output=True,
        text=True,
    ).stderr
    stats = json.loads(measured[measured.rfind("{") : measured.rfind("}") + 1])
    if stats["input_i"] == "-inf":
        return target
    return (
        f"{target}:measured_I={stats['input_i']}:measured_TP={stats['input_tp']}"
        f":measured_LRA={stats['input_lra']}:measured_thresh={stats['input_thresh']}"
        f":offset={stats['target_offset']}:linear=true"
    )


def _finish(video, clip, audio, w, h, fps, duration):
    if not clip and not audio:
        return video
    cmd = [*FFMPEG, "-i", str(video)]
    filters = []
    video_args = ["-map", "0:v", "-c:v", "copy"]
    if clip:
        cmd += ["-i", str(clip)]
        fade = min(FADE, duration)
        normalize = f"fps={fps},format=yuv420p,setsar=1,settb=AVTB,setpts=PTS-STARTPTS"
        filters.extend(
            [
                f"[0:v]{normalize}[base]",
                f"[1:v]scale={w}:{h}:force_original_aspect_ratio=decrease:force_divisible_by=2,"
                f"pad={w}:{h}:(ow-iw)/2:(oh-ih)/2:color=0x07080a,{normalize}[tail]",
                f"[base][tail]xfade=transition=fade:duration={fade}:offset={duration - fade}[v]",
            ]
        )
        video_args = ["-map", "[v]", *_encoder(fps)]

    audio_args = ["-an"]
    if audio:
        cmd += ["-i", str(audio)]
        index = 2 if clip else 1
        # Limit isolated transients before normalization so even a single
        # short click leaves enough headroom to reach the loudness target.
        mix = [f"[{index}:a]volume=2,alimiter=limit=0.0625:attack=2:release=40:latency=1[cues]"]
        source = "cues"
        if clip:
            has_audio = any(s["codec_type"] == "audio" for s in _probe(clip)["streams"])
            if has_audio:
                mix.append(
                    "[1:a]aresample=48000,aformat=channel_layouts=stereo,asetpts=PTS-STARTPTS[taila]"
                )
                mix.append(f"[{source}][taila]acrossfade=d={fade}[mixed]")
                source = "mixed"
            else:
                mix.append(f"[{source}]afade=t=out:st={duration - fade}:d={fade}[faded]")
                source = "faded"
        normalize = _normalize_audio(cmd[len(FFMPEG) :], mix, source)
        filters.extend(mix)
        filters.append(f"[{source}]{normalize},aresample=48000,apad[a]")
        audio_args = ["-map", "[a]", "-c:a", "aac", "-b:a", "192k", "-shortest"]
    result = video.with_name("finished.mp4")
    subprocess.run(
        [*cmd, "-filter_complex", ";".join(filters), *video_args, *audio_args, *FASTSTART, str(result)],
        check=True,
    )
    return result


def _extract_sheet(video, path, times, frames, fps, status):
    tiles = []
    for t in times:
        index = min(round(t * fps), frames - 1)
        png = subprocess.check_output(
            [
                *FFMPEG,
                "-ss",
                str(index / fps),
                "-i",
                str(video),
                "-frames:v",
                "1",
                "-an",
                "-f",
                "image2pipe",
                "-vcodec",
                "png",
                "pipe:1",
            ]
        )
        tiles.append((index / fps, Image.open(io.BytesIO(png)).convert("RGB")))
    qa.contact_sheet(path, tiles, status.upper().replace("_", " "))


def render_aspect(args, aspect):
    start = time.perf_counter()
    w, h = qa.SIZES[aspect]
    if args.preview:
        w, h = w // 2, h // 2
    tag = aspect.replace(":", "x")
    output = args.out / f"{args.html.resolve().parent.name}_{tag}.mp4"
    sheet = args.out / f"qa_contact_{tag}.jpg"
    if args.preview or args.skip_qa:
        status = "skipped_preview" if args.preview else "skipped"
        with qa.episode_page(args.html, aspect, w, h, args.calm) as (_, meta):
            times = qa.contact_times(meta)
    else:
        report = qa.run_qa_gate(args.html, args.out, aspect, args.calm, args.fps)
        if not report["passed"]:
            return dict(aspect=aspect, qa_status="failed", report=report)
        status = "passed"
        meta = report["meta"]

    frames = max(1, round(meta["duration"] * args.fps))
    shards = min(frames, args.shards)
    with tempfile.TemporaryDirectory(dir=args.out) as directory:
        tmp = Path(directory)
        video = _encode_shards(args, aspect, w, h, frames, shards, tmp)
        duration = frames / args.fps
        audio = None
        if args.audio:
            audio = tmp / "cues.wav"
            synth_audio(duration, meta.get("audioEvents", []), audio)
        final = _finish(video, args.splice_after, audio, w, h, args.fps, duration)
        info = _probe(final)
        streams = info["streams"]
        audio_count = sum(s["codec_type"] == "audio" for s in streams)
        if audio_count != int(args.audio):
            raise RuntimeError("Unexpected number of audio streams")
        video_stream = next(s for s in streams if s["codec_type"] == "video")
        encoded = int(video_stream["nb_frames"])
        if not args.splice_after and encoded != frames:
            raise RuntimeError(f"Expected {frames} frames, got {encoded}")
        if status != "passed":
            _extract_sheet(final, sheet, times, encoded, args.fps, status)
        final.replace(output)

    wall = time.perf_counter() - start
    return dict(
        wall_s=round(wall, 3),
        v1_baseline_s=55.0,
        speedup_vs_v1=round(55 / wall, 2),
        shards=shards,
        aspect=aspect,
        width=w,
        height=h,
        fps=args.fps,
        duration_s=float(video_stream["duration"]),
        frames=encoded,
        mp4=str(output),
        contact_sheet=str(sheet),
        qa_status=status,
        audio_streams=audio_count,
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("html", type=Path)
    parser.add_argument("--out", required=True, type=Path)
    parser.add_argument("--aspect", default="16:9")
    parser.add_argument("--fps", type=int, default=60)
    parser.add_argument("--shards", type=int, default=min(6, os.cpu_count() or 1))
    parser.add_argument("--preview", action="store_true")
    parser.add_argument("--calm", action="store_true")
    parser.add_argument("--audio", action="store_true")
    parser.add_argument("--skip-qa", action="store_true")
    parser.add_argument("--splice-after", type=Path)
    parser.add_argument("--capture-format", choices=("png", "jpeg"), default="png")
    args = parser.parse_args()
    if args.preview:
        args.fps = 15
    if args.fps <= 0 or args.shards <= 0:
        parser.error("fps and shards must be positive")
    args.out.mkdir(parents=True, exist_ok=True)
    try:
        results = [render_aspect(args, aspect) for aspect in qa.aspects(args.aspect)]
    except (ValueError, OSError, qa.PlaywrightError, subprocess.CalledProcessError) as exc:
        print(json.dumps({"error": str(exc)}))
        return 1
    print(json.dumps(results[0] if len(results) == 1 else results, indent=2))
    return int(any(r["qa_status"] == "failed" for r in results))


if __name__ == "__main__":
    sys.exit(main())
