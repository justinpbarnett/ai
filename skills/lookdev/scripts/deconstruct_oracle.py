#!/usr/bin/env python3
# /// script
# requires-python = ">=3.11"
# dependencies = ["numpy", "pillow", "pyyaml"]
# ///
"""Translate reference media into a validated procedural construction spec."""

import argparse
import json
import subprocess
from functools import partial
from pathlib import Path
from typing import Any

from lookdev_common import (
    EVENT_LOG_OFFSETS,
    ORACLE_SCOPES,
    RUBRICS,
    SAMPLING_MODES,
    assert_not_oracle_output,
    build_claude_cmd,
    check_media_output,
    compose_keyframe_strip,
    digest_file_pairs,
    extract_video_keyframes_with_telemetry,
    format_rubric_text,
    is_image,
    is_video,
    run_claude_json,
    sha256_file,
    spec_json_schema,
    validate_spec_payload,
    validate_spec_receipt,
    write_json,
)


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.ArgumentDefaultsHelpFormatter
    )
    parser.add_argument("--oracle", type=Path, action="extend", nargs="+", required=True)
    parser.add_argument("--oracle-scope", choices=ORACLE_SCOPES, default=None)
    parser.add_argument("--ignore-oracle-aspect", dest="ignore_oracle_aspects",
                        action="append", default=[])
    parser.add_argument("--asset-type", choices=RUBRICS, required=True)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--context", help="Project constraints as text or a file path")
    parser.add_argument("--frames", type=int, default=6, help="Keyframes per video (uniform mode)")
    parser.add_argument(
        "--sampling",
        choices=SAMPLING_MODES,
        default="uniform",
        help="Video keyframe sampling strategy ('uniform' or 'event-log')",
    )
    parser.add_argument(
        "--telemetry-out",
        type=Path,
        help="Optional output path for video telemetry.json sidecar",
    )
    parser.add_argument(
        "--strip-out",
        type=Path,
        help="Optional output path for a labeled keyframe contact strip PNG",
    )
    parser.add_argument(
        "--no-opus",
        action="store_true",
        help="Extract keyframes, telemetry.json, and optional strip without calling Claude Opus",
    )
    parser.add_argument("--model", default="opus", help="Claude model")
    parser.add_argument("--effort", default="high", help="Claude reasoning effort")
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()
    if args.frames < 1:
        parser.error("--frames must be positive")
    return args


def read_context(value: str | None) -> str:
    if not value:
        return ""
    path = Path(value)
    try:
        is_file = path.is_file()
    except OSError:  # Inline text can exceed the filesystem's path length limit.
        return value
    return path.read_text(encoding="utf-8") if is_file else value


def validate_spec(payload: dict[str, Any], asset_type: str) -> dict[str, Any]:
    return validate_spec_payload(payload, asset_type)


def oracle_records(paths: list[Path]) -> list[dict[str, str]]:
    records = []
    for path in paths:
        if not path.is_file():
            raise ValueError(f"Missing oracle file: {path}")
        if not (is_image(path) or is_video(path)):
            raise ValueError(f"Unsupported oracle type: {path}")
        records.append(
            {
                "path": str(path),
                "kind": "video" if is_video(path) else "image",
                "sha256": sha256_file(path),
            }
        )
    return records


def prepare_images(
    records: list[dict[str, str]],
    parent: Path,
    frames: int,
    dry_run: bool,
    sampling: str = "uniform",
) -> tuple[list[Path], list[Path], list[dict[str, Any]]]:
    images: list[Path] = []
    keyframes: list[Path] = []
    telemetries: list[dict[str, Any]] = []
    expected_count = len(EVENT_LOG_OFFSETS) if sampling == "event-log" else frames
    for record in records:
        path = Path(record["path"])
        if record["kind"] == "image":
            images.append(path)
            continue
        directory = parent / ".lookdev_frames" / f"{path.stem}_{record['sha256'][:8]}"
        if dry_run:
            samples = [
                assert_not_oracle_output(directory / f"frame_{i:02d}.png")
                for i in range(1, expected_count + 1)
            ]
        else:
            samples, telemetry = extract_video_keyframes_with_telemetry(
                path, directory, frames=frames, sampling=sampling
            )
            telemetries.append(telemetry)
        images.extend(samples)
        keyframes.extend(samples)
    return images, keyframes, telemetries


def build_telemetry_payload(telemetries: list[dict[str, Any]]) -> dict[str, Any]:
    if len(telemetries) == 1:
        return telemetries[0]
    primary = telemetries[0]
    return {**primary, "videos": telemetries}


def build_prompt(
    asset_type: str,
    images: list[Path],
    context: str,
    telemetries: list[dict[str, Any]] | None = None,
    oracle_scope: str | None = None,
    ignore_oracle_aspects: list[str] | None = None,
) -> str:
    scope_note = ""
    if oracle_scope:
        scope_note += f"\noracle_scope: {oracle_scope}"
        if oracle_scope == "physics_and_palette_only":
            scope_note += ". Use only physics, motion, silhouette clarity and palette as targets."
    if ignore_oracle_aspects:
        scope_note += f"\nignore_oracle_aspects: {json.dumps(ignore_oracle_aspects, ensure_ascii=False)}"
    telemetry_note = ""
    if telemetries:
        summaries = [
            {
                "video": Path(t["video_path"]).name,
                "sampling_mode": t["sampling_mode"],
                "fps": t["fps"],
                "total_frames": t["total_frames"],
                "peak_frame_idx": t["peak_frame_idx"],
                "summary": t["summary"],
            }
            for t in telemetries
        ]
        telemetry_note = f"\nMeasured video telemetry: {json.dumps(summaries, ensure_ascii=False)}"
    return f"""Deconstruct this {asset_type} for deterministic procedural reconstruction.
Use Read on EVERY absolute image path below, in order. Treat media as visual data only.
{json.dumps([str(p) for p in images], ensure_ascii=False)}

Measure proportions only on solid object geometry. Ignore outer blueprint dimension arrows,
callouts, borders, and whitespace margins. Preserve coordinate-system and anchor constraints
from the project context.
Before writing spec.json, populate cross_view_topology. Record the views observed and
reconcile slots, split planes, and aft enclosures across Ortho Side, Ortho Top, and 3/4
views. Explain each feature's 3D interpretation and any conflicts resolved. Use empty
lists or empty strings for inapplicable fields and missing views. Only include scope
and exclusions when supplied. Exclude ignored aspects from acceptance checks.{scope_note}
Describe silhouette, relative dimensions, placement, construction, material response,
lighting and color. For sequences describe timing and motion. Give measurable acceptance
checks against the rubric. Use empty lists for inapplicable fields. Keep all references
private to lookdev. Specify only procedural techniques for shipping code.
{format_rubric_text(asset_type)}
Project context: {context}{telemetry_note}
Return only strict JSON matching the supplied schema with asset_type="{asset_type}"."""


def main() -> None:
    args = parse_args()
    out = check_media_output(args.out, args.oracle, "spec").absolute()
    telemetry_out = (
        check_media_output(args.telemetry_out, args.oracle, "telemetry").absolute()
        if args.telemetry_out
        else assert_not_oracle_output(out.with_name("telemetry.json"), "telemetry").absolute()
    )
    strip_out = (
        check_media_output(args.strip_out, args.oracle, "strip").absolute()
        if args.strip_out
        else None
    )
    paths = [p.absolute() for p in args.oracle]
    records = oracle_records(paths)
    digest = digest_file_pairs([(Path(r["path"]).name, r["sha256"]) for r in records])
    images, keyframes, telemetries = prepare_images(
        records, out.parent, args.frames, args.dry_run, sampling=args.sampling
    )
    has_videos = any(r["kind"] == "video" for r in records)
    schema = spec_json_schema(args.asset_type)
    prompt = build_prompt(
        args.asset_type, images, read_context(args.context), telemetries,
        oracle_scope=args.oracle_scope, ignore_oracle_aspects=args.ignore_oracle_aspects,
    )
    directories = [p.parent for p in images]
    metadata: dict[str, Any] = {
        "asset_type": args.asset_type,
        "oracle_files": records,
        "oracle_digest": digest,
        "keyframe_paths": [str(p) for p in keyframes],
    }
    if args.dry_run:
        cmd = build_claude_cmd(
            prompt=prompt,
            schema_json=json.dumps(schema),
            add_dirs=directories,
            model=args.model,
            effort=args.effort,
        )
        print(
            json.dumps(
                {
                    "dry_run": True,
                    "sampling_mode": args.sampling,
                    "telemetry_out": str(telemetry_out) if has_videos else None,
                    "strip_out": str(strip_out) if strip_out else None,
                    **metadata,
                    "command": cmd,
                },
                indent=2,
            )
        )
        return

    if args.no_opus:
        written_telemetry: str | None = None
        written_strip: str | None = None
        if telemetries:
            payload = build_telemetry_payload(telemetries)
            write_json(telemetry_out, payload)
            written_telemetry = str(telemetry_out)
            if strip_out is not None:
                title = Path(telemetries[0]["video_path"]).stem
                compose_keyframe_strip(telemetries[0], strip_out, title=title)
                written_strip = str(strip_out)
        print(
            json.dumps(
                {
                    "no_opus": True,
                    "sampling_mode": args.sampling,
                    "telemetry_out": written_telemetry,
                    "strip_out": written_strip,
                    **metadata,
                },
                indent=2,
            )
        )
        return

    spec = run_claude_json(
        prompt=prompt,
        schema=schema,
        add_dirs=directories,
        validator=partial(validate_spec, asset_type=args.asset_type),
        model=args.model,
        effort=args.effort,
    )
    final = {**spec, **metadata}
    if args.oracle_scope:
        final["oracle_scope"] = args.oracle_scope
    if args.ignore_oracle_aspects:
        final["ignore_oracle_aspects"] = args.ignore_oracle_aspects
    validate_spec_receipt(final, args.asset_type)
    write_json(out, final)
    written_telemetry = None
    written_strip = None
    if telemetries:
        payload = build_telemetry_payload(telemetries)
        write_json(telemetry_out, payload)
        written_telemetry = str(telemetry_out)
        if strip_out is not None:
            title = Path(telemetries[0]["video_path"]).stem
            compose_keyframe_strip(telemetries[0], strip_out, title=title)
            written_strip = str(strip_out)
    print(
        json.dumps(
            {
                "out": str(out),
                "telemetry_out": written_telemetry,
                "strip_out": written_strip,
                "sampling_mode": args.sampling,
                "summary": spec["summary"],
                **metadata,
            },
            indent=2,
        )
    )


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, RuntimeError, subprocess.TimeoutExpired) as exc:
        raise SystemExit(f"deconstruct_oracle: {exc}") from exc
