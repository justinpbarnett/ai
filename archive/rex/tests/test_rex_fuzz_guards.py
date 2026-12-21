"""Permanent Tier 2 (AST/ruff) and Tier 4 (red->green boundary) fuzz guards for harness/rex."""

from __future__ import annotations

import ast
import importlib.machinery
import importlib.util
import json
import os
import re
import shutil
import sqlite3
import subprocess
import sys
import time
from pathlib import Path
from types import ModuleType, SimpleNamespace

import pytest

REX_DIR = Path(__file__).resolve().parents[1]
PRODUCTION_FILES = (
    REX_DIR / "rex_safety.py",
    REX_DIR / "rex_runtime.py",
    REX_DIR / "rex_canvas_views.py",
    REX_DIR / "rex_canvas_pr.py",
    REX_DIR / "rex_canvas_ops.py",
    REX_DIR / "rex_canvas_tasks.py",
    REX_DIR / "astra-exec",
    REX_DIR / "rex-bus",
    REX_DIR / "rex-canvas",
    REX_DIR / "rex-chief-bridge",
    REX_DIR / "rex-osc-status",
    REX_DIR / "rex-ping-chief",
    REX_DIR / "rex-spawn-track",
)
STRICT_RUFF_ARGS = ("--select", "E,F,B,S,BLE", "--ignore", "E501,S101,S404,S603,S607")
CONTROLS = "\x1b[31m\x1b]0;pwn\x07\x1b]7501;state=error\x1b\\\x9b2J\x00\x08\r\n\u202e\u2028\u2029"


def _load_mod(name: str, path: Path) -> ModuleType:
    loader = importlib.machinery.SourceFileLoader(name, str(path))
    spec = importlib.util.spec_from_loader(name, loader)
    assert spec is not None
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    loader.exec_module(mod)
    return mod


def _call_name(node: ast.Call) -> str:
    if isinstance(node.func, ast.Name):
        return node.func.id
    if isinstance(node.func, ast.Attribute):
        if isinstance(node.func.value, ast.Name):
            return f"{node.func.value.id}.{node.func.attr}"
        return f".{node.func.attr}"
    return ""


def _kw_value(call: ast.Call, name: str) -> ast.AST | None:
    return next((kw.value for kw in call.keywords if kw.arg == name), None)


def _first_literal_str(node: ast.AST | None) -> str | None:
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    return None


_SAFE_CSI_PATTERN = r"(?:\x1b\[|\x9b)[\x30-\x3f]*[\x20-\x2f]*[\x40-\x7e]"


def scan_python_security_ast(source: str, *, filename: str = "<snippet>") -> list[str]:
    """Static AST guard banning bug classes discovered during /fuzz on harness/rex."""
    tree = ast.parse(source, filename=filename)
    violations: list[str] = []
    basename = Path(filename).name

    for node in ast.walk(tree):
        if basename == "rex-spawn-track" and isinstance(node, ast.FunctionDef) and node.name == "stop_target":
            if not any(isinstance(sub, ast.Call) and _call_name(sub) == "reap_block_processes" for sub in ast.walk(node)):
                violations.append(f"{basename}:{node.lineno}: stop_target missing reap_block_processes")

        if isinstance(node, ast.FunctionDef) and node.name == "_osc_snippet":
            for sub in ast.walk(node):
                if isinstance(sub, ast.JoinedStr):
                    joined = "".join(
                        v.value for v in sub.values if isinstance(v, ast.Constant) and isinstance(v.value, str)
                    )
                    if "printf '" in joined and "{shlex.quote" not in ast.unparse(sub):
                        violations.append(f"{basename}:{sub.lineno}: unquoted printf interpolation in _osc_snippet")

        if isinstance(node, ast.FunctionDef) and "_drain_ping_spool" in node.name:
            trunc_lines = [
                sub.lineno
                for sub in ast.walk(node)
                if isinstance(sub, ast.Call)
                and isinstance(sub.func, ast.Attribute)
                and sub.func.attr == "truncate"
            ]
            if trunc_lines:
                violations.append(f"{basename}:{trunc_lines[0]}: truncate() inside _drain_ping_spool")

        if not isinstance(node, ast.Call):
            continue
        cname = _call_name(node)

        if basename != "rex_safety.py" and cname == "os.kill" and len(node.args) >= 2:
            sig = node.args[1]
            if isinstance(sig, ast.Constant) and sig.value == 0:
                violations.append(f"{basename}:{node.lineno}: raw os.kill(..., 0) instead of is_pid_alive")

        if cname in {"os.system", "os.popen"} or cname.startswith(("os.exec", "os.spawn")):
            violations.append(f"{basename}:{node.lineno}: forbidden shell/exec primitive {cname}")

        if cname in {"subprocess.run", "subprocess.Popen", ".run", ".Popen"}:
            shell_kw = _kw_value(node, "shell")
            if isinstance(shell_kw, ast.Constant) and shell_kw.value is True:
                violations.append(f"{basename}:{node.lineno}: shell=True in {cname}")

        if cname in {"subprocess.Popen", ".Popen"}:
            stderr_kw = _kw_value(node, "stderr")
            text_kw = _kw_value(node, "text")
            if (
                stderr_kw is not None
                and "PIPE" in ast.unparse(stderr_kw)
                and "_drain_stderr" not in source
                and "stderr.read" not in source
            ):
                violations.append(f"{basename}:{node.lineno}: Popen(stderr=PIPE) without stderr drain")
            if isinstance(text_kw, ast.Constant) and text_kw.value is True and _kw_value(node, "errors") is None:
                violations.append(f"{basename}:{node.lineno}: Popen(text=True) missing errors=")

        if cname == "subprocess.run" and node.args:
            arg0 = node.args[0]
            if isinstance(arg0, (ast.List, ast.Tuple)) and arg0.elts:
                head = _first_literal_str(arg0.elts[0])
                if head == "git" and _kw_value(node, "timeout") is None:
                    violations.append(f"{basename}:{node.lineno}: git subprocess.run missing timeout=")

        if cname == "re.compile" and node.args:
            pat = _first_literal_str(node.args[0])
            if (
                pat
                and (r"\x1b" in pat or r"\x9b" in pat)
                and pat != _SAFE_CSI_PATTERN
                and re.search(r"\]\s*[*+]\s*\[[^\]]+\]\s*[*+]", pat)
            ):
                violations.append(f"{basename}:{node.lineno}: overlapping repeated character classes in escape regex")

        if cname == "json.loads" and node.args:
            arg_src = ast.unparse(node.args[0])
            if "row[" in arg_src and ("_json" in arg_src or "mentions" in arg_src or "artifact" in arg_src):
                violations.append(f"{basename}:{node.lineno}: bare json.loads on DB row column")

    return violations


def test_static_ast_guard_catches_negative_samples_and_clears_production() -> None:
    safe = (
        "import os, re, subprocess\n"
        "PAT = re.compile(r'(?:\\x1b\\[|\\x9b)[\\x30-\\x3f]*[\\x20-\\x2f]*[\\x40-\\x7e]')\n"
        "subprocess.run(['git', 'status'], timeout=10)\n"
    )
    assert scan_python_security_ast(safe, filename="safe.py") == []
    escape_only = "def stop_target():\n    _run_text(['rex', 'send-key', 'escape'])"
    assert "missing reap_block_processes" in " ".join(scan_python_security_ast(escape_only, filename="rex-spawn-track"))

    bad_samples = {
        "os.kill(0, 0)": "raw os.kill",
        "subprocess.run(['echo', 'x'], shell=True)": "shell=True",
        "subprocess.run(['git', 'rev-parse', 'HEAD'])": "missing timeout=",
        "subprocess.Popen(['rex', 'events'], text=True, stderr=subprocess.PIPE)": "without stderr drain",
        "re.compile(r'(?:\\x1b\\[|\\x9b)[\\[#;0-9]*[ -/]*[@-~]')": "overlapping repeated character classes",
        "json.loads(row['mentions_json'])": "bare json.loads on DB row",
        "def _osc_snippet(a):\n return f\"printf '\\033]7501;app={a}'\"\n": "unquoted printf",
        "def _drain_ping_spool(fh):\n fh.truncate()\n": "truncate() inside _drain_ping_spool",
    }
    for snippet, expected in bad_samples.items():
        hits = scan_python_security_ast(snippet, filename="sample.py")
        assert hits and expected in " | ".join(hits), (snippet, hits)

    for path in PRODUCTION_FILES:
        assert path.is_file(), f"Missing hardened file: {path}"
        assert scan_python_security_ast(path.read_text(encoding="utf-8"), filename=str(path)) == []


def test_production_scripts_pass_strict_ruff_and_guard_rejects_bad_code(tmp_path: Path) -> None:
    ruff = shutil.which("ruff")
    if not ruff:
        pytest.skip("ruff not installed")
    good = subprocess.run(
        [ruff, "check", *STRICT_RUFF_ARGS, *(str(p) for p in PRODUCTION_FILES), str(Path(__file__))],
        capture_output=True, text=True, timeout=30, check=False,
    )
    assert good.returncode == 0, good.stdout + good.stderr

    bad_file = tmp_path / "bad_guard.py"
    bad_file.write_text("p = '/tmp/predictable'\ntry:\n    pass\nexcept Exception:\n    pass\n", encoding="utf-8")
    bad = subprocess.run(
        [ruff, "check", *STRICT_RUFF_ARGS, str(bad_file)],
        capture_output=True, text=True, timeout=30, check=False,
    )
    assert bad.returncode != 0
    assert "S108" in bad.stdout and "BLE001" in bad.stdout


def test_redos_escape_regex_is_linear_and_safety_helpers_present() -> None:
    safety = _load_mod("rex_safety", REX_DIR / "rex_safety.py")
    views = _load_mod("rex_canvas_views", REX_DIR / "rex_canvas_views.py")
    payload = "\x1b[" + "#" * 20_000 + "!"

    t0 = time.perf_counter()
    cleaned_views = views.strip_terminal_escapes(payload, single_line=True)
    assert time.perf_counter() - t0 < 0.05
    assert "\x1b" not in cleaned_views

    t1 = time.perf_counter()
    cleaned_safety = safety.strip_terminal_escapes(payload, single_line=True)
    assert time.perf_counter() - t1 < 0.05
    assert "\x1b" not in cleaned_safety
    assert safety.is_pid_alive(0) is False
    assert safety.is_pid_alive(True) is False
    if sys.platform == "darwin":
        assert str(safety._resolve_system_aliases(Path(os.sep + "tmp") / "demo.json")).startswith("/private/tmp/")


def test_pty_sanitization_and_fence_break_across_bus_bridge_ping_spawn(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("REX_BUS_DB", str(tmp_path / "bus.db"))
    monkeypatch.setenv("REX_STATE_DIR", str(tmp_path / "state"))
    bus = _load_mod("rex_bus", REX_DIR / "rex-bus")
    bridge = _load_mod("rex_chief_bridge", REX_DIR / "rex-chief-bridge")
    ping = _load_mod("rex_ping_chief", REX_DIR / "rex-ping-chief")
    spawn = _load_mod("rex_spawn_track", REX_DIR / "rex-spawn-track")

    dirty = f"hello{CONTROLS}world"
    doorbell = bus.format_doorbell(7, dirty, dirty, dirty)
    mention = bus.format_mention_wake([{"id": 7, "from_agent": dirty, "state": dirty, "summary": dirty}], target_handle=dirty)
    for line in (doorbell, mention, bridge.format_doorbell_message(7, dirty, dirty, dirty)):
        assert line.isprintable() and "\x1b" not in line and "pwn" not in line

    sent: list[str] = []
    monkeypatch.setattr(bridge, "_rex_run", lambda args, **kw: sent.append(args[-1]) if args[0] == "send" else None)
    bridge.RexClient().deliver("s1", "b1", f"Alert{CONTROLS}ok")
    assert sent == ["Alert ok"]

    monkeypatch.setattr(ping, "_resolve_chief", lambda _t: ("s1", "block:chief"))
    monkeypatch.setattr(ping, "_bridge_is_running", lambda: False)
    monkeypatch.setattr(ping, "_chief_state", lambda *a, **kw: "idle")
    monkeypatch.setattr(ping, "_live_chief_state", lambda *a, **kw: "idle")
    monkeypatch.setattr(ping, "_capture_prompt_lines", lambda *a, **kw: ["❯ "])
    ping_calls: list[list[str]] = []
    monkeypatch.setattr(ping, "_rex_run", lambda args, **kw: ping_calls.append(args))
    res = ping.send_or_queue_ping(
        f"Done{CONTROLS}clean", sender=f"w{CONTROLS}1", queue_path=tmp_path / "pq.jsonl", osc_tty="/nonexistent/tty",
    )
    assert res["bus_id"] == 1
    assert ping_calls[0][-1].isprintable() and "pwn" not in ping_calls[0][-1]

    steer_calls: list[str] = []
    monkeypatch.setattr(spawn, "_resolve_target", lambda *a, **kw: ("s1", "main", "w1", "worker", "block:w1"))
    monkeypatch.setattr(spawn, "_run_json", lambda *a, **kw: {"records": [{"state": "idle"}]})
    monkeypatch.setattr(spawn, "_run_text", lambda cmd, **kw: steer_calls.append(cmd[-1]) or "❯ ")
    monkeypatch.setattr(bridge, "analyze_prompt_lines", lambda lines: (True, "prompt_safe", {}))
    steered = spawn.steer_target("worker", f"fix{CONTROLS}now", host=None, enter=False)
    assert steered["text"].isprintable() and "pwn" not in steered["text"]
    assert steer_calls[-1] == steered["text"]

    msg = bus.send_message(to_agent="main", summary="Review", body="ok")
    enriched = bus.enrich_message_tail(msg["id"], ["```", "@alice", "```"])
    assert bus.extract_mentions(enriched["body"]) == []
    ev = bridge.WakeupEvent("s1", "w1", "worker", "block:w1", "working", "error", "app", "fail", "")
    assert bus.extract_mentions(bridge.format_alert_body(ev, ["```", "@alice", "```"])) == []


def test_bus_pause_read_reroute_corrupt_json_lock_and_identity(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("REX_BUS_DB", str(tmp_path / "bus.db"))
    bus = _load_mod("rex_bus", REX_DIR / "rex-bus")

    alice = bus.join_session(session_id="alice-sid", handle="alice", role="worker", block_id="b:a")
    msg = bus.send_message(to_agent="main", summary="@alice check")
    bus.set_pause("@alice", paused=True, reason="hold")
    assert bus.is_paused("alice") == (True, "hold")
    assert bus.list_pending_session_mentions() == []
    bus.set_pause("@alice", paused=False)

    assert bus.read_message(msg["id"], mark_read=True)["read_at"] is None
    assert bus.read_message(msg["id"], mark_read=True, session_id=alice["session_id"])["read_at"] is not None

    bus.transition_track("b:old", "reuse-lbl", "stopped")
    bus.close_track("b:old")
    assert bus.is_paused("reuse-lbl") == (True, "stopped")
    bus.set_track_meta("b:new", window_label="reuse-lbl")
    assert bus.is_paused("reuse-lbl") == (False, "")

    c1 = bus.join_session(session_id="c1", handle="chief-1", role="chief", block_id="b:c1")
    bus.join_session(session_id="c2", handle="chief-2", role="chief", block_id="b:c2")
    ping = bus.send_message(to_agent="@chief-1", summary="hi", from_session_id="c2")
    bus.leave_session(session_id="c1")
    assert bus.resolve_chief_session(exclude_session_ids={"c1", "c2"}) is None
    assert bus.reroute_departed_mention(ping["id"], "c1", "c2", fallback_token=c1["handle"]) is False
    assert bus.has_pending_mention_wake(ping["id"]) is False

    with sqlite3.connect(bus.default_db_path()) as db:
        db.execute("UPDATE messages SET mentions_json='{bad', artifact_hashes_json='{bad' WHERE id=?", (msg["id"],))
    assert bus.read_message(msg["id"])["mentions"] == []

    bus.transition_track("b:w", "worker", "working")
    assert bus.transition_track("b:w", "worker", "stopped", interrupt=lambda: bus.claim_resource("k", owner="o"))["stopped"]

    monkeypatch.setenv("REX_SESSION_ID", alice["session_id"])
    spoof = bus.send_message(to_agent="main", from_agent="spoofed", summary="@alice")
    assert spoof["from_session_id"] == alice["session_id"]


def test_bridge_replay_chief_label_spool_ndjson_and_spawn_guards(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("REX_BUS_DB", str(tmp_path / "bus.db"))
    monkeypatch.setenv("REX_STATE_DIR", str(tmp_path / "state"))
    bus = _load_mod("rex_bus", REX_DIR / "rex-bus")
    bridge = _load_mod("rex_chief_bridge", REX_DIR / "rex-chief-bridge")
    spawn = _load_mod("rex_spawn_track", REX_DIR / "rex-spawn-track")

    client = SimpleNamespace(
        list_topology=lambda: {
            "b:chief": bridge.BlockMeta("b:chief", "s1", "s1", "w0", "chief"),
            "b:fc": bridge.BlockMeta("b:fc", "s1", "s1", "w1", "fix-chief-bug"),
            "b:peer": bridge.BlockMeta("b:peer", "s1", "s1", "w2", "random-tab"),
        },
        get_focus=lambda: ({"w0"}, {"b:chief"}),
        get_program_state=lambda *a: "idle",
        capture_lines=lambda *a: ["❯ "],
        capture_tail=lambda *a: [],
        deliver=lambda *a: None,
    )
    engine = bridge.BridgeEngine(
        client=client, chief_target="chief", bus_db_path=tmp_path / "bus.db",
        ping_queue_path=tmp_path / "pq.jsonl", inbox_path=tmp_path / "inbox.jsonl", clock=lambda: 100.0,
    )
    engine.topology = client.list_topology()
    engine.chief_block_id = "b:chief"
    engine.chief_session_id = "s1"

    bus.set_track_meta("b:fc", anchor="fix-chief-bug", run_id="r1")
    assert engine._is_chief("b:fc", engine.topology["b:fc"]) is False

    priv = bus.send_message(from_agent="worker-a", to_agent="worker-b", summary="secret steer")
    ev = json.dumps({
        "type": "session_event",
        "payload": {"session_id": "s1", "event": {"type": "block_event", "payload": {
            "session_id": "s1", "window_id": "w2", "block_id": "b:peer", "name": "program_status_changed",
            "payload": {"record": {"state": "error", "app": "rex-ping", "msg": f"bus#{priv['id']} steal"}},
        }}},
    })
    engine.handle_ndjson_line(ev)
    assert engine.pending_alerts == []

    engine.handle_ndjson_line(json.dumps({"type": "session_event", "payload": ["bad"]}))
    engine.handle_ndjson_line(json.dumps({
        "type": "session_event",
        "payload": {"session_id": "s1", "event": {"type": "block_event", "payload": {
            "block_id": "b:fc", "name": "program_status_changed", "payload": {"record": ["bad"]},
        }}},
    }))

    pq = engine.ping_queue_path
    pq.write_text('{"bus_id":true}\n{"bus_id":null,"label":"w","text":"Retry"}\n', encoding="utf-8")
    monkeypatch.setattr(bus, "send_message", lambda **kw: (_ for _ in ()).throw(sqlite3.OperationalError("busy")))
    engine._drain_ping_spool()
    assert json.loads(pq.read_text(encoding="utf-8"))["bus_id"] is None

    with pytest.raises(ValueError, match="--branch"):
        spawn._ensure_local_worktree(str(tmp_path), "worker", "--orphan")
    assert spawn._has_flag(["--", "--flag"], "--flag") is False
    snippet = spawn._osc_snippet("working", "a'b", "it's", "ok")
    proc = subprocess.run(["/bin/sh", "-c", snippet], env={"PATH": str(tmp_path)}, capture_output=True, text=True, check=True, timeout=5)
    assert ":app=a'b:" in proc.stdout
    wrapper = spawn.build_wrapped_shell(
        ["true"], anchor="w", app="sh", remote_worktree=(str(tmp_path / "missing"), str(tmp_path / "wt"), "main"),
    )
    assert "&& mkdir" in wrapper and "|| exit $?" in wrapper
    assert spawn._base_window_skip_reason(
        {"window_id": "w1", "label": "fix-chief-bug", "layers": [{"blocks": [{"block_id": "b:fc", "creator_name": "com.superlogical.terminal"}]}]},
        sess_label="main", active_wid="", chief_name="chief", caller_block="",
    ) == (None, [{"block_id": "b:fc", "creator_name": "com.superlogical.terminal"}])
