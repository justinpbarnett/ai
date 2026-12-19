import ast
import sqlite3
import subprocess
import sys

import pytest

from rex_fixtures import bus_status_ev
from test_rex_bus import BRIDGE_SCRIPT, BUS_SCRIPT, _bus_cli, _join, _targets, bus_mod as bus
from test_shared_chat_bridge import FIRST, SECOND, WORKER, room as room


def test_parent_is_reserved():
    with pytest.raises(ValueError, match="Reserved handle"):
        bus.validate_handle("@Parent")
    assert bus.join_session(handle="parent", auto_suffix=True)["handle"] == "parent-1"


@pytest.mark.parametrize("parented", [True, False])
def test_cli_wakes_and_inbox(monkeypatch, parented):
    _join("chief-1", "chief")
    _join("lead")
    _join("child", parent="lead" if parented else None)
    monkeypatch.setenv("REX_SESSION_ID", "child")
    expected = "lead" if parented else "chief-1"
    for name in ("parent", "chief"):
        done = _bus_cli("send", "--to", name, "--state", "done", "--summary", "Ready")
        info = _bus_cli("send", "--to", name, "--summary", "Progress")
        chat = _bus_cli("say", f"@{name} check this")
        assert _targets(chat) == {expected}
        assert not _targets(info) and not info["doorbell"]
        if parented or name == "parent":
            assert done["to_agent"] == info["to_agent"] == "@" + expected
            assert _targets(done) == {expected} and not done["doorbell"]
        else:
            assert done["doorbell"] and not _targets(done)
            assert [m["id"] for m in bus.list_pending_chief_doorbells()] == [done["id"]]
    assert len(bus.list_inbox(session_id=expected)) == 6
    if parented:
        assert _bus_cli("inbox", "--for", "chief") == []
        with sqlite3.connect(bus.default_db_path()) as db:
            assert db.execute("SELECT COUNT(*) FROM doorbell_requests").fetchone() == (0,)
        assert not bus.list_inbox(session_id="chief-1")
        _join("chief-2", "chief")
        for name in ("chief-1", "chief-2"):
            assert _targets(_bus_cli("say", f"@{name} hello")) == {name}
        assert _targets(_bus_cli("say", "@chiefs hello")) == {"chief-1", "chief-2"}


@pytest.mark.parametrize("source", ["session", "track", "environment"])
def test_parent_precedence_and_mention_merging(monkeypatch, source):
    for name in ("session", "track", "environment"):
        _join(name)
    _join("child", parent_session_id="session" if source == "session" else None)
    if source != "environment":
        bus.set_track_meta("local:child", parent_handle="@track")
    monkeypatch.setenv("REX_PARENT_SESSION_ID", " environment ")
    monkeypatch.setenv("REX_SESSION_ID", "child")
    msg = bus.send_message(to_agent="chief", summary="@parent @chief", force_wake=True)
    assert msg["to_agent"] == "@" + source
    assert msg["mentions"] == [{"token": "@" + source, "force": True}]
    assert _targets(msg) == {source}


def test_block_only_parent_and_environment_isolation(monkeypatch):
    _join("chief-1", "chief")
    _join("lead")
    _join("child", parent="lead")
    monkeypatch.setenv("REX_BLOCK", "local:child")
    monkeypatch.setenv("REX_PARENT_HANDLE", "lead")
    assert _targets(bus.send_message(to_agent="@parent", from_agent="other", summary="Hi")) == {"lead"}
    assert _targets(bus.send_message(to_agent="@chief", summary="Hi", use_env=False)) == {"chief-1"}
    bridge = bus.send_message(to_agent="chief", from_agent="rex-bridge", summary="Hi", state="done")
    assert bridge["to_agent"] == "chief" and not bridge["doorbell"] and not _targets(bridge)


@pytest.mark.parametrize("status", ["left", "dead"])
def test_nearest_ancestor_and_reused_handle(status):
    _join("chief-1", "chief")
    _join("grand")
    _join("lead", parent="grand")
    _join("child", parent="@lead")
    bus.leave_session(session_id="lead", status=status)
    assert bus.resolve_session_or_fallback("@lead", fallback_to_chief=False)["session_id"] == "grand"
    bus.join_session(session_id="replacement", handle="lead")
    direct = bus.send_message(to_agent="@lead", target_session_id="lead", summary="Hi")
    assert _targets(direct) == {"grand"}
    assert _targets(bus.send_message(to_agent="@lead", summary="Hi")) == {"replacement"}
    for expected in ("grand", "chief-1"):
        msg = bus.send_message(to_agent="parent", summary="@chief", from_session_id="child")
        assert msg["to_agent"] == "@" + expected and _targets(msg) == {expected}
        assert msg["mentions"] == [{"token": "@lead", "fallback_note": "[fallback from departed @lead]"}]
        if expected == "grand":
            bus.leave_session(session_id="grand", status=status)
    with pytest.raises(ValueError, match="Target session is not active"):
        bus.send_message(to_agent="@lead", target_session_id="lead", summary="Hi")


def test_cycle_and_dangling_reference():
    _join("alpha", parent_session_id="beta")
    _join("beta", parent="alpha")
    for name in ("alpha", "beta"):
        bus.leave_session(session_id=name)
    assert bus.resolve_session_or_fallback("alpha") is None
    _join("chief-1", "chief")
    assert bus.resolve_session_or_fallback("alpha", fallback_to_chief=False) is None
    assert bus.resolve_session_or_fallback("alpha")["session_id"] == "chief-1"
    _join("child", parent_session_id="missing", parent_handle="@gone")
    msg = bus.send_message(to_agent="chief", state="done", from_session_id="child", summary="Hi")
    assert _targets(msg) == {"chief-1"}
    assert msg["mentions"] == [{"token": "@gone", "fallback_note": "[fallback from departed @gone]"}]


def test_join_parent_and_who(monkeypatch):
    lead = bus.join_session(session_id="id-lead", handle="lead", block_id="local:lead")
    monkeypatch.setenv("REX_PARENT_SESSION_ID", " id-lead ")
    inherited = _bus_cli("join", "--block", "local:auto", "--handle", "auto")
    assert (inherited["parent_session_id"], inherited["parent_handle"]) == ("id-lead", "lead")
    monkeypatch.setenv("REX_PARENT_SESSION_ID", "wrong")
    for name, ref in (("first", "@lead"), ("second", "id-lead")):
        child = _bus_cli("join", "--block", "local:" + name, "--handle", name, "--parent", ref)
        assert (child["parent_session_id"], child["parent_handle"]) == ("id-lead", "lead")
    _bus_cli("rename", "renamed", "--session-id", lead["session_id"])
    rows = {row["handle"]: row for row in _bus_cli("who")}
    assert rows["first"]["resolved_parent_handle"] == "renamed"
    assert rows["first"]["parent_handle"] == "lead"
    who = subprocess.check_output([sys.executable, BUS_SCRIPT, "who"], text=True)
    assert who.count("parent=@renamed") == 3 and "parent=-" in who
    with pytest.raises(ValueError, match="Parent session not found: missing"):
        bus.join_session(parent="missing")
    with pytest.raises(ValueError, match="Cannot set session as its own parent"):
        bus.join_session(session_id="id-lead", parent="@renamed")
    guarded = _join("self", parent_handle="@SELF", parent_session_id="self")
    assert not guarded["parent_session_id"] and not guarded["parent_handle"]


def _ping(room, text):
    room.engine.handle_ndjson_line(bus_status_ev("rex-a", WORKER, "done", app="rex-ping", msg="[rex-ping] " + text))


@pytest.mark.parametrize("kind", ["raw", "bus", "spool"])
def test_bridge_routes_worker_session_to_parent(room, kind, monkeypatch):
    bus.join_session(session_id="kid", role="worker", handle="astra-1", block_id=WORKER,
                     parent_session_id=room.second, rex_session="rex-a", window_label="astra-1")
    assert not bus.get_track_meta(WORKER)
    parent, route = room.engine._parent_route(WORKER)
    assert parent["session_id"] == route["target_session_id"] == room.second
    monkeypatch.setenv("REX_PARENT_SESSION_ID", room.first)
    if kind == "raw":
        _ping(room, "Ready")
    elif kind == "bus":
        msg = bus.send_message(to_agent="chief", summary="Ready", from_session_id="kid", state="done")
        drained = []
        monkeypatch.setattr(room.engine, "_drain_bus_chief_doorbells", lambda: drained.append(True))
        _ping(room, f"bus#{msg['id']}")
        assert drained == [True]
    else:
        item = {"block_id": WORKER, "label": "astra-1", "summary": "Ready", "idempotency_key": "ping"}
        assert room.engine._queue_spooled_ping(item)
        assert item["bus_id"] == 1 and item["text"] == "Ready"
        assert room.engine._queue_spooled_ping(item)
    wake, = bus.list_pending_session_mentions()
    assert wake["session_id"] == room.second and wake["summary"] == "Ready"
    assert not room.engine.pending_alerts and not bus.list_inbox(session_id=room.first)
    room.settle()
    assert [bid for _, bid, _ in room.deliveries] == [SECOND]


@pytest.mark.parametrize("by_handle", [False, True])
def test_bridge_falls_back_from_departed_non_chief(room, by_handle):
    _join("lead")
    bus.leave_session(session_id="lead")
    ref = {"parent_handle": "@lead"} if by_handle else {"parent_session_id": "lead"}
    bus.set_track_meta(WORKER, **ref)
    parent, route = room.engine._parent_route(WORKER)
    assert parent["session_id"] == room.first and route["fallback_to_chief"]
    if by_handle:
        assert route["to_agent"] == "@lead" and "target_session_id" not in route
    else:
        assert route["target_session_id"] == "lead"
    _ping(room, "Ready")
    wake, = bus.list_pending_session_mentions()
    assert wake["session_id"] == room.first and wake["fallback_note"] == "[fallback from departed @lead]"
    room.settle()
    assert [bid for _, bid, _ in room.deliveries] == [FIRST]
    assert "[fallback from departed @lead]" in room.deliveries[0][2]


@pytest.mark.parametrize("spooled", [False, True])
def test_bridge_recovers_unaddressed_chief_ping(room, spooled):
    # Simulate a legacy envelope published before any chief registered.
    for sid in (room.first, room.second):
        bus.leave_session(session_id=sid)
    msg = bus.send_message(to_agent="chief", from_agent="astra-1", summary="Ready", doorbell=False)
    assert not bus.has_message_mentions(msg["id"])
    _join("lead")
    bus.set_track_meta(WORKER, parent_session_id="lead")
    item = {"bus_id": msg["id"], "block_id": WORKER, "label": "astra-1", "text": "Ready",
            "idempotency_key": f"doorbell:{msg['id']}"}
    if spooled:
        assert room.engine._queue_spooled_ping(item)
    else:
        _ping(room, f"bus#{msg['id']}")
    assert _targets(msg) == {"lead"} and not room.engine.pending_alerts
    assert bus.read_message(msg["id"])["to_agent"] == "@lead"
    assert not bus.list_inbox(for_agent="chief")
    bus.mark_mention_delivered([msg["id"]], "lead")
    assert not room.engine._queue_spooled_ping(item)
    assert not room.engine.pending_alerts


def test_paused_parent_spool_retains_one_silent_message_until_resume(room):
    bus.set_track_meta(WORKER, parent_session_id=room.second)
    bus.set_pause("chief-2", paused=True)
    item = {"block_id": WORKER, "label": "astra-1", "summary": "Ready", "idempotency_key": "ping"}
    assert room.engine._queue_spooled_ping(item)
    assert room.engine._queue_spooled_ping(item)
    assert not bus.has_pending_mention_wake(item["bus_id"])
    bus.set_pause("chief-2", paused=False)
    assert not room.engine._queue_spooled_ping(item)
    room.settle()
    assert not room.deliveries
    assert [m["id"] for m in bus.list_inbox(session_id=room.second)] == [item["bus_id"]]


def test_bridge_sends_use_routes_and_ignore_ambient_environment():
    tree = ast.parse(BRIDGE_SCRIPT.read_text())
    host_wake = next(fn for fn in ast.walk(tree) if isinstance(fn, ast.FunctionDef) and fn.name == "detect_host_wake")
    host_nodes = set(ast.walk(host_wake))
    for call in ast.walk(tree):
        if not isinstance(call, ast.Call):
            continue
        name = call.func.attr if isinstance(call.func, ast.Attribute) else getattr(call.func, "id", None)
        if name not in {"send_message", "record_completion_once", "join_session"}:
            continue
        literals = {kw.arg: kw.value.value for kw in call.keywords if isinstance(kw.value, ast.Constant)}
        assert literals.get("use_env") is False, call.lineno
        if literals.get("to_agent") == "chief":
            assert call in host_nodes and literals.get("from_agent") == "rex-bridge", call.lineno
