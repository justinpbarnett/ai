import ast
import json
import os
import runpy
import shutil
import signal
import subprocess
import sys
import time
from contextlib import suppress
from pathlib import Path

import pytest

from rex_fixtures import snapshot_index

CLI = Path(__file__).resolve().parents[1] / "astra-exec"
SPAWN = CLI.with_name("rex-spawn-track")
EFFORTS = ("low", "medium", "high", "xhigh", "max", "ultra", "persistent")
KEYS = ("OPENAI_API_KEY", "CODEX_API_KEY")
FIELDS = {
    "status", "exit_code", "model", "effort", "target_dir", "worktree", "command", "summary", "quota_paused"
}

FAKE_CHILD = '''#!/usr/bin/env python3
import json, os, sys, time
from pathlib import Path

cmd = sys.argv[1:]
record = {"argv": cmd, "keys": [k for k in ("OPENAI_API_KEY", "CODEX_API_KEY") if k in os.environ]}
if "--handoff-file" in cmd:
    record["brief"] = Path(cmd[cmd.index("--handoff-file") + 1]).read_text()
with Path("calls").open("a") as log:
    print(json.dumps(record), file=log)
if "--output-last-message" in cmd:
    Path(cmd[cmd.index("--output-last-message") + 1]).write_text(os.getenv("LAST", "  fixed  "))
print(os.getenv("OUT", "progress"), flush=True)
print(os.getenv("ERR", ""), file=sys.stderr)
time.sleep(float(os.getenv("DELAY", "0")))
sys.exit(int(os.getenv("EXIT", "0")))
'''


@pytest.fixture(autouse=True)
def fake_children(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    for key in ("EXIT", "LAST", "OUT", "ERR", "DELAY"):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv("OPENAI_API_KEY", "sk-test")
    monkeypatch.setenv("CODEX_API_KEY", "ck-test")
    monkeypatch.setenv("PATH", f"{tmp_path}{os.pathsep}{os.environ['PATH']}")
    cache = tmp_path / ".codex/models_cache.json"
    cache.parent.mkdir()
    cache.write_text(json.dumps({"models": [{"slug": "gpt-6.3-astra"}]}))
    for name in ("codex", "rex"):
        path = tmp_path / name
        path.write_text(FAKE_CHILD)
        path.chmod(0o755)


@pytest.fixture
def sibling(tmp_path):
    # Import the real helpers, but record any attempt to launch the sibling CLI.
    shutil.copy(CLI, tmp_path)
    script = tmp_path / SPAWN.name
    script.write_text(
        "#!/usr/bin/env python3\nimport runpy\n"
        f"if __name__ != '__main__':\n    globals().update(runpy.run_path({str(SPAWN)!r}))\n"
        f"else:\n    exec({FAKE_CHILD!r})\n"
    )
    script.chmod(0o755)
    return tmp_path / CLI.name


def invoke(*args, cli=CLI, stdin="", **env):
    proc = subprocess.run(
        [cli, "--json", *args], input=stdin, text=True, capture_output=True, env={**os.environ, **env}, timeout=15
    )
    assert proc.stdout, proc.stderr
    data = json.loads(proc.stdout)
    assert FIELDS <= data.keys()
    assert data["exit_code"] == proc.returncode
    return data


def calls():
    return [json.loads(line) for line in Path("calls").read_text().splitlines()]


@pytest.mark.parametrize(
    ("flags", "effort"),
    [((), "high"), (("--fast",), "medium")] + [(("--effort", level), level) for level in EFFORTS],
)
def test_headless_scrubs_keys_and_captures_summary(tmp_path, flags, effort):
    data = invoke(*flags, "--prompt", "Fix bug")
    assert data["status"] == "ok" and data["exit_code"] == 0
    assert data["summary"] == "fixed" and data["quota_paused"] is False
    assert data["model"] == "gpt-6.3-astra" and data["effort"] == effort
    assert data["target_dir"] == str(tmp_path) and data["worktree"] is None
    (child,) = calls()
    assert child["keys"] == []
    args = child["argv"]
    assert args == [
        "exec", "-m", "gpt-6.3-astra", "-c", f'model_reasoning_effort="{effort}"',
        "-C", str(tmp_path), "-s", "workspace-write", "--json", "--output-last-message", args[-2], "Fix bug",
    ]
    assert data["command"] == ["codex", *args]
    assert "service_tier" not in " ".join(data["command"])
    last = Path(args[-2])
    assert last.name == "last_message.txt" and not last.parent.exists()


def test_astra_effort_catalog():
    source = SPAWN.read_text()
    levels = next(
        node.value for node in ast.parse(source).body
        if isinstance(node, ast.AnnAssign) and ast.unparse(node.target) == "ASTRA_EFFORT_LEVELS"
    )
    assert ast.literal_eval(levels) == EFFORTS
    assert "service_tier" not in source
    assert "service_tier" not in CLI.read_text()


@pytest.mark.parametrize("mode", ["headless", "rex"])
@pytest.mark.parametrize("flags", [
    *(("--effort", value) for value in ("continuous", "minimal", "none", "bogus", "ultrafast")),
    ("--fast", "--effort", "low"),
    ("--fast", "--effort", "medium"),
    ("--effort", "high", "--fast"),
])
def test_invalid_or_conflicting_effort_never_launches(sibling, mode, flags):
    data = invoke("--mode", mode, *flags, "--prompt", "Fix", cli=sibling)
    assert data["status"] == "error" and data["exit_code"] == 1
    assert "--effort" in data["summary"]
    assert data["command"] == [] and not Path("calls").exists()


def test_subprocess_env_guard():
    tree = ast.parse(CLI.read_text())
    launches = [
        node for node in ast.walk(tree)
        if isinstance(node, ast.Call) and ast.unparse(node.func) in {"subprocess.run", "subprocess.Popen"}
    ]
    assert launches
    for call in launches:
        env = [kw.value for kw in call.keywords if kw.arg == "env"]
        assert len(env) == 1 and ast.unparse(env[0]) == "_scrub_env()"
    constants = {
        node.targets[0].id: node.value for node in tree.body
        if isinstance(node, ast.Assign) and isinstance(node.targets[0], ast.Name)
    }
    assert ast.literal_eval(constants["SCRUBBED_ENV_KEYS"]) == KEYS
    scrub = next(node for node in tree.body if isinstance(node, ast.FunctionDef) and node.name == "_scrub_env")
    loop = next(node for node in scrub.body if isinstance(node, ast.For))
    assert ast.unparse(loop.iter) == "SCRUBBED_ENV_KEYS"
    assert any(ast.unparse(stmt) == "env.pop(key, None)" for stmt in loop.body)
    source = {**dict.fromkeys(KEYS, "test"), "PATH": "/bin"}
    assert runpy.run_path(str(CLI))["_scrub_env"](source) == {"PATH": "/bin"}
    assert all(key in source for key in KEYS)


def test_git_worktree_preview_creation_and_common_dir(tmp_path):
    repo = tmp_path / "project"
    subprocess.run(["git", "init", "-q", repo], check=True)
    snapshot_index(repo)
    git = tmp_path / "git"
    git.write_text(
        '#!/bin/sh\nif [ -n "${OPENAI_API_KEY+x}${CODEX_API_KEY+x}" ]; then touch leaked; fi\n'
        f'exec "{shutil.which("git")}" "$@"\n'
    )
    git.chmod(0o755)
    subdir = repo / "subdir"
    subdir.mkdir()
    flags = ("--repo", subdir, "--worktree", "--anchor", "task / 5", "--branch", "feature", "--prompt", "Fix")
    wt = tmp_path / "project.worktrees/task-5"
    assert invoke(*flags, "--dry-run")["worktree"] == str(wt)
    assert not wt.parent.exists() and not Path("calls").exists()
    result = invoke(*flags)
    assert result["worktree"] == result["target_dir"] == str(wt)
    args = calls()[0]["argv"]
    assert args[args.index("-C") + 1] == str(wt)
    assert args[args.index("--add-dir") + 1] == str(repo / ".git")
    assert not Path("leaked").exists()
    assert subprocess.check_output(["git", "-C", wt, "branch", "--show-current"], text=True).strip() == "feature"


@pytest.mark.parametrize("marker", ["429", "usage_limit", "usage limit", "rate_limit", "rate limit", "quota exceeded", "too many requests"])
@pytest.mark.parametrize(("stream", "code"), [("ERR", "1"), ("OUT", "0"), ("LAST", "0")])
def test_quota_pauses_once(marker, stream, code):
    data = invoke("--prompt", "Fix", EXIT=code, **{stream: f"ERROR: {marker.upper()}"})
    assert data["status"] == "QUOTA_PAUSED"
    assert data["exit_code"] == 75 and data["quota_paused"] is True
    assert len(calls()) == 1


@pytest.mark.parametrize("notice", [
    "Status: 429",
    '{"status":429,"code":"rate_limit"}',
    '{"code":"usage_limit"}',
    "Rate limit. Please try again in 5 minutes.",
    "You've hit your usage limit.",
])
def test_quota_notice_despite_zero_exit(notice):
    result = invoke("--prompt", "Fix", ERR=notice)
    assert result["status"] == "QUOTA_PAUSED" and result["exit_code"] == 75
    assert len(calls()) == 1


@pytest.mark.parametrize("summary", [
    "Added whitespace cleanup in rate limit module.",
    "Fixed rate limit error handling.",
    "Added tests for 429 responses.",
])
def test_successful_limit_related_edits_do_not_pause(summary):
    result = invoke("--prompt", "Fix", LAST=summary)
    assert result["status"] == "ok" and result["summary"] == summary


def jsonl(*events):
    return "\n".join(json.dumps(event, ensure_ascii=False) for event in events)


def item_event(kind, event="item.completed", **fields):
    return {"type": event, "item": {"type": kind, **fields}}


class TestQuotaDetection:
    notice = "Rate limit. Please try again in 5 minutes."
    test_id = f"test_quota_pauses_once[{notice}]"

    def test_quota_detection_structural_guard(self):
        tree = ast.parse(CLI.read_text())
        functions = {node.name: node for node in tree.body if isinstance(node, ast.FunctionDef)}
        assert any(
            isinstance(node, ast.Constant) and node.value == "--json"
            for node in ast.walk(functions["_codex_command"])
        )
        execute = functions["_execute"]
        calls = [node for node in ast.walk(execute) if isinstance(node, ast.Call)]
        (quota,) = (call for call in calls if ast.unparse(call.func) == "_quota_paused")
        assert len(quota.args) == 1
        assert {"stdout", "stderr", "last"} <= {kw.arg for kw in quota.keywords}
        for node in ast.walk(execute):
            if isinstance(node, (ast.Call, ast.BinOp, ast.JoinedStr)) and node is not quota:
                assert not {"stdout", "stderr"} <= {n.id for n in ast.walk(node) if isinstance(n, ast.Name)}
        excluded = next(
            node.value for node in tree.body if isinstance(node, ast.Assign)
            and ast.unparse(node.targets[0]) == "CODEX_EXCLUDED_ITEM_TYPES"
        )
        assert {
            "command_execution", "mcp_tool_call", "dynamic_tool_call", "collab_tool_call",
            "file_change", "web_search", "image_view", "image_generation", "reasoning",
            "user_message", "function_call_output", "hook_prompt", "context_compaction",
        } <= set(ast.literal_eval(excluded))

    def test_success_ignores_tool_output_and_commentary(self):
        fields = {
            "aggregated_output": f"tests/test_astra_exec.py::{self.test_id} PASSED",
            "stdout": "429 Too Many Requests",
            "stderr": "Status: 429",
            "output": '{"status":429,"code":"rate_limit"}',
            "command": "You've hit your usage limit.",
        }
        stream = jsonl(
            {"type": "thread.started"},
            {"type": "turn.started"},
            *(item_event("command_execution", event, id="cmd", **fields)
              for event in ("item.started", "item.updated", "item.completed")),
            item_event("command_execution", aggregated_output="output\u2028Status: 429\u2029more"),
            *(item_event(kind, text=self.notice, **fields)
              for kind in ("mcp_tool_call", "reasoning", "file_change", "future_tool")),
            item_event("agent_message", phase="commentary", text=self.notice),
            {"type": "turn.completed"},
        )
        result = invoke("--prompt", "Fix", OUT=stream)
        assert result["exit_code"] == 0 and result["status"] == "ok"
        assert result["quota_paused"] is False and result["summary"] == "fixed"

    def test_failure_ignores_command_and_test_reference(self):
        stream = jsonl(
            item_event("command_execution", exit_code=1, aggregated_output=f"429 Too Many Requests\n{self.notice}"),
            item_event("agent_message", text=f"Failed {self.test_id}"),
        )
        result = invoke("--prompt", "Fix", OUT=stream, EXIT="1", LAST="")
        assert result["exit_code"] == 1 and result["status"] == "error"
        assert result["quota_paused"] is False and result["summary"] == f"Failed {self.test_id}"

    @pytest.mark.parametrize("source", ["agent", "LAST", "OUT", "ERR"])
    def test_success_ignores_references(self, source):
        text = (
            f"Checked {self.test_id}\n"
            "Reviewed `Status: 429` and the rate limit try again prompt.\n"
            "Added retry in rate limit handling.\n"
            "```text\n429 Too Many Requests\n```\n"
            "tests/test_api.py::test_failure Status: 429 PASSED [ 50%]"
        )
        env = {"LAST": ""}
        if source == "agent":
            env["OUT"] = jsonl(item_event("agent_message", phase="final_answer", text=text))
        else:
            env[source] = text
        result = invoke("--prompt", "Fix", **env)
        assert result["exit_code"] == 0 and result["status"] == "ok"
        assert result["quota_paused"] is False

    @pytest.mark.parametrize("code", ["0", "1"])
    @pytest.mark.parametrize(("event", "err", "summary"), [
        pytest.param({"type": "error", "message": notice}, "", notice, id="error"),
        pytest.param({"type": "turn.failed", "error": {"message": notice}}, "", notice, id="turn.failed"),
        pytest.param(
            {"type": "turn.failed", "error": {"type": "rate_limit_error", "message": "Request rejected"}},
            "", "Request rejected", id="nested_type",
        ),
        pytest.param(item_event("error", message=notice), "", notice, id="item"),
        pytest.param(item_event("agent_message", phase="final_answer", text=notice), "", notice, id="agent"),
        pytest.param({"type": "turn.completed"}, notice, notice, id="stderr"),
        pytest.param(
            item_event("agent_message", text="Stopped"),
            jsonl({"type": "error", "message": "Unexpected 429 response"}), "Stopped", id="stderr_event",
        ),
    ])
    def test_real_quota_notice_with_tool_output(self, code, event, err, summary):
        stream = jsonl(item_event("command_execution", aggregated_output="pytest passed"), event)
        result = invoke("--prompt", "Fix", OUT=stream, ERR=err, LAST="", EXIT=code)
        assert result["exit_code"] == 75 and result["status"] == "QUOTA_PAUSED"
        assert result["quota_paused"] is True
        assert result["summary"] == summary

    @pytest.mark.parametrize(("code", "summary"), [("0", "Done"), ("1", "Request failed")])
    def test_summary_prefers_error_only_on_failure(self, code, summary):
        stream = jsonl(
            item_event("agent_message", text="Done"),
            {"type": "error", "status": 429, "message": "Request failed"},
        )
        result = invoke("--prompt", "Fix", OUT=stream, LAST="", EXIT=code)
        assert result["exit_code"] == 75 and result["summary"] == summary

    @pytest.mark.parametrize("code", ["0", "1"])
    def test_message_updates_replace_partial_text(self, code):
        stream = jsonl(
            item_event("agent_message", "item.started", id="a", text=self.notice),
            item_event("agent_message", "item.updated", id="a", text="Status: 429"),
            item_event("agent_message", id="a", phase="final_answer", content=[{"type": "text", "text": "Done"}]),
            item_event("agent_message", text="Later"),
        )
        result = invoke("--prompt", "Fix", OUT=stream, LAST="", EXIT=code)
        assert result["summary"] == "Done" and result["exit_code"] == int(code)
        assert result["quota_paused"] is False

    @pytest.mark.parametrize(("code", "expected"), [("0", 0), ("1", 75)])
    def test_only_success_ignores_earlier_messages(self, code, expected):
        stream = jsonl(
            item_event("agent_message", text="Unexpected 429"),
            item_event("agent_message", phase="final_answer", text=self.notice),
            item_event("agent_message", phase="final_answer", text="Done"),
        )
        result = invoke("--prompt", "Fix", OUT=stream, LAST="", EXIT=code)
        assert result["exit_code"] == expected and result["summary"] == "Done"


@pytest.mark.parametrize("mode", ["headless", "rex"])
def test_handoff_ceiling_in_bytes(mode, sibling):
    flags = ("--mode", mode, "--worktree")
    brief = "é" * 8192
    over = brief + "!"
    result = invoke(*flags, "--prompt", over, cli=sibling)
    assert result["status"] == "error" and "16384" in result["summary"]
    assert invoke(*flags, "--dry-run", stdin=brief, cli=sibling)["status"] == "dry_run"
    forced = invoke(*flags, "--dry-run", "--force", stdin=over, cli=sibling)
    assert forced["status"] == "dry_run"
    if mode == "rex":
        assert forced["command"][-1] == "--force"
    assert not Path("calls").exists()


@pytest.mark.parametrize("effort", EFFORTS)
def test_rex_dry_run_exact_command(tmp_path, sibling, effort):
    file = tmp_path / "brief.md"
    file.write_text("Fix")
    data = invoke(
        "--mode", "rex", "--dry-run", "--anchor", "TEST-SMOKE", "--effort", effort, "--worktree",
        "--branch", "test", "--notify-chief", "--handoff-file", file, cli=sibling,
    )
    assert data["status"] == "dry_run" and data["exit_code"] == 0 and data["quota_paused"] is False
    assert data["effort"] == effort
    tier_args = {
        "medium": ["--tier", "astra-fast"],
        "high": ["--tier", "astra"],
    }.get(effort, ["--tier", "astra", "--effort", effort])
    assert data["command"] == [
        str(tmp_path / SPAWN.name), "--anchor", "TEST-SMOKE", "--repo", str(tmp_path), "--worktree",
        "--branch", "test", *tier_args, "--handoff-file", str(file), "--notify-chief",
    ]
    assert not Path("calls").exists() and not Path(data["worktree"]).exists()


@pytest.mark.parametrize(("flags", "tier_args"), [
    (["--fast"], ["--tier", "astra-fast"]),
    (["--effort", "persistent"], ["--tier", "astra", "--effort", "persistent"]),
    (["--effort", "low"], ["--tier", "astra", "--effort", "low"]),
])
def test_rex_launch_scrub_and_temporary_brief(sibling, flags, tier_args):
    data = invoke("--mode", "rex", *flags, stdin="Fix this", cli=sibling)
    assert data["status"] == "ok" and data["summary"] == "progress"
    (child,) = calls()
    assert child["keys"] == [] and child["brief"] == "Fix this"
    assert child["argv"] == data["command"][1:]
    assert child["argv"][1].startswith("astra-")
    assert child["argv"][4:-1] == [*tier_args, "--handoff-file"]
    assert not Path(child["argv"][-1]).exists()


@pytest.mark.parametrize("mode", ["headless", "rex"])
def test_unique_automatic_worktrees(mode):
    previews = [invoke("--mode", mode, "--dry-run", "--worktree", "--prompt", "Fix") for _ in range(2)]
    assert previews[0]["worktree"] != previews[1]["worktree"]
    for data in previews:
        assert Path(data["worktree"]).name.startswith("astra-")
        assert data["target_dir"] == data["worktree"]
        assert not Path(data["worktree"]).exists()


def test_input_errors_cd_and_summary_fallback(tmp_path):
    for flags in [(), ("--prompt", " "), ("--handoff-file", "missing.md")]:
        assert invoke(*flags)["status"] == "error"
    assert not Path("calls").exists()
    data = invoke("--cd", tmp_path, "--repo", tmp_path / "other", stdin="Check", LAST="", OUT="  ok  ")
    assert data["target_dir"] == str(tmp_path) and data["summary"] == "ok"
    error = invoke("--prompt", "Fix", LAST=" ", OUT="", ERR="failed", EXIT="3")
    assert error["status"] == "error" and error["exit_code"] == 3 and error["summary"] == "failed"
    timeout = invoke("--prompt", "Fix", "--timeout", "0.1", DELAY="5", LAST="", OUT="")
    assert timeout["status"] == "error" and timeout["exit_code"] == 124
    assert "timed out" in timeout["summary"]


@pytest.mark.parametrize("ignore_term", [False, True], ids=["term", "kill"])
def test_headless_timeout_reaps_process_group(tmp_path, ignore_term):
    pid_file = tmp_path / "pids"
    (tmp_path / "codex").write_text(f"""#!/usr/bin/env python3
import os, signal, subprocess, time
from pathlib import Path

# An ignored signal survives exec. Restore the default for the parent alone.
if {ignore_term}:
    signal.signal(signal.SIGTERM, signal.SIG_IGN)
child = subprocess.Popen(["sleep", "60"])
signal.signal(signal.SIGTERM, signal.SIG_DFL)
Path("pids").write_text(f"{{os.getpid()}} {{child.pid}}")
time.sleep(60)
""")
    try:
        data = invoke("--timeout", "1", "--prompt", "hang")
        assert data["exit_code"] == 124
        assert "timed out" in data["summary"].lower()
        parent, grandchild = map(int, pid_file.read_text().split())
        deadline = time.monotonic() + 2
        for pid in (parent, grandchild):
            with suppress(ProcessLookupError):
                while time.monotonic() < deadline:
                    os.kill(pid, 0)
                    time.sleep(0.05)
                # An orphan may remain a zombie until the system reaps it.
                state = subprocess.run(["ps", "-p", str(pid), "-o", "stat="], capture_output=True, text=True, timeout=3)
                if not state.stdout.strip():
                    os.kill(pid, 0)
                assert state.stdout.strip().startswith("Z"), (pid, state)
    finally:
        if pid_file.exists():
            for pid in map(int, pid_file.read_text().split()):
                with suppress(ProcessLookupError):
                    os.kill(pid, signal.SIGKILL)


def test_wrapper_sigterm_terminates_detached_child_group(tmp_path):
    pid_file = tmp_path / "child_pid"
    (tmp_path / "codex").write_text(f"""#!/usr/bin/env python3
import os, time
from pathlib import Path
Path({str(pid_file)!r}).write_text(str(os.getpid()))
time.sleep(60)
""")
    os.chmod(tmp_path / "codex", 0o755)
    env = {**os.environ, "PATH": f"{tmp_path}:{os.environ['PATH']}"}
    proc = subprocess.Popen(
        [sys.executable, str(CLI), "--repo", str(tmp_path), "--prompt", "hang", "--json"],
        cwd=tmp_path, env=env, text=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
    )
    child_pid = None
    try:
        deadline = time.monotonic() + 5.0
        while time.monotonic() < deadline and not pid_file.exists():
            time.sleep(0.05)
        assert pid_file.exists(), "detached child did not start"
        child_pid = int(pid_file.read_text().strip())
        proc.send_signal(signal.SIGTERM)
        rc = proc.wait(timeout=5.0)
        assert rc == 143
        deadline = time.monotonic() + 3.0
        while time.monotonic() < deadline:
            try:
                os.kill(child_pid, 0)
            except ProcessLookupError:
                break
            time.sleep(0.05)
        else:
            state = subprocess.run(["ps", "-p", str(child_pid), "-o", "stat="], capture_output=True, text=True, timeout=3)
            assert state.stdout.strip().startswith("Z"), f"child {child_pid} survived SIGTERM to wrapper"
    finally:
        with suppress(Exception):
            proc.kill()
        if child_pid:
            with suppress(ProcessLookupError):
                os.kill(child_pid, signal.SIGKILL)


def test_timeout_cleanup_does_not_hang_on_retained_stdout_writer(tmp_path, monkeypatch):
    import importlib.machinery
    import importlib.util

    loader = importlib.machinery.SourceFileLoader("astra_exec_pipe_test", str(CLI))
    spec = importlib.util.spec_from_loader(loader.name, loader)
    mod = importlib.util.module_from_spec(spec)
    loader.exec_module(mod)

    r_fd, w_fd = os.pipe()
    extra_r = os.fdopen(r_fd, "r", encoding="utf-8", errors="replace")
    extra_w = os.fdopen(w_fd, "w", encoding="utf-8")
    r2, w2 = os.pipe()
    stderr_r = os.fdopen(r2, "r", encoding="utf-8")
    stderr_w = os.fdopen(w2, "w", encoding="utf-8")
    try:
        orig_popen = subprocess.Popen

        class FakePopen:
            def __init__(self, *a, **kw):
                self._p = orig_popen([sys.executable, "-c", "import time; time.sleep(5)"], start_new_session=True)
                self.pid = self._p.pid
                self.stdout = extra_r
                self.stderr = stderr_r

            def poll(self):
                return self._p.poll()

            def wait(self, timeout=None):
                return self._p.wait(timeout=timeout)

            @property
            def returncode(self):
                return self._p.returncode

        monkeypatch.setattr(mod.subprocess, "Popen", FakePopen)
        t0 = time.monotonic()
        code, _, err = mod._run_headless(["codex"], timeout=0.2)
        elapsed = time.monotonic() - t0
        assert code == 124
        assert "timed out" in err.lower()
        assert elapsed < 5.5, f"_run_headless hung ({elapsed:.1f}s) on retained writer"
    finally:
        with suppress(Exception):
            extra_w.close()
        with suppress(Exception):
            stderr_w.close()


def test_persistent_default_caps_and_live_max_compactions_cutoff(tmp_path):
    (tmp_path / "codex").write_text("""#!/usr/bin/env python3
import json, sys, time
for idx in range(5):
    print(json.dumps({"type": "item.completed", "item": {"type": "context_compaction", "id": f"c{idx}"}}), flush=True)
    time.sleep(0.05)
time.sleep(30)
""")
    os.chmod(tmp_path / "codex", 0o755)
    t0 = time.monotonic()
    data = invoke("--effort", "persistent", "--prompt", "long task")
    elapsed = time.monotonic() - t0
    assert data["status"] == "error"
    assert data["exit_code"] == 124
    assert "max_compactions (2)" in data["summary"]
    assert elapsed < 5.0

    # Explicit --max-compactions 0 disables the compaction cutoff.
    (tmp_path / "codex").write_text("""#!/usr/bin/env python3
import json
for idx in range(4):
    print(json.dumps({"type": "item.completed", "item": {"type": "context_compaction", "id": f"c{idx}"}}), flush=True)
print(json.dumps({"type": "item.completed", "item": {"type": "agent_message", "id": "m1", "phase": "final_answer", "text": "done"}}), flush=True)
""")
    os.chmod(tmp_path / "codex", 0o755)
    ok = invoke("--effort", "persistent", "--max-compactions", "0", "--prompt", "ok")
    assert ok["status"] == "ok" and ok["exit_code"] == 0 and ok["summary"] == "done"


@pytest.mark.parametrize("inherited", [None, "", "   ", " session:probe "])
def test_rex_session_forwarding(sibling, monkeypatch, inherited):
    if inherited is None:
        monkeypatch.delenv("REX_TRACK_SESSION", raising=False)
    else:
        monkeypatch.setenv("REX_TRACK_SESSION", inherited)
    invoke("--mode", "rex", "--prompt", "work", cli=sibling)
    cmd = calls()[0]["argv"]
    if inherited and inherited.strip():
        assert cmd[cmd.index("--session") + 1] == "session:probe"
    else:
        assert "--session" not in cmd


@pytest.mark.parametrize("flags,expected", [
    ([], ["--session", "session:neon"]),
    (["--session", "other"], ["--session", "other"]),
    (["--same-session"], ["--same-session"]),
    (["--new-session"], ["--new-session"]),
    (["--new-session", "--session", "job"], ["--new-session", "--session", "job"]),
])
def test_rex_session_placement(flags, expected):
    data = invoke("--mode", "rex", "--prompt", "work", "--dry-run", *flags, REX_TRACK_SESSION=" session:neon ")
    cmd = data["command"]
    start = cmd.index(expected[0])
    assert cmd[start:start + len(expected)] == expected
    assert cmd.count("--session") == expected.count("--session")


@pytest.mark.parametrize("flags", [("--new-session",), ("--session", "job")])
def test_conflicting_rex_sessions(flags):
    data = invoke("--mode", "rex", "--prompt", "work", "--same-session", *flags)
    assert data["exit_code"] != 0 and not Path("calls").exists()
