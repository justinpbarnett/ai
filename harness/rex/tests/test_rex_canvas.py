"""Unit tests for the `rex-canvas` CLI launcher and atomic spec manager."""

from __future__ import annotations

import importlib.machinery
import importlib.util
import json
import sys
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest

REX_DIR = Path(__file__).resolve().parents[1]
CANVAS_SCRIPT = REX_DIR / "rex-canvas"


def _load_canvas_mod() -> ModuleType:
    existing = sys.modules.get("rex_canvas")
    if existing is not None:
        return existing
    loader = importlib.machinery.SourceFileLoader("rex_canvas", str(CANVAS_SCRIPT))
    spec = importlib.util.spec_from_loader("rex_canvas", loader)
    assert spec is not None
    mod = importlib.util.module_from_spec(spec)
    sys.modules["rex_canvas"] = mod
    loader.exec_module(mod)
    return mod


canvas_mod = _load_canvas_mod()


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

    # Invalid spec must fail and must NOT clobber existing live spec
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

    # First open spawns beside Chief with --ratio 42 and --shell=none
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

    # Second open with updated spec reuses live canvas block via hot-reload (no duplicate split)
    spec_file.write_text(json.dumps(_valid_spec("Fleet Updated")), encoding="utf-8")
    rc2 = canvas_mod.main(["open", "--beside", "block:chief", "--spec", str(spec_file)])
    assert rc2 == 0
    out2 = json.loads(capsys.readouterr().out)
    assert out2["action"] == "reused"
    assert out2["block_id"] == "block:canvas1"
    assert out2["title"] == "Fleet Updated"
    assert len([c for c in calls if len(c) > 1 and c[1] == "split"]) == 1
    assert json.loads((state_dir / "default.json").read_text(encoding="utf-8"))["title"] == "Fleet Updated"

    # --float spawns floating layer when no live block exists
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
