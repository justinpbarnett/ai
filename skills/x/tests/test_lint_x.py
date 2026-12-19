"""Unit tests for skills/x/scripts/lint_x.py (Two-Mode voice + Mode-A AI-smell checks)."""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

import pytest

_SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "lint_x.py"
_SPEC = importlib.util.spec_from_file_location("lint_x", _SCRIPT)
assert _SPEC and _SPEC.loader
lint_x = importlib.util.module_from_spec(_SPEC)
sys.modules["lint_x"] = lint_x
_SPEC.loader.exec_module(lint_x)


@pytest.mark.parametrize("mode", ["post", "quote", "thread", "article"])
@pytest.mark.parametrize(
    "phrase",
    [
        "Wait until the end",
        "watch till the end",
        "watch until the end",
        "STOP  Scrolling",
        "nobody is talking about",
        "no one is talking about",
        "this changes everything",
        "you won't believe",
        "you won\u2019t believe",
    ],
)
def test_blocks_b2c_engagement_bait(mode: str, phrase: str) -> None:
    draft = f"{phrase}! I ran 50 tests."
    if mode == "thread":
        draft = f"Your cache hit rate rose to 98%.\n---\n{draft}"
    result = lint_x.lint_text(draft, mode=mode)
    assert result["ok"] is False
    assert any(f"B2C engagement bait ({phrase!r})" in fail for fail in result["fails"])


@pytest.mark.parametrize(
    "draft",
    [
        "I measured 0ms wait times in 50 runs. We read until the end of the buffer before we stop the worker.",
        'I ran 50 parser tests.\n```python\ntext = "stop scrolling"\n```',
    ],
)
def test_allows_technical_proof_and_fenced_code(draft: str) -> None:
    result = lint_x.lint_text(draft, mode="post")
    assert result["ok"] is True
    assert result["fails"] == []


def test_natural_first_person_passes_mode_a_post_and_quote() -> None:
    """Earned builder 'I'/'my' must NOT trigger warnings in Mode-A post/quote."""
    draft = (
        "yeah I ripped out every mid-loop critic prompt from my local agent harness last month. "
        "kept only a hard loop killer and a plain timestamp on tool output, and nothing broke."
    )
    res_q = lint_x.lint_text(draft, mode="quote")
    res_p = lint_x.lint_text(draft, mode="post")
    assert res_q["ok"] is True
    assert res_q["fails"] == []
    assert res_q["warns"] == []
    assert res_p["ok"] is True
    assert res_p["warns"] == []


def test_self_congratulatory_hype_still_warns() -> None:
    """Self-congratulatory announcement fluff still gets warned even though natural 'I' is allowed."""
    draft = "I'm so thrilled to announce our new local runner! Works great on laptops."
    res = lint_x.lint_text(draft, mode="post")
    assert res["ok"] is True
    assert any("self-congratulatory" in w for w in res["warns"])


def test_mode_a_blocks_ai_checklist_colon_and_aphorism_closer() -> None:
    """Mode-A quote/short post rejects numbered lists, colon-openers, aphorism closers, and >280c bloat."""
    ai_quote = (
        "Before you rip out your harness after seeing +89% reviewer overhead, keep the 3 guards:\n\n"
        "1. Deterministic loop killers in local code.\n"
        "2. Append elapsed-time cues to tool results.\n"
        "3. SQLite WAL mailbox beats rigid agent org charts.\n\n"
        "Delete nagging prompts. Keep zero-token physics and hard checks."
    )
    assert len(ai_quote) > 280
    res = lint_x.lint_text(ai_quote, mode="quote")
    assert res["ok"] is False
    joined_fails = "\n".join(res["fails"])
    assert "numbered list" in joined_fails
    assert "colon-opener" in joined_fails
    assert "aphorism closer" in joined_fails
    assert "exceeds 280 chars" in joined_fails
    assert any("didactic opener" in w for w in res["warns"])


def test_mode_a_has_media_allows_up_to_320_chars() -> None:
    draft = (
        "I ran 582 multi-model swarm calls today and hit a weird failure mode in our own judge loop. "
        "Turns out one model scored every draft 3 points higher than the strict judge, "
        "and pairwise finals flipped 66.7% of the time when we swapped A and B. "
        "Full chart attached so you can see the gap clearly."
    )
    assert 280 < len(draft) <= 320
    res_no_media = lint_x.lint_text(draft, mode="post", has_media=False)
    res_media = lint_x.lint_text(draft, mode="post", has_media=True)
    assert res_no_media["ok"] is False
    assert res_media["ok"] is True


def test_mode_b_long_post_and_thread_allow_structured_lists() -> None:
    """Mode B (--long post, thread, article) allows structured checklists/tables cleanly."""
    long_draft = (
        "Why your single-model judge breaks once you wire it to an automated loop:\n\n"
        "1. One model family grades 3 points easier than another on the same rubric.\n"
        "2. Pairwise judges flip winners when you swap slot A and slot B.\n"
        "3. Goodhart shortcuts win fast unless hard deterministic tests run underneath."
    )
    res_long = lint_x.lint_text(long_draft, mode="post", long_post=True)
    assert res_long["ok"] is True

    thread = (
        "I ran 582 swarm calls today and caught three silent bugs in our own judge loop.\n\n"
        "---\n\n"
        "1. Family leniency gap: +3.0 points between cheap models.\n"
        "2. Pairwise slot flip: 66.7% flips when swapping A/B.\n"
        "3. Fixed both with z-scores and order-swapped pairs."
    )
    res_thread = lint_x.lint_text(thread, mode="thread")
    assert res_thread["ok"] is True


def test_mode_a_warns_on_disembodied_jargon_wall() -> None:
    jargon = (
        "Deterministic telemetry orchestration with pairwise calibration and borda heuristics "
        "prevents latency variance across sharding pipelines and sqlite wal invariants."
    )
    res = lint_x.lint_text(jargon, mode="quote")
    assert any("disembodied jargon wall" in w for w in res["warns"])
