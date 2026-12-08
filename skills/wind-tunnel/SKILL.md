---
name: wind-tunnel
description: Simulate realistic human feed attention, audience skepticism, and X ranking mechanics to diagnose drafts, run blind A/B hook/post bake-offs, hill-climb posts toward virality, or calibrate weights against real X analytics CSV/JSONL. Use when testing, comparing, optimizing, or calibrating a social post or article before publishing.
argument-hint: "<diagnose|ab|hillclimb|calibrate> <draft-or-posts-path> [options]"
---

# Wind Tunnel

Empirically calibrated social post simulator modeling 3-second scroll attention, multi-archetype skepticism, and X's Phoenix Heavy-Ranker distribution weights (`xai-org/x-algorithm`). Read [`references/methodology.md`](references/methodology.md) when inspecting the primary-source anti-sycophancy rules, action weight derivations, or calibration statistics.

## Setup & Guardrails

- Provide `OPENROUTER_API_KEY` in the environment or current working `.env`.
- Run commands with `uv run --with aiohttp python3 <skill-dir>/scripts/wind_tunnel.py ...` (falls back to stdlib HTTP when `aiohttp` is absent, puts shared draft text first in persona prompts for prefix caching, uses `1` warmup call + shared `session_id` + AIMD concurrency `<= 40` + atomic `--budget-usd` cap, and reads up to `--max-chars 16000` by default with loud truncation warnings).
- Keep personal X analytics CSVs, calibration datasets, and `--profile-out` profiles inside your workspace (`tmp/` or local config), outside this skill directory.
- Pair cleanly with `/x` and `/react` drafts by passing `--lint-cmd "python3 <skills-dir>/x/scripts/lint_x.py --mode <post|article> [--long]"` (add `--strict-lint` to treat `WARN:` lines as failures) and `--quoted-file <quoted-post.txt>`.

## 1. `diagnose` — Stratified Audience & Trigger Audit

Run a stratified panel across 10 realistic reader archetypes (distracted 2-second mobile scrollers through ML eval skeptics and anti-hype reply-guys):

```bash
uv run --with aiohttp python3 <skill-dir>/scripts/wind_tunnel.py diagnose <draft.md> \
  --panel-size 100 --budget-usd 0.40 --out-json <diag.json>
```

Add `--has-media`, `--is-article`, `--quoted-file <quoted.txt>`, or `--profile <profile.json>` when applicable.

**Done when:** `Distribution Index`, `stop_rate`, `p_bookmark`, `p_share_copy_link`, `p_quote_dunk`, `p_negative`, top scroll-past triggers, and verbatim skeptical dunks are inspected.

## 2. `ab` — Matched Blind Variant Bake-Off

Evaluate 2+ hooks or drafts against the exact same deterministic persona panel so rank differences come strictly from copy rather than panel variance (`--out-json` preserves full `per_archetype` breakdowns and `sample_dunks_and_replies` per arm; winner selection enforces `--max-dunk` and `--max-neg` ceilings):

```bash
uv run --with aiohttp python3 <skill-dir>/scripts/wind_tunnel.py ab <variant_a.md> <variant_b.md> [<variant_c.md>] \
  --panel-size 50 --budget-usd 0.50 --max-dunk 0.08 --max-neg 0.08 --out-json <ab.json>
```

**Done when:** variants are ranked by `Raw Score` / `Distribution Index` within `--max-dunk` / `--max-neg` ceilings with matched stop, bookmark, dunk, and negative-friction deltas.

## 3. `hillclimb` — Staged Title → Hook → Body Optimizer

Iteratively optimize a draft in sequential stages (`Title -> Hook -> Body` for markdown articles, or `Full` for short posts via `--stages auto`) against calibrated thresholds (`--target-stop`, `--target-bm`, `--max-dunk`, `--max-neg`), optional external lint (`--lint-cmd`, `--strict-lint`), and optional claim-level red-team auditing (`--red-team`, saved as `red_team_claims` in `--out-json`):

```bash
uv run --with aiohttp python3 <skill-dir>/scripts/wind_tunnel.py hillclimb <draft.md> \
  --stages auto --rounds 2 --panel-size 40 --budget-usd 0.80 \
  --lint-cmd "python3 <skills-dir>/x/scripts/lint_x.py --mode article" \
  --red-team --out <winning_draft.md> --out-json <hc.json>
```

**Done when:** `--out` holds the highest-scoring lint-clean candidate with `0 VULNERABLE_TO_DUNK` claims (when `--red-team` is enabled) and final metrics pass or hit budget/round limits.

## 4. `calibrate` — Tune Weights to Your Own Audience

Fit X Heavy-Ranker action weights and macro-cohort archetype multipliers against any CSV, JSONL, or JSON post history containing `text` and real `views`/`impressions`, `bookmarks`, `likes`, `replies`, and `reposts` (`N >= 5` non-zero impression rows required; runs a 60/40 stratified train/holdout split when `N >= 10`):

```bash
uv run --with aiohttp python3 <skill-dir>/scripts/wind_tunnel.py calibrate <history.csv> \
  --panel-size 20 --budget-usd 0.60 --sim-cache <sim_cache.json> \
  --profile-out <local_profile.json>
```

Re-tune cached simulation results offline in zero API cost using `python3 <skill-dir>/scripts/calibrate.py --posts <history.csv> --sim-results <sim_cache.json> --profile-out <local_profile.json>`, then pass `--profile <local_profile.json>` to `diagnose`, `ab`, or `hillclimb`.

**Done when:** Train and held-out Spearman rank correlations (`rho_log_views`, `rho_log_bookmarks`, `rho_eng_rate`) are printed and `--profile-out` is written without modifying files inside `<skill-dir>`.
