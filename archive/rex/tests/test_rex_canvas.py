from __future__ import annotations

import ast
import base64
import json
import re
import sqlite3
import subprocess
import sys
import time
from pathlib import Path
from typing import Any
from unittest.mock import Mock

import pytest

from rex_fixtures import init_git_repo, load_rex_script, snapshot_index

REX_DIR = Path(__file__).resolve().parents[1]
CANVAS_SCRIPT = REX_DIR / "rex-canvas"
VIEWS_SCRIPT = REX_DIR / "rex_canvas_views.py"

views_mod = load_rex_script("rex_canvas_views", VIEWS_SCRIPT)
canvas_mod = load_rex_script("rex_canvas", CANVAS_SCRIPT)
safety = load_rex_script("rex_safety", REX_DIR / "rex_safety.py")


def _assert_spec_validates_cleanly(raw_json: str) -> dict[str, Any]:
    res = canvas_mod.validate_spec_text(raw_json)
    assert res.get("ok") is True, f"Spec validation failed: {res}"
    return json.loads(raw_json)


def _valid_spec(title: str = "Demo Canvas") -> dict[str, Any]:
    return {
        "title": title,
        "badge": "LIVE",
        "initial_form": {"salary": 240000},
        "tabs": [
            {
                "id": "main",
                "label": "Main",
                "body": [
                    {"type": "kpi", "label": "Comp", "calc": "fmt_usd(form.salary)"},
                    {
                        "type": "button",
                        "label": "Notify",
                        "action": {"type": "rex_bus", "to": "chief", "state": "info", "summary": "ok"},
                    },
                ],
            }
        ],
    }


def test_validate_and_update_atomic_preserve_on_error(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    state_dir = tmp_path / "state"
    monkeypatch.setenv("REX_CANVAS_STATE_DIR", str(state_dir))

    spec_file = tmp_path / "good.json"
    spec_file.write_text(json.dumps(_valid_spec("V1")), encoding="utf-8")

    assert canvas_mod.main(["validate", str(spec_file)]) == 0
    assert "VALID: V1" in capsys.readouterr().out

    assert canvas_mod.main(["update", str(spec_file), "--name", "demo", "--json"]) == 0
    out = json.loads(capsys.readouterr().out)
    target = state_dir / "demo.json"
    assert out["spec_path"] == str(target)
    assert json.loads(target.read_text(encoding="utf-8"))["title"] == "V1"

    bad_file = tmp_path / "bad.json"
    bad_file.write_text(
        json.dumps(
            {
                "title": "Evil",
                "body": [{"type": "button", "label": "X", "action": {"type": "shell", "command": "id"}}],
            }
        ),
        encoding="utf-8",
    )
    assert canvas_mod.main(["validate", str(bad_file)]) == 1
    assert "Error:" in capsys.readouterr().err

    assert canvas_mod.main(["update", str(bad_file), "--name", "demo"]) == 1
    capsys.readouterr()
    assert json.loads(target.read_text(encoding="utf-8"))["title"] == "V1"


def test_open_spawns_once_reuses_live_pane_and_supports_float(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    state_dir = tmp_path / "state"
    monkeypatch.setenv("REX_CANVAS_STATE_DIR", str(state_dir))

    spec_file = tmp_path / "spec.json"
    spec_file.write_text(json.dumps(_valid_spec("Fleet")), encoding="utf-8")

    live_canvas = False
    calls: list[list[str]] = []

    def fake_run_json(cmd: list[str], *, timeout: int = 12) -> Any:
        nonlocal live_canvas
        calls.append(cmd)
        sub = cmd[1:3]
        if sub == ["block", "inspect"]:
            return {
                "session_id": "session:s1",
                "block": {"block_id": cmd[3], "window_id": "window:w1"},
            }
        if sub == ["ls", "--json"]:
            return {"sessions": [{"session_id": "session:s1", "label": "work"}]}
        if sub == ["session", "inspect"]:
            blocks: list[dict[str, Any]] = [
                {"block_id": "block:chief", "label": "shell", "placement": "placed"}
            ]
            if live_canvas:
                blocks.append({"block_id": "block:canvas1", "label": "canvas", "placement": "placed"})
            return {
                "session_id": "session:s1",
                "windows": [{"window_id": "window:w1", "label": "chief", "layers": [{"kind": "tiled", "blocks": blocks}]}],
            }
        if sub == ["block", "call"] and cmd[-1] == "process":
            return {"foreground": {"name": "bun"}, "last_exit": None}
        if cmd[1] == "split":
            live_canvas = True
            return {"anchor_id": "block:chief", "block_ids": ["block:canvas1"], "split_ids": ["split:1"]}
        if sub == ["api", "call"] and cmd[5] == "session.float_block":
            return {"layer_id": "layer:float1", "revision": 2}
        raise AssertionError(f"Unexpected rex command: {cmd}")

    monkeypatch.setattr(canvas_mod, "_run_json", fake_run_json)

    rc1 = canvas_mod.main(["open", "--beside", "block:chief", "--ratio", "42", "--spec", str(spec_file)])
    assert rc1 == 0
    out1 = json.loads(capsys.readouterr().out)
    assert out1["action"] == "opened"
    assert out1["block_id"] == "block:canvas1"
    split_calls = [c for c in calls if len(c) > 1 and c[1] == "split"]
    assert len(split_calls) == 1
    sc = split_calls[0]
    assert "--split=right" in sc
    assert "--ratio" in sc and sc[sc.index("--ratio") + 1] == "42"
    assert "--label" in sc and sc[sc.index("--label") + 1] == "canvas"
    assert "--focus=false" in sc
    assert "--shell=none" in sc

    spec_file.write_text(json.dumps(_valid_spec("Fleet Updated")), encoding="utf-8")
    rc2 = canvas_mod.main(["open", "--beside", "block:chief", "--spec", str(spec_file)])
    assert rc2 == 0
    out2 = json.loads(capsys.readouterr().out)
    assert out2["action"] == "reused"
    assert out2["block_id"] == "block:canvas1"
    assert out2["title"] == "Fleet Updated"
    assert len([c for c in calls if len(c) > 1 and c[1] == "split"]) == 1
    assert json.loads((state_dir / "default.json").read_text(encoding="utf-8"))["title"] == "Fleet Updated"

    live_canvas = False
    rc3 = canvas_mod.main(["open", "--beside", "block:chief", "--float", "--spec", str(spec_file)])
    assert rc3 == 0
    out3 = json.loads(capsys.readouterr().out)
    assert out3["floated"] is True
    assert out3["layer_id"] == "layer:float1"


def test_close_canvas_and_no_shell_true(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    closed_cmds: list[list[str]] = []

    def fake_run_json(cmd: list[str], *, timeout: int = 12) -> Any:
        if cmd[1:3] == ["ls", "--json"]:
            return {"sessions": [{"session_id": "session:s1", "label": "work"}]}
        if cmd[1:3] == ["session", "inspect"]:
            return {
                "session_id": "session:s1",
                "windows": [
                    {
                        "window_id": "window:w1",
                        "label": "chief",
                        "layers": [
                            {"kind": "tiled", "blocks": [{"block_id": "block:c1", "label": "canvas"}]}
                        ],
                    }
                ],
            }
        return {"foreground": {"name": "bun"}, "last_exit": None}

    def fake_run_text(cmd: list[str], *, timeout: int = 12) -> str:
        closed_cmds.append(cmd)
        return ""

    monkeypatch.setattr(canvas_mod, "_run_json", fake_run_json)
    monkeypatch.setattr(canvas_mod, "_run_text", fake_run_text)

    assert canvas_mod.main(["close", "--json"]) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["closed"] == ["block:c1"]
    assert closed_cmds == [[canvas_mod._rex_bin(), "block", "close", "-s", "session:s1", "block:c1"]]

    source = CANVAS_SCRIPT.read_text(encoding="utf-8")
    assert "shell=True" not in source
    views_source = VIEWS_SCRIPT.read_text(encoding="utf-8")
    assert "shell=True" not in views_source
    assert "eval(" not in source and "eval(" not in views_source


def test_pr_primitive_from_mocked_github_and_validate(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    gh_meta = {
        "number": 84,
        "title": "skills remove: honor --tool filter",
        "body": "## Summary\nPreserve other tools when --tool is specified.",
        "url": "https://github.com/example/cli/pull/84",
        "headRefName": "fix/tool-filter",
        "baseRefName": "main",
        "state": "OPEN",
        "isDraft": False,
        "author": {"login": "octocat"},
        "additions": 12,
        "deletions": 2,
        "changedFiles": 2,
        "files": [
            {"path": "cmd/remove.go", "additions": 2, "deletions": 2, "changeType": "MODIFIED"},
            {"path": "cmd/remove_test.go", "additions": 10, "deletions": 0, "changeType": "ADDED"},
        ],
        "statusCheckRollup": [
            {"name": "unit-tests", "conclusion": "SUCCESS", "status": "COMPLETED"},
            {"name": "lint", "conclusion": "SUCCESS", "status": "COMPLETED"},
        ],
    }
    gh_diff = (
        "diff --git a/cmd/remove.go b/cmd/remove.go\n"
        "--- a/cmd/remove.go\n"
        "+++ b/cmd/remove.go\n"
        "@@ -10,2 +10,2 @@\n"
        "-runRemove()\n"
        "+runRemoveWithFilter(tool)\n"
        "diff --git a/cmd/remove_test.go b/cmd/remove_test.go\n"
        "--- /dev/null\n"
        "+++ b/cmd/remove_test.go\n"
        "@@ -0,0 +1,2 @@\n"
        "+func TestFilter(t *testing.T) {}\n"
    )

    def fake_run_cmd(cmd: list[str], *, cwd: Path | None = None, timeout: int = 20) -> tuple[int, str, str]:
        if cmd[1:3] == ["pr", "view"]:
            return 0, json.dumps(gh_meta), ""
        if cmd[1:3] == ["pr", "diff"]:
            return 0, gh_diff, ""
        raise AssertionError(f"Unexpected cmd: {cmd}")

    monkeypatch.setattr(views_mod, "_run_cmd", fake_run_cmd)

    assert canvas_mod.main(["pr", "example/cli#84"]) == 0
    spec = _assert_spec_validates_cleanly(capsys.readouterr().out)
    assert [t["label"] for t in spec["tabs"]] == ["PR", "Diff", "Act"]
    assert spec["badge"]["text"] == "OPEN"

    pr_tab = spec["tabs"][0]["body"]
    assert pr_tab[0]["type"] == "row"
    assert [k["label"] for k in pr_tab[0]["children"]] == ["Files", "Additions", "Deletions", "Checks"]
    assert pr_tab[1]["type"] == "card" and pr_tab[1]["title"] == "Summary"
    assert pr_tab[2]["type"] == "table" and pr_tab[2]["id"] == "files"
    assert pr_tab[2]["title"] == "Changed Files (2)"
    assert pr_tab[3]["type"] == "card" and pr_tab[3]["title"] == "CI Checks (2)"
    assert all(n["type"] != "row" for n in pr_tab[1:])

    diff_tab = spec["tabs"][1]["body"]
    assert diff_tab[0]["type"] == "diff_files"
    assert diff_tab[0]["title"] == "Changed Files"
    assert diff_tab[0]["max_rows"] == 14
    assert [f["path"] for f in diff_tab[0]["files"]] == ["cmd/remove.go", "cmd/remove_test.go"]

    act_tab = spec["tabs"][2]["body"]
    assert act_tab[0]["type"] == "card" and act_tab[0]["title"] == "Decision Target"
    assert act_tab[1]["type"] == "card" and act_tab[1]["title"] == "Checks & Focus"
    act_buttons = [n["label"] for n in act_tab[-1]["children"]]
    assert "Approve -> Chief" in act_buttons
    assert "Request Changes -> Chief" in act_buttons
    assert "Open in Browser" in act_buttons

    assert canvas_mod.main(["pr", "https://github.com/example/cli/pull/84"]) == 0
    _assert_spec_validates_cleanly(capsys.readouterr().out)


def test_pr_primitive_from_local_git_repo_and_contrib_workdir(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    repo = tmp_path / "sample-repo"
    repo.mkdir()

    app_py = repo / "app.py"
    app_py.write_text("def greet():\n    return 'hi'\n", encoding="utf-8")
    init_git_repo(repo)

    subprocess.run(["git", "checkout", "-b", "feat/hello"], cwd=repo, check=True, capture_output=True, timeout=30)
    app_py.write_text("def greet(name='world'):\n    return f'hi {name}'\n", encoding="utf-8")
    (repo / "test_app.py").write_text("def test_greet():\n    assert True\n", encoding="utf-8")
    subprocess.run(["git", "add", "."], cwd=repo, check=True, capture_output=True, timeout=30)
    snapshot_index(repo, "feat: add name arg")

    assert canvas_mod.main(["pr", "--dir", str(repo)]) == 0
    local_spec = _assert_spec_validates_cleanly(capsys.readouterr().out)
    assert local_spec["badge"]["text"] == "LOCAL"
    diff_files = local_spec["tabs"][1]["body"][0]["files"]
    assert len(diff_files) == 2

    contrib = tmp_path / "contrib-wd"
    contrib.mkdir()
    (contrib / "draft.md").write_text("# Fix flag handling\n\nPasses tool filter cleanly.\n", encoding="utf-8")
    (contrib / "fix.diff").write_text(
        "diff --git a/pkg/foo.py b/pkg/foo.py\n"
        "--- a/pkg/foo.py\n"
        "+++ b/pkg/foo.py\n"
        "@@ -1,1 +1,2 @@\n"
        "-x = 1\n"
        "+x = 2\n"
        "+y = 3\n",
        encoding="utf-8",
    )
    (contrib / "contrib_receipt.json").write_text(
        json.dumps(
            {
                "repo": "example/tool",
                "candidate_slug": "fix-flag",
                "submission_path": "DIRECT_PR",
                "verified": True,
                "receipt_sha256": "abc123def4567890",
                "checks": {
                    "ci_checks": [{"cmd": "pytest -q", "exit_code": 0, "ok": True}],
                    "ste_lint": {"passed": True},
                    "opsec_hits": [],
                },
            }
        ),
        encoding="utf-8",
    )

    assert canvas_mod.main(["pr", "--contrib", str(contrib)]) == 0
    contrib_spec = _assert_spec_validates_cleanly(capsys.readouterr().out)
    assert contrib_spec["badge"]["text"] == "VERIFIED"
    assert contrib_spec["tabs"][1]["body"][0]["files"][0]["path"] == "pkg/foo.py"


def test_fleet_table_limits_and_untrusted_cells() -> None:
    payload = "{{form.secret}} {{{nested}}}"
    pane = dict.fromkeys(("window", "state", "app", "block_id", "host", "session", "msg"), payload)
    message = dict.fromkeys(("id", "from_agent", "state", "summary", "ts", "needs_decision"), payload)
    data = {
        "panes": [pane] * 2000 + [{"state": "blocked"}, {"state": "working"}],
        "inbox": [message] * 2001,
        "sessions": [{"role": "worker"}] * 2000 + [{"role": "chief"}],
        "chat": [{"id": i} for i in range(2001)],
    }
    spec = _assert_spec_validates_cleanly(json.dumps(views_mod.build_fleet_spec(data)))
    assert [tab["badge"] for tab in spec["tabs"]] == ["2002", "2001", "2001", "2001"]
    assert [kpi["value"] for kpi in spec["tabs"][0]["body"][0]["children"]] == [2002, 1, 1, 2001]
    tables = {
        block["id"]: block["rows"]
        for tab in spec["tabs"] for block in tab["body"] if block["type"] == "table"
    }
    assert {key: len(rows) for key, rows in tables.items()} == {
        "panes": 2000, "inbox": 2000, "roster": 2000, "chat": 2000,
    }
    assert tables["panes"][0]["state"] == "blocked"
    assert tables["roster"][0]["role"] == "chief"
    assert tables["chat"][-1]["id"] == "1999"
    for row in (tables["panes"][-1], tables["inbox"][0]):
        for value in row.values():
            assert "{ {form.secret} }" in value
            assert "{{" not in value and "}}" not in value


def test_fleet_stdout_byte_limit(monkeypatch: pytest.MonkeyPatch) -> None:
    # The extra character takes valid JSON over the UTF-8 limit while len(str) still fits.
    limit = 4 * 1024 * 1024
    raw = '[{"msg":"é"}]'
    at_limit = raw + " " * (limit - len(raw.encode("utf-8")))

    def fake_run(cmd: list[str], *, timeout: int) -> tuple[int, str, str]:
        return 0, {"--status": at_limit, "inbox": at_limit + " "}.get(cmd[1], "[{}]"), ""

    monkeypatch.setattr(views_mod, "_run_cmd", fake_run)
    data = views_mod.load_fleet_data(REX_DIR)
    assert data["panes"] == [{"msg": "é"}]
    assert data["inbox"] == []
    assert "rex-bus inbox" in data["warning"] and str(limit) in data["warning"]
    assert data["sessions"] == data["chat"] == [{}]


def test_fleet_roster_and_chat_rows() -> None:
    payload = "{{form.secret}}\x1b]7501;injected\x07"
    data = {
        "sessions": [
            {"role": "worker", "handle": "zulu"},
            {
                "role": "worker", "handle": "alpha" + payload, "harness": "codex",
                "window_label": "dev", "session_id": "s1", "block_id": "b1",
                "aliases": ["api", "db" + payload], "pending_wakes": 1, "unread_mentions": 3,
            },
            {"role": "chief", "handle": "lead"},
        ],
        "chat": [
            {"id": 9, "summary": "Ready" + payload, "mentions": [{"token": "@lead"}], "channel": "room"},
            {"id": 2, "summary": "Done"},
        ],
    }
    spec = _assert_spec_validates_cleanly(json.dumps(views_mod.build_fleet_spec(data)))
    assert spec["subtitle"].endswith("3 sessions · 2 chat")
    roster, chat = spec["tabs"][2:]
    for tab, name, badge in [(roster, "roster", "3"), (chat, "chat", "2")]:
        table, card, controls = tab["body"]
        assert tab["id"] == table["id"] == name
        assert tab["badge"] == badge
        assert card["type"] == "card"
        assert controls["children"][0]["action"] == {"type": "reload"}
        for row in table["rows"]:
            for value in row.values():
                assert all(bad not in str(value) for bad in ("{{", "}}", "\x1b", "injected"))
    sessions = roster["body"][0]["rows"]
    assert [s["handle"] for s in sessions] == ["lead", "alpha{ {form.secret} }", "zulu"]
    assert sessions[1]["aliases"] == "api, db{ {form.secret} }"
    assert sessions[1]["pending"] == "1"
    assert sessions[1]["unread"] == "3"
    assert sessions[1]["session_id"] == "s1"
    assert chat["body"][0]["max_rows"] == 20
    messages = chat["body"][0]["rows"]
    assert [m["id"] for m in messages] == ["9", "2"]
    assert messages[0]["mentions"] == "@lead"
    assert messages[0]["summary"] == "Ready{ {form.secret} }"


def test_fleet_legacy_inputs() -> None:
    spec = views_mod.build_fleet_spec({"panes": [], "inbox": []})
    _assert_spec_validates_cleanly(json.dumps(spec))
    for tab, empty in zip(spec["tabs"][2:], ["No active sessions", "No chat messages"], strict=True):
        assert tab["badge"] == "0"
        assert tab["body"][0]["rows"] == []
        assert tab["body"][1]["children"][0]["content"] == empty


@pytest.mark.parametrize("command, key", [("who", "sessions"), ("tail", "chat")])
@pytest.mark.parametrize("failure", [(1, "", "bus unavailable"), (0, "broken", "")])
def test_fleet_bus_failure(monkeypatch: pytest.MonkeyPatch, command: str, key: str, failure: tuple[int, str, str]) -> None:
    def fake_run(cmd: list[str], *, timeout: int) -> tuple[int, str, str]:
        if cmd[1] == "--status":
            assert cmd[2:] == ["--json", "--host=dev"]
        else:
            assert "--host=dev" not in cmd
        return failure if cmd[1] == command else (0, "[{}]", "")

    monkeypatch.setattr(views_mod, "_run_cmd", fake_run)
    data = views_mod.load_fleet_data(REX_DIR, host="dev")
    assert data["warning"].startswith(failure[2] or f"Invalid JSON from rex-bus {command}")
    for field in ("panes", "inbox", "sessions", "chat"):
        assert data[field] == ([] if field == key else [{}])
    _assert_spec_validates_cleanly(json.dumps(views_mod.build_fleet_spec(data)))


def test_approve_fleet_decide_audit_primitives_and_open_update(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    state_dir = tmp_path / "state"
    monkeypatch.setenv("REX_CANVAS_STATE_DIR", str(state_dir))

    approve_in = tmp_path / "approve.json"
    approve_in.write_text(
        json.dumps(
            {
                "title": "Staging Sign-offs",
                "items": [
                    {"id": "deploy-1", "title": "Promote API v2", "risk": "high", "preview": "Image digest sha256:aaa", "approved": True},
                    {"id": "cleanup-2", "title": "Prune old branches", "risk": "low", "preview": "Delete 3 merged refs", "approved": False},
                ],
            }
        ),
        encoding="utf-8",
    )
    assert canvas_mod.main(["approve", "--input", str(approve_in)]) == 0
    approve_spec = _assert_spec_validates_cleanly(capsys.readouterr().out)
    assert approve_spec["badge"]["text"] == "APPROVE"
    approve_body = approve_spec["tabs"][0]["body"]
    assert approve_body[1]["type"] == "table"
    assert len(approve_body[1]["rows"]) == 2
    assert approve_body[2]["type"] == "card" and approve_body[2]["title"] == "Selected Preview"
    assert approve_body[3]["type"] == "card" and approve_body[3]["title"] == "Approve / Skip Toggles"
    assert all(
        n["type"] != "row" or all(c["type"] in {"kpi", "button"} for c in n["children"])
        for n in approve_body
    )

    assert canvas_mod.main(["approve", "--input", str(approve_in), "--update", "--name", "batch"]) == 0
    upd = json.loads(capsys.readouterr().out)
    assert upd["action"] == "updated"
    assert (state_dir / "batch.json").is_file()

    fleet_cmds: list[list[str]] = []

    def fake_fleet_run(cmd: list[str], *, cwd: Path | None = None, timeout: int = 20) -> tuple[int, str, str]:
        fleet_cmds.append(cmd)
        if "--status" in cmd:
            return (
                0,
                json.dumps(
                    [
                        {
                            "host": "local",
                            "session": "work",
                            "window": "api-fix",
                            "block_id": "block:b1",
                            "state": "blocked",
                            "app": "claude",
                            "msg": "Need approval",
                        },
                        {
                            "host": "local",
                            "session": "work",
                            "window": "tests",
                            "block_id": "block:b2",
                            "state": "working",
                            "app": "pytest",
                            "msg": "Running suite",
                        },
                    ]
                ),
                "",
            )
        if "inbox" in cmd:
            assert "--mark-read" not in cmd
            return (
                0,
                json.dumps(
                    [
                        {
                            "id": 42,
                            "from_agent": "api-fix",
                            "state": "blocked",
                            "summary": "Wait on schema check",
                            "ts": "2026-12-10T20:00:00Z",
                            "needs_decision": "Allow migration?",
                        }
                    ]
                ),
                "",
            )
        if cmd[1:] == ["who", "--json"]:
            return 0, json.dumps([{"handle": "api-fix", "role": "worker"}]), ""
        if cmd[1:] == ["tail", "--limit", "20", "--json"]:
            return 0, json.dumps([{"id": 43, "summary": "Tests passed"}]), ""
        raise AssertionError(f"Unexpected fleet cmd: {cmd}")

    monkeypatch.setattr(views_mod, "_run_cmd", fake_fleet_run)
    assert canvas_mod.main(["fleet"]) == 0
    fleet_spec = _assert_spec_validates_cleanly(capsys.readouterr().out)
    assert fleet_spec["badge"]["text"] == "1 ALERT"
    assert [t["label"] for t in fleet_spec["tabs"]] == ["Panes", "Inbox", "Roster", "Chat"]
    assert fleet_spec["tabs"][0]["body"][1]["type"] == "table"
    assert fleet_spec["tabs"][0]["body"][2]["type"] == "card"
    assert all(
        n["type"] != "row" or all(c["type"] in {"kpi", "button"} for c in n["children"])
        for n in fleet_spec["tabs"][0]["body"]
    )
    assert len(fleet_cmds) == 4
    assert fleet_spec["tabs"][2]["body"][0]["rows"][0]["handle"] == "api-fix"
    assert fleet_spec["tabs"][3]["body"][0]["rows"][0]["summary"] == "Tests passed"

    decide_in = tmp_path / "decide.json"
    decide_in.write_text(
        json.dumps(
            {
                "title": "Queue Rollout",
                "question": "Pick worker concurrency strategy",
                "options": [
                    {"id": "bounded", "label": "Bounded 4-Slot", "score": 92, "cost": 100, "risk": "low", "recommended": True, "pros": "Zero OOM"},
                    {"id": "burst", "label": "Burst 8-Slot", "score": 78, "cost": 250, "risk": "high", "cons": "VRAM pressure"},
                ],
                "inputs": [
                    {"name": "buffer_pct", "label": "Buffer %", "type": "input", "value": 20},
                    {"name": "confirm_ready", "label": "Ready", "type": "toggle", "default_value": True},
                ],
            }
        ),
        encoding="utf-8",
    )
    assert canvas_mod.main(["decide", "--input", str(decide_in)]) == 0
    decide_spec = _assert_spec_validates_cleanly(capsys.readouterr().out)
    assert decide_spec["badge"]["text"] == "DECIDE"
    assert any(n.get("type") == "kpi" and "calc" in n for n in decide_spec["body"][1]["children"])
    assert decide_spec["body"][2]["type"] == "column"
    assert decide_spec["body"][3]["type"] == "table"
    assert decide_spec["body"][4]["type"] == "card" and decide_spec["body"][4]["title"] == "Parameters"
    assert all(
        n["type"] != "row" or all(c["type"] in {"kpi", "button"} for c in n["children"])
        for n in decide_spec["body"]
    )

    audit_in = tmp_path / "audit.json"
    audit_in.write_text(
        json.dumps(
            {
                "target": "example/api",
                "findings": [
                    {"id": "F-LOW", "severity": "low", "title": "Verbose error", "file": "err.py", "line": 12, "proof": "GET /err -> 500"},
                    {"id": "F-CRIT", "severity": "critical", "title": "Auth bypass on token", "file": "auth.py", "line": 44, "cwe": "CWE-287", "proof": "curl -H 'X-Role: admin' /admin -> 200"},
                    {"id": "F-HIGH", "severity": "high", "title": "SSRF via webhook", "file": "hook.py", "line": 89, "cwe": "CWE-918", "proof": "POST /hook url=http://127.0.0.1"},
                ],
            }
        ),
        encoding="utf-8",
    )
    assert canvas_mod.main(["audit", "--input", str(audit_in)]) == 0
    audit_spec = _assert_spec_validates_cleanly(capsys.readouterr().out)
    assert audit_spec["badge"]["text"] == "AUDIT"
    findings_table = audit_spec["tabs"][0]["body"][1]
    assert findings_table["type"] == "table"
    assert [r["id"] for r in findings_table["rows"]] == ["F-CRIT", "F-HIGH", "F-LOW"]
    assert findings_table["rows"][0]["loc"] == "auth.py:44"
    assert audit_spec["tabs"][0]["body"][2]["type"] == "card"
    assert all(
        n["type"] != "row" or all(c["type"] in {"kpi", "button"} for c in n["children"])
        for n in audit_spec["tabs"][0]["body"]
    )
    audit_btns = [b["label"] for b in audit_spec["tabs"][0]["body"][-1]["children"]]
    assert audit_btns == ["Submit Private -> Chief", "Fix Locally -> Chief", "Mark FP -> Chief"]

    monkeypatch.setattr(
        canvas_mod,
        "_find_blocks_by_label",
        lambda label, session_id=None: [
            {"session_id": "s1", "window_id": "w1", "block_id": "block:c9", "label": label, "alive": True}
        ],
    )
    assert canvas_mod.main(["audit", "--input", str(audit_in), "--open", "--name", "audit"]) == 0
    open_out = json.loads(capsys.readouterr().out)
    assert open_out["action"] == "reused"
    assert open_out["block_id"] == "block:c9"

    assert canvas_mod.main(["decide", "--input", str(decide_in), "--theme", "slate"]) == 0
    slate_spec = _assert_spec_validates_cleanly(capsys.readouterr().out)
    assert slate_spec["theme"] == "slate"

    assert canvas_mod.main(["decide", "--input", str(decide_in), "--theme", "pattern26"]) == 0
    p26_spec = _assert_spec_validates_cleanly(capsys.readouterr().out)
    assert p26_spec["theme"] == "pattern26"

    with pytest.raises(ValueError, match="Unsupported theme"):
        views_mod.apply_theme({"title": "X"}, "neon")


def _scan_python_ast_violations(source: str, *, is_cli: bool) -> list[str]:
    tree = ast.parse(source)
    parent_func: dict[int, str] = {}
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            for child in ast.walk(node):
                parent_func[id(child)] = node.name

    violations: list[str] = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        fn_name = parent_func.get(id(node), "<module>")
        for kw in node.keywords:
            if kw.arg == "shell" and isinstance(kw.value, ast.Constant) and kw.value.value is True:
                violations.append(f"{fn_name}: shell=True disallowed")

        if isinstance(node.func, ast.Name) and node.func.id in {"eval", "exec"}:
            violations.append(f"{fn_name}: {node.func.id}() disallowed")
        if isinstance(node.func, ast.Attribute):
            mod = node.func.value.id if isinstance(node.func.value, ast.Name) else ""
            attr = node.func.attr
            if (mod, attr) in {("os", "system"), ("os", "popen"), ("pickle", "loads"), ("yaml", "load")}:
                violations.append(f"{fn_name}: {mod}.{attr}() disallowed")
            if mod == "json" and attr == "loads" and fn_name != "parse_strict_json":
                violations.append(f"{fn_name}: bare json.loads() outside parse_strict_json")
            if is_cli and attr == "write_text" and fn_name != "atomic_write_text":
                violations.append(f"{fn_name}: non-atomic write_text() disallowed")
    return violations


def test_terminal_escape_time_and_line_separators() -> None:
    raw = "\x1b[" + "#" * 50_000 + "!"
    start = time.perf_counter()
    cleaned = views_mod.strip_terminal_escapes(raw, single_line=True)
    assert time.perf_counter() - start < 0.05
    assert "\x1b" not in cleaned
    assert safety.strip_terminal_escapes("a\u2028b\u2029c", single_line=True) == "a b c"
    assert safety.strip_terminal_escapes("a\u2028b\u2029c") == "a\nb\nc"
    assert safety.sanitize_pty_line("\x1b[31m red\x1b[0m \t text", max_len=5) == "red t"
    assert base64.b64decode(safety.b64_utf8_clamped("a\0\té中", 6)).decode() == "a é"


def test_canvas_forbidden_identifier_keys() -> None:
    assert views_mod.FORBIDDEN_IDENT_KEYS is safety.FORBIDDEN_IDENT_KEYS
    assert {"__defineGetter__", "__defineSetter__", "__lookupGetter__", "__lookupSetter__"} <= safety.FORBIDDEN_IDENT_KEYS


def test_pid_validation(monkeypatch: pytest.MonkeyPatch) -> None:
    kill = Mock(side_effect=PermissionError)
    monkeypatch.setattr(safety.os, "kill", kill)
    for pid in (0, -1, True, "12", None):
        assert safety.is_pid_alive(pid) is False
    kill.assert_not_called()
    assert safety.is_pid_alive(123) is False
    kill.assert_called_once_with(123, 0)
    kill.side_effect = None
    assert safety.is_pid_alive(123) is True


def test_safe_json_loads() -> None:
    fallback = object()
    for raw in ("{", b"\xff", None, "NaN", "Infinity", "[-Infinity]"):
        assert safety.safe_json_loads(raw, default=fallback) is fallback
    assert safety.safe_json_loads("[]", expected_type=dict, default=fallback) is fallback
    assert safety.safe_json_loads("true", expected_type=int, default=fallback) is fallback
    assert safety.safe_json_loads(b"42", expected_type=int) == 42
    assert safety.safe_json_loads("{}", expected_type=(dict, list)) == {}


def test_safe_tokens_refs_and_fences() -> None:
    for bad in ("", "-flag", "a b", "a\0b", "a\x1b[0m", "a\n", "\u202eb"):
        with pytest.raises(ValueError):
            safety.validate_cli_token(bad, "--id", pattern=re.compile(".*", re.DOTALL))
    assert safety.validate_cli_token("host:1", "--id") == "host:1"
    for bad in ("-flag", "a:b", "a..b", "a\x01", "a b", "a.", "a/", "a@{b", "a\\b"):
        with pytest.raises(ValueError):
            safety.validate_git_ref(bad, "--base")
    assert safety.validate_git_ref("feature/v1.2", "--base") == "feature/v1.2"
    lines = ["body", "`" * 6]
    assert safety.safe_fence_block(lines) == ("`" * 7, lines)
    assert safety.safe_fence_block([]) == ("`" * 4, [])


def test_canvas_symlinked_cli(tmp_path: Path) -> None:
    link = tmp_path / "rex-canvas"
    link.symlink_to(CANVAS_SCRIPT)
    result = subprocess.run(
        [link, "update", "-", "--name", "demo", "--json"],
        cwd=tmp_path,
        input=json.dumps(_valid_spec()),
        text=True,
        capture_output=True,
        check=True,
    )
    dest = Path(json.loads(result.stdout)["spec_path"])
    assert json.loads(dest.read_text()) == _valid_spec()


def test_atomic_write_ancestors_and_cleanup(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    dest = tmp_path / "state" / "demo.json"
    safety.atomic_write_text(dest, "old")
    assert dest.stat().st_mode & 0o777 == 0o600
    assert dest.parent.stat().st_mode & 0o777 == 0o700
    alias = tmp_path / "alias"
    alias.symlink_to(tmp_path, target_is_directory=True)
    with pytest.raises(ValueError, match="symlink"):
        canvas_mod.atomic_write_text(alias / "state" / dest.name, "new")
    with pytest.raises(ValueError, match="byte limit"):
        safety.atomic_write_text(dest, "é", max_bytes=1)
    monkeypatch.setattr(safety.os, "replace", Mock(side_effect=OSError("replace failed")))
    with pytest.raises(OSError, match="replace failed"):
        safety.atomic_write_text(dest, "new")
    assert dest.read_text() == "old"
    assert list(dest.parent.iterdir()) == [dest]


def test_python_ast_security_and_boundary_guards() -> None:
    assert _scan_python_ast_violations(CANVAS_SCRIPT.read_text(encoding="utf-8"), is_cli=True) == []
    assert _scan_python_ast_violations(VIEWS_SCRIPT.read_text(encoding="utf-8"), is_cli=False) == []

    assert _scan_python_ast_violations("subprocess.run('id', shell=True)", is_cli=False)
    assert _scan_python_ast_violations("eval('1+1')", is_cli=False)
    assert _scan_python_ast_violations("def f(s): return json.loads(s)", is_cli=False)
    assert _scan_python_ast_violations("def f(p): p.write_text('x')", is_cli=True)


def test_fuzz_path_traversal_symlinks_and_flag_injection(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    state_dir = tmp_path / "state"
    state_dir.mkdir()
    monkeypatch.setenv("REX_CANVAS_STATE_DIR", str(state_dir))

    for bad_name in ("../../evil", "../x", "..", ".", "-flag", "a/b", "a\\b", "bad\x00x", "n" * 80):
        with pytest.raises(ValueError):
            canvas_mod.default_spec_path(bad_name)
        assert canvas_mod.main(["open", f"--name={bad_name}"]) == 1
        capsys.readouterr()

    outside = tmp_path / "outside.json"
    outside.write_text(json.dumps(_valid_spec("Outside")), encoding="utf-8")
    (state_dir / "sym.json").symlink_to(outside)
    with pytest.raises(ValueError, match="symlink"):
        canvas_mod.default_spec_path("sym")

    sym_dir = tmp_path / "sym_state"
    sym_dir.symlink_to(tmp_path)
    monkeypatch.setenv("REX_CANVAS_STATE_DIR", str(sym_dir))
    with pytest.raises(ValueError, match="symlink"):
        canvas_mod.default_spec_path("clean")
    monkeypatch.setenv("REX_CANVAS_STATE_DIR", str(state_dir))

    spec_file = tmp_path / "ok.json"
    spec_file.write_text(json.dumps(_valid_spec("FlagTest")), encoding="utf-8")
    assert canvas_mod.main(["open", "--label=-flag", "--spec", str(spec_file)]) == 1
    assert canvas_mod.main(["open", "--beside=-foo", "--spec", str(spec_file)]) == 1
    assert canvas_mod.main(["close", "--label=-flag"]) == 1
    assert canvas_mod.main(["close", "--session=-foo"]) == 1
    assert canvas_mod.main(["fleet", "--host=-foo"]) == 1
    with pytest.raises(SystemExit):
        canvas_mod.main(["open", "--label", "-flag", "--spec", str(spec_file)])
    capsys.readouterr()

    with pytest.raises(ValueError):
        views_mod.load_pr_from_local_git(tmp_path, base="--output=/tmp/pwn")

    for bad_ref in ("../../#1", "-evil/repo#1", "owner/..#1", "owner/repo#0", "https://github.com/../../pull/1"):
        with pytest.raises(ValueError):
            views_mod.load_pr_data(bad_ref)

    for bad_url in (
        "https:///evil",
        "https://",
        "https://user:pass@github.com/a/b",
        "javascript:alert(1)",
        "-https://example.com",
        "https://example.com/\x1b]52;c;x\x07",
        "https://example.com/\u202eevil",
    ):
        assert views_mod._sanitize_http_url(bad_url) is None


def test_fuzz_untrusted_pr_escapes_templates_and_non_utf8(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    gh_meta = {
        "number": 99,
        "title": "Fix\x1b]52;c;ZXZpbA==\x07\r\n{{form.review_note}}\u202e",
        "body": "Uses `${{ github.sha }}` and\x1b]7501;state=done\x07\n\x1b]52;c;abc\nNext line\x9b2J",
        "url": "https://github.com/example/cli/pull/99",
        "headRefName": "feat/\x1b[31mred\x00branch",
        "baseRefName": "main",
        "state": "OPEN",
        "isDraft": False,
        "author": {"login": "mallory\x1b]52;c;x\x07"},
        "additions": 2,
        "deletions": 1,
        "changedFiles": 1,
        "files": [{"path": "q\x1b]52;c;x\x07.sql", "additions": 1, "deletions": 1, "changeType": "MODIFIED"}],
        "statusCheckRollup": [{"name": "ci\x9b2J", "conclusion": "SUCCESS", "status": "COMPLETED"}],
    }
    gh_diff = (
        "diff --git a/q.sql b/q.sql\n"
        "--- a/q.sql\n"
        "+++ b/q.sql\n"
        "@@ -1,2 +1,2 @@\n"
        "--- removed sql comment\n"
        "+\x1b]7501;pwn\x07SELECT 1;\n"
    )

    def fake_run_cmd(cmd: list[str], *, cwd: Path | None = None, timeout: int = 20) -> tuple[int, str, str]:
        assert "--repo=example/cli" in cmd
        if cmd[1:3] == ["pr", "view"]:
            return 0, json.dumps(gh_meta), ""
        if cmd[1:3] == ["pr", "diff"]:
            return 0, gh_diff, ""
        raise AssertionError(f"Unexpected cmd: {cmd}")

    monkeypatch.setattr(views_mod, "_run_cmd", fake_run_cmd)
    assert canvas_mod.main(["pr", "example/cli#99"]) == 0
    raw_out = capsys.readouterr().out
    spec = _assert_spec_validates_cleanly(raw_out)

    assert not re.search(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f-\x9f\u202e\u2066-\u2069]", json.dumps(spec))
    assert "ZXZpbA==" not in raw_out
    assert "7501" not in raw_out
    summary_md = spec["tabs"][0]["body"][1]["children"][1]
    assert summary_md["interpolate"] is False
    assert "${{ github.sha }}" in summary_md["content"]
    approve_body = spec["tabs"][2]["body"][-1]["children"][0]["action"]["body"]
    assert "{ {form.review_note} }" in approve_body

    parsed_sql = views_mod.parse_unified_diff_files(gh_diff)
    assert len(parsed_sql) == 1
    assert parsed_sql[0]["path"] == "q.sql"
    assert parsed_sql[0]["removed"] == 1

    monkeypatch.undo()
    repo = tmp_path / "bin-repo"
    repo.mkdir()
    (repo / "latin.txt").write_bytes(b"hello\n")
    init_git_repo(repo)
    (repo / "latin.txt").write_bytes(b"hello \xff\xfe\xfd world\n")
    data = views_mod.load_pr_from_local_git(repo)
    assert len(data["files"]) == 1


def test_fuzz_oversized_nan_and_malformed_inputs(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    big_file = tmp_path / "huge.json"
    big_file.write_text('{"title":"Big","body":[{"type":"text","content":"' + ("a" * (4 * 1024 * 1024 + 32)) + '"}]}')
    assert canvas_mod.main(["validate", str(big_file)]) == 1
    capsys.readouterr()

    bad_utf8 = tmp_path / "bad_utf8.json"
    bad_utf8.write_bytes(b"\x7b\xff\xfe\x7d")
    assert canvas_mod.main(["validate", str(bad_utf8)]) == 1
    with pytest.raises(ValueError):
        views_mod.load_json_input_arg(str(bad_utf8), True, lambda: "")
    capsys.readouterr()

    nan_file = tmp_path / "nan.json"
    nan_file.write_text('{"options":[{"label":"A","score":NaN}]}', encoding="utf-8")
    with pytest.raises(ValueError, match="NaN"):
        views_mod.load_json_input_arg(str(nan_file), True, lambda: "")

    decide_spec = views_mod.build_decide_spec(
        {
            "options": [{"label": "A\x1b]52;c;x\x07", "score": float("nan"), "cost": True}],
            "inputs": [{"name": "mode", "type": "select", "options": "not-a-list"}],
        }
    )
    _assert_spec_validates_cleanly(json.dumps(decide_spec, allow_nan=False))

    with pytest.raises(ValueError):
        views_mod.build_audit_spec({"to": "-evil", "findings": [{"title": "X"}]})
    with pytest.raises(ValueError):
        views_mod.build_approve_spec({"to": "--flag", "items": [{"title": "X"}]})

    audit_spec = views_mod.build_audit_spec(
        {"findings": [{"id": "F\x1b]52;c;x\x07", "severity": "high", "title": "Bug\x9b2J", "proof": "PoC\u202e"}]}
    )
    audit_json = json.dumps(audit_spec, allow_nan=False)
    assert "\\u001b" not in audit_json
    assert "\\u202e" not in audit_json
    _assert_spec_validates_cleanly(audit_json)

    bad_contrib = tmp_path / "bad-contrib"
    bad_contrib.mkdir()
    (bad_contrib / "contrib_receipt.json").write_text("[1, 2, 3]", encoding="utf-8")
    with pytest.raises(ValueError, match="JSON object"):
        views_mod.load_pr_from_contrib(bad_contrib)


def test_open_watch_no_bus_comments_out_and_view_metadata(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    state_dir = tmp_path / "state"
    state_dir.mkdir()
    monkeypatch.setenv("REX_CANVAS_STATE_DIR", str(state_dir))

    spec_file = tmp_path / "spec.json"
    spec_file.write_text(json.dumps(_valid_spec("WatchTest")), encoding="utf-8")
    comments_out = tmp_path / "comments.json"

    split_cmds: list[list[str]] = []

    def fake_run_json(cmd: list[str], *, timeout: int = 12) -> Any:
        if cmd[1:3] == ["block", "inspect"]:
            return {"session_id": "s1", "block": {"block_id": cmd[3], "window_id": "w1"}}
        if cmd[1:3] == ["ls", "--json"]:
            return {"sessions": [{"session_id": "s1", "label": "work"}]}
        if cmd[1:3] == ["session", "inspect"]:
            return {
                "session_id": "s1",
                "windows": [
                    {
                        "window_id": "w1",
                        "label": "chief",
                        "layers": [{"kind": "tiled", "blocks": [{"block_id": "block:chief", "label": "shell"}]}],
                    }
                ],
            }
        if cmd[1] == "split":
            split_cmds.append(cmd)
            return {"block_ids": ["block:canvas2"], "window_id": "w1"}
        raise AssertionError(f"Unexpected cmd: {cmd}")

    monkeypatch.setattr(canvas_mod, "_run_json", fake_run_json)
    rc = canvas_mod.main(
        [
            "open",
            "--beside",
            "block:chief",
            "--spec",
            str(spec_file),
            "--name",
            "review-1",
            "--no-watch",
            "--no-bus",
            "--comments-out",
            str(comments_out),
        ]
    )
    assert rc == 0
    out = json.loads(capsys.readouterr().out)
    assert out["watch"] is False
    assert out["no_bus"] is True
    assert out["comments_out"] == str(comments_out.resolve())
    assert len(split_cmds) == 1
    sc = split_cmds[0]
    assert "--canvas-id" in sc and sc[sc.index("--canvas-id") + 1] == "review-1"
    assert "--no-watch" in sc
    assert "--no-bus" in sc
    assert "--comments-out" in sc and sc[sc.index("--comments-out") + 1] == str(comments_out.resolve())

    real_out = tmp_path / "real_comments.json"
    real_out.write_text("{}", encoding="utf-8")
    sym_out = tmp_path / "sym_comments.json"
    sym_out.symlink_to(real_out)
    assert canvas_mod.main(["open", "--spec", str(spec_file), "--comments-out", str(sym_out)]) == 1
    assert "symlink" in capsys.readouterr().err.lower()

    pr_spec = views_mod.build_pr_spec({"ref": "owner/repo#7", "title": "Fix", "files": []})
    assert pr_spec["view"] == "pr" and pr_spec["canvas_id"]
    audit_spec = views_mod.build_audit_spec({"target": "api", "findings": [{"title": "XSS", "severity": "high"}]})
    assert audit_spec["view"] == "audit" and audit_spec["canvas_id"] == "api"
    decide_spec = views_mod.build_decide_spec({"title": "Rollout", "options": ["opt-a"]})
    assert decide_spec["view"] == "decide" and decide_spec["canvas_id"] == "Rollout"


TASKS_FIXTURE = REX_DIR / "canvas/tests/tasks-board.json"


def test_tasks_table_limits() -> None:
    rows = [{"id": i, "count": 1} for i in range(1, 2002)]
    data = {key: rows for key in ("my_hands", "approve_review", "blocked", "projects")}
    data["blocked"] = [*rows[:2000], {"id": None}]
    data["gate"] = {"connectors": rows, "promoted_today": rows, "noise_categories": rows}
    spec = views_mod.build_tasks_spec(data)
    tables = [table for tab in spec["tabs"] for table in tab["body"]]
    assert len(tables) == 7
    assert all(len(table["rows"]) == 2000 for table in tables)
    assert tables[2]["title"] == "BLOCKED (2001)"
    assert tables[5]["title"] == "PROMOTED TODAY (2001)"
    assert "NOISE (2001)" in tables[6]["title"]


def test_tasks_board_spec_and_ascii_contract() -> None:
    data = json.loads(TASKS_FIXTURE.read_text())
    review = data["approve_review"][0]
    review["reply_draft"] = "Draft " + chr(0x2014) + " ready\x1b]52;c;evil\x07"
    review["title"] += "\x1b[2J"
    review["command"] = "never copy this field"
    spec = views_mod.build_tasks_spec(data)
    raw = json.dumps(spec, ensure_ascii=False)
    _assert_spec_validates_cleanly(raw)
    assert chr(0x2014) not in raw
    assert "evil" not in raw and "\\u001b" not in raw and "never copy" not in raw
    assert spec["title"] == "REX-CANVAS // TASKS"
    assert spec["theme"] == "slate" and spec["initial_form"]["wins_today"] == 2
    board, projects, gate = spec["tabs"]
    assert [t["title"] for t in board["body"]] == ["MY HANDS (4/5) [■■■■_]", "APPROVE (4)", "BLOCKED (1)"]
    assert board["body"][0]["rows"][1]["urgent"] is True
    project_id = data["my_hands"][3]["project_id"]
    expected_project = next(p["name"] for p in data["projects"] if p["id"] == project_id)
    assert board["body"][0]["rows"][3]["project"] == expected_project
    inspect = board["body"][1]["rows"][0]
    assert inspect["source"] == review["source_url"] and inspect["claimed_by"] == "worker-pro"
    assert inspect["receipt"] == "[PASS] go test -race ./internal/command/deploy\n[PASS] ste-lint 0 offenders"
    assert inspect["diff_snippet"] == review["diff_snippet"]
    assert inspect["reply_draft"] == "Draft - ready"
    assert board["body"][2]["rows"][0]["blocked_host"] == "LOCAL"
    assert projects["label"] == "Projects" and gate["label"] == "Gate"
    project = projects["body"][0]["rows"][0]
    assert project["progress"] == "[■■■■■■____] 62%" and project["counts"] == "1 Hands | 0 Approve | 1 Agent"
    assert gate["body"][0]["rows"][0]["status"] == "LIVE"
    assert gate["body"][1]["rows"][0]["route"] == "HEY -> MY HANDS"
    assert gate["body"][2]["title"] == "AUTO-FILTERED NOISE (43) | TTL 14d"
    for path in (
        TASKS_FIXTURE,
        VIEWS_SCRIPT,
        CANVAS_SCRIPT,
        Path(__file__),
        *REX_DIR.glob("canvas/src/*.ts*"),
        *REX_DIR.glob("canvas/tests/tasks*.ts*"),
    ):
        assert chr(0x2014) not in path.read_text(), path


@pytest.mark.parametrize(
    ("scope", "hands", "reviews", "projects"),
    [
        ("all", 4, 4, 2),
        ("work", 1, 1, 1),
        ("personal", 3, 3, 1),
    ],
)
def test_tasks_dry_run_and_validate(tmp_path: Path, scope: str, hands: int, reviews: int, projects: int) -> None:
    source = "-" if scope == "personal" else str(TASKS_FIXTURE)
    raw = subprocess.run(
        [CANVAS_SCRIPT, "tasks", "--dry-run", "--input", source, "--scope", scope, "--theme", "pattern26"],
        text=True,
        capture_output=True,
        input=TASKS_FIXTURE.read_text() if source == "-" else None,
        check=True,
    ).stdout
    spec = json.loads(raw)
    assert spec["theme"] == "pattern26" and spec["initial_form"]["scope"] == scope
    board, group, _ = spec["tabs"]
    assert len(board["body"][0]["rows"]) == hands
    assert len(board["body"][1]["rows"]) == reviews
    assert len(group["body"][0]["rows"]) == projects
    if scope != "all":
        assert all(row["scope"] == scope for table in board["body"] for row in table["rows"])
    dest = tmp_path / "tasks.json"
    dest.write_text(raw)
    check = subprocess.run([CANVAS_SCRIPT, "validate", dest], text=True, capture_output=True, check=True)
    assert "VALID: REX-CANVAS // TASKS (tabs=3" in check.stdout


def test_tasks_sqlite_read_only(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(views_mod, "resolve_tasks_cli", lambda cli: None)
    path = tmp_path / "todo ?#.db"
    missing = views_mod.load_tasks_data(db=path)
    assert missing["note"] and not missing["my_hands"] and not path.exists()
    _assert_spec_validates_cleanly(json.dumps(views_mod.build_tasks_spec(missing)))
    db = sqlite3.connect(path)
    try:
        db.execute("PRAGMA user_version=1")
        assert views_mod.load_tasks_data(db=path)["note"]
        db.executescript("""
            PRAGMA user_version=2;
            CREATE TABLE tasks (id INTEGER PRIMARY KEY, title, lane, status, scope, project_id, priority,
                                proof_badges_json, completed_at, filter_category);
            INSERT INTO tasks VALUES
              (1,'Open','my_hands','open','work','abc',2,NULL,NULL,NULL),
              (2,'Wait','my_hands','snoozed','work','abc',1,NULL,NULL,NULL),
              (3,'Review','approve_review','waiting_approval','work','abc',1,'["lint"]',NULL,NULL),
              (4,'Stuck','agents_handling','blocked','personal',NULL,2,NULL,NULL,NULL),
              (5,'Working','agents_handling','in_progress','work','abc',2,NULL,NULL,NULL),
              (6,'Old','done','done','work','abc',2,NULL,'2000-01-01',NULL),
              (7,'Win','done','done','personal',NULL,1,NULL,datetime('now'),NULL),
              (8,'Noise','noise_filtered','open','work',NULL,1,NULL,NULL,'Marketing');
            CREATE TABLE projects (id, name, scope, status, progress_pct);
            INSERT INTO projects VALUES ('abc','Rock','work','active',30);
            CREATE TABLE connectors (id, label, status);
            INSERT INTO connectors VALUES ('hey','HEY','live');
            CREATE TABLE gate_events (task_id, source_type, title, to_lane, undone, created_at);
            INSERT INTO gate_events VALUES
              (1,'HEY','Open','my_hands',0,datetime('now')),
              (2,'HEY','Undo','my_hands',1,datetime('now')),
              (3,'GIT','Old','approve_review',0,'2000-01-01');
        """)
    finally:
        db.close()
    before = path.read_bytes()
    connect = sqlite3.connect

    def readonly(database: str, **kwargs: Any) -> sqlite3.Connection:
        assert database == path.resolve().as_uri() + "?mode=ro" and kwargs["uri"] is True
        return connect(database, **kwargs)

    monkeypatch.setattr(views_mod.sqlite3, "connect", readonly)
    data = views_mod.load_tasks_data(db=path)
    assert data["wins_today"] == 1 and [t["id"] for t in data["my_hands"]] == [1]
    assert data["blocked"][0]["id"] == 4 and data["agents_active"][0]["id"] == 5
    spec = _assert_spec_validates_cleanly(json.dumps(views_mod.build_tasks_spec(data)))
    board, projects, gate = spec["tabs"]
    assert board["body"][1]["rows"][0]["receipt"] == "[PASS] lint"
    assert projects["body"][0]["rows"][0]["counts"] == "1 Hands | 1 Approve | 1 Agent"
    assert len(gate["body"][1]["rows"]) == 1
    assert gate["body"][2]["rows"] == [{"category": "Marketing", "count": 1}]
    work = views_mod.load_tasks_data(db=path, scope="work")
    assert work["wins_today"] == 0 and work["blocked"] == []
    assert before == path.read_bytes()


def test_tasks_cli_loader_and_argv_only_dispatch(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    binary = tmp_path / "tasks-cli with spaces"
    db = tmp_path / "todo; echo injected.db"
    log = tmp_path / "calls.jsonl"
    binary.write_text(f"""#!{sys.executable}
import json, sys
with open({str(log)!r}, "a") as file:
    print(json.dumps(sys.argv[1:]), file=file)
if sys.argv[1] == 'board':
    print(open({str(TASKS_FIXTURE)!r}).read())
else:
    print(json.dumps({{"connectors": [{{"label": "JIRA", "status": "live"}}]}}))
""")
    binary.chmod(0o700)
    monkeypatch.setenv("TASKS_CLI", str(binary))
    data = views_mod.load_tasks_data(db=db, scope="work")
    assert data["my_hands"][0]["id"] == 2 and data["gate"]["connectors"][0]["label"] == "JIRA"
    views_mod.load_tasks_data(cli=binary, input_arg=str(TASKS_FIXTURE))
    subprocess.run(
        [
            canvas_mod._bun_bin(),
            "-e",
            """
        import { dispatchTask } from "./src/actions.ts";
        const runtime = {cli: process.env.TASKS_CLI, db: process.argv.at(-1)};
        for (const id of ["5; echo unsafe", "5", -1, 0, true, 1.5]) {
          try { await dispatchTask("approve", id, runtime); }
          catch (err) { if (err.message.includes("Invalid task ID")) continue; throw err; }
          throw new Error("Accepted invalid ID");
        }
        if (!(await dispatchTask("approve", 5, runtime)).changed) throw new Error("Dispatch failed");
    """,
            str(db),
        ],
        cwd=REX_DIR / "canvas",
        check=True,
    )
    assert [json.loads(line) for line in log.read_text().splitlines()] == [
        ["board", "--scope", "work", "--json", "--db", str(db)],
        ["gate", "status", "--json", "--db", str(db)],
        ["approve", "--task-id", "5", "--db", str(db)],
    ]
    for invalid in ("1", 0, -1, True, 2.5, 2**53):
        with pytest.raises(ValueError, match="positive"):
            views_mod.build_tasks_spec({"my_hands": [{"id": invalid, "title": "Bad ID"}]})


def test_tasks_launch_defaults_and_session(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("REX_CANVAS_STATE_DIR", str(tmp_path))
    monkeypatch.delenv("REX_BLOCK", raising=False)
    calls = []

    def fake_rex(cmd: list[str], **kwargs: Any) -> dict[str, Any]:
        calls.append(cmd)
        if cmd[1] == "ls":
            return {"sessions": []}
        if cmd[1] == "split":
            return {"block_id": "block:1", "window_id": "window:1"}
        assert "session.float_block" in cmd
        return {"layer_id": "layer:1"}

    monkeypatch.setattr(canvas_mod, "_run_json", fake_rex)
    assert (
        canvas_mod.main(
            [
                "tasks",
                "--input",
                str(TASKS_FIXTURE),
                "--cli",
                sys.executable,
                "--session",
                "session:s1",
                "--float",
                "--db",
                str(tmp_path / "db"),
            ]
        )
        == 0
    )
    split = calls[1]
    assert split[1:9] == ["split", "-s", "session:s1", "--split=right", "--ratio", "42", "--label", "tasks"]
    assert f"--tasks-cli={sys.executable}" in split and f"--tasks-db={tmp_path}/db" in split
    raw = (tmp_path / "tasks.json").read_text()
    assert sys.executable not in raw and "--tasks-live" not in split
