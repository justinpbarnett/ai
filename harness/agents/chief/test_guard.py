"""Unit tests for chief/guard.py PreToolUse hook."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

GUARD_DIR = Path(__file__).resolve().parent
GUARD_SCRIPT = GUARD_DIR / "guard.py"

sys.path.insert(0, str(GUARD_DIR))
import guard  # noqa: E402


def _payload(
    name: str,
    args: dict[str, Any] | None = None,
    *,
    workspace_paths: list[str] | None = None,
    artifact_dir: str = "/var/artifacts/conv-123",
    cwd: str | None = None,
    transcript_path: str | None = None,
) -> dict[str, Any]:
    data: dict[str, Any] = {
        "hookEventName": "PreToolUse",
        "conversationId": "conv-123",
        "workspacePaths": (
            ["/workspace/project"] if workspace_paths is None else workspace_paths
        ),
        "artifactDirectoryPath": artifact_dir,
        "toolCall": {
            "id": "toolu_01",
            "name": name,
            "args": {} if args is None else args,
        },
    }
    if cwd is not None:
        data["cwd"] = cwd
    if transcript_path is not None:
        data["transcriptPath"] = transcript_path
    return data


def test_denies_run_command() -> None:
    res = guard.evaluate(_payload("run_command", {"CommandLine": "ls -la"}))
    assert res["decision"] == "deny"
    assert "worker" in res["reason"]
    assert "invoke_subagent" in res["reason"]


def test_denies_edit_file() -> None:
    res = guard.evaluate(
        _payload(
            "edit_file",
            {
                "Path": "/workspace/project/src/app.py",
                "Target": "a",
                "Replacement": "b",
            },
        )
    )
    assert res["decision"] == "deny"
    assert "worker" in res["reason"]


@pytest.mark.parametrize(
    "tool_name",
    [
        "invoke_subagent",
        "send_message",
        "manage_subagents",
        "define_subagent",
        "read_file",
        "ask_question",
        "update_steps",
        "schedule",
        "search_web",
        "run_workflow",
    ],
)
def test_allows_orchestration_and_readonly_tools(tool_name: str) -> None:
    res = guard.evaluate(_payload(tool_name, {}))
    assert res == {"decision": "allow"}


def test_write_file_allows_artifact_dir(tmp_path: Path) -> None:
    artifacts = tmp_path / "artifacts"
    target = artifacts / "flight-board.md"
    res = guard.evaluate(
        _payload(
            "write_file",
            {"Path": str(target), "Content": "# Flight Board"},
            workspace_paths=[str(tmp_path / "repo")],
            artifact_dir=str(artifacts),
        )
    )
    assert res == {"decision": "allow"}


def test_write_file_allows_workspace_tmp(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    target = repo / "tmp" / "draft-post.md"
    res = guard.evaluate(
        _payload(
            "write_file",
            {"Path": str(target), "Content": "draft"},
            workspace_paths=[str(repo)],
            artifact_dir=str(tmp_path / "artifacts"),
        )
    )
    assert res == {"decision": "allow"}


def test_write_file_allows_relative_workspace_tmp(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    res = guard.evaluate(
        _payload(
            "write_file",
            {"Path": "tmp/reply.md", "Content": "draft"},
            workspace_paths=[str(repo)],
            artifact_dir=str(tmp_path / "artifacts"),
            cwd=str(repo),
        )
    )
    assert res == {"decision": "allow"}


def test_write_file_allows_system_tmp() -> None:
    res = guard.evaluate(
        _payload(
            "write_file",
            {"Path": "/tmp/chief-draft.md", "Content": "draft"},
        )
    )
    assert res == {"decision": "allow"}


def test_write_file_denies_repo_source_file(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    target = repo / "src" / "main.py"
    res = guard.evaluate(
        _payload(
            "write_file",
            {"Path": str(target), "Content": "print(1)"},
            workspace_paths=[str(repo)],
            artifact_dir=str(tmp_path / "artifacts"),
        )
    )
    assert res["decision"] == "deny"
    assert "worker" in res["reason"]


@pytest.mark.parametrize(
    "evil_rel",
    [
        "tmp/../src/evil.py",
        "tmp/nested/../../src/evil.py",
        "tmp2/evil.py",
    ],
)
def test_write_file_denies_path_traversal_and_prefix_tricks(
    tmp_path: Path, evil_rel: str
) -> None:
    repo = tmp_path / "repo"
    target = f"{repo}/{evil_rel}"
    res = guard.evaluate(
        _payload(
            "write_file",
            {"Path": target, "Content": "boom"},
            workspace_paths=[str(repo)],
            artifact_dir=str(tmp_path / "artifacts"),
        )
    )
    assert res["decision"] == "deny"


def test_write_file_denies_relative_traversal(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    res = guard.evaluate(
        _payload(
            "write_file",
            {"Path": "tmp/../src/evil.py", "Content": "boom"},
            workspace_paths=[str(repo)],
            artifact_dir=str(tmp_path / "artifacts"),
            cwd=str(repo),
        )
    )
    assert res["decision"] == "deny"


def test_write_file_denies_system_tmp_traversal() -> None:
    res = guard.evaluate(
        _payload(
            "write_file",
            {"Path": "/tmp/../etc/evil.conf", "Content": "boom"},
        )
    )
    assert res["decision"] == "deny"


def test_write_file_denies_symlink_escape(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    tmp_dir = repo / "tmp"
    src_dir = repo / "src"
    tmp_dir.mkdir(parents=True)
    src_dir.mkdir(parents=True)
    escape = tmp_dir / "link_to_src"
    escape.symlink_to(src_dir)

    res = guard.evaluate(
        _payload(
            "write_file",
            {"Path": str(escape / "evil.py"), "Content": "boom"},
            workspace_paths=[str(repo)],
            artifact_dir=str(tmp_path / "artifacts"),
        )
    )
    assert res["decision"] == "deny"


def test_write_file_denies_missing_path() -> None:
    res = guard.evaluate(_payload("write_file", {"Content": "no path"}))
    assert res["decision"] == "deny"


def test_edit_file_allows_artifact_dir_and_tmp(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    artifacts = tmp_path / "artifacts"
    for path in (
        str(artifacts / "flight-board.md"),
        str(repo / "tmp" / "draft.md"),
        "tmp/draft.md",
        "/tmp/chief-draft.md",
    ):
        res = guard.evaluate(
            _payload(
                "edit_file",
                {"Path": path, "Target": "old", "Replacement": "new"},
                workspace_paths=[str(repo)],
                artifact_dir=str(artifacts),
                cwd=str(repo),
            )
        )
        assert res == {"decision": "allow"}, f"expected allow for {path}"


def test_edit_file_denies_traversal_symlink_and_missing_path(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    tmp_dir = repo / "tmp"
    src_dir = repo / "src"
    tmp_dir.mkdir(parents=True)
    src_dir.mkdir(parents=True)
    escape = tmp_dir / "link_to_src"
    escape.symlink_to(src_dir)

    for args in (
        {"Target": "a", "Replacement": "b"},
        {"Path": f"{repo}/tmp/../src/evil.py", "Target": "a", "Replacement": "b"},
        {"Path": "/tmp/../etc/evil.conf", "Target": "a", "Replacement": "b"},
        {"Path": str(escape / "evil.py"), "Target": "a", "Replacement": "b"},
    ):
        res = guard.evaluate(
            _payload(
                "edit_file",
                args,
                workspace_paths=[str(repo)],
                artifact_dir=str(tmp_path / "artifacts"),
                cwd=str(repo),
            )
        )
        assert res["decision"] == "deny", f"expected deny for {args}"


def test_worker_agent_does_not_hardcode_model() -> None:
    """Prevent hardcoded frontmatter `model:` from overriding invoke_subagent Model."""
    worker_md = (GUARD_DIR.parent / "worker" / "agent.md").read_text(encoding="utf-8")
    frontmatter = worker_md.split("---", 2)[1]
    assert not any(
        line.strip().startswith("model:") for line in frontmatter.splitlines()
    )


def test_agents_dir_has_no_personal_machine_paths() -> None:
    """Block personal home directory paths from leaking into public agent configs."""
    agents_root = GUARD_DIR.parent
    for path in agents_root.rglob("*"):
        if not path.is_file() or "__pycache__" in path.parts or path.name == "test_guard.py":
            continue
        text = path.read_text(encoding="utf-8", errors="ignore")
        assert "/Users/" not in text, f"Personal macOS path found in {path}"
        assert "/home/" not in text, f"Personal Linux path found in {path}"


def test_allows_when_transcript_belongs_to_spawned_subagent(tmp_path: Path) -> None:
    transcript = tmp_path / "transcript.jsonl"
    transcript.write_text(
        json.dumps(
            {
                "step_index": 0,
                "source": "SYSTEM",
                "type": "SYSTEM_MESSAGE",
                "content": (
                    "<SYSTEM_MESSAGE>\n[Message] timestamp=2026-01-01T00:00:00Z "
                    "sender=parent-uuid priority=MESSAGE_PRIORITY_HIGH content=Do work"
                ),
            }
        )
        + "\n",
        encoding="utf-8",
    )
    res = guard.evaluate(
        _payload(
            "run_command",
            {"CommandLine": "pytest"},
            transcript_path=str(transcript),
        )
    )
    assert res == {"decision": "allow"}


def test_denies_when_transcript_belongs_to_chief_user_session(tmp_path: Path) -> None:
    transcript = tmp_path / "transcript.jsonl"
    transcript.write_text(
        json.dumps(
            {
                "step_index": 0,
                "source": "USER",
                "type": "USER_INPUT",
                "content": "Run pytest",
            }
        )
        + "\n",
        encoding="utf-8",
    )
    res = guard.evaluate(
        _payload(
            "run_command",
            {"CommandLine": "pytest"},
            transcript_path=str(transcript),
        )
    )
    assert res["decision"] == "deny"


def test_cli_stdin_stdout_smoke() -> None:
    payload = _payload("run_command", {"CommandLine": "echo hi"})
    proc = subprocess.run(
        ["sh", "-c", "python3 ./guard.py"],
        cwd=str(GUARD_DIR),
        input=json.dumps(payload),
        text=True,
        capture_output=True,
        check=True,
    )
    out = json.loads(proc.stdout)
    assert out["decision"] == "deny"
    assert "worker" in out["reason"]


def test_cli_malformed_json_fails_closed() -> None:
    proc = subprocess.run(
        ["sh", "-c", "python3 ./guard.py"],
        cwd=str(GUARD_DIR),
        input="{not valid json",
        text=True,
        capture_output=True,
        check=True,
    )
    out = json.loads(proc.stdout)
    assert out["decision"] == "deny"
