"""Exercise /ship with real Git worktrees and a recording reviewer."""

from __future__ import annotations

import hashlib
import json
import subprocess
import sys
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "ship_review.py"


def git(repo, *args):
    return subprocess.check_output(["git", *args], cwd=repo, timeout=10)


def run(repo, *args, code=0):
    result = subprocess.run(
        [sys.executable, SCRIPT, *args],
        cwd=repo,
        capture_output=True,
        text=True,
        timeout=15,
    )
    assert result.returncode == code, (result.stdout, result.stderr)
    return result


@pytest.fixture
def repo(tmp_path):
    root = tmp_path / "sample project"
    root.mkdir()
    git(root, "init", "-q")
    git(root, "config", "user.name", "Test")
    git(root, "config", "user.email", "test@example.invalid")
    (root / "main.py").write_text("original\n")
    (root / ".gitignore").write_text("*.ignored\n")
    git(root, "add", "--", ".gitignore", "main.py")
    git(root, "commit", "-qm", "original")
    reviewer = tmp_path / "fake reviewer"
    reviewer.write_text(
        """#!/usr/bin/env python3
import json, pathlib, sys
root = pathlib.Path(__file__).parent
(root / "received.diff").write_bytes(sys.stdin.buffer.read())
(root / "received.args").write_text(json.dumps(sys.argv))
if (root / "change-during-review").exists():
    with open("main.py", "a") as f:
        f.write("newer")
if (root / "bad-verdict").exists():
    print((root / "bad-verdict").read_text())
    sys.exit(0)
ready = not (root / "block").exists()
print(json.dumps({"high_bugs": [], "medium_bugs": [], "overall_score_0_to_10": 9, "ship_ready": ready}))
"""
    )
    reviewer.chmod(0o755)
    return root


def review(repo, base, *paths, gate="true", repair=0, dry=False, code=0):
    return run(
        repo,
        "review",
        "--base",
        base,
        "--gate-cmd",
        gate,
        "--out",
        repo.parent / "report.json",
        "--claude-bin",
        repo.parent / "fake reviewer",
        "--repair-round",
        str(repair),
        *(["--dry-run"] if dry else []),
        "--",
        *paths,
        code=code,
    )


def test_initial_commit_and_later_repair_share_the_original_base(repo):
    start = run(repo, "start").stdout.strip()
    assert start == git(repo, "rev-parse", "HEAD").decode().strip()
    (repo / "main.py").write_text("first milestone\n")
    git(repo, "commit", "-qam", "milestone")
    block = repo.parent / "block"
    block.touch()
    initial = json.loads(review(repo, start, "main.py", code=3).stdout)
    assert initial["base"] == start
    assert b"+first milestone" in (repo.parent / "received.diff").read_bytes()
    block.unlink()
    (repo / "fix.py").write_text("repair\n")
    git(repo, "add", "fix.py")
    git(repo, "commit", "-qm", "repair")
    final = json.loads(review(repo, start, "main.py", "fix.py", repair=1).stdout)
    assert final["base"] == start and final["status"] == "ship_ready"
    assert final["proof_receipt"] != initial["proof_receipt"]
    patch = (repo.parent / "received.diff").read_bytes()
    assert b"+first milestone" in patch and b"+repair" in patch
    assert run(repo, "start", "--base", "HEAD~2").stdout.strip() == start


def test_reviewed_patch_recreates_committed_and_pending_implementation(repo):
    start = run(repo, "start").stdout.strip()
    (repo / "main.py").write_text("committed\n")
    git(repo, "commit", "-qam", "milestone")
    (repo / "main.py").write_text("committed\npending\n")
    (repo / "checks.py").write_text("new regression check\n")
    review(repo, start, "main.py", "checks.py")
    rebuilt = repo.parent / "replay"
    git(repo, "worktree", "add", "--detach", str(rebuilt), start)
    git(rebuilt, "apply", str(repo.parent / "received.diff"))
    for path in ("main.py", "checks.py"):
        assert (rebuilt / path).read_bytes() == (repo / path).read_bytes()


def test_scoped_review_includes_only_intended_project_files_without_staging(repo):
    base = git(repo, "rev-parse", "HEAD").decode().strip()
    (repo / "main.py").write_text("staged edit\n")
    git(repo, "add", "main.py")
    (repo / "main.py").write_text("working version\n")
    (repo / "staged.py").write_text("new in index\n")
    git(repo, "add", "staged.py")
    (repo / "new [1].py").write_bytes(b"first line\r\nsecond line\r\n")
    for item in ("new 1.py", "notes.txt", "creds.ignored", ".env", ".build-from-spec/PROGRESS.md"):
        path = repo / item
        path.parent.mkdir(exist_ok=True)
        path.write_text("PRIVATE\n")
    (repo / "unrelated.py").write_text("STAGED-ELSEWHERE\n")
    git(repo, "add", "unrelated.py")
    scope = ["main.py", "staged.py", "./new [1].py"]
    state = git(repo, "status", "--porcelain=v1", "-z")
    index = (repo / ".git/index").read_bytes()
    preview = json.loads(review(repo, base, *scope, dry=True, gate="false").stdout)
    assert not (repo.parent / "received.diff").exists()
    report = json.loads(review(repo, base, *scope).stdout)
    patch = (repo.parent / "received.diff").read_bytes()
    assert b"+first line" in patch and b"+working version" in patch and b"+new in index" in patch
    assert b"PRIVATE" not in patch and b"STAGED-ELSEWHERE" not in patch
    assert set(preview["files"]) == set(report["files"]) == {"main.py", "staged.py", "new [1].py"}
    assert preview["claude_cmd"] == json.loads((repo.parent / "received.args").read_text())
    assert hashlib.sha256(patch).hexdigest() == preview["diff_sha256"] == report["diff_sha256"]
    assert len(patch) == report["diff_bytes"]
    assert (repo / ".git/index").read_bytes() == index
    assert git(repo, "status", "--porcelain=v1", "-z") == state


def test_untracked_only_and_changed_content(repo):
    (repo / "brand new").write_text("v1\n")
    first = json.loads(review(repo, "HEAD", "brand new").stdout)
    assert b"+v1" in (repo.parent / "received.diff").read_bytes()
    (repo / "brand new").write_text("v2\n")
    second = json.loads(review(repo, "HEAD", "brand new").stdout)
    assert first["proof_receipt"] != second["proof_receipt"]
    assert git(repo, "ls-files", "brand new") == b""


@pytest.mark.parametrize("scope", [(), (".",)])
def test_ambiguous_untracked_scope_stops_before_review(repo, scope):
    (repo / "main.py").write_text("edit\n")
    (repo / "unrelated").write_text("private notes")
    failure = review(repo, "HEAD", *scope, code=2)
    assert "untracked" in failure.stderr.lower()
    assert not (repo.parent / "received.diff").exists()


def test_unborn_repo_uses_empty_tree_and_never_creates_real_index(repo):
    fresh = repo.parent / "fresh"
    fresh.mkdir()
    git(fresh, "init", "-q")
    start = run(fresh, "start").stdout.strip()
    (fresh / "only.py").write_text("new project\n")
    preview = json.loads(review(fresh, start, "only.py", dry=True).stdout)
    assert preview["diff_bytes"] > 0
    assert not (fresh / ".git/index").exists()
    git(fresh, "add", "only.py")
    git(fresh, "-c", "user.name=Test", "-c", "user.email=t@example.invalid", "commit", "-qm", "initial")
    assert json.loads(review(fresh, start, "only.py").stdout)["diff_sha256"] == preview["diff_sha256"]


def test_changed_during_gate_cannot_ship(repo):
    (repo / "main.py").write_text("candidate\n")
    review(repo, "HEAD", "main.py", gate="echo gate-change >> main.py", code=2)
    assert not (repo.parent / "received.diff").exists()


def test_changed_during_reviewer_cannot_ship(repo):
    (repo / "main.py").write_text("candidate\n")
    review(repo, "HEAD", "main.py")
    (repo.parent / "change-during-review").touch()
    review(repo, "HEAD", "main.py", code=2)
    assert (repo.parent / "received.diff").exists()
    report = json.loads((repo.parent / "report.json").read_text())
    assert report["status"] == "review_failed" and "proof_receipt" not in report


def test_last_review_escalates_without_requesting_a_second_repair(repo):
    (repo / "main.py").write_text("patch\n")
    (repo.parent / "block").touch()
    report = json.loads(review(repo, "HEAD", "main.py", repair=1, code=4).stdout)
    assert report["status"] == "escalate" and report["repair_round"] == 1
    assert report["repair_brief"] is None and not report["ship_ready"]
    assert not (repo.parent / "report.repair.md").exists()


@pytest.mark.parametrize(
    "verdict",
    [
        {"high_bugs": [], "ship_ready": True},
        {"high_bugs": [], "medium_bugs": [], "ship_ready": "false", "overall_score_0_to_10": 9},
        {"high_bugs": None, "medium_bugs": [], "ship_ready": True, "overall_score_0_to_10": 9},
    ],
)
def test_invalid_reviewer_data_cannot_approve(repo, verdict):
    (repo / "main.py").write_text("candidate\n")
    (repo.parent / "bad-verdict").write_text(json.dumps(verdict))
    report = json.loads(review(repo, "HEAD", "main.py", code=2).stdout)
    assert report["status"] == "review_failed" and "proof_receipt" not in report


def test_linked_worktree_includes_deletions_odd_names_and_symlinks(repo):
    linked = repo.parent / "linked"
    git(repo, "worktree", "add", "--detach", str(linked), "HEAD")
    start = run(linked, "start").stdout.strip()
    (linked / "main.py").rename(linked / "--new\nname.py")
    (linked / "local.txt").write_text("private content")
    (linked / "link").symlink_to("local.txt")
    scope = ["main.py", "--new\nname.py", "link"]
    before = git(linked, "status", "--porcelain", "-z")
    report = json.loads(review(linked, start, *scope).stdout)
    patch = (linked.parent / "received.diff").read_bytes()
    assert set(report["files"]) == set(scope)
    assert b"-original" in patch and b"+original" in patch
    assert b"+local.txt" in patch and b"private content" not in patch
    assert git(linked, "status", "--porcelain", "-z") == before
    assert git(repo, "status", "--porcelain") == b""


def test_explicit_base_is_required_and_invalid_ref_does_not_fall_back_to_head(repo):
    assert not run(repo, "start", "--base", "nonexistent", code=2).stdout
    run(repo, "review", "--gate-cmd", "true", "--out", "ignored.json", code=2)
    assert not (repo / "ignored.json").exists()
