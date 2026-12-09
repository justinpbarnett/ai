#!/usr/bin/env python3
"""Observer Ratchet helper: turn confirmed single-dimension scorer findings into gate-checked proposals.

Workflow:
  1. Run one or more single-dimension scorers via `fanout map --panel diverse-3 --disprove-model auto
     --json --schema examples/scorers/scorer_schema.json --out tmp/score.json`.
  2. Run `python3 examples/observer_ratchet.py tmp/score.json --gate-cmd "pytest -q && ruff check"`
     to cluster ONLY Stage-2 confirmed findings (never refuted false positives!), verify hard
     deterministic invariants via `--gate-cmd`, and emit cited ratchet proposals.

Zero external dependencies (Python 3.11+ stdlib only).
"""

from __future__ import annotations

import argparse
import json
import subprocess
from collections import defaultdict
from pathlib import Path
from typing import Any


def run_hard_gate(gate_cmd: str, timeout_s: float = 120.0) -> dict[str, Any]:
    """Execute a hard deterministic invariant check (e.g. pytest / ruff) that proposals may never weaken."""
    try:
        proc = subprocess.run(
            gate_cmd,
            shell=True,
            capture_output=True,
            text=True,
            timeout=timeout_s,
            check=False,
        )
        return {
            "command": gate_cmd,
            "passed": proc.returncode == 0,
            "exit_code": proc.returncode,
            "stdout_tail": (proc.stdout or "").strip().splitlines()[-8:],
            "stderr_tail": (proc.stderr or "").strip().splitlines()[-8:],
        }
    except subprocess.TimeoutExpired:
        return {
            "command": gate_cmd,
            "passed": False,
            "exit_code": -1,
            "stdout_tail": [],
            "stderr_tail": [f"Hard gate timed out after {timeout_s}s"],
        }


def build_ratchet_proposals(
    score_payloads: list[dict[str, Any]],
    *,
    min_severity: str = "low",
    include_uncertain: bool = False,
    gate_result: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Aggregate ONLY confirmed findings (excluding refuted FPs) into cited improvement proposals."""
    sev_rank = {"high": 3, "critical": 4, "medium": 2, "low": 1, "": 0}
    min_rank = sev_rank.get(min_severity.lower(), 1)

    confirmed_items: list[dict[str, Any]] = []
    refuted_total = 0
    uncertain_total = 0
    dimensions_seen: set[str] = set()
    rationales: list[dict[str, Any]] = []

    for payload in score_payloads:
        # Collect per-item rationales from Stage-1 results for human context
        for res in payload.get("results") or []:
            parsed = res.get("parsed")
            if isinstance(parsed, dict):
                dim = str(parsed.get("dimension") or "").strip()
                if dim:
                    dimensions_seen.add(dim)
                if parsed.get("rationale"):
                    rationales.append(
                        {
                            "item_id": res.get("item_id"),
                            "model_family": res.get("model_family"),
                            "dimension": dim or "unspecified",
                            "verdict": parsed.get("verdict"),
                            "score": parsed.get("score"),
                            "rationale": parsed.get("rationale"),
                        }
                    )

        dr = payload.get("disprover_report")
        if not isinstance(dr, dict):
            raise ValueError(
                "Input JSON lacks 'disprover_report'. Re-run `fanout map` with `--disprove-model auto` "
                "so unverified Stage-1 findings cannot enter the observer ratchet."
            )

        refuted_total += int(dr.get("refuted_count") or 0)
        uncertain_total += int(dr.get("uncertain_count") or 0)

        accepted = list(dr.get("confirmed_findings") or [])
        if include_uncertain:
            accepted.extend(dr.get("uncertain_findings") or [])

        for f in accepted:
            rev_sev = str(f.get("revised_severity") or "medium").strip().lower()
            if sev_rank.get(rev_sev, 1) < min_rank:
                continue
            confirmed_items.append(
                {
                    "item_id": str(f.get("item_id") or ""),
                    "location": str(f.get("location") or ""),
                    "summary": str(f.get("summary") or ""),
                    "severity": rev_sev,
                    "stage1_kind": str(f.get("stage1_kind") or ""),
                    "families": list(f.get("families") or []),
                    "disprover_verdict": str(f.get("disprover_verdict") or "confirmed"),
                    "disprover_evidence": str(f.get("disprover_evidence") or ""),
                }
            )

    # Cluster confirmed findings by (item_id, location) so duplicate mentions collapse into one proposal
    grouped: dict[tuple[str, str], list[dict[str, Any]]] = defaultdict(list)
    for item in confirmed_items:
        grouped[(item["item_id"], item["location"])].append(item)

    proposals: list[dict[str, Any]] = []
    for (item_id, loc), entries in sorted(
        grouped.items(),
        key=lambda kv: (-max(sev_rank.get(e["severity"], 0) for e in kv[1]), kv[0][0], kv[0][1]),
    ):
        top_sev = max(entries, key=lambda e: sev_rank.get(e["severity"], 0))["severity"]
        fams = sorted({fam for e in entries for fam in e["families"]})
        proposals.append(
            {
                "proposal_id": f"P{len(proposals) + 1:02d}",
                "item_id": item_id,
                "location": loc or "(file-level)",
                "severity": top_sev,
                "supporting_families": fams,
                "summaries": [e["summary"] for e in entries],
                "disprover_evidence": [e["disprover_evidence"] for e in entries if e["disprover_evidence"]],
            }
        )

    gate_passed = True if gate_result is None else bool(gate_result["passed"])
    ratchet_status = "ready" if (gate_passed and proposals) else ("clean" if gate_passed else "blocked_by_hard_gate")

    return {
        "ratchet_status": ratchet_status,
        "hard_gate": gate_result,
        "dimensions": sorted(dimensions_seen),
        "confirmed_count": len(confirmed_items),
        "refuted_false_positives_excluded": refuted_total,
        "uncertain_excluded": 0 if include_uncertain else uncertain_total,
        "proposals": proposals,
        "sample_rationales": rationales[:12],
    }


def render_ratchet_markdown(report: dict[str, Any]) -> str:
    """Render an evidence-cited Markdown proposal sheet for human or automated ratchet review."""
    gate = report.get("hard_gate")
    gate_str = "not run" if gate is None else ("PASS" if gate["passed"] else f"FAIL (exit {gate['exit_code']})")
    lines = [
        "# Observer Ratchet Proposal Report",
        "",
        (
            f"- **Status:** `{report['ratchet_status']}` | **Hard Gate:** `{gate_str}` | "
            f"**Dimensions:** {', '.join(report.get('dimensions') or ['unspecified'])}"
        ),
        (
            f"- **Signal Funnel:** `{report['confirmed_count']}` confirmed findings → "
            f"`{len(report['proposals'])}` proposals (`{report['refuted_false_positives_excluded']}` refuted FPs excluded, "
            f"`{report['uncertain_excluded']}` uncertain excluded)"
        ),
        "",
    ]

    if gate and not gate["passed"]:
        lines.extend(
            [
                "## Hard Gate Failure (Ratchet Blocked)",
                f"Command `{gate['command']}` failed with exit code `{gate['exit_code']}`. "
                "Fix deterministic invariants before applying any observer proposal.",
                "",
            ]
        )

    lines.append("## Confirmed Proposals")
    if report["proposals"]:
        for p in report["proposals"]:
            fams = "+".join(p["supporting_families"]) or "single"
            lines.append(
                f"- **{p['proposal_id']}** [`{p['severity'].upper()}` | `{fams}`] "
                f"`{p['item_id']}` :: `{p['location']}`"
            )
            for s in p["summaries"]:
                lines.append(f"  - Finding: {s}")
            for ev in p["disprover_evidence"]:
                lines.append(f"  - Disprover proof: *{ev}*")
    else:
        lines.append("- *(No confirmed findings above severity threshold — no changes proposed.)*")

    return "\n".join(lines) + "\n"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Cluster confirmed single-dimension scorer findings into gate-checked ratchet proposals.")
    parser.add_argument("score_json", nargs="+", help="One or more JSON outputs from `fanout map --disprove-model auto`")
    parser.add_argument("--min-severity", choices=["low", "medium", "high"], default="low", help="Minimum confirmed severity to propose")
    parser.add_argument("--include-uncertain", action="store_true", help="Also include disprover-uncertain findings")
    parser.add_argument("--gate-cmd", default=None, help="Hard deterministic gate command (e.g. 'pytest -q && ruff check')")
    parser.add_argument("--out-json", default=None, help="Optional JSON output path")
    parser.add_argument("--out-md", default=None, help="Optional Markdown proposal report path")
    args = parser.parse_args(argv)

    payloads = [json.loads(Path(p).expanduser().read_text(encoding="utf-8")) for p in args.score_json]
    gate_res = run_hard_gate(args.gate_cmd) if args.gate_cmd else None
    report = build_ratchet_proposals(
        payloads,
        min_severity=args.min_severity,
        include_uncertain=args.include_uncertain,
        gate_result=gate_res,
    )
    md = render_ratchet_markdown(report)

    if args.out_json:
        out_j = Path(args.out_json).expanduser()
        out_j.parent.mkdir(parents=True, exist_ok=True)
        out_j.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    if args.out_md:
        out_m = Path(args.out_md).expanduser()
        out_m.parent.mkdir(parents=True, exist_ok=True)
        out_m.write_text(md, encoding="utf-8")

    print(md)
    if gate_res is not None and not gate_res["passed"]:
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
