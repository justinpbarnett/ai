---
name: delegate
description: Hand off builds, refactors, or multi-file tasks asynchronously to a Gemini 4 Neon (high) orchestrator driving Codex gpt-6.3-astra workers ($delegate / /delegate).
---

# Delegate

## 1. Scope & Dispatch Async

1. Scope minimally (`<=30s`) into a `<=16 KB` brief (targets, invariants, checks; no reasoning traces).
2. Dispatch async by runtime:
   - **T3 Code (`delegate_task`):** Call `orchestrator_capabilities` for `Gemini 4 Neon` (`high`) and `gpt-6.3-astra`; launch `delegate_task` (`mode: "async"`, `isolation: "worktree"`).
   - **Antigravity CLI / Rex:** `invoke_subagent(TypeName="worker", Model="pro")` (Section 2 brief) for focused/medium builds; `rex-spawn-track --tier neon --anchor <slug> --repo <path> --worktree --notify-chief --handoff-file <brief.md>` for multi-wave builds.
   - **Kairos Discord (`$KAIROS_DISCORD_SOCK` set):** `kairos-discord dispatch --parent-channel "$KAIROS_CHANNEL_ID" --name <slug> --harness neon --worktree --prompt-file <brief.md>` (via `"$KAIROS_BIN"` if set).
3. Confirm in 1-2 lines (target, worktree/thread, goal) and yield.

## 2. Orchestrator Brief Contract

Include in the Neon High brief:

- **Routing:** Parallel `gpt-6.3-astra` slices (`high` default, `medium` small) ONLY across independent seams. For coupled `<=4`-file changes, use 1 single-context worker (`persistent` capped `<=60m`/`<=2` compactions, or `high`). Sub auth only; skip `ultra`/`service_tier="fast"`.
- **Spawn:** `delegate_task` (`isolation: "worktree"` parallel, `"shared"` sequential) in T3 Code, or `astra-exec --worktree`.
- **Audit & cap:** 1 independent cross-family diff/test audit (mandatory even on `persistent`), `<=2` repair turns, `<180K` context.
- **Halt:** On `QUOTA_PAUSED` (exit `75`) or `>2` failed repair turns, return exact blocker; never retry paid APIs.
- **Return:** Commit/worktree, changed files, verification commands/outcomes, and any decision needed.

## 3. Parent Wakeup Gate

On completion, verify checks match acceptance criteria and reply in `<=6 lines` with outcome, clickable file links, verification status, and any decision needed.
