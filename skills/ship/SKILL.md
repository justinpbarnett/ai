---
name: ship
description: "Implement a focused change, verify it in use, run local checks and get a blind Opus diff review with at most one repair turn. Use $ship --spec for a full build from a supplied spec followed by the same independent review."
---

# Ship

- `$ship fix the login bug` runs the focused workflow.
- `$ship --spec docs/SPEC.md` runs [build-from-spec](../build-from-spec/SKILL.md) through clean verification, then the independent review below. Accept a brief, attachment or accessible link too.
- Both accept `--base REF` and `--gate-cmd 'CMD'`. Handle `--spec` here. Pass only the review options below to the Python helper.

## Before editing

Work in an isolated worktree or on the target branch. Preserve existing changes. If a file already has unrelated edits, isolate the task's changes before sending a diff. Identify the expected result, failure cases and nearby behavior to preserve. Give each an observable acceptance check. Reproduce a reported failure through the actual interface when possible.

Set `REVIEW` to this skill's [review script](scripts/ship_review.py). In the target repository root, capture `BASE=$(python3 "$REVIEW" start)` **before the first edit or milestone commit**. Pass any requested `--base REF` to `start`. A new repository with no commits starts at the empty tree. Keep the returned ID fixed through all commits and repairs. On resume, recover the original ID from the run record.

## Choose one implementation path

**Focused work** uses `python3 "$REVIEW" classify --files <paths...>` to route the implementation.
- Use `gpt-6.3-astra` at high effort for a small single-file fix. Keep coupled work together in one persistent context (up to 60 minutes or two compactions via `astra-exec`, high effort for quick work).
- Split only genuinely independent changes across isolated high/medium worktrees. Integrate them before testing. Retain separate specialist review for security-sensitive work.

**Explicit `--spec`** uses the full `$build-from-spec` skill. Read the linked instructions and pass through the original source and constraints. Keep the base ID in its private progress record. Follow its design, implementation, review and clean delivery steps. Its five or more product review rounds are separate from the single repair turn below. Hold the final handoff for the audit.

**Both modes** exercise the actual product through its UI, command, public API or consumer. Check the result and side effects against the acceptance criteria. Replay the original failure after each fix. Reuse current evidence from spec mode. Report missing proof or a blocked check honestly.

## Verify the complete change

Set `GATE` to the requested command or the project's relevant checks, and `REPORT` to a private scratch JSON path. Build the `FILES` array from `git diff --name-status "$BASE"` and `git ls-files --others --exclude-standard`. List exact repository-relative task paths, including deletions, both sides of renames and new untracked source and tests. Exclude unrelated edits, credentials, private notes and generated output.

```bash
python3 "$REVIEW" review --repo . --base "$BASE" --gate-cmd "$GATE" --out "$REPORT" -- "${FILES[@]}"
```

First add `--dry-run` before `--` and check that the returned files match the entire implementation. Then run the command above. The gate runs before blind Opus review. Only the scoped diff goes to the reviewer. Keep the spec, prior findings and progress record private. Use only the current live result.

- Exit 1 means local checks failed. Fix and retest before review. Exit 2 means incomplete review. Resolve the cause and recheck the current candidate.
- On exit 3, give the repair brief to the same implementer for **one targeted repair turn**. Retest the original cases. In spec mode, repeat the affected checks, full final round and clean verification. Rerun review with the original base, updated file list and `--repair-round 1`. Escalate remaining blockers or exit 4 without another repair.
- Only declare success on exit 0 with current acceptance evidence, a passing gate, `ship_ready: true` and zero HIGH findings. Return one handoff with the result, usage, commit or worktree, checks, review score, `proof_receipt` and any limitations. Include the requested artifacts and private record location for spec builds.
