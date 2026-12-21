#!/usr/bin/env python3
"""Deterministic seam classifier and blind cross-family Opus diff gate for /ship."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import subprocess
import sys
from pathlib import Path

BLIND_OPUS_PROMPT = (
    "You are a blind cross-family senior systems code reviewer (Opus). "
    "Review the attached unified git diff for REAL high/medium severity bugs, "
    "race conditions, security/lifecycle flaws, or broken invariants. Ignore style nits. "
    'Return strictly valid JSON: {"high_bugs": [{"file": "...", "symbol": "...", '
    '"title": "...", "why": "..."}], "medium_bugs": [{"file": "...", "symbol": "...", '
    '"title": "...", "why": "..."}], "overall_score_0_to_10": <number>, "ship_ready": <bool>}.'
)

MAX_REPAIR_BYTES = 15 * 1024


def classify_files(files: list[str], *, coupled: bool | None = None) -> dict[str, object]:
    cleaned = [f.strip() for f in files if f.strip()]
    dirs = {str(Path(f).parent) for f in cleaned}
    count = len(cleaned)
    if count <= 1:
        route = "single_high"
        reason = "single-file focused change"
    elif coupled is True or (coupled is None and count <= 4 and len(dirs) <= 2):
        route = "single_persistent"
        reason = f"{count} coupled files across {len(dirs)} dir(s); single context avoids cross-file drift"
    elif count >= 3 and len(dirs) >= 3 and coupled is not True:
        route = "parallel_high"
        reason = f"{count} files across {len(dirs)} disjoint directories; safe for parallel slices"
    else:
        route = "single_persistent"
        reason = f"{count} interacting files; default to single-context capped persistent"
    return {
        "route": route,
        "file_count": count,
        "dir_count": len(dirs),
        "reason": reason,
        "recommended_effort": "persistent" if route == "single_persistent" else "high",
        "max_wall_minutes": 60 if route == "single_persistent" else 20,
        "max_compactions": 2 if route == "single_persistent" else 0,
        "blind_opus_review_required": True,
    }


def extract_json_payload(raw: str) -> dict[str, object]:
    """Parse claude -p --output-format json envelope or raw fenced JSON."""
    text = raw.strip()
    try:
        outer = json.loads(text)
    except ValueError:
        outer = None
    if isinstance(outer, dict) and "high_bugs" in outer and "ship_ready" in outer:
        return outer
    if isinstance(outer, dict) and isinstance(outer.get("result"), str):
        text = outer["result"].strip()
    fence = re.search(r"```(?:json)?\s*(\{.*\})\s*```", text, re.S)
    if fence:
        text = fence.group(1)
    else:
        start = text.find("{")
        end = text.rfind("}")
        if start >= 0 and end > start:
            text = text[start : end + 1]
    parsed = json.loads(text)
    if not isinstance(parsed, dict):
        raise ValueError("Opus review payload is not a JSON object")
    for key in ("high_bugs", "medium_bugs", "overall_score_0_to_10", "ship_ready"):
        if key not in parsed:
            raise ValueError(f"Missing required key {key!r} in Opus review payload")
    return parsed


def build_repair_brief(review: dict[str, object], gate_cmd: str) -> str:
    lines = [
        "# Blind Cross-Family Repair Brief (1 Targeted Turn)",
        "",
        f"- **Blind Opus Score:** `{review.get('overall_score_0_to_10')}/10` | `ship_ready={review.get('ship_ready')}`",
        f"- **Required Verification Gate:** `{gate_cmd}`",
        "",
        "Fix every valid HIGH and MEDIUM defect below, add regression tests for each, and re-run the gate.",
        "",
    ]
    for label, key in (("HIGH Bugs", "high_bugs"), ("MEDIUM Bugs", "medium_bugs")):
        items = review.get(key) or []
        if not items:
            continue
        lines.append(f"## {label}")
        for idx, bug in enumerate(items, 1):
            if isinstance(bug, dict):
                lines.append(
                    f"{idx}. **`{bug.get('file', '?')}` (`{bug.get('symbol', '?')}`):** "
                    f"{bug.get('title', '')} - {bug.get('why', '')}"
                )
            else:
                lines.append(f"{idx}. {bug}")
        lines.append("")
    text = "\n".join(lines).rstrip() + "\n"
    raw = text.encode("utf-8")
    if len(raw) > MAX_REPAIR_BYTES:
        text = raw[: MAX_REPAIR_BYTES - 32].decode("utf-8", errors="ignore") + "\n\n[truncated to 15KB]\n"
    return text


def run_review(args: argparse.Namespace) -> int:
    if args.repair_round > 1:
        payload = {
            "status": "escalate",
            "reason": f"Repair cycle limit (1) exceeded (repair_round={args.repair_round}); escalate to user.",
        }
        Path(args.out).parent.mkdir(parents=True, exist_ok=True)
        Path(args.out).write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
        print(json.dumps(payload, indent=2))
        return 4
    repo = Path(args.repo).expanduser().resolve()
    diff_cmd = ["git", "-C", str(repo), "diff", args.base]
    if args.paths:
        diff_cmd.extend(["--", *args.paths])
    diff_proc = subprocess.run(diff_cmd, capture_output=True, text=True, check=False)
    if diff_proc.returncode != 0:
        print(f"git diff failed: {diff_proc.stderr.strip()}", file=sys.stderr)
        return 2
    diff_text = diff_proc.stdout
    diff_sha = hashlib.sha256(diff_text.encode("utf-8")).hexdigest()

    if args.dry_run:
        preview = {
            "dry_run": True,
            "repo": str(repo),
            "base": args.base,
            "gate_cmd": args.gate_cmd,
            "diff_bytes": len(diff_text.encode("utf-8")),
            "diff_sha256": diff_sha,
            "claude_cmd": [
                "claude",
                "-p",
                "<BLIND_OPUS_PROMPT>",
                "--model",
                args.model,
                "--output-format",
                "json",
                "--disable-slash-commands",
                "--strict-mcp-config",
                "--mcp-config",
                '{"mcpServers":{}}',
            ],
        }
        print(json.dumps(preview, indent=2))
        return 0

    if not diff_text.strip():
        print("Empty git diff; nothing to review.", file=sys.stderr)
        return 2

    gate_proc = subprocess.run(args.gate_cmd, cwd=repo, shell=True, capture_output=True, text=True)
    if gate_proc.returncode != 0:
        out_payload = {
            "status": "gate_failed",
            "gate_cmd": args.gate_cmd,
            "gate_exit_code": gate_proc.returncode,
            "gate_tail": (gate_proc.stdout + "\n" + gate_proc.stderr)[-2000:],
            "diff_sha256": diff_sha,
        }
        Path(args.out).parent.mkdir(parents=True, exist_ok=True)
        Path(args.out).write_text(json.dumps(out_payload, indent=2) + "\n", encoding="utf-8")
        print(json.dumps(out_payload, indent=2))
        return 1

    env = dict(os.environ)
    env.pop("CLAUDECODE", None)
    env.pop("ANTHROPIC_API_KEY", None)
    claude_proc = subprocess.run(
        [
            args.claude_bin,
            "-p",
            BLIND_OPUS_PROMPT,
            "--model",
            args.model,
            "--output-format",
            "json",
            "--disable-slash-commands",
            "--strict-mcp-config",
            "--mcp-config",
            '{"mcpServers":{}}',
        ],
        input=diff_text,
        env=env,
        capture_output=True,
        text=True,
        timeout=args.timeout,
        check=False,
    )
    if claude_proc.returncode != 0:
        print(f"Blind Opus review failed ({claude_proc.returncode}): {claude_proc.stderr[:500]}", file=sys.stderr)
        return 2

    review = extract_json_payload(claude_proc.stdout)
    high_count = len(review.get("high_bugs") or [])
    med_count = len(review.get("medium_bugs") or [])
    needs_repair = (not bool(review.get("ship_ready"))) or high_count > 0

    out_path = Path(args.out)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    repair_path = out_path.with_suffix(".repair.md")
    if needs_repair:
        repair_path.write_text(build_repair_brief(review, args.gate_cmd), encoding="utf-8")

    receipt_src = json.dumps({"diff_sha256": diff_sha, "review": review}, sort_keys=True)
    report = {
        "status": "needs_repair" if needs_repair else "ship_ready",
        "gate_cmd": args.gate_cmd,
        "gate_exit_code": 0,
        "diff_bytes": len(diff_text.encode("utf-8")),
        "diff_sha256": diff_sha,
        "high_bugs_count": high_count,
        "medium_bugs_count": med_count,
        "overall_score_0_to_10": review.get("overall_score_0_to_10"),
        "ship_ready": bool(review.get("ship_ready")),
        "repair_brief": str(repair_path) if needs_repair else None,
        "review": review,
        "proof_receipt": hashlib.sha256(receipt_src.encode("utf-8")).hexdigest(),
    }
    out_path.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(report, indent=2))
    return 0 if not needs_repair else 3


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_cls = sub.add_parser("classify", help="Classify routing tier from target file paths")
    p_cls.add_argument("--files", nargs="+", required=True)
    p_cls.add_argument("--coupled", choices=("yes", "no", "auto"), default="auto")

    p_rev = sub.add_parser("review", help="Run deterministic gate + blind Opus diff review")
    p_rev.add_argument("--repo", default=".")
    p_rev.add_argument("--base", default="HEAD")
    p_rev.add_argument("--gate-cmd", required=True)
    p_rev.add_argument("--out", required=True)
    p_rev.add_argument("--model", default="opus")
    p_rev.add_argument("--claude-bin", default="claude")
    p_rev.add_argument("--timeout", type=int, default=300)
    p_rev.add_argument("--repair-round", type=int, default=0, help="Current repair round (0=initial, 1=final repair; >1 escalates)")
    p_rev.add_argument("--dry-run", action="store_true")
    p_rev.add_argument("paths", nargs="*")

    args = parser.parse_args(argv)
    if args.cmd == "classify":
        coupled = None if args.coupled == "auto" else (args.coupled == "yes")
        print(json.dumps(classify_files(args.files, coupled=coupled), indent=2))
        return 0
    return run_review(args)


if __name__ == "__main__":
    raise SystemExit(main())
