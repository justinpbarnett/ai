#!/usr/bin/env python3
# /// script
# requires-python = ">=3.11"
# dependencies = ["aiohttp>=3.10"]
# ///
"""fanout CLI: cheap, large, single- or multi-provider LLM agent swarms.

Subcommands:
  map          Fan out over files/items/personas/agents + optional Stage-2 cross-family disprover.
  best-of-n    Generate N diverse candidates + normalized blind judging + optional swapped-order pairwise finals.
  evolve       Multi-round evolutionary hill-climb (full or diff-patch mutation + safe shell/LLM verifier).
  sim          Stateful multi-tick simulation/game with private memory & Python tick resolver.
  research     4-stage grounded multi-source evidence sweep with citation gate & cross-family fact-check.
  trace-audit  Audit a SQLite WAL traces.db (cache %, p50/p95 latency, parse %, truncations, cost, disagreement).
"""

from __future__ import annotations

import argparse
import asyncio
import glob
import hashlib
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
    load_panel_presets,
    parse_model_panel,
    parse_model_spec,
    pick_cross_family_model,
    resolve_panel_preset,
    run_best_of_n,
    run_evolve,
    run_map,
    run_research,
    run_sim,
)
from fanout_engine.parsing import check_schema_scalar_first  # noqa: E402


def build_proof_receipt(res: dict[str, Any], *, trace_db: str | None = None) -> dict[str, Any]:
    """Build a deterministic SHA-256 verification proof receipt for a completed fanout run."""
    summary = res.get("summary") or {}
    dr = res.get("disprover_report") or {}
    core_blob = json.dumps(
        {
            "mode": res.get("mode"),
            "run_id": res.get("run_id"),
            "summary": summary,
            "disprover_confirmed": dr.get("confirmed_count"),
            "disprover_refuted": dr.get("refuted_count"),
        },
        sort_keys=True,
        default=str,
        separators=(",", ":"),
    ).encode("utf-8")
    return {
        "schema_version": "fanout.proof.v1",
        "mode": res.get("mode"),
        "run_id": res.get("run_id"),
        "trace_db": trace_db,
        "calls_total": summary.get("calls_total", summary.get("total_calls")),
        "parse_ok_rate": summary.get("parse_ok_rate"),
        "cache_hit_pct": summary.get("cache_hit_pct"),
        "spend_usd": summary.get("spend_usd", summary.get("total_cost_usd")),
        "disprover_confirmed": dr.get("confirmed_count") if dr else None,
        "disprover_refuted": dr.get("refuted_count") if dr else None,
        "result_sha256": hashlib.sha256(core_blob).hexdigest(),
    }

__all__ = [
    "AgentTask",
    "ModelSpec",
    "SwarmEngine",
    "analyze_disagreement",
    "audit_traces",
    "load_panel_presets",
    "parse_model_panel",
    "parse_model_spec",
    "resolve_panel_preset",
    "run_best_of_n",
    "run_evolve",
    "run_map",
    "run_research",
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
    p.add_argument(
        "--models",
        "--model",
        dest="models",
        default=None,
        help="Comma-separated model specs with optional :weight (overrides --panel)",
    )
    p.add_argument("--panel", default=None, help="Named model panel preset (see --list-presets; user overrides in ~/.config/fanout/presets.json)")
    p.add_argument("--budget-usd", type=float, default=0.25, help="Hard USD circuit breaker (default: 0.25)")
    p.add_argument("--concurrency", type=int, default=40, help="Max concurrency per model shard (AIMD auto-scales)")
    p.add_argument("--temp", type=float, default=0.2, help="Sampling temperature (default: 0.2)")
    p.add_argument("--temp-range", default=None, help="Linear temperature spread lo:hi, e.g. 0.2:0.9")
    p.add_argument("--max-tokens", type=int, default=1024, help="Max completion tokens per call")
    p.add_argument("--timeout", type=float, default=60.0, help="Per-request HTTP timeout in seconds")
    p.add_argument("--max-retries", type=int, default=4, help="Max retries on 429/402-in-flight/5xx")
    p.add_argument("--reasoning", choices=["none", "low", "medium", "high", "auto"], default="none", help="Reasoning effort for OpenRouter and local endpoints (default: none)")
    p.add_argument("--no-warmup", action="store_true", help="Disable 1-call prefix-cache warmup per model shard")
    p.add_argument("--no-hedge", action="store_true", help="Disable straggler tail hedging")
    p.add_argument("--or-preset", choices=["default", "speed_fp8", "cheap"], default="default", help="OpenRouter routing preset for open-weight shards")
    p.add_argument("--or-provider-json", default=None, help="Optional JSON object for OpenRouter 'provider' routing prefs")
    p.add_argument("--trace-db", default=None, help="Path to SQLite WAL trace DB (default: ./traces.db when --out is set or temp)")
    p.add_argument("--resume", default=None, help="Resume an existing SQLite WAL trace DB (skips completed items)")
    p.add_argument("--run-id", default=None, help="Explicit run_id (auto-detected from --resume DB if omitted)")
    p.add_argument("--dry-run", action="store_true", help="Estimate tokens, cache hit %%, and USD without calling APIs")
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


def _resolve_models_and_preset_judge(args: argparse.Namespace) -> tuple[list[ModelSpec], ModelSpec | None]:
    preset_judge: ModelSpec | None = None
    if getattr(args, "models", None):
        models = parse_model_panel(args.models)
        if getattr(args, "panel", None):
            _, preset_judge = resolve_panel_preset(args.panel)
    elif getattr(args, "panel", None):
        models, preset_judge = resolve_panel_preset(args.panel)
    else:
        models = parse_model_panel(None)
    return models, preset_judge


def _add_blackboard_flags(p: argparse.ArgumentParser, *, add_limit: bool = False) -> None:
    if add_limit:
        p.add_argument("--blackboard-limit", type=int, default=0, help="Optional capped SQLite WAL blackboard entries shared across rounds")
    p.add_argument(
        "--blackboard-mode",
        choices=["broadcast", "for-you"],
        default="broadcast",
        help="Blackboard distribution mode: broadcast (default) or personalized for-you feed",
    )
    p.add_argument(
        "--for-you-model",
        default="jev",
        help="Relevance scorer model for --blackboard-mode for-you ('jev', 'heuristic', or model spec; default: jev)",
    )
    p.add_argument(
        "--for-you-fallback",
        choices=["heuristic", "none"],
        default="heuristic",
        help="Fallback scorer when --for-you-model is offline/unavailable (default: heuristic)",
    )
    p.add_argument(
        "--consolidate-blackboard",
        action="store_true",
        help="Merge overlapping blackboard entries within each scope (retaining highest explicitness and union of sources)",
    )


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="fanout", description="Cheap, large, single- or multi-provider LLM agent swarms.")
    parser.add_argument("--list-presets", action="store_true", help="List built-in and ~/.config/fanout/presets.json panel presets and exit")
    sub = parser.add_subparsers(dest="command")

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
    p_map.add_argument("--all-models-per-item", action="store_true", help="Run EVERY model in --models/--panel on every item")
    p_map.add_argument("--waves", type=int, default=1, help="Number of map waves (waves > 1 auto-enable capped SQLite WAL blackboard)")
    p_map.add_argument("--blackboard-limit", type=int, default=0, help="Max deduped prior-wave findings injected per item (default: 8 when --waves > 1)")
    _add_blackboard_flags(p_map)
    p_map.add_argument("--disprove-model", default=None, help="Optional Stage-2 cross-family falsifier ('auto' or model spec)")
    p_map.add_argument("--max-disprove", type=int, default=24, help="Max Stage-1 findings sent to Stage-2 disprover (default: 24)")
    p_map.add_argument("--json", action="store_true", dest="expect_json", help="Require & extract JSON output")
    p_map.add_argument("--schema", default=None, help="Path to JSON Schema file for structured validation")

    # 2. best-of-n
    p_bon = sub.add_parser("best-of-n", help="Generate N candidates + cross-family blind judge + optional pairwise finals & synthesis")
    _add_common_flags(p_bon)
    p_bon.add_argument("--prompt", default="", help="Problem statement")
    p_bon.add_argument("--prompt-file", default=None, help="Problem statement file")
    p_bon.add_argument("--system", default="", help="Generator system prompt")
    p_bon.add_argument("--system-file", default=None, help="Generator system prompt file")
    p_bon.add_argument("--context-file", default=None, help="Shared context file")
    p_bon.add_argument("--agents", type=int, default=12, help="Number of candidates to generate")
    p_bon.add_argument("--judge-model", default=None, help="Comma-separated blind judge model spec(s) (defaults to --panel judge or cross-family auto)")
    p_bon.add_argument("--synth-model", default=None, help="Optional synthesizer model spec (defaults to primary judge)")
    p_bon.add_argument("--synthesize", action="store_true", help="Synthesize top-3 candidates into one final answer")
    p_bon.add_argument("--no-normalize-judges", action="store_true", help="Disable per-judge z-score & Borda normalization on multi-judge panels")
    p_bon.add_argument("--pairwise-top-k", type=int, default=0, help="Run order-swapped head-to-head finals among Top-K candidates (e.g. 4)")
    p_bon.add_argument("--baseline-check", action="store_true", default=None, help="Measure 1x baseline vs swarm lift (default: auto-on when --agents >= 4)")
    p_bon.add_argument("--no-baseline-check", action="store_false", dest="baseline_check", help="Disable 1x baseline comparison check")
    p_bon.add_argument("--baseline-model", default=None, help="Optional dedicated single-call baseline model spec for two-brain tax check")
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
    p_evo.add_argument("--mutation-mode", choices=["full", "diff"], default="full", help="Gen 1+ mutation mode: full rewrite or compact SEARCH/REPLACE diff")
    p_evo.add_argument("--islands", type=int, default=1, help="Partition population into K isolated model-family islands (default: 1)")
    p_evo.add_argument("--migrate-every", type=int, default=2, help="Migrate top-1 elite across islands every M rounds (default: 2)")
    p_evo.add_argument("--plateau-rounds", type=int, default=2, help="Flush trajectory & fork cross-family after P stagnant rounds (default: 2; 0 disables)")
    p_evo.add_argument("--plateau-eps", type=float, default=0.05, help="Minimum global_best gain to reset plateau counter (default: 0.05)")
    p_evo.add_argument("--baseline-model", default=None, help="Optional dedicated 1x single-call baseline model spec")
    p_evo.add_argument("--no-baseline-check", action="store_true", help="Disable 1x baseline vs swarm lift check")
    p_evo.add_argument("--no-wind-down-cue", action="store_true", help="Disable append-only final-round/90%%-budget wind-down cue")
    _add_blackboard_flags(p_evo, add_limit=True)
    p_evo.add_argument("--eval-cmd", default=None, help="Shell verifier (receives candidate via $FANOUT_CANDIDATE_FILE, {candidate_file}/{file}, AND stdin)")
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
    p_sim.add_argument("--blackboard-limit", type=int, default=0, help="Optional capped SQLite WAL blackboard entries shared across ticks")
    _add_blackboard_flags(p_sim)
    p_sim.add_argument("--no-wind-down-cue", action="store_true", help="Disable append-only final-tick/90%%-budget wind-down cue")

    # 5. research
    p_res = sub.add_parser("research", help="4-stage grounded multi-source evidence sweep with cross-family fact-check")
    _add_common_flags(p_res)
    p_res.add_argument("--query", required=True, help="Research question to investigate")
    p_res.add_argument("--urls", action="append", default=[], help="Comma-separated or repeatable URL(s) to fetch politely")
    p_res.add_argument("--urls-file", default=None, help="File with one URL per line")
    p_res.add_argument("--corpus-dir", default=None, help="Directory of local docs/code to index as sources")
    p_res.add_argument("--glob", action="append", default=[], help="Glob pattern of local files to index (repeatable)")
    p_res.add_argument("--search-cmd", default=None, help="Optional shell command printing URLs/JSONL/paths (receives {query} or stdin)")
    p_res.add_argument("--audit-model", default="auto", help="Cross-family Stage-3 adversarial fact-checker ('auto' or model spec)")
    p_res.add_argument("--sources-per-batch", type=int, default=3, help="Sources per Stage-2 extraction batch (default: 3)")
    p_res.add_argument("--max-sources", type=int, default=16, help="Maximum sources to index (default: 16)")
    p_res.add_argument("--max-source-chars", type=int, default=14000, help="Per-source truncation ceiling")
    p_res.add_argument("--max-audit-claims", type=int, default=24, help="Maximum clustered claims sent to Stage-3 fact-check")
    p_res.add_argument("--report-md", default=None, help="Write Stage-4 cited Markdown synthesis report to this file")

    # 6. trace-audit
    p_aud = sub.add_parser("trace-audit", help="Audit a SQLite WAL traces.db")
    p_aud.add_argument("db_path", help="Path to SQLite trace DB")
    p_aud.add_argument("--run-id", default=None, help="Filter to a single run_id")
    p_aud.add_argument("--json", action="store_true", dest="as_json", help="Emit raw JSON report instead of Markdown")
    p_aud.add_argument("--out", default=None, help="Optional file to write report to")

    return parser


async def _dispatch_async(args: argparse.Namespace) -> dict[str, Any]:
    if args.list_presets:
        presets = load_panel_presets()
        print(json.dumps(presets, indent=2))
        return presets

    if not args.command:
        raise SystemExit("Specify a subcommand (map, best-of-n, evolve, sim, research, trace-audit) or --list-presets.")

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

    models, preset_judge = _resolve_models_and_preset_judge(args)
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
            if schema is not None:
                for w in check_schema_scalar_first(schema):
                    print(f"[fanout] schema warning: {w}", file=sys.stderr)
            disprove_spec: ModelSpec | None = None
            if args.disprove_model:
                disprove_spec = pick_cross_family_model(models, preferred=args.disprove_model)
                _print_fallback_notes([disprove_spec])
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
                waves=args.waves,
                blackboard_limit=args.blackboard_limit,
                blackboard_mode=args.blackboard_mode,
                for_you_model=args.for_you_model,
                for_you_fallback=args.for_you_fallback,
                consolidate_blackboard=args.consolidate_blackboard,
                disprove_model=disprove_spec,
                max_disprove=args.max_disprove,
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
            if args.judge_model:
                judges = parse_model_panel(args.judge_model)
            elif preset_judge is not None:
                judges = [preset_judge]
            else:
                judges = [pick_cross_family_model(models)]
            synth = parse_model_spec(args.synth_model) if args.synth_model else None
            base_m = parse_model_spec(args.baseline_model) if args.baseline_model else None
            _print_fallback_notes([*judges, *([synth] if synth else []), *([base_m] if base_m else [])])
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
                normalize_judges=not args.no_normalize_judges,
                pairwise_top_k=args.pairwise_top_k,
                baseline_check=args.baseline_check,
                baseline_model=base_m,
                synthesize=args.synthesize,
                synth_model=synth,
                seed=args.seed,
                dry_run=args.dry_run,
            )
        elif args.command == "evolve":
            prompt = _read_text_arg(args.prompt, args.prompt_file)
            sys_prompt = _read_text_arg(args.system, args.system_file)
            shared_ctx = Path(args.context_file).expanduser().read_text(encoding="utf-8") if args.context_file else ""
            judge = parse_model_spec(args.judge_model) if args.judge_model else (None if args.eval_cmd else preset_judge)
            base_m = parse_model_spec(args.baseline_model) if args.baseline_model else None
            if judge or base_m:
                _print_fallback_notes([*([judge] if judge else []), *([base_m] if base_m else [])])
            res = await run_evolve(
                engine,
                models=models,
                prompt=prompt,
                system_prompt=sys_prompt,
                shared_context=shared_ctx,
                rounds=args.rounds,
                pop_size=args.agents,
                top_k=args.top_k,
                mutation_mode=args.mutation_mode,
                islands=args.islands,
                migrate_every=args.migrate_every,
                plateau_rounds=args.plateau_rounds,
                plateau_eps=args.plateau_eps,
                baseline_check=not args.no_baseline_check,
                baseline_model=base_m,
                wind_down_cue=not args.no_wind_down_cue,
                blackboard_limit=args.blackboard_limit,
                blackboard_mode=args.blackboard_mode,
                for_you_model=args.for_you_model,
                for_you_fallback=args.for_you_fallback,
                consolidate_blackboard=args.consolidate_blackboard,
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
                blackboard_limit=args.blackboard_limit,
                blackboard_mode=args.blackboard_mode,
                for_you_model=args.for_you_model,
                for_you_fallback=args.for_you_fallback,
                consolidate_blackboard=args.consolidate_blackboard,
                wind_down_cue=not args.no_wind_down_cue,
                temperature=args.temp,
                max_tokens=args.max_tokens,
                dry_run=args.dry_run,
            )
        elif args.command == "research":
            flat_urls: list[str] = []
            for u_arg in args.urls or []:
                flat_urls.extend([u.strip() for u in u_arg.split(",") if u.strip()])
            audit_spec = pick_cross_family_model(models, preferred=args.audit_model)
            _print_fallback_notes([audit_spec])
            res = await run_research(
                engine,
                models=models,
                query=args.query,
                urls=flat_urls or None,
                urls_file=args.urls_file,
                corpus_dir=args.corpus_dir,
                globs=args.glob or None,
                search_cmd=args.search_cmd,
                audit_model=audit_spec,
                sources_per_batch=args.sources_per_batch,
                max_sources=args.max_sources,
                max_source_chars=args.max_source_chars,
                max_audit_claims=args.max_audit_claims,
                max_tokens=args.max_tokens,
                temperature=args.temp,
                report_md=args.report_md,
                dry_run=args.dry_run,
            )
        else:
            raise ValueError(f"Unknown command: {args.command}")
    finally:
        engine.close()

    if not res.get("dry_run"):
        res["proof_receipt"] = build_proof_receipt(res, trace_db=getattr(args, "trace_db", None))

    if args.out:
        out_p = Path(args.out).expanduser()
        out_p.parent.mkdir(parents=True, exist_ok=True)
        out_p.write_text(json.dumps(res, indent=2, default=str) + "\n", encoding="utf-8")

    if res.get("dry_run"):
        print(json.dumps(res, indent=2))
    else:
        brief: dict[str, Any] = {
            "mode": res.get("mode"),
            "run_id": res.get("run_id"),
            "summary": res.get("summary"),
            "proof_receipt": res.get("proof_receipt"),
        }
        if "model_scoreboard" in res:
            brief["model_scoreboard"] = res["model_scoreboard"]
        if "pairwise_finals" in res:
            brief["pairwise_finals"] = {
                "position_bias_rate": res["pairwise_finals"]["position_bias_rate"],
                "standings": res["pairwise_finals"]["standings"],
            }
        if "disagreement" in res and res["disagreement"].get("items_compared", 0) > 0:
            brief["disagreement_overview"] = {
                "items_compared": res["disagreement"]["items_compared"],
                "consensus_findings": len(res["disagreement"].get("consensus_findings") or []),
                "outlier_findings": len(res["disagreement"].get("outlier_findings") or []),
            }
        if "disprover_report" in res:
            dr = res["disprover_report"]
            brief["disprover_overview"] = {
                "disprove_model": dr["disprove_model"],
                "checked": dr["checked"],
                "confirmed": dr["confirmed_count"],
                "refuted_fp": dr["refuted_count"],
                "uncertain": dr["uncertain_count"],
                "false_positive_rate": dr["false_positive_rate"],
            }
        if "baseline_comparison" in res:
            brief["baseline_comparison"] = res["baseline_comparison"]
        if "blackboard" in res:
            bb = res["blackboard"]
            brief["blackboard_overview"] = {
                "limit": bb.get("limit"),
                "blackboard_mode": bb.get("blackboard_mode"),
                "for_you_scorer": bb.get("for_you_scorer"),
                "for_you_drop_rate": bb.get("for_you_drop_rate"),
                "avg_inbox_items": bb.get("avg_inbox_items"),
                "consolidated_before": bb.get("consolidated_before"),
                "consolidated_after": bb.get("consolidated_after"),
                "entries": len(bb.get("entries") or []),
                "wave_history": bb.get("wave_history"),
            }
        if "history" in res:
            brief["history"] = res["history"]
        if args.out:
            brief["out_file"] = str(args.out)
        if getattr(args, "report_md", None):
            brief["report_md"] = str(args.report_md)
        print(json.dumps(brief, indent=2))
    return res


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    asyncio.run(_dispatch_async(args))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
