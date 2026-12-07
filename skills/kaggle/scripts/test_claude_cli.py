"""Unit tests for skills/kaggle/scripts/claude_cli.py."""

from __future__ import annotations

import json

import pytest
from claude_cli import build_command, build_env, parse_envelope


def test_build_env_strips_nested_and_api_key_vars() -> None:
    env = build_env({"PATH": "/usr/bin", "CLAUDECODE": "1", "ANTHROPIC_API_KEY": "sk-ant-test"})
    assert "CLAUDECODE" not in env
    assert "ANTHROPIC_API_KEY" not in env
    assert env["PATH"] == "/usr/bin"


def test_judge_command_is_read_only_and_lean() -> None:
    cmd = build_command(
        mode="judge",
        prompt="Score entries",
        model="opus",
        effort="high",
        schema_json='{"type":"object"}',
        add_dirs=["/tmp/wt1", "/tmp/wt2"],
    )
    assert cmd[:4] == ["claude", "-p", "Score entries", "--model"]
    assert "--no-session-persistence" in cmd
    assert "--disable-slash-commands" in cmd
    assert "--strict-mcp-config" in cmd
    assert "--dangerously-skip-permissions" not in cmd
    assert cmd.count("--add-dir") == 2
    assert "Read,Glob,Grep" in cmd


def test_compete_command_supports_resume_and_skips_no_persistence() -> None:
    cmd = build_command(mode="compete", prompt="Fix defects", resume="sess-123")
    assert "--dangerously-skip-permissions" in cmd
    assert "--no-session-persistence" not in cmd
    assert "--resume" in cmd
    assert "sess-123" in cmd


def test_parse_envelope_extracts_structured_output_and_raises_on_error() -> None:
    ok_json = json.dumps({"is_error": False, "session_id": "s1", "structured_output": {"entries": []}})
    parsed = parse_envelope(ok_json)
    assert parsed["session_id"] == "s1"
    assert parsed["payload"] == {"entries": []}

    err_json = json.dumps({"is_error": True, "result": "rate limited"})
    with pytest.raises(RuntimeError, match="rate limited"):
        parse_envelope(err_json)
