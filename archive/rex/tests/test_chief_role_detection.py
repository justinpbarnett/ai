from unittest.mock import Mock, call

import pytest
from rex_fixtures import FakeRexClient, status_ev
from test_rex_bus import bridge_mod as bridge
from test_rex_bus import bus_mod as bus

SID, BID = "session:1", "block:ramon"
CHIEF = "agy --dangerously-skip-permissions --agent chief"
PLAIN = "agy --dangerously-skip-permissions"


@pytest.mark.parametrize("commands, expected", [
    ([CHIEF], True),
    (["agy --agent=chief-native"], True),
    (["/bin/zsh -lc run", CHIEF], True),
    (["sh -c " + CHIEF, PLAIN], False),
    ([PLAIN, CHIEF], False),
    ([PLAIN], False),
    ([], False),
])
def test_first_non_transient_process(monkeypatch, commands, expected):
    monkeypatch.setattr(bus, "_parents", lambda pid: enumerate(commands))
    assert bus.is_chief_process(42) is expected
    assert bus._infer_role("ramon", env={}, pid=42) == ("chief" if expected else "interactive")


@pytest.mark.parametrize("pid", [None, True, 0, -1, 2**31, 42.0, "42"])
def test_invalid_pid_never_probed(monkeypatch, pid):
    monkeypatch.setattr(bus, "_parents", lambda pid: pytest.fail("invalid PID reached ps"))
    assert not bus.is_chief_process(pid)
    assert bridge._valid_pid(pid) is None


def join(role="interactive", **kwargs):
    return bus.join_session(block_id=BID, handle="stable", role=role, use_env=False, **kwargs)


def test_metadata_sync_preserves_identity_and_activity():
    initial = join(window_id="old", window_label="original", rex_session="previous", pid=42, now_ts=10)
    fields = {"window_id": "window:1", "window_label": "ramon", "rex_session": SID}
    assert bus.sync_session_metadata(block_id=BID, **fields) == {**initial, **fields}
    assert bus.sync_session_metadata(block_id=BID, **fields) is None
    assert bus.sync_session_metadata(block_id=BID, window_label="", rex_session=None) is None
    assert bus.sync_session_metadata(block_id=BID, role="chief") == {**initial, **fields, "role": "chief"}
    with pytest.raises(ValueError, match="Invalid role"):
        bus.sync_session_metadata(block_id=BID, role="invalid")
    bus.leave_session(block_id=BID)
    assert bus.sync_session_metadata(block_id=BID, window_label="gone") is None


@pytest.mark.parametrize("role, requested", [
    ("chief", "interactive"), ("worker", "chief"), ("neon", "chief"), ("interactive", "worker"),
])
def test_metadata_sync_only_promotes_interactive_to_chief(role, requested):
    initial = join(role)
    assert bus.sync_session_metadata(block_id=BID, role=requested) is None
    updated = bus.sync_session_metadata(block_id=BID, role=requested, window_label="new")
    assert updated == {**initial, "window_label": "new"}


@pytest.fixture
def engine(tmp_path, monkeypatch):
    meta = bridge.BlockMeta(SID, "work", "window:1", "ramon", BID)
    client = FakeRexClient({BID: "working"}, topology_map={BID: meta})
    engine = bridge.BridgeEngine(chief_target="chief", client=client, inbox_path=tmp_path / "inbox.jsonl",
                                 clock=Mock(return_value=100.0))
    monkeypatch.setattr(bus, "_parents", Mock(side_effect=lambda pid: [(1, CHIEF if pid == 42 else PLAIN)]))
    engine.refresh_topology()
    return engine


def status(engine, pid=42):
    engine.handle_ndjson_line(status_ev(SID, BID, "working", app="agy", extra={"owner": {"pid": pid}}))


@pytest.mark.parametrize("existing", [False, True])
def test_status_recognizes_chief_before_worker_transition(engine, monkeypatch, existing):
    if existing:
        original = join()
        engine.escalations[BID] = object()
        engine.pending_worker_steers[BID] = (SID, "pending")
        engine._worker_retry_at[BID] = 101
    monkeypatch.setattr(engine, "_process_transition", Mock())
    status(engine)
    status(engine)
    session = bus.get_active_session_by_block(BID)
    assert session["role"] == "chief" and session["pid"] is None
    if existing:
        assert session["session_id"] == original["session_id"]
        assert session["handle"] == original["handle"]
        assert BID not in engine.escalations
        assert BID not in engine.pending_worker_steers
        assert BID not in engine._worker_retry_at
    assert BID in engine.known_chief_block_ids
    assert engine.chief_block_id is None and engine.chief_state == "unset"
    engine._process_transition.assert_not_called()
    bus._parents.assert_called_once_with(42)


def test_plain_owner_cached_until_pid_changes_or_block_clears(engine):
    status(engine, 41)
    status(engine, 41)
    assert bus.get_active_session_by_block(BID)["role"] == "interactive"
    bus._parents.assert_called_once_with(41)
    engine._clear_block_runtime_state(BID)
    status(engine, 41)
    status(engine, 42)
    assert bus._parents.call_args_list == [call(41), call(41), call(42)]
    assert bus.get_active_session_by_block(BID)["role"] == "chief"


@pytest.mark.parametrize("locality", ["remote", "unknown"])
def test_nonlocal_owner_ignored(engine, locality):
    engine.client.block_locality = Mock(return_value=locality)
    status(engine)
    status(engine)
    assert bus.get_active_session_by_block(BID)["role"] == "interactive"
    bus._parents.assert_not_called()


@pytest.mark.parametrize("tier, expected", [("neon", "neon"), ("", "worker")])
def test_track_takes_precedence_over_owner(engine, tier, expected):
    bus.set_track_meta(BID, tier=tier)
    status(engine)
    assert bus.get_active_session_by_block(BID)["role"] == expected
    bus._parents.assert_not_called()


def test_existing_interactive_with_track_ignored(engine):
    join()
    bus.set_track_meta(BID)
    status(engine)
    assert bus.get_active_session_by_block(BID)["role"] == "interactive"
    bus._parents.assert_not_called()


def test_inferred_chief_respects_existing_sibling(engine):
    bus.join_session(block_id="block:sibling", window_id="window:1", role="chief", use_env=False)
    status(engine)
    status(engine)
    assert bus.get_active_session_by_block(BID) is None
    bus._parents.assert_called_once_with(42)


def test_working_mention_only_delivered_after_promotion(engine, caplog):
    join()
    message = bus.send_message(from_agent="peer", to_agent="@stable", summary="Review this")
    with caplog.at_level("DEBUG", logger=engine.log.name):
        engine._drain_session_mentions(engine.clock())
    assert "state_working" in caplog.text
    assert not engine.client.deliveries and bus.has_pending_mention_wake(message["id"])
    status(engine)
    engine.clock.return_value += engine.prompt_settle_seconds
    engine._drain_session_mentions(engine.clock())
    assert not engine.client.deliveries
    engine.clock.return_value += engine.prompt_settle_seconds
    engine._drain_session_mentions(engine.clock())
    assert len(engine.client.deliveries) == 1
    sid, bid, text = engine.client.deliveries[0]
    assert (sid, bid) == (SID, BID) and "Review this" in text
    assert not bus.has_pending_mention_wake(message["id"])


def test_live_reconcile_syncs_move_and_rename_once(engine, monkeypatch):
    initial = join(window_id="old", window_label="original", rex_session="previous")
    sync = Mock(wraps=bus.sync_session_metadata)
    monkeypatch.setattr(bus, "sync_session_metadata", sync)
    engine._reconcile_sessions()
    sync.assert_not_called()
    engine._reconcile_sessions(live_topology=True)
    engine._reconcile_sessions(live_topology=True)
    sync.assert_called_once()
    assert bus.get_active_session_by_block(BID) == {
        **initial, "window_id": "window:1", "window_label": "ramon", "rex_session": SID,
    }


def test_startup_promotes_local_foreground_chief(engine):
    join()
    engine.client.procs[BID] = {"child": {"pid": 41}, "foreground": {"pid": 42}}
    engine.refresh_topology(seed_states=True)
    assert bus.get_active_session_by_block(BID)["role"] == "chief"
    assert BID in engine.known_chief_block_ids
    bus._parents.assert_called_once_with(42)


@pytest.mark.parametrize("process", [
    {"remote": True, "foreground": {"pid": 42}}, {"foreground": {"pid": True}},
    {"child": {"pid": 42}}, None, OSError("unavailable"),
])
def test_startup_ignores_unusable_foreground(engine, process):
    join()
    engine.client.get_process = Mock(side_effect=[process])
    engine.refresh_topology(seed_states=True)
    assert bus.get_active_session_by_block(BID)["role"] == "interactive"
    bus._parents.assert_not_called()
