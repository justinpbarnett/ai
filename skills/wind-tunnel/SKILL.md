---
name: wind-tunnel
description: Simulate realistic human feed attention, audience skepticism, and X ranking mechanics to diagnose drafts, run blind A/B hook/post bake-offs, hill-climb posts/threads/articles to target thresholds, or calibrate weights against real X analytics CSV/JSONL. Use when testing, comparing, optimizing, or calibrating a social post, thread, or article before publishing.
argument-hint: "<diagnose|ab|hillclimb|calibrate> <draft-or-posts-path> [options]"
---

# Wind Tunnel

Empirically calibrated social post simulator modeling 3-second scroll attention, multi-archetype skepticism, and X's Phoenix Heavy-Ranker distribution weights (`xai-org/x-algorithm`). Read [`references/methodology.md`](references/methodology.md) when inspecting anti-sycophancy laws, action weight derivations, or calibration statistics.

## Setup & Guardrails

- Provide `OPENROUTER_API_KEY` in the environment or current working `.env`.
- Run commands with `uv run --with aiohttp python3 <skill-dir>/scripts/wind_tunnel.py ...` (defaults to DeepSeek; supports heterogeneous `--panel deepseek|diverse-3|diverse-4` or weighted `--models "deepseek/...:50,qwen/...:25,google/...:25"` sharded by model family with 1-call prefix warmup, OpenRouter multipart `cache_control` for Google/Anthropic, `--or-preset speed_fp8|cheap|default`, AIMD concurrency `<= 40`, HTTP `400`/`404` shard-cached parameter stripping, `finish_reason="length"` auto-retry, and atomic `--budget-usd` cap).
- Keep personal X analytics CSVs, calibration datasets, and `--profile-out` profiles inside your workspace (`tmp/` or local config), outside this skill directory.
- Pair cleanly with `/x` and `/react` drafts by chaining repeatable `--gate-cmd` flags (or `--auto-lint` for sibling `<skills-dir>/x/scripts/lint_x.py`; add `--strict-lint` to treat `WARN:` lines as failures) and `--quoted-file <quoted-post.txt>`.

## 1. `hillclimb` — Staged Self-Optimizing Engine (Default Workflow)

Automatically climb articles (`title -> hook -> body`), threads (`lead -> thread`), or standalone posts (`full`) via `--staged auto` until calibrated format defaults (or explicit overrides) pass or `--patience` plateaus:

```bash
uv run --with aiohttp python3 <skill-dir>/scripts/wind_tunnel.py hillclimb <draft.md> \
  --staged auto --max-rounds 3 --patience 2 --panel-size 40 --panel diverse-3 --budget-usd 0.50 \
  --gate-cmd "python3 <skills-dir>/x/scripts/lint_x.py --mode article" --strict-lint \
  --red-team --pairwise --out <winning_draft.md> --out-json <hc.json>
```

- **Two-Mode Organic Recalibration (`--mode auto|quote|post|long_post|thread|article`):**
  - **Mode A (`quote` / `post`, off-the-hip timeline):** `<= 280c` (`<= 320c` with `--has-media`), `min_raw >= 11.5–12.5`, `min_stop >= 0.85`, `min_bm >= 0.12–0.15`, `max_ai_smell <= 0.25`, `max_dunk <= 0.03`, `max_neg <= 0.03`, `max_goodhart = 0` (blocks numbered/bullet checklists, colon-openers, `Before you...`, quote re-summaries, `Delete X. Keep Y.` aphorism closers, and disembodied jargon walls; rewards earned `"I"`/`"my"` peer voice and conversational glue!).
  - **Mode B (`long_post` / `thread` / `article`, intentional deep dives):** `min_raw >= 19.5` (`20.5` thread), `min_stop >= 0.90`, `min_bm >= 0.65` (`0.70` thread), `min_copy_link >= 0.35` (`0.38` thread), `max_ai_smell <= 0.35`, `max_dunk <= 0.03`, `max_neg <= 0.03`, `max_goodhart = 0`, `--holdout-panel-size 40`.
- **Plateau Flush-and-Fork (`--plateau-flush-rounds 2 --plateau-eps 0.3`):** When a stage stalls (`< +0.3` raw gain for 2 rounds), flushes the stiff phrasing and forks 3 genuinely distinct angles across diverse model families, adjudicating via swapped-order `--pairwise` before promoting.
- **Strictly Sealed Off-Loop Holdout (`v0 -> final` Lift/$):** Runs ONLY after optimization exits (zero feedback leakage into mutators) on `N=40` unseen personas across both `v0` and `final`, reporting `sealed_holdout.raw_lift`, `lift_per_dollar`, and `v0_ai_smell -> final_ai_smell`.
- **Slice-and-stitch locking & wrapper hygiene:** `title`, `hook`, `lead`, and `thread` stages mutate and evaluate only the active slice, stitching deterministically back onto locked sections while automatically preserving YAML frontmatter, trailing `## Story/Post brief` notes, and `## Post N` thread blocks (normalizing wrappers for `lint_x` while passing full files to OPSEC gates).
- **Editorial voice preservation (`--preserve-voice auto|on|off`):** Auto-activates on `type: story|essay` frontmatter, footnote citations (`[^1]`), or `## Sources`, protecting literary narrative cadence, citations, and quiet endings from generic X-thread tables or defensive Q&A cards.

**Done when:** `--out` holds the winning gate-clean draft, `final_metrics` and `holdout_metrics` pass all format targets (with `0` Goodhart flags and `<= --max-vuln` red-team claims), and `hc.json` logs round deltas, `inter_model_disagreement`, honest `parse_telemetry`, cache hit %, and USD spend.

## 2. `diagnose` — Stratified Audience, Multi-Model Disagreement & Trigger Audit

Run a stratified panel across 10 realistic reader archetypes (single DeepSeek default or multi-family `--panel diverse-3` to surface per-family means, `raw_score_spread`, and `max_disagreement_metric`):

```bash
uv run --with aiohttp python3 <skill-dir>/scripts/wind_tunnel.py diagnose <draft.md> \
  --panel-size 60 --panel diverse-3 --budget-usd 0.40 --out-json <diag.json>
```

Add `--has-media`, `--is-article`, `--title-only`, `--quoted-file <quoted.txt>`, or `--profile <profile.json>` when applicable.

**Done when:** `raw_score`, `Distribution Index`, `stop_rate`, `p_bookmark`, `p_share_copy_link`, `p_quote_dunk`, `p_negative`, `inter_model_disagreement`, `parse_telemetry`, scroll triggers, and verbatim skeptical dunks are inspected.

## 3. `ab` — Matched Blind Variant Bake-Off + Order-Swapped Pairwise Finals

Evaluate 2+ manually authored hooks or drafts against the exact same deterministic persona panel. With `--panel diverse-3` (or multi-model `--models`), arms are normalized via within-family z-score & Borda ranking so a lenient model family cannot swamp a strict one. Add `--pairwise` (`--pairwise-top-k 3`) to run anonymized **order-swapped `(A,B)` + `(B,A)`** head-to-head finals that convert position-bias flips into ties (`position_flip_rate`):

```bash
uv run --with aiohttp python3 <skill-dir>/scripts/wind_tunnel.py ab <variant_a.md> <variant_b.md> [<variant_c.md>] \
  --panel-size 45 --panel diverse-3 --pairwise --budget-usd 0.50 \
  --max-dunk 0.05 --max-neg 0.05 --out-json <ab.json>
```

Add `--title-only` when comparing bare headlines without a body stub.

**Done when:** variants are ranked within `--max-dunk` / `--max-neg` ceilings with per-family z-scores, `pairwise_finals` (`consistent_wins` vs `position_flip_ties`), and cache/parse telemetry.

## 4. `calibrate` — Tune Weights to Your Own Audience

Fit X Heavy-Ranker action weights and macro-cohort multipliers against any CSV, JSONL, or JSON post history containing `text` and real `views`/`impressions`, `bookmarks`, `likes`, `replies`, and `reposts` (`N >= 5` non-zero impression rows; 60/40 stratified train/holdout split when `N >= 10`):

```bash
uv run --with aiohttp python3 <skill-dir>/scripts/wind_tunnel.py calibrate <history.csv> \
  --panel-size 20 --budget-usd 0.60 --sim-cache <sim_cache.json> \
  --profile-out <local_profile.json>
```

Re-tune cached simulation results offline at zero API cost with `python3 <skill-dir>/scripts/calibrate.py --posts <history.csv> --sim-results <sim_cache.json> --profile-out <local_profile.json>`, then pass `--profile <local_profile.json>` to `hillclimb`, `diagnose`, or `ab`.

**Done when:** Train and held-out Spearman rank correlations (`rho_log_views`, `rho_log_bookmarks`, `rho_eng_rate`) print and `--profile-out` writes outside `<skill-dir>`.
