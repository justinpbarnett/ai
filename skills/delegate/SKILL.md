---
name: delegate
description: Hand off builds, refactors, or multi-file tasks asynchronously to a Gemini 4 Neon (high) orchestrator driving parallel Codex gpt-6.3-astra workers ($delegate / /delegate).
---

# Delegate

## 1. Scope & Dispatch Async

1. Scope minimally (`<=30s`) and write a self-contained `<=16 KB` brief (target files, invariants, acceptance commands; no reasoning traces).
2. Dispatch async by active runtime:
   - **T3 Code (`delegate_task`):** Call `orchestrator_capabilities` to resolve `Gemini 4 Neon` (`high`) and `gpt-6.3-astra`; launch `delegate_task` (`mode: "async"`, `isolation: "worktree"`).
   - **Antigravity CLI / Rex:** `invoke_subagent(TypeName="neon-lead", Model="pro")` for focused/medium builds; `rex-spawn-track --tier neon --anchor <slug> --repo <path> --worktree --notify-chief --handoff-file <brief.md>` for multi-wave builds.
   - **Kairos Discord (`$KAIROS_DISCORD_SOCK` set):** `kairos-discord dispatch --parent-channel "$KAIROS_CHANNEL_ID" --name <slug> --harness neon --worktree --prompt-file <brief.md>` (via `"$KAIROS_BIN"` if set).
3. Confirm launch in 1-2 lines (target, worktree/thread, acceptance goal) and yield immediately.

## 2. Orchestrator Brief Contract

Include these rules in the Neon High brief:

- **Workers:** Split into 1+ independent slices on Codex `gpt-6.3-astra` (`effort: "high"` default, `"medium"` for small slices; subscription auth only; skip `ultra` and `service_tier="fast"`).
- **Spawn:** `delegate_task` (`isolation: "worktree"` parallel, `"shared"` sequential) in T3 Code, or `astra-exec --worktree`.
- **Audit & cap:** 1 independent diff/test audit before return, `<=2` repair turns, `<180K` context.
- **Halt:** On `QUOTA_PAUSED` (exit `75`) or `>2` failed repair turns, return exact blocker; never retry paid APIs.
- **Return:** Final commit/worktree, changed files, exact verification commands/outcomes, and any decision needed.

## 3. Parent Wakeup Gate

When the orchestrator completes, verify its reported checks match the acceptance criteria and reply to the user in `<=6 lines` with outcome, clickable file links, verification status, and any decision needed.
