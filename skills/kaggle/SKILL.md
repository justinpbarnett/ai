---
name: kaggle
description: Iterative multi-agent competition with isolated worktrees, hard DQ gates, blind judging, and judge-driven nudges until a verified build hits >= 9.0/10 (plus /kaggle-lite fast path).
---

# Kaggle Competition Loop

Skip for single-file edits, trivial bug fixes, or tasks with one deterministic solution.

**Fast Path (`/kaggle-lite`):** When a task has a strong deterministic oracle (tests, profiler, geometry/pixel gates) and tightly coupled invariants, run **1 single-context `gpt-6.3-astra` `persistent` worker (capped `<=45-60m` / `<=2` compactions)** + **1 blind cross-family Opus/Neon judge** + **1 targeted polish turn**. Reserve full `N=2-4` horizontal `/kaggle` strictly for ambiguous UI/creative/architecture exploration where cross-family diversity beats vertical depth.

## 1. Lock Competition Spec

Before spawning competitors, lock:
1. **Brief:** Exact goal, in-scope files/targets, constraints, and observable acceptance criteria.
2. **Roster (`N=2-4`):** Isolated git worktrees (`workspace: "share"` or `git worktree add`) with distinct architectural seeds or model families. Competitors must never write IDs or model names into code/comments.
3. **Hard DQ Gates (binary, any failure = `0.0 / DQ`):** Exact build/typecheck/lint/test commands exiting `0`; zero stubs, TODOs, or broken tests; for UI/graphics/CAD tasks, mandatory rendered screenshots on realistic messy edge-case payloads (narrow + wide viewports; `375px` downscale for social cards) inspected via `read_file`.
4. **Rubric & Bounds:** Domain weights summing to `1.0` from [`references/rubrics.md`](references/rubrics.md); pass bar `>= 9.0/10` with `0` DQs, `max_rounds = 3` (`2` for fast visual/perf), `prune_to = 2` after R1 when `N >= 3`.

## 2. Select Engine

Check [`references/engines.md`](references/engines.md): `run_workflow` with `scripts/workflow_template.py` (default in Antigravity), `/swarm` (active swarm or cross-provider pins), or isolated `git worktree` + `scripts/score_round.py`.

## 3. Round 1: Blind Parallel Exploration

Dispatch all `N` competitors in parallel with the identical brief, DQ commands, and rubric. Each commits its R1 snapshot and returns branch/SHA, raw DQ outputs, and screenshot paths (if visual).

## 4. Independent DQ & Blind Judging

Run DQ commands independently against each branch (never trust self-reports). Strip IDs and `worktree_path`, shuffle into `Entry A/B/...`, and stage blind artifact copies (`round-N/blind/entry_a.*`).

- **Judges:** Code/systems/perf -> Gemini 4 Neon (`pro`); UI/visual -> Claude Opus (fallback local `claude -p` via `scripts/claude_cli.py`); hybrid -> both in parallel via `scripts/score_round.py`.
- **Anti-drift:** Keep judging tight (`<=20` tool calls), cite `file:line`/measurements/screenshot evidence, enforce `9.0+` = shippable with zero blockers. Separate real `blockers` from optional `nits`, verify closure (`unclosed_blockers`) on R2+, and return ranked leaderboard + concrete rival ideas to steal.

## 5. Round 2..K: Pruned Hillclimb & Land

While `top_score < 9.0` and `round < max_rounds`: prune to top 2, iterate directly on code using anonymized nudges/blockers, reset stalled entries (`score_round.py` `stalled: true`) to a fresh conversation on their latest commit, and re-judge.

On completion: re-run full local checks on the winner, keep the winning branch local (ask before merging to `main`/deploying), remove losing worktrees, and report unmasked scores, progression, winning SHA, and remaining blockers (`assets/viewer.html` for visual inspection).
