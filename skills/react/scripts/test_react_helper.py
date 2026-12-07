"""Offline unit tests for /react skill helper (zero network calls)."""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path

import react_helper as rh


def test_fetch_context_raw_text(tmp_path: Path) -> None:
    res = rh.fetch_context("Someone claims 3-bit quants beat 4-bit on coding.", workspace=tmp_path)
    assert res["ok"] is True
    assert res["kind"] == "raw_text"


def test_fetch_context_mocked_x_url(tmp_path: Path) -> None:
    def fake_get(url: str) -> tuple[int, str]:
        assert "api.fxtwitter.com/builder/status/12345" in url
        return (
            200,
            json.dumps(
                {
                    "tweet": {
                        "text": "New local quant drops VRAM by 4 GB!",
                        "author": {"screen_name": "builder"},
                        "likes": 42,
                        "retweets": 5,
                        "replies": 3,
                        "views": 1200,
                    }
                }
            ),
        )

    res = rh.fetch_context(
        "https://x.com/builder/status/12345",
        workspace=tmp_path,
        http_get=fake_get,
    )
    assert res["ok"] is True
    assert res["kind"] == "x_post"
    assert res["author"] == "@builder"
    assert res["metrics"]["likes"] == 42


def test_fetch_context_signal_alert_id(tmp_path: Path) -> None:
    db_path = tmp_path / "data" / "signal" / "signal.db"
    db_path.parent.mkdir(parents=True)
    conn = sqlite3.connect(db_path)
    conn.executescript(
        """
        CREATE TABLE items (id INTEGER PRIMARY KEY, source_type TEXT, source_name TEXT, url TEXT, author TEXT, title TEXT, content TEXT);
        CREATE TABLE classifications (id INTEGER PRIMARY KEY, item_id INTEGER, label TEXT, credibility REAL, wave_velocity REAL, pillar_fit REAL, composite_score REAL, summary_2line TEXT, fact_check TEXT, suggested_angle TEXT);
        CREATE TABLE alerts (id INTEGER PRIMARY KEY, item_id INTEGER, classification_id INTEGER, sent_at TEXT);
        INSERT INTO items VALUES (1, 'github', 'llama.cpp', 'https://github.com/ggml-org/llama.cpp', '@ggerganov', 'New release', 'Fast KV cache');
        INSERT INTO classifications VALUES (1, 1, 'BREAKING_WAVE', 90, 85, 92, 89, 'Fast KV cache release', '1st-party repo', 'Test on 24 GB GPU');
        INSERT INTO alerts VALUES (7, 1, 1, '2026-12-06T12:00:00Z');
        """
    )
    conn.commit()
    conn.close()

    res = rh.fetch_context("alert:7", workspace=tmp_path)
    assert res["ok"] is True
    assert res["kind"] == "signal_alert"
    assert res["label"] == "BREAKING_WAVE"
    assert res["alert_id"] == 7


def test_discover_workspace_taste_and_gate_blocks_banned_and_opsec(tmp_path: Path) -> None:
    taste_dir = tmp_path / "context" / "taste"
    taste_dir.mkdir(parents=True)
    (taste_dir / "terminology.md").write_text(
        "# Terminology\n\n## Core Mission\n- **Local First**: run on home GPUs.\n\n## Banned Terms\n- **game-changer**: hype word.\n",
        encoding="utf-8",
    )

    bad = rh.gate_draft(
        "This is a game-changer for /Users/alice/dev/secret and CVE-2026-9999!",
        workspace=tmp_path,
        fmt="post",
    )
    assert bad["ok"] is False
    assert any("game-changer" in f for f in bad["fails"])
    assert any("OPSEC" in f for f in bad["fails"])

    good = rh.gate_draft(
        "Faster tok/s can still finish coding tasks slower when a 3-bit quant loops. Measure solved rate and wall time first.",
        workspace=tmp_path,
        fmt="post",
    )
    assert good["ok"] is True
    assert good["fails"] == []


def test_gate_enforces_format_caps(tmp_path: Path) -> None:
    too_long = rh.gate_draft("a" * 285, workspace=tmp_path, fmt="post")
    assert too_long["ok"] is False

    thread_bad = rh.gate_draft("Short beat one.\n\n---\n\n" + ("x" * 285), workspace=tmp_path, fmt="thread")
    assert thread_bad["ok"] is False
    assert any("post 2 exceeds 280" in f for f in thread_bad["fails"])

    li_bad = rh.gate_draft("1/ Here is my X thread pasted on LinkedIn.", workspace=tmp_path, fmt="linkedin")
    assert li_bad["ok"] is False
