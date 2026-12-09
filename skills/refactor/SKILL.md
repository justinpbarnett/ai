---
name: refactor
description: Find, prioritize, and verify codebase improvements with a resumable scan and review loop; prunes tests to business rules, replaces comments with clear code, and arranges folders by what changes together.
argument-hint: "[paths or concern; fallout of a change; audit only; prepare a goal]"
disable-model-invocation: true
---

# Refactor

Drive the workflow with `scripts/improve_codebase.py` relative to this skill's directory, not the project directory.
The CLI tracks evidence and computes progress; you judge findings, change code when authorized, and verify behavior.

1. **Scope.** Read repo instructions and status, then name the requested scope using the commands in [cli.md](references/cli.md).
   For fallout, select the actual base commit and check the diff, callers, and wiring before editing.
   For whole-repo work, use named slices without losing the parent backlog.
   Preserve existing work and treat outside-scope observations as context, not edit authority.
   Audit-only means no application edits; the scanner may write ignored local state.
   For an explicit goal request or a potentially matching focused goal, read [goal-loop.md](references/goal-loop.md) before attaching any work.
2. **Scan.** Run `doctor` and `scan`, then use `next` and `review prepare` on the named run instead of rediscovering scope from chat history.
   Inspect gaps using [languages.md](references/languages.md).
   Use project tooling to distinguish a real defect from a parser limitation, and keep unrelated verified work moving when a gap remains.
   Continue from valid evidence on resume; use `--full` only for a requested or justified fresh investigation.
3. **Baseline and review.** Read [workflow.md](references/workflow.md) for the three review axes, Fowler reference, architecture judgment, and delegation rules.
   Read [lean-rules.md](references/lean-rules.md) for the three lean rules (tests, comments, layout), their keep lists, and their validation; triage every `tests`, `comments`, and layout candidate against it.
   *(Optional multi-model triage)* For large repos (`> 15` files), fan out architecture/lean-rule pre-triage via sibling `/fanout` (`fanout.py map --panel diverse-3 --all-models-per-item --disprove-model auto --waves 2 --blackboard-limit 12 --budget-usd 0.15`), treating only Stage-2 confirmed items as candidate evidence to record in the receipt.
   Declare the verification manifest from actual project commands and interfaces and exercise representative behavior before editing.
   Fill the generated receipt with actual source evidence, then import it and batch related triage and verification records.
   Triage candidates by maintenance impact, not metrics alone, and classify fallout against the base.
   **Ready to edit:** discovery coverage and relevant real behavior are accounted for, and the next finding is actionable with a safe verification path.
   In audit-only mode, stop before edits and report findings, debt, reused coverage, gaps, and next actions.
4. **Transform and verify.** Pick dependency-ready findings and work in small coherent batches; use parallel workers only for independent changes.
   Mark work pending verification, rescan, and confirm through current checks, real user flows, and source/caller review before closing findings.
   Separate end-to-end reproduced bugs from behavior-preserving transformations.
   Move files in rename-only batches, and prune tests in the final batch after every refactor and move is verified.
   Continue independent safe work when another finding is blocked; do not fix by disabling checks or moving code outside scope.
5. **Converge.** Repeat discovery for affected inputs, then run the distinct confirmation review for units still due (optionally backing the final diff review with cross-family `/fanout map --panel diverse-3 --all-models-per-item --disprove-model auto` over `git diff <base>..HEAD` before `complete`).
   After a genuine fix/review cycle use `scan --checkpoint`; after three no-progress cycles, report the blocker rather than oscillating.
   Re-run the documented full gate and affected product behavior; record the final diff review.
   **Done:** `complete` returns zero for the current run's scope and source, or report partial and name the unmet gates.
   A verified slice does not complete its parent run.

Report verified improvements, score and coverage, real before/after results, diff statistics including untracked files, and any unresolved findings or unavailable checks.
Include test count, removable comment count, and layout locality before and after.
Report sequential confirmation if independent reviewers were unavailable.
Leave commits, pushes, pull requests, deployments, and goal lifecycle controls to the user or explicitly authorized workflow.
