"""Unit tests for skills/fuzz/scripts/fuzz_proof.py."""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

_SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "fuzz_proof.py"
_SPEC = importlib.util.spec_from_file_location("fuzz_proof", _SCRIPT)
assert _SPEC and _SPEC.loader
fuzz_proof = importlib.util.module_from_spec(_SPEC)
sys.modules["fuzz_proof"] = fuzz_proof
_SPEC.loader.exec_module(fuzz_proof)


def test_build_fanout_sweep_cmd_wires_axes_waves_blackboard_and_disprover() -> None:
    cmd = fuzz_proof.build_fanout_sweep_cmd(
        globs=["src/**/*.py"],
        panel="diverse-3",
        waves=2,
        blackboard_limit=12,
        budget_usd=0.20,
    )
    assert "map" in cmd
    assert "--panel" in cmd and "diverse-3" in cmd
    assert "--disprove-model" in cmd and "auto" in cmd
    assert "--waves" in cmd and "2" in cmd
    assert "--blackboard-limit" in cmd and "12" in cmd
    assert any(c.endswith("AXES.md") for c in cmd)


def test_build_fuzz_receipt_passes_and_fails_on_missing_guard_or_red_gate(tmp_path: Path) -> None:
    guard_f = tmp_path / "test_guard.py"
    guard_f.write_text("def test_invariant(): assert True\n", encoding="utf-8")

    ok_rec = fuzz_proof.build_fuzz_receipt(
        repo=tmp_path,
        baseline="",
        repro_cmd="true",
        gate_cmd="true",
        guard_files=["test_guard.py"],
        runner=lambda cmd, cwd: {"cmd": cmd, "exit_code": 0, "ok": True, "output_tail": "ok"},
    )
    assert ok_rec["verified"] is True
    assert "test_guard.py" in ok_rec["guard_files_sha256"]
    assert len(ok_rec["receipt_sha256"]) == 64

    fail_guard = fuzz_proof.build_fuzz_receipt(
        repo=tmp_path,
        baseline="",
        repro_cmd="true",
        gate_cmd="true",
        guard_files=["missing_guard.py"],
        runner=lambda cmd, cwd: {"cmd": cmd, "exit_code": 0, "ok": True, "output_tail": "ok"},
    )
    assert fail_guard["verified"] is False
    assert fail_guard["missing_guard_files"] == ["missing_guard.py"]

    fail_gate = fuzz_proof.build_fuzz_receipt(
        repo=tmp_path,
        baseline="",
        repro_cmd="true",
        gate_cmd="false",
        guard_files=["test_guard.py"],
        runner=lambda cmd, cwd: {"cmd": cmd, "exit_code": 0 if cmd == "true" else 1, "ok": cmd == "true", "output_tail": ""},
    )
    assert fail_gate["verified"] is False
