import json
import os
import subprocess
from types import SimpleNamespace

import pytest

from rex_fixtures import init_git_repo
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
            if args[2] == "--json":
                bid = os.environ.get("REX_BLOCK", "")
                return next((v for v in views.values() if any(
                    b["block_id"] == bid for w in v.get("windows") or []
                    for layer in w.get("layers") or [] for b in layer.get("blocks") or []
                )), {})
            return views[args[2]]
        if args[:3] == ["api", "call", "session.create"]:
            sid = "session:fresh" if "session:fresh" not in views else f"session:fresh-{len(views)}"
            views[sid] = {"label": json.loads(args[3])["label"], "windows": []}
            return {"session_id": sid}
        if args[:2] == ["window", "new"]:
            sid = args[args.index("-s") + 1] if "-s" in args else HOME_SID
            tab = window(args[2])
            views[sid]["windows"].append(tab)
            return {"window_id": tab["window_id"], "block_ids": [tab["focused_block_id"]]}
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
    return views, calls


def assert_placement(cmd, sid):
    assert cmd[cmd.index("-s") + 1] == sid
    assert cmd[cmd.index(f"REX_TRACK_SESSION={sid}") - 1] == "--env"
    assert f"export REX_TRACK_SESSION={sid};" in cmd[-1]


def test_project_name_from_linked_worktrees(tmp_path, monkeypatch):
    repo = init_git_repo(tmp_path / "probe")
    assert spawn._resolve_project_name(str(repo)) == "probe"
    assert spawn._resolve_external_git_common_dir(str(repo)) is None
    for wt in (repo / ".worktrees/wt-zoom-floating-origin", tmp_path / "wt-cad-windtunnel"):
        subprocess.run(["git", "-C", repo, "worktree", "add", "--detach", wt], check=True, timeout=30)
        assert spawn._resolve_project_name(str(wt)) == "probe"
        assert spawn._resolve_project_name(str(wt / "README.md")) == "probe"
        assert spawn._resolve_external_git_common_dir(str(wt)) == str(repo / ".git")
        monkeypatch.chdir(wt)
        assert spawn._resolve_project_name(None) == "probe"


def test_project_name_fallbacks(tmp_path, monkeypatch):
    folder = tmp_path / ".Some Project_"
    folder.mkdir()
    file = folder / "task.txt"
    file.touch()
    assert spawn._resolve_project_name(str(file)) == "Some-Project"
    assert spawn._resolve_project_name(str(folder / "missing")) == "missing"
    bare = tmp_path / "mirror.git"
    subprocess.run(["git", "init", "--bare", "-q", bare], check=True, timeout=30)
    assert spawn._resolve_project_name(str(bare)) == "mirror.git"
    assert spawn._sanitize_project_label("a" * 127 + "-b") == "a" * 127
    assert spawn._sanitize_project_label("._-") == "tracks"

    def unexpected(*args):
        pytest.fail("remote project lookup accessed local state")

    monkeypatch.setattr(spawn, "_resolve_git_common_dir", unexpected)
    monkeypatch.setattr(spawn.os, "getcwd", unexpected)
    for repo in (None, "", "/", "./", "..", "~/"):
        assert spawn._resolve_project_name(repo, "remote") == "tracks"
    assert spawn._resolve_project_name(" ~/code/Some Project// ", "remote") == "Some-Project"


def test_project_tabs_across_tiers_and_repos(fleet, tmp_path, capsys):
    views, calls = fleet

    def launch(project, tier, anchor):
        assert spawn.main(["--repo", str(tmp_path / project), "--tier", tier, "--anchor", anchor]) == 0
        result = json.loads(capsys.readouterr().out)
        assert result["session"] == project
        assert_placement(calls[-1], result["session_id"])
        return result["session_id"]

    probe = launch("probe", "neon", "probe-100x-model-realism")
    assert launch("probe", "astra", "probe-missiles-100x") == probe
    assert launch("defilade", "neon", "another-track") != probe
    assert [w["label"] for w in views[probe]["windows"]] == ["probe-100x-model-realism", "probe-missiles-100x"]
    assert [json.loads(c[-1]) for c in calls if "session.create" in c] == [{"label": "probe"}, {"label": "defilade"}]


@pytest.mark.parametrize("inherited", ["session:gone", "old-label"])
def test_stale_inheritance_uses_project(fleet, monkeypatch, tmp_path, inherited):
    views, calls = fleet
    views[HOME_SID]["label"] = "session:gone"
    views[NEON]["label"] = "probe"
    monkeypatch.setenv("REX_TRACK_SESSION", inherited)
    result = spawn.spawn_track(SimpleNamespace(anchor="job", repo=str(tmp_path / "probe")), ["true"])
    assert result["session"] == "probe"
    assert_placement(calls[-1], NEON)


@pytest.mark.parametrize("label", [None, "custom"])
def test_new_session(fleet, label):
    views, calls = fleet
    views[HOME_SID]["label"] = label or "job"
    result = spawn.spawn_track(SimpleNamespace(anchor="job", new_session=True, session=label), ["true"])
    assert calls[0] == ["rex", "api", "call", "session.create", json.dumps({"label": label or "job"})]
    assert result["session"] == (label or "job")
    assert_placement(calls[-1], "session:fresh")


@pytest.mark.parametrize("windows", [[], [window("other-track")], None])
def test_failed_window_rolls_back_only_empty_new_id(fleet, monkeypatch, windows):
    _, calls = fleet

    def fail(cmd, **kwargs):
        if cmd[1] == "ls":
            return {"sessions": [{"session_id": HOME_SID, "label": "target"}]}
        if cmd[1] == "api":
            return {"session_id": "session:fresh"}
        if cmd[1:3] == ["session", "inspect"]:
            assert cmd[3] == "session:fresh"
            return {"windows": windows}
        raise RuntimeError("window failed")

    monkeypatch.setattr(spawn, "_run_json", fail)
    for new in (True, False):
        with pytest.raises(RuntimeError, match="window failed"):
            spawn.spawn_track(SimpleNamespace(anchor="job", new_session=new, session="target"), ["true"])
    assert calls == ([["rex", "session", "kill", "session:fresh"]] if windows == [] else [])


@pytest.mark.parametrize("tier", ["neon", "astra", "astra-fast", "opus", "local", None])
def test_affinity_and_overrides(fleet, monkeypatch, tier):
    _, calls = fleet
    monkeypatch.setenv("REX_TRACK_SESSION", NEON)
    monkeypatch.setattr(spawn, "resolve_astra_model", lambda: "gpt-6.3-astra")
    monkeypatch.setattr(spawn, "_resolve_local_target", lambda: ("ollama", "model"))
    monkeypatch.setattr(spawn, "_claim_local_slot", lambda *a, **kw: (None, None, None))
    args = SimpleNamespace(anchor="job", tier=tier)
    cmd = [] if tier else ["sh", "-c", "true"]
    result = spawn.spawn_track(args, cmd)
    assert calls[0] == ["rex", "ls", "--json"]
    assert result["session_id"] == NEON
    assert result["session"] == "neon"
    assert_placement(calls[-1], result["session_id"])
    args.same_session = True
    assert "session_id" not in spawn.spawn_track(args, cmd)
    assert len([c for c in calls if c[1:3] != ["session", "inspect"]]) == 3 and "-s" not in calls[-1]
    assert "unset REX_TRACK_SESSION" in calls[-1][-1]
    assert NEON not in str(calls[-1])


@pytest.mark.parametrize("flags,options", [
    (["--new-session"], {"new_session": True}), (["--session", "other"], {"session": "other"}),
])
def test_conflicts(flags, options):
    with pytest.raises(ValueError, match="cannot be combined"):
        spawn.spawn_track(SimpleNamespace(same_session=True, **options), [])
    with pytest.raises(SystemExit) as error:
        spawn.main(["--anchor", "job", "--same-session", *flags])
    assert error.value.code == 2


@pytest.mark.parametrize("target,expected", [
    ("neon", NEON), (NEON, NEON), ("custom", "session:fresh"),
])
def test_explicit_session(fleet, monkeypatch, target, expected):
    _, calls = fleet
    monkeypatch.setenv("REX_TRACK_SESSION", HOME_SID)
    result = spawn.spawn_track(SimpleNamespace(anchor="job", session=target), ["true"])
    assert result["session_id"] == expected
    assert_placement(calls[-1], expected)
    assert [json.loads(c[-1]) for c in calls if "session.create" in c] == (
        [{"label": "custom"}] if target == "custom" else []
    )


def test_missing_explicit_id_passes_through(fleet):
    _, calls = fleet
    assert spawn._resolve_session(
        None, "job", repo=None, explicit="session:missing", new=False, same=False, inherited=None,
    ) == ("session:missing", None, False)
    assert calls == [["rex", "ls", "--json"]]


@pytest.mark.parametrize("source", ["explicit", "inherited", "project"])
def test_label_affinity(fleet, monkeypatch, tmp_path, source):
    views, calls = fleet
    project = "neon" if source == "project" else "different-project"
    args = SimpleNamespace(anchor="job", repo=str(tmp_path / project))
    if source == "explicit":
        args.session = "neon"
    elif source == "inherited":
        monkeypatch.setenv("REX_TRACK_SESSION", "neon")
    monkeypatch.setenv("REX_BLOCK", WORKER)
    for label in ("main", "neon"):
        views[HOME_SID]["label"] = label
        spawn.spawn_track(args, ["true"])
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


def test_bus_isolated_session_helpers_and_migration(tmp_path):
    legacy = tmp_path / "legacy.db"
    import sqlite3

    with sqlite3.connect(legacy) as conn:
        conn.executescript("""
            CREATE TABLE tracks (
                block_id TEXT PRIMARY KEY,
                anchor TEXT NOT NULL DEFAULT '',
                window_label TEXT NOT NULL DEFAULT '',
                tier TEXT NOT NULL DEFAULT '',
                notify_chief INTEGER NOT NULL DEFAULT 0,
                updated_at TEXT NOT NULL
            );
            INSERT INTO tracks (block_id, anchor, window_label, tier, notify_chief, updated_at)
            VALUES ('block:legacy', 'old', 'old', 'neon', 0, '2026-12-12T00:00:00Z');
        """)

    old_meta = bus.get_track_meta("block:legacy", db_path=legacy)
    assert old_meta is not None
    assert old_meta["rex_session"] == ""
    assert old_meta["isolated_session"] is False

    # Preserve rex_session and isolated_session when omitted on later updates.
    first = bus.set_track_meta(
        "block:iso", anchor="iso", tier="neon", rex_session="session:iso", isolated_session=True, db_path=legacy
    )
    assert first["rex_session"] == "session:iso"
    assert first["isolated_session"] is True
    updated = bus.set_track_meta("block:iso", anchor="iso", auto_close=True, db_path=legacy)
    assert updated["rex_session"] == "session:iso"
    assert updated["isolated_session"] is True

    db = tmp_path / "bus.db"
    assert bus.is_chief_rex_session("", db_path=db) is False
    assert bus.is_auto_cleanable_rex_session("", db_path=db) is False
    assert bus.is_auto_cleanable_rex_session("session:missing", db_path=db) is False
    assert not db.exists()

    bus.set_track_meta("block:t1", anchor="t1", rex_session="session:iso-only", isolated_session=True, db_path=db)
    assert bus.is_auto_cleanable_rex_session("session:iso-only", db_path=db) is True

    bus.join_session(
        session_id="bus-neon", handle="neon-1", role="neon", block_id="block:n1",
        rex_session="session:neon-worker", db_path=db, use_env=False,
    )
    bus.leave_session(session_id="bus-neon", status="dead", db_path=db)
    assert bus.is_auto_cleanable_rex_session("session:neon-worker", db_path=db) is False

    bus.join_session(
        session_id="bus-chief", handle="chief-1", role="chief", block_id="block:c1",
        rex_session="session:probe-round11-review", db_path=db, use_env=False,
    )
    bus.leave_session(session_id="bus-chief", status="left", db_path=db)
    assert bus.is_chief_rex_session("session:probe-round11-review", db_path=db) is True
    assert bus.is_auto_cleanable_rex_session("session:probe-round11-review", db_path=db) is False

    # Any historical or active interactive row blocks auto-cleanup even if tracks had isolated_session=1.
    bus.set_track_meta("block:mixed", anchor="mixed", rex_session="session:mixed", isolated_session=True, db_path=db)
    bus.join_session(
        session_id="bus-user", handle="user-shell", role="interactive", block_id="block:u1",
        rex_session="session:mixed", db_path=db, use_env=False,
    )
    assert bus.is_auto_cleanable_rex_session("session:mixed", db_path=db) is False


@pytest.mark.parametrize("spawn_created", [True, False])
def test_shared_project_cleanup(fleet, monkeypatch, tmp_path, spawn_created):
    views, calls = fleet
    db = tmp_path / "bus.db"
    if not spawn_created:
        views["session:manual"] = {"label": "probe", "windows": []}
    tracks = [
        spawn.spawn_track(SimpleNamespace(anchor=f"job-{i}", tier=tier, repo=str(tmp_path / "probe"),
                                          bus_db_path=db), ["true"])
        for i, tier in enumerate(("neon", "astra", "astra", "astra"))
    ]
    sid = tracks[0]["session_id"]
    metadata = [bus.get_track_meta(t["block_id"], db_path=db) for t in tracks]
    assert {m["rex_session"] for m in metadata} == {sid}
    assert [m["isolated_session"] for m in metadata] == [spawn_created, False, False, False]
    assert {bus.get_session(t["bus_session_id"], db_path=db)["role"] for t in tracks} == {"worker", "neon"}
    assert bus.is_auto_cleanable_rex_session(sid, db_path=db) is spawn_created

    query, send = spawn._run_json, spawn._run_text
    done = set()

    def status(cmd, **kwargs):
        if cmd[-1] == "program_status" and cmd[cmd.index("-b") + 1] in done:
            return {"records": [{"state": "done"}]}
        return query(cmd, **kwargs)

    def close(cmd, **kwargs):
        if cmd[1:3] == ["window", "close"]:
            views[sid]["windows"] = [w for w in views[sid]["windows"] if w["window_id"] != cmd[-1]]
        elif cmd[1:3] == ["session", "kill"]:
            del views[cmd[-1]]
        return send(cmd, **kwargs)

    monkeypatch.setattr(spawn, "_run_json", status)
    monkeypatch.setattr(spawn, "_run_text", close)
    for i, track in enumerate(tracks):
        done.add(track["block_id"])
        result = spawn.cleanup_done([None], bus_db_path=db)
        assert [w["window_id"] for w in result["closed"]] == [track["window_id"]]
        if i < 3 or not spawn_created:
            assert not result["killed_sessions"]
            assert len(views[sid]["windows"]) == 3 - i
    assert [c[-1] for c in calls if c[1:3] == ["session", "kill"]] == ([sid] if spawn_created else [])


def test_cleanup_done_kills_emptied_isolated_session_and_guards_chief(monkeypatch, tmp_path):
    db = tmp_path / "cleanup.db"
    monkeypatch.setenv("REX_BUS_DB", str(db))
    monkeypatch.setenv("REX_CHIEF_WINDOW", "chief")
    monkeypatch.setenv("REX_BLOCK", "block:chief")

    bus.join_session(
        session_id="bus-chief", handle="chief-1", role="chief", block_id="block:chief",
        rex_session="session:probe-round11-review", db_path=db, use_env=False,
    )
    bus.set_track_meta(
        "block:empty-iso", anchor="old-iso", tier="neon",
        rex_session="session:empty-iso", isolated_session=True, db_path=db,
    )

    bus.set_track_meta("block:t1", anchor="t1", rex_session="session:iso", isolated_session=True, db_path=db)

    views = {
        "session:probe-round11-review": {
            "label": "probe-round11-review",
            "active_window_id": "window:chief",
            "windows": [window("chief", "app")],
        },
        "session:iso": {
            "label": "neon-track",
            "windows": [window("t1"), window("t2")],
        },
        "session:empty-iso": {"label": "empty-iso", "windows": []},
        "session:untracked-empty": {"label": "scratch", "windows": []},
        "session:partial": {
            "label": "partial",
            "windows": [window("done-one"), window("working-two")],
        },
    }
    calls = []

    def fake_json(cmd, **kwargs):
        calls.append(cmd)
        if cmd[1:3] == ["ls", "--json"]:
            return {"sessions": [{"session_id": sid, "label": v["label"]} for sid, v in views.items()]}
        if cmd[1:3] == ["session", "inspect"]:
            return views[cmd[3]]
        if cmd[-1] == "process":
            bid = cmd[cmd.index("-b") + 1]
            if bid == "block:working-two":
                return {"foreground": {"name": "pytest"}, "last_exit": None}
            return {"foreground": None, "last_exit": {"exit_code": 0}}
        if cmd[-1] == "program_status":
            bid = cmd[cmd.index("-b") + 1]
            state = "working" if bid == "block:working-two" else "done"
            return {"records": [{"state": state}]}
        return {}

    def fake_text(cmd, **kwargs):
        calls.append(cmd)
        if cmd[1:3] == ["window", "close"]:
            sid, wid = cmd[4], cmd[5]
            views[sid]["windows"] = [w for w in views[sid]["windows"] if w["window_id"] != wid]
        elif cmd[1:3] == ["session", "kill"]:
            views.pop(cmd[3], None)
        return ""

    monkeypatch.setattr(spawn, "_run_json", fake_json)
    monkeypatch.setattr(spawn, "_run_text", fake_text)

    res = spawn.cleanup_done([None], bus_db_path=db)
    killed_sids = [item["session_id"] for item in res["killed_sessions"]]
    assert killed_sids == ["session:iso", "session:empty-iso"]
    assert "session:probe-round11-review" in views
    assert "session:untracked-empty" in views
    assert "session:partial" in views
    assert len(views["session:partial"]["windows"]) == 1

    # Chief session recorded in bus.db is NEVER killed even if empty under a custom label.
    views["session:probe-round11-review"]["windows"] = []
    bus.set_track_meta(
        "block:chief-as-empty", anchor="x", rex_session="session:probe-round11-review",
        isolated_session=True, db_path=db,
    )
    assert spawn._safe_to_prune_session(None, "session:probe-round11-review", "chief", set(), bus_db_path=db) is False
    res2 = spawn.cleanup_done([None], bus_db_path=db)
    assert res2["killed_sessions"] == []
    assert "session:probe-round11-review" in views


@pytest.mark.parametrize("change", ["new_window", "sole_session", "renamed_chief", "chief_in_bus"])
def test_cleanup_rechecks_session_before_kill(fleet, monkeypatch, tmp_path, change):
    views, calls = fleet
    db = tmp_path / "cleanup_race.db"
    monkeypatch.setenv("REX_BUS_DB", str(db))
    bus.set_track_meta(WORKER, anchor="astra", rex_session=NEON, isolated_session=True, db_path=db)
    views[NEON]["windows"] = [window("astra")]
    send = spawn._run_text

    def query_done(args):
        if args[-1] == "program_status":
            return {"records": [{"state": "done"}]}
        if args[0] == "ls":
            return {"sessions": [{"session_id": sid, "label": v.get("label", sid.split(":")[1])}
                                 for sid, v in views.items()]}
        if args[:2] == ["session", "inspect"]:
            return views[args[2]]
        if args[-1] == "process":
            return {"foreground": None, "last_exit": {"exit_code": 0}}
        return {}

    monkeypatch.setattr(spawn, "_run_json", lambda cmd, **kw: calls.append(cmd) or query_done(cmd[1:]))

    def race(cmd, **kwargs):
        if cmd[-1] == "window:astra":
            if change == "new_window":
                views[NEON]["windows"] = [window("late-worker")]
            elif change == "sole_session":
                del views[HOME_SID]
            elif change == "renamed_chief":
                views[NEON]["label"] = "chief"
            else:
                bus.join_session(
                    session_id="c-race", handle="chief-race", role="chief", block_id="block:cr",
                    rex_session=NEON, db_path=db, use_env=False,
                )
        return send(cmd, **kwargs)

    monkeypatch.setattr(spawn, "_run_text", race)
    res = spawn.cleanup_done([None], bus_db_path=db)
    assert ["rex", "window", "close", "-s", NEON, "window:astra"] in calls
    assert ["rex", "session", "kill", NEON] not in calls
    assert res["killed_sessions"] == []
