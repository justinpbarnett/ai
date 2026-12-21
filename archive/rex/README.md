# Glass-Box Rex Orchestration

Zero-bloat, native Rex terminal orchestration for multi-track agent workflows. No custom TUI, no Electron, no notification popups — just OSC 7501 status badges, named Rex windows/worktrees, fast keyboard jumps, and an append-only JSONL attention log.

## Installed Files & Symlinks

| Component | Repo Path | Live Target |
| --- | --- | --- |
| Local A2A SQLite WAL bus | `harness/rex/rex-bus` | `~/.local/bin/rex-bus` |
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
rex-spawn-track --anchor PROJ-125 --repo ~/dev/my-app -- pytest -q                  # auto_close=1 by default on one-shot workers
rex-spawn-track --anchor PROJ-125b --repo ~/dev/my-app --keep-open -- pytest -q      # force keep-open on one-shot worker

# Clean-room local B/C worker (pi -ns -ne --no-mcp --provider <resolved> --model qwen4-35b-a3b)
# Enforces 4-slot rex-bus lease (<provider>-slot-{1..4}); thinking supports low|high|xhigh (default low)
rex-spawn-track --anchor PROJ-126 --repo ~/dev/my-app --worktree --tier local --thinking high -- "Fix failing unit tests"

# Frontier & cross-family native-CLI execution tiers (<=16 KB --handoff-file ceiling enforced unless --force)
rex-spawn-track --anchor PROJ-127 --repo ~/dev/my-app --worktree --tier astra-fast --handoff-file /tmp/brief.md --notify-chief
rex-spawn-track --anchor PROJ-128 --repo ~/dev/my-app --worktree --tier astra -- exec "Build CUDA kernel"
rex-spawn-track --anchor PROJ-129 --repo ~/dev/my-app --tier opus --handoff-file /tmp/ui-qa.md --notify-chief
rex-spawn-track --anchor PROJ-130 --repo ~/dev/my-app --worktree --tier neon -- -i "Audit git diff for bloat"

# Start a TUI with a brief or an inline prompt
rex-spawn-track --anchor PROJ-131 --tier astra --interactive --handoff-file /tmp/brief.md
rex-spawn-track --anchor PROJ-132 --tier neon --interactive -- "Walk me through this diff"

# Remote Rex host (`rex hosts` label or ssh://user@host)
rex-spawn-track --anchor PROJ-456 --repo ~/code/api --worktree --host devbox -- pytest -q
```

Prints JSON with `anchor`, `worktree`, `cwd`, `target_dir`, `window_id`, `block_id`, and `host`. When `--cwd` / `$REX_TRUSTED_CWD` differs from `--repo` / the created worktree, the window starts in the trusted workspace (avoiding per-worktree trust prompts) with `REX_TRACK_DIR` / `REX_TRACK_BRANCH` exported and any `agyy -i` prompt automatically directed to `target_dir`. When no command follows `--`, it launches `$REX_DEFAULT_AGENT` (default `agyy` → `agy --dangerously-skip-permissions`, which natively emits OSC 7501; pass `--agent shell` for a bare shell). Exit `0` emits `done`, non-zero emits `error`, and `--keep-open` preserves output and status until you close the pane (or omit with `--auto-close`).

Use `--interactive` on any tier to open a TUI, optionally seeded with `--handoff-file` or an inline prompt after `--`. It implies `--keep-open` and rejects `--auto-close` and `--no-keep-open`. Adding `--notify-chief` prints a warning on stderr and keeps the session interactive. The parent session (or Chief if unparented) receives notifications only on OSC turn-done events where supported or when the TUI exits. Without `--interactive`, a tier handoff runs once and defaults to closing on success.

#### Neon output

A seeded `--tier neon --interactive` session uses `agy -i`. Headless Neon uses `agy -p` with the default clean text output. In agy 1.5.18, `--output-format text` buffers until completion. There is no `--verbose` or streaming-text flag. For live output, append `-- --output-format stream-json` to a handoff command. Rex places the format flag before `-p`. The pane will show raw NDJSON, including the initial tool list, step updates, and result.

```bash
rex-spawn-track --anchor PROJ-133 --tier neon --handoff-file /tmp/brief.md -- --output-format stream-json
```

#### Where a track opens

By default, all tiers share one Rex session per project. Each track opens a tab named by `--anchor`. For instance, running the Neon and Astra commands above opens two tabs in `my-app`.

For local paths, Rex uses the parent of the shared `.git` directory reported by `git rev-parse --path-format=absolute --git-common-dir`. Linked worktrees and subdirectories therefore use the main checkout's name. Otherwise Rex uses the resolved directory name, or the containing directory for a file. Remote paths use the last path component without probing local Git. Labels are sanitized and capped at 128 characters, with `tracks` as the fallback.

Placement overrides take precedence in this order.

1. `--new-session` always creates a dedicated session named by `--anchor` or an optional `--session LABEL`.
2. `--session ID_OR_LABEL` selects an exact match. A missing label creates a session. A missing `session:` ID goes directly to Rex for validation.
3. `--same-session` stays in the local caller's session and clears inherited placement. Without a local caller, it uses the first session or creates one named by the anchor.
4. With no flags, a live local `REX_TRACK_SESSION` takes precedence over the project. A stale value falls back to the project. When labels repeat, Rex prefers the session containing the caller's `REX_BLOCK`, then the first match.

When a session is resolved, the new tab receives `REX_TRACK_SESSION` and the JSON result includes `session_id` and the label as `session` when known. Unless given a placement override, `astra-exec --mode rex` forwards a nonblank `REX_TRACK_SESSION` as an explicit `--session`. It omits that flag for an unset or blank value.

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

# Sweep and close any dead/"Shell exited" tabs regardless of exit code (never touches live processes or chief)
rex-spawn-track --prune --dry-run
rex-spawn-track --prune
```

The bridge and local `--cleanup` remove an empty session only if the bus records a track that created it (`isolated_session=1`). Later tabs share that session without taking ownership. Closing the creator's tab leaves the session open until the last tab closes. User-created sessions survive even if all their tabs were workers. Chief or interactive history, a missing bus database, and the last remaining session all prevent automatic removal.

Remote `--cleanup` can remove a session it emptied during that sweep. Explicit `--prune` can also remove empty sessions without a creator record. Both retain the chief and last-session safeguards.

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
- `REX_BUS_DB`: override path for the `rex-bus` SQLite WAL database (default: `~/.local/state/rex/bus.db`).
- `REX_TRACK_NAME`: track/agent identity exported automatically by `rex-spawn-track` and used as default `--from` in `rex-bus` / `rex-ping-chief`.
- `REX_DEFAULT_WORKDIR`: default `--repo` / `glassbox_spawn_track` directory (default: `.` / `$HOME`).
- `REX_TRUSTED_CWD`: already-trusted workspace directory for starting `rex-spawn-track` panes without triggering per-worktree trust prompts (overridden by `--cwd`; target repo/worktree stays in `$REX_TRACK_DIR`).
- `REX_DEFAULT_AGENT`: default interactive agent for `rex-spawn-track` when no command follows `--` (default: `agyy` → `agy --dangerously-skip-permissions`).
- `REX_LOCAL_PROVIDER` / `REX_LOCAL_MODEL` / `REX_LOCAL_SLOT_PREFIX`: optional overrides for `--tier local` (defaults to the local `qwen4-35b-a3b` provider from `$PI_CODING_AGENT_DIR/models.json` or `settings.json`).
- `REX_REMOTE_HOSTS`: comma- or space-separated remote Rex host labels included by `rex-spawn-track --status`.

### 5. Local Mailbox (`rex-bus`), Mode B Bridge (`rex-chief-bridge`) & Explicit Pings (`rex-ping-chief`)

`rex-bus` provides a zero-dependency SQLite WAL mailbox (`~/.local/state/rex/bus.db`) paired with a **1-line doorbell** protocol so terminal tails and long prompts never corrupt PTYs:

- **Routine `working -> done`**: logged silently to `bus.db` (and `~/.local/state/rex/chief_inbox.jsonl` for compatibility) — zero chat clutter.
- **Focused tab**: never auto-escalated while you are viewing it.
- **Unfocused `blocked` / `error` > 10s** (`--escalate-delay 10`): captures the pane tail into `bus.db` and sends ONLY a 1-line doorbell (`[rex-bus #<id> <track>:<state>] <summary> (run: rex-bus read <id>)`) to `$REX_CHIEF_WINDOW` (cancelled if resolved or focused within 10s; queued if Chief is `working`).
- **Explicit opt-in (`rex-ping-chief` / `--notify-chief`)**: writes the full envelope (`--state`, `--body-file`, `--artifact`, `--needs-decision`) to `bus.db`, emits an OSC 7501 ping carrying `bus#<id>`, and delivers/queues a single 1-line doorbell (reused by `rex-chief-bridge` with cross-process deduplication).
- **Long steering prompts & `enqueue` auto-deliver (`rex-spawn-track --steer`)**: single-line steers `<= 180` chars inject inline; multiline, `> 180`-char, or `--via-bus` steers store the full prompt in `bus.db` (`--state steer`) and inject only `[chief-steer rex-bus #<id>] Run: rex-bus read <id> --mark-read`. Pass `--enqueue` (or `rex-bus send --policy enqueue`) to queue a prompt while a pane is `working` — `rex-chief-bridge` rings its 1-line doorbell once on `working -> done` (or `idle`).
- **Atomic resource leases (`claims`) & kill switch (`pause`/`resume`)**: serialize shared-resource access with TTL leases (`BEGIN IMMEDIATE`) and halt auto-deliveries globally (`all`) or per tab without losing mailbox logs.
- **Peer-to-peer worker messaging**: tracks address each other or `broadcast` directly using `$REX_TRACK_NAME` auto-detection and `--reply-to` threading.

### Reporting to a parent

Local tracks inherit the caller as their parent. Pass `--parent <ref>` to `rex-spawn-track` or `astra-exec --mode rex` to choose another session by `@handle` or session ID. Both commands accept `--notify-parent` as an alias for `--notify-chief`. When joining manually, `rex-bus join` inherits `REX_PARENT_SESSION_ID` and `REX_PARENT_HANDLE` from the environment. Use `rex-bus join --parent <ref>` to override them. Check `rex-bus who` for `parent=@<handle>`.

Report up with `rex-bus send --to parent`, `@parent` or `rex-ping-chief`. Bare `chief` and `@chief` also route to the parent. Only unparented top-level sessions report to the primary Chief by default. An explicit handle like `@chief-1` remains direct peer chat.

```sh
# Structured mailbox, peer threads, leases & kill switch
rex-bus send --to chief --state done --summary "PR #42 green" --artifact https://example.com/pr/42
rex-bus send --to worker-b --state steer --policy enqueue --summary "Run staging smoke next"
rex-bus thread 2                                  # full parent + reply chain
rex-bus read 42 --mark-read                       # inspect full body, tail, artifacts, decision
rex-bus inbox --for chief --unread --mark-read    # drain unread messages (+ broadcast)
rex-bus claim repo:api-migrations --ttl 300       # atomic TTL lease (exit 1 if held by another)
rex-bus claims && rex-bus release repo:api-migrations
rex-bus pause all --reason "quiet hours"          # or: rex-bus pause worker-b / rex-bus resume
rex-bus status && rex-bus stats                   # control state, active claims & unread counts

# Mode B bridge & explicit pings
rex-chief-bridge start                            # start Mode B daemon
rex-chief-bridge status                           # live PID, mode, focus, escalations, unread counts
rex-ping-chief --from PROJ-123 --state done "Tests green" --artifact commit:abc1234
rex-spawn-track --anchor PROJ-123 --notify-chief -- pytest -q
rex-spawn-track --steer PROJ-123 "Follow-up task" --enqueue
rex-chief-bridge install-launchd --load           # persistent macOS LaunchAgent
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
"UserPromptSubmit": [
  {"hooks": [{"type": "command", "command": "rex-osc-status --hook-stdin || true", "timeout": 5}]},
  {"hooks": [{"type": "command", "command": "rex-bus hook-stdin || true", "timeout": 5}]}
],
"Stop": [{"hooks": [{"type": "command", "command": "rex-osc-status --hook-stdin || true", "timeout": 5}]}],
"PostToolUseFailure": [{"hooks": [{"type": "command", "command": "rex-osc-status --hook-stdin || true", "timeout": 5}]}]
```
