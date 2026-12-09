#!/usr/bin/env python3
"""Fuzz helper: wire 4-axis static sweeps onto /fanout and emit forced-proof verification receipts.

Subcommands:
  sweep-cmd  Build (or run with --run) the sibling `/fanout map` 4-axis sweep using AXES.md.
  receipt    Run reproducer + full gate, verify guard/test diff vs baseline, and emit SHA-256 proof receipt.

Zero external dependencies (Python 3 stdlib only).
"""

from __future__ import annotations

import argparse
import hashlib
import json
import shlex
import subprocess
import sys
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

AXES_PATH = Path(__file__).resolve().parents[1] / "AXES.md"


def _find_fanout_script() -> Path | None:
    here = Path(__file__).resolve()
    for cand in (
        here.parents[2] / "fanout" / "scripts" / "fanout.py",
        Path.home() / ".agents" / "skills" / "fanout" / "scripts" / "fanout.py",
    ):
        if cand.exists():
            return cand
    return None


def build_fanout_sweep_cmd(
    *,
    globs: list[str],
    panel: str = "diverse-3",
    waves: int = 2,
    blackboard_limit: int = 12,
    budget_usd: float = 0.20,
    trace_db: str = "tmp/fuzz_sweep.db",
    out_json: str = "tmp/fuzz_sweep.json",
    axes_file: Path | None = None,
    fanout_script: Path | None = None,
) -> list[str]:
    """Construct the `/fanout map` CLI invocation for a 4-axis adversarial static sweep."""
    fscript = fanout_script or _find_fanout_script() or Path("skills/fanout/scripts/fanout.py")
    axes = axes_file or AXES_PATH
    cmd = [
        sys.executable,
        str(fscript),
        "map",
    ]
    for g in globs:
        cmd.extend(["--glob", g])
    cmd.extend([
        "--system-file",
        str(axes),
        "--prompt",
        (
            "Audit this file across all four axes (Bugs, Security, Reliability/Perf, Architecture). "
            "Report ONLY concrete, verified file:line findings with severity and bug class."
        ),
        "--panel",
        panel,
        "--all-models-per-item",
        "--disprove-model",
        "auto",
        "--waves",
        str(max(1, waves)),
        "--blackboard-limit",
        str(max(1, blackboard_limit)),
        "--or-preset",
        "speed_fp8",
        "--budget-usd",
        f"{budget_usd:.4f}",
        "--trace-db",
        trace_db,
        "--out",
        out_json,
    ])
    return cmd


def _run_shell_check(cmd: str, cwd: Path) -> dict[str, Any]:
    proc = subprocess.run(cmd, shell=True, cwd=str(cwd), capture_output=True, text=True, check=False)
    return {
        "cmd": cmd,
        "exit_code": proc.returncode,
        "ok": proc.returncode == 0,
        "output_tail": ((proc.stdout or "") + "\n" + (proc.stderr or "")).strip()[-600:],
    }


def build_fuzz_receipt(
    *,
    repo: Path,
    baseline: str,
    repro_cmd: str,
    gate_cmd: str,
    guard_files: list[str] | None = None,
    runner: Any = None,
) -> dict[str, Any]:
    """Verify red->green reproducer, full gate, and class-level guard files; emit SHA-256 receipt."""
    root = repo.resolve()
    run_fn = runner or _run_shell_check
    repro_res = run_fn(repro_cmd, root)
    gate_res = run_fn(gate_cmd, root)

    changed_files: list[str] = []
    if baseline:
        diff_proc = subprocess.run(
            ["git", "diff", "--name-only", f"{baseline}..HEAD"],
            cwd=str(root),
            capture_output=True,
            text=True,
            check=False,
        )
        if diff_proc.returncode == 0:
            changed_files = [ln.strip() for ln in diff_proc.stdout.splitlines() if ln.strip()]

    guard_hashes: dict[str, str] = {}
    missing_guards: list[str] = []
    for gf in guard_files or []:
        gp = (root / gf).resolve() if not Path(gf).is_absolute() else Path(gf)
        if not gp.exists():
            missing_guards.append(gf)
        else:
            guard_hashes[gf] = hashlib.sha256(gp.read_bytes()).hexdigest()

    has_guard_proof = (len(guard_hashes) > 0 and len(missing_guards) == 0) if guard_files else True
    verified = bool(repro_res["ok"] and gate_res["ok"] and has_guard_proof)

    receipt: dict[str, Any] = {
        "schema_version": "fuzz.proof.v1",
        "generated_at": datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "repo": str(root),
        "baseline": baseline,
        "verified": verified,
        "repro_check": repro_res,
        "gate_check": gate_res,
        "changed_files_count": len(changed_files),
        "changed_files": changed_files[:40],
        "guard_files_sha256": guard_hashes,
        "missing_guard_files": missing_guards,
    }
    blob = json.dumps(receipt, sort_keys=True, separators=(",", ":")).encode("utf-8")
    receipt["receipt_sha256"] = hashlib.sha256(blob).hexdigest()
    return receipt


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description="Fuzz /fanout sweep & forced-proof receipt helper.")
    sub = p.add_subparsers(dest="command", required=True)

    sp_sw = sub.add_parser("sweep-cmd", help="Print or run the /fanout 4-axis adversarial sweep.")
    sp_sw.add_argument("--glob", action="append", required=True, help="File glob(s) to sweep.")
    sp_sw.add_argument("--panel", default="diverse-3")
    sp_sw.add_argument("--waves", type=int, default=2)
    sp_sw.add_argument("--blackboard-limit", type=int, default=12)
    sp_sw.add_argument("--budget-usd", type=float, default=0.20)
    sp_sw.add_argument("--trace-db", default="tmp/fuzz_sweep.db")
    sp_sw.add_argument("--out", default="tmp/fuzz_sweep.json")
    sp_sw.add_argument("--run", action="store_true", help="Execute the fanout sweep command.")

    sp_rc = sub.add_parser("receipt", help="Verify reproducer + gate + guard files and emit SHA-256 receipt.")
    sp_rc.add_argument("--repo", default=".")
    sp_rc.add_argument("--baseline", required=True, help="Baseline commit SHA before fuzz fixes.")
    sp_rc.add_argument("--repro-cmd", required=True, help="Command verifying original red reproducer is now green.")
    sp_rc.add_argument("--gate-cmd", required=True, help="Full local verification gate command.")
    sp_rc.add_argument("--guard-files", nargs="*", default=None, help="Class-level guard/test file paths to hash.")
    sp_rc.add_argument("--out", default=None, help="Optional JSON receipt output path.")
    return p


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if args.command == "sweep-cmd":
        cmd = build_fanout_sweep_cmd(
            globs=args.glob,
            panel=args.panel,
            waves=args.waves,
            blackboard_limit=args.blackboard_limit,
            budget_usd=args.budget_usd,
            trace_db=args.trace_db,
            out_json=args.out,
        )
        if args.run:
            proc = subprocess.run(cmd, check=False)
            return proc.returncode
        print(" ".join(shlex.quote(c) for c in cmd))
        return 0

    if args.command == "receipt":
        rec = build_fuzz_receipt(
            repo=Path(args.repo),
            baseline=args.baseline,
            repro_cmd=args.repro_cmd,
            gate_cmd=args.gate_cmd,
            guard_files=args.guard_files,
        )
        text = json.dumps(rec, indent=2)
        if args.out:
            Path(args.out).parent.mkdir(parents=True, exist_ok=True)
            Path(args.out).write_text(text + "\n", encoding="utf-8")
        print(text)
        return 0 if rec["verified"] else 1

    return 2


if __name__ == "__main__":
    raise SystemExit(main())
