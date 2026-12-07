#!/usr/bin/env python3
"""Deterministic blind-labeling, DQ enforcement, and weighted scoring for /kaggle."""

from __future__ import annotations

import argparse
import json
import random
import string
import sys
from pathlib import Path
from typing import Any

RUBRICS: dict[str, dict[str, float]] = {
    "systems": {
        "correctness": 0.35,
        "architecture": 0.25,
        "verification": 0.20,
        "performance": 0.10,
        "maintainability": 0.10,
    },
    "ui": {
        "visual_craft": 0.30,
        "responsive": 0.25,
        "interaction": 0.20,
        "spec_fidelity": 0.15,
        "code_cleanliness": 0.10,
    },
    "hybrid": {
        "correctness": 0.25,
        "architecture": 0.15,
        "verification": 0.10,
        "visual_craft": 0.20,
        "responsive": 0.15,
        "interaction": 0.15,
    },
    "perf": {
        "speedup": 0.40,
        "correctness": 0.30,
        "rigor": 0.15,
        "simplicity": 0.15,
    },
    "cli": {
        "accuracy": 0.35,
        "ergonomics": 0.25,
        "tests": 0.25,
        "footprint": 0.15,
    },
}


def validate_weights(weights: dict[str, float]) -> dict[str, float]:
    if not weights:
        raise ValueError("Rubric weights must not be empty.")
    total = sum(weights.values())
    if abs(total - 1.0) > 1e-6:
        raise ValueError(f"Rubric weights must sum to 1.0, got {total:.6f}.")
    for axis, w in weights.items():
        if w <= 0:
            raise ValueError(f"Weight for axis '{axis}' must be positive, got {w}.")
    return weights


def resolve_weights(preset: str | None, custom_weights: dict[str, float] | None) -> dict[str, float]:
    if custom_weights is not None:
        return validate_weights(custom_weights)
    if preset not in RUBRICS:
        valid = ", ".join(sorted(RUBRICS))
        raise ValueError(f"Unknown preset '{preset}'. Choose from: {valid}.")
    return dict(RUBRICS[preset])


def blind_entries(submissions: list[dict[str, Any]], seed: int | None = None) -> dict[str, Any]:
    """Shuffle submissions and strip identifying metadata/paths for blind judging."""
    if not submissions:
        raise ValueError("submissions must be non-empty.")
    if len(submissions) > 26:
        raise ValueError("At most 26 entries supported per round.")

    rng = random.Random(seed)
    indices = list(range(len(submissions)))
    rng.shuffle(indices)

    blind_packet: list[dict[str, Any]] = []
    key_map: dict[str, str] = {}

    stripped_keys = {
        "competitor_id",
        "model",
        "branch",
        "worktree",
        "worktree_path",
        "author",
        "agent",
    }

    for pos, idx in enumerate(indices):
        raw = submissions[idx]
        label = f"Entry {string.ascii_uppercase[pos]}"
        comp_id = str(raw.get("competitor_id", f"competitor-{idx + 1}"))
        key_map[label] = comp_id
        sanitized = {k: v for k, v in raw.items() if k not in stripped_keys}
        sanitized["blind_id"] = label
        blind_packet.append(sanitized)

    return {"seed": seed, "blind_packet": blind_packet, "key_map": key_map}


def score_round(payload: dict[str, Any]) -> dict[str, Any]:
    """Compute weighted totals, enforce hard DQ gates, rank entries, and detect stalls."""
    weights = resolve_weights(payload.get("preset"), payload.get("weights"))
    passing_score = float(payload.get("passing_score", 9.0))
    stall_delta = float(payload.get("stall_delta", 0.05))
    stall_ceiling = float(payload.get("stall_ceiling", 8.6))
    round_num = int(payload.get("round", 1))
    entries = payload.get("entries", [])
    if not entries:
        raise ValueError("entries must be non-empty.")

    scored: list[dict[str, Any]] = []

    for entry in entries:
        blind_id = str(entry["blind_id"])
        comp_id = str(entry.get("competitor_id", blind_id))
        prev_score = entry.get("previous_score")
        prev_val = float(prev_score) if prev_score is not None else None

        dq_reasons: list[str] = list(entry.get("dq_reasons") or [])
        dq = not bool(entry.get("dq_passed", True))

        judge_scores = entry.get("judge_scores") or []
        axis_buckets: dict[str, list[float]] = {axis: [] for axis in weights}
        blockers: list[str] = []
        nits: list[str] = []
        defects: list[str] = []
        steal_ideas: list[str] = []
        unclosed_blockers: list[str] = []

        for js in judge_scores:
            if js.get("dq_failed"):
                dq = True
                dq_reasons.extend(js.get("dq_reasons") or [f"DQ by {js.get('judge', 'judge')}"])
            for axis, val in (js.get("axes") or {}).items():
                if axis not in weights:
                    raise ValueError(f"Unknown rubric axis '{axis}' scored for {blind_id}.")
                score_f = float(val)
                if not (0.0 <= score_f <= 10.0):
                    raise ValueError(f"Score for '{axis}' on {blind_id} out of range [0, 10]: {score_f}")
                axis_buckets[axis].append(score_f)
            js_blockers = list(js.get("blockers") or [])
            js_nits = list(js.get("nits") or [])
            js_defects = list(js.get("defects") or [])
            blockers.extend(js_blockers)
            nits.extend(js_nits)
            # Keep unified `defects` populated for backwards compatibility with callers/viewers.
            defects.extend(js_defects if js_defects else [*js_blockers, *js_nits])
            steal_ideas.extend(js.get("steal_ideas") or [])
            unclosed_blockers.extend(js.get("unclosed_blockers") or [])

        merged_axes: dict[str, float] = {}
        if dq:
            total = 0.0
            for axis, vals in axis_buckets.items():
                merged_axes[axis] = round(sum(vals) / len(vals), 2) if vals else 0.0
        else:
            missing = [axis for axis, vals in axis_buckets.items() if not vals]
            if missing:
                raise ValueError(f"Missing judge scores for {blind_id} on axes: {', '.join(missing)}")
            total_raw = 0.0
            for axis, weight in weights.items():
                avg = sum(axis_buckets[axis]) / len(axis_buckets[axis])
                merged_axes[axis] = round(avg, 2)
                total_raw += avg * weight
            total = round(total_raw, 2)

        delta = round(total - prev_val, 2) if prev_val is not None else None
        # Avoid false-positive resets on small cross-judge noise near the passing bar (e.g., 8.93 -> 8.91).
        low_score_stagnation = (
            prev_val is not None and total < stall_ceiling and delta is not None and delta <= stall_delta
        )
        repeated_blockers = len(unclosed_blockers) >= 2 and total < passing_score
        stalled = bool((not dq) and total < passing_score and (low_score_stagnation or repeated_blockers))

        scored.append(
            {
                "blind_id": blind_id,
                "competitor_id": comp_id,
                "dq": dq,
                "dq_reasons": dq_reasons,
                "axes": merged_axes,
                "total_score": total,
                "previous_score": prev_val,
                "score_delta": delta,
                "stalled": stalled,
                "passed_bar": (not dq) and total >= passing_score,
                "blockers": blockers,
                "nits": nits,
                "unclosed_blockers": unclosed_blockers,
                "defects": defects,
                "steal_ideas": steal_ideas,
            }
        )

    scored.sort(key=lambda r: (not r["dq"], r["total_score"], r["blind_id"]), reverse=True)
    for rank, item in enumerate(scored, start=1):
        item["rank"] = rank

    top = scored[0]
    winner_reached = bool(top["passed_bar"])

    return {
        "round": round_num,
        "passing_score": passing_score,
        "weights": weights,
        "winner_reached": winner_reached,
        "winner": top if winner_reached else None,
        "leaderboard": scored,
        "blind_markdown": render_markdown(round_num, scored, weights, passing_score, unmasked=False),
        "unmasked_markdown": render_markdown(round_num, scored, weights, passing_score, unmasked=True),
    }


def render_markdown(
    round_num: int,
    leaderboard: list[dict[str, Any]],
    weights: dict[str, float],
    passing_score: float,
    *,
    unmasked: bool,
) -> str:
    axes = list(weights.keys())
    id_header = "Competitor" if unmasked else "Entry"
    header = ["Rank", id_header, "Total", "Status", *axes]
    lines = [
        f"### Round {round_num} Leaderboard (bar: >= {passing_score:.1f}/10, 0 DQs)",
        "",
        "| " + " | ".join(header) + " |",
        "| " + " | ".join(["---"] * len(header)) + " |",
    ]
    for row in leaderboard:
        label = f"{row['competitor_id']} ({row['blind_id']})" if unmasked else row["blind_id"]
        if row["dq"]:
            status = "DQ"
        elif row["passed_bar"]:
            status = "WINNER"
        elif row["stalled"]:
            status = "STALLED (reset)"
        else:
            status = "ITERATE"
        delta_str = ""
        if row["score_delta"] is not None:
            sign = "+" if row["score_delta"] >= 0 else ""
            delta_str = f" ({sign}{row['score_delta']:.2f})"
        total_str = f"{row['total_score']:.2f}{delta_str}"
        axis_vals = [f"{row['axes'].get(a, 0.0):.1f}" for a in axes]
        lines.append("| " + " | ".join([str(row["rank"]), label, total_str, status, *axis_vals]) + " |")
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Deterministic blind-labeling and scoring for /kaggle.")
    sub = parser.add_subparsers(dest="cmd", required=True)

    sub.add_parser("rubrics", help="Print built-in domain rubric presets.")

    p_blind = sub.add_parser("blind", help="Shuffle submissions and assign blind Entry A/B/C labels.")
    p_blind.add_argument("input", help="JSON file with submissions list (or '-' for stdin).")
    p_blind.add_argument("--seed", type=int, default=None, help="Optional RNG seed for reproducibility.")

    p_score = sub.add_parser("score", help="Score a judged round with DQ enforcement and ranking.")
    p_score.add_argument("input", help="JSON file with round payload (or '-' for stdin).")
    p_score.add_argument("--markdown", action="store_true", help="Print unmasked leaderboard markdown only.")
    p_score.add_argument("--blind-markdown", action="store_true", help="Print blind leaderboard markdown only.")

    args = parser.parse_args(argv)

    if args.cmd == "rubrics":
        print(json.dumps(RUBRICS, indent=2))
        return 0

    raw_text = sys.stdin.read() if args.input == "-" else Path(args.input).read_text(encoding="utf-8")
    data = json.loads(raw_text)

    if args.cmd == "blind":
        submissions = data["submissions"] if isinstance(data, dict) else data
        result = blind_entries(submissions, seed=args.seed)
        print(json.dumps(result, indent=2))
        return 0

    if args.cmd == "score":
        result = score_round(data)
        if args.blind_markdown:
            print(result["blind_markdown"])
        elif args.markdown:
            print(result["unmasked_markdown"])
        else:
            print(json.dumps(result, indent=2))
        return 0

    return 1


if __name__ == "__main__":
    raise SystemExit(main())
