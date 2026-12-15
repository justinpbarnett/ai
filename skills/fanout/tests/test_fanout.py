"""Unit tests for fanout skill engine, CLI, modes, trace-audit, and OPSEC hygiene."""

from __future__ import annotations

import asyncio
import json
import re
import sys
from pathlib import Path
from typing import Any

import pytest

SKILL_DIR = Path(__file__).resolve().parent.parent
SCRIPTS_DIR = SKILL_DIR / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

from fanout_engine import (  # noqa: E402
    AgentTask,
    AIMDLimiter,
    BlackboardEntry,
    CallResult,
    ModelSpec,
    SpendGuard,
    SwarmEngine,
    TraceStore,
    allocate_weighted_models,
    analyze_disagreement,
    apply_mutation_patch,
    audit_traces,
    build_wind_down_cue,
    check_quote_grounding,
    compute_judge_normalized_scores,
    consolidate_blackboard_entries,
    dedupe_blackboard_entries,
    extract_json,
    extract_mentions,
    format_audit_report,
    format_blackboard_block,
    html_to_clean_text,
    load_panel_presets,
    parse_model_panel,
    parse_model_spec,
    pick_cross_family_model,
    resolve_panel_preset,
    route_for_you_inboxes,
    run_best_of_n,
    run_evolve,
    run_map,
    run_research,
    run_sim,
    validate_json_schema,
)
from fanout_engine.transport import (  # noqa: E402
    build_provider_request,
    parse_provider_response,
)

# ---------------------------------------------------------------------------
# 1. ModelSpec, weighting, fallback, and OpenRouter tag preservation
# ---------------------------------------------------------------------------


def test_parse_model_spec_weights_and_openrouter_tags() -> None:
    env = {"OPENROUTER_API_KEY": "or-test"}
    s1 = parse_model_spec("openrouter/google/gemini-2.5-flash-lite:25", env=env)
    assert s1.provider == "openrouter"
    assert s1.model == "google/gemini-2.5-flash-lite"
    assert s1.weight == 25.0
    assert s1.family == "google"

    # Preserve :tee tag when no numeric weight follows, and parse trailing weight after :tee
    s2 = parse_model_spec("qwen/qwen4-35b-a3b:tee", env=env)
    assert s2.provider == "openrouter"
    assert s2.model == "qwen/qwen4-35b-a3b:tee"
    assert s2.weight == 1.0

    s3 = parse_model_spec("qwen/qwen4-35b-a3b:tee:40", env=env)
    assert s3.model == "qwen/qwen4-35b-a3b:tee"
    assert s3.weight == 40.0

    # Local custom URL syntax
    s4 = parse_model_spec("local:http://localhost:8080/v1|my-local-model:10", env={})
    assert s4.provider == "local"
    assert s4.model == "my-local-model"
    assert s4.endpoint_url() == "http://localhost:8080/v1/chat/completions"
    assert s4.weight == 10.0


def test_deepseek_default_and_openrouter_fallback() -> None:
    # Direct DeepSeek when DEEPSEEK_API_KEY present
    panel_direct = parse_model_panel(None, env={"DEEPSEEK_API_KEY": "ds-key", "OPENROUTER_API_KEY": "or-key"})
    assert panel_direct[0].provider == "deepseek"
    assert panel_direct[0].model == "deepseek-chat"

    # Auto-fallback when only OPENROUTER_API_KEY present
    panel_fb = parse_model_panel(None, env={"OPENROUTER_API_KEY": "or-key"})
    assert panel_fb[0].provider == "openrouter"
    assert panel_fb[0].model.startswith("deepseek/")
    assert panel_fb[0].fallback_note

    # Explicit deepseek:deepseek-chat falls back cleanly to openrouter:deepseek/deepseek-chat
    explicit_fb = parse_model_spec("deepseek:deepseek-chat", env={"OPENROUTER_API_KEY": "or-key"})
    assert explicit_fb.provider == "openrouter"
    assert explicit_fb.model == "deepseek/deepseek-chat"
    assert explicit_fb.fallback_note


def test_openrouter_deepseek_flash_1214_routing_and_pricing(tmp_path: Path) -> None:
    from fanout_engine.models import estimate_call_cost, get_pricing, resolve_default_model
    from fanout_engine.transport import resolve_openrouter_provider

    env = {"OPENROUTER_API_KEY": "or-test"}
    slug = "deepseek/deepseek-v4.1-flash-1214"
    default = resolve_default_model(env)
    assert (default.provider, default.model) == ("openrouter", slug)
    for name in ("diverse-3", "diverse-4", "cheap-fast"):
        panel, _ = resolve_panel_preset(name, env=env, presets_path=tmp_path / "panels.json")
        assert any(m.provider == "openrouter" and m.model == slug for m in panel)

    used = parse_model_panel("anthropic/claude-haiku-5.5,google/gemini-2.5-flash-lite", env=env)
    assert pick_cross_family_model(used, env=env).model == slug

    spec = ModelSpec("openrouter", slug)
    assert resolve_openrouter_provider(spec, preset="speed_fp8") == {
        "quantizations": ["fp8"],
        "max_price": {"prompt": 0.15, "completion": 0.60},
        "allow_fallbacks": True,
    }
    assert get_pricing(spec) == (0.15, 0.60, 0.003)
    assert get_pricing(ModelSpec("openrouter", f"{slug}:batch")) == (0.05, 0.20, 0.002)

    historical = ModelSpec("openrouter", "deepseek/deepseek-v4.1-flash-1017")
    assert get_pricing(historical) == (0.02, 0.20, 0.001)
    cost = estimate_call_cost(historical, prompt_tokens=10_000, completion_tokens=500, cached_tokens=2_000)
    assert cost == pytest.approx(0.000262)


def test_allocate_weighted_models_grouped_not_round_robin() -> None:
    panel = [
        ModelSpec("openrouter", "deepseek/deepseek-v4.1-flash-1214", weight=50),
        ModelSpec("openrouter", "qwen/qwen3.7-flash", weight=25),
        ModelSpec("openrouter", "google/gemini-2.5-flash-lite", weight=25),
    ]
    alloc = allocate_weighted_models(panel, 12)
    assert len(alloc) == 12
    assert [m.model for m in alloc[:6]] == ["deepseek/deepseek-v4.1-flash-1214"] * 6
    assert [m.model for m in alloc[6:9]] == ["qwen/qwen3.7-flash"] * 3
    assert [m.model for m in alloc[9:12]] == ["google/gemini-2.5-flash-lite"] * 3


# ---------------------------------------------------------------------------
# 2. JSON extraction & schema validation
# ---------------------------------------------------------------------------


def test_extract_json_outer_fence_think_and_balanced_braces() -> None:
    assert extract_json('{"a": 1}') == {"a": 1}
    assert extract_json('```json\n{"a": 2}\n```') == {"a": 2}
    assert extract_json('<think>let me check {bad}</think>\n```json\n{"score": 8.5, "ok": true}\n```') == {
        "score": 8.5,
        "ok": True,
    }
    prose = 'Here is my finding (note: ignore {x} placeholder):\n{"verdict": "fail", "msg": "brace } inside string"}'
    assert extract_json(prose, expect_type=dict) == {"verdict": "fail", "msg": "brace } inside string"}

    with pytest.raises(ValueError):
        extract_json("no json here at all")

    # Regression (v2): stray regex backslashes (\s, \d, \w) inside JSON strings are repaired cleanly
    regex_json = r'{"verdict": "buggy", "mechanism": "Regex (?<=\s)--(?=\s) and \d+ matches hyphens"}'
    parsed_rx = extract_json(regex_json, expect_type=dict)
    assert parsed_rx["verdict"] == "buggy"
    assert r"\s" in parsed_rx["mechanism"]

    # Regression (v2): truncated root JSON object must NOT silently return a nested child dict!
    truncated = '{"verdict": "buggy", "score": 6.5, "findings": [{"location": "f", "title": "t"}, {"location": "g"'
    with pytest.raises(ValueError, match="Truncated JSON"):
        extract_json(truncated, expect_type=dict)

    # Regression (v3): unescaped double quotes inside inline backtick code spans (e.g. `metric["kind"]`)
    gemini_bad = (
        '{"verdict": "buggy", "score": 7.5, "findings": ['
        '{"mechanism": "Returns `{"ok": False, "fails": ["empty"]}` and mutates `metric["kind"]`."}]}'
    )
    parsed_g = extract_json(gemini_bad, expect_type=dict)
    assert parsed_g["verdict"] == "buggy"
    assert 'metric["kind"]' in parsed_g["findings"][0]["mechanism"]


def test_validate_json_schema() -> None:
    schema = {
        "type": "object",
        "required": ["action", "score"],
        "properties": {
            "action": {"type": "string", "enum": ["harvest", "raid"]},
            "score": {"type": "number", "minimum": 0, "maximum": 10},
        },
    }
    assert validate_json_schema({"action": "harvest", "score": 7.5}, schema) == []
    errs = validate_json_schema({"action": "fly", "score": 15}, schema)
    assert len(errs) == 2
    assert validate_json_schema({"action": "harvest"}, schema)


# ---------------------------------------------------------------------------
# 3. AIMD limiter, SpendGuard circuit breaker, and provider payload formatting
# ---------------------------------------------------------------------------


def test_aimd_limiter_scales_up_and_cuts_on_throttle() -> None:
    async def _run() -> None:
        lim = AIMDLimiter(initial=8, min_conc=2, max_conc=20, cooldown_s=0.0)
        for _ in range(5):
            await lim.acquire()
            await lim.release(throttle=False, ok=True)
        assert lim.limit > 8
        prev = lim.limit
        await lim.acquire()
        await lim.release(throttle=True, ok=False)
        assert lim.limit < prev
        assert lim.throttle_events == 1

    asyncio.run(_run())


def test_spend_guard_atomic_circuit_breaker() -> None:
    async def _run() -> None:
        guard = SpendGuard(budget_usd=0.05)
        assert await guard.try_reserve(0.03) is True
        assert await guard.try_reserve(0.03) is False  # would exceed 0.05
        assert guard.budget_blocked == 1
        await guard.commit(0.03, 0.02, prompt_tokens=100, completion_tokens=20, cached_tokens=80)
        assert guard.spent_usd == pytest.approx(0.02)
        assert guard.reserved_usd == pytest.approx(0.0)
        assert await guard.try_reserve(0.025) is True

    asyncio.run(_run())


def test_provider_payload_adapters() -> None:
    or_spec = ModelSpec("openrouter", "deepseek/deepseek-v4.1-flash-1214")
    url, hdrs, payload = build_provider_request(
        spec=or_spec,
        api_key="k",
        system_prompt="sys",
        user_prompt="usr",
        max_tokens=256,
        temperature=0.3,
        session_key="fo-123",
        expect_json=True,
    )
    assert "openrouter.ai" in url
    assert payload["session_id"] == "fo-123"
    assert payload["prompt_cache_key"] == "fo-123"
    assert payload["reasoning"] == {"effort": "none"}
    assert payload["response_format"] == {"type": "json_object"}

    anth_spec = ModelSpec("anthropic", "claude-haiku-4-5")
    a_url, a_hdrs, a_payload = build_provider_request(
        spec=anth_spec,
        api_key="ak",
        system_prompt="rules",
        user_prompt="hi",
        max_tokens=128,
        temperature=0.2,
        session_key="fo-123",
    )
    assert "anthropic.com" in a_url
    assert a_hdrs["x-api-key"] == "ak"
    assert a_payload["system"][0]["cache_control"] == {"type": "ephemeral"}

    content, pt, ct, out_t, cost, routed, finish = parse_provider_response(
        anth_spec,
        {
            "content": [{"type": "text", "text": "ok"}],
            "stop_reason": "end_turn",
            "usage": {"input_tokens": 100, "cache_read_input_tokens": 900, "output_tokens": 50},
        },
    )
    assert content == "ok"
    assert pt == 1000
    assert ct == 900
    assert out_t == 50
    assert routed == "anthropic"
    assert finish == "end_turn"
    assert cost > 0

    # OpenRouter Anthropic/Google cache_control multipart injection when system prompt >= 950 est tokens
    or_anth = ModelSpec("openrouter", "anthropic/claude-haiku-5.5")
    _, _, or_a_payload = build_provider_request(
        spec=or_anth,
        api_key="k",
        system_prompt="R" * 4000,
        user_prompt="hi",
        max_tokens=200,
        temperature=0.1,
        session_key="fo-cache",
    )
    assert isinstance(or_a_payload["messages"][0]["content"], list)
    assert or_a_payload["messages"][0]["content"][0]["cache_control"] == {"type": "ephemeral"}


# ---------------------------------------------------------------------------
# 4. Sharded 1-call prefix warmup, SQLite WAL resume, and all 4 modes
# ---------------------------------------------------------------------------


def test_sharded_warmup_and_sqlite_wal_resume(tmp_path: Path) -> None:
    db = tmp_path / "resume.db"
    call_log: list[tuple[str, str, int]] = []
    in_flight_per_model: dict[str, int] = {}
    warmup_seen_parallel: dict[str, bool] = {}

    async def mock_call(
        *,
        spec: ModelSpec,
        user_prompt: str,
        session_key: str,
        **_: Any,
    ) -> CallResult:
        m = spec.canonical
        cur = in_flight_per_model.get(m, 0) + 1
        in_flight_per_model[m] = cur
        call_idx = sum(1 for x in call_log if x[0] == m)
        if call_idx == 0 and cur > 1:
            warmup_seen_parallel[m] = True
        call_log.append((m, session_key, call_idx))
        await asyncio.sleep(0.01)
        in_flight_per_model[m] -= 1
        return CallResult(
            status="ok",
            raw_output=json.dumps({"verdict": "ok", "score": 8}),
            prompt_tokens=1500,
            cached_tokens=0 if call_idx == 0 else 1200,
            completion_tokens=40,
            cost_usd=0.0005,
            latency_ms=15.0,
            http_status=200,
            routed_provider="MockProv",
        )

    models = [
        ModelSpec("openrouter", "deepseek/deepseek-v4.1-flash-1214"),
        ModelSpec("openrouter", "qwen/qwen3.7-flash"),
    ]
    items = [{"id": f"f{i}.py", "content": f"code_{i}"} for i in range(4)]

    async def _run() -> None:
        eng1 = SwarmEngine(run_id="run-resume-1", budget_usd=1.0, concurrency=8, trace_db=db, call_fn=mock_call)
        try:
            res1 = await run_map(
                eng1,
                models=models,
                prompt="Audit",
                shared_context="S" * 4500,
                items=items,
                all_models_per_item=True,
                expect_json=True,
            )
            assert res1["summary"]["ok"] == 8
            assert res1["summary"]["resumed"] == 0
            assert not warmup_seen_parallel
            # Confirm distinct shards got distinct sticky session keys
            keys_by_model = {m: {sk for mm, sk, _ in call_log if mm == m} for m, _, _ in call_log}
            assert all(len(v) == 1 for v in keys_by_model.values())
            assert len({next(iter(v)) for v in keys_by_model.values()}) == 2
        finally:
            eng1.close()

        # Resume on same DB + run_id: zero new API calls!
        prev_count = len(call_log)
        eng2 = SwarmEngine(run_id="run-resume-1", budget_usd=1.0, concurrency=8, trace_db=db, call_fn=mock_call)
        try:
            res2 = await run_map(
                eng2,
                models=models,
                prompt="Audit",
                shared_context="S" * 4500,
                items=items,
                all_models_per_item=True,
                expect_json=True,
            )
            assert len(call_log) == prev_count
            assert res2["summary"]["resumed"] == 8
        finally:
            eng2.close()

    asyncio.run(_run())

    audit = audit_traces(db, run_id="run-resume-1")
    assert audit["total_calls"] == 8
    assert audit["overall"]["cache_hit_pct"] == pytest.approx(60.0)
    md = format_audit_report(audit)
    assert "Trace Audit" in md
    assert "MockProv" in md


def test_dry_run_makes_zero_calls() -> None:
    called = False

    async def boom(**_: Any) -> CallResult:
        nonlocal called
        called = True
        raise AssertionError("Should never be called in dry_run")

    eng = SwarmEngine(budget_usd=0.05, call_fn=boom)
    res = asyncio.run(
        run_map(
            eng,
            models=[ModelSpec("openrouter", "deepseek/deepseek-v4.1-flash-1214")],
            prompt="Audit",
            system_prompt="R" * 4500,
            items=[{"id": "a", "content": "x"}, {"id": "b", "content": "y"}],
            dry_run=True,
        )
    )
    assert not called
    assert res["dry_run"] is True
    assert res["total_calls"] == 2
    assert res["est_cost_usd"] > 0
    assert res["est_cache_hit_pct"] > 0


def test_best_of_n_evolve_and_sim_modes(tmp_path: Path) -> None:
    async def mock_multi(*, spec: ModelSpec, user_prompt: str, expect_json: bool, **_: Any) -> CallResult:
        if "ANONYMOUS CANDIDATE" in user_prompt:
            # Give deterministic scores based on content
            sc = 9.0 if "qwen" in user_prompt.lower() else 7.2
            out = json.dumps({"score": sc, "verdict": "strong", "strengths": ["clear"], "weaknesses": []})
        elif "SHARD COMMONS" in user_prompt or "PRIVATE BRIEFING" in user_prompt:
            out = json.dumps({"action": "harvest", "target": "Gamma", "rationale": "high yield", "private_note": "check beta"})
        elif expect_json:
            out = json.dumps({"score": 8.0, "feedback": "make shorter"})
        else:
            out = f"Candidate solution from {spec.family}: length={len(user_prompt)}"
        return CallResult(
            status="ok",
            raw_output=out,
            prompt_tokens=600,
            cached_tokens=400,
            completion_tokens=60,
            cost_usd=0.0002,
            latency_ms=10.0,
            http_status=200,
        )

    models = [
        ModelSpec("openrouter", "deepseek/deepseek-v4.1-flash-1214"),
        ModelSpec("openrouter", "qwen/qwen3.7-flash"),
    ]
    judge = ModelSpec("openrouter", "google/gemini-2.5-flash-lite")

    async def _run() -> None:
        # 1. best-of-n
        e_bon = SwarmEngine(budget_usd=0.5, trace_db=tmp_path / "bon.db", call_fn=mock_multi)
        try:
            r_bon = await run_best_of_n(
                e_bon,
                models=models,
                judge_model=judge,
                prompt="Design a lock-free ring buffer",
                agents=6,
                synthesize=True,
            )
            assert r_bon["summary"]["cross_family_judge"] is True
            assert len(r_bon["ranked_candidates"]) == 6
            assert r_bon["winner"]["score"] == 9.0
            assert r_bon["synthesis"] is not None
        finally:
            e_bon.close()

        # 2. evolve with deterministic shell eval_cmd
        e_evo = SwarmEngine(budget_usd=0.5, trace_db=tmp_path / "evo.db", call_fn=mock_multi)
        try:
            r_evo = await run_evolve(
                e_evo,
                models=models,
                prompt="Write a short token",
                rounds=2,
                pop_size=4,
                top_k=2,
                eval_cmd='python3 -c "import sys; s=sys.stdin.read(); print(len(s)/10.0)"',
            )
            assert r_evo["rounds_completed"] == 2
            assert r_evo["best"]["score"] > 0
        finally:
            e_evo.close()

        # 3. sim with real faction_sim.py example resolver
        e_sim = SwarmEngine(budget_usd=0.5, trace_db=tmp_path / "sim.db", call_fn=mock_multi)
        try:
            r_sim = await run_sim(
                e_sim,
                models=models,
                resolver=str(SKILL_DIR / "examples" / "faction_sim.py") + ":resolve_tick",
                agents=6,
                ticks=3,
            )
            assert r_sim["summary"]["ticks_completed"] == 3
            assert len(r_sim["ticks"]) == 3
            assert "deepseek" in r_sim["final_world"]["faction_scores"]
            assert "qwen" in r_sim["final_world"]["faction_scores"]
        finally:
            e_sim.close()

    asyncio.run(_run())


def test_disagreement_and_outlier_analyzer() -> None:
    records = [
        {
            "item_id": "auth.py",
            "agent_id": "a1",
            "model": "openrouter:deepseek/deepseek-v4.1-flash-1214",
            "model_family": "deepseek",
            "parsed": {
                "verdict": "fail",
                "score": 4.0,
                "findings": [
                    {"line": "42", "severity": "high", "title": "SQL injection in query builder"},
                    {"line": "88", "severity": "medium", "title": "Race condition in token refresh"},
                ],
            },
        },
        {
            "item_id": "auth.py",
            "agent_id": "a2",
            "model": "openrouter:qwen/qwen3.7-flash",
            "model_family": "qwen",
            "parsed": {
                "verdict": "pass",
                "score": 8.0,
                "findings": [
                    {"line": "42", "severity": "high", "title": "SQL injection in query builder"},
                ],
            },
        },
    ]
    dis = analyze_disagreement(records)
    assert dis["items_compared"] == 1
    assert dis["categorical"]["verdict"]["split_items"] == 1
    assert dis["numeric"]["score"]["high_variance_items"] == 1
    assert len(dis["consensus_findings"]) == 1
    assert len(dis["outlier_findings"]) == 1
    assert dis["outlier_findings"][0]["model_family"] == "deepseek"


def test_fuzzy_finding_clustering_merges_reworded_same_symbol_bugs() -> None:
    """Regression (v2): differently worded bugs at the same function/symbol cluster into consensus."""
    records = [
        {
            "item_id": "calibrate.py",
            "agent_id": "a1",
            "model": "openrouter:deepseek/deepseek-v4.1-flash-1214",
            "model_family": "deepseek",
            "parsed": {
                "findings": [
                    {
                        "location": "stratified_train_holdout_split",
                        "category": "LOGIC_OR_BOUNDARY_BUG",
                        "title": "Non-0.6 split branch can leave holdout empty",
                    }
                ]
            },
        },
        {
            "item_id": "calibrate.py",
            "agent_id": "a2",
            "model": "openrouter:qwen/qwen3.7-flash",
            "model_family": "qwen",
            "parsed": {
                "findings": [
                    {
                        "location": "calibrate.stratified_train_holdout_split (line 112)",
                        "category": "LOGIC_OR_BOUNDARY_BUG",
                        "title": "Holdout split becomes empty when train_ratio differs from 0.6",
                    }
                ]
            },
        },
    ]
    dis = analyze_disagreement(records)
    assert len(dis["consensus_findings"]) == 1
    assert set(dis["consensus_findings"][0]["families"]) == {"deepseek", "qwen"}
    assert len(dis["outlier_findings"]) == 0


def test_length_truncation_auto_retry_and_accurate_parse_rate_audit(tmp_path: Path) -> None:
    """Regression (v2): finish_reason='length' triggers expanded max_tokens retry, and trace-audit counts parse_errors in Parse% denominator."""
    seen_max_tokens: list[int] = []

    async def mock_trunc(*, max_tokens: int, user_prompt: str, **_: Any) -> CallResult:
        seen_max_tokens.append(max_tokens)
        if "always_bad" in user_prompt:
            return CallResult(
                status="ok",
                raw_output='{"partial": true',
                prompt_tokens=100,
                completion_tokens=max_tokens,
                cost_usd=0.0001,
                latency_ms=10.0,
                http_status=200,
                finish_reason="length",
            )
        if max_tokens <= 200:
            return CallResult(
                status="ok",
                raw_output='{"score": 8.0, "verdict": "str',
                prompt_tokens=100,
                completion_tokens=200,
                cost_usd=0.0001,
                latency_ms=10.0,
                http_status=200,
                finish_reason="length",
            )
        return CallResult(
            status="ok",
            raw_output='{"score": 8.0, "verdict": "strong"}',
            prompt_tokens=100,
            completion_tokens=120,
            cost_usd=0.0001,
            latency_ms=12.0,
            http_status=200,
            finish_reason="stop",
        )

    db = tmp_path / "trunc.db"
    eng = SwarmEngine(budget_usd=1.0, trace_db=db, call_fn=mock_trunc, warmup=False)
    try:
        res = asyncio.run(
            run_map(
                eng,
                models=[ModelSpec("openrouter", "deepseek/deepseek-v4.1-flash-1214")],
                prompt="grade",
                items=[{"id": "recovers", "content": "ok"}, {"id": "always_bad", "content": "always_bad"}],
                max_tokens=200,
                expect_json=True,
                json_schema={"type": "object", "required": ["score", "verdict"]},
            )
        )
    finally:
        eng.close()

    assert res["summary"]["ok"] == 1
    assert res["summary"]["parse_error"] == 1
    assert any(mt > 200 for mt in seen_max_tokens)

    audit = audit_traces(db)
    # Parse% MUST be 50.0% (1 ok / 2 http-completed), NEVER 100.0%!
    assert audit["overall"]["parse_ok_rate"] == pytest.approx(0.5)
    assert audit["overall"]["truncated_calls"] == 1


def test_openrouter_404_provider_filter_strip_and_multi_judge_bon(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Regression (v3): HTTP 404 'No endpoints found with quantization' strips provider & caches per shard; multi-judge tracks disagreement."""
    from fanout_engine import transport as tr

    calls_payloads: list[dict[str, Any]] = []

    async def fake_post(session: Any, url: str, payload: dict[str, Any], headers: dict[str, str], timeout_s: float = 60.0) -> tuple[int, str, dict[str, str]]:
        calls_payloads.append(payload)
        if "provider" in payload:
            return 404, '{"error":{"message":"No endpoints found for the request with quantization: fp8"}}', {}
        return (
            200,
            json.dumps(
                {
                    "provider": "Alibaba",
                    "choices": [{"finish_reason": "stop", "message": {"content": "ok"}}],
                    "usage": {"prompt_tokens": 50, "completion_tokens": 10, "cost": 0.0001},
                }
            ),
            {},
        )

    monkeypatch.setattr(tr, "_http_post_json", fake_post)
    shard_strips: set[str] = set()
    lim = AIMDLimiter(initial=4, min_conc=1, max_conc=4)
    guard = SpendGuard(budget_usd=0.5)
    spec = ModelSpec("openrouter", "qwen/qwen3.7-flash")

    async def _run_strip() -> None:
        r1 = await tr.execute_llm_call(
            session=None,
            limiter=lim,
            guard=guard,
            spec=spec,
            system_prompt="sys",
            user_prompt="u1",
            max_tokens=50,
            temperature=0.2,
            session_key="s",
            openrouter_provider={"quantizations": ["fp8"]},
            shard_strip_fields=shard_strips,
            api_key_override="k",
        )
        assert r1.status == "ok"
        assert "provider" in shard_strips
        # Second call in same shard should NOT send provider at all (0 retries!)
        r2 = await tr.execute_llm_call(
            session=None,
            limiter=lim,
            guard=guard,
            spec=spec,
            system_prompt="sys",
            user_prompt="u2",
            max_tokens=50,
            temperature=0.2,
            session_key="s",
            openrouter_provider={"quantizations": ["fp8"]},
            shard_strip_fields=shard_strips,
            api_key_override="k",
        )
        assert r2.status == "ok"
        assert r2.retries == 0

    asyncio.run(_run_strip())
    assert len(calls_payloads) == 3  # 1st failed 404, 1st retry ok, 2nd call ok first try
    assert "provider" not in calls_payloads[-1]

    # Multi-judge best-of-n tracks inter-judge disagreement
    async def mock_dual_judge(*, spec: ModelSpec, user_prompt: str, **_: Any) -> CallResult:
        if "ANONYMOUS CANDIDATE" in user_prompt:
            sc = 8.5 if spec.family == "anthropic" else 6.0
            out = json.dumps({"score": sc, "verdict": "strong" if sc > 7 else "solid"})
        else:
            out = "Candidate architecture"
        return CallResult(status="ok", raw_output=out, prompt_tokens=100, completion_tokens=30, cost_usd=0.0001, latency_ms=5.0, http_status=200)

    e_dj = SwarmEngine(budget_usd=0.5, trace_db=tmp_path / "dj.db", call_fn=mock_dual_judge, warmup=False)
    try:
        r_dj = asyncio.run(
            run_best_of_n(
                e_dj,
                models=[ModelSpec("openrouter", "deepseek/deepseek-v4.1-flash-1214")],
                judge_model=ModelSpec("openrouter", "anthropic/claude-haiku-5.5"),
                judge_models=[
                    ModelSpec("openrouter", "anthropic/claude-haiku-5.5"),
                    ModelSpec("openrouter", "google/gemini-2.5-flash-lite"),
                ],
                prompt="Design X",
                agents=3,
            )
        )
        assert r_dj["summary"]["cross_family_judge"] is True
        assert len(r_dj["judge_models"]) == 2
        assert r_dj["judge_disagreement"]["items_compared"] == 3
        assert r_dj["winner"]["score"] == pytest.approx(7.25)
    finally:
        e_dj.close()


def test_panel_presets_overrides_and_cross_family_picker(tmp_path: Path) -> None:
    user_presets = tmp_path / "presets.json"
    user_presets.write_text(
        json.dumps(
            {
                "custom-mix": {"models": "deepseek/deepseek-v4.1-flash-1214:60,qwen/qwen3.7-flash:40", "judge": "google/gemini-2.5-flash-lite"},
                "cheap-fast": "qwen/qwen3.7-flash",
            }
        ),
        encoding="utf-8",
    )
    all_p = load_panel_presets(presets_path=user_presets)
    assert {"deepseek", "diverse-3", "diverse-4", "cheap-fast", "local-hybrid", "custom-mix"} <= set(all_p.keys())

    env = {"OPENROUTER_API_KEY": "or-k"}
    mods, j = resolve_panel_preset("diverse-3", env=env, presets_path=user_presets)
    assert len(mods) == 3
    assert j is not None and j.family == "anthropic"

    c_mods, c_j = resolve_panel_preset("custom-mix", env=env, presets_path=user_presets)
    assert [m.weight for m in c_mods] == [60.0, 40.0]
    assert c_j is not None and c_j.family == "google"

    # Cross-family picker avoids families already in generators
    picked = pick_cross_family_model(mods, preferred="auto", env=env)
    assert picked.family not in {m.family for m in mods}


def test_map_stage2_cross_family_disprover(tmp_path: Path) -> None:
    async def mock_map_disprove(*, spec: ModelSpec, user_prompt: str, **_: Any) -> CallResult:
        if "STAGE-1 FINDING" in user_prompt:
            verdict = "confirmed" if "SQL injection" in user_prompt else "refuted"
            out = json.dumps({"verdict": verdict, "revised_severity": "high" if verdict == "confirmed" else "none", "evidence": "verified"})
        else:
            out = json.dumps(
                {
                    "verdict": "buggy",
                    "score": 5.0,
                    "findings": [
                        {"location": "query", "severity": "high", "category": "INJECTION", "title": "SQL injection in query"},
                        {"location": "noop", "severity": "low", "category": "LOGIC", "title": "False alarm on guarded path"},
                    ],
                }
            )
        return CallResult(status="ok", raw_output=out, prompt_tokens=300, completion_tokens=50, cost_usd=0.0001, latency_ms=10.0, http_status=200)

    eng = SwarmEngine(budget_usd=0.5, trace_db=tmp_path / "map_disp.db", call_fn=mock_map_disprove, warmup=False)
    try:
        res = asyncio.run(
            run_map(
                eng,
                models=[
                    ModelSpec("openrouter", "deepseek/deepseek-v4.1-flash-1214"),
                    ModelSpec("openrouter", "qwen/qwen3.7-flash"),
                ],
                prompt="Audit",
                items=[{"id": "db.py", "content": "def query(x): return f'SELECT {x}'"}],
                all_models_per_item=True,
                disprove_model=ModelSpec("openrouter", "anthropic/claude-haiku-5.5"),
                expect_json=True,
            )
        )
    finally:
        eng.close()

    dr = res["disprover_report"]
    assert dr["cross_family"] is True
    assert dr["confirmed_count"] == 1
    assert dr["refuted_count"] == 1
    assert dr["false_positive_rate"] == pytest.approx(0.5)


def test_judge_normalization_and_order_swapped_pairwise_finals(tmp_path: Path) -> None:
    # Judge 1 is strict (2-5), Judge 2 is lenient (6-9); normalization must rank C2 > C1 > C3 cleanly
    norm = compute_judge_normalized_scores(
        {
            "strict": {"C1": 3.5, "C2": 5.0, "C3": 2.0},
            "lenient": {"C1": 7.5, "C2": 9.0, "C3": 6.0},
        },
        ["C1", "C2", "C3"],
    )
    assert norm["C2"]["borda_score"] == 10.0
    assert norm["C1"]["borda_score"] == 5.0
    assert norm["C3"]["borda_score"] == 0.0
    assert norm["C2"]["z_score"] > norm["C1"]["z_score"] > norm["C3"]["z_score"]

    # Order-swapped pairwise finals: judge always picks "A" on one pair (position bias -> tie!)
    # and consistently picks "SUPERIOR" candidate regardless of A/B order on another pair.
    async def mock_bon_pw(*, spec: ModelSpec, user_prompt: str, **_: Any) -> CallResult:
        if "=== CANDIDATE A ===" in user_prompt:
            part_a, part_b = user_prompt.split("=== CANDIDATE B ===", 1)
            if "SUPERIOR" in part_a:
                w = "A"
            elif "SUPERIOR" in part_b:
                w = "B"
            else:
                # Biased judge always prefers position A -> swapping flips -> recorded as tie!
                w = "A"
            out = json.dumps({"winner": w, "margin": "narrow", "reason": "test"})
        elif "ANONYMOUS CANDIDATE" in user_prompt:
            sc = 8.0 if "SUPERIOR" in user_prompt else 7.0
            if spec.family == "google":
                sc += 1.5  # lenient judge offset
            out = json.dumps({"score": sc, "verdict": "strong"})
        else:
            out = "SUPERIOR solution" if spec.family == "qwen" else "Standard solution"
        return CallResult(status="ok", raw_output=out, prompt_tokens=150, completion_tokens=40, cost_usd=0.0001, latency_ms=5.0, http_status=200)

    eng = SwarmEngine(budget_usd=0.5, trace_db=tmp_path / "bon_pw.db", call_fn=mock_bon_pw, warmup=False)
    try:
        res = asyncio.run(
            run_best_of_n(
                eng,
                models=[
                    ModelSpec("openrouter", "deepseek/deepseek-v4.1-flash-1214"),
                    ModelSpec("openrouter", "qwen/qwen3.7-flash"),
                ],
                judge_model=ModelSpec("openrouter", "anthropic/claude-haiku-5.5"),
                judge_models=[
                    ModelSpec("openrouter", "anthropic/claude-haiku-5.5"),
                    ModelSpec("openrouter", "google/gemini-2.5-flash-lite"),
                ],
                prompt="Design rate limiter",
                agents=4,
                pairwise_top_k=3,
            )
        )
    finally:
        eng.close()

    pw = res["pairwise_finals"]
    assert res["summary"]["judges_normalized"] is True
    assert pw["top_k"] == 3
    assert pw["position_bias_flips"] >= 1
    assert pw["position_bias_rate"] > 0
    assert "SUPERIOR" in res["winner"]["output"]


def test_evolve_safe_eval_handoff_and_diff_mutation_mode(tmp_path: Path) -> None:
    """Permanent guard: quotes, backticks, $(), and newlines never break eval_cmd; diff patches apply cleanly."""
    from fanout_engine.modes import _run_eval_cmd

    pwn_marker = tmp_path / "should_not_exist"
    nasty_candidate = f"def f():\n    x = \"double\" + 'single' + `backtick` + $(touch {pwn_marker})\n    return x\n"
    checker = tmp_path / "check.py"
    checker.write_text(
        "import json, os, sys\n"
        "from_stdin = sys.stdin.read()\n"
        "from_env = open(os.environ['FANOUT_CANDIDATE_FILE'], encoding='utf-8').read()\n"
        "from_arg = open(sys.argv[1], encoding='utf-8').read()\n"
        "ok = (from_stdin == from_env == from_arg) and ('$(touch' in from_env) and ('`backtick`' in from_env)\n"
        "print(json.dumps({'score': 9.5 if ok else 0.0, 'feedback': 'exact match' if ok else 'mismatch'}))\n",
        encoding="utf-8",
    )
    score, fb = _run_eval_cmd(f"python3 {checker} {{candidate_file}}", nasty_candidate)
    assert score == pytest.approx(9.5)
    assert fb == "exact match"
    assert not pwn_marker.exists()

    # Patch applier: SEARCH/REPLACE + unified diff + fallback
    parent = "def calc(x):\n    return x + 1\n"
    sr_patch = "<<<<<<< SEARCH\n    return x + 1\n=======\n    return x * 2\n>>>>>>> REPLACE"
    patched, ok_sr = apply_mutation_patch(parent, sr_patch)
    assert ok_sr is True
    assert "return x * 2" in patched

    udiff = "--- a/x.py\n+++ b/x.py\n@@ -1,2 +1,2 @@\n def calc(x):\n-    return x + 1\n+    return x * 3\n"
    patched_u, ok_u = apply_mutation_patch(parent, udiff)
    assert ok_u is True
    assert "return x * 3" in patched_u

    # Regression (v4.1): fenced parent patches cleanly, and truncated SEARCH marker never corrupts parent!
    fenced_parent = "```python\ndef calc(x):\n    return x + 1\n```"
    patched_f, ok_f = apply_mutation_patch(fenced_parent, sr_patch)
    assert ok_f is True
    assert "return x * 2" in patched_f
    trunc_patch = "<<<<<<< SEARCH\ndef calc(x):\n    return x + 1\n=======\ndef calc(x):"
    safe_out, ok_t = apply_mutation_patch(fenced_parent, trunc_patch)
    assert ok_t is False
    assert "<<<<<<< SEARCH" not in safe_out
    assert "return x + 1" in safe_out

    # End-to-end run_evolve in diff mutation mode
    async def mock_evo_diff(*, user_prompt: str, **_: Any) -> CallResult:
        if "SEARCH/REPLACE" in user_prompt:
            out = "<<<<<<< SEARCH\nVAL = 1\n=======\nVAL = 10\n>>>>>>> REPLACE"
        else:
            out = "VAL = 1\n"
        return CallResult(status="ok", raw_output=out, prompt_tokens=80, completion_tokens=20, cost_usd=0.0001, latency_ms=5.0, http_status=200)

    val_eval = tmp_path / "val_eval.py"
    val_eval.write_text(
        "import json, os\nns={}\nexec(open(os.environ['FANOUT_CANDIDATE_FILE']).read(), ns)\nprint(json.dumps({'score': float(ns.get('VAL', 0)), 'feedback': 'raise VAL'}))\n",
        encoding="utf-8",
    )
    eng = SwarmEngine(budget_usd=0.5, trace_db=tmp_path / "evo_diff.db", call_fn=mock_evo_diff, warmup=False)
    try:
        res = asyncio.run(
            run_evolve(
                eng,
                models=[ModelSpec("openrouter", "deepseek/deepseek-v4.1-flash-1214")],
                prompt="Optimize VAL",
                rounds=2,
                pop_size=2,
                top_k=1,
                mutation_mode="diff",
                eval_cmd=f"python3 {val_eval}",
            )
        )
    finally:
        eng.close()

    assert res["mutation_mode"] == "diff"
    assert res["history"][0]["global_best"] == pytest.approx(1.0)
    assert res["history"][1]["patches_applied"] == 2
    assert res["best"]["score"] == pytest.approx(10.0)


def test_research_mode_html_citation_quarantine_and_cross_family_audit(tmp_path: Path) -> None:
    # Regression (v4.1): <svg><title> icon tooltips must NEVER pollute the HTML document <title>
    title, clean = html_to_clean_text(
        "<html><head><title>Spec Doc</title><style>body{}</style></head>"
        "<body><nav>menu<svg><title>Toggle theme</title></svg></nav>"
        "<main><h1>Intro</h1><p>Latency is 4.3 ms p50.</p></main></body></html>"
    )
    assert title == "Spec Doc"
    assert "Latency is 4.3 ms p50." in clean
    assert "menu" not in clean
    assert "Toggle theme" not in title

    assert check_quote_grounding("Latency is 4.3 ms p50 on FP8.", ["Measured latency is 4.3 ms p50 on FP8 endpoints."]) is True
    assert check_quote_grounding("Completely fabricated quote not in text.", ["Real source text here."]) is False

    corpus = tmp_path / "docs"
    corpus.mkdir()
    (corpus / "s1.md").write_text("# Engine Bench\nBenchmark shows 67.1% prefix cache hit rate and 4.34s p50 latency on FP8.\n", encoding="utf-8")
    (corpus / "s2.md").write_text("# Concurrency Notes\nAIMD reduces concurrency by 0.75x on HTTP 429 and ignores transient 5xx errors.\n", encoding="utf-8")

    async def mock_research(*, spec: ModelSpec, user_prompt: str, **_: Any) -> CallResult:
        if "CLAIM TO AUDIT" in user_prompt:
            verdict = "supported" if "67.1%" in user_prompt or "0.75x" in user_prompt else "contradicted"
            out = json.dumps({"verdict": verdict, "confidence": "high", "evidence": "Matches excerpt.", "contradiction_note": ""})
        else:
            out = json.dumps(
                {
                    "claims": [
                        {
                            "claim": "Prefix caching achieved 67.1% hit rate and 4.34s p50 latency on FP8",
                            "category": "metric",
                            "source_ids": ["S1"],
                            "verbatim_quote": "Benchmark shows 67.1% prefix cache hit rate and 4.34s p50 latency on FP8.",
                            # Regression (v4.1): list-typed numbers_dates (as Qwen emits) must pass schema & normalize
                            "numbers_dates": ["67.1%", "4.34s"] if spec.family == "qwen" else "67.1%, 4.34s",
                            "confidence": "high",
                        },
                        {
                            "claim": "Hallucinated claim citing nonexistent source S99",
                            "category": "fact",
                            "source_ids": ["S99"],
                            "verbatim_quote": "nonexistent",
                            "numbers_dates": "",
                            "confidence": "low",
                        },
                    ],
                    "evidence_gaps": ["No 10,000-agent memory profile provided"],
                }
            )
        return CallResult(status="ok", raw_output=out, prompt_tokens=400, completion_tokens=80, cost_usd=0.0001, latency_ms=8.0, http_status=200)

    rep_md = tmp_path / "report.md"
    eng = SwarmEngine(budget_usd=0.5, trace_db=tmp_path / "res.db", call_fn=mock_research, warmup=False)
    try:
        res = asyncio.run(
            run_research(
                eng,
                models=[
                    ModelSpec("openrouter", "deepseek/deepseek-v4.1-flash-1214"),
                    ModelSpec("openrouter", "qwen/qwen3.7-flash"),
                ],
                query="How fast is FP8 prefix caching?",
                corpus_dir=corpus,
                audit_model=ModelSpec("openrouter", "anthropic/claude-haiku-5.5"),
                report_md=rep_md,
            )
        )
    finally:
        eng.close()

    assert res["summary"]["sources_indexed"] == 2
    assert res["summary"]["claims_quarantined"] == 2  # both models' S99 claims programmatically quarantined!
    assert res["summary"]["cross_family_audit"] is True
    assert len(res["audited_claims"]) == 1
    assert res["audited_claims"][0]["audit_verdict"] == "supported"
    assert res["audited_claims"][0]["quote_grounded"] is True
    assert res["audited_claims"][0]["is_consensus"] is True
    md_body = rep_md.read_text(encoding="utf-8")
    assert "Verified Consensus Findings" in md_body
    assert "Evidence Gaps" in md_body
    assert "`[S1]`" in md_body


def test_single_dimension_scorers_and_observer_ratchet(tmp_path: Path) -> None:
    """Verify all curated single-dimension scorer templates, shared schema, and observer ratchet gating."""
    import importlib.util

    scorers_dir = SKILL_DIR / "examples" / "scorers"
    schema_path = scorers_dir / "scorer_schema.json"
    schema = json.loads(schema_path.read_text(encoding="utf-8"))
    assert schema["required"][:2] == ["verdict", "score"]

    for name in ("redundant_tests.md", "efficiency.md", "procedure_compliance.md"):
        rubric_text = (scorers_dir / name).read_text(encoding="utf-8")
        assert len(rubric_text) >= 2800, f"{name} should be rich enough for reliable KV prefix caching"
        assert "STRICT JSON OUTPUT CONTRACT" in rubric_text
        assert "EXPLICIT EXEMPTIONS" in rubric_text

    sample_out = json.dumps(
        {
            "verdict": "warn",
            "score": 7.5,
            "dimension": "redundant_tests",
            "rationale": "Most tests pin real contracts, but test_const_copy only restates a static literal.",
            "exemptions_respected": ["test_budget_cap: COLLABORATOR_INVARIANT"],
            "findings": [
                {
                    "location": "test_const_copy",
                    "severity": "medium",
                    "category": "RESTATED_LITERAL",
                    "title": "Asserts static timeout literal without exercising consumer",
                    "mechanism": "Checks DEFAULT_TIMEOUT == 30 directly without invoking timeout logic.",
                    "fix": "Assert timeout propagation into client call instead.",
                }
            ],
        }
    )
    parsed = extract_json(sample_out, expect_type=dict)
    assert validate_json_schema(parsed, schema) == []

    # Load observer_ratchet.py and verify it excludes refuted FPs and enforces --gate-cmd
    ratchet_path = SKILL_DIR / "examples" / "observer_ratchet.py"
    spec = importlib.util.spec_from_file_location("observer_ratchet", ratchet_path)
    assert spec is not None and spec.loader is not None
    ratchet = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(ratchet)

    score_payload = {
        "results": [{"item_id": "tests/test_a.py", "model_family": "deepseek", "parsed": parsed}],
        "disprover_report": {
            "confirmed_count": 1,
            "refuted_count": 2,
            "uncertain_count": 1,
            "confirmed_findings": [
                {
                    "item_id": "tests/test_a.py",
                    "location": "test_const_copy",
                    "summary": "[medium] (test_const_copy) Asserts static literal",
                    "revised_severity": "medium",
                    "stage1_kind": "consensus",
                    "families": ["deepseek", "qwen"],
                    "disprover_verdict": "confirmed",
                    "disprover_evidence": "Confirmed: test only checks DEFAULT_TIMEOUT == 30.",
                }
            ],
            "refuted_false_positives": [
                {
                    "item_id": "tests/test_a.py",
                    "location": "test_budget_cap",
                    "summary": "False positive on collaborator invariant",
                    "revised_severity": "none",
                    "disprover_verdict": "refuted",
                }
            ],
            "uncertain_findings": [],
        },
    }

    # Passing hard gate -> status 'ready', 1 confirmed proposal, 2 refuted FPs excluded
    gate_ok = ratchet.run_hard_gate("python3 -c 'import sys; sys.exit(0)'")
    rep_ok = ratchet.build_ratchet_proposals([score_payload], gate_result=gate_ok)
    assert rep_ok["ratchet_status"] == "ready"
    assert len(rep_ok["proposals"]) == 1
    assert rep_ok["proposals"][0]["location"] == "test_const_copy"
    assert rep_ok["refuted_false_positives_excluded"] == 2
    md = ratchet.render_ratchet_markdown(rep_ok)
    assert "test_const_copy" in md
    assert "test_budget_cap" not in md

    # Failing hard gate -> status 'blocked_by_hard_gate'
    gate_fail = ratchet.run_hard_gate("python3 -c 'import sys; sys.exit(1)'")
    rep_fail = ratchet.build_ratchet_proposals([score_payload], gate_result=gate_fail)
    assert rep_fail["ratchet_status"] == "blocked_by_hard_gate"

    # Missing disprover_report must raise so unverified findings never enter the ratchet
    with pytest.raises(ValueError, match="disprover_report"):
        ratchet.build_ratchet_proposals([{"results": []}])


def test_best_of_n_baseline_check_and_two_brain_tax_warning(tmp_path: Path) -> None:
    """v4.2: Beat-one-agent baseline check measures raw_lift, swarm_lift_per_dollar, and two_brain_tax_warning."""
    models = [
        ModelSpec("openrouter", "deepseek/deepseek-v4.1-flash-1214"),
        ModelSpec("openrouter", "qwen/qwen3.7-flash"),
    ]
    judge = ModelSpec("openrouter", "google/gemini-2.5-flash-lite")
    strong_base = ModelSpec("openrouter", "anthropic/claude-haiku-5.5")

    async def mock_lift(*, spec: ModelSpec, user_prompt: str, **_: Any) -> CallResult:
        if "ANONYMOUS CANDIDATE" in user_prompt:
            sc = 9.2 if "SWARM_WINNER" in user_prompt else (6.5 if "BASE_SOL" in user_prompt else 7.0)
            out = json.dumps({"score": sc, "verdict": "strong", "strengths": ["ok"], "weaknesses": []})
        elif spec.family == "anthropic":
            out = "BASE_SOL baseline answer"
        elif spec.family == "qwen":
            out = "SWARM_WINNER diverse answer"
        else:
            out = "NORMAL_SOL answer"
        return CallResult(status="ok", raw_output=out, prompt_tokens=200, completion_tokens=50, cost_usd=0.001, http_status=200)

    async def mock_tax(*, spec: ModelSpec, user_prompt: str, **_: Any) -> CallResult:
        if "ANONYMOUS CANDIDATE" in user_prompt:
            sc = 9.5 if "STRONG_BASE" in user_prompt else 7.0
            out = json.dumps({"score": sc, "verdict": "strong", "strengths": ["ok"], "weaknesses": []})
        elif spec.family == "anthropic":
            out = "STRONG_BASE unbeatable single call"
        else:
            out = "WEAKER_SWARM candidate"
        return CallResult(status="ok", raw_output=out, prompt_tokens=200, completion_tokens=50, cost_usd=0.001, http_status=200)

    async def _run() -> None:
        e1 = SwarmEngine(budget_usd=0.5, trace_db=tmp_path / "b1.db", call_fn=mock_lift, warmup=False)
        try:
            r1 = await run_best_of_n(
                e1,
                models=models,
                judge_model=judge,
                baseline_model=strong_base,
                prompt="Solve X",
                agents=4,
            )
            bc1 = r1["baseline_comparison"]
            assert len(r1["ranked_candidates"]) == 4  # dedicated baseline kept separate from N swarm candidates
            assert bc1["baseline_score"] == pytest.approx(6.5)
            assert bc1["swarm_winner_score"] == pytest.approx(9.2)
            assert bc1["raw_lift"] == pytest.approx(2.7)
            assert bc1["swarm_lift_per_dollar"] > 0
            assert bc1["beat_baseline"] is True
            assert bc1["two_brain_tax_warning"] is False
        finally:
            e1.close()

        e2 = SwarmEngine(budget_usd=0.5, trace_db=tmp_path / "b2.db", call_fn=mock_tax, warmup=False)
        try:
            r2 = await run_best_of_n(
                e2,
                models=models,
                judge_model=judge,
                baseline_model=strong_base,
                prompt="Solve X",
                agents=4,
            )
            bc2 = r2["baseline_comparison"]
            assert bc2["raw_lift"] < 0
            assert bc2["beat_baseline"] is False
            assert bc2["two_brain_tax_warning"] is True
            assert r2["summary"]["two_brain_tax_warning"] is True
        finally:
            e2.close()

    asyncio.run(_run())


def test_evolve_isolated_islands_migration_and_plateau_flush_and_fork(tmp_path: Path) -> None:
    """v4.2: Isolated islands assign distinct families, migrate every M rounds, and flush-and-fork cross-family on plateau."""
    models = [
        ModelSpec("openrouter", "deepseek/deepseek-v4.1-flash-1214"),
        ModelSpec("openrouter", "qwen/qwen3.7-flash"),
        ModelSpec("openrouter", "google/gemini-2.5-flash-lite"),
    ]
    seen_calls: list[dict[str, Any]] = []

    async def mock_evo(*, spec: ModelSpec, system_prompt: str, user_prompt: str, **_: Any) -> CallResult:
        seen_calls.append({"family": spec.family, "model": spec.canonical, "sys": system_prompt, "user": user_prompt})
        if "PLATEAU FLUSH-AND-FORK" in user_prompt:
            # Cross-family fork breaks the plateau!
            out = f"FORK_BREAKTHROUGH_{spec.family}_99"
        else:
            # Stagnate at fixed score 5.0 across rounds 0, 1, 2 to trigger plateau flush on round 3
            out = f"STALLED_{spec.family}"
        return CallResult(status="ok", raw_output=out, prompt_tokens=200, completion_tokens=40, cost_usd=0.0005, http_status=200)

    eval_cmd = (
        'python3 -c "import sys; s=sys.stdin.read(); '
        'print(9.5 if \'FORK_BREAKTHROUGH\' in s else (5.0 if \'deepseek\' in s else 4.0))"'
    )

    eng = SwarmEngine(budget_usd=0.5, trace_db=tmp_path / "islands.db", call_fn=mock_evo, warmup=False)
    try:
        res = asyncio.run(
            run_evolve(
                eng,
                models=models,
                prompt="Optimize kernel",
                rounds=5,
                pop_size=6,
                top_k=3,
                islands=3,
                migrate_every=2,
                plateau_rounds=2,
                plateau_eps=0.05,
                eval_cmd=eval_cmd,
            )
        )
    finally:
        eng.close()

    assert res["islands"] == 3
    assert len(res["island_elites"]) == 3
    hist = res["history"]
    assert len(hist) == 5
    # Migration runs on round 2 (r > 0 and r % 2 == 0)
    assert hist[2]["migration_occurred"] is True
    assert len(hist[2]["migrations"]) >= 1
    # Plateau flush-and-fork triggers on intermediate round 3 (not colliding with final wind-down round 4!)
    assert hist[3]["plateau_flush_triggered"] is True
    assert hist[3]["fork_model"] is not None
    assert "deepseek" not in hist[3]["fork_model"]  # switched away from stalled deepseek elite!
    assert hist[3]["wind_down_cue_applied"] is False
    assert hist[4]["wind_down_cue_applied"] is True
    assert hist[4]["plateau_flush_triggered"] is False
    assert res["best"]["score"] == pytest.approx(9.5)
    assert res["summary"]["plateau_flushes"] == 1
    assert res["baseline_comparison"]["beat_baseline"] is True
    assert res["baseline_comparison"]["raw_lift"] == pytest.approx(4.5)
    # Verify wind-down cue never mutated system_prompt (KV-cache safety)
    assert all("[WIND-DOWN" not in c["sys"] for c in seen_calls)
    assert any("[WIND-DOWN" in c["user"] for c in seen_calls)


def test_map_auto_injects_json_schema_into_system_prompt(tmp_path: Path) -> None:
    """Regression (v4.2.1): run_map with --schema auto-injects REQUIRED JSON SCHEMA into cached system_prompt."""
    seen_sys: list[str] = []

    async def mock_schema(*, system_prompt: str, **_: Any) -> CallResult:
        seen_sys.append(system_prompt)
        return CallResult(
            status="ok",
            raw_output=json.dumps({"verdict": "clean", "findings": []}),
            prompt_tokens=200,
            completion_tokens=20,
            cost_usd=0.0001,
            http_status=200,
        )

    schema = {
        "type": "object",
        "required": ["verdict", "findings"],
        "properties": {"verdict": {"type": "string", "enum": ["clean", "buggy"]}, "findings": {"type": "array"}},
    }
    eng = SwarmEngine(budget_usd=0.2, trace_db=tmp_path / "schema_inj.db", call_fn=mock_schema, warmup=False)
    try:
        res = asyncio.run(
            run_map(
                eng,
                models=[ModelSpec("openrouter", "deepseek/deepseek-v4.1-flash-1214")],
                prompt="Audit file",
                system_prompt="Be strict.",
                items=[{"id": "x.py", "content": "x = 1"}],
                expect_json=True,
                json_schema=schema,
            )
        )
    finally:
        eng.close()

    assert res["summary"]["ok"] == 1
    assert seen_sys and "REQUIRED JSON SCHEMA" in seen_sys[0]
    assert '"enum":["clean","buggy"]' in seen_sys[0]


def test_map_multi_wave_capped_blackboard_dedup_and_prefix_safety(tmp_path: Path) -> None:
    """v4.2: Multi-wave map persists capped fuzzy-deduped blackboard in SQLite WAL and injects strictly in user suffix."""
    db = tmp_path / "bb.db"
    seen_prompts: list[dict[str, Any]] = []
    shared_ctx = "STATIC_PREFIX_" * 100

    async def mock_map(*, spec: ModelSpec, system_prompt: str, user_prompt: str, **_: Any) -> CallResult:
        seen_prompts.append({"sys": system_prompt, "user": user_prompt, "model": spec.canonical})
        if "SHARED BLACKBOARD" not in user_prompt:
            # Wave 0 emits 4 findings (exceeding cap=2 so blackboard caps at 2)
            out = json.dumps(
                {
                    "findings": [
                        {"location": "parse_cfg", "title": "Divide by zero on empty weights"},
                        {"location": "load_file", "title": "Unhandled FileNotFoundError on missing path"},
                        {"location": "run_loop", "title": "Unbounded retry loop on 503"},
                        {"location": "close_db", "title": "SQLite connection leak on error"},
                    ]
                }
            )
        else:
            # Wave 1 repeats 1 reworded duplicate + discovers 1 genuinely novel bug
            out = json.dumps(
                {
                    "findings": [
                        {"location": "parse_cfg (line 42)", "title": "Empty weights cause zero division crash"},
                        {"location": "verify_sig", "title": "Timing side-channel in token comparison"},
                    ]
                }
            )
        return CallResult(status="ok", raw_output=out, prompt_tokens=400, cached_tokens=300, completion_tokens=80, cost_usd=0.0002, http_status=200)

    eng = SwarmEngine(run_id="run-bb", budget_usd=0.5, trace_db=db, call_fn=mock_map, warmup=False)
    try:
        res = asyncio.run(
            run_map(
                eng,
                models=[ModelSpec("openrouter", "deepseek/deepseek-v4.1-flash-1214")],
                prompt="Audit file for bugs",
                system_prompt="SYS_STATIC",
                shared_context=shared_ctx,
                items=[{"id": "app.py", "content": "def f(): pass"}],
                waves=2,
                blackboard_limit=2,
                expect_json=True,
            )
        )
    finally:
        eng.close()

    bb = res["blackboard"]
    assert bb["limit"] == 2
    assert len(bb["entries"]) == 2  # strictly capped at limit=2 per item!
    wh = bb["wave_history"]
    assert len(wh) == 2
    assert wh[0]["novel_findings"] == 4
    assert wh[1]["duplicate_findings"] == 1  # fuzzy dedup caught reworded parse_cfg duplicate
    assert wh[1]["novel_findings"] == 1
    assert wh[1]["novelty_rate"] == pytest.approx(0.5)

    # Verify SQLite WAL persisted blackboard rows
    with TraceStore(db) as store:
        persisted = store.fetch_blackboard("run-bb", limit=10)
        assert len(persisted) == 2

    # Verify Wave 1 received blackboard in variable user_prompt AFTER shared_ctx, NEVER in system_prompt
    w1_call = seen_prompts[1]
    assert "SHARED BLACKBOARD" not in w1_call["sys"]
    assert w1_call["user"].startswith(shared_ctx)
    assert "SHARED BLACKBOARD" in w1_call["user"]

    # Direct helper check
    novel, n_cnt, d_cnt = dedupe_blackboard_entries(
        [{"item_id": "a.py", "location": "foo", "summary": "foo zero division error"}],
        [{"item_id": "a.py", "parsed": {"findings": [{"location": "foo", "title": "zero division crash in foo"}]}}],
        limit=4,
    )
    assert novel == [] and n_cnt == 0 and d_cnt == 1
    assert "ALREADY FOUND" in format_blackboard_block([{"item_id": "a.py", "summary": "bug 1"}], limit=2)


def test_sim_wind_down_cue_preserves_shared_prefix_and_triggers_on_budget_or_final_tick(tmp_path: Path) -> None:
    """v4.2: Append-only 90% wind-down cue fires on final tick or >=85% budget without mutating system or shared prefix."""
    assert build_wind_down_cue(step=0, total_steps=4, spent_usd=0.01, budget_usd=0.20, label="tick") == ""
    assert "final tick 4/4" in build_wind_down_cue(step=3, total_steps=4, spent_usd=0.01, budget_usd=0.20, label="tick")
    assert "budget 90% used" in build_wind_down_cue(step=1, total_steps=6, spent_usd=0.18, budget_usd=0.20, label="tick")

    captured: list[dict[str, Any]] = []

    async def mock_sim(*, system_prompt: str, user_prompt: str, **_: Any) -> CallResult:
        captured.append({"sys": system_prompt, "user": user_prompt})
        return CallResult(
            status="ok",
            raw_output=json.dumps({"action": "harvest", "target": "Alpha", "rationale": "converge final yield"}),
            prompt_tokens=500,
            cached_tokens=400,
            completion_tokens=40,
            cost_usd=0.0002,
            http_status=200,
        )

    def resolve_tick(world: dict[str, Any], actions: dict[str, Any], tick: int) -> tuple[dict[str, Any], dict[str, Any]]:
        world["tick"] = tick + 1
        return world, {"tick": tick, "actions": len(actions)}

    def build_view(world: dict[str, Any], agent: dict[str, Any], tick: int) -> tuple[str, str]:
        return ("STATIC_WORLD_RULES_SHARED", f"Agent {agent['agent_id']} tick {tick}")

    eng = SwarmEngine(budget_usd=0.5, trace_db=tmp_path / "sim_wd.db", call_fn=mock_sim, warmup=False)
    try:
        res = asyncio.run(
            run_sim(
                eng,
                models=[ModelSpec("openrouter", "deepseek/deepseek-v4.1-flash-1214")],
                resolver={"resolve_tick": resolve_tick, "build_agent_view": build_view},
                agents=2,
                ticks=3,
                blackboard_limit=4,
                wind_down_cue=True,
            )
        )
    finally:
        eng.close()

    assert res["summary"]["wind_down_ticks"] == [2]
    assert res["ticks"][0]["wind_down_cue_applied"] is False
    assert res["ticks"][2]["wind_down_cue_applied"] is True
    # Every call keeps exact byte-identical system_prompt and leading shared prefix (KV cache preserved!)
    assert len({c["sys"] for c in captured}) == 1
    assert all("[WIND-DOWN" not in c["sys"] for c in captured)
    assert all(c["user"].startswith("STATIC_WORLD_RULES_SHARED\n\n") for c in captured)
    # Final tick calls (indices 4, 5) carry [WIND-DOWN strictly in the trailing variable suffix
    assert all("[WIND-DOWN" not in c["user"] for c in captured[:4])
    assert all(c["user"].rstrip().endswith("do not start unfinished multi-step plans.]") for c in captured[4:])


def test_schema_scalar_first_guard_and_proof_receipt() -> None:
    """Mechanized Poteto guards: warn when complex fields precede scalars, and emit deterministic proof_receipt."""
    from fanout_engine.parsing import check_schema_scalar_first
    import fanout as fanout_cli

    good_schema = {
        "type": "object",
        "properties": {
            "verdict": {"type": "string"},
            "score": {"type": "number"},
            "evidence": {"type": "array"},
        },
    }
    bad_schema = {
        "type": "object",
        "properties": {
            "evidence": {"type": "array"},
            "verdict": {"type": "string"},
        },
    }
    assert check_schema_scalar_first(good_schema) == []
    warns = check_schema_scalar_first(bad_schema)
    assert len(warns) == 1 and "verdict" in warns[0]

    rec = fanout_cli.build_proof_receipt(
        {
            "mode": "map",
            "run_id": "r1",
            "summary": {"calls_total": 6, "parse_ok_rate": 1.0, "cache_hit_pct": 85.0, "spend_usd": 0.01},
            "disprover_report": {"confirmed_count": 2, "refuted_count": 3},
        },
        trace_db="tmp/t.db",
    )
    assert rec["schema_version"] == "fanout.proof.v1"
    assert rec["disprover_confirmed"] == 2 and rec["disprover_refuted"] == 3
    assert len(rec["result_sha256"]) == 64


def test_trace_audit_v43_regressions_scalar_order_array_coerce_and_404_failfast(tmp_path: Path) -> None:
    """Trace-driven v4.3 guards: preserve scalar-first schema key order, coerce bare arrays, fail-fast on retired 404."""
    from fanout_engine.parsing import coerce_array_to_schema_object

    # 1. Auto-injected REQUIRED JSON SCHEMA must NOT alphabetically reorder 'findings' before 'verdict'
    scalar_first_schema = {
        "type": "object",
        "required": ["verdict", "score", "findings"],
        "properties": {
            "verdict": {"type": "string", "enum": ["pass", "fail"]},
            "score": {"type": "number"},
            "findings": {"type": "array", "items": {"type": "string"}},
        },
    }
    seen_sys: list[str] = []

    async def mock_map(*, system_prompt: str, **_: Any) -> CallResult:
        seen_sys.append(system_prompt)
        return CallResult(
            status="ok",
            raw_output=json.dumps({"verdict": "pass", "score": 9.5, "findings": []}),
            prompt_tokens=100,
            completion_tokens=20,
            cost_usd=0.0001,
            http_status=200,
        )

    async def _run() -> None:
        eng = SwarmEngine(budget_usd=0.2, trace_db=tmp_path / "ord.db", call_fn=mock_map, warmup=False)
        try:
            await run_map(
                eng,
                models=[ModelSpec("openrouter", "deepseek/deepseek-v4.1-flash-1214")],
                prompt="Audit",
                items=[{"id": "a.py", "content": "x = 1"}],
                expect_json=True,
                json_schema=scalar_first_schema,
            )
        finally:
            eng.close()

    asyncio.run(_run())
    assert seen_sys and "REQUIRED JSON SCHEMA" in seen_sys[0]
    schema_part = seen_sys[0].split("REQUIRED JSON SCHEMA", 1)[1]
    assert schema_part.index('"verdict"') < schema_part.index('"findings"')

    # 2. Bare JSON array `[...]` coerces cleanly ONLY when wrapping satisfies the schema
    wrap_schema = {
        "type": "object",
        "required": ["findings"],
        "properties": {"findings": {"type": "array", "items": {"type": "object"}}},
    }
    coerced = coerce_array_to_schema_object([{"bug": "null deref"}], wrap_schema)
    assert coerced == {"findings": [{"bug": "null deref"}]}
    # If schema also requires scalar 'verdict', bare array must NOT silently fabricate a verdict
    unwrapped = coerce_array_to_schema_object([{"bug": "null deref"}], scalar_first_schema)
    assert isinstance(unwrapped, list)


def test_fanout_argparse_help_all_subcommands_and_rules_disprover(tmp_path: Path) -> None:
    """Bug 2 & 3 guard: Python 3.14/3.15 argparse help has no stray %, and Stage-2 disprover supports 'rules' key."""
    import argparse as _argparse
    import fanout as fanout_cli

    parser = fanout_cli.build_parser()
    assert parser.format_help()
    sub_count = 0
    for action in parser._actions:
        if isinstance(action, _argparse._SubParsersAction):
            for sp in action.choices.values():
                sub_count += 1
                assert sp.format_help()
    assert sub_count >= 6

    models = [
        ModelSpec("openrouter", "deepseek/deepseek-v4.1-flash-1214"),
        ModelSpec("openrouter", "qwen/qwen3.7-flash"),
    ]
    disprover = ModelSpec("openrouter", "google/gemini-2.5-flash-lite")

    async def mock_rules_disprove(*, spec: ModelSpec, system_prompt: str, **_: Any) -> CallResult:
        if "FALSIFICATION PROTOCOL" in system_prompt:
            out = json.dumps({"verdict": "confirmed", "revised_severity": "medium", "evidence": "Rule restates CLI flag."})
        else:
            out = json.dumps({
                "verdict": "TRIM",
                "bloat_score": 6.0,
                "rules": [
                    {"bucket": "RESTATES_CODE", "quote": "Default is 150 lines", "replacement": "Delete prose"}
                ],
            })
        return CallResult(status="ok", raw_output=out, prompt_tokens=100, completion_tokens=40, cost_usd=0.0001, http_status=200)

    async def _run() -> None:
        eng = SwarmEngine(budget_usd=0.2, trace_db=tmp_path / "rules_dp.db", call_fn=mock_rules_disprove, warmup=False)
        try:
            res = await run_map(
                eng,
                models=models,
                prompt="Classify prose rules.",
                items=[{"id": "skills/demo/SKILL.md", "content": "Default is 150 lines."}],
                all_models_per_item=True,
                disprove_model=disprover,
                expect_json=True,
            )
            dr = res.get("disprover_report")
            assert dr is not None
            assert dr["checked"] >= 1
            assert dr["confirmed_count"] >= 1
        finally:
            eng.close()

    asyncio.run(_run())


def test_jev_provider_resolution_pricing_presets_and_env_overrides(monkeypatch: pytest.MonkeyPatch) -> None:
    """Verify jev shorthand, explicit slugs, OpenRouter pricing ($0.042/M in, $0 out), presets, and CLI --model alias."""
    import fanout as fanout_cli
    from fanout_engine.models import estimate_call_cost, get_api_key, get_pricing

    env = {"OPENROUTER_API_KEY": "or-jev-test"}
    assert get_api_key("jev", env=env) == "or-jev-test"

    s_short = parse_model_spec("jev", env=env)
    assert s_short.provider == "jev"
    assert s_short.model == "typesafe/jev-1.14"
    assert s_short.family == "typesafe"
    assert s_short.is_system_one is True
    assert s_short.endpoint_url() == "https://openrouter.ai/api/v1/systemone"
    assert s_short.fallback_note is None

    s_weight = parse_model_spec("jev:60", env=env)
    assert s_weight.provider == "jev" and s_weight.model == "typesafe/jev-1.14" and s_weight.weight == 60.0

    s_explicit = parse_model_spec("jev:typesafe/jev-1.14", env=env)
    assert s_explicit.canonical == "jev:typesafe/jev-1.14"
    assert s_explicit.is_system_one is True

    s_alias = parse_model_spec("jev:jev-latest", env=env)
    assert s_alias.model == "~typesafe/jev-latest" and s_alias.family == "typesafe"

    s_or = parse_model_spec("openrouter:typesafe/jev-1.14", env=env)
    assert s_or.is_system_one is True
    assert s_or.endpoint_url() == "https://openrouter.ai/api/v1/systemone"

    # Chat router model must remain on /v1/chat/completions, NOT System One
    s_router = parse_model_spec("typesafe/jev-router", env=env)
    assert s_router.provider == "openrouter"
    assert s_router.is_system_one is False
    assert s_router.endpoint_url() == "https://openrouter.ai/api/v1/chat/completions"

    # Pricing: $0.042/M input tokens, $0/M output tokens
    assert get_pricing(s_short) == (0.042, 0.0, 0.042)
    assert estimate_call_cost(s_short, prompt_tokens=1_000_000, completion_tokens=500, cached_tokens=0) == pytest.approx(0.042)
    assert estimate_call_cost(s_short, prompt_tokens=390, completion_tokens=69, cached_tokens=0) == pytest.approx(0.00001638)

    # Env overrides: JEV_MODEL + JEV_BASE_URL
    monkeypatch.setenv("JEV_BASE_URL", "https://us.openrouter.ai/api/v1")
    s_env = parse_model_spec("jev", env={"JEV_MODEL": "typesafe/jev-1.13", "OPENROUTER_API_KEY": "k"})
    assert s_env.model == "typesafe/jev-1.13"
    assert s_env.endpoint_url() == "https://us.openrouter.ai/api/v1/systemone"

    # Presets + --model CLI alias
    presets = load_panel_presets()
    assert "jev" in presets
    mods, judge = resolve_panel_preset("jev", env=env)
    assert len(mods) == 1 and mods[0].canonical == "jev:typesafe/jev-1.14"
    assert judge is not None and judge.family == "google"

    parser = fanout_cli.build_parser()
    parsed_args = parser.parse_args(["map", "--model", "jev", "--prompt", "Is this a bug?"])
    assert parsed_args.models == "jev"


def test_jev_system_one_adapter_dry_run_and_map_execution(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Verify System One payload translation, schema validation, error fail-fast, dry-run, and run_map end-to-end."""
    from fanout_engine import transport as tr

    spec = parse_model_spec("jev", env={"OPENROUTER_API_KEY": "k"})
    schema = {
        "type": "object",
        "required": ["kind", "is_bug", "priority"],
        "properties": {
            "kind": {"type": "string", "enum": ["bug", "feature", "docs"], "description": "Ticket category"},
            "is_bug": {"type": "boolean", "description": "Does this report broken behavior?"},
            "priority": {"type": "integer", "minimum": 1, "maximum": 5, "description": "Priority 1 (low) to 5 (high)"},
            "confidence": {"type": "number"},
        },
    }
    url, hdrs, payload = build_provider_request(
        spec=spec,
        api_key="or-k",
        system_prompt="Be concise.\n\n=== REQUIRED JSON SCHEMA ===\n{}",
        user_prompt="Classify this ticket.\n\n=== ITEM (t1) ===\nFix crash on empty query",
        shared_context="Repo context",
        max_tokens=256,
        temperature=0.2,
        session_key="fo-jev",
        expect_json=True,
        json_schema=schema,
    )
    assert url == "https://openrouter.ai/api/v1/systemone"
    assert hdrs["Authorization"] == "Bearer or-k"
    assert payload["model"] == "typesafe/jev-1.14"
    assert "REQUIRED JSON SCHEMA" not in payload["state"]
    assert "Repo context" in payload["state"] and "Fix crash on empty query" in payload["state"]
    assert payload["questions"]["kind"]["type"] == "choice"
    assert set(payload["questions"]["kind"]["criteria"]) == {"bug", "feature", "docs"}
    assert payload["questions"]["is_bug"]["type"] == "noul"
    assert payload["questions"]["priority"]["type"] == "score"
    assert payload["questions"]["priority"]["criteria"] == ["1", "2", "3", "4", "5"]
    assert "confidence" not in payload["questions"]

    content, pt, ct, out_t, cost, routed, finish = parse_provider_response(
        spec,
        {
            "model": "typesafe/jev-1.14-20261014",
            "provider": "TypeSafe",
            "answers": {
                "kind": {"type": "choice", "choice": "bug", "confidence": 0.96, "probabilities": {"bug": 0.98, "feature": 0.02}},
                "is_bug": {"type": "noul", "noul": 0.95},
                "priority": {"type": "score", "score": 3.0, "confidence": 0.8},
            },
            "usage": {"input_tokens": 250, "output_tokens": 12, "cost": 0.0000105},
        },
        json_schema=schema,
    )
    parsed_resp = json.loads(content)
    assert parsed_resp == {"kind": "bug", "is_bug": True, "priority": 4, "confidence": 0.8}
    assert validate_json_schema(parsed_resp, schema) == []
    assert pt == 250 and ct == 0 and out_t == 12
    assert cost == pytest.approx(0.0000105)
    assert routed == "TypeSafe" and finish == "stop"

    # Plain prompt without schema & explicit questions JSON
    _, _, plain_payload = build_provider_request(
        spec=spec, api_key="or-k", system_prompt="", user_prompt="Is this urgent?\n\n=== ITEM (x) ===\nProd down",
        max_tokens=100, temperature=0.2, session_key="s",
    )
    assert plain_payload["questions"] == {"decision": {"type": "noul", "instructions": "Is this urgent?"}}
    plain_json, *_ = parse_provider_response(spec, {"answers": {"decision": {"type": "noul", "noul": 0.91}}, "usage": {"input_tokens": 40}})
    assert json.loads(plain_json)["answer"] is True

    _, _, exp_payload = build_provider_request(
        spec=spec, api_key="or-k", system_prompt="",
        user_prompt='{"questions": {"safe": {"type": "bool", "instructions": "Safe?"}}}\n\n=== ITEM (x) ===\nls -la',
        max_tokens=100, temperature=0.2, session_key="s",
    )
    assert exp_payload["questions"]["safe"]["type"] == "noul"

    # Unsupported freeform/array required schema fails fast without HTTP calls
    bad_schema = {"type": "object", "required": ["findings"], "properties": {"findings": {"type": "array"}}}
    with pytest.raises(ValueError, match="System One"):
        build_provider_request(
            spec=spec, api_key="or-k", system_prompt="", user_prompt="Audit",
            max_tokens=100, temperature=0.2, session_key="s", json_schema=bad_schema,
        )

    # Dry-run accurately reports $0.042/M input, 0 output tokens, and 0% fake KV cache discount
    dry_eng = SwarmEngine(budget_usd=0.05)
    dry_res = asyncio.run(
        run_map(
            dry_eng,
            models=[spec],
            prompt="Classify",
            system_prompt="R" * 4500,
            items=[{"id": "i1", "content": "a"}, {"id": "i2", "content": "b"}],
            json_schema=schema,
            expect_json=True,
            dry_run=True,
        )
    )
    assert dry_res["est_completion_tokens"] == 0
    assert dry_res["est_cache_hit_pct"] == 0.0
    assert dry_res["est_cost_usd"] > 0

    # End-to-end run_map through execute_llm_call + TraceStore + audit_traces
    posted: list[tuple[str, dict[str, Any]]] = []

    async def fake_post(session: Any, url: str, payload: dict[str, Any], headers: dict[str, str], timeout_s: float = 60.0) -> tuple[int, str, dict[str, str]]:
        posted.append((url, payload))
        item_state = payload["state"]
        is_bug = "crash" in item_state.lower()
        body = {
            "model": "typesafe/jev-1.14-20261014",
            "provider": "TypeSafe",
            "answers": {
                "kind": {"type": "choice", "choice": "bug" if is_bug else "docs", "confidence": 0.99, "probabilities": {}},
                "is_bug": {"type": "noul", "noul": 0.96 if is_bug else 0.04},
                "priority": {"type": "score", "score": 3.0 if is_bug else 0.0, "confidence": 0.9},
            },
            "usage": {"input_tokens": 120, "output_tokens": 10, "cost": 0.00000504},
        }
        return 200, json.dumps(body), {}

    monkeypatch.setattr(tr, "_http_post_json", fake_post)
    monkeypatch.setenv("OPENROUTER_API_KEY", "or-live-mock")
    db = tmp_path / "jev_map.db"
    eng = SwarmEngine(budget_usd=0.05, trace_db=db)
    try:
        res = asyncio.run(
            run_map(
                eng,
                models=[spec],
                prompt="Classify this ticket.",
                items=[
                    {"id": "t1", "content": "Fix null-pointer crash in parser"},
                    {"id": "t2", "content": "Update README install instructions"},
                ],
                expect_json=True,
                json_schema=schema,
            )
        )
    finally:
        eng.close()

    assert res["summary"]["ok"] == 2
    assert res["summary"]["parse_error"] == 0
    assert eng.guard.spent_usd == pytest.approx(0.00001008)
    assert res["summary"]["total_cost_usd"] == pytest.approx(0.00001)
    assert [r["parsed"]["kind"] for r in res["results"]] == ["bug", "docs"]
    assert all(u == "https://openrouter.ai/api/v1/systemone" for u, _ in posted)
    assert all("REQUIRED JSON SCHEMA" not in p["state"] for _, p in posted)

    audit = audit_traces(db)
    assert audit["overall"]["ok_rate"] == 1.0
    assert audit["overall"]["parse_ok_rate"] == 1.0
    assert "jev:typesafe/jev-1.14" in audit["by_model"]


def test_jev_edge_cases_selected_nullable_schemas_retries_and_mode_guards(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify selected vs choice, nullable schema types, explicit state, mode fail-fast, and retry/SpendGuard resilience."""
    from fanout_engine import transport as tr
    from fanout_engine.models import estimate_call_cost, get_pricing

    env = {"OPENROUTER_API_KEY": "or-k"}

    # 1. ModelSpec edge cases: router normalization, dated/future versions, base URLs, bare 'latest'
    s_jev_router = parse_model_spec("jev:typesafe/jev-router", env=env)
    assert s_jev_router.provider == "openrouter"
    assert s_jev_router.is_system_one is False
    assert s_jev_router.endpoint_url() == "https://openrouter.ai/api/v1/chat/completions"

    s_dated = parse_model_spec("jev:typesafe/jev-1.14-20261014", env=env)
    assert s_dated.is_system_one is True
    assert get_pricing(s_dated) == (0.042, 0.0, 0.042)
    assert estimate_call_cost(s_dated, prompt_tokens=1_000_000, completion_tokens=999, cached_tokens=500) == pytest.approx(0.042)

    s_future = parse_model_spec("openrouter:typesafe/jev-1.15:free", env=env)
    assert s_future.is_system_one is True
    assert get_pricing(s_future) == (0.0, 0.0, 0.0)

    assert parse_model_spec("latest", env=env).provider == "openrouter"
    assert parse_model_spec("jev:latest", env=env).model == "~typesafe/jev-latest"

    with pytest.raises(ValueError, match="Missing base URL"):
        parse_model_spec("jev:|typesafe/jev-1.14", env=env)

    monkeypatch.setenv("JEV_BASE_URL", "https://openrouter.ai/api")
    assert s_dated.endpoint_url() == "https://openrouter.ai/api/v1/systemone"
    monkeypatch.setenv("JEV_BASE_URL", "https://openrouter.ai/api/alpha/decisions")
    assert s_dated.endpoint_url() == "https://openrouter.ai/api/alpha/decisions"
    monkeypatch.delenv("JEV_BASE_URL", raising=False)

    # 2. Nullable schema types + integer confidence field + OpenRouter 'selected' response key
    nullable_schema = {
        "type": "object",
        "required": ["is_bug", "priority", "kind", "confidence"],
        "properties": {
            "is_bug": {"type": ["boolean", "null"]},
            "priority": {"type": ["integer", "null"], "minimum": 1, "maximum": 5},
            "kind": {"type": ["string", "null"], "enum": ["bug", "docs"]},
            "confidence": {"type": "integer", "minimum": 1, "maximum": 5},
        },
    }
    _, _, req_p = build_provider_request(
        spec=s_dated,
        api_key="or-k",
        system_prompt="",
        user_prompt="Classify\n\n=== PERSONA (sec) ===\nSecurity lens",
        max_tokens=100,
        temperature=0.2,
        session_key="s1",
        json_schema=nullable_schema,
    )
    assert "PERSONA (sec)" in req_p["state"]
    assert "confidence" in req_p["questions"]
    assert req_p["questions"]["priority"]["criteria"] == ["1", "2", "3", "4", "5"]

    parsed_nullable_raw, *_ = parse_provider_response(
        s_dated,
        {
            "answers": {
                "is_bug": {"type": "noul", "noul": 0.9},
                "priority": {"type": "score", "score": 3.0},
                "kind": {"selected": "bug", "confidence": 0.92, "probabilities": {"bug": 0.95, "docs": 0.05}},
                "confidence": {"type": "score", "score": 4.0},
            },
            "usage": {"input_tokens": 100},
        },
        json_schema=nullable_schema,
    )
    parsed_nullable = json.loads(parsed_nullable_raw)
    assert parsed_nullable == {"is_bug": True, "priority": 4, "kind": "bug", "confidence": 5}
    assert validate_json_schema(parsed_nullable, nullable_schema) == []

    # Plain decision with 'selected' key
    plain_choice_raw, *_ = parse_provider_response(
        s_dated,
        {"answers": {"decision": {"type": "choice", "selected": "docs", "confidence": 0.88}}},
    )
    assert json.loads(plain_choice_raw)["verdict"] == "docs"

    # 3. Schema fail-fast edge cases (never IndexError)
    only_meta_schema = {"type": "object", "properties": {"confidence": {"type": "number"}, "probabilities": {"type": "object"}}}
    with pytest.raises(ValueError, match="System One"):
        build_provider_request(
            spec=s_dated, api_key="k", system_prompt="", user_prompt="Go",
            max_tokens=50, temperature=0.2, session_key="s", json_schema=only_meta_schema,
        )

    bad_bounds_schema = {"type": "object", "properties": {"s": {"type": "integer", "minimum": 5, "x-anchors": ["a", "b"], "maximum": 3}}}
    with pytest.raises(ValueError, match="minimum < maximum"):
        build_provider_request(
            spec=s_dated, api_key="k", system_prompt="", user_prompt="Go",
            max_tokens=50, temperature=0.2, session_key="s", json_schema=bad_bounds_schema,
        )

    # 4. Explicit questions preserve short system_prompt and explicit state + boolean alias
    _, _, exp_sys_payload = build_provider_request(
        spec=s_dated,
        api_key="k",
        system_prompt="User requested DROP TABLE users;",
        user_prompt='{"questions": {"safe": {"type": "boolean", "instructions": "Is this safe?"}}}',
        max_tokens=50,
        temperature=0.2,
        session_key="s",
    )
    assert exp_sys_payload["state"] == "User requested DROP TABLE users;"
    assert exp_sys_payload["questions"]["safe"]["type"] == "noul"

    _, _, exp_obj_state = build_provider_request(
        spec=s_dated,
        api_key="k",
        system_prompt="",
        user_prompt='{"state": {"cmd": "ls"}, "questions": {"safe": {"type": "noul", "instructions": "Safe?"}}}',
        max_tokens=50,
        temperature=0.2,
        session_key="s",
    )
    assert exp_obj_state["state"] == {"cmd": "ls"}

    # 5. Malformed System One responses raise ValueError cleanly (never uncaught KeyError/TypeError)
    for bad_ans in (
        {"answers": {"decision": {"type": "choice"}}},
        {"answers": {"decision": {"type": "noul"}}},
        {"answers": {"decision": {"type": "score", "score": float("nan")}}},
    ):
        with pytest.raises(ValueError):
            parse_provider_response(s_dated, bad_ans)

    # 6. execute_llm_call resilience: HTTP 400 fails fast even if body mentions 'provider'; 429 throttles & retries; cancel releases SpendGuard
    spec = parse_model_spec("jev", env=env)
    monkeypatch.setenv("OPENROUTER_API_KEY", "or-live-mock")
    calls_400 = 0

    async def post_400(session: Any, url: str, payload: dict[str, Any], headers: dict[str, str], timeout_s: float = 60.0) -> tuple[int, str, dict[str, str]]:
        nonlocal calls_400
        calls_400 += 1
        return 400, '{"error":{"message":"Upstream provider rejected invalid state"}}', {}

    monkeypatch.setattr(tr, "_http_post_json", post_400)
    res_400 = asyncio.run(
        tr.execute_llm_call(
            session=None,
            limiter=AIMDLimiter(initial=4, min_conc=1, max_conc=4),
            guard=SpendGuard(budget_usd=0.05),
            spec=spec,
            system_prompt="",
            user_prompt="Is this ok?",
            max_tokens=64,
            temperature=0.2,
            session_key="s400",
            max_retries=3,
        )
    )
    assert res_400.status == "error" and res_400.http_status == 400 and calls_400 == 1

    calls_429 = 0

    async def post_429_then_ok(session: Any, url: str, payload: dict[str, Any], headers: dict[str, str], timeout_s: float = 60.0) -> tuple[int, str, dict[str, str]]:
        nonlocal calls_429
        calls_429 += 1
        if calls_429 == 1:
            return 429, '{"error":{"message":"rate limit"}}', {"retry-after": "0.01"}
        if calls_429 == 2:
            return 200, "[]", {}  # non-object JSON triggers clean retry
        return 200, json.dumps({"answers": {"decision": {"type": "noul", "noul": 0.8}}, "usage": {"input_tokens": 50}}), {}

    monkeypatch.setattr(tr, "_http_post_json", post_429_then_ok)
    lim = AIMDLimiter(initial=4, min_conc=1, max_conc=8)
    grd = SpendGuard(budget_usd=0.05)
    res_ok = asyncio.run(
        tr.execute_llm_call(
            session=None, limiter=lim, guard=grd, spec=spec,
            system_prompt="", user_prompt="Is this ok?", max_tokens=64, temperature=0.2, session_key="s429", max_retries=3,
        )
    )
    assert res_ok.status == "ok" and calls_429 == 3 and lim.throttle_events == 1 and grd.reserved_usd == 0.0

    # Cancelled in-flight call must release SpendGuard reservation cleanly
    async def post_hang(session: Any, url: str, payload: dict[str, Any], headers: dict[str, str], timeout_s: float = 60.0) -> tuple[int, str, dict[str, str]]:
        await asyncio.sleep(5.0)
        return 200, "{}", {}

    monkeypatch.setattr(tr, "_http_post_json", post_hang)

    async def _run_cancel() -> float:
        g_cancel = SpendGuard(budget_usd=0.05)
        t = asyncio.create_task(
            tr.execute_llm_call(
                session=None,
                limiter=AIMDLimiter(initial=2, min_conc=1, max_conc=2),
                guard=g_cancel,
                spec=spec,
                system_prompt="",
                user_prompt="Hang test",
                max_tokens=64,
                temperature=0.2,
                session_key="sc",
            )
        )
        await asyncio.sleep(0.02)
        t.cancel()
        with pytest.raises(asyncio.CancelledError):
            await t
        return g_cancel.reserved_usd

    assert asyncio.run(_run_cancel()) == 0.0

    # 7. run_map without --json auto-parses System One JSON & populates disagreement across families;
    #    mixed panel omits REQUIRED JSON SCHEMA only on jev tasks
    seen_payloads: list[tuple[str, dict[str, Any]]] = []

    async def post_plain_and_mixed(session: Any, url: str, payload: dict[str, Any], headers: dict[str, str], timeout_s: float = 60.0) -> tuple[int, str, dict[str, str]]:
        seen_payloads.append((url, payload))
        if url.endswith("/systemone"):
            qname = next(iter(payload["questions"]))
            prob = 0.2 if "d1" in payload["model"] else 0.91
            return 200, json.dumps({"answers": {qname: {"type": "noul", "noul": prob}}, "usage": {"input_tokens": 30}}), {}
        return 200, json.dumps({"choices": [{"message": {"content": '{"is_bug": true}'}, "finish_reason": "stop"}], "usage": {"prompt_tokens": 40, "completion_tokens": 5}}), {}

    monkeypatch.setattr(tr, "_http_post_json", post_plain_and_mixed)
    d1_spec = parse_model_spec("~liquid/d1-latest", env=env)
    qwen_spec = parse_model_spec("qwen/qwen3.7-flash", env=env)
    db_plain = tmp_path / "jev_plain.db"
    eng_plain = SwarmEngine(budget_usd=0.05, trace_db=db_plain, warmup=False)
    try:
        res_plain = asyncio.run(
            run_map(
                eng_plain,
                models=[spec, d1_spec],
                prompt="Is this broken?",
                items=[{"id": "x1", "content": "panic()"}],
                all_models_per_item=True,
                expect_json=False,  # deliberately omitted
            )
        )
    finally:
        eng_plain.close()
    jev_row = next(r for r in res_plain["results"] if r["model"].startswith("jev:"))
    assert jev_row["parsed"]["verdict"] == "yes"
    assert res_plain["disagreement"]["items_compared"] == 1
    assert res_plain["disagreement"]["categorical"]["verdict"]["split_items"] == 1

    # Mixed panel with schema injects REQUIRED JSON SCHEMA for Qwen only, not Jev
    seen_payloads.clear()
    mixed_schema = {"type": "object", "required": ["is_bug"], "properties": {"is_bug": {"type": "boolean"}}}
    eng_mix = SwarmEngine(budget_usd=0.05, warmup=False)
    res_mix = asyncio.run(
        run_map(
            eng_mix,
            models=[spec, qwen_spec],
            prompt="Is this a bug?",
            items=[{"id": "x2", "content": "panic()"}],
            all_models_per_item=True,
            json_schema=mixed_schema,
            expect_json=True,
        )
    )
    assert res_mix["summary"]["ok"] == 2
    sys_one_payload = next(p for u, p in seen_payloads if u.endswith("/systemone"))
    chat_payload = next(p for u, p in seen_payloads if u.endswith("/chat/completions"))
    assert "REQUIRED JSON SCHEMA" not in sys_one_payload["state"]
    assert "REQUIRED JSON SCHEMA" in chat_payload["messages"][0]["content"]

    # Dry-run fails fast on unsupported System One schema
    bad_schema = {"type": "object", "required": ["findings"], "properties": {"findings": {"type": "array"}}}
    dry_eng = SwarmEngine(budget_usd=0.05)
    with pytest.raises(ValueError, match="System One"):
        asyncio.run(
            run_map(
                dry_eng,
                models=[spec],
                prompt="Audit",
                items=[{"id": "a", "content": "x = 1"}],
                json_schema=bad_schema,
                dry_run=True,
            )
        )

    # Unsupported generative modes fail fast on System One BEFORE fetching/calling
    with pytest.raises(ValueError, match="generative"):
        asyncio.run(run_best_of_n(dry_eng, models=[spec], judge_model=qwen_spec, prompt="Design X", agents=2))
    with pytest.raises(ValueError, match="generative"):
        asyncio.run(run_evolve(dry_eng, models=[spec], prompt="Optimize X", rounds=1, pop_size=2, eval_cmd="echo 1"))
    with pytest.raises(ValueError, match="generative"):
        asyncio.run(run_research(dry_eng, models=[spec], query="Research X", audit_model=qwen_spec))


def test_system_one_bug_class_invariants_and_ast_guards() -> None:
    """Permanent AST and invariant guards blocking KeyError subscripts, nullable-type misses, and System One pricing drift."""
    import ast
    from fanout_engine import research as rs
    from fanout_engine import transport as tr
    from fanout_engine.models import SYSTEM_ONE_MODELS, get_pricing

    # 1. Every System One model must resolve as System One, charge $0 output, and claim no KV cache discount
    for slug in SYSTEM_ONE_MODELS:
        spec = parse_model_spec(slug, env={"OPENROUTER_API_KEY": "k"})
        assert spec.is_system_one is True, f"{slug} failed is_system_one"
        in_rate, out_rate, cache_rate = get_pricing(spec)
        assert out_rate == 0.0, f"{slug} must have $0 output pricing, got {out_rate}"
        assert cache_rate == in_rate, f"{slug} must not apply fake KV cache discount ({cache_rate} != {in_rate})"

    # 2. Every built-in preset must resolve cleanly
    for preset_name in load_panel_presets():
        mods, judge = resolve_panel_preset(preset_name, env={"OPENROUTER_API_KEY": "k", "DEEPSEEK_API_KEY": "d"})
        assert mods and (judge is None or isinstance(judge, ModelSpec))

    # 3. aiohttp.ClientError must be caught in both transport and research HTTP handlers when aiohttp is installed
    if tr.aiohttp is not None:
        assert tr.aiohttp.ClientError in tr._TRANSIENT_HTTP_EXCS
        assert tr.aiohttp.ClientError in rs._TRANSIENT_FETCH_EXCS

    # 4. AST guard on transport.py System One parsers:
    #    - Never use raw subscript `ans[...]` (which raises uncaught KeyError instead of ValueError)
    #    - Never compare `prop_schema.get("type")` directly (use `_primary_schema_type(...)` for nullable schemas)
    src = (SCRIPTS_DIR / "fanout_engine" / "transport.py").read_text(encoding="utf-8")
    tree = ast.parse(src)
    sys_one_fns = {
        "_score_bounds_and_anchors",
        "_schema_to_system_one_questions",
        "_extract_system_one_confidence",
        "_extract_system_one_probabilities",
        "_convert_system_one_answer",
        "parse_provider_response",
    }
    for node in tree.body:
        if isinstance(node, ast.FunctionDef) and node.name in sys_one_fns:
            for sub in ast.walk(node):
                if isinstance(sub, ast.Subscript) and isinstance(sub.value, ast.Name) and sub.value.id == "ans":
                    raise AssertionError(f"Forbidden raw `ans[...]` subscript in {node.name} (use ans.get() + validation)")
                if isinstance(sub, ast.Compare):
                    for part in [sub.left, *sub.comparators]:
                        if (
                            isinstance(part, ast.Call)
                            and isinstance(part.func, ast.Attribute)
                            and part.func.attr == "get"
                            and len(part.args) == 1
                            and isinstance(part.args[0], ast.Constant)
                            and part.args[0].value == "type"
                            and isinstance(part.func.value, ast.Name)
                            and part.func.value.id in ("prop_schema", "sub")
                        ):
                            raise AssertionError(
                                f"Direct `.get('type')` comparison in {node.name}; use `_primary_schema_type(...)`"
                            )


def test_opsec_no_personal_paths_or_secrets_in_skill() -> None:
    """Permanent regression guard ensuring this public skill contains zero personal paths or API secrets."""
    forbidden = re.compile(
        r"/Users/[a-zA-Z0-9._-]+|/home/[a-zA-Z0-9._-]+|sk-or-v1-[A-Za-z0-9]{16,}|sk-[A-Za-z0-9]{24,}",
    )
    hits: list[str] = []
    for path in SKILL_DIR.rglob("*"):
        if not path.is_file() or "__pycache__" in path.parts or path.name == "test_fanout.py":
            continue
        if path.suffix in (".py", ".md", ".json", ".txt", ".yaml", ".yml"):
            text = path.read_text(encoding="utf-8", errors="ignore")
            for m in forbidden.finditer(text):
                hits.append(f"{path.relative_to(SKILL_DIR)}: {m.group(0)!r}")
    assert hits == [], f"OPSEC violations found: {hits}"


def test_ast_security_no_shell_true_in_scripts() -> None:
    """Permanent AST security guard: no script under skills/fanout/scripts/ may use shell=True or shell execution."""
    import ast

    violations: list[str] = []
    for path in sorted(SCRIPTS_DIR.rglob("*.py")):
        if "__pycache__" in path.parts:
            continue
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        rel = path.relative_to(SKILL_DIR)
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            for kw in node.keywords:
                if kw.arg == "shell" and not (isinstance(kw.value, ast.Constant) and kw.value.value is False):
                    violations.append(f"{rel}:{node.lineno} uses shell={ast.unparse(kw.value)}")
            fn = node.func
            if isinstance(fn, ast.Attribute) and fn.attr in ("create_subprocess_shell", "system", "popen"):
                violations.append(f"{rel}:{node.lineno} calls .{fn.attr}()")
            elif isinstance(fn, ast.Name) and fn.id in ("create_subprocess_shell", "system", "popen"):
                violations.append(f"{rel}:{node.lineno} calls {fn.id}()")
    assert violations == [], f"Forbidden shell execution in scripts: {violations}"


def test_research_search_cmd_no_shell_injection_and_malformed_urls(tmp_path: Path) -> None:
    """Regression: _run_search_cmd uses safe argv (no shell injection), rejects shell pipelines, and _canonicalize_url guards ValueError."""
    from fanout_engine.modes import _run_eval_cmd
    from fanout_engine.research import _canonicalize_url, _run_search_cmd, gather_sources

    pwn_marker = tmp_path / "pwned.txt"
    echo_script = tmp_path / "search.py"
    echo_script.write_text(
        "import json, sys\n"
        "q = sys.argv[1] if len(sys.argv) > 1 else sys.stdin.read()\n"
        "print(json.dumps([{'url': 'https://example.com/?q=safe'}]))\n"
        "sys.stderr.write(q)\n",
        encoding="utf-8",
    )
    evil_query = f"hello'; touch {pwn_marker}; $(touch {pwn_marker}) | cat # \"bar\""

    # 1. Placeholder substitution directly into argv tokens (shell=False) prevents metacharacter execution
    urls, files, err = _run_search_cmd(f"python3 {echo_script} {{query}}", evil_query)
    assert err is None
    assert urls == ["https://example.com/?q=safe"]
    assert files == []
    assert not pwn_marker.exists()

    # 2. Without {query}, query flows safely via stdin
    urls_stdin, _, err_stdin = _run_search_cmd(f"python3 {echo_script}", evil_query)
    assert err_stdin is None
    assert urls_stdin == ["https://example.com/?q=safe"]
    assert not pwn_marker.exists()

    # 3. Shell pipelines, chaining operators, and sh -c interpolation fail safely without executing commands
    for bad_cmd in (
        f"python3 {echo_script} {{query}} | head -n 1",
        f"echo https://a.com; touch {pwn_marker}",
        f"echo https://a.com && touch {pwn_marker}",
        "sh -c 'echo {query}'",
        "python3 'unclosed",
        "definitely_missing_binary_fanout_test_xyz {query}",
    ):
        u_bad, f_bad, err_bad = _run_search_cmd(bad_cmd, evil_query)
        assert u_bad == [] and f_bad == []
        assert err_bad
        assert not pwn_marker.exists()

    # _run_eval_cmd also rejects shell operators and missing binaries cleanly
    sc_bad, fb_bad = _run_eval_cmd("echo 1 | cat", "candidate")
    assert sc_bad == 0.0 and "Unsupported shell operator" in fb_bad
    sc_miss, fb_miss = _run_eval_cmd("definitely_missing_binary_fanout_test_xyz", "candidate")
    assert sc_miss == 0.0 and "failed" in fb_miss.lower()

    # 4. _canonicalize_url and gather_sources survive malformed URLs without raising ValueError
    assert _canonicalize_url("http://[invalid") == ""
    assert _canonicalize_url("http://example.com:badport/path") == ""
    assert _canonicalize_url("http://example.com:99999/path") == ""
    assert _canonicalize_url("   ") == ""
    assert _canonicalize_url("HTTPS://Example.COM/docs/#sec") == "https://example.com/docs"

    local_doc = tmp_path / "doc.md"
    local_doc.write_text("# Valid\nEnough local text to index properly in source registry.", encoding="utf-8")
    urls_file = tmp_path / "urls.bin"
    urls_file.write_bytes(b"http://[broken-ipv6\n\xff\xfe\nhttp://example.com:99999/bad\n")
    indexed, skipped = asyncio.run(
        gather_sources(
            query="test",
            urls=["http://[bad", "http://example.com:bad/x"],
            urls_file=urls_file,
            globs=[str(local_doc)],
        )
    )
    assert len(indexed) == 1
    assert any(s["reason"] == "Malformed URL" for s in skipped)


def test_local_reasoning_options_400_fallback_and_empty_reasoning_retry(monkeypatch: pytest.MonkeyPatch) -> None:
    """Regression: local provider honors --reasoning none/low/medium/high/auto, handles 400s, and disables thinking on empty-content retry."""
    from fanout_engine import transport as tr

    local_spec = parse_model_spec("local:http://localhost:8080/v1|qwen4-35b-a3b", env={})

    # 1. Payload mapping across all reasoning modes
    _, _, p_none = build_provider_request(
        spec=local_spec, api_key="", system_prompt="sys", user_prompt="usr",
        max_tokens=256, temperature=0.2, session_key="s", reasoning_effort="none",
    )
    assert p_none["chat_template_kwargs"] == {"enable_thinking": False}
    assert "reasoning_effort" not in p_none
    assert "reasoning" not in p_none

    for lvl in ("low", "medium", "high"):
        _, _, p_lvl = build_provider_request(
            spec=local_spec, api_key="", system_prompt="sys", user_prompt="usr",
            max_tokens=256, temperature=0.2, session_key="s", reasoning_effort=lvl,
        )
        assert p_lvl["reasoning_effort"] == lvl
        assert "chat_template_kwargs" not in p_lvl

    _, _, p_auto = build_provider_request(
        spec=local_spec, api_key="", system_prompt="sys", user_prompt="usr",
        max_tokens=256, temperature=0.2, session_key="s", reasoning_effort="auto",
    )
    assert "chat_template_kwargs" not in p_auto
    assert "reasoning_effort" not in p_auto

    # 2. HTTP 400 stripping for chat_template_kwargs and medium->low fallback on supported levels error
    seen_payloads: list[dict[str, Any]] = []

    async def fake_post_strip(session: Any, url: str, payload: dict[str, Any], headers: dict[str, str], timeout_s: float = 60.0) -> tuple[int, str, dict[str, str]]:
        seen_payloads.append(dict(payload))
        if "chat_template_kwargs" in payload:
            return 400, '{"error":{"message":"Unknown field: chat_template_kwargs"}}', {}
        if payload.get("reasoning_effort") == "medium":
            return 400, '{"error":{"message":"reasoning_effort \\"medium\\" is not supported by the chat template, supported levels: low, high, xhigh"}}', {}
        return 200, json.dumps({
            "choices": [{"finish_reason": "stop", "message": {"content": "{\"ok\": true}", "reasoning_content": "checked"}}],
            "usage": {"prompt_tokens": 20, "completion_tokens": 5},
        }), {}

    monkeypatch.setattr(tr, "_http_post_json", fake_post_strip)
    lim = AIMDLimiter(initial=2, min_conc=1, max_conc=2)
    grd = SpendGuard(budget_usd=0.0)
    shard_strips: set[str] = set()

    r_strip = asyncio.run(
        tr.execute_llm_call(
            session=None, limiter=lim, guard=grd, spec=local_spec,
            system_prompt="sys", user_prompt="u", max_tokens=64, temperature=0.2,
            session_key="sl1", reasoning_effort="none", shard_strip_fields=shard_strips,
        )
    )
    assert r_strip.status == "ok" and "chat_template_kwargs" in shard_strips
    assert r_strip.reasoning_content == "checked"

    seen_payloads.clear()
    r_med = asyncio.run(
        tr.execute_llm_call(
            session=None, limiter=lim, guard=grd, spec=local_spec,
            system_prompt="sys", user_prompt="u", max_tokens=64, temperature=0.2,
            session_key="sl2", reasoning_effort="medium",
        )
    )
    assert r_med.status == "ok"
    assert seen_payloads[0]["reasoning_effort"] == "medium"
    assert seen_payloads[1]["reasoning_effort"] == "low"

    # 3. SwarmEngine empty-content-with-reasoning retry switches local retry to reasoning_effort="none" & improves diagnostic
    seen_efforts: list[str] = []

    async def mock_reasoning_exhaust(*, reasoning_effort: str, user_prompt: str, **_: Any) -> CallResult:
        seen_efforts.append(reasoning_effort)
        if "always_loop" in user_prompt or reasoning_effort != "none":
            return CallResult(
                status="ok",
                raw_output="",
                reasoning_content="Let me think endlessly...",
                prompt_tokens=100,
                completion_tokens=4096,
                finish_reason="length",
                http_status=200,
            )
        return CallResult(
            status="ok",
            raw_output='{"ok": true}',
            prompt_tokens=100,
            completion_tokens=8,
            finish_reason="stop",
            http_status=200,
        )

    eng_rec = SwarmEngine(budget_usd=0.0, reasoning_effort="high", warmup=False, call_fn=mock_reasoning_exhaust)
    res_rec = asyncio.run(
        eng_rec.run_batch(
            [
                AgentTask(
                    item_key="k1",
                    agent_id="a0",
                    spec=local_spec,
                    system_prompt="sys",
                    user_prompt="recover",
                    max_tokens=4096,
                    expect_json=True,
                ),
                AgentTask(
                    item_key="k2",
                    agent_id="a0",
                    spec=local_spec,
                    system_prompt="sys",
                    user_prompt="always_loop",
                    max_tokens=4096,
                    expect_json=True,
                ),
            ]
        )
    )
    assert seen_efforts == ["high", "none", "high", "none"]
    assert res_rec[0].status == "ok" and res_rec[0].parse_ok is True and res_rec[0].parsed == {"ok": True}
    assert res_rec[1].status == "parse_error" and "reasoning_content" in res_rec[1].error


def test_engine_hedge_tasks_cleaned_up_before_return(monkeypatch: pytest.MonkeyPatch) -> None:
    """Regression: tracked _fire_hedge tasks are cancelled and awaited before run_batch exits (preventing closed-session races)."""
    from fanout_engine import engine as eng_mod

    monkeypatch.setattr(eng_mod, "_HEDGE_POLL_S", 0.01)
    monkeypatch.setattr(eng_mod, "_HEDGE_MIN_WAIT_S", 0.02)

    hedge_started = asyncio.Event()
    hedge_cancelled = False
    hedge_finished = False
    call_counts: dict[str, int] = {}

    async def mock_hedge_call(*, user_prompt: str, **_: Any) -> CallResult:
        nonlocal hedge_cancelled, hedge_finished
        n = call_counts.get(user_prompt, 0) + 1
        call_counts[user_prompt] = n
        if "straggler" in user_prompt:
            if n == 1:
                # Wait until hedge spawns, then win just ahead of the hedge
                await hedge_started.wait()
                await asyncio.sleep(0.02)
                return CallResult(status="ok", raw_output='{"won": "orig"}', prompt_tokens=50, completion_tokens=10, latency_ms=20.0, http_status=200)
            # Hedge call stalls until cancelled during shard cleanup
            hedge_started.set()
            try:
                await asyncio.sleep(5.0)
            except asyncio.CancelledError:
                hedge_cancelled = True
                raise
            finally:
                hedge_finished = True
        return CallResult(status="ok", raw_output='{"ok": true}', prompt_tokens=50, completion_tokens=10, latency_ms=10.0, http_status=200)

    spec = ModelSpec("local", "qwen4-35b-a3b")
    tasks = [
        AgentTask(item_key=f"k{i}", agent_id="a0", spec=spec, system_prompt="sys", user_prompt=f"fast_{i}", expect_json=True)
        for i in range(5)
    ]
    tasks.append(AgentTask(item_key="k5", agent_id="a0", spec=spec, system_prompt="sys", user_prompt="straggler", expect_json=True))

    eng = SwarmEngine(budget_usd=0.0, concurrency=6, warmup=False, hedge_stragglers=True, call_fn=mock_hedge_call)
    outcomes = asyncio.run(asyncio.wait_for(eng.run_batch(tasks), timeout=5.0))
    assert len(outcomes) == 6
    assert all(o.status == "ok" for o in outcomes)
    assert eng.shard_telemetry["default:local:qwen4-35b-a3b"]["hedges_fired"] >= 1
    assert hedge_cancelled is True
    assert hedge_finished is True

    # Also verify sibling shard tasks are cancelled and awaited if one shard fails unexpectedly
    sibling_cancelled = False
    sibling_finished = False
    sibling_started = asyncio.Event()

    async def mock_shard_boom(*, spec: ModelSpec, **_: Any) -> CallResult:
        nonlocal sibling_cancelled, sibling_finished
        if spec.model == "boom":
            await sibling_started.wait()
            raise RuntimeError("shard boom")
        sibling_started.set()
        try:
            await asyncio.sleep(5.0)
        except asyncio.CancelledError:
            sibling_cancelled = True
            raise
        finally:
            sibling_finished = True
        return CallResult(status="ok", raw_output="ok", http_status=200)

    eng_boom = SwarmEngine(budget_usd=0.0, concurrency=2, warmup=False, hedge_stragglers=False, call_fn=mock_shard_boom)
    with pytest.raises(RuntimeError, match="shard boom"):
        asyncio.run(
            asyncio.wait_for(
                eng_boom.run_batch(
                    [
                        AgentTask(item_key="s1", agent_id="a0", spec=ModelSpec("local", "boom"), system_prompt="s", user_prompt="u"),
                        AgentTask(item_key="s2", agent_id="a1", spec=ModelSpec("local", "sibling"), system_prompt="s", user_prompt="u"),
                    ]
                ),
                timeout=5.0,
            )
        )
    assert sibling_cancelled is True
    assert sibling_finished is True


def test_analysis_models_traces_edge_case_regressions(tmp_path: Path) -> None:
    """Regressions: analysis.py missing-key resilience, models.py negative token clamping, traces.py empty-string filters."""
    from fanout_engine.models import estimate_call_cost

    # 1. analysis.py section 3 missing/empty model_family and model
    recs = [
        {"item_id": "a.py", "parsed": {"findings": [{"location": "fn1", "title": "Null pointer deref in fn1"}]}},
        {"item_id": "a.py", "model": "", "model_family": "", "parsed": {"findings": [{"location": "fn2", "title": "Bounds bug in fn2"}]}},
    ]
    dis = analyze_disagreement(recs)
    assert dis["items_compared"] == 1
    assert dis["distinct_families"] == 1
    assert dis["consensus_findings"] == []

    recs_cross = [
        {"item_id": "a.py", "model": "m1", "model_family": "deepseek", "parsed": {"findings": [{"location": "fn1", "title": "Null pointer deref in fn1"}]}},
        {"item_id": "a.py", "parsed": {"findings": [{"location": "fn1", "title": "Null pointer dereference in fn1"}]}},
    ]
    dis_cross = analyze_disagreement(recs_cross)
    assert len(dis_cross["consensus_findings"]) == 1

    # 2. models.py negative token clamping
    paid = ModelSpec("deepseek", "deepseek-chat")
    assert estimate_call_cost(paid, prompt_tokens=-1000, completion_tokens=-500, cached_tokens=-100) == 0.0
    assert estimate_call_cost(paid, prompt_tokens=1_000_000, completion_tokens=-500_000, cached_tokens=0) == pytest.approx(0.27)

    # 3. traces.py empty-string filter handling (run_id="" and mode="" must NOT return all rows/runs)
    db = tmp_path / "empty_filter.db"
    with TraceStore(db) as store:
        store.register_run("r1", "map", {})
        store.record_trace(
            {
                "run_id": "r1",
                "item_key": "k1",
                "agent_id": "a0",
                "provider": "deepseek",
                "model": "deepseek-chat",
                "model_family": "deepseek",
                "status": "ok",
                "parse_ok": True,
            }
        )
        assert store.get_latest_run_id() == "r1"
        assert store.get_latest_run_id(mode="map") == "r1"
        assert store.get_latest_run_id(mode="") is None
        assert len(store.fetch_traces()) == 1
        assert len(store.fetch_traces(run_id="r1")) == 1
        assert store.fetch_traces(run_id="") == []
    assert audit_traces(db, run_id="")["total_calls"] == 0


def test_scoped_blackboard_consolidation_explicitness_and_scope_isolation(tmp_path: Path) -> None:
    """Invariant: same-scope overlaps merge (max explicitness + union sources), distinct scopes never overwrite."""
    import sqlite3

    # Emails must not be misparsed as @mentions, while @agent_id mentions are extracted cleanly
    assert extract_mentions("Ping @agent_01 and @island_2; mail dev@example.com") == ["@agent_01", "@island_2"]

    e_heur = BlackboardEntry(
        text="JWT signature check missing in verify_token",
        scope="module:auth",
        explicitness="heuristic",
        sources=["agent_00"],
        location="verify_token",
    )
    e_ver = BlackboardEntry(
        text="Verified missing JWT signature check in verify_token @agent_02",
        scope="module:auth",
        explicitness="verified",
        sources=["agent_01", "auth.py"],
        location="verify_token",
    )
    e_traced = BlackboardEntry(
        text="Missing signature check in verify_token",
        scope="module:auth",
        explicitness="traced",
        sources=["agent_03"],
        location="verify_token",
    )
    # Contradictory/identical findings in DIFFERENT scopes MUST remain isolated!
    e_other_scope = BlackboardEntry(
        text="JWT signature check missing in verify_token",
        scope="module:billing",
        explicitness="inferred",
        sources=["agent_04"],
        location="verify_token",
    )
    e_global = BlackboardEntry(
        text="JWT signature check missing in verify_token",
        scope="global",
        explicitness="inferred",
        sources=["agent_05"],
        location="verify_token",
    )

    consolidated = consolidate_blackboard_entries([e_heur, e_ver, e_traced, e_other_scope, e_global])
    assert len(consolidated) == 3  # 3 module:auth merged into 1; module:billing + global untouched!
    by_scope = {e["scope"]: e for e in consolidated}
    assert set(by_scope.keys()) == {"module:auth", "module:billing", "global"}
    auth_e = by_scope["module:auth"]
    assert auth_e["explicitness"] == "verified"
    assert "Verified missing JWT" in auth_e["text"]
    assert set(auth_e["sources"]) == {"agent_00", "agent_01", "auth.py", "agent_03"}
    assert auth_e["mentions"] == ["@agent_02"]
    assert by_scope["module:billing"]["sources"] == ["agent_04"]
    assert by_scope["global"]["sources"] == ["agent_05"]

    # Backwards-compat TraceStore schema migration on legacy DB lacking structured blackboard columns
    legacy_db = tmp_path / "legacy_bb.db"
    conn = sqlite3.connect(str(legacy_db))
    conn.executescript(
        """
        CREATE TABLE runs (run_id TEXT PRIMARY KEY, mode TEXT NOT NULL, created_at REAL NOT NULL, config_json TEXT NOT NULL, summary_json TEXT);
        CREATE TABLE traces (id INTEGER PRIMARY KEY AUTOINCREMENT, run_id TEXT NOT NULL, item_key TEXT NOT NULL, phase TEXT NOT NULL, round_or_tick INTEGER NOT NULL DEFAULT 0, agent_id TEXT NOT NULL, item_id TEXT NOT NULL DEFAULT '', provider TEXT NOT NULL, model TEXT NOT NULL, model_family TEXT NOT NULL, routed_provider TEXT NOT NULL DEFAULT '', temperature REAL NOT NULL DEFAULT 0.2, prompt_tokens INTEGER NOT NULL DEFAULT 0, cached_tokens INTEGER NOT NULL DEFAULT 0, completion_tokens INTEGER NOT NULL DEFAULT 0, latency_ms REAL NOT NULL DEFAULT 0.0, cost_usd REAL NOT NULL DEFAULT 0.0, status TEXT NOT NULL, http_status INTEGER NOT NULL DEFAULT 0, retries INTEGER NOT NULL DEFAULT 0, parse_ok INTEGER NOT NULL DEFAULT 1, raw_output TEXT NOT NULL DEFAULT '', parsed_json TEXT, error TEXT NOT NULL DEFAULT '', created_at REAL NOT NULL, UNIQUE(run_id, item_key));
        CREATE TABLE blackboard (id INTEGER PRIMARY KEY AUTOINCREMENT, run_id TEXT NOT NULL, wave INTEGER NOT NULL DEFAULT 0, item_id TEXT NOT NULL DEFAULT '', location TEXT NOT NULL DEFAULT '', summary TEXT NOT NULL, source_model TEXT NOT NULL DEFAULT '', source_family TEXT NOT NULL DEFAULT '', created_at REAL NOT NULL);
        INSERT INTO blackboard (run_id, wave, item_id, location, summary, source_model, source_family, created_at) VALUES ('old-run', 0, 'a.py', 'fn', 'Legacy summary', 'm', 'deepseek', 1.0);
        """
    )
    conn.commit()
    conn.close()

    with TraceStore(legacy_db) as store:
        old_rows = store.fetch_blackboard("old-run", limit=5)
        assert len(old_rows) == 1
        assert old_rows[0]["text"] == "Legacy summary"
        assert old_rows[0]["scope"] == "global"
        assert old_rows[0]["explicitness"] == "inferred"
        assert old_rows[0]["sources"] == []
        store.replace_blackboard("old-run", consolidated)
        new_rows = store.fetch_blackboard("old-run", limit=10)
        assert len(new_rows) == 3
        assert any(r["explicitness"] == "verified" and "@agent_02" in r["mentions"] for r in new_rows)


def test_for_you_routing_mentions_prefix_cache_and_jev_mock(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Verify For-You routing (Jev mocked + heuristic fallback), @mention bypass, and sticky prefix-cache invariance."""
    from fanout_engine import transport as tr

    # 1. Direct heuristic routing + urgent @mention guarantee even with zero lexical overlap
    recipients = [
        {"recipient_id": "r_auth", "agent_id": "agent_auth", "item_id": "auth.py", "scope": "item:auth.py", "context": "JWT token verification auth middleware"},
        {"recipient_id": "r_ui", "agent_id": "agent_ui", "item_id": "button.tsx", "scope": "item:button.tsx", "context": "CSS button padding react component"},
    ]
    entries = [
        BlackboardEntry(text="SQLite connection leak in db pool", scope="item:db.py", item_id="db.py", sources=["a0"]).to_dict(),
        BlackboardEntry(text="JWT token verification missing signature check", scope="item:auth.py", item_id="auth.py", explicitness="verified", sources=["a1"]).to_dict(),
        BlackboardEntry(text="Padding overflow in react button", scope="item:button.tsx", item_id="button.tsx", sources=["a2"]).to_dict(),
        BlackboardEntry(text="Urgent ping @agent_ui check shared secret rotation", scope="global", explicitness="traced", sources=["a3"]).to_dict(),
    ]
    inboxes, tel = route_for_you_inboxes(recipients, entries, limit=1)
    assert len(inboxes["r_auth"]) == 1 and "JWT" in inboxes["r_auth"][0]["text"]
    assert any("@agent_ui" in e["text"] for e in inboxes["r_ui"])
    assert any("react button" in e["text"] for e in inboxes["r_ui"])
    assert tel["for_you_drop_rate"] > 0.5

    # 2. End-to-end run_map with --blackboard-mode for-you --for-you-model jev --consolidate-blackboard (mocked Jev)
    static_sys = "STATIC_SYS_RULES_" + ("X" * 200)
    static_ctx = "STATIC_SHARED_CTX_" + ("Y" * 200)
    seen_map_calls: list[dict[str, Any]] = []
    jev_posts: list[dict[str, Any]] = []

    async def fake_post(session: Any, url: str, payload: dict[str, Any], headers: dict[str, str], timeout_s: float = 60.0) -> tuple[int, str, dict[str, str]]:
        if url.endswith("/systemone"):
            jev_posts.append(payload)
            st = str(payload.get("state") or "").lower()
            rec_part, _, cand_part = st.partition("=== candidate blackboard entry ===")
            is_match = ("auth.py" in rec_part and "jwt" in cand_part) or ("sql.py" in rec_part and "sql" in cand_part)
            return 200, json.dumps({
                "answers": {
                    "relevant": {"type": "noul", "noul": 0.92 if is_match else 0.08},
                    "relevance": {"type": "score", "score": 3.8 if is_match else 0.2},
                },
                "usage": {"input_tokens": 90, "output_tokens": 0, "cost": 0.000004},
            }), {}

        msgs = payload.get("messages") or []
        sys_msg = str(msgs[0]["content"]) if msgs else ""
        usr_msg = str(msgs[-1]["content"]) if msgs else ""
        seen_map_calls.append({"sys": sys_msg, "user": usr_msg})
        is_w1 = "SHARED BLACKBOARD" in usr_msg
        if "auth.py" in usr_msg:
            findings = [
                {"location": "verify_jwt", "explicitness": "inferred" if not is_w1 else "verified", "title": "Missing JWT signature check", "scope": "item:auth.py"}
            ]
        else:
            findings = [
                {"location": "run_query", "explicitness": "traced", "title": "Unescaped SQL query @auth_reviewer", "scope": "item:sql.py"}
            ]
        return 200, json.dumps({
            "choices": [{"finish_reason": "stop", "message": {"content": json.dumps({"findings": findings})}}],
            "usage": {"prompt_tokens": 300, "cached_tokens": 200, "completion_tokens": 40, "cost": 0.0001},
        }), {}

    monkeypatch.setattr(tr, "_http_post_json", fake_post)
    monkeypatch.setenv("OPENROUTER_API_KEY", "or-mock-key")
    db = tmp_path / "map_foryou.db"
    eng = SwarmEngine(run_id="map-fy", budget_usd=0.5, trace_db=db, warmup=False)
    try:
        res = asyncio.run(
            run_map(
                eng,
                models=[ModelSpec("openrouter", "deepseek/deepseek-v4.1-flash-1214")],
                prompt="Audit file",
                system_prompt=static_sys,
                shared_context=static_ctx,
                items=[
                    {"id": "auth.py", "content": "def verify_jwt(tok): pass"},
                    {"id": "sql.py", "content": "def run_query(q): pass"},
                ],
                waves=2,
                blackboard_limit=1,
                blackboard_mode="for-you",
                for_you_model="jev",
                for_you_fallback="heuristic",
                consolidate_blackboard=True,
                expect_json=True,
            )
        )
    finally:
        eng.close()

    assert jev_posts  # Jev System One endpoint was called for For-You routing
    bb = res["blackboard"]
    assert bb["blackboard_mode"] == "for-you"
    assert bb["for_you_scorer"] == "jev:typesafe/jev-1.14"
    assert bb["for_you_drop_rate"] > 0.0
    assert bb["avg_inbox_items"] <= 1.0
    assert bb["consolidated_before"] >= bb["consolidated_after"]
    # auth.py wave 1 got JWT finding (upgraded to verified), NOT SQL finding; sql.py wave 1 got SQL finding
    w1_auth = next(c for c in seen_map_calls[2:] if "auth.py" in c["user"])
    w1_sql = next(c for c in seen_map_calls[2:] if "sql.py" in c["user"])
    assert "JWT signature" in w1_auth["user"] and "Unescaped SQL" not in w1_auth["user"]
    assert "Unescaped SQL" in w1_sql["user"] and "JWT signature" not in w1_sql["user"]
    # Prefix-cache invariant: static system_prompt and shared_context are 100% immutable and FIRST!
    assert len({c["sys"] for c in seen_map_calls}) == 1
    assert all("SHARED BLACKBOARD" not in c["sys"] for c in seen_map_calls)
    assert all(c["user"].startswith(static_ctx) for c in seen_map_calls)

    # 3. Offline heuristic fallback when OPENROUTER_API_KEY is absent & for_you_fallback="heuristic" vs "none"
    monkeypatch.delenv("OPENROUTER_API_KEY", raising=False)

    async def fake_local_only(session: Any, url: str, payload: dict[str, Any], headers: dict[str, str], timeout_s: float = 60.0) -> tuple[int, str, dict[str, str]]:
        if url.endswith("/systemone"):
            raise AssertionError("System One should not be called without OPENROUTER_API_KEY")
        msgs = payload.get("messages") or []
        usr = str(msgs[-1]["content"]) if msgs else ""
        return 200, json.dumps({
            "choices": [{"finish_reason": "stop", "message": {"content": json.dumps({"findings": [{"location": "fn", "title": "auth bug" if "auth.py" in usr else "sql bug"}]})}}],
            "usage": {"prompt_tokens": 100, "cached_tokens": 0, "completion_tokens": 20, "cost": 0.0},
        }), {}

    monkeypatch.setattr(tr, "_http_post_json", fake_local_only)

    eng_fb = SwarmEngine(budget_usd=0.2, warmup=False)
    try:
        res_fb = asyncio.run(
            run_map(
                eng_fb,
                models=[ModelSpec("local", "qwen3-8b")],
                prompt="Audit",
                items=[{"id": "auth.py", "content": "auth token"}, {"id": "sql.py", "content": "sql query"}],
                waves=2,
                blackboard_limit=1,
                blackboard_mode="for-you",
                for_you_model="jev",
                for_you_fallback="heuristic",
                expect_json=True,
            )
        )
    finally:
        eng_fb.close()
    assert res_fb["blackboard"]["for_you_scorer"].endswith("->heuristic_fallback")

    eng_strict = SwarmEngine(budget_usd=0.2, warmup=False)
    try:
        with pytest.raises(RuntimeError, match="Missing API key"):
            asyncio.run(
                run_map(
                    eng_strict,
                    models=[ModelSpec("local", "qwen3-8b")],
                    prompt="Audit",
                    items=[{"id": "auth.py", "content": "auth token"}],
                    waves=2,
                    blackboard_limit=1,
                    blackboard_mode="for-you",
                    for_you_model="jev",
                    for_you_fallback="none",
                    expect_json=True,
                )
            )
    finally:
        eng_strict.close()


def test_sim_evolve_for_you_blackboard_and_cli_dry_run(tmp_path: Path, capsys: Any) -> None:
    """Verify sim and evolve --islands K support for-you routing, consolidation, prefix invariance, and CLI --dry-run."""
    import fanout as fanout_cli

    # 1. sim with for-you + @agent_01 mention + prefix invariance
    sim_seen: list[dict[str, Any]] = []

    async def mock_sim(*, agent_id: str = "", system_prompt: str, user_prompt: str, **_: Any) -> CallResult:
        sim_seen.append({"agent": agent_id or ("agent_00" if "agent_00" in user_prompt else "agent_01"), "sys": system_prompt, "user": user_prompt})
        if "agent_00" in user_prompt:
            note = "@agent_01 coordinate harvest on Gamma now"
        else:
            note = "Fortify Alpha storage vault"
        return CallResult(
            status="ok",
            raw_output=json.dumps({"action": "harvest", "target": "Gamma", "rationale": note}),
            prompt_tokens=200, completion_tokens=30, cost_usd=0.0001, http_status=200,
        )

    def resolve_tick(world: dict[str, Any], actions: dict[str, Any], tick: int) -> tuple[dict[str, Any], dict[str, Any]]:
        world["tick"] = tick + 1
        return world, {"tick": tick}

    def build_view(world: dict[str, Any], agent: dict[str, Any], tick: int) -> tuple[str, str]:
        return ("IMMUTABLE_WORLD_PREFIX", f"Private view for {agent['agent_id']} at tick {tick}")

    e_sim = SwarmEngine(budget_usd=0.5, trace_db=tmp_path / "sim_fy.db", call_fn=mock_sim, warmup=False)
    try:
        r_sim = asyncio.run(
            run_sim(
                e_sim,
                models=[ModelSpec("openrouter", "deepseek/deepseek-v4.1-flash-1214")],
                resolver={"resolve_tick": resolve_tick, "build_agent_view": build_view},
                agents=3,
                ticks=2,
                blackboard_limit=2,
                blackboard_mode="for-you",
                for_you_model="heuristic",
                consolidate_blackboard=True,
                wind_down_cue=True,
            )
        )
    finally:
        e_sim.close()

    assert r_sim["blackboard"]["blackboard_mode"] == "for-you"
    assert r_sim["blackboard"]["consolidated_before"] >= r_sim["blackboard"]["consolidated_after"]
    assert all(c["user"].startswith("IMMUTABLE_WORLD_PREFIX\n\n") for c in sim_seen)
    assert all("SHARED BLACKBOARD" not in c["sys"] for c in sim_seen)
    # agent_01 on tick 1 received @agent_01 direct mention
    t1_a1 = next(c for c in sim_seen if "agent_01 at tick 1" in c["user"])
    assert "@agent_01" in t1_a1["user"] and "URGENT MENTION" in t1_a1["user"]

    # 2. evolve --islands 2 with migrate-every 1 + for-you + consolidate-blackboard
    evo_seen: list[dict[str, Any]] = []

    async def mock_evo(*, system_prompt: str, user_prompt: str, **_: Any) -> CallResult:
        evo_seen.append({"sys": system_prompt, "user": user_prompt})
        return CallResult(
            status="ok",
            raw_output="SCORE=8.0",
            prompt_tokens=150, completion_tokens=20, cost_usd=0.0001, http_status=200,
        )

    e_evo = SwarmEngine(budget_usd=0.5, trace_db=tmp_path / "evo_fy.db", call_fn=mock_evo, warmup=False)
    try:
        r_evo = asyncio.run(
            run_evolve(
                e_evo,
                models=[
                    ModelSpec("openrouter", "deepseek/deepseek-v4.1-flash-1214"),
                    ModelSpec("openrouter", "qwen/qwen3.7-flash"),
                ],
                prompt="Optimize score",
                system_prompt="EVO_STATIC_SYS",
                shared_context="EVO_STATIC_SHARED",
                rounds=3,
                pop_size=4,
                top_k=2,
                islands=2,
                migrate_every=1,
                blackboard_limit=2,
                blackboard_mode="for-you",
                for_you_model="heuristic",
                consolidate_blackboard=True,
                eval_cmd='python3 -c "import sys; s=sys.stdin.read(); print(8.0)"',
            )
        )
    finally:
        e_evo.close()

    assert r_evo["blackboard"]["blackboard_mode"] == "for-you"
    assert r_evo["blackboard"]["consolidated_before"] >= r_evo["blackboard"]["consolidated_after"]
    assert all(c["sys"] == "EVO_STATIC_SYS" for c in evo_seen)
    assert all(c["user"].startswith("EVO_STATIC_SHARED\n\n") for c in evo_seen)
    assert any("SHARED BLACKBOARD" in c["user"] for c in evo_seen)

    # 3. CLI parser + --dry-run smoke across map, evolve, sim
    item_f = tmp_path / "items.json"
    item_f.write_text(json.dumps([{"id": "a.py", "content": "x = 1"}]), encoding="utf-8")
    resolver_p = SKILL_DIR / "examples" / "faction_sim.py"

    for cli_args in (
        ["map", "--items", str(item_f), "--prompt", "Audit", "--waves", "2", "--blackboard-mode", "for-you", "--for-you-model", "jev", "--for-you-fallback", "heuristic", "--consolidate-blackboard", "--dry-run"],
        ["evolve", "--prompt", "Opt", "--islands", "2", "--blackboard-limit", "4", "--blackboard-mode", "for-you", "--consolidate-blackboard", "--dry-run"],
        ["sim", "--resolver", f"{resolver_p}:resolve_tick", "--agents", "4", "--ticks", "2", "--blackboard-limit", "4", "--blackboard-mode", "for-you", "--consolidate-blackboard", "--dry-run"],
    ):
        assert fanout_cli.main(cli_args) == 0
        out_txt = capsys.readouterr().out
        parsed_dry = json.loads(out_txt)
        assert parsed_dry["dry_run"] is True
        assert parsed_dry["blackboard_mode"] == "for-you"
        assert parsed_dry["consolidate_blackboard"] is True
