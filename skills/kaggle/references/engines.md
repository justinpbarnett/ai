# Execution Engines

Choose the engine that matches the current harness. All three enforce the same invariants: isolated worktrees, independent DQ verification, blind labeling, and judge-nudged iteration until `>= 9.0 / 10.0`.

## Engine A: `run_workflow` (Default in Antigravity)

Best when running inside a standard Antigravity session without `/swarm`. Python controls the entire loop deterministically:

- **Isolation:** Each competitor is an `agent(..., workspace="share")` (persistent conversation across rounds via `await competitor(prompt, schema)`).
- **Deterministic DQ:** The workflow script runs verification commands directly (via `subprocess.run` on the competitor's worktree or via `call_tool`), eliminating honor-system test claims.
- **Programmatic Blindness & Staging:** Python strips competitor identities and `worktree_path`, copies diffs and screenshots to anonymized `round-N/blind/entry_a.*` files, shuffles with a fresh per-round seed, and unmasks only after `score_round.py` ranks the round.
- **Fast Hybrid Judging Inside `run_workflow`:** Set `use_claude_ui_judge: true` in `workflow_template.py` to run Gemini (`agent(..., model="pro")`) for code/systems axes and local Claude Opus (`claude_cli.py judge`) for UI/UX axes concurrently in Python — achieving full Neon + Opus dual judging without `/swarm` board ping-pong overhead.
- **Pruning & Context-Bloat Reset:** Set `prune_to: 2` to drop trailing #3/#4 entries after Round 1. When `score_round.py` flags `stalled: true`, execute `del competitors[cid]` and spawn a fresh `agent(..., workspace="share")` running `git checkout -B ... <commit_sha>` with only the brief and latest nudges.
- **Starting Point:** Copy and adapt [`scripts/workflow_template.py`](../scripts/workflow_template.py) to the scratch directory and invoke `run_workflow(ScriptPath=..., Args=...)`.

## Engine B: `/swarm` (Cross-Provider Heterogeneous Models)

Use ONLY when the user explicitly invoked `/swarm` or an active swarm already exists (ideal when you want distinct competitor model families as well as dual judges):

1. Check available models with `swarm(action="models", all=true)`.
2. Spawn `N = 2–3` competitors with `workspace: "share"` (and distinct models or architectural briefs), neutral roster names (`comp-1`, `comp-2`, `comp-3`). Instruct each competitor not to mention its model/roster name in code/comments, not to merge to `main`, and to post only commit SHA, DQ command outputs, and screenshot paths when ready.
3. Spawn `@verifier` (`workspace: "inherit"`) plus blind judge(s):
   - Code/systems judge pinned to strongest reasoning/systems model (e.g., Gemini 4 Neon).
   - UI/UX judge pinned to Claude Opus (or via `scripts/claude_cli.py judge` if host Claude quota returns `429`).
4. **Minimize board hops (avoid coordinator ping-pong):** Have `@verifier` independently run DQ checks, stage anonymized `round-N/blind/entry_*` files, directly `@mention` both judges, run `score_round.py score` once both post `[done]`, and post the blind leaderboard + nudges directly to advancing competitors (prune to top-2 after Round 1 when `N >= 3`).
5. On `stalled: true`, preserve the competitor's commit in the parent repo (`git branch`), then `swarm(action="kill")` and `swarm(action="add")` a fresh worker starting from that commit + latest nudges.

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
