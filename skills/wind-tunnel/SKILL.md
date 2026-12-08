---
name: wind-tunnel
description: Simulate realistic human feed attention, audience skepticism, and X ranking mechanics to diagnose drafts, run blind A/B hook/post bake-offs, hill-climb posts/threads/articles to target thresholds, or calibrate weights against real X analytics CSV/JSONL. Use when testing, comparing, optimizing, or calibrating a social post, thread, or article before publishing.
argument-hint: "<diagnose|ab|hillclimb|calibrate> <draft-or-posts-path> [options]"
---

# Wind Tunnel

Empirically calibrated social post simulator modeling 3-second scroll attention, multi-archetype skepticism, and X's Phoenix Heavy-Ranker distribution weights (`xai-org/x-algorithm`). Read [`references/methodology.md`](references/methodology.md) when inspecting anti-sycophancy laws, action weight derivations, or calibration statistics.

## Setup & Guardrails

- Provide `OPENROUTER_API_KEY` in the environment or current working `.env`.
- Run commands with `uv run --with aiohttp python3 <skill-dir>/scripts/wind_tunnel.py ...` (puts shared draft text first for prefix caching, uses `1` warmup call + shared `session_id` + AIMD concurrency `<= 40` + atomic `--budget-usd` cap, calibrated `--temperature 0.2`, and `--max-chars 16000` with loud truncation warnings).
- Keep personal X analytics CSVs, calibration datasets, and `--profile-out` profiles inside your workspace (`tmp/` or local config), outside this skill directory.
- Pair cleanly with `/x` and `/react` drafts by chaining repeatable `--gate-cmd` flags (or `--auto-lint` for sibling `<skills-dir>/x/scripts/lint_x.py`; add `--strict-lint` to treat `WARN:` lines as failures) and `--quoted-file <quoted-post.txt>`.

## 1. `hillclimb` — Staged Self-Optimizing Engine (Default Workflow)

Automatically climb articles (`title -> hook -> body`), threads (`lead -> thread`), or standalone posts (`full`) via `--staged auto` until calibrated format defaults (or explicit overrides) pass or `--patience` plateaus:

```bash
uv run --with aiohttp python3 <skill-dir>/scripts/wind_tunnel.py hillclimb <draft.md> \
  --staged auto --max-rounds 3 --patience 2 --panel-size 40 --budget-usd 0.50 \
  --gate-cmd "python3 <skills-dir>/x/scripts/lint_x.py --mode article" --strict-lint \
  --red-team --out <winning_draft.md> --out-json <hc.json>
```

- **Calibrated "super good" format defaults** (override any `--min-*`/`--max-*` flag explicitly; pass `0` on `--min-raw`/`--min-copy-link` or `-1` on `--max-goodhart` to disable):
  - `post` & `article`: `min_raw >= 19.5`, `min_stop >= 0.90`, `min_bm >= 0.65`, `min_copy_link >= 0.35`, `max_dunk <= 0.03`, `max_neg <= 0.03`, `max_vuln = 0` (`--red-team`), `max_goodhart = 0`, `--holdout-panel-size 40`
  - `thread`: same ceilings & holdout (`40`), raised conversion floor (`min_raw >= 20.5`, `min_bm >= 0.70`, `min_copy_link >= 0.38`)
- **Slice-and-stitch locking & wrapper hygiene:** `title`, `hook`, `lead`, and `thread` stages mutate and evaluate only the active slice, stitching deterministically back onto locked sections while automatically preserving YAML frontmatter, trailing `## Story/Post brief` notes, and `## Post N` thread blocks (normalizing wrappers for `lint_x` while passing full files to OPSEC gates).
- **Editorial voice preservation (`--preserve-voice auto|on|off`):** Auto-activates on `type: story|essay` frontmatter, footnote citations (`[^1]`), or `## Sources`, protecting literary narrative cadence, citations, and quiet endings from generic X-thread tables or defensive Q&A cards.
- **Multi-gate retry + paired A/B + anti-Goodhart hygiene:** Repeatable `--gate-cmd` feeds exact linter/OPSEC/taste failures back into a corrective retry if `0` candidates survive, blocks template-convergence clichés (`max_goodhart = 0`), evaluates champion and candidates on identical matched round panels, and validates the final winner on `40` unseen persona seeds (`goodhart_gap`).

**Done when:** `--out` holds the winning gate-clean draft, `final_metrics` and `holdout_metrics` pass all format targets (with `0` Goodhart flags and `<= --max-vuln` red-team claims), and `hc.json` logs round deltas, drop reasons, cache hit %, and USD spend.

## 2. `diagnose` — Stratified Audience & Trigger Audit

Run a stratified panel across 10 realistic reader archetypes (2-second mobile scrollers through ML eval skeptics and anti-hype reply-guys):

```bash
uv run --with aiohttp python3 <skill-dir>/scripts/wind_tunnel.py diagnose <draft.md> \
  --panel-size 100 --budget-usd 0.40 --out-json <diag.json>
```

Add `--has-media`, `--is-article`, `--title-only`, `--quoted-file <quoted.txt>`, or `--profile <profile.json>` when applicable.

**Done when:** `raw_score`, `Distribution Index`, `stop_rate`, `p_bookmark`, `p_share_copy_link`, `p_quote_dunk`, `p_negative`, scroll triggers, and verbatim skeptical dunks are inspected.

## 3. `ab` — Matched Blind Variant Bake-Off

Evaluate 2+ manually authored hooks or drafts against the exact same deterministic persona panel (preserves `per_archetype` and `sample_dunks_and_replies` per arm; winner selection enforces `--max-dunk` and `--max-neg` ceilings):

```bash
uv run --with aiohttp python3 <skill-dir>/scripts/wind_tunnel.py ab <variant_a.md> <variant_b.md> [<variant_c.md>] \
  --panel-size 50 --budget-usd 0.50 --max-dunk 0.05 --max-neg 0.05 --out-json <ab.json>
```

Add `--title-only` when comparing bare headlines without a body stub.

**Done when:** variants are ranked by `raw_score` within `--max-dunk` / `--max-neg` ceilings with matched deltas and cache telemetry.

## 4. `calibrate` — Tune Weights to Your Own Audience

Fit X Heavy-Ranker action weights and macro-cohort multipliers against any CSV, JSONL, or JSON post history containing `text` and real `views`/`impressions`, `bookmarks`, `likes`, `replies`, and `reposts` (`N >= 5` non-zero impression rows; 60/40 stratified train/holdout split when `N >= 10`):

```bash
uv run --with aiohttp python3 <skill-dir>/scripts/wind_tunnel.py calibrate <history.csv> \
  --panel-size 20 --budget-usd 0.60 --sim-cache <sim_cache.json> \
  --profile-out <local_profile.json>
```

Re-tune cached simulation results offline at zero API cost with `python3 <skill-dir>/scripts/calibrate.py --posts <history.csv> --sim-results <sim_cache.json> --profile-out <local_profile.json>`, then pass `--profile <local_profile.json>` to `hillclimb`, `diagnose`, or `ab`.

**Done when:** Train and held-out Spearman rank correlations (`rho_log_views`, `rho_log_bookmarks`, `rho_eng_rate`) print and `--profile-out` writes outside `<skill-dir>`.
