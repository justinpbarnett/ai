import ast
import base64
import hashlib
import json
import os
import sqlite3
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace

import pytest

from rex_fixtures import BusClient, ast_class_methods, bus_status_ev, exit_ev, load_rex_script
from test_rex_bus import (
    REX_DIR,
    bridge_mod as bridge, bus_mod as bus, ping_mod as ping, spawn_mod as spawn,
)

osc = load_rex_script("rex_osc_status", REX_DIR / "rex-osc-status")
views = load_rex_script("rex_canvas_views", REX_DIR / "rex_canvas_views.py")
BID, LABEL, SID = "block:w1", "track-api", "session:1"


def cli(*args, code=0):
    proc = subprocess.run([sys.executable, REX_DIR / "rex-bus", *args, "--json"],
                          capture_output=True, text=True)
    assert proc.returncode == code, (proc.stdout, proc.stderr)
    return json.loads(proc.stdout)


@pytest.fixture
def engine(tmp_path):
    now = [10.0]
    bus.init_db()
    bus.set_track_meta(BID, anchor=LABEL)
    client = BusClient({"block:chief": "idle", BID: "working"})
    eng = bridge.BridgeEngine(chief_target="chief", client=client, inbox_path=tmp_path / "chief_inbox.jsonl",
                              clock=lambda: now[0], stale_working_timeout=6)
    eng.refresh_topology(seed_states=True)

    def tick(seconds=2):
        now[0] += seconds
        eng.maybe_flush()

    def status(state, msg=""):
        client.states[BID] = state
        eng.handle_ndjson_line(bus_status_ev(SID, BID, state, msg=msg))

    return SimpleNamespace(eng=eng, client=client, tick=tick, status=status, now=now)


def steer(text):
    return bus.send_message(to_agent=LABEL, from_agent="chief", state="steer",
                            delivery_policy="enqueue", summary=text)["id"]


def mock_target(monkeypatch, prompt="❯ ", state="idle"):
    calls = []
    monkeypatch.setattr(spawn, "_resolve_target", lambda *a, **k: (SID, "main", "w", LABEL, BID))
    monkeypatch.setattr(spawn, "_run_json", lambda cmd: {"records": [{"state": state}]})

    def run(cmd, **kwargs):
        if "capture" in cmd:
            if prompt is None:
                raise RuntimeError("capture failed")
            return prompt
        calls.append(cmd)
        return ""

    monkeypatch.setattr(spawn, "_run_text", run)
    return calls


def test_osc_fallback_quotes_values_and_clamps_utf8(tmp_path):
    app = "worker's %s"
    title = "it's ready"
    msg = "don't " + "x" * 2041 + "🦊"
    snippet = spawn._osc_snippet("working", app, title, msg)
    proc = subprocess.run(["/bin/sh", "-c", snippet], env={"PATH": str(tmp_path)},
                          capture_output=True, check=True, timeout=5)
    expected = (f"\033]7501;state=working:app={app}:title=".encode()
                + base64.b64encode(title.encode()) + b":msg=" + base64.b64encode(msg[:-1].encode()) + b"\033\\")
    assert proc.stdout == expected


@pytest.mark.parametrize("signal,code", [("HUP", 129), ("INT", 130), ("TERM", 143), (None, 0)])
def test_wrapper_leaves_once_without_slot(tmp_path, signal, code):
    for name, body in (("rex-bus", 'echo "$*" >> events'), ("rex-ping-chief", "echo ping >> events")):
        script = tmp_path / name
        script.write_text(f"#!/bin/sh\n{body}\n")
        script.chmod(0o700)
    cmd = ["/bin/sh", "-c", f'kill -{signal} "$PPID"'] if signal else ["true"]
    wrapper = spawn.build_wrapped_shell(cmd, anchor="worker", app="sh", notify_chief=True,
                                        bus_session_id="child", local_slot=None)
    leave = "rex-bus leave --session-id child"
    assert wrapper.rindex("rex-ping-chief --from worker") < wrapper.index(leave) < wrapper.index('exit "$rc"')
    proc = subprocess.run(["/bin/sh", "-c", wrapper], env={"PATH": str(tmp_path)}, cwd=tmp_path,
                          capture_output=True, timeout=5)
    assert proc.returncode == code, proc.stderr
    assert (tmp_path / "events").read_text().splitlines() == ([] if signal else ["ping"]) + ["leave --session-id child"]


def test_registration_failure_reports_live_worker_and_preserves_lease(monkeypatch, tmp_path, capsys):
    monkeypatch.setenv("REX_LOCAL_PROVIDER", "gpu")
    monkeypatch.setattr(spawn, "_run_json", lambda *a, **kw: {"window_id": "w", "block_ids": [BID]})

    def fail_join(**kwargs):
        raise sqlite3.OperationalError("database is locked")

    monkeypatch.setattr(spawn._bus(), "join_session", fail_join)
    result = spawn.spawn_track(SimpleNamespace(anchor=LABEL, repo=str(tmp_path), tier="local", session=SID), [])
    assert "bus_session_id" not in result
    assert result["registration_error"] in capsys.readouterr().err
    assert "database is locked" in result["registration_error"]
    assert bus.list_claims()[0]["block_id"] == result["block_id"] == BID


def test_tracked_worker_with_chief_in_label_is_eligible_for_cleanup():
    block = {"block_id": BID, "creator_name": "com.superlogical.terminal"}
    win = {"window_id": "w", "label": "fix-chief-bug", "layers": [{"blocks": [block]}]}
    kwargs = dict(sess_label="main", active_wid="", chief_name="chief", caller_block="")
    assert spawn._base_window_skip_reason(win, **kwargs)[0] == "chief"
    bus.set_track_meta(BID, anchor=win["label"], run_id="run-1")
    assert spawn._base_window_skip_reason(win, **kwargs) == (None, [block])
    assert spawn._base_window_skip_reason(win, host="devbox", **kwargs)[0] == "chief"


def test_steer_sanitizes_pty_and_routes_to_explicit_bus_session(monkeypatch):
    calls = mock_target(monkeypatch)
    msg = "\x1b[31mreview\x1b[0m\t\x1b]0;title\x07this"
    inline = spawn.steer_target(LABEL, msg, host=None, enter=False)
    assert calls[0][-1] == inline["text"] == "[chief-steer] review this"
    with pytest.raises(ValueError, match="empty"):
        spawn.steer_target(LABEL, "\x1b]0;title\x07", host=None)

    for name in ("original", "newer"):
        bus.join_session(session_id=name, handle=name, role="worker", block_id=BID,
                         window_id="w", window_label=LABEL, rex_session=SID)
    routed = spawn.steer_target(LABEL, msg, host=None, via_bus=True, target_session_id="original")
    assert routed["target_session_id"] == "original"
    assert bus.list_inbox(session_id="original")[0]["body"] == "review this"
    assert not bus.list_inbox(session_id="newer")
    assert not bus.has_pending_mention_wake(routed["bus_id"])


@pytest.mark.parametrize("agent,cmd,trusted", [
    ("shell", [], False), ("claude", [], False), (None, ["pytest"], False),
    (None, ["/bin/agy"], True), ("agyy", [], True),
])
def test_cwd_and_unique_spawn(monkeypatch, tmp_path, agent, cmd, trusted):
    repo = tmp_path / "repo"
    repo.mkdir()
    monkeypatch.setenv("REX_TRUSTED_CWD", str(tmp_path))
    calls = []
    monkeypatch.setattr(spawn, "_run_json", lambda args, **kw: calls.append(args) or {"block_ids": [BID]})
    args = SimpleNamespace(anchor=LABEL, repo=str(repo), session=SID, agent=agent)
    first, second = [spawn.spawn_track(args, list(cmd)) for _ in range(2)]
    assert first["cwd"] == str(tmp_path if trusted else repo)
    assert first["run_id"] != second["run_id"]
    assert f"REX_RUN_ID={second['run_id']}" in calls[-1]
    assert bus.get_track_meta(BID)["run_id"] == second["run_id"]


@pytest.mark.parametrize("binary,secret", [("codex", "OPENAI_API_KEY"), ("claude", "ANTHROPIC_API_KEY")])
def test_real_wrapper_trap_and_scrub(tmp_path, binary, secret):
    # Only test executables are on PATH. No live OSC, shell startup, or pane access.
    worker = tmp_path / binary
    worker.write_text('#!/bin/sh\necho "$REX_RUN_ID $REX_LEASE_EPOCH [$' + secret + '$CODEX_API_KEY]"\nkill -TERM "$PPID"\n')
    worker.chmod(0o700)
    (tmp_path / "rex-bus").symlink_to(REX_DIR / "rex-bus")
    (tmp_path / "python3").symlink_to(sys.executable)
    ok, claim = bus.claim_resource("gpu", owner=LABEL)
    assert ok
    wrapper = spawn.build_wrapped_shell([binary], anchor=LABEL, app=binary, local_slot="gpu",
                                        lease_epoch=claim["lease_epoch"], run_id="abc")
    env = dict(os.environ, PATH=str(tmp_path), CODEX_API_KEY="dummy" if binary == "codex" else "")
    env[secret] = "dummy"
    proc = subprocess.run(["/bin/sh", "-c", wrapper], env=env, text=True, capture_output=True)
    assert proc.returncode == 143, proc.stderr
    assert "abc 1 []" in proc.stdout and "[REX_RUN_START abc]" in proc.stdout
    assert not bus.list_claims()


def test_fenced_cli_expiry_renewal_and_delete(tmp_path):
    args = ["--owner", LABEL]
    first = cli("claim", "slot", *args, "--block-id", BID)
    assert first["lease_epoch"] == 1
    assert cli("claim", "slot", *args)["block_id"] == BID
    assert cli("verify-claim", "slot", *args, "--lease-epoch", "1")["valid"]
    send = ["send", "--from", LABEL, "--to", "chief", "--summary", "report", "--resource", "slot"]
    assert cli(*send, "--lease-epoch", "1")["id"] == 1
    with sqlite3.connect(tmp_path / "bus.db") as db:
        db.execute("UPDATE claims SET expires_at='2000-01-01'")
    assert cli(*send, "--lease-epoch", "1", code=1)["reason"] == "stale_lease_epoch"
    assert cli("claim", "slot", *args)["lease_epoch"] == 2
    for command in (["verify-claim", "slot", *args], ["release", "--resource", "slot", *args, "--force"], send):
        assert cli(*command, "--lease-epoch", "1", code=1)["reason"] == "stale_lease_epoch"
    assert cli("release", "slot", *args, "--lease-epoch", "2")["released"]
    assert cli("claim", "slot", *args)["lease_epoch"] == 3
    assert bus.get_stats()["total"] == 1
    assert not bus.verify_claim("slot", owner="other", lease_epoch=3)


def test_legacy_migration_and_close(tmp_path):
    with sqlite3.connect(tmp_path / "bus.db") as db:
        db.executescript("""
            CREATE TABLE claims(resource TEXT PRIMARY KEY, owner TEXT, acquired_at TEXT, expires_at TEXT, note TEXT);
            INSERT INTO claims VALUES('old', 'worker','2020','2099','saved');
            CREATE TABLE control(scope TEXT PRIMARY KEY, paused INTEGER, reason TEXT, updated_at TEXT);
            INSERT INTO control VALUES('chief',1,'hold','2020');
        """)
    bus.init_db()
    bus.init_db()
    assert bus.list_claims()[0]["lease_epoch"] == 1 and bus.is_paused("chief")[0]
    bus.claim_resource("bound", owner=LABEL, block_id=BID)
    bridge.BridgeEngine(chief_target="chief", client=BusClient({}),
                        inbox_path=tmp_path / "inbox")._mark_block_closed(BID)
    assert [c["resource"] for c in bus.list_claims()] == ["old"]
    assert bus.claim_resource("bound", owner=LABEL)[1]["lease_epoch"] == 2


def test_once_and_artifact_integrity(tmp_path):
    file = tmp_path / "output"
    file.write_bytes(b"\x00\xff\n")
    send = ["send", "--to", "chief", "--from", LABEL, "--summary", "complete", "--state", "done"]
    msg = cli(*send, "--run-id", "r", "--idempotency-key", "k", "--artifact", str(file), "--artifact", "commit:abc")
    assert msg["artifact_hashes"] == {str(file): hashlib.sha256(file.read_bytes()).hexdigest()}
    assert cli(*send, "--idempotency-key", "k")["id"] == msg["id"]
    assert cli(*send, "--run-id", "r")["id"] == msg["id"]
    assert cli("verify-artifacts", "1")["valid"]
    file.write_bytes(b"\x00\xfe\n")
    assert cli("verify-artifacts", "1", code=1)["failed"] == [str(file)]
    file.unlink()
    assert not cli("verify-artifacts", "1", code=1)["valid"]
    with ThreadPoolExecutor(max_workers=6) as pool:
        results = list(pool.map(lambda _: bus.record_completion_once(
            "parallel", to_agent="chief", from_agent=LABEL, summary="once"), range(12)))
    assert {r["id"] for r in results} == {2}
    with sqlite3.connect(tmp_path / "bus.db") as db:
        assert db.execute("SELECT COUNT(*) FROM run_completions").fetchone()[0] == 2


def test_inbox_dedup_concurrent_and_restart(engine):
    event = bridge.WakeupEvent(SID, "main", LABEL, BID, "working", "done", "app", "complete", "", run_id="once")
    inbox = engine.eng.inbox_path

    def record(i):
        other = bridge.BridgeEngine(chief_target="chief", client=engine.client, inbox_path=inbox)
        if i % 2:
            bridge.read_inbox(inbox, mark_read=True)
        other._record_silent_inbox(event)

    with ThreadPoolExecutor(max_workers=6) as pool:
        list(pool.map(record, range(12)))
    assert len(bridge.read_inbox(inbox)) == bus.get_stats()["total"] == 1
    assert bridge.read_inbox(inbox)[0]["run_id"] == "once"


@pytest.mark.parametrize("failed", ["send", "send-key"])
def test_retry_after_timeout_survives_restart(monkeypatch, engine, failed):
    monkeypatch.setattr(ping, "_resolve_chief", lambda _: (SID, "block:chief"))
    monkeypatch.setattr(ping, "_chief_state", lambda *_: "idle")
    monkeypatch.setattr(ping, "_emit_osc_ping", lambda **kw: "")
    monkeypatch.setenv("REX_RUN_ID", "retry")
    spool = engine.eng.ping_queue_path

    def send(cmd):
        assert not bus.is_doorbell_sent(1)
        if cmd[0] == failed:
            raise subprocess.TimeoutExpired(cmd, 1)

    monkeypatch.setattr(ping, "_rex_run", send)
    res = ping.send_or_queue_ping("complete", sender=LABEL, state="done", dedup_recent=True, force=True, queue_path=spool)
    assert res["status"] == "queued" and not bus.is_doorbell_sent(1)
    assert json.loads(spool.read_text())["idempotency_key"] == "completion:retry"
    engine.client.states["block:chief"] = "blocked"
    engine.tick()
    assert spool.read_text() and not engine.client.deliveries
    eng = bridge.BridgeEngine(chief_target="chief", client=engine.client, inbox_path=engine.eng.inbox_path,
                              clock=lambda: engine.now[0])
    engine.client.states["block:chief"] = "idle"
    eng.refresh_topology(seed_states=True)
    eng.maybe_flush()
    engine.now[0] += 2
    eng.maybe_flush()
    assert bus.is_doorbell_sent(1) and not spool.read_text()
    assert len(engine.client.deliveries) == bus.get_stats()["total"] == 1


@pytest.mark.parametrize("code,state,origin,reason", [
    (None, "error", "", "exit_code_lost"), (1, "error", "", "exit 1"),
    (130, "stopped", "user_stop", "user_stop"), (143, "stopped", "user_stop", "user_stop"),
    (137, "aborted", "signal", "SIGKILL"), (128, "aborted", "signal", "signal"),
])
def test_exit_hold_and_explicit_resume(engine, code, state, origin, reason):
    mid = steer("hold")
    engine.eng.handle_ndjson_line(exit_ev(SID, BID, code))
    track = bus.get_track_meta(BID)
    assert track["track_state"] == state and track["stop_origin"] == origin
    assert track["stopped_epoch"] == track["turn_epoch"] == 1
    assert reason in track["stop_reason"]
    assert bus.is_paused(LABEL) == (True, "stopped")
    engine.status("idle")
    engine.tick()
    engine.tick()
    assert not bus.read_message(mid)["delivered_at"]
    cli("resume", LABEL)
    engine.tick()
    engine.tick()
    assert bus.read_message(mid)["delivered_at"]


def test_stop_epoch_guard_and_runtime(engine, monkeypatch, capsys):
    calls = mock_target(monkeypatch)
    engine.now[0] += 2
    engine.status("working")
    engine.now[0] += 1
    engine.status("blocked")
    engine.now[0] += 8
    engine.status("working")
    assert spawn.main(["--stop", LABEL, "--turn-epoch", "1", "--json"]) == 1
    assert json.loads(capsys.readouterr().out)["reason"] == "stale_turn_epoch"
    assert not calls
    engine.now[0] += 2
    engine.status("done")
    row = next(t for t in cli("status")["tracks"] if t["block_id"] == BID)
    assert row["agent_runtime_ms"] == row["working_ms"] == 5000
    assert row["human_wait_ms"] == row["blocked_ms"] == 8000
    engine.status("working")
    assert spawn.stop_target(LABEL, turn_epoch=3)["stopped"]
    assert [c[-1] for c in calls] == ["escape"]
    assert not spawn.stop_target(LABEL, turn_epoch=3)["stopped"]
    assert len(calls) == 1


@pytest.mark.parametrize("event,why,origin", [
    ("Stop", "", ""), ("Stop", "user_stop", "user_stop"), ("StopFailure", "", "provider_abort")
])
def test_hook_origins(engine, event, why, origin):
    params = osc.parse_hook_payload({"hook_event_name": event, "reason": why})
    assert params["stop_origin"] == origin
    seq = osc.build_osc7501(**params)
    msg = base64.b64decode(seq.split("msg=")[1][:-2]).decode()
    engine.status(params["state"], msg)
    assert bus.get_track_meta(BID)["stop_origin"] == origin
    assert bus.is_paused(LABEL)[0] == bool(origin)


@pytest.mark.parametrize("prompt", ["❯ draft", "confirm? (y/n)", "────────────\n❯\n────────────\nConfirm?", "", None, "❯\nesc to cancel"])
def test_unsafe_steer_enqueued(monkeypatch, prompt):
    calls = mock_target(monkeypatch, prompt)
    result = spawn.steer_target(LABEL, "later", host=None)
    assert result["queued"] and not calls
    assert bus.peek_next_queued_for_agent(LABEL)["body"] == "later"


RULE = "─" * 79
AGY_DRAFT = [
    RULE,
    "> what are your recommendations? I'll also want to simplify all the summaries.",
    "  make sure all summaries and descriptions are run through /draft skill...",
    RULE,
]


@pytest.mark.parametrize("state", ["idle", "done", "working", "blocked", "error", "unset"])
@pytest.mark.parametrize("footer", [[], ["esc to cancel"]])
@pytest.mark.parametrize("prompt,reason", [
    ([RULE, "> draft", RULE], "prompt_has_text"),
    (AGY_DRAFT, "prompt_multiline_draft"),
])
def test_force_refuses_draft(monkeypatch, capsys, state, footer, prompt, reason):
    calls = mock_target(monkeypatch, "\n".join(prompt + footer), state)
    monkeypatch.setattr(spawn._bus(), "send_message", lambda **kw: pytest.fail("unexpected bus send"))
    assert spawn.main(["--steer", LABEL, "--force", "next", "--json"]) == 1
    output = capsys.readouterr()
    hint = "target pane has an unsent user draft in the input box; use --enqueue instead"
    assert output.err == f"Refused: {hint}\n"
    assert json.loads(output.out) == {
        "steered": False, "reason": reason, "host": "local", "session_id": SID,
        "session": "main", "window_id": "w", "window": LABEL, "block_id": BID,
        "state": state, "hint": hint,
    }
    assert not calls and not bus.default_db_path().exists()


@pytest.mark.parametrize("flags,state", [
    (["--force", "--enqueue"], "working"), (["--enqueue"], "working"), ([], "blocked"),
])
def test_draft_queues_steer(monkeypatch, capsys, flags, state):
    calls = mock_target(monkeypatch, "\n".join(AGY_DRAFT + ["esc to cancel"]), state)
    assert spawn.main(["--steer", LABEL, *flags, "next", "--json"]) == 0
    result = json.loads(capsys.readouterr().out)
    assert result["queued"] and not result["steered"] and not calls
    assert bus.peek_next_queued_for_agent(LABEL)["body"] == "next"


def test_force_working_empty_box(monkeypatch):
    calls = mock_target(monkeypatch, "\n".join([RULE, ">", RULE, "? for shortcuts   auto · chief"]), "working")
    assert spawn.main(["--steer", LABEL, "--force", "next"]) == 0
    assert [cmd[1] for cmd in calls] == ["send", "send-key"]
    assert calls[-1][-1] == "enter"


@pytest.mark.parametrize("prompt,reason", [
    ([RULE, "> draft", *(["continued"] * 25), RULE], "prompt_multiline_draft"),
    (["> draft", RULE], "prompt_has_text"),
    ([">", "continued", RULE], "prompt_multiline_draft"),
    (["❯ draft"], "prompt_has_text"),
    ([">"], "tui_working"),
])
def test_draft_before_active_footer(prompt, reason):
    assert bridge.analyze_prompt_lines(prompt + ["esc to cancel"]) == (False, reason, "")


@pytest.mark.parametrize("state", ["idle", "working"])
@pytest.mark.parametrize("footer", [[], ["esc to cancel"]])
def test_agy_draft_defers_both_doorbells(engine, monkeypatch, state, footer):
    chief = "block:chief"
    engine.client.states[chief] = state
    engine.client.prompts[chief] = AGY_DRAFT + footer
    engine.eng.handle_ndjson_line(bus_status_ev(SID, chief, state))
    monkeypatch.setattr(ping, "_resolve_chief", lambda _: (SID, chief))
    monkeypatch.setattr(ping, "_chief_state", engine.client.get_program_state)
    monkeypatch.setattr(ping, "_capture_prompt_lines", engine.client.capture_prompt_lines)
    monkeypatch.setattr(ping, "_rex_run", lambda cmd: pytest.fail(str(cmd)))
    result = ping.send_or_queue_ping("Update", sender=LABEL, state="ping",
                                     queue_path=engine.eng.ping_queue_path, osc_tty="/nonexistent/tty")
    assert result["status"] == "queued" and result["defer_reason"] == "prompt_multiline_draft"
    engine.tick()
    engine.tick()
    assert engine.eng.pending_alerts and not engine.client.deliveries


def test_rapid_fifo_with_delivery_failure(engine, monkeypatch):
    first = steer("first")
    calls = mock_target(monkeypatch)
    second = spawn.steer_target(LABEL, "second", host=None)
    assert second["queued"] and not calls
    last = steer("third")
    attempts = []

    def deliver(sid, bid, text):
        mid = bus.extract_bus_id(text)
        assert bus.read_message(mid)["delivered_at"] is None
        attempts.append(mid)
        if len(attempts) == 1:
            raise RuntimeError("failed")

    monkeypatch.setattr(engine.client, "deliver", deliver)
    engine.status("done")
    for _ in range(9):
        engine.tick()
    assert attempts == [first, first, second["bus_id"], last]
    assert not bus.peek_next_queued_for_agent(LABEL)


def test_stale_exit_event_cannot_stop_a_later_turn(engine):
    engine.status("idle")
    engine.status("working")
    ev = json.loads(exit_ev(SID, BID, 130))
    ev["payload"]["event"]["payload"]["payload"]["turn_epoch"] = 1
    engine.eng.handle_ndjson_line(json.dumps(ev))
    assert engine.eng.last_state[BID] == "working"
    assert not bus.is_paused(LABEL)[0]


def test_stop_survives_block_close_until_resume(engine):
    mid = steer("held")
    engine.status("error", "Failed (exit 130)")
    engine.eng._mark_block_closed(BID)
    assert bus.peek_next_queued_for_agent(LABEL) is None
    assert bus.is_paused(LABEL) == (True, "stopped")
    cli("resume", LABEL)
    assert bus.peek_next_queued_for_agent(LABEL)["id"] == mid


def test_pause_window_watermark_and_alert_pruning(engine):
    prior = steer("keep")
    notice = bus.send_message(to_agent="chief", from_agent=LABEL, summary="ping")
    engine.eng._queue_alert_text(bus.format_doorbell(notice["id"], LABEL, "info", "ping"), bus_id=notice["id"])
    assert engine.eng.pending_alerts
    assert cli("pause", LABEL)["paused_at"]
    missed = steer("missed")
    assert cli("resume", LABEL)["skipped"] == 1
    assert bus.read_message(missed)["status"] == "skipped"
    assert bus.peek_next_queued_for_agent(LABEL)["id"] == prior
    engine.tick()
    assert not engine.eng.pending_alerts
    cli("pause")
    assert cli("resume", "--skip-missed")["skipped"] == 1
    assert not bus.peek_next_queued_for_agent(LABEL)


def test_watchdog_progress_sleep_and_status(engine, monkeypatch):
    engine.client.tails[BID] = ["initial"]
    engine.tick()
    engine.client.tails[BID].append("progress")
    engine.tick(5)
    engine.tick(4)
    assert not bus.get_track_meta(BID)["unresponsive"]
    engine.tick(3)
    engine.tick()
    assert bus.get_track_meta(BID)["unresponsive"]
    assert len(bus.list_inbox(for_agent="chief")) == 1
    assert not engine.eng.detect_host_wake(16, 1)
    assert engine.eng.detect_host_wake(17, 1)
    assert not bus.get_track_meta(BID)["unresponsive"]
    assert [m["summary"] for m in bus.list_inbox(for_agent="chief")].count("host_wake") == 1

    def rex(cmd):
        if "ls" in cmd:
            return {"sessions": [{"session_id": SID}]}
        if "inspect" in cmd:
            return {"windows": [{"layers": [{"blocks": [
                {"block_id": b, "creator_name": "com.superlogical.terminal"} for b in (BID, "other")
            ]}]}]}
        return {"last_exit": None if BID in cmd else {"exit_code": 1}}

    monkeypatch.setattr(spawn, "_run_json", rex)
    lost, failed = spawn._collect_host_panes(None)
    assert lost["exit_code_lost"] and not failed["exit_code_lost"]
    assert {"stale_seconds", "unresponsive", "agent_runtime_ms", "human_wait_ms"} <= lost.keys()


@pytest.mark.parametrize("live_state", ["idle", "done", "exited", "unset"])
def test_watchdog_reconciles_stale_working_without_error_alert(engine, live_state):
    engine.client.tails[BID] = ["> "]
    engine.tick()
    assert engine.eng.last_state[BID] == "working"
    assert bus.get_track_meta(BID)["track_state"] == "working"

    engine.client.states[BID] = live_state
    engine.tick(12)
    engine.tick(2)

    track = bus.get_track_meta(BID)
    assert engine.eng.last_state[BID] == live_state
    assert track["track_state"] == live_state
    assert not track["unresponsive"]
    assert [m for m in bus.list_inbox(for_agent="chief") if m["state"] == "error"] == []
    assert engine.client.deliveries == []
    assert engine.eng.pending_alerts == []


def test_watchdog_reconciles_bus_only_desync_missing_block_and_removed_event(engine, monkeypatch):
    engine.client.tails[BID] = ["> "]
    engine.tick()

    engine.eng.last_state[BID] = "idle"
    engine.client.states[BID] = "idle"
    engine.tick(12)
    assert bus.get_track_meta(BID)["track_state"] == "idle"
    assert not bus.get_track_meta(BID)["unresponsive"]
    assert [m for m in bus.list_inbox(for_agent="chief") if m["state"] == "error"] == []

    engine.status("working")
    assert bus.get_track_meta(BID)["track_state"] == "working"
    engine.client.states[BID] = "idle"
    removed_ev = json.loads(bus_status_ev(SID, BID, "idle"))
    removed_ev["payload"]["event"]["payload"]["name"] = "program_status_removed"
    engine.eng.handle_ndjson_line(json.dumps(removed_ev))
    assert engine.eng.last_state[BID] == "idle"
    assert bus.get_track_meta(BID)["track_state"] == "idle"

    engine.status("working")
    assert bus.check_heartbeat(BID, "abc", engine.now[0] + 1000, 6, live_state="done") is None
    assert bus.get_track_meta(BID)["track_state"] == "done"
    assert not bus.get_track_meta(BID)["unresponsive"]

    engine.status("working")
    monkeypatch.setattr(
        engine.client,
        "get_program_state",
        lambda _s, _b: (_ for _ in ()).throw(RuntimeError(f'block target "{BID}" not found')),
    )
    engine.tick(12)
    assert BID not in engine.eng.last_state
    assert bus.get_track_meta(BID)["track_state"] == "closed"
    assert not bus.get_track_meta(BID)["unresponsive"]
    assert [m for m in bus.list_inbox(for_agent="chief") if m["state"] == "error"] == []


def test_watchdog_still_alerts_genuine_hung_working_worker(engine):
    engine.client.tails[BID] = ["stuck build step"]
    engine.tick()
    engine.tick(10)
    engine.tick(2)

    track = bus.get_track_meta(BID)
    errors = [m for m in bus.list_inbox(for_agent="chief") if m["state"] == "error"]
    assert engine.eng.last_state[BID] == "working"
    assert track["track_state"] == "working"
    assert track["unresponsive"]
    assert len(errors) == 1
    assert errors[0]["summary"].startswith("unresponsive: no heartbeat or output for ")


def test_watchdog_class_invariants():
    """AST guard blocking unverified cached-state watchdog alerts across BridgeEngine and rex-bus."""
    methods = ast_class_methods(REX_DIR / "rex-chief-bridge", "BridgeEngine")

    def calls_in(fn):
        return [
            (n.func.attr if isinstance(n.func, ast.Attribute) else (n.func.id if isinstance(n.func, ast.Name) else ""), n.lineno)
            for n in ast.walk(fn)
            if isinstance(n, ast.Call)
        ]

    probe_calls = calls_in(methods["_probe_workers"])
    live_lines = [ln for name, ln in probe_calls if name in {"_query_live_state", "get_program_state"}]
    process_lines = [ln for name, ln in probe_calls if name == "_probe_local_process_activity"]
    hb_lines = [ln for name, ln in probe_calls if name == "check_heartbeat"]
    send_lines = [ln for name, ln in probe_calls if name == "send_message"]
    reconcile_lines = [ln for name, ln in probe_calls if name == "_reconcile_live_state"]
    assert live_lines and process_lines and hb_lines and send_lines and reconcile_lines
    assert min(live_lines) < min(process_lines) < min(hb_lines) < min(send_lines)

    bridge_tree = ast.parse((REX_DIR / "rex-chief-bridge").read_text(), filename="rex-chief-bridge")
    read_ps = next(n for n in bridge_tree.body if isinstance(n, ast.FunctionDef) and n.name == "_read_ps_table")
    runs = [n for n in ast.walk(read_ps) if isinstance(n, ast.Call) and ast.unparse(n.func) == "subprocess.run"]
    assert len(runs) == 1
    options = {kw.arg: ast.literal_eval(kw.value) for kw in runs[0].keywords if kw.arg in {"timeout", "check", "shell"}}
    assert 0 < options["timeout"] <= 3
    assert options["check"] is False
    assert options.get("shell", False) is False

    query_fn = methods["_query_live_state"]
    assert "get_program_state" in ast.unparse(query_fn)
    assert any(name in {"get_state", "get_program_state"} for name, _ in calls_in(query_fn))
    for node in ast.walk(query_fn):
        if isinstance(node, ast.With):
            assert not any("suppress" in ast.unparse(item.context_expr) for item in node.items)

    ndjson_src = ast.unparse(methods["handle_ndjson_line"])
    assert "program_status_removed" in ndjson_src and "owner_exited" in ndjson_src

    bus_tree = ast.parse((REX_DIR / "rex-bus").read_text(), filename="rex-bus")
    hb_fn = next(n for n in bus_tree.body if isinstance(n, ast.FunctionDef) and n.name == "check_heartbeat")
    assert {"live_state", "process_active"} <= {arg.arg for arg in hb_fn.args.kwonlyargs}


def test_peek_and_alert_boundaries(monkeypatch):
    lines = ["prior output", "[REX_RUN_START abc]"] + [str(i) for i in range(25)]
    mock_target(monkeypatch, "\n".join(lines))
    res = spawn.peek_target(LABEL, host=None, lines=3)
    assert res["total_lines"] == 25 and res["shown_lines"] == 3 and res["truncated"]
    assert res["tail"] == "[TRUNCATED: showing last 3 of 25 lines]\n22\n23\n24"
    full = spawn.peek_target(LABEL, host=None, lines=50)
    assert not full["truncated"] and "prior" not in full["tail"]
    event = bridge.WakeupEvent(SID, "main", LABEL, BID, "working", "done", "app", "", "")
    body = bridge.format_alert_body(event, lines)
    assert "prior" not in body and "[TRUNCATED: showing last 20 of 25 lines]" in body
    assert '"total_lines": 25' in body and '"truncated": true' in body


def test_canvas_missing_exit(tmp_path):
    checks = [{}, {"exit_code": None}, {"exit_code": 1}]
    (tmp_path / "contrib_receipt.json").write_text(json.dumps({"checks": {"ci_checks": checks}}))
    labels = [r["label"] for r in views.load_pr_from_contrib(tmp_path)["checks"]]
    assert labels[1:] == ["UNKNOWN (exit code lost)", "UNKNOWN (exit code lost)", "EXIT 1"]


def test_category_guards():
    assert bridge.compute_backoff(5000) == 30.0
    scripts = [*REX_DIR.glob("rex-*"), *REX_DIR.glob("*.py")]
    checked = set()
    for path in scripts:
        tree = ast.parse(path.read_text())
        for node in ast.walk(tree):
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == "get":
                assert [ast.literal_eval(arg) if isinstance(arg, ast.Constant) else None
                        for arg in node.args] != ["exit_code", 1], path
            if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Pow) and ast.unparse(node.left) == "2":
                if not isinstance(node.right, ast.Constant):
                    assert "min(max(0, attempt), 30)" in ast.unparse(node.right), path
            if isinstance(node, ast.FunctionDef) and node.name == "build_wrapped_shell":
                for binary, key in (("codex", "OPENAI_API_KEY"), ("claude", "ANTHROPIC_API_KEY")):
                    assert any(isinstance(branch, ast.If) and binary in ast.unparse(branch.test)
                               and key in ast.unparse(branch.body[0]) for branch in ast.walk(node))
                checked.add(node.name)
            if isinstance(node, ast.With):
                expr = ast.unparse(node.items[0].context_expr)
                if ".open(" in expr and ("'a'" in expr or "'a+'" in expr) and ("spool" in expr or "inbox" in expr):
                    assert "fcntl.flock" in ast.unparse(node.body[0]) and "LOCK_EX" in ast.unparse(node.body[0])
                    checked.add(path.name)
    assert {"build_wrapped_shell", "rex-ping-chief", "rex-chief-bridge"} <= checked
    assert 'engine._refresh_chief_live() != "blocked"' in (REX_DIR / "rex-chief-bridge").read_text()
    for name in ("read_inbox", "_record_silent_inbox", "send_or_queue_ping"):
        path = REX_DIR / ("rex-ping-chief" if name == "send_or_queue_ping" else "rex-chief-bridge")
        func = next(n for n in ast.walk(ast.parse(path.read_text())) if isinstance(n, ast.FunctionDef) and n.name == name)
        assert any(isinstance(n, ast.Call) and ast.unparse(n.func) == "fcntl.flock"
                   and ast.unparse(n.args[1]) == "fcntl.LOCK_EX" for n in ast.walk(func))
    assert "rex_canvas_views.py" in subprocess.check_output(
        ["ruff", "check", "--show-files", str(REX_DIR)], text=True)


def test_bridge_ndjson_explicit_null_fields(engine):
    assert bridge._string_fields({"a": None, "b": "ok"}, "a", "b") is True
    assert bridge._string_fields({"a": 1}, "a") is False
    assert bridge._string_fields({"a": "\ud800"}, "a") is False
    ev = json.loads(bus_status_ev(SID, BID, "done"))
    ip = ev["payload"]["event"]["payload"]
    ip["window_id"] = None
    bp = ip["payload"]
    bp["id"] = bp["error"] = None
    bp["record"].update({"app": None, "effective_app": None, "msg": None, "updated_at": None, "kind": None})
    engine.eng.handle_ndjson_line(json.dumps(ev))
    assert engine.eng.last_state[BID] == "done"

    engine.client.states[BID] = "idle"
    clear_ev = json.loads(bus_status_ev(SID, BID, "working"))
    clear_ev["payload"]["event"]["payload"]["payload"] = {"reason": "clear", "record": None}
    engine.eng.handle_ndjson_line(json.dumps(clear_ev))
    assert engine.eng.last_state[BID] == "idle"

    spool = engine.eng.ping_queue_path
    spool.write_text(json.dumps({
        "bus_id": None, "idempotency_key": None, "label": None, "text": None, "summary": "Spooled null check",
    }) + "\n", encoding="utf-8")
    engine.eng._drain_ping_spool()
    assert any(m["summary"] == "Spooled null check" and m["from_agent"] == "track"
               for m in bus.list_inbox(for_agent="chief", db_path=engine.eng.bus_db_path))

