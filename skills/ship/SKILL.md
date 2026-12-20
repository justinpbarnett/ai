---
name: ship
description: Automated build-verify-repair loop. Routes coupled <=4-file work to single-context capped persistent Astra (independent seams to parallel high), gates with local tests, runs a mandatory blind Opus diff audit, and triggers at most 1 repair turn before returning a verified diff.
argument-hint: "[--base <ref>] [--gate-cmd '<cmd>'] <task brief>"
---

# Ship

One-command default engineering loop replacing manual `implement -> code-review -> repair` handoffs. Empirically calibrated from 6 controlled workflow experiments: single-context `persistent` beats disjoint slicing on coupled features (`8.0` vs `6.0`), while mandatory blind cross-family Opus review eliminates correlated blind-spot HIGH bugs (`0` vs `1`).

## 1. Route by Seam Coupling

Run `python3 <skill-dir>/scripts/ship_review.py classify --files <paths...>` (or inspect the target scope):

- **Tightly coupled `<=4` files sharing state/invariants:** 1 single-context Codex `gpt-6.3-astra` worker with `reasoningEffort: "persistent"` (capped by `astra-exec` at `<=60m` / `<=2` compactions; or `high` when speed beats depth).
- **Truly independent subsystem seams (`>=3` disjoint modules):** Parallel Codex `gpt-6.3-astra` `high`/`medium` workers in isolated worktrees.
- **Small single-file fix (`<2 min`):** 1 `gpt-6.3-astra` `high` worker.

Never use Codex `persistent` alone for security/bypass audits (defer deep security sweeps to `~/dev/raven` or run `/fanout` first for inline guardrail checks).

## 2. Build & Deterministic Gate

Implement the change in an isolated worktree (or target branch) and pass the exact local test/lint gate (`--gate-cmd`). Do not call the blind reviewer until deterministic checks exit `0`.

## 3. Mandatory Blind Cross-Family Opus Audit

Run the deterministic gate + blind Opus diff reviewer (`--dry-run` first if verifying flags):

```bash
python3 <skill-dir>/scripts/ship_review.py review \
  --repo . --base HEAD --gate-cmd "pytest -q" \
  --out tmp/ship_review.json
```

`ship_review.py` strips agent identity/traces, sends only the unified diff to local `claude -p --model opus`, and emits `tmp/ship_review.json` (with `proof_receipt` SHA-256) plus `tmp/ship_review.repair.md` whenever `high_bugs` is non-empty or `ship_ready` is `false`.

## 4. Bounded 1-Turn Repair & Return

- If `ship_ready: true` and `len(high_bugs) == 0`: stop and report commit/worktree, gate output, blind Opus score, and `proof_receipt`.
- Otherwise: feed `tmp/ship_review.repair.md` back to the **same** implementation thread for **1 targeted repair turn**, re-run `ship_review.py review`, and halt after `<=1` repair cycle (escalate any remaining blocker to the user).
