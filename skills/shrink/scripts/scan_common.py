"""Shared scanner constants, candidate builder, and UTF-8-safe subprocess runner."""

from __future__ import annotations

import re
import subprocess
from pathlib import Path
from typing import Any

SKIP_DIRS = {
    ".git",
    "__pycache__",
    ".venv",
    "venv",
    "node_modules",
    ".shrink",
    ".mypy_cache",
    ".pytest_cache",
    ".ruff_cache",
    "dist",
    "build",
    ".next",
    ".nuxt",
    ".output",
    ".svelte-kit",
    "coverage",
    "bin",
    "obj",
    "target",
    "packages",
    "vendor",
    "testdata",
}

LOCKED_RE = re.compile(
    r"(fuzz|invariant|shrink:lock|security|\bauth\b|\bauthz\b|\bauthn\b|\brbac\b|\bacl\b|\bcsrf\b|\bxss\b|\bsqli\b|\bssrf\b|injection|crypto|"
    r"cve[-_]?\d{4}|ghsa[-_][a-z0-9]{4}|bypass|tamper|exploit|bounty|regression|symlink|overflow|migration|contract|"
    r"hypothesis|concurrent|concurrency|\brace\b|hardening|sanitiz|rapid\.Check|testing/quick|fc\.assert|FsCheck|Prop\.ForAll|proptest!|quickcheck!)",
    re.IGNORECASE,
)
LOCKED_MINIMAL_RE = re.compile(
    r"(fuzz|invariant|shrink:lock|cve[-_]?\d{4}|ghsa[-_][a-z0-9]{4}|hypothesis|rapid\.Check|testing/quick|fc\.assert|FsCheck|Prop\.ForAll|proptest!|quickcheck!)",
    re.IGNORECASE,
)
LOCKED_BODY_RE = re.compile(
    r"\b(?:rapid\.Check|quick\.Check|testing/quick|fc\.assert|Prop\.ForAll|FsCheck|proptest!|quickcheck!)\b",
    re.IGNORECASE,
)


def locked_regex(lock_mode: str = "standard") -> re.Pattern[str]:
    return LOCKED_MINIMAL_RE if lock_mode == "minimal" else LOCKED_RE


def cand(
    kind: str,
    lane: str,
    action: str,
    file: str,
    line: int,
    end_line: int,
    symbol: str,
    est_savings: int,
    detail: str,
) -> dict[str, Any]:
    return {
        "kind": kind,
        "lane": lane,
        "action": action,
        "file": file,
        "line": line,
        "end_line": end_line,
        "symbol": symbol,
        "est_savings": est_savings,
        "detail": detail,
    }


def file_entry(
    path: str,
    lang: str,
    is_test: bool,
    code_sloc: int,
    comment_lines: int,
    blank_lines: int,
    ast_nodes: int,
    func_count: int,
    exported_count: int,
    max_func_sloc: int,
    sum_cog: int,
    max_cog: int,
    max_nest: int,
    directives: list[str],
) -> dict[str, Any]:
    return {
        "path": path,
        "lang": lang,
        "is_test": is_test,
        "code_sloc": code_sloc,
        "comment_lines": comment_lines,
        "blank_lines": blank_lines,
        "ast_nodes": ast_nodes,
        "func_count": func_count,
        "exported_count": exported_count,
        "max_func_sloc": max_func_sloc,
        "sum_cog_complexity": sum_cog,
        "max_func_cog": max_cog,
        "max_nesting": max_nest,
        "avg_ast_nodes_per_line": round(ast_nodes / code_sloc, 3)
        if code_sloc > 0
        else 0.0,
        "directives": directives,
    }


def run_cmd(
    cmd: list[str] | str,
    *,
    cwd: Path | None = None,
    shell: bool = False,
    env: dict[str, str] | None = None,
    timeout: int | None = 60,
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        cmd,
        cwd=cwd,
        shell=shell,
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout,
    )


def disjoint_prod_clones(
    clones: dict[str, list[tuple[str, int, int, bool]]],
) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    seen_spans: set[tuple[str, int]] = set()
    for locs in clones.values():
        prod = sorted((loc for loc in locs if not loc[3]), key=lambda x: (x[0], x[1]))
        disjoint: list[tuple[str, int, int, bool]] = []
        last_end: dict[str, int] = {}
        for loc in prod:
            if loc[0] in last_end and loc[1] <= last_end[loc[0]]:
                continue
            disjoint.append(loc)
            last_end[loc[0]] = loc[2]
        if len(disjoint) < 2:
            continue
        f0, s0, e0, _ = disjoint[0]
        key = (f0, s0 // 5)
        if key in seen_spans:
            continue
        seen_spans.add(key)
        peers = ", ".join(f"{f}:{s}-{e}" for f, s, e, _ in disjoint[1:4])
        est = max((e0 - s0 + 1) * (len(disjoint) - 1), 5)
        out.append(
            cand(
                "duplicate_block",
                "prod",
                "DEDUPE",
                f0,
                s0,
                e0,
                f"block@L{s0}",
                est,
                f"{len(disjoint)} clones ({peers})",
            )
        )
    return out
