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
    allocate_weighted_models,
    analyze_disagreement,
    audit_traces,
    extract_json,
    format_audit_report,
    parse_model_panel,
    parse_model_spec,
    run_best_of_n,
    run_evolve,
    run_map,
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
