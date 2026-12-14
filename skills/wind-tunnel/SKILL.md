---
name: wind-tunnel
description: Simulate realistic human feed attention, audience skepticism, and X ranking mechanics to diagnose drafts, run blind A/B hook/post bake-offs, hill-climb posts/threads/articles to target thresholds, or calibrate weights against real X analytics CSV/JSONL. Use when testing, comparing, optimizing, or calibrating a social post, thread, or article before publishing.
argument-hint: "<diagnose|ab|hillclimb|calibrate> <draft-or-posts-path> [options]"
---

# Wind Tunnel

Empirically calibrated X post simulator modeling 3-second scroll attention, multi-archetype skepticism (including AI-smell radar), and Phoenix Heavy-Ranker weights. See [`references/methodology.md`](references/methodology.md) for derivations.

## Setup & Guardrails

- Provide `OPENROUTER_API_KEY` in env or `.env`. Invoke via `uv run --with aiohttp python3 <skill-dir>/scripts/wind_tunnel.py ...` (`--panel deepseek|diverse-3|diverse-4` or weighted `--models`, `--budget-usd <cap>`).
- Keep personal CSVs and `--profile-out` in workspace `tmp/`, outside `<skill-dir>`. Every run emits a SHA-256 `proof_receipt` in `--out-json`.
- Chain deterministic gates with repeatable `--gate-cmd` (`lint_x.py --mode quote|post|thread|article`) + `--strict-lint`, and pass `--quoted-file <quoted.txt>` on quotes.
- Optional `--distribution-gate off|jev|heuristic` + `--propagation-ticks 0..2` models X For-You exposure filtering and quote/reply spillover (`effective_reach`, `for_you_drop_rate`, `echo_chamber_risk`, `bridged_reach_lift`).
- Every evaluation also computes deterministic follower-conversion & proof-artifact diagnostics (`proof_density`, `bookmark_to_impression`, `conversion_signal`, `conversion_efficiency`, `impression_bait_risk`) separating verifiable artifact posts (benchmarks, playable demos/videos, repos, screenshots, specific numbers) from low-converting impression bait; `calibrate` summarizes dataset cohort lift and `follows_per_1k_impressions`.
- Add `--monte-carlo N` to a gated run for reach, drop, echo risk and lift percentiles. Use `calibrate --bootstrap N` for 95% weight and Spearman intervals.
- `--backend auto|c|python` defaults to auto. Build the optional native library with `make -C <skill-dir>/scripts/csrc`. Missing libraries fall back to Python.

## 1. `hillclimb` (Default Workflow)

Two-Mode organic optimization (`--mode auto|quote|post|long_post|thread|article`):
- **Mode A (`quote`/`post`):** `<= 280c` (`<= 320c` with `--has-media`), `max_ai_smell <= 0.25`, `max_goodhart = 0` (blocks checklists, colon-openers, aphorism closers, quote re-summaries, jargon walls; rewards earned `"I"`/`"my"` peer voice).
- **Mode B (`long_post`/`thread`/`article`):** staged `--staged auto` (`title -> hook -> body` or `lead -> thread`), structured save-worthy depth, `--preserve-voice auto` on essays/stories.
- **Plateau Flush-and-Fork (`--plateau-flush-rounds 2 --plateau-eps 0.3`):** flushes stalled phrasing and forks 3 fresh cross-family angles adjudicated via swapped-order `--pairwise`.
- **Sealed Off-Loop Holdout (`--holdout-panel-size 40`):** runs only after optimization exits (zero mutator leakage), reporting `v0 -> final` lift, `lift_per_dollar`, and AI-smell delta.

```bash
uv run --with aiohttp python3 <skill-dir>/scripts/wind_tunnel.py hillclimb <draft.md> \
  --mode quote --panel diverse-3 --panel-size 24 --holdout-panel-size 40 \
  --max-rounds 4 --plateau-flush-rounds 2 --plateau-eps 0.3 --max-goodhart 0 --pairwise \
  --gate-cmd "python3 <skills-dir>/x/scripts/lint_x.py --mode quote" --strict-lint \
  --budget-usd 0.15 --out <winner.txt> --out-json <hc.json>
```

## 2. `diagnose` — Multi-Family Disagreement & Trigger Audit

```bash
uv run --with aiohttp python3 <skill-dir>/scripts/wind_tunnel.py diagnose <draft.md> \
  --mode auto --panel diverse-3 --panel-size 60 --budget-usd 0.20 --out-json <diag.json>
```

## 3. `ab` — Blind Variant Bake-Off + Order-Swapped Pairwise Finals

Within-family z-score/Borda normalization + Mode-aware `(A,B)`/`(B,A)` swapped-order `--pairwise` (`position_flip_rate`):

```bash
uv run --with aiohttp python3 <skill-dir>/scripts/wind_tunnel.py ab <a.txt> <b.txt> \
  --mode quote --panel diverse-3 --panel-size 40 --pairwise --budget-usd 0.15 --out-json <ab.json>
```

## 4. `calibrate` — Fit Weights & Scoped Memory

```bash
uv run --with aiohttp python3 <skill-dir>/scripts/wind_tunnel.py calibrate <history.csv> \
  --panel-size 20 --budget-usd 0.40 --sim-cache <cache.json> --profile-out <local_profile.json>
```

Consolidates `(mode, audience_segment)` `scoped_memory` rules (`empirical_csv > holdout_ab > inferred`), links `source_post_ids`, invalidates edited/removed CSV rows, and refits offline at `$0` via `calibrate.py --posts <csv> --sim-results <cache.json> --profile-out <profile.json>`.
