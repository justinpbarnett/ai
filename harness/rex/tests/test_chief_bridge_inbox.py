"""Bounded Mode B completion history and delivery through the real Rex bus."""

import json

import pytest

from test_rex_bus import _FakeRexClient, _status_ev, bridge_mod as bridge, bus_mod as bus

CHIEF, WORKER, PEER = "block:chief", "block:w1", "block:w2"


class InboxBridge:
    def __init__(self):
        self.now = 100.0
        self.path = bridge._state_dir() / "chief_inbox.jsonl"
        self.client = _FakeRexClient({CHIEF: "idle", WORKER: "idle", PEER: "idle"})
        self.engine = bridge.BridgeEngine(
            chief_target="chief", client=self.client, inbox_path=self.path, clock=lambda: self.now,
        )
        bus.init_db(self.engine.bus_db_path)
        bus.set_track_meta(WORKER, anchor="track-api", db_path=self.engine.bus_db_path)
        bus.set_track_meta(PEER, anchor="track-ui", db_path=self.engine.bus_db_path)
        self.engine.refresh_topology()

    def status(self, bid, state, msg=""):
        self.client.states[bid] = state
        self.engine.handle_ndjson_line(_status_ev("session:1", bid, state, msg=msg))

    def complete(self, msg, bid=WORKER):
        self.status(bid, "working")
        self.status(bid, "done", msg)

    def settle(self):
        self.engine.maybe_flush()
        self.now += bridge.PROMPT_SETTLE_SECONDS
        self.engine.maybe_flush()

    def rows(self):
        return [json.loads(line) for line in self.path.read_text().splitlines()]


@pytest.fixture
def saturated():
    inbox = InboxBridge()
    for i in range(50):
        inbox.complete(f"Build {i}")
    assert bridge._unread_inbox_count(inbox.path) == 5
    assert not inbox.client.deliveries
    return inbox


def test_routine_completions_bound_unread_status_and_history(saturated, capsys):
    inbox = saturated
    rows = inbox.rows()
    assert len(rows) == inbox.engine.inbox_logged_count == 50
    assert all(row["read"] is True and row["auto_archived"] is True
               and row["archive_reason"] == "cap_exceeded" for row in rows[:45])
    unread = bridge.read_inbox(inbox.path, unread_only=True)
    assert unread == rows[45:]
    assert [row["summary"] for row in unread] == [f"Build {i}" for i in range(45, 50)]
    assert bridge.main(["status", "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["inbox_unread"] == 5

    inode = inbox.path.stat().st_ino
    for i in range(50, 250):
        inbox.complete(f"Build {i}")
    assert inbox.path.stat().st_ino == inode
    assert [row["msg"] for row in inbox.rows()] == [f"Build {i}" for i in range(50, 250)]
    assert bridge._unread_inbox_count(inbox.path) == 5
    assert bus.get_stats()["total"] == inbox.engine.inbox_logged_count == 250
    assert not inbox.client.deliveries


def test_startup_repairs_legacy_history_and_writes_use_current_limits(monkeypatch):
    path = bridge._state_dir() / "chief_inbox.jsonl"
    assert not bridge.prune_inbox(path)
    path.write_text("".join(json.dumps({"msg": str(i)}) + "\n" for i in range(215)) + "broken\n[]\n")
    inode = path.stat().st_ino
    monkeypatch.setenv("REX_INBOX_UNREAD_CAP", "3")
    inbox = InboxBridge()
    assert path.stat().st_ino == inode
    rows = inbox.rows()
    assert len(rows) == 200 and rows[0]["msg"] == "15"
    assert [r["msg"] for r in rows if not r["read"]] == ["212", "213", "214"]
    assert not bridge.prune_inbox(path)
    monkeypatch.setenv("REX_INBOX_MAX_LINES", "4")
    inbox.complete("New")
    assert len(inbox.rows()) == 4
    assert [r["msg"] for r in bridge.read_inbox(path, unread_only=True)] == ["213", "214", "New"]

    monkeypatch.setenv("REX_INBOX_UNREAD_CAP", "-1")
    monkeypatch.setenv("REX_INBOX_MAX_LINES", "0")
    inbox.complete("Newest")
    assert len(inbox.rows()) == 1 and inbox.rows()[0]["archive_reason"] == "cap_exceeded"
    assert not bridge.read_inbox(path, unread_only=True)
    monkeypatch.setenv("REX_INBOX_UNREAD_CAP", "invalid")
    monkeypatch.setenv("REX_INBOX_MAX_LINES", "")
    assert (bridge._inbox_unread_cap(), bridge._inbox_max_lines()) == (5, 200)


def test_pruning_only_archives_unread_done_and_repairs_malformed_lines(tmp_path):
    rows = [{}, {"new_state": "blocked"}, {"new_state": "error"}, {"read": True}, {"new_state": "done"}]
    pruned, changed = bridge.prune_inbox_entries(rows, unread_cap=1)
    assert changed
    assert pruned == [
        {"read": True, "auto_archived": True, "archive_reason": "cap_exceeded"},
        {"new_state": "blocked", "read": False}, {"new_state": "error", "read": False},
        {"read": True}, {"new_state": "done", "read": False},
    ]
    path = tmp_path / "chief_inbox.jsonl"
    path.write_text('null\n{"read": false}\nnot-json\n')
    assert bridge.prune_inbox(path)
    assert path.read_text().splitlines() == ['{"read": false}']
    assert not bridge.prune_inbox(path)


def test_routine_noise_suppressed_across_turns_and_after_drain():
    inbox = InboxBridge()
    inbox.complete(" NO_CHANGE ")
    inbox.complete("No   change")
    assert not inbox.path.exists()
    assert inbox.engine.inbox_logged_count == bus.get_stats()["total"] == 0

    inbox.complete(" Build   passed ")
    original = inbox.path.read_bytes()
    inbox.now += 601
    inbox.complete("Build passed")
    assert inbox.path.read_bytes() == original
    assert inbox.engine.inbox_logged_count == bus.get_stats()["total"] == 1
    assert WORKER in inbox.engine._completion_logged_blocks

    inbox.complete("Build passed", PEER)
    inbox.complete("Lint passed")
    inbox.now += 601
    inbox.complete("Build passed")  # Still unread, even though a later summary exists.
    assert inbox.engine.inbox_logged_count == bus.get_stats()["total"] == 3
    drained = bridge.read_inbox(inbox.path, unread_only=True, mark_read=True)
    assert [e["summary"] for e in drained] == ["Build passed", "Build passed", "Lint passed"]
    assert len({e["run_id"] for e in drained}) == 3
    inbox.now += 601
    inbox.complete("Lint passed")  # Last for this block, even after being read.
    assert not bridge.read_inbox(inbox.path, unread_only=True)
    inbox.complete("Build passed")  # Older, read, and superseded.
    assert inbox.engine.inbox_logged_count == bus.get_stats()["total"] == 4
    assert bridge._unread_inbox_count(inbox.path) == 1


def test_legacy_summary_and_exact_run_id_dedup():
    inbox = InboxBridge()
    prefix = "a" * 140
    inbox.path.write_text(json.dumps({"block_id": WORKER, "msg": prefix + "x", "run_id": "first"}) + "\n")
    inbox.complete(prefix + "y")
    event = bridge.WakeupEvent("session:1", "work", "track-api", WORKER, "working", "done",
                               "codex", "Changed", "", run_id="first")
    assert inbox.engine._record_silent_inbox(event, route={"to_agent": "chief"}) is None
    assert len(inbox.rows()) == 1
    assert inbox.engine.inbox_logged_count == bus.get_stats()["total"] == 0


def test_escalations_and_bus_requests_after_saturation(saturated):
    inbox = saturated
    deliveries = inbox.client.deliveries
    for index, state in enumerate(("blocked", "error"), start=1):
        inbox.status(WORKER, "working")
        inbox.status(WORKER, state, "Needs help")
        inbox.now += bridge.DEFAULT_ESCALATE_DELAY
        inbox.settle()
        assert len(deliveries) == index and deliveries[-1][1] == CHIEF
        assert f"track-api:{state}] Needs help" in deliveries[-1][2]

    request = bus.send_message(to_agent="chief", from_agent="reviewer", state="done", summary="Ring once")
    assert [m["id"] for m in bus.list_pending_chief_doorbells()] == [request["id"]]
    inbox.settle()
    assert len(deliveries) == 3 and deliveries[-1][1] == CHIEF and "Ring once" in deliveries[-1][2]
    assert bus.is_doorbell_sent(request["id"])
    assert bridge._unread_inbox_count(inbox.path) == 5


def test_repeated_notify_chief_turns_after_saturation(saturated):
    inbox = saturated
    bus.set_track_meta(WORKER, notify_chief=True)
    for msg in ("Ready for review", "Ready for review", "no_change"):
        inbox.now += 21
        inbox.complete(msg)
        inbox.settle()
    deliveries = inbox.client.deliveries
    assert [bid for _, bid, _ in deliveries] == [CHIEF] * 3
    assert all("Ready for review" in text for _, _, text in deliveries[:2])
    assert "no_change" in deliveries[2][2]
    rows = inbox.rows()[-3:]
    assert rows[0]["read"] and rows[0]["auto_archived"] and rows[0]["archive_reason"] == "deduped"
    assert not rows[1]["read"] and not rows[2]["read"]
    assert len({row["bus_id"] for row in rows}) == 3
    assert bridge._unread_inbox_count(inbox.path) == 5


def test_mentions_and_repeated_parent_wakes_after_saturation(saturated):
    inbox = saturated
    peer = bus.join_session(handle="peer", role="interactive", block_id=PEER, window_id="window:w2",
                            window_label="track-ui", rex_session="session:1")
    mention = bus.send_message(to_agent="main", from_agent="reviewer", summary="@chief @peer take a look")
    assert bus.has_pending_mention_wake(mention["id"])
    inbox.settle()
    deliveries = inbox.client.deliveries
    assert sorted(bid for _, bid, _ in deliveries) == [CHIEF, PEER]
    assert all("take a look" in text for _, _, text in deliveries)
    assert not bus.has_pending_mention_wake(mention["id"])

    bus.set_track_meta(WORKER, notify_chief=True, parent_session_id=peer["session_id"])
    for _ in range(2):
        inbox.now += 21
        inbox.complete("no change")
        inbox.settle()
    assert [bid for _, bid, _ in deliveries[2:]] == [PEER, PEER]
    assert all("no change" in text for _, _, text in deliveries[2:])
    first, second = inbox.rows()[-2:]
    assert first["archive_reason"] == "deduped" and not second["read"]
    assert {m["id"] for m in bus.list_inbox(session_id=peer["session_id"])} == {
        mention["id"], first["bus_id"], second["bus_id"],
    }
    assert not bus.list_pending_session_mentions()
    assert bridge._unread_inbox_count(inbox.path) == 5
