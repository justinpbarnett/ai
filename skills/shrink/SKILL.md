---
name: shrink
description: Canonical code-simplification and refactoring engine. Iteratively shrinks code bloat, complexity, comment noise, layout sprawl, and redundant tests behind deterministic keep/revert gates (replaces legacy /refactor).
argument-hint: "[target path|repo|package|concern] [audit only | prod only | --max-iters N]"
disable-model-invocation: true
---

# Shrink

Drive every scan, gate, and mutation check with `python3 <skill-dir>/scripts/shrink_engine.py` (invoked from this skill's directory; language-agnostic with first-class support for Go, Python, C#/.NET, Vue/Svelte, TS/JS/TSX, PHP, Rust, C/C++, and Shell). Design for **deep modules**: shrink the **interface**, apply the **deletion test**, keep **locality** tight, and require two **adapters** to earn a **seam**. Keep every shrink commit strictly behavior-preserving.

**Model & Effort Routing (Empirically Verified):** Prefer single-context `gpt-6.3-astra` (`effort: "persistent"`) with a **hard stop cap (`<=45-60m` wall clock or `<=2` compactions)** for deep structural AST reduction, or `Gemini 4 Neon` (`high`) when conserving Codex quota; avoid fixed `gpt-6.3-astra` (`high`) for aggressive targets (it stalls early). Always verify readability (`>120ch` line bloat and real AST node reduction, not line-packing).

## Step 0 — Target, Branch & Baseline

1. **Resolve target** from arguments (explicit path, `./<name>`, `../<name>`, `~/dev/<name>`, or `cwd`); track repo root and optional focus path.
2. **Isolate branch safely**: inspect `git status` and current branch. If clean on `main`/`master`, create `shrink/<YYYYMMDD-HHMM>`. If on a feature branch or dirty, stay put and preserve existing changes.
3. **Discover verification commands** from repo docs, manifests, `Makefile`, and CI workflows (tests, race, lint, typecheck, invariant checks). Run them once to confirm a green baseline and record any pre-existing failures.
4. **Snapshot baseline & hotspots**: record baseline commit SHA, run `shrink_engine.py scan <target> --top 25` (add `--deep` for external dead-code/clone tools). If `total_code_sloc > 10,000`, **shard package-by-package** from `scan`'s `packages` list (one focused package per loop or disjoint `/swarm` workers) instead of one repo-wide pass. On security/auth/compliance codebases where standard keyword locking locks >40% of tests, pass `--lock-mode minimal` (persisted in `baseline.json` for `gate`). Then run `shrink_engine.py baseline <target> [--lock-mode minimal]` and copy `.shrink/baseline.json` to `.shrink/initial.json`.
5. If `audit only` was passed, stop here and report the baseline metrics and ranked candidates. Optionally run `shrink_engine.py audit-prose <target>` to spot bloated always-loaded `AGENTS.md`/`CLAUDE.md` prose or enforceable rules that belong in lints/tests instead of markdown.

**Done when:** target scope, branch safety, green `--test-cmd`, baseline SHA, `.shrink/initial.json`, `.shrink/baseline.json`, and the ranked candidate queue are recorded.

## Lane 0 — Deterministic Auto-Shrink (zero LLM)

1. Run `shrink_engine.py auto-fix <target>` (language modernizers and canonical formatter; skips `LOCKED` tests and automatically rolls back `go fix` if `go build ./...` fails).
2. Run `--test-cmd`. If green and `git diff` is non-empty, commit (`shrink(auto): deterministic modernizers and format`) and refresh `shrink_engine.py baseline <target>`. If red, revert immediately.

**Done when:** deterministic auto-shrink is applied and committed (if changed), verification is green, and `.shrink/baseline.json` reflects `HEAD`.

## Lane 1 — Production Code Shrink (tests READ-ONLY)

Read [GATES.md](GATES.md) before editing. Work top-down through the deterministic candidate queue (use `shrink_engine.py scan <target> --lane prod --kind duplicate_block --top 40` or `--kind shallow_wrapper` to drill into high-yield categories reported in `Candidates (...)`):

1. **Dead code, dead internal exports & test-only symbols** — apply the **deletion test**; delete `dead_helper`, `dead_internal_export`, and `test_only_symbol` (dead prod code kept alive only by tests — cut its orphaned tests in Lane 2), or inline `single_caller_helper`.
2. **Duplicate blocks & rules** — extract one deep **module** with high **leverage** and **locality**.
3. **Shallow wrappers & speculative seams** — deepen by shrinking the **interface**; keep a **seam** only where two **adapters** earn it.
4. **God functions & god files** — cut cognitive complexity and nesting while keeping **locality** cohesive (pass `--allow-split` to `gate` for pure god-file decompositions that add small file-header AST overhead).
5. **Narrating comments** — replace with self-documenting names, types, and extractions, then remove stale comments (pass `--allow-comment-only` for comment-only cleanup; preserve every directive in [GATES.md](GATES.md)).

Run one coherent hypothesis per iteration (or one 2-step **macro-move transaction** per [GATES.md](GATES.md)) and gate it with `shrink_engine.py gate <target> --lane prod --baseline .shrink/baseline.json --test-cmd "<cmd>" --hypothesis "<text>"`:

- **Exit `0` (`KEEP`):** commit (`shrink: <hypothesis>`) and refresh `shrink_engine.py baseline <target>`.
- **Exit `1` (`REVERT`):** revert all working-tree changes from this step immediately.
- **Latent bugs, plateau stop & context reset:** follow `.shrink/bugs.md`, stop triggers, and the 10-iteration context reset in [GATES.md](GATES.md).

**Done when:** a stop trigger fired, every kept commit passed `gate --lane prod` with zero test-file edits, working tree is clean, and any latent bugs are recorded in `.shrink/bugs.md`.

## Lane 2 — Business-Rule Test Pruning (prod READ-ONLY, runs LAST)

Skip if `prod only` was passed. Read [TEST-PRUNING.md](TEST-PRUNING.md) before editing tests.

1. Re-run `shrink_engine.py scan <target> --lane test --top 25` so test candidates reflect final production code.
2. *(Optional multi-model pre-triage)* For large test suites, pre-rank redundant tests via sibling `/fanout` (`fanout.py map --glob "tests/**/*.py" --system-file <skills-dir>/fanout/examples/scorers/redundant_tests.md --schema <skills-dir>/fanout/examples/scorers/scorer_schema.json --panel diverse-3 --all-models-per-item --disprove-model auto --budget-usd 0.10`) *before* deterministic verification—treat only Stage-2 confirmed items as candidates, never as edit authority on their own.
3. Keep every `LOCKED` suite untouched; triage flagged clusters into `KEEP`, table-driven `CONSOLIDATE`, or 3-question-gated `DELETE` per [TEST-PRUNING.md](TEST-PRUNING.md).
4. For every deleted test covering a non-trivial function (CC >= 2), run `shrink_engine.py mutate-check <file> --func <name> --test-cmd "<cmd>"` (require exit `0` / `KILLED`; treat exit `2` as `ERROR`).
5. Gate every logical cluster with `shrink_engine.py gate <target> --lane test --baseline .shrink/baseline.json --test-cmd "<cmd>" --hypothesis "<text>"`; commit on `KEEP` and refresh baseline, or revert on `REVERT`.

**Done when:** every flagged test cluster is triaged, every deleted non-trivial target returned `KILLED` from `mutate-check`, every kept cluster passed `gate --lane test` with zero production edits, and `LOCKED` counts are unchanged.

## Lane 3 — Fresh Contrastive Verification & Report

1. Run a fresh-context audit (fresh subagent or cross-family `/fanout map --panel diverse-3 --all-models-per-item --disprove-model auto` over `git diff <baseline-sha>..HEAD`) checking for silent behavior changes, dropped error/security guards, code-golf density, or god-file collapse. Fix or revert any defect and re-run the full local verification gate until green.
2. Keep all commits local on the working branch; leave pushing, merging to `main`, and PRs to the user.
3. Run `shrink_engine.py report <target> --baseline .shrink/initial.json --ledger .shrink/results.tsv` and report: **Metrics table** (before/after deltas + plateau status), **kept commits**, **test-pruning ledger**, `.shrink/bugs.md` findings, and **Macro Feature-Cut Proposals (audit-only)** for any high-LOC/low-leverage subsystems or hand-rolled components where major reduction requires a human-approved feature cut or tool delegation.

**Done when:** fresh contrastive diff audit is clean, the full repo verification gate passes green, working tree is clean, and the final report is delivered.
