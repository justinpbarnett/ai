"""Core SwarmEngine: sharded-by-model-family 1-call prefix warmup, AIMD concurrency, tail hedging, and SQLite WAL resume."""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import json
import shlex
import statistics
import time
import uuid
from collections import defaultdict
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .models import ModelSpec, estimate_call_cost, estimate_tokens
from .parsing import coerce_array_to_schema_object, extract_json, validate_json_schema
from .traces import TraceStore
from .transport import AIMDLimiter, CallResult, SpendGuard, aiohttp, build_provider_request, execute_llm_call

CallFn = Callable[..., Awaitable[CallResult]]

_SHELL_OP_TOKENS = frozenset({"|", "||", "&", "&&", ";", ";;", "<", "<<", ">", ">>", "(", ")"})
_SHELL_BINARIES = frozenset({"sh", "bash", "zsh", "dash", "ksh", "fish"})
_HEDGE_POLL_S = 1.0
_HEDGE_MIN_WAIT_S = 12.0


def parse_safe_command_argv(
    raw_cmd: str,
    *,
    substitutions: dict[str, str] | None = None,
    cmd_name: str = "command",
) -> list[str]:
    """Parse a command string into argv tokens for shell=False, rejecting shell pipelines/operators."""
    stripped = raw_cmd.strip()
    if not stripped:
        raise ValueError(f"Empty {cmd_name}")
    lexer = shlex.shlex(stripped, posix=True, punctuation_chars=True)
    lexer.whitespace_split = True
    lexer.commenters = ""
    tokens = list(lexer)
    if not tokens:
        raise ValueError(f"Empty {cmd_name}")
    for tok in tokens:
        if tok in _SHELL_OP_TOKENS:
            raise ValueError(
                f"Unsupported shell operator {tok!r} in {cmd_name} (shell=False); "
                "pass a direct executable command or wrapper script without pipelines or redirection"
            )
    subs = substitutions or {}
    if Path(tokens[0]).name in _SHELL_BINARIES:
        for idx, tok in enumerate(tokens[1:], start=1):
            if tok.startswith("-") and not tok.startswith("--") and "c" in tok[1:]:
                script_tok = tokens[idx + 1] if idx + 1 < len(tokens) else ""
                if any(ph in script_tok for ph in subs):
                    raise ValueError(
                        f"Refusing to interpolate placeholder inside inline {tokens[0]} -c script; "
                        "pass placeholder as a separate positional argument instead"
                    )
                break
    if not subs:
        return tokens
    out: list[str] = []
    for tok in tokens:
        replaced = tok
        for ph, val in subs.items():
            replaced = replaced.replace(ph, val)
        out.append(replaced)
    return out


@dataclass
class AgentTask:
    """One unit of work executed by a single LLM call in a swarm wave."""

    item_key: str
    agent_id: str
    spec: ModelSpec
    system_prompt: str
    user_prompt: str
    shared_context: str = ""
    item_id: str = ""
    phase: str = "map"
    round_or_tick: int = 0
    max_tokens: int = 1024
    temperature: float = 0.2
    expect_json: bool = False
    json_schema: dict[str, Any] | None = None
    seed: int | None = None
    metadata: dict[str, Any] = field(default_factory=dict)

    def rendered_user_prompt(self) -> str:
        """Always place shared context FIRST and variable agent/item instructions LAST for KV prefix caching."""
        if self.shared_context and self.user_prompt:
            return f"{self.shared_context}\n\n{self.user_prompt}"
        return self.shared_context or self.user_prompt


@dataclass
class TaskOutcome:
    """Result of executing (or resuming) one AgentTask."""

    task: AgentTask
    status: str  # ok | error | parse_error | budget_exceeded
    raw_output: str = ""
    parsed: Any = None
    parse_ok: bool = True
    prompt_tokens: int = 0
    cached_tokens: int = 0
    completion_tokens: int = 0
    cost_usd: float = 0.0
    latency_ms: float = 0.0
    http_status: int = 0
    finish_reason: str = ""
    retries: int = 0
    routed_provider: str = ""
    error: str = ""
    resumed: bool = False


class SwarmEngine:
    """Reusable high-throughput async engine for single- and multi-provider LLM swarms."""

    def __init__(
        self,
        *,
        run_id: str | None = None,
        budget_usd: float = 0.25,
        concurrency: int = 40,
        timeout_s: float = 60.0,
        max_retries: int = 4,
        reasoning_effort: str = "none",
        warmup: bool = True,
        hedge_stragglers: bool = True,
        retry_on_truncation: bool = True,
        trace_db: str | Path | None = None,
        openrouter_provider: dict[str, Any] | None = None,
        openrouter_preset: str = "default",
        call_fn: CallFn | None = None,
    ) -> None:
        self.run_id = run_id or f"fanout-{uuid.uuid4().hex[:10]}"
        self.budget_usd = float(budget_usd)
        self.concurrency = max(1, int(concurrency))
        self.timeout_s = float(timeout_s)
        self.max_retries = max(0, int(max_retries))
        self.reasoning_effort = reasoning_effort
        self.warmup = warmup
        self.hedge_stragglers = hedge_stragglers
        self.retry_on_truncation = retry_on_truncation
        self.openrouter_provider = openrouter_provider
        self.openrouter_preset = openrouter_preset
        self.call_fn = call_fn
        self.guard = SpendGuard(budget_usd=self.budget_usd)
        self.store = TraceStore(trace_db) if trace_db else None
        self.shard_telemetry: dict[str, dict[str, Any]] = {}

    def close(self) -> None:
        if self.store:
            self.store.close()
            self.store = None

    def register_run(self, mode: str, config: dict[str, Any]) -> None:
        if self.store:
            self.store.register_run(self.run_id, mode, config)

    def update_summary(self, summary: dict[str, Any]) -> None:
        if self.store:
            self.store.update_run_summary(self.run_id, summary)

    def dry_run_estimate(self, tasks: list[AgentTask]) -> dict[str, Any]:
        """Accurately estimate tokens, projected prefix cache hits, and USD cost without API calls."""
        by_shard: dict[str, list[AgentTask]] = defaultdict(list)
        for t in tasks:
            by_shard[t.spec.canonical].append(t)

        per_model: dict[str, dict[str, Any]] = {}
        total_cost = 0.0
        total_prompt = 0
        total_cached = 0
        total_comp = 0

        for mkey, shard_tasks in by_shard.items():
            spec = shard_tasks[0].spec
            is_sys_one = spec.is_system_one
            if is_sys_one:
                validated_keys: set[tuple[str, str, str, int]] = set()
                for task in shard_tasks:
                    vkey = (task.system_prompt, task.shared_context, task.user_prompt, id(task.json_schema))
                    if vkey not in validated_keys:
                        validated_keys.add(vkey)
                        build_provider_request(
                            spec=spec,
                            api_key="",
                            system_prompt=task.system_prompt,
                            user_prompt=task.user_prompt,
                            shared_context=task.shared_context,
                            max_tokens=task.max_tokens,
                            temperature=task.temperature,
                            session_key="dry-run",
                            expect_json=task.expect_json,
                            json_schema=task.json_schema,
                        )
            # Detect shared prefix length across shard (system + common shared_context)
            sys_tokens = estimate_tokens(shard_tasks[0].system_prompt)
            ctx_tokens = estimate_tokens(shard_tasks[0].shared_context)
            prefix_tokens = sys_tokens + ctx_tokens
            # Cache eligibility requires >= 1,024 prefix tokens on providers with KV prefix caching
            cache_eligible = prefix_tokens >= 1024 and len(shard_tasks) > 1 and not is_sys_one
            shard_prompt = 0
            shard_cached = 0
            shard_comp = 0
            shard_cost = 0.0

            for idx, task in enumerate(shard_tasks):
                pt = estimate_tokens(task.system_prompt) + estimate_tokens(task.rendered_user_prompt()) + 24
                # System One classifiers emit zero-billed structured decisions; chat models ~55% of max_tokens
                ct_out = 0 if is_sys_one else max(32, int(task.max_tokens * 0.55))
                # First warmup call pays uncached; subsequent calls hit ~90% of shared prefix if eligible
                cached = int(prefix_tokens * 0.90) if (cache_eligible and idx > 0) else 0
                cost = estimate_call_cost(spec, pt, ct_out, cached_tokens=cached)
                shard_prompt += pt
                shard_cached += cached
                shard_comp += ct_out
                shard_cost += cost

            cache_warning: str | None = None
            if len(shard_tasks) > 1 and not is_sys_one and 750 <= prefix_tokens < 1250:
                cache_warning = (
                    f"Shared prefix (~{prefix_tokens} est tokens) is near the 1,024-token cross-tokenizer cache cliff; "
                    "aim for >=1,300 tokens for reliable multi-provider KV caching."
                )
            per_model[mkey] = {
                "calls": len(shard_tasks),
                "shared_prefix_tokens": prefix_tokens,
                "cache_eligible": cache_eligible,
                "cache_warning": cache_warning,
                "est_prompt_tokens": shard_prompt,
                "est_cached_tokens": shard_cached,
                "est_cache_hit_pct": round((100.0 * shard_cached / shard_prompt), 1) if shard_prompt else 0.0,
                "est_completion_tokens": shard_comp,
                "est_cost_usd": round(shard_cost, 6),
                "fallback_note": spec.fallback_note,
            }
            total_cost += shard_cost
            total_prompt += shard_prompt
            total_cached += shard_cached
            total_comp += shard_comp

        return {
            "dry_run": True,
            "run_id": self.run_id,
            "total_calls": len(tasks),
            "budget_usd": self.budget_usd,
            "within_budget": (self.budget_usd <= 0) or (total_cost <= self.budget_usd),
            "est_prompt_tokens": total_prompt,
            "est_cached_tokens": total_cached,
            "est_cache_hit_pct": round((100.0 * total_cached / total_prompt), 1) if total_prompt else 0.0,
            "est_completion_tokens": total_comp,
            "est_cost_usd": round(total_cost, 6),
            "by_model": per_model,
        }

    def _outcome_from_trace_row(self, task: AgentTask, row: dict[str, Any]) -> TaskOutcome:
        parsed = None
        if row.get("parsed_json"):
            try:
                parsed = json.loads(row["parsed_json"])
            except json.JSONDecodeError:
                parsed = None
        return TaskOutcome(
            task=task,
            status=str(row["status"]),
            raw_output=str(row.get("raw_output") or ""),
            parsed=parsed,
            parse_ok=bool(int(row.get("parse_ok", 1))),
            prompt_tokens=int(row.get("prompt_tokens", 0)),
            cached_tokens=int(row.get("cached_tokens", 0)),
            completion_tokens=int(row.get("completion_tokens", 0)),
            cost_usd=float(row.get("cost_usd", 0.0)),
            latency_ms=float(row.get("latency_ms", 0.0)),
            http_status=int(row.get("http_status", 200)),
            finish_reason=str(row.get("finish_reason") or ""),
            retries=int(row.get("retries", 0)),
            routed_provider=str(row.get("routed_provider") or ""),
            error=str(row.get("error") or ""),
            resumed=True,
        )

    def _evaluate_parse(self, task: AgentTask, res: CallResult) -> tuple[str, Any, bool, str]:
        parsed: Any = None
        parse_ok = True
        status = res.status
        error = res.error
        if res.status == "ok" and (task.expect_json or task.json_schema is not None or task.spec.is_system_one):
            if not res.raw_output.strip() and res.reasoning_content.strip():
                return (
                    "parse_error",
                    None,
                    False,
                    "Empty model output (completion budget exhausted in reasoning_content; use --reasoning none or raise --max-tokens)",
                )
            try:
                expect_t = (dict, list) if (task.json_schema and task.json_schema.get("type") == "object") else None
                parsed = extract_json(res.raw_output, expect_type=expect_t)
                if task.json_schema:
                    parsed = coerce_array_to_schema_object(parsed, task.json_schema)
                    schema_errs = validate_json_schema(parsed, task.json_schema)
                    if schema_errs:
                        parse_ok = False
                        status = "parse_error"
                        error = "; ".join(schema_errs[:3])
            except ValueError as exc:
                parse_ok = False
                status = "parse_error"
                error = str(exc)[:240]
        return status, parsed, parse_ok, error

    def _parse_and_record(self, task: AgentTask, res: CallResult) -> TaskOutcome:
        status, parsed, parse_ok, error = self._evaluate_parse(task, res)

        if self.store:
            self.store.record_trace(
                {
                    "run_id": self.run_id,
                    "item_key": task.item_key,
                    "phase": task.phase,
                    "round_or_tick": task.round_or_tick,
                    "agent_id": task.agent_id,
                    "item_id": task.item_id,
                    "provider": task.spec.provider,
                    "model": task.spec.model,
                    "model_family": task.spec.family,
                    "routed_provider": res.routed_provider,
                    "temperature": task.temperature,
                    "prompt_tokens": res.prompt_tokens,
                    "cached_tokens": res.cached_tokens,
                    "completion_tokens": res.completion_tokens,
                    "latency_ms": res.latency_ms,
                    "cost_usd": res.cost_usd,
                    "status": status,
                    "http_status": res.http_status,
                    "finish_reason": res.finish_reason,
                    "retries": res.retries,
                    "parse_ok": parse_ok,
                    "raw_output": res.raw_output,
                    "parsed_json": parsed if parse_ok else None,
                    "error": error,
                    "created_at": time.time(),
                }
            )

        return TaskOutcome(
            task=task,
            status=status,
            raw_output=res.raw_output,
            parsed=parsed if parse_ok else None,
            parse_ok=parse_ok,
            prompt_tokens=res.prompt_tokens,
            cached_tokens=res.cached_tokens,
            completion_tokens=res.completion_tokens,
            cost_usd=res.cost_usd,
            latency_ms=res.latency_ms,
            http_status=res.http_status,
            finish_reason=res.finish_reason,
            retries=res.retries,
            routed_provider=res.routed_provider,
            error=error,
            resumed=False,
        )

    async def run_batch(
        self,
        tasks: list[AgentTask],
        *,
        session_scope: str = "default",
    ) -> list[TaskOutcome]:
        """Execute a batch of AgentTasks sharded by model family with 1-call prefix warmup and WAL resume."""
        if not tasks:
            return []

        require_parse = any(t.expect_json or t.json_schema is not None or t.spec.is_system_one for t in tasks)
        completed_map: dict[str, dict[str, Any]] = {}
        if self.store:
            completed_map = self.store.get_completed(self.run_id, require_parse_ok=require_parse)

        outcomes: dict[str, TaskOutcome] = {}
        pending_by_shard: dict[str, list[AgentTask]] = defaultdict(list)

        for task in tasks:
            if task.item_key in completed_map:
                outcomes[task.item_key] = self._outcome_from_trace_row(task, completed_map[task.item_key])
            else:
                pending_by_shard[task.spec.canonical].append(task)

        if not pending_by_shard:
            return [outcomes[t.item_key] for t in tasks]

        caller = self.call_fn or execute_llm_call

        async def _execute_one(
            session: Any,
            limiter: AIMDLimiter,
            task: AgentTask,
            session_key: str,
            shard_strip_fields: set[str],
        ) -> CallResult:
            extra_kwargs: dict[str, Any] = {}
            call_user_prompt = task.rendered_user_prompt()
            if caller is execute_llm_call:
                extra_kwargs["openrouter_preset"] = self.openrouter_preset
                extra_kwargs["shared_context"] = task.shared_context
                extra_kwargs["shard_strip_fields"] = shard_strip_fields
                extra_kwargs["json_schema"] = task.json_schema
                call_user_prompt = task.user_prompt
            res = await caller(
                session=session,
                limiter=limiter,
                guard=self.guard,
                spec=task.spec,
                system_prompt=task.system_prompt,
                user_prompt=call_user_prompt,
                max_tokens=task.max_tokens,
                temperature=task.temperature,
                session_key=session_key,
                expect_json=task.expect_json or (task.json_schema is not None),
                reasoning_effort=self.reasoning_effort,
                seed=task.seed,
                timeout_s=self.timeout_s,
                max_retries=self.max_retries,
                openrouter_provider=self.openrouter_provider,
                **extra_kwargs,
            )
            # Auto-recover once when JSON output was truncated at max_tokens (finish_reason == 'length')
            if (
                self.retry_on_truncation
                and res.status == "ok"
                and (task.expect_json or task.json_schema is not None)
                and res.finish_reason.lower() == "length"
            ):
                st, _, parse_ok, _ = self._evaluate_parse(task, res)
                if not parse_ok and st == "parse_error":
                    empty_from_reasoning = (
                        task.spec.provider == "local"
                        and not res.raw_output.strip()
                        and (bool(res.reasoning_content.strip()) or self.reasoning_effort != "none")
                    )
                    retry_reasoning = "none" if empty_from_reasoning else self.reasoning_effort
                    expanded_tokens = min(4096, max(task.max_tokens + 256, int(task.max_tokens * 1.65)))
                    should_retry = expanded_tokens > task.max_tokens or (
                        empty_from_reasoning and self.reasoning_effort != "none"
                    )
                    if should_retry:
                        retry_tokens = max(task.max_tokens, expanded_tokens)
                        retry_res = await caller(
                            session=session,
                            limiter=limiter,
                            guard=self.guard,
                            spec=task.spec,
                            system_prompt=task.system_prompt,
                            user_prompt=call_user_prompt,
                            max_tokens=retry_tokens,
                            temperature=task.temperature,
                            session_key=session_key,
                            expect_json=True,
                            reasoning_effort=retry_reasoning,
                            seed=task.seed,
                            timeout_s=self.timeout_s,
                            max_retries=self.max_retries,
                            openrouter_provider=self.openrouter_provider,
                            **extra_kwargs,
                        )
                        if retry_res.status == "ok":
                            return CallResult(
                                status="ok",
                                raw_output=retry_res.raw_output,
                                reasoning_content=retry_res.reasoning_content or res.reasoning_content,
                                prompt_tokens=res.prompt_tokens + retry_res.prompt_tokens,
                                cached_tokens=res.cached_tokens + retry_res.cached_tokens,
                                completion_tokens=res.completion_tokens + retry_res.completion_tokens,
                                cost_usd=res.cost_usd + retry_res.cost_usd,
                                latency_ms=res.latency_ms + retry_res.latency_ms,
                                http_status=retry_res.http_status,
                                finish_reason=retry_res.finish_reason,
                                retries=res.retries + retry_res.retries + 1,
                                routed_provider=retry_res.routed_provider or res.routed_provider,
                            )
            return res

        async def _run_shard(session: Any, shard_key: str, shard_tasks: list[AgentTask]) -> None:
            shard_hash = hashlib.sha1(f"{self.run_id}:{session_scope}:{shard_key}".encode()).hexdigest()[:12]
            session_key = f"fo-{shard_hash}"
            max_c = min(self.concurrency, max(1, len(shard_tasks)))
            limiter = AIMDLimiter(
                initial=min(20, max_c),
                min_conc=min(2, max_c),
                max_conc=max_c,
            )
            shard_strip_fields: set[str] = set()
            latencies: list[float] = []
            hedges_fired = 0

            async def _dispatch_task(task: AgentTask) -> TaskOutcome:
                res = await _execute_one(session, limiter, task, session_key, shard_strip_fields)
                if res.status == "ok" and res.latency_ms > 0:
                    latencies.append(res.latency_ms)
                out = self._parse_and_record(task, res)
                outcomes[task.item_key] = out
                return out

            # 1-call prefix warmup before launching the wave for this model shard (skip on System One without KV prefix caching)
            rest = shard_tasks
            if self.warmup and len(shard_tasks) > 1 and not shard_tasks[0].spec.is_system_one:
                await _dispatch_task(shard_tasks[0])
                rest = shard_tasks[1:]

            if rest:
                queue: asyncio.Queue[AgentTask] = asyncio.Queue()
                for t in rest:
                    queue.put_nowait(t)

                in_flight_tasks: dict[str, tuple[AgentTask, asyncio.Task[CallResult], float]] = {}
                hedged_keys: set[str] = set()
                hedge_tasks: set[asyncio.Task[None]] = set()
                done_event = asyncio.Event()
                remaining = len(rest)

                async def _worker() -> None:
                    nonlocal remaining
                    while True:
                        try:
                            task = queue.get_nowait()
                        except asyncio.QueueEmpty:
                            return
                        coro_task = asyncio.create_task(
                            _execute_one(session, limiter, task, session_key, shard_strip_fields)
                        )
                        in_flight_tasks[task.item_key] = (task, coro_task, time.monotonic())
                        try:
                            res = await coro_task
                            if task.item_key not in outcomes:
                                if res.status == "ok" and res.latency_ms > 0:
                                    latencies.append(res.latency_ms)
                                outcomes[task.item_key] = self._parse_and_record(task, res)
                        except asyncio.CancelledError:
                            current = asyncio.current_task()
                            if current is not None and current.cancelling():
                                if not coro_task.done():
                                    coro_task.cancel()
                                    with contextlib.suppress(asyncio.CancelledError):
                                        await coro_task
                                raise
                        finally:
                            in_flight_tasks.pop(task.item_key, None)
                            remaining -= 1
                            if remaining <= 0:
                                done_event.set()
                            queue.task_done()

                async def _hedge_monitor() -> None:
                    nonlocal hedges_fired
                    while not done_event.is_set():
                        await asyncio.sleep(_HEDGE_POLL_S)
                        if not self.hedge_stragglers or len(shard_tasks) < 6:
                            continue
                        if not queue.empty() or len(in_flight_tasks) == 0 or len(in_flight_tasks) > 2:
                            continue
                        if len(latencies) < 4:
                            continue
                        med_s = statistics.median(latencies) / 1000.0
                        hedge_after = max(_HEDGE_MIN_WAIT_S, med_s * 2.5)
                        now = time.monotonic()
                        for ikey, (task, orig_fut, started_at) in list(in_flight_tasks.items()):
                            if ikey in hedged_keys or (now - started_at) < hedge_after:
                                continue
                            if self.guard.budget_usd > 0 and self.guard.remaining_usd() <= 0.002:
                                continue
                            hedged_keys.add(ikey)
                            hedges_fired += 1

                            async def _fire_hedge(t: AgentTask = task, orig: asyncio.Task[CallResult] = orig_fut) -> None:
                                h_res = await _execute_one(session, limiter, t, session_key, shard_strip_fields)
                                if h_res.status == "ok" and t.item_key not in outcomes:
                                    if h_res.latency_ms > 0:
                                        latencies.append(h_res.latency_ms)
                                    outcomes[t.item_key] = self._parse_and_record(t, h_res)
                                    if not orig.done():
                                        orig.cancel()

                            ht = asyncio.create_task(_fire_hedge())
                            hedge_tasks.add(ht)
                            ht.add_done_callback(hedge_tasks.discard)

                n_workers = min(max_c, len(rest))
                workers = [asyncio.create_task(_worker()) for _ in range(n_workers)]
                monitor = asyncio.create_task(_hedge_monitor()) if self.hedge_stragglers else None
                try:
                    await asyncio.gather(*workers)
                finally:
                    done_event.set()
                    if monitor:
                        monitor.cancel()
                        with contextlib.suppress(asyncio.CancelledError):
                            await monitor
                    for ht in list(hedge_tasks):
                        if not ht.done():
                            ht.cancel()
                    if hedge_tasks:
                        await asyncio.gather(*list(hedge_tasks), return_exceptions=True)
                    for w in workers:
                        if not w.done():
                            w.cancel()
                    if workers:
                        await asyncio.gather(*workers, return_exceptions=True)
                    pending_coros = [orig_fut for _, (_, orig_fut, _) in list(in_flight_tasks.items())]
                    for orig_fut in pending_coros:
                        if not orig_fut.done():
                            orig_fut.cancel()
                    if pending_coros:
                        await asyncio.gather(*pending_coros, return_exceptions=True)

            self.shard_telemetry[f"{session_scope}:{shard_key}"] = {
                "calls": len(shard_tasks),
                "peak_concurrency": limiter.peak_in_flight,
                "final_limit": limiter.limit,
                "throttle_events": limiter.throttle_events,
                "hedges_fired": hedges_fired,
            }

        async def _run_shards_safely(session: Any) -> None:
            shard_futs = [
                asyncio.create_task(_run_shard(session, skey, stasks))
                for skey, stasks in pending_by_shard.items()
            ]
            try:
                await asyncio.gather(*shard_futs)
            except BaseException:
                for sf in shard_futs:
                    if not sf.done():
                        sf.cancel()
                await asyncio.gather(*shard_futs, return_exceptions=True)
                raise

        if self.call_fn is None and aiohttp is not None:
            connector = aiohttp.TCPConnector(
                limit=max(64, self.concurrency * len(pending_by_shard) + 16),
                limit_per_host=max(64, self.concurrency + 16),
                ttl_dns_cache=300,
            )
            async with aiohttp.ClientSession(connector=connector) as session:
                await _run_shards_safely(session)
        else:
            await _run_shards_safely(None)

        return [outcomes[t.item_key] for t in tasks]
