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
  "prune_to": 2,                 # After R1, keep top-K competitors to cut lockstep latency
  "visual_gate": false,
  "use_claude_ui_judge": false   # Run local `claude -p --model opus` for UI/hybrid visual judging
}
"""

import asyncio
import json
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

SKILL_SCRIPTS = Path.home() / "dev" / "ai" / "skills" / "kaggle" / "scripts"
sys.path.insert(0, str(SKILL_SCRIPTS))
from score_round import RUBRICS, blind_entries, score_round  # noqa: E402

BRIEF = args["brief"]  # noqa: F821
PRESET = args.get("preset", "systems")  # noqa: F821
COMP_SPECS = args["competitors"]  # noqa: F821
DQ_COMMANDS = args.get("dq_commands", [])  # noqa: F821
PASSING_SCORE = float(args.get("passing_score", 9.0))  # noqa: F821
MAX_ROUNDS = int(args.get("max_rounds", 3))  # noqa: F821
PRUNE_TO = int(args.get("prune_to", 2))  # noqa: F821
VISUAL_GATE = bool(args.get("visual_gate", False))  # noqa: F821
USE_CLAUDE_UI_JUDGE = bool(args.get("use_claude_ui_judge", False))  # noqa: F821
WEIGHTS = RUBRICS[PRESET]

UI_AXES = {"visual_craft", "responsive", "interaction", "spec_fidelity", "code_cleanliness"}
CODE_AXES = [a for a in WEIGHTS if a not in UI_AXES]
ACTIVE_UI_AXES = [a for a in WEIGHTS if a in UI_AXES]

BASE_SHA = subprocess.check_output(["git", "rev-parse", "HEAD"], text=True).strip()
STAGE_ROOT = Path(tempfile.mkdtemp(prefix="kaggle-blind-stage-"))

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


def make_judge_schema(axis_keys: list[str]) -> dict:
    return {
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
                            "properties": {k: {"type": "number"} for k in axis_keys},
                            "required": axis_keys,
                        },
                        "blockers": {"type": "array", "items": {"type": "string"}},
                        "nits": {"type": "array", "items": {"type": "string"}},
                        "unclosed_blockers": {"type": "array", "items": {"type": "string"}},
                        "steal_ideas": {"type": "array", "items": {"type": "string"}},
                        "evidence": {"type": "string"},
                    },
                    "required": [
                        "blind_id",
                        "dq_failed",
                        "axes",
                        "blockers",
                        "nits",
                        "unclosed_blockers",
                        "steal_ideas",
                        "evidence",
                    ],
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
    ).stdout[:28000]
    return (len(reasons) == 0), reasons, "\n\n".join(logs) + "\n\nDiff stat:\n" + diff_stat, full_diff


def stage_blind_artifacts(rnd: int, blind_packet: list[dict]) -> Path:
    """Copy diffs and screenshots under anonymized entry_a/b/c paths so worktree paths never leak."""
    round_dir = STAGE_ROOT / f"round-{rnd}"
    round_dir.mkdir(parents=True, exist_ok=True)
    for item in blind_packet:
        slug = item["blind_id"].lower().replace(" ", "_")
        diff_file = round_dir / f"{slug}.diff"
        diff_file.write_text(item.pop("diff", ""), encoding="utf-8")
        item["diff_file"] = str(diff_file)

        staged_shots: list[str] = []
        for idx, shot in enumerate(item.get("screenshots") or [], start=1):
            src = Path(shot)
            if src.exists():
                dst = round_dir / f"{slug}_shot_{idx}{src.suffix or '.png'}"
                shutil.copy2(src, dst)
                staged_shots.append(str(dst))
        item["screenshots"] = staged_shots
    return round_dir


async def run_claude_ui_judge(prompt: str, schema: dict, stage_dir: Path) -> dict:
    prompt_file = stage_dir / "claude_ui_prompt.txt"
    schema_file = stage_dir / "claude_ui_schema.json"
    prompt_file.write_text(prompt, encoding="utf-8")
    schema_file.write_text(json.dumps(schema), encoding="utf-8")
    cmd = [
        sys.executable,
        str(SKILL_SCRIPTS / "claude_cli.py"),
        "judge",
        "--model",
        "opus",
        "--effort",
        "high",
        "--prompt-file",
        str(prompt_file),
        "--schema-file",
        str(schema_file),
        "--add-dir",
        str(stage_dir),
    ]
    proc = await asyncio.create_subprocess_exec(*cmd, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
    stdout_b, stderr_b = await proc.communicate()
    if proc.returncode != 0:
        raise RuntimeError(f"claude_cli.py judge failed ({proc.returncode}): {stderr_b.decode()}")
    return json.loads(stdout_b.decode())


def spawn_competitor(spec: dict):
    return agent(  # noqa: F821
        f"You are an independent competitor in a blind-judged implementation competition.\n"
        f"Architectural angle: {spec.get('angle', 'best idiomatic solution')}.\n"
        f"Work ONLY inside your assigned worktree. Never mention your competitor ID or model in code/comments.\n"
        f"Commit your changes cleanly at the end of every round; never merge to main.\n"
        f"Return your absolute worktree path (`pwd`), commit SHA (`git rev-parse HEAD`), "
        f"changed files, summary, and any rendered screenshot paths.",
        role=f"Competitor {spec['id']}",
        workspace="share",
    )


competitors = {spec["id"]: spawn_competitor(spec) for spec in COMP_SPECS}
active_specs = list(COMP_SPECS)
prev_scores: dict[str, float] = {}
prev_blockers: dict[str, list[str]] = {}
history: list[dict] = []
latest_subs: dict[str, dict] = {}
final_result: dict | None = None

for rnd in range(1, MAX_ROUNDS + 1):
    phase(f"Round {rnd} — Build ({len(active_specs)} competitors)")  # noqa: F821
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
            for spec in active_specs
        }
    else:
        assert final_result is not None
        board_md = final_result["blind_markdown"]
        row_by_cid = {r["competitor_id"]: r for r in final_result["leaderboard"]}
        round_prompts = {}
        for spec in active_specs:
            cid = spec["id"]
            row = row_by_cid[cid]
            blockers_txt = "\n".join(f"- {b}" for b in row["blockers"]) or "- None"
            nits_txt = "\n".join(f"- {n}" for n in row["nits"]) or "- None"
            steals_txt = "\n".join(f"- {s}" for s in row["steal_ideas"]) or "- None specified"
            if row["stalled"]:
                log(f"Resetting stalled competitor {cid} with fresh context")  # noqa: F821
                del competitors[cid]
                competitors[cid] = spawn_competitor(spec)
                sha = latest_subs[cid]["commit_sha"]
                extra = f"First run `git checkout -B kaggle-r{rnd}-{cid} {sha}` to resume cleanly from your commit.\n"
            else:
                extra = ""
            round_prompts[cid] = (
                f"## Round {rnd} Judge Nudges\n{extra}{board_md}\n\n"
                f"You were `{row['blind_id']}` (score: {row['total_score']:.2f}).\n"
                f"### Blockers holding you below {PASSING_SCORE:.1f} (MUST fix)\n{blockers_txt}\n\n"
                f"### Optional nits\n{nits_txt}\n\n"
                f"### Concrete rival ideas to adopt\n{steals_txt}\n\n"
                f"Fix every blocker directly in code, re-verify all DQ commands, commit, and call `finish`."
            )

    subs_list = await parallel(  # noqa: F821
        active_specs,
        lambda spec: competitors[spec["id"]](round_prompts[spec["id"]], SUBMISSION_SCHEMA),
    )

    phase(f"Round {rnd} — Independent DQ + Blind Judging")  # noqa: F821
    verified_subs = []
    for spec, sub in zip(active_specs, subs_list):
        cid = spec["id"]
        latest_subs[cid] = sub
        dq_ok, dq_reasons, dq_log, full_diff = run_dq_checks(sub["worktree_path"], DQ_COMMANDS)
        if VISUAL_GATE and not sub.get("screenshots"):
            dq_ok = False
            dq_reasons.append("Missing rendered screenshots for mandatory visual gate.")
        verified_subs.append(
            {
                "competitor_id": cid,
                "worktree_path": sub["worktree_path"],
                "commit_sha": sub["commit_sha"],
                "summary": sub["summary"],
                "changed_files": sub["changed_files"],
                "screenshots": sub.get("screenshots", []),
                "dq_passed": dq_ok,
                "dq_reasons": dq_reasons,
                "dq_log": dq_log,
                "diff": full_diff,
                "prior_blockers": prev_blockers.get(cid, []),
            }
        )

    blinded = blind_entries(verified_subs, seed=rnd * 1009)
    stage_dir = stage_blind_artifacts(rnd, blinded["blind_packet"])
    packet_json = json.dumps(blinded["blind_packet"], indent=2)

    base_judge_rules = (
        f"You are a ruthless, independent BLIND JUDGE for Round {rnd}.\n"
        f"## Problem Brief\n{BRIEF}\n\n"
        f"## Calibration & Anti-Drift Rules\n"
        f"- 9.0+: shippable with ZERO remaining blockers (minor stylistic nits do NOT block 9.0+).\n"
        f"- Separate real `blockers` (spec violations, correctness/security bugs, visual breaks) from optional `nits`.\n"
        f"- For Round 2+, check each entry's `prior_blockers` first and list any still-unfixed ones in `unclosed_blockers`.\n"
        f"- Stay tight (<= 20 tool calls): rely on the staged `diff_file`, `dq_log`, and `screenshots` instead of re-running DQ commands.\n"
        f"- For screenshots, inspect every image with `read_file` (and check readability at `375px` phone width for static cards — penalize cluttered corner chrome or tiny prose).\n\n"
        f"## Anonymized Entries\n{packet_json}"
    )

    judge_results: list[tuple[str, dict]] = []
    if PRESET == "hybrid" and USE_CLAUDE_UI_JUDGE and CODE_AXES and ACTIVE_UI_AXES:
        code_schema = make_judge_schema(CODE_AXES)
        ui_schema = make_judge_schema(ACTIVE_UI_AXES)
        code_prompt = f"Score ONLY Code/Systems axes: {CODE_AXES}.\n\n{base_judge_rules}"
        ui_prompt = f"Score ONLY UI/Visual/UX axes: {ACTIVE_UI_AXES}.\n\n{base_judge_rules}"
        code_out, ui_out = await asyncio.gather(
            agent(code_prompt, schema=code_schema, role=f"Blind Code Judge R{rnd}", model="pro"),  # noqa: F821
            run_claude_ui_judge(ui_prompt, ui_schema, stage_dir),
        )
        judge_results = [("code-judge", code_out), ("claude-ui-judge", ui_out)]
    elif PRESET == "ui" and USE_CLAUDE_UI_JUDGE:
        ui_out = await run_claude_ui_judge(
            f"Score axes: {list(WEIGHTS.keys())}.\n\n{base_judge_rules}",
            make_judge_schema(list(WEIGHTS.keys())),
            stage_dir,
        )
        judge_results = [("claude-ui-judge", ui_out)]
    else:
        all_out = await agent(  # noqa: F821
            f"Score axes: {list(WEIGHTS.keys())}.\n\n{base_judge_rules}",
            schema=make_judge_schema(list(WEIGHTS.keys())),
            role=f"Blind Judge R{rnd}",
            model="pro",
        )
        judge_results = [("blind-judge", all_out)]

    rev_map = blinded["key_map"]
    sub_by_cid = {s["competitor_id"]: s for s in verified_subs}
    score_entries = []
    for blind_id, cid in rev_map.items():
        s = sub_by_cid[cid]
        j_scores = []
        for j_name, j_out in judge_results:
            j = next(e for e in j_out["entries"] if e["blind_id"] == blind_id)
            j_scores.append(
                {
                    "judge": j_name,
                    "axes": j["axes"],
                    "dq_failed": j["dq_failed"],
                    "dq_reasons": j.get("dq_reasons", []),
                    "blockers": j.get("blockers", []),
                    "nits": j.get("nits", []),
                    "unclosed_blockers": j.get("unclosed_blockers", []),
                    "steal_ideas": j.get("steal_ideas", []),
                }
            )
        score_entries.append(
            {
                "blind_id": blind_id,
                "competitor_id": cid,
                "dq_passed": s["dq_passed"],
                "dq_reasons": s["dq_reasons"],
                "previous_score": prev_scores.get(cid),
                "judge_scores": j_scores,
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
        cid = row["competitor_id"]
        prev_scores[cid] = row["total_score"]
        prev_blockers[cid] = row["blockers"]

    if final_result["winner_reached"]:
        winner = final_result["winner"]
        log(f"WINNER REACHED in Round {rnd}: {winner['competitor_id']} ({winner['total_score']:.2f}/10)")  # noqa: F821
        break

    # Prune trailing competitors after Round 1 to avoid lockstep latency on N >= 3 rosters.
    if PRUNE_TO > 0 and len(active_specs) > PRUNE_TO:
        keep_ids = {r["competitor_id"] for r in final_result["leaderboard"][:PRUNE_TO]}
        dropped = [s["id"] for s in active_specs if s["id"] not in keep_ids]
        for cid in dropped:
            del competitors[cid]
        active_specs = [s for s in active_specs if s["id"] in keep_ids]
        log(f"Pruned trailing competitor(s) after R{rnd}: {dropped}; advancing {sorted(keep_ids)}")  # noqa: F821

print(
    json.dumps(
        {
            "winner_reached": final_result["winner_reached"] if final_result else False,
            "rounds_run": len(history),
            "stage_dir": str(STAGE_ROOT),
            "final_leaderboard": final_result["leaderboard"] if final_result else [],
            "round_history": history,
            "submissions": latest_subs,
        },
        indent=2,
    )
)
