# Glass-Box Rex Orchestration

Zero-bloat, native Rex terminal orchestration for multi-track agent workflows. No custom TUI, no Electron, no notification popups — just OSC 7501 status badges, named Rex windows/worktrees, fast keyboard jumps, and an append-only JSONL attention log.

## Installed Files & Symlinks

| Component | Repo Path | Live Target |
| --- | --- | --- |
| OSC 7501 emitter | `harness/rex/rex-osc-status` | `~/.local/bin/rex-osc-status` |
| Track spawner / fleet CLI | `harness/rex/rex-spawn-track` | `~/.local/bin/rex-spawn-track` |
| Explicit Chief ping CLI | `harness/rex/rex-ping-chief` | `~/.local/bin/rex-ping-chief` |
| Mode B Chief bridge | `harness/rex/rex-chief-bridge` | `~/.local/bin/rex-chief-bridge` |
| Rex config + actions + binds | `harness/rex/init.lua` | `~/.config/rex/init.lua` |
| Chief orchestration instructions | `harness/agents/chief/agent.md` | `~/.gemini/config/agents/chief/agent.md` |

## Keybinds & Command Palette

All existing `init.lua` bindings (`ctrl+b` splits, `shift+enter`, `cmd+k`/`cmd+n` sessionizer, `cmd+shift+r` tab rename) are preserved.

| Chord | Action | Palette Title | Purpose |
| --- | --- | --- | --- |
| `ctrl+cmd+b` | `glassbox_jump_next_blocked` | `Glass-Box: Jump to Next Blocked` | Jump to the oldest `blocked` (or `error`) pane |
| `ctrl+cmd+c` | `glassbox_pop_to_chief` | `Glass-Box: Pop to Chief` | Warp focus back to `$REX_CHIEF_WINDOW` (default `chief`) |
| `ctrl+cmd+a` | `glassbox_list_attention` | `Glass-Box: Attention Inbox…` | Pick any pane sorted `blocked → error → done → working → idle` |
| `ctrl+cmd+t` | `glassbox_spawn_track` | `Glass-Box: Spawn Track…` | Prompt for an anchor (`TICKET-123`) and open a named window |
| `ctrl+cmd+x` | `glassbox_cleanup_done` | `Glass-Box: Cleanup Done Windows` | Close finished `done` non-chief windows safely |
| `ctrl+cmd+z` / `ctrl+cmd+backspace` | `glassbox_agy_rewind` | `Glass-Box: Rewind Agy Turn` | Send `/rewind` + Enter only when focused pane runs `agy`/`antigravity` (safe no-op otherwise) |

> Note: `rex 1.0.1` reserves dotted names (`client.*`, `pane.*`) for built-in client/block actions, so custom `rex.action` names use underscores (`glassbox_*`).

## Quick Start

### 1. Spawn an isolated worktree track (local or remote)

```sh
# Local isolated git worktree + named Rex window (defaults to $REX_DEFAULT_AGENT / agyy; non-focus-stealing)
rex-spawn-track --anchor PROJ-123 --repo ~/dev/my-app --worktree

# Explicit command / agent override (use --agent shell for a plain interactive shell)
rex-spawn-track --anchor PROJ-124 --repo ~/dev/my-app --agent claude
rex-spawn-track --anchor PROJ-125 --repo ~/dev/my-app --auto-close -- pytest -q

# Remote Rex host (`rex hosts` label or ssh://user@host)
rex-spawn-track --anchor PROJ-456 --repo ~/code/api --worktree --host devbox -- pytest -q
```

Prints JSON with `anchor`, `worktree`, `cwd`, `target_dir`, `window_id`, `block_id`, and `host`. When `--cwd` / `$REX_TRUSTED_CWD` differs from `--repo` / the created worktree, the window starts in the trusted workspace (avoiding per-worktree trust prompts) with `REX_TRACK_DIR` / `REX_TRACK_BRANCH` exported and any `agyy -i` prompt automatically directed to `target_dir`. When no command follows `--`, it launches `$REX_DEFAULT_AGENT` (default `agyy` → `agy --dangerously-skip-permissions`, which natively emits OSC 7501; pass `--agent shell` for a bare shell). Exit `0` emits `done`, non-zero emits `error`, and `--keep-open` preserves output and status until you close the pane (or omit with `--auto-close`).

### 2. Inspect fleet status, peek, or clean up finished windows

```sh
# List all live panes across local + optional $REX_REMOTE_HOSTS (blocked & error first)
rex-spawn-track --status

# Capture recent lines + OSC 7501 status + foreground/exit info
rex-spawn-track --peek PROJ-123

# Turn-boundary-safe steering (refuses actively `working` panes unless `--force`; prefixes `[chief-steer]`)
rex-spawn-track --steer PROJ-123 "Use staging DB and re-run tests"

# Preview and close finished `done` non-chief windows (never touches chief, active agents, working, blocked, or error)
rex-spawn-track --cleanup --dry-run
rex-spawn-track --cleanup
```

### 3. Emit OSC 7501 manually or from scripts

```sh
rex-osc-status --state working --app deploy --title PROJ-123 --msg "Running migrations"
rex-osc-status --state blocked --kind permission --app deploy --msg "Approve prod apply?"
rex-osc-status --state done --app deploy --msg "Migrations complete"
rex-osc-status --set-idle
rex-osc-status --clear
```

### 4. Optional environment variables

- `REX_CHIEF_WINDOW`: window/session name `ctrl+cmd+c` jumps to (default: `chief`).
- `REX_DEFAULT_WORKDIR`: default `--repo` / `glassbox_spawn_track` directory (default: `.` / `$HOME`).
- `REX_TRUSTED_CWD`: already-trusted workspace directory for starting `rex-spawn-track` panes without triggering per-worktree trust prompts (overridden by `--cwd`; target repo/worktree stays in `$REX_TRACK_DIR`).
- `REX_DEFAULT_AGENT`: default interactive agent for `rex-spawn-track` when no command follows `--` (default: `agyy` → `agy --dangerously-skip-permissions`).
- `REX_REMOTE_HOSTS`: comma- or space-separated remote Rex host labels included by `rex-spawn-track --status`.

### 5. Mode B Bridge (`rex-chief-bridge`) & Explicit Pings (`rex-ping-chief`)

Streams `rex events --all --json` with **Smart Escalation + Silent Inbox**:
- **Routine `working -> done`**: logged silently to `~/.local/state/rex/chief_inbox.jsonl` (zero chat clutter).
- **Focused tab**: never auto-escalated while you are viewing it.
- **Unfocused `blocked` / `error` > 10s** (`--escalate-delay 10`): captures the last ~8 non-empty lines inline and sends one self-contained `[rex-alert]` to `$REX_CHIEF_WINDOW` (cancelled if resolved or focused within 10s; queued if Chief is `working`).
- **Explicit opt-in (`rex-ping-chief` / `--notify-chief`)**: sends `[rex-ping] <label>: <summary>` straight to Chief (or queues safely when Chief is `working`).

```sh
rex-chief-bridge start                       # start Mode B daemon
rex-chief-bridge status                      # live PID, mode, focus, escalations, unread inbox count
rex-chief-bridge inbox --unread --mark-read  # drain silent completions on demand
rex-ping-chief --from PROJ-123 "Tests green" # explicit 1-line wakeup to Chief
rex-spawn-track --anchor PROJ-123 --notify-chief -- pytest -q
rex-chief-bridge install-launchd --load      # persistent macOS LaunchAgent
```

### 6. Attention Log (`attention.jsonl`)

`rex 1.0.1` executes `rex.on(...)` event listeners via `rex do`:

```sh
rex do ~/.config/rex/init.lua --all
```

This logs `terminal.program_status_changed` transitions to `~/.local/state/rex/attention.jsonl` with zero desktop notification popups.

## Claude Code / Agent Hook Snippet

Add these entries under `"hooks"` in `~/.claude/settings.json` to emit automatic OSC 7501 badges for every interactive Claude Code pane:

```json
"Notification": [{"hooks": [{"type": "command", "command": "rex-osc-status --hook-stdin || true", "timeout": 5}]}],
"PermissionRequest": [{"hooks": [{"type": "command", "command": "rex-osc-status --hook-stdin || true", "timeout": 5}]}],
"UserPromptSubmit": [{"hooks": [{"type": "command", "command": "rex-osc-status --hook-stdin || true", "timeout": 5}]}],
"Stop": [{"hooks": [{"type": "command", "command": "rex-osc-status --hook-stdin || true", "timeout": 5}]}],
"PostToolUseFailure": [{"hooks": [{"type": "command", "command": "rex-osc-status --hook-stdin || true", "timeout": 5}]}]
```
