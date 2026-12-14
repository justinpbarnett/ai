"""Synthetic Git history for worktree and diff tests."""

import subprocess
from pathlib import Path


def snapshot_index(repo: Path, message: str = "init") -> None:
    assert repo.resolve().is_relative_to(Path.home().resolve())
    assert (repo / ".git").is_dir()

    def git(*args, data=None):
        return subprocess.check_output(["git", *args], cwd=repo, input=data, text=True).strip()

    tree = git("write-tree")
    parent = git("rev-parse", "--verify", "HEAD") if message != "init" else ""
    identity = "Tester <test@example.com> 1700000000 +0000"
    content = f"tree {tree}\n" + (f"parent {parent}\n" if parent else "")
    content += f"author {identity}\ncommitter {identity}\n\n{message}\n"
    git("update-ref", "HEAD", git("hash-object", "-w", "-t", "commit", "--stdin", data=content))
