import ast
import inspect
import os
import signal
import subprocess
import sys
import time
from pathlib import Path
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
    def create(sampler=None, *, second_worker=False, io_probe=None):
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
            clock=lambda: 10.0, stale_working_timeout=6, process_sampler=sampler, io_probe=io_probe,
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


@pytest.mark.parametrize("identity", [{}, {"endpoint": "unix:///rex"}, OSError("whoami unavailable")])
def test_unverified_host_id_never_samples(make_engine, monkeypatch, identity):
    engine = make_engine()
    engine.topology[BID].host_id = "here"
    engine.client.block_locality = bridge.RexClient().block_locality
    rex = Mock(side_effect=[identity])
    monkeypatch.setattr(bridge, "_rex_json", rex)
    read = Mock()
    monkeypatch.setattr(bridge, "_read_ps_table", read)
    engine._probe_workers(10)
    engine._probe_workers(17)
    rex.assert_called_once_with(["whoami", "--json"], timeout=5)
    read.assert_not_called()
    assert len(alerts()) == 1


@pytest.mark.parametrize("reason", ["host", "server", "remote", "proc_host", "endpoint", "mismatch", "legacy"])
def test_remote_track_only_advances_on_output(make_engine, monkeypatch, reason):
    engine = make_engine()
    engine._proc_probes[BID] = (99, ROOT, 0.0)
    run = Mock(side_effect=AssertionError("remote PID must never be inspected locally"))
    monkeypatch.setattr(bridge.subprocess, "run", run)
    if reason == "host":
        engine.topology[BID].host = "remote-box"
    elif reason == "server":
        monkeypatch.setenv("REX_SERVER", "ssh://remote")
        engine.client.block_locality = bridge.RexClient().block_locality
    elif reason == "remote":
        engine.client.procs[BID].update(remote=True, last_exit=0)
    elif reason == "proc_host":
        engine.client.procs[BID] = {"host": "remote-box", "foreground": {"pid": 99}, "last_exit": 0}
    elif reason == "legacy":
        engine.client.is_local_block = Mock(return_value=False)
    else:
        engine.topology[BID].host_id = "here"
        engine.client.block_locality = bridge.RexClient().block_locality
        identity = ({"endpoint": "ssh://remote", "host_id": "here"} if reason == "endpoint"
                    else {"endpoint": "unix:///rex", "host_id": "elsewhere"})
        rex = Mock(return_value=identity)
        monkeypatch.setattr(bridge, "_rex_json", rex)

    engine._probe_workers(10)
    initial = bus.get_track_meta(BID)
    assert initial["tail_hash"]
    assert BID not in engine._proc_probes
    engine._probe_workers(17)
    quiet = bus.get_track_meta(BID)
    assert not quiet["unresponsive"]
    assert quiet["last_heartbeat_at"] == initial["last_heartbeat_at"] == 10 + engine._wall_offset
    assert quiet["tail_hash"] == initial["tail_hash"]
    engine.client.tails[BID].append("new output")
    engine._probe_workers(20)
    changed = bus.get_track_meta(BID)
    assert changed["last_heartbeat_at"] == 20 + engine._wall_offset
    assert changed["tail_hash"] != initial["tail_hash"]
    assert not changed["unresponsive"]
    assert not alerts()
    run.assert_not_called()
    if reason in {"endpoint", "mismatch"}:
        rex.assert_called_once_with(["whoami", "--json"], timeout=5)


@pytest.mark.parametrize("reason", ["missing_pid", "missing_rpc", "rpc_error", "remote_exit"])
def test_unavailable_process_falls_back_to_tail(make_engine, reason):
    sampler = Mock()
    engine = make_engine(sampler)
    if reason == "remote_exit":
        engine.client.procs[BID] = {"remote": True, "last_exit": 0, "child": None, "foreground": None}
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


@pytest.mark.parametrize("active", [True, False])
def test_io_probe_only_at_timeout(make_engine, active):
    sampler = Mock(return_value=(ROOT, 0.0))
    io_probe = Mock(return_value=active)
    engine = make_engine(sampler, io_probe=io_probe)
    engine._probe_workers(10)
    sampler.return_value = (ROOT, 0.9)
    engine._probe_workers(14)
    io_probe.assert_not_called()
    assert not alerts()
    engine._probe_workers(16)
    io_probe.assert_called_once_with(ROOT, 10 + engine._wall_offset)
    track = bus.get_track_meta(BID)
    assert track["last_heartbeat_at"] == (16 if active else 10) + engine._wall_offset
    assert track["unresponsive"] is (not active)
    assert len(alerts()) == (0 if active else 1)


def test_cpu_or_pid_progress_skips_io_at_timeout(make_engine):
    sampler = Mock(side_effect=[(ROOT, 0.0), (ROOT, 1.0), (ROOT | {101}, 1.0)])
    io_probe = Mock()
    engine = make_engine(sampler, io_probe=io_probe)
    for now in (10, 16, 22):
        engine._probe_workers(now)
    io_probe.assert_not_called()
    assert not alerts()


@pytest.mark.parametrize("injected", [True, False])
def test_synthetic_pids_never_reach_host_tools(make_engine, monkeypatch, injected):
    sampler = Mock(return_value=(ROOT, 0.0))
    engine = make_engine(sampler if injected else None)
    if not injected:
        monkeypatch.setattr(bridge, "sample_process_tree", sampler)
    run = Mock(side_effect=AssertionError("synthetic PID reached host tools"))
    monkeypatch.setattr(bridge.subprocess, "run", run)
    engine._probe_workers(10)
    engine._probe_workers(17)
    run.assert_not_called()
    assert len(alerts()) == 1


def test_monkeypatched_io_probe_receives_bus_exclusions(make_engine, monkeypatch):
    engine = make_engine(Mock(return_value=(ROOT, 0.0)))
    probe = Mock(return_value=True)
    monkeypatch.setattr(bridge, "sample_process_io", probe)
    engine._probe_workers(10)
    engine._probe_workers(17)
    db = engine.bus_db_path.resolve()
    probe.assert_called_once_with(
        ROOT, since=10 + engine._wall_offset,
        exclude_paths=frozenset({db, Path(f"{db}-wal"), Path(f"{db}-shm")}),
    )
    assert not alerts()


ESTABLISHED = "p99\nf3\nau\ntIPv4\nPTCP\nn127.0.0.1:10->127.0.0.1:20\nTST=ESTABLISHED\nTQR=0\nTQS=0\n"


def test_default_io_probe_tracks_a_quiet_worker_across_timeouts(make_engine, monkeypatch):
    engine = make_engine()
    engine.stale_working_timeout = 600
    engine._wall_offset = 0  # The real bus file is newer than both simulated heartbeats.
    tree = subprocess.CompletedProcess([], 0, "99 1 00:00.10\n")
    status = subprocess.CompletedProcess([], 0, "99 S\n")
    bus_fd = f"p99\nf4\nau\ntREG\nn{engine.bus_db_path}\n"
    run = Mock(side_effect=[
        tree, tree, status, subprocess.CompletedProcess([], 0, ESTABLISHED),
        tree, status, subprocess.CompletedProcess([], 0, bus_fd),
    ])
    monkeypatch.setattr(bridge.subprocess, "run", run)
    engine._probe_workers(10)
    engine._probe_workers(610)
    assert not alerts()
    assert bus.get_track_meta(BID)["last_heartbeat_at"] == 610
    engine._probe_workers(1210)
    assert len(alerts()) == 1
    assert [c.args[0][0] for c in run.call_args_list] == ["ps", "ps", "ps", "lsof", "ps", "ps", "lsof"]


def mock_io_commands(monkeypatch, output, *, ps="99 S+\n", lsof_rc=0):
    run = Mock(side_effect=[
        subprocess.CompletedProcess([], 0, ps),
        subprocess.CompletedProcess([], lsof_rc, output),
    ])
    monkeypatch.setattr(bridge.subprocess, "run", run)
    return run


@pytest.fixture
def quiet_tcp_worker(make_engine, monkeypatch):
    engine = make_engine()
    engine.stale_working_timeout = 600
    engine._wall_offset = 0
    monkeypatch.setattr(bridge, "_read_ps_table", lambda: {99: (1, 0.0)})
    engine._probe_workers(10)
    mock_io_commands(monkeypatch, ESTABLISHED)
    engine._probe_workers(610)
    assert bus.get_track_meta(BID)["last_heartbeat_at"] == 610
    assert not alerts()
    return engine


def test_frozen_tcp_socket_grants_only_one_stall_window(quiet_tcp_worker, monkeypatch):
    engine = quiet_tcp_worker
    assert engine._tcp_idle_probes[BID] == (99, frozenset({("99", "3", "127.0.0.1:10->127.0.0.1:20", "0", "0")}))
    mock_io_commands(monkeypatch, ESTABLISHED)
    engine._probe_workers(1210)
    track = bus.get_track_meta(BID)
    assert track["last_heartbeat_at"] == 610
    assert track["unresponsive"]
    assert len(alerts()) == 1


@pytest.mark.parametrize("change", ["wake", "blocked", "closed", "remote", "root"])
def test_tcp_baseline_is_scoped_to_continuous_local_work(quiet_tcp_worker, change):
    engine = quiet_tcp_worker
    assert BID in engine._tcp_idle_probes
    if change == "wake":
        assert engine.detect_host_wake(20, 1)
    elif change == "blocked":
        engine.handle_ndjson_line(bus_status_ev(SID, BID, "blocked"))
    elif change == "closed":
        engine._mark_block_closed(BID)
    elif change == "remote":
        engine.topology[BID].host = "remote-box"
        engine._probe_workers(640)
    else:
        engine.client.procs[BID] = {"child": {"pid": 100}}
        engine._probe_workers(640)
    assert BID not in engine._tcp_idle_probes


@pytest.mark.parametrize("before,after", [
    ("TQR=0", "TQR=9"), ("TQS=0", "TQS=4"), (":20", ":21"), ("f3", "f5"),
])
def test_tcp_changes_grant_another_window(quiet_tcp_worker, monkeypatch, before, after):
    engine = quiet_tcp_worker
    changed = ESTABLISHED.replace(before, after)
    mock_io_commands(monkeypatch, changed)
    engine._probe_workers(1210)
    assert bus.get_track_meta(BID)["last_heartbeat_at"] == 1210
    assert not alerts()
    mock_io_commands(monkeypatch, changed)
    engine._probe_workers(1810)
    assert len(alerts()) == 1


@pytest.mark.parametrize("progress", ["file", "output", "cpu", "pid"])
def test_progress_resets_frozen_tcp_grace(quiet_tcp_worker, monkeypatch, tmp_path, progress):
    engine = quiet_tcp_worker
    descriptors = ESTABLISHED
    if progress == "file":
        path = tmp_path / "result"
        path.write_text("progress")
        descriptors += f"f4\naw\ntREG\nn{path}\n"
    elif progress == "output":
        engine.client.tails[BID].append("progress")
    elif progress == "cpu":
        monkeypatch.setattr(bridge, "_read_ps_table", lambda: {99: (1, 1.0)})
    else:
        monkeypatch.setattr(bridge, "_read_ps_table", lambda: {99: (1, 0.0), 100: (99, 0.0)})
    mock_io_commands(monkeypatch, descriptors)
    engine._probe_workers(1210)
    assert BID not in engine._tcp_idle_probes
    assert bus.get_track_meta(BID)["last_heartbeat_at"] == 1210
    mock_io_commands(monkeypatch, ESTABLISHED)
    engine._probe_workers(1810)
    assert bus.get_track_meta(BID)["last_heartbeat_at"] == 1810
    assert not alerts()


@pytest.mark.parametrize("rc", [0, 1])
def test_io_tcp_filters_processes_and_accepts_partial_output(monkeypatch, rc):
    run = mock_io_commands(monkeypatch, ESTABLISHED, ps="99 S+\n100 T\n101 Z+\n102 R\n", lsof_rc=rc)
    assert bridge.sample_process_io(frozenset({99, 100, 101, 102}), since=10)
    opts = dict(text=True, errors="replace", capture_output=True, timeout=2, shell=False, check=False)
    assert run.call_args_list == [
        call(["ps", "-p", "99,100,101,102", "-o", "pid=,stat="], env={**os.environ, "LC_ALL": "C"}, **opts),
        call(["lsof", "-nP", "-F", "fatPTn", "-p", "99,102"], **opts),
    ]


@pytest.mark.parametrize("output,active", [
    (ESTABLISHED.replace("ESTABLISHED", "LISTEN"), False),
    (ESTABLISHED.replace("PTCP", "PUDP"), False),
    ("p99\nf3\nPTCP\nf4\nTST=ESTABLISHED", False),
    ("p99\nf3\nPTCP\np100\nf4\nTST=ESTABLISHED", False),
    (ESTABLISHED + "f4\nPTCP\nTST=LISTEN", True),
    (ESTABLISHED + "p100\nf4\nPTCP\nTST=LISTEN", True),
    (ESTABLISHED.replace("p99", "p100"), False),
])
def test_io_tcp_record_boundaries(monkeypatch, output, active):
    mock_io_commands(monkeypatch, output)
    assert bridge.sample_process_io(ROOT, since=10) is active


@pytest.mark.parametrize("status", ["T+", "Z", "Zs"])
def test_io_stopped_or_zombie_skips_lsof(monkeypatch, status):
    run = mock_io_commands(monkeypatch, ESTABLISHED, ps=f"99 {status}\n")
    assert not bridge.sample_process_io(ROOT, since=10)
    assert run.call_count == 1


@pytest.mark.parametrize("access,kind,age,active", [
    ("w", "REG", -1, True), ("u", "REG", -1, True),
    ("w", "REG", 0, False), ("u", "REG", 1, False),
    ("r", "REG", -1, False), ("w", "CHR", -1, False),
])
def test_io_writable_file(monkeypatch, tmp_path, access, kind, age, active):
    path = tmp_path / "output file"
    path.write_text("updated")
    since = path.stat().st_mtime + age
    mock_io_commands(monkeypatch, f"p99\nf3\naw\ntREG\nn{tmp_path}/gone\nf4\na{access}\nt{kind}\nn{path}")
    assert bridge.sample_process_io(ROOT, since=since) is active


@pytest.mark.parametrize("name", ["/dev/null", "relative", "bus.db", "bus.db-wal", "bus.db-shm"])
def test_io_ignores_devices_relative_paths_and_bus_files(monkeypatch, tmp_path, name):
    excluded = frozenset((tmp_path / f"bus.db{suffix}").resolve() for suffix in ("", "-wal", "-shm"))
    if name.startswith("bus.db"):
        path = tmp_path / name
        path.touch()
        alias = tmp_path / "alias"
        alias.symlink_to(path)
        name = str(alias)
    elif name == "relative":
        monkeypatch.chdir(tmp_path)
        Path(name).touch()
    mock_io_commands(monkeypatch, f"p99\nf4\nau\ntREG\nn{name}\n")
    assert not bridge.sample_process_io(ROOT, since=0, exclude_paths=excluded)


@pytest.mark.parametrize("command", ["ps", "lsof"])
@pytest.mark.parametrize("failure", ["oserror", "timeout", "empty", "exit"])
def test_io_command_failures(monkeypatch, command, failure):
    result = {
        "oserror": OSError(), "timeout": subprocess.TimeoutExpired(command, 2),
        "empty": subprocess.CompletedProcess([], 0, ""),
        "exit": subprocess.CompletedProcess([], 2, "99 S\n" if command == "ps" else ESTABLISHED),
    }[failure]
    responses = [subprocess.CompletedProcess([], 0, "99 S\n")] if command == "lsof" else []
    monkeypatch.setattr(bridge.subprocess, "run", Mock(side_effect=[*responses, result]))
    assert not bridge.sample_process_io(ROOT, since=10)


@pytest.mark.skipif(sys.platform != "darwin", reason="macOS ps and lsof integration")
@pytest.mark.parametrize("mode", ["tcp", "file", "idle", "stopped"])
def test_live_process_io(tmp_path, mode):
    for command in ("ps", "lsof"):
        try:
            subprocess.run([command, "-p", str(os.getpid())], capture_output=True, timeout=3, check=False)
        except PermissionError:
            pytest.skip(f"OS policy denies execution of {command}")
    script = """
import socket, sys
mode, path = sys.argv[1:]
if mode in ("tcp", "stopped"):
    listener = socket.socket()
    listener.bind(("127.0.0.1", 0))
    listener.listen()
    client = socket.create_connection(listener.getsockname(), timeout=3)
    server, _ = listener.accept()
elif mode == "file":
    output = open(path, "w")
    output.write("progress")
    output.flush()
print("ready", flush=True)
sys.stdin.read()
"""
    since = time.time()
    with subprocess.Popen(
        [sys.executable, "-c", script, mode, str(tmp_path / "output")],
        stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
    ) as child:
        assert child.stdout.readline().strip() == "ready"
        pids = frozenset({child.pid})
        if mode == "stopped":
            assert bridge.sample_process_io(pids, since=since)
            try:
                child.send_signal(signal.SIGSTOP)
                _, status = os.waitpid(child.pid, os.WUNTRACED)
                assert os.WIFSTOPPED(status)
                assert not bridge.sample_process_io(pids, since=since)
            finally:
                child.send_signal(signal.SIGCONT)
        else:
            assert bridge.sample_process_io(pids, since=since) is (mode != "idle")


@pytest.mark.parametrize("state,flag,expected,stale", [
    ("working", 0, False, 601), ("working", 1, True, 601), ("idle", 1, False, 0),
])
def test_track_dict_uses_stored_alarm(state, flag, expected, stale):
    bus.init_db()
    bus.transition_track(BID, "worker", state, now=10, timeout=600)
    row = bus.get_track_meta(BID)
    row.update(unresponsive=flag, last_heartbeat_at=10)
    track = bus._track_dict(row, now=611)
    assert track["stale_seconds"] == stale
    assert track["unresponsive"] is expected


def test_disallow_stall_clears_alarm_and_tracks_progress_and_live_state():
    bus.init_db()
    bus.transition_track(BID, "worker", "working", now=10, timeout=600)
    assert bus.check_heartbeat(BID, "first", 10, 600) is None
    assert bus.check_heartbeat(BID, "first", 610, 600) == 600
    assert bus.get_track_meta(BID)["unresponsive"]
    assert bus.check_heartbeat(BID, "first", 620, 600, allow_stall=False) is None
    quiet = bus.get_track_meta(BID)
    assert not quiet["unresponsive"]
    assert quiet["last_heartbeat_at"] == 10
    assert bus.check_heartbeat(BID, "changed", 630, 600, allow_stall=False) is None
    changed = bus.get_track_meta(BID)
    assert changed["tail_hash"] == "changed"
    assert changed["last_heartbeat_at"] == 630
    assert not changed["unresponsive"]
    assert bus.check_heartbeat(BID, "", 1240, 600, process_active=True, allow_stall=False) is None
    assert bus.get_track_meta(BID)["last_heartbeat_at"] == 1240
    assert bus.check_heartbeat(BID, "", 1850, 600, live_state="idle", allow_stall=False) is None
    assert bus.get_track_meta(BID)["track_state"] == "idle"


def test_io_and_track_class_invariants():
    probe = ast.parse(inspect.getsource(bridge.sample_process_io))
    runs = [n for n in ast.walk(probe) if isinstance(n, ast.Call) and ast.unparse(n.func) == "subprocess.run"]
    assert len(runs) == 2
    for run in runs:
        options = {kw.arg: ast.literal_eval(kw.value) for kw in run.keywords if kw.arg in {"timeout", "check", "shell"}}
        assert 0 < options["timeout"] <= 3
        assert options["check"] is False
        assert options["shell"] is False
    track = ast.parse(inspect.getsource(bus._track_dict))
    for comparison in (n for n in ast.walk(track) if isinstance(n, ast.Compare)):
        source = ast.unparse(comparison)
        assert not ("stale" in source and "timeout" in source)
