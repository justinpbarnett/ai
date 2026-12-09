"""Validation tests for harness/claude/agents/ frontmatter, models, tools, and symlink wiring."""

from __future__ import annotations

import os
import sys
import tomllib
from pathlib import Path
from typing import Any

import pytest

CLAUDE_DIR = Path(__file__).resolve().parent.parent
AGENTS_DIR = CLAUDE_DIR / "agents"
REPO_ROOT = CLAUDE_DIR.parent.parent
HARNESSES_TOML = REPO_ROOT / "harnesses.toml"

ALLOWED_MODELS = frozenset({"haiku", "sonnet"})
READONLY_TOOLS = frozenset({"Read", "Grep", "Glob"})
MUTATING_OR_EXEC_TOOLS = frozenset({"Bash", "Edit", "Write", "MultiEdit", "NotebookEdit", "Agent", "Task"})


def _parse_frontmatter(md_path: Path) -> tuple[dict[str, Any], str]:
    text = md_path.read_text(encoding="utf-8")
    assert text.startswith("---\n"), f"{md_path} must start with YAML frontmatter"
    _, fm_raw, body = text.split("---", 2)
    data: dict[str, Any] = {}
    current_key: str | None = None
    for raw_line in fm_raw.splitlines():
        line = raw_line.rstrip()
        if not line.strip() or line.strip().startswith("#"):
            continue
        if line.startswith("  - ") or line.startswith("- "):
            assert current_key is not None, f"List item without key in {md_path}: {line}"
            val = line.split("- ", 1)[1].strip().strip("'\"")
            existing = data.setdefault(current_key, [])
            assert isinstance(existing, list)
            existing.append(val)
            continue
        assert ":" in line, f"Invalid frontmatter line in {md_path}: {line}"
        key, raw_val = line.split(":", 1)
        key = key.strip()
        val_str = raw_val.strip()
        current_key = key
        if not val_str:
            data[key] = []
        elif val_str.startswith("[") and val_str.endswith("]"):
            inner = val_str[1:-1].strip()
            data[key] = [item.strip().strip("'\"") for item in inner.split(",") if item.strip()] if inner else []
        else:
            data[key] = val_str.strip("'\"")
    return data, body


def _parse_tools(raw_tools: Any) -> list[str]:
    if isinstance(raw_tools, list):
        return [str(t).strip() for t in raw_tools if str(t).strip()]
    if isinstance(raw_tools, str):
        return [t.strip() for t in raw_tools.split(",") if t.strip()]
    return []


def test_claude_subagent_frontmatter_models_and_tools() -> None:
    agent_files = sorted(AGENTS_DIR.glob("*.md"))
    assert [p.name for p in agent_files] == ["builder.md", "sweeper.md"]

    parsed: dict[str, tuple[dict[str, Any], str]] = {}
    for path in agent_files:
        fm, body = _parse_frontmatter(path)
        assert fm.get("name") == path.stem
        assert isinstance(fm.get("description"), str) and len(fm["description"].strip()) >= 20
        assert fm.get("model") in ALLOWED_MODELS, f"{path.name} uses disallowed model {fm.get('model')!r}"
        tools = _parse_tools(fm.get("tools"))
        assert tools, f"{path.name} must declare explicit tools"
        parsed[path.stem] = (fm, body)

    sweeper_fm, sweeper_body = parsed["sweeper"]
    sweeper_tools = set(_parse_tools(sweeper_fm["tools"]))
    assert sweeper_fm["model"] == "haiku"
    assert sweeper_tools <= READONLY_TOOLS
    assert not (sweeper_tools & MUTATING_OR_EXEC_TOOLS)
    assert "Read" in sweeper_tools and "Grep" in sweeper_tools and "Glob" in sweeper_tools
    assert "read-only" in sweeper_body.lower()

    builder_fm, builder_body = parsed["builder"]
    builder_tools = set(_parse_tools(builder_fm["tools"]))
    assert builder_fm["model"] == "sonnet"
    assert {"Read", "Edit", "Write", "Grep", "Glob", "Bash"} <= builder_tools
    assert "2 failed" in builder_body
    assert "Opus/Fable" in builder_body
    assert "verification command" in builder_body.lower()


def test_claude_agents_no_personal_machine_paths() -> None:
    for path in AGENTS_DIR.rglob("*"):
        if path.is_file():
            text = path.read_text(encoding="utf-8", errors="ignore")
            assert "/Users/" not in text
            assert "/home/" not in text


def test_claude_agents_symlink_and_installer_wiring(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    config = tomllib.loads(HARNESSES_TOML.read_text(encoding="utf-8"))
    claude_cfg = config.get("claude", {})
    assert claude_cfg.get("target") == "~/.claude"
    assert claude_cfg.get("symlinks", {}).get("agents") == "harness/claude/agents"

    sys.path.insert(0, str(REPO_ROOT))
    try:
        import install as install_mod

        fake_home = tmp_path / "home"
        fake_home.mkdir()
        monkeypatch.setenv("HOME", str(fake_home))
        install_mod.configure_harness("claude", claude_cfg, uninstall=False, dry_run=False)
        installed_agents = fake_home / ".claude" / "agents"
        assert installed_agents.is_symlink()
        assert installed_agents.resolve() == AGENTS_DIR.resolve()
        assert (installed_agents / "sweeper.md").is_file()
        assert (installed_agents / "builder.md").is_file()
    finally:
        if str(REPO_ROOT) in sys.path:
            sys.path.remove(str(REPO_ROOT))

    # Verify live symlink wiring when ~/.claude exists on this machine.
    real_claude = Path(os.path.expanduser("~")) / ".claude"
    if real_claude.exists():
        live_agents = real_claude / "agents"
        assert live_agents.is_symlink(), f"Expected symlink at {live_agents}"
        assert live_agents.resolve() == AGENTS_DIR.resolve()
        assert (live_agents / "sweeper.md").is_file()
        assert (live_agents / "builder.md").is_file()
