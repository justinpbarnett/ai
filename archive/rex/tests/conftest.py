"""Keep every Rex test off the caller's pane, mailbox, and configuration."""

import os
import subprocess
from pathlib import Path

import pytest


@pytest.fixture(autouse=True)
def isolated_rex(tmp_path):
    # Separate context survives tests that explicitly undo their own monkeypatch.
    with pytest.MonkeyPatch.context() as env:
        for key in tuple(os.environ):
            if key.startswith(("REX_", "GIT_")):
                env.delenv(key)
        env.setenv("HOME", str(tmp_path))
        env.setenv("CODEX_HOME", str(tmp_path / ".codex"))
        env.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
        env.setenv("REX_BUS_DB", str(tmp_path / "bus.db"))
        env.setenv("RUFF_CACHE_DIR", str(tmp_path / "ruff"))
        original = subprocess.Popen

        def guarded_popen(args, *pos, **kwargs):
            if isinstance(args, (tuple, list)) and Path(args[0]).name == "rex":
                assert list(args[1:3]) == ["config", "check"], "Mock Rex pane access in tests"
            return original(args, *pos, **kwargs)

        env.setattr(subprocess, "Popen", guarded_popen)
        yield
