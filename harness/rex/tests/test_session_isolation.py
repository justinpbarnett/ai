"""Exercise the launchers and bridge against a shared multi-session Rex topology."""

import json
from types import SimpleNamespace

import pytest

from test_auto_close import (
    _AutoCloseFakeClient,
    _exit_ev,
    _status_ev,
    bridge_mod as bridge,
    bus_mod as bus,
    spawn_mod as spawn,
)

HOME_SID = "session:gentle-hollow"
NEON = "session:neon"
WORKER = "block:astra"


def window(name, owner=None):
    block = {"block_id": f"block:{name}", "creator_name": "com.superlogical.terminal", "owner": owner}
    return {"window_id": f"window:{name}", "label": name, "focused_block_id": block["block_id"],
            "layers": [{"blocks": [block]}]}


@pytest.fixture
def fleet(monkeypatch):
    views = {
        HOME_SID: {"active_window_id": "window:chief", "windows": [window("chief", "app"), window("old-astra")]},
        NEON: {"active_window_id": "window:astra", "windows": [window("lead"), window("astra")]},
    }
    calls = []

    def query(args):
        if args[0] == "client":
            return {"clients": [{"client_id": "app", "info": {"kind": "app"}, "session_ids": list(views)}]}
        if args[0] == "ls":
            return {"sessions": [{"session_id": sid, "label": v.get("label", sid.split(":")[1])}
                                 for sid, v in views.items()]}
        if args[:2] == ["session", "inspect"]:
            return views[args[2]]
        if args[0] == "api":
            return {"session_id": "session:fresh"}
        if args[0] == "window":
            return {"window_id": "window:fresh"}
        if args[-1] == "process":
            return {"last_exit": {"exit_code": 0}}
        assert args[-1] == "program_status"
        return {"records": [{"state": "idle"}]}

    def rex_json(cmd, **kwargs):
        calls.append(cmd)
        return query(cmd[1:])

    def rex_text(cmd, **kwargs):
        calls.append(cmd)
        return "sample output"

    monkeypatch.setattr(spawn, "_run_json", rex_json)
    monkeypatch.setattr(spawn, "_run_text", rex_text)
    monkeypatch.setattr(bridge, "_rex_json", query)
    monkeypatch.setenv("REX_BLOCK", "block:chief")
    monkeypatch.setenv("REX_TRACK_SESSION", "session:outer")
    return views, calls


def assert_placement(cmd, sid):
    assert cmd[cmd.index("-s") + 1] == sid
    assert cmd[cmd.index(f"REX_TRACK_SESSION={sid}") - 1] == "--env"
    assert f"export REX_TRACK_SESSION={sid};" in cmd[-1]


@pytest.mark.parametrize("existing", [True, False])
def test_neon_isolation(fleet, existing, capsys):
    views, calls = fleet
    if not existing:
        del views[NEON]
    assert spawn.main(["--tier", "neon", "--anchor", "neon"]) == 0
    result = json.loads(capsys.readouterr().out)
    assert calls[0] == ["rex", "ls", "--json"]
    if existing:
        assert len(calls) == 2
    else:
        assert calls[1] == ["rex", "api", "call", "session.create", '{"label": "neon"}']
    assert result["session"] == "neon"
    assert result["session_id"] == (NEON if existing else "session:fresh")
    assert_placement(calls[-1], result["session_id"])


@pytest.mark.parametrize("label", [None, "custom"])
def test_new_session(fleet, label):
    _, calls = fleet
    result = spawn.spawn_track(SimpleNamespace(anchor="job", new_session=True, session=label), ["true"])
    assert calls[0] == ["rex", "api", "call", "session.create", json.dumps({"label": label or "job"})]
    assert result["session"] == (label or "job")
    assert_placement(calls[-1], "session:fresh")


def test_failed_window_rolls_back_only_new_id(fleet, monkeypatch):
    _, calls = fleet

    def fail(cmd, **kwargs):
        if cmd[1] == "api":
            return {"session_id": "session:fresh"}
        raise RuntimeError("window failed")

    monkeypatch.setattr(spawn, "_run_json", fail)
    for new in (True, False):
        with pytest.raises(RuntimeError, match="window failed"):
            spawn.spawn_track(SimpleNamespace(anchor="job", new_session=new, session="target"), ["true"])
    assert calls == [["rex", "session", "kill", "session:fresh"]]


@pytest.mark.parametrize("tier", ["neon", "astra", "opus", "local", None])
def test_affinity_and_overrides(fleet, monkeypatch, tier):
    _, calls = fleet
    monkeypatch.setattr(spawn, "resolve_astra_model", lambda: "gpt-6.3-astra")
    monkeypatch.setattr(spawn, "_resolve_local_target", lambda: ("ollama", "model"))
    monkeypatch.setattr(spawn, "_claim_local_slot", lambda *a, **kw: (None, None, None))
    args = SimpleNamespace(anchor="job", tier=tier, session="existing" if tier == "neon" else None)
    cmd = [] if tier else ["sh", "-c", "true"]
    result = spawn.spawn_track(args, cmd)
    assert len(calls) == 1
    assert result["session_id"] == (args.session or "session:outer")
    assert_placement(calls[-1], result["session_id"])
    args.session = None
    args.same_session = True
    spawn.spawn_track(args, cmd)
    assert len(calls) == 2 and "-s" not in calls[-1]
    assert "unset REX_TRACK_SESSION" in calls[-1][-1]
    assert "session:outer" not in str(calls[-1])


@pytest.mark.parametrize("flags,options", [
    (["--new-session"], {"new_session": True}), (["--session", "other"], {"session": "other"}),
])
def test_conflicts(flags, options):
    with pytest.raises(ValueError, match="cannot be combined"):
        spawn.spawn_track(SimpleNamespace(same_session=True, **options), [])
    with pytest.raises(SystemExit) as error:
        spawn.main(["--anchor", "job", "--same-session", *flags])
    assert error.value.code == 2


def test_label_affinity(fleet, monkeypatch):
    views, calls = fleet
    monkeypatch.setenv("REX_TRACK_SESSION", "neon")
    monkeypatch.setenv("REX_BLOCK", WORKER)
    for label in ("main", "neon"):
        views[HOME_SID]["label"] = label
        spawn.spawn_track(SimpleNamespace(anchor="job"), ["true"])
        assert_placement(calls[-1], NEON)


def test_fleet_commands(fleet, capsys):
    views, calls = fleet

    def run(*args):
        assert spawn.main(["--json", *args]) == 0
        return json.loads(capsys.readouterr().out)

    assert {p["session_id"] for p in run("--status")} == {HOME_SID, NEON}
    assert run("--peek", "astra")["block_id"] == WORKER
    assert run("--peek", "neon")["block_id"] == WORKER
    assert run("--steer", "neon/astra", "continue")["session_id"] == NEON
    views[HOME_SID]["windows"][1]["label"] = "astra"
    assert run("--peek", "astra", "--session", "neon")["block_id"] == WORKER
    assert run("--stop", WORKER, "--session", NEON)["stopped"]
    assert ["rex", "send-key", "-s", NEON, "-b", WORKER, "escape"] in calls
    with pytest.raises(ValueError):
        spawn._resolve_target("", host=None)


def test_prune_sessions(fleet, monkeypatch):
    views, calls = fleet
    views["session:empty"] = {}
    views["session:chief"] = {}
    views["session:caller"] = {"windows": [window("caller")]}
    monkeypatch.setenv("REX_BLOCK", "block:caller")
    spawn.prune_dead([None], dry_run=True)
    spawn.cleanup_done([None])
    assert not any(c[1:3] == ["session", "kill"] for c in calls)
    spawn.prune_dead([None])
    assert ["rex", "window", "close", "-s", NEON, "window:astra"] in calls
    assert [c[-1] for c in calls if c[1:3] == ["session", "kill"]] == [NEON, "session:empty"]
    views.clear()
    views[NEON] = {}
    calls.clear()
    spawn.prune_dead([None])
    assert not any("kill" in c for c in calls)


@pytest.fixture
def engine(fleet, tmp_path):
    client = _AutoCloseFakeClient({"block:chief": "idle", WORKER: "working"}, tails={WORKER: ["worker tail"]})
    client.fetch_topology = bridge.RexClient().fetch_topology
    client.fetch_focus = bridge.RexClient().fetch_focus
    now = [100.0]
    eng = bridge.BridgeEngine(chief_target="chief", client=client, inbox_path=tmp_path / "inbox.jsonl",
                              bus_db_path=tmp_path / "bus.db", clock=lambda: now[0], escalate_delay=10)
    bus.init_db(eng.bus_db_path)
    bus.set_track_meta(WORKER, anchor="astra", tier="astra", db_path=eng.bus_db_path)
    eng.refresh_topology(seed_states=True)
    return eng, client, now


def test_cross_session_completion(engine, tmp_path):
    eng, client, now = engine
    bus.set_track_meta(WORKER, anchor="astra", tier="astra", notify_chief=True, auto_close=True,
                       db_path=tmp_path / "bus.db")
    client.states[WORKER] = "done"
    eng.handle_ndjson_line(_status_ev(NEON, WORKER, "done", msg="finished"))
    assert "worker tail" in bus.read_message(1, db_path=tmp_path / "bus.db")["body"]
    assert "finished" in (tmp_path / "inbox.jsonl").read_text()
    assert not client.closed_blocks
    eng.handle_ndjson_line(_exit_ev(NEON, WORKER, 0))
    assert client.closed_blocks == [(NEON, WORKER)]
    now[0] += 2
    eng.maybe_flush()
    (delivery,) = client.deliveries
    assert delivery[:2] == (HOME_SID, "block:chief")
    assert "[rex-bus #1 astra:done]" in delivery[2] and "worker tail" not in delivery[2]


@pytest.mark.parametrize("state", ["blocked", "error"])
@pytest.mark.parametrize("focus", [True, False])
def test_app_ownership_controls_escalation(engine, fleet, state, focus):
    eng, client, now = engine
    views, _ = fleet

    def event(kind):
        eng.handle_ndjson_line(json.dumps({"type": "session_event", "payload": {"session_id": NEON,
            "event": {"type": kind, "payload": {"window_id": "window:astra"}}}}))

    event("active_window_changed")
    assert eng.active_window_ids == {"window:chief"}
    client.procs[WORKER] = {"foreground": {"name": "codex"}}
    client.states[WORKER] = state
    eng.handle_ndjson_line(_status_ev(NEON, WORKER, state, msg="needs help"))
    assert WORKER in eng.escalations
    if not focus:
        now[0] += 12
        eng.maybe_flush()
        now[0] += 2
        eng.maybe_flush()
        assert client.deliveries[0][:2] == (HOME_SID, "block:chief")
        return
    views[NEON]["windows"][0]["layers"][0]["blocks"][0]["owner"] = "app"
    event("block_owner_changed")
    assert WORKER in eng.focused_block_ids and not eng.escalations
    now[0] += 12
    eng.maybe_flush()
    assert not client.deliveries


def test_server_session_events(engine, fleet):
    eng, _, _ = engine
    views, _ = fleet
    neon = views.pop(NEON)
    eng._queue_alert_text("stale", source_block_id=WORKER, is_escalation=True)
    eng.handle_ndjson_line(json.dumps({"type": "session_destroyed", "payload": {"session_id": NEON}}))
    assert {WORKER, "block:lead"} <= eng.closed_block_ids.keys()
    assert WORKER not in eng.topology and not eng.pending_alerts
    views[NEON] = neon
    eng.handle_ndjson_line(json.dumps({"type": "session_created", "payload": {"session": {"session_id": NEON}}}))
    assert WORKER in eng.topology


def test_same_session_bare_shell(fleet):
    _, calls = fleet
    spawn.spawn_track(SimpleNamespace(anchor="shell", agent="shell", same_session=True), [])
    assert "-s" not in calls[-1]
    assert "unset REX_TRACK_SESSION" in calls[-1][-1]
    assert "exec " in calls[-1][-1]


def test_same_session_without_caller(fleet, monkeypatch):
    views, calls = fleet
    monkeypatch.delenv("REX_BLOCK")
    args = SimpleNamespace(anchor="job", same_session=True)
    spawn.spawn_track(args, ["true"])
    assert_placement(calls[-1], HOME_SID)
    views.clear()
    spawn.spawn_track(args, ["true"])
    assert_placement(calls[-1], "session:fresh")


def test_no_owners_preserves_active_windows(fleet):
    views, _ = fleet
    views[HOME_SID]["windows"][0]["layers"][0]["blocks"][0].pop("owner")
    assert bridge.RexClient().fetch_focus() == ({"window:chief", "window:astra"}, {"block:chief", WORKER})


def test_target_priority(fleet):
    views, _ = fleet
    first = views[HOME_SID]["windows"][1]
    first["layers"][0]["blocks"][0]["label"] = "astra"
    assert spawn._resolve_target("astra", host=None)[-1] == WORKER
    first["layers"][0]["blocks"][0]["label"] = "neon/astra"
    assert spawn._resolve_target("neon/astra", host=None)[-1] == WORKER
    first["layers"][0]["blocks"][0]["label"] = "neon"
    assert spawn._resolve_target("neon", host=None)[-1] == "block:old-astra"
    assert spawn._resolve_target("neon", host=None, session="eon")[-1] == WORKER


@pytest.mark.parametrize("change", ["new_window", "sole_session", "renamed_chief"])
def test_prune_rechecks_session_before_kill(fleet, monkeypatch, change):
    views, calls = fleet
    send = spawn._run_text

    def race(cmd, **kwargs):
        if cmd[-1] == "window:astra":
            if change == "new_window":
                views[NEON]["windows"] = [window("late-worker")]
            elif change == "sole_session":
                del views[HOME_SID]
            else:
                views[NEON]["label"] = "chief"
        return send(cmd, **kwargs)

    monkeypatch.setattr(spawn, "_run_text", race)
    spawn.prune_dead([None])
    assert ["rex", "window", "close", "-s", NEON, "window:astra"] in calls
    assert ["rex", "session", "kill", NEON] not in calls
