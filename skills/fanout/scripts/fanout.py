#!/usr/bin/env python3
# /// script
# requires-python = ">=3.11"
# dependencies = ["aiohttp>=3.10"]
# ///
"""fanout CLI: cheap, large, single- or multi-provider LLM agent swarms.

Subcommands:
  map          Fan out over files/items/personas/agents with disagreement & outlier analysis.
  best-of-n    Generate N diverse candidates + cross-family blind judging + optional synthesis.
  evolve       Multi-round evolutionary hill-climb with shell evaluator or LLM judge.
  sim          Stateful multi-tick simulation/game with private memory & Python tick resolver.
  trace-audit  Audit a SQLite WAL traces.db (cache %, p50/p95 latency, parse %, cost, disagreement).
"""

from __future__ import annotations

import argparse
import asyncio
import glob
import json
import sys
from pathlib import Path
from typing import Any

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from fanout_engine import (  # noqa: E402
    AgentTask,
    ModelSpec,
    SwarmEngine,
    TraceStore,
    analyze_disagreement,
    audit_traces,
    format_audit_report,
    load_dotenv_candidates,
    parse_model_panel,
    parse_model_spec,
    run_best_of_n,
    run_evolve,
    run_map,
    run_sim,
)

__all__ = [
    "AgentTask",
    "ModelSpec",
    "SwarmEngine",
    "analyze_disagreement",
    "audit_traces",
    "parse_model_panel",
    "parse_model_spec",
    "run_best_of_n",
    "run_evolve",
    "run_map",
    "run_sim",
]


def _read_text_arg(inline: str | None, file_path: str | None) -> str:
    parts: list[str] = []
    if file_path:
        parts.append(Path(file_path).expanduser().read_text(encoding="utf-8"))
    if inline:
        parts.append(inline)
    return "\n\n".join(p for p in parts if p)


def _parse_temp_range(raw: str | None) -> tuple[float, float] | None:
    if not raw:
        return None
    if ":" not in raw:
        val = float(raw)
        return (val, val)
    lo_s, hi_s = raw.split(":", 1)
    lo, hi = float(lo_s), float(hi_s)
    return (min(lo, hi), max(lo, hi))


def _load_structured_list(path_str: str) -> list[dict[str, Any]]:
    """Load items or personas from JSON array, JSONL, or plain line-delimited text."""
    path = Path(path_str).expanduser()
    text = path.read_text(encoding="utf-8").strip()
    if not text:
        return []
    if path.suffix.lower() == ".json":
        data = json.loads(text)
        if not isinstance(data, list):
            raise ValueError(f"{path} must contain a JSON array")
        out: list[dict[str, Any]] = []
        for idx, entry in enumerate(data):
            if isinstance(entry, dict):
                out.append(
                    {
                        "id": str(entry.get("id") or entry.get("name") or f"item_{idx:03d}"),
                        "content": str(entry.get("content") or entry.get("prompt") or entry.get("text") or json.dumps(entry)),
                    }
                )
            else:
                out.append({"id": f"item_{idx:03d}", "content": str(entry)})
        return out
    if path.suffix.lower() == ".jsonl":
        out = []
        for idx, line in enumerate(text.splitlines()):
            line = line.strip()
            if not line:
                continue
            entry = json.loads(line)
            if isinstance(entry, dict):
                out.append(
                    {
                        "id": str(entry.get("id") or entry.get("name") or f"item_{idx:03d}"),
                        "content": str(entry.get("content") or entry.get("prompt") or entry.get("text") or json.dumps(entry)),
                    }
                )
            else:
                out.append({"id": f"item_{idx:03d}", "content": str(entry)})
        return out
    return [{"id": f"line_{idx:03d}", "content": ln.strip()} for idx, ln in enumerate(text.splitlines()) if ln.strip()]


def _load_file_items(files: list[str] | None, globs: list[str] | None, max_file_chars: int = 24000) -> list[dict[str, Any]]:
    paths: list[Path] = []
    seen: set[Path] = set()
    for f in files or []:
        p = Path(f).expanduser().resolve()
        if p.is_file() and p not in seen:
            seen.add(p)
            paths.append(p)
    for pattern in globs or []:
        for matched in sorted(glob.glob(str(Path(pattern).expanduser()), recursive=True)):
            p = Path(matched).resolve()
            if p.is_file() and p not in seen:
                seen.add(p)
                paths.append(p)

    items: list[dict[str, Any]] = []
    for p in paths:
        content = p.read_text(encoding="utf-8", errors="replace")
        if len(content) > max_file_chars:
            content = content[:max_file_chars] + f"\n\n[...TRUNCATED at {max_file_chars} chars...]"
        try:
            rel = str(p.relative_to(Path.cwd()))
        except ValueError:
            rel = p.name
        items.append({"id": rel, "content": content})
    return items


def _add_common_flags(p: argparse.ArgumentParser) -> None:
    p.add_argument("--models", default=None, help="Comma-separated model specs with optional :weight (default: DeepSeek)")
    p.add_argument("--budget-usd", type=float, default=0.25, help="Hard USD circuit breaker (default: 0.25)")
    p.add_argument("--concurrency", type=int, default=40, help="Max concurrency per model shard (AIMD auto-scales)")
    p.add_argument("--temp", type=float, default=0.2, help="Sampling temperature (default: 0.2)")
    p.add_argument("--temp-range", default=None, help="Linear temperature spread lo:hi, e.g. 0.2:0.9")
    p.add_argument("--max-tokens", type=int, default=1024, help="Max completion tokens per call")
    p.add_argument("--timeout", type=float, default=60.0, help="Per-request HTTP timeout in seconds")
    p.add_argument("--max-retries", type=int, default=4, help="Max retries on 429/402-in-flight/5xx")
    p.add_argument("--reasoning", choices=["none", "low", "medium", "high", "auto"], default="none", help="OpenRouter reasoning effort (default: none)")
    p.add_argument("--no-warmup", action="store_true", help="Disable 1-call prefix-cache warmup per model shard")
    p.add_argument("--no-hedge", action="store_true", help="Disable straggler tail hedging")
    p.add_argument("--or-preset", choices=["default", "speed_fp8", "cheap"], default="default", help="OpenRouter routing preset for open-weight shards")
    p.add_argument("--or-provider-json", default=None, help="Optional JSON object for OpenRouter 'provider' routing prefs")
    p.add_argument("--trace-db", default=None, help="Path to SQLite WAL trace DB (default: ./traces.db when --out is set or temp)")
    p.add_argument("--resume", default=None, help="Resume an existing SQLite WAL trace DB (skips completed items)")
    p.add_argument("--run-id", default=None, help="Explicit run_id (auto-detected from --resume DB if omitted)")
    p.add_argument("--dry-run", action="store_true", help="Estimate tokens, cache hit %, and USD without calling APIs")
    p.add_argument("--out", default=None, help="Write full JSON output to this file")
    p.add_argument("--env-file", default=None, help="Optional extra .env file to load API keys from")


def _build_engine(args: argparse.Namespace, mode: str) -> SwarmEngine:
    db_path = args.resume or args.trace_db
    if not db_path and not args.dry_run:
        db_path = str(Path(args.out).with_suffix(".traces.db")) if args.out else "fanout_traces.db"

    run_id = args.run_id
    if args.resume and not run_id and Path(args.resume).is_file():
        with TraceStore(args.resume) as st:
            run_id = st.get_latest_run_id(mode=mode) or st.get_latest_run_id()

    or_prov = json.loads(args.or_provider_json) if args.or_provider_json else None
    return SwarmEngine(
        run_id=run_id,
        budget_usd=args.budget_usd,
        concurrency=args.concurrency,
        timeout_s=args.timeout,
        max_retries=args.max_retries,
        reasoning_effort=args.reasoning,
        warmup=not args.no_warmup,
        hedge_stragglers=not args.no_hedge,
        trace_db=None if args.dry_run else db_path,
        openrouter_provider=or_prov,
        openrouter_preset=args.or_preset,
    )


def _print_fallback_notes(models: list[ModelSpec]) -> None:
    seen: set[str] = set()
    for m in models:
        if m.fallback_note and m.fallback_note not in seen:
            seen.add(m.fallback_note)
            print(f"[fanout] {m.fallback_note}", file=sys.stderr)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="fanout", description="Cheap, large, single- or multi-provider LLM agent swarms.")
    sub = parser.add_subparsers(dest="command", required=True)

    # 1. map
    p_map = sub.add_parser("map", help="Fan out over files/items/personas/agents")
    _add_common_flags(p_map)
    p_map.add_argument("--prompt", default="", help="Inline task prompt")
    p_map.add_argument("--prompt-file", default=None, help="Read task prompt from file")
    p_map.add_argument("--system", default="", help="Inline system prompt")
    p_map.add_argument("--system-file", default=None, help="Read system prompt from file")
    p_map.add_argument("--context-file", default=None, help="Shared context file placed FIRST for prefix caching")
    p_map.add_argument("--file", action="append", default=[], help="Target file item (repeatable)")
    p_map.add_argument("--glob", action="append", default=[], help="Glob pattern of target files (repeatable)")
    p_map.add_argument("--max-file-chars", type=int, default=24000, help="Per-file truncation ceiling")
    p_map.add_argument("--items", default=None, help="JSON/JSONL/text file of items")
    p_map.add_argument("--personas", default=None, help="JSON/JSONL/text file of personas")
    p_map.add_argument("--agents", type=int, default=1, help="Agents per item (or total agents when no items/personas)")
    p_map.add_argument("--all-models-per-item", action="store_true", help="Run EVERY model in --models on every item (for multi-model audits)")
    p_map.add_argument("--json", action="store_true", dest="expect_json", help="Require & extract JSON output")
    p_map.add_argument("--schema", default=None, help="Path to JSON Schema file for structured validation")

    # 2. best-of-n
    p_bon = sub.add_parser("best-of-n", help="Generate N candidates + cross-family blind judge + optional synthesis")
    _add_common_flags(p_bon)
    p_bon.add_argument("--prompt", default="", help="Problem statement")
    p_bon.add_argument("--prompt-file", default=None, help="Problem statement file")
    p_bon.add_argument("--system", default="", help="Generator system prompt")
    p_bon.add_argument("--system-file", default=None, help="Generator system prompt file")
    p_bon.add_argument("--context-file", default=None, help="Shared context file")
    p_bon.add_argument("--agents", type=int, default=12, help="Number of candidates to generate")
    p_bon.add_argument("--judge-model", required=True, help="Comma-separated blind judge model spec(s) (ideally different family)")
    p_bon.add_argument("--synth-model", default=None, help="Optional synthesizer model spec (defaults to --judge-model)")
    p_bon.add_argument("--synthesize", action="store_true", help="Synthesize top-3 candidates into one final answer")
    p_bon.add_argument("--rubric", default="", help="Custom judging rubric")
    p_bon.add_argument("--rubric-file", default=None, help="Judging rubric file")
    p_bon.add_argument("--angles", default=None, help="Comma-separated diversity lenses")
    p_bon.add_argument("--judge-max-tokens", type=int, default=650, help="Max tokens per blind judge call (default: 650)")
    p_bon.add_argument("--seed", type=int, default=42, help="Shuffle seed for candidate anonymization")

    # 3. evolve
    p_evo = sub.add_parser("evolve", help="Multi-round evolutionary hill-climb")
    _add_common_flags(p_evo)
    p_evo.add_argument("--prompt", default="", help="Evolution task prompt")
    p_evo.add_argument("--prompt-file", default=None, help="Evolution task prompt file")
    p_evo.add_argument("--system", default="", help="Generator system prompt")
    p_evo.add_argument("--system-file", default=None, help="Generator system prompt file")
    p_evo.add_argument("--context-file", default=None, help="Shared context file")
    p_evo.add_argument("--rounds", type=int, default=3, help="Number of evolutionary rounds")
    p_evo.add_argument("--agents", type=int, default=8, help="Population size per round")
    p_evo.add_argument("--top-k", type=int, default=3, help="Elites retained each round")
    p_evo.add_argument("--eval-cmd", default=None, help="Shell verifier command (receives candidate on stdin or {file})")
    p_evo.add_argument("--judge-model", default=None, help="LLM judge model when --eval-cmd is not set")
    p_evo.add_argument("--rubric", default="", help="Rubric for LLM judge")
    p_evo.add_argument("--target-score", type=float, default=None, help="Early-stop score threshold")

    # 4. sim
    p_sim = sub.add_parser("sim", help="Stateful multi-tick simulation/game")
    _add_common_flags(p_sim)
    p_sim.add_argument("--resolver", required=True, help="Path to Python resolver: path/to/game.py[:resolve_tick]")
    p_sim.add_argument("--agents", type=int, default=12, help="Number of competing/cooperating agents")
    p_sim.add_argument("--ticks", type=int, default=6, help="Number of simulation ticks")
    p_sim.add_argument("--system", default="", help="Override simulation system prompt")
    p_sim.add_argument("--system-file", default=None, help="Override simulation system prompt from file")
    p_sim.add_argument("--config-json", default=None, help="JSON string or file path passed as config to init_world")

    # 5. trace-audit
    p_aud = sub.add_parser("trace-audit", help="Audit a SQLite WAL traces.db")
    p_aud.add_argument("db_path", help="Path to SQLite trace DB")
    p_aud.add_argument("--run-id", default=None, help="Filter to a single run_id")
    p_aud.add_argument("--json", action="store_true", dest="as_json", help="Emit raw JSON report instead of Markdown")
    p_aud.add_argument("--out", default=None, help="Optional file to write report to")

    return parser


async def _dispatch_async(args: argparse.Namespace) -> dict[str, Any]:
    if args.command == "trace-audit":
        report = audit_traces(args.db_path, run_id=args.run_id)
        text = json.dumps(report, indent=2) if args.as_json else format_audit_report(report)
        if args.out:
            Path(args.out).parent.mkdir(parents=True, exist_ok=True)
            Path(args.out).write_text(text + "\n", encoding="utf-8")
        print(text)
        return report

    extra_env = [Path(args.env_file)] if getattr(args, "env_file", None) else None
    load_dotenv_candidates(extra_paths=extra_env)

    models = parse_model_panel(args.models)
    _print_fallback_notes(models)
    engine = _build_engine(args, args.command)

    try:
        if args.command == "map":
            prompt = _read_text_arg(args.prompt, args.prompt_file)
            sys_prompt = _read_text_arg(args.system, args.system_file)
            shared_ctx = Path(args.context_file).expanduser().read_text(encoding="utf-8") if args.context_file else ""
            items = _load_file_items(args.file, args.glob, max_file_chars=args.max_file_chars)
            if args.items:
                items.extend(_load_structured_list(args.items))
            personas = _load_structured_list(args.personas) if args.personas else None
            schema = json.loads(Path(args.schema).expanduser().read_text(encoding="utf-8")) if args.schema else None
            res = await run_map(
                engine,
                models=models,
                prompt=prompt,
                system_prompt=sys_prompt,
                shared_context=shared_ctx,
                items=items or None,
                personas=personas,
                agents=args.agents,
                all_models_per_item=args.all_models_per_item,
                max_tokens=args.max_tokens,
                temperature=args.temp,
                temp_range=_parse_temp_range(args.temp_range),
                expect_json=args.expect_json or (schema is not None),
                json_schema=schema,
                dry_run=args.dry_run,
            )
        elif args.command == "best-of-n":
            prompt = _read_text_arg(args.prompt, args.prompt_file)
            sys_prompt = _read_text_arg(args.system, args.system_file)
            shared_ctx = Path(args.context_file).expanduser().read_text(encoding="utf-8") if args.context_file else ""
            rubric = _read_text_arg(args.rubric, args.rubric_file)
            judges = parse_model_panel(args.judge_model)
            synth = parse_model_spec(args.synth_model) if args.synth_model else None
            _print_fallback_notes([*judges, *([synth] if synth else [])])
            angles = [a.strip() for a in args.angles.split(",") if a.strip()] if args.angles else None
            res = await run_best_of_n(
                engine,
                models=models,
                judge_model=judges[0],
                judge_models=judges,
                prompt=prompt,
                system_prompt=sys_prompt,
                shared_context=shared_ctx,
                agents=args.agents,
                rubric=rubric,
                angles=angles,
                temp_range=_parse_temp_range(args.temp_range) or (0.2, 0.9),
                max_tokens=args.max_tokens,
                judge_max_tokens=args.judge_max_tokens,
                synthesize=args.synthesize,
                synth_model=synth,
                seed=args.seed,
                dry_run=args.dry_run,
            )
        elif args.command == "evolve":
            prompt = _read_text_arg(args.prompt, args.prompt_file)
            sys_prompt = _read_text_arg(args.system, args.system_file)
            shared_ctx = Path(args.context_file).expanduser().read_text(encoding="utf-8") if args.context_file else ""
            judge = parse_model_spec(args.judge_model) if args.judge_model else None
            if judge:
                _print_fallback_notes([judge])
            res = await run_evolve(
                engine,
                models=models,
                prompt=prompt,
                system_prompt=sys_prompt,
                shared_context=shared_ctx,
                rounds=args.rounds,
                pop_size=args.agents,
                top_k=args.top_k,
                eval_cmd=args.eval_cmd,
                judge_model=judge,
                rubric=args.rubric,
                target_score=args.target_score,
                temp_range=_parse_temp_range(args.temp_range) or (0.3, 0.9),
                max_tokens=args.max_tokens,
                dry_run=args.dry_run,
            )
        elif args.command == "sim":
            sys_prompt = _read_text_arg(args.system, args.system_file)
            sim_cfg: dict[str, Any] = {}
            if args.config_json:
                cfg_p = Path(args.config_json).expanduser()
                sim_cfg = json.loads(cfg_p.read_text(encoding="utf-8")) if cfg_p.is_file() else json.loads(args.config_json)
            res = await run_sim(
                engine,
                models=models,
                resolver=args.resolver,
                agents=args.agents,
                ticks=args.ticks,
                system_prompt=sys_prompt,
                sim_config=sim_cfg,
                temperature=args.temp,
                max_tokens=args.max_tokens,
                dry_run=args.dry_run,
            )
        else:
            raise ValueError(f"Unknown command: {args.command}")
    finally:
        engine.close()

    if args.out:
        out_p = Path(args.out).expanduser()
        out_p.parent.mkdir(parents=True, exist_ok=True)
        out_p.write_text(json.dumps(res, indent=2, default=str) + "\n", encoding="utf-8")

    # Compact stdout summary
    if res.get("dry_run"):
        print(json.dumps(res, indent=2))
    else:
        brief: dict[str, Any] = {
            "mode": res.get("mode"),
            "run_id": res.get("run_id"),
            "summary": res.get("summary"),
        }
        if "model_scoreboard" in res:
            brief["model_scoreboard"] = res["model_scoreboard"]
        if "disagreement" in res and res["disagreement"].get("items_compared", 0) > 0:
            brief["disagreement_overview"] = {
                "items_compared": res["disagreement"]["items_compared"],
                "consensus_findings": len(res["disagreement"].get("consensus_findings") or []),
                "outlier_findings": len(res["disagreement"].get("outlier_findings") or []),
            }
        if "history" in res:
            brief["history"] = res["history"]
        if args.out:
            brief["out_file"] = str(args.out)
        print(json.dumps(brief, indent=2))
    return res


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    asyncio.run(_dispatch_async(args))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
