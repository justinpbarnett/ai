"""Reusable `run_workflow` template for iterative blind-judged Kaggle competitions.

Copy into a conversation scratch directory and pass inputs via `Args`:
{
  "brief": "Exact problem statement and acceptance criteria",
  "preset": "systems",           # systems | ui | hybrid | perf | cli
  "competitors": [
    {"id": "comp-1", "angle": "Minimal modular implementation"},
    {"id": "comp-2", "angle": "Performance-first implementation"}
  ],
  "dq_commands": ["pytest -q"],  # Executed independently in each worktree
  "passing_score": 9.0,
  "max_rounds": 3,
  "visual_gate": false
}
"""

import json
import subprocess
import sys
from pathlib import Path

SCORE_SCRIPT_DIR = Path.home() / "dev" / "ai" / "skills" / "kaggle" / "scripts"
sys.path.insert(0, str(SCORE_SCRIPT_DIR))
from score_round import RUBRICS, blind_entries, score_round  # noqa: E402

BRIEF = args["brief"]  # noqa: F821
PRESET = args.get("preset", "systems")  # noqa: F821
COMP_SPECS = args["competitors"]  # noqa: F821
DQ_COMMANDS = args.get("dq_commands", [])  # noqa: F821
PASSING_SCORE = float(args.get("passing_score", 9.0))  # noqa: F821
MAX_ROUNDS = int(args.get("max_rounds", 3))  # noqa: F821
VISUAL_GATE = bool(args.get("visual_gate", False))  # noqa: F821
WEIGHTS = RUBRICS[PRESET]

BASE_SHA = subprocess.check_output(["git", "rev-parse", "HEAD"], text=True).strip()

SUBMISSION_SCHEMA = {
    "type": "object",
    "properties": {
        "worktree_path": {"type": "string"},
        "commit_sha": {"type": "string"},
        "summary": {"type": "string"},
        "changed_files": {"type": "array", "items": {"type": "string"}},
        "screenshots": {"type": "array", "items": {"type": "string"}},
    },
    "required": ["worktree_path", "commit_sha", "summary", "changed_files"],
}

JUDGE_SCHEMA = {
    "type": "object",
    "properties": {
        "entries": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "blind_id": {"type": "string"},
                    "dq_failed": {"type": "boolean"},
                    "dq_reasons": {"type": "array", "items": {"type": "string"}},
                    "axes": {
                        "type": "object",
                        "properties": {k: {"type": "number"} for k in WEIGHTS},
                        "required": list(WEIGHTS.keys()),
                    },
                    "defects": {"type": "array", "items": {"type": "string"}},
                    "steal_ideas": {"type": "array", "items": {"type": "string"}},
                    "evidence": {"type": "string"},
                },
                "required": ["blind_id", "dq_failed", "axes", "defects", "steal_ideas", "evidence"],
            },
        }
    },
    "required": ["entries"],
}


def run_dq_checks(worktree_path: str, commands: list[str]) -> tuple[bool, list[str], str, str]:
    reasons: list[str] = []
    logs: list[str] = []
    for cmd in commands:
        proc = subprocess.run(cmd, shell=True, cwd=worktree_path, capture_output=True, text=True)
        out = (proc.stdout + "\n" + proc.stderr).strip()
        logs.append(f"$ {cmd} (exit={proc.returncode})\n{out[-1500:]}")
        if proc.returncode != 0:
            reasons.append(f"Command failed (exit {proc.returncode}): {cmd}")
    diff_stat = subprocess.run(
        ["git", "diff", "--stat", f"{BASE_SHA}..HEAD"], cwd=worktree_path, capture_output=True, text=True
    ).stdout.strip()
    full_diff = subprocess.run(
        ["git", "diff", f"{BASE_SHA}..HEAD"], cwd=worktree_path, capture_output=True, text=True
    ).stdout[:24000]
    return (len(reasons) == 0), reasons, "\n\n".join(logs) + "\n\nDiff stat:\n" + diff_stat, full_diff


def spawn_competitor(spec: dict):
    return agent(  # noqa: F821
        f"You are an independent competitor in a blind-judged implementation competition.\n"
        f"Architectural angle: {spec.get('angle', 'best idiomatic solution')}.\n"
        f"Work ONLY inside your assigned worktree. Commit your changes cleanly at the end of every round.\n"
        f"Never merge to main. Return your absolute worktree path (`pwd`), commit SHA (`git rev-parse HEAD`), "
        f"changed files, summary, and any rendered screenshot paths.",
        role=f"Competitor {spec['id']}",
        workspace="share",
    )


competitors = {spec["id"]: spawn_competitor(spec) for spec in COMP_SPECS}
prev_scores: dict[str, float] = {}
history: list[dict] = []
latest_subs: dict[str, dict] = {}
final_result: dict | None = None

for rnd in range(1, MAX_ROUNDS + 1):
    phase(f"Round {rnd} — Build")  # noqa: F821
    if rnd == 1:
        dq_text = "\n".join(f"- `{c}`" for c in DQ_COMMANDS) or "- Must build and pass all tests"
        visual_text = "\n- Capture rendered screenshots for normal + edge cases." if VISUAL_GATE else ""
        round_prompts = {
            spec["id"]: (
                f"## Problem Brief\n{BRIEF}\n\n"
                f"## Hard DQ Gates (any failure = 0)\n{dq_text}{visual_text}\n\n"
                f"## Rubric Weights ({PRESET})\n{json.dumps(WEIGHTS, indent=2)}\n\n"
                f"Implement, verify every DQ command locally, commit to your branch, and call `finish`."
            )
            for spec in COMP_SPECS
        }
    else:
        assert final_result is not None
        board_md = final_result["blind_markdown"]
        round_prompts = {}
        for row in final_result["leaderboard"]:
            cid = row["competitor_id"]
            defects = "\n".join(f"- {d}" for d in row["defects"]) or "- Polish remaining edge cases to >= 9.0"
            steals = "\n".join(f"- {s}" for s in row["steal_ideas"]) or "- None specified"
            if row["stalled"]:
                log(f"Resetting stalled competitor {cid} with fresh context")  # noqa: F821
                del competitors[cid]
                spec = next(s for s in COMP_SPECS if s["id"] == cid)
                competitors[cid] = spawn_competitor(spec)
                sha = latest_subs[cid]["commit_sha"]
                extra = (
                    f"First run `git checkout -B kaggle-r{rnd}-{cid} {sha}` to resume cleanly "
                    f"from your previous commit.\n"
                )
            else:
                extra = ""
            round_prompts[cid] = (
                f"## Round {rnd} Judge Nudges\n{extra}{board_md}\n\n"
                f"You were `{row['blind_id']}` (score: {row['total_score']:.2f}).\n"
                f"### Defects holding you below {PASSING_SCORE:.1f}\n{defects}\n\n"
                f"### Concrete rival ideas to adopt\n{steals}\n\n"
                f"Fix every defect directly in code, re-verify all DQ commands, commit, and call `finish`."
            )

    subs_list = await parallel(  # noqa: F821
        COMP_SPECS,
        lambda spec: competitors[spec["id"]](round_prompts[spec["id"]], SUBMISSION_SCHEMA),
    )

    phase(f"Round {rnd} — DQ + Blind Judging")  # noqa: F821
    verified_subs = []
    for spec, sub in zip(COMP_SPECS, subs_list):
        cid = spec["id"]
        latest_subs[cid] = sub
        dq_ok, dq_reasons, dq_log, full_diff = run_dq_checks(sub["worktree_path"], DQ_COMMANDS)
        if VISUAL_GATE and not sub.get("screenshots"):
            dq_ok = False
            dq_reasons.append("Missing rendered screenshots for mandatory visual gate.")
        verified_subs.append(
            {
                "competitor_id": cid,
                "inspect_path": sub["worktree_path"],
                "commit_sha": sub["commit_sha"],
                "summary": sub["summary"],
                "changed_files": sub["changed_files"],
                "screenshots": sub.get("screenshots", []),
                "dq_passed": dq_ok,
                "dq_reasons": dq_reasons,
                "dq_log": dq_log,
                "diff": full_diff,
            }
        )

    blinded = blind_entries(verified_subs, seed=rnd * 1009)
    packet_json = json.dumps(blinded["blind_packet"], indent=2)
    judge_prompt = (
        f"You are a ruthless, independent BLIND JUDGE for Round {rnd}.\n"
        f"## Problem Brief\n{BRIEF}\n\n"
        f"## Rubric Weights ({PRESET})\n{json.dumps(WEIGHTS, indent=2)}\n\n"
        f"## Calibration\n"
        f"- 9.0+: shippable to production with zero known defects.\n"
        f"- 7.5–8.9: solid, concrete defects remain.\n"
        f"- Any stub/TODO/regression/broken visual = dq_failed: true.\n"
        f"Review the diff, DQ logs, and files under `inspect_path` (and `read_file` every screenshot if present).\n"
        f"For EVERY entry, output per-axis scores (0–10), exact defects with file:line evidence, "
        f"and concrete ideas from OTHER entries worth stealing next round.\n\n"
        f"## Anonymized Entries\n{packet_json}"
    )

    judge_out = await agent(judge_prompt, schema=JUDGE_SCHEMA, role=f"Blind Judge R{rnd}", model="pro")  # noqa: F821
    by_blind = {e["blind_id"]: e for e in judge_out["entries"]}
    rev_map = blinded["key_map"]
    sub_by_cid = {s["competitor_id"]: s for s in verified_subs}

    score_entries = []
    for blind_id, cid in rev_map.items():
        s = sub_by_cid[cid]
        j = by_blind[blind_id]
        score_entries.append(
            {
                "blind_id": blind_id,
                "competitor_id": cid,
                "dq_passed": s["dq_passed"],
                "dq_reasons": s["dq_reasons"],
                "previous_score": prev_scores.get(cid),
                "judge_scores": [
                    {
                        "judge": "blind-judge",
                        "axes": j["axes"],
                        "dq_failed": j["dq_failed"],
                        "dq_reasons": j.get("dq_reasons", []),
                        "defects": j["defects"],
                        "steal_ideas": j["steal_ideas"],
                    }
                ],
            }
        )

    final_result = score_round(
        {
            "preset": PRESET,
            "round": rnd,
            "passing_score": PASSING_SCORE,
            "entries": score_entries,
        }
    )
    history.append(final_result)
    log(final_result["unmasked_markdown"])  # noqa: F821

    for row in final_result["leaderboard"]:
        prev_scores[row["competitor_id"]] = row["total_score"]

    if final_result["winner_reached"]:
        winner = final_result["winner"]
        log(f"WINNER REACHED in Round {rnd}: {winner['competitor_id']} ({winner['total_score']:.2f}/10)")  # noqa: F821
        break

print(
    json.dumps(
        {
            "winner_reached": final_result["winner_reached"] if final_result else False,
            "rounds_run": len(history),
            "final_leaderboard": final_result["leaderboard"] if final_result else [],
            "submissions": latest_subs,
        },
        indent=2,
    )
)
