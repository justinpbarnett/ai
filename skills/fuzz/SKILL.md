---
name: fuzz
description: Relentlessly fuzz a repo for bugs, security flaws, resilience gaps, and refactoring opportunities, then fix every finding and add class-level lint, architecture, and CI guards.
argument-hint: "[repo path, name, or URL] [optional focus or 'audit only']"
disable-model-invocation: true
---

# Fuzz

Adversarial full-repo fuzzing, remediation, and permanent class-level prevention. Default mode fixes every confirmed finding and adds permanent guards; stop before edits only when `audit only` is passed.

## 1. Resolve Target & Baseline

1. Resolve target repo (`cwd`, explicit path, `./<name>`, `../<name>`, or `~/dev/<name>`). Record baseline SHA and run the repo's local check suite.
2. If clean on `main`/`master`, create branch `fuzz/<YYYYMMDD-HHMM>`. If dirty or on a feature branch, stay put and preserve existing changes.
3. Map entry points, trust boundaries, and existing linters/typecheckers/scanners.

## 2. Adversarial Fuzz & 4-Axis Sweep

Read [AXES.md](AXES.md). Combine **active fuzzing** (isolated temp dirs/mocked services: boundary values, malformed encodings, injection/traversal, races, partial-write faults, native fuzzers & static scanners) with a **4-axis static sweep** (`Bugs`, `Security`, `Reliability/Perf`, `Architecture`):

- **Route deep security/pentest sweeps to `~/dev/raven`** (your dedicated red-team hunter with 2× repro verification and zero Codex cyber-classifier friction).
- For inline repo/guardrail/bypass sweeps inside `/fuzz`, **always run `/fanout` first regardless of repo size** (OpenAI's standard cyber classifier blocks or self-censors Codex `persistent` on bypass detection even on small 3-file targets):
  ```bash
  python3 <skill-dir>/scripts/fuzz_proof.py sweep-cmd --glob "src/**/*.py" --panel diverse-3 --waves 2 --blackboard-limit 12 --budget-usd 0.20 --run
  ```
- Confirm surviving `/fanout` candidates with targeted `astra-exec --effort high` reproducer tests. Optionally layer a capped (`<=60m`/`<=2` compactions) single-context `gpt-6.3-astra` `persistent` defensive pass strictly for deep non-security reliability/lifecycle/data-integrity bugs, and filter its findings through a blind cross-family Opus severity check before editing. Log `file:line`, failure mode, severity, and **bug class**.

## 3. Reproduce Red & Plan by Bug Class

Build one fast deterministic **red** reproducer for every runtime bug/vulnerability before editing application code. Collapse findings into bug classes ordered: (1) architectural seams, (2) security & critical/high bugs, (3) medium/low bugs & resilience, (4) class-level lint/AST/CI/property guards. Stop here if `audit only`.

## 4. Fix, Deepen & Permanently Guard

Read [PREVENTION.md](PREVENTION.md). For every bug class, fix all instances cleanly in small green batches and install the highest feasible guard:
- **Tier 1 (Architecture/Types):** make invalid states unrepresentable at the boundary.
- **Tier 2 (Static/AST/Semgrep):** block the category statically; suppress inline only with an invariant comment.
- **Tier 3 (CI & Local Gate):** wire every new check into local and CI verification.
- **Tier 4 (Property/Fuzz Tests):** lock behavioral invariants with concise boundary/property tests.

## 5. Converge, Verify & Emit Forced-Proof Receipt

1. Run a fresh confirmation audit over `git diff <baseline>..HEAD` (or cross-family `/fanout map --panel diverse-3 --disprove-model auto`) and confirm every new guard fails on the bad pattern.
2. Emit and verify the mandatory SHA-256 forced-proof receipt (must exit `0`, proving reproducers turned green, full gate passed, and guard/test files are hashed):
   ```bash
   python3 <skill-dir>/scripts/fuzz_proof.py receipt --repo . --baseline <baseline-sha> \
     --repro-cmd "<repro-cmd>" --gate-cmd "<full-gate-cmd>" --guard-files <guard-or-test-paths...> --out tmp/fuzz_receipt.json
   ```
3. Commit logically on the working branch; stop before pushing, merging to `main`, or deploying. Report scope, bug classes fixed (`red -> green`), permanent guards added, `fuzz_receipt.json` SHA-256, and deferred blockers.
