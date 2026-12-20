---
name: delegate
description: Hand off implementation work asynchronously to a Gemini 4 Neon (high) orchestrator driving parallel Codex gpt-6.3-astra workers so the parent session stays responsive. Use when delegating builds, refactors, or multi-file tasks via $delegate or /delegate.
---

# Delegate

Keep the parent session free to talk to the user by handing off execution to a **Gemini 4 Neon (`high`)** orchestrator that plans, drives parallel **Codex `gpt-6.3-astra`** implementation workers, and audits the result before waking the parent.

## 1. Scope & Dispatch Asynchronously

1. Gather only the context needed to scope the task (`<=30s`).
2. Write a self-contained `<=16 KB` brief with target files, invariants, and checkable acceptance commands (omit reasoning traces).
3. Dispatch asynchronously using the active runtime:
   - **T3 Code (`delegate_task` tool available):** Call `orchestrator_capabilities` to resolve the enabled Antigravity `Gemini 4 Neon` (`high` effort) and Codex `gpt-6.3-astra` targets. Launch the Neon High orchestrator with `delegate_task` (`mode: "async"`, `isolation: "worktree"`).
   - **Antigravity CLI / Rex:** Use `invoke_subagent(TypeName="neon-lead", Model="pro")` for focused/medium builds, or `rex-spawn-track --tier neon --anchor <slug> --repo <path> --worktree --notify-chief --handoff-file <brief.md>` for large/multi-wave builds.
   - **Kairos Discord (`$KAIROS_DISCORD_SOCK` set):** Run `"$KAIROS_BIN" dispatch --parent-channel "$KAIROS_CHANNEL_ID" --name <slug> --harness neon --worktree --prompt-file <brief.md>`.
4. Confirm launch in 1-2 lines (target, worktree/thread, acceptance goal) and yield immediately so the user can keep chatting.

## 2. Orchestrator Contract (Pass in the Neon High Brief)

Include these rules in the brief sent to the Neon High orchestrator:

- **Worker tiering:** Split implementation into 1+ independent slices and delegate coding to Codex `gpt-6.3-astra` (`effort: "high"` default; `"medium"` for small/fast slices; stay strictly on subscription auth with `OPENAI_API_KEY` and `CODEX_API_KEY` scrubbed; skip `ultra` and `service_tier="fast"`).
- **Worker invocation:** Inside T3 Code, spawn Codex workers via `delegate_task` (`isolation: "worktree"` for parallel edits, `"shared"` for sequential steps inside the orchestrator worktree) or `astra-exec --worktree`. Outside T3 Code, run `astra-exec` (`--worktree` for parallel slices).
- **Audit & repair cap:** Perform 1 independent diff and test audit before reporting back, allowing `<=2` repair turns. Keep context below `180K` tokens.
- **Quota & escalation:** On `QUOTA_PAUSED` (exit `75`) or `>2` failed repair turns, pause cleanly and return the exact blocker instead of retrying paid APIs.
- **Return packet:** Report final commit/worktree, exact verification commands and outcomes, changed files, and any decision required.

## 3. Parent Wakeup Gate

When the orchestrator completes, verify its reported checks match the acceptance criteria and reply to the user in `<=6` lines with outcome, clickable file links, verification status, and any decision needed.
