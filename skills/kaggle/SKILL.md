---
name: kaggle
description: Run an iterative Kaggle-style agent competition with isolated branches, hard DQ gates, blind judging, and judge-driven nudges until a verified implementation hits >= 9.0/10. Use for high-leverage features, UI/UX redesigns, architecture/protocol systems, or performance bake-offs where competitive iteration beats a single pass.
---

# Kaggle Competition Loop

Run an iterative multi-agent competition where independent competitors build real implementations in isolated worktrees, blind judges enforce hard Disqualification (DQ) gates and score a weighted 10-point rubric, and judges nudge competitors directly until a verified build reaches `>= 9.0 / 10.0` with `0 DQs`.

Skip this skill for single-file edits, trivial bug fixes, or tasks with one deterministic solution.

**Fast Path (`/kaggle-lite` Vertical Mode):** When a task has a strong deterministic oracle (tests, profiler, geometry/pixel gates) and tightly coupled cross-file invariants, prefer **1 single-context `gpt-6.3-astra` `persistent` worker (capped `<=45-60m` / `<=2` compactions)** + **1 blind cross-family Opus/Neon judge** + **1 targeted polish turn** over a full `N=3` multi-round bake-off. Reserve full `N=2-4` horizontal `/kaggle` strictly for ambiguous UI/creative/architecture exploration where genuine cross-family diversity beats vertical depth.

## 1. Lock the Competition Spec

Before spawning any competitor, lock five concrete inputs:

1. **Problem Brief:** Exact goal, in-scope files/repos/targets, constraints, and observable acceptance criteria.
2. **Competitor Roster (`N = 2–4`):** Isolated git worktrees/branches (`workspace: "share"` or `git worktree add`). Give each competitor a distinct architectural seed or model family; forbid competitors from writing their ID or model name into code/comments.
3. **Hard DQ Gates (binary — any failure = `0.0 / DQ`):**
   - Exact shell commands that must exit `0` (build, typecheck, lint, test suite).
   - Zero stubs, TODOs, unrequested destructive diffs, or broken existing tests.
   - **Visual/Runtime Gate (mandatory for UI, graphics, or CAD/PCB tasks):** Every submission must produce real rendered screenshots covering realistic messy edge-case payloads (long text, markdown, URLs, narrow + wide viewports; plus a `375px`-wide phone downscale for static social cards). Judges inspect every screenshot directly via `read_file`; raw unrendered syntax, clipped/overflowing text, tiny cluttered card chrome, or broken controls is an instant DQ.
4. **Weighted 10-Point Rubric:** Pick a domain preset from [`references/rubrics.md`](references/rubrics.md) (weights summing to `1.0`).
5. **Target & Bounds:** Passing bar `>= 9.0 / 10.0` with `0 DQs`, `max_rounds = 3` (2 for fast visual/perf runs, higher for overnight runs), `prune_to = 2` after Round 1 when `N >= 3`, and landing policy (default: stage winning branch/PR and ask before merging to `main`).

Completion criterion: Brief, DQ commands, rubric weights, and roster are written down before any competitor starts.

## 2. Select Execution Engine

Read [`references/engines.md`](references/engines.md) for the active environment:

- **`run_workflow` (default in Antigravity):** Use [`scripts/workflow_template.py`](scripts/workflow_template.py) to run competitors in parallel `workspace: "share"` worktrees, execute independent DQ checks in Python, stage blind artifact copies (`round-N/blind/entry_a.*`), run single or parallel Gemini + Claude Opus (`claude_cli.py`) blind judges, and prune to top-2 after Round 1.
- **`/swarm` (when an active swarm exists or cross-provider competitor models are requested):** Pin heterogeneous competitors and domain-specialized judges on the shared board with direct verifier→judge handoffs.
- **Generic fallback (`git worktree` + parallel subagents):** Create isolated worktrees and score rounds with `python3 scripts/score_round.py`.

## 3. Round 1 — Blind Parallel Exploration

Dispatch all `N` competitors in parallel with the identical brief, DQ commands, and rubric. Each competitor returns:

1. Branch/worktree path + commit SHA + concise summary of approach and tradeoffs.
2. Raw output and pass counts from every DQ verification command.
3. For visual/UI/hardware tasks: absolute paths to rendered screenshots covering normal and edge-case payloads.

Completion criterion: Every competitor has committed its round-1 snapshot on its isolated branch (or timed out and been marked DQ).

## 4. Blind Judging & Cross-Pollination Nudges

Run deterministic DQ commands independently against each branch first — never trust self-reported test passes. Strip competitor identities and `worktree_path`, shuffle order (`Entry A`, `Entry B`, ...), and **stage blind artifact copies** (`entry_a.diff`, `entry_a_shot_1.png`) so paths can never leak competitor IDs.

**Domain-Specialized Judges:**
- **Code / Systems / Architecture / Perf / Hardware:** Reasoning/systems judge (e.g., Gemini 4 Neon / `pro`).
- **UI / Visual / UX / Design:** Visual/product judge (e.g., Claude Opus; if host Claude quota returns `429` or in `run_workflow`, invoke local `claude -p` via [`scripts/claude_cli.py`](scripts/claude_cli.py)).
- **Hybrid:** Run both judges in parallel on their respective rubric axes and combine weighted scores via [`scripts/score_round.py`](scripts/score_round.py).

**Anti-Drift & Tight Judging Rules:**
1. Verify every DQ gate (inspect staged diffs, DQ logs, and open every screenshot via `read_file`). Stay tight (**target `<= 20` tool calls**); rely on independent Python DQ/benchmark outputs instead of duplicating full benchmark runs.
2. Score every rubric axis `0–10` with concrete evidence (`file:line`, measurements, screenshot observations). Enforce zero grade inflation: `9.0+` means shippable with **zero remaining blockers**.
3. **Separate `blockers` from `nits`:** Only real `blockers` (spec violations, correctness/security bugs, visual breaks) hold a submission below `9.0`; optional stylistic `nits` do not trigger moving-goalpost loops. On Round 2+, pass each entry's anonymized `prior_blockers` and require judges to verify closure (`unclosed_blockers`).
4. Produce **direct nudges**: ranked leaderboard, exact `blockers` holding `#1` below `9.0`, and **specific ideas from rival entries to steal immediately**.

Compute final weighted totals, DQ zeroing, rankings, and stall flags deterministically via `scripts/score_round.py`.

## 5. Round 2..K — Judge-Nudged Hillclimb

Most quality gain lands in the R1→R2 cross-pollination jump. While `top_score < 9.0` (or `0` DQ-clean entries) and `round < max_rounds`:

1. **Prune trailing entries (`prune_to = 2`):** When `N >= 3`, advance the top 2 entries to Round 2+ so lockstep parallel turns do not stall on a distant #3/#4.
2. **Iterate directly on code** (no separate synthesis document). Feed advancing competitors the anonymized leaderboard, their `blockers`, optional `nits`, and concrete rival ideas to steal.
3. **Stall / Context-Bloat Reset:** Only reset a competitor when `score_round.py` flags `stalled: true` (stagnated below `8.6` or `>= 2` `unclosed_blockers` — never reset a leader near `9.0` over tiny cross-judge noise). Drop its conversation and spawn a fresh agent at `git checkout -B ... <commit_sha>` with only the brief and latest nudges.
4. Re-run deterministic DQ checks and blind judging.

Completion criterion: At least one DQ-clean implementation hits `>= 9.0 / 10.0`, or `max_rounds` is reached and the best verified candidate is escalated with remaining blockers.

## 6. Land Winner & Report

Once a verified submission reaches `>= 9.0 / 10.0` with `0 DQs` (or `max_rounds` finishes):

1. Re-run the full local verification suite on the winning commit.
2. Preserve the winning branch/commit cleanly. Stop and ask before merging to `main` or deploying unless the user explicitly authorized direct merge.
3. Remove losing temporary worktrees/branches.
4. Report the **unmasked leaderboard**, round-by-round score progression (`R1: 8.04 -> R2: 9.13`), winning branch/SHA, rival ideas adopted, remaining nits/blockers (if escalated), and key metrics or screenshot paths. Load the saved round JSON into [`assets/viewer.html`](assets/viewer.html) for interactive visual inspection of score trajectories, axis breakdowns, and defect diffs.
