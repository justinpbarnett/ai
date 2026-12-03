---
name: fuzz
description: Relentlessly fuzz a repo for bugs, security flaws, resilience gaps, and refactoring opportunities, then fix every finding and add class-level lint, architecture, and CI guards.
argument-hint: "[repo path, name, or URL] [optional focus or 'audit only']"
disable-model-invocation: true
---

# Fuzz

Adversarial full-repo fuzzing, remediation, and permanent class-level prevention. Default mode fixes every confirmed finding and adds permanent guards; stop before edits only when the user passes `audit only`.

## 1. Resolve target and baseline

1. **Resolve the repo** from arguments (fallback to `cwd`):
   - Explicit path: resolve to absolute path; use `git rev-parse --show-toplevel` for the repo root and preserve any subdirectory as the focus scope.
   - Short name: check `./<name>`, `../<name>`, and `~/dev/<name>` (and one level under `~/dev/*/<name>`). Ask only if zero or multiple matches exist.
   - Git URL: clone into a temporary directory unless the user named a destination.
2. **Isolate work safely**:
   - Inspect `git status`, current branch, and recent commits (`git log -n 10 --oneline`).
   - If the tree is clean and on the default branch (`main`/`master`), create a working branch `fuzz/<YYYYMMDD-HHMM>` before editing. If already on a feature branch or dirty, stay put and preserve existing changes.
3. **Map the terrain**:
   - Read repo instructions (`AGENTS.md`, `CLAUDE.md`, `README.md`, `CONTEXT.md`, CI workflows, manifests, linter/type configs).
   - Identify languages, entry points (CLI, HTTP/RPC, jobs, parsers, UI, scripts), trust boundaries, and existing local check commands (build, test, lint, typecheck, security scan).
   - Run the existing local check suite to establish a clean baseline (record pre-existing failures separately so real regressions stay distinguishable).

**Done when:** target root and scope are locked, branch safety is handled, entry points and trust boundaries are mapped, and the baseline check result is recorded.

## 2. Fuzz and audit (adversarial sweep)

Read [AXES.md](AXES.md) before starting. Combine **active fuzzing** with **adversarial static auditing** across the entire target surface.

1. **Active fuzzing** (isolated local fixtures, ephemeral temp dirs, mocked external services only—keep production data and live external endpoints untouched):
   - Exercise real entry points with the adversarial corpus in [AXES.md](AXES.md): boundary values, malformed encodings, injection payloads, path traversal, out-of-order state transitions, concurrency races, crash/partial-write faults, and resource-exhaustion inputs.
   - Run language-native fuzzers or property tests (`go test -fuzz`, `cargo fuzz`, `proptest`, `hypothesis`, `fast-check`) and installed static/security scanners (`semgrep`, `ruff`, `eslint`, `clippy`, `golangci-lint`, `gosec`, `bandit`, `npm/cargo/pip audit`, `mypy`/`pyright`, `tsc`) against the repo.
   - Write targeted throwaway fuzz harnesses for critical parsers, handlers, auth checks, and state machines when none exist.
2. **Adversarial static audit across all four axes** (from [AXES.md](AXES.md)):
   - **Bugs & Correctness**
   - **Security & Trust Boundaries**
   - **Reliability & Performance**
   - **Architecture & Deepening** (apply the **deletion test** and hunt shallow modules, leaked seams, duplicated rules, and primitive obsession)
   - When the host supports subagents and the repo has >15 source files, fan out parallel read-only subagents (one per axis, or sharded by subsystem for large repos) using the brief in [AXES.md](AXES.md). Otherwise work each axis sequentially in full.

**Done when:** every axis and every reachable entry point in scope has been probed, and every finding is logged with `file:line`, failure mode, severity (`critical`/`high`/`medium`/`low`), and **bug class** (the general category of failure, not just the instance). Note any unreachable surface explicitly.

## 3. Reproduce and plan by bug class

1. **Prove bugs and security flaws red first**: for every runtime bug or vulnerability, build one fast, deterministic command or minimal harness input that goes **red** on the exact failure before editing application code. Mark static-only or architectural findings with exact code citations.
2. **Collapse findings into bug classes**: group related findings that share a root cause or missing invariant so one architectural deepening or lint rule eliminates the whole class at once.
3. **Order execution by dependency**:
   1. Architectural seams & deepened boundaries (eliminate classes by construction first).
   2. Security vulnerabilities & critical/high bugs.
   3. Medium/low bugs, resilience gaps, and refactoring opportunities.
   4. Class-level static/lint/AST rules, CI gates, and property/fuzz tests.

If `audit only` was requested, stop here and present the grouped report with reproducers and recommended guards.

**Done when:** every confirmed runtime issue has a **red** reproducer (or explicit proof), findings are grouped by bug class, and execution order is set.

## 4. Fix, deepen, and permanently guard

Read [PREVENTION.md](PREVENTION.md) before writing guards. Work in small, coherent, runnable batches—keep the build and tests green after each batch.

For **every bug class**:

1. **Fix every instance** cleanly in self-documenting code. Separate behavioral fixes from pure refactors so regressions stay obvious.
2. **Install the strongest feasible class-level guard** from [PREVENTION.md](PREVENTION.md) (climb as high up the hierarchy as the repo supports):
   - **Tier 1 — Unrepresentable by architecture/types:** deepen the module boundary, parse untrusted input at the edge into validated domain types, collapse duplicated rules into one source of truth, or route risky primitives through one safe adapter.
   - **Tier 2 — Blocked statically (lint / AST / Semgrep):** tighten existing linter/typechecker rules or add a repo-local AST/structural/lint rule that fails on any future instance of the bug class. Solve violations at the root; permit an inline suppression only with a one-line invariant comment.
   - **Tier 3 — Enforced continuously (CI & local gate):** wire every new linter, type check, security scan, architectural check, and fuzz/property check into both the repo's local verification command and CI workflow.
   - **Tier 4 — Contract-locked (property / fuzz / regression tests):** add concise property, fuzz, or boundary tests locking in the discovered invariants.
3. **Verify each batch**: re-run the **red** reproducers (must turn **green**) and the relevant checks before starting the next batch.

If a finding requires a breaking public API change, destructive migration, or external credentials/decision, record it as **deferred** with exact impact and options; fix every non-blocked finding.

**Done when:** every non-deferred finding is fixed, every fixed bug class has at least one durable class-level guard (Tier 1–3 where feasible, plus Tier 4 for behavioral invariants), and all throwaway fuzz scripts and debug logs are removed.

## 5. Converge and verify

1. **Second-pass confirmation fuzz**: run a fresh adversarial pass (fresh subagent when available) over the full diff (`git diff <baseline>`) and modified entry points to catch regressions, new edge cases, or bypasses of the new guards. If anything new surfaces, loop back to Step 4 until clean (cap at 3 cycles; escalate genuine blockers).
2. **Prove the guards actually fire**: sanity-check that newly added lint/AST/CI checks fail on the bad pattern and pass on the fixed repo.
3. **Run the full local gate**: execute every build, test, typecheck, linter, security check, and fuzz/property check locally until the entire gate is **clean green**.
4. **Commit cleanly** (if inside a git repo and edits were made): stage and commit coherent logical changes on the working branch. Stop before pushing, merging to `main`, opening external PRs, or deploying.

**Done when:** confirmation fuzz finds zero new issues, every original **red** reproducer is **green**, every new guard is verified active, and the full local gate passes cleanly.

## Report

Deliver a concise summary covering:

- **Scope & baseline**: target repo, branch/commits, surface covered (and any gaps).
- **Findings fixed by bug class**: table of `Class | Severity | Instances Fixed | Reproducer (red → green)`.
- **Permanent prevention added**: architectural deepenings, new lint/AST/type/security rules, CI/local gate updates, and property/fuzz tests.
- **Verification**: exact commands run and results (including guard negative-test confirmation and second-pass fuzz result).
- **Deferred items** (if any): why blocked and decision needed.
