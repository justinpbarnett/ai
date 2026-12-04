#!/usr/bin/env python3
"""Zero-dependency deterministic engine for the /shrink skill."""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
import shutil
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

sys.dont_write_bytecode = True
SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from mutate_check import run_mutate_check  # noqa: E402
from poly_scan import enrich_optional_tools, scan_polyglot  # noqa: E402
from prose_audit import format_prose_audit, run_prose_audit  # noqa: E402
from py_scan import scan_python  # noqa: E402
from scan_common import run_cmd  # noqa: E402
from shrink_gate import (  # noqa: E402
    attach_file_fingerprints,
    build_report,
    canonical_format_files,
    changed_files,
    ensure_git_exclude,
    evaluate_gate,
    format_report_md,
    git_head,
)

KIND_WEIGHT = {
    "dead_helper": 3.0,
    "dead_code_rta": 3.0,
    "unused_file": 3.0,
    "dead_internal_export": 2.8,
    "test_only_symbol": 2.6,
    "duplicate_block": 2.4,
    "shallow_wrapper": 2.2,
    "single_caller_helper": 2.0,
    "god_function": 1.6,
    "god_file": 0.6,
    "narrating_comments": 0.8,
    "weak_assertion_test": 2.2,
    "mock_heavy_test": 2.1,
    "trivial_target_test": 2.0,
    "private_whitebox_test": 1.8,
    "sibling_clone_test": 1.7,
}


def _empty_scan() -> dict[str, Any]:
    return {
        "files": [],
        "candidates": [],
        "locked_tests": [],
        "locked_files": [],
        "locked_fingerprints": {},
    }


def _emit(payload: dict[str, Any], *, pretty: bool = True, code: int = 0) -> int:
    print(json.dumps(payload, indent=2 if pretty else None))
    return code


def get_go_scan_bin() -> list[str] | None:
    """Build and cache scripts/go_scan.go in /tmp keyed by sha256 (<30ms repeat calls)."""
    src = SCRIPT_DIR / "go_scan.go"
    if not src.exists() or not shutil.which("go"):
        return None
    digest = hashlib.sha256(src.read_bytes()).hexdigest()[:16]
    bin_path = Path(tempfile.gettempdir()) / f"shrink-go-scan-{digest}"
    if bin_path.exists():
        return [str(bin_path)]
    tmp_out = bin_path.with_suffix(f".tmp-{digest}-{os.getpid()}")
    proc = run_cmd(["go", "build", "-o", str(tmp_out), str(src)])
    if proc.returncode == 0 and tmp_out.exists():
        tmp_out.replace(bin_path)
        return [str(bin_path)]
    tmp_out.unlink(missing_ok=True)
    return ["go", "run", str(src)]


def scan_go(target: Path, *, lock_mode: str = "standard") -> dict[str, Any]:
    cmd = get_go_scan_bin()
    if not cmd:
        return _empty_scan()
    proc = run_cmd([*cmd, "-lock-mode", lock_mode, str(target)])
    if proc.returncode != 0 or not proc.stdout.strip():
        return _empty_scan()
    try:
        data = json.loads(proc.stdout)
        return {k: data.get(k) or v for k, v in _empty_scan().items()}
    except json.JSONDecodeError:
        return _empty_scan()


def compute_packages(files: list[dict[str, Any]]) -> list[dict[str, Any]]:
    groups: dict[str, dict[str, Any]] = {}
    for f in files:
        parts = Path(f["path"]).parts
        pkg = (
            "/".join(parts[:2])
            if len(parts) > 2
            else (parts[0] if len(parts) == 2 else ".")
        )
        g = groups.setdefault(
            pkg,
            {
                "package": pkg,
                "files": 0,
                "prod_code_sloc": 0,
                "test_code_sloc": 0,
                "sum_cog_complexity": 0,
            },
        )
        g["files"] += 1
        g["test_code_sloc" if f["is_test"] else "prod_code_sloc"] += f["code_sloc"]
        g["sum_cog_complexity"] += f["sum_cog_complexity"]
    return sorted(
        groups.values(),
        key=lambda g: (-(g["prod_code_sloc"] + g["test_code_sloc"]), g["package"]),
    )


def compute_gini(values: list[int]) -> float:
    non_neg = sorted(v for v in values if v >= 0)
    n, total = len(non_neg), sum(non_neg)
    return (
        0.0
        if n <= 1 or total == 0
        else round(
            sum((2 * (i + 1) - n - 1) * v for i, v in enumerate(non_neg)) / (n * total),
            4,
        )
    )


def compute_p95(values: list[int]) -> int:
    s = sorted(values)
    return s[min(len(s) - 1, max(0, math.ceil(0.95 * len(s)) - 1))] if s else 0


CANDIDATE_BUCKETS: tuple[tuple[str, frozenset[str], float], ...] = (
    (
        "delete",
        frozenset(
            {
                "dead_helper",
                "dead_code_rta",
                "unused_file",
                "dead_internal_export",
                "test_only_symbol",
            }
        ),
        0.24,
    ),
    ("dedup", frozenset({"duplicate_block"}), 0.30),
    (
        "simplify",
        frozenset(
            {
                "shallow_wrapper",
                "single_caller_helper",
                "god_function",
                "narrating_comments",
            }
        ),
        0.26,
    ),
    (
        "test",
        frozenset(
            {
                "weak_assertion_test",
                "mock_heavy_test",
                "trivial_target_test",
                "private_whitebox_test",
                "sibling_clone_test",
            }
        ),
        0.12,
    ),
    ("split", frozenset({"god_file"}), 0.08),
)


def select_top_candidates(
    candidates: list[dict[str, Any]],
    top: int,
    *,
    kind_filter: str | None = None,
) -> list[dict[str, Any]]:
    """Stratify top-N candidates so god_file splits never starve line-reducing edits."""
    if top <= 0 or len(candidates) <= top or kind_filter:
        return candidates[:top] if top > 0 else candidates

    max_splits = min(max(2, top // 8), top)
    grouped: dict[str, list[dict[str, Any]]] = {b: [] for b, _, _ in CANDIDATE_BUCKETS}
    other: list[dict[str, Any]] = []
    for c in candidates:
        placed = False
        for bucket, kinds, _ in CANDIDATE_BUCKETS:
            if c["kind"] in kinds:
                grouped[bucket].append(c)
                placed = True
                break
        if not placed:
            other.append(c)

    chosen: list[dict[str, Any]] = []
    chosen_ids: set[int] = set()
    for bucket, _, share in CANDIDATE_BUCKETS:
        quota = max_splits if bucket == "split" else max(1, round(top * share))
        for item in grouped[bucket][:quota]:
            if len(chosen) >= top:
                break
            chosen.append(item)
            chosen_ids.add(id(item))

    if len(chosen) < top:
        leftovers = [
            c for c in candidates if id(c) not in chosen_ids and c["kind"] != "god_file"
        ]
        for item in leftovers:
            if len(chosen) >= top:
                break
            chosen.append(item)
            chosen_ids.add(id(item))
    if len(chosen) < top:
        for item in grouped["split"]:
            if len(chosen) >= top:
                break
            if id(item) not in chosen_ids:
                chosen.append(item)
                chosen_ids.add(id(item))

    chosen.sort(
        key=lambda c: (
            1 if c["kind"] == "god_file" else 0,
            -c["score"],
            c["file"],
            c["line"],
        )
    )
    return chosen


def run_scan(
    target: Path,
    *,
    deep: bool = False,
    top: int = 25,
    lock_mode: str = "standard",
    kind: str | None = None,
    lane: str | None = None,
) -> dict[str, Any]:
    target = target.resolve()
    parts = [
        scan_go(target, lock_mode=lock_mode),
        scan_python(target, lock_mode=lock_mode),
        scan_polyglot(target, lock_mode=lock_mode),
    ]
    files = sorted(
        (f for part in parts for f in part["files"]), key=lambda f: f["path"]
    )
    attach_file_fingerprints(target, files)

    candidates = [c for part in parts for c in part["candidates"]]
    unavailable_deep: list[str] = []
    if deep:
        extra, unavailable_deep = enrich_optional_tools(
            target,
            has_go=bool(parts[0]["files"]),
            has_ts=any(
                f["lang"] in {"ts", "js", "vue", "svelte"} for f in parts[2]["files"]
            ),
        )
        candidates.extend(extra)
    if lane:
        candidates = [c for c in candidates if c.get("lane") == lane]
    if kind:
        candidates = [c for c in candidates if c.get("kind") == kind]
    for c in candidates:
        c["score"] = round(c.get("est_savings", 1) * KIND_WEIGHT.get(c["kind"], 1.0), 2)
    candidates.sort(key=lambda c: (-c["score"], c["file"], c["line"]))
    raw_kind_counts: dict[str, int] = {}
    for c in candidates:
        k = c["kind"]
        raw_kind_counts[k] = raw_kind_counts.get(k, 0) + 1
    counts_by_kind = dict(
        sorted(raw_kind_counts.items(), key=lambda kv: (-kv[1], kv[0]))
    )

    locked_tests = sorted({t for part in parts for t in part["locked_tests"]})
    locked_files = sorted({f for part in parts for f in part["locked_files"]})
    locked_fp = {
        k: v for part in parts for k, v in part.get("locked_fingerprints", {}).items()
    }
    prod = [f for f in files if not f["is_test"]]
    test = [f for f in files if f["is_test"]]
    total_sloc = sum(f["code_sloc"] for f in files)
    total_ast = sum(f["ast_nodes"] for f in files)
    slocs = [f["code_sloc"] for f in prod] or [f["code_sloc"] for f in files]

    snap: dict[str, Any] = {
        "target": str(target),
        "lock_mode": lock_mode,
        "git_head": git_head(target if target.is_dir() else target.parent),
        "timestamp": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "metrics": {
            "file_count": len(files),
            "prod_file_count": len(prod),
            "test_file_count": len(test),
            "total_code_sloc": total_sloc,
            "total_ast_nodes": total_ast,
            "prod_code_sloc": sum(f["code_sloc"] for f in prod),
            "prod_ast_nodes": sum(f["ast_nodes"] for f in prod),
            "test_code_sloc": sum(f["code_sloc"] for f in test),
            "test_ast_nodes": sum(f["ast_nodes"] for f in test),
            "comment_lines": sum(f["comment_lines"] for f in files),
            "blank_lines": sum(f["blank_lines"] for f in files),
            "max_file_sloc": max(slocs, default=0),
            "p95_file_sloc": compute_p95(slocs),
            "files_over_400": sum(1 for v in slocs if v > 400),
            "gini_file_sloc": compute_gini(slocs),
            "sum_cog_complexity": sum(f["sum_cog_complexity"] for f in files),
            "max_func_cog": max((f["max_func_cog"] for f in files), default=0),
            "max_nesting": max((f["max_nesting"] for f in files), default=0),
            "avg_ast_nodes_per_line": round(total_ast / total_sloc, 3)
            if total_sloc > 0
            else 0.0,
            "candidate_count": len(candidates),
            "locked_test_count": len(locked_tests),
        },
        "files": files,
        "packages": compute_packages(files),
        "candidate_counts_by_kind": counts_by_kind,
        "candidates": select_top_candidates(candidates, top, kind_filter=kind),
        "locked_tests": locked_tests,
        "locked_files": locked_files,
        "locked_fingerprints": locked_fp,
    }
    if deep:
        snap["unavailable_deep_tools"] = unavailable_deep
    return snap


def _cmd_scan(args: argparse.Namespace) -> int:
    snap = run_scan(
        Path(args.target),
        deep=args.deep,
        top=args.top,
        lock_mode=args.lock_mode,
        kind=args.kind,
        lane=args.lane,
    )
    if args.json:
        return _emit(snap)
    m = snap["metrics"]
    print(
        f"Files: {m['file_count']} (prod={m['prod_file_count']}, test={m['test_file_count']}) | "
        f"SLOC: {m['total_code_sloc']} (prod={m['prod_code_sloc']}, test={m['test_code_sloc']}) | "
        f"AST: {m['total_ast_nodes']} | Comments: {m['comment_lines']}"
    )
    print(
        f"Balance: max={m['max_file_sloc']} p95={m['p95_file_sloc']} >400={m['files_over_400']} "
        f"gini={m['gini_file_sloc']} | Cog: sum={m['sum_cog_complexity']} max={m['max_func_cog']} "
        f"nest={m['max_nesting']} density={m['avg_ast_nodes_per_line']} | "
        f"Locked tests ({snap['lock_mode']}): {m['locked_test_count']}"
    )
    if snap.get("unavailable_deep_tools"):
        print(f"Deep tools unavailable: {', '.join(snap['unavailable_deep_tools'])}")
    if snap.get("candidate_counts_by_kind"):
        summary = ", ".join(
            f"{k}={v}" for k, v in snap["candidate_counts_by_kind"].items()
        )
        print(f"Candidates ({m['candidate_count']}): {summary}")
    if m["total_code_sloc"] > 10_000 and len(snap["packages"]) > 1:
        print("\nLarge target (>10k SLOC) — shard package-by-package (top packages):")
        for g in snap["packages"][:8]:
            print(
                f"  {g['package']} — prod={g['prod_code_sloc']} test={g['test_code_sloc']} "
                f"files={g['files']} cog={g['sum_cog_complexity']}"
            )
    if snap["candidates"]:
        print("\nTop candidates:")
        for c in snap["candidates"]:
            print(
                f"  [{c['lane']}:{c['action']}] {c['file']}:{c['line']} {c['symbol']} ({c['kind']}, ~{c['est_savings']}L) — {c['detail']}"
            )
    return 0


def _cmd_auto_fix(args: argparse.Namespace) -> int:
    target = Path(args.target).resolve()
    root = target if target.is_dir() else target.parent
    snap = run_scan(target, top=0, lock_mode=args.lock_mode)
    langs = {f["lang"] for f in snap["files"]}
    locked_rel = set(snap["locked_files"]) | {
        item.split(":", 1)[0] for item in snap["locked_tests"]
    }
    backups = {
        root / r: (root / r).read_bytes()
        for r in sorted(locked_rel)
        if (root / r).is_file()
    }

    def unlocked(lang: str) -> list[str]:
        return [
            str(root / f["path"])
            for f in snap["files"]
            if f["lang"] == lang and f["path"] not in locked_rel
        ]

    steps: list[dict[str, Any]] = []

    def run_step(label: str, cmd: list[str]) -> None:
        if args.dry_run:
            steps.append({"step": label, "cmd": cmd, "status": "dry_run"})
            return
        proc = run_cmd(cmd, cwd=root, timeout=180)
        steps.append(
            {
                "step": label,
                "cmd": cmd,
                "exit_code": proc.returncode,
                "stderr": proc.stderr.strip()[-200:] if proc.returncode else "",
            }
        )

    try:
        if "go" in langs and shutil.which("go"):
            go_cmd = ["go", "fix", "./..." if target.is_dir() else str(target)]
            if args.dry_run:
                steps.append({"step": "go fix", "cmd": go_cmd, "status": "dry_run"})
            else:
                go_snap = {
                    root / f["path"]: (root / f["path"]).read_bytes()
                    for f in snap["files"]
                    if f["lang"] == "go" and (root / f["path"]).is_file()
                }
                proc = run_cmd(go_cmd, cwd=root, timeout=180)
                build_ok, build_err = True, ""
                if proc.returncode == 0 and (
                    (root / "go.mod").exists()
                    or any((p / "go.mod").exists() for p in root.parents)
                ):
                    chk = run_cmd(
                        ["go", "build", "./..." if target.is_dir() else "."],
                        cwd=root,
                        timeout=180,
                    )
                    build_ok = chk.returncode == 0
                    build_err = chk.stderr.strip()[-200:] if not build_ok else ""
                if proc.returncode != 0 or not build_ok:
                    for p, orig in go_snap.items():
                        if p.exists() and p.read_bytes() != orig:
                            p.write_bytes(orig)
                    steps.append(
                        {
                            "step": "go fix",
                            "cmd": go_cmd,
                            "status": "reverted_compile_error",
                            "exit_code": proc.returncode,
                            "stderr": (build_err or proc.stderr.strip())[-200:],
                        }
                    )
                else:
                    steps.append(
                        {"step": "go fix", "cmd": go_cmd, "exit_code": 0, "stderr": ""}
                    )
        if unlocked("go") and shutil.which("gofmt"):
            run_step("gofmt -s", ["gofmt", "-s", "-w", *unlocked("go")])
        if unlocked("python") and shutil.which("ruff"):
            run_step(
                "ruff check --fix",
                [
                    "ruff",
                    "check",
                    "--no-cache",
                    "--select",
                    "F401,F841,SIM,UP,PIE,RET,FURB,ERA",
                    "--fix",
                    *unlocked("python"),
                ],
            )
            run_step(
                "ruff format", ["ruff", "format", "--no-cache", *unlocked("python")]
            )
        if unlocked("rust") and shutil.which("rustfmt"):
            run_step("rustfmt", ["rustfmt", *unlocked("rust")])
        if (
            unlocked("csharp")
            and shutil.which("dotnet")
            and (any(root.glob("*.sln")) or any(root.glob("*.csproj")))
        ):
            rels = [
                f["path"]
                for f in snap["files"]
                if f["lang"] == "csharp" and f["path"] not in locked_rel
            ]
            run_step(
                "dotnet format", ["dotnet", "format", "whitespace", "--include", *rels]
            )
    finally:
        if not args.dry_run:
            for p, orig in backups.items():
                if p.exists() and p.read_bytes() != orig:
                    p.write_bytes(orig)

    result = {
        "target": str(target),
        "langs": sorted(langs),
        "skipped_locked_files": sorted(locked_rel),
        "steps": steps,
    }
    if args.json:
        return _emit(result)
    for s in steps:
        print(f"{s['step']}: {s.get('status') or 'exit ' + str(s.get('exit_code'))}")
    return 0


def _cmd_baseline(args: argparse.Namespace) -> int:
    snap = run_scan(Path(args.target).resolve(), top=0, lock_mode=args.lock_mode)
    out = Path(args.out) if Path(args.out).is_absolute() else Path.cwd() / args.out
    out.parent.mkdir(parents=True, exist_ok=True)
    ensure_git_exclude(out.parent, ".shrink/")
    out.write_text(json.dumps(snap, indent=2) + "\n", encoding="utf-8")
    return _emit(
        {
            "baseline": str(out),
            "lock_mode": snap["lock_mode"],
            "metrics": snap["metrics"],
        }
    )


def _cmd_gate(args: argparse.Namespace) -> int:
    target = Path(args.target).resolve()
    root = target if target.is_dir() else target.parent
    cwd = Path.cwd()
    baseline_path = Path(args.baseline)
    if not baseline_path.exists():
        return _emit(
            {"verdict": "REVERT", "reasons": [f"baseline not found: {baseline_path}"]},
            pretty=False,
            code=2,
        )
    baseline = json.loads(baseline_path.read_text(encoding="utf-8"))
    lock_mode = baseline.get("lock_mode", "standard")

    if not args.skip_format:
        c_map = {
            f["path"]: f for f in run_scan(target, top=0, lock_mode=lock_mode)["files"]
        }
        mod, add, _ = changed_files({f["path"]: f for f in baseline["files"]}, c_map)
        in_lane = [
            c_map[p]
            for p in mod + add
            if bool(c_map[p].get("is_test")) == (args.lane == "test")
        ]
        if in_lane:
            canonical_format_files(root, in_lane)

    ledger = Path(args.ledger) if Path(args.ledger).is_absolute() else cwd / args.ledger
    ledger.parent.mkdir(parents=True, exist_ok=True)
    ensure_git_exclude(ledger.parent, ".shrink/")
    verdict = evaluate_gate(
        lane=args.lane,
        baseline=baseline,
        current=run_scan(target, top=0, lock_mode=lock_mode),
        test_cmd=args.test_cmd,
        cwd=cwd,
        allow_comment_only=args.allow_comment_only,
        allow_split=args.allow_split,
        hypothesis=args.hypothesis,
        ledger_path=ledger,
    )
    return _emit(verdict, code=0 if verdict["verdict"] == "KEEP" else 1)


def _cmd_report(args: argparse.Namespace) -> int:
    baseline_path = Path(args.baseline)
    if not baseline_path.exists():
        return _emit(
            {"error": f"baseline not found: {baseline_path}"}, pretty=False, code=2
        )
    baseline = json.loads(baseline_path.read_text(encoding="utf-8"))
    lock_mode = baseline.get("lock_mode", "standard")
    current = run_scan(Path(args.target).resolve(), top=0, lock_mode=lock_mode)
    ledger = (
        Path(args.ledger)
        if Path(args.ledger).is_absolute()
        else Path.cwd() / args.ledger
    )
    rep = build_report(baseline, current, ledger)
    if args.json:
        return _emit(rep)
    print(format_report_md(rep))
    return 0


def _cmd_audit_prose(args: argparse.Namespace) -> int:
    rep = run_prose_audit(Path(args.target))
    if args.json:
        return _emit(rep)
    print(format_prose_audit(rep))
    return 0


def _cmd_mutate_check(args: argparse.Namespace) -> int:
    fpath = Path(args.file).resolve()
    payload, code = run_mutate_check(
        fpath,
        args.func,
        args.test_cmd,
        timeout=args.timeout,
        go_cmd=get_go_scan_bin() if fpath.suffix == ".go" else None,
    )
    return _emit(payload, pretty=args.json, code=code)


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="shrink_engine.py", description="Deterministic engine for /shrink"
    )
    sub = p.add_subparsers(dest="cmd", required=True)

    def add_sub(
        name: str, desc: str, fn: Any, pos: str = "target", has_json: bool = False
    ) -> argparse.ArgumentParser:
        sp = sub.add_parser(name, help=desc)
        sp.add_argument(pos)
        if has_json:
            sp.add_argument("--json", action="store_true")
        sp.set_defaults(fn=fn)
        return sp

    sp = add_sub(
        "scan", "Scan target and rank shrink candidates", _cmd_scan, has_json=True
    )
    sp.add_argument("--top", type=int, default=25)
    sp.add_argument("--deep", action="store_true")
    sp.add_argument("--lock-mode", choices=["standard", "minimal"], default="standard")
    sp.add_argument("--kind", default=None)
    sp.add_argument("--lane", choices=["prod", "test"], default=None)

    sp = add_sub(
        "auto-fix",
        "Run Lane 0 deterministic modernizers/formatters",
        _cmd_auto_fix,
        has_json=True,
    )
    sp.add_argument("--dry-run", action="store_true")
    sp.add_argument("--lock-mode", choices=["standard", "minimal"], default="standard")

    sp = add_sub(
        "baseline", "Snapshot baseline metrics and exclude .shrink/", _cmd_baseline
    )
    sp.add_argument("--out", default=".shrink/baseline.json")
    sp.add_argument("--lock-mode", choices=["standard", "minimal"], default="standard")

    sp = add_sub("gate", "Evaluate keep/revert gates and run --test-cmd", _cmd_gate)
    sp.add_argument("--lane", choices=["prod", "test"], required=True)
    sp.add_argument("--baseline", required=True)
    sp.add_argument("--test-cmd", required=True)
    sp.add_argument("--allow-comment-only", action="store_true")
    sp.add_argument("--allow-split", action="store_true")
    sp.add_argument("--hypothesis", default="")
    sp.add_argument("--ledger", default=".shrink/results.tsv")
    sp.add_argument("--skip-format", action="store_true")

    sp = add_sub(
        "report",
        "Summarize before/after deltas and plateau status from ledger",
        _cmd_report,
        has_json=True,
    )
    sp.add_argument("--baseline", required=True)
    sp.add_argument("--ledger", default=".shrink/results.tsv")

    add_sub(
        "audit-prose",
        "Audit always-loaded vs on-demand agent prose (AGENTS.md, skills, rules)",
        _cmd_audit_prose,
        has_json=True,
    )

    sp = add_sub(
        "mutate-check",
        "Descartes extreme mutation check",
        _cmd_mutate_check,
        pos="file",
        has_json=True,
    )
    sp.add_argument("--func", required=True)
    sp.add_argument("--test-cmd", required=True)
    sp.add_argument("--timeout", type=int, default=120)
    return p


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    return int(args.fn(args))


if __name__ == "__main__":
    raise SystemExit(main())
