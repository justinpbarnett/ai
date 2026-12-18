import os
import subprocess
import sys
from unittest.mock import Mock, call

import pytest

from rex_fixtures import FakeRexClient, bus_status_ev
from test_rex_bus import bridge_mod as bridge, bus_mod as bus

BID, SID = "block:w1", "session:1"
ROOT = frozenset({99})


@pytest.mark.parametrize("raw, seconds", [
    ("0:00.12", 0.12), ("01:23.45", 83.45), ("330:08.26", 19808.26),
    ("02:03:04", 7384), ("1-02:03:04", 93784), ("1-02:03:04.50", 93784.5),
    (" 25:00:00 ", 90000),
])
def test_ps_cputime(raw, seconds):
    assert bridge.parse_ps_cputime(raw) == pytest.approx(seconds)


@pytest.mark.parametrize("raw", [
    None, 12, "", "-", "abc", "12", "1:2:3:4", "-1:00", "1-02:03", "01:60", "01:02:60",
    "2-25:00:00", "1-24:00:00", "01:60:00", "0:00.NaN", "0:00.", "0:00e2", "0:-1",
    "9" * 400 + ":00",
])
def test_reject_invalid_cputime(raw):
    assert bridge.parse_ps_cputime(raw) is None


def test_sample_tree_with_cycle_and_malformed_rows(monkeypatch):
    output = """
        99 101 01:23.45
        100 99 00:02
        101 100 1-00:00:00
        102 99 0:00.55
        103 1 330:08.26
        104 99 bad
        bad 99 01:00
        105 bad 01:00
        106 99
        107 99 00:01 extra
    """
    run = Mock(return_value=subprocess.CompletedProcess([], 0, output))
    monkeypatch.setattr(bridge.subprocess, "run", run)
    assert bridge.sample_process_tree(99) == (frozenset({99, 100, 101, 102}), 86486.0)
    run.assert_called_once_with(
        ["ps", "-eo", "pid=,ppid=,time="], env={**os.environ, "LC_ALL": "C"},
        text=True, errors="replace", capture_output=True, timeout=3, check=False,
    )
    assert bridge.sample_process_tree(999) is None


@pytest.mark.parametrize("pid", [0, -1, True, 1.0, "1", None])
def test_tree_rejects_invalid_roots(pid):
    assert bridge._process_tree_stats(pid, {1: (0, 0.0), 0: (0, 0.0), -1: (0, 0.0)}) is None


@pytest.mark.parametrize("error", [None, OSError(), subprocess.TimeoutExpired("ps", 3)])
def test_ps_failure(monkeypatch, error):
    run = Mock(return_value=subprocess.CompletedProcess([], 1, "99 1 00:00"), side_effect=error)
    monkeypatch.setattr(bridge.subprocess, "run", run)
    assert bridge.sample_process_tree(99) is None


def test_live_process_tree():
    try:
        subprocess.run(["ps", "-p", str(os.getpid())], capture_output=True, timeout=3, check=True)
    except PermissionError:
        pytest.skip("OS policy denies execution of ps")
    with subprocess.Popen([sys.executable, "-c", "import sys; sys.stdin.read()"], stdin=subprocess.PIPE) as child:
        stats = bridge.sample_process_tree(os.getpid())
        assert stats is not None
        pids, cpu = stats
        assert {os.getpid(), child.pid} <= pids
        assert cpu >= 0


@pytest.mark.parametrize("info, expected", [
    (None, None), ([], None), ({}, None),
    ({"remote": True, "child": {"pid": 99}}, None),
    ({"host": "remote-box", "foreground": {"pid": 99}}, None),
    ({"last_exit": 0, "ancestors": [{"pid": 99}]}, None),
    ({"child": {"pid": 1}, "ancestors": [{"pid": 2}], "foreground": {"pid": 3}}, 1),
    ({"child": {"pid": True}, "ancestors": [{"pid": 1}, {"pid": 2}], "foreground": {"pid": 3}}, 2),
    ({"child": {"pid": 0}, "ancestors": [None], "foreground": {"pid": 3}}, 3),
    ({"host": " LOCAL ", "last_exit": {}, "child": {"pid": 2**31 - 1}}, 2**31 - 1),
    ({"child": {"pid": 2**31}, "ancestors": [{"pid": -1}], "foreground": {"pid": "99"}}, None),
])
def test_local_root_pid(info, expected):
    assert bridge._extract_local_root_pid(info) == expected


@pytest.fixture
def make_engine(tmp_path):
    def create(sampler=None, *, second_worker=False):
        bus.init_db()
        workers = {BID: 99}
        if second_worker:
            workers["block:w2"] = 200
        for bid in workers:
            bus.set_track_meta(bid)
        client = FakeRexClient(
            {"block:chief": "idle", **dict.fromkeys(workers, "working")},
            tails={bid: ["buffered"] for bid in workers},
            procs={bid: {"child": {"pid": pid}} for bid, pid in workers.items()},
        )
        engine = bridge.BridgeEngine(
            chief_target="chief", client=client, inbox_path=tmp_path / "inbox.jsonl",
            clock=lambda: 10.0, stale_working_timeout=6, process_sampler=sampler,
        )
        engine.refresh_topology(seed_states=True)
        return engine

    return create


def alerts():
    return [m for m in bus.list_inbox(for_agent="chief") if m["summary"].startswith("unresponsive:")]


@pytest.mark.parametrize("polls", [
    [(17, (ROOT, 1.0), 17)],
    [(12, (ROOT, 0.25), 10), (14, (ROOT, 0.75), 10), (17, (ROOT, 1.0), 17)],
    [(17, (ROOT | {100}, 0.0), 17), (24, (ROOT, 0.0), 24)],
    [(12, None, 10), (17, (ROOT, 1.0), 17)],
])
def test_silent_progress_updates_heartbeat(make_engine, polls):
    sampler = Mock(return_value=(ROOT, 0.0))
    engine = make_engine(sampler)
    engine._probe_workers(10)
    initial = bus.get_track_meta(BID)
    assert initial["tail_hash"]
    for now, sample, heartbeat in polls:
        sampler.return_value = sample
        engine._probe_workers(now)
        track = bus.get_track_meta(BID)
        assert track["track_state"] == "working"
        assert track["tail_hash"] == initial["tail_hash"]
        assert track["last_heartbeat_at"] == heartbeat + engine._wall_offset
        assert not track["unresponsive"]
        assert not alerts()
    assert sampler.call_args_list == [call(99)] * (len(polls) + 1)


@pytest.mark.parametrize("previously_active", [False, True])
def test_hung_worker_alerts_once_until_progress_resumes(make_engine, previously_active):
    sampler = Mock(return_value=(ROOT, 0.0))
    engine = make_engine(sampler)
    engine._probe_workers(10)
    now = 10
    if previously_active:
        sampler.return_value = (ROOT, 2.0)
        now += 7
        engine._probe_workers(now)
        assert not alerts()
    sampler.return_value = (ROOT, sampler.return_value[1] + 0.9)
    engine._probe_workers(now + 7)
    engine._probe_workers(now + 10)
    track = bus.get_track_meta(BID)
    assert track["track_state"] == "working" and track["unresponsive"]
    assert track["last_heartbeat_at"] == now + engine._wall_offset
    assert len(alerts()) == 1
    sampler.return_value = (ROOT, 5.0)
    engine._probe_workers(now + 12)
    assert not bus.get_track_meta(BID)["unresponsive"]


def test_changed_root_and_cpu_rollback_reset_without_progress(make_engine):
    new_root = frozenset({100})
    sampler = Mock(side_effect=[(ROOT, 0.0), (new_root, 8.0), (new_root, 1.0), (new_root, 2.0)])
    engine = make_engine(sampler)
    engine._probe_workers(10)
    engine.client.procs[BID] = {"child": {"pid": 100}}
    engine._probe_workers(12)
    engine._probe_workers(14)
    assert bus.get_track_meta(BID)["last_heartbeat_at"] == 10 + engine._wall_offset
    engine._probe_workers(17)
    assert bus.get_track_meta(BID)["last_heartbeat_at"] == 17 + engine._wall_offset
    assert not alerts()


def test_one_snapshot_per_sweep_even_on_failure(make_engine, monkeypatch):
    read = Mock(side_effect=[{99: (1, 0.0), 200: (1, 0.0)}, None, {99: (1, 1.0), 200: (1, 2.0)}])
    monkeypatch.setattr(bridge, "_read_ps_table", read)
    engine = make_engine(second_worker=True)
    for now in (10, 12, 17):
        engine._probe_workers(now)
    assert read.call_count == 3
    for bid in (BID, "block:w2"):
        assert bus.get_track_meta(bid)["last_heartbeat_at"] == 17 + engine._wall_offset
    assert not alerts()


def test_monkeypatched_sampler_and_baseline_lifecycle(make_engine, monkeypatch):
    engine = make_engine()
    sampler = Mock(return_value=(ROOT, 3.0))
    monkeypatch.setattr(bridge, "sample_process_tree", sampler)
    engine._probe_workers(10)
    sampler.assert_called_once_with(99)
    assert BID in engine._proc_probes
    engine.client.states[BID] = "idle"
    engine._probe_workers(12)
    assert BID not in engine._proc_probes
    engine.client.states[BID] = "working"
    engine.handle_ndjson_line(bus_status_ev(SID, BID, "working"))
    engine._probe_workers(14)
    assert BID in engine._proc_probes
    assert engine.detect_host_wake(20, 1)
    assert not engine._proc_probes
    engine._probe_workers(16)
    assert BID in engine._proc_probes
    engine.handle_ndjson_line(bus_status_ev(SID, BID, "blocked"))
    assert BID not in engine._proc_probes


def test_locality_lookup_is_lazy_and_cached(monkeypatch):
    blocks = [{"block_id": BID, "host_id": "here"}, {"block_id": "anonymous"}]
    rex = Mock(side_effect=[
        {"sessions": [{"session_id": SID}]},
        {"windows": [{"layers": [{"blocks": blocks}]}]},
        {"endpoint": "unix:///rex", "host_id": "here"},
    ])
    monkeypatch.setattr(bridge, "_rex_json", rex)
    monkeypatch.setenv("REX_SERVER", "unix:///rex")
    client = bridge.RexClient()
    topology = client.fetch_topology()
    assert topology[BID].host_id == "here"
    assert client.is_local_block(SID, "anonymous", topology["anonymous"])
    assert rex.call_count == 2
    assert client.is_local_block(SID, BID, topology[BID])
    assert client.is_local_block(SID, BID, topology[BID])
    assert rex.call_count == 3
    rex.assert_called_with(["whoami", "--json"], timeout=5)
    topology[BID].host = "remote-box"
    assert not client.is_local_block(SID, BID, topology[BID])


@pytest.mark.parametrize("identity", [
    {"endpoint": "ssh://remote", "host_id": "here"},
    {"endpoint": "unix:///rex", "host_id": "elsewhere"},
    {}, OSError("whoami unavailable"),
])
def test_unverified_host_id_never_samples(make_engine, monkeypatch, identity):
    engine = make_engine()
    engine.topology[BID].host_id = "here"
    engine.client.is_local_block = bridge.RexClient().is_local_block
    rex = Mock(side_effect=[identity])
    monkeypatch.setattr(bridge, "_rex_json", rex)
    read = Mock()
    monkeypatch.setattr(bridge, "_read_ps_table", read)
    engine._probe_workers(10)
    engine._probe_workers(17)
    rex.assert_called_once_with(["whoami", "--json"], timeout=5)
    read.assert_not_called()
    assert len(alerts()) == 1


@pytest.mark.parametrize("reason", ["host", "server", "remote", "missing_pid", "missing_rpc", "rpc_error"])
def test_unavailable_process_falls_back_to_tail(make_engine, monkeypatch, reason):
    sampler = Mock()
    engine = make_engine(sampler)
    if reason == "host":
        engine.topology[BID].host = "remote-box"
    elif reason == "server":
        monkeypatch.setenv("REX_SERVER", "ssh://remote")
        engine.client.is_local_block = bridge.RexClient().is_local_block
    elif reason == "remote":
        engine.client.procs[BID]["remote"] = True
    elif reason == "missing_pid":
        engine.client.procs[BID] = {"child": {}}
    elif reason == "missing_rpc":
        engine.client.get_process = None
    elif reason == "rpc_error":
        engine.client.get_process = Mock(side_effect=RuntimeError("unavailable"))
    engine._probe_workers(10)
    engine._probe_workers(17)
    sampler.assert_not_called()
    assert bus.get_track_meta(BID)["unresponsive"]
    assert len(alerts()) == 1


def test_failed_ps_still_alerts(make_engine, monkeypatch):
    engine = make_engine()
    monkeypatch.setattr(bridge, "_read_ps_table", lambda: None)
    engine._probe_workers(10)
    engine._probe_workers(17)
    assert len(alerts()) == 1
    assert not engine._proc_probes
