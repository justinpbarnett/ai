"""Schema, tiered-dispatch, read-only, and symlink invariants for harness/agents/."""

from __future__ import annotations

import json
import os
import tomllib
from pathlib import Path
from typing import Any

import pytest

CHIEF_DIR = Path(__file__).resolve().parent
AGENTS_DIR = CHIEF_DIR.parent
REPO_ROOT = AGENTS_DIR.parent.parent
CHIEF_MD = CHIEF_DIR / "agent.md"
WORKER_MD = AGENTS_DIR / "worker" / "agent.md"
RESEARCH_MD = AGENTS_DIR / "research" / "agent.md"
HOOKS_JSON = CHIEF_DIR / "hooks.json"
HARNESSES_TOML = REPO_ROOT / "harnesses.toml"

MUTATING_OR_EXEC_TOOLS = frozenset(
    {
        "write_file",
        "edit_file",
        "run_command",
        "manage_task",
        "define_subagent",
        "invoke_subagent",
        "manage_subagents",
        "run_workflow",
        "schedule",
    }
)
READONLY_ALLOWED_TOOLS = frozenset({"read_file", "search_web", "update_steps", "send_message"})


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
            val = line.split("- ", 1)[1].strip()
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
        elif val_str == "true":
            data[key] = True
        elif val_str == "false":
            data[key] = False
        elif val_str.startswith("[") and val_str.endswith("]"):
            inner = val_str[1:-1].strip()
            data[key] = [item.strip().strip("'\"") for item in inner.split(",") if item.strip()] if inner else []
        else:
            data[key] = val_str.strip("'\"")
    return data, body


def test_chief_frontmatter_and_hooks_integrity() -> None:
    fm, _ = _parse_frontmatter(CHIEF_MD)
    assert fm["name"] == "chief"
    assert fm["mainAgent"] is True
    assert fm["subagent"] is False
    assert "model" not in fm
    assert "invoke_subagent" in fm["tools"]
    assert "send_message" in fm["tools"]
    assert fm["hooks"] == ["hooks.json"]

    hooks = json.loads(HOOKS_JSON.read_text(encoding="utf-8"))
    pre = hooks["chief-guard"]["PreToolUse"][0]
    assert set(pre["matcher"].split("|")) == {"run_command", "edit_file", "write_file"}
    assert (CHIEF_DIR / "guard.py").is_file()


def test_chief_tiered_dispatch_rules_and_wakeup_tier() -> None:
    _, body = _parse_frontmatter(CHIEF_MD)
    for required in (
        'TypeName="worker"',
        'TypeName="research"',
        'Model="flash_lite"',
        'Model="flash"',
        'Model="pro"',
        'Workspace="share"',
        "escalate",
        "2 failed repair turns",
        "--tier local",
        "rex-bus read <ID> --mark-read",
    ):
        assert required in body, f"Missing dispatch rule token {required!r} in chief/agent.md"

    # Mode B wakeup reads should route to flash_lite rather than heavier tiers.
    wakeup_section = body.split("### Mode B Wakeup Protocol", 1)[1]
    assert 'Model="flash_lite"' in wakeup_section
    assert 'Model="flash"' not in wakeup_section
    assert 'Model="pro"' not in wakeup_section

    # Outbound copy hygiene & /to-ste rule must be documented inline for Chief.
    inline_section = body.split("## Inline (single turn)", 1)[1].split("## Dispatch Reflex", 1)[0]
    assert "/to-ste" in inline_section
    assert "ste-lint.py --mode flavored" in inline_section
    assert "guard.py" in inline_section


def test_chief_cross_family_routing_is_lean_and_dash_free() -> None:
    import sys

    _, body = _parse_frontmatter(CHIEF_MD)
    assert "### Cross-Family Routing" in body
    section = body.split("### Cross-Family Routing", 1)[1].split("### Mode B Wakeup Protocol", 1)[0]
    non_empty = [line for line in section.strip().splitlines() if line.strip()]
    assert 3 <= len(non_empty) <= 4, f"Expected 3-4 lean cross-family bullets, got {len(non_empty)}"

    for token in (
        "--tier neon",
        "--tier astra-fast",
        "--tier astra",
        "--tier opus",
        "--tier local",
        "gpt-6.3-astra",
        "180K",
        "272K",
        "<=16K",
        "--handoff-file",
        "1 diff-only audit pass",
        "<=2",
    ):
        assert token in section, f"Missing cross-family token {token!r} in chief/agent.md"

    lib_dir = str(REPO_ROOT / "harness" / "lib")
    sys.path.insert(0, lib_dir)
    try:
        import outbound_prose

        hits = outbound_prose.scan_ai_typography(section)
        assert hits == [], f"Unexpected AI typography / prose dash in Cross-Family Routing: {hits}"
    finally:
        if lib_dir in sys.path:
            sys.path.remove(lib_dir)


def test_research_agent_matches_worker_schema_and_is_strictly_readonly() -> None:
    worker_fm, _ = _parse_frontmatter(WORKER_MD)
    research_fm, research_body = _parse_frontmatter(RESEARCH_MD)

    assert research_fm["name"] == "research"
    assert isinstance(research_fm["description"], str) and len(research_fm["description"]) > 20
    assert research_fm["mainAgent"] is False
    assert research_fm["subagent"] is True
    assert research_fm["inheritMcp"] == worker_fm["inheritMcp"] is True
    assert research_fm["inheritCustomizations"] == worker_fm["inheritCustomizations"] is True
    assert "model" not in research_fm, "Do not hardcode model so invoke_subagent Model=flash/flash_lite applies"

    tools = set(research_fm["tools"])
    assert "read_file" in tools
    assert "send_message" in tools
    assert not (tools & MUTATING_OR_EXEC_TOOLS), f"Research agent must not include mutating/exec tools: {tools & MUTATING_OR_EXEC_TOOLS}"
    assert tools <= READONLY_ALLOWED_TOOLS, f"Unexpected non-readonly tools in research agent: {tools - READONLY_ALLOWED_TOOLS}"
    assert "send_message" in research_body


def test_antigravity_agents_harnesses_toml_and_symlinks(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    config = tomllib.loads(HARNESSES_TOML.read_text(encoding="utf-8"))
    agy_cfg = config.get("antigravity", {})
    assert agy_cfg.get("target") == "~/.gemini/config"
    links = agy_cfg.get("symlinks", {})
    assert links.get("agents/chief") == "harness/agents/chief"
    assert links.get("agents/worker") == "harness/agents/worker"
    assert links.get("agents/research") == "harness/agents/research"

    import sys

    sys.path.insert(0, str(REPO_ROOT))
    try:
        import install as install_mod

        fake_home = tmp_path / "home"
        fake_home.mkdir()
        monkeypatch.setenv("HOME", str(fake_home))
        install_mod.configure_harness("antigravity", agy_cfg, uninstall=False, dry_run=False)
        for name in ("chief", "worker", "research"):
            dest = fake_home / ".gemini" / "config" / "agents" / name
            assert dest.is_symlink()
            assert dest.resolve() == (AGENTS_DIR / name).resolve()
    finally:
        if str(REPO_ROOT) in sys.path:
            sys.path.remove(str(REPO_ROOT))

    # Also validate live machine wiring when ~/.gemini/config exists outside minimal CI.
    real_home = Path(os.path.expanduser("~"))
    live_agents = real_home / ".gemini" / "config" / "agents"
    if live_agents.exists():
        for name in ("chief", "worker", "research"):
            dest = live_agents / name
            assert dest.is_symlink(), f"Expected symlink at {dest}"
            assert dest.resolve() == (AGENTS_DIR / name).resolve()


def test_chief_and_skill_expose_rex_canvas_trigger_table() -> None:
    _, body = _parse_frontmatter(CHIEF_MD)
    for prim in ("| `pr` |", "| `approve` |", "| `fleet` |", "| `decide` |", "| `audit` |"):
        assert prim in body, f"Missing rex-canvas trigger row {prim!r} in chief/agent.md"

    skill_md = REPO_ROOT / "skills" / "rex-canvas" / "SKILL.md"
    assert skill_md.is_file(), "Missing skills/rex-canvas/SKILL.md"
    text = skill_md.read_text(encoding="utf-8")
    lines = text.splitlines()
    assert len(lines) <= 35, f"skills/rex-canvas/SKILL.md must be <=35 lines, got {len(lines)}"
    for prim in ("| `pr` |", "| `approve` |", "| `fleet` |", "| `decide` |", "| `audit` |"):
        assert prim in text
    assert "\u2014" not in text and "\u2013" not in text
    assert " - " not in text and " -- " not in text
