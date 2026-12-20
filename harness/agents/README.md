# Neon and Astra quick reference

## Install from the checkout you plan to keep

Put `~/.local/bin` on your PATH. From the repo root, install the four agent profiles and link the three commands.

```sh
./install.sh antigravity
mkdir -p ~/.local/bin
ln -s "$PWD/harness/rex/astra-exec" ~/.local/bin/
ln -s "$PWD/harness/agents/astra-mode" ~/.local/bin/
ln -s "$PWD/harness/agents/agya" ~/.local/bin/
astra-mode status
```

Sign in to Codex CLI with ChatGPT Pro. Rex tracks also need the Rex CLI.

## Choose a profile

| Command | Effect |
| --- | --- |
| `astra-mode astra` | Select `chief` (default). Neon plans and reviews, Gemini handles reads, and Codex CLI runs implementation. |
| `astra-mode native` | Select `chief-native` for Gemini Flash and Pro workers only. |
| `astra-mode status` | Show mode, agent, launch command and symlink health. Add `--json` for scripts. |
| `agya` | Launch the saved profile with `--dangerously-skip-permissions`. Use only in a trusted workspace. |

The selection lives in `~/.gemini/config/default-chief-agent` and applies on the next launch.
For one session use `agy --agent chief` or `agy --agent chief-native`. In the TUI, use `/agents`.

## Run an Astra brief

Focused and medium builds follow `chief -> worker (/delegate) -> astra-exec`. The worker follows the `$delegate` brief, runs parallel Astra workers and independently checks their diffs and tests before merging.

```sh
astra-exec --json --prompt "Fix the failing parser test and rerun it"
astra-exec --fast --handoff-file brief.md --dry-run
astra-exec --mode rex --anchor parser --worktree --handoff-file brief.md --notify-chief
```

Use headless mode for focused edits under two minutes. For longer or parallel jobs, Rex reports the launch. Check the pane for completion or use `--notify-parent` (alias for `--notify-chief`). Rex tracks report to their parent first. Only unparented top-level sessions report to the primary Chief by default.
The model resolver prefers `gpt-6.3-astra`. High effort is the default. Use `--fast` for medium.
Keep briefs within 16384 bytes. With no prompt or file, pipe the brief on stdin.

If you see `QUOTA_PAUSED` (exit `75`), stop retries. Run `astra-mode native` and relaunch with `agya`, or wait for Pro quota to reset. Switch back with `astra-mode astra`. Never supply paid API keys as a fallback.
