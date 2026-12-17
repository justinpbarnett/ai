"""Unit and integration tests for rex-bus and 1-line doorbell Glass-Box Rex upgrades."""

from __future__ import annotations

import ast
import base64
import concurrent.futures
import importlib.machinery
import importlib.util
import json
import os
import select
import shutil
import sqlite3
import subprocess
import sys
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest

REX_DIR = Path(__file__).resolve().parents[1]
BUS_SCRIPT = REX_DIR / "rex-bus"
PING_SCRIPT = REX_DIR / "rex-ping-chief"
BRIDGE_SCRIPT = REX_DIR / "rex-chief-bridge"
SPAWN_SCRIPT = REX_DIR / "rex-spawn-track"


def _load_script(name: str, path: Path) -> ModuleType:
    existing = sys.modules.get(name)
    if existing is not None:
        return existing
    loader = importlib.machinery.SourceFileLoader(name, str(path))
    spec = importlib.util.spec_from_loader(name, loader)
    assert spec is not None
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    loader.exec_module(mod)
    return mod


bus_mod = _load_script("rex_bus", BUS_SCRIPT)
ping_mod = _load_script("rex_ping_chief", PING_SCRIPT)
bridge_mod = _load_script("rex_chief_bridge", BRIDGE_SCRIPT)
spawn_mod = _load_script("rex_spawn_track", SPAWN_SCRIPT)


def _decode_osc(seq: str) -> dict[str, str]:
    assert seq.startswith("\x1b]7501;")
    assert seq.endswith("\x1b\\")
    pairs: dict[str, str] = {}
    for pair in seq[len("\x1b]7501;") : -len("\x1b\\")].split(":"):
        k, v = pair.split("=", 1)
        pairs[k] = v
    return pairs


def _status_ev(
    sid: str,
    bid: str,
    state: str,
    *,
    app: str = "agyy",
    msg: str = "",
    record_id: str = "",
    kind: str = "",
) -> str:
    return json.dumps({
        "type": "session_event",
        "payload": {
            "session_id": sid,
            "event": {
                "type": "block_event",
                "payload": {
                    "block_id": bid,
                    "creator_name": "com.superlogical.terminal",
                    "name": "program_status_changed",
                    "payload": {
                        "id": record_id,
                        "record": {
                            "state": state,
                            "kind": kind,
                            "app": app,
                            "effective_app": app,
                            "msg": msg,
                            "updated_at": "2026-12-09T00:30:00Z",
                        },
                        "reason": "report",
                    },
                },
            },
        },
    })


_EMPTY_AGY_PROMPT = [
    "────────────────────────────────────────────────────",
    ">",
    "────────────────────────────────────────────────────",
    "? for shortcuts                                      auto · chief",
]


def _register_workers(engine, *block_ids):
    db_path = bus_mod.init_db(engine.bus_db_path)
    for bid in block_ids:
        bus_mod.set_track_meta(bid, db_path=db_path)


class _FakeRexClient:
    def __init__(
        self,
        states: dict[str, str],
        *,
        active_wids: set[str] | None = None,
        focused_bids: set[str] | None = None,
        tails: dict[str, list[str]] | None = None,
        prompts: dict[str, list[str] | None] | None = None,
    ) -> None:
        self.states = dict(states)
        self.active_wids = set(active_wids or {"window:c"})
        self.focused_bids = set(focused_bids or {"block:chief"})
        self.tails = dict(tails or {})
        self.prompts: dict[str, list[str] | None] = dict(prompts or {})
        self.deliveries: list[tuple[str, str, str]] = []
        self.defer_notices: list[tuple[str, str]] = []

    def fetch_topology(self) -> dict[str, Any]:
        return {
            "block:chief": bridge_mod.BlockMeta("session:1", "work", "window:c", "chief", "block:chief"),
            "block:w1": bridge_mod.BlockMeta("session:1", "work", "window:w1", "track-api", "block:w1"),
            "block:w2": bridge_mod.BlockMeta("session:1", "work", "window:w2", "track-ui", "block:w2"),
        }

    def fetch_focus(self) -> tuple[set[str], set[str]]:
        return (set(self.active_wids), set(self.focused_bids))

    def get_program_record(self, session_id: str, block_id: str) -> tuple[str, str]:
        return (self.states.get(block_id, "unset"), "")

    def get_program_state(self, session_id: str, block_id: str) -> str:
        return self.states.get(block_id, "unset")

    def capture_tail(self, session_id: str, block_id: str, lines: int = 20) -> list[str]:
        return list(self.tails.get(block_id, []))[-lines:]

    def capture_prompt_lines(self, session_id: str, block_id: str, lines: int = 15) -> list[str] | None:
        if block_id in self.prompts:
            val = self.prompts[block_id]
            return None if val is None else list(val)[-lines:]
        return list(_EMPTY_AGY_PROMPT)

    def deliver(self, session_id: str, block_id: str, text: str) -> None:
        self.deliveries.append((session_id, block_id, text))

    def notify_deferred(self, title: str, message: str) -> None:
        self.defer_notices.append((title, message))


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
    assert bus_mod.reroute_departed_mention(msg["id"], "first", "second", fallback_token="@first")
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
    assert bus_mod.reroute_departed_mention(msg["id"], "first", "second", fallback_token="first")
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

    # 1. Send via --body-file with auto-detected --from ($REX_TRACK_NAME) and multiple artifacts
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

    # 2. Peer-to-peer reply via --stdin + nested reply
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

    # 3. Broadcast message reaches both worker-b and chief inboxes
    rb = _run_bus(
        "send",
        "--to", "broadcast",
        "--state", "info",
        "--summary", "Staging freeze at 17:00 UTC",
        "--from", "chief",
        "--json",
    )
    assert rb.returncode == 0

    # 4. Thread from middle message (#2) returns full chronological chain (#1 -> #2 -> #3)
    rt = _run_bus("thread", "2", "--json")
    assert rt.returncode == 0
    chain = json.loads(rt.stdout)
    assert [m["id"] for m in chain] == [1, 2, 3]

    # 5. Inbox includes broadcast and marks read cleanly
    ri = _run_bus("inbox", "--for", "worker-b", "--unread", "--json")
    assert ri.returncode == 0
    wb_msgs = json.loads(ri.stdout)
    assert [m["id"] for m in wb_msgs] == [1, 3, 4]

    ri_chief = _run_bus("inbox", "--for", "chief", "--unread", "--json")
    assert [m["id"] for m in json.loads(ri_chief.stdout)] == [4]

    # 6. Read single message with --mark-read + missing message exits 1
    rr = _run_bus("read", "1", "--mark-read", "--json")
    assert rr.returncode == 0
    assert json.loads(rr.stdout)["read_at"] is not None
    assert _run_bus("read", "999").returncode == 1

    # 7. Stats reflects recipient & state breakdowns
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

    # Empty inbox -> silent exit 0
    p_empty = subprocess.run(
        [sys.executable, str(BUS_SCRIPT), "hook-stdin"],
        input=json.dumps({"hook_event_name": "UserPromptSubmit", "cwd": "/tmp/demo"}),
        text=True,
        capture_output=True,
        env=env,
        check=True,
    )
    assert p_empty.stdout == ""

    # Malformed stdin JSON with no messages -> still silent exit 0
    p_bad = subprocess.run(
        [sys.executable, str(BUS_SCRIPT), "hook-stdin"],
        input="{broken-json",
        text=True,
        capture_output=True,
        env=env,
        check=True,
    )
    assert p_bad.stdout == ""

    # Deliver direct + broadcast messages for worker-x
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
        input=json.dumps({"hook_event_name": "UserPromptSubmit", "cwd": "/tmp/demo"}),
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

    # Second call is silent because messages were marked read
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

    # 1. rex-ping-chief writes full envelope + emits OSC 7501 carrying bus#1 + <=120-char summary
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

    # 2. rex-chief-bridge receives OSC [rex-ping] bus#1 AND drains ping_queue.jsonl ->
    #    reuses bus#1 (no duplicate DB row!), delivers EXACTLY ONE 1-line doorbell when Chief settles!
    now = [100.0]
    client = _FakeRexClient(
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
    eng.handle_ndjson_line(_status_ev("session:1", "block:w1", "done", app="rex-ping", msg=osc_msg, record_id="ping"))
    eng.maybe_flush()
    assert client.deliveries == []  # Chief blocked

    client.states["block:chief"] = "done"
    eng.handle_ndjson_line(_status_ev("session:1", "block:chief", "done"))
    now[0] += 2.0
    eng.maybe_flush()
    now[0] += 1.6
    eng.maybe_flush()
    assert len(client.deliveries) == 1
    doorbell = client.deliveries[0][2]
    assert doorbell == "[rex-bus #1 track-api:done] All 84 integration tests passed on staging (run: rex-bus read 1)"
    assert "\n" not in doorbell
    assert bus_mod.get_stats(db_path=db_path)["total"] == 1  # reused bus#1, zero duplicate!

    # 3. Unfocused blocked pane (>10s) stores multiline tail in bus.db, injects ONLY 1-line doorbell
    client.deliveries.clear()
    client.states["block:w2"] = "blocked"
    eng.handle_ndjson_line(_status_ev("session:1", "block:w2", "blocked", kind="permission", msg="Approve deploy?"))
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
    monkeypatch.setattr(ping_mod, "_capture_prompt_lines", lambda _s, _b, lines=15: list(_EMPTY_AGY_PROMPT))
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

    # Bridge later sees the corresponding OSC 7501 ping -> already claimed in doorbell_deliveries -> no duplicate!
    client = _FakeRexClient({"block:chief": "idle", "block:w1": "working"})
    eng = bridge_mod.BridgeEngine(
        chief_target="chief",
        client=client,
        inbox_path=tmp_path / "inbox.jsonl",
        bus_db_path=db_path,
    )
    _register_workers(eng, "block:w1")
    eng.refresh_topology(seed_states=True)
    eng.handle_ndjson_line(
        _status_ev("session:1", "block:w1", "done", app="rex-ping", msg=res["osc_msg"], record_id="ping")
    )
    eng.maybe_flush()
    assert client.deliveries == []


def test_mode_b_silent_done_writes_to_bus_db_without_wakeup(tmp_path: Path) -> None:
    now = [100.0]
    db_path = tmp_path / "bus.db"
    client = _FakeRexClient({"block:chief": "idle", "block:w1": "working"})
    eng = bridge_mod.BridgeEngine(
        chief_target="chief",
        client=client,
        inbox_path=tmp_path / "chief_inbox.jsonl",
        bus_db_path=db_path,
        clock=lambda: now[0],
    )
    _register_workers(eng, "block:w1")
    eng.refresh_topology(seed_states=True)
    eng.handle_ndjson_line(_status_ev("session:1", "block:w1", "done", app="pytest", msg="42 passed"))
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

    # 1. spawn_track exports REX_TRACK_NAME in both --env and wrapped shell
    spawn_mod.spawn_track(
        type("Args", (), {
            "anchor": "track-api", "repo": "/tmp", "cwd": None, "branch": None,
            "worktree": False, "host": None, "app": None, "agent": None,
            "session": "session:1", "focus": False, "no_keep_open": False,
            "auto_close": False, "notify_chief": False,
        })(),
        ["pytest", "-q"],
    )
    spawn_cmd = spawn_calls[-1]
    assert "REX_TRACK_NAME=track-api" in spawn_cmd
    assert "export REX_TRACK_NAME=track-api" in spawn_cmd[-1]

    # 2. Short single-line steer -> stays inline (does not write to bus.db)
    rc_short = spawn_mod.main(["--steer", "track-api", "Re-run unit tests", "--json"])
    assert rc_short == 0
    out_short = json.loads(capsys.readouterr().out)
    assert out_short["via_bus"] is False
    assert out_short["text"] == "[chief-steer] Re-run unit tests"
    assert bus_mod.get_stats(db_path=db_path)["total"] == 0

    # 3. Multiline steer -> offloads to bus.db and injects ONLY 1-line doorbell pointer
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

    # 4. >180 char single-line steer -> offloads automatically
    long_prompt = "Review the following migration plan carefully and verify all constraints: " + ("a" * 150)
    rc_long = spawn_mod.main(["--steer", "track-api", long_prompt, "--json"])
    assert rc_long == 0
    out_long = json.loads(capsys.readouterr().out)
    assert out_long["via_bus"] is True
    assert out_long["bus_id"] == 2
    assert out_long["text"] == "[chief-steer rex-bus #2] Run: rex-bus read 2 --mark-read"
    assert (bus_mod.read_message(2, db_path=db_path) or {})["body"] == long_prompt

    # 5. Short steer with explicit --via-bus -> offloads via bus and marks delivered_at so bridge won't double-ring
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

    # Opening via v2 migrates in-place without losing rows #1 and #2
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

    # Concurrent race: 8 different workers attempt to claim the same resource -> exactly 1 wins!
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

    # Contention by another agent fails cleanly with current holder info
    ok_other, info_other = bus_mod.claim_resource("repo:deploy-lock", owner=other, ttl=300, db_path=db_path, now_ts=t0 + 10)
    assert ok_other is False
    assert info_other["owner"] == holder
    assert info_other["acquired"] is False

    # Owner renewal extends TTL cleanly
    ok_renew, info_renew = bus_mod.claim_resource("repo:deploy-lock", owner=holder, ttl=600, note="renewed", db_path=db_path, now_ts=t0 + 50)
    assert ok_renew is True
    assert info_renew["note"] == "renewed"

    # Release by non-owner without --force fails; --force succeeds
    ok_rel_no, rel_no = bus_mod.release_resource("repo:deploy-lock", owner=other, force=False, db_path=db_path, now_ts=t0 + 60)
    assert ok_rel_no is False and rel_no["reason"] == "held_by_other"

    # Expired TTL allows automatic takeover by another agent
    ok_takeover, info_take = bus_mod.claim_resource("repo:deploy-lock", owner=other, ttl=60, db_path=db_path, now_ts=t0 + 700)
    assert ok_takeover is True
    assert info_take["owner"] == other

    # Active vs --all listing
    assert len(bus_mod.list_claims(include_expired=False, db_path=db_path, now_ts=t0 + 710)) == 1
    assert len(bus_mod.list_claims(include_expired=False, db_path=db_path, now_ts=t0 + 800)) == 0
    assert len(bus_mod.list_claims(include_expired=True, db_path=db_path, now_ts=t0 + 800)) == 1

    # CLI exit codes: 0 on acquire, 1 on contention, 0 on release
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

    # 1. rex-spawn-track --steer --enqueue while target is working -> queues in bus.db (exit 0, zero PTY injection)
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

    # Queue a second message via rex-bus send --policy enqueue
    m2 = bus_mod.send_message(
        to_agent="track-api", from_agent="chief", state="info", delivery_policy="enqueue", summary="Second queued step", db_path=db_path
    )
    assert m2["id"] == 2

    # 2. Bridge observes track-api working -> done -> auto-delivers ONLY oldest (#1) once!
    now = [100.0]
    client = _FakeRexClient({"block:chief": "idle", "block:w1": "working"})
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
    eng.handle_ndjson_line(_status_ev("session:1", "block:w1", "done", msg="Batch complete"))
    now[0] += 1.6
    eng.maybe_flush()
    assert len(client.deliveries) == 1
    assert client.deliveries[0] == ("session:1", "block:w1", "[chief-steer rex-bus #1] Run: rex-bus read 1 --mark-read")
    assert (bus_mod.read_message(1, db_path=db_path) or {})["delivered_at"] is not None
    assert (bus_mod.read_message(2, db_path=db_path) or {})["delivered_at"] is None

    # Next done -> idle delivers #2 (never double-rings #1!)
    client.states["block:w1"] = "idle"
    eng.handle_ndjson_line(_status_ev("session:1", "block:w1", "idle"))
    now[0] += 1.6
    eng.maybe_flush()
    assert len(client.deliveries) == 2
    assert client.deliveries[1] == ("session:1", "block:w1", "[chief-steer rex-bus #2] Run: rex-bus read 2 --mark-read")

    # Subsequent working -> done has nothing left -> zero extra deliveries!
    now[0] += 30.0
    client.states["block:w1"] = "working"
    eng.handle_ndjson_line(_status_ev("session:1", "block:w1", "working"))
    client.states["block:w1"] = "done"
    eng.handle_ndjson_line(_status_ev("session:1", "block:w1", "done", msg="All done"))
    now[0] += 1.6
    eng.maybe_flush()
    assert len(client.deliveries) == 2


def test_rex_bus_pause_resume_global_and_per_tab_blocks_bridge_deliveries(tmp_path: Path) -> None:
    db_path = tmp_path / "bus.db"
    now = [100.0]
    client = _FakeRexClient(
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

    # Queue steers for both track-api and track-ui
    bus_mod.send_message(to_agent="track-api", from_agent="chief", state="steer", summary="Steer API", db_path=db_path)
    bus_mod.send_message(to_agent="track-ui", from_agent="chief", state="steer", summary="Steer UI", db_path=db_path)

    # Pause ONLY track-api -> track-api auto-delivery is blocked, while track-ui delivers normally!
    bus_mod.set_pause("track-api", paused=True, reason="maintenance", db_path=db_path)
    client.states["block:w1"] = "done"
    client.states["block:w2"] = "done"
    eng.handle_ndjson_line(_status_ev("session:1", "block:w1", "done", msg="API done"))
    eng.handle_ndjson_line(_status_ev("session:1", "block:w2", "done", msg="UI done"))
    now[0] += 1.6
    eng.maybe_flush()
    assert len(client.deliveries) == 1
    assert client.deliveries[0][1] == "block:w2"
    assert (bus_mod.read_message(1, db_path=db_path) or {})["delivered_at"] is None
    assert (bus_mod.read_message(2, db_path=db_path) or {})["delivered_at"] is not None

    # Resume track-api, then pause global 'all' -> blocks Chief alert doorbells too (still logs silently to bus.db!)
    bus_mod.set_pause("track-api", paused=False, db_path=db_path)
    bus_mod.set_pause("all", paused=True, reason="focus block", db_path=db_path)
    status = bus_mod.get_control_status(db_path=db_path)
    assert status["global_paused"] is True

    client.deliveries.clear()
    client.states["block:w2"] = "blocked"
    eng.handle_ndjson_line(_status_ev("session:1", "block:w2", "working"))
    eng.handle_ndjson_line(_status_ev("session:1", "block:w2", "blocked", msg="Approve push?"))
    now[0] += 11.0
    eng.maybe_flush()
    assert client.deliveries == []  # doorbell suppressed while paused!
    # Alert WAS still logged silently to bus.db
    chief_msgs = bus_mod.list_inbox(for_agent="chief", unread=True, db_path=db_path)
    assert any(m["state"] == "blocked" and "Approve push?" in m["summary"] for m in chief_msgs)

    # Resume global 'all' -> next track-api working -> done delivers queued steer #1 cleanly!
    bus_mod.set_pause("all", paused=False, db_path=db_path)
    client.states["block:w1"] = "working"
    eng.handle_ndjson_line(_status_ev("session:1", "block:w1", "working"))
    client.states["block:w1"] = "done"
    eng.handle_ndjson_line(_status_ev("session:1", "block:w1", "done", msg="API done 2"))
    now[0] += 1.6
    eng.maybe_flush()
    assert len(client.deliveries) == 1
    assert client.deliveries[0] == ("session:1", "block:w1", "[chief-steer rex-bus #1] Run: rex-bus read 1 --mark-read")

    # CLI pause / status / resume smoke
    env = {**os.environ, "REX_BUS_DB": str(db_path)}
    p1 = subprocess.run([sys.executable, str(BUS_SCRIPT), "pause", "all", "--reason", "quiet", "--json"], text=True, capture_output=True, env=env, check=True)
    assert json.loads(p1.stdout)["paused"] is True
    st = subprocess.run([sys.executable, str(BUS_SCRIPT), "status", "--json"], text=True, capture_output=True, env=env, check=True)
    assert json.loads(st.stdout)["control"]["global_paused"] is True
    p2 = subprocess.run([sys.executable, str(BUS_SCRIPT), "resume", "all", "--json"], text=True, capture_output=True, env=env, check=True)
    assert json.loads(p2.stdout)["paused"] is False


def test_prompt_guard_antigravity_claude_multiline_and_fail_closed() -> None:
    # 1. Clean empty Antigravity prompt box (even with ticking subagent status below) -> SAFE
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

    # 2. User typing in Antigravity prompt box -> UNSAFE
    ok_typing, r_typing, _ = bridge_mod.analyze_prompt_lines([
        "────────────────────────────────────────────────────",
        "> add tickets to jira for each of the scroll bugs. assign to me",
        "────────────────────────────────────────────────────",
        "? for shortcuts                          auto · chief",
    ])
    assert ok_typing is False and r_typing == "prompt_has_text"

    # 3. Multiline draft in prompt box (both text on line 1+2 and blank line 1 + text on line 2) -> UNSAFE
    for multi in (
        ["────────────────────────", "> first line", "  second line", "────────────────────────"],
        ["────────────────────────", ">", "  second line", "────────────────────────"],
    ):
        ok_m, r_m, _ = bridge_mod.analyze_prompt_lines(multi)
        assert ok_m is False and r_m in {"prompt_has_text", "prompt_multiline_draft"}

    # 4. Antigravity 'esc to cancel' active footer -> UNSAFE even if prompt box is empty
    ok_wk, r_wk, _ = bridge_mod.analyze_prompt_lines([
        "────────────────────────",
        ">",
        "────────────────────────",
        "esc to cancel                            auto · chief",
    ])
    assert ok_wk is False and r_wk == "tui_working"

    # 5. Claude Code ❯ prompt (empty vs typed)
    assert bridge_mod.analyze_prompt_lines(["────────────────────", "❯ ", "────────────────────"])[0] is True
    assert bridge_mod.analyze_prompt_lines(["some output", "❯ "])[0] is True
    assert bridge_mod.analyze_prompt_lines(["────────────────────", "❯ refactor auth", "────────────────────"])[0] is False
    assert bridge_mod.analyze_prompt_lines(["some output", "❯ refactor auth"])[0] is False

    # 6. Capture failure / empty / modal with no prompt -> FAIL CLOSED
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
    client = _FakeRexClient(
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

    # Explicit ping arrives while user is actively typing in Chief -> MUST defer!
    env = bus_mod.send_message(to_agent="chief", from_agent="track-api", state="done", summary="Sprint finished", db_path=db_path)
    eng.handle_ndjson_line(_status_ev("session:1", "block:w1", "done", app="rex-ping", msg=f"[rex-ping] bus#{env['id']} Sprint finished", record_id="ping"))
    assert client.deliveries == []
    assert bus_mod.is_doorbell_sent(env["id"], db_path=db_path) is False
    assert len(eng.pending_alerts) == 1
    assert client.defer_notices == []

    # User leaves draft untouched for 25s -> still deferred, no defer notice yet
    now[0] += 25.0
    eng.maybe_flush()
    assert client.deliveries == []
    assert client.defer_notices == []

    # Crosses 30s threshold -> fires EXACTLY ONE out-of-band defer notification, still 0 PTY injections!
    now[0] += 10.0
    eng.maybe_flush()
    assert client.deliveries == []
    assert len(client.defer_notices) == 1
    assert "1 rex-bus ping waiting" in client.defer_notices[0][1]

    # Repeated polls at +60s and +90s NEVER spam a second notification for the same message!
    for _ in range(3):
        now[0] += 30.0
        eng.maybe_flush()
    assert client.deliveries == []
    assert len(client.defer_notices) == 1
    assert bus_mod.is_doorbell_sent(env["id"], db_path=db_path) is False

    # Capture failure fails closed too -> still deferred!
    client.prompts["block:chief"] = None
    now[0] += 2.0
    eng.maybe_flush()
    assert client.deliveries == []

    # User clears/submits draft -> prompt becomes clean empty `>` -> 1st clean capture settles, 2nd after 1.5s delivers ONCE!
    client.prompts["block:chief"] = list(_EMPTY_AGY_PROMPT)
    now[0] += 2.0
    eng.maybe_flush()
    assert client.deliveries == []  # 1st clean capture (settling)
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
    client = _FakeRexClient(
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

    # Worker finishes while user has unsent text in worker prompt -> MUST defer (delivered_at remains None!)
    client.states["block:w1"] = "done"
    eng.handle_ndjson_line(_status_ev("session:1", "block:w1", "done", msg="Step 1 complete"))
    now[0] += 5.0
    eng.maybe_flush()
    assert client.deliveries == []
    assert (bus_mod.read_message(m["id"], db_path=db_path) or {})["delivered_at"] is None

    # Capture failure -> fail closed, still deferred!
    client.prompts["block:w1"] = None
    now[0] += 2.0
    eng.maybe_flush()
    assert client.deliveries == []
    assert (bus_mod.read_message(m["id"], db_path=db_path) or {})["delivered_at"] is None

    # Worker prompt clears -> settles across 2 captures -> delivers ONCE and marks delivered_at!
    client.prompts["block:w1"] = list(_EMPTY_AGY_PROMPT)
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

    # 1. User typing in Chief while Chief OSC state is idle -> MUST spool, zero rex send calls!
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

    # 2. Capture fails -> fail closed, MUST spool!
    monkeypatch.setattr(ping_mod, "_capture_prompt_lines", lambda _s, _b, lines=15: None)
    res_fail = ping_mod.send_or_queue_ping(
        "Second ping", sender="track-api", state="info", queue_path=spool, bus_db_path=db_path, osc_tty="/nonexistent/tty"
    )
    assert res_fail["status"] == "queued"
    assert res_fail["defer_reason"] == "capture_empty"
    assert sent == []



def test_send_and_read_write_plain_text_markdown_mirror(tmp_path: Path) -> None:
    """Every rex-bus send atomically mirrors `<state_dir>/messages/<id>.md` for direct 1ms read_file access."""
    bus_mod = _load_script("rex_bus_mirror", BUS_SCRIPT)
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

    # Deleting mirror and calling read_message lazily backfills it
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


class _MutableTopologyClient(_FakeRexClient):
    def __init__(
        self,
        topology: dict[str, Any],
        states: dict[str, str],
        *,
        active_wids: set[str] | None = None,
        focused_bids: set[str] | None = None,
        tails: dict[str, list[str]] | None = None,
        prompts: dict[str, list[str] | None] | None = None,
        processes: dict[str, dict[str, Any]] | None = None,
        record_errors: set[str] | None = None,
    ) -> None:
        super().__init__(states, active_wids=active_wids, focused_bids=focused_bids, tails=tails, prompts=prompts)
        self.topology_map = dict(topology)
        self.processes = dict(processes or {})
        self.record_errors = set(record_errors or set())

    def fetch_topology(self) -> dict[str, Any]:
        return dict(self.topology_map)

    def get_program_record(self, session_id: str, block_id: str) -> tuple[str, str]:
        if block_id in self.record_errors or block_id not in self.topology_map:
            raise RuntimeError(f'block target "{block_id}" not found')
        return (self.states.get(block_id, "unset"), "")

    def get_program_state(self, session_id: str, block_id: str) -> str:
        if block_id in self.record_errors or block_id not in self.topology_map:
            raise RuntimeError(f'block target "{block_id}" not found')
        return self.states.get(block_id, "unset")

    def get_process(self, session_id: str, block_id: str) -> dict[str, Any]:
        if block_id in self.processes:
            return dict(self.processes[block_id])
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

    # 1. Self-chief and sibling chief-pane events never alert or corrupt active chief_state
    eng.handle_ndjson_line(_status_ev("session:1", "block:chief1", "blocked", kind="permission", msg="Approve plan"))
    eng.handle_ndjson_line(_status_ev("session:1", "block:chief1b", "error", msg="Sibling error"))
    eng.handle_ndjson_line(_status_ev("session:1", "block:chief1b", "done", app="rex-ping", msg="[rex-ping] self", record_id="ping"))
    assert eng.escalations == {}
    assert eng.chief_state == "blocked"
    # Sibling block:chief1b returning idle must NOT clobber block:chief1 state
    eng.handle_ndjson_line(_status_ev("session:1", "block:chief1b", "idle"))
    assert eng.chief_state == "blocked"

    # 2. Spool ping originating from a known chief block is dropped, and rex-ping-chief / rex-bus reject self-alerts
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

    # 3. Superseded closed Chief (exact #47 scenario): old chief1 closes, chief2 takes over, late blocked event arrives for chief1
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
        _status_ev("session:1", "block:chief1", "blocked", app="antigravity", kind="permission", msg="Approve plan")
    )
    assert eng.escalations == {}
    assert eng.chief_state == "working"
    now[0] += 15.0
    eng.maybe_flush()
    client.states["block:chief2"] = "done"
    eng.handle_ndjson_line(_status_ev("session:1", "block:chief2", "done"))
    now[0] += 2.0
    eng.maybe_flush()
    now[0] += 1.6
    eng.maybe_flush()
    assert client.deliveries == []
    assert bus_mod.get_stats(db_path=db_path)["total"] == 0

    # 4. Superseded renamed Chief: chief2 renamed to "old-chief", chief3 becomes "chief"; old chief2 still suppressed!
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
    eng.handle_ndjson_line(_status_ev("session:1", "block:chief2", "blocked", kind="permission", msg="Old chief prompt"))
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

    # 1. Closed block (block_closed / window_closed) ignores subsequent blocked/error events
    client.topology_map.pop("block:w1")
    eng.handle_ndjson_line(_closed_ev("block_closed", "session:1", "block_id", "block:w1"))
    eng.handle_ndjson_line(_status_ev("session:1", "block:w1", "blocked", kind="permission", msg="Approve plan"))
    eng.handle_ndjson_line(json.dumps({"type": "session_event", "payload": {"session_id": "session:1", "event": {"type": "block_event", "payload": {"block_id": "block:w1", "creator_name": "com.superlogical.terminal", "name": "child_exited", "payload": {"exit_code": 2}}}}}))

    # 2. Completely missing/untracked block (not in Rex topology) is ignored
    eng.handle_ndjson_line(_status_ev("session:1", "block:ghost", "blocked", kind="permission", msg="Ghost prompt"))
    assert eng.escalations == {}

    # 3. Block closes silently during 10s escalation window -> dropped at flush time
    client.states["block:w2"] = "blocked"
    eng.handle_ndjson_line(_status_ev("session:1", "block:w2", "blocked", kind="permission", msg="Allow UI?"))
    assert "block:w2" in eng.escalations
    client.topology_map.pop("block:w2")
    now[0] += 11.0
    eng.maybe_flush()
    now[0] += 2.0
    eng.maybe_flush()
    assert client.deliveries == []
    assert bus_mod.get_stats(db_path=db_path)["total"] == 0

    # 4. Block still in topology when timer matures, but live program_status fails -> fail-closed (no alert!)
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
    eng2.handle_ndjson_line(_status_ev("session:1", "block:w2", "blocked", kind="permission", msg="Allow UI?"))
    assert "block:w2" in eng2.escalations
    client.record_errors.add("block:w2")
    now[0] += 11.0
    eng2.maybe_flush()
    now[0] += 2.0
    eng2.maybe_flush()
    assert client.deliveries == []
    assert bus_mod.get_stats(db_path=tmp_path / "bus2.db")["total"] == 0

    # 5. Real RexClient fail-closed check: capture returns rc=3 (block target not found) -> no alert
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
    eng_real.handle_ndjson_line(_status_ev("s1", "block:w3", "blocked", kind="permission", msg="Approve?"))
    assert "block:w3" in eng_real.escalations
    now[0] += 12.0
    eng_real.maybe_flush()
    assert bus_mod.get_stats(db_path=tmp_path / "bus_real.db")["total"] == 0

    # 6. Queued escalation is pruned if worker closes while Chief is working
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
    eng3.handle_ndjson_line(_status_ev("session:1", "block:w2", "blocked", kind="permission", msg="Approve UI?"))
    now[0] += 11.0
    eng3.maybe_flush()
    assert len(eng3.pending_alerts) == 1
    assert client.deliveries == []
    client.topology_map.pop("block:w2")
    eng3.handle_ndjson_line(_closed_ev("block_closed", "session:1", "block_id", "block:w2"))
    assert eng3.pending_alerts == []
    client.states["block:chief"] = "done"
    eng3.handle_ndjson_line(_status_ev("session:1", "block:chief", "done"))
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
        eng.handle_ndjson_line(_status_ev("session:1", bid, "blocked", kind="permission", msg="Approve plan"))

    # Live startup unset -> blocked WITH valid window metadata, running process, and non-empty tail succeeds
    client.states["block:live_startup"] = "blocked"
    eng.handle_ndjson_line(_status_ev("session:1", "block:live_startup", "blocked", kind="permission", msg="Allow Bash?"))

    now[0] += 11.0
    eng.maybe_flush()
    now[0] += 1.6
    eng.maybe_flush()

    assert len(client.deliveries) == 1
    assert client.deliveries[0][2] == "[rex-bus #1 track-ui:blocked] Allow Bash? (run: rex-bus read 1)"
    assert bus_mod.get_stats(db_path=db_path)["total"] == 1


def test_bridge_static_invariants_prevent_stale_closed_chief_alert_class() -> None:
    """AST + lint invariant check blocking the closed/chief stale-alert bug class."""
    bridge_src = BRIDGE_SCRIPT.read_text(encoding="utf-8")
    bridge_tree = ast.parse(bridge_src, filename=str(BRIDGE_SCRIPT))

    classes = {node.name: node for node in bridge_tree.body if isinstance(node, ast.ClassDef)}
    bridge_cls = classes["BridgeEngine"]
    methods = {node.name: node for node in bridge_cls.body if isinstance(node, ast.FunctionDef)}

    def _call_name(call: ast.Call) -> str:
        fn = call.func
        if isinstance(fn, ast.Name):
            return fn.id
        if isinstance(fn, ast.Attribute):
            return fn.attr
        return ""

    # 1. Historical chief tracking sets must never be .clear()ed in refresh_topology
    for node in ast.walk(methods["refresh_topology"]):
        if (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and node.func.attr == "clear"
            and isinstance(node.func.value, ast.Attribute)
        ):
            assert node.func.value.attr not in {"known_chief_block_ids", "known_chief_window_ids"}

    # 2. Pre-alert verification & maybe_flush must never silence exceptions around liveness RPCs with contextlib.suppress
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

    # 3. maybe_flush must call _verify_live_alert_target before calling send_message
    flush_lines = [(_call_name(n), n.lineno) for n in ast.walk(methods["maybe_flush"]) if isinstance(n, ast.Call)]
    verify_lines = [ln for name, ln in flush_lines if name == "_verify_live_alert_target"]
    send_lines = [ln for name, ln in flush_lines if name == "send_message"]
    assert verify_lines and send_lines and min(verify_lines) < min(send_lines)

    # 4. handle_ndjson_line must evaluate _is_chief before _process_transition
    ndjson_lines = [(_call_name(n), n.lineno) for n in ast.walk(methods["handle_ndjson_line"]) if isinstance(n, ast.Call)]
    chief_lines = [ln for name, ln in ndjson_lines if name == "_is_chief"]
    trans_lines = [ln for name, ln in ndjson_lines if name == "_process_transition"]
    assert chief_lines and trans_lines and min(chief_lines) < min(trans_lines)

    # 5. rex-bus send_message must guard against self-alerting blocked/error messages
    bus_tree = ast.parse(BUS_SCRIPT.read_text(encoding="utf-8"), filename=str(BUS_SCRIPT))
    bus_send = next(n for n in bus_tree.body if isinstance(n, ast.FunctionDef) and n.name == "send_message")
    raises_in_send = [ast.unparse(n) for n in ast.walk(bus_send) if isinstance(n, ast.Raise)]
    assert any("self-alert" in r for r in raises_in_send)

    # 6. All scripts & tests parse cleanly and pass ruff if available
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

    # 1. Spawning track-api WITH --notify-chief exports REX_NOTIFY_CHIEF=1 and records notify_chief=True in bus.db;
    #    spawning track-ui WITHOUT --notify-chief stays routine (notify_chief=False).
    spawn_calls: list[list[str]] = []

    def fake_run_json(cmd: list[str], *, timeout: int = 12) -> Any:
        spawn_calls.append(cmd)
        if cmd[1:3] == ["ls", "--json"]:
            return {"sessions": [{"session_id": "session:1", "label": "work"}]}
        blk = "block:w1" if "track-api" in cmd else "block:w2"
        return {"window_id": f"window:{blk}", "block_ids": [blk]}

    monkeypatch.setattr(spawn_mod, "_run_json", fake_run_json)

    assert spawn_mod.main(["--anchor", "track-api", "--repo", "/tmp", "--agent", "claude", "--notify-chief"]) == 0
    out_notify = json.loads(capsys.readouterr().out)
    assert out_notify["notify_chief"] is True
    assert "REX_NOTIFY_CHIEF=1" in spawn_calls[-1]
    assert "export REX_NOTIFY_CHIEF=1" in spawn_calls[-1][-1]
    assert bus_mod.is_track_notify_chief("block:w1", db_path=db_path) is True

    assert spawn_mod.main(["--anchor", "track-ui", "--repo", "/tmp", "--agent", "claude"]) == 0
    out_routine = json.loads(capsys.readouterr().out)
    assert "notify_chief" not in out_routine
    assert "REX_NOTIFY_CHIEF=1" not in spawn_calls[-1]
    assert bus_mod.is_track_notify_chief("block:w2", db_path=db_path) is False

    # 2. Bridge Mode B: working -> done rings 1-line doorbell for track-api (notify_chief=True),
    #    while track-ui (routine) stays 100% silent (silent inbox + bus.db only)!
    now = [100.0]
    client = _FakeRexClient({"block:chief": "idle", "block:w1": "working", "block:w2": "working"})
    eng = bridge_mod.BridgeEngine(
        chief_target="chief",
        client=client,
        inbox_path=tmp_path / "inbox.jsonl",
        bus_db_path=db_path,
        clock=lambda: now[0],
    )
    eng.refresh_topology(seed_states=True)

    # Routine track finishes -> ZERO Chief deliveries
    eng.handle_ndjson_line(_status_ev("session:1", "block:w2", "done", app="claude-code", msg="Ready for review"))
    now[0] += 2.0
    eng.maybe_flush()
    assert client.deliveries == []

    # Interactive --notify-chief track finishes Turn 1 -> delivers 1-line doorbell (even while focused)
    client.active_wids = {"window:w1"}
    client.focused_bids = {"block:w1"}
    eng._refresh_focus()
    eng.handle_ndjson_line(_status_ev("session:1", "block:w1", "done", app="claude-code", msg="Ready for review"))
    now[0] += 0.1
    eng.maybe_flush()  # 1st prompt settle poll
    assert client.deliveries == []
    now[0] += 1.6
    eng.maybe_flush()
    assert len(client.deliveries) == 1
    assert client.deliveries[0][2] == "[rex-bus #2 track-api:done] Ready for review (run: rex-bus read 2)"
    assert "\n" not in client.deliveries[0][2]

    # Rapid bounce (<15s) is debounced; Turn 2 (>15s later) with identical Stop hook msg STILL notifies!
    eng.handle_ndjson_line(_status_ev("session:1", "block:w1", "working", app="claude-code"))
    now[0] += 5.0
    eng.handle_ndjson_line(_status_ev("session:1", "block:w1", "done", app="claude-code", msg="Ready for review"))
    now[0] += 2.0
    eng.maybe_flush()
    assert len(client.deliveries) == 1  # debounced within 15s

    eng.handle_ndjson_line(_status_ev("session:1", "block:w1", "working", app="claude-code"))
    now[0] += 20.0
    eng.handle_ndjson_line(_status_ev("session:1", "block:w1", "done", app="claude-code", msg="Ready for review"))
    now[0] += 0.1
    eng.maybe_flush()
    now[0] += 1.6
    eng.maybe_flush()
    assert len(client.deliveries) == 2
    assert client.deliveries[1][2] == "[rex-bus #3 track-api:done] Ready for review (run: rex-bus read 3)"

    # 3. Paused track/chief suppresses doorbell while still recording inbox
    bus_mod.set_pause("track-api", paused=True, reason="test", db_path=db_path)
    eng.handle_ndjson_line(_status_ev("session:1", "block:w1", "working", app="claude-code"))
    now[0] += 20.0
    eng.handle_ndjson_line(_status_ev("session:1", "block:w1", "done", app="claude-code", msg="Turn 3"))
    now[0] += 2.0
    eng.maybe_flush()
    assert len(client.deliveries) == 2
    bus_mod.set_pause("track-api", paused=False, db_path=db_path)


def test_notify_chief_wrapper_exit_dedups_against_bridge_done_in_both_orders(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    # Order A: rex-chief-bridge handles `working -> done` FIRST, then wrapper `rex-ping-chief --dedup-recent` runs
    db_a = tmp_path / "bus_a.db"
    bus_mod.set_track_meta("block:w1", anchor="track-api", notify_chief=True, db_path=db_a)
    now = [100.0]
    client_a = _FakeRexClient({"block:chief": "idle", "block:w1": "working"})
    eng_a = bridge_mod.BridgeEngine(
        chief_target="chief",
        client=client_a,
        inbox_path=tmp_path / "inbox_a.jsonl",
        bus_db_path=db_a,
        clock=lambda: now[0],
    )
    eng_a.refresh_topology(seed_states=True)
    eng_a.handle_ndjson_line(_status_ev("session:1", "block:w1", "done", app="codex", msg="Completed (exit 0)"))

    sent_a: list[list[str]] = []
    monkeypatch.setattr(ping_mod, "_resolve_chief", lambda _t: ("session:1", "block:chief"))
    monkeypatch.setattr(ping_mod, "_chief_state", lambda _s, _b: "idle")
    monkeypatch.setattr(ping_mod, "_capture_prompt_lines", lambda _s, _b, lines=15: list(_EMPTY_AGY_PROMPT))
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

    # Order B: wrapper `rex-ping-chief --dedup-recent` runs FIRST, then rex-chief-bridge sees `working -> done`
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

    client_b = _FakeRexClient({"block:chief": "idle", "block:w1": "working"})
    eng_b = bridge_mod.BridgeEngine(
        chief_target="chief",
        client=client_b,
        inbox_path=tmp_path / "inbox_b.jsonl",
        bus_db_path=db_b,
        clock=lambda: now[0],
    )
    eng_b.refresh_topology(seed_states=True)
    eng_b.handle_ndjson_line(_status_ev("session:1", "block:w1", "done", app="codex", msg="Completed (exit 0)"))
    now[0] += 2.0
    eng_b.maybe_flush()
    assert client_b.deliveries == []
    assert bus_mod.get_stats(db_path=db_b)["total"] == 1


def test_notify_chief_static_invariants() -> None:
    """AST guard ensuring --notify-chief wiring cannot silently drop working -> done doorbells."""
    bridge_tree = ast.parse(BRIDGE_SCRIPT.read_text(encoding="utf-8"), filename=str(BRIDGE_SCRIPT))
    bridge_cls = next(n for n in bridge_tree.body if isinstance(n, ast.ClassDef) and n.name == "BridgeEngine")
    proc_trans = next(n for n in bridge_cls.body if isinstance(n, ast.FunctionDef) and n.name == "_process_transition")
    called_in_trans = {
        n.func.attr
        for n in ast.walk(proc_trans)
        if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute)
    }
    assert {"_is_notify_chief", "_record_silent_inbox", "_enqueue_or_deliver_text"}.issubset(called_in_trans)

    spawn_src = SPAWN_SCRIPT.read_text(encoding="utf-8")
    assert "REX_NOTIFY_CHIEF=1" in spawn_src
    assert "set_track_meta" in spawn_src



