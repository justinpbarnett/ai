"""Schema, tiered-dispatch, read-only, and symlink invariants for harness/agents/."""

from __future__ import annotations

import json
import re
import runpy
import subprocess
import sys
import tomllib
from pathlib import Path
from typing import Any

import pytest

CHIEF_DIR = Path(__file__).resolve().parent
AGENTS_DIR = CHIEF_DIR.parent
REPO_ROOT = AGENTS_DIR.parent.parent
NATIVE_DIR = AGENTS_DIR / "chief-native"
AGENT_NAMES = ("chief", "chief-native", "neon-lead", "worker", "research")
CHIEF_MD = CHIEF_DIR / "agent.md"
NEON_LEAD_MD = AGENTS_DIR / "neon-lead" / "agent.md"
WORKER_MD = AGENTS_DIR / "worker" / "agent.md"
RESEARCH_MD = AGENTS_DIR / "research" / "agent.md"
RESEARCH_GUARD = RESEARCH_MD.with_name("guard.py")
HOOKS_JSON = CHIEF_DIR / "hooks.json"
HARNESSES_TOML = REPO_ROOT / "harnesses.toml"

FANOUT = "uv run ~/.agents/skills/fanout/scripts/fanout.py"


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
    assert set(pre["matcher"].split("|")) == {"run_command", "edit_file", "write_file", "invoke_subagent"}
    assert (CHIEF_DIR / "guard.py").is_file()


@pytest.mark.parametrize("path", [CHIEF_MD, NATIVE_DIR / "agent.md"])
def test_chief_tracks_runs_in_kairos(path, monkeypatch):
    monkeypatch.syspath_prepend(REPO_ROOT / "harness" / "lib")
    import outbound_prose

    text = path.read_text(encoding="utf-8")
    assert "flight-board.md" not in text.lower() and "flight board" not in text.lower()
    assert "Kairos" in text and "http://127.0.0.1:8797" in text
    assert outbound_prose.scan_ai_typography(text) == []
    if path == CHIEF_MD:
        plane = text.split("## Kairos Plane and Rex Panes", 1)[1]
        for token in ("automatic", "read-only", "bus.db", "Needs you", "<=5"):
            assert token in plane


def test_chief_shared_chat(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.syspath_prepend(REPO_ROOT / "harness" / "lib")
    import outbound_prose

    lines = CHIEF_MD.read_text(encoding="utf-8").splitlines()
    start = lines.index("### Shared Chat")
    end = lines.index("### Cross-Family Routing")
    section = "\n".join(lines[start:end]).rstrip()
    assert 4 <= len(section.splitlines()) <= 6
    assert section.count("\n- ") == 3
    for token in (
        "rex-bus rename <slug>",
        "rex-bus who",
        'rex-bus say "@<handle> ..."',
        "@chiefs",
        "@everyone",
        "rex-bus tail",
    ):
        assert token in section
    assert outbound_prose.scan_ai_typography(section) == []


def _assert_project_session_rules(section: str) -> None:
    for token in (
        "one Rex session per project", "canonical git common dir",
        "--new-session", "--session", "--same-session", "REX_TRACK_SESSION",
    ):
        assert token in section


def test_chief_tiered_dispatch_rules_and_wakeup_tier() -> None:
    assert len(CHIEF_MD.read_text().splitlines()) <= 78
    _, body = _parse_frontmatter(CHIEF_MD)
    dispatch = body.split("## Dispatch Reflex (one turn, then yield)", 1)[1].split("## Kairos Plane and Rex Panes", 1)[0]
    for required in (
        'TypeName="worker"',
        'TypeName="research"',
        "/fanout",
        "rex-spawn-track --status",
        'TypeName="neon-lead"',
        "rex-spawn-track --tier neon",
        "Dev-Loop Auto-Eject",
        "2 consecutive mutating/build dispatches on the same repo",
        "rex-spawn-track --tier neon --anchor <repo>",
        "Kairos pin-and-steer canvas",
        "--notify-chief --handoff-file",
        'Model="flash"',
        '"flash_lite"',
        'Model="pro"',
        'Workspace="share"',
        "escalate",
        ">2 failed repair turns",
        "QUOTA_PAUSED",
        "75",
        "chief-native",
        "native-only",
        "OpenAI API",
    ):
        assert required in dispatch, f"Missing dispatch rule token {required!r} in chief/agent.md"
    default_spawn = (
        "rex-spawn-track --tier neon --anchor <tag> --repo <path> --notify-chief --handoff-file brief.md"
    )
    assert f"`{default_spawn}`" in dispatch
    for command in re.findall(r"`(rex-spawn-track[^`]+)`", body):
        if "--tier neon" in command and "--handoff-file" in command:
            assert "--keep-open" not in command, command
    _assert_project_session_rules(dispatch)
    reads, builds = dispatch.split("2. ", 1)
    assert 'Model="flash"' in reads and "astra-exec" not in reads
    assert "flash" not in builds.lower()
    focused, large = builds.split("3. ", 1)
    assert 'TypeName="neon-lead"' in focused and 'Model="pro"' in focused
    assert "astra-exec" in focused and "independent diff/test audit" in focused
    assert "rex-spawn-track --tier neon" in large and "astra-exec --mode rex --worktree" in large

    # Mode B wakeup reads should route to flash_lite rather than heavier tiers.
    wakeup_section = body.split("### Mode B Wakeup Protocol", 1)[1]
    assert 'Model="flash_lite"' in wakeup_section
    assert 'Model="flash"' not in wakeup_section
    assert 'Model="pro"' not in wakeup_section
    assert "rex-bus read <ID> --mark-read" in wakeup_section

    # Outbound copy hygiene & /to-ste rule must be documented inline for Chief.
    inline_section = body.split("## Inline (single turn)", 1)[1].split("## Dispatch Reflex", 1)[0]
    assert "/to-ste" in inline_section
    assert "ste-lint.py --mode flavored" in inline_section
    assert "guard.py" in inline_section


def test_chief_cross_family_routing_is_lean_and_dash_free(monkeypatch: pytest.MonkeyPatch) -> None:
    _, body = _parse_frontmatter(CHIEF_MD)
    assert "### Cross-Family Routing" in body
    section = body.split("### Cross-Family Routing", 1)[1].split("### Mode B Wakeup Protocol", 1)[0]
    non_empty = [line for line in section.strip().splitlines() if line.strip()]
    assert 3 <= len(non_empty) <= 4, f"Expected 3-4 lean cross-family bullets, got {len(non_empty)}"

    for token in (
        "neon-lead",
        "--tier neon",
        "--tier astra-fast",
        "--tier astra",
        "--effort",
        'service_tier="fast"',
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

    monkeypatch.syspath_prepend(REPO_ROOT / "harness" / "lib")
    import outbound_prose

    hits = outbound_prose.scan_ai_typography(section)
    assert hits == [], f"Unexpected AI typography / prose dash in Cross-Family Routing: {hits}"


def test_neon_lead_contract(monkeypatch: pytest.MonkeyPatch) -> None:
    worker, _ = _parse_frontmatter(WORKER_MD)
    lead, body = _parse_frontmatter(NEON_LEAD_MD)
    assert lead["name"] == "neon-lead"
    assert lead["mainAgent"] is False and lead["subagent"] is True
    assert lead["inheritMcp"] is True and lead["inheritCustomizations"] is True
    assert lead["commandExecutionPolicy"] == "auto" and "model" not in lead
    assert lead["tools"] == worker["tools"]
    _assert_project_session_rules(body.split("## Execution", 1)[1].split("\n## ", 1)[0])
    assert len(NEON_LEAD_MD.read_text().splitlines()) <= 65
    for token in (
        'Model="pro"', "gpt-6.3-astra", "astra-exec --json --handoff-file",
        "astra-exec --mode rex --worktree --notify-chief --handoff-file",
        "--fast", "--tier astra-fast", "16384", "16KB", "180K", "272K",
        "QUOTA_PAUSED", "75", "OpenAI API", "OPENAI_API_KEY", "CODEX_API_KEY",
        "/fanout best-of-n", "/fanout evolve", "deepseek/deepseek-v4.1-flash-1214",
        "61.1%", "$0.003/M",
        "<=2", "git diff", "independent", "audit", "oracle", "tests", "linters",
        "merge", "send_message", "10 lines", "Decision / Blocker",
        "--effort", 'service_tier="fast"', "--tier opus", "read-only oracle", "reward_hack",
    ):
        assert token in body

    catalog = body.split("## Astra Thinking Levels (--effort)", 1)[1].split("|", 1)[0]
    for effort in ("low", "medium", "high", "xhigh", "max", "ultra", "persistent"):
        assert f"`{effort}`" in catalog

    monkeypatch.syspath_prepend(REPO_ROOT / "harness" / "lib")
    import outbound_prose

    assert outbound_prose.scan_ai_typography(body) == []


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

    assert set(research_fm["tools"]) == {"read_file", "run_command", "search_web", "update_steps", "send_message"}
    assert research_fm["hooks"] == ["hooks.json"]
    hooks = json.loads(RESEARCH_MD.with_name("hooks.json").read_text())
    research_pre, = hooks["research-guard"]["PreToolUse"]
    chief_pre, = json.loads(HOOKS_JSON.read_text())["chief-guard"]["PreToolUse"]
    assert research_pre["matcher"] == "run_command|edit_file|write_file"
    assert research_pre["hooks"] == chief_pre["hooks"]
    assert RESEARCH_GUARD.stat().st_mode & 0o111
    assert len(RESEARCH_MD.read_text().splitlines()) <= 55
    for token in ("$0", "/fanout", FANOUT, "--budget-usd 0.10", "--trace-db", "--out", "needs-worker", "send_message"):
        assert token in research_body


@pytest.fixture(scope="module")
def research_guard():
    # Load under a separate namespace from chief/guard.py.
    return runpy.run_path(str(RESEARCH_GUARD))["evaluate"]


def _research_call(workspace, command, key="CommandLine"):
    return {
        "workspacePaths": [str(workspace)],
        "cwd": str(workspace),
        "toolCall": {"name": "run_command", "args": {key: command}},
    }


@pytest.mark.parametrize("tool", ["edit_file", "write_file", "run_command"])
def test_research_guard_applies_to_subagents(research_guard, tmp_path, tool):
    transcript = tmp_path / "subagent.jsonl"
    transcript.write_text(json.dumps({"step_index": 0, "type": "SYSTEM_MESSAGE", "content": "[Message] sender=chief"}))
    payload = _research_call(tmp_path, "pytest")
    payload["transcriptPath"] = str(transcript)
    payload["toolCall"]["name"] = tool
    payload["toolCall"]["args"]["Path"] = "/tmp/test.md"
    decision = research_guard(payload)
    assert decision["decision"] == "deny" and "needs-worker" in decision["reason"]


@pytest.mark.parametrize("raw", ["{", "null", "[]", "{}", '{"toolCall":{"name":"run_command","args":{}}}'])
def test_research_hook_fails_closed(raw):
    result = subprocess.check_output([sys.executable, RESEARCH_GUARD], input=raw, text=True)
    assert json.loads(result)["decision"] == "deny"


@pytest.mark.parametrize("command", [
    "rg -n 'needle' .", "grep -ri word .", "ls -la", "cat file", "head -n 2 file",
    "tail file", "wc -l file", "stat file", "file README.md", "which python3",
    "find . -type f -name '*.py'", "cd 'some dir' && git status --short",
    "git log --oneline -5", "git diff --stat HEAD~1", "git show HEAD", "git ls-files",
    "git branch --show-current", "git tag --list 'v*'", "git rev-parse HEAD",
    f"{FANOUT} --list-presets", f"{FANOUT} -h", f"{FANOUT} --help",
    f"{FANOUT} research --query 'a question' --dry-run",
    f"{FANOUT} research --budget-usd 0.10 --trace-db tmp/run.db --out tmp/run.json --report-md=tmp/run.md",
    f"{FANOUT} map --resume=/tmp/log.db", f"{FANOUT} best-of-n --trace-db=tmp/log.db",
    f"{FANOUT} trace-audit tmp/log.db --out=/tmp/audit.json",
    "python3 skills/fanout/scripts/fanout.py map --trace-db tmp/db",
    "cd skills/fanout/scripts && python3 fanout.py map --dry-run",
    "python ~/.agents/skills/fanout/scripts/fanout.py research --help",
    "./skills/fanout/scripts/fanout.py map --dry-run",
])
def test_research_guard_allows_inspection_and_fanout(research_guard, tmp_path, command):
    for key in ("CommandLine", "commandLine", "command"):
        assert research_guard(_research_call(tmp_path, command, key)) == {"decision": "allow"}


@pytest.mark.parametrize("command", [
    None, "", "  ", 42, "ls '", "rm file", "mv a b", "cp a b", "pytest", "astra-exec",
    "python3 -c 'print(1)'", "sed -i x file", "ls; pwd", "ls & rm x", "ls && ls",
    "ls || rm x", "ls | cat", "ls > x", "ls >> x", "ls < x", "ls `pwd`", "ls $(pwd)",
    "ls\nrm x", "ls\r", "cd . &&", "cd . && cd . && ls", "cd . && ls && rm x",
    "rg --pre=script pattern", "file -C", "git clean -fd", "git branch new", "git tag new",
    "git branch -D old", "git diff --output=file", "git diff -ofile", "git log --out=file",
    "git -c alias.x=foo status", "git status --exec-path=.", "git show --ext-diff",
    "git branch new -- --list", "git tag --list -d old", "git branch -vf main",
    "python3 -cfoo/../skills/fanout/scripts/fanout.py --help",
    "python3 '~/.agents/skills/fanout/scripts/fanout.py' --help",
    "python3 ./fanout.py map --dry-run", "uv run other.py --list-presets",
    f"{FANOUT} evolve --dry-run", f"{FANOUT} sim --dry-run", f"{FANOUT} --help evolve",
    f"{FANOUT} research --out tmp/report.json", f"{FANOUT} map", f"{FANOUT} best-of-n",
    f"{FANOUT} trace-audit project.db", f"{FANOUT} map --trace-db", f"{FANOUT} map --resume=",
    f"{FANOUT} map --trace-db tmp/db --ou=project.json", f"{FANOUT} research --search-c=cmd --dry-run",
    f"{FANOUT} map --trace-db tmp/db --out project.json --out tmp/report.json",
    *(f"git diff {flag} value" for flag in ("-c", "-d", "-D", "-m", "-M", "-f", "--force", "--delete", "-o", "--output")),
    *(f"find . {action} x" for action in (
        "-exec", "-execdir", "-ok", "-okdir", "-delete", "-fls", "-fprint", "-fprint0", "-fprintf",
    )),
    *(f"{FANOUT} research --dry-run {flag}{sep}cmd"
      for flag in ("--eval-cmd", "--search-cmd") for sep in (" ", "=")),
])
def test_research_guard_rejects_unsafe_commands(research_guard, tmp_path, command):
    result = research_guard(_research_call(tmp_path, command))
    assert result["decision"] == "deny" and "needs-worker" in result["reason"]


@pytest.mark.parametrize("flag", ["--trace-db", "--resume", "--out", "--report-md"])
def test_research_guard_bounds_paths_and_symlinks(research_guard, tmp_path, flag):
    workspace = tmp_path / "checkout"
    scratch = workspace / "tmp"
    scratch.mkdir(parents=True)
    (scratch / "escape").symlink_to(workspace, target_is_directory=True)
    (scratch / "file").symlink_to(workspace / "project.md")
    for path in (
        "project.md", "tmp", "tmp/../project.md", "tmp2/file", "tmp/escape/file", "tmp/file",
        "/tmp", "/tmp/../etc/file", str(workspace / "src" / "output"),
    ):
        for sep in (" ", "="):
            line = f"{FANOUT} research --dry-run {flag}{sep}{path}"
            assert research_guard(_research_call(workspace, line))["decision"] == "deny", line
    nested = workspace / "nested"
    nested.mkdir()
    (nested / "tmp").symlink_to(workspace)
    line = f"cd nested && {FANOUT} map --dry-run {flag} tmp/file"
    assert research_guard(_research_call(workspace, line))["decision"] == "deny"


def test_research_guard_resolves_workspace_and_cd(research_guard, tmp_path):
    workspace = tmp_path / "checkout"
    other = tmp_path / "other"
    script = other / "skills/fanout/scripts/fanout.py"
    line = f"cd nested && python3 {script} map --trace-db tmp/run.db --out {other}/tmp/run.json"
    payload = _research_call(workspace, line)
    assert research_guard(payload)["decision"] == "deny"
    payload["workspacePaths"].append(str(other))
    assert research_guard(payload) == {"decision": "allow"}
    outside = f"cd /var && {FANOUT} map --trace-db tmp/run.db"
    assert research_guard(_research_call(workspace, outside))["decision"] == "deny"


def test_antigravity_agents_harnesses_toml_and_symlinks(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    config = tomllib.loads(HARNESSES_TOML.read_text(encoding="utf-8"))
    agy_cfg = config.get("antigravity", {})
    assert agy_cfg.get("target") == "~/.gemini/config"
    links = agy_cfg.get("symlinks", {})
    for name in AGENT_NAMES:
        assert links.get(f"agents/{name}") == f"harness/agents/{name}"

    real_home = Path.home()
    sys.path.insert(0, str(REPO_ROOT))
    try:
        import install as install_mod

        fake_home = tmp_path / "home"
        fake_home.mkdir()
        monkeypatch.setenv("HOME", str(fake_home))
        install_mod.configure_harness("antigravity", agy_cfg, uninstall=False, dry_run=False)
        for name in AGENT_NAMES:
            dest = fake_home / ".gemini" / "config" / "agents" / name
            assert dest.is_symlink()
            assert dest.resolve() == (AGENTS_DIR / name).resolve()
    finally:
        if str(REPO_ROOT) in sys.path:
            sys.path.remove(str(REPO_ROOT))

    # Also validate live machine wiring when ~/.gemini/config exists outside minimal CI.
    live_agents = real_home / ".gemini" / "config" / "agents"
    if live_agents.exists() and not (REPO_ROOT / ".git").is_file():
        for name in AGENT_NAMES:
            dest = live_agents / name
            assert dest.is_symlink(), f"Expected symlink at {dest}"
            assert dest.resolve() == (AGENTS_DIR / name).resolve()


def test_shared_agents_skills_profile_preserves_siblings(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    config = tomllib.loads(HARNESSES_TOML.read_text(encoding="utf-8"))
    agents_cfg = config.get("agents", {})
    assert agents_cfg.get("target") == "~/.agents"
    assert agents_cfg.get("skills_mode") == "children"
    assert agents_cfg.get("symlinks", {}).get("skills") == "skills"

    fake_home = tmp_path / "home"
    skills_dir = fake_home / ".agents" / "skills"
    skills_dir.mkdir(parents=True)

    # Seed sibling skills that must survive install and uninstall.
    sibling_target = tmp_path / "external" / "essai"
    sibling_target.mkdir(parents=True)
    (sibling_target / "SKILL.md").write_text("---\nname: essai\n---\n", encoding="utf-8")
    (skills_dir / "essai").symlink_to(sibling_target)
    hey_dir = skills_dir / "hey"
    hey_dir.mkdir()
    (hey_dir / "SKILL.md").write_text("---\nname: hey\n---\n", encoding="utf-8")

    sys.path.insert(0, str(REPO_ROOT))
    try:
        import install as install_mod

        monkeypatch.setenv("HOME", str(fake_home))
        install_mod.configure_harness("agents", agents_cfg, uninstall=False, dry_run=False)
        expected_skills = [
            p for p in (REPO_ROOT / "skills").iterdir() if p.is_dir() and (p / "SKILL.md").is_file()
        ]
        assert expected_skills
        for src in expected_skills:
            dst = skills_dir / src.name
            assert dst.is_symlink() and dst.resolve() == src.resolve()
        assert (skills_dir / "essai").is_symlink() and (skills_dir / "essai").resolve() == sibling_target.resolve()
        assert hey_dir.is_dir() and not hey_dir.is_symlink()

        install_mod.configure_harness("agents", agents_cfg, uninstall=True, dry_run=False)
        assert (skills_dir / "essai").is_symlink() and (skills_dir / "essai").resolve() == sibling_target.resolve()
        assert hey_dir.is_dir() and not hey_dir.is_symlink()
    finally:
        if str(REPO_ROOT) in sys.path:
            sys.path.remove(str(REPO_ROOT))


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


def test_native_chief_reuses_guard_and_requires_native_workers():
    chief, _ = _parse_frontmatter(CHIEF_MD)
    native, body = _parse_frontmatter(NATIVE_DIR / "agent.md")
    assert native["name"] == "chief-native"
    assert native["mainAgent"] is True and native["subagent"] is False
    assert native["inheritMcp"] is True and native["inheritCustomizations"] is True
    assert "model" not in native
    assert native["tools"] == chief["tools"]
    assert native["hooks"] == ["hooks.json"]
    assert "native-only" in body.lower() and "do not call astra-exec" in body.lower()
    hooks = json.loads((NATIVE_DIR / "hooks.json").read_text())
    pre = hooks["chief-guard"]["PreToolUse"][0]
    assert pre["matcher"] == "run_command|edit_file|write_file"
    hook = pre["hooks"][0]
    assert hook["type"] == "command"
    assert hook["command"] == "python3 ../chief/guard.py"
    assert (NATIVE_DIR / hook["command"].split()[1]).resolve() == CHIEF_DIR / "guard.py"


def test_astra_default_and_worker_contract():
    _, chief = _parse_frontmatter(CHIEF_MD)
    dispatch = chief.split("### Mode B Wakeup Protocol", 1)[0]
    assert 'Model="flash_lite"' not in dispatch
    assert "flash worker" not in dispatch.lower()
    assert 'TypeName="neon-lead"' in dispatch and "--tier local" in dispatch
    worker, body = _parse_frontmatter(WORKER_MD)
    assert worker["name"] == "worker"
    assert worker["mainAgent"] is False and worker["subagent"] is True
    assert "model" not in worker
    assert worker["commandExecutionPolicy"] == "auto"
    assert "run_command" in worker["tools"]
    for token in ("astra-exec", "gpt-6.3-astra", "--mode rex", "--worktree", "QUOTA_PAUSED", "native-only"):
        assert token in dispatch and token in body
    assert "75" in body and "OpenAI API" in body


@pytest.mark.parametrize("path", sorted(AGENTS_DIR.rglob("*.md")))
def test_agent_markdown_hygiene(path):
    text = path.read_text(encoding="utf-8")
    assert len(text.splitlines()) <= 80, path
    assert not set("\u2013\u2014\u2015\u2018\u2019\u201c\u201d\u2026\u00a0").intersection(text), path


def test_astra_mode_and_agya_end_to_end(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    stub = tmp_path / "stub agy"
    stub.write_text(
        "#!/usr/bin/env python3\nimport json, os, sys\n"
        "assert 'OPENAI_API_KEY' not in os.environ and 'CODEX_API_KEY' not in os.environ\n"
        "print(json.dumps(sys.argv[1:]))\n"
    )
    stub.chmod(0o755)
    monkeypatch.setenv("AGY_BIN", str(stub))
    monkeypatch.setenv("OPENAI_API_KEY", "sk-test")
    monkeypatch.setenv("CODEX_API_KEY", "ck-test")
    mode = AGENTS_DIR / "astra-mode"
    launcher = AGENTS_DIR / "agya"
    config = tmp_path / ".gemini/config"
    state = config / "default-chief-agent"

    def status():
        return json.loads(subprocess.check_output([mode, "status", "--json"]))

    def check_profile(selection, agent):
        info = status()
        assert (info["mode"], info["agent"]) == (selection, agent)
        args = ["--dangerously-skip-permissions", "--agent", agent]
        assert info["command"] == "agy " + " ".join(args)
        extra = ["--prompt", "two words", "*"]
        assert json.loads(subprocess.check_output([launcher, *extra])) == args + extra

    check_profile("astra", "chief")
    assert not state.exists()
    link_count = len(AGENT_NAMES) + 3
    assert link_count == 8
    assert list(status()["symlinks"].values()) == ["missing"] * link_count
    for selection, agent in (("native", "chief-native"), ("astra", "chief")):
        assert agent in subprocess.check_output([mode, selection], text=True)
        assert state.read_text() == agent + "\n"
        check_profile(selection, agent)

    agents = config / "agents"
    agents.mkdir()
    for name in AGENT_NAMES:
        (agents / name).symlink_to(AGENTS_DIR / name)
    local_bin = tmp_path / ".local/bin"
    local_bin.mkdir(parents=True)
    for script in (mode, launcher, AGENTS_DIR.parent / "rex/astra-exec"):
        (local_bin / script.name).symlink_to(script)
    assert list(status()["symlinks"].values()) == ["ok"] * link_count
    (agents / "chief").unlink()
    (agents / "chief").symlink_to(tmp_path / "missing")
    assert status()["symlinks"][str(agents / "chief")] == "broken"
    assert "broken" in subprocess.check_output([mode, "status"], text=True)

    state.write_text("")
    check_profile("astra", "chief")
    state.write_text("chief\n--extra\n")
    for cmd in ([launcher], [mode, "status"]):
        proc = subprocess.run(cmd, text=True, capture_output=True)
        assert proc.returncode != 0 and "Invalid profile" in proc.stderr
