---
name: shrink
description: Canonical code-simplification and refactoring engine. Shrinks bloat, complexity, comment noise, and redundant tests behind deterministic keep/revert gates (replaces legacy /refactor).
argument-hint: "[target path|repo|package|concern] [audit only | prod only | --max-iters N]"
disable-model-invocation: true
---

# Shrink

Drive every scan, gate, and mutation check with `python3 <skill-dir>/scripts/shrink_engine.py` (see `--help` for flags). Design for **deep modules**: shrink the **interface**, apply the **deletion test**, keep **locality** tight, and require two **adapters** to earn a **seam**. Every shrink commit must be behavior-preserving.

**Routing:** Prefer single-context `gpt-6.3-astra` (`effort: "persistent"`, hard stop `<=45-60m` or `<=2` compactions) for deep AST reduction, or `Gemini 4 Neon` (`high`) to conserve Codex quota. Avoid fixed `gpt-6.3-astra` (`high`) on aggressive targets (stalls early). Reject code-golf density (`>120ch` line packing without real AST node reduction).

## 0. Baseline & Branch Safety

1. Resolve target repo and confirm a green local test/lint `--test-cmd`. If clean on `main`/`master`, create `shrink/<YYYYMMDD-HHMM>`; if dirty or on a feature branch, stay put.
2. Snapshot baseline SHA, run `shrink_engine.py scan <target>` (shard by package if `total_code_sloc > 10,000`; pass `--lock-mode minimal` if `>40%` of tests lock), then `shrink_engine.py baseline <target>` and copy `.shrink/baseline.json` to `.shrink/initial.json`. Stop here if `audit only`. Optionally run `audit-prose` for bloated `AGENTS.md`/`CLAUDE.md`.

## Lane 0: Auto-Fix (Zero LLM)

Run `shrink_engine.py auto-fix <target>`, re-run `--test-cmd`, commit on green and refresh `baseline.json` (or revert on red).

## Lane 1: Production Shrink (Tests READ-ONLY)

Read [GATES.md](GATES.md). Work top-down through ranked candidates: dead code/internal exports/test-only symbols, duplicate blocks, shallow wrappers/speculative seams, god functions/files (`--allow-split` when decomposing), and narrating comments (`--allow-comment-only`).

Run one coherent hypothesis per iteration via `shrink_engine.py gate <target> --lane prod --baseline .shrink/baseline.json --test-cmd "<cmd>" --hypothesis "<text>"`. Commit and refresh baseline on `KEEP`; revert working tree immediately on `REVERT`. Log latent bugs to `.shrink/bugs.md`.

## Lane 2: Business-Rule Test Pruning (Prod READ-ONLY, Runs Last)

Skip if `prod only`. Read [TEST-PRUNING.md](TEST-PRUNING.md). Re-scan `--lane test` (optionally pre-triage large suites with `/fanout` `redundant_tests.md` + `--disprove-model auto` as advisory only). Never edit `LOCKED` tests. Triage clusters into `KEEP`, table-driven `CONSOLIDATE`, or `DELETE`. Every deleted test on a non-trivial target (`CC >= 2`) must return `KILLED` from `shrink_engine.py mutate-check`. Gate with `--lane test` and commit/revert.

## Lane 3: Fresh Contrastive Audit & Report

Run a fresh-context or cross-family `/fanout` audit over `git diff <baseline-sha>..HEAD` checking for silent behavior drift, dropped guards, or code-golfing. Fix/revert defects, re-run full local checks, keep commits local (never push/merge), and emit `shrink_engine.py report` plus audit-only macro feature-cut proposals.
