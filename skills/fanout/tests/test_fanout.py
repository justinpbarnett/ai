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
    AIMDLimiter,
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
    dedupe_blackboard_entries,
    extract_json,
    format_audit_report,
    format_blackboard_block,
    html_to_clean_text,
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


def test_allocate_weighted_models_grouped_not_round_robin() -> None:
    panel = [
        ModelSpec("openrouter", "deepseek/deepseek-v4.1-flash-1017", weight=50),
        ModelSpec("openrouter", "qwen/qwen3.7-flash", weight=25),
        ModelSpec("openrouter", "google/gemini-2.5-flash-lite", weight=25),
    ]
    alloc = allocate_weighted_models(panel, 12)
    assert len(alloc) == 12
    assert [m.model for m in alloc[:6]] == ["deepseek/deepseek-v4.1-flash-1017"] * 6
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
    or_spec = ModelSpec("openrouter", "deepseek/deepseek-v4.1-flash-1017")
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
        ModelSpec("openrouter", "deepseek/deepseek-v4.1-flash-1017"),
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
            models=[ModelSpec("openrouter", "deepseek/deepseek-v4.1-flash-1017")],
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
        ModelSpec("openrouter", "deepseek/deepseek-v4.1-flash-1017"),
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
            "model": "openrouter:deepseek/deepseek-v4.1-flash-1017",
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
            "model": "openrouter:deepseek/deepseek-v4.1-flash-1017",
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
                models=[ModelSpec("openrouter", "deepseek/deepseek-v4.1-flash-1017")],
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
                models=[ModelSpec("openrouter", "deepseek/deepseek-v4.1-flash-1017")],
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
                "custom-mix": {"models": "deepseek/deepseek-v4.1-flash-1017:60,qwen/qwen3.7-flash:40", "judge": "google/gemini-2.5-flash-lite"},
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
                    ModelSpec("openrouter", "deepseek/deepseek-v4.1-flash-1017"),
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
                    ModelSpec("openrouter", "deepseek/deepseek-v4.1-flash-1017"),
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
                models=[ModelSpec("openrouter", "deepseek/deepseek-v4.1-flash-1017")],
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
                    ModelSpec("openrouter", "deepseek/deepseek-v4.1-flash-1017"),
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
        ModelSpec("openrouter", "deepseek/deepseek-v4.1-flash-1017"),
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
        ModelSpec("openrouter", "deepseek/deepseek-v4.1-flash-1017"),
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
                models=[ModelSpec("openrouter", "deepseek/deepseek-v4.1-flash-1017")],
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
                models=[ModelSpec("openrouter", "deepseek/deepseek-v4.1-flash-1017")],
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
                models=[ModelSpec("openrouter", "deepseek/deepseek-v4.1-flash-1017")],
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
                models=[ModelSpec("openrouter", "deepseek/deepseek-v4.1-flash-1017")],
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
        ModelSpec("openrouter", "deepseek/deepseek-v4.1-flash-1017"),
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
