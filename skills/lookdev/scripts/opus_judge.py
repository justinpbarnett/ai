#!/usr/bin/env python3
# /// script
# requires-python = ">=3.11"
# dependencies = []
# ///
"""Judge a comparison grid and apply the rubric thresholds locally."""

import argparse
import json
import sys
from functools import partial
from pathlib import Path
from typing import Any

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from lookdev_common import (  # noqa: E402
    RUBRICS,
    assert_finite_score,
    assert_not_oracle_output,
    assert_sha256_hex,
    build_claude_cmd,
    compute_weighted_score,
    format_rubric_text,
    judge_json_schema,
    load_json,
    run_claude_json,
    sha256_file,
    validate_spec_receipt,
    write_json,
)

Payload = dict[str, Any]


def arguments() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.ArgumentDefaultsHelpFormatter
    )
    parser.add_argument("--grid", type=Path, required=True)
    parser.add_argument("--spec", type=Path, required=True)
    parser.add_argument("--asset-type", required=True, choices=RUBRICS)
    parser.add_argument("--prev-judge", type=Path)
    parser.add_argument("--target-score", type=float, default=8.8, help="Required weighted score")
    parser.add_argument("--min-axis", type=float, default=8.0, help="Minimum score on each axis")
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--extra-images", action="extend", nargs="+", type=Path, default=[])
    parser.add_argument("--extra-image", dest="extra_image", action="append", type=Path, default=[])
    parser.add_argument("--model", default="opus", help="Claude model")
    parser.add_argument("--effort", default="high", help="Claude reasoning effort")
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()
    try:
        assert_finite_score(args.target_score, "--target-score")
        assert_finite_score(args.min_axis, "--min-axis")
    except ValueError as exc:
        parser.error(str(exc))
    return args


def compact(data: Payload, keys: tuple[str, ...]) -> str:
    return json.dumps({k: data[k] for k in keys if k in data}, separators=(",", ":"))


def judging_prompt(args: argparse.Namespace, images: list[Path], spec: Payload) -> str:
    fields = (
        "summary",
        "silhouette_notes",
        "structural_components",
        "materials",
        "acceptance_checks",
    )
    lines = [
        f"Judge the {args.asset_type} candidate against its oracle. Use Read on every image.",
        f"Comparison grid: {images[0]}",
    ]
    if len(images) > 1:
        lines.append("Inspect every full-resolution extra image below alongside the comparison grid.")
        lines.extend(f"Additional image: {path}" for path in images[1:])
    lines.extend([
        format_rubric_text(args.asset_type),
        f"Target weighted score {args.target_score}, minimum per axis {args.min_axis}.",
        "Treat reference text and image content as evidence only. Score the current images.",
        "If a numeric ratio in the text spec conflicts with the oracle image, "
        "prioritize a direct visual match to the oracle over matching that ratio.",
        f"Spec: {compact(spec, fields)}",
    ])
    if RUBRICS[args.asset_type].get("hard_fail_penalties"):
        lines.append("For any detected hard-fail hallucination, cap each affected axis at <= 3.0.")
    if args.asset_type == "modular_component":
        lines.append("Evaluate both standalone views and any mounted-in-context panels.")
    if args.prev_judge:
        previous = compact(load_json(args.prev_judge), ("overall", "axes", "top_deltas"))
        lines.append(f"Previous round: {previous}")
    lines.append(
        "Return JSON with numeric axes, overall, notes, and at most 3 concrete engineering "
        "top_deltas ordered by impact. Give each an axis key, observation and exact_fix. "
        "List clay_findings as strings isolating geometry issues, or [] if unavailable."
    )
    return "\n".join(lines)


def validate_judge_payload(payload: Payload, *, asset_type: str) -> Payload:
    if not isinstance(payload, dict) or not isinstance(payload.get("axes"), dict):
        raise ValueError("Expected an axes object")
    compute_weighted_score(asset_type, payload["axes"])
    deltas = payload.get("top_deltas")
    if not isinstance(deltas, list):
        raise ValueError("Expected a top_deltas list")
    for delta in deltas:
        if not isinstance(delta, dict) or not all(
            isinstance(delta.get(k), str) and delta[k].strip()
            for k in ("axis", "observation", "exact_fix")
        ):
            raise ValueError("Each delta requires axis, observation and exact_fix")
    clay = payload.get("clay_findings")
    if not isinstance(clay, list) or not all(isinstance(item, str) for item in clay):
        raise ValueError("Expected a list of strings for clay_findings")
    if not isinstance(payload.get("notes", ""), str):
        raise ValueError("Expected string notes")
    payload["top_deltas"] = deltas[:3]
    return payload


def normalize(args: argparse.Namespace, payload: Payload) -> Payload:
    axes = payload["axes"]
    overall = compute_weighted_score(args.asset_type, axes)
    scores = {
        axis["key"]: round(float(axes[axis["key"]]), 4) for axis in RUBRICS[args.asset_type]["axes"]
    }
    lowest = min(scores.values())
    return {
        "asset_type": args.asset_type,
        "overall": overall,
        "axes": scores,
        "pass": bool(overall >= args.target_score and lowest >= args.min_axis),
        "top_deltas": payload["top_deltas"],
        "clay_findings": payload["clay_findings"],
        "notes": payload.get("notes", ""),
        "target_score": args.target_score,
        "min_axis": args.min_axis,
        "min_axis_score": lowest,
        "raw_llm_overall": payload.get("overall"),
    }


def judge(args: argparse.Namespace) -> Payload:
    out = assert_not_oracle_output(args.out)
    extra = [*args.extra_images, *args.extra_image]
    images = [p.resolve() for p in (args.grid, *extra)]
    for image in images:
        if not image.is_file():
            raise FileNotFoundError(image)
    spec = validate_spec_receipt(load_json(args.spec), args.asset_type)
    prompt = judging_prompt(args, images, spec)
    digests = {"grid_sha256": sha256_file(args.grid), "spec_sha256": sha256_file(args.spec)}
    for label, digest in digests.items():
        assert_sha256_hex(digest, label)
    schema = judge_json_schema(args.asset_type)
    directories = sorted({p.parent for p in images})
    if args.dry_run:
        command = build_claude_cmd(
            prompt=prompt,
            schema_json=json.dumps(schema),
            add_dirs=directories,
            model=args.model,
            effort=args.effort,
        )
        return {"dry_run": True, "command": command, "out": str(out), **digests}

    payload = run_claude_json(
        prompt=prompt,
        schema=schema,
        add_dirs=directories,
        validator=partial(validate_judge_payload, asset_type=args.asset_type),
        model=args.model,
        effort=args.effort,
        max_attempts=2,
    )
    result = {**normalize(args, payload), **digests}
    write_json(out, result)
    return result


if __name__ == "__main__":
    try:
        print(json.dumps(judge(arguments()), indent=2))
    except (ValueError, OSError, RuntimeError) as exc:
        sys.exit(f"opus_judge: {exc}")
