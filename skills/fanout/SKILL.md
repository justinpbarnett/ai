---
name: fanout
description: Run cheap, large external API LLM fan-out swarms (DeepSeek, OpenRouter, Gemini, OpenAI, Anthropic, local) with named model panels, prefix-cache sharding, AIMD concurrency, SQLite WAL resume, and USD circuit breakers. Use for multi-file bug audits with cross-family disproving, heterogeneous multi-model scoring, best-of-N with normalized blind judging and order-swapped pairwise finals, evolutionary hill-climbing, stateful multi-tick simulations, 4-stage grounded multi-source research sweeps, or auditing swarm trace DBs.
argument-hint: "<map|best-of-n|evolve|sim|research|trace-audit> [options]"
---

# Fanout

Async engine and CLI for external-API LLM swarms (`10`–`1,000+` cheap calls) across single or heterogeneous model panels. Defaults to direct DeepSeek (`DEEPSEEK_API_KEY`) and auto-falls back to OpenRouter (`OPENROUTER_API_KEY`).

- Read [`references/providers.md`](references/providers.md) when configuring `--panel` presets (`--list-presets`, `$HOME/.config/fanout/presets.json`), custom weights, `--or-preset`, local endpoints, or prefix-cache rules.
- Read [`references/api-and-sim.md`](references/api-and-sim.md) when embedding the Python API (`SwarmEngine`, `run_map`, `run_best_of_n`, `run_evolve`, `run_sim`, `run_research`) or authoring a custom simulation resolver.

## Guardrails

- Run with `uv run <skill-dir>/scripts/fanout.py ...` (auto-installs `aiohttp` via PEP 723; falls back to stdlib `urllib` under plain `python3`).
- Run `--dry-run` first on new prompts or `N >= 30` waves to verify token counts, prefix-cache eligibility (`>= 1,300` est shared prefix tokens clears the `1,024`-token cross-tokenizer cliff), and projected USD cost.
- Pass `--budget-usd <cap>` on every live run; `SpendGuard` reserves estimated cost atomically before dispatch so parallel workers stop cleanly at the cap.
- Put static rules/context in `--system-file` / `--context-file` (placed FIRST) and variable per-item/per-agent text LAST so each model shard hits sticky KV prefix caching after its 1-call warmup.
- Use `--panel diverse-3|diverse-4|cheap-fast|deepseek|local-hybrid` (or explicit `--models`) and `--or-preset speed_fp8` for fast FP8 routing on DeepSeek OpenRouter shards.
- Write `--out`, `--report-md`, and `--trace-db` files inside your working directory (`tmp/`), outside this skill directory.

## 1. `map` — Parallel Audit, Bug-Hunting, Scoring, or Personas

Fan out across files, JSON/JSONL items, personas, or replicated agents. Add `--all-models-per-item` for multi-model disagreement & fuzzy consensus/outlier clustering, `--waves W --blackboard-limit K` for multi-wave SQLite WAL capped blackboard dedup (auto-injected into the variable suffix so KV cache stays hot), and `--disprove-model auto|<model>` for Stage-2 cross-family falsification of false positives. Passing `--schema` auto-injects the compact JSON schema contract into the cached system prompt:

```bash
uv run <skill-dir>/scripts/fanout.py map \
  --glob "src/**/*.py" --system-file rubric.txt --prompt "Audit for real bugs." \
  --panel diverse-3 --all-models-per-item --waves 2 --blackboard-limit 8 \
  --disprove-model auto --or-preset speed_fp8 \
  --json --schema schema.json --max-tokens 1000 --budget-usd 0.15 \
  --trace-db tmp/audit.db --out tmp/audit.json
```

**Done when:** `--out` holds `disagreement.consensus_findings`, `disagreement.outlier_findings`, optional `blackboard.wave_history` (Wave-2 novelty & dedup counts), and (when `--disprove-model` is set) `disprover_report.confirmed_findings` vs `refuted_false_positives`, and `trace-audit` confirms healthy parse and cache rates.

## 2. `best-of-n` — Diverse Generation + Normalized Blind Judging, Baseline Check & Pairwise Finals

Generate `N` candidates across `--panel`/`--models` and `--temp-range`, anonymize and shuffle per judge, neutralize multi-judge leniency bias via per-judge z-score & Borda ranking (on by default; `--no-normalize-judges` disables), automatically measure the "two-brain tax" against a `1x` single-call baseline (`--baseline-check`, auto-on when `--agents >= 4`; or pass `--baseline-model`), optionally run order-swapped `(A,B)/(B,A)` Top-K head-to-head finals (`--pairwise-top-k K`), and `--synthesize` the top 3:

```bash
uv run <skill-dir>/scripts/fanout.py best-of-n \
  --prompt-file challenge.md --agents 24 --temp-range 0.2:0.9 \
  --panel cheap-fast --judge-model "anthropic/claude-haiku-5.5,google/gemini-2.5-flash-lite" \
  --baseline-check --pairwise-top-k 4 --synthesize --or-preset speed_fp8 \
  --max-tokens 1600 --budget-usd 0.20 --trace-db tmp/bon.db --out tmp/bon.json
```

**Done when:** `winner`, `baseline_comparison` (`raw_lift`, `swarm_lift_per_dollar`, `two_brain_tax_warning`), `model_scoreboard` (raw + Borda), `judge_disagreement`, optional `pairwise_finals` (with `position_bias_rate`), and optional `synthesis` are written to `--out` with `summary.cross_family_judge == true`.

## 3. `evolve` — Isolated-Island Evolutionary Hill-Climb + Plateau Flush-and-Fork

Run `R` generations of generate/mutate (`--mutation-mode full|diff`) -> score (`--eval-cmd` shell verifier receiving candidate safely via `$FANOUT_CANDIDATE_FILE`, `{candidate_file}`/`{file}`, AND `stdin`, or `--judge-model`) -> keep `--top-k` elites. Prevent clone convergence with `--islands K` (contiguous model-family sub-populations + ring migration every `--migrate-every M` rounds) and automatic cross-family plateau flush-and-fork (`--plateau-rounds P`, `--plateau-eps E`, preserving partial elitism and yielding to the append-only final-round/90%-budget wind-down cue), plus automatic `1x` baseline lift reporting:

```bash
uv run <skill-dir>/scripts/fanout.py evolve \
  --prompt-file task.md --rounds 5 --agents 6 --top-k 3 \
  --panel diverse-3 --islands 3 --migrate-every 2 --plateau-rounds 2 \
  --eval-cmd "python3 verify.py {candidate_file}" --target-score 9.5 --budget-usd 0.20 \
  --trace-db tmp/evolve.db --out tmp/evolve.json
```

**Done when:** `history` shows score progression (plus `island_bests`, `migration_occurred`, `plateau_flush_triggered`, and `wind_down_cue_applied`), `baseline_comparison` reports `swarm_lift_per_dollar`, and `best` holds the highest-scoring verified candidate.

## 4. `sim` — Stateful Multi-Tick Simulation / Game

Run `N` stateful agents across `T` ticks with public world state (placed FIRST for cross-agent caching), per-agent private memory, optional capped SQLite WAL blackboard (`--blackboard-limit K`), automatic append-only `90%`/final-tick wind-down cue (strictly in variable suffix so KV cache stays hot; `--no-wind-down-cue` disables), simultaneous structured JSON actions, and a deterministic Python resolver (see [`examples/faction_sim.py`](examples/faction_sim.py)):

```bash
uv run <skill-dir>/scripts/fanout.py sim \
  --resolver <skill-dir>/examples/faction_sim.py:resolve_tick \
  --agents 12 --ticks 6 --temp 0.4 --panel diverse-3 --blackboard-limit 6 \
  --or-preset speed_fp8 --budget-usd 0.15 --trace-db tmp/sim.db --out tmp/sim_replay.json
```

**Done when:** `ticks_completed == --ticks`, `summary.wind_down_ticks`, `final_world`, and tick-by-tick `ticks` replay are written to `--out`, and `trace-audit` confirms valid action parse and prefix-cache hit rates.

## 5. `research` — 4-Stage Grounded Multi-Source Evidence Sweep

Politely gather & index `[S1]..[Sn]` from `--urls`/`--urls-file`/`--corpus-dir`/`--glob`/`--search-cmd` (gracefully skipping blocked/403/CAPTCHA pages), fan out heterogeneous claim extraction with a programmatic `[S#]` citation + verbatim-quote grounding gate, run Stage-3 cross-family adversarial fact-checking (`--audit-model auto|<model>`), and emit a cited Markdown report (`--report-md`) + JSON (`--out`):

```bash
uv run <skill-dir>/scripts/fanout.py research \
  --query "Compare connection pooling and WAL durability trade-offs" \
  --urls-file urls.txt --panel diverse-3 --audit-model auto --or-preset speed_fp8 \
  --budget-usd 0.15 --trace-db tmp/research.db --out tmp/research.json --report-md tmp/report.md
```

**Done when:** `--report-md` contains clickable `[S#]` citations, verified consensus vs single-family outlier findings, disputed/weakly-supported claims, and explicit evidence gaps / quarantined claims.

## 6. Single-Dimension Scorers & Observer Ratchet

Grade PR test diffs or agent run traces on one crisp dimension (`examples/scorers/redundant_tests.md`, `efficiency.md`, `procedure_compliance.md`) with Stage-2 cross-family disproving, then funnel ONLY confirmed findings into evidence-cited ratchet proposals gated by hard deterministic checks (`pytest`/`ruff`):

```bash
uv run <skill-dir>/scripts/fanout.py map \
  --glob "tests/test_*.py" --system-file <skill-dir>/examples/scorers/redundant_tests.md \
  --prompt "Score this test file strictly on real defect-detection value." \
  --panel diverse-3 --all-models-per-item --disprove-model auto --or-preset speed_fp8 \
  --json --schema <skill-dir>/examples/scorers/scorer_schema.json \
  --budget-usd 0.10 --trace-db tmp/score.db --out tmp/score.json

python3 <skill-dir>/examples/observer_ratchet.py tmp/score.json \
  --gate-cmd "pytest -q && ruff check" --out-md tmp/ratchet.md
```

**Done when:** `tmp/ratchet.md` lists only Stage-2 confirmed proposals (zero refuted false positives) and `--gate-cmd` passes before any automated or human follow-up edit.

## 7. `trace-audit` & Crash-Safe Resume

Inspect any SQLite WAL trace DB for per-model cache hit %, p50/p95 latency, accurate HTTP-completed JSON parse %, truncation count (`finish_reason == length`), retry rate, routed upstream providers, cost breakdown, and inter-model disagreement:

```bash
uv run <skill-dir>/scripts/fanout.py trace-audit tmp/audit.db
```

Resume any interrupted or budget-capped run without re-paying for completed calls by re-running the original command with `--resume tmp/audit.db`.

**Done when:** Every model shard's cache hit %, parse rate, truncation count, tail latency, and error rows have been inspected and any interrupted run is cleanly resumed.
