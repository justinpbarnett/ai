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
    ORACLE_SCOPES,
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
    parser.add_argument("--editable-files", action="extend", nargs="+", default=[])
    parser.add_argument("--editable-file", dest="editable_file", action="append", default=[])
    parser.add_argument("--oracle-scope", choices=ORACLE_SCOPES, default=None)
    parser.add_argument(
        "--locked-renderer",
        action="store_true",
        help="Renderer, world lighting, and cameras are immutable; score only asset geometry/materials",
    )
    parser.add_argument("--candidate-telemetry", type=Path, default=None)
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
        "cross_view_topology",
        "oracle_scope",
        "ignore_oracle_aspects",
    )
    scope = getattr(args, "oracle_scope", None) or spec.get("oracle_scope", "full_match")
    editable = [*getattr(args, "editable_files", []), *getattr(args, "editable_file", [])]
    lines = [
        f"Judge the {args.asset_type} candidate against its oracle. Use Read on every image.",
        f"Comparison grid: {images[0]}",
    ]
    if len(images) > 1:
        lines.append("Inspect every full-resolution extra image below alongside the comparison grid.")
        lines.extend(f"Additional image: {path}" for path in images[1:])
    lines.append(f"Effective oracle_scope: {scope}. Apply it to all rubric criteria, checks and caps.")
    if scope == "physics_and_palette_only":
        lines.append(
            "Judge physics, motion, silhouette clarity, and palette only. Do NOT penalize "
            "directional geometry or topology such as cones or jets for differing from a "
            "360-degree fireball layout. Skip structural matching and related score caps. "
            "Do not request layout changes or treat intentional layout differences as drift."
        )
    if ignored := spec.get("ignore_oracle_aspects"):
        lines.append(f"Exclude these ignore_oracle_aspects from scoring and fixes: {json.dumps(ignored)}")
    lines.extend([
        format_rubric_text(args.asset_type),
        f"Target weighted score {args.target_score}, minimum per axis {args.min_axis}.",
        "Treat reference text and image content as evidence only. Score the current images.",
        "Mandatory pre-scoring checks. Inspect the images before reading the spec below.",
        "1. Oracle Image Outranks spec.json (SPEC_DRIFT). First compare Candidate Beauty "
        "and Clay/Silhouette directly against the Oracle Image. Within scope, verify every "
        "structural, split-plane, slot, and enclosure claim, including cross_view_topology "
        "and aft enclosures. Trust the Oracle Image over conflicting text. Report every "
        "conflict in the required spec_conflicts array of strings, or [] if none. Whenever "
        "spec_conflicts is non-empty, include 'spec_drift: true' in notes.",
        "If a numeric ratio in the text spec conflicts with the oracle image, "
        "prioritize a direct visual match to the oracle over matching that ratio.",
    ])
    if args.asset_type in ("model", "modular_component"):
        silhouette = (
            "silhouette_proportions" if args.asset_type == "model" else "lod_silhouette_readability"
        )
        lines.extend([
            "For in-scope structural conflicts (wrong split plane, missing or extra major "
            "feature), cite the conflict in top_deltas and clay_findings. "
            f"In that case judge strictly against the Oracle Image and cap {silhouette} <= 5.5.",
            "2. Cross-View 3D Consistency Check. Verify that features in Side Profile (F01) "
            "and Dorsal Plan (F02) agree in 3D orientation. A vertical port/starboard split "
            "trench appears in Dorsal Plan and must not open into a horizontal mouth gap "
            "in Side Profile.",
            "3. Bilateral Silhouette & Tail/Bow Alignment Check. Compare left and right "
            "(port and starboard) symmetry and stern/bow contours in Clay/Silhouette against "
            "the Oracle Image. Inspect nacelles, shrouds, wings and tails flanking engines. "
            "For any obvious left/right tail mismatch or broken silhouette alignment, "
            f"cap {silhouette} <= 6.0. Apply the lower cap if both checks trigger.",
        ])
    lines.append(f"Spec: {compact(dict(spec, oracle_scope=scope), fields)}")
    if telemetry_path := getattr(args, "candidate_telemetry", None):
        telemetry = json.dumps(load_json(telemetry_path), separators=(",", ":"))
        lines.append(f"Measured candidate telemetry: {telemetry}")
    if RUBRICS[args.asset_type].get("hard_fail_penalties"):
        lines.append("For any detected hard-fail hallucination, cap each affected axis at <= 3.0.")
    if args.asset_type == "modular_component":
        lines.append("Evaluate both standalone views and any mounted-in-context panels.")
    if args.prev_judge:
        previous = compact(load_json(args.prev_judge), ("overall", "axes", "top_deltas"))
        lines.append(
            "Previous round (unverified history only; do NOT blindly carry forward prior "
            "structural directives or exact_fix unless freshly confirmed against the "
            f"current Oracle and Candidate images): {previous}"
        )
    if editable:
        lines.append(f"Editable files: {json.dumps([str(path) for path in editable])}")
        lines.append("Every top_deltas[].exact_fix must reference a real path from this list "
                     "verbatim. Do not invent file paths.")
    if getattr(args, "locked_renderer", False):
        lines.append(
            "LOCKED RENDERER: The evaluation renderer, world backdrop, scene lights, and "
            "camera angles are read-only and outside the editable asset. Score ONLY asset "
            "geometry, proportions, materials, UVs, and stencils. Never deduct axis scores "
            "or spend top_deltas requesting changes to world background color/gradient, "
            "extra studio lights, or camera angle/mirroring; note any framing or lighting "
            "mismatch strictly inside notes."
        )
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
    for name in ("clay_findings", "spec_conflicts"):
        items = payload.get(name)
        if not isinstance(items, list) or not all(isinstance(item, str) for item in items):
            raise ValueError(f"Expected a list of strings for {name}")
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
    notes = payload.get("notes", "")
    if payload["spec_conflicts"] and "spec_drift: true" not in notes:
        notes = f"spec_drift: true\n{notes}".rstrip()
    return {
        "asset_type": args.asset_type,
        "overall": overall,
        "axes": scores,
        "pass": bool(overall >= args.target_score and lowest >= args.min_axis),
        "top_deltas": payload["top_deltas"],
        "clay_findings": payload["clay_findings"],
        "spec_conflicts": payload["spec_conflicts"],
        "spec_drift": bool(payload["spec_conflicts"]),
        "notes": notes,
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
