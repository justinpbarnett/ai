"""Tests for the Glass-Box Rex orchestration system."""

from __future__ import annotations

import base64
import importlib.machinery
import importlib.util
import json
import re
import shutil
import subprocess
import sys
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest

from rex_fixtures import snapshot_index

REX_DIR = Path(__file__).resolve().parents[1]
OSC_SCRIPT = REX_DIR / "rex-osc-status"
BUS_SCRIPT = REX_DIR / "rex-bus"
SPAWN_SCRIPT = REX_DIR / "rex-spawn-track"
PING_SCRIPT = REX_DIR / "rex-ping-chief"
BRIDGE_SCRIPT = REX_DIR / "rex-chief-bridge"
INIT_LUA = REX_DIR / "init.lua"
CHIEF_MD = REX_DIR.parent / "agents" / "chief" / "agent.md"


def _load_script(name: str, path: Path) -> ModuleType:
    loader = importlib.machinery.SourceFileLoader(name, str(path))
    spec = importlib.util.spec_from_loader(name, loader)
    assert spec is not None
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    loader.exec_module(mod)
    return mod


osc_mod = _load_script("rex_osc_status", OSC_SCRIPT)
bus_mod = _load_script("rex_bus", BUS_SCRIPT)
spawn_mod = _load_script("rex_spawn_track", SPAWN_SCRIPT)
ping_mod = _load_script("rex_ping_chief", PING_SCRIPT)
bridge_mod = _load_script("rex_chief_bridge", BRIDGE_SCRIPT)


def _decode_osc(seq: str) -> dict[str, str]:
    assert seq.startswith("\x1b]7501;")
    assert seq.endswith("\x1b\\")
    body = seq[len("\x1b]7501;") : -len("\x1b\\")]
    pairs = {}
    for pair in body.split(":"):
        k, v = pair.split("=", 1)
        pairs[k] = v
    return pairs


def test_osc7501_escaping_and_base64_utf8() -> None:
    seq = osc_mod.build_osc7501(
        state="blocked",
        kind="permission",
        progress=140,
        record_id="build/test run!",
        app="claude code",
        title="PROJ-123 — Auth\nFix",
        msg="Approve deploy\tnow\x07?",
    )
    fields = _decode_osc(seq)
    assert fields["state"] == "blocked"
    assert fields["kind"] == "permission"
    assert fields["progress"] == "100"
    assert fields["id"] == "build/test-run"
    assert fields["app"] == "claude-code"
    title_dec = base64.b64decode(fields["title"]).decode("utf-8")
    msg_dec = base64.b64decode(fields["msg"]).decode("utf-8")
    assert title_dec == "PROJ-123 — Auth Fix"
    assert msg_dec == "Approve deploy now?"
    assert not any(ord(ch) < 0x20 or ord(ch) == 0x7F for ch in title_dec + msg_dec)


def test_osc7501_clear_and_idle_shortcuts(capsys: pytest.CaptureFixture[str]) -> None:
    assert osc_mod.main(["--set-idle", "--app", "worker", "--stdout"]) == 0
    out_idle = capsys.readouterr().out
    assert _decode_osc(out_idle)["state"] == "idle"

    assert osc_mod.main(["--clear", "--id", "sub", "--stdout"]) == 0
    out_clear = capsys.readouterr().out
    fields = _decode_osc(out_clear)
    assert fields == {"state": "clear", "id": "sub"}


def test_osc7501_hook_stdin_modes() -> None:
    cases = [
        ({"hook_event_name": "PermissionRequest", "tool_name": "Bash", "cwd": "/tmp/my-repo"}, "blocked", "permission", "my-repo"),
        ({"hook_event_name": "Notification", "notification_type": "elicitation_dialog", "message": "Which port?"}, "blocked", "question", None),
        ({"hook_event_name": "Stop", "cwd": "/tmp/app"}, "done", None, "app"),
        ({"hook_event_name": "PostToolUseFailure", "tool_name": "Bash", "error": "boom"}, "error", None, None),
        ({"state": "working", "progress": 42, "app": "build", "msg": "Compiling"}, "working", None, None),
    ]
    for payload, want_state, want_kind, want_title in cases:
        proc = subprocess.run(
            [sys.executable, str(OSC_SCRIPT), "--hook-stdin", "--stdout"],
            input=json.dumps(payload),
            text=True,
            capture_output=True,
            check=True,
        )
        fields = _decode_osc(proc.stdout)
        assert fields["state"] == want_state
        assert fields.get("kind") == want_kind
        if want_title:
            assert base64.b64decode(fields["title"]).decode("utf-8") == want_title


def test_osc7501_nontty_noop_and_bad_hook_json() -> None:
    proc = subprocess.run(
        [sys.executable, str(OSC_SCRIPT), "--state", "working", "--tty", "/nonexistent/tty/dev"],
        text=True,
        capture_output=True,
        check=True,
    )
    assert proc.stdout == ""

    bad = subprocess.run(
        [sys.executable, str(OSC_SCRIPT), "--hook-stdin", "--stdout"],
        input="{not-json",
        text=True,
        capture_output=True,
        check=True,
    )
    assert bad.stdout == ""


def test_spawn_track_worktree_lifecycle(tmp_path: Path) -> None:
    repo = tmp_path / "demo-repo"
    repo.mkdir()
    subprocess.run(["git", "-C", str(repo), "init", "-q"], check=True)
    subprocess.run(["git", "-C", str(repo), "config", "user.email", "test@example.com"], check=True)
    subprocess.run(["git", "-C", str(repo), "config", "user.name", "Tester"], check=True)
    (repo / "README.md").write_text("hi\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(repo), "add", "README.md"], check=True)
    snapshot_index(repo)

    wt1 = spawn_mod._ensure_local_worktree(str(repo), "PROJ-123/fix auth", None)
    wt_path = Path(wt1)
    assert wt_path.is_dir()
    assert wt_path == repo.parent / "demo-repo.worktrees" / "PROJ-123-fix-auth"
    branch = subprocess.check_output(["git", "-C", wt1, "branch", "--show-current"], text=True).strip()
    assert branch == "track/PROJ-123-fix-auth"
    assert subprocess.check_output(["git", "-C", str(repo), "status", "--short"], text=True).strip() == ""
    assert spawn_mod._ensure_local_worktree(str(repo), "PROJ-123/fix auth", None) == wt1


def test_spawn_track_command_building(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    calls: list[list[str]] = []

    def fake_run_json(cmd: list[str], *, timeout: int = 12) -> Any:
        calls.append(cmd)
        if cmd[:3] == ["rex", "-S", "devbox"] and cmd[3:5] == ["ls", "--json"]:
            return {"sessions": [{"session_id": "session:s1", "label": "work"}]}
        return {"window_id": "window:w1", "block_ids": ["block:b1"], "revision": 1}

    monkeypatch.delenv("REX_TRUSTED_CWD", raising=False)
    monkeypatch.setattr(spawn_mod, "_run_json", fake_run_json)
    res = spawn_mod.spawn_track(
        type("Args", (), {
            "anchor": "PROJ-99",
            "repo": "~/code/app",
            "branch": "feat/99",
            "worktree": True,
            "host": "devbox",
            "app": None,
            "session": None,
            "focus": False,
            "no_keep_open": False,
        })(),
        ["pytest", "-q", "--tb=short"],
    )
    assert len(res.pop("run_id")) == 32
    assert res == {
        "anchor": "PROJ-99",
        "worktree": "~/code/app.worktrees/PROJ-99",
        "cwd": "~/code/app.worktrees/PROJ-99",
        "target_dir": "~/code/app.worktrees/PROJ-99",
        "window_id": "window:w1",
        "block_id": "block:b1",
        "host": "devbox",
    }
    spawn_cmd = calls[-1]
    assert spawn_cmd[:6] == ["rex", "-S", "devbox", "window", "new", "PROJ-99"]
    assert "--keep-open" in spawn_cmd
    assert "--focus=false" in spawn_cmd
    wrapper = spawn_cmd[-1]
    assert '"$HOME/"code/app' in wrapper
    assert "rex-osc-status" in wrapper
    assert "pytest -q --tb=short" in wrapper
    assert "--state done" in wrapper and "--state error" in wrapper
    assert base64.b64encode(b"PROJ-99").decode("ascii") in wrapper
    assert base64.b64encode(b"Completed (exit 0)").decode("ascii") in wrapper


def test_status_sorting_and_peek_formatting(monkeypatch: pytest.MonkeyPatch) -> None:
    fake_ls = {"sessions": [{"session_id": "session:1", "label": "main"}]}
    fake_inspect = {
        "windows": [
            {
                "window_id": "window:w1",
                "label": "work-tab",
                "focused_block_id": "block:b1",
                "layers": [{"blocks": [{"block_id": "block:b1", "label": "shell", "creator_name": "com.superlogical.terminal"}]}],
            },
            {
                "window_id": "window:w2",
                "label": "blocked-tab",
                "focused_block_id": "block:b2",
                "layers": [{"blocks": [{"block_id": "block:b2", "label": "shell", "creator_name": "com.superlogical.terminal"}]}],
            },
            {
                "window_id": "window:w3",
                "label": "err-tab",
                "focused_block_id": "block:b3",
                "layers": [{"blocks": [{"block_id": "block:b3", "label": "shell", "creator_name": "com.superlogical.terminal"}]}],
            },
        ]
    }
    status_map = {
        "block:b1": {"records": [{"state": "working", "app": "pytest", "updated_at": "2026-12-08T10:00:00Z"}]},
        "block:b2": {"records": [{"state": "blocked", "kind": "permission", "app": "claude", "msg": "Approve?", "updated_at": "2026-12-08T09:00:00Z"}]},
        "block:b3": {"records": []},
    }
    proc_map = {
        "block:b1": {"foreground": {"name": "pytest"}, "last_exit": None},
        "block:b2": {"foreground": {"name": "claude"}, "last_exit": None},
        "block:b3": {"foreground": None, "last_exit": {"exit_code": 2, "error": "exit status 2"}},
    }

    def fake_run_json(cmd: list[str], *, timeout: int = 12) -> Any:
        if "ls" in cmd:
            return fake_ls
        if "inspect" in cmd:
            return fake_inspect
        if "program_status" in cmd:
            return status_map[cmd[cmd.index("-b") + 1]]
        if "process" in cmd:
            return proc_map[cmd[cmd.index("-b") + 1]]
        return {}

    monkeypatch.setattr(spawn_mod, "_run_json", fake_run_json)
    monkeypatch.setattr(spawn_mod, "_run_text", lambda cmd, timeout=12: "line1\nline2\n")

    panes = spawn_mod.collect_status([None])
    assert [p["block_id"] for p in panes] == ["block:b2", "block:b3", "block:b1"]
    assert panes[0]["state"] == "blocked"
    assert panes[1]["state"] == "error"
    assert panes[1]["msg"] == "exit 2"

    peek = spawn_mod.peek_target("blocked-tab", host=None, lines=10)
    assert peek["block_id"] == "block:b2"
    assert peek["window"] == "blocked-tab"
    assert peek["tail"] == "line1\nline2"


def test_spawn_track_auto_close_flag(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    calls: list[list[str]] = []
    db_path = tmp_path / "bus.db"

    def fake_run_json(cmd: list[str], *, timeout: int = 12) -> Any:
        calls.append(cmd)
        if "ls" in cmd and "--json" in cmd:
            return {"sessions": [{"session_id": "session:s1", "label": "work"}]}
        return {"window_id": "window:w2", "block_ids": ["block:b2"], "revision": 1}

    monkeypatch.setenv("REX_BUS_DB", str(db_path))
    monkeypatch.setattr(spawn_mod, "_run_json", fake_run_json)
    res_local = spawn_mod.spawn_track(
        type("Args", (), {
            "anchor": "PROJ-100",
            "repo": "/tmp",
            "branch": None,
            "worktree": False,
            "host": None,
            "app": None,
            "session": "session:s1",
            "focus": False,
            "no_keep_open": False,
            "auto_close": True,
        })(),
        ["pytest", "-q"],
    )
    assert res_local["auto_close"] is True
    assert bus_mod.is_track_auto_close("block:b2", db_path=db_path) is True
    spawn_cmd = calls[-1]
    assert "--keep-open" in spawn_cmd
    assert "REX_AUTO_CLOSE=1" in spawn_cmd
    wrapper = spawn_cmd[-1]
    assert "export REX_AUTO_CLOSE=1" in wrapper
    assert "sleep 86400" not in wrapper

    # Remote --host with explicit --auto-close omits --keep-open and holds on failure
    res_remote = spawn_mod.spawn_track(
        type("Args", (), {
            "anchor": "PROJ-101",
            "repo": "/tmp",
            "branch": None,
            "worktree": False,
            "host": "devbox",
            "app": None,
            "session": "session:s1",
            "focus": False,
            "no_keep_open": False,
            "auto_close": True,
        })(),
        ["pytest", "-q"],
    )
    assert res_remote["auto_close"] is True
    remote_cmd = calls[-1]
    assert "--keep-open" not in remote_cmd
    assert "Failed (exit" in remote_cmd[-1]
    assert "read -r _" in remote_cmd[-1]


def test_cleanup_done_strict_safety_guards(monkeypatch: pytest.MonkeyPatch) -> None:
    windows = [
        ("window:chief", "chief", "block:chief", [{"state": "done"}], {"foreground": None, "last_exit": {"exit_code": 0}}),
        ("window:act_chief", "main", "block:act", [{"state": "done"}], {"foreground": None, "last_exit": {"exit_code": 0}}),
        ("window:caller", "other-done", "block:caller", [{"state": "done"}], {"foreground": None, "last_exit": {"exit_code": 0}}),
        ("window:work", "track-work", "block:work", [{"state": "working"}], {"foreground": {"name": "pytest"}, "last_exit": None}),
        ("window:blk", "track-blocked", "block:blk", [{"state": "blocked", "kind": "permission"}], {"foreground": {"name": "claude"}, "last_exit": None}),
        ("window:err", "track-err", "block:err", [{"state": "error"}], {"foreground": None, "last_exit": {"exit_code": 1}}),
        ("window:nostat", "track-empty", "block:nostat", [], {"foreground": None, "last_exit": None}),
        ("window:mixed", "track-mixed", "block:mixed", [{"state": "done"}, {"state": "working"}], {"foreground": None, "last_exit": None}),
        ("window:live", "active-agent", "block:live", [{"state": "done"}], {"foreground": {"name": "antigravity"}, "last_exit": None}),
        ("window:safe", "finished-track", "block:safe", [{"state": "done"}], {"foreground": None, "last_exit": {"exit_code": 0}}),
    ]
    inspect_payload = {
        "active_window_id": "window:act_chief",
        "windows": [
            {
                "window_id": wid,
                "label": label,
                "focused_block_id": bid,
                "layers": [{"blocks": [{"block_id": bid, "label": "shell", "creator_name": "com.superlogical.terminal"}]}],
            }
            for wid, label, bid, _, _ in windows
        ],
    }
    ps_map = {bid: {"records": recs} for _, _, bid, recs, _ in windows}
    proc_map = {bid: proc for _, _, bid, _, proc in windows}
    closed_cmds: list[list[str]] = []

    def fake_run_json(cmd: list[str], *, timeout: int = 12) -> Any:
        if cmd[1:3] == ["ls", "--json"]:
            return {"sessions": [{"session_id": "session:1", "label": "chief"}]}
        if "inspect" in cmd:
            return inspect_payload
        if "program_status" in cmd:
            return ps_map[cmd[cmd.index("-b") + 1]]
        if "process" in cmd:
            return proc_map[cmd[cmd.index("-b") + 1]]
        return {}

    def fake_run_text(cmd: list[str], *, timeout: int = 12) -> str:
        closed_cmds.append(cmd)
        return ""

    monkeypatch.setenv("REX_CHIEF_WINDOW", "chief")
    monkeypatch.setenv("REX_BLOCK", "block:caller")
    monkeypatch.setattr(spawn_mod, "_run_json", fake_run_json)
    monkeypatch.setattr(spawn_mod, "_run_text", fake_run_text)

    dry = spawn_mod.cleanup_done([None], dry_run=True)
    assert [c["window_id"] for c in dry["closed"]] == ["window:safe"]
    assert closed_cmds == []
    reasons = {s["window_id"]: s["reason"] for s in dry["skipped"]}
    assert reasons == {
        "window:chief": "chief",
        "window:act_chief": "chief",
        "window:caller": "caller_window",
        "window:work": "working",
        "window:blk": "blocked",
        "window:err": "error",
        "window:nostat": "no_status",
        "window:mixed": "working",
        "window:live": "live_process",
    }

    real = spawn_mod.cleanup_done([None], dry_run=False)
    assert [c["window_id"] for c in real["closed"]] == ["window:safe"]
    assert closed_cmds == [["rex", "window", "close", "-s", "session:1", "window:safe"]]


def test_steer_turn_boundary_guard_and_attribution(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    sent_cmds: list[list[str]] = []
    inspect_payload = {
        "windows": [
            {
                "window_id": f"window:{st}",
                "label": f"track-{st}",
                "focused_block_id": f"block:{st}",
                "layers": [{"blocks": [{"block_id": f"block:{st}", "label": "shell", "creator_name": "com.superlogical.terminal"}]}],
            }
            for st in ("working", "mixed", "blocked", "idle", "done", "error", "unset")
        ]
    }
    records_by_block = {
        "block:working": [{"state": "working"}],
        "block:mixed": [{"state": "done"}, {"state": "working"}],
        "block:blocked": [{"state": "blocked", "kind": "question"}],
        "block:idle": [{"state": "idle"}],
        "block:done": [{"state": "done"}],
        "block:error": [{"state": "error"}],
        "block:unset": [],
    }

    def fake_run_json(cmd: list[str], *, timeout: int = 12) -> Any:
        if cmd[1:3] == ["ls", "--json"]:
            return {"sessions": [{"session_id": "session:1", "label": "main"}]}
        if "inspect" in cmd:
            return inspect_payload
        if "program_status" in cmd:
            return {"records": records_by_block[cmd[cmd.index("-b") + 1]]}
        return {}

    def fake_run_text(cmd: list[str], *, timeout: int = 12) -> str:
        if "capture" in cmd:
            return "❯ "
        sent_cmds.append(cmd)
        return ""

    monkeypatch.setattr(spawn_mod, "_run_json", fake_run_json)
    monkeypatch.setattr(spawn_mod, "_run_text", fake_run_text)

    for target in ("track-working", "track-mixed"):
        rc = spawn_mod.main(["--steer", target, "switch to staging", "--json"])
        assert rc == 1
        out = json.loads(capsys.readouterr().out)
        assert out["steered"] is False
        assert out["reason"] == "target_working"
        assert sent_cmds == []

    rc_force = spawn_mod.main(["--steer", "track-working", "stop now", "--force", "--json"])
    assert rc_force == 0
    out_force = json.loads(capsys.readouterr().out)
    assert out_force["steered"] is True
    assert out_force["forced"] is True
    assert out_force["text"] == "[chief-steer] stop now"
    assert sent_cmds == [
        ["rex", "send", "-s", "session:1", "-b", "block:working", "[chief-steer] stop now"],
        ["rex", "send-key", "-s", "session:1", "-b", "block:working", "enter"],
    ]

    for st in ("blocked", "idle", "done", "error", "unset"):
        sent_cmds.clear()
        rc_ok = spawn_mod.main(["--steer", f"track-{st}", "proceed", "--from", "ops", "--no-enter", "--json"])
        assert rc_ok == 0
        out_ok = json.loads(capsys.readouterr().out)
        assert out_ok["steered"] is True
        assert out_ok["enter"] is False
        assert out_ok["text"] == "[ops-steer] proceed"
        assert sent_cmds == [["rex", "send", "-s", "session:1", "-b", f"block:{st}", "[ops-steer] proceed"]]

    with pytest.raises(ValueError):
        spawn_mod.steer_target("track-idle", "   ", host=None)


def test_default_agent_agyy_and_override(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    calls: list[list[str]] = []

    def fake_run_json(cmd: list[str], *, timeout: int = 12) -> Any:
        calls.append(cmd)
        return {"window_id": "window:w9", "block_ids": ["block:b9"], "revision": 1}

    monkeypatch.setenv("REX_BUS_DB", str(tmp_path / "bus.db"))
    monkeypatch.setattr(spawn_mod, "_run_json", fake_run_json)
    monkeypatch.delenv("REX_DEFAULT_AGENT", raising=False)

    base_args = {
        "anchor": "PROJ-200",
        "repo": "/tmp",
        "branch": None,
        "worktree": False,
        "host": None,
        "app": None,
        "agent": None,
        "session": "session:s1",
        "focus": False,
        "no_keep_open": False,
        "auto_close": False,
    }
    spawn_mod.spawn_track(type("Args", (), base_args)(), [])
    assert "agy --dangerously-skip-permissions" in calls[-1][-1]

    monkeypatch.setenv("REX_DEFAULT_AGENT", "claude --model opus")
    spawn_mod.spawn_track(type("Args", (), base_args)(), [])
    assert "claude --model opus" in calls[-1][-1]

    spawn_mod.spawn_track(type("Args", (), {**base_args, "agent": "shell"})(), [])
    assert "--" not in calls[-1]

    assert spawn_mod._resolve_command(["agyy", "-i", "fix bug"], agent=None) == [
        "agy", "--dangerously-skip-permissions", "-i", "fix bug",
    ]
    assert spawn_mod._resolve_command(["-i", "fix bug"], agent="agyy") == [
        "agy", "--dangerously-skip-permissions", "-i", "fix bug",
    ]


def test_spawn_track_trusted_cwd_and_interactive_directive(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    repo = tmp_path / "app-repo"
    trusted = tmp_path / "trusted-ws"
    repo.mkdir()
    trusted.mkdir()
    subprocess.run(["git", "-C", str(repo), "init", "-q"], check=True)
    subprocess.run(["git", "-C", str(repo), "config", "user.email", "test@example.com"], check=True)
    subprocess.run(["git", "-C", str(repo), "config", "user.name", "Tester"], check=True)
    (repo / "README.md").write_text("hi\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(repo), "add", "README.md"], check=True)
    snapshot_index(repo)

    calls: list[list[str]] = []
    monkeypatch.setenv("REX_BUS_DB", str(tmp_path / "bus.db"))
    monkeypatch.setattr(spawn_mod, "_run_json", lambda cmd, timeout=12: calls.append(cmd) or {"window_id": "window:w7", "block_ids": ["block:b7"]})
    monkeypatch.setenv("REX_TRUSTED_CWD", str(trusted))
    monkeypatch.delenv("REX_DEFAULT_AGENT", raising=False)

    # 1. $REX_TRUSTED_CWD differs from created worktree -> -c trusted, REX_TRACK_DIR/BRANCH exported, agyy -i prepended
    res = spawn_mod.spawn_track(
        type("Args", (), {
            "anchor": "PROJ-300",
            "repo": str(repo),
            "cwd": None,
            "branch": "feat/300",
            "worktree": True,
            "host": None,
            "app": None,
            "agent": None,
            "session": "session:s1",
            "focus": False,
            "no_keep_open": False,
            "auto_close": False,
            "notify_chief": False,
        })(),
        ["agyy", "-i", "Fix failing tests"],
    )
    expected_wt = str(repo.parent / "app-repo.worktrees" / "PROJ-300")
    assert res["cwd"] == str(trusted)
    assert res["target_dir"] == expected_wt
    assert res["worktree"] == expected_wt
    spawn_cmd = calls[-1]
    assert spawn_cmd[spawn_cmd.index("-c") + 1] == str(trusted)
    assert f"REX_TRACK_DIR={expected_wt}" in spawn_cmd
    assert "REX_TRACK_BRANCH=feat/300" in spawn_cmd
    wrapper = spawn_cmd[-1]
    assert f"export REX_TRACK_DIR={expected_wt}" in wrapper
    assert "export REX_TRACK_BRANCH=feat/300" in wrapper
    assert f"Target working directory for all repo edits/commands: {expected_wt} (branch feat/300)." in wrapper
    assert f"Your starting cwd is {trusted} for shared KB context." in wrapper
    assert "Fix failing tests" in wrapper

    # 2. Explicit --cwd overrides $REX_TRUSTED_CWD
    explicit = tmp_path / "custom-trusted"
    explicit.mkdir()
    res2 = spawn_mod.spawn_track(
        type("Args", (), {
            "anchor": "PROJ-301",
            "repo": str(repo),
            "cwd": str(explicit),
            "branch": None,
            "worktree": False,
            "host": None,
            "app": None,
            "agent": "shell",
            "session": "session:s1",
            "focus": False,
            "no_keep_open": False,
            "auto_close": False,
            "notify_chief": False,
        })(),
        [],
    )
    assert res2["cwd"] == str(explicit)
    assert res2["target_dir"] == str(repo)
    assert calls[-1][calls[-1].index("-c") + 1] == str(explicit)

    # 3. Non-agent command with -i (e.g. git rebase -i) is NEVER rewritten
    assert spawn_mod._rewrite_interactive_prompt(
        ["git", "rebase", "-i", "HEAD~2"], target_dir=expected_wt, spawn_cwd=str(trusted), branch="feat/300"
    ) == ["git", "rebase", "-i", "HEAD~2"]


def _status_ev(sid: str, bid: str, state: str, *, app: str = "agyy", msg: str = "") -> str:
    return json.dumps({
        "type": "session_event",
        "payload": {
            "session_id": sid,
            "event": {
                "type": "block_event",
                "payload": {
                    "block_id": bid,
                    "creator_name": "com.superlogical.terminal",
                    "name": "program_status_changed",
                    "payload": {
                        "id": "",
                        "record": {"state": state, "app": app, "effective_app": app, "msg": msg, "updated_at": "2026-12-08T09:00:00Z"},
                        "reason": "report",
                    },
                },
            },
        },
    })


def _exit_ev(sid: str, bid: str, exit_code: int, error: str = "") -> str:
    payload: dict[str, Any] = {"exit_code": exit_code}
    if error:
        payload["error"] = error
    return json.dumps({
        "type": "session_event",
        "payload": {
            "session_id": sid,
            "event": {
                "type": "block_event",
                "payload": {
                    "block_id": bid,
                    "creator_name": "com.superlogical.terminal",
                    "name": "child_exited",
                    "payload": payload,
                },
            },
        },
    })


_EMPTY_AGY_PROMPT = [
    "────────────────────────────────────────────────────",
    ">",
    "────────────────────────────────────────────────────",
    "? for shortcuts                                      auto · chief",
]


class _FakeRexClient:
    def __init__(
        self,
        states: dict[str, str],
        msgs: dict[str, str] | None = None,
        *,
        active_wids: set[str] | None = None,
        focused_bids: set[str] | None = None,
        tails: dict[str, list[str]] | None = None,
        prompts: dict[str, list[str] | None] | None = None,
    ) -> None:
        self.states = dict(states)
        self.msgs = dict(msgs or {})
        bus_mod.init_db()
        for bid in {"block:w1", "block:w2"}.intersection(states):
            bus_mod.set_track_meta(bid)
        self.active_wids = set(active_wids or {"window:c"})
        self.focused_bids = set(focused_bids or {"block:chief"})
        self.tails = dict(tails or {})
        self.prompts: dict[str, list[str] | None] = dict(prompts or {})
        self.deliveries: list[tuple[str, str, str]] = []
        self.defer_notices: list[tuple[str, str]] = []

    def fetch_topology(self) -> dict[str, Any]:
        return {
            "block:chief": bridge_mod.BlockMeta("session:1", "work", "window:c", "chief", "block:chief"),
            "block:chief2": bridge_mod.BlockMeta("session:1", "work", "window:c", "chief", "block:chief2"),
            "block:w1": bridge_mod.BlockMeta("session:1", "work", "window:w1", "PROJ-1", "block:w1"),
            "block:w2": bridge_mod.BlockMeta("session:1", "work", "window:w2", "PROJ-2", "block:w2"),
        }

    def fetch_focus(self) -> tuple[set[str], set[str]]:
        return (set(self.active_wids), set(self.focused_bids))

    def get_program_record(self, session_id: str, block_id: str) -> tuple[str, str]:
        return (self.states.get(block_id, "unset"), self.msgs.get(block_id, ""))

    def get_program_state(self, session_id: str, block_id: str) -> str:
        return self.states.get(block_id, "unset")

    def capture_tail(self, session_id: str, block_id: str, lines: int = 8) -> list[str]:
        return list(self.tails.get(block_id, []))[-lines:]

    def capture_prompt_lines(self, session_id: str, block_id: str, lines: int = 15) -> list[str] | None:
        if block_id in self.prompts:
            val = self.prompts[block_id]
            return None if val is None else list(val)[-lines:]
        return list(_EMPTY_AGY_PROMPT)

    def deliver(self, session_id: str, block_id: str, text: str) -> None:
        self.deliveries.append((session_id, block_id, text))

    def notify_deferred(self, title: str, message: str) -> None:
        self.defer_notices.append((title, message))


def test_mode_b_silent_inbox_and_drain(tmp_path: Path) -> None:
    now = [100.0]
    inbox = tmp_path / "inbox.jsonl"
    client = _FakeRexClient({"block:chief": "idle", "block:w1": "working", "block:w2": "done"}, msgs={"block:w2": "Old"})
    eng = bridge_mod.BridgeEngine(chief_target="chief", client=client, inbox_path=inbox, clock=lambda: now[0])
    eng.refresh_topology(seed_states=True)

    # Routine working -> done goes ONLY to silent inbox, zero deliveries to Chief
    eng.handle_ndjson_line(_status_ev("session:1", "block:w1", "done", msg="Build green"))
    assert client.deliveries == []
    assert eng.inbox_logged_count == 1

    # Flicker done->working->done with identical msg within 600s does not even clutter inbox
    now[0] += 90.0
    eng.handle_ndjson_line(_status_ev("session:1", "block:w1", "working"))
    eng.handle_ndjson_line(_status_ev("session:1", "block:w1", "done", msg="  Build  green "))
    assert eng.inbox_logged_count == 1

    # Genuinely new completion adds unread entry
    now[0] += 5.0
    eng.handle_ndjson_line(_status_ev("session:1", "block:w1", "working"))
    eng.handle_ndjson_line(_status_ev("session:1", "block:w1", "done", msg="Lint clean"))
    assert client.deliveries == []
    assert eng.inbox_logged_count == 2

    unread = bridge_mod.read_inbox(inbox, unread_only=True, mark_read=True)
    assert [u["msg"] for u in unread] == ["Build green", "Lint clean"]
    assert bridge_mod.read_inbox(inbox, unread_only=True, mark_read=False) == []
    all_items = bridge_mod.read_inbox(inbox, unread_only=False, mark_read=False)
    assert len(all_items) == 2 and all(item["read"] is True for item in all_items)


def test_mode_b_focused_tab_suppression_and_10s_escalation(tmp_path: Path) -> None:
    now = [100.0]
    inbox = tmp_path / "inbox.jsonl"
    client = _FakeRexClient(
        {"block:chief": "idle", "block:w1": "working", "block:w2": "working"},
        active_wids={"window:w1"},
        focused_bids={"block:w1"},
        tails={"block:w2": ["running step 1", "Permission prompt: Allow Bash? (y/n)"]},
    )
    eng = bridge_mod.BridgeEngine(
        chief_target="chief", client=client, inbox_path=inbox, escalate_delay=10.0, clock=lambda: now[0]
    )
    eng.refresh_topology(seed_states=True)

    # Focused tab w1 blocked -> suppressed immediately (no timer armed)
    eng.handle_ndjson_line(_status_ev("session:1", "block:w1", "blocked", msg="Approve?"))
    assert eng.escalations == {}
    now[0] += 15.0
    eng.maybe_flush()
    assert client.deliveries == []

    # Unfocused w2 blocked, then user focuses w2 at +5s -> timer cancels cleanly
    client.states["block:w2"] = "blocked"
    eng.handle_ndjson_line(_status_ev("session:1", "block:w2", "blocked", msg="Allow Bash?"))
    assert "block:w2" in eng.escalations
    now[0] += 5.0
    client.active_wids = {"window:w2"}
    client.focused_bids = {"block:w2"}
    eng.handle_ndjson_line(json.dumps({"type": "session_event", "payload": {"session_id": "session:1", "event": {"type": "active_window_changed", "payload": {"window_id": "window:w2"}}}}))
    assert "block:w2" not in eng.escalations
    now[0] += 10.0
    eng.maybe_flush()
    assert client.deliveries == []

    # Unfocused w2 blocked, then recovers to working before 10s -> cancelled cleanly
    client.active_wids = {"window:c"}
    client.focused_bids = {"block:chief"}
    eng._refresh_focus()
    client.states["block:w2"] = "working"
    eng.handle_ndjson_line(_status_ev("session:1", "block:w2", "working"))
    now[0] += 1.0
    client.states["block:w2"] = "blocked"
    eng.handle_ndjson_line(_status_ev("session:1", "block:w2", "blocked", msg="Allow Bash?"))
    assert "block:w2" in eng.escalations
    now[0] += 4.0
    client.states["block:w2"] = "working"
    eng.handle_ndjson_line(_status_ev("session:1", "block:w2", "working"))
    assert "block:w2" not in eng.escalations

    # Unfocused w2 stuck blocked >= 10s -> stores tail in bus.db and injects ONLY 1-line doorbell!
    now[0] += 20.0
    client.states["block:w2"] = "blocked"
    client.msgs["block:w2"] = "Allow Bash?"
    eng.handle_ndjson_line(_status_ev("session:1", "block:w2", "blocked", msg="Allow Bash?"))
    now[0] += 9.5
    eng.maybe_flush()
    assert client.deliveries == []
    now[0] += 1.0
    eng.maybe_flush()
    assert client.deliveries == []  # 1st clean prompt capture starts 1.5s typing-idle settle
    now[0] += 1.6
    eng.maybe_flush()
    assert len(client.deliveries) == 1
    alert = client.deliveries[0][2]
    assert alert == "[rex-bus #1 PROJ-2:blocked] Allow Bash? (run: rex-bus read 1)"
    assert "\n" not in alert
    assert "Permission prompt: Allow Bash? (y/n)" not in alert
    stored = bus_mod.read_message(1, db_path=eng.bus_db_path)
    assert stored is not None
    assert stored["from_agent"] == "PROJ-2"
    assert stored["state"] == "blocked"
    assert "Permission prompt: Allow Bash? (y/n)" in stored["body"]


def test_mode_b_ping_chief_and_busy_spool(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    sent: list[list[str]] = []
    monkeypatch.setattr(ping_mod, "_resolve_chief", lambda _t: ("session:1", "block:chief"))
    monkeypatch.setattr(ping_mod, "_rex_run", lambda args, timeout=10: sent.append(args))
    monkeypatch.setattr(ping_mod.time, "sleep", lambda _s: None)

    # Chief idle + clean empty prompt -> writes to bus.db and delivers 1-line doorbell directly
    monkeypatch.setattr(ping_mod, "_chief_state", lambda _s, _b: "idle")
    monkeypatch.setattr(ping_mod, "_capture_prompt_lines", lambda _s, _b, lines=15: list(_EMPTY_AGY_PROMPT))
    spool = tmp_path / "ping.jsonl"
    res_ok = ping_mod.send_or_queue_ping("Deploy passed\nready", sender="PROJ-7", queue_path=spool, osc_tty="/nonexistent/tty")
    assert res_ok["status"] == "delivered"
    assert res_ok["bus_id"] == 1
    assert res_ok["text"] == "[rex-bus #1 PROJ-7:info] Deploy passed ready (run: rex-bus read 1)"
    assert sent == [
        ["send", "-s", "session:1", "-b", "block:chief", "[rex-bus #1 PROJ-7:info] Deploy passed ready (run: rex-bus read 1)"],
        ["send-key", "-s", "session:1", "-b", "block:chief", "enter"],
    ]
    saved_ok = bus_mod.read_message(1, db_path=tmp_path / "bus.db")
    assert saved_ok is not None
    assert saved_ok["body"] == "Deploy passed\nready"

    # Chief's main turn is active. The bridge reuses bus#2 once the prompt settles.
    sent.clear()
    monkeypatch.setattr(ping_mod, "_chief_state", lambda _s, _b: "working")
    busy_prompt = [*_EMPTY_AGY_PROMPT[:-1], "esc to cancel"]
    monkeypatch.setattr(ping_mod, "_capture_prompt_lines", lambda *_: busy_prompt)
    res_q = ping_mod.send_or_queue_ping("DB migrated", sender="PROJ-8", state="done", queue_path=spool, osc_tty="/nonexistent/tty")
    assert res_q["status"] == "queued"
    assert res_q["bus_id"] == 2
    assert sent == []

    now = [300.0]
    client = _FakeRexClient({"block:chief": "working"}, prompts={"block:chief": busy_prompt})
    eng = bridge_mod.BridgeEngine(
        chief_target="chief",
        client=client,
        inbox_path=tmp_path / "inbox.jsonl",
        ping_queue_path=spool,
        bus_db_path=tmp_path / "bus.db",
        clock=lambda: now[0],
    )
    eng.refresh_topology(seed_states=True)
    eng.maybe_flush()
    assert client.deliveries == []  # main turn still active

    client.prompts.clear()
    client.states["block:chief"] = "done"
    eng.handle_ndjson_line(_status_ev("session:1", "block:chief", "done"))
    now[0] += 2.0
    eng.maybe_flush()
    now[0] += 1.6
    eng.maybe_flush()
    assert len(client.deliveries) == 1
    assert client.deliveries[0][2] == "[rex-bus #2 PROJ-8:done] DB migrated (run: rex-bus read 2)"
    assert spool.read_text(encoding="utf-8") == ""
    assert bus_mod.get_stats(db_path=tmp_path / "bus.db")["total"] == 2

    # Verify rex-spawn-track --notify-chief wires REX_NOTIFY_CHIEF=1 + rex-ping-chief in wrapper
    monkeypatch.setenv("REX_BUS_DB", str(tmp_path / "bus.db"))
    calls: list[list[str]] = []
    monkeypatch.setattr(spawn_mod, "_run_json", lambda cmd, timeout=12: calls.append(cmd) or {"window_id": "w1", "block_ids": ["b1"]})
    spawn_mod.spawn_track(
        type("Args", (), {
            "anchor": "PROJ-9", "repo": "/tmp", "branch": None, "worktree": False,
            "host": None, "app": None, "agent": None, "session": "s1",
            "focus": False, "no_keep_open": False, "auto_close": False, "notify_chief": True,
        })(),
        ["pytest", "-q"],
    )
    assert "REX_NOTIFY_CHIEF=1" in calls[-1]
    assert "export REX_NOTIFY_CHIEF=1" in calls[-1][-1]
    assert "rex-ping-chief --from PROJ-9" in calls[-1][-1]


def test_mode_b_self_loop_child_exit_and_alert_busy_batch(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    now = [100.0]
    inbox = tmp_path / "rex" / "chief_inbox.jsonl"
    client = _FakeRexClient(
        {"block:chief": "working", "block:chief2": "idle", "block:w1": "working", "block:w2": "idle"},
        tails={"block:w1": ["AssertionError: expected 1"], "block:w2": ["Password required"]},
    )
    eng = bridge_mod.BridgeEngine(
        chief_target="chief", client=client, inbox_path=inbox, escalate_delay=10.0, clock=lambda: now[0]
    )
    eng.refresh_topology(seed_states=True)

    # Chief & sibling chief-window pane never escalate
    eng.handle_ndjson_line(_status_ev("session:1", "block:chief", "error", msg="self"))
    eng.handle_ndjson_line(_status_ev("session:1", "block:chief2", "blocked", msg="self2"))
    assert eng.escalations == {}

    # Non-OSC child_exited non-zero + unfocused blocked while Chief working -> buffered after 10s, flushed on settle
    client.states["block:w1"] = "unset"
    client.states["block:w2"] = "blocked"
    eng.handle_ndjson_line(_exit_ev("session:1", "block:w1", 2, "exit status 2"))
    eng.handle_ndjson_line(_status_ev("session:1", "block:w2", "blocked", msg="Auth needed"))
    assert len(eng.escalations) == 2

    now[0] += 11.0
    eng.maybe_flush()
    assert client.deliveries == []  # Chief is still working
    assert len(eng.pending_alerts) == 2

    client.states["block:chief"] = "done"
    eng.handle_ndjson_line(_status_ev("session:1", "block:chief", "done"))
    now[0] += 2.0
    eng.maybe_flush()
    now[0] += 1.6
    eng.maybe_flush()
    assert len(client.deliveries) == 1
    batch = client.deliveries[0][2]
    assert "[rex-bus #1 PROJ-1:error] exit status 2 (run: rex-bus read 1)" in batch
    assert "[rex-bus #2 PROJ-2:blocked] Auth needed (run: rex-bus read 2)" in batch
    assert "AssertionError: expected 1" not in batch
    assert "Password required" not in batch
    assert "AssertionError: expected 1" in (bus_mod.read_message(1, db_path=eng.bus_db_path) or {})["body"]
    assert "Password required" in (bus_mod.read_message(2, db_path=eng.bus_db_path) or {})["body"]

    # CLI inbox subcommand smoke check
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path))
    eng._record_silent_inbox(bridge_mod.WakeupEvent("session:1", "work", "PROJ-1", "block:w1", "working", "done", "pytest", "ok", ""))
    assert bridge_mod.main(["inbox", "--unread", "--mark-read", "--json"]) == 0
    rows = json.loads(capsys.readouterr().out)
    assert len(rows) == 1 and rows[0]["msg"] == "ok"
    assert bridge_mod.main(["inbox", "--unread", "--json"]) == 0
    assert json.loads(capsys.readouterr().out) == []


def test_bridge_backoff_and_launchd_no_personal_paths(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    assert [bridge_mod.compute_backoff(i) for i in range(6)] == [1.0, 2.0, 4.0, 8.0, 16.0, 30.0]
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    assert bridge_mod.cmd_install_launchd(chief_target="chief", load=False) == 0
    plist = tmp_path / "Library" / "LaunchAgents" / f"{bridge_mod.LAUNCHD_LABEL}.plist"
    assert plist.is_file()


def test_init_lua_syntax_and_definitions() -> None:
    text = INIT_LUA.read_text(encoding="utf-8")
    for required in (
        'name        = "sessionizer"',
        'name = "glassbox_jump_next_blocked"',
        'name = "glassbox_pop_to_chief"',
        'name = "glassbox_list_attention"',
        'name = "glassbox_spawn_track"',
        'name = "glassbox_cleanup_done"',
        'name = "glassbox_agy_rewind"',
        'rex.on("terminal.program_status_changed"',
        "attention.jsonl",
        'rex.bind("ctrl+cmd+b"',
        'rex.bind("ctrl+cmd+c"',
        'rex.bind("ctrl+cmd+a"',
        'rex.bind("ctrl+cmd+t"',
        'rex.bind("ctrl+cmd+x"',
        'rex.bind("ctrl+cmd+z"',
        'rex.bind("ctrl+cmd+backspace"',
    ):
        assert required in text
    assert "osascript" not in text

    if shutil.which("luac"):
        subprocess.run(["luac", "-p", str(INIT_LUA)], check=True)
    if shutil.which("rex"):
        proc = subprocess.run(["rex", "config", "check", str(INIT_LUA)], text=True, capture_output=True, check=True)
        assert "warning:" not in proc.stderr.lower()
        assert "warning:" not in proc.stdout.lower()


def test_init_lua_agy_rewind_guard(tmp_path: Path) -> None:
    lua_bin = shutil.which("lua") or shutil.which("luajit")
    assert lua_bin is not None
    harness = tmp_path / "test_rewind.lua"
    harness.write_text(
        f"""
local actions = {{}}
local bindings = {{}}
local writes = {{}}
local mock_proc, mock_ps = {{}}, {{}}

rex = {{
  bind = function(chord, act) bindings[chord] = act end,
  action = function(spec) actions[spec.name] = spec end,
  exec = function(cmd) table.insert(writes, "EXEC:" .. table.concat(cmd, " ")); return {{ code = 0, stdout = "" }} end,
  call = function(name, params)
    if name == "block.method" then
      if params.method == "process" then return mock_proc end
      if params.method == "program_status" then return mock_ps end
      if params.method == "write" then table.insert(writes, params.args.data); return {{}} end
    end
    return {{}}
  end,
  client = {{ queue = function() end }},
}}

dofile({json.dumps(str(INIT_LUA))})
assert(bindings["ctrl+cmd+z"] == "glassbox_agy_rewind")
assert(bindings["ctrl+cmd+backspace"] == "glassbox_agy_rewind")
local run = assert(actions["glassbox_agy_rewind"]).run
local ctx = {{ session_id = "s1", block_id = "b1" }}

-- Missing ctx/block -> safe no-op
local r0 = run({{ session_id = "s1" }})
assert(r0.sent == false and r0.reason == "no_focused_block" and #writes == 0)

-- Non-agy processes must no-op even if program_status still says antigravity
for _, case in ipairs({{
  {{ fg = {{ name = "vim" }}, ps = {{ records = {{ {{ app = "antigravity", state = "done" }} }} }} }},
  {{ fg = {{ name = "bash" }}, ps = {{ records = {{ {{ app = "antigravity", state = "working", owner = {{ name = "bash" }} }} }} }} }},
  {{ fg = {{ name = "claude" }}, ps = {{ records = {{ {{ app = "claude", state = "idle" }} }} }} }},
  {{ fg = {{ name = "legacy" }}, ps = {{ records = {{}} }} }},
  {{ fg = nil, ps = {{ records = {{ {{ app = "antigravity", state = "done" }} }} }} }},
}}) do
  writes = {{}}
  mock_proc = case.fg and {{ foreground = case.fg }} or {{}}
  mock_ps = case.ps
  local res = run(ctx)
  assert(res.sent == false, "expected no-op for " .. ((case.fg and case.fg.name) or "stale_done"))
  assert(#writes == 0, "unexpected write on non-agy foreground")
end

-- Real agy / antigravity variants must send /rewind + sleep + CR
for _, case in ipairs({{
  {{ fg = {{ name = "antigravity", argv0 = "/usr/local/bin/antigravity" }}, ps = {{ records = {{ {{ app = "antigravity", state = "done" }} }} }} }},
  {{ fg = {{ name = "AGY" }}, ps = {{ records = {{}} }} }},
  {{ fg = nil, ps = {{ records = {{ {{ app = "antigravity", state = "done", owner = {{ name = "antigravity" }} }} }} }} }},
}}) do
  writes = {{}}
  mock_proc = case.fg and {{ foreground = case.fg }} or {{}}
  mock_ps = case.ps
  local res = run(ctx)
  assert(res.sent == true, "expected rewind send for agy/antigravity")
  assert(writes[1] == "/rewind" and writes[2] == "EXEC:sleep 0.1" and writes[3] == "\\r")
end
print("OK")
""",
        encoding="utf-8",
    )
    proc = subprocess.run([lua_bin, str(harness)], text=True, capture_output=True, check=True)
    assert proc.stdout.strip() == "OK"


def test_init_lua_list_attention_formatting(tmp_path: Path) -> None:
    lua_bin = shutil.which("lua") or shutil.which("luajit")
    assert lua_bin is not None
    harness = tmp_path / "test_attention.lua"
    harness.write_text(
        f"""
local actions = {{}}
local picked_opts = nil
local focused = {{}}
local sessions = {{}}
local views = {{}}
local block_meta = {{}}
local format_calls = 0

rex = {{
  bind = function() end,
  action = function(spec) actions[spec.name] = spec end,
  exec = function() return {{ code = 0, stdout = "" }} end,
  ui = {{
    pick = function(opts)
      picked_opts = opts
      return opts.items[1] and opts.items[1].id or nil
    end,
  }},
  client = {{ queue = function() end }},
  call = function(name, params)
    if name == "session.list" then return {{ sessions = sessions }} end
    if name == "session.view" then return views[params.session_id] end
    if name == "session.focus_block" then focused = params; return {{}} end
    if name == "block.method" then
      local m = block_meta[params.block_id] or {{}}
      if params.method == "program_status" then return m.ps or {{ records = {{}} }} end
      if params.method == "title" then return {{ title = m.title or "" }} end
      if params.method == "pwd" then return {{ pwd = m.pwd or "" }} end
      if params.method == "process" then return m.proc or {{}} end
      if params.method == "format" then
        format_calls = format_calls + 1
        return m.format or {{ content = "" }}
      end
      if params.method == "blob_read" then return m.blob or {{ data = "" }} end
    end
    return {{}}
  end,
}}

dofile({json.dumps(str(INIT_LUA))})
local act = assert(actions["glassbox_list_attention"])

-- Single-session fixture: generic labels suppressed, priority 1->2->3->4 verified
sessions = {{ {{ session_id = "s1", label = "super-long-workspace-session" }} }}
views["s1"] = {{
  windows = {{
    {{
      window_id = "w1", label = "feat-auth",
      layers = {{ {{ blocks = {{ {{ block_id = "b1", label = "shell", creator_name = "com.superlogical.terminal" }} }} }} }},
    }},
    {{
      window_id = "w2", label = "api-fix",
      layers = {{ {{ blocks = {{ {{ block_id = "b2", label = "shell", creator_name = "com.superlogical.terminal" }} }} }} }},
    }},
    {{
      window_id = "w3", label = "pr-7",
      layers = {{ {{ blocks = {{ {{ block_id = "b3", label = "shell", creator_name = "com.superlogical.terminal" }} }} }} }},
    }},
    {{
      window_id = "w4", label = "wt-track",
      layers = {{ {{ blocks = {{ {{ block_id = "b4", label = "shell", creator_name = "com.superlogical.terminal" }} }} }} }},
    }},
    {{
      window_id = "w5", label = "term-tail",
      layers = {{ {{ blocks = {{
        {{ block_id = "b5", label = "shell", creator_name = "com.superlogical.terminal" }},
        {{ block_id = "b6", label = "logs", creator_name = "com.superlogical.terminal" }},
      }} }} }},
    }},
  }},
}}

block_meta["b1"] = {{
  ps = {{ records = {{ {{ state = "blocked", kind = "permission", app = "antigravity", msg = "antigravity: shell", updated_at = "2026-12-08T10:00:00Z" }} }} }},
  proc = {{ home = "/var/dev/u", foreground = {{ name = "antigravity", cwd = "/var/dev/u/dev/acme/Repo.worktrees/feat-auth" }} }},
}}
block_meta["b2"] = {{
  ps = {{ records = {{ {{ state = "error", app = "claude-code", msg = "working", title = "Fixing OAuth callback", updated_at = "2026-12-08T10:01:00Z" }} }} }},
}}
block_meta["b3"] = {{
  ps = {{ records = {{ {{ state = "done", app = "antigravity", msg = "**[acme/app#7](https://example.com/7)** (`sha1`) cuts spend by ~70% across multi-turn evaluations in prod", updated_at = "2026-12-08T10:02:00Z" }} }} }},
}}
block_meta["b4"] = {{
  ps = {{ records = {{ {{ state = "working", app = "antigravity", msg = "shell", updated_at = "2026-12-08T10:03:00Z" }} }} }},
  title = "wt-track",
  proc = {{ home = "/var/dev/u", foreground = {{ name = "bash", cwd = "/var/dev/u/dev/acme/platform" }} }},
}}
block_meta["b5"] = {{
  ps = {{ records = {{ {{ state = "working", app = "antigravity", msg = "antigravity", updated_at = "2026-12-08T10:04:00Z" }} }} }},
  format = {{ id = 9, total = 9000, content = "OLD TOP LINE" }},
  blob = {{ data = "Running pytest -q on PR #9\\n──────\\n? for shortcuts\\n" }},
}}
block_meta["b6"] = {{
  ps = {{ records = {{ {{ state = "idle", app = "", msg = "", updated_at = "" }} }} }},
  pwd = "file:///var/dev/u/dev/acme/app",
  proc = {{ home = "/var/dev/u" }},
}}

local res = act.run({{}}, {{ dry_run = true }})
assert(res.count == 6)
assert(format_calls == 1, "format fallback should only run when msg/title/cwd are all empty")

local by_title = {{}}
for _, it in ipairs(res.items) do
  by_title[it.title] = it
  assert(not it.title:find("super%-long%-workspace%-session", 1, false), "single session must be omitted: " .. it.title)
  assert(not it.subtitle:find("antigravity: shell", 1, true), "generic subtitle leaked: " .. it.subtitle)
end

-- 1. Blocked with generic msg falls through to kind + smart worktree pwd
assert(by_title["[BLOCKED] feat-auth"])
assert(by_title["[BLOCKED] feat-auth"].subtitle == "permission · Repo.worktrees/feat-auth")
assert(by_title["[BLOCKED] feat-auth"].detail == "permission")

-- 2. Error with generic msg falls back to non-generic OSC status title
assert(by_title["[ERROR] api-fix"])
assert(by_title["[ERROR] api-fix"].subtitle == "Fixing OAuth callback")

-- 3. Done strips markdown link/backticks & truncates cleanly on UTF-8 boundary
assert(by_title["[DONE] pr-7"])
assert(by_title["[DONE] pr-7"].subtitle:find("^acme/app#7 %(sha1%) cuts spend"))
assert(by_title["[DONE] pr-7"].subtitle:sub(-3) == "…")

-- 4. Working skips title equal to tab name and shows short org/repo cwd
assert(by_title["[WORK] wt-track"])
assert(by_title["[WORK] wt-track"].subtitle == "acme/platform")

-- 5. Multi-pane window suppresses generic 'shell' pane label but keeps named 'logs' pane
assert(by_title["[WORK] term-tail"])
assert(by_title["[WORK] term-tail"].subtitle == "Running pytest -q on PR #9")
assert(by_title["[IDLE] term-tail · logs"])
assert(by_title["[IDLE] term-tail · logs"].subtitle == "acme/app")

-- 6. Multi-session appends session label ONLY at the end & rex.ui.pick selects top item
sessions = {{ {{ session_id = "s1", label = "alpha" }}, {{ session_id = "s2", label = "beta" }} }}
views["s2"] = {{
  windows = {{ {{ window_id = "w9", label = "deploy", layers = {{ {{ blocks = {{ {{ block_id = "b9", label = "shell", creator_name = "com.superlogical.terminal" }} }} }} }} }} }},
}}
block_meta["b9"] = {{ ps = {{ records = {{ {{ state = "done", msg = "Deploy green", updated_at = "2026-12-08T10:05:00Z" }} }} }} }}
act.run({{}})
assert(picked_opts and picked_opts.items[1].title == "[BLOCKED] feat-auth (alpha)")
local found_beta = false
for _, it in ipairs(picked_opts.items) do
  if it.title == "[DONE] deploy (beta)" then found_beta = true end
end
assert(found_beta)
assert(focused.block_id == "b1")
print("OK")
""",
        encoding="utf-8",
    )
    proc = subprocess.run([lua_bin, str(harness)], text=True, capture_output=True, check=True)
    assert proc.stdout.strip() == "OK"


def test_opsec_hygiene_in_public_files() -> None:
    forbidden = (
        "pa" + "ssion",
        "rock" + " rms",
        "rock" + "rms",
        "hel" + "ix",
        "rav" + "en",
        "pl" + "e",
        "$400" + "k",
        "omar" + "chy",
        ".ts." + "net",
        "/Users" + "/",
        "/home" + "/",
        "justin." + "barnett",
    )
    targets = [
        p
        for p in REX_DIR.rglob("*")
        if p.is_file()
        and not ({"__pycache__", "node_modules", ".ruff_cache", ".pytest_cache", ".git", "dist"} & set(p.parts))
        and p != Path(__file__).resolve()
    ]
    targets.append(CHIEF_MD)
    for path in targets:
        lower = path.read_text(encoding="utf-8", errors="ignore").lower()
        for tok in forbidden:
            if tok == "ple":
                assert not re.search(r"\bple\b", lower), f"OPSEC token {tok!r} in {path}"
            else:
                assert tok.lower() not in lower, f"OPSEC token {tok!r} in {path}"
