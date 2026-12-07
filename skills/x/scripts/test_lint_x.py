#!/usr/bin/env python3
"""Unit tests for scripts/lint_x.py."""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import lint_x  # noqa: E402


def test_clean_post_with_cli_flag_passes() -> None:
    text = (
        "Most local LLM setups starve live traffic when batch jobs start. "
        "Run your batch worker with --workers 4 behind a priority proxy and your live "
        "requests hold 0ms wait times."
    )
    res = lint_x.lint_text(text, mode="post")
    assert res["ok"] is True, res
    assert res["fails"] == []
    assert res["warns"] == []


def test_blocks_emdash_hashtag_emoji_bait_tell_and_opsec() -> None:
    bad = (
        "Bookmark this thread — check /Users/alice/secret at 100.117.22.112 "
        "for a game-changer #AI 🔥"
    )
    res = lint_x.lint_text(bad, mode="post")
    assert res["ok"] is False
    joined = " | ".join(res["fails"])
    assert "emdash" in joined
    assert "hashtag" in joined
    assert "emoji" in joined
    assert "bookmark bait" in joined
    assert "AI-slop tell" in joined
    assert "local home path" in joined
    assert "Tailscale CGNAT IP" in joined


def test_warns_on_diary_opening_hook() -> None:
    diary = "I spent all day tweaking my local server config and I feel tired now."
    res = lint_x.lint_text(diary, mode="post")
    assert res["ok"] is True
    assert any("focuses on 'I'" in w for w in res["warns"])


def test_thread_checks_every_beat_and_artifact() -> None:
    thread = (
        "Your coding agent fails because you skip fast local checks.\n"
        "---\n"
        "Here is the 3-step loop that cut our broken diffs in half:\n"
        "1. Run unit tests inside Docker.\n"
        "2. Print the exact failing line.\n"
        "3. Cap timeouts at 10 seconds.\n"
        "---\n"
        "Fix the feedback loop before you pay for a bigger model."
    )
    res = lint_x.lint_text(thread, mode="thread")
    assert res["ok"] is True, res
    assert res["warns"] == []
    assert res["summary"]["post_count"] == 3


def test_article_preserves_table_and_passes_readability() -> None:
    article = (
        "# Why your local coding agent stalls\n\n"
        "## The hidden bottleneck\n\n"
        "Your coding agent fails because you skip fast local checks.\n\n"
        "Switch the loop once and you cut broken diffs in half.\n\n"
        "That's the whole game.\n\n"
        "| Setup | Pass Rate | Wait |\n"
        "| --- | --- | --- |\n"
        "| Raw model | 52% | 0ms |\n"
        "| Sandboxed loop | 68% | 0ms |\n\n"
        "Pick the fast unit test loop first when you ship code every day.\n\n"
        "You don't need a bigger model to beat bad defaults."
    )
    res = lint_x.lint_text(article, mode="article")
    assert res["ok"] is True, res
    assert res["summary"]["has_artifact"] is True
    assert res["warns"] == []


def test_casual_voice_with_aside_passes_cleanly() -> None:
    text = (
        "Faster tok/s doesn't mean faster coding. I ran a 3-bit quant on my 3090 "
        "that was 1.35x faster on paper and still finished tasks 23% slower "
        "(it just burned way more tokens getting stuck). Check tokens per task before you switch."
    )
    res = lint_x.lint_text(text, mode="post")
    assert res["ok"] is True, res
    assert res["fails"] == []
    assert res["warns"] == []


def test_flags_corporate_stiff_and_filler_phrasing() -> None:
    corporate = (
        "You should leverage our best-in-class workflow in order to streamline "
        "deployments for stakeholders. Furthermore, utilize automated checks."
    )
    res = lint_x.lint_text(corporate, mode="post")
    assert res["ok"] is False
    fails = " | ".join(res["fails"])
    warns = " | ".join(res["warns"])
    assert "best-in-class" in fails
    assert "in order to" in fails
    assert "stiff/corporate phrasing" in warns
    assert "leverage" in warns
    assert "furthermore" in warns


def test_warns_on_dense_formal_post_readability() -> None:
    dense = (
        "Organizations implementing autonomous computational infrastructure consistently "
        "underestimate architectural orchestration complexity.\n\n"
        "Evaluating concurrent synchronization bottlenecks across distributed "
        "microservices environments and heterogeneous observability pipelines "
        "introduces substantial operational overhead for engineering teams."
    )
    res = lint_x.lint_text(dense, mode="post", long_post=True)
    assert res["ok"] is True
    assert any("reads formal/dense" in w for w in res["warns"]), res["warns"]


if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("test_") and callable(fn):
            fn()
    print("All lint_x tests passed.")
