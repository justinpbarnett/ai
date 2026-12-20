"""Local stop must reach detached workers without signaling unrelated processes."""

import os
import select
import signal
import subprocess
import sys
import uuid
from contextlib import contextmanager
from unittest.mock import Mock, call

import pytest

from test_rex_bus import bus_mod as bus, spawn_mod as spawn

BID = "block:worker"
ESCAPE = ["rex", "send-key", "-s", "session:test", "-b", BID, "escape"]
IDLE = "import sys; sys.stdin.read()"
DETACHED = """
import os, signal, sys
signal.signal(signal.SIGTERM, signal.SIG_IGN)
print(os.getppid(), os.getpid(), flush=True)
sys.stdin.read()
"""


@pytest.fixture
def pane(monkeypatch):
    run_id = f"test:{uuid.uuid4().hex}"
    bus.set_track_meta(BID, window_label="worker", run_id=run_id)
    bus.transition_track(BID, "worker", "working")
    monkeypatch.setattr(spawn, "_resolve_target", lambda *a, **kw: ("session:test", "", "", "worker", BID))
    rex = Mock()
    rex.process.return_value = {}
    monkeypatch.setattr(spawn, "_run_json", rex.process)
    monkeypatch.setattr(spawn, "_run_text", rex.send)
    return run_id, rex


@pytest.fixture
def live_ps():
    try:
        subprocess.run(["ps", "-p", str(os.getpid())], capture_output=True, check=True, timeout=3)
    except PermissionError:
        pytest.skip("OS policy denies execution of ps")


@contextmanager
def isolated(run_id, code=IDLE, *args):
    # Descendants inherit the pipe, so even an orphan ignoring TERM exits on
    # EOF if the test fails before the reaper can reach it.
    proc = subprocess.Popen(
        [sys.executable, "-c", code, *args], start_new_session=True,
        stdin=subprocess.PIPE, stdout=subprocess.PIPE, env={**os.environ, "REX_RUN_ID": run_id},
    )
    try:
        yield proc
    finally:
        proc.stdin.close()
        try:
            proc.wait(timeout=3)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait(timeout=3)
        proc.stdout.close()


def ready_pids(proc):
    assert select.select([proc.stdout], [], [], 5)[0], "worker did not start"
    return tuple(map(int, proc.stdout.readline().split()))


def assert_exited(*pids):
    rows = subprocess.check_output(["ps", "-ax", "-o", "pid=,stat="], text=True, errors="replace", timeout=3)
    live = {int(pid) for pid, stat in map(str.split, rows.splitlines()) if not stat.startswith("Z")}
    assert not live.intersection(pids)


def test_stop_wrapped_worker_and_detached_grandchild(pane, live_ps):
    run_id, rex = pane
    worker = f"import subprocess, sys; subprocess.Popen([sys.executable, '-c', {DETACHED!r}], start_new_session=True).wait()"
    wrapper = f"import subprocess, sys; subprocess.Popen([sys.executable, '-c', {worker!r}]).wait()"
    with isolated(run_id, wrapper) as shell:
        child, detached = ready_pids(shell)
        assert os.getpgid(child) == shell.pid and os.getpgid(detached) == detached
        rex.process.return_value = {"child": {"pid": shell.pid}}
        result = spawn.stop_target(BID, turn_epoch=1)
        assert rex.mock_calls == [
            call.process(["rex", "block", "call", "-s", "session:test", "-b", BID, "process"]),
            call.send(ESCAPE, timeout=3),
        ]
        assert result["stopped"] and result["survivors"] == []
        assert {shell.pid, child, detached} <= set(result["reaped_pids"])
        assert detached in result["sigkilled_pids"]
        assert shell.wait(timeout=2) == -signal.SIGTERM
        assert_exited(shell.pid, child, detached)


def test_orphan_only_by_environment_and_closed_pty(pane, live_ps):
    run_id, rex = pane
    orphan = "import os, sys; print(os.getpid(), flush=True); sys.stdin.read()"
    parent = f"import subprocess, sys; subprocess.Popen([sys.executable, '-c', {orphan!r}], start_new_session=True)"
    with (
        isolated(run_id, parent) as exited,
        isolated(run_id + "-other") as sibling,
        isolated("decoy", IDLE, f"echo REX_RUN_ID={run_id} ignored") as decoy,
    ):
        pid, = ready_pids(exited)
        assert exited.wait(timeout=3) == 0
        assert spawn.rex_safety.is_pid_alive(pid)
        rex.send.side_effect = RuntimeError("closed PTY")
        result = spawn.stop_target(BID)
        assert result["interrupt_error"] == "closed PTY"
        assert result["reaped_pids"] == [pid]
        assert result["survivors"] == []
        assert_exited(pid)
        assert sibling.poll() is None and decoy.poll() is None


def test_stale_epoch_leaves_worker_running(pane, monkeypatch):
    run_id, rex = pane
    reap = Mock()
    monkeypatch.setattr(spawn, "reap_block_processes", reap)
    with isolated(run_id) as proc:
        rex.process.return_value = {"child": {"pid": proc.pid}}
        assert spawn.stop_target(BID, turn_epoch=2)["reason"] == "stale_turn_epoch"
        assert proc.poll() is None
        assert not rex.mock_calls
        reap.assert_not_called()


@pytest.fixture
def signals(monkeypatch):
    sent = Mock()
    monkeypatch.setattr(os, "kill", sent.pid)
    monkeypatch.setattr(os, "killpg", sent.group)
    monkeypatch.setattr(os, "getpid", lambda: 10)
    monkeypatch.setattr(os, "getpgrp", lambda: 11)
    monkeypatch.setattr(os, "getuid", lambda: 502)
    monkeypatch.setattr(spawn, "_ps_commands", lambda *args: {})
    return sent


def reap(info, **kwargs):
    return spawn.reap_block_processes(info, settle_seconds=0, grace_seconds=0, kill_grace_seconds=0, **kwargs)


def test_protect_self_ancestors_daemons_and_shared_groups(signals, monkeypatch):
    rows = [
        "10 12 11 502 S python", "11 1 11 502 S leader", "12 1 13 502 S zsh",
        "20 1 21 502 S /Applications/Rex Server.app/Contents/MacOS/rex",
        "22 1 23 502 S python3", "24 1 25 502 S /Applications/Rex.app/Contents/MacOS/Rex",
        "26 1 27 502 Z gone", "28 1 29 503 S other", "30 1 31 0 S root",
        "32 1 33 502 S /usr/bin/login", "34 1 35 502 S rex-server",
    ]
    monkeypatch.setattr(spawn, "_ps_lines", lambda *args: rows)
    monkeypatch.setattr(spawn, "_ps_commands", lambda *args: {
        22: "/bin/python3 /bin/rex-chief-bridge run", 42: "python3 -c rex-server",
    })
    for row in rows:
        assert reap({"child": {"pid": int(row.split()[0])}})["survivors"] == []
    assert not signals.mock_calls

    rows.extend(["40 1 11 502 S worker", "41 40 13 502 S worker", "42 40 21 502 S python3",
                 "43 40 23 502 S worker", "44 40 25 502 S worker", "45 40 29 502 S worker"])
    result = reap({"child": {"pid": 40}})
    assert result["survivors"] == list(range(40, 46))
    signals.group.assert_not_called()
    assert signals.pid.call_args_list == [call(p, sig) for sig in (signal.SIGTERM, signal.SIGKILL) for p in range(40, 46)]


def test_login_tab_only_foreground_and_descendants(signals, monkeypatch):
    info = {"child": {"pid": 20, "name": "login", "user_id": 0},
            "ancestors": [{"pid": 21, "name": "zsh"}], "foreground": {"pid": 22, "name": "python3"}}
    idle = ["20 1 20 0 S login", "21 20 21 502 S zsh"]
    snapshots = iter([idle + ["22 21 22 502 S python3", "23 22 23 502 S worker"], idle])
    monkeypatch.setattr(spawn, "_ps_lines", lambda *args: next(snapshots))
    result = reap(info)
    assert result["reaped_pids"] == [22, 23]
    assert result["survivors"] == []
    assert signals.mock_calls == [call.group(22, signal.SIGTERM), call.group(23, signal.SIGTERM)]
    info["foreground"] = info["ancestors"][0]
    assert reap(info)["reaped_pids"] == []


def test_recheck_identity_and_group_before_kill(signals, monkeypatch):
    snapshots = iter([
        ["20 1 20 502 S wrapper", "21 20 21 502 S worker"],
        ["20 1 20 502 S unrelated", "21 1 21 502 S worker", "22 1 21 502 S rex"],
        ["20 1 20 502 S unrelated", "22 1 21 502 S rex"],
    ])
    monkeypatch.setattr(spawn, "_ps_lines", lambda *args: next(snapshots))
    result = reap({"child": {"pid": 20}})
    assert result["sigkilled_pids"] == [21] and not result["survivors"]
    assert signals.mock_calls == [
        call.group(20, signal.SIGTERM), call.group(21, signal.SIGTERM), call.pid(21, signal.SIGKILL),
    ]


def test_linux_run_id_is_exact_environment_entry(monkeypatch):
    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.setattr(os, "access", lambda *args: True)
    values = {20: b"X=x\0REX_RUN_ID=job\0Y=y", 21: b"REX_RUN_ID=job2\0", 22: b"PROMPT=REX_RUN_ID=job\0"}
    monkeypatch.setattr(spawn.Path, "read_bytes", lambda path: values[int(path.parent.name)])
    assert spawn._run_processes("job", {}, set(values)) == {20}


def test_bsd_env_tail_excludes_argv_and_changed_commands(signals, monkeypatch):
    monkeypatch.setattr(sys, "platform", "darwin")
    rows = [f"{p} 1 {p} 502 S worker" for p in range(20, 25)]
    monkeypatch.setattr(spawn, "_ps_lines", lambda *args: rows)
    plain = dict.fromkeys(range(20, 25), "worker")
    plain[21] = "worker echo REX_RUN_ID=a.b now"
    env = {20: "worker X=y REX_RUN_ID=a.b", 21: plain[21] + " X=y", 22: "worker REX_RUN_ID=a.b2",
           23: "worker2 REX_RUN_ID=a.b", 24: "worker REX_RUN_ID=axb"}
    monkeypatch.setattr(spawn, "_ps_commands", lambda *args: env if args == ("eww", "-x") else plain)
    assert reap({}, run_id="a.b")["survivors"] == [20]
    assert signals.mock_calls == [call.group(20, signal.SIGTERM), call.group(20, signal.SIGKILL)]


def test_no_candidates_no_ps_or_sleep(monkeypatch):
    monkeypatch.setattr(spawn, "_stop_snapshot", Mock(side_effect=AssertionError))
    monkeypatch.setattr(spawn.time, "sleep", Mock(side_effect=AssertionError))
    for info in [{"records": [{}]}, {"last_exit": {"exit_code": 0}}, {"child": {"pid": True}},
                 {"remote": True, "child": {"pid": 20}}, {"host": "away", "foreground": {"pid": 30}}]:
        assert not any(spawn.reap_block_processes(info, run_id="bad id").values())


def test_escape_error_without_any_target_propagates(pane, tmp_path):
    _, rex = pane
    db = tmp_path / "untracked.db"
    rex.process.side_effect = RuntimeError("no process info")
    rex.send.side_effect = RuntimeError("closed PTY")
    with pytest.raises(RuntimeError, match="closed PTY"):
        spawn.stop_target(BID, bus_db_path=db)
    assert bus.get_track_meta(BID, db_path=db) is None


def test_remote_only_sends_escape(pane, monkeypatch):
    _, rex = pane
    monkeypatch.setattr(spawn, "reap_block_processes", Mock(side_effect=AssertionError))
    assert spawn.stop_target(BID, host="other", turn_epoch=1)["reason"] == "remote_epoch_unavailable"
    assert not rex.mock_calls
    assert spawn.stop_target(BID, host="other") == {"stopped": True, "block_id": BID}
    assert rex.mock_calls == [call.send(["rex", "-S", "other", *ESCAPE[1:]], timeout=3)]
