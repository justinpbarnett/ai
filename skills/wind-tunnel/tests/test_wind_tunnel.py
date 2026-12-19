#!/usr/bin/env python3
"""Unit tests for wind_tunnel.py and calibrate.py (100% offline, mocked HTTP)."""

from __future__ import annotations

import argparse
import asyncio
import base64
import csv
import json
import sys
from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest

SKILL_DIR = Path(__file__).resolve().parent.parent
SCRIPTS_DIR = SKILL_DIR / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import calibrate  # noqa: E402
import multi_provider as mp  # noqa: E402
import wind_tunnel  # noqa: E402


def test_spearman_rank_corr_ties_and_monotonicity() -> None:
    assert calibrate.spearman_rank_corr([1.0, 2.0, 3.0, 4.0], [10.0, 20.0, 30.0, 40.0]) == pytest.approx(1.0)
    assert calibrate.spearman_rank_corr([1.0, 2.0, 3.0, 4.0], [40.0, 30.0, 20.0, 10.0]) == pytest.approx(-1.0)
    # Tie handling
    rho = calibrate.spearman_rank_corr([1.0, 2.0, 2.0, 4.0], [10.0, 20.0, 30.0, 40.0])
    assert 0.90 < rho < 1.0


def test_x_heavy_ranker_math_and_engagement_bait_gates() -> None:
    sig_clean = calibrate.extract_post_signals("I measured 372 tok/s vs 275 tok/s on 12 tasks.")
    assert not sig_clean["any_bait"]

    sig_bait = calibrate.extract_post_signals("Reply with your GPU! RT to win and bookmark this now!")
    assert sig_bait["bait"]["promotes_replies"]
    assert sig_bait["bait"]["promotes_shares"]
    assert sig_bait["bait"]["promotes_clicks"]

    raw_rx = [
        {
            "archetype": "silent_domain_practitioner",
            "ok": True,
            "reaction": {
                "three_sec_decision": "stop_reading",
                "p_bookmark": 0.5,
                "p_like": 0.4,
                "p_repost": 0.2,
                "p_reply": 0.3,
                "p_quote_debate": 0.1,
                "p_quote_dunk": 0.0,
                "p_share_copy_link": 0.2,
                "p_follow": 0.1,
                "p_negative": 0.0,
                "dwell_secs": 40.0,
            },
        }
    ]
    agg_clean = calibrate.aggregate_post_reactions(raw_rx, post_signals=sig_clean)
    agg_bait = calibrate.aggregate_post_reactions(raw_rx, post_signals=sig_bait)
    assert agg_clean["p_reply"] == pytest.approx(0.3)
    assert agg_bait["p_reply"] == pytest.approx(0.0)
    assert agg_bait["p_repost"] == pytest.approx(0.0)
    assert agg_bait["p_share_copy_link"] == pytest.approx(0.0)

    sc_clean = calibrate.compute_x_algo_score(agg_clean)
    sc_bait = calibrate.compute_x_algo_score(agg_bait)
    assert sc_clean["raw_score"] > sc_bait["raw_score"]
    assert sc_clean["oon_score"] == pytest.approx(sc_clean["raw_score"] * 0.75, rel=1e-3)


def test_no_lookahead_clamping() -> None:
    clamped = wind_tunnel.validate_reaction({
        "three_sec_decision": "scroll_past",
        "reaction_tag": "bookmark",
        "p_bookmark": 0.9,
        "p_repost": 0.8,
        "p_share_copy_link": 0.7,
        "p_follow": 0.6,
        "dwell_secs": 90.0,
        "trigger_line": "line 1",
        "internal_monologue": "skipped",
    })
    assert clamped["dwell_secs"] <= 3.0
    assert clamped["p_bookmark"] <= 0.02
    assert clamped["p_repost"] <= 0.01
    assert clamped["p_share_copy_link"] <= 0.01
    assert clamped["reaction_tag"] == "scroll_past"


def test_spend_guard_and_aimd_limiter() -> None:
    async def _run() -> None:
        guard = wind_tunnel.SpendGuard(max_usd=0.01)
        # Reserving up to budget without committing spend must NOT permanently latch cap_reached
        assert await guard.try_reserve(0.008)
        assert not await guard.try_reserve(0.005)
        assert not guard.cap_reached
        await guard.release(0.008, failed=False)
        assert await guard.try_reserve(0.005)
        await guard.commit(0.005, 0.011, 100, 50, 40)
        assert guard.cap_reached
        assert not await guard.try_reserve(0.001)

        limiter = wind_tunnel.AIMDLimiter(initial=50, min_conc=4, max_conc=50)
        assert limiter.limit == 40  # Strictly capped <= 40
        await limiter.acquire()
        await limiter.release(throttle=True, ok=False)
        assert limiter.limit < 40

    asyncio.run(_run())


def test_openrouter_429_and_402_in_flight_retries() -> None:
    calls = 0

    async def fake_post(session: Any, url: str, payload: dict[str, Any], headers: dict[str, str], timeout_s: float = 45.0) -> tuple[int, str, dict[str, str]]:
        nonlocal calls
        calls += 1
        if calls == 1:
            return 429, '{"error":"rate limit"}', {"retry-after": "0.01"}
        if calls == 2:
            return 402, '{"error":{"code":"openrouter_in_flight_budget"}}', {"retry-after": "0.01"}
        return 200, json.dumps({
            "usage": {"cost": 0.0001, "prompt_tokens": 500, "completion_tokens": 80, "prompt_tokens_details": {"cached_tokens": 400}},
            "choices": [{"message": {"content": json.dumps({"three_sec_decision": "stop_reading", "p_bookmark": 0.4})}}],
        }), {}

    async def _run() -> None:
        guard = wind_tunnel.SpendGuard(0.20)
        limiter = wind_tunnel.AIMDLimiter(initial=4, min_conc=1, max_conc=8)
        with patch.object(wind_tunnel, "_http_post_json", side_effect=fake_post):
            res, cost = await wind_tunnel.default_openrouter_call(
                session=None, limiter=limiter, guard=guard, api_key="k",
                model=wind_tunnel.DEFAULT_MODEL, system_prompt="sys", user_prompt="usr",
                max_tokens=100, session_key="s",
            )
            assert res is not None and res["three_sec_decision"] == "stop_reading"
            assert cost == pytest.approx(0.0001)
            assert calls == 3

            # Fatal 402 (without in_flight or retry-after) aborts immediately
            async def fatal_402(*args: Any, **kwargs: Any) -> tuple[int, str, dict[str, str]]:
                return 402, '{"error":"insufficient credits"}', {}

            with patch.object(wind_tunnel, "_http_post_json", side_effect=fatal_402):
                res2, _ = await wind_tunnel.default_openrouter_call(
                    session=None, limiter=limiter, guard=guard, api_key="k",
                    model=wind_tunnel.DEFAULT_MODEL, system_prompt="sys", user_prompt="usr",
                    max_tokens=100, session_key="s",
                )
                assert res2 is None

    asyncio.run(_run())


def test_calibrate_csv_min_guard_and_fitting(tmp_path: Path) -> None:
    csv_path = tmp_path / "posts.csv"
    rows = []
    sim_by_post: dict[str, list[dict[str, Any]]] = {}
    for i in range(15):
        views = 100 * (2**i)
        bm = i * 5
        rows.append({
            "post_id": f"p{i}",
            "text": f"Benchmark #{i}: exact delta {i*10}% across 12 runs on 24 GB GPU.",
            "impressions": views,
            "bookmarks": bm,
            "likes": bm * 2,
            "replies": i,
            "reposts": i // 2,
        })
        sim_by_post[f"p{i}"] = [
            {
                "post_id": f"p{i}",
                "archetype": "silent_domain_practitioner",
                "ok": True,
                "reaction": {
                    "three_sec_decision": "stop_reading" if i >= 5 else "scroll_past",
                    "p_bookmark": min(0.95, i * 0.06),
                    "p_like": min(0.95, i * 0.05),
                    "p_repost": min(0.8, i * 0.03),
                    "p_reply": 0.05,
                    "p_quote_debate": 0.04,
                    "p_quote_dunk": 0.01,
                    "p_share_copy_link": min(0.6, i * 0.025),
                    "p_follow": 0.05,
                    "p_negative": max(0.0, 0.2 - i * 0.02),
                    "dwell_secs": 3.0 if i < 5 else 25.0 + i * 2,
                },
            }
        ]

    with csv_path.open("w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=list(rows[0].keys()))
        writer.writeheader()
        writer.writerows(rows)

    loaded = calibrate.load_posts_file(csv_path)
    assert len(loaded) == 15

    # Below N=5 fallback
    small = calibrate.fit_calibration_profile(loaded[:3], sim_by_post)
    assert small["status"] == "insufficient_data"

    # Full 60/40 split calibration
    prof = calibrate.fit_calibration_profile(loaded, sim_by_post)
    assert prof["status"] == "calibrated"
    assert prof["train_n"] == 9
    assert prof["holdout_n"] == 6
    assert prof["after_holdout"]["rho_log_views"] >= 0.85


def test_diagnose_ab_and_staged_hillclimb_mocked(tmp_path: Path) -> None:
    bad_draft = tmp_path / "draft.md"
    bad_draft.write_text(
        "# Why I Am Building Something\n\nI hit my cloud limit today. It was bad.\n\n"
        + ("More general thoughts about workflows and engineering plans for later.\n" * 4),
        encoding="utf-8",
    )
    good_draft = tmp_path / "good.md"
    good_draft.write_text("# Faster Loops Break 24 GB GPUs (Control Data)\n\nYou hit OOMs because KV spills. Here are the 3 flags that fixed 10/12 tasks.", encoding="utf-8")
    out_file = tmp_path / "winner.md"

    assert wind_tunnel.detect_stages(bad_draft.read_text(), "auto") == ["title", "hook", "body"]
    assert wind_tunnel.detect_stages("Short tweet body only.", "auto") == ["full"]

    async def fake_caller(**kwargs: Any) -> tuple[dict[str, Any] | None, float]:
        sp = kwargs["system_prompt"]
        up = kwargs["user_prompt"]
        guard: wind_tunnel.SpendGuard = kwargs["guard"]
        await guard.commit(0.0, 0.0001, 200, 40, 150)

        if "adversarial technical claim auditor" in sp:
            if "Faster Loops" in up:
                return {"claims": [{"claim": "10/12 tasks", "verdict": "BULLETPROOF", "fix": ""}]}, 0.0001
            return {"claims": [{"claim": "It was bad", "verdict": "VULNERABLE_TO_DUNK", "fix": "Add numbers"}]}, 0.0001
        if "surgical technical editor" in sp:
            return {
                "candidates": [
                    "# Faster Loops Break 24 GB GPUs (Control Data)\n\nYou hit OOMs because KV spills. Exact 3 flags fixed 10/12 tasks.\n\n- Flag A\n- Flag B",
                ]
            }, 0.0001

        is_good = "Faster Loops" in up
        return {
            "three_sec_decision": "stop_reading" if is_good else "scroll_past",
            "reaction_tag": "bookmark" if is_good else "scroll_past",
            "p_bookmark": 0.45 if is_good else 0.01,
            "p_like": 0.40 if is_good else 0.02,
            "p_repost": 0.15 if is_good else 0.0,
            "p_reply": 0.10 if is_good else 0.01,
            "p_quote_debate": 0.05,
            "p_quote_dunk": 0.01 if is_good else 0.12,
            "p_share_copy_link": 0.18 if is_good else 0.0,
            "p_follow": 0.10 if is_good else 0.0,
            "p_negative": 0.01 if is_good else 0.15,
            "dwell_secs": 45.0 if is_good else 1.5,
            "trigger_line": "Faster Loops" if is_good else "Why I Am Building",
            "internal_monologue": "Solid proof." if is_good else "Boring diary.",
            "dunk_or_reply_text": "",
        }, 0.0001

    async def _run() -> None:
        diag = await wind_tunnel.run_diagnose_cmd(
            argparse.Namespace(
                draft=str(good_draft), model=wind_tunnel.DEFAULT_MODEL, panel_size=10,
                budget_usd=0.20, seed=1, profile=None, has_media=False, is_article=False,
                quoted_text=None, quoted_file=None, max_chars=4000, out_json=None, out_md=None,
            ),
            call_fn=fake_caller,
        )
        assert diag["metrics"]["stop_rate"] == pytest.approx(1.0)

        ab = await wind_tunnel.run_ab_cmd(
            argparse.Namespace(
                variants=[str(bad_draft), str(good_draft)], model=wind_tunnel.DEFAULT_MODEL, panel_size=10,
                budget_usd=0.20, seed=1, profile=None, has_media=False, is_article=False,
                quoted_text=None, quoted_file=None, max_chars=4000, out_json=None,
            ),
            call_fn=fake_caller,
        )
        assert ab["winner"] == str(good_draft)

        # Dummy deterministic linter verifying "#" heading exists
        lint_script = tmp_path / "dummy_lint.py"
        lint_script.write_text("import sys, pathlib; t=pathlib.Path(sys.argv[1]).read_text(); sys.exit(0 if 'Faster Loops' in t or 'Building' in t else 1)", encoding="utf-8")

        hc = await wind_tunnel.run_hillclimb_cmd(
            argparse.Namespace(
                draft=str(bad_draft), model=wind_tunnel.DEFAULT_MODEL, panel_size=10,
                budget_usd=0.30, seed=1, profile=None, has_media=False, is_article=False,
                quoted_text=None, quoted_file=None, max_chars=4000, out_json=None,
                stages="title,hook,body", rounds=1, lint_cmd=f"{sys.executable} {lint_script}",
                red_team=True, target_stop=0.70, target_bm=0.12, max_dunk=0.05, out=str(out_file),
            ),
            call_fn=fake_caller,
        )
        assert "Faster Loops" in hc["final_text"]
        assert out_file.is_file()

    asyncio.run(_run())


def test_prefix_cache_order_shared_draft_before_persona_card() -> None:
    panel = wind_tunnel.build_panel(10, seed=42)
    draft = (
        "# Prefix Cache Test Hook\n\nFirst concrete sentence on latency.\n\n"
        + ("Detailed benchmark body line repeated to ensure fold splits cleanly.\n" * 6)
    )
    sig = calibrate.extract_post_signals(draft, is_article=True)
    p1 = wind_tunnel.build_persona_user_prompt(panel[0], draft, sig, quoted_text="Quoted baseline post")
    p2 = wind_tunnel.build_persona_user_prompt(panel[5], draft, sig, quoted_text="Quoted baseline post")

    idx_fold = p1.find("=== ABOVE THE FOLD")
    idx_quoted = p1.find("=== QUOTED POST SHOWN IN CARD")
    idx_body = p1.find("=== REMAINDER OF POST")
    idx_card = p1.find("PERSONA CARD")
    assert 0 <= p1.find("POST METADATA:") < idx_fold < idx_quoted < idx_body < idx_card
    # Entire draft/metadata prefix must match byte-for-byte across distinct personas
    assert p1[:idx_card] == p2[: p2.find("PERSONA CARD")]


def test_distribution_index_no_saturation_above_15_and_spearman_invariance() -> None:
    pts = [
        {"stop_rate": 0.35, "p_bookmark": 0.05, "p_like": 0.05, "p_repost": 0.01, "p_reply": 0.02, "p_quote_debate": 0.01, "p_quote_dunk": 0.01, "p_share_copy_link": 0.02, "p_follow": 0.01, "p_negative": 0.03, "dwell_log": 1.8, "has_media": 0.0, "is_article": 0.0, "has_external_url": 0.0},
        {"stop_rate": 0.65, "p_bookmark": 0.20, "p_like": 0.15, "p_repost": 0.06, "p_reply": 0.05, "p_quote_debate": 0.02, "p_quote_dunk": 0.01, "p_share_copy_link": 0.10, "p_follow": 0.04, "p_negative": 0.01, "dwell_log": 2.9, "has_media": 0.0, "is_article": 0.0, "has_external_url": 0.0},
        {"stop_rate": 0.90, "p_bookmark": 0.70, "p_like": 0.40, "p_repost": 0.25, "p_reply": 0.10, "p_quote_debate": 0.08, "p_quote_dunk": 0.0, "p_share_copy_link": 0.45, "p_follow": 0.12, "p_negative": 0.0, "dwell_log": 3.5, "has_media": 1.0, "is_article": 0.0, "has_external_url": 0.0},
        {"stop_rate": 0.95, "p_bookmark": 0.90, "p_like": 0.60, "p_repost": 0.40, "p_reply": 0.20, "p_quote_debate": 0.12, "p_quote_dunk": 0.0, "p_share_copy_link": 0.70, "p_follow": 0.25, "p_negative": 0.0, "dwell_log": 4.0, "has_media": 1.0, "is_article": 1.0, "has_external_url": 0.0},
        {"stop_rate": 1.00, "p_bookmark": 1.00, "p_like": 0.85, "p_repost": 0.70, "p_reply": 0.35, "p_quote_debate": 0.20, "p_quote_dunk": 0.0, "p_share_copy_link": 0.95, "p_follow": 0.45, "p_negative": 0.0, "dwell_log": 4.4, "has_media": 1.0, "is_article": 1.0, "has_external_url": 0.0},
    ]
    scores = [calibrate.compute_x_algo_score(f) for f in pts]
    raws = [s["raw_score"] for s in scores]
    dists = [s["distribution_index"] for s in scores]
    # Point 2 (~14-16 raw) and point 4 (~22+ raw) must preserve strong index separation without saturation
    assert 13.0 <= raws[2] <= 17.5
    assert raws[4] >= 21.0
    assert dists[2] < 88.0
    assert dists[4] - dists[2] >= 12.0
    # Strict rank invariance vs log_views
    log_views = [6.0, 8.2, 10.1, 11.4, 13.0]
    assert calibrate.spearman_rank_corr(raws, log_views) == pytest.approx(calibrate.spearman_rank_corr(dists, log_views))


def test_engagement_bait_no_false_positives_on_tech_prose_and_quotes() -> None:
    prose = (
        "During AST lowering we emit comment clones across basic blocks and inspect comment blocks.\n"
        "Analytical guides often audit phrases like \"bookmark this\", 'don't scroll past', "
        "`read till the end`, or \"reply with your GPU\" without triggering penalties."
    )
    sig_prose = calibrate.extract_post_signals(prose)
    assert not sig_prose["any_bait"]
    assert not sig_prose["bait"]["promotes_replies"]
    assert not sig_prose["bait"]["promotes_clicks"]
    assert not sig_prose["bait"]["promotes_shares"]

    # Real unquoted imperative CTAs still trigger
    assert calibrate.detect_engagement_bait('Comment "GUIDE" below for the script!')["promotes_replies"]
    assert calibrate.detect_engagement_bait("Comment AGENT for the link")["promotes_replies"]
    assert calibrate.detect_engagement_bait("Drop a comment below")["promotes_replies"]
    assert calibrate.detect_engagement_bait("Bookmark this thread before tonight")["promotes_clicks"]


def test_split_fold_and_body_threads_and_bare_title() -> None:
    short_thread = "Post 1 hook under 120 chars.\n---\nPost 2 contains full code and benchmarks."
    fold, body = wind_tunnel.split_fold_and_body(short_thread)
    assert fold == "Post 1 hook under 120 chars."
    assert body.startswith("---")
    assert "Post 2" not in fold

    very_short_thread = "Hook 1\n---\nTweet 2"
    f2, b2 = wind_tunnel.split_fold_and_body(very_short_thread)
    assert f2 == "Hook 1"
    assert b2 == "---\nTweet 2"

    frontmatter_article = "---\ntitle: Bench\n---\n# Heading\nLine 1\nLine 2\n" + ("Detail sentence.\n" * 15)
    f_fm, b_fm = wind_tunnel.split_fold_and_body(frontmatter_article)
    assert "# Heading" in f_fm
    assert "Detail sentence." in b_fm

    bare_title = "# Just A Title Candidate"
    f_title, b_title = wind_tunnel.split_fold_and_body(bare_title)
    assert f_title == bare_title
    assert b_title == ""
    panel = wind_tunnel.build_panel(4, seed=7)
    prompt = wind_tunnel.build_persona_user_prompt(panel[0], bare_title, calibrate.extract_post_signals(bare_title))
    assert "(no body below fold)" not in prompt
    assert "=== REMAINDER OF POST" not in prompt


def test_hillclimb_long_article_warnings_strict_lint_drop_reasons_and_redteam(tmp_path: Path, capsys: Any) -> None:
    # Lint script outputting WARN with exit 0, and failing on 'FORBIDDEN_TOKEN'
    lint_script = tmp_path / "warn_lint.py"
    lint_script.write_text(
        "import sys, pathlib\n"
        "t = pathlib.Path(sys.argv[1]).read_text()\n"
        "if 'FORBIDDEN_TOKEN' in t:\n"
        "    print('FAIL: banned token found')\n"
        "    sys.exit(1)\n"
        "print('[PASS] mode=thread\\n  WARN: trim Tweet 2 closer to 240 chars')\n",
        encoding="utf-8",
    )
    lint_cmd = f"{sys.executable} {lint_script}"
    assert wind_tunnel.run_lint_command(lint_cmd, "Clean post", strict_lint=False)[0] is True
    assert wind_tunnel.run_lint_command(lint_cmd, "Clean post", strict_lint=True)[0] is False

    long_draft = tmp_path / "long_article.md"
    long_text = (
        "# Weak Opening Title\n\nHook line.\n---\n"
        + ("Empirical latency benchmark row on local workloads. " * 130)
        + "\nTAIL_CLAIM_999"
    )
    assert len(long_text) > 6200
    long_draft.write_text(long_text, encoding="utf-8")
    hc_json = tmp_path / "hc.json"

    observed: dict[str, Any] = {"redteam_lens": [], "rewrite_max_tokens": [], "rewrite_user_prompts": []}

    async def fake_caller(**kwargs: Any) -> tuple[dict[str, Any] | None, float]:
        sp = kwargs["system_prompt"]
        up = kwargs["user_prompt"]
        guard: wind_tunnel.SpendGuard = kwargs["guard"]
        await guard.commit(0.0, 0.0001, 200, 40, 150)

        if "adversarial technical claim auditor" in sp:
            observed["redteam_lens"].append(len(up))
            return {
                "claims": [
                    {"claim": "TAIL_CLAIM_999", "verdict": "BULLETPROOF" if "GOOD_CLEAN" in up else "VULNERABLE_TO_DUNK", "fix": ""}
                ]
            }, 0.0001
        if "surgical technical editor" in sp:
            observed["rewrite_max_tokens"].append(kwargs["max_tokens"])
            observed["rewrite_user_prompts"].append(up)
            return {
                "candidates": [
                    "# FORBIDDEN_TOKEN Candidate\n\n" + long_text,  # lint-dropped
                    "# NOISY_NEGATIVE Candidate\n\n" + long_text,  # high raw, spikes p_negative -> rejected
                    "# GOOD_CLEAN Benchmarks\n\nYou lose 2x throughput to stale cache ordering.\n---\n" + long_text,
                ]
            }, 0.0001

        is_good = "GOOD_CLEAN" in up
        is_noisy = "NOISY_NEGATIVE" in up
        return {
            "three_sec_decision": "stop_reading" if (is_good or is_noisy) else "scroll_past",
            "reaction_tag": "cringe_dunk" if is_noisy else ("bookmark" if is_good else "scroll_past"),
            "p_bookmark": 0.90 if is_noisy else (0.50 if is_good else 0.01),
            "p_like": 0.80 if is_noisy else (0.40 if is_good else 0.02),
            "p_repost": 0.50 if is_noisy else (0.20 if is_good else 0.0),
            "p_reply": 0.15 if is_good else 0.02,
            "p_quote_debate": 0.05,
            "p_quote_dunk": 0.01 if is_good else (0.04 if is_noisy else 0.12),
            "p_share_copy_link": 0.40 if is_noisy else (0.22 if is_good else 0.0),
            "p_follow": 0.15 if is_good else 0.0,
            "p_negative": 0.25 if is_noisy else (0.01 if is_good else 0.03),
            "dwell_secs": 45.0 if (is_good or is_noisy) else 2.0,
            "trigger_line": "Hook",
            "internal_monologue": "Clear data" if is_good else "Too negative",
            "dunk_or_reply_text": "",
        }, 0.0001

    # Also test generate_rewrites returning >= 3? Run with n_candidates via accept_hillclimb_candidate + run_hillclimb_cmd
    # Note generate_rewrites slices [:2], so test lint drop + p_negative rejection explicitly across accept helper AND run_hillclimb_cmd!
    ok_neg, msg_neg = wind_tunnel.accept_hillclimb_candidate(
        {"raw_score": 10.0, "p_quote_dunk": 0.01, "p_negative": 0.01},
        {"raw_score": 14.0, "p_quote_dunk": 0.02, "p_negative": 0.20},
        max_dunk=0.05,
        max_neg=0.06,
    )
    assert not ok_neg and "p_negative" in msg_neg

    async def fake_caller_2cand(**kwargs: Any) -> tuple[dict[str, Any] | None, float]:
        res, c = await fake_caller(**kwargs)
        if isinstance(res, dict) and "candidates" in res:
            return {"candidates": [res["candidates"][0], res["candidates"][2]]}, c
        return res, c

    res = asyncio.run(
        wind_tunnel.run_hillclimb_cmd(
            argparse.Namespace(
                draft=str(long_draft), model=wind_tunnel.DEFAULT_MODEL, panel_size=8,
                budget_usd=0.50, seed=3, profile=None, has_media=False, is_article=True,
                quoted_text=None, quoted_file=None, max_chars=16000, out_json=str(hc_json),
                stages="body", rounds=1, lint_cmd=lint_cmd, strict_lint=False,
                red_team=True, target_stop=0.95, target_bm=0.80, max_dunk=0.05, max_neg=0.06, out=None,
            ),
            call_fn=fake_caller_2cand,
        )
    )
    err_out = capsys.readouterr().err
    # Red-team received full >6200-char text (NOT truncated at 5000)
    assert all(n > 6200 for n in observed["redteam_lens"])
    # Rewrite caller received max_tokens >= 6000 AND received WARN text + thread constraints even though initial lint passed
    assert observed["rewrite_max_tokens"] and observed["rewrite_max_tokens"][0] >= 6000
    assert "WARN: trim Tweet 2 closer to 240 chars" in observed["rewrite_user_prompts"][0]
    assert "'---' thread dividers" in observed["rewrite_user_prompts"][0]
    # Lint-failing candidate dropped with logged reason
    assert "dropped (lint)" in err_out
    assert any("dropped (lint)" in r for h in res["history"] for r in h["dropped_reasons"])
    # Clean candidate won and out_json includes full red_team_claims
    assert "GOOD_CLEAN" in res["final_text"]
    saved = json.loads(hc_json.read_text(encoding="utf-8"))
    assert len(saved["red_team_claims"]) == 1
    assert saved["red_team_claims"][0]["claim"] == "TAIL_CLAIM_999"

    # End-to-end negative-feedback gate inside run_hillclimb_cmd rejects high-raw_score but high-p_negative candidates
    async def fake_caller_noisy_only(**kwargs: Any) -> tuple[dict[str, Any] | None, float]:
        res, c = await fake_caller(**kwargs)
        if isinstance(res, dict) and "candidates" in res:
            return {"candidates": [res["candidates"][1]]}, c
        return res, c

    hc_neg = asyncio.run(
        wind_tunnel.run_hillclimb_cmd(
            argparse.Namespace(
                draft=str(long_draft), model=wind_tunnel.DEFAULT_MODEL, panel_size=8,
                budget_usd=0.50, seed=4, profile=None, has_media=False, is_article=True,
                quoted_text=None, quoted_file=None, max_chars=16000, out_json=None,
                stages="body", rounds=1, lint_cmd=None, strict_lint=False,
                red_team=False, target_stop=0.95, target_bm=0.80, max_dunk=0.05, max_neg=0.06, out=None,
            ),
            call_fn=fake_caller_noisy_only,
        )
    )
    assert "NOISY_NEGATIVE" not in hc_neg["final_text"]
    assert any("p_negative" in r for h in hc_neg["history"] for r in h["dropped_reasons"])


def test_ab_out_json_completeness_and_ceiling_winner_ranking(tmp_path: Path) -> None:
    edgy = tmp_path / "edgy.md"
    clean = tmp_path / "clean.md"
    edgy.write_text("# EDGY_ARM High Score High Dunk\n\nControversial claim.", encoding="utf-8")
    clean.write_text("# CLEAN_ARM Balanced Proof\n\nConcrete benchmark table.", encoding="utf-8")
    out_json = tmp_path / "ab.json"

    async def fake_caller(**kwargs: Any) -> tuple[dict[str, Any] | None, float]:
        up = kwargs["user_prompt"]
        guard: wind_tunnel.SpendGuard = kwargs["guard"]
        await guard.commit(0.0, 0.0001, 200, 40, 150)
        is_edgy = "EDGY_ARM" in up
        return {
            "three_sec_decision": "stop_reading",
            "reaction_tag": "cringe_dunk" if is_edgy else "bookmark",
            "p_bookmark": 0.65 if is_edgy else 0.45,
            "p_like": 0.50 if is_edgy else 0.35,
            "p_repost": 0.20,
            "p_reply": 0.10,
            "p_quote_debate": 0.05,
            "p_quote_dunk": 0.14 if is_edgy else 0.01,
            "p_share_copy_link": 0.35 if is_edgy else 0.22,
            "p_follow": 0.10,
            "p_negative": 0.02,
            "dwell_secs": 45.0,
            "trigger_line": "Hook",
            "internal_monologue": "Missing controls" if is_edgy else "Useful",
            "dunk_or_reply_text": "No baseline control" if is_edgy else "",
        }, 0.0001

    ab = asyncio.run(
        wind_tunnel.run_ab_cmd(
            argparse.Namespace(
                variants=[str(edgy), str(clean)], model=wind_tunnel.DEFAULT_MODEL, panel_size=10,
                budget_usd=0.20, seed=2, profile=None, has_media=False, is_article=False,
                quoted_text=None, quoted_file=None, max_chars=16000, out_json=str(out_json),
                max_dunk=0.05, max_neg=0.05,
            ),
            call_fn=fake_caller,
        )
    )
    assert ab["winner"] == str(clean)
    saved = json.loads(out_json.read_text(encoding="utf-8"))
    assert len(saved["arms"]) == 2
    for arm in saved["arms"]:
        assert arm["per_archetype"]
        assert "sample_dunks_and_replies" in arm
    assert saved["arms"][0]["sample_dunks_and_replies"]  # edgy arm preserves dunk comments


def test_default_max_chars_16000_and_loud_truncation_warning(tmp_path: Path, capsys: Any) -> None:
    parser = wind_tunnel.build_parser()
    assert parser.parse_args(["diagnose", "a.md"]).max_chars == 16000
    assert parser.parse_args(["ab", "a.md", "b.md"]).max_chars == 16000
    assert parser.parse_args(["hillclimb", "a.md"]).max_chars == 16000

    draft = tmp_path / "long.md"
    draft.write_text("X" * 300, encoding="utf-8")

    async def fake_caller(**kwargs: Any) -> tuple[dict[str, Any] | None, float]:
        guard: wind_tunnel.SpendGuard = kwargs["guard"]
        await guard.commit(0.0, 0.0001, 100, 20, 80)
        return {
            "three_sec_decision": "scroll_past", "reaction_tag": "scroll_past",
            "p_bookmark": 0.0, "p_like": 0.0, "p_repost": 0.0, "p_reply": 0.0,
            "p_quote_debate": 0.0, "p_quote_dunk": 0.0, "p_share_copy_link": 0.0,
            "p_follow": 0.0, "p_negative": 0.05, "dwell_secs": 2.0,
            "trigger_line": "X", "internal_monologue": "Skip", "dunk_or_reply_text": "",
        }, 0.0001

    res = asyncio.run(
        wind_tunnel.run_diagnose_cmd(
            argparse.Namespace(
                draft=str(draft), model=wind_tunnel.DEFAULT_MODEL, panel_size=4,
                budget_usd=0.20, seed=5, profile=None, has_media=False, is_article=False,
                quoted_text=None, quoted_file=None, max_chars=120, out_json=None, out_md=None,
            ),
            call_fn=fake_caller,
        )
    )
    caps = capsys.readouterr()
    assert "WARNING:" in caps.err and "truncated from 300 to 120 chars" in caps.err
    assert "WARNING:" in caps.out
    assert res["truncated"] is True
    assert res["orig_chars"] == 300


def test_staged_detection_and_deterministic_slice_stitching() -> None:
    thread_txt = (
        "Post 1 lead hook on isolated sandboxes.\n---\n"
        "Post 2 deep-dive config flags.\n---\n"
        "Post 3 benchmark receipts and checks."
    )
    assert wind_tunnel.detect_stages(thread_txt, "auto") == ["lead", "thread"]
    assert wind_tunnel.detect_stages(thread_txt, "auto", staged="off") == ["full"]

    article_txt = (
        "# Old Headline\n\nOpening paragraph 1.\n\nOpening paragraph 2.\n\n"
        "## Section One\n\nBody table and code.\n\n---\n\nFooter section."
    )
    assert wind_tunnel.detect_stages(article_txt, "auto") == ["title", "hook", "body"]
    assert wind_tunnel.detect_stages(article_txt, "auto", staged="thread") == ["lead", "thread"]

    # Title stage mutates only `# Title`, preserving hook and body verbatim.
    stitched_title = wind_tunnel.stitch_stage_candidate("title", "New Crisp Headline", article_txt)
    assert stitched_title.startswith("# New Crisp Headline\n\nOpening paragraph 1.")
    assert "## Section One\n\nBody table and code." in stitched_title

    # Hook stage mutates only opening hook, keeping locked `# Title` and `## Section One`.
    stitched_hook = wind_tunnel.stitch_stage_candidate("hook", "Sharp reader hook line.", stitched_title)
    assert stitched_hook.startswith("# New Crisp Headline\n\nSharp reader hook line.\n\n## Section One")
    assert "Footer section." in stitched_hook

    # Lead stage mutates only Post 1; Thread stage locks Post 1 and updates Posts 2..N.
    stitched_lead = wind_tunnel.stitch_stage_candidate("lead", "Locked Post 1 hook.", thread_txt)
    assert stitched_lead.startswith("Locked Post 1 hook.\n---\nPost 2")
    stitched_thread = wind_tunnel.stitch_stage_candidate(
        "thread", "Updated Post 2.\n---\nUpdated Post 3.", stitched_lead
    )
    assert stitched_thread == "Locked Post 1 hook.\n---\nUpdated Post 2.\n---\nUpdated Post 3."


def test_repeatable_gate_cmd_json_warn_and_corrective_retry(tmp_path: Path) -> None:
    gate1 = tmp_path / "gate_json.py"
    gate1.write_text(
        "import json, sys, pathlib\n"
        "t = pathlib.Path(sys.argv[1]).read_text()\n"
        "fails = ['exceeds 280 chars'] if 'TOO_LONG' in t else []\n"
        "warns = ['FK Grade 7.9'] if 'DENSE_PROSE' in t else []\n"
        "print(json.dumps({'ok': not fails, 'fails': fails, 'warns': warns}))\n"
        "sys.exit(0 if not fails else 1)\n",
        encoding="utf-8",
    )
    gate2 = tmp_path / "gate_opsec.py"
    gate2.write_text(
        "import sys, pathlib\n"
        "t = pathlib.Path(sys.argv[1]).read_text()\n"
        "if 'BAD_SECRET' in t:\n"
        "    print('FAIL: secret found')\n"
        "    sys.exit(1)\n"
        "print('PASS: clean')\n",
        encoding="utf-8",
    )
    cmds = [f"{sys.executable} {gate1}", f"{sys.executable} {gate2}"]
    assert wind_tunnel.run_gate_commands(cmds, "Clean prose", strict_lint=True)[0] is True
    assert wind_tunnel.run_gate_commands(cmds, "DENSE_PROSE", strict_lint=False)[0] is True
    assert wind_tunnel.run_gate_commands(cmds, "DENSE_PROSE", strict_lint=True)[0] is False
    ok_fail, msg_fail = wind_tunnel.run_gate_commands(cmds, "TOO_LONG BAD_SECRET", strict_lint=False)
    assert ok_fail is False and "exceeds 280 chars" in msg_fail and "secret found" in msg_fail

    # Thread hillclimb where Round 1 initially generates failing candidates, triggering 1 corrective retry!
    thread_draft = tmp_path / "thread.md"
    thread_draft.write_text("Weak Post 1 opener.\n---\nPost 2 baseline.\n---\nPost 3 baseline.", encoding="utf-8")

    seen_retries: list[str] = []
    rewrite_calls = 0

    async def fake_caller(**kwargs: Any) -> tuple[dict[str, Any] | None, float]:
        nonlocal rewrite_calls
        sp = kwargs["system_prompt"]
        up = kwargs["user_prompt"]
        guard: wind_tunnel.SpendGuard = kwargs["guard"]
        await guard.commit(0.0, 0.0001, 150, 30, 120)

        if "adversarial technical claim auditor" in sp:
            return {"claims": [{"claim": "baseline", "verdict": "BULLETPROOF", "fix": ""}]}, 0.0001
        if "surgical technical editor" in sp:
            rewrite_calls += 1
            if "CORRECTIVE RETRY REQUIREMENT" in up:
                seen_retries.append(up)
                if "STAGE: LEAD" in up:
                    return {"candidates": ["GOOD_LEAD Concrete sandbox hook under 280 chars."]}, 0.0001
                return {"candidates": ["GOOD_THREAD Post 2 receipt.\n---\nGOOD_THREAD Post 3 checklist."]}, 0.0001
            # First attempt intentionally fails gate1 / gate2
            return {"candidates": ["TOO_LONG BAD_SECRET bad draft candidate."]}, 0.0001

        is_good_lead = "GOOD_LEAD" in up
        is_good_thread = "GOOD_THREAD" in up
        return {
            "three_sec_decision": "stop_reading" if (is_good_lead or is_good_thread) else "scroll_past",
            "reaction_tag": "bookmark" if (is_good_lead or is_good_thread) else "scroll_past",
            "p_bookmark": 0.65 if is_good_thread else (0.45 if is_good_lead else 0.02),
            "p_like": 0.40, "p_repost": 0.20, "p_reply": 0.10, "p_quote_debate": 0.05,
            "p_quote_dunk": 0.01 if (is_good_lead or is_good_thread) else 0.08,
            "p_share_copy_link": 0.35 if is_good_thread else (0.20 if is_good_lead else 0.01),
            "p_follow": 0.12,
            "p_negative": 0.01 if (is_good_lead or is_good_thread) else 0.07,
            "dwell_secs": 45.0 if is_good_thread else 12.0,
            "trigger_line": "GOOD_LEAD" if is_good_lead else "Weak",
            "internal_monologue": "Useful." if is_good_lead else "Skip.",
            "dunk_or_reply_text": "",
        }, 0.0001

    hc = asyncio.run(
        wind_tunnel.run_hillclimb_cmd(
            argparse.Namespace(
                draft=str(thread_draft), model=wind_tunnel.DEFAULT_MODEL, panel_size=6,
                budget_usd=0.50, seed=11, profile=None, has_media=False, is_article=False,
                quoted_text=None, quoted_file=None, max_chars=16000, out_json=None,
                staged="auto", stages="auto", rounds=1, patience=2, candidates=2,
                holdout_panel_size=10, gate_cmd=cmds, lint_cmd=None, auto_lint=False,
                strict_lint=True, red_team=True, target_stop=0.90, target_bm=0.55,
                min_raw=14.0, min_copy_link=0.25, max_dunk=0.03, max_neg=0.03, max_vuln=0, out=None,
            ),
            call_fn=fake_caller,
        )
    )
    assert hc["stages"] == ["lead", "thread"]
    assert seen_retries  # corrective retry actually fired with gate errors!
    assert "exceeds 280 chars" in seen_retries[0] and "secret found" in seen_retries[0]
    assert "GOOD_LEAD" in hc["final_text"] and "GOOD_THREAD" in hc["final_text"]
    assert hc["holdout_metrics"] is not None and hc["holdout_metrics"]["n_valid"] == 10.0
    assert hc["holdout_targets_passed"] is True
    assert hc["goodhart_gap"] is not None


def test_paired_panel_patience_ceiling_fix_and_unseen_holdout_seed(tmp_path: Path) -> None:
    # Distinct seeds must generate distinct persona trait combinations (not just years_exp).
    p_a = wind_tunnel.build_panel(20, seed=101)
    p_b = wind_tunnel.build_panel(20, seed=101 + 100003)
    sigs_a = [(p.platform_context, p.role, p.self_report, p.attention_budget, p.years_exp) for p in p_a]
    sigs_b = [(p.platform_context, p.role, p.self_report, p.attention_budget, p.years_exp) for p in p_b]
    assert sigs_a != sigs_b

    # Candidate fixing ceiling violation (p_quote_dunk > max_dunk) must be accepted even if raw_score dips slightly.
    ok_fix, msg_fix = wind_tunnel.accept_hillclimb_candidate(
        {"raw_score": 18.4, "p_quote_dunk": 0.045, "p_negative": 0.02},
        {"raw_score": 17.5, "p_quote_dunk": 0.025, "p_negative": 0.02},
        max_dunk=0.03,
        max_neg=0.05,
    )
    assert ok_fix and "ceiling" in msg_fix

    # Plateau patience=1 stops early before exhausting max_rounds=4 when candidates do not beat champion.
    post = tmp_path / "flat.md"
    post.write_text("Flat baseline post with stable metrics.", encoding="utf-8")
    rewrite_n = 0

    async def flat_caller(**kwargs: Any) -> tuple[dict[str, Any] | None, float]:
        nonlocal rewrite_n
        sp = kwargs["system_prompt"]
        guard: wind_tunnel.SpendGuard = kwargs["guard"]
        await guard.commit(0.0, 0.0001, 100, 20, 80)
        if "surgical technical editor" in sp:
            rewrite_n += 1
            return {"candidates": [f"Candidate {rewrite_n} flat variant."]}, 0.0001
        return {
            "three_sec_decision": "stop_reading", "reaction_tag": "bookmark",
            "p_bookmark": 0.30, "p_like": 0.25, "p_repost": 0.10, "p_reply": 0.05,
            "p_quote_debate": 0.03, "p_quote_dunk": 0.01, "p_share_copy_link": 0.15,
            "p_follow": 0.05, "p_negative": 0.01, "dwell_secs": 25.0,
            "trigger_line": "Flat", "internal_monologue": "Okay.", "dunk_or_reply_text": "",
        }, 0.0001

    res = asyncio.run(
        wind_tunnel.run_hillclimb_cmd(
            argparse.Namespace(
                draft=str(post), model=wind_tunnel.DEFAULT_MODEL, panel_size=4,
                budget_usd=0.50, seed=7, profile=None, has_media=False, is_article=False,
                quoted_text=None, quoted_file=None, max_chars=16000, out_json=None,
                staged="off", stages="auto", rounds=4, patience=1, candidates=1,
                holdout_panel_size=0, gate_cmd=[], lint_cmd=None, auto_lint=False,
                strict_lint=False, red_team=False, target_stop=0.90, target_bm=0.80,
                min_raw=None, min_copy_link=None, max_dunk=0.05, max_neg=0.05, max_vuln=0, out=None,
            ),
            call_fn=flat_caller,
        )
    )
    assert rewrite_n == 1  # stopped after 1 non-improving round instead of 4!
    assert res["history"][-1]["action"] == "no_change"


@pytest.mark.parametrize("phrase", [
    "Wait UNTIL the end", "watch till the end", "watch until the end", "stop   scrolling",
    "nobody is talking about", "no one is talking about", "this changes everything",
    "you won't believe", "you won\u2019t believe",
])
def test_b2c_engagement_bait_across_drafts(phrase: str) -> None:
    proof = "I cut p99 latency from 80 ms to 32 ms by batching writes."
    for fmt, draft in (
        ("post", proof),
        ("article", f"# Batching writes\n\n{proof}"),
        ("thread", f"{proof}\n---\nI replayed the same trace twice."),
    ):
        assert wind_tunnel.detect_goodhart_flags(draft, fmt=fmt) == []
        assert "b2c_engagement_bait" in wind_tunnel.detect_goodhart_flags(f"{draft}\n\n{phrase}", fmt=fmt)


def test_simulator_fold_and_send_test() -> None:
    prompt = wind_tunnel.simulator_system_prompt()
    fold = prompt.split("2. STRICT NO-LOOKAHEAD")[1].split("3. INDEPENDENT")[0]
    assert "concrete proof receipt" in fold and "open-loop curiosity" in fold and "payoff" in fold
    assert "Scroll past B2C TikTok/Shorts bait" in fold
    for phrase in ("wait until the end", "stop scrolling", "nobody is talking about",
                   "this changes everything", "you won't believe"):
        assert phrase in fold
    share = next(line for line in prompt.splitlines() if "`p_share_copy_link`:" in line)
    assert "One-sentence Slack/Discord 'Send' test" in share
    assert "Staff engineer" in share and "one clear sentence" in share


@pytest.mark.parametrize("stage,fmt,voice", [
    ("body", "article", ""), ("body", "long_post", ""), ("body", "article", "story"),
    ("thread", "thread", ""), ("body", "article", "essay"), ("full", "post", ""),
])
def test_rewrite_causality_and_payoff(stage: str, fmt: str, voice: str) -> None:
    prompts = []

    async def call_fn(**kwargs: Any):
        prompts.append(kwargs["user_prompt"])
        return {"candidates": []}, 0.0

    draft = "I batched writes to cut latency."
    if stage == "thread":
        draft += "\n---\nThe trace showed a new bottleneck."
    metrics = dict.fromkeys(("stop_rate", "p_bookmark", "p_quote_dunk", "p_negative", "distribution_index", "raw_score"), 0.0)
    asyncio.run(wind_tunnel.generate_rewrites(
        stage, draft, {"metrics": metrics}, lint_feedback="", api_key="", guard=wind_tunnel.SpendGuard(0.1),
        model="mock", caller=call_fn, n_candidates=1, is_article=fmt == "article", voice_mode=voice, draft_format=fmt,
    ))
    instruction = prompts[0].split("INSTRUCTION: ")[1].splitlines()[0]
    if voice == "essay" or fmt == "post":
        assert "Chekhov" not in instruction and "causality" not in instruction
        return
    assert "'but'/'therefore' causality" in instruction
    assert "prune zero-information " + ("beats" if stage == "thread" else "paragraphs") in instruction
    assert "setups without a payoff (Chekhov)" in instruction


def test_calibrated_temperature_title_only_and_goodhart_detector() -> None:
    parser = wind_tunnel.build_parser()
    assert parser.parse_args(["diagnose", "a.md"]).temperature == pytest.approx(0.2)
    assert parser.parse_args(["ab", "a.md", "b.md"]).temperature == pytest.approx(0.2)
    hc_args = parser.parse_args([
        "hillclimb", "a.md", "--staged", "thread", "--min-raw", "19.5",
        "--min-stop", "0.90", "--min-bm", "0.60", "--min-copy-link", "0.35",
        "--max-vuln", "0", "--patience", "2", "--holdout-panel-size", "60",
        "--gate-cmd", "echo ok", "--gate-cmd", "echo ok2",
    ])
    assert hc_args.staged == "thread"
    assert hc_args.min_raw == pytest.approx(19.5)
    assert hc_args.target_stop == pytest.approx(0.90)
    assert hc_args.target_bm == pytest.approx(0.60)
    assert hc_args.min_copy_link == pytest.approx(0.35)
    assert hc_args.holdout_panel_size == 60
    assert len(hc_args.gate_cmd) == 2

    panel = wind_tunnel.build_panel(2, seed=9)
    sig = calibrate.extract_post_signals("# Bold Headline")
    prompt = wind_tunnel.build_persona_user_prompt(panel[0], "# Bold Headline", sig, title_only=True)
    assert "TITLE-ONLY EVALUATION" in prompt
    assert "(no body below fold)" not in prompt

    cliche_draft = (
        "# How 1,171 Agents Cut 730 Bugs to 16 Real Bugs for $0.345\n\n"
        "Ask an LLM to audit your code, and it guesses.\n\nCopy this 3-part loop:\n1. A\n2. B\n3. C"
    )
    flags = wind_tunnel.detect_goodhart_flags(cliche_draft)
    assert any("number_stuffed_title" in f for f in flags)
    assert "formulaic_opener_your_ai" in flags
    assert "formulaic_closer_copy_loop" in flags

    clean_draft = "# Why Sandboxes Leak ~/.ssh\n\nClaude Code Read bypasses bash isolation.\n\nPut rules in the OS."
    assert wind_tunnel.detect_goodhart_flags(clean_draft) == []


def test_staged_monotonic_lint_progression_under_strict_lint(tmp_path: Path) -> None:
    """Early slice stages must not be blocked by un-edited body lint fails, and body must climb (fails, warns) monotonically."""
    # Gate script checking body-level tokens (BODY_FAIL, BODY_WARN) + slice-level token (SLICE_FAIL)
    gate = tmp_path / "staged_gate.py"
    gate.write_text(
        "import json, sys, pathlib\n"
        "t = pathlib.Path(sys.argv[1]).read_text()\n"
        "fails = []\n"
        "warns = []\n"
        "if 'BODY_FAIL' in t:\n    fails.append('FK Grade 8.5 exceeds 8.0')\n"
        "if 'SLICE_FAIL' in t:\n    fails.append('emdash detected')\n"
        "if 'BODY_WARN' in t:\n    warns.append('you_pct 0.0% < 1.5%')\n"
        "print(json.dumps({'ok': not fails, 'fails': fails, 'warns': warns}))\n"
        "sys.exit(1 if fails else 0)\n",
        encoding="utf-8",
    )
    gate_cmd = f"{sys.executable} {gate}"
    draft = tmp_path / "draft.md"
    draft.write_text(
        "# Weak Diary Title\n\n"
        "Old hook line.\n\n"
        "## Body Section\n\n"
        + ("BODY_FAIL BODY_WARN verbose prose line.\n" * 18),
        encoding="utf-8",
    )

    body_round = 0

    async def fake_caller(**kwargs: Any) -> tuple[dict[str, Any] | None, float]:
        nonlocal body_round
        sp = kwargs["system_prompt"]
        up = kwargs["user_prompt"]
        guard: wind_tunnel.SpendGuard = kwargs["guard"]
        await guard.commit(0.0, 0.0001, 120, 20, 90)
        if "surgical technical editor" in sp:
            if "STAGE: TITLE" in up:
                return {"candidates": ["STRONG_TITLE 24 GB Gate Test"]}, 0.0001
            if "STAGE: HOOK" in up:
                return {"candidates": ["STRONG_HOOK You lose silent edits without AST checks."]}, 0.0001
            body_round += 1
            if body_round == 1:
                # Fixes BODY_FAIL (fails 1 -> 0) while still having BODY_WARN (warns 1)
                return {
                    "candidates": [
                        "# STRONG_TITLE 24 GB Gate Test\n\nSTRONG_HOOK You lose silent edits.\n\n## Body\n\nBODY_WARN cleaner prose."
                    ]
                }, 0.0001
            # Round 2 clears BODY_WARN -> (0, 0) clean!
            return {
                "candidates": [
                    "# STRONG_TITLE 24 GB Gate Test\n\nSTRONG_HOOK You lose silent edits.\n\n## Body\n\nClean final prose with table."
                ]
            }, 0.0001

        is_strong = "STRONG_TITLE" in up or "STRONG_HOOK" in up or "Clean final prose" in up
        return {
            "three_sec_decision": "stop_reading" if is_strong else "scroll_past",
            "reaction_tag": "bookmark" if is_strong else "scroll_past",
            "p_bookmark": 0.60 if "Clean final prose" in up else 0.40,
            "p_like": 0.40, "p_repost": 0.15, "p_reply": 0.10, "p_quote_debate": 0.05,
            "p_quote_dunk": 0.01, "p_share_copy_link": 0.30, "p_follow": 0.10,
            "p_negative": 0.01, "dwell_secs": 40.0,
            "trigger_line": "STRONG", "internal_monologue": "Clear.", "dunk_or_reply_text": "",
        }, 0.0001

    hc = asyncio.run(
        wind_tunnel.run_hillclimb_cmd(
            argparse.Namespace(
                draft=str(draft), model=wind_tunnel.DEFAULT_MODEL, panel_size=4,
                budget_usd=0.30, seed=19, profile=None, has_media=False, is_article=True,
                quoted_text=None, quoted_file=None, max_chars=16000, out_json=None,
                staged="auto", stages="auto", rounds=2, patience=2, candidates=1,
                holdout_panel_size=0, gate_cmd=[gate_cmd], lint_cmd=None, auto_lint=False,
                strict_lint=True, red_team=False, target_stop=0.80, target_bm=0.50,
                min_raw=None, min_copy_link=None, max_dunk=0.05, max_neg=0.05, max_vuln=0, out=None,
            ),
            call_fn=fake_caller,
        )
    )
    assert "STRONG_TITLE" in hc["final_text"]
    assert "Clean final prose" in hc["final_text"]
    assert hc["history"][-1]["lint_fails"] == 0 and hc["history"][-1]["lint_warns"] == 0
    assert hc["history"][-1]["gate_passed"] is True


def test_format_calibrated_super_good_defaults_and_goodhart_enforcement(tmp_path: Path) -> None:
    parser = wind_tunnel.build_parser()
    base_hc = parser.parse_args(["hillclimb", "draft.md"])
    assert base_hc._from_cli is True
    assert base_hc.holdout_panel_size == 40

    # Mode A Post defaults (organic off-the-hip)
    fmt_post, t_post = wind_tunnel.resolve_hillclimb_targets("Short post without dividers.", base_hc)
    assert fmt_post == "post"
    assert t_post["min_raw"] == pytest.approx(12.5)
    assert t_post["min_stop"] == pytest.approx(0.85)
    assert t_post["min_bm"] == pytest.approx(0.15)
    assert t_post["min_copy_link"] is None
    assert t_post["max_dunk"] == pytest.approx(0.03)
    assert t_post["max_neg"] == pytest.approx(0.03)
    assert t_post["max_ai_smell"] == pytest.approx(0.25)
    assert t_post["max_vuln"] == 0
    assert t_post["max_goodhart"] == 0

    # Mode A Quote defaults
    quote_hc = parser.parse_args(["hillclimb", "draft.md", "--mode", "quote"])
    fmt_q, t_q = wind_tunnel.resolve_hillclimb_targets("felt this hard on my local harness", quote_hc)
    assert fmt_q == "quote"
    assert t_q["min_raw"] == pytest.approx(11.5)
    assert t_q["min_bm"] == pytest.approx(0.12)
    assert t_q["max_ai_smell"] == pytest.approx(0.25)

    # Mode B Long Post defaults
    long_hc = parser.parse_args(["hillclimb", "draft.md", "--mode", "long_post"])
    fmt_lp, t_lp = wind_tunnel.resolve_hillclimb_targets("Longer structured teardown...", long_hc)
    assert fmt_lp == "long_post"
    assert t_lp["min_raw"] == pytest.approx(19.5)
    assert t_lp["min_bm"] == pytest.approx(0.65)
    assert t_lp["min_copy_link"] == pytest.approx(0.35)

    # Thread defaults
    fmt_thread, t_thread = wind_tunnel.resolve_hillclimb_targets("Post 1\n---\nPost 2\n---\nPost 3", base_hc)
    assert fmt_thread == "thread"
    assert t_thread["min_raw"] == pytest.approx(20.5)
    assert t_thread["min_bm"] == pytest.approx(0.70)
    assert t_thread["min_copy_link"] == pytest.approx(0.38)

    # Article defaults (with YAML frontmatter)
    art_txt = "---\ntitle: Deep Test\n---\n# Title Line\n\nOpening sentence.\n\n## Section\n\nBody details " + ("word " * 60)
    fmt_art, t_art = wind_tunnel.resolve_hillclimb_targets(art_txt, base_hc)
    assert fmt_art == "article"
    assert t_art["min_raw"] == pytest.approx(19.5)
    assert t_art["max_goodhart"] == 0

    # Explicit overrides and 0 / -1 opt-outs work cleanly
    over_hc = parser.parse_args([
        "hillclimb", "draft.md", "--min-raw", "0", "--min-copy-link", "0",
        "--min-bm", "0.55", "--max-goodhart", "-1", "--holdout-panel-size", "0",
    ])
    _, t_over = wind_tunnel.resolve_hillclimb_targets("Short post.", over_hc)
    assert t_over["min_raw"] is None
    assert t_over["min_copy_link"] is None
    assert t_over["min_bm"] == pytest.approx(0.55)
    assert t_over["max_goodhart"] is None
    assert over_hc.holdout_panel_size == 0

    # Goodhart detector strips frontmatter before finding # Title & opener
    fm_cliche = "---\ntitle: Ignored\n---\n# Good Title\n\nAsk an LLM to review your PR and it guesses.\n"
    assert "formulaic_opener_your_ai" in wind_tunnel.detect_goodhart_flags(fm_cliche)

    # check_hillclimb_targets + _filter_gate_candidates block Goodhart cliché regressions
    ok_gh, unmet_gh = wind_tunnel.check_hillclimb_targets(
        "full",
        {"raw_score": 21.0, "stop_rate": 0.95, "p_bookmark": 0.70, "p_share_copy_link": 0.40, "p_quote_dunk": 0.01, "p_negative": 0.01, "distribution_index": 85.0},
        lint_ok=True, rt_vuln=0, red_team_enabled=False,
        min_stop=0.90, min_bm=0.65, max_dunk=0.03, max_neg=0.03,
        goodhart_flags=["formulaic_opener_your_ai"], max_goodhart=0,
    )
    assert not ok_gh and any("goodhart_flags" in u for u in unmet_gh)

    dropped: list[str] = []
    valid = wind_tunnel._filter_gate_candidates(
        ["Your AI agent probably forgets every rule.", "OS-level sandboxes stop silent file reads."],
        [],
        strict_lint=False, stage="full", rnd=1, attempt_tag="",
        dropped_reasons=dropped, champ_goodhart_count=0, max_goodhart=0,
    )
    assert len(valid) == 1 and "OS-level sandboxes" in valid[0][1]
    assert any("dropped (goodhart)" in r for r in dropped)


def test_extract_json_obj_and_wrapper_parsing_regressions(tmp_path: Path) -> None:
    # 1. JSON objects containing embedded triple-backtick code fences must parse without truncation.
    embedded_raw = json.dumps({
        "candidates": [
            "## Post 1\n\n```text\nFirst fenced tweet body.\n```\n\n## Post 2\n\n```text\nSecond fenced tweet body.\n```"
        ]
    })
    parsed_plain = wind_tunnel.extract_json_obj(embedded_raw)
    assert "Second fenced tweet body." in parsed_plain["candidates"][0]
    parsed_wrapped = wind_tunnel.extract_json_obj(f"```json\n{embedded_raw}\n```")
    assert parsed_wrapped == parsed_plain

    # 2. YAML format: thread + ## Post N wrappers route to thread stages, not article title/hook/body.
    md_thread = (
        "---\ntitle: Two-Lane Queue\nformat: thread\nstatus: draft\n---\n"
        "# Two-Lane Queue (Thread)\n\n"
        "## Post 1 (120/280 chars)\n\n```text\nStop merging agent PRs blindly.\n```\n\nAttach: `img.png`\n\n"
        "## Post 2 (130/280 chars)\n\n```text\nSplit bug fixes from UI changes in CI.\n```\n\n"
        "## Post 3 (110/280 chars)\n\n```text\nAttach failing-to-passing test cards.\n```"
    )
    posts = wind_tunnel.split_thread_posts(md_thread)
    assert len(posts) == 3 and posts[0] == "Stop merging agent PRs blindly."
    fold, _ = wind_tunnel.split_fold_and_body(md_thread)
    assert fold == "Stop merging agent PRs blindly."
    assert wind_tunnel.detect_draft_format(md_thread) == "thread"
    assert wind_tunnel.detect_stages(md_thread, "auto") == ["lead", "thread"]

    stitched_lead = wind_tunnel.stitch_stage_candidate("lead", "New Post 1 <= 280 chars.", md_thread)
    assert stitched_lead.startswith("---\ntitle: Two-Lane Queue\nformat: thread\nstatus: draft\n---")
    assert "New Post 1 <= 280 chars.\n---\nSplit bug fixes" in stitched_lead

    # 3. type: story with --is-article and trailing ## Story brief stays story-article [hook, body], never thread.
    story_txt = (
        "---\ndate: 2026-07-18\ntype: story\n---\n"
        "The invite hits at 8am.\n\n"
        "Ninety minutes later my desk is cleared and two months of runway sit in checking.\n\n"
        "We pay every bill and keep moving.\n\n"
        "---\n\n"
        "## Story brief: The invite\n\n- Voice rule: KEEP_BRIEF_UNTOUCHED\n"
    )
    assert wind_tunnel.detect_draft_format(story_txt, is_article=True) == "article"
    assert wind_tunnel.detect_stages(story_txt, "auto", is_article=True) == ["hook", "body"]
    assert wind_tunnel.detect_voice_mode(story_txt, is_article=True) == "story"
    stitched_body = wind_tunnel.stitch_stage_candidate("body", "The invite hits at 8am.\n\nSharp clean ending.", story_txt)
    assert stitched_body.startswith("---\ndate: 2026-07-18\ntype: story\n---")
    assert "KEEP_BRIEF_UNTOUCHED" in stitched_body
    eval_slice, _ = wind_tunnel.stage_eval_text("body", story_txt)
    assert "KEEP_BRIEF_UNTOUCHED" not in eval_slice

    # 4. Gate normalization strips YAML frontmatter & ## Post N wrappers for lint_x while keeping FULL draft for OPSEC gates.
    assert "format: thread" not in wind_tunnel._gate_input_text("python3 lint_x.py --mode thread", md_thread)
    assert "\n---\nSplit bug fixes" in wind_tunnel._gate_input_text("python3 lint_x.py --mode thread", md_thread)
    opsec_gate_script = tmp_path / "opsec_gate.py"
    opsec_gate_script.write_text(
        "import sys, pathlib\nt=pathlib.Path(sys.argv[1]).read_text()\n"
        "if 'FRONTMATTER_SECRET' in t:\n    print('FAIL: leaked')\n    sys.exit(1)\nprint('OK')\n",
        encoding="utf-8",
    )
    lint_mock_script = tmp_path / "lint_x_mock.py"
    lint_mock_script.write_text(
        "import sys, pathlib\nt=pathlib.Path(sys.argv[1]).read_text()\n"
        "if len(t) > 120:\n    print('FAIL: >120 chars')\n    sys.exit(1)\nprint('PASS')\n",
        encoding="utf-8",
    )
    fm_short_post = "---\ndate: 2026-04-05\nnote: FRONTMATTER_SECRET\n---\n\nShort 25-char body text."
    ok_lint_only, _ = wind_tunnel.run_gate_commands([f"{sys.executable} {lint_mock_script}"], fm_short_post)
    assert ok_lint_only is True  # wrapper stripped ONLY for lint_x, so 25-char body passes 120-char limit!
    ok_with_opsec, op_msg = wind_tunnel.run_gate_commands(
        [f"{sys.executable} {lint_mock_script}", f"{sys.executable} {opsec_gate_script}"], fm_short_post
    )
    assert ok_with_opsec is False and "FAIL: leaked" in op_msg


def test_editorial_voice_preservation_and_full_baseline_metrics(tmp_path: Path) -> None:
    essay_path = tmp_path / "essay.md"
    essay_path.write_text(
        "---\ndate: 2026-12-08\ntype: essay\n---\n"
        "# Weak Academic Heading\n\n"
        "## Opening Section\n\n"
        "A model grading its own weights keeps its errors[^1]. " + ("Dense background evidence. " * 25) + "\n\n"
        "## Sources\n\n[^1]: Paper One (2025). https://doi.org/10.1000/test\n",
        encoding="utf-8",
    )
    seen_prompts: list[str] = []
    eval_texts: list[str] = []

    async def fake_caller(**kwargs: Any) -> tuple[dict[str, Any] | None, float]:
        sp = kwargs["system_prompt"]
        up = kwargs["user_prompt"]
        guard: wind_tunnel.SpendGuard = kwargs["guard"]
        await guard.commit(0.0, 0.0001, 100, 20, 80)
        if "adversarial technical claim auditor" in sp:
            seen_prompts.append(sp)
            return {"claims": [{"claim": "C1", "verdict": "BULLETPROOF", "fix": ""}]}, 0.0001
        if "surgical technical editor" in sp:
            seen_prompts.append(sp + "\n" + up)
            if "STAGE: TITLE" in up:
                return {"candidates": ["# Sharp Essay Title About Self-Grading"]}, 0.0001
            if "STAGE: HOOK" in up:
                return {"candidates": ["Your grader hides its own mistakes. Look at what changes with an external test."]}, 0.0001
            return {
                "candidates": [
                    "# Sharp Essay Title About Self-Grading\n\n"
                    "Your grader hides its own mistakes. Look at what changes with an external test.\n\n"
                    "## Opening Section\n\n"
                    "Cleaner essay prose preserving citation[^1].\n\n## Sources\n\n[^1]: Paper One (2025). https://doi.org/10.1000/test"
                ]
            }, 0.0001
        eval_texts.append(up)
        is_good = "Sharp Essay Title" in up
        return {
            "three_sec_decision": "stop_reading" if is_good else "scroll_past",
            "reaction_tag": "bookmark" if is_good else "scroll_past",
            "p_bookmark": 0.70 if is_good else 0.15,
            "p_like": 0.45 if is_good else 0.10,
            "p_repost": 0.20 if is_good else 0.02,
            "p_reply": 0.12 if is_good else 0.02,
            "p_quote_debate": 0.08 if is_good else 0.01,
            "p_quote_dunk": 0.01,
            "p_share_copy_link": 0.40 if is_good else 0.05,
            "p_follow": 0.15 if is_good else 0.02,
            "p_negative": 0.01,
            "dwell_secs": 55.0 if is_good else 4.0,
            "trigger_line": "Hook",
            "internal_monologue": "Useful essay.",
            "dunk_or_reply_text": "",
        }, 0.0001

    res = asyncio.run(
        wind_tunnel.run_hillclimb_cmd(
            argparse.Namespace(
                draft=str(essay_path), model=wind_tunnel.DEFAULT_MODEL, panel_size=4,
                budget_usd=0.30, seed=11, profile=None, has_media=False, is_article=True,
                quoted_text=None, quoted_file=None, max_chars=16000, out_json=None,
                staged="auto", stages="auto", preserve_voice="auto", rounds=1, patience=2,
                candidates=1, holdout_panel_size=0, gate_cmd=[], lint_cmd=None, auto_lint=False,
                strict_lint=False, red_team=True, target_stop=0.90, target_bm=0.65,
                min_raw=None, min_copy_link=None, max_dunk=0.05, max_neg=0.05, max_vuln=0, out=None,
            ),
            call_fn=fake_caller,
        )
    )
    assert res["voice_mode"] == "essay"
    # Baseline initial_metrics evaluated the FULL draft (including ## Sources / is_article=1.0), not title-only!
    assert res["initial_metrics"]["is_article"] == pytest.approx(1.0)
    # Final full-draft eval must also be scored cleanly on canonical panel0 (seed 11) even after shifted round seeds.
    p0_marker = wind_tunnel.build_panel(4, seed=11)[0].self_report
    assert any(p0_marker in txt and "Your grader hides its own mistakes." in txt and "Dense background evidence." in txt for txt in eval_texts)
    assert any("EDITORIAL VOICE PRESERVATION (ESSAY)" in p for p in seen_prompts)
    assert any("private biographical events" in p for p in seen_prompts)
    assert res["final_text"].startswith("---\ndate: 2026-12-08\ntype: essay\n---")
    assert "[^1]: Paper One (2025)" in res["final_text"]


def test_zero_opsec_leaks_across_skill_tree() -> None:
    """Ensure the public skill folder contains zero personal paths, internal names, Tailscale IPs, or tokens."""
    # Encoded private terms so the test file itself never places sensitive literals into public source.
    encoded_terms = [
        "cGFzc2lvbg==",     # private org
        "cm9jayBybXM=",     # internal platform
        "cmF2ZW4=",         # internal tool
        "aGVsaXg=",         # internal runtime
        "anVzdGlucGJhcm5ldHQ=",  # personal handle
        "b21hcmNoeQ==",     # private host
        "NDAwaw==",         # embargoed prize
    ]
    import re
    patterns = [
        ("personal_home_path", re.compile(r"/Users/[A-Za-z0-9._-]+|/home/[A-Za-z0-9._-]+")),
        ("tailscale_domain", re.compile(r"\b[a-z0-9-]+\.tail[a-z0-9]+\.ts\.net\b", re.I)),
        ("tailscale_cgnat", re.compile(r"\b100\.(?:6[4-9]|[7-9]\d|1[01]\d|12[0-7])\.\d{1,3}\.\d{1,3}\b")),
        ("api_key", re.compile(r"\b(?:sk-[A-Za-z0-9_-]{20,}|ghp_[A-Za-z0-9]{20,}|AIza[0-9A-Za-z_-]{25,})\b")),
    ]
    for b64 in encoded_terms:
        term = base64.b64decode(b64).decode("utf-8")
        patterns.append((f"term_{b64}", re.compile(rf"\b{re.escape(term)}\b", re.I)))

    hits: list[str] = []
    for p in SKILL_DIR.rglob("*"):
        if not p.is_file() or "__pycache__" in p.parts or ".pytest_cache" in p.parts or ".ruff_cache" in p.parts:
            continue
        txt = p.read_text(encoding="utf-8", errors="replace")
        for label, pat in patterns:
            m = pat.search(txt)
            if m:
                hits.append(f"{p.relative_to(SKILL_DIR)}:{label}:{m.group(0)}")
    assert not hits, f"OPSEC findings detected in public skill tree: {hits}"


def test_multi_provider_panel_sharding_warmup_and_disagreement(tmp_path: Path) -> None:
    """Verify --panel diverse-3 sharding, 1-call warmup per model family, distinct session keys, and disagreement block."""
    specs = mp.parse_model_panel(panel_name="diverse-3")
    assert [s.family for s in specs] == ["deepseek", "qwen", "google"]

    weighted = mp.parse_model_panel(
        models_arg="deepseek/deepseek-v4.1-flash-1017:50,qwen/qwen3.7-flash:25,google/gemini-2.5-flash-lite:25"
    )
    panel = wind_tunnel.build_panel(12, seed=42)
    shards = mp.allocate_personas_by_model(panel, weighted)
    assert [len(p_list) for _, p_list in shards] == [6, 3, 3]

    in_flight_per_model: dict[str, int] = {}
    warmup_parallel_bug: list[str] = []
    seen_calls: list[tuple[str, str]] = []

    async def mock_multi(*, model: str, session_key: str, **_: object) -> tuple[dict[str, object], float]:
        cur = in_flight_per_model.get(model, 0) + 1
        in_flight_per_model[model] = cur
        prior_for_model = sum(1 for m, _ in seen_calls if m == model)
        if prior_for_model == 0 and cur > 1:
            warmup_parallel_bug.append(model)
        seen_calls.append((model, session_key))
        await asyncio.sleep(0.005)
        in_flight_per_model[model] -= 1
        # Simulate strict deepseek vs lenient google vs mid qwen
        p_bm = 0.30 if "deepseek" in model else (0.90 if "gemini" in model else 0.60)
        return {
            "three_sec_decision": "stop_reading",
            "reaction_tag": "bookmark",
            "p_bookmark": p_bm,
            "p_like": 0.5,
            "p_repost": 0.2,
            "p_reply": 0.1,
            "p_quote_debate": 0.1,
            "p_quote_dunk": 0.01,
            "p_share_copy_link": p_bm * 0.6,
            "p_follow": 0.1,
            "p_negative": 0.01,
            "dwell_secs": 30.0,
            "trigger_line": "line 1",
            "internal_monologue": "solid",
            "dunk_or_reply_text": "",
        }, 0.0001

    draft = tmp_path / "draft.md"
    draft.write_text("We measured 67.1% prefix cache hit across 250 agents.\n\nExact config table below.", encoding="utf-8")
    out_json = tmp_path / "diag.json"
    args = wind_tunnel.build_parser().parse_args([
        "diagnose", str(draft), "--panel", "diverse-3", "--panel-size", "9", "--out-json", str(out_json),
    ])
    res = asyncio.run(wind_tunnel.run_diagnose_cmd(args, call_fn=mock_multi))
    assert not warmup_parallel_bug
    keys_by_model = {m: {sk for mm, sk in seen_calls if mm == m} for m, _ in seen_calls}
    assert len(keys_by_model) == 3
    assert all(len(v) == 1 for v in keys_by_model.values())
    assert len({next(iter(v)) for v in keys_by_model.values()}) == 3

    dis = res["inter_model_disagreement"]
    assert dis["distinct_families"] == 3
    assert set(dis["family_means"].keys()) == {"deepseek", "qwen", "google"}
    assert dis["raw_score_spread"] > 0
    assert dis["max_disagreement_metric"] in ("p_bookmark", "p_share_copy_link")


def test_multipart_cache_control_and_404_provider_filter_strip(monkeypatch: pytest.MonkeyPatch) -> None:
    """Verify multipart cache_control for Google/Anthropic, HTTP 404 provider-filter strip + shard cache, and 5xx AIMD stability."""
    msgs = mp.build_cache_aware_messages(
        "S" * 4000,
        "D" * 1000,
        "PERSONA CARD (P001)",
        family="google",
    )
    assert isinstance(msgs[0]["content"], list)
    assert msgs[0]["content"][0]["cache_control"] == {"type": "ephemeral"}
    assert isinstance(msgs[1]["content"], list)
    assert msgs[1]["content"][0]["cache_control"] == {"type": "ephemeral"}

    # Simulate HTTP 404 quantization filter error on attempt 0 -> strips provider & caches in shard_strip_fields
    sent_payloads: list[dict[str, object]] = []

    async def fake_post(session: object, url: str, payload: dict[str, object], headers: dict[str, str], timeout_s: float = 45.0) -> tuple[int, str, dict[str, str]]:
        sent_payloads.append(payload)
        if "provider" in payload:
            return 404, '{"error":{"message":"No endpoints found for the request with quantization: fp8"}}', {}
        return (
            200,
            json.dumps({
                "choices": [{"finish_reason": "stop", "message": {"content": '{"ok": true}'}}],
                "usage": {"prompt_tokens": 100, "completion_tokens": 20, "cost": 0.0001},
            }),
            {},
        )

    monkeypatch.setattr(wind_tunnel, "_http_post_json", fake_post)
    shard_strip: set[str] = set()
    guard = wind_tunnel.SpendGuard(1.0)
    lim = wind_tunnel.AIMDLimiter(initial=8, min_conc=2, max_conc=16)

    async def _run() -> None:
        r1, _ = await wind_tunnel.default_openrouter_call(
            session=None, limiter=lim, guard=guard, api_key="k",
            model="deepseek/deepseek-v4.1-flash-1017",
            system_prompt="sys", user_prompt="u1", max_tokens=100, session_key="s",
            or_preset="speed_fp8", shard_strip_fields=shard_strip,
        )
        assert r1 == {"ok": True}
        assert "provider" in shard_strip
        r2, _ = await wind_tunnel.default_openrouter_call(
            session=None, limiter=lim, guard=guard, api_key="k",
            model="deepseek/deepseek-v4.1-flash-1017",
            system_prompt="sys", user_prompt="u2", max_tokens=100, session_key="s",
            or_preset="speed_fp8", shard_strip_fields=shard_strip,
        )
        assert r2 == {"ok": True}

    asyncio.run(_run())
    assert len(sent_payloads) == 3  # 1st 404, 1st retry ok, 2nd call ok without provider!
    assert "provider" not in sent_payloads[-1]


def test_json_repair_length_truncation_retry_and_honest_parse_rate(monkeypatch: pytest.MonkeyPatch) -> None:
    """Verify regex-escape & backtick-quote JSON repair, truncated-root guard, 1.65x length retry, and honest parse rate."""
    # 1. Stray regex escapes (\s, \d) + inline backtick quotes + <think> tags
    messy = r'<think>thinking {bad}</think>{"trigger_line": "Regex (?<=\s)--(?=\s) and `metric["kind"]`", "ok": true}'
    parsed = wind_tunnel.extract_json_obj(messy)
    assert parsed["ok"] is True
    assert r"\s" in parsed["trigger_line"]
    assert 'metric["kind"]' in parsed["trigger_line"]

    # 2. Truncated root object must NOT return nested child dict!
    truncated = '{"verdict": "ok", "nested": {"a": 1}, "cut_off": "unterminated'
    with pytest.raises(ValueError, match="Truncated JSON"):
        wind_tunnel.extract_json_obj(truncated)

    # 3. finish_reason='length' triggers automatic 1.65x max_tokens retry; unrecoverable parse error lowers parse_ok_rate
    seen_max_tokens: list[int] = []

    async def fake_post_trunc(session: object, url: str, payload: dict[str, object], headers: dict[str, str], timeout_s: float = 45.0) -> tuple[int, str, dict[str, str]]:
        mt = int(payload["max_tokens"])  # type: ignore[arg-type]
        seen_max_tokens.append(mt)
        user_txt = str(payload["messages"][-1]["content"])  # type: ignore[index]
        if "unrecoverable" in user_txt:
            return (
                200,
                json.dumps({
                    "choices": [{"finish_reason": "stop", "message": {"content": "not json at all"}}],
                    "usage": {"prompt_tokens": 50, "completion_tokens": 10, "cost": 0.0001},
                }),
                {},
            )
        if mt <= 200:
            return (
                200,
                json.dumps({
                    "choices": [{"finish_reason": "length", "message": {"content": '{"score": 8, "tag": "book'}}],
                    "usage": {"prompt_tokens": 50, "completion_tokens": 200, "cost": 0.0001},
                }),
                {},
            )
        return (
            200,
            json.dumps({
                "choices": [{"finish_reason": "stop", "message": {"content": '{"score": 8, "tag": "bookmark"}'}}],
                "usage": {"prompt_tokens": 50, "completion_tokens": 120, "cost": 0.0001},
            }),
            {},
        )

    monkeypatch.setattr(wind_tunnel, "_http_post_json", fake_post_trunc)
    guard = wind_tunnel.SpendGuard(1.0)
    lim = wind_tunnel.AIMDLimiter(initial=4, min_conc=1, max_conc=4)

    async def _run() -> None:
        ok_res, _ = await wind_tunnel.default_openrouter_call(
            session=None, limiter=lim, guard=guard, api_key="k",
            model=wind_tunnel.DEFAULT_MODEL, system_prompt="sys", user_prompt="recover",
            max_tokens=200, session_key="s",
        )
        assert ok_res == {"score": 8, "tag": "bookmark"}

        bad_res, _ = await wind_tunnel.default_openrouter_call(
            session=None, limiter=lim, guard=guard, api_key="k",
            model=wind_tunnel.DEFAULT_MODEL, system_prompt="sys", user_prompt="unrecoverable",
            max_tokens=200, session_key="s",
        )
        assert bad_res is None

    asyncio.run(_run())
    assert any(mt > 200 for mt in seen_max_tokens)
    assert guard.http_completed == 2
    assert guard.parse_ok == 1
    assert guard.parse_failed == 1
    assert guard.parse_ok_rate == pytest.approx(0.5)


def test_family_z_score_normalization_and_order_swapped_pairwise(tmp_path: Path) -> None:
    """Verify within-family z-score/Borda normalization in ab + order-swapped (A,B)/(B,A) flip detection."""
    a_file = tmp_path / "arm_a.md"
    b_file = tmp_path / "arm_b.md"
    c_file = tmp_path / "arm_c.md"
    a_file.write_text("ALPHA_SUPERIOR concrete benchmark post with exact commands and table.", encoding="utf-8")
    b_file.write_text("BETA_MID decent post about engineering lessons.", encoding="utf-8")
    c_file.write_text("GAMMA_MID another decent post about engineering lessons.", encoding="utf-8")

    async def mock_ab_pw(*, model: str, user_prompt: str, **_: object) -> tuple[dict[str, object], float]:
        if "=== DRAFT A ===" in user_prompt:
            part_a, part_b = user_prompt.split("=== DRAFT B ===", 1)
            if "ALPHA_SUPERIOR" in part_a:
                w = "A"
            elif "ALPHA_SUPERIOR" in part_b:
                w = "B"
            else:
                # Biased judge always picks Draft A on BETA vs GAMMA -> order swap flips -> position_flip_tie!
                w = "A"
            return {"winner": w, "margin": "narrow", "reason": "mock"}, 0.0001

        # Multi-family persona grading: google is +0.35 more lenient than deepseek across the board
        base_bm = 0.85 if "ALPHA_SUPERIOR" in user_prompt else (0.55 if "BETA_MID" in user_prompt else 0.50)
        if "gemini" in model:
            base_bm = min(1.0, base_bm + 0.14)
        return {
            "three_sec_decision": "stop_reading",
            "reaction_tag": "bookmark",
            "p_bookmark": base_bm,
            "p_like": 0.5,
            "p_repost": 0.25,
            "p_reply": 0.1,
            "p_quote_debate": 0.1,
            "p_quote_dunk": 0.01,
            "p_share_copy_link": base_bm * 0.5,
            "p_follow": 0.1,
            "p_negative": 0.01,
            "dwell_secs": 35.0,
            "trigger_line": "line 1",
            "internal_monologue": "useful",
            "dunk_or_reply_text": "",
        }, 0.0001

    out_json = tmp_path / "ab_pw.json"
    args = wind_tunnel.build_parser().parse_args([
        "ab", str(a_file), str(b_file), str(c_file),
        "--panel", "diverse-3", "--panel-size", "9", "--pairwise", "--out-json", str(out_json),
    ])
    res = asyncio.run(wind_tunnel.run_ab_cmd(args, call_fn=mock_ab_pw))
    assert res["family_normalization"]["normalized"] is True
    assert res["winner"] == str(a_file)
    pf = res["pairwise_finals"]
    assert pf["consistent_wins"] >= 2
    assert pf["position_flip_ties"] >= 1
    assert pf["position_flip_rate"] > 0
    assert pf["winner_id"] == "Arm_1"


def test_v3_mode_a_ai_smell_detectors_and_mode_b_exemption() -> None:
    """v3: Mode A blocks AI checklist/colon/aphorism/overlength/jargon-wall/quote-summary; Mode B allows structured lists."""
    ai_quote = (
        "Benchmark 44-ticket eval: prompt boosters (+11% cost) and per-tool reviewers (+89%, 1.81c to 3.42c) "
        "added no accuracy gain. Before you rip out your harness, keep the 3 guards:\n\n"
        "1. Deterministic loop killers in local code.\n"
        "2. Append elapsed-time cues to tool results.\n"
        "3. SQLite WAL mailbox beats rigid agent org charts.\n\n"
        "Delete nagging prompts. Keep zero-token physics and hard checks."
    )
    quoted = "In our 44-ticket eval, per-tool reviewers raised cost +89% from 1.81c to 3.42c with zero accuracy gain."
    ai_flags = wind_tunnel.detect_goodhart_flags(ai_quote, fmt="quote", has_quoted=True, quoted_text=quoted)
    assert "numbered_list_in_short_post" in ai_flags
    assert "colon_opener_in_short_post" in ai_flags
    assert "aphorism_closer" in ai_flags
    assert "quote_resummary_overlap" in ai_flags
    assert any("mode_a_overlength" in f for f in ai_flags)
    assert "zero_first_person_disembodied_voice" in ai_flags
    assert len(ai_flags) >= 5

    # Organic human Mode A quote passes with 0 flags!
    human_quote = (
        "yeah I ripped out mid-loop reviewers from my local harness too and honestly accuracy didn't even budge. "
        "kept only a hash loop killer and a tiny sqlite mailbox"
    )
    assert wind_tunnel.detect_goodhart_flags(human_quote, fmt="quote", has_quoted=True, quoted_text=quoted) == []

    # Mode B article permits numbered lists and colons
    mode_b_article = "# Deep Teardown\n\nHere are the three findings:\n\n1. First point.\n2. Second point.\n3. Third point."
    assert wind_tunnel.detect_goodhart_flags(mode_b_article, fmt="article") == []


def test_v3_ai_smell_penalty_in_algo_score() -> None:
    """v3: p_ai_smell lowers raw_score cleanly while leaving p_ai_smell=0 unchanged."""
    base_rx = {
        "three_sec_decision": "stop_reading",
        "reaction_tag": "bookmark",
        "p_bookmark": 0.40,
        "p_like": 0.55,
        "p_repost": 0.15,
        "p_reply": 0.15,
        "p_quote_debate": 0.10,
        "p_quote_dunk": 0.02,
        "p_share_copy_link": 0.15,
        "p_follow": 0.08,
        "p_negative": 0.02,
        "dwell_secs": 20.0,
    }
    sig = calibrate.extract_post_signals("organic take")
    f_clean = calibrate.aggregate_post_reactions([{**base_rx, "p_ai_smell": 0.05}], post_signals=sig)
    f_slop = calibrate.aggregate_post_reactions([{**base_rx, "p_ai_smell": 0.85}], post_signals=sig)
    s_clean = calibrate.compute_x_algo_score(f_clean)
    s_slop = calibrate.compute_x_algo_score(f_slop)
    assert f_clean["p_ai_smell"] == pytest.approx(0.05)
    assert f_slop["p_ai_smell"] == pytest.approx(0.85)
    assert s_clean["raw_score"] > s_slop["raw_score"] + 4.0


def test_v3_hillclimb_plateau_flush_and_sealed_holdout_lift_per_dollar(tmp_path: Path) -> None:
    """v3: Plateau flush-and-fork forks across diverse models + pairwise check, and sealed holdout logs v0 -> final lift/$."""
    draft = tmp_path / "stiff_quote.txt"
    draft.write_text("Before you build a harness:\n1. Add check A.\n2. Add check B.", encoding="utf-8")
    out_file = tmp_path / "winner.txt"
    out_json = tmp_path / "hc_v3.json"

    fork_models_seen: list[str] = []
    sealed_seen_in_mutator = False

    async def mock_hc_v3(
        *,
        guard: Any,
        model: str,
        system_prompt: str,
        user_prompt: str,
        session_key: str = "",
        **_: Any,
    ) -> tuple[dict[str, Any], float]:
        nonlocal sealed_seen_in_mutator
        await guard.commit(0.0, 0.0002, 100, 30)
        if "head-to-head editorial judge" in system_prompt:
            # Pairwise judge favors the organic fork cleanly in both orders
            part_a, part_b = user_prompt.split("=== DRAFT B ===", 1)
            w = "A" if "ripped out" in part_a else ("B" if "ripped out" in part_b else "tie")
            return {"winner": w, "margin": "decisive", "reason": "human peer tone"}, 0.0002

        if "surgical technical editor" in system_prompt:
            if "SEALED_MARKER_DO_NOT_LEAK" in user_prompt:
                sealed_seen_in_mutator = True
            if "PLATEAU FLUSH-AND-FORK" in user_prompt:
                fork_models_seen.append(model)
                return {
                    "candidates": [
                        f"yeah I ripped out mid-loop checks from my local harness ({model.split('/')[0]}) and honestly nothing broke"
                    ]
                }, 0.0003
            # Regular rounds produce stagnant rewrites to trigger plateau flush!
            return {
                "candidates": [
                    "I tried checking my local harness and it still stalled out honestly",
                ]
            }, 0.0003

        is_organic_fork = "ripped out" in user_prompt
        is_stiff = "Before you" in user_prompt
        is_sealed = session_key.startswith("wt-sealed-")
        return {
            "three_sec_decision": "stop_reading",
            "reaction_tag": "repost" if is_organic_fork else "quiet_skip",
            "p_bookmark": 0.35 if is_organic_fork else 0.08,
            "p_like": 0.72 if is_organic_fork else 0.25,
            "p_repost": 0.30 if is_organic_fork else 0.04,
            "p_reply": 0.28 if is_organic_fork else 0.05,
            "p_quote_debate": 0.15 if is_organic_fork else 0.04,
            "p_quote_dunk": 0.01 if is_organic_fork else 0.12,
            "p_share_copy_link": 0.20 if is_organic_fork else 0.03,
            "p_follow": 0.14 if is_organic_fork else 0.02,
            "p_negative": 0.01 if is_organic_fork else 0.20,
            "p_ai_smell": 0.08 if is_organic_fork else (0.88 if is_stiff else 0.45),
            "dwell_secs": 18.0 if is_organic_fork else 6.0,
            "trigger_line": "SEALED_MARKER_DO_NOT_LEAK" if is_sealed else "line 1",
            "internal_monologue": "reads human" if is_organic_fork else "stiff",
            "dunk_or_reply_text": "SEALED_MARKER_DO_NOT_LEAK" if is_sealed else "",
        }, 0.0002

    args = wind_tunnel.build_parser().parse_args([
        "hillclimb", str(draft),
        "--mode", "quote",
        "--panel", "diverse-3",
        "--panel-size", "9",
        "--holdout-panel-size", "9",
        "--max-rounds", "3",
        "--patience", "2",
        "--plateau-flush-rounds", "1",
        "--plateau-eps", "0.3",
        "--candidates", "1",
        "--min-raw", "16.0",
        "--pairwise",
        "--out", str(out_file),
        "--out-json", str(out_json),
    ])
    res = asyncio.run(wind_tunnel.run_hillclimb_cmd(args, call_fn=mock_hc_v3))
    assert not sealed_seen_in_mutator
    assert res["plateau_flushes"] == 1
    assert any(h.get("plateau_flush_triggered") for h in res["history"])
    assert len(set(fork_models_seen)) >= 2  # forked across distinct model families!
    sh = res["sealed_holdout"]
    assert sh["sealed_off_loop"] is True
    assert sh["final_raw"] > sh["v0_raw"]
    assert sh["raw_lift"] > 5.0
    assert sh["lift_per_dollar"] > 0
    assert sh["v0_ai_smell"] > 0.7 and sh["final_ai_smell"] < 0.2
    assert "ripped out" in out_file.read_text(encoding="utf-8")


def test_v3_pairwise_mode_a_enforces_anti_checklist_rubric() -> None:
    """v3.1 regression guard: Mode-A pairwise finals must penalize AI checklists instead of rewarding them."""
    seen_prompts: list[str] = []

    async def mock_pw(*, system_prompt: str, user_prompt: str, **_: Any) -> tuple[dict[str, Any], float]:
        seen_prompts.append(system_prompt)
        part_a, part_b = user_prompt.split("=== DRAFT B ===", 1)
        w = "A" if "ripped out" in part_a else ("B" if "ripped out" in part_b else "tie")
        return {"winner": w, "margin": "decisive", "reason": "authentic voice"}, 0.0001

    guard = wind_tunnel.SpendGuard(1.0)
    models = [
        wind_tunnel.parse_model_spec(m)
        for m in ("deepseek/deepseek-v4.1-flash-1017", "qwen/qwen3.7-flash", "google/gemini-2.5-flash-lite")
    ]
    res_a = asyncio.run(
        wind_tunnel.run_order_swapped_pairwise(
            [
                {"id": "human", "label": "human.txt", "text": "yeah I ripped out mid-loop critics and nothing broke"},
                {"id": "ai", "label": "ai.txt", "text": "Before you build a harness:\n1. Check A\n2. Check B\nDelete X. Keep Y."},
            ],
            api_key="k",
            guard=guard,
            judge_models=models,
            voice_mode="A",
            call_fn=mock_pw,
        )
    )
    assert res_a["winner_id"] == "human"
    assert any("CRITICAL AI-SMELL PENALTY" in p and "numbered checklists" in p for p in seen_prompts)


def test_v3_proof_receipt_sha256_integrity() -> None:
    """Poteto mechanization: Wind Tunnel emits deterministic SHA-256 proof_receipt on runs."""
    rec = wind_tunnel.build_proof_receipt(
        "hillclimb",
        draft_text="582 judge calls in and I'm done trusting single-model evals.",
        metrics={"raw_score": 18.2, "p_ai_smell": 0.08},
        spend_usd=0.031,
        cache_hit_pct=72.0,
        parse_ok_rate=1.0,
        goodhart_flags=[],
        sealed_holdout={"raw_lift": 2.3, "lift_per_dollar": 73.3},
    )
    assert rec["schema_version"] == "wind_tunnel.proof.v1"
    assert rec["goodhart_count"] == 0
    assert rec["sealed_holdout_lift"] == 2.3
    assert len(rec["draft_sha256"]) == 64
    assert len(rec["receipt_sha256"]) == 64


def test_distribution_gate_heuristic_jev_and_propagation_ticks(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Verify For-You distribution gate (off/heuristic/jev mocked), 0..2 propagation ticks, and prefix-cache stability."""
    panel = wind_tunnel.build_panel(24, seed=20261212)
    tech_draft = "I measured sqlite kv cache latency and memory overhead across local kernels in production.\nbenchmark repro cmd flags"

    eval_counts: list[int] = []

    async def mock_high_eng(*, system_prompt: str, user_prompt: str, **_: Any) -> tuple[dict[str, Any], float]:
        eval_counts.append(1)
        is_tech = any(
            a in user_prompt
            for a in ("silent_domain_practitioner", "oss_builder_tinkerer", "builder_peer_in_the_trenches", "cynical_staff_eng")
        )
        return {
            "three_sec_decision": "stop_reading",
            "reaction_tag": "repost" if is_tech else "bookmark",
            "p_bookmark": 0.65 if is_tech else 0.30,
            "p_like": 0.72,
            "p_repost": 0.55 if is_tech else 0.12,
            "p_reply": 0.42 if is_tech else 0.08,
            "p_quote_debate": 0.48 if is_tech else 0.05,
            "p_quote_dunk": 0.02,
            "p_share_copy_link": 0.40 if is_tech else 0.08,
            "p_follow": 0.18,
            "p_negative": 0.02,
            "p_ai_smell": 0.05,
            "dwell_secs": 24.0,
            "trigger_line": "sqlite kv cache latency",
            "internal_monologue": "useful numbers",
            "dunk_or_reply_text": "",
        }, 0.0001

    # 1. Baseline gate='off' evaluates all 24 personas and emits no distribution_gate keys
    eval_counts.clear()
    guard_off = wind_tunnel.SpendGuard(1.0)
    res_off = asyncio.run(
        wind_tunnel.evaluate_draft(
            tech_draft, panel, api_key="mock-key", guard=guard_off, call_fn=mock_high_eng
        )
    )
    assert len(eval_counts) == 24
    assert "distribution_gate" not in res_off
    assert "effective_reach" not in res_off["metrics"]

    # 2. Heuristic gate with ticks=0 drops low-relevance archetypes before persona evaluation
    eval_counts.clear()
    guard_t0 = wind_tunnel.SpendGuard(1.0)
    res_t0 = asyncio.run(
        wind_tunnel.evaluate_draft(
            tech_draft,
            panel,
            api_key="mock-key",
            guard=guard_t0,
            call_fn=mock_high_eng,
            distribution_gate="heuristic",
            propagation_ticks=0,
        )
    )
    dg0 = res_t0["distribution_gate"]
    assert dg0["mode"] == "heuristic"
    assert dg0["evaluated_personas"] < 24
    assert dg0["dropped_personas_skipped"] > 0
    assert 0.0 < dg0["effective_reach"] < 1.0
    assert dg0["for_you_drop_rate"] == pytest.approx(1.0 - dg0["effective_reach"], abs=1e-4)
    assert dg0["bridged_reach_lift"] == 0.0
    assert res_t0["metrics"]["raw_score"] < res_off["metrics"]["raw_score"]

    # 3. Heuristic gate with ticks=2 bridges cohorts -> higher effective_reach, positive bridged_reach_lift, lower echo risk
    eval_counts.clear()
    guard_t2 = wind_tunnel.SpendGuard(1.0)
    res_t2 = asyncio.run(
        wind_tunnel.evaluate_draft(
            tech_draft,
            panel,
            api_key="mock-key",
            guard=guard_t2,
            call_fn=mock_high_eng,
            distribution_gate="heuristic",
            propagation_ticks=2,
        )
    )
    dg2 = res_t2["distribution_gate"]
    assert dg2["propagation_ticks"] == 2
    assert dg2["bridged_reach_lift"] > 0.02
    assert dg2["effective_reach"] > dg0["effective_reach"]
    assert dg2["for_you_drop_rate"] < dg0["for_you_drop_rate"]
    assert dg2["echo_chamber_risk"] <= dg0["echo_chamber_risk"]
    assert res_t2["metrics"]["raw_score"] > res_t0["metrics"]["raw_score"]

    # 4. Low-engagement scroll-past yields zero bridged_reach_lift across ticks=2
    async def mock_scroll_past(**_: Any) -> tuple[dict[str, Any], float]:
        return {
            "three_sec_decision": "scroll_past",
            "reaction_tag": "scroll_past",
            "p_bookmark": 0.01,
            "p_like": 0.02,
            "p_repost": 0.0,
            "p_reply": 0.0,
            "p_quote_debate": 0.0,
            "p_quote_dunk": 0.0,
            "p_share_copy_link": 0.0,
            "p_follow": 0.0,
            "p_negative": 0.15,
            "p_ai_smell": 0.60,
            "dwell_secs": 1.2,
            "trigger_line": "line 1",
            "internal_monologue": "meh",
            "dunk_or_reply_text": "",
        }, 0.0001

    res_low = asyncio.run(
        wind_tunnel.evaluate_draft(
            tech_draft,
            panel,
            api_key="mock-key",
            guard=wind_tunnel.SpendGuard(1.0),
            call_fn=mock_scroll_past,
            distribution_gate="heuristic",
            propagation_ticks=2,
        )
    )
    assert res_low["distribution_gate"]["bridged_reach_lift"] == 0.0

    # 5. Mocked Jev System One distribution gate verifies immutable shared prefix first + fallback offline
    jev_states: list[str] = []

    async def fake_jev_post(
        session: Any, url: str, payload: dict[str, Any], headers: dict[str, str], timeout_s: float = 20.0
    ) -> tuple[int, str, dict[str, str]]:
        assert url.endswith("/systemone")
        st = str(payload.get("state") or "")
        jev_states.append(st)
        is_niche = "silent_domain_practitioner" in st or "cynical_staff_eng" in st
        return 200, json.dumps({
            "answers": {
                "in_feed": {"type": "noul", "noul": 0.90 if is_niche else 0.08},
                "relevance": {"type": "score", "score": 3.6 if is_niche else 0.2},
            },
            "usage": {"input_tokens": 110, "output_tokens": 0, "cost": 0.000005},
        }), {}

    monkeypatch.setattr(wind_tunnel, "_http_post_json", fake_jev_post)
    draft_file = tmp_path / "draft.txt"
    draft_file.write_text(tech_draft, encoding="utf-8")
    out_json = tmp_path / "diag_jev.json"
    args_jev = wind_tunnel.build_parser().parse_args([
        "diagnose", str(draft_file),
        "--panel-size", "12",
        "--distribution-gate", "jev",
        "--propagation-ticks", "1",
        "--out-json", str(out_json),
    ])
    diag_res = asyncio.run(wind_tunnel.run_diagnose_cmd(args_jev, call_fn=mock_high_eng))
    assert jev_states
    assert all(s.startswith("=== DRAFT POST ===") for s in jev_states)
    prefixes = {s.split("=== READER ARCHETYPE", 1)[0] for s in jev_states}
    assert len(prefixes) == 1  # sticky prefix-cache invariant across all archetype probes!
    assert diag_res["distribution_gate"]["scorer"] == f"jev:{wind_tunnel._JEV_MODEL_ID}"
    saved_diag = json.loads(out_json.read_text(encoding="utf-8"))
    assert "effective_reach" in saved_diag["metrics"]
    assert "for_you_drop_rate" in saved_diag["distribution_gate"]

    # Without mocked _http_post_json and without key, jev falls back cleanly to heuristic
    monkeypatch.setattr(wind_tunnel, "_http_post_json", wind_tunnel._DEFAULT_HTTP_POST_JSON)
    res_fb = asyncio.run(
        wind_tunnel.evaluate_draft(
            tech_draft,
            panel,
            api_key="mock-key",
            guard=wind_tunnel.SpendGuard(1.0),
            call_fn=mock_high_eng,
            distribution_gate="jev",
            propagation_ticks=0,
        )
    )
    assert res_fb["distribution_gate"]["scorer"].endswith("->heuristic_fallback")


def test_scoped_calibration_memory_consolidation_and_source_invalidation(tmp_path: Path) -> None:
    """Verify explicitness precedence, cross-scope contradiction isolation, and CSV edit/delete invalidation."""
    # 1. Consolidation within same scope upgrades explicitness & unions source_post_ids; distinct scopes coexist!
    raw_rules = [
        {
            "mode": "quote",
            "audience_segment": "infra_engineer",
            "rule": "Avoid hype adjectives in infra quotes",
            "weight_delta": {"w_dunk": -0.6},
            "explicitness": "inferred",
            "source_post_ids": ["p1"],
        },
        {
            "mode": "quote",
            "audience_segment": "infra_engineer",
            "rule": "Avoid hype adjectives and fake claims in infra quotes",
            "weight_delta": {"w_dunk": -1.4},
            "explicitness": "empirical_csv",
            "source_post_ids": ["p2", "p3"],
        },
        {
            "mode": "quote",
            "audience_segment": "indie_builder",
            "rule": "Direct builder numbers boost bookmark rate",
            "weight_delta": {"w_dunk": 0.9},
            "explicitness": "holdout_ab",
            "source_post_ids": ["p4"],
        },
        {
            "mode": "thread",
            "audience_segment": "infra_engineer",
            "rule": "Contradictory thread framing triggers debate lifts",
            "weight_delta": {"w_dunk": 1.1},
            "explicitness": "holdout_ab",
            "source_post_ids": ["p5"],
        },
    ]
    consolidated = calibrate.consolidate_scoped_memory(raw_rules)
    assert len(consolidated) == 3  # quote/infra merged; quote/indie + thread/infra isolated
    q_inf = next(r for r in consolidated if r["scope_key"] == "quote/infra_engineer")
    assert q_inf["explicitness"] == "empirical_csv"
    assert q_inf["weight_delta"]["w_dunk"] == pytest.approx(-1.4)
    assert set(q_inf["source_post_ids"]) == {"p1", "p2", "p3"}
    assert next(r for r in consolidated if r["scope_key"] == "quote/indie_builder")["weight_delta"]["w_dunk"] == pytest.approx(0.9)
    assert next(r for r in consolidated if r["scope_key"] == "thread/infra_engineer")["weight_delta"]["w_dunk"] == pytest.approx(1.1)

    # 2. End-to-end calibrate.py CSV run + delete/edit source_post_ids invalidation
    posts_csv = tmp_path / "posts.csv"
    sim_json = tmp_path / "sim.json"
    prof_path = tmp_path / "local_profile.json"

    rows_initial = [
        {"post_id": "q1", "text": "thread tip with concrete sqlite numbers", "views": 9500, "likes": 190, "bookmarks": 140, "replies": 14, "reposts": 22},
        {"post_id": "q2", "text": "vague morning thought no concrete details", "views": 600, "likes": 8, "bookmarks": 1, "replies": 0, "reposts": 0},
        {"post_id": "t1", "text": "Post 1 benchmark breakdown\n---\nPost 2 full config", "views": 18000, "likes": 340, "bookmarks": 290, "replies": 24, "reposts": 45},
        {"post_id": "t2", "text": "Post 1 generic thread\n---\nPost 2 filler", "views": 900, "likes": 10, "bookmarks": 2, "replies": 1, "reposts": 0},
        {"post_id": "t3", "text": "Post 1 kernel memory profile\n---\nPost 2 flamegraph table", "views": 12000, "likes": 220, "bookmarks": 190, "replies": 18, "reposts": 31},
        {"post_id": "p1", "text": "Measured 2.4x faster kv cache warmup", "views": 7000, "likes": 120, "bookmarks": 85, "replies": 9, "reposts": 16},
    ]

    def write_csv(rs: list[dict[str, Any]]) -> None:
        with posts_csv.open("w", encoding="utf-8", newline="") as f:
            w = csv.DictWriter(f, fieldnames=["post_id", "text", "views", "likes", "bookmarks", "replies", "reposts"])
            w.writeheader()
            for r in rs:
                w.writerow(r)

    write_csv(rows_initial)
    sim_rows: list[dict[str, Any]] = []
    for r in rows_initial:
        hi = r["views"] > 5000
        for arch in ("silent_domain_practitioner", "oss_builder_tinkerer", "casual_2sec_scroller"):
            sim_rows.append({
                "post_id": r["post_id"],
                "archetype": arch,
                "ok": True,
                "reaction": {
                    "three_sec_decision": "stop_reading" if hi else "scroll_past",
                    "p_bookmark": 0.72 if hi else 0.02,
                    "p_like": 0.65 if hi else 0.08,
                    "p_repost": 0.30 if hi else 0.01,
                    "p_reply": 0.18 if hi else 0.01,
                    "p_quote_debate": 0.14 if hi else 0.01,
                    "p_share_copy_link": 0.35 if hi else 0.01,
                    "p_follow": 0.12 if hi else 0.01,
                    "p_quote_dunk": 0.01,
                    "p_negative": 0.01 if hi else 0.14,
                    "p_ai_smell": 0.05,
                    "dwell_secs": 32.0 if hi else 1.5,
                },
            })
    sim_json.write_text(json.dumps(sim_rows), encoding="utf-8")

    assert calibrate.main(["--posts", str(posts_csv), "--sim-results", str(sim_json), "--profile-out", str(prof_path)]) == 0
    prof_1 = json.loads(prof_path.read_text(encoding="utf-8"))
    assert prof_1["scoped_memory"]
    assert any(r["mode"] == "thread" for r in prof_1["scoped_memory"])

    # Direct invalidate_removed_sources check on edited & removed CSV rows
    p_rules = [r for r in prof_1["scoped_memory"] if "t1" in r.get("source_post_ids", []) or "q1" in r.get("source_post_ids", [])]
    assert p_rules
    manual_post_rule = calibrate.normalize_scoped_rule({
        "mode": "quote",
        "audience_segment": "infra_engineer",
        "rule": "Manual quote insight",
        "weight_delta": {"w_bm": 1.1},
        "explicitness": "holdout_ab",
        "source_post_ids": ["p1"],
        "source_hashes": {"p1": calibrate.post_content_hash({"id": "p1", **rows_initial[-1]})},
    })
    # Remove p1 -> withdrawn completely
    surv_del, rep_del = calibrate.invalidate_removed_sources([manual_post_rule], rows_initial[:-1], return_report=True)
    assert surv_del == []
    assert rep_del["withdrawn_count"] == 1
    # Edit p1 text/views -> withdrawn completely because hash changed!
    edited_rows = [*rows_initial[:-1], {**rows_initial[-1], "views": 99999, "text": "Completely rewritten post"}]
    surv_edit, rep_edit = calibrate.invalidate_removed_sources([manual_post_rule], edited_rows, return_report=True)
    assert surv_edit == []
    assert rep_edit["withdrawn_count"] == 1

    # Remove all thread rows from CSV & rerun calibrate against existing profile -> thread rules withdrawn!
    write_csv([r for r in rows_initial if not r["post_id"].startswith("t")])
    assert calibrate.main(["--posts", str(posts_csv), "--sim-results", str(sim_json), "--profile-out", str(prof_path)]) == 0
    prof_2 = json.loads(prof_path.read_text(encoding="utf-8"))
    assert prof_2["memory_invalidation"]["withdrawn_count"] >= 1
    assert not any(r["mode"] == "thread" for r in prof_2["scoped_memory"])


def test_legacy_profile_backwards_compat_and_scoped_rule_application(tmp_path: Path) -> None:
    """Ensure legacy local_profile.json without scoped_memory works, and matching (mode, segment) rules apply selectively."""
    # 1. Legacy profile backwards compat: 2-tuple load_profile & 3-tuple load_profile_with_memory
    legacy_path = tmp_path / "legacy_profile.json"
    legacy_path.write_text(
        json.dumps({
            "status": "calibrated",
            "archetype_weights": {"silent_domain_practitioner": 0.25},
            "algo_weights": {"w_bm": 4.2},
        }),
        encoding="utf-8",
    )
    arch_w, algo_w = wind_tunnel.load_profile(legacy_path)
    assert arch_w["silent_domain_practitioner"] == pytest.approx(0.25)
    assert algo_w["w_bm"] == pytest.approx(4.2)
    arch_w2, algo_w2, mem_legacy = wind_tunnel.load_profile_with_memory(legacy_path)
    assert mem_legacy == []
    assert algo_w2["w_bm"] == pytest.approx(4.2)
    assert arch_w2["silent_domain_practitioner"] == pytest.approx(0.25)

    # 2. Scoped profile applies ONLY matching (mode, audience_segment) rule in diagnose/ab/hillclimb
    scoped_path = tmp_path / "scoped_profile.json"
    scoped_path.write_text(
        json.dumps({
            "algo_weights": dict(calibrate.DEFAULT_ALGO_WEIGHTS),
            "archetype_weights": dict(calibrate.DEFAULT_ARCHETYPE_WEIGHTS),
            "scoped_memory": [
                {
                    "mode": "quote",
                    "audience_segment": "infra_engineer",
                    "rule": "Quote-replies need crisp numbers",
                    "weight_delta": {"w_bm": 3.0},
                    "explicitness": "empirical_csv",
                    "source_post_ids": ["p1"],
                },
                {
                    "mode": "thread",
                    "audience_segment": "infra_engineer",
                    "rule": "Thread bookmarks less weighted",
                    "weight_delta": {"w_bm": -3.0},
                    "explicitness": "empirical_csv",
                    "source_post_ids": ["p2"],
                },
            ],
        }),
        encoding="utf-8",
    )
    _, _, scoped_rules = wind_tunnel.load_profile_with_memory(scoped_path)

    async def mock_react(**_: Any) -> tuple[dict[str, Any], float]:
        return {
            "three_sec_decision": "stop_reading",
            "reaction_tag": "bookmark",
            "p_bookmark": 0.60,
            "p_like": 0.40,
            "p_repost": 0.15,
            "p_reply": 0.10,
            "p_quote_debate": 0.08,
            "p_quote_dunk": 0.01,
            "p_share_copy_link": 0.20,
            "p_follow": 0.08,
            "p_negative": 0.02,
            "p_ai_smell": 0.05,
            "dwell_secs": 20.0,
            "trigger_line": "line 1",
            "internal_monologue": "solid",
            "dunk_or_reply_text": "",
        }, 0.0001

    panel = wind_tunnel.build_panel(12, seed=2026)
    res_quote = asyncio.run(
        wind_tunnel.evaluate_draft(
            "Yeah benchmarks beat guesses here",
            panel,
            api_key="mock-key",
            guard=wind_tunnel.SpendGuard(1.0),
            scoped_rules=scoped_rules,
            draft_mode="quote",
            call_fn=mock_react,
        )
    )
    res_thread = asyncio.run(
        wind_tunnel.evaluate_draft(
            "Post 1\n---\nPost 2",
            panel,
            api_key="mock-key",
            guard=wind_tunnel.SpendGuard(1.0),
            scoped_rules=scoped_rules,
            draft_mode="thread",
            call_fn=mock_react,
        )
    )
    assert res_quote["metrics"]["scoped_engage_delta"] > 0.0
    assert res_thread["metrics"]["scoped_engage_delta"] < 0.0
    assert res_quote["metrics"]["raw_score"] > res_thread["metrics"]["raw_score"]
    assert len(res_quote["applied_scoped_rules"]) == 1
    assert res_quote["applied_scoped_rules"][0]["scope"] == "quote/infra_engineer"

    # Synthetic Namespace compatibility (existing caller pattern without --distribution-gate attr)
    draft_p = tmp_path / "q.txt"
    draft_p.write_text("measured latency on our box dropped 40%", encoding="utf-8")
    ns_legacy = argparse.Namespace(
        draft=str(draft_p),
        model="deepseek/deepseek-v4.1-flash-1017",
        models=None,
        panel=None,
        or_preset="speed_fp8",
        panel_size=12,
        budget_usd=0.2,
        seed=42,
        profile=str(scoped_path),
        content_mode="quote",
        has_media=False,
        is_article=False,
        quoted_text="orig tweet",
        quoted_file=None,
        max_chars=12000,
        out_json=None,
        out_md=None,
    )
    diag_ns = asyncio.run(wind_tunnel.run_diagnose_cmd(ns_legacy, call_fn=mock_react))
    assert diag_ns["applied_scoped_rules"][0]["scope"] == "quote/infra_engineer"
    assert "distribution_gate" not in diag_ns

    # 3. Verify ab & hillclimb also honor --profile scoped_memory + --distribution-gate + --propagation-ticks
    draft_a = tmp_path / "arm_a.txt"
    draft_b = tmp_path / "arm_b.txt"
    draft_a.write_text("sqlite kv cache latency dropped 40% measured benchmark", encoding="utf-8")
    draft_b.write_text("vague opinion without benchmarks", encoding="utf-8")
    ab_args = wind_tunnel.build_parser().parse_args([
        "ab", str(draft_a), str(draft_b),
        "--mode", "quote",
        "--profile", str(scoped_path),
        "--panel-size", "12",
        "--distribution-gate", "heuristic",
        "--propagation-ticks", "1",
    ])
    ab_res = asyncio.run(wind_tunnel.run_ab_cmd(ab_args, call_fn=mock_react))
    assert ab_res["distribution_gate"]["mode"] == "heuristic"
    assert ab_res["arms"][0]["applied_scoped_rules"][0]["scope"] == "quote/infra_engineer"

    seen_hc_prompts: list[str] = []

    async def mock_hc_scoped(*, user_prompt: str, **_: Any) -> tuple[dict[str, Any], float]:
        if "CURRENT METRICS:" in user_prompt:
            seen_hc_prompts.append(user_prompt)
            return {"candidates": ["I measured sqlite cache latency down 45% on our prod kernel"]}, 0.0001
        return await mock_react()

    hc_args = wind_tunnel.build_parser().parse_args([
        "hillclimb", str(draft_a),
        "--mode", "quote",
        "--profile", str(scoped_path),
        "--panel-size", "12",
        "--holdout-panel-size", "12",
        "--max-rounds", "1",
        "--candidates", "1",
        "--distribution-gate", "heuristic",
        "--propagation-ticks", "1",
    ])
    hc_res = asyncio.run(wind_tunnel.run_hillclimb_cmd(hc_args, call_fn=mock_hc_scoped))
    assert hc_res["distribution_gate"]["mode"] == "heuristic"
    assert hc_res["applied_scoped_rules"][0]["scope"] == "quote/infra_engineer"
    assert any("CALIBRATED SCOPED MEMORY RULES" in p and "Quote-replies need crisp numbers" in p for p in seen_hc_prompts)


def test_wind_tunnel_cli_help_and_distribution_flags_smoke() -> None:
    """Verify CLI parser --help exposes new flags cleanly without runtime issues."""
    parser = wind_tunnel.build_parser()
    for sub in ("diagnose", "ab", "hillclimb"):
        args = parser.parse_args(
            [sub, *(["a.txt", "b.txt"] if sub == "ab" else ["draft.txt"]), "--distribution-gate", "heuristic", "--propagation-ticks", "2"]
        )
        assert args.distribution_gate == "heuristic"
        assert args.propagation_ticks == 2
    help_diag = parser.format_help()
    assert "diagnose" in help_diag and "calibrate" in help_diag
    cal_ns = calibrate._parse_args(["--posts", "p.csv", "--sim-results", "s.json", "--profile-out", "out.json", "--existing-profile", "prev.json"])
    assert cal_ns.existing_profile == "prev.json"


def test_proof_artifact_density_vs_empty_hot_take_impression_bait() -> None:
    """Verify concrete verifiable proof artifacts score far higher than empty hot-take impression bait."""
    proof_post = (
        "Ripped Chromium out of our 4K renderer for a 156 KB C99 + Metal binary piped to ffmpeg. "
        "Measured 330x faster 1920x1080 renders across 12 benchmark scenes with 0 regressions: "
        "https://github.com/example/clean-metal-renderer"
    )
    hot_take_bait = (
        "Unpopular opinion: AI agents will replace every junior engineer in 6 months. "
        "Everyone is sleeping on this shift. Agree? Bookmark this and reply with your thoughts!"
    )
    organic_peer = "yeah I ripped out the mid-loop critic yesterday and honestly nothing broke"
    analytical_quote = 'Do not use empty bait like "hot take" or "bookmark this" when writing tech notes.'

    sig_proof = calibrate.extract_post_signals(proof_post, has_media=True)
    sig_bait = calibrate.extract_post_signals(hot_take_bait, has_media=False)
    sig_peer = calibrate.extract_post_signals(organic_peer, has_media=False)
    sig_quote = calibrate.extract_post_signals(analytical_quote, has_media=False)

    assert sig_proof["proof_density"] >= 0.70
    assert sig_proof["impression_bait_risk"] == pytest.approx(0.0)
    assert set(sig_proof["proof_signals"]["artifact_tags"]) >= {
        "specific_numbers",
        "code_or_repo",
        "demo_or_media",
        "benchmark_rigor",
    }

    assert sig_bait["proof_density"] == pytest.approx(0.0)
    assert sig_bait["impression_bait_risk"] >= 0.80
    assert sig_peer["impression_bait_risk"] == pytest.approx(0.0)
    assert sig_quote["impression_bait_risk"] == pytest.approx(0.0)

    conv_proof = calibrate.compute_conversion_efficiency({}, post_signals=sig_proof)
    conv_bait = calibrate.compute_conversion_efficiency({}, post_signals=sig_bait)
    assert conv_proof["conversion_efficiency"] > conv_bait["conversion_efficiency"] + 0.50
    assert conv_proof["conversion_signal"] > conv_bait["conversion_signal"] + 0.50
    assert conv_proof["conversion_tier"] == "high_conversion_artifact"
    assert conv_bait["conversion_tier"] == "low_conversion_impression_bait"
    assert conv_proof["estimated_follows_per_1k"] > conv_bait["estimated_follows_per_1k"] * 5.0


def test_conversion_efficiency_surfaces_in_evaluate_diagnose_ab_and_receipt(tmp_path: Path) -> None:
    """Ensure proof-rich artifacts beat hot-take impression bait on conversion efficiency even under neutral reactions."""
    proof_txt = (
        "Built a WebGL2 SDF extraction game (319 KB raw, 74.8 KB gzip, 29/29 tests passing) "
        "with deterministic ?record=1 playtest API and 2-min demo MP4 attached: "
        "https://github.com/example/sdf-cavern"
    )
    bait_txt = (
        "Hot take: nobody is talking about how fast coding models are making old skills obsolete "
        "in 12 months. Agree? Bookmark this!"
    )
    proof_file = tmp_path / "proof.txt"
    bait_file = tmp_path / "bait.txt"
    proof_file.write_text(proof_txt, encoding="utf-8")
    bait_file.write_text(bait_txt, encoding="utf-8")

    # Even with identical surface reactions, deterministic proof artifacts + bait detection separate conversion efficiency.
    async def mock_identical(**_: Any) -> tuple[dict[str, Any], float]:
        return {
            "three_sec_decision": "stop_reading",
            "reaction_tag": "constructive_reply",
            "p_bookmark": 0.25,
            "p_like": 0.55,
            "p_repost": 0.12,
            "p_reply": 0.18,
            "p_quote_debate": 0.30,
            "p_quote_dunk": 0.02,
            "p_share_copy_link": 0.10,
            "p_follow": 0.06,
            "p_negative": 0.03,
            "p_ai_smell": 0.08,
            "dwell_secs": 18.0,
            "trigger_line": "line 1",
            "internal_monologue": "ok",
            "dunk_or_reply_text": "",
        }, 0.0001

    diag_proof = asyncio.run(
        wind_tunnel.run_diagnose_cmd(
            wind_tunnel.build_parser().parse_args(["diagnose", str(proof_file), "--panel-size", "12", "--has-media"]),
            call_fn=mock_identical,
        )
    )
    diag_bait = asyncio.run(
        wind_tunnel.run_diagnose_cmd(
            wind_tunnel.build_parser().parse_args(["diagnose", str(bait_file), "--panel-size", "12"]),
            call_fn=mock_identical,
        )
    )
    assert diag_proof["metrics"]["proof_density"] > 0.75
    assert diag_bait["metrics"]["proof_density"] == pytest.approx(0.0)
    assert diag_proof["metrics"]["conversion_efficiency"] > diag_bait["metrics"]["conversion_efficiency"] + 0.30
    assert diag_proof["metrics"]["conversion_signal"] > diag_bait["metrics"]["conversion_signal"] + 0.30
    assert diag_proof["proof_receipt"]["conversion_efficiency"] == pytest.approx(
        diag_proof["metrics"]["conversion_efficiency"], abs=1e-4
    )
    assert "Conversion Lens:" in wind_tunnel.format_diagnose_markdown(diag_proof, 0.01)

    ab_res = asyncio.run(
        wind_tunnel.run_ab_cmd(
            wind_tunnel.build_parser().parse_args(["ab", str(bait_file), str(proof_file), "--panel-size", "12"]),
            call_fn=mock_identical,
        )
    )
    arm_by_file = {a["file"]: a for a in ab_res["arms"]}
    assert arm_by_file[str(proof_file)]["metrics"]["conversion_efficiency"] > (
        arm_by_file[str(bait_file)]["metrics"]["conversion_efficiency"] + 0.25
    )


def test_calibration_conversion_diagnostics_and_native_parity(tmp_path: Path) -> None:
    """Ground calibration conversion_diagnostics in empirical follower-per-impression divergence."""
    csv_path = tmp_path / "april_regime.csv"
    rows = []
    sim_by_post: dict[str, list[dict[str, Any]]] = {}
    for i in range(10):
        is_proof = i % 2 == 1
        pid = f"p{i}"
        if is_proof:
            # 83K impressions -> 562 followers regime + high bookmark-to-impression
            views = 83_000 + i * 1_000
            followers = 562 + i * 5
            bookmarks = 2_400 + i * 40
            likes = 1_100 + i * 20
            text = (
                f"Benchmark #{i}: measured 10/12 tasks at 156 KB binary and 330x faster render "
                f"with controlled baseline table: https://github.com/example/bench-{i}"
            )
        else:
            # 300K impressions -> 10 followers impression-bait regime
            views = 300_000 + i * 5_000
            followers = 10
            bookmarks = 90 + i * 5
            likes = 4_800 + i * 100
            text = (
                f"Hot take #{i}: everyone is sleeping on how AI will replace junior engineers in 6 months. "
                "Agree? Bookmark this and reply with your thoughts!"
            )
        rows.append({
            "post_id": pid,
            "text": text,
            "impressions": views,
            "bookmarks": bookmarks,
            "likes": likes,
            "replies": 40,
            "reposts": 30,
            "new_followers": followers,
            "has_media": "true" if is_proof else "false",
        })
        sim_by_post[pid] = [
            {
                "post_id": pid,
                "archetype": "silent_domain_practitioner",
                "ok": True,
                "reaction": {
                    "three_sec_decision": "stop_reading",
                    "p_bookmark": 0.72 if is_proof else 0.03,
                    "p_like": 0.50 if is_proof else 0.65,
                    "p_repost": 0.28 if is_proof else 0.12,
                    "p_reply": 0.12,
                    "p_quote_debate": 0.10 if is_proof else 0.42,
                    "p_quote_dunk": 0.01 if is_proof else 0.10,
                    "p_share_copy_link": 0.35 if is_proof else 0.02,
                    "p_follow": 0.22 if is_proof else 0.003,
                    "p_negative": 0.01 if is_proof else 0.12,
                    "p_ai_smell": 0.04 if is_proof else 0.35,
                    "dwell_secs": 42.0 if is_proof else 6.0,
                },
            }
        ]

    with csv_path.open("w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=list(rows[0].keys()))
        writer.writeheader()
        writer.writerows(rows)

    loaded = calibrate.load_posts_file(csv_path)
    assert len(loaded) == 10
    assert loaded[0]["followers"] == 10
    assert loaded[1]["followers"] == 567

    prof_py = calibrate.fit_calibration_profile(loaded, sim_by_post, backend="python")
    prof_auto = calibrate.fit_calibration_profile(loaded, sim_by_post, backend="auto")
    assert prof_py == prof_auto

    cd = prof_py["conversion_diagnostics"]
    assert cd["has_follower_data"] is True
    assert cd["benchmark_reference"]["low_conversion_follows_per_1k"] == pytest.approx(0.0333, abs=1e-4)
    assert cd["benchmark_reference"]["high_conversion_follows_per_1k"] == pytest.approx(6.7711, abs=1e-4)
    cohort = cd["high_proof_vs_low_proof"]
    assert cohort["high_proof_bm_to_impression"] > cohort["low_proof_bm_to_impression"] * 10.0
    assert cohort["high_proof_follows_per_1k"] > cohort["low_proof_follows_per_1k"] * 100.0
    assert cohort["follower_conversion_lift_x"] > 100.0
    assert prof_py["after_holdout"]["rho_proof_vs_bm_rate"] > 0.5
    assert prof_py["after_holdout"]["rho_conv_vs_follows_per_1k"] > 0.5

