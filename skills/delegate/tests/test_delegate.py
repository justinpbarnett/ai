"""Contract and backing-enforcement tests for skills/delegate."""

from __future__ import annotations

import importlib.machinery
import importlib.util
import sys
from pathlib import Path

import pytest

SKILL_DIR = Path(__file__).resolve().parents[1]
SKILL_MD = SKILL_DIR / "SKILL.md"
REPO_ROOT = SKILL_DIR.parents[1]
REX_DIR = REPO_ROOT / "harness" / "rex"

REQUIRED_TOKENS = (
    "delegate_task",
    "orchestrator_capabilities",
    'mode: "async"',
    'isolation: "worktree"',
    "Gemini 4 Neon",
    "high",
    "gpt-6.3-astra",
    "astra-exec",
    "rex-spawn-track",
    "kairos-discord dispatch",
    "QUOTA_PAUSED",
    "<=16 KB",
    "<=2",
    "180K",
    "<=6 lines",
)


def _load_script_module(name: str, path: Path):
    loader = importlib.machinery.SourceFileLoader(name, str(path))
    spec = importlib.util.spec_from_loader(loader.name, loader)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    loader.exec_module(module)
    return module


def test_delegate_skill_contract_and_typography(monkeypatch: pytest.MonkeyPatch) -> None:
    text = SKILL_MD.read_text(encoding="utf-8")
    raw_bytes = text.encode("utf-8")

    assert text.startswith("---\n"), "SKILL.md must start with YAML frontmatter"
    _, fm_raw, body = text.split("---", 2)
    assert "name: delegate" in fm_raw
    assert "description:" in fm_raw
    assert body.strip()

    assert len(raw_bytes) <= 2150, f"SKILL.md bloated ({len(raw_bytes)} bytes > 2150)"
    assert len(text.splitlines()) <= 40, f"SKILL.md too many lines ({len(text.splitlines())} > 40)"

    for bad_char in ("\u2014", "\u2013", "\u2018", "\u2019", "\u201c", "\u201d"):
        assert bad_char not in text, f"Disallowed AI typography {bad_char!r} in SKILL.md"

    monkeypatch.syspath_prepend(str(REPO_ROOT / "harness" / "lib"))
    import outbound_prose

    assert outbound_prose.scan_ai_typography(text) == []

    assert 'TypeName="worker"' in text
    assert 'Model="pro"' in text
    assert "Section 2" in text
    assert "neon-lead" not in text

    for token in REQUIRED_TOKENS:
        assert token in text, f"Missing required operational token {token!r} in SKILL.md"


def test_runtime_enforces_handoff_limit_quota_exit_and_env_scrubbing() -> None:
    astra_exec = _load_script_module("delegate_test_astra_exec", REX_DIR / "astra-exec")
    rex_spawn = astra_exec.spawn

    assert astra_exec.QUOTA_PAUSED_EXIT_CODE == 75
    assert set(astra_exec.SCRUBBED_ENV_KEYS) >= {"OPENAI_API_KEY", "CODEX_API_KEY"}
    scrubbed = astra_exec._scrub_env(
        {"OPENAI_API_KEY": "sk-test", "CODEX_API_KEY": "ck-test", "PATH": "/usr/bin"}
    )
    assert "OPENAI_API_KEY" not in scrubbed
    assert "CODEX_API_KEY" not in scrubbed
    assert scrubbed["PATH"] == "/usr/bin"

    assert rex_spawn.HANDOFF_MAX_BYTES == 16 * 1024
    assert rex_spawn._guard_handoff_size("x" * (16 * 1024), label="Brief") is None
    with pytest.raises(ValueError, match="16 KB"):
        rex_spawn._guard_handoff_size("x" * (16 * 1024 + 1), label="Brief")
