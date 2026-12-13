"""Tests for `rex-spawn-track --tier` frontier presets, <=16K handoff guard, and native-CLI invariants."""

from __future__ import annotations

import ast
import importlib.machinery
import importlib.util
import json
import shlex
import subprocess
import sys
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest

REX_DIR = Path(__file__).resolve().parents[1]
SPAWN_SCRIPT = REX_DIR / "rex-spawn-track"


def _load_script(name: str, path: Path) -> ModuleType:
    existing = sys.modules.get(name)
    if existing is not None:
        return existing
    loader = importlib.machinery.SourceFileLoader(name, str(path))
    spec = importlib.util.spec_from_loader(name, loader)
    assert spec is not None
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    loader.exec_module(mod)
    return mod


spawn_mod = _load_script("rex_spawn_track", SPAWN_SCRIPT)


def _init_git_repo(repo: Path) -> None:
    repo.mkdir(parents=True, exist_ok=True)
    subprocess.run(["git", "-C", str(repo), "init", "-q"], check=True)
    subprocess.run(["git", "-C", str(repo), "config", "user.email", "test@example.com"], check=True)
    subprocess.run(["git", "-C", str(repo), "config", "user.name", "Tester"], check=True)
    (repo / "README.md").write_text("demo\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(repo), "add", "README.md"], check=True)
    subprocess.run(["git", "-C", str(repo), "commit", "-q", "-m", "init"], check=True)


def _mock_rex_spawn(monkeypatch: pytest.MonkeyPatch) -> list[list[str]]:
    calls: list[list[str]] = []

    def fake_run_json(cmd: list[str], *, timeout: int = 12) -> Any:
        calls.append(cmd)
        if cmd[1:3] == ["ls", "--json"]:
            return {"sessions": [{"session_id": "session:1", "label": "work"}]}
        return {"window_id": "window:w1", "block_ids": ["block:b1"]}

    monkeypatch.setattr(spawn_mod, "_run_json", fake_run_json)
    return calls


def _write_codex_models_cache(codex_home: Path, models: list[str | dict[str, Any]]) -> Path:
    codex_home.mkdir(parents=True, exist_ok=True)
    entries = [
        {"slug": item, "visibility": "list", "supported_in_api": True} if isinstance(item, str) else item
        for item in models
    ]
    cache_path = codex_home / "models_cache.json"
    cache_path.write_text(json.dumps({"models": entries}), encoding="utf-8")
    return cache_path


@pytest.mark.parametrize(
    ("tier", "expected_effort"),
    [
        ("astra-fast", "medium"),
        ("astra", "high"),
    ],
)
def test_tier_astra_presets_interactive_exec_worktree_and_notify(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    tier: str,
    expected_effort: str,
) -> None:
    repo = tmp_path / "app-repo"
    trusted = tmp_path / "trusted-ws"
    codex_home = tmp_path / "codex-home"
    trusted.mkdir()
    _init_git_repo(repo)
    _write_codex_models_cache(codex_home, ["gpt-6.3-astra", "gpt-6.2-astra"])
    calls = _mock_rex_spawn(monkeypatch)
    monkeypatch.setenv("REX_TRUSTED_CWD", str(trusted))
    monkeypatch.setenv("CODEX_HOME", str(codex_home))
    monkeypatch.delenv("REX_ASTRA_MODEL", raising=False)

    # 1. Interactive spawn with --worktree lands directly in the worktree (ignores REX_TRUSTED_CWD)
    rc = spawn_mod.main(["--anchor", f"A-{expected_effort}", "--repo", str(repo), "--worktree", "--tier", tier])
    assert rc == 0
    out = json.loads(capsys.readouterr().out)
    expected_wt = str(repo.parent / "app-repo.worktrees" / f"A-{expected_effort}")
    assert out["tier"] == tier
    assert out["cli"] == "codex"
    assert out["model"] == "gpt-6.3-astra"
    assert out["reasoning_effort"] == expected_effort
    assert out["worktree"] == expected_wt
    assert out["cwd"] == expected_wt
    assert out["target_dir"] == expected_wt

    spawn_cmd = calls[-1]
    assert f"REX_TRACK_TIER={tier}" in spawn_cmd
    wrapper = spawn_cmd[-1]
    expected_interactive = shlex.join(
        [
            "codex",
            "-m",
            "gpt-6.3-astra",
            "-c",
            f'model_reasoning_effort="{expected_effort}"',
            "-s",
            "workspace-write",
        ]
    )
    assert expected_interactive in wrapper
    assert "--full-auto" not in wrapper

    # 2. Handoff brief + --notify-chief runs `codex exec` and pings Chief on exit
    brief = tmp_path / "brief.md"
    brief.write_text("Goal: implement kernel.\nVerify: pytest -q\n", encoding="utf-8")
    rc2 = spawn_mod.main(
        [
            "--anchor",
            f"A-exec-{expected_effort}",
            "--repo",
            str(repo),
            "--worktree",
            "--tier",
            tier,
            "--handoff-file",
            str(brief),
            "--notify-chief",
        ]
    )
    assert rc2 == 0
    out2 = json.loads(capsys.readouterr().out)
    assert out2["handoff_file"] == str(brief)
    assert out2["handoff_bytes"] == len(brief.read_bytes())
    wrapper2 = calls[-1][-1]
    expected_exec = shlex.join(
        [
            "codex",
            "exec",
            "-m",
            "gpt-6.3-astra",
            "-c",
            f'model_reasoning_effort="{expected_effort}"',
            "-s",
            "workspace-write",
            brief.read_text(encoding="utf-8"),
        ]
    )
    assert expected_exec in wrapper2
    assert f"rex-ping-chief --from A-exec-{expected_effort}" in wrapper2


def test_tier_astra_explicit_cwd_and_subcommands(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    repo = tmp_path / "repo"
    explicit_cwd = tmp_path / "explicit-cwd"
    codex_home = tmp_path / "codex-home"
    explicit_cwd.mkdir()
    _init_git_repo(repo)
    _write_codex_models_cache(codex_home, ["gpt-6.3-astra", "gpt-6.2-astra"])
    calls = _mock_rex_spawn(monkeypatch)
    monkeypatch.setenv("CODEX_HOME", str(codex_home))
    monkeypatch.delenv("REX_ASTRA_MODEL", raising=False)

    # Explicit --cwd alongside --worktree passes -C <target_dir> to codex exec
    rc = spawn_mod.main(
        [
            "--anchor",
            "A-cwd",
            "--repo",
            str(repo),
            "--cwd",
            str(explicit_cwd),
            "--worktree",
            "--tier",
            "astra",
            "--",
            "exec",
            "--output-schema",
            "schema.json",
            "Build module",
        ]
    )
    assert rc == 0
    out = json.loads(capsys.readouterr().out)
    assert out["cwd"] == str(explicit_cwd)
    expected_wt = str(repo.parent / "repo.worktrees" / "A-cwd")
    expected_cmd = shlex.join(
        [
            "codex",
            "exec",
            "-m",
            "gpt-6.3-astra",
            "-c",
            'model_reasoning_effort="high"',
            "-C",
            expected_wt,
            "-s",
            "workspace-write",
            "--output-schema",
            "schema.json",
            "Build module",
        ]
    )
    assert expected_cmd in calls[-1][-1]

    # `codex review` passthrough skips -s/-C which review subcommand rejects
    rc_rev = spawn_mod.main(
        [
            "--anchor",
            "A-rev",
            "--repo",
            str(repo),
            "--tier",
            "astra-fast",
            "--",
            "review",
            "--uncommitted",
        ]
    )
    assert rc_rev == 0
    capsys.readouterr()
    expected_rev = shlex.join(
        [
            "codex",
            "-m",
            "gpt-6.3-astra",
            "-c",
            'model_reasoning_effort="medium"',
            "review",
            "--uncommitted",
        ]
    )
    assert expected_rev in calls[-1][-1]


def test_tier_opus_native_claude_and_env_isolation(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    repo = tmp_path / "ui-repo"
    trusted = tmp_path / "trusted"
    trusted.mkdir()
    _init_git_repo(repo)
    calls = _mock_rex_spawn(monkeypatch)
    monkeypatch.setenv("REX_TRUSTED_CWD", str(trusted))

    # 1. Interactive opus lands in worktree and strips CLAUDECODE + ANTHROPIC_API_KEY
    rc = spawn_mod.main(["--anchor", "UI-1", "--repo", str(repo), "--worktree", "--tier", "opus"])
    assert rc == 0
    out = json.loads(capsys.readouterr().out)
    expected_wt = str(repo.parent / "ui-repo.worktrees" / "UI-1")
    assert out["tier"] == "opus"
    assert out["cli"] == "claude"
    assert out["model"] == "opus"
    assert out["cwd"] == expected_wt
    wrapper = calls[-1][-1]
    assert "unset CLAUDECODE ANTHROPIC_API_KEY" in wrapper
    assert shlex.join(["claude", "--model", "opus"]) in wrapper

    # 2. Handoff brief + --notify-chief spawns non-interactive `claude -p --model opus`
    brief = tmp_path / "ui-qa.md"
    brief.write_text("Review screenshot diff.\n", encoding="utf-8")
    rc2 = spawn_mod.main(
        [
            "--anchor",
            "UI-2",
            "--repo",
            str(repo),
            "--tier",
            "opus",
            "--handoff-file",
            str(brief),
            "--notify-chief",
        ]
    )
    assert rc2 == 0
    capsys.readouterr()
    wrapper2 = calls[-1][-1]
    assert "unset CLAUDECODE ANTHROPIC_API_KEY" in wrapper2
    assert shlex.join(["claude", "-p", "--model", "opus", brief.read_text(encoding="utf-8")]) in wrapper2
    assert "rex-ping-chief --from UI-2" in wrapper2


def test_tier_neon_native_agy_trusted_cwd_and_handoff(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    repo = tmp_path / "core-repo"
    trusted = tmp_path / "trusted-kb"
    trusted.mkdir()
    _init_git_repo(repo)
    calls = _mock_rex_spawn(monkeypatch)
    monkeypatch.setenv("REX_TRUSTED_CWD", str(trusted))

    # 1. Interactive prompt with REX_TRUSTED_CWD uses agy --dangerously-skip-permissions + directive
    rc = spawn_mod.main(
        [
            "--anchor",
            "NEON-1",
            "--repo",
            str(repo),
            "--worktree",
            "--tier",
            "neon",
            "--",
            "Audit diff for bloat",
        ]
    )
    assert rc == 0
    out = json.loads(capsys.readouterr().out)
    expected_wt = str(repo.parent / "core-repo.worktrees" / "NEON-1")
    assert out["tier"] == "neon"
    assert out["cli"] == "agy"
    assert out["model"] == "gemini-4-neon"
    assert out["cwd"] == str(trusted)
    assert out["target_dir"] == expected_wt
    wrapper = calls[-1][-1]
    assert "agy --dangerously-skip-permissions -i " in wrapper
    assert f"Target working directory for all repo edits/commands: {expected_wt}" in wrapper
    assert "Audit diff for bloat" in wrapper

    # 2. --handoff-file with --notify-chief emits `agy --dangerously-skip-permissions -p`
    brief = tmp_path / "audit.md"
    brief.write_text("Audit git diff.\n", encoding="utf-8")
    rc2 = spawn_mod.main(
        [
            "--anchor",
            "NEON-2",
            "--repo",
            str(repo),
            "--worktree",
            "--tier",
            "neon",
            "--handoff-file",
            str(brief),
            "--notify-chief",
        ]
    )
    assert rc2 == 0
    capsys.readouterr()
    wrapper2 = calls[-1][-1]
    assert "agy --dangerously-skip-permissions -p " in wrapper2
    assert "Audit git diff." in wrapper2
    assert "rex-ping-chief --from NEON-2" in wrapper2


def test_handoff_16kb_guard_on_file_steer_and_inline_brief(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    repo = tmp_path / "repo"
    _init_git_repo(repo)
    _mock_rex_spawn(monkeypatch)
    monkeypatch.setenv("REX_BUS_DB", str(tmp_path / "bus.db"))

    # Exact 16 KB (16384 bytes) succeeds without --force
    exact = tmp_path / "exact.md"
    exact.write_text("x" * 16384, encoding="utf-8")
    assert spawn_mod.main(["--anchor", "H-OK", "--repo", str(repo), "--tier", "astra-fast", "--handoff-file", str(exact)]) == 0
    assert json.loads(capsys.readouterr().out)["handoff_bytes"] == 16384

    # 16385 bytes rejected cleanly unless --force
    oversized = tmp_path / "oversized.md"
    oversized.write_text("x" * 16385, encoding="utf-8")
    rc_bad = spawn_mod.main(["--anchor", "H-BAD", "--repo", str(repo), "--tier", "astra", "--handoff-file", str(oversized)])
    assert rc_bad == 1
    assert "16385 bytes" in capsys.readouterr().err

    # --force warns to stderr and proceeds
    rc_force = spawn_mod.main(
        ["--anchor", "H-FORCE", "--repo", str(repo), "--tier", "astra", "--handoff-file", str(oversized), "--force"]
    )
    assert rc_force == 0
    captured = capsys.readouterr()
    assert "Warning:" in captured.err
    assert "16385 bytes" in captured.err
    assert "handoff_warning" in json.loads(captured.out)

    # Empty or missing handoff file fails cleanly
    empty = tmp_path / "empty.md"
    empty.write_text("   \n", encoding="utf-8")
    assert spawn_mod.main(["--anchor", "H-EMPTY", "--repo", str(repo), "--tier", "opus", "--handoff-file", str(empty)]) == 1
    assert spawn_mod.main(["--anchor", "H-MISS", "--repo", str(repo), "--tier", "opus", "--handoff-file", str(tmp_path / "no.md")]) == 1
    capsys.readouterr()

    # Inline oversized trailing prompt on --tier also guarded
    rc_inline = spawn_mod.main(["--anchor", "H-INLINE", "--repo", str(repo), "--tier", "astra", "--", "y" * 16385])
    assert rc_inline == 1
    assert "16 KB" in capsys.readouterr().err

    # Oversized --steer brief guarded cleanly before touching rex
    rc_steer = spawn_mod.main(["--steer", "track-1", "z" * 16385, "--json"])
    assert rc_steer == 1
    assert "16385 bytes" in capsys.readouterr().err


def test_tier_flag_incompatibilities_and_zero_oauth_invariant(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    for tier in ("astra-fast", "astra", "opus", "neon", "local"):
        with pytest.raises(SystemExit) as exc_agent:
            spawn_mod.main(["--anchor", "T-1", "--repo", str(tmp_path), "--tier", tier, "--agent", "claude"])
        assert exc_agent.value.code == 2
        capsys.readouterr()
    for tier in ("astra-fast", "astra", "opus", "neon"):
        with pytest.raises(SystemExit) as exc_think:
            spawn_mod.main(["--anchor", "T-2", "--repo", str(tmp_path), "--tier", tier, "--thinking", "high"])
        assert exc_think.value.code == 2
        capsys.readouterr()

    # Static + runtime invariant: zero 3rd-party OAuth proxies, zero pi subscription hacks, zero --full-auto
    source = SPAWN_SCRIPT.read_text(encoding="utf-8")
    tree = ast.parse(source)
    assert isinstance(tree, ast.Module)
    lower = source.lower()
    for forbidden in ("oauth", "antigravity-auth", "opencode", "--full-auto"):
        assert forbidden not in lower, f"Forbidden token {forbidden!r} in rex-spawn-track"

    repo = tmp_path / "inv-repo"
    _init_git_repo(repo)
    calls = _mock_rex_spawn(monkeypatch)
    for tier, expected_bin in (("astra-fast", "codex"), ("astra", "codex"), ("opus", "claude"), ("neon", "agy")):
        calls.clear()
        assert spawn_mod.main(["--anchor", f"INV-{tier}", "--repo", str(repo), "--tier", tier]) == 0
        capsys.readouterr()
        wrapper = calls[-1][-1]
        assert f"{expected_bin} " in wrapper
        assert "pi -ns -ne" not in wrapper
        assert "acp " not in wrapper


def test_resolve_astra_model_from_env_and_models_cache(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    codex_home = tmp_path / "codex-home"
    repo = tmp_path / "astra-repo"
    _init_git_repo(repo)
    calls = _mock_rex_spawn(monkeypatch)
    monkeypatch.setenv("CODEX_HOME", str(codex_home))
    monkeypatch.delenv("REX_ASTRA_MODEL", raising=False)

    # 1. `gpt-6.3-astra` present in models_cache.json (even after older entries) -> resolves `gpt-6.3-astra`
    _write_codex_models_cache(codex_home, ["gpt-6.2-astra", "gpt-6.3-astra", "gpt-6-astra"])
    assert spawn_mod.resolve_astra_model() == "gpt-6.3-astra"
    assert spawn_mod.main(["--anchor", "R-63", "--repo", str(repo), "--tier", "astra"]) == 0
    out_63 = json.loads(capsys.readouterr().out)
    assert out_63["model"] == "gpt-6.3-astra"
    assert "-m gpt-6.3-astra" in calls[-1][-1]

    # 2. Only `gpt-6.2-astra` + `gpt-6-astra` present -> falls back to newest available (`gpt-6.2-astra`)
    _write_codex_models_cache(codex_home, ["gpt-6-astra", "gpt-6.2-astra", "gpt-6.2-sol"])
    assert spawn_mod.resolve_astra_model() == "gpt-6.2-astra"
    assert spawn_mod.main(["--anchor", "R-62", "--repo", str(repo), "--tier", "astra-fast"]) == 0
    out_62 = json.loads(capsys.readouterr().out)
    assert out_62["model"] == "gpt-6.2-astra"
    assert "-m gpt-6.2-astra" in calls[-1][-1]

    # 3. Numeric version sorting selects `gpt-6.10-astra` over `gpt-6.2-astra` when `6.3` is absent
    _write_codex_models_cache(codex_home, ["gpt-6.2-astra", "gpt-6.10-astra"])
    assert spawn_mod.resolve_astra_model() == "gpt-6.10-astra"

    # 4. Hidden or unsupported `gpt-6.3-astra` is skipped in favor of visible supported `gpt-6.2-astra`
    _write_codex_models_cache(
        codex_home,
        [
            {"slug": "gpt-6.3-astra", "visibility": "hide", "supported_in_api": True},
            {"slug": "gpt-6.2-astra", "visibility": "list", "supported_in_api": True},
        ],
    )
    assert spawn_mod.resolve_astra_model() == "gpt-6.2-astra"

    # 5. Missing, malformed, or astra-less models_cache.json falls back cleanly to `gpt-6.2-astra`
    _write_codex_models_cache(codex_home, ["gpt-6.2-sol", "gpt-6.1-terra"])
    assert spawn_mod.resolve_astra_model() == "gpt-6.2-astra"
    (codex_home / "models_cache.json").write_text("{not-json", encoding="utf-8")
    assert spawn_mod.resolve_astra_model() == "gpt-6.2-astra"
    (codex_home / "models_cache.json").unlink()
    assert spawn_mod.resolve_astra_model() == "gpt-6.2-astra"

    # 6. `REX_ASTRA_MODEL` env takes precedence over models_cache.json (whitespace ignored)
    _write_codex_models_cache(codex_home, ["gpt-6.3-astra"])
    monkeypatch.setenv("REX_ASTRA_MODEL", "   ")
    assert spawn_mod.resolve_astra_model() == "gpt-6.3-astra"
    monkeypatch.setenv("REX_ASTRA_MODEL", "gpt-6.2-astra")
    assert spawn_mod.resolve_astra_model() == "gpt-6.2-astra"
