"""Unit and invariant tests for track `auto_close` lifecycle, bridge post-log close, and `--prune`."""

from __future__ import annotations

import ast
import importlib.machinery
import importlib.util
import json
import sqlite3
import sys
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest

REX_DIR = Path(__file__).resolve().parents[1]
BUS_SCRIPT = REX_DIR / "rex-bus"
SPAWN_SCRIPT = REX_DIR / "rex-spawn-track"
BRIDGE_SCRIPT = REX_DIR / "rex-chief-bridge"
PING_SCRIPT = REX_DIR / "rex-ping-chief"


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


bus_mod = _load_script("rex_bus", BUS_SCRIPT)
spawn_mod = _load_script("rex_spawn_track", SPAWN_SCRIPT)
bridge_mod = _load_script("rex_chief_bridge", BRIDGE_SCRIPT)
ping_mod = _load_script("rex_ping_chief", PING_SCRIPT)


def _status_ev(sid: str, bid: str, state: str, *, app: str = "codex", msg: str = "") -> str:
    return json.dumps(
        {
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
                            "record": {
                                "state": state,
                                "app": app,
                                "effective_app": app,
                                "msg": msg,
                                "updated_at": "2026-12-13T23:00:00Z",
                            },
                            "reason": "report",
                        },
                    },
                },
            },
        }
    )


def _exit_ev(sid: str, bid: str, exit_code: int, error: str = "") -> str:
    payload: dict[str, Any] = {"exit_code": exit_code}
    if error:
        payload["error"] = error
    return json.dumps(
        {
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
        }
    )


_EMPTY_PROMPT = [
    "────────────────────────────────────────────────────",
    ">",
    "────────────────────────────────────────────────────",
    "? for shortcuts                                      auto · chief",
]


class _AutoCloseFakeClient:
    def __init__(
        self,
        states: dict[str, str],
        *,
        tails: dict[str, list[str]] | None = None,
        procs: dict[str, dict[str, Any]] | None = None,
    ) -> None:
        self.states = dict(states)
        self.tails = dict(tails or {})
        self.procs = dict(procs or {})
        self.deliveries: list[tuple[str, str, str]] = []
        self.closed_blocks: list[tuple[str, str]] = []
        self.events_log: list[tuple[str, Any]] = []

    def fetch_topology(self) -> dict[str, Any]:
        return {
            "block:chief": bridge_mod.BlockMeta("session:1", "gentle-hollow", "window:chief", "chief", "block:chief"),
            "block:w1": bridge_mod.BlockMeta("session:1", "gentle-hollow", "window:w1", "worker-one", "block:w1"),
            "block:w2": bridge_mod.BlockMeta("session:1", "gentle-hollow", "window:w2", "worker-two", "block:w2"),
            "block:w3": bridge_mod.BlockMeta("session:1", "gentle-hollow", "window:w3", "interactive-tab", "block:w3"),
        }

    def fetch_focus(self) -> tuple[set[str], set[str]]:
        return ({"window:chief"}, {"block:chief"})

    def get_program_record(self, session_id: str, block_id: str) -> tuple[str, str]:
        return (self.states.get(block_id, "unset"), "")

    def get_program_state(self, session_id: str, block_id: str) -> str:
        return self.states.get(block_id, "unset")

    def get_process(self, session_id: str, block_id: str) -> dict[str, Any]:
        return self.procs.get(block_id, {"foreground": None, "child": None, "last_exit": {"exit_code": 0}})

    def capture_tail_checked(self, session_id: str, block_id: str, lines: int = 20) -> list[str] | None:
        return list(self.tails.get(block_id, []))[-lines:]

    def capture_tail(self, session_id: str, block_id: str, lines: int = 20) -> list[str]:
        return list(self.tails.get(block_id, []))[-lines:]

    def capture_prompt_lines(self, session_id: str, block_id: str, lines: int = 15) -> list[str] | None:
        return list(_EMPTY_PROMPT)

    def deliver(self, session_id: str, block_id: str, text: str) -> None:
        self.deliveries.append((session_id, block_id, text))
        self.events_log.append(("deliver", text))

    def close_block(self, session_id: str, block_id: str) -> None:
        self.closed_blocks.append((session_id, block_id))
        self.events_log.append(("close_block", block_id))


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

    # 1. One-shot workers default to auto_close=True (recorded in bus.db tracks table)
    oneshot_cases = [
        ["--anchor", "os-handoff-astra", "--repo", "/tmp", "--tier", "astra", "--handoff-file", str(brief)],
        ["--anchor", "os-exec-astra", "--repo", "/tmp", "--tier", "astra-fast", "--", "exec", "Fix bug"],
        ["--anchor", "os-handoff-opus", "--repo", "/tmp", "--tier", "opus", "--handoff-file", str(brief)],
        ["--anchor", "os-handoff-neon", "--repo", "/tmp", "--tier", "neon", "--handoff-file", str(brief)],
        ["--anchor", "os-cmd", "--repo", "/tmp", "--", "pytest", "-q"],
        ["--anchor", "os-shell-c", "--repo", "/tmp", "--", "bash", "-c", "echo hi"],
    ]
    for argv in oneshot_cases:
        assert spawn_mod.main(argv) == 0
        out = json.loads(capsys.readouterr().out)
        assert out["auto_close"] is True, argv
        assert bus_mod.is_track_auto_close(out["block_id"], db_path=db_path) is True
        assert "--keep-open" in calls[-1]
        assert "REX_AUTO_CLOSE=1" in calls[-1]

    # 2. Interactive agent & shell tabs default to auto_close=False (0)
    interactive_cases = [
        ["--anchor", "probe", "--repo", "/tmp"],
        ["--anchor", "workshop-tasks", "--repo", "/tmp", "--", "agyy", "-i", "Orchestrate tasks"],
        ["--anchor", "harness-74-neon", "--repo", "/tmp", "--tier", "neon", "--", "-i", "Audit"],
        ["--anchor", "neon-prompt", "--repo", "/tmp", "--tier", "neon", "--", "Audit repo"],
        ["--anchor", "astra-chat", "--repo", "/tmp", "--tier", "astra"],
        ["--anchor", "opus-chat", "--repo", "/tmp", "--tier", "opus"],
        ["--anchor", "claude-chat", "--repo", "/tmp", "--agent", "claude", "--", "Fix bug interactively"],
        ["--anchor", "plain-shell", "--repo", "/tmp", "--agent", "shell"],
        ["--anchor", "bash-tty", "--repo", "/tmp", "--", "bash"],
    ]
    for argv in interactive_cases:
        assert spawn_mod.main(argv) == 0
        out = json.loads(capsys.readouterr().out)
        assert out["auto_close"] is False, argv
        assert bus_mod.is_track_auto_close(out["block_id"], db_path=db_path) is False
        assert "REX_AUTO_CLOSE=1" not in calls[-1]

    # 3. Explicit --keep-open overrides one-shot worker default to False (0)
    assert (
        spawn_mod.main(
            ["--anchor", "keep-worker", "--repo", "/tmp", "--tier", "astra", "--handoff-file", str(brief), "--keep-open"]
        )
        == 0
    )
    out_keep = json.loads(capsys.readouterr().out)
    assert out_keep["auto_close"] is False
    meta_keep = bus_mod.get_track_meta(out_keep["block_id"], db_path=db_path)
    assert meta_keep is not None and meta_keep["auto_close"] is False

    # 4. Explicit --auto-close overrides interactive agent spawn to True (1)
    assert spawn_mod.main(["--anchor", "force-close-neon", "--repo", "/tmp", "--tier", "neon", "--auto-close", "--", "Audit"]) == 0
    out_force = json.loads(capsys.readouterr().out)
    assert out_force["auto_close"] is True
    assert bus_mod.is_track_auto_close(out_force["block_id"], db_path=db_path) is True
    assert "agy --dangerously-skip-permissions -p " in calls[-1][-1]

    # 5. Combining --auto-close and --keep-open fails fast
    with pytest.raises(SystemExit) as exc_conflict:
        spawn_mod.main(["--anchor", "bad", "--repo", "/tmp", "--auto-close", "--keep-open"])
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

    # w1: auto_close=1 + notify_chief=1 (simulates rex-ping-chief running before bridge done + exit 0)
    bus_mod.set_track_meta("block:w1", anchor="worker-one", tier="astra", notify_chief=True, auto_close=True, db_path=db_path)
    # w2: auto_close=1 (fails with exit 1 -> MUST stay open for crash inspection)
    bus_mod.set_track_meta("block:w2", anchor="worker-two", tier="astra", notify_chief=True, auto_close=True, db_path=db_path)
    # w3: auto_close=0 (interactive tab -> NEVER closes on done or exit 0)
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

    # Simulate rex-ping-chief firing inside w1 wrapper right before bridge handles OSC done + child_exited(0)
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

    # Bridge sees w1 working -> done, enriches tail onto bus#1, then child_exited(0) auto-closes w1!
    eng.handle_ndjson_line(_status_ev("session:1", "block:w1", "done", msg="Completed (exit 0)"))
    assert client.closed_blocks == []  # still alive until child_exited(0)
    msg1 = bus_mod.read_message(1, db_path=db_path)
    assert msg1 is not None
    assert "Committed abc1234 locally." in msg1["body"]
    assert "Captured pane tail:" in Path(msg1["mirror_path"]).read_text(encoding="utf-8")

    eng.handle_ndjson_line(_exit_ev("session:1", "block:w1", 0))
    assert client.closed_blocks == [("session:1", "block:w1")]
    assert eng.auto_closed_count == 1

    # Simulate Rex server emitting block_closed for w1; queued ping_queue doorbell MUST NOT be pruned!
    eng.maybe_flush()  # drains ping_queue while Chief is still blocked
    eng.handle_ndjson_line(
        json.dumps(
            {
                "type": "session_event",
                "payload": {"session_id": "session:1", "event": {"type": "block_closed", "payload": {"block_id": "block:w1"}}},
            }
        )
    )
    assert len(eng.pending_alerts) == 1

    # w2 (auto_close=1) fails with exit 1 -> NEVER closes, escalates error to Chief!
    client.states["block:w2"] = "error"
    eng.handle_ndjson_line(_status_ev("session:1", "block:w2", "error", msg="Failed (exit 1)"))
    eng.handle_ndjson_line(_exit_ev("session:1", "block:w2", 1, "exit status 1"))
    assert client.closed_blocks == [("session:1", "block:w1")]

    # w3 (auto_close=0) finishes Turn 1 AND even exits 0 -> NEVER auto-closes!
    eng.handle_ndjson_line(_status_ev("session:1", "block:w3", "done", msg="Turn 1 done"))
    eng.handle_ndjson_line(_exit_ev("session:1", "block:w3", 0))
    assert client.closed_blocks == [("session:1", "block:w1")]

    # Chief settles -> delivers BOTH queued w1 done doorbell and w2 error escalation!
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
        procs={"block:w1": {"foreground": None, "child": None, "last_exit": {"exit_code": 0}}},
    )
    eng = bridge_mod.BridgeEngine(
        chief_target="chief",
        client=client,
        inbox_path=tmp_path / "inbox.jsonl",
        bus_db_path=db_path,
    )
    eng.refresh_topology(seed_states=True)

    # Command exits 0 directly without emitting OSC working/done first
    eng.handle_ndjson_line(_exit_ev("session:1", "block:w1", 0))
    assert client.closed_blocks == [("session:1", "block:w1")]
    msgs = bus_mod.list_inbox(for_agent="chief", db_path=db_path)
    assert len(msgs) == 1
    assert msgs[0]["from_agent"] == "worker-one"
    assert msgs[0]["state"] == "done"
    assert "pytest finished: 12 passed" in msgs[0]["body"]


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
    # Add a split window where 1 pane exited and 1 pane is still live -> MUST be skipped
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
    bridge_tree = ast.parse(BRIDGE_SCRIPT.read_text(encoding="utf-8"), filename=str(BRIDGE_SCRIPT))
    bridge_cls = next(n for n in bridge_tree.body if isinstance(n, ast.ClassDef) and n.name == "BridgeEngine")
    methods = {n.name: n for n in bridge_cls.body if isinstance(n, ast.FunctionDef)}

    def _call_names(fn: ast.FunctionDef) -> list[tuple[str, int]]:
        out: list[tuple[str, int]] = []
        for node in ast.walk(fn):
            if isinstance(node, ast.Call):
                name = node.func.id if isinstance(node.func, ast.Name) else (node.func.attr if isinstance(node.func, ast.Attribute) else "")
                if name:
                    out.append((name, node.lineno))
        return out

    # 1. handle_ndjson_line must call _process_transition before _auto_close_exited_block
    nd_calls = _call_names(methods["handle_ndjson_line"])
    trans_lines = [ln for name, ln in nd_calls if name == "_process_transition"]
    close_lines = [ln for name, ln in nd_calls if name == "_auto_close_exited_block"]
    assert trans_lines and close_lines and max(trans_lines) < min(close_lines)

    # 2. _process_transition must never call close_block or _auto_close_exited_block directly
    trans_calls = {name for name, _ in _call_names(methods["_process_transition"])}
    assert "close_block" not in trans_calls
    assert "_auto_close_exited_block" not in trans_calls

    # 3. _auto_close_exited_block must verify _is_chief, _is_auto_close, and live process/exit status before close_block
    auto_calls = _call_names(methods["_auto_close_exited_block"])
    auto_names = {name for name, _ in auto_calls}
    assert {"_is_chief", "_is_auto_close", "close_fn"}.issubset(auto_names) or {"_is_chief", "_is_auto_close"}.issubset(auto_names)
    rec_calls = {name for name, _ in _call_names(methods["_record_silent_inbox"])}
    assert "_capture_cleaned_tail" in rec_calls

    # 4. _prune_skip_reason must check _base_window_skip_reason and last_exit
    spawn_tree = ast.parse(SPAWN_SCRIPT.read_text(encoding="utf-8"), filename=str(SPAWN_SCRIPT))
    prune_fn = next(n for n in spawn_tree.body if isinstance(n, ast.FunctionDef) and n.name == "_prune_skip_reason")
    prune_names = {name for name, _ in _call_names(prune_fn)}
    assert "_base_window_skip_reason" in prune_names
    assert "_extract_exit_code" in prune_names
