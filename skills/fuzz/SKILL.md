---
name: fuzz
description: Adversarial repo fuzzing, bug-class remediation, and permanent lint/AST/CI guards backed by a SHA-256 forced-proof receipt.
argument-hint: "[repo path, name, or URL] [optional focus or 'audit only']"
disable-model-invocation: true
---

# Fuzz

Adversarial full-repo fuzzing, remediation, and class-level prevention. Default mode fixes every confirmed finding and installs permanent guards; stop before edits only when `audit only` is passed.

## 1. Baseline & Branch Safety

Resolve target repo, record baseline SHA, run local checks, and map entry points/trust boundaries. If clean on `main`/`master`, create `fuzz/<YYYYMMDD-HHMM>`; if dirty or on a feature branch, stay put.

## 2. Adversarial Fuzz & 4-Axis Sweep

Read [AXES.md](AXES.md). Combine active fuzzing (boundary values, malformed encodings, injection/traversal, races, partial-write faults, native fuzzers) with a 4-axis static sweep (`Bugs`, `Security`, `Reliability/Perf`, `Architecture`):

- **Deep security/pentest sweeps:** Route to `~/dev/raven` (2x repro-verified hunter, zero Codex cyber-classifier friction).
- **Inline repo/guardrail/bypass sweeps:** Always run `/fanout` first regardless of repo size via `python3 <skill-dir>/scripts/fuzz_proof.py sweep-cmd --run` (see `--help` for glob/budget flags), since OpenAI's cyber classifier blocks or self-censors Codex `persistent` on bypasses even in small repos.
- Confirm surviving `/fanout` candidates with targeted `astra-exec --effort high` red reproducers. Optionally layer a capped (`<=60m`/`<=2` compactions) defensive `persistent` pass for deep non-security reliability bugs and triage its findings through a blind Opus severity filter before editing.

## 3. Reproduce Red & Fix by Bug Class

Build a deterministic red reproducer before editing application code. Read [PREVENTION.md](PREVENTION.md). Fix all instances per bug class (architectural seams -> security/high -> medium/low -> permanent guards) using the strongest feasible guard:
1. Architecture/types making invalid states unrepresentable at the boundary.
2. Static/AST/Semgrep rule blocking the category.
3. Local/CI gate wiring + concise property/fuzz tests.

Stop before edits if `audit only`.

## 4. Converge & Forced-Proof Receipt

Run a fresh confirmation audit over `git diff <baseline>..HEAD`, verify every new guard fails on the bad pattern, and emit a passing SHA-256 receipt via `python3 <skill-dir>/scripts/fuzz_proof.py receipt` (see `--help`). Commit logically on the working branch; stop before pushing, merging to `main`, or deploying. Report bug classes fixed (`red -> green`), guards added, receipt SHA-256, and blockers.
