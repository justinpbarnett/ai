import pytest

from test_astra_exec import invoke
from test_rex_bus import bus_mod as bus, ping_mod as ping, spawn_mod as spawn


def join(name, **kwargs):
    return bus.join_session(session_id=f"id-{name}", handle=name, block_id=f"block:{name}",
                            use_env=False, **kwargs)


@pytest.mark.parametrize("ref", ["@probe", "id-probe"])
def test_parent_override_and_notify(monkeypatch, tmp_path, ref):
    join("probe")
    join("caller")
    monkeypatch.setenv("REX_BLOCK", "block:caller")
    calls = []

    def create(cmd, **kwargs):
        calls.append(cmd)
        return {"window_id": "window:child", "block_ids": ["block:child"]}

    monkeypatch.setattr(spawn, "_run_json", create)
    args = spawn._build_parser().parse_args([
        "--same-session", "--anchor", "child", "--repo", str(tmp_path), "--parent", ref, "--notify-parent",
    ])
    assert args.notify_chief is True
    result = spawn.spawn_track(args, ["true"])
    assert result["notify_chief"] is True
    for row in (result, bus.get_track_meta("block:child"), bus.get_session(result["bus_session_id"])):
        assert row["parent_session_id"] == "id-probe"
        assert row["parent_handle"] == "probe"
    cmd, = calls
    for assignment in ("REX_PARENT_SESSION_ID=id-probe", "REX_PARENT_HANDLE=probe", "REX_NOTIFY_CHIEF=1"):
        assert cmd[cmd.index(assignment) - 1] == "--env"
        assert f"export {assignment};" in cmd[-1]


@pytest.mark.parametrize("existing_db", [False, True])
def test_missing_parent_fails(monkeypatch, capsys, tmp_path, existing_db):
    if existing_db:
        join("caller")
    monkeypatch.setenv("REX_BLOCK", "block:caller")
    with pytest.raises(ValueError, match="Parent session not found: @missing"):
        spawn._new_bus_session(None, parent_ref=" @missing ")
    assert spawn.main(["--same-session", "--repo", str(tmp_path), "--anchor", "child",
                       "--parent", "@missing", "--", "true"]) == 1
    assert "Parent session not found: @missing" in capsys.readouterr().err
    assert bus.default_db_path().exists() == existing_db


def test_unjoined_track_label(monkeypatch):
    monkeypatch.setenv("REX_BLOCK", "block:caller")
    bus.set_track_meta("block:caller", anchor="Probe Team", run_id="run-probe")
    assert spawn._resolve_caller_session(None) == (None, "probe-team")
    join("probe")
    bus.set_track_meta("block:caller", anchor="ignored", window_label="probe")
    assert spawn._resolve_caller_session(None) == ("id-probe", "probe")


def test_unjoined_window_label(monkeypatch):
    monkeypatch.setenv("REX_BLOCK", "block:caller")

    def inspect(cmd, *, timeout):
        assert cmd[1:] == ["session", "inspect", "--json"] and timeout == 2
        return {"windows": [
            {"label": "other", "layers": [{"blocks": [{"block_id": "block:other"}]}]},
            {"label": "probe", "layers": [{"blocks": [{"block_id": "CALLER"}]}]},
        ]}

    monkeypatch.setattr(spawn, "_run_json", inspect)
    assert spawn._resolve_caller_session(None) == (None, None)
    assert not bus.default_db_path().exists()
    bus.init_db()
    assert spawn._resolve_caller_session(None) == (None, "probe")
    join("probe")
    assert spawn._resolve_caller_session(None) == ("id-probe", "probe")


def test_unjoined_reserved_window_label_is_ignored(monkeypatch):
    bus.init_db()
    monkeypatch.setenv("REX_BLOCK", "block:chief")
    monkeypatch.setattr(
        spawn, "_run_json",
        lambda cmd, *, timeout: {"windows": [
            {"label": "chief", "layers": [{"blocks": [{"block_id": "block:chief"}]}]},
        ]},
    )
    assert spawn._resolve_caller_session(None) == (None, None)


def test_astra_forwards_parent(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    result = invoke("--mode", "rex", "--parent", "@probe", "--notify-parent", "--dry-run", stdin="Fix")
    assert result["command"][-3:] == ["--parent", "@probe", "--notify-chief"]


@pytest.mark.parametrize("caller_id", ["id-child", None])
def test_ping_parent_precedence(monkeypatch, caller_id):
    for name in ("ambient", "tracked", "registered"):
        join(name)
    monkeypatch.setenv("REX_PARENT_SESSION_ID", "id-ambient")
    block = "block:child"

    def target():
        return ping._resolve_target_session("", block, caller_id, bus.default_db_path())["handle"]

    assert target() == "ambient"
    bus.set_track_meta(block, parent_handle="tracked")
    assert target() == "tracked"
    join("child", parent_session_id="id-registered")
    assert target() == "registered"
