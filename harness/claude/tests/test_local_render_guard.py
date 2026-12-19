"""Exercise the Claude PreToolUse wire contract for local renderer launches."""

import json
import os
import re
import subprocess
import sys
from pathlib import Path

import pytest

CLAUDE_DIR = Path(__file__).resolve().parent.parent
GUARD_SCRIPT = CLAUDE_DIR / "hooks" / "local_render_guard.py"
SETTINGS = CLAUDE_DIR / "settings.json"
GODOT = "/Applications/Godot.app/Contents/MacOS/Godot"
BLENDER = "/Applications/Blender.app/Contents/MacOS/Blender"


def invoke(command, tool="Bash", *, argv=None, force=True, cwd=None):
    env = os.environ.copy()
    env.pop("LOCAL_RENDER_GUARD_FORCE_DARWIN", None)
    if force:
        env["LOCAL_RENDER_GUARD_FORCE_DARWIN"] = "1"
    payload = {"tool_name": tool, "tool_input": {"command": command}}
    if cwd:
        payload["cwd"] = cwd
    result = subprocess.run(
        argv or [sys.executable, str(GUARD_SCRIPT)],
        input=json.dumps(payload), text=True, capture_output=True, env=env,
    )
    assert result.returncode == 0, (result.stderr, result.stdout)
    assert not result.stderr
    if not result.stdout:
        return True
    output = json.loads(result.stdout)["hookSpecificOutput"]
    assert output["hookEventName"] == "PreToolUse"
    assert output["permissionDecision"] == "deny"
    reason = output["permissionDecisionReason"]
    for phrase in ("omarchy", "bash tools/omarchy_probe.sh", "~/.local/bin/probe",
                   "PROBE_INTERACTIVE_PLAYTEST=1", "Justin"):
        assert phrase in reason
    return False


@pytest.mark.parametrize("command", [
    f"{GODOT} --version",
    "/opt/homebrew/bin/godot --headless",
    "env FOO=1 /opt/homebrew/bin/godot",
    f"bash -c '{GODOT}'",
    f"{BLENDER} --background",
    "/opt/homebrew/bin/blender --version",
    "open -a Godot",
    'open -na "Blender.app"',
    "open /Applications/Godot.app",
    "open -a /Applications/Blender.app",
    "/usr/bin/open -a bLeNdEr --args --background",
    "echo ok && /opt/homebrew/bin/godot --version",
    'eval "/opt/homebrew/bin/godot"',
    "$(/opt/homebrew/bin/godot --version)",
    f"echo '{GODOT}",
    'echo "/opt/homebrew/bin/blender',
    "echo ok || (FOO=1 command nohup /OPT/homebrew/./bin/Godot)",
    "echo foo | xargs -n 1 /opt/homebrew/Caskroom/blender/4/bin/render",
    "time sudo -u someone /Applications/BLENDER.APP/Contents/helper",
    r"exec /Applications/Go\dot.app/Contents/helper",
    "builtin eval 'sh -c \"open -a Godot.app\"'",
    "echo ok; zsh -lc 'open -a Blender'",
    "echo ok # comment\n/opt/homebrew/bin/../bin/blender",
    'printf "%s" "`open -a Godot`"',
    "cat <<EOF\n$(open -a Blender)\nEOF",
    "cd /opt/homebrew/bin && ./godot",
])
def test_denies(command):
    assert not invoke(command)


@pytest.mark.parametrize("command", [
    "bash tools/omarchy_probe.sh test",
    "./tools/omarchy_probe.sh test",
    "ssh omarchy '/opt/homebrew/bin/godot --version'",
    "PROBE_INTERACTIVE_PLAYTEST=1 probe",
    "probe --help",
    'grep -rn "/Applications/Godot.app" docs/',
    'rg "/opt/homebrew/bin/godot" .',
    'echo "/opt/homebrew/bin/blender"',
    "command -v /opt/homebrew/bin/godot",
    "command -V /opt/homebrew/bin/blender",
    "git diff",
    f"cat <<'EOF'\n$({GODOT})\nEOF",
    f"cat <<EOF\n{BLENDER}\nEOF",
    f"printf '%s' '$({GODOT})' # {BLENDER}",
    "open -a TextEdit --args -a Blender",
    "open /Applications/Godot.app.backup",
    "python3 script.py /opt/homebrew/bin/godot",
    "ls /opt/homebrew/Caskroom/blender/",
])
def test_allows(command):
    assert invoke(command)


def test_relative_path():
    assert not invoke("./blender", cwd="/opt/homebrew/bin")


def test_read():
    assert invoke(GODOT, "Read")


def test_non_darwin(monkeypatch):
    monkeypatch.setenv("PYTHONPATH", str(GUARD_SCRIPT.parent))
    code = "import runpy, sys; sys.platform = 'linux'; runpy.run_path(sys.argv[1], run_name='__main__')"
    assert invoke(GODOT, argv=[sys.executable, "-c", code, str(GUARD_SCRIPT)], force=False)


def test_settings_json_registers_local_render_guard(tmp_path, monkeypatch):
    source = GUARD_SCRIPT.read_text()
    assert source.splitlines()[0] == "#!/usr/bin/env python3"
    assert GUARD_SCRIPT.stat().st_mode & 0o777 == 0o755
    settings = SETTINGS.read_text()
    assert not re.search(r"/(?:Users|home)/", source)
    hooks = next(entry["hooks"] for entry in json.loads(settings)["hooks"]["PreToolUse"]
                 if entry["matcher"] == "Bash")
    hook = hooks[1]
    assert hook["type"] == "command"
    assert hook["timeout"] == 10
    command = hook["command"]
    assert not re.search(r"/(?:Users|home)/", command)
    assert command == hooks[0]["command"].replace("git_egress_guard", "local_render_guard")
    assert 'realpath "$HOME/.claude/settings.json"' in command
    assert not re.search(r"\|\|\s*true\b", command)
    monkeypatch.setenv("HOME", str(tmp_path))
    claude = tmp_path / ".claude"
    claude.mkdir()
    (claude / "settings.json").symlink_to(SETTINGS)
    assert not invoke(GODOT, argv=["sh", "-c", command])
