from __future__ import annotations

import ast
import json
import logging
import sqlite3
from pathlib import Path
from typing import Any
from unittest.mock import Mock, call

import pytest

from rex_fixtures import FakeRexClient, ast_class_methods, exit_ev as _exit_ev, load_rex_script, status_ev as _status_ev

REX_DIR = Path(__file__).resolve().parents[1]
BUS_SCRIPT = REX_DIR / "rex-bus"
SPAWN_SCRIPT = REX_DIR / "rex-spawn-track"
BRIDGE_SCRIPT = REX_DIR / "rex-chief-bridge"
PING_SCRIPT = REX_DIR / "rex-ping-chief"

bus_mod = load_rex_script("rex_bus", BUS_SCRIPT)
spawn_mod = load_rex_script("rex_spawn_track", SPAWN_SCRIPT)
bridge_mod = load_rex_script("rex_chief_bridge", BRIDGE_SCRIPT)
ping_mod = load_rex_script("rex_ping_chief", PING_SCRIPT)


class _AutoCloseFakeClient(FakeRexClient):
    notify_deferred = None

    def __init__(self, states: dict[str, str], **opts: Any) -> None:
        super().__init__(states, active_wids={"window:chief"}, **opts)

    def _default_topology(self) -> dict[str, Any]:
        return {
            "block:chief": bridge_mod.BlockMeta("session:1", "gentle-hollow", "window:chief", "chief", "block:chief"),
            "block:w1": bridge_mod.BlockMeta("session:1", "gentle-hollow", "window:w1", "worker-one", "block:w1"),
            "block:w2": bridge_mod.BlockMeta("session:1", "gentle-hollow", "window:w2", "worker-two", "block:w2"),
            "block:w3": bridge_mod.BlockMeta("session:1", "gentle-hollow", "window:w3", "interactive-tab", "block:w3"),
        }


def test_auto_close_defaults_and_cli_overrides(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    db_path = tmp_path / "bus.db"
    brief = tmp_path / "brief.md"
    brief.write_text("Goal: ship fix.\n", encoding="utf-8")
    codex_home = tmp_path / "codex-home"
    codex_home.mkdir()
    (codex_home / "models_cache.json").write_text(
        json.dumps({"models": [{"slug": "gpt-6.3-astra", "visibility": "list", "supported_in_api": True}]}),
        encoding="utf-8",
    )

    counter = [0]
    calls: list[list[str]] = []

    def fake_run_json(cmd: list[str], *, timeout: int = 12) -> Any:
        calls.append(cmd)
        if cmd[1:3] == ["ls", "--json"]:
            return {"sessions": [{"session_id": "session:1", "label": "gentle-hollow"}]}
        counter[0] += 1
        idx = counter[0]
        return {"window_id": f"window:w{idx}", "block_ids": [f"block:b{idx}"]}

    monkeypatch.setenv("REX_BUS_DB", str(db_path))
    monkeypatch.setenv("CODEX_HOME", str(codex_home))
    monkeypatch.delenv("REX_DEFAULT_AGENT", raising=False)
    monkeypatch.setattr(spawn_mod, "_run_json", fake_run_json)

    oneshot_cases = [
        ["--anchor", "os-handoff-astra", "--repo", str(tmp_path), "--tier", "astra", "--handoff-file", str(brief)],
        ["--anchor", "os-exec-astra", "--repo", str(tmp_path), "--tier", "astra-fast", "--", "exec", "Fix bug"],
        ["--anchor", "os-handoff-opus", "--repo", str(tmp_path), "--tier", "opus", "--handoff-file", str(brief)],
        ["--anchor", "os-handoff-neon", "--repo", str(tmp_path), "--tier", "neon", "--handoff-file", str(brief)],
        ["--anchor", "os-cmd", "--repo", str(tmp_path), "--", "pytest", "-q"],
        ["--anchor", "os-shell-c", "--repo", str(tmp_path), "--", "bash", "-c", "echo hi"],
    ]
    for argv in oneshot_cases:
        assert spawn_mod.main(argv) == 0
        out = json.loads(capsys.readouterr().out)
        assert out["auto_close"] is True, argv
        assert bus_mod.is_track_auto_close(out["block_id"], db_path=db_path) is True
        assert "--keep-open" in calls[-1]
        assert "REX_AUTO_CLOSE=1" in calls[-1]

    interactive_cases = [
        ["--anchor", "probe", "--repo", str(tmp_path)],
        ["--anchor", "workshop-tasks", "--repo", str(tmp_path), "--", "agyy", "-i", "Orchestrate tasks"],
        ["--anchor", "harness-74-neon", "--repo", str(tmp_path), "--tier", "neon", "--", "-i", "Audit"],
        ["--anchor", "neon-prompt", "--repo", str(tmp_path), "--tier", "neon", "--", "Audit repo"],
        ["--anchor", "astra-chat", "--repo", str(tmp_path), "--tier", "astra"],
        ["--anchor", "opus-chat", "--repo", str(tmp_path), "--tier", "opus"],
        ["--anchor", "claude-chat", "--repo", str(tmp_path), "--agent", "claude", "--", "Fix bug interactively"],
        ["--anchor", "plain-shell", "--repo", str(tmp_path), "--agent", "shell"],
        ["--anchor", "bash-tty", "--repo", str(tmp_path), "--", "bash"],
    ]
    for tier in spawn_mod.SUPPORTED_TIERS:
        base = ["--repo", str(tmp_path), "--tier", tier, "--interactive"]
        interactive_cases.append(["--anchor", f"{tier}-blank", *base])
        interactive_cases.append(["--anchor", f"{tier}-seed", *base, "--handoff-file", str(brief)])
        with pytest.raises(SystemExit) as conflict:
            spawn_mod.main(["--anchor", "bad", *base, "--auto-close"])
        assert conflict.value.code == 2
    for argv in interactive_cases:
        assert spawn_mod.main(argv) == 0
        out = json.loads(capsys.readouterr().out)
        assert out["auto_close"] is False, argv
        assert bus_mod.is_track_auto_close(out["block_id"], db_path=db_path) is False
        assert "REX_AUTO_CLOSE=1" not in calls[-1]

    assert (
        spawn_mod.main(
            ["--anchor", "keep-worker", "--repo", str(tmp_path), "--tier", "astra", "--handoff-file", str(brief), "--keep-open"]
        )
        == 0
    )
    out_keep = json.loads(capsys.readouterr().out)
    assert out_keep["auto_close"] is False
    meta_keep = bus_mod.get_track_meta(out_keep["block_id"], db_path=db_path)
    assert meta_keep is not None and meta_keep["auto_close"] is False

    assert spawn_mod.main(["--anchor", "force-close-neon", "--repo", str(tmp_path), "--tier", "neon", "--auto-close", "--", "Audit"]) == 0
    out_force = json.loads(capsys.readouterr().out)
    assert out_force["auto_close"] is True
    assert bus_mod.is_track_auto_close(out_force["block_id"], db_path=db_path) is True
    assert "agy --dangerously-skip-permissions -p " in calls[-1][-1]

    with pytest.raises(SystemExit) as exc_conflict:
        spawn_mod.main(["--anchor", "bad", "--repo", str(tmp_path), "--auto-close", "--keep-open"])
    assert exc_conflict.value.code == 2
    capsys.readouterr()


def test_tracks_table_migrates_auto_close_column(tmp_path: Path) -> None:
    db_path = tmp_path / "legacy_tracks.db"
    conn = sqlite3.connect(str(db_path))
    conn.executescript(
        """
        CREATE TABLE tracks (
            block_id TEXT PRIMARY KEY,
            anchor TEXT NOT NULL DEFAULT '',
            window_label TEXT NOT NULL DEFAULT '',
            tier TEXT NOT NULL DEFAULT '',
            notify_chief INTEGER NOT NULL DEFAULT 0,
            updated_at TEXT NOT NULL
        );
        INSERT INTO tracks (block_id, anchor, window_label, tier, notify_chief, updated_at)
        VALUES ('block:old', 'old-track', 'old-track', 'astra', 1, '2026-12-12T00:00:00Z');
        """
    )
    conn.commit()
    conn.close()

    meta_old = bus_mod.get_track_meta("block:old", db_path=db_path)
    assert meta_old is not None
    assert meta_old["notify_chief"] is True
    assert meta_old["auto_close"] is False
    assert bus_mod.is_track_auto_close("block:old", db_path=db_path) is False

    bus_mod.set_track_meta("block:new", anchor="new-track", tier="astra", notify_chief=True, auto_close=True, db_path=db_path)
    assert bus_mod.is_track_auto_close("block:new", db_path=db_path) is True


def test_bridge_auto_closes_exit0_after_tail_and_bus_while_keeping_errors_and_keep_open(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    now = [100.0]
    db_path = tmp_path / "bus.db"
    inbox_path = tmp_path / "inbox.jsonl"

    bus_mod.set_track_meta("block:w1", anchor="worker-one", tier="astra", notify_chief=True, auto_close=True, db_path=db_path)
    bus_mod.set_track_meta("block:w2", anchor="worker-two", tier="astra", notify_chief=True, auto_close=True, db_path=db_path)
    bus_mod.set_track_meta("block:w3", anchor="interactive-tab", tier="neon", notify_chief=False, auto_close=False, db_path=db_path)

    client = _AutoCloseFakeClient(
        {"block:chief": "blocked", "block:w1": "working", "block:w2": "working", "block:w3": "working"},
        tails={
            "block:w1": ["42 passed in 1.2s", "Committed abc1234 locally."],
            "block:w2": ["AssertionError: expected 200 got 500"],
            "block:w3": ["Interactive prompt ready"],
        },
        procs={
            "block:w1": {"foreground": None, "child": None, "last_exit": {"exit_code": 0}},
            "block:w2": {"foreground": None, "child": None, "last_exit": {"exit_code": 1, "error": "exit status 1"}},
            "block:w3": {"foreground": None, "child": None, "last_exit": {"exit_code": 0}},
        },
    )
    eng = bridge_mod.BridgeEngine(
        chief_target="chief",
        client=client,
        inbox_path=inbox_path,
        bus_db_path=db_path,
        escalate_delay=10.0,
        clock=lambda: now[0],
    )
    eng.refresh_topology(seed_states=True)

    monkeypatch.setattr(ping_mod, "_resolve_chief", lambda _t: ("session:1", "block:chief"))
    monkeypatch.setattr(ping_mod, "_chief_state", client.get_program_state)
    monkeypatch.setattr(ping_mod, "_rex_run", lambda args, timeout=10: None)
    monkeypatch.setenv("REX_NOTIFY_CHIEF", "1")
    monkeypatch.setenv("REX_BLOCK", "block:w1")
    ping_res = ping_mod.send_or_queue_ping(
        "Completed (exit 0)",
        sender="worker-one",
        state="done",
        dedup_recent=True,
        bridge_active=True,
        queue_path=tmp_path / "ping_queue.jsonl",
        bus_db_path=db_path,
        osc_tty="/nonexistent/tty",
    )
    assert ping_res["status"] == "queued"

    eng.handle_ndjson_line(_status_ev("session:1", "block:w1", "done", msg="Completed (exit 0)"))
    assert client.closed_blocks == []
    msg1 = bus_mod.read_message(1, db_path=db_path)
    assert msg1 is not None
    assert "Committed abc1234 locally." in msg1["body"]
    assert "Captured pane tail:" in Path(msg1["mirror_path"]).read_text(encoding="utf-8")

    eng.handle_ndjson_line(_exit_ev("session:1", "block:w1", 0))
    assert client.closed_blocks == [("session:1", "block:w1")]
    assert eng.auto_closed_count == 1

    eng.maybe_flush()
    eng.handle_ndjson_line(
        json.dumps(
            {
                "type": "session_event",
                "payload": {"session_id": "session:1", "event": {"type": "block_closed", "payload": {"block_id": "block:w1"}}},
            }
        )
    )
    assert len(eng.pending_alerts) == 1

    client.states["block:w2"] = "error"
    eng.handle_ndjson_line(_status_ev("session:1", "block:w2", "error", msg="Failed (exit 1)"))
    eng.handle_ndjson_line(_exit_ev("session:1", "block:w2", 1, "exit status 1"))
    assert client.closed_blocks == [("session:1", "block:w1")]

    eng.handle_ndjson_line(_status_ev("session:1", "block:w3", "done", msg="Turn 1 done"))
    eng.handle_ndjson_line(_exit_ev("session:1", "block:w3", 0))
    assert client.closed_blocks == [("session:1", "block:w1")]

    now[0] += 11.0
    eng.maybe_flush()
    client.states["block:chief"] = "done"
    eng.handle_ndjson_line(_status_ev("session:1", "block:chief", "done"))
    now[0] += 2.0
    eng.maybe_flush()
    now[0] += 1.6
    eng.maybe_flush()
    assert len(client.deliveries) == 1
    assert "[rex-bus #1 worker-one:done]" in client.deliveries[0][2]
    assert "worker-two:error" in client.deliveries[0][2]


def test_bridge_auto_close_captures_tail_even_without_prior_osc_done(tmp_path: Path) -> None:
    db_path = tmp_path / "bus.db"
    bus_mod.set_track_meta("block:w1", anchor="worker-one", tier="", notify_chief=False, auto_close=True, db_path=db_path)

    client = _AutoCloseFakeClient(
        {"block:chief": "idle", "block:w1": "unset"},
        tails={"block:w1": ["pytest finished: 12 passed"]},
        procs={"block:w1": {"foreground": None, "child": None, "last_exit": None}},
    )
    eng = bridge_mod.BridgeEngine(
        chief_target="chief",
        client=client,
        inbox_path=tmp_path / "inbox.jsonl",
        bus_db_path=db_path,
    )
    eng.refresh_topology(seed_states=True)

    assert not client.closed_blocks
    client.procs["block:w1"]["last_exit"] = {"exit_code": 0}
    eng.handle_ndjson_line(_exit_ev("session:1", "block:w1", 0))
    assert client.closed_blocks == [("session:1", "block:w1")]
    msgs = bus_mod.list_inbox(for_agent="chief", db_path=db_path)
    assert len(msgs) == 1
    assert msgs[0]["from_agent"] == "worker-one"
    assert msgs[0]["state"] == "done"
    assert "pytest finished: 12 passed" in msgs[0]["body"]


def _sweep_client(db: Path, states: dict[str, str]) -> _AutoCloseFakeClient:
    topology = {}
    for bid in states:
        label = bid.removeprefix("block:")
        topology[bid] = bridge_mod.BlockMeta("session:1", "work", f"window:{label}", label, bid)
        bus_mod.set_track_meta(
            bid, anchor=label, run_id=f"run-{label}", auto_close=label != "interactive", db_path=db,
        )
    # Even a stale auto-close flag must never override a live Chief role.
    bus_mod.join_session(block_id="block:chief", role="chief", handle="lead", use_env=False, db_path=db)
    return _AutoCloseFakeClient(states, topology_map=topology)


@pytest.mark.parametrize("path", ["seed", "reconcile"])
def test_bridge_recovers_missed_exits_only_with_confirmed_success(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, path: str,
) -> None:
    db = tmp_path / "bus.db"
    states = {
        "block:done": "done", "block:idle": "idle", "block:unset": "clear",
        "block:failed": "done", "block:unknown": "idle", "block:boolean": "unset",
        "block:interactive": "done", "block:chief": "idle",
    }
    for state in ("error", "stopped", "aborted"):
        states[f"block:{state}"] = state
        states[f"block:prior-{state}"] = "idle"
    client = _sweep_client(db, states)
    client.tails["block:idle"] = ["finished while disconnected"]
    for state in ("error", "stopped", "aborted"):
        bus_mod.transition_track(f"block:prior-{state}", f"prior-{state}", state, db_path=db)
    client.procs.update({
        "block:done": {"last_exit": 0},
        "block:failed": {"last_exit": {"exit_code": 1}},
        "block:unknown": {"last_exit": None},
        "block:boolean": {"last_exit": False},
    })
    eng = bridge_mod.BridgeEngine(
        chief_target="chief", client=client, inbox_path=tmp_path / "inbox.jsonl", bus_db_path=db,
    )
    eng.refresh_topology(seed_states=path == "seed")
    if path == "reconcile":
        with monkeypatch.context() as patch:
            patch.setattr(bus_mod, "peek_next_queued_for_agent", lambda *args, **kwargs: {"id": 1})
            for bid, state in states.items():
                eng._reconcile_live_state(bid, eng.topology[bid], state)
        assert not eng.closed_block_ids.keys() & eng.pending_worker_steers.keys()
        eng.pending_worker_steers.clear()

    expected = [("session:1", f"block:{state}") for state in ("done", "idle", "unset")]
    assert client.closed_blocks == expected
    messages = bus_mod.list_inbox(for_agent="chief", db_path=db)
    assert any("finished while disconnected" in message["body"] for message in messages)
    eng.maybe_flush()
    assert client.closed_blocks == expected
    assert eng.auto_closed_count == 3


@pytest.mark.parametrize("state", ["error", "stopped", "aborted"])
def test_late_exit_does_not_overwrite_failed_track(tmp_path: Path, state: str) -> None:
    db = tmp_path / "bus.db"
    bid = "block:w1"
    client = _sweep_client(db, {bid: "idle", "block:chief": "idle"})
    bus_mod.transition_track(bid, "w1", state, db_path=db)
    eng = bridge_mod.BridgeEngine(
        chief_target="chief", client=client, inbox_path=tmp_path / "inbox.jsonl", bus_db_path=db,
    )
    eng.refresh_topology()
    eng.handle_ndjson_line(_exit_ev("session:1", bid, 0))
    eng.maybe_flush()
    assert not client.closed_blocks
    assert bus_mod.get_track_meta(bid, db_path=db)["track_state"] == state


def test_bridge_retries_lingering_local_child_by_run_id_after_grace(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    now = [100.0]
    db = tmp_path / "bus.db"
    bid = "block:local"
    client = _sweep_client(db, {
        bid: "working", "block:working": "working", "block:chief": "idle", "block:interactive": "done",
        "block:remote": "done", "block:remote-proc": "idle", "block:foreground": "done",
    })
    client.topology_map["block:remote"].host = "remote-host"
    for block in client.states:
        client.procs[block] = {"child": {"pid": 123}, "foreground": None, "last_exit": {"exit_code": 0}}
    client.procs["block:remote-proc"]["remote"] = True
    client.procs["block:foreground"]["foreground"] = {"name": "shell"}
    eng = bridge_mod.BridgeEngine(
        chief_target="chief", client=client, inbox_path=tmp_path / "inbox.jsonl", bus_db_path=db,
        clock=lambda: now[0], auto_close_linger_grace_seconds=5, stale_working_timeout=0,
    )
    probes = Mock(wraps=client.get_process)
    monkeypatch.setattr(client, "get_process", probes)
    reap = Mock()
    monkeypatch.setattr(spawn_mod, "reap_block_processes", reap)
    eng.refresh_topology(seed_states=True)
    eng.handle_ndjson_line(_exit_ev("session:1", bid, 0))
    assert eng._auto_close_pending_since[bid] == 100
    now[0] = 104.9
    probes.side_effect = RuntimeError("temporary RPC failure")
    eng.maybe_flush()
    probes.side_effect = None
    assert not client.closed_blocks
    reap.assert_not_called()
    assert eng.next_timeout(cap=5) == pytest.approx(0.1)

    # A survivor keeps the original deadline, but does not spin the event loop.
    now[0] = 105
    probes.reset_mock()
    eng.maybe_flush()
    reap.assert_called_once_with({}, run_id="run-local")
    assert probes.call_args_list.count(call("session:1", bid)) == 2
    assert not client.closed_blocks
    assert eng.next_timeout(cap=5) == 2

    def clear_child(info: dict, *, run_id: str) -> None:
        client.procs[bid]["child"] = None

    reap.side_effect = clear_child
    now[0] = 107
    probes.reset_mock()
    eng.maybe_flush()
    assert reap.call_args_list == [call({}, run_id="run-local")] * 2
    assert probes.call_args_list.count(call("session:1", bid)) == 2
    assert client.closed_blocks == [("session:1", bid)]
    assert bid not in eng._auto_close_pending_since


def test_prune_dead_sweeps_only_exited_non_chief_tabs(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    windows = [
        ("window:chief", "chief", "block:chief", "com.superlogical.terminal", {"foreground": None, "child": None, "last_exit": {"exit_code": 0}}),
        ("window:act_chief", "main", "block:act", "com.superlogical.terminal", {"foreground": None, "child": None, "last_exit": {"exit_code": 0}}),
        ("window:caller", "other-dead", "block:caller", "com.superlogical.terminal", {"foreground": None, "child": None, "last_exit": {"exit_code": 0}}),
        ("window:canvas", "watchtower", "block:canvas", "com.superlogical.canvas", {"foreground": None, "child": None, "last_exit": {"exit_code": 0}}),
        ("window:live_fg", "probe", "block:live_fg", "com.superlogical.terminal", {"foreground": {"name": "bash"}, "child": {"name": "bash"}, "last_exit": None}),
        ("window:live_child", "workshop-tasks", "block:live_child", "com.superlogical.terminal", {"foreground": None, "child": {"name": "zsh"}, "last_exit": None}),
        ("window:starting", "starting-tab", "block:starting", "com.superlogical.terminal", {"foreground": None, "child": None, "last_exit": None}),
        ("window:dead0", "tasks-store-cli", "block:dead0", "com.superlogical.terminal", {"foreground": None, "child": None, "last_exit": {"exit_code": 0}}),
        ("window:dead1", "crashed-worker", "block:dead1", "com.superlogical.terminal", {"foreground": None, "child": None, "last_exit": {"exit_code": 1, "error": "exit status 1"}}),
    ]
    inspect_payload = {
        "active_window_id": "window:act_chief",
        "windows": [
            {
                "window_id": wid,
                "label": label,
                "focused_block_id": bid,
                "layers": [{"blocks": [{"block_id": bid, "label": "shell", "creator_name": creator}]}],
            }
            for wid, label, bid, creator, _ in windows
        ],
    }
    inspect_payload["windows"].append(
        {
            "window_id": "window:mixed_split",
            "label": "mixed-split",
            "focused_block_id": "block:split_live",
            "layers": [
                {
                    "blocks": [
                        {"block_id": "block:split_dead", "label": "done", "creator_name": "com.superlogical.terminal"},
                        {"block_id": "block:split_live", "label": "live", "creator_name": "com.superlogical.terminal"},
                    ]
                }
            ],
        }
    )
    proc_map = {bid: proc for _, _, bid, _, proc in windows}
    proc_map["block:split_dead"] = {"foreground": None, "child": None, "last_exit": {"exit_code": 0}}
    proc_map["block:split_live"] = {"foreground": {"name": "zsh"}, "child": {"name": "zsh"}, "last_exit": None}

    closed_cmds: list[list[str]] = []

    def fake_run_json(cmd: list[str], *, timeout: int = 12) -> Any:
        if "ls" in cmd and "--json" in cmd:
            return {"sessions": [{"session_id": "session:1", "label": "chief"}]}
        if "inspect" in cmd:
            return inspect_payload
        if "process" in cmd:
            return proc_map[cmd[cmd.index("-b") + 1]]
        return {}

    monkeypatch.setenv("REX_CHIEF_WINDOW", "chief")
    monkeypatch.setenv("REX_BLOCK", "block:caller")
    monkeypatch.setattr(spawn_mod, "_run_json", fake_run_json)
    monkeypatch.setattr(spawn_mod, "_run_text", lambda cmd, timeout=12: closed_cmds.append(cmd) or "")

    assert spawn_mod.main(["--prune", "--dry-run", "--json"]) == 0
    dry = json.loads(capsys.readouterr().out)
    assert dry["dry_run"] is True
    assert [(c["window_id"], c["exit_code"]) for c in dry["closed"]] == [("window:dead0", 0), ("window:dead1", 1)]
    assert closed_cmds == []
    reasons = {s["window_id"]: s["reason"] for s in dry["skipped"]}
    assert reasons == {
        "window:chief": "chief",
        "window:act_chief": "chief",
        "window:caller": "caller_window",
        "window:canvas": "non_terminal",
        "window:live_fg": "live_process",
        "window:live_child": "live_process",
        "window:starting": "still_running",
        "window:mixed_split": "live_process",
    }

    assert spawn_mod.main(["--prune", "--json"]) == 0
    real = json.loads(capsys.readouterr().out)
    assert [c["window_id"] for c in real["closed"]] == ["window:dead0", "window:dead1"]
    assert closed_cmds == [
        ["rex", "window", "close", "-s", "session:1", "window:dead0"],
        ["rex", "window", "close", "-s", "session:1", "window:dead1"],
    ]


def test_auto_close_static_safety_invariants() -> None:
    """AST guard preventing premature tab close before rex-bus/tail capture or on non-zero exits."""
    methods = ast_class_methods(BRIDGE_SCRIPT, "BridgeEngine")

    def _call_names(fn: ast.FunctionDef) -> list[tuple[str, int]]:
        out: list[tuple[str, int]] = []
        for node in ast.walk(fn):
            if isinstance(node, ast.Call):
                name = node.func.id if isinstance(node.func, ast.Name) else (node.func.attr if isinstance(node.func, ast.Attribute) else "")
                if name:
                    out.append((name, node.lineno))
        return out

    nd_calls = _call_names(methods["handle_ndjson_line"])
    trans_lines = [ln for name, ln in nd_calls if name == "_process_transition"]
    close_lines = [ln for name, ln in nd_calls if name == "_auto_close_exited_block"]
    assert trans_lines and close_lines and max(trans_lines) < min(close_lines)

    trans_calls = {name for name, _ in _call_names(methods["_process_transition"])}
    assert "close_block" not in trans_calls
    assert "_auto_close_exited_block" not in trans_calls

    auto_calls = _call_names(methods["_auto_close_exited_block"])
    auto_names = {name for name, _ in auto_calls}
    assert {"_is_chief", "_is_auto_close", "close_fn"}.issubset(auto_names) or {"_is_chief", "_is_auto_close"}.issubset(auto_names)
    rec_calls = {name for name, _ in _call_names(methods["_record_silent_inbox"])}
    assert "_capture_cleaned_tail" in rec_calls

    spawn_tree = ast.parse(SPAWN_SCRIPT.read_text(encoding="utf-8"), filename=str(SPAWN_SCRIPT))
    prune_fn = next(n for n in spawn_tree.body if isinstance(n, ast.FunctionDef) and n.name == "_prune_skip_reason")
    prune_names = {name for name, _ in _call_names(prune_fn)}
    assert "_base_window_skip_reason" in prune_names
    assert "_extract_exit_code" in prune_names

    # Bug-class invariant: _maybe_kill_empty_session must check eligibility, live sessions,
    # live window count, and dry_run strictly before kill_fn, and transitions never kill sessions.
    assert "_maybe_kill_empty_session" not in trans_calls
    assert "kill_session" not in trans_calls
    assert "kill_session" not in {name for name, _ in auto_calls}
    assert max(ln for name, ln in auto_calls if name == "close_fn") < min(
        ln for name, ln in auto_calls if name == "_maybe_kill_empty_session"
    )
    assert max(ln for name, ln in auto_calls if name == "_mark_block_closed") < min(
        ln for name, ln in auto_calls if name == "_maybe_kill_empty_session"
    )

    kill_fn_ast = methods["_maybe_kill_empty_session"]
    kill_calls = _call_names(kill_fn_ast)
    elig_lines = [ln for name, ln in kill_calls if name == "_is_eligible_empty_session"]
    list_lines = [ln for name, ln in kill_calls if name == "list_fn"]
    insp_lines = [ln for name, ln in kill_calls if name == "inspect_fn"]
    kill_lines = [ln for name, ln in kill_calls if name == "kill_fn"]
    assert elig_lines and list_lines and insp_lines and kill_lines
    assert max(elig_lines) < min(list_lines) < min(insp_lines) < min(kill_lines)
    dry_lines = [
        node.lineno for node in ast.walk(kill_fn_ast)
        if isinstance(node, ast.Attribute) and node.attr == "dry_run"
    ]
    assert dry_lines and max(dry_lines) < min(kill_lines)

    sweep_fn = next(n for n in spawn_tree.body if isinstance(n, ast.FunctionDef) and n.name == "_sweep_windows")
    sweep_calls = _call_names(sweep_fn)
    safe_prune_lines = [ln for name, ln in sweep_calls if name == "_safe_to_prune_session"]
    session_kill_lines = [
        node.lineno for node in ast.walk(sweep_fn)
        if isinstance(node, ast.Call)
        and any(isinstance(a, ast.Constant) and a.value == "kill" for a in ast.walk(node))
    ]
    assert safe_prune_lines and session_kill_lines and min(safe_prune_lines) < min(session_kill_lines)

    safe_prune_fn = next(
        n for n in spawn_tree.body if isinstance(n, ast.FunctionDef) and n.name == "_safe_to_prune_session"
    )
    assert "is_chief_rex_session" in {name for name, _ in _call_names(safe_prune_fn)}


class _SessionFleetClient(_AutoCloseFakeClient):
    """Mutable multi-session fake exposing RexClient session RPCs and last_sessions."""

    def __init__(
        self,
        sessions: dict[str, dict[str, Any]],
        states: dict[str, str] | None = None,
        **opts: Any,
    ) -> None:
        self.sessions = sessions
        self.last_sessions: list[dict[str, Any]] | None = None
        self.killed_sessions: list[str] = []
        self.list_calls = 0
        self.inspect_calls = 0
        super().__init__(states or {}, topology_map={}, **opts)

    def fetch_topology(self) -> dict[str, Any]:
        topo: dict[str, Any] = {}
        summaries: list[dict[str, Any]] = []
        for sid, sess in self.sessions.items():
            slabel = str(sess.get("label") or "")
            windows = sess.get("windows") or []
            summaries.append({"session_id": sid, "label": slabel, "window_count": len(windows)})
            for win in windows:
                wid = win["window_id"]
                wlabel = win["label"]
                for bid in win["blocks"]:
                    topo[bid] = bridge_mod.BlockMeta(sid, slabel, wid, wlabel, bid)
        self.last_sessions = summaries
        return topo

    def fetch_focus(self) -> tuple[set[str], set[str]]:
        return set(self.active_wids), set(self.focused_bids)

    def list_sessions(self) -> list[dict[str, Any]]:
        self.list_calls += 1
        return [{"session_id": sid, "label": str(s.get("label") or "")} for sid, s in self.sessions.items()]

    def inspect_session(self, session_id: str) -> dict[str, Any]:
        self.inspect_calls += 1
        sess = self.sessions[session_id]
        return {
            "session_id": session_id,
            "label": str(sess.get("label") or ""),
            "windows": [
                {"window_id": w["window_id"], "label": w["label"], "layers": [{"blocks": [{"block_id": b} for b in w["blocks"]]}]}
                for w in sess.get("windows") or []
            ],
        }

    def close_block(self, session_id: str, block_id: str) -> None:
        super().close_block(session_id, block_id)
        sess = self.sessions.get(session_id)
        if not sess:
            return
        for win in list(sess.get("windows") or []):
            if block_id in win["blocks"]:
                win["blocks"].remove(block_id)
        sess["windows"] = [w for w in sess["windows"] if w["blocks"]]

    def kill_session(self, session_id: str) -> None:
        self.killed_sessions.append(session_id)
        self.sessions.pop(session_id, None)


def test_rex_client_steady_state_topology_adds_zero_extra_cli_calls(monkeypatch: pytest.MonkeyPatch) -> None:
    cmds: list[list[str]] = []

    def fake_json(args: list[str], *, timeout: int = 10) -> Any:
        cmds.append(args)
        if args == ["ls", "--json"]:
            return {"sessions": [{"session_id": "s1", "label": "chief"}, {"session_id": "s2", "label": "neon"}]}
        if args == ["session", "inspect", "s1", "--json"]:
            return {"windows": [{"window_id": "w1", "label": "chief", "layers": [{"blocks": [{"block_id": "b1"}]}]}]}
        return {"windows": []}

    monkeypatch.setattr(bridge_mod, "_rex_json", fake_json)
    client = bridge_mod.RexClient()
    topo = client.fetch_topology()
    assert set(topo) == {"b1"}
    assert client.last_sessions == [
        {"session_id": "s1", "label": "chief", "window_count": 1},
        {"session_id": "s2", "label": "neon", "window_count": 0},
    ]
    assert cmds == [["ls", "--json"], ["session", "inspect", "s1", "--json"], ["session", "inspect", "s2", "--json"]]


def test_bridge_immediate_and_multiwindow_empty_session_cleanup(tmp_path: Path) -> None:
    now = [100.0]
    db = tmp_path / "bus.db"
    sessions = {
        "session:chief": {"label": "chief", "windows": [{"window_id": "w:c", "label": "chief", "blocks": ["block:chief"]}]},
        "session:single": {"label": "astra-iso", "windows": [{"window_id": "w:1", "label": "astra-1", "blocks": ["block:w1"]}]},
        "session:multi": {
            "label": "neon-lead",
            "windows": [
                {"window_id": "w:lead", "label": "neon-lead", "blocks": ["block:lead"]},
                {"window_id": "w:sub", "label": "sub-astra", "blocks": ["block:sub"]},
            ],
        },
    }
    bus_mod.set_track_meta(
        "block:w1", anchor="astra-1", tier="astra", auto_close=True,
        rex_session="session:single", isolated_session=True, db_path=db,
    )
    bus_mod.set_track_meta(
        "block:lead", anchor="neon-lead", tier="neon", auto_close=False,
        rex_session="session:multi", isolated_session=True, db_path=db,
    )
    bus_mod.set_track_meta(
        "block:sub", anchor="sub-astra", tier="astra", auto_close=True,
        rex_session="session:multi", isolated_session=False, db_path=db,
    )

    client = _SessionFleetClient(sessions, {"block:chief": "idle", "block:w1": "working", "block:lead": "idle", "block:sub": "working"})
    eng = bridge_mod.BridgeEngine(
        chief_target="chief",
        client=client,
        inbox_path=tmp_path / "inbox.jsonl",
        bus_db_path=db,
        clock=lambda: now[0],
        empty_session_grace_seconds=10.0,
    )
    eng.refresh_topology(seed_states=True)
    # Zero extra list_sessions / inspect_session calls during steady-state refresh_topology.
    assert client.list_calls == 0
    assert client.inspect_calls == 0

    # Immediate kill after closing the sole block in an isolated session.
    eng.handle_ndjson_line(_exit_ev("session:single", "block:w1", 0))
    assert client.closed_blocks == [("session:single", "block:w1")]
    assert client.killed_sessions == ["session:single"]
    assert "session:single" not in sessions
    assert eng.auto_closed_sessions_count == 1

    # Multi-window session: closing sub-astra leaves neon-lead open -> do NOT kill.
    eng.handle_ndjson_line(_exit_ev("session:multi", "block:sub", 0))
    assert ("session:multi", "block:sub") in client.closed_blocks
    assert client.killed_sessions == ["session:single"]
    assert "session:multi" in sessions

    # User manually closes the --keep-open neon-lead tab -> race-protected for 10s grace period.
    sessions["session:multi"]["windows"].clear()
    eng.handle_ndjson_line(json.dumps({
        "type": "session_event",
        "payload": {"session_id": "session:multi", "event": {"type": "window_closed", "payload": {
            "session_id": "session:multi", "window_id": "w:lead", "block_id": "block:lead", "name": "window_closed",
        }}},
    }))
    assert "session:multi" in eng._empty_session_since
    assert client.killed_sessions == ["session:single"]

    now[0] += 9.9
    eng.maybe_flush()
    eng.refresh_topology()
    assert client.killed_sessions == ["session:single"]
    assert eng.next_timeout(cap=5.0) <= 0.2

    now[0] += 0.2
    eng.maybe_flush()
    assert client.killed_sessions == ["session:single", "session:multi"]
    assert "session:multi" not in sessions
    assert eng.auto_closed_sessions_count == 2


@pytest.mark.parametrize("spawn_created", [True, False])
def test_bridge_shared_project_last_tab(tmp_path: Path, spawn_created: bool) -> None:
    db = tmp_path / "bus.db"
    sid = "session:probe"
    windows = []
    sessions = {
        "session:chief": {"label": "chief", "windows": [{"window_id": "w:c", "label": "chief", "blocks": ["block:chief"]}]},
        sid: {"label": "probe", "windows": windows},
    }
    states = {"block:chief": "idle"}
    for i, role in enumerate(("neon", "worker", "worker", "worker")):
        bid, anchor = f"block:{i}", f"job-{i}"
        windows.append({"window_id": f"w:{i}", "label": anchor, "blocks": [bid]})
        states[bid] = "working"
        bus_mod.set_track_meta(
            bid, anchor=anchor, auto_close=True, rex_session=sid, isolated_session=spawn_created and i == 0,
            db_path=db,
        )
        bus_mod.join_session(
            session_id=f"bus-{i}", handle=anchor, role=role, block_id=bid, rex_session=sid,
            auto_close=True, db_path=db, use_env=False,
        )
    client = _SessionFleetClient(sessions, states)
    eng = bridge_mod.BridgeEngine(
        chief_target="chief", client=client, inbox_path=tmp_path / "inbox.jsonl",
        bus_db_path=db, empty_session_grace_seconds=0,
    )
    eng.refresh_topology(seed_states=True)
    assert (sid in eng._track_session_ids) is spawn_created
    for i in range(4):
        eng.handle_ndjson_line(_exit_ev(sid, f"block:{i}", 0))
        assert client.closed_blocks[-1] == (sid, f"block:{i}")
        if i < 3 or not spawn_created:
            assert not client.killed_sessions
            assert len(sessions[sid]["windows"]) == 3 - i
    eng.refresh_topology()
    assert client.killed_sessions == ([sid] if spawn_created else [])


def test_bridge_rechecks_cached_ownership(tmp_path: Path) -> None:
    sid = "session:probe"
    db = tmp_path / "bus.db"
    eng = bridge_mod.BridgeEngine(
        chief_target="chief", client=_SessionFleetClient({}), inbox_path=tmp_path / "inbox.jsonl", bus_db_path=db,
    )
    eng._track_session_ids.add(sid)
    assert not eng._is_eligible_empty_session(sid, "probe")
    bus_mod.set_track_meta("block:t", anchor="t", rex_session=sid, isolated_session=False, db_path=db)
    assert not eng._is_eligible_empty_session(sid, "probe")
    eng._record_track_session(sid, "block:t")
    assert sid not in eng._track_session_ids


def test_bridge_startup_sweep_and_protections(tmp_path: Path) -> None:
    now = [100.0]
    db = tmp_path / "bus.db"

    # Previously emptied isolated session + neon worker session.
    bus_mod.set_track_meta(
        "block:old-iso", anchor="old-iso", rex_session="session:orphan-iso", isolated_session=True, db_path=db
    )
    bus_mod.join_session(
        session_id="b-neon", handle="neon-old", role="neon", block_id="block:old-neon",
        rex_session="session:orphan-neon", db_path=db, use_env=False,
    )
    bus_mod.leave_session(session_id="b-neon", status="dead", db_path=db)

    # Protected sessions: custom-labeled Chief, interactive user session, untracked empty session.
    bus_mod.join_session(
        session_id="b-chief", handle="chief-1", role="chief", block_id="block:chief",
        rex_session="session:probe-round11-review", db_path=db, use_env=False,
    )
    bus_mod.join_session(
        session_id="b-user", handle="user-dev", role="interactive", block_id="block:user",
        rex_session="session:user-empty", db_path=db, use_env=False,
    )
    bus_mod.leave_session(session_id="b-user", status="left", db_path=db)

    sessions = {
        "session:probe-round11-review": {
            "label": "probe-round11-review",
            "windows": [{"window_id": "w:c", "label": "chief", "blocks": ["block:chief"]}],
        },
        "session:orphan-iso": {"label": "orphan-iso", "windows": []},
        "session:orphan-neon": {"label": "orphan-neon", "windows": []},
        "session:user-empty": {"label": "user-empty", "windows": []},
        "session:manual-empty": {"label": "manual-empty", "windows": []},
        "session:live-interactive": {
            "label": "mixed",
            "windows": [{"window_id": "w:sh", "label": "shell", "blocks": ["block:sh"]}],
        },
        "session:chief-name": {"label": "chief", "windows": []},
    }
    bus_mod.set_track_meta("block:sh-track", anchor="sh", rex_session="session:live-interactive", isolated_session=True, db_path=db)

    client = _SessionFleetClient(sessions, {"block:chief": "idle", "block:sh": "idle"})
    eng = bridge_mod.BridgeEngine(
        chief_target="chief",
        client=client,
        inbox_path=tmp_path / "inbox.jsonl",
        bus_db_path=db,
        clock=lambda: now[0],
        empty_session_grace_seconds=10.0,
    )
    eng.refresh_topology(seed_states=True)
    # Close the interactive block manually later.
    sessions["session:live-interactive"]["windows"].clear()
    eng.refresh_topology()

    assert set(eng._empty_session_since) == {"session:orphan-iso"}
    now[0] += 11.0
    eng.maybe_flush()
    assert client.killed_sessions == ["session:orphan-iso"]
    assert "session:orphan-neon" in sessions
    assert "session:probe-round11-review" in sessions
    assert "session:user-empty" in sessions
    assert "session:manual-empty" in sessions
    assert "session:live-interactive" in sessions
    assert "session:chief-name" in sessions

    # Even if probe-round11-review were somehow empty, it is NEVER eligible or killed.
    sessions["session:probe-round11-review"]["windows"].clear()
    eng.refresh_topology()
    now[0] += 15.0
    eng.maybe_flush()
    assert "session:probe-round11-review" in sessions


def test_bridge_spawn_race_promotes_fresh_track_and_dry_run_errors(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    now = [100.0]
    db = tmp_path / "race.db"
    sessions = {
        "session:chief": {"label": "chief", "windows": [{"window_id": "w:c", "label": "chief", "blocks": ["block:chief"]}]},
        "session:new-iso": {"label": "new-iso", "windows": [{"window_id": "w:n", "label": "neon-1", "blocks": ["block:n1"]}]},
    }
    client = _SessionFleetClient(sessions, {"block:chief": "idle", "block:n1": "working"})
    eng = bridge_mod.BridgeEngine(
        chief_target="chief",
        client=client,
        inbox_path=tmp_path / "inbox.jsonl",
        bus_db_path=db,
        clock=lambda: now[0],
        empty_session_grace_seconds=5.0,
    )
    # 1) Simulate window_created arriving 10ms before set_track_meta commits.
    eng.refresh_topology(seed_states=True)
    assert "session:new-iso" in eng._non_track_session_ids

    # 2) set_track_meta commits and OSC status arrives -> promoted to tracked session.
    bus_mod.set_track_meta(
        "block:n1", anchor="neon-1", tier="neon", auto_close=True,
        rex_session="session:new-iso", isolated_session=True, db_path=db,
    )
    eng.handle_ndjson_line(_status_ev("session:new-iso", "block:n1", "working"))
    assert "session:new-iso" in eng._track_session_ids
    assert "session:new-iso" not in eng._non_track_session_ids

    # 3) Dry-run logs without calling kill_session.
    sessions["session:new-iso"]["windows"].clear()
    eng.dry_run = True
    with caplog.at_level(logging.INFO):
        eng.refresh_topology()
        now[0] += 6.0
        eng.maybe_flush()
    assert client.killed_sessions == []
    assert "[DRY-RUN] auto-kill empty track session session:new-iso" in caplog.text

    # 4) not_found and arbitrary REX_ERRORS during kill_session never crash bridge loop.
    eng.dry_run = False
    eng._dry_run_killed_sessions.clear()

    def raise_not_found(sid: str) -> None:
        raise RuntimeError("session_not_found")

    client.kill_session = raise_not_found  # type: ignore[method-assign]
    eng.refresh_topology()
    now[0] += 6.0
    assert eng._maybe_kill_empty_session("session:new-iso", "new-iso", immediate=True) is False
    assert "session:new-iso" not in eng._empty_session_since

    def raise_ipc_err(sid: str) -> None:
        raise RuntimeError("ipc timeout")

    client.kill_session = raise_ipc_err  # type: ignore[method-assign]
    with caplog.at_level(logging.WARNING):
        assert eng._maybe_kill_empty_session("session:new-iso", "new-iso", immediate=True) is False
    assert "Failed auto-kill for empty session session:new-iso" in caplog.text
    assert eng.auto_closed_sessions_count == 0


@pytest.mark.parametrize("race_mode", ["late_window", "last_session", "renamed_chief", "bad_inspect"])
def test_bridge_hostile_racy_kill_gates(tmp_path: Path, race_mode: str) -> None:
    now = [100.0]
    db = tmp_path / "hostile.db"
    bus_mod.set_track_meta(
        "block:w1", anchor="w1", rex_session="session:target", isolated_session=True, db_path=db
    )
    sessions = {
        "session:chief": {"label": "chief", "windows": [{"window_id": "w:c", "label": "chief", "blocks": ["block:chief"]}]},
        "session:target": {"label": "target", "windows": []},
    }
    client = _SessionFleetClient(sessions, {"block:chief": "idle"})
    eng = bridge_mod.BridgeEngine(
        chief_target="chief",
        client=client,
        inbox_path=tmp_path / "inbox.jsonl",
        bus_db_path=db,
        clock=lambda: now[0],
        empty_session_grace_seconds=0.0,
    )
    eng._track_session_ids.add("session:target")

    orig_list = client.list_sessions
    orig_inspect = client.inspect_session

    def hostile_list() -> list[dict[str, Any]]:
        rows = orig_list()
        if race_mode == "last_session":
            return [r for r in rows if r["session_id"] == "session:target"]
        if race_mode == "renamed_chief":
            for r in rows:
                if r["session_id"] == "session:target":
                    r["label"] = "chief"
        return rows

    def hostile_inspect(sid: str) -> Any:
        if race_mode == "late_window" and sid == "session:target":
            return {"session_id": sid, "label": "target", "windows": [{"window_id": "w:late"}]}
        if race_mode == "bad_inspect" and sid == "session:target":
            return None
        return orig_inspect(sid)

    client.list_sessions = hostile_list  # type: ignore[method-assign]
    client.inspect_session = hostile_inspect  # type: ignore[method-assign]

    assert eng._maybe_kill_empty_session("session:target", "target", immediate=True) is False
    assert client.killed_sessions == []
    assert eng.auto_closed_sessions_count == 0


def test_bridge_never_kills_sole_session_and_list_sessions_fallback(tmp_path: Path) -> None:
    now = [100.0]
    db = tmp_path / "sole.db"
    bus_mod.set_track_meta(
        "block:sole", anchor="sole", auto_close=True,
        rex_session="session:sole", isolated_session=True, db_path=db,
    )
    sessions = {
        "session:sole": {"label": "sole-track", "windows": [{"window_id": "w:1", "label": "sole", "blocks": ["block:sole"]}]},
    }
    client = _SessionFleetClient(sessions, {"block:sole": "working"})
    eng = bridge_mod.BridgeEngine(
        chief_target="chief",
        client=client,
        inbox_path=tmp_path / "inbox.jsonl",
        bus_db_path=db,
        clock=lambda: now[0],
        empty_session_grace_seconds=5.0,
    )
    eng.refresh_topology(seed_states=True)
    eng.handle_ndjson_line(_exit_ev("session:sole", "block:sole", 0))
    assert client.closed_blocks == [("session:sole", "block:sole")]
    assert client.killed_sessions == []
    assert "session:sole" in sessions

    # Even after grace sweep, sole session is NEVER killed.
    eng.refresh_topology()
    now[0] += 10.0
    eng.maybe_flush()
    assert client.killed_sessions == []
    assert "session:sole" in sessions

    # Client exposing list_sessions/inspect_session WITHOUT last_sessions also works.
    sessions["session:chief"] = {
        "label": "chief",
        "windows": [{"window_id": "w:c", "label": "chief", "blocks": ["block:chief"]}],
    }
    sessions["session:fallback"] = {"label": "fallback", "windows": []}
    bus_mod.set_track_meta(
        "block:fb", anchor="fb", rex_session="session:fallback", isolated_session=True, db_path=db,
    )
    client.last_sessions = None
    client.fetch_topology = lambda: {  # type: ignore[method-assign]
        "block:chief": bridge_mod.BlockMeta("session:chief", "chief", "w:c", "chief", "block:chief"),
    }
    eng.refresh_topology()
    assert "session:sole" in client.killed_sessions
    assert "session:fallback" in eng._empty_session_since
    assert "session:fallback" not in client.killed_sessions
    now[0] += 6.0
    eng.maybe_flush()
    assert "session:fallback" in client.killed_sessions
    assert "session:fallback" not in sessions
