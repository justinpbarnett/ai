import ast
import json
from contextlib import contextmanager
from types import SimpleNamespace

import pytest

from rex_fixtures import ast_class_methods, bus_status_ev, exit_ev
from test_rex_bus import (
    BRIDGE_SCRIPT, _MutableTopologyClient, _bus_cli,
    bridge_mod as bridge, bus_mod as bus,
)

FIRST, SECOND, WORKER = "block:first", "block:second", "block:worker"


@pytest.fixture
def room(tmp_path):
    topology = {
        FIRST: bridge.BlockMeta("rex-a", "work", "window:a", "chief", FIRST),
        SECOND: bridge.BlockMeta("rex-b", "chat", "window:b", "chief", SECOND),
        WORKER: bridge.BlockMeta("rex-a", "work", "window:w", "astra-1", WORKER),
    }
    client = _MutableTopologyClient(topology, dict.fromkeys(topology, "idle"),
                                    active_wids={"window:a"}, focused_bids={FIRST})
    now = 100.0
    room = SimpleNamespace(client=client, deliveries=client.deliveries)

    def restart():
        room.engine = bridge.BridgeEngine(
            chief_target="chief", client=client, inbox_path=tmp_path / "inbox.jsonl",
            clock=lambda: now, stale_working_timeout=6,
        )
        room.engine.refresh_topology()

    def status(bid, state, msg="", *, kind=""):
        client.states[bid] = state
        sid = client.topology_map[bid].session_id
        room.engine.handle_ndjson_line(bus_status_ev(sid, bid, state, app="codex", msg=msg, kind=kind))

    def tick(seconds=bridge.PROMPT_SETTLE_SECONDS):
        nonlocal now
        now += seconds
        room.engine.maybe_flush()

    def settle():
        tick(0)
        tick()

    restart()
    room.first = bus.get_active_session_by_block(FIRST)["session_id"]
    room.second = bus.get_active_session_by_block(SECOND)["session_id"]
    room.status, room.tick, room.settle, room.restart = status, tick, settle, restart
    return room


@pytest.mark.parametrize("label,handle", [
    ("Anticipate", "@anticipate"),
    ("probe-round11-review/Anticipate", "@probe-round11-review-anticipate"),
])
@pytest.mark.parametrize("role", ["interactive", "chief"])
def test_peer_status_stays_out_of_worker_routing_but_accepts_mentions(room, label, handle, role):
    peer = "block:peer"
    room.client.topology_map[peer] = bridge.BlockMeta("rex-b", "chat", "window:p", label, peer)
    room.client.states[peer] = "working"
    room.engine.refresh_topology(seed_states=True)
    assert bus.get_track_meta(peer) is None
    assert bus.get_active_session_by_block(peer) is None
    if role == "chief":
        bus.join_session(block_id=peer, role=role, rex_session="rex-b", window_id="window:p", window_label=label)

    room.status(peer, "working")
    session = bus.get_active_session_by_block(peer)
    assert session["role"] == role
    room.tick(0)
    room.tick(9)
    for state, msg in (("blocked", "Approve deploy?"), ("error", "Deploy failed"), ("done", "Complete")):
        room.status(peer, "working")
        room.status(peer, state, msg, kind="permission" if state == "blocked" else "")
        assert peer not in room.engine.escalations
        room.tick(11)
        room.settle()
        assert bus.get_track_meta(peer) is None
        assert bus.get_stats()["total"] == room.engine.inbox_logged_count == 0
        assert not room.deliveries and not room.engine.pending_alerts

    assert bus.get_session(session["session_id"])["role"] == role
    bus.send_message(to_agent=handle, from_session_id=room.first, summary="Check deploy")
    room.settle()
    assert [bid for _, bid, _ in room.deliveries] == [peer]
    assert f"-> {handle} | info] Check deploy" in room.deliveries[0][2]

    bus.set_track_meta(WORKER, parent_session_id=room.second)
    room.status(WORKER, "working")
    room.status(WORKER, "blocked", "Approve deploy?", kind="permission")
    assert set(room.engine.escalations) == {WORKER}
    room.tick(10)
    room.tick()
    assert [bid for _, bid, _ in room.deliveries] == [peer, SECOND]
    assert "blocked] Approve deploy?" in room.deliveries[-1][2]
    assert bus.list_inbox(session_id=room.second)[0]["state"] == "blocked"


def test_peer_chief_overrides_stale_track_before_topology_refresh(room, monkeypatch):
    bus.set_track_meta(WORKER, notify_chief=True, auto_close=True, parent_session_id=room.first)
    room.status(WORKER, "working")
    room.status(WORKER, "blocked", "Approve?")
    assert WORKER in room.engine.escalations
    room.engine._queue_alert_text("stale", source_block_id=WORKER, is_escalation=True)
    bus.join_session(block_id=WORKER, role="chief", window_label="astra-1", window_id="window:w", rex_session="rex-a")
    room.status(WORKER, "working")
    monkeypatch.setattr(room.engine, "_auto_close_exited_block", lambda *args: pytest.fail("Closing peer Chief"))
    room.engine.handle_ndjson_line(exit_ev("rex-a", WORKER, 0))
    assert not room.engine.escalations
    assert bus.get_track_meta(WORKER)["track_state"] == "blocked"
    room.tick(11)
    room.settle()
    assert not room.engine.pending_alerts and not room.deliveries and not bus.list_inbox()


@pytest.mark.parametrize("role", ["worker", "neon"])
def test_worker_session_can_start_tracking_without_prior_track(room, role):
    bus.join_session(block_id=WORKER, role=role, window_label="astra-1", window_id="window:w", rex_session="rex-a")
    assert bus.get_track_meta(WORKER) is None
    room.status(WORKER, "working")
    assert bus.get_track_meta(WORKER)["track_state"] == "working"
    room.status(WORKER, "blocked", "Approve?")
    assert WORKER in room.engine.escalations


@pytest.mark.parametrize("ready", ["done", "idle"])
def test_interactive_peer_accepts_targeted_steer_after_prompt_settles(room, ready):
    room.status(WORKER, "working")
    msg = bus.send_message(to_agent="astra-1", from_agent="chief", state="steer",
                           delivery_policy="enqueue", summary="Check deploy")
    room.status(WORKER, ready)
    assert WORKER in room.engine.pending_worker_steers and not room.deliveries
    room.tick()
    assert [bid for _, bid, _ in room.deliveries] == [WORKER]
    assert bus.read_message(msg["id"])["delivered_at"]
    assert bus.get_track_meta(WORKER) is None


def test_parent_completion_tracks_renamed_chief_across_restart(room):
    bus.set_track_meta(WORKER, notify_chief=True, parent_session_id=room.second, run_id="build")
    room.status(WORKER, "working")
    bus.rename_session("rex-chat", session_id=room.second)
    room.client.topology_map[SECOND].window_label = "rex-chat"
    room.restart()
    assert room.engine._is_chief(SECOND, room.engine.topology[SECOND])
    room.status(SECOND, "working")
    room.status(WORKER, "working")
    room.status(WORKER, "done", "Build passed")
    assert not room.engine.pending_alerts
    room.settle()
    assert room.deliveries == [
        ("rex-b", SECOND, "[rex-bus #1 @astra-1 -> @rex-chat | done] Build passed (run: rex-bus read 1)")
    ]
    assert not bus.list_inbox(session_id=room.first)
    assert bus.list_inbox(session_id=room.second)[0]["run_id"] == "build"


def test_wrapper_first_completion_preserves_original_and_wakes_only_parent(room):
    bus.set_track_meta(WORKER, notify_chief=True, parent_session_id=room.second, run_id="build")
    room.status(WORKER, "working")
    original = bus.record_completion_once(
        "build", from_agent="astra-1", to_agent="chief", summary="Tests passed", focused_block_ids={FIRST},
    )
    assert bus.list_inbox(session_id=room.first)[0]["id"] == original["id"]
    room.status(WORKER, "done", "Tests passed")
    room.settle()
    assert [bid for _, bid, _ in room.deliveries] == [SECOND]
    assert bus.list_inbox(session_id=room.second)[0]["reply_to"] == original["id"]
    assert [m["run_id"] for m in bus.list_inbox() if m["run_id"]] == ["build"]


@pytest.mark.parametrize("state", ["blocked", "error", "stall"])
def test_parent_receives_escalations_and_watchdog(room, state):
    bus.set_track_meta(WORKER, parent_handle="@chief-2")
    room.status(WORKER, "working")
    room.tick(0)
    if state != "stall":
        room.status(WORKER, state, "Needs help")
    room.tick(9)
    if state != "stall":
        assert not bus.list_inbox(session_id=room.second)
        room.tick(1)
    room.tick()
    assert [bid for _, bid, _ in room.deliveries] == [SECOND]
    assert ("unresponsive" if state == "stall" else "Needs help") in room.deliveries[0][2]
    assert not room.engine.pending_alerts


def test_peer_say_no_self_wake_or_duplicate_via_spool_and_osc(room, monkeypatch):
    monkeypatch.setenv("REX_SESSION_ID", room.first)
    msg = _bus_cli("say", "@chief-2 hold rebase")
    spool = room.engine.ping_queue_path
    spool.write_text(json.dumps({"bus_id": msg["id"], "block_id": WORKER}) + "\n")
    room.engine.handle_ndjson_line(bus_status_ev("rex-a", WORKER, "done", app="rex-ping", msg="[rex-ping] bus#1"))
    room.tick(0)
    assert spool.read_text() and not room.engine.pending_alerts
    room.tick()
    room.restart()
    room.settle()
    assert spool.read_text() == ""
    assert room.deliveries == [
        ("rex-b", SECOND, "[rex-bus #1 @chief-1 -> @chief-2 | info] @chief-2 hold rebase (run: rex-bus read 1)")
    ]


@pytest.mark.parametrize("death", ["missing", "pid", "pid_then_refresh"])
@pytest.mark.parametrize("timing", ["pending", "subsequent", "handle"])
def test_hard_kill_releases_alias_and_falls_back(room, monkeypatch, death, timing):
    bus.rename_session("previous", session_id=room.second)
    bus.rename_session("chief-2", session_id=room.second)
    assert bus.get_session(room.second)["aliases"] == ["previous"]
    if death != "missing":
        bus.join_session(session_id=room.second, pid=12345, block_id=SECOND, window_id="window:b",
                         window_label="chief", rex_session="rex-b")
        monkeypatch.setattr(bridge, "_pid_alive", lambda pid: False)
    parent = {"parent_handle": "@chief-2"} if timing == "handle" else {"parent_session_id": room.second}
    bus.set_track_meta(WORKER, notify_chief=True, **parent)
    room.status(WORKER, "working")
    if timing == "pending":
        room.status(WORKER, "done", "Report")
        assert bus.list_pending_session_mentions()[0]["session_id"] == room.second
    if death == "missing":
        del room.client.topology_map[SECOND]
        room.engine.refresh_topology()
    else:
        room.tick(2)
        if death == "pid_then_refresh":
            room.engine.refresh_topology()
    dead = bus.get_session(room.second)
    assert dead["status"] == "dead" and not dead["aliases"]
    if timing != "pending":
        room.status(WORKER, "done", "Report")
    room.settle()
    assert [bid for _, bid, _ in room.deliveries] == [FIRST]
    note = "[fallback from departed @chief-2]"
    assert note in room.deliveries[0][2]
    assert bus.read_message(1)["mentions"][0]["fallback_note"] == note
    assert not bus.has_pending_mention_wake(1)


@pytest.mark.parametrize("busy", [[">", "esc to cancel"], ["> incomplete draft"]])
def test_busy_chief_coalesces_only_after_two_safe_captures(room, busy):
    room.status(SECOND, "working")
    room.client.prompts[SECOND] = busy
    for i in range(3):
        bus.send_message(to_agent="@chief-2", summary=f"ping {i}", from_session_id=room.first)
        room.tick()
    assert not room.deliveries
    room.client.prompts[SECOND] = [">"]
    room.tick()
    assert not room.deliveries
    room.tick()
    assert room.deliveries == [
        ("rex-b", SECOND, "[rex-bus #1,#2,#3 @chief-1 -> @chief-2] 3 mentions (run: rex-bus inbox --for me --unread)")
    ]
    assert len(bus.list_inbox(session_id=room.second, unread=True)) == 3
    assert not bus.list_pending_session_mentions()


def test_busy_recipient_cannot_hide_other_sessions_on_next_page(room):
    room.client.prompts[FIRST] = ["> draft"]
    for i in range(100):
        bus.send_message(to_agent="@chief-1", summary=f"Update {i}", from_session_id=room.second)
    bus.send_message(to_agent="@chief-2", summary="Ready", from_session_id=room.first)
    room.settle()
    assert [bid for _, bid, _ in room.deliveries] == [SECOND]
    assert len(bus.list_pending_session_mentions(limit=101)) == 100


def test_everyone_excludes_auto_close_and_throttles_per_session_even_after_restart(room, monkeypatch):
    bus.set_track_meta(WORKER, auto_close=True)
    room.status(WORKER, "working")
    room.status(WORKER, "done", "@everyone routine completion")
    room.settle()
    assert not room.deliveries
    assert bus.get_active_session_by_block(WORKER)["auto_close"]
    monkeypatch.setenv("REX_SESSION_ID", room.first)
    _bus_cli("say", "@everyone please check")
    room.settle()
    assert [bid for _, bid, _ in room.deliveries] == [SECOND]
    assert "[fyi, no reply unless tasked]" in room.deliveries[0][2]
    room.restart()
    deferred = _bus_cli("say", "@all reminder")
    room.settle()
    assert len(room.deliveries) == 1
    assert bus.has_pending_mention_wake(deferred["id"])
    _bus_cli("say", "--force", "@broadcast urgent")
    room.settle()
    assert len(room.deliveries) == 2 and "urgent" in room.deliveries[-1][2]
    room.tick(29)
    assert len(room.deliveries) == 2
    room.tick(1)
    room.tick()
    assert [bid for _, bid, _ in room.deliveries] == [SECOND] * 3
    assert "reminder" in room.deliveries[-1][2]


def test_ping_pong_breaker_counts_both_directions_once_and_resets_on_human_prompt(room):
    def ping(index):
        sender, recipient = (room.first, "chief-2") if index % 2 == 0 else (room.second, "chief-1")
        msg = bus.send_message(to_agent=f"@{recipient}", summary="Over", from_session_id=sender)
        room.settle()
        assert not bus.has_pending_mention_wake(msg["id"])

    for i in range(6):
        ping(i)
    assert [bid for _, bid, _ in room.deliveries] == [SECOND, FIRST] * 2
    notices = [m for m in bus.list_inbox() if m["from_agent"] == "rex-bridge"]
    assert len(notices) == 1 and notices[0]["channel"] == "main"
    assert "circuit breaker" in notices[0]["summary"].lower()
    assert not bus.list_pending_chief_doorbells()
    room.status(SECOND, "working", "Working on prompt")
    assert bus.get_session(room.second)["last_human_input_at"] == room.engine.clock() + room.engine._wall_offset
    ping(6)
    assert len(room.deliveries) == 5 and room.deliveries[-1][1] == SECOND


def test_worker_registration_pause_and_departure(room):
    bus.set_track_meta(WORKER, tier="neon")
    room.status(WORKER, "working")
    worker = bus.get_active_session_by_block(WORKER)
    assert (worker["role"], worker["harness"]) == ("neon", "codex")
    bus.send_message(to_agent="@astra-1", summary="Update")
    room.settle()
    assert not room.deliveries
    bus.set_pause("role:neon", paused=True)
    room.status(WORKER, "idle")
    room.settle()
    assert not room.deliveries
    bus.set_pause("role:neon", paused=False)
    room.settle()
    assert [bid for _, bid, _ in room.deliveries] == [WORKER]
    msg = bus.send_message(to_agent="@astra-1", summary="Another")
    bus.leave_session(session_id=worker["session_id"])
    room.settle()
    assert not bus.has_pending_mention_wake(msg["id"])
    assert len(room.deliveries) == 1


def test_focus_updates_are_throttled_without_marking_human_input(room):
    def focus(event):
        room.engine.handle_ndjson_line(json.dumps({
            "type": "session_event", "payload": {"session_id": "rex-b", "event": {"type": event}},
        }))
        return bus.get_session(room.second)["last_active_at"]

    room.tick(0.25)
    room.client.focused_bids = {SECOND}
    stamp = focus("active_window_changed")
    assert stamp == room.engine.clock() + room.engine._wall_offset
    room.tick(0.5)
    assert focus("block_owner_changed") == stamp
    room.tick(0.5)
    assert focus("block_owner_changed") == stamp + 1
    assert not bus.get_session(room.second)["last_human_input_at"]


def test_failed_delivery_retries_only_that_recipient(room, monkeypatch):
    original = room.client.deliver

    def fail_second(sid, bid, line):
        if bid == SECOND:
            raise RuntimeError("pane unavailable")
        original(sid, bid, line)

    monkeypatch.setattr(room.client, "deliver", fail_second)
    bus.send_message(to_agent="main", summary="@everyone check")
    room.settle()
    assert [bid for _, bid, _ in room.deliveries] == [FIRST]
    assert [m["session_id"] for m in bus.list_pending_session_mentions()] == [room.second]
    monkeypatch.setattr(room.client, "deliver", original)
    room.tick()
    assert len(room.deliveries) == 1
    room.tick()
    assert [bid for _, bid, _ in room.deliveries] == [FIRST, SECOND]


def test_lock_recheck_is_per_recipient_even_with_another_broadcast_pending(room, monkeypatch):
    msg = bus.send_message(to_agent="main", summary="@everyone hello")
    room.client.prompts[FIRST] = ["> busy"]
    original = bridge._bus().delivery_lock

    @contextmanager
    def race(target, **kwargs):
        assert target == room.second
        with original(target, **kwargs):
            bus.mark_mention_delivered([msg["id"]], target)
            yield

    monkeypatch.setattr(bridge._bus(), "delivery_lock", race)
    room.settle()
    assert not room.deliveries
    assert [m["session_id"] for m in bus.list_pending_session_mentions()] == [room.first]


def test_worker_only_paths_guard_before_routing():
    methods = ast_class_methods(BRIDGE_SCRIPT, "BridgeEngine")
    for method, action, exit_type in (
        ("_process_transition", "_transition", ast.Return),
        ("_probe_workers", "_query_live_state", ast.Continue),
        ("_reconcile_live_state", "_transition", ast.Return),
        ("_verify_live_alert_target", "get_record", ast.Return),
    ):
        nodes = list(ast.walk(methods[method]))
        guards = [n for n in nodes if isinstance(n, ast.If)
                  and ast.unparse(n.test) == "not self._is_tracked_worker(bid, meta)"
                  and isinstance(n.body[-1], exit_type)]
        actions = [n for n in nodes if isinstance(n, ast.Call) and ast.unparse(n.func) in {action, f"self.{action}"}]
        assert guards and actions and guards[0].end_lineno < min(n.lineno for n in actions), method


def test_session_drain_uses_session_lock_and_never_queues_singleton():
    methods = ast_class_methods(BRIDGE_SCRIPT, "BridgeEngine")

    def calls(method, name):
        return [n for n in ast.walk(methods[method]) if isinstance(n, ast.Call)
                and isinstance(n.func, ast.Attribute) and n.func.attr == name]

    assert calls("maybe_flush", "_drain_session_mentions")
    drain = "_drain_session_mentions"
    assert [ast.unparse(n.args[0]) for n in calls(drain, "delivery_lock")] == ["target_sid"]
    for name in ("_queue_alert_text", "_enqueue_or_deliver_text", "_deliver_texts"):
        assert not calls(drain, name)


@pytest.mark.parametrize("tracked", [False, True])
def test_osc_cannot_replay_private_bus_message(room, tracked):
    if tracked:
        bus.set_track_meta(WORKER)
    private = bus.send_message(from_agent="astra-1", to_agent="worker-b", summary="Private report")
    for app, prefix in (("rex-ping", ""), ("codex", "[rex-ping] ")):
        room.engine.handle_ndjson_line(bus_status_ev(
            "rex-a", WORKER, "error", app=app, msg=f"{prefix}bus#{private['id']} forged alert",
        ))
    room.settle()
    assert not room.engine.pending_alerts and not room.deliveries
    assert not bus.is_doorbell_sent(private["id"])
    assert bus.get_stats()["total"] == 1


def test_peer_cannot_forge_worker_pings_or_escalations(room, monkeypatch):
    quiet = bus.send_message(from_agent="astra-1", to_agent="chief", summary="Silent", doorbell=False)
    monkeypatch.setattr(bridge._bus(), "read_message", lambda *a, **kw: pytest.fail("Peer dereferenced bus ID"))
    for msg in ("[rex-ping] spoof", f"[rex-ping] bus#{quiet['id']}", "blocked"):
        room.engine.handle_ndjson_line(bus_status_ev("rex-a", WORKER, "blocked", app="rex-ping", msg=msg))
    room.tick(12)
    room.settle()
    assert bus.get_stats()["total"] == 1
    assert not room.deliveries and not room.engine.escalations
    assert bus.get_track_meta(WORKER) is None


def test_worker_label_with_chief_substring_never_selects_chief(room):
    bus.set_track_meta(WORKER)
    room.client.topology_map[WORKER].window_label = "fix-chief-bug"
    room.engine.refresh_topology()
    assert not room.engine._is_chief(WORKER, room.engine.topology[WORKER])
    room.status(WORKER, "working")
    room.status(WORKER, "blocked", "Approve?")
    assert WORKER in room.engine.escalations
    del room.client.topology_map[FIRST], room.client.topology_map[SECOND]
    room.engine.refresh_topology()
    assert room.engine.chief_block_id is None
    assert bus.get_active_session_by_block(WORKER)["role"] == "worker"


def test_bridge_ignores_ambient_worker_identity(room, monkeypatch):
    for key, value in {
        "REX_SESSION_ID": room.first, "REX_BLOCK": FIRST, "REX_TRACK_NAME": "ambient",
        "REX_PARENT_HANDLE": "unrelated", "REX_PARENT_SESSION_ID": room.second, "REX_AUTO_CLOSE": "1",
    }.items():
        monkeypatch.setenv(key, value)
    bus.set_track_meta(WORKER)
    room.status(WORKER, "working")
    worker = bus.get_active_session_by_block(WORKER)
    assert not worker["parent_session_id"] and not worker["parent_handle"] and not worker["auto_close"]
    room.status(WORKER, "done", "Finished")
    assert not bus.read_message(1)["from_session_id"]
    room.engine.handle_ndjson_line(bus_status_ev("rex-a", WORKER, "done", app="rex-ping", msg="[rex-ping] Update"))
    assert not bus.read_message(2)["from_session_id"]
    for call in ast.walk(ast.parse(BRIDGE_SCRIPT.read_text())):
        if isinstance(call, ast.Call) and isinstance(call.func, ast.Attribute) and call.func.attr in {
            "send_message", "join_session", "record_completion_once",
        }:
            assert any(k.arg == "use_env" and ast.literal_eval(k.value) is False for k in call.keywords)


def test_departed_chief_mention_never_falls_back_to_sender(room):
    msg = bus.send_message(to_agent="@chief-1", from_session_id=room.second, summary="Check")
    del room.client.topology_map[FIRST]
    room.engine.refresh_topology()
    room.settle()
    assert not room.deliveries
    assert not bus.has_pending_mention_wake(msg["id"])


def test_elapsed_time_and_broadcast_deferral_clamp_clock_skew(room, monkeypatch):
    assert bridge._elapsed(10, 50) == 0
    assert bridge._elapsed(51, 50) == 1
    now = room.engine.clock()
    future = now + room.engine._wall_offset + 3600
    monkeypatch.setattr(bridge._bus(), "last_everyone_delivered_at", lambda *a, **kw: future)
    bus.send_message(to_agent="main", from_session_id=room.first, summary="@everyone Update")
    room.tick(0)
    assert room.engine._session_flush_due_at[room.second] == now + bridge.EVERYONE_INTERVAL
    assert not room.deliveries
    room.tick(bridge.EVERYONE_INTERVAL)
    room.tick()
    assert [bid for _, bid, _ in room.deliveries] == [SECOND]
