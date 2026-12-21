"""Tests for codex-quota-watch per-request 272K cliff pricing and circuit-breaker alerts."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

CLI = Path(__file__).resolve().parents[1] / "codex-quota-watch"


def _write_session(path: Path, events: list[dict]) -> None:
    path.write_text("\n".join(json.dumps(e) for e in events) + "\n", encoding="utf-8")


def test_per_request_272k_cliff_and_compaction_alert(tmp_path: Path) -> None:
    sess = tmp_path / "rollout-1.jsonl"
    _write_session(
        sess,
        [
            {"timestamp": "2026-12-20T20:00:00Z", "type": "session_meta", "payload": {"cwd": "/tmp/demo"}},
            {"timestamp": "2026-12-20T20:00:01Z", "type": "turn_context", "payload": {"model": "gpt-6.3-astra", "effort": "persistent"}},
            {
                "timestamp": "2026-12-20T20:05:00Z",
                "type": "event_msg",
                "payload": {
                    "type": "token_count",
                    "info": {
                        "last_token_usage": {"input_tokens": 100_000, "cached_input_tokens": 90_000, "output_tokens": 10_000},
                        "total_token_usage": {"input_tokens": 100_000, "cached_input_tokens": 90_000, "output_tokens": 10_000, "reasoning_output_tokens": 3_000},
                    },
                    "rate_limits": {"primary": {"used_percent": 10.0}},
                },
            },
            {"timestamp": "2026-12-20T20:10:00Z", "type": "compacted", "payload": {}},
            {"timestamp": "2026-12-20T20:20:00Z", "type": "compacted", "payload": {}},
            {
                "timestamp": "2026-12-20T20:25:00Z",
                "type": "event_msg",
                "payload": {
                    "type": "token_count",
                    "info": {
                        # Crosses 272K cliff on request 2: 20k uncached * $16 + 260k cached * $0.80 + 10k out * $60 = $1.128
                        "last_token_usage": {"input_tokens": 280_000, "cached_input_tokens": 260_000, "output_tokens": 10_000},
                        "total_token_usage": {"input_tokens": 380_000, "cached_input_tokens": 350_000, "output_tokens": 20_000, "reasoning_output_tokens": 7_000},
                    },
                    "rate_limits": {"primary": {"used_percent": 12.5}},
                },
            },
        ],
    )
    proc = subprocess.run(
        [sys.executable, str(CLI), "--sessions-dir", str(tmp_path), "--json", "--alert", "--max-compactions", "2", "--max-api-usd", "50"],
        capture_output=True, text=True, check=False,
    )
    assert proc.returncode == 2
    data = json.loads(proc.stdout)
    assert data["alert_count"] == 1
    row = data["sessions"][0]
    assert row["compactions"] == 2
    assert row["cliff_requests"] == 1
    assert row["primary_rl_delta_pct"] == 2.5
    # Req 1: (10k*8 + 90k*0.4 + 10k*40)/1e6 = 0.516; Req 2: (20k*16 + 260k*0.8 + 10k*60)/1e6 = 1.128 -> 1.644 -> 1.64
    assert row["api_eq_usd"] == 1.64
    reasons = data["alerts"][0]["reasons"]
    assert any("compactions=2>=2" in r for r in reasons)
    assert any("crossed_272k_cliff=1x" in r for r in reasons)


def test_clean_session_returns_zero(tmp_path: Path) -> None:
    sess = tmp_path / "clean.jsonl"
    _write_session(
        sess,
        [
            {"timestamp": "2026-12-20T20:00:00Z", "type": "turn_context", "payload": {"model": "gpt-6.3-astra", "effort": "high"}},
            {
                "timestamp": "2026-12-20T20:01:00Z",
                "type": "event_msg",
                "payload": {
                    "type": "token_count",
                    "info": {
                        "last_token_usage": {"input_tokens": 50_000, "cached_input_tokens": 45_000, "output_tokens": 2_000},
                        "total_token_usage": {"input_tokens": 50_000, "cached_input_tokens": 45_000, "output_tokens": 2_000},
                    },
                },
            },
        ],
    )
    proc = subprocess.run(
        [sys.executable, str(CLI), "--sessions-dir", str(tmp_path), "--json", "--alert"],
        capture_output=True, text=True, check=False,
    )
    assert proc.returncode == 0
    assert json.loads(proc.stdout)["alert_count"] == 0
