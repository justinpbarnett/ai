---
name: kaggle
description: Run an iterative Kaggle-style agent competition with isolated branches, hard DQ gates, blind judging, and judge-driven nudges until a verified implementation hits >= 9.0/10. Use for high-leverage features, UI/UX redesigns, architecture/protocol systems, or performance bake-offs where competitive iteration beats a single pass.
---

# Kaggle Competition Loop

Run an iterative multi-agent competition where independent competitors build real implementations in isolated worktrees, blind judges enforce hard Disqualification (DQ) gates and score a weighted 10-point rubric, and judges nudge competitors directly until a verified build reaches `>= 9.0 / 10.0` with `0 DQs`.

Skip this skill for single-file edits, trivial bug fixes, or tasks with one deterministic solution.

## 1. Lock the Competition Spec

Before spawning any competitor, lock five concrete inputs:

1. **Problem Brief:** Exact goal, in-scope files/repos/targets, constraints, and observable acceptance criteria.
2. **Competitor Roster (`N = 2–4`):** Isolated git worktrees/branches (`workspace: "share"` or `git worktree add`). Give each competitor a distinct architectural seed or model family when diversity helps; keep parent working tree clean.
3. **Hard DQ Gates (binary — any failure = `0.0 / DQ`):**
   - Exact shell commands that must exit `0` (build, typecheck, lint, test suite).
   - Zero stubs, TODOs, unrequested destructive diffs, or broken existing tests.
   - **Visual/Runtime Gate (mandatory for UI, graphics, or CAD/PCB tasks):** Every submission must produce real rendered screenshots covering realistic messy edge-case payloads (long text, markdown, URLs, narrow + wide viewports). Judges inspect every screenshot directly via `read_file`; raw unrendered syntax, clipped/overflowing text, or broken controls is an instant DQ.
4. **Weighted 10-Point Rubric:** Pick a domain preset from [`references/rubrics.md`](references/rubrics.md) (weights summing to `1.0`).
5. **Target & Bounds:** Passing bar `>= 9.0 / 10.0` with `0 DQs`, `max_rounds = 4` (raise for overnight runs), and landing policy (default: stage winning branch/PR and ask before merging to `main`).

Completion criterion: Brief, DQ commands, rubric weights, and roster are written down before any competitor starts.

## 2. Select Execution Engine

Read [`references/engines.md`](references/engines.md) for the active environment:

- **`run_workflow` (default in Antigravity):** Use [`scripts/workflow_template.py`](scripts/workflow_template.py) to run competitors in parallel `workspace: "share"` worktrees, execute deterministic DQ gates in Python, shuffle blind labels (`Entry A`, `Entry B`, ...), and drive the round loop programmatically.
- **`/swarm` (when an active swarm exists or cross-provider models are requested):** Pin heterogeneous competitors and domain-specialized judges on the shared board (e.g., Gemini 4 Neon for code/systems/hardware, Claude Fable/Opus for UI/UX).
- **Generic fallback (`git worktree` + parallel subagents):** Create isolated worktrees and score rounds with `python3 scripts/score_round.py`.

## 3. Round 1 — Blind Parallel Exploration

Dispatch all `N` competitors in parallel with the identical brief, DQ commands, and rubric. Each competitor returns:

1. Branch/worktree path + commit SHA + concise summary of approach and tradeoffs.
2. Raw output and pass counts from every DQ verification command.
3. For visual/UI/hardware tasks: absolute paths to rendered screenshots covering normal and edge-case payloads.

Completion criterion: Every competitor has committed its round-1 snapshot on its isolated branch (or timed out and been marked DQ).

## 4. Blind Judging & Cross-Pollination Nudges

Run deterministic DQ commands independently against each branch first — never trust self-reported test passes. Strip competitor identities and shuffle order (`Entry A`, `Entry B`, ...) before invoking judges.

**Domain-Specialized Judges:**
- **Code / Systems / Architecture / Perf / Hardware:** Reasoning/systems judge (e.g., Gemini 4 Neon / `pro`).
- **UI / Visual / UX / Design:** Visual/product judge (e.g., Claude Fable/Opus; if host Claude quota returns `429`, fall back to local `claude -p` via [`scripts/claude_cli.py`](scripts/claude_cli.py) as documented in [`references/engines.md`](references/engines.md)).
- **Hybrid:** Run both judges in parallel on their respective rubric axes and combine weighted scores via [`scripts/score_round.py`](scripts/score_round.py).

Every judge must:
1. Verify every DQ gate (inspect diffs, verify test outputs, and open every screenshot with `read_file`).
2. Score every rubric axis `0–10` with concrete evidence (`file:line`, command metrics, screenshot observations). Enforce zero grade inflation: `9.0+` means shippable with zero known defects.
3. Produce **direct nudges**: ranked leaderboard, exact defects holding `#1` below `9.0`, and **specific ideas from rival entries to steal immediately**.

Compute final weighted totals, DQ zeroing, rankings, and stall flags deterministically via `scripts/score_round.py` — never rely on judge arithmetic.

## 5. Round 2..K — Judge-Nudged Hillclimb

While `top_score < 9.0` (or `0` DQ-clean entries) and `round < max_rounds`:

1. **Iterate directly on code** (no separate synthesis document). Feed surviving competitors (or top-2) the anonymized leaderboard, their exact defects, and concrete cross-pollination ideas from rival entries.
2. **Stall / Context-Bloat Reset:** When a competitor stalls (`score_delta <= 0.1` across rounds or loops on the same defect), drop its conversation and spawn a fresh agent pointed at the exact same branch/HEAD with only the brief, current `git diff --stat`, and latest judge nudges.
3. Re-run deterministic DQ checks and blind judging.

Completion criterion: At least one DQ-clean implementation hits `>= 9.0 / 10.0`, or `max_rounds` is reached and the best verified candidate is escalated with remaining defects.

## 6. Land Winner & Report

Once a verified submission reaches `>= 9.0 / 10.0` with `0 DQs`:

1. Re-run the full local verification suite on the winning commit.
2. Preserve the winning branch/commit cleanly (cherry-pick or branch onto target). Stop and ask before merging to `main` or deploying unless the user explicitly authorized direct merge.
3. Remove losing temporary worktrees/branches.
4. Report the **unmasked leaderboard**, round-by-round score progression (e.g., `R1: 7.6 -> R2: 9.2`), winning branch/SHA, what rival ideas were adopted, and key metrics or screenshot paths.
