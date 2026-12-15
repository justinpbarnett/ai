# Python Library API & Simulation Resolver Contract

## Embedding `fanout_engine` in Python

Add `<skill-dir>/scripts` to `sys.path` (or `PYTHONPATH`) and import directly:

```python
import asyncio
from fanout_engine import (
    AgentTask,
    SwarmEngine,
    audit_traces,
    load_dotenv_candidates,
    parse_model_panel,
    run_map,
)

async def main() -> None:
    load_dotenv_candidates()
    models = parse_model_panel("deepseek/deepseek-v4.1-flash-1214,qwen/qwen3.7-flash")
    engine = SwarmEngine(budget_usd=0.10, concurrency=32, trace_db="tmp/custom.db")
    try:
        res = await run_map(
            engine,
            models=models,
            system_prompt="Return strict JSON: {\"verdict\": \"pass|fail\", \"score\": 0-10}",
            prompt="Grade the snippet.",
            items=[{"id": "s1", "content": "x = 1 / 0"}],
            all_models_per_item=True,
            expect_json=True,
        )
        print(res["summary"], res["disagreement"])
    finally:
        engine.close()

asyncio.run(main())
```

Low-level batch execution works with `engine.run_batch(tasks: list[AgentTask], session_scope="wave1")`, returning `list[TaskOutcome]` with full token, cache, latency, parsed JSON, and WAL resume support.

Additional v4 library helpers exported from `fanout_engine`:
- `run_research(engine, models=..., query=..., urls=..., corpus_dir=..., audit_model="auto", report_md=...)`
- `resolve_panel_preset("diverse-3")` / `load_panel_presets()` / `pick_cross_family_model(models)`
- `run_map(..., disprove_model="auto", max_disprove=24, blackboard_mode="for-you", for_you_model="jev", consolidate_blackboard=True)`
- `run_best_of_n(..., normalize_judges=True, pairwise_top_k=4)` / `compute_judge_normalized_scores(...)`
- `run_evolve(..., mutation_mode="diff", eval_cmd=..., blackboard_mode="for-you", consolidate_blackboard=True)` / `apply_mutation_patch(parent_text, patch_text)`
- `BlackboardEntry(text, scope="global", explicitness="inferred", sources=[], mentions=[])`, `consolidate_blackboard_entries(...)`, `route_for_you_inboxes(...)`

## Custom Simulation Resolver Contract (`fanout sim`)

Pass `--resolver path/to/game.py:resolve_tick` (or `:custom_fn`). Your Python file implements:

| Export | Required? | Signature & Return |
|---|---|---|
| `resolve_tick` | Required | `(world: dict, actions: dict[str, Any], tick: int) -> tuple[dict, dict]` returning `(new_world, tick_summary)`. Set `tick_summary["halted"] = True` to end early. |
| `init_world` | Optional | `(agents: list[dict], config: dict) -> dict` initializing world state. Each agent dict has `agent_id`, `index`, `model`, `model_family`. |
| `build_agent_view` | Optional | `(world: dict, agent: dict, tick: int) -> tuple[str, str]` returning `(shared_public_state, private_agent_view)`. Putting public world state first maximizes cross-agent KV prefix caching. |
| `system_prompt` | Optional | `(world: dict, config: dict) -> str` returning the static game rules (aim for `>= 1,100` tokens for cross-tick + cross-agent prefix cache hits). |
| `ACTION_SCHEMA` | Optional | Lightweight JSON Schema dict validating each agent's structured action JSON. |

See [`examples/faction_sim.py`](../examples/faction_sim.py) for a complete working game pitting model families against each other.

## SQLite WAL Trace Schema (`traces.db`)

- `runs(run_id, mode, created_at, config_json, summary_json)`
- `traces(id, run_id, item_key, phase, round_or_tick, agent_id, item_id, provider, model, model_family, routed_provider, temperature, prompt_tokens, cached_tokens, completion_tokens, latency_ms, cost_usd, status, http_status, retries, parse_ok, raw_output, parsed_json, error, created_at)`
- Unique key `(run_id, item_key)` powers idempotent `--resume`.
