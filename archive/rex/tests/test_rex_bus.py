from __future__ import annotations

import ast
import base64
import concurrent.futures
import contextlib
import fcntl
import hashlib
import json
import os
import select
import shutil
import sqlite3
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

import pytest

from rex_fixtures import BusClient, EMPTY_PROMPT, ast_class_methods, bus_status_ev, load_rex_script

REX_DIR = Path(__file__).resolve().parents[1]
BUS_SCRIPT = REX_DIR / "rex-bus"
PING_SCRIPT = REX_DIR / "rex-ping-chief"
BRIDGE_SCRIPT = REX_DIR / "rex-chief-bridge"
SPAWN_SCRIPT = REX_DIR / "rex-spawn-track"

bus_mod = load_rex_script("rex_bus", BUS_SCRIPT)
ping_mod = load_rex_script("rex_ping_chief", PING_SCRIPT)
bridge_mod = load_rex_script("rex_chief_bridge", BRIDGE_SCRIPT)
spawn_mod = load_rex_script("rex_spawn_track", SPAWN_SCRIPT)


def _decode_osc(seq: str) -> dict[str, str]:
    assert seq.startswith("\x1b]7501;")
    assert seq.endswith("\x1b\\")
    pairs: dict[str, str] = {}
    for pair in seq[len("\x1b]7501;") : -len("\x1b\\")].split(":"):
        k, v = pair.split("=", 1)
        pairs[k] = v
    return pairs


def _register_workers(engine, *block_ids):
    db_path = bus_mod.init_db(engine.bus_db_path)
    for bid in block_ids:
        bus_mod.set_track_meta(bid, db_path=db_path)


def test_delivery_lock_bounded_pool(tmp_path: Path) -> None:
    db_path = tmp_path / "bus.db"
    for index in range(50):
        with bus_mod.delivery_lock(f"worker-{index}", db_path=db_path):
            pass
    locks = set(tmp_path.glob(f".{db_path.name}.*.lock"))
    assert 0 < len(locks) <= 16
    assert locks <= {tmp_path / f".{db_path.name}.delivery.{slot:02d}.lock" for slot in range(16)}


def test_delivery_lock_timeout(tmp_path: Path) -> None:
    db_path = tmp_path / "bus.db"
    recipient = "Worker"
    slot = int.from_bytes(hashlib.sha256(recipient.lower().encode()).digest()[:4], "big") % 16
    lock_path = tmp_path / f".{db_path.name}.delivery.{slot:02d}.lock"
    with lock_path.open("a") as held:
        fcntl.flock(held, fcntl.LOCK_EX)
        for timeout in (0.15, 0):
            start = time.monotonic()
            with pytest.raises(TimeoutError) as error:
                with bus_mod.delivery_lock(recipient, db_path=db_path, timeout=timeout):
                    pytest.fail("acquired a contended lock")
            assert timeout <= time.monotonic() - start < (1.0 if timeout else 0.1)
            assert str(error.value) == f"Timed out acquiring delivery lock for {recipient!r} after {timeout:.2f}s"
    with bus_mod.delivery_lock(recipient, db_path=db_path, timeout=0):
        pass


@pytest.mark.parametrize("timeout", [-1, float("nan"), float("inf")])
def test_delivery_lock_invalid_timeout(tmp_path: Path, timeout: float) -> None:
    with pytest.raises(ValueError, match="timeout must be a non-negative finite number"):
        with bus_mod.delivery_lock("worker", db_path=tmp_path / "bus.db", timeout=timeout):
            pass


def test_rex_bus_wal_mode_and_concurrent_writes(tmp_path: Path) -> None:
    db_path = tmp_path / "bus.db"
    bus_mod.init_db(db_path)

    conn = sqlite3.connect(str(db_path))
    journal_mode = conn.execute("PRAGMA journal_mode").fetchone()[0]
    cols = {row[1] for row in conn.execute("PRAGMA table_info(messages)").fetchall()}
    tables = {row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    assert {"sessions", "session_aliases", "message_mentions"} <= tables
    conn.close()

    assert journal_mode.lower() == "wal"
    assert cols == {
        "id",
        "ts",
        "from_agent",
        "to_agent",
        "task_id",
        "state",
        "summary",
        "body",
        "artifacts_json",
        "needs_decision",
        "reply_to",
        "read_at",
        "delivery_policy",
        "delivered_at",
        "idempotency_key",
        "artifact_hashes_json",
        "run_id",
        "status",
        "from_session_id",
        "mentions_json",
        "channel",
    }

    def _writer(idx: int) -> int:
        env = bus_mod.send_message(
            to_agent="chief",
            from_agent=f"worker-{idx % 4}",
            state="done",
            summary=f"Concurrent item {idx}",
            body=f"Detailed line 1\nDetailed line 2 for {idx}",
            artifacts=[f"commit:abc{idx:03d}"],
            db_path=db_path,
        )
        return int(env["id"])

    with concurrent.futures.ThreadPoolExecutor(max_workers=12) as pool:
        ids = list(pool.map(_writer, range(40)))

    assert len(set(ids)) == 40
    stats = bus_mod.get_stats(db_path=db_path)
    assert stats["total"] == 40
    assert stats["unread"] == 40
    assert stats["by_recipient"]["chief"] == {"total": 40, "unread": 40}


def _bus_cli(*args):
    return json.loads(subprocess.check_output([sys.executable, BUS_SCRIPT, *args, "--json"], text=True))


def test_presence_cli_and_active_alias_ownership(monkeypatch):
    sid = subprocess.check_output(
        [sys.executable, BUS_SCRIPT, "join", "--handle", "@Ada", "--role", "chief", "--block", "local:a",
         "--session-id", "first", "--print-id"], text=True,
    ).strip()
    assert sid == "first"
    monkeypatch.setenv("REX_SESSION_ID", sid)
    assert _bus_cli("rename", "Ada-New")["aliases"] == ["ada"]
    assert _bus_cli("join", "--block", "local:a")["handle"] == "ada-new"
    with pytest.raises(ValueError, match="already in use"):
        bus_mod.join_session(handle="ADA", block_id="local:b")
    other = _bus_cli("join", "--handle", "ada", "--block", "local:b", "--auto-suffix")
    assert other["handle"] == "ada-1"
    assert _bus_cli("rename", "ada", "--block", "local:a")["aliases"] == ["ada-new"]
    assert [r["handle"] for r in _bus_cli("who", "--role", "chief")] == ["ada"]
    assert _bus_cli("leave", "--session-id", sid)["left"]
    assert _bus_cli("leave", "--session-id", sid) == {"left": False, "reason": "not_found"}
    assert len(_bus_cli("who", "--all")) == 2
    assert bus_mod.get_session(sid)["aliases"] == []
    assert _bus_cli("rename", "ada-new", "--block", "local:b")["handle"] == "ada-new"


def test_provisional_names_and_atomic_suffixes():
    assert bus_mod.validate_handle(" @Foo-BAR2 ") == "foo-bar2"
    for bad in ["a", "3abc", "a_b", "abc.xyz", "a" * 33, "@@example", *bus_mod.RESERVED_HANDLES]:
        with pytest.raises(ValueError):
            bus_mod.validate_handle(bad)
    assert bus_mod.normalize_provisional_handle("@---Foo...BAR--89!") == "foo-bar-89"
    for raw in ["", "a", "123", " % "]:
        assert bus_mod.HANDLE_RE.fullmatch(bus_mod.normalize_provisional_handle(raw))
    assert bus_mod.join_session(window_label="Chief")["handle"] == "chief-1"
    assert bus_mod.join_session(window_label="chief")["handle"] == "chief-2"
    with pytest.raises(ValueError):
        bus_mod.join_session(handle="chief")

    def join(i):
        return bus_mod.join_session(handle="a" * 32, auto_suffix=True, block_id=f"local:{i}")["handle"]

    with concurrent.futures.ThreadPoolExecutor(max_workers=5) as pool:
        assert set(pool.map(join, range(5))) == {"a" * 32, *("a" * 30 + f"-{i}" for i in range(1, 5))}


def test_join_metadata_idempotence_and_prune(monkeypatch):
    bus_mod.set_track_meta("block:x", parent_session_id="parent", parent_handle="creator")
    track = bus_mod.set_track_meta("block:x", auto_close=True)
    assert (track["parent_session_id"], track["parent_handle"]) == ("parent", "creator")
    view = {"session_id": "rex", "windows": [{"window_id": "win", "label": "chief",
            "layers": [{"blocks": [{"block_id": "block:x"}]}]}]}
    monkeypatch.setattr(subprocess, "run", lambda cmd, **kw: subprocess.CompletedProcess(cmd, 0, json.dumps(view)))
    first = bus_mod.join_session(block_id="block:x", now_ts=10)
    sid = first["session_id"]
    assert first["pid"] is None and first["role"] == "chief" and first["auto_close"]
    assert first["parent_handle"] == "creator" and first["parent_session_id"] == "parent"
    assert first["window_id"] == "win" and first["rex_session"] == "rex"
    adopted = bus_mod.join_session(block_id="block:x", pid=os.getpid(), now_ts=11)
    assert adopted["session_id"] == sid and adopted["joined_at"] == 10
    bus_mod.rename_session("new-name", session_id=sid)
    assert bus_mod.join_session(session_id=sid, harness="codex")["handle"] == "new-name"
    monkeypatch.setattr(bus_mod, "_pid_alive", lambda pid: False)
    replacement = bus_mod.join_session(block_id="block:x", handle="chief-1", pid=100)
    assert replacement["session_id"] != sid
    old = bus_mod.get_session(sid)
    assert old["status"] == "dead" and not old["aliases"]
    assert bus_mod.prune_dead_sessions(pid_alive_fn=lambda pid: False) == [replacement["session_id"]]
    assert bus_mod.get_active_session_by_block("block:x") is None


def test_cli_pid_walk_skips_transient_shells(monkeypatch):
    monkeypatch.setattr(os, "getppid", lambda: 42)
    commands = iter(["43 /bin/zsh -lc rex-bus join", "44 sh -c run", "45 codex"])

    def ps(cmd, **kwargs):
        assert cmd[:4] == ["ps", "-o", "ppid=,args=", "-p"]
        return subprocess.CompletedProcess(cmd, 0, next(commands))

    monkeypatch.setattr(subprocess, "run", ps)
    assert bus_mod._harness_pid() == 44


def _join(name, role="worker", **kwargs):
    return bus_mod.join_session(session_id=name, handle=name, block_id=f"local:{name}", role=role, **kwargs)


def _targets(msg):
    with sqlite3.connect(bus_mod.default_db_path()) as db:
        rows = db.execute("""
            SELECT session_id FROM message_mentions WHERE message_id=? AND wake_requested=1
              AND delivered_at IS NULL AND read_at IS NULL
        """, (msg["id"],))
        return {row[0] for row in rows}


def test_mentions_aliases_fences_and_sender(monkeypatch):
    _join("alice")
    _join("bob")
    _join("charlie")
    bus_mod.rename_session("robert", session_id="bob")
    monkeypatch.setenv("REX_SESSION_ID", "alice")
    msg = bus_mod.send_message(to_agent="main", summary="Hello (@BOB.) [@robert] @alice hi@charlie.com @file.py",
                               body="  ~~~python\n@charlie\n  ~~~\n```sh\n@charlie\n```")
    assert msg["from_session_id"] == msg["from_agent"] == "alice"
    assert _targets(msg) == {"bob"}
    assert [m["token"] for m in msg["mentions"]] == ["@bob", "@robert", "@alice"]
    assert bus_mod.list_inbox(for_agent="@bob")[0]["id"] == msg["id"]
    assert not bus_mod.list_inbox(for_agent="me")
    assert not _targets(bus_mod.send_message(to_agent="robert", summary="Quiet"))
    assert not _targets(bus_mod.send_message(to_agent="@bob", summary="Quiet", doorbell=False))
    bridge = bus_mod.send_message(to_agent="main", summary="@bob", from_agent="rex-bridge")
    assert not _targets(bridge) and bridge["from_session_id"] is None
    assert _targets(bus_mod.send_message(to_agent="main", target_session_id="charlie", summary="Hi")) == {"charlie"}


def test_chief_focus_fallback_and_doorbell_ownership():
    _join("older", "chief", now_ts=10)
    legacy = bus_mod.send_message(to_agent="chief", from_agent="test", state="done", summary="Legacy")
    assert not _targets(legacy) and legacy["doorbell"]
    assert [m["id"] for m in bus_mod.list_pending_chief_doorbells()] == [legacy["id"]]
    explicit = bus_mod.send_message(to_agent="chief", state="info", doorbell=True, summary="Ring once")
    assert _targets(explicit) == {"older"}
    assert [m["id"] for m in bus_mod.list_pending_chief_doorbells()] == [legacy["id"]]
    assert bus_mod.suppress_mention_wake(explicit["id"], "older")
    assert not _targets(explicit)
    assert [m["id"] for m in bus_mod.list_pending_chief_doorbells()] == [legacy["id"]]
    _join("newer", "chief", now_ts=20)
    assert _targets(bus_mod.send_message(to_agent="chief", summary="Routine")) == set()
    assert _targets(bus_mod.send_message(to_agent="chief", summary="Done", state="done")) == {"newer"}
    assert _targets(bus_mod.send_message(to_agent="main", summary="@chief", focused_block_ids={"local:older"})) == {"older"}
    assert _targets(bus_mod.send_message(to_agent="@chief", summary="Hi", from_session_id="newer")) == {"older"}
    assert _targets(bus_mod.send_message(to_agent="@chiefs", summary="Hi")) == {"older", "newer"}
    bus_mod.leave_session(session_id="older")
    fallback = bus_mod.send_message(to_agent="@older", summary="Still here?")
    assert _targets(fallback) == {"newer"}
    assert fallback["mentions"][0]["fallback_note"] == "[fallback from departed @older]"
    assert bus_mod.resolve_session_or_fallback("older")["session_id"] == "newer"
    assert [m["id"] for m in bus_mod.list_inbox(for_agent="chief")] == [1, 2, 3, 4, 5, 6, 7]


def test_everyone_independent_inboxes_and_hook(monkeypatch):
    _join("alpha", "chief")
    _join("beta", "chief")
    _join("short", auto_close=True)
    _join("tracked")
    bus_mod.set_track_meta("local:tracked", auto_close=True)
    msg = bus_mod.send_message(to_agent="broadcast", summary="Morning")
    assert _targets(msg) == {"alpha", "beta"}
    assert not bus_mod.list_inbox(session_id="short")
    assert bus_mod.list_inbox(for_agent="@alpha", mark_read=True)[0]["read_at"]
    assert not bus_mod.list_inbox(session_id="alpha", unread=True)
    assert bus_mod.get_session("alpha")["last_seen_msg_id"] == msg["id"]
    assert bus_mod.read_message(msg["id"])["read_at"] is None
    assert _targets(msg) == {"beta"}
    monkeypatch.setenv("REX_BLOCK", "local:beta")
    assert bus_mod.list_inbox(for_agent="me", unread=True)[0]["read_at"] is None
    assert "Morning" in bus_mod.handle_hook_stdin()["hookSpecificOutput"]["additionalContext"]
    assert not bus_mod.handle_hook_stdin()
    beta = bus_mod.get_session("beta")
    assert beta["last_seen_msg_id"] == msg["id"] and beta["last_human_input_at"] > 0
    monkeypatch.delenv("REX_BLOCK")
    assert bus_mod.read_message(msg["id"])["read_at"]
    second = bus_mod.send_message(to_agent="main", summary="@everyone")
    assert bus_mod.read_message(second["id"], session_id="beta", mark_read=True)["read_at"]
    assert bus_mod.read_message(second["id"], for_agent="@alpha")["read_at"] is None
    assert _targets(bus_mod.send_message(to_agent="@workers", summary="Group")) == {"short", "tracked"}


def test_chat_cli_and_follow(monkeypatch):
    _join("target")
    plain = _bus_cli("say", "Plain text", "--channel", "dev", "--from", "someone")
    assert plain["to_agent"] == "main" and plain["channel"] == "dev" and plain["mentions_json"] == "[]"
    assert not bus_mod.has_message_mentions(plain["id"]) and not plain["doorbell"]
    forced = _bus_cli("say", "@target please review", "--force", "--reply-to", "1")
    assert forced["mentions"][0]["force"] and forced["reply_to"] == 1
    assert _targets(forced) == {"target"}
    quiet = _bus_cli("say", "Quiet", "--to", "@target", "--no-doorbell")
    assert not _targets(quiet)
    assert [m["id"] for m in _bus_cli("tail", "--channel", "dev")] == [1]
    assert [m["id"] for m in _bus_cli("tail", "--limit", "2")] == [2, 3]
    monkeypatch.setenv("REX_SESSION_ID", "target")
    assert [m["id"] for m in _bus_cli("tail", "--mentions-only", "--for", "me")] == [2, 3]
    assert _bus_cli("who")[0]["pending_wakes"] == 1
    assert _bus_cli("who")[0]["unread_mentions"] == 2
    with subprocess.Popen([sys.executable, BUS_SCRIPT, "tail", "--limit", "1", "--follow", "--json"],
                          stdout=subprocess.PIPE, text=True) as proc:
        try:
            assert select.select([proc.stdout], [], [], 5)[0]
            assert json.loads(proc.stdout.readline())["id"] == 3
            _bus_cli("say", "Next post")
            assert select.select([proc.stdout], [], [], 5)[0]
            assert json.loads(proc.stdout.readline())["id"] == 4
        finally:
            proc.terminate()


def test_bridge_wake_lifecycle_and_formatting():
    _join("first", "chief")
    msg = bus_mod.send_message(to_agent="first", from_agent="alice", summary="Hi")
    assert bus_mod.request_mention_wake(msg["id"], "first")
    assert bus_mod.has_pending_mention_wake(msg["id"])
    assert bus_mod.suppress_mention_wake(msg["id"], "first")
    assert not bus_mod.has_pending_mention_wake(msg["id"])
    assert bus_mod.request_mention_wake(msg["id"], "first")
    bus_mod.leave_session(session_id="first")
    _join("second", "chief")
    assert bus_mod.reroute_departed_mention(msg["id"], "first", "second", fallback_token=msg["mentions"][0]["token"])
    assert _targets(msg) == {"second"}
    assert bus_mod.list_pending_session_mentions()[0]["fallback_note"] == "[fallback from departed @first]"
    group = bus_mod.send_message(to_agent="@all", from_agent="bob", summary="Hello")
    assert bus_mod.format_mention_wake([msg], target_handle="second") == (
        "[rex-bus #1 @alice -> @second | info] Hi (run: rex-bus read 1)"
    )
    assert bus_mod.format_mention_wake([msg, group], target_handle="second") == (
        "[rex-bus #1,#2 @alice,@bob -> @second] 2 mentions (run: rex-bus inbox --for me --unread)"
    )
    assert bus_mod.mark_mention_delivered([1, 2], "second", now_ts=10) == 2
    assert bus_mod.mark_mention_delivered([1, 2], "second") == 0
    assert bus_mod.last_everyone_delivered_at("second") == 10
    assert not bus_mod.list_pending_session_mentions()
    assert len(bus_mod.list_inbox(session_id="second", unread=True)) == 2


def test_hook_me_by_track_name_and_rejoin_inference(monkeypatch):
    original = bus_mod.join_session(block_id="local:one", handle="agent-one", now_ts=1)
    assert original["role"] == "interactive"
    assert bus_mod.join_session(block_id="local:one", harness="neon")["role"] == "interactive"
    monkeypatch.setenv("REX_RUN_ID", "run-1")
    assert bus_mod.join_session(block_id="local:one")["role"] == "interactive"
    monkeypatch.setenv("REX_TRACK_TIER", "neon")
    assert bus_mod.join_session(block_id="local:one")["role"] == "interactive"
    monkeypatch.setenv("REX_TRACK_NAME", "agent-one")
    rejoined = bus_mod.join_session(block_id="local:one", harness="neon")
    assert rejoined["session_id"] == original["session_id"] and rejoined["role"] == "neon"
    bus_mod.send_message(to_agent="@agent-one", summary="Check")
    output = bus_mod.handle_hook_stdin(for_agent="me")
    assert "for agent-one (1)" in output["hookSpecificOutput"]["additionalContext"]
    current = bus_mod.get_session(original["session_id"])
    assert current["last_active_at"] == current["last_human_input_at"] > 0
    assert not bus_mod.handle_hook_stdin(for_agent="me", raw_stdin='{"hook_event_name":"Stop"}')
    assert bus_mod.get_session(original["session_id"])["last_human_input_at"] == current["last_human_input_at"]


def test_join_role_precedence(monkeypatch):
    def unexpected_ps(*args, **kwargs):
        pytest.fail("A higher-priority role already matched")

    monkeypatch.setenv("REX_AGENT_ROLE", "invalid")
    monkeypatch.setenv("REX_TRACK_NAME", " build ")
    monkeypatch.setenv("REX_TRACK_TIER", " NeOn ")
    monkeypatch.setenv("REX_CHIEF_WINDOW", "Lead")
    assert _bus_cli("join", "--role", "interactive", "--window-label", "lead", "--pid", "42")["role"] == "interactive"
    monkeypatch.setattr(subprocess, "run", unexpected_ps)

    def join(**kwargs):
        return bus_mod.join_session(pid=42, window_label=" LEAD ", **kwargs)["role"]

    with pytest.raises(ValueError, match="Invalid role"):
        join()
    assert join(role="chief") == "chief"
    monkeypatch.setenv("REX_AGENT_ROLE", " WoRKer ")
    assert join() == "worker"
    monkeypatch.setenv("REX_AGENT_ROLE", "  ")
    assert join() == "neon"
    monkeypatch.setenv("REX_TRACK_TIER", "astra")
    assert join(harness="neon") == "worker"
    monkeypatch.setenv("REX_TRACK_NAME", "  ")
    assert join() == "chief"


@pytest.mark.parametrize("flag", ["--agent chief", "--agent=chief", "--agent chief-native", "--agent=chief-native"])
@pytest.mark.parametrize("parent", [False, True])
def test_join_chief_launch(monkeypatch, flag, parent):
    commands = ["/bin/zsh -lc run"] if parent else []
    commands.append(f"claude {flag} --resume")

    def ps(cmd, **kwargs):
        assert cmd[:4] == ["ps", "-o", "ppid=,args=", "-p"]
        return subprocess.CompletedProcess(cmd, 0, f"{int(cmd[-1]) + 1} {commands.pop(0)}")

    monkeypatch.setattr(subprocess, "run", ps)
    assert bus_mod.join_session(pid=42, window_label="Anticipate")["role"] == "chief"
    assert not commands


def test_join_interactive_ignores_distant_chief_and_unusable_ps(monkeypatch):
    commands = iter(["43 codex --agent chief-review", "44 claude --agent chief"])
    monkeypatch.setattr(subprocess, "run", lambda cmd, **kw: subprocess.CompletedProcess(cmd, 0, next(commands)))
    assert bus_mod.join_session(pid=42)["role"] == "interactive"
    assert next(commands) == "44 claude --agent chief"
    monkeypatch.setattr(subprocess, "run", lambda cmd, **kw: subprocess.CompletedProcess(cmd, 0, "{}"))
    assert bus_mod.join_session(pid=43)["role"] == "interactive"


@pytest.mark.parametrize("role", ["chief", "worker"])
def test_join_preserves_role_on_rename(role):
    original = bus_mod.join_session(role=role, window_label="Anticipate")
    renamed = bus_mod.join_session(session_id=original["session_id"], handle="renamed")
    assert (renamed["role"], renamed["handle"]) == (role, "renamed")


def test_reroute_to_already_read_recipient_reconciles_legacy_read():
    _join("first", "chief")
    _join("second", "chief")
    msg = bus_mod.send_message(to_agent="@chiefs", summary="Both")
    bus_mod.read_message(msg["id"], mark_read=True, session_id="second")
    bus_mod.leave_session(session_id="first")
    assert bus_mod.reroute_departed_mention(msg["id"], "first", "second", fallback_token=bus_mod.get_session("first")["handle"])
    assert not bus_mod.list_pending_session_mentions()
    assert not bus_mod.list_inbox(for_agent="chief", unread=True)


def test_upgrade_early_presence_table_preserves_session_and_track(tmp_path):
    db_path = tmp_path / "presence.db"
    with sqlite3.connect(db_path) as db:
        db.executescript("""
            CREATE TABLE sessions (
                session_id TEXT PRIMARY KEY, handle TEXT NOT NULL, role TEXT NOT NULL, block_id TEXT NOT NULL,
                status TEXT NOT NULL, last_active_at REAL NOT NULL, joined_at REAL NOT NULL
            );
            INSERT INTO sessions VALUES ('sid', 'alice', 'chief', 'local:test', 'active', 1, 1);
            CREATE TABLE tracks (block_id TEXT PRIMARY KEY, anchor TEXT, window_label TEXT, tier TEXT,
                                 notify_chief INTEGER, updated_at TEXT);
            INSERT INTO tracks VALUES ('local:test', 'alice', 'chief', 'alpha', 0, '2026-01-01');
        """)
    row = bus_mod.get_session("sid", db_path=db_path)
    assert row["handle"] == "alice" and not row["auto_close"] and row["last_human_input_at"] == 0
    track = bus_mod.get_track_meta("local:test", db_path=db_path)
    assert track["anchor"] == "alice" and track["parent_session_id"] is None and track["parent_handle"] is None


def test_rex_bus_cli_send_read_thread_broadcast_and_stats(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    db_path = tmp_path / "bus.db"
    body_file = tmp_path / "notes.md"
    body_file.write_text("# Migration Plan\n- Step 1\n- Step 2\n", encoding="utf-8")

    env = {**os.environ, "REX_BUS_DB": str(db_path), "REX_TRACK_NAME": "worker-a"}

    def _run_bus(*args: str, stdin_text: str | None = None, extra_env: dict[str, str] | None = None) -> subprocess.CompletedProcess[str]:
        run_env = {**env, **(extra_env or {})}
        return subprocess.run(
            [sys.executable, str(BUS_SCRIPT), *args],
            input=stdin_text,
            text=True,
            capture_output=True,
            env=run_env,
            check=False,
        )

    long_summary = "x" * 200
    r1 = _run_bus(
        "send",
        "--to", "worker-b",
        "--state", "info",
        "--summary", long_summary,
        "--body-file", str(body_file),
        "--artifact", "docs/schema.sql",
        "--artifact", "https://example.com/pr/12",
        "--task-id", "PROJ-42",
        "--needs-decision", "Approve index rename?",
        "--json",
    )
    assert r1.returncode == 0, r1.stderr
    m1 = json.loads(r1.stdout)
    assert m1["id"] == 1
    assert m1["from_agent"] == "worker-a"
    assert m1["to_agent"] == "worker-b"
    assert len(m1["summary"]) == 140 and m1["summary"].endswith("…")
    assert m1["artifacts"] == ["docs/schema.sql", "https://example.com/pr/12"]
    assert m1["needs_decision"] == "Approve index rename?"
    assert "# Migration Plan" in m1["body"]

    r2 = _run_bus(
        "send",
        "--to", "worker-a",
        "--state", "working",
        "--summary", "Ack, reviewing index",
        "--stdin",
        "--reply-to", "1",
        "--json",
        stdin_text="Full review notes\nLine 2",
        extra_env={"REX_TRACK_NAME": "worker-b"},
    )
    assert r2.returncode == 0
    m2 = json.loads(r2.stdout)
    assert m2["from_agent"] == "worker-b"
    assert m2["reply_to"] == 1
    assert m2["body"] == "Full review notes\nLine 2"

    r3 = _run_bus(
        "send",
        "--to", "worker-b",
        "--state", "done",
        "--summary", "Index merged",
        "--reply-to", "2",
        "--json",
    )
    assert r3.returncode == 0

    rb = _run_bus(
        "send",
        "--to", "broadcast",
        "--state", "info",
        "--summary", "Staging freeze at 17:00 UTC",
        "--from", "chief",
        "--json",
    )
    assert rb.returncode == 0

    rt = _run_bus("thread", "2", "--json")
    assert rt.returncode == 0
    chain = json.loads(rt.stdout)
    assert [m["id"] for m in chain] == [1, 2, 3]

    ri = _run_bus("inbox", "--for", "worker-b", "--unread", "--json")
    assert ri.returncode == 0
    wb_msgs = json.loads(ri.stdout)
    assert [m["id"] for m in wb_msgs] == [1, 3, 4]

    ri_chief = _run_bus("inbox", "--for", "chief", "--unread", "--json")
    assert [m["id"] for m in json.loads(ri_chief.stdout)] == [4]

    rr = _run_bus("read", "1", "--mark-read", "--json")
    assert rr.returncode == 0
    assert json.loads(rr.stdout)["read_at"] is not None
    assert _run_bus("read", "999").returncode == 1

    rs = _run_bus("stats", "--json")
    assert rs.returncode == 0
    stats = json.loads(rs.stdout)
    assert stats["total"] == 4
    assert stats["unread"] == 3
    assert stats["by_recipient"]["worker-b"] == {"total": 2, "unread": 1}
    assert stats["by_recipient"]["broadcast"] == {"total": 1, "unread": 1}


def test_rex_bus_hook_stdin_silent_when_empty_and_emits_context(tmp_path: Path) -> None:
    db_path = tmp_path / "bus.db"
    env = {**os.environ, "REX_BUS_DB": str(db_path), "REX_TRACK_NAME": "worker-x"}

    p_empty = subprocess.run(
        [sys.executable, str(BUS_SCRIPT), "hook-stdin"],
        input=json.dumps({"hook_event_name": "UserPromptSubmit", "cwd": str(tmp_path / "demo")}),
        text=True,
        capture_output=True,
        env=env,
        check=True,
    )
    assert p_empty.stdout == ""

    p_bad = subprocess.run(
        [sys.executable, str(BUS_SCRIPT), "hook-stdin"],
        input="{broken-json",
        text=True,
        capture_output=True,
        env=env,
        check=True,
    )
    assert p_bad.stdout == ""

    bus_mod.send_message(
        to_agent="worker-x",
        from_agent="chief",
        state="steer",
        summary="Switch test target to staging",
        body="Full instructions\nStep 1\nStep 2",
        needs_decision="Confirm port 8443?",
        db_path=db_path,
    )
    bus_mod.send_message(
        to_agent="broadcast",
        from_agent="worker-y",
        state="info",
        summary="Lockfile updated on main",
        db_path=db_path,
    )

    p_hit = subprocess.run(
        [sys.executable, str(BUS_SCRIPT), "hook-stdin"],
        input=json.dumps({"hook_event_name": "UserPromptSubmit", "cwd": str(tmp_path / "demo")}),
        text=True,
        capture_output=True,
        env=env,
        check=True,
    )
    payload = json.loads(p_hit.stdout)
    hook_out = payload["hookSpecificOutput"]
    assert hook_out["hookEventName"] == "UserPromptSubmit"
    ctx = hook_out["additionalContext"]
    assert "Unread rex-bus messages for worker-x (2):" in ctx
    assert "[rex-bus #1 chief:steer] Switch test target to staging" in ctx
    assert "decision: Confirm port 8443?" in ctx
    assert "(run: rex-bus read 1)" in ctx
    assert "[rex-bus #2 worker-y:info] Lockfile updated on main" in ctx

    p_after = subprocess.run(
        [sys.executable, str(BUS_SCRIPT), "hook-stdin"],
        input=json.dumps({"hook_event_name": "UserPromptSubmit"}),
        text=True,
        capture_output=True,
        env=env,
        check=True,
    )
    assert p_after.stdout == ""


def test_ping_chief_to_bus_to_bridge_1line_doorbell_and_no_tail_dump(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    db_path = tmp_path / "bus.db"
    spool = tmp_path / "ping_queue.jsonl"
    body_file = tmp_path / "report.md"
    body_file.write_text("## Full Report\nLine 1\nLine 2\nTraceback details\n", encoding="utf-8")

    monkeypatch.setenv("REX_BUS_DB", str(db_path))
    monkeypatch.setattr(ping_mod, "_resolve_chief", lambda _t: ("session:1", "block:chief"))
    monkeypatch.setattr(ping_mod, "_chief_state", lambda _s, _b: "blocked")
    monkeypatch.setattr(ping_mod, "_rex_run", lambda args, timeout=10: None)

    rc = ping_mod.main([
        "--from", "track-api",
        "--state", "done",
        "--body-file", str(body_file),
        "--artifact", "commit:9f8e7d6",
        "--needs-decision", "Merge PR #101?",
        "--osc-stdout",
        "--json",
        "All 84 integration tests passed on staging",
    ])
    assert rc == 0
    raw_out = capsys.readouterr().out
    osc_end = raw_out.index("\x1b\\") + 2
    osc_seq = raw_out[:osc_end]
    res = json.loads(raw_out[osc_end:])

    fields = _decode_osc(osc_seq)
    assert fields["state"] == "done"
    assert fields["id"] == "ping"
    osc_msg = base64.b64decode(fields["msg"]).decode("utf-8")
    assert osc_msg.startswith("[rex-ping] bus#1 ")
    assert len(osc_msg) <= 145

    assert res["status"] == "queued"
    assert res["bus_id"] == 1
    assert res["text"] == "[rex-bus #1 track-api:done] All 84 integration tests passed on staging (run: rex-bus read 1)"

    stored = bus_mod.read_message(1, db_path=db_path)
    assert stored is not None
    assert stored["artifacts"] == ["commit:9f8e7d6"]
    assert stored["needs_decision"] == "Merge PR #101?"
    assert "Traceback details" in stored["body"]

    now = [100.0]
    client = BusClient(
        {"block:chief": "blocked", "block:w1": "working", "block:w2": "working"},
        active_wids={"window:w1"},  # focused on w1 — explicit ping still wakes Chief!
        focused_bids={"block:w1"},
        tails={"block:w2": ["ERROR line 1", "Stack trace line 2", "Secret multiline output"]},
    )
    eng = bridge_mod.BridgeEngine(
        chief_target="chief",
        client=client,
        inbox_path=tmp_path / "chief_inbox.jsonl",
        ping_queue_path=spool,
        bus_db_path=db_path,
        escalate_delay=10.0,
        clock=lambda: now[0],
    )
    _register_workers(eng, "block:w1", "block:w2")
    eng.refresh_topology(seed_states=True)
    eng.handle_ndjson_line(bus_status_ev("session:1", "block:w1", "done", app="rex-ping", msg=osc_msg, record_id="ping"))
    eng.maybe_flush()
    assert client.deliveries == []

    client.states["block:chief"] = "done"
    eng.handle_ndjson_line(bus_status_ev("session:1", "block:chief", "done"))
    now[0] += 2.0
    eng.maybe_flush()
    now[0] += 1.6
    eng.maybe_flush()
    assert len(client.deliveries) == 1
    doorbell = client.deliveries[0][2]
    assert doorbell == "[rex-bus #1 track-api:done] All 84 integration tests passed on staging (run: rex-bus read 1)"
    assert "\n" not in doorbell
    assert bus_mod.get_stats(db_path=db_path)["total"] == 1

    client.deliveries.clear()
    client.states["block:w2"] = "blocked"
    eng.handle_ndjson_line(bus_status_ev("session:1", "block:w2", "blocked", kind="permission", msg="Approve deploy?"))
    now[0] += 11.0
    eng.maybe_flush()
    now[0] += 1.6
    eng.maybe_flush()
    assert len(client.deliveries) == 1
    esc_doorbell = client.deliveries[0][2]
    assert esc_doorbell == "[rex-bus #2 track-ui:blocked] Approve deploy? (run: rex-bus read 2)"
    assert "\n" not in esc_doorbell
    assert "Stack trace line 2" not in esc_doorbell
    assert "Secret multiline output" not in esc_doorbell
    esc_env = bus_mod.read_message(2, db_path=db_path)
    assert esc_env is not None
    assert "Stack trace line 2" in esc_env["body"]
    assert "Secret multiline output" in esc_env["body"]


def test_ping_chief_direct_delivery_dedups_against_bridge_osc(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    db_path = tmp_path / "bus.db"
    sent: list[list[str]] = []
    monkeypatch.setattr(ping_mod, "_resolve_chief", lambda _t: ("session:1", "block:chief"))
    monkeypatch.setattr(ping_mod, "_chief_state", lambda _s, _b: "idle")
    monkeypatch.setattr(ping_mod, "_capture_prompt_lines", lambda _s, _b, lines=15: list(EMPTY_PROMPT))
    monkeypatch.setattr(ping_mod, "_rex_run", lambda args, timeout=10: sent.append(args))
    monkeypatch.setattr(ping_mod.time, "sleep", lambda _s: None)

    res = ping_mod.send_or_queue_ping(
        "Build finished",
        sender="track-api",
        state="done",
        bus_db_path=db_path,
        osc_tty="/nonexistent/tty",
    )
    assert res["status"] == "delivered"
    assert len(sent) == 2

    client = BusClient({"block:chief": "idle", "block:w1": "working"})
    eng = bridge_mod.BridgeEngine(
        chief_target="chief",
        client=client,
        inbox_path=tmp_path / "inbox.jsonl",
        bus_db_path=db_path,
    )
    _register_workers(eng, "block:w1")
    eng.refresh_topology(seed_states=True)
    eng.handle_ndjson_line(
        bus_status_ev("session:1", "block:w1", "done", app="rex-ping", msg=res["osc_msg"], record_id="ping")
    )
    eng.maybe_flush()
    assert client.deliveries == []


def test_mode_b_silent_done_writes_to_bus_db_without_wakeup(tmp_path: Path) -> None:
    now = [100.0]
    db_path = tmp_path / "bus.db"
    client = BusClient({"block:chief": "idle", "block:w1": "working"})
    eng = bridge_mod.BridgeEngine(
        chief_target="chief",
        client=client,
        inbox_path=tmp_path / "chief_inbox.jsonl",
        bus_db_path=db_path,
        clock=lambda: now[0],
    )
    _register_workers(eng, "block:w1")
    eng.refresh_topology(seed_states=True)
    eng.handle_ndjson_line(bus_status_ev("session:1", "block:w1", "done", app="pytest", msg="42 passed"))
    eng.maybe_flush()

    assert client.deliveries == []
    assert eng.inbox_logged_count == 1
    msgs = bus_mod.list_inbox(for_agent="chief", unread=True, db_path=db_path)
    assert len(msgs) == 1
    assert msgs[0]["from_agent"] == "track-api"
    assert msgs[0]["state"] == "done"
    assert msgs[0]["summary"] == "42 passed"


def test_spawn_track_exports_track_name_and_steer_bus_offload(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    db_path = tmp_path / "bus.db"
    monkeypatch.setenv("REX_BUS_DB", str(db_path))

    spawn_calls: list[list[str]] = []
    inspect_payload = {
        "windows": [
            {
                "window_id": "window:w1",
                "label": "track-api",
                "focused_block_id": "block:b1",
                "layers": [{"blocks": [{"block_id": "block:b1", "label": "shell", "creator_name": "com.superlogical.terminal"}]}],
            }
        ]
    }
    sent_cmds: list[list[str]] = []

    def fake_run_json(cmd: list[str], *, timeout: int = 12) -> Any:
        spawn_calls.append(cmd)
        if cmd[1:3] == ["ls", "--json"]:
            return {"sessions": [{"session_id": "session:1", "label": "main"}]}
        if "inspect" in cmd:
            return inspect_payload
        if "program_status" in cmd:
            return {"records": [{"state": "idle"}]}
        return {"window_id": "window:w1", "block_ids": ["block:b1"]}

    monkeypatch.setattr(spawn_mod, "_run_json", fake_run_json)
    monkeypatch.setattr(spawn_mod, "_run_text", lambda cmd, timeout=12: "❯ " if "capture" in cmd else sent_cmds.append(cmd) or "")

    spawn_mod.spawn_track(
        type("Args", (), {
            "anchor": "track-api", "repo": str(tmp_path), "cwd": None, "branch": None,
            "worktree": False, "host": None, "app": None, "agent": None,
            "session": "session:1", "focus": False, "no_keep_open": False,
            "auto_close": False, "notify_chief": False,
        })(),
        ["pytest", "-q"],
    )
    spawn_cmd = spawn_calls[-1]
    assert "REX_TRACK_NAME=track-api" in spawn_cmd
    assert "export REX_TRACK_NAME=track-api" in spawn_cmd[-1]

    rc_short = spawn_mod.main(["--steer", "track-api", "Re-run unit tests", "--json"])
    assert rc_short == 0
    out_short = json.loads(capsys.readouterr().out)
    assert out_short["via_bus"] is False
    assert out_short["text"] == "[chief-steer] Re-run unit tests"
    assert bus_mod.get_stats(db_path=db_path)["total"] == 0

    sent_cmds.clear()
    multi = "Please apply two fixes:\n1. Add WAL retry\n2. Re-run pytest with 'quotes' and $VARS"
    rc_multi = spawn_mod.main(["--steer", "track-api", multi, "--json"])
    assert rc_multi == 0
    out_multi = json.loads(capsys.readouterr().out)
    assert out_multi["via_bus"] is True
    assert out_multi["bus_id"] == 1
    assert out_multi["text"] == "[chief-steer rex-bus #1] Run: rex-bus read 1 --mark-read"
    assert "\n" not in out_multi["text"]
    assert sent_cmds[0][-1] == "[chief-steer rex-bus #1] Run: rex-bus read 1 --mark-read"
    env1 = bus_mod.read_message(1, db_path=db_path)
    assert env1 is not None
    assert env1["to_agent"] == "track-api"
    assert env1["from_agent"] == "chief"
    assert env1["state"] == "steer"
    assert env1["body"] == multi

    long_prompt = "Review the following migration plan carefully and verify all constraints: " + ("a" * 150)
    rc_long = spawn_mod.main(["--steer", "track-api", long_prompt, "--json"])
    assert rc_long == 0
    out_long = json.loads(capsys.readouterr().out)
    assert out_long["via_bus"] is True
    assert out_long["bus_id"] == 2
    assert out_long["text"] == "[chief-steer rex-bus #2] Run: rex-bus read 2 --mark-read"
    assert (bus_mod.read_message(2, db_path=db_path) or {})["body"] == long_prompt

    rc_via = spawn_mod.main(["--steer", "track-api", "Short bus steer", "--via-bus", "--json"])
    assert rc_via == 0
    out_via = json.loads(capsys.readouterr().out)
    assert out_via["via_bus"] is True
    assert out_via["bus_id"] == 3
    assert out_via["text"] == "[chief-steer rex-bus #3] Run: rex-bus read 3 --mark-read"
    assert (bus_mod.read_message(3, db_path=db_path) or {})["delivered_at"] is not None


def test_rex_bus_v1_schema_migration_preserves_existing_rows(tmp_path: Path) -> None:
    db_path = tmp_path / "legacy_v1.db"
    conn = sqlite3.connect(str(db_path))
    conn.executescript(
        """
        CREATE TABLE messages (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            ts TEXT NOT NULL,
            from_agent TEXT NOT NULL,
            to_agent TEXT NOT NULL,
            task_id TEXT NOT NULL DEFAULT '',
            state TEXT NOT NULL,
            summary TEXT NOT NULL,
            body TEXT NOT NULL DEFAULT '',
            artifacts_json TEXT NOT NULL DEFAULT '[]',
            needs_decision TEXT NOT NULL DEFAULT '',
            reply_to INTEGER,
            read_at TEXT
        );
        INSERT INTO messages (ts, from_agent, to_agent, task_id, state, summary, body)
        VALUES ('2026-12-09T01:00:00Z', 'worker-a', 'chief', 'T-1', 'info', 'First report', 'Full body 1');
        INSERT INTO messages (ts, from_agent, to_agent, task_id, state, summary, body)
        VALUES ('2026-12-09T01:30:00Z', 'chief', 'worker-a', 'T-2', 'steer', 'Queued audit', 'Full body 2');
        """
    )
    conn.commit()
    conn.close()

    m1 = bus_mod.read_message(1, db_path=db_path)
    m2 = bus_mod.read_message(2, db_path=db_path)
    assert m1 is not None and m1["summary"] == "First report" and m1["delivery_policy"] == "steer" and m1["delivered_at"] is None
    assert m1["from_session_id"] is None and m1["mentions"] == [] and m1["channel"] == "main"
    assert m2 is not None and m2["summary"] == "Queued audit" and m2["state"] == "steer" and m2["delivered_at"] is None

    conn = sqlite3.connect(str(db_path))
    tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
    conn.close()
    assert {"messages", "claims", "control", "doorbell_deliveries"}.issubset(tables)


def test_rex_bus_atomic_claims_contention_ttl_expiry_and_release(tmp_path: Path) -> None:
    db_path = tmp_path / "bus.db"
    t0 = 1_700_000_000.0

    def _race(idx: int) -> tuple[bool, str]:
        ok, info = bus_mod.claim_resource(
            "repo:deploy-lock", owner=f"worker-{idx}", ttl=300, note=f"run-{idx}", db_path=db_path, now_ts=t0
        )
        return (ok, info["owner"])

    with concurrent.futures.ThreadPoolExecutor(max_workers=8) as pool:
        results = list(pool.map(_race, range(8)))
    winners = [owner for ok, owner in results if ok]
    assert len(winners) == 1
    holder = winners[0]
    other = "worker-other"

    ok_other, info_other = bus_mod.claim_resource("repo:deploy-lock", owner=other, ttl=300, db_path=db_path, now_ts=t0 + 10)
    assert ok_other is False
    assert info_other["owner"] == holder
    assert info_other["acquired"] is False

    ok_renew, info_renew = bus_mod.claim_resource("repo:deploy-lock", owner=holder, ttl=600, note="renewed", db_path=db_path, now_ts=t0 + 50)
    assert ok_renew is True
    assert info_renew["note"] == "renewed"

    ok_rel_no, rel_no = bus_mod.release_resource("repo:deploy-lock", owner=other, force=False, db_path=db_path, now_ts=t0 + 60)
    assert ok_rel_no is False and rel_no["reason"] == "held_by_other"

    ok_takeover, info_take = bus_mod.claim_resource("repo:deploy-lock", owner=other, ttl=60, db_path=db_path, now_ts=t0 + 700)
    assert ok_takeover is True
    assert info_take["owner"] == other

    assert len(bus_mod.list_claims(include_expired=False, db_path=db_path, now_ts=t0 + 710)) == 1
    assert len(bus_mod.list_claims(include_expired=False, db_path=db_path, now_ts=t0 + 800)) == 0
    assert len(bus_mod.list_claims(include_expired=True, db_path=db_path, now_ts=t0 + 800)) == 1

    env = {**os.environ, "REX_BUS_DB": str(db_path)}
    c1 = subprocess.run([sys.executable, str(BUS_SCRIPT), "claim", "gpu:0", "--owner", "a", "--ttl", "300", "--json"], text=True, capture_output=True, env=env, check=False)
    assert c1.returncode == 0 and json.loads(c1.stdout)["acquired"] is True
    c2 = subprocess.run([sys.executable, str(BUS_SCRIPT), "claim", "gpu:0", "--owner", "b", "--ttl", "300", "--json"], text=True, capture_output=True, env=env, check=False)
    assert c2.returncode == 1 and json.loads(c2.stdout)["owner"] == "a"
    r1 = subprocess.run([sys.executable, str(BUS_SCRIPT), "release", "gpu:0", "--owner", "b", "--json"], text=True, capture_output=True, env=env, check=False)
    assert r1.returncode == 1
    r2 = subprocess.run([sys.executable, str(BUS_SCRIPT), "release", "gpu:0", "--owner", "a", "--json"], text=True, capture_output=True, env=env, check=False)
    assert r2.returncode == 0 and json.loads(r2.stdout)["released"] is True


def test_enqueue_auto_deliver_on_done_and_spawn_track_enqueue(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    db_path = tmp_path / "bus.db"
    monkeypatch.setenv("REX_BUS_DB", str(db_path))

    sent_cmds: list[list[str]] = []
    inspect_payload = {
        "windows": [{
            "window_id": "window:w1",
            "label": "track-api",
            "focused_block_id": "block:w1",
            "layers": [{"blocks": [{"block_id": "block:w1", "label": "shell", "creator_name": "com.superlogical.terminal"}]}],
        }]
    }

    def fake_run_json(cmd: list[str], *, timeout: int = 12) -> Any:
        if cmd[1:3] == ["ls", "--json"]:
            return {"sessions": [{"session_id": "session:1", "label": "work"}]}
        if "inspect" in cmd:
            return inspect_payload
        if "program_status" in cmd:
            return {"records": [{"state": "working"}]}
        return {}

    monkeypatch.setattr(spawn_mod, "_run_json", fake_run_json)
    monkeypatch.setattr(spawn_mod, "_run_text", lambda cmd, timeout=12: "❯ " if "capture" in cmd else sent_cmds.append(cmd) or "")

    rc = spawn_mod.main(["--steer", "track-api", "Run staging smoke tests next", "--enqueue", "--json"])
    assert rc == 0
    out = json.loads(capsys.readouterr().out)
    assert out["steered"] is False
    assert out["queued"] is True
    assert out["bus_id"] == 1
    assert out["delivery_policy"] == "enqueue"
    assert sent_cmds == []
    m1 = bus_mod.read_message(1, db_path=db_path)
    assert m1 is not None and m1["delivery_policy"] == "enqueue" and m1["delivered_at"] is None

    m2 = bus_mod.send_message(
        to_agent="track-api", from_agent="chief", state="info", delivery_policy="enqueue", summary="Second queued step", db_path=db_path
    )
    assert m2["id"] == 2

    now = [100.0]
    client = BusClient({"block:chief": "idle", "block:w1": "working"})
    eng = bridge_mod.BridgeEngine(
        chief_target="chief",
        client=client,
        inbox_path=tmp_path / "inbox.jsonl",
        bus_db_path=db_path,
        clock=lambda: now[0],
    )
    _register_workers(eng, "block:w1")
    eng.refresh_topology(seed_states=True)
    client.states["block:w1"] = "done"
    eng.handle_ndjson_line(bus_status_ev("session:1", "block:w1", "done", msg="Batch complete"))
    now[0] += 1.6
    eng.maybe_flush()
    assert len(client.deliveries) == 1
    assert client.deliveries[0] == ("session:1", "block:w1", "[chief-steer rex-bus #1] Run: rex-bus read 1 --mark-read")
    assert (bus_mod.read_message(1, db_path=db_path) or {})["delivered_at"] is not None
    assert (bus_mod.read_message(2, db_path=db_path) or {})["delivered_at"] is None

    client.states["block:w1"] = "idle"
    eng.handle_ndjson_line(bus_status_ev("session:1", "block:w1", "idle"))
    now[0] += 1.6
    eng.maybe_flush()
    assert len(client.deliveries) == 2
    assert client.deliveries[1] == ("session:1", "block:w1", "[chief-steer rex-bus #2] Run: rex-bus read 2 --mark-read")

    now[0] += 30.0
    client.states["block:w1"] = "working"
    eng.handle_ndjson_line(bus_status_ev("session:1", "block:w1", "working"))
    client.states["block:w1"] = "done"
    eng.handle_ndjson_line(bus_status_ev("session:1", "block:w1", "done", msg="All done"))
    now[0] += 1.6
    eng.maybe_flush()
    assert len(client.deliveries) == 2


def test_rex_bus_pause_resume_global_and_per_tab_blocks_bridge_deliveries(tmp_path: Path) -> None:
    db_path = tmp_path / "bus.db"
    now = [100.0]
    client = BusClient(
        {"block:chief": "idle", "block:w1": "working", "block:w2": "working"},
        tails={"block:w1": ["tail w1"], "block:w2": ["tail w2"]},
    )
    eng = bridge_mod.BridgeEngine(
        chief_target="chief",
        client=client,
        inbox_path=tmp_path / "inbox.jsonl",
        bus_db_path=db_path,
        escalate_delay=10.0,
        clock=lambda: now[0],
    )
    _register_workers(eng, "block:w1", "block:w2")
    eng.refresh_topology(seed_states=True)

    bus_mod.send_message(to_agent="track-api", from_agent="chief", state="steer", summary="Steer API", db_path=db_path)
    bus_mod.send_message(to_agent="track-ui", from_agent="chief", state="steer", summary="Steer UI", db_path=db_path)

    bus_mod.set_pause("track-api", paused=True, reason="maintenance", db_path=db_path)
    client.states["block:w1"] = "done"
    client.states["block:w2"] = "done"
    eng.handle_ndjson_line(bus_status_ev("session:1", "block:w1", "done", msg="API done"))
    eng.handle_ndjson_line(bus_status_ev("session:1", "block:w2", "done", msg="UI done"))
    now[0] += 1.6
    eng.maybe_flush()
    assert len(client.deliveries) == 1
    assert client.deliveries[0][1] == "block:w2"
    assert (bus_mod.read_message(1, db_path=db_path) or {})["delivered_at"] is None
    assert (bus_mod.read_message(2, db_path=db_path) or {})["delivered_at"] is not None

    bus_mod.set_pause("track-api", paused=False, db_path=db_path)
    bus_mod.set_pause("all", paused=True, reason="focus block", db_path=db_path)
    status = bus_mod.get_control_status(db_path=db_path)
    assert status["global_paused"] is True

    client.deliveries.clear()
    client.states["block:w2"] = "blocked"
    eng.handle_ndjson_line(bus_status_ev("session:1", "block:w2", "working"))
    eng.handle_ndjson_line(bus_status_ev("session:1", "block:w2", "blocked", msg="Approve push?"))
    now[0] += 11.0
    eng.maybe_flush()
    assert client.deliveries == []
    chief_msgs = bus_mod.list_inbox(for_agent="chief", unread=True, db_path=db_path)
    assert any(m["state"] == "blocked" and "Approve push?" in m["summary"] for m in chief_msgs)

    bus_mod.set_pause("all", paused=False, db_path=db_path)
    client.states["block:w1"] = "working"
    eng.handle_ndjson_line(bus_status_ev("session:1", "block:w1", "working"))
    client.states["block:w1"] = "done"
    eng.handle_ndjson_line(bus_status_ev("session:1", "block:w1", "done", msg="API done 2"))
    now[0] += 1.6
    eng.maybe_flush()
    assert len(client.deliveries) == 1
    assert client.deliveries[0] == ("session:1", "block:w1", "[chief-steer rex-bus #1] Run: rex-bus read 1 --mark-read")

    env = {**os.environ, "REX_BUS_DB": str(db_path)}
    p1 = subprocess.run([sys.executable, str(BUS_SCRIPT), "pause", "all", "--reason", "quiet", "--json"], text=True, capture_output=True, env=env, check=True)
    assert json.loads(p1.stdout)["paused"] is True
    st = subprocess.run([sys.executable, str(BUS_SCRIPT), "status", "--json"], text=True, capture_output=True, env=env, check=True)
    assert json.loads(st.stdout)["control"]["global_paused"] is True
    p2 = subprocess.run([sys.executable, str(BUS_SCRIPT), "resume", "all", "--json"], text=True, capture_output=True, env=env, check=True)
    assert json.loads(p2.stdout)["paused"] is False


def test_prompt_guard_antigravity_claude_multiline_and_fail_closed() -> None:
    ok1, reason1, fp1 = bridge_mod.analyze_prompt_lines([
        "────────────────────────────────────────────────────",
        "> ",
        "────────────────────────────────────────────────────",
        "  ● Agent(worker: Sync)  Running command · 12s",
        "────────────────────────────────────────────────────",
        "? for shortcuts                          auto · chief",
    ])
    ok2, _, fp2 = bridge_mod.analyze_prompt_lines([
        "────────────────────────────────────────────────────",
        "> ",
        "────────────────────────────────────────────────────",
        "  ● Agent(worker: Sync)  Running command · 14s",
        "────────────────────────────────────────────────────",
        "? for shortcuts                          auto · chief",
    ])
    assert ok1 is True and reason1 == "empty_prompt"
    assert ok2 is True and fp1 == fp2  # ticking subagent timer below box does not starve settle!

    ok_typing, r_typing, _ = bridge_mod.analyze_prompt_lines([
        "────────────────────────────────────────────────────",
        "> add tickets to jira for each of the scroll bugs. assign to me",
        "────────────────────────────────────────────────────",
        "? for shortcuts                          auto · chief",
    ])
    assert ok_typing is False and r_typing == "prompt_has_text"

    for multi in (
        ["────────────────────────", "> first line", "  second line", "────────────────────────"],
        ["────────────────────────", ">", "  second line", "────────────────────────"],
    ):
        ok_m, r_m, _ = bridge_mod.analyze_prompt_lines(multi)
        assert ok_m is False and r_m in {"prompt_has_text", "prompt_multiline_draft"}

    ok_wk, r_wk, _ = bridge_mod.analyze_prompt_lines([
        "────────────────────────",
        ">",
        "────────────────────────",
        "esc to cancel                            auto · chief",
    ])
    assert ok_wk is False and r_wk == "tui_working"

    assert bridge_mod.analyze_prompt_lines(["────────────────────", "❯ ", "────────────────────"])[0] is True
    assert bridge_mod.analyze_prompt_lines(["some output", "❯ "])[0] is True
    assert bridge_mod.analyze_prompt_lines(["────────────────────", "❯ refactor auth", "────────────────────"])[0] is False
    assert bridge_mod.analyze_prompt_lines(["some output", "❯ refactor auth"])[0] is False

    assert bridge_mod.analyze_prompt_lines(None)[0] is False
    assert bridge_mod.analyze_prompt_lines([])[0] is False
    assert bridge_mod.analyze_prompt_lines(["Allow Bash? (y/n)", "  1. Allow once", "  2. Deny"])[0] is False


def test_bridge_defers_while_chief_typing_notifies_once_and_delivers_when_empty(tmp_path: Path) -> None:
    db_path = tmp_path / "bus.db"
    now = [100.0]
    typing_prompt = [
        "────────────────────────────────────────────────────",
        "> add tickets to jira for each of the scroll bugs. assign to me",
        "────────────────────────────────────────────────────",
        "? for shortcuts                          auto · chief",
    ]
    client = BusClient(
        {"block:chief": "idle", "block:w1": "working"},
        prompts={"block:chief": typing_prompt},
    )
    eng = bridge_mod.BridgeEngine(
        chief_target="chief",
        client=client,
        inbox_path=tmp_path / "inbox.jsonl",
        bus_db_path=db_path,
        prompt_settle_seconds=1.5,
        defer_notify_after=30.0,
        clock=lambda: now[0],
    )
    _register_workers(eng, "block:w1")
    eng.refresh_topology(seed_states=True)

    env = bus_mod.send_message(to_agent="chief", from_agent="track-api", state="done", summary="Sprint finished", db_path=db_path)
    eng.handle_ndjson_line(bus_status_ev("session:1", "block:w1", "done", app="rex-ping", msg=f"[rex-ping] bus#{env['id']} Sprint finished", record_id="ping"))
    assert client.deliveries == []
    assert bus_mod.is_doorbell_sent(env["id"], db_path=db_path) is False
    assert len(eng.pending_alerts) == 1
    assert client.defer_notices == []

    now[0] += 25.0
    eng.maybe_flush()
    assert client.deliveries == []
    assert client.defer_notices == []

    now[0] += 10.0
    eng.maybe_flush()
    assert client.deliveries == []
    assert len(client.defer_notices) == 1
    assert "1 rex-bus ping waiting" in client.defer_notices[0][1]

    for _ in range(3):
        now[0] += 30.0
        eng.maybe_flush()
    assert client.deliveries == []
    assert len(client.defer_notices) == 1
    assert bus_mod.is_doorbell_sent(env["id"], db_path=db_path) is False

    client.prompts["block:chief"] = None
    now[0] += 2.0
    eng.maybe_flush()
    assert client.deliveries == []

    client.prompts["block:chief"] = list(EMPTY_PROMPT)
    now[0] += 2.0
    eng.maybe_flush()
    assert client.deliveries == []
    now[0] += 1.6
    eng.maybe_flush()
    assert len(client.deliveries) == 1
    assert client.deliveries[0][2] == "[rex-bus #1 track-api:done] Sprint finished (run: rex-bus read 1)"
    assert bus_mod.is_doorbell_sent(env["id"], db_path=db_path) is True
    assert eng.pending_alerts == []


def test_bridge_worker_enqueue_defers_while_typing_or_capture_fails(tmp_path: Path) -> None:
    db_path = tmp_path / "bus.db"
    now = [200.0]
    worker_draft = [
        "────────────────────────────────────────────────────",
        "> wait let me check this test first",
        "────────────────────────────────────────────────────",
        "? for shortcuts                          auto · track-api",
    ]
    client = BusClient(
        {"block:chief": "idle", "block:w1": "working"},
        prompts={"block:w1": worker_draft},
    )
    eng = bridge_mod.BridgeEngine(
        chief_target="chief",
        client=client,
        inbox_path=tmp_path / "inbox.jsonl",
        bus_db_path=db_path,
        prompt_settle_seconds=1.5,
        clock=lambda: now[0],
    )
    _register_workers(eng, "block:w1")
    eng.refresh_topology(seed_states=True)
    m = bus_mod.send_message(
        to_agent="track-api", from_agent="chief", state="steer", delivery_policy="enqueue", summary="Run follow-up", db_path=db_path
    )

    client.states["block:w1"] = "done"
    eng.handle_ndjson_line(bus_status_ev("session:1", "block:w1", "done", msg="Step 1 complete"))
    now[0] += 5.0
    eng.maybe_flush()
    assert client.deliveries == []
    assert (bus_mod.read_message(m["id"], db_path=db_path) or {})["delivered_at"] is None

    client.prompts["block:w1"] = None
    now[0] += 2.0
    eng.maybe_flush()
    assert client.deliveries == []
    assert (bus_mod.read_message(m["id"], db_path=db_path) or {})["delivered_at"] is None

    client.prompts["block:w1"] = list(EMPTY_PROMPT)
    now[0] += 2.0
    eng.maybe_flush()
    assert client.deliveries == []
    now[0] += 1.6
    eng.maybe_flush()
    assert len(client.deliveries) == 1
    assert client.deliveries[0] == ("session:1", "block:w1", f"[chief-steer rex-bus #{m['id']}] Run: rex-bus read {m['id']} --mark-read")
    assert (bus_mod.read_message(m["id"], db_path=db_path) or {})["delivered_at"] is not None


def test_ping_chief_defers_to_spool_when_user_typing_or_capture_fails(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    sent: list[list[str]] = []
    spool = tmp_path / "ping_queue.jsonl"
    db_path = tmp_path / "bus.db"
    monkeypatch.setattr(ping_mod, "_resolve_chief", lambda _t: ("session:1", "block:chief"))
    monkeypatch.setattr(ping_mod, "_chief_state", lambda _s, _b: "idle")
    monkeypatch.setattr(ping_mod, "_rex_run", lambda args, timeout=10: sent.append(args))
    monkeypatch.setattr(ping_mod.time, "sleep", lambda _s: None)

    monkeypatch.setattr(
        ping_mod,
        "_capture_prompt_lines",
        lambda _s, _b, lines=15: ["────────────────────", "> drafting a long message", "────────────────────"],
    )
    res_typing = ping_mod.send_or_queue_ping(
        "Sprint complete", sender="track-api", state="done", queue_path=spool, bus_db_path=db_path, osc_tty="/nonexistent/tty"
    )
    assert res_typing["status"] == "queued"
    assert res_typing["defer_reason"] == "prompt_has_text"
    assert sent == []
    assert bus_mod.is_doorbell_sent(res_typing["bus_id"], db_path=db_path) is False

    monkeypatch.setattr(ping_mod, "_capture_prompt_lines", lambda _s, _b, lines=15: None)
    res_fail = ping_mod.send_or_queue_ping(
        "Second ping", sender="track-api", state="info", queue_path=spool, bus_db_path=db_path, osc_tty="/nonexistent/tty"
    )
    assert res_fail["status"] == "queued"
    assert res_fail["defer_reason"] == "capture_empty"
    assert sent == []


def test_send_and_read_write_plain_text_markdown_mirror(tmp_path: Path) -> None:
    """Every rex-bus send atomically mirrors `<state_dir>/messages/<id>.md` for direct 1ms read_file access."""
    db_path = tmp_path / "bus.db"
    env = bus_mod.send_message(
        to_agent="chief",
        from_agent="worker-z",
        state="done",
        summary="Finished trace audit",
        body="Full markdown report body line 1\n- finding A",
        artifacts=["tmp/report.md"],
        db_path=db_path,
    )
    mirror = Path(env["mirror_path"])
    assert mirror == tmp_path / "messages" / "1.md"
    assert mirror.exists()
    content = mirror.read_text(encoding="utf-8")
    assert "from: worker-z" in content
    assert "to: chief" in content
    assert "Finished trace audit" in content
    assert "Full markdown report body line 1" in content

    mirror.unlink()
    got = bus_mod.read_message(1, db_path=db_path)
    assert got is not None
    assert Path(got["mirror_path"]).exists()


def _closed_ev(kind: str, sid: str, key: str, value: str) -> str:
    return json.dumps({
        "type": "session_event",
        "payload": {
            "session_id": sid,
            "event": {"type": kind, "payload": {key: value}},
        },
    })


class _MutableTopologyClient(BusClient):
    def __init__(
        self,
        topology: dict[str, Any],
        states: dict[str, str],
        *,
        processes: dict[str, dict[str, Any]] | None = None,
        record_errors: set[str] | None = None,
        **opts: Any,
    ) -> None:
        super().__init__(states, topology_map=topology, procs=processes, **opts)
        self.record_errors = set(record_errors or ())

    def get_program_record(self, session_id: str, block_id: str) -> tuple[str, str]:
        if block_id in self.record_errors or block_id not in self.topology_map:
            raise RuntimeError(f'block target "{block_id}" not found')
        return (self.states.get(block_id, "unset"), "")

    def get_process(self, session_id: str, block_id: str) -> dict[str, Any]:
        if block_id in self.procs:
            return dict(self.procs[block_id])
        return {"foreground": {"name": "claude"}, "child": {"name": "zsh"}, "last_exit": None}


def test_bridge_suppresses_self_and_superseded_chief_alerts(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    db_path = tmp_path / "bus.db"
    spool = tmp_path / "ping_queue.jsonl"
    now = [100.0]
    topo = {
        "block:chief1": bridge_mod.BlockMeta("session:1", "work", "window:c1", "chief", "block:chief1"),
        "block:chief1b": bridge_mod.BlockMeta("session:1", "work", "window:c1", "chief", "block:chief1b"),
        "block:w1": bridge_mod.BlockMeta("session:1", "work", "window:w1", "track-api", "block:w1"),
    }
    client = _MutableTopologyClient(
        topo,
        {"block:chief1": "working", "block:chief1b": "idle", "block:w1": "idle"},
        active_wids={"window:c1"},
        focused_bids={"block:chief1"},
        tails={"block:chief1": ["Approve plan"], "block:chief1b": ["Sibling error"]},
    )
    eng = bridge_mod.BridgeEngine(
        chief_target="chief",
        client=client,
        inbox_path=tmp_path / "inbox.jsonl",
        ping_queue_path=spool,
        bus_db_path=db_path,
        escalate_delay=10.0,
        clock=lambda: now[0],
    )
    _register_workers(eng, "block:w1")
    eng.refresh_topology(seed_states=True)

    eng.handle_ndjson_line(bus_status_ev("session:1", "block:chief1", "blocked", kind="permission", msg="Approve plan"))
    eng.handle_ndjson_line(bus_status_ev("session:1", "block:chief1b", "error", msg="Sibling error"))
    eng.handle_ndjson_line(bus_status_ev("session:1", "block:chief1b", "done", app="rex-ping", msg="[rex-ping] self", record_id="ping"))
    assert eng.escalations == {}
    assert eng.chief_state == "blocked"
    # Sibling block:chief1b returning idle must NOT clobber block:chief1 state
    eng.handle_ndjson_line(bus_status_ev("session:1", "block:chief1b", "idle"))
    assert eng.chief_state == "blocked"

    spool.write_text(
        json.dumps({"label": "chief", "state": "blocked", "summary": "self spool", "block_id": "block:chief1"}) + "\n",
        encoding="utf-8",
    )
    now[0] += 15.0
    eng.maybe_flush()
    assert client.deliveries == []
    assert bus_mod.get_stats(db_path=db_path)["total"] == 0

    with pytest.raises(ValueError, match="self-alert"):
        bus_mod.send_message(to_agent="chief", from_agent="chief", state="blocked", summary="Self loop", db_path=db_path)

    monkeypatch.setenv("REX_BLOCK", "block:chief1")
    monkeypatch.setattr(ping_mod, "_resolve_chief", lambda _t: ("session:1", "block:chief1"))
    with pytest.raises(ValueError, match="self-ping"):
        ping_mod.send_or_queue_ping("Self ping", bus_db_path=db_path, queue_path=spool, osc_tty="/nonexistent/tty")
    monkeypatch.delenv("REX_BLOCK", raising=False)

    client.topology_map.pop("block:chief1")
    client.topology_map.pop("block:chief1b")
    client.topology_map["block:chief2"] = bridge_mod.BlockMeta("session:1", "work", "window:c2", "chief", "block:chief2")
    client.states["block:chief2"] = "working"
    client.active_wids = {"window:c2"}
    client.focused_bids = {"block:chief2"}
    eng.handle_ndjson_line(_closed_ev("block_closed", "session:1", "block_id", "block:chief1"))
    assert eng.chief_block_id == "block:chief2"

    # Late teardown/stale unset->blocked event from old closed chief1 MUST NEVER emit doorbell #47 or corrupt chief2 state!
    eng.handle_ndjson_line(
        bus_status_ev("session:1", "block:chief1", "blocked", app="antigravity", kind="permission", msg="Approve plan")
    )
    assert eng.escalations == {}
    assert eng.chief_state == "working"
    now[0] += 15.0
    eng.maybe_flush()
    client.states["block:chief2"] = "done"
    eng.handle_ndjson_line(bus_status_ev("session:1", "block:chief2", "done"))
    now[0] += 2.0
    eng.maybe_flush()
    now[0] += 1.6
    eng.maybe_flush()
    assert client.deliveries == []
    assert bus_mod.get_stats(db_path=db_path)["total"] == 0

    client.topology_map["block:chief2"] = bridge_mod.BlockMeta("session:1", "work", "window:c2", "old-chief", "block:chief2")
    client.topology_map["block:chief3"] = bridge_mod.BlockMeta("session:1", "work", "window:c3", "chief", "block:chief3")
    client.states["block:chief2"] = "blocked"
    client.states["block:chief3"] = "idle"
    client.active_wids = {"window:c3"}
    client.focused_bids = {"block:chief3"}
    eng.handle_ndjson_line(
        json.dumps({"type": "session_event", "payload": {"session_id": "session:1", "event": {"type": "window_label_changed", "payload": {"window_id": "window:c2"}}}})
    )
    assert eng.chief_block_id == "block:chief3"
    eng.handle_ndjson_line(bus_status_ev("session:1", "block:chief2", "blocked", kind="permission", msg="Old chief prompt"))
    now[0] += 15.0
    eng.maybe_flush()
    now[0] += 2.0
    eng.maybe_flush()
    assert client.deliveries == []
    assert bus_mod.get_stats(db_path=db_path)["total"] == 0


def test_bridge_suppresses_closed_and_missing_block_alerts(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    db_path = tmp_path / "bus.db"
    now = [100.0]
    topo = {
        "block:chief": bridge_mod.BlockMeta("session:1", "work", "window:c", "chief", "block:chief"),
        "block:w1": bridge_mod.BlockMeta("session:1", "work", "window:w1", "track-api", "block:w1"),
        "block:w2": bridge_mod.BlockMeta("session:1", "work", "window:w2", "track-ui", "block:w2"),
    }
    client = _MutableTopologyClient(
        topo,
        {"block:chief": "idle", "block:w1": "working", "block:w2": "working"},
        tails={"block:w1": ["Allow command?"], "block:w2": ["Allow UI?"]},
    )
    eng = bridge_mod.BridgeEngine(
        chief_target="chief",
        client=client,
        inbox_path=tmp_path / "inbox.jsonl",
        bus_db_path=db_path,
        escalate_delay=10.0,
        clock=lambda: now[0],
    )
    _register_workers(eng, "block:w1", "block:w2")
    eng.refresh_topology(seed_states=True)

    client.topology_map.pop("block:w1")
    eng.handle_ndjson_line(_closed_ev("block_closed", "session:1", "block_id", "block:w1"))
    eng.handle_ndjson_line(bus_status_ev("session:1", "block:w1", "blocked", kind="permission", msg="Approve plan"))
    eng.handle_ndjson_line(json.dumps({"type": "session_event", "payload": {"session_id": "session:1", "event": {"type": "block_event", "payload": {"block_id": "block:w1", "creator_name": "com.superlogical.terminal", "name": "child_exited", "payload": {"exit_code": 2}}}}}))

    eng.handle_ndjson_line(bus_status_ev("session:1", "block:ghost", "blocked", kind="permission", msg="Ghost prompt"))
    assert eng.escalations == {}

    client.states["block:w2"] = "blocked"
    eng.handle_ndjson_line(bus_status_ev("session:1", "block:w2", "blocked", kind="permission", msg="Allow UI?"))
    assert "block:w2" in eng.escalations
    client.topology_map.pop("block:w2")
    now[0] += 11.0
    eng.maybe_flush()
    now[0] += 2.0
    eng.maybe_flush()
    assert client.deliveries == []
    assert bus_mod.get_stats(db_path=db_path)["total"] == 0

    client.topology_map["block:w2"] = topo["block:w2"]
    eng2 = bridge_mod.BridgeEngine(
        chief_target="chief",
        client=client,
        inbox_path=tmp_path / "inbox2.jsonl",
        bus_db_path=tmp_path / "bus2.db",
        escalate_delay=10.0,
        clock=lambda: now[0],
    )
    _register_workers(eng2, "block:w2")
    eng2.refresh_topology()
    client.states["block:w2"] = "blocked"
    eng2.handle_ndjson_line(bus_status_ev("session:1", "block:w2", "blocked", kind="permission", msg="Allow UI?"))
    assert "block:w2" in eng2.escalations
    client.record_errors.add("block:w2")
    now[0] += 11.0
    eng2.maybe_flush()
    now[0] += 2.0
    eng2.maybe_flush()
    assert client.deliveries == []
    assert bus_mod.get_stats(db_path=tmp_path / "bus2.db")["total"] == 0

    real_client = bridge_mod.RexClient()

    def fake_run(cmd: list[str], **_kwargs: Any) -> subprocess.CompletedProcess[str]:
        if cmd[1:3] == ["ls", "--json"]:
            return subprocess.CompletedProcess(cmd, 0, json.dumps({"sessions": [{"session_id": "s1", "label": "work"}]}), "")
        if cmd[1:3] == ["session", "inspect"]:
            return subprocess.CompletedProcess(cmd, 0, json.dumps({
                "active_window_id": "window:c",
                "windows": [
                    {"window_id": "window:c", "label": "chief", "focused_block_id": "block:c", "layers": [{"blocks": [{"block_id": "block:c"}]}]},
                    {"window_id": "window:w3", "label": "track-3", "focused_block_id": "block:w3", "layers": [{"blocks": [{"block_id": "block:w3"}]}]},
                ],
            }), "")
        if cmd[1:3] == ["client", "ls"]:
            return subprocess.CompletedProcess(cmd, 0, json.dumps({"clients": []}), "")
        if "program_status" in cmd:
            bid = cmd[cmd.index("-b") + 1]
            st = "idle" if bid == "block:c" else "blocked"
            return subprocess.CompletedProcess(cmd, 0, json.dumps({"records": [{"state": st, "msg": "Approve?"}]}), "")
        if "process" in cmd:
            return subprocess.CompletedProcess(cmd, 0, json.dumps({"foreground": {"name": "claude"}, "child": {"name": "zsh"}, "last_exit": None}), "")
        if cmd[1] == "capture":
            return subprocess.CompletedProcess(cmd, 3, "", 'Error: block target "block:w3" not found')
        raise AssertionError(f"Unexpected cmd: {cmd}")

    monkeypatch.setattr(bridge_mod.subprocess, "run", fake_run)
    assert real_client.capture_tail_checked("s1", "block:w3") is None
    eng_real = bridge_mod.BridgeEngine(
        chief_target="chief",
        client=real_client,
        inbox_path=tmp_path / "inbox_real.jsonl",
        bus_db_path=tmp_path / "bus_real.db",
        escalate_delay=10.0,
        clock=lambda: now[0],
    )
    _register_workers(eng_real, "block:w3")
    eng_real.refresh_topology()
    eng_real.handle_ndjson_line(bus_status_ev("s1", "block:w3", "blocked", kind="permission", msg="Approve?"))
    assert "block:w3" in eng_real.escalations
    now[0] += 12.0
    eng_real.maybe_flush()
    assert bus_mod.get_stats(db_path=tmp_path / "bus_real.db")["total"] == 0

    client.record_errors.clear()
    client.states["block:chief"] = "working"
    client.states["block:w2"] = "working"
    eng3 = bridge_mod.BridgeEngine(
        chief_target="chief",
        client=client,
        inbox_path=tmp_path / "inbox3.jsonl",
        bus_db_path=tmp_path / "bus3.db",
        escalate_delay=10.0,
        clock=lambda: now[0],
    )
    _register_workers(eng3, "block:w2")
    eng3.refresh_topology(seed_states=True)
    client.states["block:w2"] = "blocked"
    eng3.handle_ndjson_line(bus_status_ev("session:1", "block:w2", "blocked", kind="permission", msg="Approve UI?"))
    now[0] += 11.0
    eng3.maybe_flush()
    assert len(eng3.pending_alerts) == 1
    assert client.deliveries == []
    client.topology_map.pop("block:w2")
    eng3.handle_ndjson_line(_closed_ev("block_closed", "session:1", "block_id", "block:w2"))
    assert eng3.pending_alerts == []
    client.states["block:chief"] = "done"
    eng3.handle_ndjson_line(bus_status_ev("session:1", "block:chief", "done"))
    now[0] += 2.0
    eng3.maybe_flush()
    now[0] += 1.6
    eng3.maybe_flush()
    assert client.deliveries == []


def test_bridge_suppresses_unset_to_blocked_dying_pane_but_allows_live_blocked(tmp_path: Path) -> None:
    now = [100.0]
    db_path = tmp_path / "bus.db"
    topo = {
        "block:chief": bridge_mod.BlockMeta("session:1", "work", "window:c", "chief", "block:chief"),
        "block:dying_empty": bridge_mod.BlockMeta("session:1", "work", "window:d1", "dying-empty", "block:dying_empty"),
        "block:dying_exited": bridge_mod.BlockMeta("session:1", "work", "window:d2", "dying-exited", "block:dying_exited"),
        "block:no_win": bridge_mod.BlockMeta("session:1", "work", "window:d3", "", "block:no_win"),
        "block:live_startup": bridge_mod.BlockMeta("session:1", "work", "window:w2", "track-ui", "block:live_startup"),
    }
    client = _MutableTopologyClient(
        topo,
        {
            "block:chief": "idle",
            "block:dying_empty": "unset",
            "block:dying_exited": "unset",
            "block:no_win": "unset",
            "block:live_startup": "unset",
        },
        tails={
            "block:dying_empty": [],
            "block:dying_exited": ["old scrollback line"],
            "block:no_win": ["Approve?"],
            "block:live_startup": ["Allow Bash? (y/n)"],
        },
        processes={
            "block:dying_exited": {"foreground": None, "child": None, "last_exit": {"exit_code": 0}},
        },
    )
    eng = bridge_mod.BridgeEngine(
        chief_target="chief",
        client=client,
        inbox_path=tmp_path / "inbox.jsonl",
        bus_db_path=db_path,
        escalate_delay=10.0,
        clock=lambda: now[0],
    )
    _register_workers(eng, "block:dying_empty", "block:dying_exited", "block:no_win", "block:live_startup")
    eng.refresh_topology(seed_states=True)

    # Even tracked panes must have live evidence for unset -> blocked.
    for bid in ("block:dying_empty", "block:dying_exited", "block:no_win"):
        client.states[bid] = "blocked"
        eng.handle_ndjson_line(bus_status_ev("session:1", bid, "blocked", kind="permission", msg="Approve plan"))

    client.states["block:live_startup"] = "blocked"
    eng.handle_ndjson_line(bus_status_ev("session:1", "block:live_startup", "blocked", kind="permission", msg="Allow Bash?"))

    now[0] += 11.0
    eng.maybe_flush()
    now[0] += 1.6
    eng.maybe_flush()

    assert len(client.deliveries) == 1
    assert client.deliveries[0][2] == "[rex-bus #1 track-ui:blocked] Allow Bash? (run: rex-bus read 1)"
    assert bus_mod.get_stats(db_path=db_path)["total"] == 1


def test_bridge_static_invariants_prevent_stale_closed_chief_alert_class() -> None:
    """AST + lint invariant check blocking the closed/chief stale-alert bug class."""
    methods = ast_class_methods(BRIDGE_SCRIPT, "BridgeEngine")

    def _call_name(call: ast.Call) -> str:
        fn = call.func
        if isinstance(fn, ast.Name):
            return fn.id
        if isinstance(fn, ast.Attribute):
            return fn.attr
        return ""

    for node in ast.walk(methods["refresh_topology"]):
        if (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and node.func.attr == "clear"
            and isinstance(node.func.value, ast.Attribute)
        ):
            assert node.func.value.attr not in {"known_chief_block_ids", "known_chief_window_ids"}

    protected_rpcs = {"get_program_record", "get_program_state", "get_process", "capture_tail_checked", "fetch_topology"}
    for mname in ("_verify_live_alert_target", "maybe_flush"):
        for node in ast.walk(methods[mname]):
            if isinstance(node, ast.With):
                is_suppress = any(
                    isinstance(item.context_expr, ast.Call) and _call_name(item.context_expr) == "suppress"
                    for item in node.items
                )
                if is_suppress:
                    inner_calls = {_call_name(sub) for sub in ast.walk(node) if isinstance(sub, ast.Call)}
                    assert not (inner_calls & protected_rpcs), (
                        f"{mname} must not suppress liveness RPC errors: {inner_calls & protected_rpcs}"
                    )

    flush_lines = [(_call_name(n), n.lineno) for n in ast.walk(methods["maybe_flush"]) if isinstance(n, ast.Call)]
    verify_lines = [ln for name, ln in flush_lines if name == "_verify_live_alert_target"]
    send_lines = [ln for name, ln in flush_lines if name == "send_message"]
    assert verify_lines and send_lines and min(verify_lines) < min(send_lines)

    ndjson_lines = [(_call_name(n), n.lineno) for n in ast.walk(methods["handle_ndjson_line"]) if isinstance(n, ast.Call)]
    chief_lines = [ln for name, ln in ndjson_lines if name == "_is_chief"]
    trans_lines = [ln for name, ln in ndjson_lines if name == "_process_transition"]
    assert chief_lines and trans_lines and min(chief_lines) < min(trans_lines)

    bus_tree = ast.parse(BUS_SCRIPT.read_text(encoding="utf-8"), filename=str(BUS_SCRIPT))
    bus_send = next(n for n in bus_tree.body if isinstance(n, ast.FunctionDef) and n.name == "send_message")
    raises_in_send = [ast.unparse(n) for n in ast.walk(bus_send) if isinstance(n, ast.Raise)]
    assert any("self-alert" in r for r in raises_in_send)

    scripts = [p for p in REX_DIR.iterdir() if p.is_file() and p.name.startswith("rex-")]
    scripts.extend(REX_DIR.glob("*.py"))
    test_files = sorted((REX_DIR / "tests").glob("test_*.py"))
    for path in [*scripts, *test_files]:
        ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    if shutil.which("ruff"):
        proc = subprocess.run(["ruff", "check", *(str(p) for p in [*scripts, *test_files])], text=True, capture_output=True, check=False)
        assert proc.returncode == 0, proc.stdout + proc.stderr


def test_notify_chief_working_to_done_doorbell_and_silent_routine_tracks(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    db_path = tmp_path / "bus.db"
    monkeypatch.setenv("REX_BUS_DB", str(db_path))

    spawn_calls: list[list[str]] = []

    def fake_run_json(cmd: list[str], *, timeout: int = 12) -> Any:
        spawn_calls.append(cmd)
        if cmd[1:3] == ["ls", "--json"]:
            return {"sessions": [{"session_id": "session:1", "label": "work"}]}
        blk = "block:w1" if "track-api" in cmd else "block:w2"
        return {"window_id": f"window:{blk}", "block_ids": [blk]}

    monkeypatch.setattr(spawn_mod, "_run_json", fake_run_json)

    assert spawn_mod.main(["--anchor", "track-api", "--repo", str(tmp_path), "--agent", "claude", "--notify-chief"]) == 0
    out_notify = json.loads(capsys.readouterr().out)
    assert out_notify["notify_chief"] is True
    assert "REX_NOTIFY_CHIEF=1" in spawn_calls[-1]
    assert "export REX_NOTIFY_CHIEF=1" in spawn_calls[-1][-1]
    assert bus_mod.is_track_notify_chief("block:w1", db_path=db_path) is True

    assert spawn_mod.main(["--anchor", "track-ui", "--repo", str(tmp_path), "--agent", "claude"]) == 0
    out_routine = json.loads(capsys.readouterr().out)
    assert "notify_chief" not in out_routine
    assert "REX_NOTIFY_CHIEF=1" not in spawn_calls[-1]
    assert bus_mod.is_track_notify_chief("block:w2", db_path=db_path) is False

    now = [100.0]
    client = BusClient({"block:chief": "idle", "block:w1": "working", "block:w2": "working"})
    eng = bridge_mod.BridgeEngine(
        chief_target="chief",
        client=client,
        inbox_path=tmp_path / "inbox.jsonl",
        bus_db_path=db_path,
        clock=lambda: now[0],
    )
    eng.refresh_topology(seed_states=True)

    eng.handle_ndjson_line(bus_status_ev("session:1", "block:w2", "done", app="claude-code", msg="Ready for review"))
    now[0] += 2.0
    eng.maybe_flush()
    assert client.deliveries == []

    client.active_wids = {"window:w1"}
    client.focused_bids = {"block:w1"}
    eng._refresh_focus()
    eng.handle_ndjson_line(bus_status_ev("session:1", "block:w1", "done", app="claude-code", msg="Ready for review"))
    now[0] += 0.1
    eng.maybe_flush()
    assert client.deliveries == []
    now[0] += 1.6
    eng.maybe_flush()
    assert len(client.deliveries) == 1
    assert client.deliveries[0][2] == "[rex-bus #2 track-api:done] Ready for review (run: rex-bus read 2)"
    assert "\n" not in client.deliveries[0][2]

    # Rapid bounce (<15s) is debounced; Turn 2 (>15s later) with identical Stop hook msg STILL notifies!
    eng.handle_ndjson_line(bus_status_ev("session:1", "block:w1", "working", app="claude-code"))
    now[0] += 5.0
    eng.handle_ndjson_line(bus_status_ev("session:1", "block:w1", "done", app="claude-code", msg="Ready for review"))
    now[0] += 2.0
    eng.maybe_flush()
    assert len(client.deliveries) == 1

    eng.handle_ndjson_line(bus_status_ev("session:1", "block:w1", "working", app="claude-code"))
    now[0] += 20.0
    eng.handle_ndjson_line(bus_status_ev("session:1", "block:w1", "done", app="claude-code", msg="Ready for review"))
    now[0] += 0.1
    eng.maybe_flush()
    now[0] += 1.6
    eng.maybe_flush()
    assert len(client.deliveries) == 2
    assert client.deliveries[1][2] == "[rex-bus #3 track-api:done] Ready for review (run: rex-bus read 3)"

    bus_mod.set_pause("track-api", paused=True, reason="test", db_path=db_path)
    eng.handle_ndjson_line(bus_status_ev("session:1", "block:w1", "working", app="claude-code"))
    now[0] += 20.0
    eng.handle_ndjson_line(bus_status_ev("session:1", "block:w1", "done", app="claude-code", msg="Turn 3"))
    now[0] += 2.0
    eng.maybe_flush()
    assert len(client.deliveries) == 2
    bus_mod.set_pause("track-api", paused=False, db_path=db_path)


def test_notify_chief_wrapper_exit_dedups_against_bridge_done_in_both_orders(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    db_a = tmp_path / "bus_a.db"
    bus_mod.set_track_meta("block:w1", anchor="track-api", notify_chief=True, db_path=db_a)
    now = [100.0]
    client_a = BusClient({"block:chief": "idle", "block:w1": "working"})
    eng_a = bridge_mod.BridgeEngine(
        chief_target="chief",
        client=client_a,
        inbox_path=tmp_path / "inbox_a.jsonl",
        bus_db_path=db_a,
        clock=lambda: now[0],
    )
    eng_a.refresh_topology(seed_states=True)
    eng_a.handle_ndjson_line(bus_status_ev("session:1", "block:w1", "done", app="codex", msg="Completed (exit 0)"))

    sent_a: list[list[str]] = []
    monkeypatch.setattr(ping_mod, "_resolve_chief", lambda _t: ("session:1", "block:chief"))
    monkeypatch.setattr(ping_mod, "_chief_state", lambda _s, _b: "idle")
    monkeypatch.setattr(ping_mod, "_capture_prompt_lines", lambda _s, _b, lines=15: list(EMPTY_PROMPT))
    monkeypatch.setattr(ping_mod, "_rex_run", lambda args, timeout=10: sent_a.append(args))
    monkeypatch.setattr(ping_mod.time, "sleep", lambda _s: None)
    monkeypatch.setenv("REX_NOTIFY_CHIEF", "1")
    monkeypatch.setenv("REX_BLOCK", "block:w1")

    res_a = ping_mod.send_or_queue_ping(
        "Completed (exit 0)",
        sender="track-api",
        state="done",
        dedup_recent=True,
        bridge_active=True,
        bus_db_path=db_a,
        osc_tty="/nonexistent/tty",
    )
    assert res_a["status"] == "deduped"
    assert res_a["bus_id"] == 1
    assert sent_a == []

    now[0] += 0.1
    eng_a.maybe_flush()
    now[0] += 1.6
    eng_a.maybe_flush()
    assert len(client_a.deliveries) == 1
    assert bus_mod.get_stats(db_path=db_a)["total"] == 1

    db_b = tmp_path / "bus_b.db"
    bus_mod.set_track_meta("block:w1", anchor="track-api", notify_chief=True, db_path=db_b)
    sent_b: list[list[str]] = []
    monkeypatch.setattr(ping_mod, "_rex_run", lambda args, timeout=10: sent_b.append(args))
    res_b = ping_mod.send_or_queue_ping(
        "Completed (exit 0)",
        sender="track-api",
        state="done",
        dedup_recent=True,
        bridge_active=True,
        bus_db_path=db_b,
        osc_tty="/nonexistent/tty",
    )
    assert res_b["status"] == "delivered"
    assert res_b["bus_id"] == 1
    assert len(sent_b) == 2

    client_b = BusClient({"block:chief": "idle", "block:w1": "working"})
    eng_b = bridge_mod.BridgeEngine(
        chief_target="chief",
        client=client_b,
        inbox_path=tmp_path / "inbox_b.jsonl",
        bus_db_path=db_b,
        clock=lambda: now[0],
    )
    eng_b.refresh_topology(seed_states=True)
    eng_b.handle_ndjson_line(bus_status_ev("session:1", "block:w1", "done", app="codex", msg="Completed (exit 0)"))
    now[0] += 2.0
    eng_b.maybe_flush()
    assert client_b.deliveries == []
    assert bus_mod.get_stats(db_path=db_b)["total"] == 1


def test_notify_chief_static_invariants() -> None:
    """AST guard ensuring --notify-chief wiring cannot silently drop working -> done doorbells."""
    proc_trans = ast_class_methods(BRIDGE_SCRIPT, "BridgeEngine")["_process_transition"]
    called_in_trans = {
        n.func.attr
        for n in ast.walk(proc_trans)
        if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute)
    }
    assert {"_is_notify_chief", "_record_silent_inbox", "_enqueue_or_deliver_text"}.issubset(called_in_trans)

    spawn_src = SPAWN_SCRIPT.read_text(encoding="utf-8")
    assert "REX_NOTIFY_CHIEF=1" in spawn_src
    assert "set_track_meta" in spawn_src


def test_symlink_cli_and_rex_override(tmp_path, monkeypatch):
    link = tmp_path / "rex-bus"
    link.symlink_to(BUS_SCRIPT)
    assert json.loads(subprocess.check_output([sys.executable, "-I", link, "who", "--json"], cwd=tmp_path)) == []
    monkeypatch.setenv("REX_BIN", str(tmp_path / "custom-rex"))
    commands = []

    def inspect(cmd, **kwargs):
        commands.append(cmd)
        view = {"session_id": "sid", "windows": [{"window_id": "win", "label": "original",
                "layers": [{"blocks": [{"block_id": "block:test"}]}]}]}
        return subprocess.CompletedProcess(cmd, 0, json.dumps(view))

    monkeypatch.setattr(subprocess, "run", inspect)
    joined = bus_mod.join_session(block_id="block:test", window_label="override")
    assert commands == [[os.environ["REX_BIN"], "session", "inspect", "--json"]]
    assert (joined["window_label"], joined["window_id"], joined["rex_session"]) == ("override", "win", "sid")


def test_wake_fields_are_single_line_and_control_free():
    controls = "\x1b[31m\x9b0m\x9dtitle\x07\x00\x08\r\n\u202e\u2066\u2069\u2028\u2029"
    dirty = "text" + controls + "more"
    msg = {"id": 42, "from_agent": dirty, "state": dirty, "summary": dirty}
    for wake in (
        bus_mod.format_doorbell(42, dirty, dirty, dirty),
        bus_mod.format_mention_wake([msg], target_handle=dirty, fallback_note=dirty),
        bus_mod.format_mention_wake([msg, msg], target_handle=dirty, fallback_note=dirty),
    ):
        assert wake.isprintable() and "title" not in wake and "text more" in wake
        assert wake.startswith("[rex-bus #42") and wake.endswith(")")


@pytest.mark.parametrize("control", ["\n", "\r", "\t", "\x00", "\x1b", "\u2066", "\u2028"])
def test_control_handles_are_rejected(control):
    assert not bus_mod.HANDLE_RE.match("alice" + control)
    with pytest.raises(ValueError):
        bus_mod.normalize_provisional_handle("alice" + control)
    with pytest.raises(ValueError):
        bus_mod.join_session(handle="@alice" + control, auto_suffix=True)


def test_private_mirror_and_fenced_tail_mentions():
    msg = bus_mod.send_message(to_agent="main", summary="Review", body="@bob")
    mirror = Path(msg["mirror_path"])
    assert mirror.stat().st_mode & 0o777 == 0o600
    mirror.chmod(0o644)
    tail = ["```", "@alice", "```", "~~~~", "@alice", "~~~~", "text ``````"]
    enriched = bus_mod.enrich_message_tail(msg["id"], tail)
    assert enriched["body"].endswith("\n```````")
    assert bus_mod.extract_mentions(enriched["body"] + "\n@carol") == ["@bob", "@carol"]
    assert mirror.stat().st_mode & 0o777 == 0o600
    assert enriched["body"] in mirror.read_text()
    assert bus_mod.enrich_message_tail(msg["id"], ["repeated"])["body"] == enriched["body"]


def test_large_message_can_be_mirrored_and_read():
    body = "é" * (2 * 1024 * 1024)
    msg = bus_mod.send_message(to_agent="main", summary="Long report", body=body)
    assert Path(msg["mirror_path"]).stat().st_size > 4 * 1024 * 1024
    assert bus_mod.read_message(msg["id"])["body"] == body


@pytest.mark.parametrize("marker", ["`", "~"])
def test_long_fences_ignore_shorter_runs_and_escaped_mentions(marker):
    fence = marker * 8192
    text = "@before \\@escaped\n" + fence + "lang\n" + (marker * 3 + "\n@inside\n") * 20_000
    assert bus_mod.extract_mentions(text) == ["@before"]
    assert bus_mod.extract_mentions(text + fence + "\n@after") == ["@before", "@after"]


def test_control_status_excludes_closed_stopped_tracks():
    bus_mod.transition_track("b:open", "open-lbl", "stopped")
    bus_mod.transition_track("b:closed", "closed-lbl", "stopped")
    bus_mod.close_track("b:closed")
    assert bus_mod.is_paused("closed-lbl") == (True, "stopped")
    bus_mod.set_pause("all", paused=True, reason="maintenance")
    status = bus_mod.get_control_status()
    assert status["global_paused"] is True
    assert {row["scope"]: row["reason"] for row in status["paused_scopes"]} == {
        "all": "maintenance",
        "open-lbl": "stopped",
    }


def test_pause_scope_and_closed_label_reuse():
    _join("alice")
    msg = bus_mod.send_message(to_agent="main", summary="@alice")
    bus_mod.set_pause("@ALIce", paused=True, reason="hold")
    assert bus_mod.is_paused("alice") == bus_mod.is_paused("@Alice") == (True, "hold")
    assert not bus_mod.list_pending_session_mentions()
    bus_mod.set_pause("alice", paused=False)
    assert bus_mod.list_pending_session_mentions()[0]["id"] == msg["id"]

    for block in ("b:old", "b:active"):
        bus_mod.transition_track(block, "reuse-lbl", "stopped")
    bus_mod.close_track("b:old")
    assert bus_mod.get_track_meta("b:old")["paused_reason"] == "stopped"
    bus_mod.set_track_meta("b:new", window_label="Reuse-Lbl")
    assert bus_mod.get_track_meta("b:old")["paused_reason"] == ""
    assert bus_mod.is_paused("reuse-lbl") == (True, "stopped")
    bus_mod.close_track("b:active")
    assert bus_mod.is_paused("reuse-lbl") == (True, "stopped")
    bus_mod.transition_track("b:next", "reuse-lbl", "working")
    bus_mod.set_track_meta("b:next", window_label="reuse-lbl")
    assert bus_mod.is_paused("reuse-lbl") == (False, "")


def test_anonymous_read_respects_unread_recipients():
    _join("alice")
    _join("bob")
    msg = bus_mod.send_message(to_agent="main", summary="@alice")
    for sid in (None, "bob", "missing"):
        assert bus_mod.read_message(msg["id"], mark_read=True, session_id=sid)["read_at"] is None
        assert bus_mod.read_message(msg["id"])["read_at"] is None
        assert _targets(msg) == {"alice"}
    assert bus_mod.read_message(msg["id"], session_id="alice", mark_read=True)["read_at"]
    assert bus_mod.read_message(msg["id"])["read_at"]
    legacy = bus_mod.send_message(to_agent="chief", summary="Legacy")
    assert bus_mod.read_message(legacy["id"], mark_read=True)["read_at"]


@pytest.mark.parametrize("replacement", [False, True])
def test_departed_chief_never_reroutes_back_to_sender(replacement):
    first = _join("chief-1", "chief")
    _join("chief-2", "chief")
    msg = bus_mod.send_message(to_agent="@chief-1", summary="ping", from_session_id="chief-2")
    assert _targets(msg) == {"chief-1"}
    bus_mod.leave_session(session_id="chief-1")
    if replacement:
        _join("chief-3", "chief")
    target = bus_mod.resolve_chief_session(exclude_session_id="chief-1", exclude_session_ids={"chief-2"})
    assert (target and target["session_id"]) == ("chief-3" if replacement else None)
    # The bridge may supply the focused sender as the preferred replacement.
    assert bus_mod.reroute_departed_mention(msg["id"], "chief-1", "chief-2", fallback_token=first["handle"]) is replacement
    assert _targets(msg) == ({"chief-3"} if replacement else set())
    assert bus_mod.has_pending_mention_wake(msg["id"]) is replacement
    assert not bus_mod.list_inbox(session_id="chief-2")


def test_sender_identity_and_environment_isolation(monkeypatch):
    _join("alice")
    for key, value in {
        "SESSION_ID": "alice", "TRACK_TIER": "neon", "TRACK_NAME": "alice", "AGENT_ROLE": "worker",
        "BLOCK": "local:alice", "CHIEF_WINDOW": "Lead", "PARENT_HANDLE": "alice",
        "PARENT_SESSION_ID": "alice", "AUTO_CLOSE": "1",
    }.items():
        monkeypatch.setenv("REX_" + key, value)
    msg = _bus_cli("say", "@alice", "--from", "spoofed")
    assert msg["from_session_id"] == "alice" and not _targets(msg)
    assert bus_mod.send_message(to_agent="main", from_agent="rex-bridge", summary="@alice")["from_session_id"] is None
    isolated = bus_mod.join_session(window_label="Lead", use_env=False)
    assert (isolated["handle"], isolated["role"]) == ("lead", "interactive")
    assert not isolated["parent_session_id"] and not isolated["parent_handle"] and not isolated["auto_close"]
    external = bus_mod.send_message(to_agent="main", summary="@alice", use_env=False)
    assert external["from_session_id"] is None and external["from_agent"] != "alice"
    assert _targets(external) == {"alice"}


@pytest.mark.parametrize("raw", ["{broken", "null", "[1, {}, null]", "[NaN]", b"\xff"])
def test_corrupt_json_preserves_relational_routing(raw):
    first = _join("first", "chief")
    _join("second", "chief")
    msg = bus_mod.send_message(to_agent="main", summary="@first")
    with sqlite3.connect(bus_mod.default_db_path()) as db:
        db.execute("UPDATE messages SET mentions_json=?, artifact_hashes_json=?, artifacts_json=?", (raw, raw, raw))
    assert bus_mod.read_message(msg["id"])["mentions"] == []
    assert bus_mod.list_inbox(session_id="first")[0]["artifact_hashes"] == {}
    assert not bus_mod.list_inbox(for_agent="chief")
    assert not bus_mod.list_pending_session_mentions()[0]["force_wake"]
    bus_mod.leave_session(session_id="first")
    assert bus_mod.reroute_departed_mention(msg["id"], "first", "second", fallback_token=first["handle"])
    assert bus_mod.list_pending_session_mentions()[0]["fallback_note"] == "[fallback from departed @first]"


def test_stop_interrupt_allows_writes_and_rechecks_epoch():
    bus_mod.transition_track("bid", "label", "working", now=10)

    def interrupt():
        assert bus_mod.claim_resource("branch", owner="other")[0]
        bus_mod.transition_track("bid", "label", "done", now=11)
        bus_mod.transition_track("bid", "label", "working", now=12)

    result = bus_mod.transition_track("bid", "label", "stopped", expected_epoch=1, interrupt=interrupt)
    assert result == {"stopped": False, "reason": "stale_turn_epoch"}
    assert bus_mod.get_track_meta("bid")["track_state"] == "working"


def test_query_limits_and_thread_cycles(monkeypatch, capsys):
    _join("alice")
    for i in range(3):
        bus_mod.send_message(to_agent="main", summary="@alice", reply_to=i or None)
        bus_mod.send_message(to_agent="chief", from_agent="worker", summary="done", state="done")
    monkeypatch.setattr(bus_mod, "MAX_QUERY_LIMIT", 2)
    for query in (bus_mod.list_pending_session_mentions, bus_mod.list_pending_chief_doorbells,
                  bus_mod.list_inbox, lambda limit: bus_mod.get_thread(1, limit=limit)):
        for invalid in (-1, 1.5, "10", None, True):
            with pytest.raises(ValueError, match="limit"):
                query(limit=invalid)
        assert len(query(limit=0)) == 1
        assert len(query(limit=10**30)) == 2
    assert bus_mod.main(["tail", "--limit", "9999", "--json"]) == 0
    assert [m["id"] for m in json.loads(capsys.readouterr().out)] == [5, 6]
    with sqlite3.connect(bus_mod.default_db_path()) as db:
        db.execute("UPDATE messages SET reply_to=3 WHERE id=1")
    assert [m["id"] for m in bus_mod.get_thread(3)] == [1, 3]


def test_heartbeat_clock_skew():
    bus_mod.transition_track("bid", "label", "working", now=100)
    assert bus_mod.check_heartbeat("bid", "", 80, 10) is None
    assert bus_mod.get_track_meta("bid")["last_heartbeat_at"] == 100
    assert bus_mod.check_heartbeat("bid", "", 110, 10) == 10


def test_schema_foreign_keys_and_recipient_index():
    with contextlib.closing(bus_mod._connect()) as db:
        assert db.execute("PRAGMA foreign_keys").fetchone()[0] == 1
        assert "idx_messages_to_lower" in {r["name"] for r in db.execute("PRAGMA index_list(messages)")}
        with pytest.raises(sqlite3.IntegrityError):
            db.execute("INSERT INTO session_aliases VALUES ('alias', 'missing', 0)")


def test_pid_validation_and_permission_error(monkeypatch):
    def denied(pid, sig):
        assert (pid, sig) == (123, 0)
        raise PermissionError

    monkeypatch.setattr(os, "kill", denied)
    for pid in (0, -1, True, 123):
        assert not bus_mod._pid_alive(pid)
    with pytest.raises(ValueError, match="PID"):
        bus_mod.join_session(pid=True)


def test_join_rechecks_owners_after_unlocked_process_lookup(monkeypatch):
    bus_mod.join_session(session_id="old", role="worker", block_id="local:shared", pid=101)

    def parents(pid):
        bus_mod.leave_session(session_id="old")
        bus_mod.join_session(session_id="new", role="worker", block_id="local:shared", pid=102)
        yield 102, "parent"

    monkeypatch.setattr(bus_mod, "_parents", parents)
    monkeypatch.setattr(bus_mod, "_pid_alive", lambda pid: True)
    joined = bus_mod.join_session(role="worker", block_id="local:shared", pid=103)
    assert joined["session_id"] == "new"


def test_busy_retry_and_tail_transaction(monkeypatch):
    msg = bus_mod.send_message(to_agent="main", summary="test")
    connect = bus_mod._connect_once
    failures = iter(["busy", "locked", None])
    statements = []

    def flaky_connect(*args, **kwargs):
        error = next(failures, None)
        if error:
            raise sqlite3.OperationalError(error)
        db = connect(*args, **kwargs)
        db.set_trace_callback(statements.append)
        return db

    monkeypatch.setattr(bus_mod, "_connect_once", flaky_connect)
    assert bus_mod.enrich_message_tail(msg["id"], ["output"])["body"].endswith("output\n````")
    assert statements[0] == "BEGIN IMMEDIATE" and statements[-1] == "COMMIT"


def test_join_busy_retry_budget(monkeypatch):
    attempts = []

    def locked(*args, **kwargs):
        attempts.append(1)
        raise sqlite3.OperationalError("database is locked")

    monkeypatch.setattr(sqlite3, "connect", locked)
    monkeypatch.setattr(bus_mod.time, "sleep", lambda _: None)
    with pytest.raises(sqlite3.OperationalError, match="locked"):
        bus_mod.join_session(handle="alice")
    assert len(attempts) == 5
