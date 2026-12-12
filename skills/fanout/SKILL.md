---
name: fanout
description: Run cheap, large external API LLM fan-out swarms (DeepSeek, OpenRouter, Gemini, OpenAI, Anthropic, local) with named model panels, prefix-cache sharding, AIMD concurrency, SQLite WAL resume, and USD circuit breakers. Use for multi-file bug audits with cross-family disproving, heterogeneous multi-model scoring, best-of-N with normalized blind judging and order-swapped pairwise finals, evolutionary hill-climbing, stateful multi-tick simulations, 4-stage grounded multi-source research sweeps, or auditing swarm trace DBs.
argument-hint: "<map|best-of-n|evolve|sim|research|trace-audit> [options]"
---

# Fanout

Async CLI & Python engine for cheap external-API LLM swarms (`10`–`1,000+` calls). Defaults to DeepSeek (`DEEPSEEK_API_KEY`) with OpenRouter (`OPENROUTER_API_KEY`) fallback; use `--model jev` / `--panel jev` for ultra-cheap (`$0.042/M` input, `$0` output) TypeSafe Jev 1.14 System One classification via OpenRouter. See [`references/providers.md`](references/providers.md) for `--panel` presets (`--list-presets`) and [`references/api-and-sim.md`](references/api-and-sim.md) for Python API / sim resolvers.

## Guardrails

- Invoke via `uv run <skill-dir>/scripts/fanout.py ...` (auto-installs `aiohttp`; `python3` uses stdlib fallback).
- Run `--dry-run` on new prompts / `N >= 30` waves, and always pass `--budget-usd <cap>`.
- Keep static context in `--system-file` / `--context-file` (placed FIRST) and variable text LAST for sticky prefix caching.
- Write `--out`, `--report-md`, and `--trace-db` to workspace `tmp/`, never inside `<skill-dir>`. Every run emits a SHA-256 `proof_receipt` and warns if `--schema` puts arrays before scalar verdicts.

## Modes

1. **`map`** — Parallel audit/scoring across heterogeneous panels (`--all-models-per-item`), multi-wave capped blackboard (`--waves W --blackboard-limit K --blackboard-mode broadcast|for-you --for-you-model jev --for-you-fallback heuristic --consolidate-blackboard`), Stage-2 cross-family disproving (`--disprove-model auto`), and `--json --schema`:
   ```bash
   uv run <skill-dir>/scripts/fanout.py map --glob "src/**/*.py" --system-file rubric.txt \
     --prompt "Audit for real bugs." --panel diverse-3 --all-models-per-item \
     --waves 2 --blackboard-limit 8 --blackboard-mode for-you --consolidate-blackboard \
     --disprove-model auto --or-preset speed_fp8 --json --schema schema.json \
     --budget-usd 0.15 --trace-db tmp/audit.db --out tmp/audit.json
   ```
2. **`best-of-n`** — Diverse generation + z-score/Borda blind judging, `1x` `--baseline-check` (`swarm_lift_per_dollar`), order-swapped `--pairwise-top-k K`, and `--synthesize`:
   ```bash
   uv run <skill-dir>/scripts/fanout.py best-of-n --prompt-file challenge.md --agents 24 \
     --temp-range 0.2:0.9 --panel cheap-fast --baseline-check --pairwise-top-k 4 \
     --synthesize --budget-usd 0.20 --trace-db tmp/bon.db --out tmp/bon.json
   ```
3. **`evolve`** — Isolated-island hill-climb (`--islands K --migrate-every M --plateau-rounds P`, `--mutation-mode full|diff`, `--blackboard-mode broadcast|for-you --consolidate-blackboard`, safe `--eval-cmd` via `{candidate_file}`/`$FANOUT_CANDIDATE_FILE`/`stdin`):
   ```bash
   uv run <skill-dir>/scripts/fanout.py evolve --prompt-file task.md --rounds 5 --agents 6 \
     --panel diverse-3 --islands 3 --migrate-every 2 --plateau-rounds 2 \
     --eval-cmd "python3 verify.py {candidate_file}" --budget-usd 0.20 --trace-db tmp/evo.db --out tmp/evo.json
   ```
4. **`sim`** — Stateful `N`-agent × `T`-tick simulation with public world prefix, private memory, `--blackboard-limit K --blackboard-mode broadcast|for-you --consolidate-blackboard`, and append-only `90%`/final-tick wind-down cue:
   ```bash
   uv run <skill-dir>/scripts/fanout.py sim --resolver <skill-dir>/examples/faction_sim.py:resolve_tick \
     --agents 12 --ticks 6 --panel diverse-3 --blackboard-limit 6 --budget-usd 0.15 --trace-db tmp/sim.db --out tmp/sim.json
   ```
5. **`research`** — 4-stage grounded evidence sweep (`[S#]` registry -> citation-gated extraction -> `--audit-model auto` fact-check -> `--report-md`):
   ```bash
   uv run <skill-dir>/scripts/fanout.py research --query "..." --urls-file urls.txt \
     --panel diverse-3 --audit-model auto --budget-usd 0.15 --trace-db tmp/res.db --out tmp/res.json --report-md tmp/report.md
   ```
6. **Single-Dimension Scorers & Observer Ratchet** — Run `map --system-file <skill-dir>/examples/scorers/{redundant_tests,efficiency,procedure_compliance}.md --schema <skill-dir>/examples/scorers/scorer_schema.json --disprove-model auto`, then gate confirmed proposals via `python3 <skill-dir>/examples/observer_ratchet.py tmp/score.json --gate-cmd "pytest -q && ruff check" --out-md tmp/ratchet.md`.
7. **`trace-audit` & `--resume`** — Audit `uv run <skill-dir>/scripts/fanout.py trace-audit tmp/audit.db`; resume interrupted runs with `--resume tmp/audit.db`.
