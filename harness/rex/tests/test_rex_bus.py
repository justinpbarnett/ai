"""Unit and integration tests for rex-bus and 1-line doorbell Glass-Box Rex upgrades."""

from __future__ import annotations

import base64
import concurrent.futures
import importlib.machinery
import importlib.util
import json
import os
import sqlite3
import subprocess
import sys
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest

REX_DIR = Path(__file__).resolve().parents[1]
BUS_SCRIPT = REX_DIR / "rex-bus"
PING_SCRIPT = REX_DIR / "rex-ping-chief"
BRIDGE_SCRIPT = REX_DIR / "rex-chief-bridge"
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


bus_mod = _load_script("rex_bus", BUS_SCRIPT)
ping_mod = _load_script("rex_ping_chief", PING_SCRIPT)
bridge_mod = _load_script("rex_chief_bridge", BRIDGE_SCRIPT)
spawn_mod = _load_script("rex_spawn_track", SPAWN_SCRIPT)


def _decode_osc(seq: str) -> dict[str, str]:
    assert seq.startswith("\x1b]7501;")
    assert seq.endswith("\x1b\\")
    pairs: dict[str, str] = {}
    for pair in seq[len("\x1b]7501;") : -len("\x1b\\")].split(":"):
        k, v = pair.split("=", 1)
        pairs[k] = v
    return pairs


def _status_ev(
    sid: str,
    bid: str,
    state: str,
    *,
    app: str = "agyy",
    msg: str = "",
    record_id: str = "",
    kind: str = "",
) -> str:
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
                        "id": record_id,
                        "record": {
                            "state": state,
                            "kind": kind,
                            "app": app,
                            "effective_app": app,
                            "msg": msg,
                            "updated_at": "2026-12-09T00:30:00Z",
                        },
                        "reason": "report",
                    },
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
        *,
        active_wids: set[str] | None = None,
        focused_bids: set[str] | None = None,
        tails: dict[str, list[str]] | None = None,
        prompts: dict[str, list[str] | None] | None = None,
    ) -> None:
        self.states = dict(states)
        self.active_wids = set(active_wids or {"window:c"})
        self.focused_bids = set(focused_bids or {"block:chief"})
        self.tails = dict(tails or {})
        self.prompts: dict[str, list[str] | None] = dict(prompts or {})
        self.deliveries: list[tuple[str, str, str]] = []
        self.defer_notices: list[tuple[str, str]] = []

    def fetch_topology(self) -> dict[str, Any]:
        return {
            "block:chief": bridge_mod.BlockMeta("session:1", "work", "window:c", "chief", "block:chief"),
            "block:w1": bridge_mod.BlockMeta("session:1", "work", "window:w1", "track-api", "block:w1"),
            "block:w2": bridge_mod.BlockMeta("session:1", "work", "window:w2", "track-ui", "block:w2"),
        }

    def fetch_focus(self) -> tuple[set[str], set[str]]:
        return (set(self.active_wids), set(self.focused_bids))

    def get_program_record(self, session_id: str, block_id: str) -> tuple[str, str]:
        return (self.states.get(block_id, "unset"), "")

    def get_program_state(self, session_id: str, block_id: str) -> str:
        return self.states.get(block_id, "unset")

    def capture_tail(self, session_id: str, block_id: str, lines: int = 20) -> list[str]:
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


def test_rex_bus_wal_mode_and_concurrent_writes(tmp_path: Path) -> None:
    db_path = tmp_path / "bus.db"
    bus_mod.init_db(db_path)

    conn = sqlite3.connect(str(db_path))
    journal_mode = conn.execute("PRAGMA journal_mode").fetchone()[0]
    cols = {row[1] for row in conn.execute("PRAGMA table_info(messages)").fetchall()}
    conn.close()

    assert journal_mode.lower() == "wal"
    assert cols == {
        "id",
        "ts",
        "from_agent",
        "to_agent",
        "task_id",
        "state",
        "summary",
        "body",
        "artifacts_json",
        "needs_decision",
        "reply_to",
        "read_at",
        "delivery_policy",
        "delivered_at",
    }

    def _writer(idx: int) -> int:
        env = bus_mod.send_message(
            to_agent="chief",
            from_agent=f"worker-{idx % 4}",
            state="done",
            summary=f"Concurrent item {idx}",
            body=f"Detailed line 1\nDetailed line 2 for {idx}",
            artifacts=[f"commit:abc{idx:03d}"],
            db_path=db_path,
        )
        return int(env["id"])

    with concurrent.futures.ThreadPoolExecutor(max_workers=12) as pool:
        ids = list(pool.map(_writer, range(40)))

    assert len(set(ids)) == 40
    stats = bus_mod.get_stats(db_path=db_path)
    assert stats["total"] == 40
    assert stats["unread"] == 40
    assert stats["by_recipient"]["chief"] == {"total": 40, "unread": 40}


def test_rex_bus_cli_send_read_thread_broadcast_and_stats(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    db_path = tmp_path / "bus.db"
    body_file = tmp_path / "notes.md"
    body_file.write_text("# Migration Plan\n- Step 1\n- Step 2\n", encoding="utf-8")

    env = {**os.environ, "REX_BUS_DB": str(db_path), "REX_TRACK_NAME": "worker-a"}

    def _run_bus(*args: str, stdin_text: str | None = None, extra_env: dict[str, str] | None = None) -> subprocess.CompletedProcess[str]:
        run_env = {**env, **(extra_env or {})}
        return subprocess.run(
            [sys.executable, str(BUS_SCRIPT), *args],
            input=stdin_text,
            text=True,
            capture_output=True,
            env=run_env,
            check=False,
        )

    # 1. Send via --body-file with auto-detected --from ($REX_TRACK_NAME) and multiple artifacts
    long_summary = "x" * 200
    r1 = _run_bus(
        "send",
        "--to", "worker-b",
        "--state", "info",
        "--summary", long_summary,
        "--body-file", str(body_file),
        "--artifact", "docs/schema.sql",
        "--artifact", "https://example.com/pr/12",
        "--task-id", "PROJ-42",
        "--needs-decision", "Approve index rename?",
        "--json",
    )
    assert r1.returncode == 0, r1.stderr
    m1 = json.loads(r1.stdout)
    assert m1["id"] == 1
    assert m1["from_agent"] == "worker-a"
    assert m1["to_agent"] == "worker-b"
    assert len(m1["summary"]) == 140 and m1["summary"].endswith("…")
    assert m1["artifacts"] == ["docs/schema.sql", "https://example.com/pr/12"]
    assert m1["needs_decision"] == "Approve index rename?"
    assert "# Migration Plan" in m1["body"]

    # 2. Peer-to-peer reply via --stdin + nested reply
    r2 = _run_bus(
        "send",
        "--to", "worker-a",
        "--state", "working",
        "--summary", "Ack, reviewing index",
        "--stdin",
        "--reply-to", "1",
        "--json",
        stdin_text="Full review notes\nLine 2",
        extra_env={"REX_TRACK_NAME": "worker-b"},
    )
    assert r2.returncode == 0
    m2 = json.loads(r2.stdout)
    assert m2["from_agent"] == "worker-b"
    assert m2["reply_to"] == 1
    assert m2["body"] == "Full review notes\nLine 2"

    r3 = _run_bus(
        "send",
        "--to", "worker-b",
        "--state", "done",
        "--summary", "Index merged",
        "--reply-to", "2",
        "--json",
    )
    assert r3.returncode == 0

    # 3. Broadcast message reaches both worker-b and chief inboxes
    rb = _run_bus(
        "send",
        "--to", "broadcast",
        "--state", "info",
        "--summary", "Staging freeze at 17:00 UTC",
        "--from", "chief",
        "--json",
    )
    assert rb.returncode == 0

    # 4. Thread from middle message (#2) returns full chronological chain (#1 -> #2 -> #3)
    rt = _run_bus("thread", "2", "--json")
    assert rt.returncode == 0
    chain = json.loads(rt.stdout)
    assert [m["id"] for m in chain] == [1, 2, 3]

    # 5. Inbox includes broadcast and marks read cleanly
    ri = _run_bus("inbox", "--for", "worker-b", "--unread", "--json")
    assert ri.returncode == 0
    wb_msgs = json.loads(ri.stdout)
    assert [m["id"] for m in wb_msgs] == [1, 3, 4]

    ri_chief = _run_bus("inbox", "--for", "chief", "--unread", "--json")
    assert [m["id"] for m in json.loads(ri_chief.stdout)] == [4]

    # 6. Read single message with --mark-read + missing message exits 1
    rr = _run_bus("read", "1", "--mark-read", "--json")
    assert rr.returncode == 0
    assert json.loads(rr.stdout)["read_at"] is not None
    assert _run_bus("read", "999").returncode == 1

    # 7. Stats reflects recipient & state breakdowns
    rs = _run_bus("stats", "--json")
    assert rs.returncode == 0
    stats = json.loads(rs.stdout)
    assert stats["total"] == 4
    assert stats["unread"] == 3
    assert stats["by_recipient"]["worker-b"] == {"total": 2, "unread": 1}
    assert stats["by_recipient"]["broadcast"] == {"total": 1, "unread": 1}


def test_rex_bus_hook_stdin_silent_when_empty_and_emits_context(tmp_path: Path) -> None:
    db_path = tmp_path / "bus.db"
    env = {**os.environ, "REX_BUS_DB": str(db_path), "REX_TRACK_NAME": "worker-x"}

    # Empty inbox -> silent exit 0
    p_empty = subprocess.run(
        [sys.executable, str(BUS_SCRIPT), "hook-stdin"],
        input=json.dumps({"hook_event_name": "UserPromptSubmit", "cwd": "/tmp/demo"}),
        text=True,
        capture_output=True,
        env=env,
        check=True,
    )
    assert p_empty.stdout == ""

    # Malformed stdin JSON with no messages -> still silent exit 0
    p_bad = subprocess.run(
        [sys.executable, str(BUS_SCRIPT), "hook-stdin"],
        input="{broken-json",
        text=True,
        capture_output=True,
        env=env,
        check=True,
    )
    assert p_bad.stdout == ""

    # Deliver direct + broadcast messages for worker-x
    bus_mod.send_message(
        to_agent="worker-x",
        from_agent="chief",
        state="steer",
        summary="Switch test target to staging",
        body="Full instructions\nStep 1\nStep 2",
        needs_decision="Confirm port 8443?",
        db_path=db_path,
    )
    bus_mod.send_message(
        to_agent="broadcast",
        from_agent="worker-y",
        state="info",
        summary="Lockfile updated on main",
        db_path=db_path,
    )

    p_hit = subprocess.run(
        [sys.executable, str(BUS_SCRIPT), "hook-stdin"],
        input=json.dumps({"hook_event_name": "UserPromptSubmit", "cwd": "/tmp/demo"}),
        text=True,
        capture_output=True,
        env=env,
        check=True,
    )
    payload = json.loads(p_hit.stdout)
    hook_out = payload["hookSpecificOutput"]
    assert hook_out["hookEventName"] == "UserPromptSubmit"
    ctx = hook_out["additionalContext"]
    assert "Unread rex-bus messages for worker-x (2):" in ctx
    assert "[rex-bus #1 chief:steer] Switch test target to staging" in ctx
    assert "decision: Confirm port 8443?" in ctx
    assert "(run: rex-bus read 1)" in ctx
    assert "[rex-bus #2 worker-y:info] Lockfile updated on main" in ctx

    # Second call is silent because messages were marked read
    p_after = subprocess.run(
        [sys.executable, str(BUS_SCRIPT), "hook-stdin"],
        input=json.dumps({"hook_event_name": "UserPromptSubmit"}),
        text=True,
        capture_output=True,
        env=env,
        check=True,
    )
    assert p_after.stdout == ""


def test_ping_chief_to_bus_to_bridge_1line_doorbell_and_no_tail_dump(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    db_path = tmp_path / "bus.db"
    spool = tmp_path / "ping_queue.jsonl"
    body_file = tmp_path / "report.md"
    body_file.write_text("## Full Report\nLine 1\nLine 2\nTraceback details\n", encoding="utf-8")

    monkeypatch.setenv("REX_BUS_DB", str(db_path))
    monkeypatch.setattr(ping_mod, "_resolve_chief", lambda _t: ("session:1", "block:chief"))
    monkeypatch.setattr(ping_mod, "_chief_state", lambda _s, _b: "working")
    monkeypatch.setattr(ping_mod, "_rex_run", lambda args, timeout=10: None)

    # 1. rex-ping-chief writes full envelope + emits OSC 7501 carrying bus#1 + <=120-char summary
    rc = ping_mod.main([
        "--from", "track-api",
        "--state", "done",
        "--body-file", str(body_file),
        "--artifact", "commit:9f8e7d6",
        "--needs-decision", "Merge PR #101?",
        "--osc-stdout",
        "--json",
        "All 84 integration tests passed on staging",
    ])
    assert rc == 0
    raw_out = capsys.readouterr().out
    osc_end = raw_out.index("\x1b\\") + 2
    osc_seq = raw_out[:osc_end]
    res = json.loads(raw_out[osc_end:])

    fields = _decode_osc(osc_seq)
    assert fields["state"] == "done"
    assert fields["id"] == "ping"
    osc_msg = base64.b64decode(fields["msg"]).decode("utf-8")
    assert osc_msg.startswith("[rex-ping] bus#1 ")
    assert len(osc_msg) <= 145

    assert res["status"] == "queued"
    assert res["bus_id"] == 1
    assert res["text"] == "[rex-bus #1 track-api:done] All 84 integration tests passed on staging (run: rex-bus read 1)"

    stored = bus_mod.read_message(1, db_path=db_path)
    assert stored is not None
    assert stored["artifacts"] == ["commit:9f8e7d6"]
    assert stored["needs_decision"] == "Merge PR #101?"
    assert "Traceback details" in stored["body"]

    # 2. rex-chief-bridge receives OSC [rex-ping] bus#1 AND drains ping_queue.jsonl ->
    #    reuses bus#1 (no duplicate DB row!), delivers EXACTLY ONE 1-line doorbell when Chief settles!
    now = [100.0]
    client = _FakeRexClient(
        {"block:chief": "working", "block:w1": "working", "block:w2": "working"},
        active_wids={"window:w1"},  # focused on w1 — explicit ping still wakes Chief!
        focused_bids={"block:w1"},
        tails={"block:w2": ["ERROR line 1", "Stack trace line 2", "Secret multiline output"]},
    )
    eng = bridge_mod.BridgeEngine(
        chief_target="chief",
        client=client,
        inbox_path=tmp_path / "chief_inbox.jsonl",
        ping_queue_path=spool,
        bus_db_path=db_path,
        escalate_delay=10.0,
        clock=lambda: now[0],
    )
    eng.refresh_topology(seed_states=True)
    eng.handle_ndjson_line(_status_ev("session:1", "block:w1", "done", app="rex-ping", msg=osc_msg, record_id="ping"))
    eng.maybe_flush()
    assert client.deliveries == []  # Chief working

    client.states["block:chief"] = "done"
    eng.handle_ndjson_line(_status_ev("session:1", "block:chief", "done"))
    now[0] += 2.0
    eng.maybe_flush()
    now[0] += 1.6
    eng.maybe_flush()
    assert len(client.deliveries) == 1
    doorbell = client.deliveries[0][2]
    assert doorbell == "[rex-bus #1 track-api:done] All 84 integration tests passed on staging (run: rex-bus read 1)"
    assert "\n" not in doorbell
    assert bus_mod.get_stats(db_path=db_path)["total"] == 1  # reused bus#1, zero duplicate!

    # 3. Unfocused blocked pane (>10s) stores multiline tail in bus.db, injects ONLY 1-line doorbell
    client.deliveries.clear()
    client.states["block:w2"] = "blocked"
    eng.handle_ndjson_line(_status_ev("session:1", "block:w2", "blocked", kind="permission", msg="Approve deploy?"))
    now[0] += 11.0
    eng.maybe_flush()
    now[0] += 1.6
    eng.maybe_flush()
    assert len(client.deliveries) == 1
    esc_doorbell = client.deliveries[0][2]
    assert esc_doorbell == "[rex-bus #2 track-ui:blocked] Approve deploy? (run: rex-bus read 2)"
    assert "\n" not in esc_doorbell
    assert "Stack trace line 2" not in esc_doorbell
    assert "Secret multiline output" not in esc_doorbell
    esc_env = bus_mod.read_message(2, db_path=db_path)
    assert esc_env is not None
    assert "Stack trace line 2" in esc_env["body"]
    assert "Secret multiline output" in esc_env["body"]


def test_ping_chief_direct_delivery_dedups_against_bridge_osc(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    db_path = tmp_path / "bus.db"
    sent: list[list[str]] = []
    monkeypatch.setattr(ping_mod, "_resolve_chief", lambda _t: ("session:1", "block:chief"))
    monkeypatch.setattr(ping_mod, "_chief_state", lambda _s, _b: "idle")
    monkeypatch.setattr(ping_mod, "_capture_prompt_lines", lambda _s, _b, lines=15: list(_EMPTY_AGY_PROMPT))
    monkeypatch.setattr(ping_mod, "_rex_run", lambda args, timeout=10: sent.append(args))
    monkeypatch.setattr(ping_mod.time, "sleep", lambda _s: None)

    res = ping_mod.send_or_queue_ping(
        "Build finished",
        sender="track-api",
        state="done",
        bus_db_path=db_path,
        osc_tty="/nonexistent/tty",
    )
    assert res["status"] == "delivered"
    assert len(sent) == 2

    # Bridge later sees the corresponding OSC 7501 ping -> already claimed in doorbell_deliveries -> no duplicate!
    client = _FakeRexClient({"block:chief": "idle", "block:w1": "working"})
    eng = bridge_mod.BridgeEngine(
        chief_target="chief",
        client=client,
        inbox_path=tmp_path / "inbox.jsonl",
        bus_db_path=db_path,
    )
    eng.refresh_topology(seed_states=True)
    eng.handle_ndjson_line(
        _status_ev("session:1", "block:w1", "done", app="rex-ping", msg=res["osc_msg"], record_id="ping")
    )
    eng.maybe_flush()
    assert client.deliveries == []


def test_mode_b_silent_done_writes_to_bus_db_without_wakeup(tmp_path: Path) -> None:
    now = [100.0]
    db_path = tmp_path / "bus.db"
    client = _FakeRexClient({"block:chief": "idle", "block:w1": "working"})
    eng = bridge_mod.BridgeEngine(
        chief_target="chief",
        client=client,
        inbox_path=tmp_path / "chief_inbox.jsonl",
        bus_db_path=db_path,
        clock=lambda: now[0],
    )
    eng.refresh_topology(seed_states=True)
    eng.handle_ndjson_line(_status_ev("session:1", "block:w1", "done", app="pytest", msg="42 passed"))
    eng.maybe_flush()

    assert client.deliveries == []
    assert eng.inbox_logged_count == 1
    msgs = bus_mod.list_inbox(for_agent="chief", unread=True, db_path=db_path)
    assert len(msgs) == 1
    assert msgs[0]["from_agent"] == "track-api"
    assert msgs[0]["state"] == "done"
    assert msgs[0]["summary"] == "42 passed"


def test_spawn_track_exports_track_name_and_steer_bus_offload(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    db_path = tmp_path / "bus.db"
    monkeypatch.setenv("REX_BUS_DB", str(db_path))

    spawn_calls: list[list[str]] = []
    inspect_payload = {
        "windows": [
            {
                "window_id": "window:w1",
                "label": "track-api",
                "focused_block_id": "block:b1",
                "layers": [{"blocks": [{"block_id": "block:b1", "label": "shell", "creator_name": "com.superlogical.terminal"}]}],
            }
        ]
    }
    sent_cmds: list[list[str]] = []

    def fake_run_json(cmd: list[str], *, timeout: int = 12) -> Any:
        spawn_calls.append(cmd)
        if cmd[1:3] == ["ls", "--json"]:
            return {"sessions": [{"session_id": "session:1", "label": "main"}]}
        if "inspect" in cmd:
            return inspect_payload
        if "program_status" in cmd:
            return {"records": [{"state": "idle"}]}
        return {"window_id": "window:w1", "block_ids": ["block:b1"]}

    monkeypatch.setattr(spawn_mod, "_run_json", fake_run_json)
    monkeypatch.setattr(spawn_mod, "_run_text", lambda cmd, timeout=12: sent_cmds.append(cmd) or "")

    # 1. spawn_track exports REX_TRACK_NAME in both --env and wrapped shell
    spawn_mod.spawn_track(
        type("Args", (), {
            "anchor": "track-api", "repo": "/tmp", "cwd": None, "branch": None,
            "worktree": False, "host": None, "app": None, "agent": None,
            "session": "session:1", "focus": False, "no_keep_open": False,
            "auto_close": False, "notify_chief": False,
        })(),
        ["pytest", "-q"],
    )
    spawn_cmd = spawn_calls[-1]
    assert "REX_TRACK_NAME=track-api" in spawn_cmd
    assert "export REX_TRACK_NAME=track-api" in spawn_cmd[-1]

    # 2. Short single-line steer -> stays inline (does not write to bus.db)
    rc_short = spawn_mod.main(["--steer", "track-api", "Re-run unit tests", "--json"])
    assert rc_short == 0
    out_short = json.loads(capsys.readouterr().out)
    assert out_short["via_bus"] is False
    assert out_short["text"] == "[chief-steer] Re-run unit tests"
    assert not db_path.exists()

    # 3. Multiline steer -> offloads to bus.db and injects ONLY 1-line doorbell pointer
    sent_cmds.clear()
    multi = "Please apply two fixes:\n1. Add WAL retry\n2. Re-run pytest with 'quotes' and $VARS"
    rc_multi = spawn_mod.main(["--steer", "track-api", multi, "--json"])
    assert rc_multi == 0
    out_multi = json.loads(capsys.readouterr().out)
    assert out_multi["via_bus"] is True
    assert out_multi["bus_id"] == 1
    assert out_multi["text"] == "[chief-steer rex-bus #1] Run: rex-bus read 1 --mark-read"
    assert "\n" not in out_multi["text"]
    assert sent_cmds[0][-1] == "[chief-steer rex-bus #1] Run: rex-bus read 1 --mark-read"
    env1 = bus_mod.read_message(1, db_path=db_path)
    assert env1 is not None
    assert env1["to_agent"] == "track-api"
    assert env1["from_agent"] == "chief"
    assert env1["state"] == "steer"
    assert env1["body"] == multi

    # 4. >180 char single-line steer -> offloads automatically
    long_prompt = "Review the following migration plan carefully and verify all constraints: " + ("a" * 150)
    rc_long = spawn_mod.main(["--steer", "track-api", long_prompt, "--json"])
    assert rc_long == 0
    out_long = json.loads(capsys.readouterr().out)
    assert out_long["via_bus"] is True
    assert out_long["bus_id"] == 2
    assert out_long["text"] == "[chief-steer rex-bus #2] Run: rex-bus read 2 --mark-read"
    assert (bus_mod.read_message(2, db_path=db_path) or {})["body"] == long_prompt

    # 5. Short steer with explicit --via-bus -> offloads via bus and marks delivered_at so bridge won't double-ring
    rc_via = spawn_mod.main(["--steer", "track-api", "Short bus steer", "--via-bus", "--json"])
    assert rc_via == 0
    out_via = json.loads(capsys.readouterr().out)
    assert out_via["via_bus"] is True
    assert out_via["bus_id"] == 3
    assert out_via["text"] == "[chief-steer rex-bus #3] Run: rex-bus read 3 --mark-read"
    assert (bus_mod.read_message(3, db_path=db_path) or {})["delivered_at"] is not None


def test_rex_bus_v1_schema_migration_preserves_existing_rows(tmp_path: Path) -> None:
    db_path = tmp_path / "legacy_v1.db"
    conn = sqlite3.connect(str(db_path))
    conn.executescript(
        """
        CREATE TABLE messages (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            ts TEXT NOT NULL,
            from_agent TEXT NOT NULL,
            to_agent TEXT NOT NULL,
            task_id TEXT NOT NULL DEFAULT '',
            state TEXT NOT NULL,
            summary TEXT NOT NULL,
            body TEXT NOT NULL DEFAULT '',
            artifacts_json TEXT NOT NULL DEFAULT '[]',
            needs_decision TEXT NOT NULL DEFAULT '',
            reply_to INTEGER,
            read_at TEXT
        );
        INSERT INTO messages (ts, from_agent, to_agent, task_id, state, summary, body)
        VALUES ('2026-12-09T01:00:00Z', 'worker-a', 'chief', 'T-1', 'info', 'First report', 'Full body 1');
        INSERT INTO messages (ts, from_agent, to_agent, task_id, state, summary, body)
        VALUES ('2026-12-09T01:30:00Z', 'chief', 'worker-a', 'T-2', 'steer', 'Queued audit', 'Full body 2');
        """
    )
    conn.commit()
    conn.close()

    # Opening via v2 migrates in-place without losing rows #1 and #2
    m1 = bus_mod.read_message(1, db_path=db_path)
    m2 = bus_mod.read_message(2, db_path=db_path)
    assert m1 is not None and m1["summary"] == "First report" and m1["delivery_policy"] == "steer" and m1["delivered_at"] is None
    assert m2 is not None and m2["summary"] == "Queued audit" and m2["state"] == "steer" and m2["delivered_at"] is None

    conn = sqlite3.connect(str(db_path))
    tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
    conn.close()
    assert {"messages", "claims", "control", "doorbell_deliveries"}.issubset(tables)


def test_rex_bus_atomic_claims_contention_ttl_expiry_and_release(tmp_path: Path) -> None:
    db_path = tmp_path / "bus.db"
    t0 = 1_700_000_000.0

    # Concurrent race: 8 different workers attempt to claim the same resource -> exactly 1 wins!
    def _race(idx: int) -> tuple[bool, str]:
        ok, info = bus_mod.claim_resource(
            "repo:deploy-lock", owner=f"worker-{idx}", ttl=300, note=f"run-{idx}", db_path=db_path, now_ts=t0
        )
        return (ok, info["owner"])

    with concurrent.futures.ThreadPoolExecutor(max_workers=8) as pool:
        results = list(pool.map(_race, range(8)))
    winners = [owner for ok, owner in results if ok]
    assert len(winners) == 1
    holder = winners[0]
    other = "worker-other"

    # Contention by another agent fails cleanly with current holder info
    ok_other, info_other = bus_mod.claim_resource("repo:deploy-lock", owner=other, ttl=300, db_path=db_path, now_ts=t0 + 10)
    assert ok_other is False
    assert info_other["owner"] == holder
    assert info_other["acquired"] is False

    # Owner renewal extends TTL cleanly
    ok_renew, info_renew = bus_mod.claim_resource("repo:deploy-lock", owner=holder, ttl=600, note="renewed", db_path=db_path, now_ts=t0 + 50)
    assert ok_renew is True
    assert info_renew["note"] == "renewed"

    # Release by non-owner without --force fails; --force succeeds
    ok_rel_no, rel_no = bus_mod.release_resource("repo:deploy-lock", owner=other, force=False, db_path=db_path, now_ts=t0 + 60)
    assert ok_rel_no is False and rel_no["reason"] == "held_by_other"

    # Expired TTL allows automatic takeover by another agent
    ok_takeover, info_take = bus_mod.claim_resource("repo:deploy-lock", owner=other, ttl=60, db_path=db_path, now_ts=t0 + 700)
    assert ok_takeover is True
    assert info_take["owner"] == other

    # Active vs --all listing
    assert len(bus_mod.list_claims(include_expired=False, db_path=db_path, now_ts=t0 + 710)) == 1
    assert len(bus_mod.list_claims(include_expired=False, db_path=db_path, now_ts=t0 + 800)) == 0
    assert len(bus_mod.list_claims(include_expired=True, db_path=db_path, now_ts=t0 + 800)) == 1

    # CLI exit codes: 0 on acquire, 1 on contention, 0 on release
    env = {**os.environ, "REX_BUS_DB": str(db_path)}
    c1 = subprocess.run([sys.executable, str(BUS_SCRIPT), "claim", "gpu:0", "--owner", "a", "--ttl", "300", "--json"], text=True, capture_output=True, env=env, check=False)
    assert c1.returncode == 0 and json.loads(c1.stdout)["acquired"] is True
    c2 = subprocess.run([sys.executable, str(BUS_SCRIPT), "claim", "gpu:0", "--owner", "b", "--ttl", "300", "--json"], text=True, capture_output=True, env=env, check=False)
    assert c2.returncode == 1 and json.loads(c2.stdout)["owner"] == "a"
    r1 = subprocess.run([sys.executable, str(BUS_SCRIPT), "release", "gpu:0", "--owner", "b", "--json"], text=True, capture_output=True, env=env, check=False)
    assert r1.returncode == 1
    r2 = subprocess.run([sys.executable, str(BUS_SCRIPT), "release", "gpu:0", "--owner", "a", "--json"], text=True, capture_output=True, env=env, check=False)
    assert r2.returncode == 0 and json.loads(r2.stdout)["released"] is True


def test_enqueue_auto_deliver_on_done_and_spawn_track_enqueue(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    db_path = tmp_path / "bus.db"
    monkeypatch.setenv("REX_BUS_DB", str(db_path))

    # 1. rex-spawn-track --steer --enqueue while target is working -> queues in bus.db (exit 0, zero PTY injection)
    sent_cmds: list[list[str]] = []
    inspect_payload = {
        "windows": [{
            "window_id": "window:w1",
            "label": "track-api",
            "focused_block_id": "block:w1",
            "layers": [{"blocks": [{"block_id": "block:w1", "label": "shell", "creator_name": "com.superlogical.terminal"}]}],
        }]
    }

    def fake_run_json(cmd: list[str], *, timeout: int = 12) -> Any:
        if cmd[1:3] == ["ls", "--json"]:
            return {"sessions": [{"session_id": "session:1", "label": "work"}]}
        if "inspect" in cmd:
            return inspect_payload
        if "program_status" in cmd:
            return {"records": [{"state": "working"}]}
        return {}

    monkeypatch.setattr(spawn_mod, "_run_json", fake_run_json)
    monkeypatch.setattr(spawn_mod, "_run_text", lambda cmd, timeout=12: sent_cmds.append(cmd) or "")

    rc = spawn_mod.main(["--steer", "track-api", "Run staging smoke tests next", "--enqueue", "--json"])
    assert rc == 0
    out = json.loads(capsys.readouterr().out)
    assert out["steered"] is False
    assert out["queued"] is True
    assert out["bus_id"] == 1
    assert out["delivery_policy"] == "enqueue"
    assert sent_cmds == []
    m1 = bus_mod.read_message(1, db_path=db_path)
    assert m1 is not None and m1["delivery_policy"] == "enqueue" and m1["delivered_at"] is None

    # Queue a second message via rex-bus send --policy enqueue
    m2 = bus_mod.send_message(
        to_agent="track-api", from_agent="chief", state="info", delivery_policy="enqueue", summary="Second queued step", db_path=db_path
    )
    assert m2["id"] == 2

    # 2. Bridge observes track-api working -> done -> auto-delivers ONLY oldest (#1) once!
    now = [100.0]
    client = _FakeRexClient({"block:chief": "idle", "block:w1": "working"})
    eng = bridge_mod.BridgeEngine(
        chief_target="chief",
        client=client,
        inbox_path=tmp_path / "inbox.jsonl",
        bus_db_path=db_path,
        clock=lambda: now[0],
    )
    eng.refresh_topology(seed_states=True)
    client.states["block:w1"] = "done"
    eng.handle_ndjson_line(_status_ev("session:1", "block:w1", "done", msg="Batch complete"))
    now[0] += 1.6
    eng.maybe_flush()
    assert len(client.deliveries) == 1
    assert client.deliveries[0] == ("session:1", "block:w1", "[chief-steer rex-bus #1] Run: rex-bus read 1 --mark-read")
    assert (bus_mod.read_message(1, db_path=db_path) or {})["delivered_at"] is not None
    assert (bus_mod.read_message(2, db_path=db_path) or {})["delivered_at"] is None

    # Next done -> idle delivers #2 (never double-rings #1!)
    client.states["block:w1"] = "idle"
    eng.handle_ndjson_line(_status_ev("session:1", "block:w1", "idle"))
    now[0] += 1.6
    eng.maybe_flush()
    assert len(client.deliveries) == 2
    assert client.deliveries[1] == ("session:1", "block:w1", "[chief-steer rex-bus #2] Run: rex-bus read 2 --mark-read")

    # Subsequent working -> done has nothing left -> zero extra deliveries!
    now[0] += 30.0
    client.states["block:w1"] = "working"
    eng.handle_ndjson_line(_status_ev("session:1", "block:w1", "working"))
    client.states["block:w1"] = "done"
    eng.handle_ndjson_line(_status_ev("session:1", "block:w1", "done", msg="All done"))
    now[0] += 1.6
    eng.maybe_flush()
    assert len(client.deliveries) == 2


def test_rex_bus_pause_resume_global_and_per_tab_blocks_bridge_deliveries(tmp_path: Path) -> None:
    db_path = tmp_path / "bus.db"
    now = [100.0]
    client = _FakeRexClient(
        {"block:chief": "idle", "block:w1": "working", "block:w2": "working"},
        tails={"block:w1": ["tail w1"], "block:w2": ["tail w2"]},
    )
    eng = bridge_mod.BridgeEngine(
        chief_target="chief",
        client=client,
        inbox_path=tmp_path / "inbox.jsonl",
        bus_db_path=db_path,
        escalate_delay=10.0,
        clock=lambda: now[0],
    )
    eng.refresh_topology(seed_states=True)

    # Queue steers for both track-api and track-ui
    bus_mod.send_message(to_agent="track-api", from_agent="chief", state="steer", summary="Steer API", db_path=db_path)
    bus_mod.send_message(to_agent="track-ui", from_agent="chief", state="steer", summary="Steer UI", db_path=db_path)

    # Pause ONLY track-api -> track-api auto-delivery is blocked, while track-ui delivers normally!
    bus_mod.set_pause("track-api", paused=True, reason="maintenance", db_path=db_path)
    client.states["block:w1"] = "done"
    client.states["block:w2"] = "done"
    eng.handle_ndjson_line(_status_ev("session:1", "block:w1", "done", msg="API done"))
    eng.handle_ndjson_line(_status_ev("session:1", "block:w2", "done", msg="UI done"))
    now[0] += 1.6
    eng.maybe_flush()
    assert len(client.deliveries) == 1
    assert client.deliveries[0][1] == "block:w2"
    assert (bus_mod.read_message(1, db_path=db_path) or {})["delivered_at"] is None
    assert (bus_mod.read_message(2, db_path=db_path) or {})["delivered_at"] is not None

    # Resume track-api, then pause global 'all' -> blocks Chief alert doorbells too (still logs silently to bus.db!)
    bus_mod.set_pause("track-api", paused=False, db_path=db_path)
    bus_mod.set_pause("all", paused=True, reason="focus block", db_path=db_path)
    status = bus_mod.get_control_status(db_path=db_path)
    assert status["global_paused"] is True

    client.deliveries.clear()
    client.states["block:w2"] = "blocked"
    eng.handle_ndjson_line(_status_ev("session:1", "block:w2", "working"))
    eng.handle_ndjson_line(_status_ev("session:1", "block:w2", "blocked", msg="Approve push?"))
    now[0] += 11.0
    eng.maybe_flush()
    assert client.deliveries == []  # doorbell suppressed while paused!
    # Alert WAS still logged silently to bus.db
    chief_msgs = bus_mod.list_inbox(for_agent="chief", unread=True, db_path=db_path)
    assert any(m["state"] == "blocked" and "Approve push?" in m["summary"] for m in chief_msgs)

    # Resume global 'all' -> next track-api working -> done delivers queued steer #1 cleanly!
    bus_mod.set_pause("all", paused=False, db_path=db_path)
    client.states["block:w1"] = "working"
    eng.handle_ndjson_line(_status_ev("session:1", "block:w1", "working"))
    client.states["block:w1"] = "done"
    eng.handle_ndjson_line(_status_ev("session:1", "block:w1", "done", msg="API done 2"))
    now[0] += 1.6
    eng.maybe_flush()
    assert len(client.deliveries) == 1
    assert client.deliveries[0] == ("session:1", "block:w1", "[chief-steer rex-bus #1] Run: rex-bus read 1 --mark-read")

    # CLI pause / status / resume smoke
    env = {**os.environ, "REX_BUS_DB": str(db_path)}
    p1 = subprocess.run([sys.executable, str(BUS_SCRIPT), "pause", "all", "--reason", "quiet", "--json"], text=True, capture_output=True, env=env, check=True)
    assert json.loads(p1.stdout)["paused"] is True
    st = subprocess.run([sys.executable, str(BUS_SCRIPT), "status", "--json"], text=True, capture_output=True, env=env, check=True)
    assert json.loads(st.stdout)["control"]["global_paused"] is True
    p2 = subprocess.run([sys.executable, str(BUS_SCRIPT), "resume", "all", "--json"], text=True, capture_output=True, env=env, check=True)
    assert json.loads(p2.stdout)["paused"] is False


def test_prompt_guard_antigravity_claude_multiline_and_fail_closed() -> None:
    # 1. Clean empty Antigravity prompt box (even with ticking subagent status below) -> SAFE
    ok1, reason1, fp1 = bridge_mod.analyze_prompt_lines([
        "────────────────────────────────────────────────────",
        "> ",
        "────────────────────────────────────────────────────",
        "  ● Agent(worker: Sync)  Running command · 12s",
        "────────────────────────────────────────────────────",
        "? for shortcuts                          auto · chief",
    ])
    ok2, _, fp2 = bridge_mod.analyze_prompt_lines([
        "────────────────────────────────────────────────────",
        "> ",
        "────────────────────────────────────────────────────",
        "  ● Agent(worker: Sync)  Running command · 14s",
        "────────────────────────────────────────────────────",
        "? for shortcuts                          auto · chief",
    ])
    assert ok1 is True and reason1 == "empty_prompt"
    assert ok2 is True and fp1 == fp2  # ticking subagent timer below box does not starve settle!

    # 2. User typing in Antigravity prompt box -> UNSAFE
    ok_typing, r_typing, _ = bridge_mod.analyze_prompt_lines([
        "────────────────────────────────────────────────────",
        "> add tickets to jira for each of the scroll bugs. assign to me",
        "────────────────────────────────────────────────────",
        "? for shortcuts                          auto · chief",
    ])
    assert ok_typing is False and r_typing == "prompt_has_text"

    # 3. Multiline draft in prompt box (both text on line 1+2 and blank line 1 + text on line 2) -> UNSAFE
    for multi in (
        ["────────────────────────", "> first line", "  second line", "────────────────────────"],
        ["────────────────────────", ">", "  second line", "────────────────────────"],
    ):
        ok_m, r_m, _ = bridge_mod.analyze_prompt_lines(multi)
        assert ok_m is False and r_m in {"prompt_has_text", "prompt_multiline_draft"}

    # 4. Antigravity 'esc to cancel' active footer -> UNSAFE even if prompt box is empty
    ok_wk, r_wk, _ = bridge_mod.analyze_prompt_lines([
        "────────────────────────",
        ">",
        "────────────────────────",
        "esc to cancel                            auto · chief",
    ])
    assert ok_wk is False and r_wk == "tui_working"

    # 5. Claude Code ❯ prompt (empty vs typed)
    assert bridge_mod.analyze_prompt_lines(["────────────────────", "❯ ", "────────────────────"])[0] is True
    assert bridge_mod.analyze_prompt_lines(["some output", "❯ "])[0] is True
    assert bridge_mod.analyze_prompt_lines(["────────────────────", "❯ refactor auth", "────────────────────"])[0] is False
    assert bridge_mod.analyze_prompt_lines(["some output", "❯ refactor auth"])[0] is False

    # 6. Capture failure / empty / modal with no prompt -> FAIL CLOSED
    assert bridge_mod.analyze_prompt_lines(None)[0] is False
    assert bridge_mod.analyze_prompt_lines([])[0] is False
    assert bridge_mod.analyze_prompt_lines(["Allow Bash? (y/n)", "  1. Allow once", "  2. Deny"])[0] is False


def test_bridge_defers_while_chief_typing_notifies_once_and_delivers_when_empty(tmp_path: Path) -> None:
    db_path = tmp_path / "bus.db"
    now = [100.0]
    typing_prompt = [
        "────────────────────────────────────────────────────",
        "> add tickets to jira for each of the scroll bugs. assign to me",
        "────────────────────────────────────────────────────",
        "? for shortcuts                          auto · chief",
    ]
    client = _FakeRexClient(
        {"block:chief": "idle", "block:w1": "working"},
        prompts={"block:chief": typing_prompt},
    )
    eng = bridge_mod.BridgeEngine(
        chief_target="chief",
        client=client,
        inbox_path=tmp_path / "inbox.jsonl",
        bus_db_path=db_path,
        prompt_settle_seconds=1.5,
        defer_notify_after=30.0,
        clock=lambda: now[0],
    )
    eng.refresh_topology(seed_states=True)

    # Explicit ping arrives while user is actively typing in Chief -> MUST defer!
    env = bus_mod.send_message(to_agent="chief", from_agent="track-api", state="done", summary="Sprint finished", db_path=db_path)
    eng.handle_ndjson_line(_status_ev("session:1", "block:w1", "done", app="rex-ping", msg=f"[rex-ping] bus#{env['id']} Sprint finished", record_id="ping"))
    assert client.deliveries == []
    assert bus_mod.is_doorbell_sent(env["id"], db_path=db_path) is False
    assert len(eng.pending_alerts) == 1
    assert client.defer_notices == []

    # User leaves draft untouched for 25s -> still deferred, no defer notice yet
    now[0] += 25.0
    eng.maybe_flush()
    assert client.deliveries == []
    assert client.defer_notices == []

    # Crosses 30s threshold -> fires EXACTLY ONE out-of-band defer notification, still 0 PTY injections!
    now[0] += 10.0
    eng.maybe_flush()
    assert client.deliveries == []
    assert len(client.defer_notices) == 1
    assert "1 rex-bus ping waiting" in client.defer_notices[0][1]

    # Repeated polls at +60s and +90s NEVER spam a second notification for the same message!
    for _ in range(3):
        now[0] += 30.0
        eng.maybe_flush()
    assert client.deliveries == []
    assert len(client.defer_notices) == 1
    assert bus_mod.is_doorbell_sent(env["id"], db_path=db_path) is False

    # Capture failure fails closed too -> still deferred!
    client.prompts["block:chief"] = None
    now[0] += 2.0
    eng.maybe_flush()
    assert client.deliveries == []

    # User clears/submits draft -> prompt becomes clean empty `>` -> 1st clean capture settles, 2nd after 1.5s delivers ONCE!
    client.prompts["block:chief"] = list(_EMPTY_AGY_PROMPT)
    now[0] += 2.0
    eng.maybe_flush()
    assert client.deliveries == []  # 1st clean capture (settling)
    now[0] += 1.6
    eng.maybe_flush()
    assert len(client.deliveries) == 1
    assert client.deliveries[0][2] == "[rex-bus #1 track-api:done] Sprint finished (run: rex-bus read 1)"
    assert bus_mod.is_doorbell_sent(env["id"], db_path=db_path) is True
    assert eng.pending_alerts == []


def test_bridge_worker_enqueue_defers_while_typing_or_capture_fails(tmp_path: Path) -> None:
    db_path = tmp_path / "bus.db"
    now = [200.0]
    worker_draft = [
        "────────────────────────────────────────────────────",
        "> wait let me check this test first",
        "────────────────────────────────────────────────────",
        "? for shortcuts                          auto · track-api",
    ]
    client = _FakeRexClient(
        {"block:chief": "idle", "block:w1": "working"},
        prompts={"block:w1": worker_draft},
    )
    eng = bridge_mod.BridgeEngine(
        chief_target="chief",
        client=client,
        inbox_path=tmp_path / "inbox.jsonl",
        bus_db_path=db_path,
        prompt_settle_seconds=1.5,
        clock=lambda: now[0],
    )
    eng.refresh_topology(seed_states=True)
    m = bus_mod.send_message(
        to_agent="track-api", from_agent="chief", state="steer", delivery_policy="enqueue", summary="Run follow-up", db_path=db_path
    )

    # Worker finishes while user has unsent text in worker prompt -> MUST defer (delivered_at remains None!)
    client.states["block:w1"] = "done"
    eng.handle_ndjson_line(_status_ev("session:1", "block:w1", "done", msg="Step 1 complete"))
    now[0] += 5.0
    eng.maybe_flush()
    assert client.deliveries == []
    assert (bus_mod.read_message(m["id"], db_path=db_path) or {})["delivered_at"] is None

    # Capture failure -> fail closed, still deferred!
    client.prompts["block:w1"] = None
    now[0] += 2.0
    eng.maybe_flush()
    assert client.deliveries == []
    assert (bus_mod.read_message(m["id"], db_path=db_path) or {})["delivered_at"] is None

    # Worker prompt clears -> settles across 2 captures -> delivers ONCE and marks delivered_at!
    client.prompts["block:w1"] = list(_EMPTY_AGY_PROMPT)
    now[0] += 2.0
    eng.maybe_flush()
    assert client.deliveries == []
    now[0] += 1.6
    eng.maybe_flush()
    assert len(client.deliveries) == 1
    assert client.deliveries[0] == ("session:1", "block:w1", f"[chief-steer rex-bus #{m['id']}] Run: rex-bus read {m['id']} --mark-read")
    assert (bus_mod.read_message(m["id"], db_path=db_path) or {})["delivered_at"] is not None


def test_ping_chief_defers_to_spool_when_user_typing_or_capture_fails(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    sent: list[list[str]] = []
    spool = tmp_path / "ping_queue.jsonl"
    db_path = tmp_path / "bus.db"
    monkeypatch.setattr(ping_mod, "_resolve_chief", lambda _t: ("session:1", "block:chief"))
    monkeypatch.setattr(ping_mod, "_chief_state", lambda _s, _b: "idle")
    monkeypatch.setattr(ping_mod, "_rex_run", lambda args, timeout=10: sent.append(args))
    monkeypatch.setattr(ping_mod.time, "sleep", lambda _s: None)

    # 1. User typing in Chief while Chief OSC state is idle -> MUST spool, zero rex send calls!
    monkeypatch.setattr(
        ping_mod,
        "_capture_prompt_lines",
        lambda _s, _b, lines=15: ["────────────────────", "> drafting a long message", "────────────────────"],
    )
    res_typing = ping_mod.send_or_queue_ping(
        "Sprint complete", sender="track-api", state="done", queue_path=spool, bus_db_path=db_path, osc_tty="/nonexistent/tty"
    )
    assert res_typing["status"] == "queued"
    assert res_typing["defer_reason"] == "prompt_has_text"
    assert sent == []
    assert bus_mod.is_doorbell_sent(res_typing["bus_id"], db_path=db_path) is False

    # 2. Capture fails -> fail closed, MUST spool!
    monkeypatch.setattr(ping_mod, "_capture_prompt_lines", lambda _s, _b, lines=15: None)
    res_fail = ping_mod.send_or_queue_ping(
        "Second ping", sender="track-api", state="info", queue_path=spool, bus_db_path=db_path, osc_tty="/nonexistent/tty"
    )
    assert res_fail["status"] == "queued"
    assert res_fail["defer_reason"] == "capture_empty"
    assert sent == []



def test_send_and_read_write_plain_text_markdown_mirror(tmp_path: Path) -> None:
    """Every rex-bus send atomically mirrors `<state_dir>/messages/<id>.md` for direct 1ms read_file access."""
    bus_mod = _load_script("rex_bus_mirror", BUS_SCRIPT)
    db_path = tmp_path / "bus.db"
    env = bus_mod.send_message(
        to_agent="chief",
        from_agent="worker-z",
        state="done",
        summary="Finished trace audit",
        body="Full markdown report body line 1\n- finding A",
        artifacts=["tmp/report.md"],
        db_path=db_path,
    )
    mirror = Path(env["mirror_path"])
    assert mirror == tmp_path / "messages" / "1.md"
    assert mirror.exists()
    content = mirror.read_text(encoding="utf-8")
    assert "from: worker-z" in content
    assert "to: chief" in content
    assert "Finished trace audit" in content
    assert "Full markdown report body line 1" in content

    # Deleting mirror and calling read_message lazily backfills it
    mirror.unlink()
    got = bus_mod.read_message(1, db_path=db_path)
    assert got is not None
    assert Path(got["mirror_path"]).exists()


