# Providers, Weights, and Prefix-Cache Mechanics

## Environment Keys & Auto-Fallback

`fanout` reads process environment variables first, then fills missing keys from `./.env` and `$HOME/.env` (or `--env-file <path>`).

| Provider | Prefix Syntax | Env Var | Fallback when key missing |
|---|---|---|---|
| DeepSeek Direct | `deepseek:deepseek-chat` | `DEEPSEEK_API_KEY` | Auto-falls back to `openrouter:deepseek/<model>` if `OPENROUTER_API_KEY` is set |
| OpenRouter | `openrouter:<org>/<model>` or `<org>/<model>` | `OPENROUTER_API_KEY` | None |
| Gemini (AI Studio) | `gemini:<model>` | `GEMINI_API_KEY` / `GOOGLE_API_KEY` | Auto-falls back to `openrouter:google/<model>` |
| OpenAI | `openai:<model>` | `OPENAI_API_KEY` | Auto-falls back to `openrouter:openai/<model>` |
| Anthropic | `anthropic:<model>` | `ANTHROPIC_API_KEY` | Auto-falls back to `openrouter:anthropic/<model>` |
| TypeSafe Jev (OpenRouter System One) | `jev` or `jev:typesafe/jev-1.14` | `OPENROUTER_API_KEY` (`JEV_MODEL`, `JEV_BASE_URL` optional) | Uses OpenRouter `/api/v1/systemone` (`$0.042/M` input, `$0` output) |
| Local (Ollama/vLLM/llama.cpp) | `local:<model>` or `local:http://localhost:8080/v1\|<model>` | `FANOUT_LOCAL_URL` (optional) | None (zero API cost) |

When `--models` and `--panel` are omitted, `fanout` selects `deepseek:deepseek-chat` if `DEEPSEEK_API_KEY` is set, or `openrouter:deepseek/deepseek-v4.1-flash-1017` if `OPENROUTER_API_KEY` is set.

## Named Panel Presets (`--panel` & `--list-presets`)

Pass `--panel <name>` to any execution subcommand (`map`, `best-of-n`, `evolve`, `sim`, `research`) or inspect active presets with `fanout.py --list-presets`:

| Preset | Models | Default Cross-Family Judge |
|---|---|---|
| `deepseek` | `deepseek:deepseek-chat` (or OpenRouter Flash fallback) | `google/gemini-2.5-flash-lite` |
| `jev` | `jev:typesafe/jev-1.14` | `google/gemini-2.5-flash-lite` |
| `diverse-3` | `deepseek/deepseek-v4.1-flash-1017,qwen/qwen3.7-flash,google/gemini-2.5-flash-lite` | `anthropic/claude-haiku-5.5` |
| `diverse-4` | `diverse-3` + `mistralai/mistral-small-3.2-24b-instruct` | `anthropic/claude-haiku-5.5` |
| `cheap-fast` | `deepseek/deepseek-v4.1-flash-1017:50,qwen/qwen3.7-flash:50` | `google/gemini-2.5-flash-lite` |
| `local-hybrid` | `local:qwen3-8b` | `google/gemini-2.5-flash-lite` |

Override or add custom presets in `$HOME/.config/fanout/presets.json`:

```json
{
  "my-panel": {
    "models": "deepseek/deepseek-v4.1-flash-1017:60,qwen/qwen3.7-flash:40",
    "judge": "anthropic/claude-haiku-5.5",
    "description": "Custom weighted panel"
  }
}
```

## Weighted Heterogeneous Panels

Specify comma-separated specs with optional numeric `:weight` suffix (OpenRouter variant tags like `:tee` or `:free` are preserved automatically):

```text
deepseek/deepseek-v4.1-flash-1017:50,qwen/qwen3.7-flash:25,google/gemini-2.5-flash-lite:25
```

- Equal split when weights are omitted.
- Allocation uses deterministic largest-remainder rounding and **shards contiguous batches by `(provider, model)`** rather than round-robinning, so each model family maintains its own warm KV prefix cache and AIMD concurrency controller.

## Prefix-Cache, Routing & Resilience Rules

1. **1-call warmup per model shard:** For any shard with `> 1` pending call, item #0 executes alone first with a shard-scoped `session_id` + `prompt_cache_key`, pinning upstream routing and warming the KV cache before releasing the remaining wave.
2. **Cross-tokenizer prefix floor (`>= 1,300` est tokens):** Most upstream providers activate sticky prompt caching only above `1,024` tokens, and tokenizers vary ±15%. `--dry-run` warns when `shared_prefix_tokens` falls in the `750–1,249` danger zone. For OpenRouter `anthropic/*` and `google/*`, `fanout` automatically emits multipart `cache_control: {"type": "ephemeral"}` on the shared system/context prefix when `>= 900` est tokens.
3. **OpenRouter routing presets (`--or-preset`):**
   - `speed_fp8`: Applies `quantizations: ["fp8"]` + `max_price` cap on FP8-verified DeepSeek shards (avoiding slow/pricey outlier upstreams) and `sort: "throughput"` on other open-weight shards.
   - `cheap`: Uses `sort: "price"` on open-weight shards.
   - Automatic HTTP `400`/`404` shard-level parameter stripping: if any upstream rejects `provider`, `reasoning`, `response_format`, or `cache_control`, the engine strips that parameter, retries once, and remembers the strip for all remaining calls in that shard.
4. **JSON truncation & escape recovery:** Defaults to `--reasoning none` on OpenRouter so thinking models do not silently burn `--max-tokens`. When `finish_reason == "length"` cuts off structured JSON, `fanout` automatically retries once at `1.65x` `max_tokens`. The extractor also repairs stray regex backslashes (`\s`, `\d`) and unescaped quotes inside inline backtick spans (`` `metric["kind"]` ``) after strict `json.loads` fails.
5. **AIMD adaptive concurrency & straggler hedging:** Starts at `min(20, --concurrency)`, ramps up while throttles are zero, cuts `x0.75` on `429` or OpenRouter `402 openrouter_in_flight_budget` (ignoring transient `5xx`), and hedges `<= 2` tail stragglers past `max(12s, 2.5 * median_latency)` unless `--no-hedge` is set.

## TypeSafe Jev (OpenRouter System One Classification)

`jev` (`typesafe/jev-1.14`, also `jev:typesafe/jev-1.13`, `jev:~typesafe/jev-latest`, or `JEV_MODEL` override) routes through OpenRouter's System One classifier endpoint (`https://openrouter.ai/api/v1/systemone`, `OPENROUTER_API_KEY`) at **`$0.042/M` input tokens (`$0` output tokens)** for fast structured `map` classification (not open-ended text/code generation):

- **With `--schema` (recommended):** Scalar classification properties map automatically to System One questions: `boolean` -> `noul` (yes/no probability), `string` `enum` -> `choice` (with optional `x-criteria` descriptions), and bounded `integer`/`number` -> `score` (with optional `x-anchors`). Optional `confidence` and `probabilities` properties populate from Jev's native decision outputs. Freeform/array required fields fail fast with an explicit error.
- **Without `--schema`:** Plain `--prompt` runs as a `noul` yes/no question (or `choice` when a `Choices: a, b, c` line is present), or pass an explicit `{"questions": {...}}` JSON object via `--prompt` / `--prompt-file`.
- **Chat router vs System One:** `typesafe/jev-router` remains a standard OpenRouter `/v1/chat/completions` model; `jev` / `typesafe/jev-1.14` uses `/api/v1/systemone` (overridable via `JEV_BASE_URL`).

```bash
uv run <skill-dir>/scripts/fanout.py map --model jev --items tickets.json \
  --prompt "Classify each ticket." --schema schema.json --json --budget-usd 0.05 --out tmp/jev.json
```
