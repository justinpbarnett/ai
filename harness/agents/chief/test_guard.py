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


@pytest.mark.parametrize(
    "rel_path",
    [
        "tmp/gh_issue.txt",
        "tmp/myissue.txt",
        "tmp/pr_body.md",
        "tmp/pr-12.md",
        "tmp/draft.md",
        "tmp/advisory-rce.md",
        "tmp/email_alice.txt",
        "tmp/reply.md",
        "tmp/comment.md",
        "tmp/oss-walkthrough/step1.md",
    ],
)
@pytest.mark.parametrize(
    "bad_content",
    [
        "Fix bug \u2014 safely.",
        "Supports 2025\u20132026.",
        "Fix bug \u2015 safely.",
        "Uses \u201cplain\u201d quotes.",
        "Check it\u2019s safe.",
        "Wait\u2026 retry.",
        "Check\u00a0spacing.",
        "Fixes bug - which avoids crashes.",
        "Word -- another thought.",
    ],
)
def test_write_file_denies_ai_tell_typography_in_outbound_drafts(
    tmp_path: Path,
    rel_path: str,
    bad_content: str,
) -> None:
    repo = tmp_path / "repo"
    res = guard.evaluate(
        _payload(
            "write_file",
            {"Path": str(repo / rel_path), "Content": bad_content},
            workspace_paths=[str(repo)],
            artifact_dir=str(tmp_path / "artifacts"),
        )
    )
    assert res["decision"] == "deny"
    assert "AI_TELL_TYPOGRAPHY" in res["reason"]


def test_write_file_denies_ste_offenders_in_outbound_technical_drafts(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    res = guard.evaluate(
        _payload(
            "write_file",
            {
                "Path": str(repo / "tmp" / "gh_issue.txt"),
                "Content": "Utilize the flag. It's ensured that requests are handled.",
            },
            workspace_paths=[str(repo)],
            artifact_dir=str(tmp_path / "artifacts"),
        )
    )
    assert res["decision"] == "deny"
    assert "STE_LINT_FAILED" in res["reason"]
    assert "to-ste" in res["reason"]


def test_write_file_allows_clean_ste_and_code_blocks_in_outbound_drafts(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    clean_body = (
        "# fix(cli): honor --tool filter and --ensure-clean in interactive mode\n\n"
        "Passes non-zero exit codes on issue-first builds.\n\n"
        "- run `go test -v -race ./...` and `a - b`\n"
        "  - verify `foo \u2014 bar` and a -> b\n\n"
        "---\n\n"
        "```bash\n"
        "echo \"upstream log \u2014 \u201cquoted\u201d - raw\"\n"
        "git commit -s -m \"fix: ok\"\n"
        "```\n\n"
        "```diff\n"
        "-# upstream comment \u2014 \u201cquoted\u201d - raw\n"
        "```\n\n"
        "```text\n"
        "# pasted output \u2014 \u201cquoted\u201d - raw\n"
        "```\n"
    )
    res = guard.evaluate(
        _payload(
            "write_file",
            {"Path": str(repo / "tmp" / "pr_body.md"), "Content": clean_body},
            workspace_paths=[str(repo)],
            artifact_dir=str(tmp_path / "artifacts"),
        )
    )
    assert res == {"decision": "allow"}


def test_edit_file_validates_post_edit_outbound_draft_text(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    draft_path = repo / "tmp" / "issue_draft.md"
    draft_path.parent.mkdir(parents=True)
    draft_path.write_text("Fix bug \u2014 avoids crash.\n", encoding="utf-8")

    # Introducing another dash keeps failing.
    bad_edit = guard.evaluate(
        _payload(
            "edit_file",
            {
                "Path": str(draft_path),
                "Target": "\u2014 avoids crash.",
                "Replacement": "- which avoids crash.",
            },
            workspace_paths=[str(repo)],
            artifact_dir=str(tmp_path / "artifacts"),
        )
    )
    assert bad_edit["decision"] == "deny"
    assert "AI_TELL_TYPOGRAPHY" in bad_edit["reason"]

    # Fixing the dash to clean ASCII STE passes.
    good_edit = guard.evaluate(
        _payload(
            "edit_file",
            {
                "Path": str(draft_path),
                "Target": "Fix bug \u2014 avoids crash.",
                "Replacement": "Fixes the crash cleanly.",
            },
            workspace_paths=[str(repo)],
            artifact_dir=str(tmp_path / "artifacts"),
        )
    )
    assert good_edit == {"decision": "allow"}


def test_social_drafts_block_typography_but_allow_casual_contractions(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    ok_social = guard.evaluate(
        _payload(
            "write_file",
            {"Path": str(repo / "tmp" / "x-post.md"), "Content": "It's live with --tool support."},
            workspace_paths=[str(repo)],
            artifact_dir=str(tmp_path / "artifacts"),
        )
    )
    assert ok_social == {"decision": "allow"}

    bad_social = guard.evaluate(
        _payload(
            "write_file",
            {"Path": str(repo / "tmp" / "dm-alice.txt"), "Content": "Hey \u2014 quick check."},
            workspace_paths=[str(repo)],
            artifact_dir=str(tmp_path / "artifacts"),
        )
    )
    assert bad_social["decision"] == "deny"
    assert "AI_TELL_TYPOGRAPHY" in bad_social["reason"]


def test_non_outbound_tmp_scratch_and_artifacts_stay_unaffected(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    artifacts = tmp_path / "artifacts"
    for rel_path, content in [
        ("tmp/notes.md", "Scratch note \u2014 internal only; don't block."),
        ("tmp/scratch.txt", "Word -- raw scratch"),
        ("tmp/issue.json", '{"title": "Raw \u2014 JSON payload"}'),
        ("tmp/pr.diff", "--- a/x\n+++ b/x\n+// \u2014 upstream"),
        ("tmp/run.log", "ERROR \u2014 trace"),
    ]:
        res = guard.evaluate(
            _payload(
                "write_file",
                {"Path": str(repo / rel_path), "Content": content},
                workspace_paths=[str(repo)],
                artifact_dir=str(artifacts),
            )
        )
        assert res == {"decision": "allow"}, f"unexpected deny for {rel_path}: {res}"

    art_res = guard.evaluate(
        _payload(
            "write_file",
            {"Path": str(artifacts / "flight-board.md"), "Content": "Status \u2014 active"},
            workspace_paths=[str(repo)],
            artifact_dir=str(artifacts),
        )
    )
    assert art_res == {"decision": "allow"}


def test_outbound_technical_draft_fails_closed_if_ste_lint_missing(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    repo = tmp_path / "repo"
    monkeypatch.setenv("STE_LINT_SCRIPT", str(tmp_path / "missing_ste_lint.py"))
    res = guard.evaluate(
        _payload(
            "write_file",
            {"Path": str(repo / "tmp" / "gh_issue.txt"), "Content": "Clean short line."},
            workspace_paths=[str(repo)],
            artifact_dir=str(tmp_path / "artifacts"),
        )
    )
    assert res["decision"] == "deny"
    assert "STE_LINT_UNAVAILABLE" in res["reason"]


def test_shared_outbound_prose_hygiene_and_no_duplicate_guard() -> None:
    """Bug-class guard: guard.py and contribute_gate.py must share harness/lib/outbound_prose.py."""
    repo_root = GUARD_DIR.parents[2]
    shared_path = repo_root / "harness" / "lib" / "outbound_prose.py"
    assert shared_path.is_file()
    shared_src = shared_path.read_text(encoding="utf-8")
    assert "/Users/" not in shared_src
    assert "/home/" not in shared_src

    gate_src = (repo_root / "skills" / "contribute" / "scripts" / "contribute_gate.py").read_text(
        encoding="utf-8"
    )
    guard_src = GUARD_SCRIPT.read_text(encoding="utf-8")
    assert "outbound_prose" in gate_src and "outbound_prose" in guard_src
    assert "PROSE_DASH_CLAUSE" not in gate_src and "PROSE_DASH_CLAUSE" not in guard_src


@pytest.mark.parametrize("route,paths", [
    ("comment", ["pr-comment.md", "jira-reply.txt", "slack/comment.md", "email_reply.rst"]),
    ("slack", ["slack-email.txt", "dm-pr.md", "DM2.md"]),
    ("email", ["mail-jira.txt", "pr_email.md"]),
    ("pr", ["pr", "pr_body.md", "pr-body.md", "prbody.md", "pr-issue.md", "pr_124.md"]),
    ("ticket", ["ticket.md", "jira.md", "issue.md", "myissue.txt", "gh_issue.md", "jira-tweet.md"]),
    ("social", ["x-post.md", "tweet.md", "linkedin.md", "xpost.md", "post.md"]),
    ("technical", ["draft-post.md", "advisory.md", "bounty.md", "report.md", "announcement.md",
                   "changelog.md", "message.md", "outreach.md", "release-note.md", "oss-walkthrough/x.md"]),
    (None, ["post-mortem.md", "post_run.md", "post-run.md", "issue.json", "notes.md", "artifacts/pr.md"]),
])
def test_outbound_route_priority(tmp_path, route, paths):
    root = tmp_path / "tmp"
    classify = guard.outbound_prose.classify_outbound_channel
    for path in paths:
        assert classify(root / path, [root], root / "artifacts") == route, path
        assert classify(tmp_path / path, [root]) is None


def test_workspace_name_does_not_override_channel_in_system_tmp(tmp_path):
    root = tmp_path / "reply-project" / "tmp"
    classify = guard.outbound_prose.classify_outbound_channel
    assert classify(root / "pr.md", [tmp_path, root]) == "pr"
    assert classify(root / "notes.md", [tmp_path, root]) is None


def _write_draft(filename, text):
    return guard.evaluate(_payload("write_file", {"Path": f"tmp/{filename}", "Content": text}))


@pytest.mark.parametrize("filename,channel,text,rule", [
    ("pr-comment.md", "comment", "One. Two. Three. Four.", "SENTENCE_BUDGET"),
    ("jira-reply.md", "comment", "next " * 56, "WORD_BUDGET"),
    ("dm.txt", "slack", "- A\n- B\n- C", "BULLET_WALL"),
    ("slack.md", "slack", "Certainly!", "AI_FILLER"),
    ("email.md", "email", "One.\n\nTwo.\n\nThree.", "PARAGRAPH_BUDGET"),
    ("mail.md", "email", "- **Note:** Yes", "INLINE_HEADER_BULLET"),
    ("pr-12.md", "pr", "It's ready.", "STE_LINT_FAILED"),
    ("jira.txt", "ticket", "It's ready.", "STE_LINT_FAILED"),
    ("issue.md", "ticket", "A pivotal fix.", "AI_SLOP"),
])
def test_channel_denial_points_to_lint_command(filename, channel, text, rule):
    result = _write_draft(filename, text)
    assert result["decision"] == "deny"
    assert "OUTBOUND_LINT_FAILED" in result["reason"]
    assert f"outbound-lint --channel {channel}" in result["reason"]
    assert rule in result["reason"]
    if rule == "STE_LINT_FAILED":
        assert "/to-ste" in result["reason"]


def test_channel_gate_order_and_ste_scope(tmp_path, monkeypatch):
    monkeypatch.setenv("STE_LINT_SCRIPT", str(tmp_path / "missing.py"))
    for filename in ("pr-reply.md", "jira-comment.md", "slack.md", "dm.md", "email.md", "tweet.md"):
        assert _write_draft(filename, "I'll check it.") == {"decision": "allow"}
    for filename in ("draft-post.md", "report.md", "pr.md", "ticket.md"):
        assert "STE_LINT_UNAVAILABLE" in _write_draft(filename, "Check it.")["reason"]
    for filename in ("x-post.md", "message.md", "oss-walkthrough/intro.md"):
        reason = _write_draft(filename, "Let's delve.")["reason"]
        assert "OUTBOUND_LINT_FAILED" in reason and "AI_SLOP" in reason
        assert "STE_LINT_UNAVAILABLE" not in reason
    reason = _write_draft("pr.md", "Delve \u2014 now.")["reason"]
    assert reason.startswith("AI_TELL_TYPOGRAPHY in outbound draft")
    assert "outbound-lint --channel pr" in reason
    assert "STE_LINT_UNAVAILABLE" not in reason


def test_channel_budget_uses_complete_draft_for_append_and_edit(tmp_path):
    draft = tmp_path / "tmp" / "comment.md"
    draft.parent.mkdir()
    draft.write_text("One. Two. Three.")
    for name, args in [
        ("write_file", {"Content": "Four.", "Append": True}),
        ("edit_file", {"Target": "Three.", "Replacement": "Three. Four."}),
    ]:
        result = guard.evaluate(_payload(name, {"Path": str(draft), **args}, workspace_paths=[str(tmp_path)]))
        assert result["decision"] == "deny"
        assert "SENTENCE_BUDGET" in result["reason"]
