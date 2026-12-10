---
name: contribute
description: Vet, align, locally reproduce, and guide upstream OSS contributions for a public GitHub repo via a receipt-gated pipeline and chained /fanout sweeps. Use when contributing upstream, hunting fix candidates, mining maintainer norms, or guiding a PR/issue.
argument-hint: "[owner/repo|URL|path] [--from=issue-approved] [--candidate=<slug>]"
---

# Contribute

Norm-aligned, `RED -> GREEN` verified, keeping security bugs private. Zero public GitHub writes (`gh repo fork`, `git push`, `gh pr create`) before Stage 6 approval.

## Stage 0: Read-Only Mine & Viability Gate

Run read-only inspection (`contribute_mine.py --help` lists overrides; installs pre-push guard, zero forking):

```bash
python3 <skill-dir>/scripts/contribute_mine.py mine <owner/repo>
```

Check `<workdir>/norm_packet.json` (`norm_packet.md`): halt on private/archived/remote-mismatched repos, `HOLD_AI_BAN` (bans, honeypots, zero-width traps), or `HOLD_NO_EXTERNAL_PRS` (`0` external human merges excluding bots/core).

## Stages 1–3: Chained `/fanout` Sweeps (`norms` -> `scan` -> `disprove`)

Run the 3-stage cloud `/fanout` chain (`--dry-run` first, `--budget-usd` capped; never `--panel local` or `omarchy` when `CONTRIB_GPU_BUSY=1`):

```bash
python3 <skill-dir>/scripts/contribute_mine.py fanout-plan <workdir> --panel diverse-3 --budget-usd 0.45 --dry-run  # preview, then --execute
```

1. **Fanout 1 (`pr_history_manifest` -> `synth-profile` -> `acceptance_profile.md`):** Weigh merged vs. closed PR diffs above README (`ISSUE_FIRST`/`DISCUSSION_FIRST`/`DIRECT_PR`, p75 size, tests, rejection triggers).
2. **Fanout 2 (`repo_scan_manifest` -> `extract-candidates`):** Uses `acceptance_profile.md` (`--context-file`) on release/`<=60d` hot files, external-PR dirs, and zero-PR triaged issues; skip features/nitpicks.
3. **Fanout 3 (`--disprove-model auto` -> `rank-candidates` -> `candidates_ranked.md`):** Kills intentional, load-bearing, duplicate, or out-of-scope claims. **HARD ROUTE** security vulns (`SECURITY_VULN_PRIVATE`) to `/bounty` (`SECURITY.md`), never public PR/issue. Stop (`no honest contribution found`) if `0` survive.

## Stage 4: Local Reproduction & Minimal Fix (`RED -> GREEN`)

No repro, no submission. Keep default branch clean; branch `fix/<slug>` in `<workdir>/repo` for `#1` survivor:
1. Prove deterministic **RED** on clean upstream `HEAD` -> `red.log` (drop if no repro or intentional).
2. Write minimal fix + regression test within p75 norm (`git commit -s` if `requires_dco`).
3. Prove **GREEN** (`green.log`), export `fix.diff`, and pass every `norm_packet.json` linter/formatter/typecheck/test check (`exit 0`).

## Stage 5: Voice Polish & Proof Receipt Gate

Shape `draft.md` to merge patterns, PR template, and `user_voice` with AI disclosure if required and zero OPSEC leaks. Emit SHA-256 receipt (blocks `DIRECT_PR` on `ISSUE_FIRST`/`DISCUSSION_FIRST` until `--issue-approved-url` is passed; repeat `--ci-cmd` per check):

```bash
python3 <skill-dir>/scripts/contribute_gate.py check --workdir <workdir> --candidate-slug <slug> \
  --submission-path <ISSUE_FIRST|DISCUSSION_FIRST|DIRECT_PR|PRIVATE_SECURITY_DISCLOSURE> \
  --draft-file draft.md --diff-file fix.diff --red-log red.log --green-log green.log --ci-cmd "<cmd>" --out contrib_receipt.json
```

## Stage 6: Human Review & Guided Walkthrough (HARD STOP)

Present summary, `RED -> GREEN` proof, `contrib_receipt.json` SHA-256, risks, and copyable draft; wait for `go`:
- **`ISSUE_FIRST` / `DISCUSSION_FIRST`:** Share Issue/Discussion URL + draft; wait for ack, resume via `--from=issue-approved --issue-approved-url <url>`.
- **`DIRECT_PR` (or post-ack):** Re-run gate with `--post-approval` to unlock pre-push hook; guide `gh repo fork <owner/repo> --remote` -> `git push` -> `gh pr create` -> **CLA click-through** (give exact URL/checkbox; pause until signed, never claim signed).
- **Post-Review Follow-Up:** Apply scoped feedback without arguing, re-run Stages 4–5 on scope change, or accept rejection gracefully.
