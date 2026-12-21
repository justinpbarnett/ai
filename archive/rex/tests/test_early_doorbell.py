import ast
import json
import sqlite3
import subprocess
import sys
from types import SimpleNamespace

import pytest

from rex_fixtures import BusClient, bus_status_ev
from test_rex_bus import (
    BRIDGE_SCRIPT, BUS_SCRIPT, PING_SCRIPT,
    bridge_mod as bridge, bus_mod as bus, ping_mod as ping,
)

SID, CHIEF, WORKER, LABEL = "session:1", "block:chief", "block:w1", "track-api"
RULE = "─" * 50
PROMPT = ["● Agent(checking tests)", RULE, ">", RULE, "? for shortcuts    /agents · 1 subagent(s)"]


def cli(*args):
    return json.loads(subprocess.check_output([sys.executable, BUS_SCRIPT, *args, "--json"], text=True))


def send(state, *flags):
    return cli("send", "--from", LABEL, "--to", "chief", "--state", state, "--summary", "Update", *flags)


@pytest.fixture
def scene(tmp_path):
    now = 100.0
    bus.init_db()
    bus.set_track_meta(WORKER, anchor=LABEL)
    client = BusClient({CHIEF: "working", WORKER: "working"}, prompts={CHIEF: PROMPT})

    def restart():
        scene.engine = bridge.BridgeEngine(chief_target="chief", client=client, inbox_path=tmp_path / "inbox.jsonl",
                                           clock=lambda: now)
        scene.engine.refresh_topology(seed_states=True)
        return scene.engine

    def poll(seconds=bridge.PROMPT_SETTLE_SECONDS):
        nonlocal now
        now += seconds
        scene.engine.maybe_flush()

    scene = SimpleNamespace(client=client, poll=poll, restart=restart)
    restart()
    return scene


@pytest.mark.parametrize(("state", "flags"), [
    ("done", ()), ("blocked", ()), ("error", ()), ("ping", ()), ("handoff", ()),
    ("info", ("--doorbell",)), ("info", ("--needs-decision", "Ship?")),
])
def test_send_while_both_panes_keep_working(scene, state, flags):
    message = send(state, *flags)
    engine = scene.engine
    scene.poll(0)
    assert engine._pending_bus_ids == {message["id"]}
    assert scene.client.deliveries == []
    assert engine.chief_state == engine.last_state[WORKER] == "working"
    engine.handle_ndjson_line(bus_status_ev(SID, CHIEF, "working"))
    scene.poll(bridge.PROMPT_SETTLE_SECONDS / 2)
    assert scene.client.deliveries == []
    scene.poll(bridge.PROMPT_SETTLE_SECONDS / 2)
    assert engine.chief_state == engine.last_state[WORKER] == "working"
    assert scene.client.deliveries == [(SID, CHIEF, f"[rex-bus #1 {LABEL}:{state}] Update (run: rex-bus read 1)")]
    assert message["doorbell"] is True
    assert bus.is_doorbell_sent(message["id"])


@pytest.fixture
def direct(scene, monkeypatch):
    calls = []
    monkeypatch.setattr(ping, "_resolve_chief", lambda _: (SID, CHIEF))
    monkeypatch.setattr(ping, "_chief_state", scene.client.get_program_state)
    monkeypatch.setattr(ping, "_capture_prompt_lines", scene.client.capture_prompt_lines)
    monkeypatch.setattr(ping, "_rex_run", calls.append)
    monkeypatch.setattr(ping.time, "sleep", calls.append)

    def request(state="ping"):
        return ping.send_or_queue_ping("Update", sender=LABEL, state=state,
                                       queue_path=scene.engine.ping_queue_path, osc_tty="/nonexistent/tty")

    return SimpleNamespace(request=request, calls=calls)


def test_direct_ping_while_working(scene, direct):
    result = direct.request("done")
    assert result["status"] == "delivered"
    assert result["chief_state"] == scene.engine.chief_state == "working"
    assert direct.calls == [
        bridge.PROMPT_SETTLE_SECONDS, ["send", "-s", SID, "-b", CHIEF, result["text"]],
        ping.SEND_ENTER_DELAY, ["send-key", "-s", SID, "-b", CHIEF, "enter"],
    ]


def test_silent_inbox_and_opt_out(scene):
    scene.client.states[WORKER] = "done"
    scene.engine.handle_ndjson_line(bus_status_ev(SID, WORKER, "done", msg="Routine completion"))
    assert scene.engine.inbox_logged_count == 1
    assert send("info")["doorbell"] is False
    assert send("done", "--no-doorbell")["doorbell"] is False
    assert bus.list_pending_chief_doorbells() == []
    assert [m["state"] for m in bus.list_inbox(for_agent="chief")] == ["done", "info", "done"]
    scene.poll()
    scene.poll()
    assert scene.client.deliveries == []


def test_restart_skips_historical_messages(scene):
    with sqlite3.connect(scene.engine.bus_db_path) as db:
        db.execute("DROP TABLE doorbell_requests")
        db.execute("""
            INSERT INTO messages(ts, from_agent, to_agent, state, summary)
            VALUES ('2026-01-01', 'worker', 'chief', 'error', 'Historical')
        """)
    scene.restart()
    scene.poll()
    scene.poll()
    assert bus.get_stats()["total"] == 1
    assert scene.client.deliveries == []
    send("done")
    scene.restart()
    scene.poll()
    scene.poll()
    assert scene.client.deliveries == [(SID, CHIEF, f"[rex-bus #2 {LABEL}:done] Update (run: rex-bus read 2)")]


def test_pending_query_and_idempotent_request_policy(tmp_path):
    missing_db = tmp_path / "missing.db"
    assert bus.list_pending_chief_doorbells(db_path=missing_db) == []
    assert not missing_db.exists()

    def insert(key, **kwargs):
        return bus.send_message(summary="Update", state="done", idempotency_key=key,
                                to_agent=kwargs.pop("to_agent", "Chief"), from_agent=kwargs.pop("from_agent", LABEL),
                                **kwargs)

    quiet = insert("quiet", doorbell=False)
    assert insert("quiet", doorbell=True) == quiet
    first = insert("first")
    assert insert("first", doorbell=False) == first
    bus.read_message(insert("read")["id"], mark_read=True)
    bus.mark_doorbell_sent(insert("sent")["id"])
    insert("other", to_agent="worker", doorbell=True)
    assert insert("bridge", from_agent="rex-bridge")["doorbell"] is False
    assert insert("self", from_agent="CHIEF")["doorbell"] is False
    last = insert("last")
    assert [m["id"] for m in bus.list_pending_chief_doorbells()] == [first["id"], last["id"]]
    assert [m["id"] for m in bus.list_pending_chief_doorbells(limit=1)] == [first["id"]]


@pytest.mark.parametrize("scope", ["all", "chief", LABEL])
def test_pause_drops_pending_and_missed_but_allows_new(scene, scope):
    send("done")
    scene.poll()
    assert scene.engine.pending_alerts
    cli("pause", scope)
    missed = send("blocked")
    scene.poll()
    assert not scene.engine.pending_alerts
    assert bus.list_pending_chief_doorbells() == []
    cli("resume", scope)
    assert bus.alert_suppressed(missed["id"])
    assert bus.list_pending_chief_doorbells() == []
    send("ping")
    scene.poll()
    scene.poll()
    assert scene.client.deliveries == [(SID, CHIEF, f"[rex-bus #3 {LABEL}:ping] Update (run: rex-bus read 3)")]


@pytest.mark.parametrize(("state", "prompt", "reason"), [
    ("working", [RULE, "> draft", RULE], "prompt_has_text"),
    ("working", [RULE, ">", "continued", RULE], "prompt_multiline_draft"),
    ("working", [RULE, ">", RULE, "esc to cancel"], "tui_working"),
    ("working", [RULE, "❯", RULE, "Esc to Interrupt"], "tui_working"),
    ("working", None, "capture_empty"),
    ("blocked", PROMPT, "state_blocked"),
])
def test_unsafe_chief_defers_both_paths_and_resets_settle(scene, direct, state, prompt, reason):
    send("error")
    scene.poll()
    scene.client.states[CHIEF] = state
    scene.client.prompts[CHIEF] = prompt
    scene.poll()
    result = direct.request()
    assert result["status"] == "queued" and result["defer_reason"] == reason
    assert direct.calls == []
    scene.poll()
    assert len(scene.engine.pending_alerts) == 2
    scene.client.states[CHIEF] = "working"
    scene.client.prompts[CHIEF] = PROMPT
    scene.poll()
    assert scene.client.deliveries == []
    scene.poll()
    assert len(scene.client.deliveries) == 1
    assert scene.client.deliveries[0][2].endswith(result["text"])
    assert bus.is_doorbell_sent(1) and bus.is_doorbell_sent(2)


@pytest.mark.parametrize("ready", ["done", "idle"])
def test_worker_steer_rechecks_live_state_even_after_ready_event(scene, ready):
    msg = bus.send_message(from_agent="chief", to_agent=LABEL, state="steer",
                           delivery_policy="enqueue", summary="Next task")
    scene.engine.handle_ndjson_line(bus_status_ev(SID, WORKER, ready))
    assert WORKER in scene.engine.pending_worker_steers
    scene.poll()
    scene.poll()
    scene.client.states[WORKER] = ready
    scene.poll()
    assert scene.client.deliveries == []
    scene.poll()
    assert scene.client.deliveries == [
        (SID, WORKER, f"[chief-steer rex-bus #{msg['id']}] Run: rex-bus read {msg['id']} --mark-read")
    ]


def osc(engine, msg):
    engine.handle_ndjson_line(bus_status_ev(SID, WORKER, "done", app="rex-ping", record_id="ping", msg=msg))


def test_spool_osc_bus_and_restart_deduplicate_by_message_id(scene, direct):
    first = send("handoff")
    scene.client.prompts[CHIEF] = ["> drafting"]
    queued = direct.request("handoff")
    assert queued["status"] == "queued"
    assert [m["id"] for m in bus.list_pending_chief_doorbells()] == [first["id"]]
    with scene.engine.ping_queue_path.open("a") as spool:
        spool.write(json.dumps({"bus_id": first["id"]}) + "\n")
    osc(scene.engine, queued["osc_msg"])
    scene.poll()
    scene.client.prompts[CHIEF] = PROMPT
    scene.poll()
    scene.poll()
    assert scene.engine.ping_queue_path.read_text() == ""
    restarted = scene.restart()
    osc(restarted, queued["osc_msg"])
    osc(restarted, f"[rex-ping] bus#{first['id']} Update")
    scene.poll()
    scene.poll()
    assert bus.get_stats()["total"] == 2
    assert len(scene.client.deliveries) == 1
    payload = scene.client.deliveries[0][2]
    assert payload.count("[rex-bus #1 ") == payload.count("[rex-bus #2 ") == 1


def test_direct_ping_owns_delivery_during_settle(scene, direct, monkeypatch):
    def during_sleep(seconds):
        if seconds == bridge.PROMPT_SETTLE_SECONDS:
            scene.poll()
            assert not scene.engine.pending_alerts

    monkeypatch.setattr(ping.time, "sleep", during_sleep)
    result = direct.request("ping")
    assert result["status"] == "delivered"
    osc(scene.engine, result["osc_msg"])
    scene.poll()
    scene.poll()
    assert scene.client.deliveries == []


@pytest.mark.parametrize("sender", ["CHIEF", CHIEF, "Director"])
def test_chief_sender_never_loops_through_bus_spool_or_osc(scene, sender):
    scene.engine.chief_target = "director"
    message = bus.send_message(from_agent=sender, to_agent="chief", summary="Self", doorbell=True)
    scene.engine.ping_queue_path.write_text(json.dumps({"bus_id": message["id"]}) + "\n")
    osc(scene.engine, f"[rex-ping] bus#{message['id']} Self")
    scene.poll()
    scene.poll()
    assert scene.engine.pending_alerts == []
    assert scene.client.deliveries == []


@pytest.mark.parametrize("change", ["blocked", "draft", "changed", "paused"])
def test_direct_ping_rechecks_after_settle(scene, direct, monkeypatch, change):
    def during_sleep(seconds):
        assert seconds == bridge.PROMPT_SETTLE_SECONDS
        if change == "blocked":
            scene.client.states[CHIEF] = "blocked"
        elif change == "paused":
            bus.set_pause(LABEL, paused=True)
        else:
            scene.client.prompts[CHIEF] = ["> typing"] if change == "draft" else ["❯"]

    monkeypatch.setattr(ping.time, "sleep", during_sleep)
    assert direct.request()["status"] == "queued"
    assert direct.calls == []


def test_chief_state_events_preserve_settle_until_blocked(scene):
    send("done")
    scene.poll()
    engine = scene.engine
    deadline = engine.flush_due_at
    assert deadline is not None
    scene.poll(0.5)
    for state in ("working", "idle"):
        engine.handle_ndjson_line(bus_status_ev(SID, CHIEF, state))
        assert engine.flush_due_at == deadline
        assert CHIEF in engine._prompt_stable
    engine.handle_ndjson_line(bus_status_ev(SID, CHIEF, "blocked"))
    assert engine.flush_due_at is None
    assert CHIEF not in engine._prompt_stable
    engine.handle_ndjson_line(bus_status_ev(SID, CHIEF, "done"))
    assert engine.flush_due_at == engine.clock() + bridge.SETTLE_SECONDS


def functions(node):
    return {item.name: item for item in node.body if isinstance(item, ast.FunctionDef)}


def calls(node):
    return [ast.unparse(item.func).split(".")[-1] for item in ast.walk(node) if isinstance(item, ast.Call)]


def test_chief_and_worker_prompt_guard_invariants():
    tree = ast.parse(BRIDGE_SCRIPT.read_text())
    engine = next(n for n in tree.body if isinstance(n, ast.ClassDef) and n.name == "BridgeEngine")
    methods = functions(engine)
    direct = functions(ast.parse(PING_SCRIPT.read_text()))
    flush = methods["_flush_pending_alerts_if_safe"]
    for fn in (functions(tree)["run_bridge"], flush, methods["_update_chief_state"],
               direct["send_or_queue_ping"], direct["_chief_prompt_safe"]):
        comparisons = [node for node in ast.walk(fn) if isinstance(node, ast.Compare)]
        # Only the previous state can mention working when scheduling a fresh settle.
        guards = [ast.unparse(node) for node in comparisons if ast.unparse(node.left) != "old"]
        assert any("'blocked'" in guard for guard in guards), fn.name
        assert not any("'working'" in guard for guard in guards), fn.name

    assert {"chief_prompt_is_safe_to_inject", "alert_suppressed"} <= set(calls(flush))
    assert {"_chief_prompt_safe", "is_paused"} <= set(calls(direct["send_or_queue_ping"]))
    assert calls(direct["_chief_prompt_safe"]).count("analyze_prompt_lines") == 2
    pane = methods["pane_prompt_is_safe_to_inject"]
    assert {"get_program_state", "analyze_prompt_lines"} <= set(calls(pane))
    assert "live_state == 'blocked'" in ast.unparse(pane)
    defaults = dict(zip((a.arg for a in pane.args.kwonlyargs), pane.args.kw_defaults, strict=True))
    assert ast.literal_eval(defaults["allow_working"]) is False
    assert "pane_prompt_is_safe_to_inject" in calls(methods["_try_deliver_worker_steer"])
    overrides = [(name, ast.literal_eval(n.value)) for name, fn in methods.items()
                 for n in ast.walk(fn) if isinstance(n, ast.keyword) and n.arg == "allow_working"]
    assert [(name, value) for name, value in overrides if value] == [("chief_prompt_is_safe_to_inject", True)]


def test_doorbell_poll_and_ownership_invariants():
    tree = ast.parse(BRIDGE_SCRIPT.read_text())
    engine = next(n for n in tree.body if isinstance(n, ast.ClassDef) and n.name == "BridgeEngine")
    methods = functions(engine)
    assert {"_drain_bus_chief_doorbells", "_drain_ping_spool"} <= set(calls(methods["maybe_flush"]))
    drain = methods["_drain_bus_chief_doorbells"]
    assert {"list_pending_chief_doorbells", "_doorbell_pending_or_sent", "_is_chief_sender",
            "alert_suppressed", "_queue_alert_text"} <= set(calls(drain))
    assert calls(drain).count("_is_paused") == 2
    for script in (engine, ast.parse(PING_SCRIPT.read_text())):
        writes = [n for n in ast.walk(script) if isinstance(n, ast.Call)
                  and isinstance(n.func, ast.Attribute) and n.func.attr == "send_message"]
        assert writes
        for write in writes:
            assert any(k.arg == "doorbell" and ast.literal_eval(k.value) is False for k in write.keywords)
    mailbox = functions(ast.parse(BUS_SCRIPT.read_text()))
    assert "kwargs.setdefault('doorbell', False)" in ast.unparse(mailbox["record_completion_once"])
    assert "doorbell_requests" in ast.unparse(mailbox["send_message"])
    query = ast.unparse(mailbox["list_pending_chief_doorbells"])
    for token in ("doorbell_requests", "doorbell_deliveries", "read_at", "paused", "skip_through_id"):
        assert token in query


@pytest.mark.parametrize("bad", [["bad"], "bad", 7, None])
def test_malformed_ndjson_is_ignored(scene, bad):
    engine = scene.engine
    engine.handle_ndjson_line(json.dumps(bad))
    engine.handle_ndjson_line(json.dumps({"type": "session_destroyed", "payload": bad}))
    for path in ("type", "payload", "payload.event", "payload.event.type", "payload.event.payload",
                 "payload.event.payload.payload", "payload.event.payload.payload.record"):
        event = json.loads(bus_status_ev(SID, WORKER, "blocked"))
        *parents, name = path.split(".")
        obj = event
        for key in parents:
            obj = obj[key]
        obj[name] = bad
        engine.handle_ndjson_line(json.dumps(event))
    for field in ("state", "msg", "kind", "app"):
        event = json.loads(bus_status_ev(SID, WORKER, "blocked"))
        event["payload"]["event"]["payload"]["payload"]["record"][field] = ["wrong type"]
        engine.handle_ndjson_line(json.dumps(event))
    assert not engine.escalations and engine.last_state[WORKER] == "working"


def test_spool_preserves_failed_legacy_ping_and_rejects_bad_types(scene, monkeypatch):
    spool = scene.engine.ping_queue_path
    legacy = {"label": LABEL, "text": "[rex-ping] Try again @alice", "bus_id": None}
    spool.write_text("".join(json.dumps(row) + "\n" for row in (
        dict(legacy, bus_id=True), dict(legacy, label=["bad"]), legacy,
    )))

    def unavailable(**kwargs):
        raise sqlite3.OperationalError("busy")

    with monkeypatch.context() as patch:
        patch.setattr(bridge._bus(), "send_message", unavailable)
        scene.engine._drain_ping_spool()
    retry = json.loads(spool.read_text())
    assert retry.pop("idempotency_key").startswith("spool:") and retry == legacy
    assert bus.get_stats()["total"] == 0
    scene.poll()
    scene.poll(0)
    assert json.loads(spool.read_text())["bus_id"] == 1
    scene.restart()
    scene.poll()
    scene.poll()
    assert not spool.read_text() and bus.get_stats()["total"] == 1
    assert len(scene.client.deliveries) == 1 and "Try again" in scene.client.deliveries[0][2]


def test_spool_atomic_write_failure_preserves_original(scene, monkeypatch):
    spool = scene.engine.ping_queue_path
    original = '{"bus_id":true}\n{"bus_id":null,"label":"worker","text":"Update"}\n'
    spool.write_text(original)

    write = bridge.rex_safety.atomic_write_text

    def disk_full(path, content, **kwargs):
        if json.loads(content)["bus_id"] is not None:
            raise OSError("disk full")
        write(path, content, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(bridge.rex_safety, "atomic_write_text", disk_full)
        scene.engine._drain_ping_spool()
    assert json.loads(spool.read_text())["bus_id"] is None
    assert bus.get_stats()["total"] == 1
    scene.restart()
    scene.poll()
    scene.poll()
    assert bus.get_stats()["total"] == len(scene.client.deliveries) == 1
    assert not spool.read_text()


CONTROLS = "\x1b[31m\x1b]52;c;hidden\x07\x9b0m\x00\x08\x07\u202e\u2066\u2028\u2029"


def test_terminal_controls_stripped_from_ping_bus_and_bridge(scene, direct):
    result = ping.send_or_queue_ping(
        f"Test{CONTROLS}passed", sender=f"worker{CONTROLS}one",
        queue_path=scene.engine.ping_queue_path, osc_tty="/nonexistent/tty",
    )
    stored = bus.read_message(result["bus_id"])
    assert (stored["from_agent"], stored["summary"]) == ("worker one", "Test passed")
    assert direct.calls[1][-1] == "[rex-bus #1 worker one:info] Test passed (run: rex-bus read 1)"
    assert result["osc_msg"] == "[rex-ping] bus#1 Test passed"
    scene.engine._queue_alert_text(f"Check{CONTROLS}deploy")
    scene.poll()
    scene.poll()
    assert scene.client.deliveries == [(SID, CHIEF, "Check deploy")]


def test_pane_tail_cannot_close_fence_or_add_mentions():
    event = bridge.WakeupEvent(SID, "work", LABEL, WORKER, "working", "error", "app", "Failed", "")
    tail = ["```", "@alice", "```", "``````"]
    body = bridge.format_alert_body(event, tail)
    assert body.splitlines()[-6:] == ["`" * 7, *tail, "`" * 7]
    assert not bus.extract_mentions(body)


def test_normalized_block_match_and_self_ping(scene, monkeypatch):
    uuid = "c62805a0-7163-4519-b53c-a7b8b0100857"
    monkeypatch.setenv("REX_BLOCK", uuid.upper())
    windows = [
        {"label": label, "layers": [{"blocks": [{"block_id": "block:" + key}]}]}
        for label, key in (("wrong", uuid + "0"), ("right", uuid))
    ]
    monkeypatch.setattr(ping, "_rex_json", lambda args: {"sessions": [{"session_id": SID}], "windows": windows})
    assert ping._default_from_label() == "right"
    assert ping._resolve_chief(uuid) == (SID, "block:" + uuid)
    with pytest.raises(ValueError, match="self-ping"):
        ping.send_or_queue_ping("Update", chief_target=uuid, queue_path=scene.engine.ping_queue_path)


def test_status_and_stop_reject_bad_pid_and_wrong_process(scene, monkeypatch, capsys):
    assert not bridge.rex_safety.is_pid_alive(0)
    path = bridge._state_dir()
    pid = path / "chief-bridge.pid"
    status = path / "chief-bridge.status.json"
    bridge._write_status(status, scene.engine, running=True)
    assert status.stat().st_mode & 0o777 == 0o600
    pid.write_text("0")
    assert not ping._bridge_is_running()
    for corrupt in (b"[]", b"{", b"\xff"):
        status.write_bytes(corrupt)
        assert bridge.cmd_status(as_json=True) == 0
        assert not json.loads(capsys.readouterr().out)["running"]
    pid.write_text("42")
    monkeypatch.setattr(bridge, "_pid_alive", lambda _: True)
    monkeypatch.setattr(bridge.os, "kill", lambda *args: pytest.fail("Signalled unrelated PID"))
    monkeypatch.setattr(subprocess, "run", lambda *a, **kw: SimpleNamespace(stdout="echo rex-chief-bridge run"))
    assert bridge.cmd_stop() != 0


def test_failed_chief_delivery_schedules_capped_backoff(scene, monkeypatch):
    attempts = []

    def fail(*args):
        attempts.append(args)
        raise RuntimeError("pane unavailable")

    monkeypatch.setattr(scene.client, "deliver", fail)
    engine = scene.engine
    engine._queue_alert_text("Check deployment")
    scene.poll()
    scene.poll()
    assert 0.5 <= engine.flush_due_at - engine.clock() <= 1
    scene.poll(0.1)
    assert len(attempts) == 1 and engine.pending_alerts
    for _ in range(40):
        assert 0 < engine._delivery_retry_at(CHIEF) - engine.clock() <= 30
