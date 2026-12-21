---
name: ship
description: Automated build-verify-repair loop: routes coupled <=4-file work to capped persistent Astra (independent seams to parallel high), gates with local tests, runs blind Opus diff audit, and allows <=1 repair turn.
argument-hint: "[--base <ref>] [--gate-cmd '<cmd>'] <task brief>"
---

# Ship

One-command default engineering loop replacing manual `implement -> code-review -> repair` handoffs. Single-context `persistent` beats disjoint slicing on coupled features, while mandatory blind cross-family Opus review eliminates correlated blind-spot HIGH bugs.

Drive classification and blind diff review with `python3 <skill-dir>/scripts/ship_review.py` (see `--help`).

## 1. Route by Seam Coupling

Run `ship_review.py classify --files <paths...>`:
- **Coupled `<=4` files sharing state/invariants:** 1 single-context `gpt-6.3-astra` `persistent` worker (capped `<=60m` / `<=2` compactions via `astra-exec`, or `high` for fast turnaround).
- **Independent seams (`>=3` disjoint directories):** Parallel `gpt-6.3-astra` `high`/`medium` worktrees.
- **Single-file fix (`<2m`):** 1 `gpt-6.3-astra` `high` worker.

Never rely on Codex `persistent` alone for security/bypass audits (use `~/dev/raven` for deep security sweeps or `/fanout` first for inline guardrail checks).

## 2. Build, Gate & Blind Opus Audit

Implement in an isolated worktree/branch, then run `ship_review.py review --repo . --base <ref> --gate-cmd "<cmd>" --out tmp/ship_review.json`. The script fails fast on red local checks (exit `1`), pipes only the raw unified diff to blind `claude -p --model opus`, and writes a SHA-256 `proof_receipt` plus `tmp/ship_review.repair.md` on blockers (exit `3`).

## 3. Bounded 1-Turn Repair & Escalation

- **Exit `0` (`ship_ready: true`, `0` HIGH bugs):** Report worktree/commit, gate output, blind Opus score, and `proof_receipt`.
- **Exit `3` (blockers found):** Send `tmp/ship_review.repair.md` back to the same thread for **1 repair turn**, then re-run `ship_review.py review --repair-round 1`. Escalate any remaining blocker to the user (never loop past 1 repair).
