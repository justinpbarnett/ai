import json
import os
import re
import sqlite3
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from rex_fixtures import BusClient
from test_rex_bus import BUS_SCRIPT, bus_mod as bus, ping_mod as ping, spawn_mod as spawn

REX_SESSION = "session:shared"
FIRST, PARENT, CHILD = "block:first", "block:parent", "block:child"


@pytest.fixture
def tabs(monkeypatch):
    for name, block in (("first", FIRST), ("parent", PARENT)):
        bus.join_session(session_id=name, handle="chief", role="chief", auto_suffix=True,
                         block_id=block, window_id=f"window:{name}", window_label="chief", rex_session=REX_SESSION)
    client = BusClient({FIRST: "idle", PARENT: "working"})
    sends = []
    monkeypatch.setattr(ping, "_chief_state", client.get_program_state)
    monkeypatch.setattr(ping, "_capture_prompt_lines", client.capture_prompt_lines)
    monkeypatch.setattr(ping, "_rex_run", sends.append)
    monkeypatch.setattr(ping.time, "sleep", lambda _: None)
    monkeypatch.setenv("REX_BLOCK", CHILD)
    monkeypatch.setenv("REX_PARENT_SESSION_ID", "parent")
    monkeypatch.setenv("REX_PARENT_HANDLE", "chief-2")
    return SimpleNamespace(client=client, sends=sends)


def notify(**kwargs):
    return ping.send_or_queue_ping("Finished", sender="worker", state="done", osc_tty="/nonexistent/tty", **kwargs)


def assert_delivery(tabs, result, block, session, handle):
    assert result["status"] == "delivered"
    assert result["chief_block_id"] == block
    assert result["target_session_id"] == session
    assert result["target_handle"] == handle
    mid = result["bus_id"]
    assert result["text"].startswith(f"[rex-bus #{mid} @worker -> @{handle} | done] ")
    assert tabs.sends == [
        ["send", "-s", REX_SESSION, "-b", block, result["text"]],
        ["send-key", "-s", REX_SESSION, "-b", block, "enter"],
    ]
    assert bus.read_message(mid)["to_agent"] == f"@{handle}"
    assert bus.is_doorbell_sent(mid)
    assert not bus.has_pending_mention_wake(mid)
    with sqlite3.connect(bus.default_db_path()) as db:
        assert db.execute("SELECT session_id, delivered_at IS NOT NULL FROM message_mentions WHERE message_id=?",
                          (mid,)).fetchall() == [(session, 1)]


def test_spawn_then_ping_renamed_parent(tabs, monkeypatch, tmp_path):
    monkeypatch.setenv("REX_BLOCK", PARENT)
    monkeypatch.setenv("REX_SESSION_ID", "parent")
    monkeypatch.delenv("REX_PARENT_SESSION_ID")
    monkeypatch.delenv("REX_PARENT_HANDLE")
    calls = []

    def create(cmd, **kwargs):
        calls.append(cmd)
        if cmd[1] == "ls":
            return {"sessions": [{"session_id": REX_SESSION, "label": "shared"}]}
        return {"window_id": "window:child", "block_ids": [CHILD]}

    monkeypatch.setattr(spawn, "_run_json", create)
    args = SimpleNamespace(anchor="worker", repo=str(tmp_path), session=REX_SESSION, notify_chief=True)
    result = spawn.spawn_track(args, ["true"])
    child_id = result["bus_session_id"]
    assert re.fullmatch(r"sess-[0-9a-f]{12}", child_id)
    session = bus.get_session(child_id)
    for row in (result, bus.get_track_meta(CHILD), session):
        assert row["parent_session_id"] == "parent"
        assert row["parent_handle"] == "chief-2"
        assert row["auto_close"] is True
    assert session["handle"] == "worker-1"
    assert session["role"] == "worker" and session["harness"] == "true"
    assert session["rex_session"] == REX_SESSION and session["block_id"] == CHILD
    assert session["window_id"] == "window:child" and session["cwd"] == str(tmp_path)
    cmd, = [c for c in calls if c[1:3] == ["window", "new"]]
    wrapper = cmd[-1]
    env = dict(cmd[i + 1].split("=", 1) for i, arg in enumerate(cmd) if arg == "--env")
    for key, value in (("REX_SESSION_ID", child_id), ("REX_PARENT_SESSION_ID", "parent"),
                       ("REX_PARENT_HANDLE", "chief-2")):
        assert env[key] == value
        assert f"export {key}={value};" in wrapper
    leave = f"rex-bus leave --session-id {child_id}"
    assert wrapper.rindex("rex-ping-chief --from worker") < wrapper.index(leave) < wrapper.index('exit "$rc"')

    bus.rename_session("rex-chat", session_id="parent")
    bus.touch_session_activity(session_id="first", now_ts=10**10)
    for key, value in env.items():
        monkeypatch.setenv(key, value)
    monkeypatch.setenv("REX_BLOCK", CHILD)
    delivered = notify(dedup_recent=True)
    assert_delivery(tabs, delivered, PARENT, "parent", "rex-chat")
    assert not bus.list_inbox(session_id="first")
    again = notify(dedup_recent=True)
    assert again["status"] == "deduped" and again["text"] == delivered["text"]
    assert again["target_session_id"] == "parent" and len(tabs.sends) == 2


@pytest.mark.parametrize("status", ["left", "dead"])
def test_departed_chief_fallback(tabs, status):
    bus.rename_session("rex-chat", session_id="parent")
    bus.leave_session(session_id="parent", status=status)
    result = notify()
    assert_delivery(tabs, result, FIRST, "first", "chief-1")
    assert "[fallback from departed @rex-chat]" in result["text"]


@pytest.mark.parametrize("reason", ["state_blocked", "prompt_has_text"])
def test_deferred_wake_stays_with_parent(tabs, reason):
    if reason == "state_blocked":
        tabs.client.states[PARENT] = "blocked"
    else:
        tabs.client.prompts[PARENT] = ["> typing"]
    result = notify()
    assert not tabs.sends and result["status"] == "queued" and result["defer_reason"] == reason
    assert not bus.is_doorbell_sent(result["bus_id"])
    wake, = bus.list_pending_session_mentions()
    assert wake["message_id"] == result["bus_id"] and wake["session_id"] == "parent"
    spool = Path(result["queue_path"])
    assert spool.name == "ping_queue.jsonl"
    entry = json.loads(spool.read_text())
    assert entry["target_session_id"] == result["target_session_id"] == "parent"
    assert entry["target_handle"] == result["target_handle"] == "chief-2"
    assert entry["text"] == result["text"]


@pytest.mark.parametrize("source", ["track", "session", "handle"])
def test_recover_parent_without_environment_id(tabs, monkeypatch, source):
    monkeypatch.delenv("REX_PARENT_SESSION_ID")
    if source != "handle":
        monkeypatch.delenv("REX_PARENT_HANDLE")
    if source == "track":
        bus.set_track_meta(CHILD, parent_session_id="parent")
    if source == "session":
        bus.join_session(session_id="child", block_id="child", handle="test-worker", parent_session_id="parent")
        monkeypatch.setenv("REX_SESSION_ID", "child")
    bus.touch_session_activity(session_id="first", now_ts=10**10)
    assert_delivery(tabs, notify(), PARENT, "parent", "chief-2")


def test_explicit_handle_and_session_self_ping(tabs, monkeypatch):
    monkeypatch.setenv("REX_SESSION_ID", "parent")
    with pytest.raises(ValueError, match="self-ping"):
        notify()
    assert_delivery(tabs, notify(chief_target="@chief-1"), FIRST, "first", "chief-1")


def test_unparented_ping_only_disambiguates_multiple_chiefs(tabs, monkeypatch):
    monkeypatch.delenv("REX_PARENT_SESSION_ID")
    monkeypatch.delenv("REX_PARENT_HANDLE")
    bus.touch_session_activity(session_id="first", now_ts=10**10)
    assert_delivery(tabs, notify(), FIRST, "first", "chief-1")
    bus.leave_session(session_id="first")
    monkeypatch.setattr(ping, "_resolve_chief", lambda target: (REX_SESSION, PARENT))
    result = notify()
    assert "target_session_id" not in result
    assert result["text"].startswith(f"[rex-bus #{result['bus_id']} worker:done]")
    assert bus.read_message(result["bus_id"])["to_agent"] == "chief"


@pytest.mark.parametrize("scope", ["chief-2", "session:chief-2", "role:chief", "worker"])
@pytest.mark.parametrize("during_settle", [False, True])
def test_paused_target_or_sender(tabs, monkeypatch, scope, during_settle):
    if during_settle:
        monkeypatch.setattr(ping.time, "sleep", lambda _: bus.set_pause(scope, paused=True))
    else:
        bus.set_pause(scope, paused=True)
    result = notify()
    assert result["defer_reason"] == "paused"
    assert not tabs.sends
    if scope == "session:chief-2":
        assert not bus.list_pending_session_mentions()


def test_caller_lookup_does_not_create_database():
    assert spawn._resolve_caller_session(None) == (None, None)
    assert not bus.default_db_path().exists()


def test_bare_shell_registration_by_caller_block(tabs, monkeypatch):
    monkeypatch.setenv("REX_BLOCK", PARENT)
    calls = []
    monkeypatch.setattr(spawn, "_run_json", lambda cmd, **kw: calls.append(cmd) or {"block_ids": ["child"]})
    result = spawn.spawn_track(SimpleNamespace(anchor="A_1", agent="shell"), [])
    child = bus.get_session(result["bus_session_id"])
    assert child["handle"] == "a-1" and not child["auto_close"]
    assert child["parent_session_id"] == "parent"
    cmd, = [c for c in calls if c[1:3] == ["window", "new"]]
    assert "--" not in cmd and f"REX_SESSION_ID={child['session_id']}" in cmd


@pytest.mark.parametrize("command,interrupt_ping,rc", [
    ("exit 0", False, 0), ("exit 7", False, 7), ('kill -TERM "$PPID"', False, 143), ("exit 0", True, 143),
])
def test_slot_cleanup_leaves_session(tmp_path, command, interrupt_ping, rc):
    (tmp_path / "rex-bus").symlink_to(BUS_SCRIPT)
    (tmp_path / "python3").symlink_to(sys.executable)
    if interrupt_ping:
        notifier = tmp_path / "rex-ping-chief"
        notifier.write_text('#!/bin/sh\nkill -TERM "$PPID"\n')
        notifier.chmod(0o700)
    bus.join_session(session_id="child", block_id="child", handle="test-worker")
    ok, slot = bus.claim_resource("gpu", owner="test-worker")
    assert ok
    wrapper = spawn.build_wrapped_shell(
        ["/bin/sh", "-c", command], anchor="test-worker", app="sh", local_slot="gpu",
        lease_epoch=slot["lease_epoch"], bus_session_id="child", notify_chief=True,
    )
    proc = subprocess.run(["/bin/sh", "-c", wrapper], env=dict(os.environ, PATH=str(tmp_path)), capture_output=True)
    assert proc.returncode == rc
    assert not bus.list_claims()
    assert bus.get_session("child")["status"] == "left"


def test_suffixed_worker_preserves_from_session_id_and_hooks_valid(tabs, monkeypatch):
    suffixed = bus.join_session(
        session_id="sess-suf", handle="worker-1", window_label="worker", block_id=CHILD, role="worker"
    )
    monkeypatch.setenv("REX_SESSION_ID", suffixed["session_id"])
    res = notify()
    msg = bus.read_message(res["bus_id"])
    assert msg is not None and msg["from_session_id"] == suffixed["session_id"]

    harness_dir = Path(__file__).resolve().parents[2]
    claude_hooks = json.loads((harness_dir / "claude" / "settings.json").read_text(encoding="utf-8"))["hooks"]
    start_cmds = [h["command"] for grp in claude_hooks["SessionStart"] for h in grp["hooks"]]
    end_cmds = [h["command"] for grp in claude_hooks["SessionEnd"] for h in grp["hooks"]]
    assert any("rex-bus join --harness claude" in c for c in start_cmds)
    assert any("rex-bus leave" in c for c in end_cmds)
    codex_hooks = json.loads((harness_dir / "codex" / "hooks.json").read_text(encoding="utf-8"))["hooks"]
    codex_start = [h["command"] for grp in codex_hooks["SessionStart"] for h in grp["hooks"]]
    assert any("rex-bus join --harness codex" in c for c in codex_start)
