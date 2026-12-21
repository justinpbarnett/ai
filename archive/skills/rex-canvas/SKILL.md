---
name: rex-canvas
description: Pop interactive Pattern 26 OpenTUI split canvases inside Rex for PR reviews, batch approvals, live fleet watchtower, decision matrices, and security audit triage. Use when reviewing PRs/diffs, triaging /fuzz or /bounty findings, framing multi-option choices, or collecting inline review comments over rex-bus.
---

# Rex Canvas

Launch or hot-reload responsive OpenTUI canvases in a Rex split (`--watch` auto-reloads on save, `~150ms` debounce).

| Primitive | Trigger | Command |
| --- | --- | --- |
| `pr` | PR, local diff, or `/contribute` PASS | `rex-canvas pr <target\|--dir R\|--contrib D> --open` |
| `approve` | Batch sign-off queue | `rex-canvas approve -i items.json --open` |
| `fleet` | Multi-track panes and Chief inbox | `rex-canvas fleet --open` |
| `decide` | Multi-option choice with calc KPIs | `rex-canvas decide -i options.json --open` |
| `audit` | Severity-sorted security/fuzz findings | `rex-canvas audit -i findings.json --open` |

## CLI & Live Reload

- `rex-canvas open [--beside <BLOCK>] [--ratio 42] [--spec <FILE>] [--float] [--no-bus]`
- `rex-canvas update [<FILE>|-]` | `validate <FILE>` | `close` (saving watched spec JSON also reloads live).

## Pinned Comments (`c` -> `S`)

- Press `c` on the focused diff file/hunk (`pr`), finding (`audit`), or option (`decide`), enter note, press `Enter` (`[N comments]`) or `Esc`.
- Press `S` (Shift+S) to flush `{canvas_id, view, comments: [{target, location, text}]}` in one `rex-bus` payload (`--no-bus` writes JSON out).
