---
name: arete-project
description: "Hand a project to Arete so its pipeline builds it from tickets: register a new repo/layer or split a spec into agent tickets for an existing Arete repo."
---

# Hand a Project to Arete

Read authoritative config schemas in `~/dev/arete/README.md` ("Global config", "Per repo layer", "GitHub tickets", "Local tasks") and gotchas in [GOTCHAS.md](GOTCHAS.md).

## Gates (Ask Owner First)

Batch into one question with exact commands before:
- Creating a GitHub repo and pushing to it
- Filing issues in a public repo
- Merging Arete's PRs

All other steps are reversible: execute and report.

## Steps

1. **Read.** Inspect spec, target repo, toolchain, and manual verification flow.
2. **Starting Commit.** Push one `origin/main` commit: choose shared **contracts** (data format, CLI entry, shared modules) when `>2` tickets would otherwise block on ticket 1, or docs-only for serial bootstrap. Match public repo commit identity (`git log -1 --format='%an <%ae>'` in `~/dev/arete`).
3. **Layer (`~/.config/arete/layers/<name>/config.toml`).** Keep machine paths and private repo names out of public repos. Configure `[setup]`, `[checks]`, `[limits]`, `[agent]`, `[trust]` (`level = "pr"`), `[verify]`, and `[git]`:
   - Confirm every check passes on `main` today and `max_diff_lines` fits the largest ticket.
   - Set `verify.start` (`{port}` for UI; `""` for CLI with `verify.allow_bash`), `verify.ready` (answers before UI exists), and `verify.notes` (local fixtures and off-limits paths). Seed `expertise.md` with repo rules.
4. **Tickets.** Mirror recent issues (`gh issue list -R justinpbarnett/arete --label agent --state closed --limit 3`): outcome title, **Problem.**, **Change.**, **Done when:**, **Notes.**, and `Waits on #N.`.
   - Keep tightly coupled state-machine invariants inside one cohesive ticket (for a single-context `persistent` worker capped `<=60m`/`<=2` compactions + thin CI + blind cross-family review) rather than splitting shared invariants across sequential handoffs.
   - Draft one file per ticket with placeholders (`#{slug}`); each ticket must be self-contained, fit `max_diff_lines`, name allowed/forbidden files (including `main`'s existing writes), use `<scratch>` (never `{scratch}`), omit private paths in public repos, and specify verifiable checks bounded by default class deadlines.
5. **Register.** Check `arete status`; disable `poll` while runs are live before editing `~/.config/arete/config.toml` (`[[repo]]` with `pipeline = true`), re-verify `arete status` shows zero config errors, then re-enable `poll`.
6. **Labels & Filing.** Ensure `agent`, `agent:running`, `agent:pr`, `agent:failed`, and `agent:needs-info` labels exist, then file tickets in dependency order replacing placeholders with real issue numbers.
7. **Watch.** Confirm `arete status` / dashboard lists all tickets running or waiting. Tell the owner how to handle `agent:needs-info` (comment or `arete answer`), `agent:pr` (review/merge), and `agent:failed` (`arete lines`, fix body, relabel).
