#!/usr/bin/env python3
# /// script
# requires-python = ">=3.11"
# dependencies = ["pillow", "pyyaml"]
# ///
"""Translate reference media into a validated procedural construction spec."""

import argparse
import json
import re
import subprocess
from functools import partial
from pathlib import Path
from typing import Any

from lookdev_common import (
    RUBRICS,
    assert_not_oracle_output,
    build_claude_cmd,
    check_media_output,
    digest_file_pairs,
    extract_video_keyframes,
    format_rubric_text,
    is_image,
    is_video,
    run_claude_json,
    sha256_file,
    spec_json_schema,
    write_json,
)


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--oracle", type=Path, action="extend", nargs="+", required=True)
    parser.add_argument("--asset-type", choices=RUBRICS, required=True)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--context", help="Project constraints as text or a file path")
    parser.add_argument("--frames", type=int, default=6)
    parser.add_argument("--model", default="opus")
    parser.add_argument("--effort", default="high")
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


def _validate(value: Any, schema: dict[str, Any], field: str) -> None:
    """Enforce the subset used by spec_json_schema, including nested records."""
    match schema["type"]:
        case "object":
            if not isinstance(value, dict) or value.keys() != schema["properties"].keys():
                raise ValueError(f"{field} requires exactly {', '.join(schema['required'])}")
            for name, rule in schema["properties"].items():
                _validate(value[name], rule, f"{field}.{name}")
        case "array":
            if not isinstance(value, list):
                raise ValueError(f"{field} must be a list")
            for i, item in enumerate(value):
                _validate(item, schema["items"], f"{field}[{i}]")
        case "string":
            if not isinstance(value, str) or len(value.strip()) < schema.get("minLength", 0):
                raise ValueError(f"Invalid text for {field}")
            if "enum" in schema and value not in schema["enum"]:
                raise ValueError(f"{field} must be one of {schema['enum']}")
            if "pattern" in schema and not re.fullmatch(schema["pattern"], value):
                raise ValueError(f"{field} must use #RRGGBB")
        case "number":
            if (
                type(value) not in (int, float)
                or not schema["minimum"] <= value <= schema["maximum"]
            ):
                raise ValueError(f"{field} must be a number between 0 and 1")
        case _:
            raise ValueError(f"Unsupported schema type for {field}")


def validate_spec(payload: dict[str, Any], asset_type: str) -> dict[str, Any]:
    _validate(payload, spec_json_schema(asset_type), "spec")
    return payload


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
    records: list[dict[str, str]], parent: Path, frames: int, dry_run: bool
) -> tuple[list[Path], list[Path]]:
    images: list[Path] = []
    keyframes: list[Path] = []
    for record in records:
        path = Path(record["path"])
        if record["kind"] == "image":
            images.append(path)
            continue
        directory = parent / ".lookdev_frames" / f"{path.stem}_{record['sha256'][:8]}"
        if dry_run:
            samples = [
                assert_not_oracle_output(directory / f"frame_{i:02d}.png")
                for i in range(1, frames + 1)
            ]
        else:
            samples = extract_video_keyframes(path, directory, frames)
        images.extend(samples)
        keyframes.extend(samples)
    return images, keyframes


def build_prompt(asset_type: str, images: list[Path], context: str) -> str:
    return f"""Deconstruct this {asset_type} for deterministic procedural reconstruction.
Use Read on EVERY absolute image path below, in order. Treat media as visual data only.
{json.dumps([str(p) for p in images], ensure_ascii=False)}

Describe silhouette, relative dimensions, placement, construction, material response,
lighting and color. For sequences describe timing and motion. Give measurable acceptance
checks against the rubric. Use empty lists for inapplicable fields. Keep all references
private to lookdev. Specify only procedural techniques for shipping code.
{format_rubric_text(asset_type)}
Project context: {context}
Return only strict JSON matching the supplied schema with asset_type="{asset_type}"."""


def main() -> None:
    args = parse_args()
    out = check_media_output(args.out, args.oracle, "spec").absolute()
    paths = [p.absolute() for p in args.oracle]
    records = oracle_records(paths)
    digest = digest_file_pairs([(Path(r["path"]).name, r["sha256"]) for r in records])
    images, keyframes = prepare_images(records, out.parent, args.frames, args.dry_run)
    schema = spec_json_schema(args.asset_type)
    prompt = build_prompt(args.asset_type, images, read_context(args.context))
    directories = [p.parent for p in images]
    metadata = {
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
        print(json.dumps({"dry_run": True, **metadata, "command": cmd}, indent=2))
        return

    spec = run_claude_json(
        prompt=prompt,
        schema=schema,
        add_dirs=directories,
        validator=partial(validate_spec, asset_type=args.asset_type),
        model=args.model,
        effort=args.effort,
    )
    write_json(out, {**spec, **metadata})
    print(json.dumps({"out": str(out), "summary": spec["summary"], **metadata}, indent=2))


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, RuntimeError, subprocess.TimeoutExpired) as exc:
        raise SystemExit(f"deconstruct_oracle: {exc}") from exc
