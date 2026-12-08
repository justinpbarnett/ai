---
name: fanout
description: Run cheap, large external API LLM fan-out swarms (DeepSeek, OpenRouter, Gemini, OpenAI, Anthropic, local) with prefix-cache sharding, AIMD concurrency, SQLite WAL resume, and USD circuit breakers. Use for multi-file bug audits, heterogeneous multi-model scoring, best-of-N with cross-family blind judging, evolutionary hill-climbing, stateful multi-tick simulations, or auditing swarm trace DBs.
argument-hint: "<map|best-of-n|evolve|sim|trace-audit> [options]"
---

# Fanout

Async engine and CLI for external-API LLM swarms (`10`–`1,000+` cheap calls) across single or heterogeneous model panels. Defaults to direct DeepSeek (`DEEPSEEK_API_KEY`) and auto-falls back to OpenRouter (`OPENROUTER_API_KEY`).

- Read [`references/providers.md`](references/providers.md) when configuring multi-provider panels, weights, `--or-preset`, local endpoints, or prefix-cache rules.
- Read [`references/api-and-sim.md`](references/api-and-sim.md) when embedding the Python API (`SwarmEngine`, `run_map`, `run_best_of_n`, `run_evolve`, `run_sim`) or authoring a custom simulation resolver.

## Guardrails

- Run with `uv run <skill-dir>/scripts/fanout.py ...` (auto-installs `aiohttp` via PEP 723; falls back to stdlib `urllib` under plain `python3`).
- Run `--dry-run` first on new prompts or `N >= 30` waves to verify token counts, prefix-cache eligibility (`>= 1,300` est shared prefix tokens clears the `1,024`-token cross-tokenizer cliff), and projected USD cost.
- Pass `--budget-usd <cap>` on every live run; `SpendGuard` reserves estimated cost atomically before dispatch so parallel workers stop cleanly at the cap.
- Put static rules/context in `--system-file` / `--context-file` (placed FIRST) and variable per-item/per-agent text LAST so each model shard hits sticky KV prefix caching after its 1-call warmup.
- Pass `--or-preset speed_fp8` for fast FP8 routing on DeepSeek OpenRouter shards (automatically falls back and caches shard-level strips on HTTP 400/404).
- Write `--out` and `--trace-db` files inside your working directory (`tmp/`), outside this skill directory.

## 1. `map` — Parallel Audit, Bug-Hunting, Scoring, or Personas

Fan out across files, JSON/JSONL items, personas, or replicated agents. Add `--all-models-per-item` to run every model in `--models` on every item and surface fuzzy symbol/Jaccard `consensus_findings` plus single-family `outlier_findings`:

```bash
uv run <skill-dir>/scripts/fanout.py map \
  --glob "src/**/*.py" --system-file rubric.txt --prompt "Audit for real bugs." \
  --models "deepseek/deepseek-v4.1-flash-1017,qwen/qwen3.7-flash,google/gemini-2.5-flash-lite" \
  --all-models-per-item --or-preset speed_fp8 --json --schema schema.json \
  --max-tokens 1000 --budget-usd 0.15 --trace-db tmp/audit.db --out tmp/audit.json
```

**Done when:** `--out` holds per-item/per-model results plus `disagreement.consensus_findings` and `disagreement.outlier_findings`, and `trace-audit` confirms healthy parse, truncation, and cache rates.

## 2. `best-of-n` — Diverse Generation + Cross-Family Blind Judging

Generate `N` candidates across weighted models and a `--temp-range` spread, anonymize and shuffle per judge, grade blindly with one or more comma-separated `--judge-model` families (surfacing `judge_disagreement` across judges), and optionally `--synthesize` the top 3:

```bash
uv run <skill-dir>/scripts/fanout.py best-of-n \
  --prompt-file challenge.md --agents 24 --temp-range 0.2:0.9 \
  --models "deepseek/deepseek-v4.1-flash-1017:50,qwen/qwen3.7-flash:25,mistralai/mistral-small-3.2-24b-instruct:25" \
  --judge-model "anthropic/claude-haiku-5.5,google/gemini-2.5-flash-lite" \
  --synthesize --or-preset speed_fp8 --max-tokens 1600 --budget-usd 0.20 \
  --trace-db tmp/bon.db --out tmp/bon.json
```

**Done when:** `winner`, `model_scoreboard`, `judge_disagreement`, `ranked_candidates`, and optional `synthesis` are written to `--out` with `summary.cross_family_judge == true`.

## 3. `evolve` — Multi-Round Evolutionary Hill-Climb

Run `R` generations of generate/mutate -> score (deterministic `--eval-cmd` shell verifier or `--judge-model`) -> keep `--top-k` elites with crossover:

```bash
uv run <skill-dir>/scripts/fanout.py evolve \
  --prompt-file task.md --rounds 4 --agents 8 --top-k 3 \
  --models "deepseek/deepseek-v4.1-flash-1017:50,qwen/qwen3.7-flash:50" \
  --eval-cmd "python3 verify.py {file}" --target-score 9.5 --budget-usd 0.20 \
  --trace-db tmp/evolve.db --out tmp/evolve.json
```

**Done when:** `history` shows score progression across rounds and `best` holds the highest-scoring verified candidate.

## 4. `sim` — Stateful Multi-Tick Simulation / Game

Run `N` stateful agents across `T` ticks with public world state (placed FIRST for cross-agent caching), per-agent private memory, simultaneous structured JSON actions, and a deterministic Python resolver (see [`examples/faction_sim.py`](examples/faction_sim.py)):

```bash
uv run <skill-dir>/scripts/fanout.py sim \
  --resolver <skill-dir>/examples/faction_sim.py:resolve_tick \
  --agents 12 --ticks 6 --temp 0.4 --or-preset speed_fp8 \
  --models "deepseek/deepseek-v4.1-flash-1017,qwen/qwen3.7-flash,google/gemini-2.5-flash-lite" \
  --budget-usd 0.15 --trace-db tmp/sim.db --out tmp/sim_replay.json
```

**Done when:** `ticks_completed == --ticks`, `final_world` and tick-by-tick `ticks` replay are written to `--out`, and `trace-audit` shows valid action parse rates.

## 5. `trace-audit` & Crash-Safe Resume

Inspect any SQLite WAL trace DB for per-model cache hit %, p50/p95 latency, accurate HTTP-completed JSON parse %, truncation count (`finish_reason == length`), retry rate, routed upstream providers, cost breakdown, and inter-model disagreement:

```bash
uv run <skill-dir>/scripts/fanout.py trace-audit tmp/audit.db
```

Resume any interrupted or budget-capped run without re-paying for completed calls by re-running the original command with `--resume tmp/audit.db`.

**Done when:** Every model shard's cache hit %, parse rate, truncation count, tail latency, and error rows have been inspected and any interrupted run is cleanly resumed.
