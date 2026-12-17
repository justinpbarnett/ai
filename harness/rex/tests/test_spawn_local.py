from __future__ import annotations

import json
import shlex
from pathlib import Path
from typing import Any

import pytest

from rex_fixtures import init_git_repo, load_rex_script

REX_DIR = Path(__file__).resolve().parents[1]
SPAWN_SCRIPT = REX_DIR / "rex-spawn-track"
BUS_SCRIPT = REX_DIR / "rex-bus"

bus_mod = load_rex_script("rex_bus", BUS_SCRIPT)
spawn_mod = load_rex_script("rex_spawn_track", SPAWN_SCRIPT)


def _write_pi_config(agent_dir: Path, provider: str, model: str = "qwen4-35b-a3b") -> None:
    agent_dir.mkdir(parents=True, exist_ok=True)
    (agent_dir / "models.json").write_text(
        json.dumps(
            {
                "providers": {
                    "ollama": {"models": [{"id": "qwen3.6:27b-coding"}]},
                    provider: {"models": [{"id": model}]},
                }
            }
        ),
        encoding="utf-8",
    )
    (agent_dir / "settings.json").write_text(
        json.dumps({"defaultProvider": provider, "defaultModel": model}),
        encoding="utf-8",
    )


def test_tier_local_command_generation_and_worktree_compatibility(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    repo = tmp_path / "app-repo"
    trusted = tmp_path / "trusted-ws"
    agent_dir = tmp_path / "pi-agent"
    db_path = tmp_path / "bus.db"
    trusted.mkdir()
    init_git_repo(repo)
    _write_pi_config(agent_dir, "local-gpu")

    calls: list[list[str]] = []

    def fake_run_json(cmd: list[str], *, timeout: int = 12) -> Any:
        calls.append(cmd)
        if cmd[1:3] == ["ls", "--json"]:
            return {"sessions": [{"session_id": "session:1", "label": "work"}]}
        return {"window_id": "window:w1", "block_ids": ["block:b1"]}

    monkeypatch.setattr(spawn_mod, "_run_json", fake_run_json)
    monkeypatch.setenv("PI_CODING_AGENT_DIR", str(agent_dir))
    monkeypatch.setenv("REX_BUS_DB", str(db_path))
    monkeypatch.setenv("REX_TRUSTED_CWD", str(trusted))
    monkeypatch.delenv("REX_LOCAL_PROVIDER", raising=False)
    monkeypatch.delenv("REX_LOCAL_MODEL", raising=False)

    rc = spawn_mod.main(
        [
            "--anchor",
            "B-101",
            "--repo",
            str(repo),
            "--worktree",
            "--tier",
            "local",
            "--notify-chief",
            "--",
            "-p",
            "Fix failing tests",
        ]
    )
    assert rc == 0
    out = json.loads(capsys.readouterr().out)
    expected_wt = str(repo.parent / "app-repo.worktrees" / "B-101")
    assert out["tier"] == "local"
    assert out["provider"] == "local-gpu"
    assert out["model"] == "qwen4-35b-a3b"
    assert out["thinking"] == "low"
    assert out["slot"] == "local-gpu-slot-1"
    assert out["slot_owner"] == "B-101"
    assert out["lease_epoch"] == 1
    assert bus_mod.list_claims(db_path=db_path)[0]["block_id"] == out["block_id"]
    assert out["worktree"] == expected_wt
    assert out["cwd"] == expected_wt
    assert out["target_dir"] == expected_wt

    spawn_cmd = calls[-1]
    assert spawn_cmd[spawn_cmd.index("-c") + 1] == expected_wt
    assert "REX_LOCAL_SLOT=local-gpu-slot-1" in spawn_cmd
    assert "REX_LOCAL_PROVIDER=local-gpu" in spawn_cmd
    wrapper = spawn_cmd[-1]
    expected_pi = shlex.join(
        [
            "pi",
            "-ns",
            "-ne",
            "--no-mcp",
            "--provider",
            "local-gpu",
            "--model",
            "qwen4-35b-a3b",
            "--thinking",
            "low",
            "-p",
            "Fix failing tests",
        ]
    )
    assert expected_pi in wrapper
    assert "export REX_LOCAL_SLOT=local-gpu-slot-1" in wrapper
    assert "rex-bus release local-gpu-slot-1 --owner B-101" in wrapper
    assert "rex-ping-chief --from B-101" in wrapper

    monkeypatch.setenv("REX_LOCAL_PROVIDER", "env-local")
    for level, slot_num in (("high", 1), ("xhigh", 2)):
        explicit_cwd = tmp_path / f"cwd-{level}"
        explicit_cwd.mkdir()
        rc_lvl = spawn_mod.main(
            [
                "--anchor",
                f"B-{level}",
                "--repo",
                str(repo),
                "--cwd",
                str(explicit_cwd),
                "--tier",
                "local",
                "--thinking",
                level,
                "--auto-close",
            ]
        )
        assert rc_lvl == 0
        res = json.loads(capsys.readouterr().out)
        assert res["thinking"] == level
        assert res["provider"] == "env-local"
        assert res["slot"] == f"env-local-slot-{slot_num}"
        assert res["cwd"] == str(explicit_cwd)
        assert res["auto_close"] is True
        assert "--keep-open" in calls[-1]
        assert "REX_AUTO_CLOSE=1" in calls[-1]
        assert f"--thinking {level}" in calls[-1][-1]


def test_tier_local_rejects_medium_thinking_and_incompatible_flags(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("REX_LOCAL_PROVIDER", "local-gpu")
    monkeypatch.setenv("REX_BUS_DB", str(tmp_path / "bus.db"))

    with pytest.raises(SystemExit) as exc_med:
        spawn_mod.main(["--anchor", "B-200", "--repo", str(tmp_path), "--tier", "local", "--thinking", "medium"])
    assert exc_med.value.code == 2
    err = capsys.readouterr().err
    assert "medium" in err.lower()
    assert "low, high, xhigh" in err

    with pytest.raises(SystemExit) as exc_bad:
        spawn_mod.main(["--anchor", "B-201", "--repo", str(tmp_path), "--tier", "local", "--thinking", "max"])
    assert exc_bad.value.code == 2

    with pytest.raises(SystemExit) as exc_notier:
        spawn_mod.main(["--anchor", "B-202", "--repo", str(tmp_path), "--thinking", "high"])
    assert exc_notier.value.code == 2

    with pytest.raises(SystemExit) as exc_agent:
        spawn_mod.main(["--anchor", "B-203", "--repo", str(tmp_path), "--tier", "local", "--agent", "claude"])
    assert exc_agent.value.code == 2

    with pytest.raises(ValueError, match="medium"):
        spawn_mod.spawn_track(
            type("Args", (), {"anchor": "B-204", "repo": str(tmp_path), "tier": "local", "thinking": "medium"})(),
            [],
        )


def test_tier_local_4slot_lease_saturation_release_ttl_force_and_rollback(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    db_path = tmp_path / "bus.db"
    monkeypatch.setenv("REX_BUS_DB", str(db_path))
    monkeypatch.setenv("REX_LOCAL_PROVIDER", "gpu-node")

    fail_spawn = False

    def fake_run_json(cmd: list[str], *, timeout: int = 12) -> Any:
        if cmd[1:3] == ["ls", "--json"]:
            return {"sessions": [{"session_id": "session:1", "label": "work"}]}
        if fail_spawn:
            raise RuntimeError("rex window new failed")
        return {"window_id": "window:w1", "block_ids": ["block:b1"]}

    monkeypatch.setattr(spawn_mod, "_run_json", fake_run_json)

    claimed = []
    for idx in range(1, 5):
        res = spawn_mod.spawn_track(
            type(
                "Args",
                (),
                {
                    "anchor": f"W-{idx}",
                    "repo": str(tmp_path),
                    "worktree": False,
                    "host": None,
                    "app": None,
                    "session": "session:1",
                    "focus": False,
                    "no_keep_open": False,
                    "tier": "local",
                    "thinking": "low",
                },
            )(),
            [],
        )
        claimed.append(res)
    assert [r["slot"] for r in claimed] == [f"gpu-node-slot-{i}" for i in range(1, 5)]
    assert len(bus_mod.list_claims(db_path=db_path)) == 4

    rc5 = spawn_mod.main(["--anchor", "W-5", "--repo", str(tmp_path), "--tier", "local"])
    assert rc5 == 1
    err5 = capsys.readouterr().err
    assert "All 4 local slots are claimed" in err5
    assert "gpu-node-slot-1=W-1" in err5
    assert "gpu-node-slot-4=W-4" in err5

    rc_force = spawn_mod.main(["--anchor", "W-force", "--repo", str(tmp_path), "--tier", "local", "--force"])
    assert rc_force == 0
    out_force = json.loads(capsys.readouterr().out)
    assert out_force["slot"] is None
    assert out_force["slot_forced"] is True
    assert len(bus_mod.list_claims(db_path=db_path)) == 4

    ok_rel, _ = bus_mod.release_resource("gpu-node-slot-2", owner="W-2", db_path=db_path)
    assert ok_rel is True
    rc_reuse = spawn_mod.main(["--anchor", "W-5", "--repo", str(tmp_path), "--tier", "local"])
    assert rc_reuse == 0
    assert json.loads(capsys.readouterr().out)["slot"] == "gpu-node-slot-2"

    bus_mod.release_resource("gpu-node-slot-3", owner="W-3", db_path=db_path)
    rc_dup = spawn_mod.main(["--anchor", "W-1", "--repo", str(tmp_path), "--tier", "local"])
    assert rc_dup == 0
    dup_out = json.loads(capsys.readouterr().out)
    assert dup_out["slot"] == "gpu-node-slot-3"
    assert dup_out["slot_owner"].startswith("W-1:")

    bus_mod.release_resource("gpu-node-slot-4", owner="W-4", db_path=db_path)
    fail_spawn = True
    rc_fail = spawn_mod.main(["--anchor", "W-fail", "--repo", str(tmp_path), "--tier", "local"])
    assert rc_fail == 1
    capsys.readouterr()
    active_resources = {c["resource"] for c in bus_mod.list_claims(db_path=db_path)}
    assert "gpu-node-slot-4" not in active_resources


def test_tier_local_help(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as exc_help:
        spawn_mod.main(["--help"])
    assert exc_help.value.code == 0
    help_text = capsys.readouterr().out
    assert "--tier {" in help_text
    for tier_name in ("local", "astra-fast", "astra", "opus", "neon"):
        assert tier_name in help_text
    assert "--handoff-file" in help_text
    assert "--thinking {low,high,xhigh}" in help_text
    assert "--slot-ttl" in help_text
