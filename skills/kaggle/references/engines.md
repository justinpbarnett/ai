# Execution Engines

Choose the engine that matches the current harness. All three enforce the same invariants: isolated worktrees, independent DQ verification, blind labeling, and judge-nudged iteration until `>= 9.0 / 10.0`.

## Engine A: `run_workflow` (Default in Antigravity)

Best when running inside a standard Antigravity session without `/swarm`. Python controls the entire loop deterministically:

- **Isolation:** Each competitor is an `agent(..., workspace="share")` (persistent conversation across rounds via `await competitor(prompt, schema)`).
- **Deterministic DQ:** The workflow script runs verification commands directly (via `subprocess.run` on the competitor's worktree or via `call_tool`), eliminating honor-system test claims.
- **Programmatic Blindness:** Python strips competitor identities, shuffles order with a fresh per-round seed, assigns `Entry A`, `Entry B`, ..., and unmasks only after `score_round.py` ranks the round.
- **Context-Bloat Reset:** When `score_round.py` flags `stalled: true` (`score_delta <= 0.1`), execute `del competitors[cid]` and instantiate a fresh `agent(..., workspace="share")` pointing at the existing branch/HEAD with only the brief and latest judge nudges.
- **Starting Point:** Copy and adapt [`scripts/workflow_template.py`](../scripts/workflow_template.py) to the scratch directory and invoke `run_workflow(ScriptPath=..., Args=...)`.

## Engine B: `/swarm` (Cross-Provider Heterogeneous Models)

Use ONLY when the user explicitly invoked `/swarm` or an active swarm already exists. Unlocks true multi-provider model diversity (e.g., Gemini 4 Neon + Claude Fable/Opus):

1. Check available models with `swarm(action="models", all=true)`.
2. Spawn `N = 2–4` competitors with `workspace: "share"` (and distinct models or architectural briefs), neutral roster names (`comp-1`, `comp-2`, `comp-3`). Instruct each competitor not to merge to `main` and to post only commit SHA, DQ command outputs, and screenshot paths when ready.
3. Spawn blind judge(s) with `workspace: "inherit"`:
   - Code/systems judge pinned to strongest reasoning/systems model (e.g., Gemini 4 Neon).
   - UI/UX judge pinned to strongest visual/design model (e.g., Claude Fable / Opus).
   - For hybrid tasks, spawn both in parallel and merge their axis scores with `scripts/score_round.py`.
4. Coordinator verifies DQ commands, anonymizes entries into `Entry A/B/C`, and `@mentions` judges to post scores + nudges + rival ideas to steal.
5. On stall or context bloat, `swarm(action="kill", name="comp-k")` ONLY after preserving its branch/commit in the parent repo (or `git fetch`ing its HEAD), then `swarm(action="add", ...)` a fresh worker starting from that exact commit + latest nudges.

## Claude Quota / `429` Fallback (`claude -p` CLI)

When a host platform's third-party Claude model returns `429 RESOURCE_EXHAUSTED` (or Claude is not exposed as a native model tier), keep true cross-provider diversity by invoking the local `claude -p` CLI via [`scripts/claude_cli.py`](../scripts/claude_cli.py) on the machine's Claude subscription instead of dropping Claude from the roster:

- Always unset `CLAUDECODE` and `ANTHROPIC_API_KEY` (`claude_cli.py` does this automatically) so it runs cleanly on the local subscription without nested-session errors or metered API billing.
- Pass `--disable-slash-commands --strict-mcp-config --mcp-config '{"mcpServers":{}}'` (`claude_cli.py` default) to keep judge turns fast and skip unrelated MCP/plugin context.
- **Read-only Blind UI/UX Judge (`judge` mode):** Grants only `Read,Glob,Grep` + `--add-dir` for competitor worktrees/screenshots, enforces `--json-schema`, and outputs JSON ready for `score_round.py`:
  ```bash
  python3 ~/dev/ai/skills/kaggle/scripts/claude_cli.py judge \
    --model opus --effort high \
    --prompt-file judge_prompt.txt \
    --schema-file judge_schema.json \
    --add-dir /path/to/screenshots
  ```
- **Isolated Competitor (`compete` mode):** Run inside a dedicated `git worktree` (`--cwd /path/to/worktree`) and pass `--resume <session_id>` on Round 2+ (omit `--resume` to reset a stalled competitor cleanly).

## Engine C: Generic `git worktree` + Parallel Subagents (Claude Code / Codex / Pi)

1. Create isolated worktrees before Round 1:
   ```bash
   for i in 1 2 3; do
     git worktree add -b "kaggle/r-${slug}-p${i}" "/tmp/kaggle-${slug}-p${i}" HEAD
   done
   ```
2. Launch `N` parallel subagents, one per worktree path.
3. Independently run DQ commands inside each worktree, generate anonymized blind packets (`Entry A`, `Entry B`, ...), and dispatch blind judge subagent(s).
4. Pipe judge JSON into `python3 scripts/score_round.py score` to compute weighted scores, enforce DQ zeroing, detect stalls, and render the leaderboard markdown.
5. Clean up losing worktrees after landing the winner:
   ```bash
   git worktree remove --force "/tmp/kaggle-${slug}-p${i}"
   git branch -D "kaggle/r-${slug}-p${i}"
   ```
