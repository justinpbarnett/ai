from __future__ import annotations

import argparse
import ast
import inspect
import json
import shlex
import shutil
import subprocess
from pathlib import Path
from typing import Any

import pytest

from rex_fixtures import init_git_repo, load_rex_script

REX_DIR = Path(__file__).resolve().parents[1]
SPAWN_SCRIPT = REX_DIR / "rex-spawn-track"

spawn_mod = load_rex_script("rex_spawn_track", SPAWN_SCRIPT)


def _mock_rex_spawn(monkeypatch: pytest.MonkeyPatch) -> list[list[str]]:
    calls: list[list[str]] = []

    def fake_run_json(cmd: list[str], *, timeout: int = 12) -> Any:
        calls.append(cmd)
        if cmd[1:3] == ["ls", "--json"]:
            return {"sessions": [{"session_id": "session:1", "label": "work"}]}
        return {"window_id": "window:w1", "block_ids": ["block:b1"]}

    monkeypatch.setattr(spawn_mod, "_run_json", fake_run_json)
    return calls


@pytest.mark.parametrize("branch", ["--orphan", "-x", "a..b", "a\tb", "a\x1bb", "a b", "a@{b", "a\\b"])
def test_invalid_branch_rejected_before_git_or_rex(branch, tmp_path, monkeypatch, capsys):
    calls = _mock_rex_spawn(monkeypatch)
    with pytest.raises(ValueError, match="--branch"):
        spawn_mod._ensure_local_worktree(str(tmp_path), "worker", branch)
    assert spawn_mod.main(["--anchor", "worker", "--worktree", "--host", "devbox", f"--branch={branch}"]) == 1
    assert "--branch" in capsys.readouterr().err
    assert not calls


@pytest.mark.parametrize(("anchor", "host"), [
    ("-option", None), ("bad name", None), ("worker", "-option"),
    ("worker", "ssh://-option"), ("worker", "ssh://user@-option"), ("worker", "bad host"),
])
def test_reject_unsafe_spawn_tokens(monkeypatch, anchor, host):
    calls = _mock_rex_spawn(monkeypatch)
    with pytest.raises(ValueError):
        spawn_mod.spawn_track(argparse.Namespace(anchor=anchor, host=host), ["true"])
    assert not calls


def test_flag_detection_stops_at_end_of_options():
    assert not spawn_mod._has_flag(["--prompt", "--", "--flag"], "--flag")
    assert not spawn_mod._has_flag(["--", "--flag=value"], frozenset({"--flag"}))
    assert spawn_mod._has_flag(["--flag=value", "--"], "--flag")
    assert not spawn_mod.is_oneshot_command(["claude", "--", "--print"])


@pytest.mark.parametrize("tier", ["astra", "opus", "local"])
def test_handoff_preserves_option_like_prompt(monkeypatch, tmp_path, tier):
    calls = _mock_rex_spawn(monkeypatch)
    brief = tmp_path / "brief.md"
    brief.write_text("--help", encoding="utf-8")
    assert spawn_mod.main(["--anchor", "worker", "--repo", str(tmp_path), "--tier", tier,
                           "--handoff-file", str(brief)]) == 0
    assert " -- --help; rc=$?" in calls[-1][-1]


def test_remote_worktree_setup_gates_worker(tmp_path):
    repo = tmp_path / "repo"
    worktree = tmp_path / "worker's directory"
    wrapper = spawn_mod.build_wrapped_shell(
        ["pwd"], anchor="worker", app="sh", remote_worktree=(str(repo), str(worktree), "topic/worker")
    )
    assert "&& mkdir" in wrapper and "&& cd" in wrapper

    def run():
        return subprocess.run(["/bin/sh", "-c", wrapper], cwd=tmp_path,
                              env={"PATH": "/usr/bin:/bin", "HOME": str(tmp_path)},
                              capture_output=True, text=True, errors="replace", timeout=30)

    missing = run()
    assert missing.returncode != 0 and "REX_RUN_START" not in missing.stdout
    init_git_repo(repo)
    worktree.write_text("occupied")
    occupied = run()
    assert occupied.returncode != 0 and "REX_RUN_START" not in occupied.stdout
    worktree.unlink()
    ready = run()
    assert ready.returncode == 0, ready.stderr
    assert str(worktree) in ready.stdout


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
    init_git_repo(repo)
    _write_codex_models_cache(codex_home, ["gpt-6.3-astra", "gpt-6.2-astra"])
    calls = _mock_rex_spawn(monkeypatch)
    monkeypatch.setenv("REX_TRUSTED_CWD", str(trusted))
    monkeypatch.setenv("CODEX_HOME", str(codex_home))
    monkeypatch.setenv("REX_BUS_DB", str(tmp_path / "bus.db"))
    monkeypatch.delenv("REX_ASTRA_MODEL", raising=False)
    expected_common_dir = str(repo.resolve() / ".git")

    # Worktrees need write access to the common Git directory for commits.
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
    assert "REX_NOTIFY_CHIEF=1" not in spawn_cmd
    wrapper = spawn_cmd[-1]
    assert "unset OPENAI_API_KEY CODEX_API_KEY" in wrapper
    expected_interactive = shlex.join(
        [
            "codex",
            "-m",
            "gpt-6.3-astra",
            "-c",
            f'model_reasoning_effort="{expected_effort}"',
            "-s",
            "workspace-write",
            "--add-dir",
            expected_common_dir,
        ]
    )
    assert expected_interactive in wrapper
    assert "--full-auto" not in wrapper
    assert ".local/state/rex" not in wrapper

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
    assert out2["reasoning_effort"] == expected_effort
    assert out2["handoff_file"] == str(brief)
    assert out2["handoff_bytes"] == len(brief.read_bytes())
    assert out2["notify_chief"] is True
    assert "REX_NOTIFY_CHIEF=1" in calls[-1]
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
            "--add-dir",
            expected_common_dir,
            brief.read_text(encoding="utf-8"),
        ]
    )
    assert expected_exec in wrapper2
    assert "export REX_NOTIFY_CHIEF=1" in wrapper2
    assert f"rex-ping-chief --from A-exec-{expected_effort}" in wrapper2


@pytest.mark.parametrize("handoff", [False, True], ids=["interactive", "exec"])
@pytest.mark.parametrize(
    ("tier", "effort"),
    [("astra", level) for level in spawn_mod.ASTRA_EFFORT_LEVELS] + [("astra-fast", "low")],
)
def test_astra_effort_override(monkeypatch, tmp_path, capsys, tier, effort, handoff):
    calls = _mock_rex_spawn(monkeypatch)
    monkeypatch.setenv("REX_ASTRA_MODEL", "gpt-6.3-astra")
    args = ["--anchor", "A-effort", "--repo", str(tmp_path), "--tier", tier, "--effort", effort]
    if handoff:
        brief = tmp_path / "brief.md"
        brief.write_text("Check the changes.", encoding="utf-8")
        args.extend(["--handoff-file", str(brief)])

    assert spawn_mod.main(args) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["tier"] == tier
    assert out["reasoning_effort"] == effort
    command = ["codex", "exec"] if handoff else ["codex"]
    command.extend(["-m", "gpt-6.3-astra", "-c", f'model_reasoning_effort="{effort}"'])
    assert shlex.join(command) in calls[-1][-1]


@pytest.mark.parametrize("effort", ["continuous", "minimal", "none", "ultrafast"])
def test_invalid_astra_effort(capsys, effort):
    with pytest.raises(SystemExit) as exc:
        spawn_mod.main(["--anchor", "A", "--tier", "astra", "--effort", effort])
    assert exc.value.code == 2
    assert "--effort" in capsys.readouterr().err

    with pytest.raises(ValueError, match="Unsupported --effort") as error:
        spawn_mod.spawn_track(argparse.Namespace(anchor="A", tier="astra", effort=effort), [])
    assert ", ".join(spawn_mod.ASTRA_EFFORT_LEVELS) in str(error.value)


@pytest.mark.parametrize("tier", [None, "local", "opus", "neon"])
def test_effort_requires_astra_tier(capsys, tier):
    flags = ["--tier", tier] if tier else []
    with pytest.raises(SystemExit) as exc:
        spawn_mod.main(["--anchor", "A", *flags, "--effort", "low"])
    assert exc.value.code == 2
    assert "--effort requires --tier astra" in capsys.readouterr().err

    with pytest.raises(ValueError, match="--effort requires --tier astra"):
        spawn_mod.spawn_track(argparse.Namespace(anchor="A", tier=tier, effort="low"), [])


def test_help_lists_astra_efforts(capsys):
    with pytest.raises(SystemExit) as exc:
        spawn_mod.main(["--help"])
    assert exc.value.code == 0
    help_text = capsys.readouterr().out
    guidance = " ".join(help_text.split())
    assert "--interactive Launch an interactive TUI" in guidance
    assert "Implies --keep-open" in guidance
    assert "--notify-chief Ping Chief" in guidance
    assert "warn on stderr" in guidance
    assert "OSC turn-done events where supported or on TUI exit" in guidance
    assert "--effort" in help_text
    assert ",".join(spawn_mod.ASTRA_EFFORT_LEVELS) in help_text


def test_tier_astra_explicit_cwd_and_subcommands(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    repo = tmp_path / "repo"
    explicit_cwd = tmp_path / "explicit-cwd"
    codex_home = tmp_path / "codex-home"
    explicit_cwd.mkdir()
    init_git_repo(repo)
    _write_codex_models_cache(codex_home, ["gpt-6.3-astra", "gpt-6.2-astra"])
    calls = _mock_rex_spawn(monkeypatch)
    monkeypatch.setenv("CODEX_HOME", str(codex_home))
    monkeypatch.setenv("REX_BUS_DB", str(tmp_path / "bus.db"))
    monkeypatch.delenv("REX_ASTRA_MODEL", raising=False)
    expected_common_dir = str(repo.resolve() / ".git")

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
            "--add-dir",
            expected_common_dir,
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
    init_git_repo(repo)
    calls = _mock_rex_spawn(monkeypatch)
    monkeypatch.setenv("REX_TRUSTED_CWD", str(trusted))
    monkeypatch.setenv("REX_BUS_DB", str(tmp_path / "bus.db"))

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
    assert "--strict-mcp-config" not in wrapper
    assert "--mcp-config" not in wrapper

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
    assert shlex.join([
        "claude", "-p", "--model", "opus", "--strict-mcp-config", "--mcp-config",
        '{"mcpServers":{}}', brief.read_text(encoding="utf-8"),
    ]) in wrapper2
    assert "rex-ping-chief --from UI-2" in wrapper2


def test_tier_neon_native_agy_trusted_cwd_and_handoff(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    repo = tmp_path / "core-repo"
    trusted = tmp_path / "trusted-kb"
    trusted.mkdir()
    init_git_repo(repo)
    calls = _mock_rex_spawn(monkeypatch)
    monkeypatch.setenv("REX_TRUSTED_CWD", str(trusted))
    monkeypatch.setenv("REX_BUS_DB", str(tmp_path / "bus.db"))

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
    init_git_repo(repo)
    _mock_rex_spawn(monkeypatch)
    monkeypatch.setenv("REX_BUS_DB", str(tmp_path / "bus.db"))

    exact = tmp_path / "exact.md"
    exact.write_text("x" * 16384, encoding="utf-8")
    assert spawn_mod.main(["--anchor", "H-OK", "--repo", str(repo), "--tier", "astra-fast", "--handoff-file", str(exact)]) == 0
    assert json.loads(capsys.readouterr().out)["handoff_bytes"] == 16384

    oversized = tmp_path / "oversized.md"
    oversized.write_text("x" * 16385, encoding="utf-8")
    rc_bad = spawn_mod.main(["--anchor", "H-BAD", "--repo", str(repo), "--tier", "astra", "--handoff-file", str(oversized)])
    assert rc_bad == 1
    assert "16385 bytes" in capsys.readouterr().err

    rc_force = spawn_mod.main(
        ["--anchor", "H-FORCE", "--repo", str(repo), "--tier", "astra", "--handoff-file", str(oversized), "--force"]
    )
    assert rc_force == 0
    captured = capsys.readouterr()
    assert "Warning:" in captured.err
    assert "16385 bytes" in captured.err
    assert "handoff_warning" in json.loads(captured.out)

    empty = tmp_path / "empty.md"
    empty.write_text("   \n", encoding="utf-8")
    assert spawn_mod.main(["--anchor", "H-EMPTY", "--repo", str(repo), "--tier", "opus", "--handoff-file", str(empty)]) == 1
    assert spawn_mod.main(["--anchor", "H-MISS", "--repo", str(repo), "--tier", "opus", "--handoff-file", str(tmp_path / "no.md")]) == 1
    capsys.readouterr()

    rc_inline = spawn_mod.main(["--anchor", "H-INLINE", "--repo", str(repo), "--tier", "astra", "--", "y" * 16385])
    assert rc_inline == 1
    assert "16 KB" in capsys.readouterr().err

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

    source = SPAWN_SCRIPT.read_text(encoding="utf-8")
    tree = ast.parse(source)
    assert isinstance(tree, ast.Module)
    lower = source.lower()
    for forbidden in ("oauth", "antigravity-auth", "opencode", "--full-auto", "service_tier"):
        assert forbidden not in lower, f"Forbidden token {forbidden!r} in rex-spawn-track"

    repo = tmp_path / "inv-repo"
    init_git_repo(repo)
    calls = _mock_rex_spawn(monkeypatch)
    monkeypatch.setenv("REX_BUS_DB", str(tmp_path / "bus.db"))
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
    init_git_repo(repo)
    calls = _mock_rex_spawn(monkeypatch)
    monkeypatch.setenv("CODEX_HOME", str(codex_home))
    monkeypatch.setenv("REX_BUS_DB", str(tmp_path / "bus.db"))
    monkeypatch.delenv("REX_ASTRA_MODEL", raising=False)

    _write_codex_models_cache(codex_home, ["gpt-6.2-astra", "gpt-6.3-astra", "gpt-6-astra"])
    assert spawn_mod.resolve_astra_model() == "gpt-6.3-astra"
    assert spawn_mod.main(["--anchor", "R-63", "--repo", str(repo), "--tier", "astra"]) == 0
    out_63 = json.loads(capsys.readouterr().out)
    assert out_63["model"] == "gpt-6.3-astra"
    assert "-m gpt-6.3-astra" in calls[-1][-1]

    _write_codex_models_cache(codex_home, ["gpt-6-astra", "gpt-6.2-astra", "gpt-6.2-sol"])
    assert spawn_mod.resolve_astra_model() == "gpt-6.2-astra"
    assert spawn_mod.main(["--anchor", "R-62", "--repo", str(repo), "--tier", "astra-fast"]) == 0
    out_62 = json.loads(capsys.readouterr().out)
    assert out_62["model"] == "gpt-6.2-astra"
    assert "-m gpt-6.2-astra" in calls[-1][-1]

    _write_codex_models_cache(codex_home, ["gpt-6.2-astra", "gpt-6.10-astra"])
    assert spawn_mod.resolve_astra_model() == "gpt-6.10-astra"

    _write_codex_models_cache(
        codex_home,
        [
            {"slug": "gpt-6.3-astra", "visibility": "hide", "supported_in_api": True},
            {"slug": "gpt-6.2-astra", "visibility": "list", "supported_in_api": True},
        ],
    )
    assert spawn_mod.resolve_astra_model() == "gpt-6.2-astra"

    _write_codex_models_cache(codex_home, ["gpt-6.2-sol", "gpt-6.1-terra"])
    assert spawn_mod.resolve_astra_model() == "gpt-6.2-astra"
    (codex_home / "models_cache.json").write_text("{not-json", encoding="utf-8")
    assert spawn_mod.resolve_astra_model() == "gpt-6.2-astra"
    (codex_home / "models_cache.json").unlink()
    assert spawn_mod.resolve_astra_model() == "gpt-6.2-astra"

    _write_codex_models_cache(codex_home, ["gpt-6.3-astra"])
    monkeypatch.setenv("REX_ASTRA_MODEL", "   ")
    assert spawn_mod.resolve_astra_model() == "gpt-6.3-astra"
    monkeypatch.setenv("REX_ASTRA_MODEL", "gpt-6.2-astra")
    assert spawn_mod.resolve_astra_model() == "gpt-6.2-astra"


def test_tier_astra_worktree_and_external_git_common_dir_add_dir(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    repo = tmp_path / "main-repo"
    subdir = repo / "packages" / "core"
    plain_dir = tmp_path / "not-a-repo"
    codex_home = tmp_path / "codex-home"
    subdir.mkdir(parents=True)
    plain_dir.mkdir()
    init_git_repo(repo)
    _write_codex_models_cache(codex_home, ["gpt-6.3-astra"])
    calls = _mock_rex_spawn(monkeypatch)
    monkeypatch.setenv("CODEX_HOME", str(codex_home))
    monkeypatch.setenv("REX_BUS_DB", str(tmp_path / "bus.db"))
    monkeypatch.delenv("REX_ASTRA_MODEL", raising=False)
    expected_common_dir = str(repo.resolve() / ".git")

    existing_wt = Path(spawn_mod._ensure_local_worktree(str(repo), "WT-PRE", None))
    assert spawn_mod.main(["--anchor", "WT-DIRECT", "--repo", str(existing_wt), "--tier", "astra"]) == 0
    capsys.readouterr()
    wrapper_wt = calls[-1][-1]
    assert f"--add-dir {shlex.quote(expected_common_dir)}" in wrapper_wt
    assert ".local/state/rex" not in wrapper_wt

    assert spawn_mod.main(["--anchor", "WT-SUB", "--repo", str(subdir), "--tier", "astra-fast"]) == 0
    capsys.readouterr()
    assert f"--add-dir {shlex.quote(expected_common_dir)}" in calls[-1][-1]

    assert spawn_mod.main(["--anchor", "ROOT-OK", "--repo", str(repo), "--tier", "astra"]) == 0
    capsys.readouterr()
    assert "--add-dir" not in calls[-1][-1]
    assert spawn_mod.main(["--anchor", "PLAIN-OK", "--repo", str(plain_dir), "--tier", "astra"]) == 0
    capsys.readouterr()
    assert "--add-dir" not in calls[-1][-1]

    # An explicit read-only sandbox must never gain write access through --add-dir.
    other_dir = tmp_path / "shared-assets"
    other_dir.mkdir()
    assert (
        spawn_mod.main(
            ["--anchor", "WT-OTHER", "--repo", str(existing_wt), "--tier", "astra", "--", "--add-dir", str(other_dir)]
        )
        == 0
    )
    capsys.readouterr()
    w_other = calls[-1][-1]
    assert f"--add-dir {shlex.quote(expected_common_dir)}" in w_other
    assert f"--add-dir {shlex.quote(str(other_dir))}" in w_other

    assert (
        spawn_mod.main(
            [
                "--anchor",
                "WT-DEDUP",
                "--repo",
                str(existing_wt),
                "--tier",
                "astra",
                "--",
                "--add-dir",
                expected_common_dir,
            ]
        )
        == 0
    )
    capsys.readouterr()
    assert calls[-1][-1].count("--add-dir") == 1

    assert (
        spawn_mod.main(
            ["--anchor", "WT-RO", "--repo", str(existing_wt), "--tier", "astra", "--", "-s", "read-only"]
        )
        == 0
    )
    capsys.readouterr()
    assert "--add-dir" not in calls[-1][-1]

    # Both installed Codex entry points must support the flag the wrapper adds.
    if shutil.which("codex"):
        for help_cmd in (["codex", "--help"], ["codex", "exec", "--help"]):
            proc = subprocess.run(help_cmd, text=True, capture_output=True, check=True)
            assert "--add-dir" in proc.stdout

    tree = ast.parse(SPAWN_SCRIPT.read_text(encoding="utf-8"), filename=str(SPAWN_SCRIPT))
    codex_fn = next(
        n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == "_build_codex_tier_command"
    )
    called_names = [
        n.func.id
        for n in ast.walk(codex_fn)
        if isinstance(n, ast.Call) and isinstance(n.func, ast.Name)
    ]
    assert "_codex_sandbox_opts" in called_names
    assert "_codex_add_dir_opts" in called_names


@pytest.fixture
def launches(monkeypatch):
    _mock_rex_spawn(monkeypatch)
    captured = []
    window_command = spawn_mod._window_command

    def capture(args, launch, *pos, **kwargs):
        captured.append(launch)
        return window_command(args, launch, *pos, **kwargs)

    monkeypatch.setattr(spawn_mod, "_window_command", capture)
    return captured


EMPTY_MCP_OPTS = ["--strict-mcp-config", "--mcp-config", '{"mcpServers":{}}']


class TestClaudeMcpIsolation:
    @pytest.fixture
    def launch(self, launches, tmp_path, monkeypatch):
        monkeypatch.chdir(tmp_path)
        (tmp_path / "brief.md").write_text("task", encoding="utf-8")

        def run(*argv):
            assert spawn_mod.main(["--anchor", "worker", *argv]) == 0
            return launches[-1].cmd

        return run

    @pytest.mark.parametrize(("argv", "expected"), [
        (["--tier", "opus", "--handoff-file", "brief.md"], ["claude", "-p", "--model", "opus", *EMPTY_MCP_OPTS, "task"]),
        (["--tier", "opus", "--notify-chief", "--", "task"], ["claude", "-p", "--model", "opus", *EMPTY_MCP_OPTS, "task"]),
        (["--tier", "opus", "--", "-p", "task"], ["claude", "--model", "opus", *EMPTY_MCP_OPTS, "-p", "task"]),
        (["--agent", "claude", "--handoff-file", "brief.md"], ["claude", "-p", *EMPTY_MCP_OPTS, "task"]),
        (["--agent", "claude -p", "--", "task"], ["claude", "-p", "task", *EMPTY_MCP_OPTS]),
        (["--", "claude", "-p", "task"], ["claude", "-p", "task", *EMPTY_MCP_OPTS]),
        (["--", "claude", "-p", "--", "--prompt"], ["claude", "-p", *EMPTY_MCP_OPTS, "--", "--prompt"]),
        (["--", "claude", "--print", "--", "--mcp-config"], ["claude", "--print", *EMPTY_MCP_OPTS, "--", "--mcp-config"]),
    ])
    def test_headless(self, launch, argv, expected):
        assert launch(*argv) == expected

    @pytest.mark.parametrize(("argv", "expected"), [
        (["--tier", "opus"], ["claude", "--model", "opus"]),
        (["--tier", "opus", "--interactive", "--handoff-file", "brief.md"], ["claude", "--model", "opus", "task"]),
        (["--agent", "claude", "--interactive", "--handoff-file", "brief.md"], ["claude", "task"]),
        (["--", "claude", "--", "-p"], ["claude", "--", "-p"]),
    ])
    def test_interactive(self, launch, argv, expected):
        assert launch(*argv) == expected

    @pytest.mark.parametrize(("argv", "expected"), [
        (["--tier", "opus", "--handoff-file", "brief.md"], ["claude", "-p", "--model", "opus", "task"]),
        (["--agent", "claude", "--handoff-file", "brief.md"], ["claude", "-p", "task"]),
        (["--", "claude", "-p", "task"], ["claude", "-p", "task"]),
    ])
    def test_allow_mcp(self, launch, argv, expected):
        assert launch("--allow-mcp", *argv) == expected

    @pytest.mark.parametrize("value", ["1", " TrUe ", "YES", "on"])
    def test_env_opt_in(self, launch, monkeypatch, value):
        monkeypatch.setenv("REX_CLAUDE_ALLOW_MCP", value)
        assert launch("--tier", "opus", "--", "-p", "task") == ["claude", "--model", "opus", "-p", "task"]

    @pytest.mark.parametrize("value", ["0", "false", ""])
    def test_env_disabled(self, launch, monkeypatch, value):
        monkeypatch.setenv("REX_CLAUDE_ALLOW_MCP", value)
        assert launch("--", "claude", "-p", "task") == ["claude", "-p", "task", *EMPTY_MCP_OPTS]

    @pytest.mark.parametrize("opts", [["--mcp-config", "custom.json"], ["--mcp-config=custom.json"], ["--strict-mcp-config"]])
    def test_caller_config(self, launch, opts):
        assert launch("--tier", "opus", "--", "-p", *opts, "task") == ["claude", "--model", "opus", "-p", *opts, "task"]

    def test_static_headless_commands(self):
        for path in REX_DIR.rglob("*"):
            if "tests" in path.relative_to(REX_DIR).parts or path.name.startswith("test_"):
                continue
            if not (path.match("rex-*") or path.name == "astra-exec" or path.suffix == ".py"):
                continue
            if not path.is_file() or path.suffix == ".pyc":
                continue
            source = path.read_text(encoding="utf-8")
            lines = source.splitlines()
            for node in ast.walk(ast.parse(source, filename=str(path))):
                if not isinstance(node, (ast.List, ast.Tuple)):
                    continue
                strings = [e for e in node.elts if isinstance(e, ast.Constant) and isinstance(e.value, str)]
                if not strings or not strings[0].value.lower().endswith("claude"):
                    continue
                flags = set()
                for token in strings[1:]:
                    if token.value == "--":
                        break
                    flags.add(token.value)
                if not flags.intersection({"-p", "--print"}):
                    continue
                if any("# allow-claude-mcp:" in lines[n - 1] for n in (node.lineno, strings[0].lineno)):
                    continue
                assert {"--strict-mcp-config", "--mcp-config"} <= flags, f"{path}:{node.lineno} missing MCP isolation"

    @pytest.mark.parametrize(("extra", "handoff", "auto_print"), [
        ([], "--help", False),
        (["--", "--help"], None, True),
        (["-p", "--", "--help"], None, False),
        (["--print", "--", "--help"], None, False),
    ])
    def test_opus_builder(self, extra, handoff, auto_print):
        cmd = spawn_mod._build_opus_tier_command(
            extra, handoff_text=handoff, target_dir="/repo", spawn_cwd="/other",
            auto_print=auto_print, allow_mcp=False,
        )
        print_opts = [] if handoff is None and not auto_print else ["-p"]
        assert cmd == [
            "claude", *print_opts, "--model", "opus", *EMPTY_MCP_OPTS, "--add-dir", "/repo",
            *extra, *(["--", handoff] if handoff is not None else []),
        ]

    def test_append_handoff(self):
        cmd = ["claude", "--", "--help"]
        spawn_mod._append_handoff(cmd, "go", interactive=False, allow_mcp=False)
        assert cmd == ["claude", "-p", *EMPTY_MCP_OPTS, "--", "--help", "go"]

    @pytest.mark.parametrize("flag", ["-p", "--print"])
    def test_raw_print(self, flag):
        cmd = ["claude", flag, "--", "--help"]
        spawn_mod._ensure_claude_mcp_isolation(cmd, allow_mcp=False)
        assert cmd == ["claude", flag, *EMPTY_MCP_OPTS, "--", "--help"]


def _assert_interactive(result, cmd):
    assert result["interactive"] is True
    assert result["auto_close"] is False
    assert not {"exec", "-p", "--print", "--prompt"}.intersection(cmd)
    assert spawn_mod.is_oneshot_command(cmd) is False


class TestInteractiveTierContract:
    def test_builders(self):
        assert set(spawn_mod.TIER_BUILDERS) == set(spawn_mod.SUPPORTED_TIERS)
        for builder in spawn_mod.TIER_BUILDERS.values():
            parameter = inspect.signature(builder).parameters["interactive"]
            assert parameter.kind == inspect.Parameter.KEYWORD_ONLY
            assert parameter.default is False
        tree = ast.parse(SPAWN_SCRIPT.read_text(encoding="utf-8"), filename=str(SPAWN_SCRIPT))
        prep = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == "_prepare_launch")
        tier_calls = [
            n for n in ast.walk(prep)
            if isinstance(n, ast.Call) and isinstance(n.func, ast.Name) and n.func.id == "_build_tier_command"
        ]
        assert len(tier_calls) == 1
        assert any(kw.arg == "interactive" for kw in tier_calls[0].keywords)
        direct_tier_builders = [
            n.func.id for n in ast.walk(prep)
            if isinstance(n, ast.Call) and isinstance(n.func, ast.Name)
            and n.func.id != "_build_tier_command"
            and n.func.id.startswith("_build_") and n.func.id.endswith("_tier_command")
        ]
        assert direct_tier_builders == []

    @pytest.mark.parametrize("tier", spawn_mod.SUPPORTED_TIERS)
    @pytest.mark.parametrize("seed", [None, "inline", "brief", "--help"])
    def test_interactive(self, launches, tmp_path, tier, seed):
        args = argparse.Namespace(anchor="worker", repo=str(tmp_path), tier=tier, interactive=True)
        extra = []
        if seed == "inline":
            extra = ["Audit changes"]
        elif seed:
            brief = tmp_path / "brief.md"
            brief.write_text(seed)
            args.handoff_file = str(brief)
        result = spawn_mod.spawn_track(args, extra)
        cmd = launches[-1].cmd
        _assert_interactive(result, cmd)
        if seed == "--help":
            if tier == "neon":
                assert cmd[-1] == "-i=--help"
            else:
                assert cmd[-2:] == ["--", seed]
        elif seed:
            assert cmd[-1] == ("Audit changes" if extra else seed)
            if tier == "neon":
                assert cmd[-2] == "-i"
        else:
            assert "-i" not in cmd

    @pytest.mark.parametrize("tier", spawn_mod.SUPPORTED_TIERS)
    def test_batch_default(self, launches, tmp_path, tier):
        brief = tmp_path / "brief.md"
        brief.write_text("Audit changes")
        args = argparse.Namespace(anchor="worker", repo=str(tmp_path), tier=tier, handoff_file=str(brief))
        result = spawn_mod.spawn_track(args, [])
        cmd = launches[-1].cmd
        assert ("exec" if tier.startswith("astra") else "-p") in cmd
        assert cmd[-1] == "Audit changes"
        assert spawn_mod.is_oneshot_command(cmd) is True
        assert result["auto_close"] is True
        assert "interactive" not in result

    @pytest.mark.parametrize("tier", spawn_mod.SUPPORTED_TIERS)
    def test_notify_and_keep_open(self, launches, capsys, tier):
        assert spawn_mod.main(["--anchor", "worker", "--tier", tier, "--interactive", "--keep-open",
                               "--notify-chief", "--", "Audit changes"]) == 0
        output = capsys.readouterr()
        result = json.loads(output.out)
        _assert_interactive(result, launches[-1].cmd)
        assert result["notify_chief"] is True
        assert output.err.count("--notify-chief") == 1
        assert "OSC turn-done" in output.err and "TUI exit" in output.err

    @pytest.mark.parametrize("tier", spawn_mod.SUPPORTED_TIERS)
    @pytest.mark.parametrize("flag", ["--auto-close", "--no-keep-open"])
    def test_close_conflicts(self, tier, flag):
        argv = ["--anchor", "worker", "--tier", tier, "--interactive", flag]
        with pytest.raises(SystemExit) as error:
            spawn_mod.main(argv)
        assert error.value.code == 2
        with pytest.raises(ValueError, match=f"--interactive and {flag}"):
            spawn_mod.spawn_track(spawn_mod._build_parser().parse_args(argv), [])


@pytest.mark.parametrize(("tier", "extra"), [
    ("astra", ["exec"]), ("astra-fast", ["--json"]), ("astra", ["review"]),
    ("opus", ["--print"]), ("opus", ["-p=brief"]), ("neon", ["--prompt"]),
    ("neon", ["-i=hello", "-p=brief"]), ("local", ["--export"]),
    ("local", ["--mode=json"]), ("local", ["--mode", "rpc"]), ("local", ["-p"]),
])
def test_interactive_rejects_batch(launches, tier, extra):
    argv = ["--anchor", "worker", "--tier", tier, "--interactive"]
    with pytest.raises(SystemExit) as error:
        spawn_mod.main([*argv, "--", *extra])
    assert error.value.code == 2
    with pytest.raises(ValueError, match="--interactive"):
        spawn_mod.spawn_track(spawn_mod._build_parser().parse_args(argv), extra)
    assert not launches


@pytest.mark.parametrize("agent", [None, "agy", "antigravity", "claude", "codex", "pi", "shell"])
def test_interactive_agent(launches, tmp_path, agent):
    args = argparse.Namespace(anchor="worker", agent=agent, interactive=True)
    if agent != "shell":
        brief = tmp_path / "brief.md"
        brief.write_text("--help")
        args.handoff_file = str(brief)
    result = spawn_mod.spawn_track(args, [])
    cmd = launches[-1].cmd
    _assert_interactive(result, cmd)
    if agent == "shell":
        assert cmd == []
    elif agent in {None, "agy", "antigravity"}:
        assert cmd[-1] == "-i=--help"
    else:
        assert cmd[-2:] == ["--", "--help"]


@pytest.mark.parametrize("extra", [
    ["--", "pytest", "-q"], ["--agent", "shell"], ["--agent", "unknown"],
    ["--agent", "claude -p"], ["--agent", "codex exec"], ["--agent", "pi --mode rpc"],
    ["--agent", "agy --print"],
])
def test_interactive_invalid_agent(launches, tmp_path, extra):
    brief = tmp_path / "brief.md"
    brief.write_text("Audit changes")
    argv = ["--anchor", "worker", "--interactive"]
    if extra[0] == "--agent":
        argv.extend(["--handoff-file", str(brief)])
    with pytest.raises(SystemExit) as error:
        spawn_mod.main([*argv, *extra])
    assert error.value.code == 2
    assert not launches


def test_interactive_requires_spawn(capsys):
    with pytest.raises(SystemExit) as error:
        spawn_mod.main(["--status", "--interactive"])
    assert error.value.code == 2
    assert "--interactive can only be used when spawning a track." in capsys.readouterr().err


def test_neon_stream_json_before_prompt(launches, tmp_path):
    brief = tmp_path / "brief.md"
    brief.write_text("Audit changes")
    assert spawn_mod.main(["--anchor", "worker", "--tier", "neon", "--handoff-file", str(brief),
                           "--", "--output-format", "stream-json"]) == 0
    assert launches[-1].cmd == ["agy", "--dangerously-skip-permissions", "--output-format",
                                "stream-json", "-p", "Audit changes"]


@pytest.mark.parametrize("interactive", [True, False])
def test_neon_dash_handoff_in_trusted_workspace(interactive):
    cmd = spawn_mod._build_neon_tier_command([], handoff_text="--help", auto_print=True, interactive=interactive)
    mode = "-i" if interactive else "-p"
    assert cmd[-1] == f"{mode}=--help"
    rewritten = spawn_mod._rewrite_interactive_prompt(cmd, target_dir="repo", spawn_cwd="trusted", branch="")
    assert rewritten[-1].startswith(f"{mode}=Target working directory")
    assert rewritten[-1].endswith("\n\n--help")
    assert spawn_mod.is_oneshot_command(rewritten) is not interactive
