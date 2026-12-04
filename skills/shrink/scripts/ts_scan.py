"""Lightweight TS/JS structural scanner and optional external tool enrichment."""

from __future__ import annotations

import hashlib
import json
import re
import shutil
from pathlib import Path
from typing import Any

from scan_common import (
    LOCKED_BODY_RE,
    SKIP_DIRS,
    cand,
    file_entry,
    locked_regex,
    run_cmd,
)

TS_EXTS = {".ts", ".tsx", ".js", ".jsx", ".mjs", ".cjs"}
DIRECTIVE_RE = re.compile(
    r"(?:^#!|(?://|/\*)\s*(?:@ts-ignore|@ts-expect-error|eslint-disable|biome-ignore|SPDX-|Copyright\b|License\b|Code generated\b|SAFETY:|INVARIANT:))",
    re.IGNORECASE,
)
TOKEN_RE = re.compile(
    r"[A-Za-z_$][A-Za-z0-9_$]*|\d+(?:\.\d+)?|===|!==|=>|&&|\|\||[+\-*/%=<>!&|^?:;,.()\[\]{}]"
)
FUNC_RE = re.compile(
    r"\b(?:export\s+)?(?:async\s+)?(?:function\s+([A-Za-z_$][\w$]*)"
    r"|(?:const|let|var)\s+([A-Za-z_$][\w$]*)\s*=\s*(?:async\s*)?\([^)]*\)\s*(?::[^={]+)?=>)"
    r"|^\s*(?:public|private|protected|static|async|\s)*([A-Za-z_$][\w$]*)\s*\([^)]*\)\s*(?::[^={]+)?\{"
)
CONTROL_KEYWORDS = {"if", "for", "while", "switch", "catch", "constructor", "return"}
EXPORT_RE = re.compile(
    r"^\s*export\s+(?:default\s+)?(?:async\s+)?(?:function|class|const|let|var|type|interface|enum)\b"
)
FLOW_RE = re.compile(r"\b(?:if|for|while|switch|catch)\b|(?<!\?)\?(?![.?:])")
TEST_CALL_RE = re.compile(r"\b(?:test|it)\s*\(\s*(['\"`])(.+?)\1")


def is_ts_test_path(rel: str) -> bool:
    p = Path(rel)
    return any(tag in p.name.lower() for tag in (".test.", ".spec.")) or any(
        part in {"__tests__", "tests", "test"} for part in p.parts[:-1]
    )


def _strip_comments_and_classify(
    src: str,
) -> tuple[int, int, int, list[str], list[str]]:
    code_lines: list[str] = []
    directives: list[str] = []
    code_sloc = cmt_lines = blank_lines = 0
    in_block = False
    for raw in src.splitlines():
        m_dir = DIRECTIVE_RE.search(raw)
        if m_dir:
            directives.append(raw[m_dir.start() :].strip())
        i, n, buf, has_cmt, in_str = 0, len(raw), [], False, None
        while i < n:
            ch, nxt = raw[i], raw[i + 1] if i + 1 < n else ""
            if in_block:
                has_cmt = True
                if ch == "*" and nxt == "/":
                    in_block, i = False, i + 2
                else:
                    i += 1
            elif in_str:
                buf.append(" ")
                if ch == "\\" and i + 1 < n:
                    i += 2
                else:
                    if ch == in_str:
                        in_str = None
                    i += 1
            elif ch in {"'", '"', "`"}:
                in_str, i = ch, i + 1
                buf.append("0")
            elif ch == "/" and nxt == "/":
                has_cmt = True
                break
            elif ch == "/" and nxt == "*":
                has_cmt, in_block, i = True, True, i + 2
            else:
                buf.append(ch)
                i += 1
        cleaned = "".join(buf)
        code_lines.append(cleaned)
        if cleaned.strip():
            code_sloc += 1
        elif has_cmt:
            cmt_lines += 1
        else:
            blank_lines += 1
    return code_sloc, cmt_lines, blank_lines, directives, code_lines


def _scan_ts_locked_tests(
    src: str,
    rel: str,
    locked_tests: list[str],
    locked_files: list[str],
    locked_fp: dict[str, str],
    lock_mode: str = "standard",
) -> None:
    lock_re = locked_regex(lock_mode)
    file_locked = bool(lock_re.search(rel))
    if file_locked:
        locked_files.append(rel)
    lines = src.splitlines()
    found_locked = 0
    for idx, line in enumerate(lines):
        m = TEST_CALL_RE.search(line)
        if not m:
            continue
        tname = m.group(2).strip()
        depth, started, body_lines = 0, False, []
        for sub in lines[idx:]:
            body_lines.append(sub)
            depth += sub.count("{") - sub.count("}")
            started = started or "{" in sub
            if started and depth <= 0:
                break
        block = "\n".join(body_lines)
        lead_cmts: list[str] = []
        j = idx - 1
        while j >= 0 and lines[j].lstrip().startswith("//"):
            lead_cmts.append(lines[j])
            j -= 1
        cmts = "\n".join(
            [*reversed(lead_cmts), *re.findall(r"//.*|/\*[\s\S]*?\*/", block)]
        )
        if (
            file_locked
            or lock_re.search(tname)
            or lock_re.search(cmts)
            or LOCKED_BODY_RE.search(block)
        ):
            key = f"{rel}:{tname}"
            locked_tests.append(key)
            locked_fp[key] = hashlib.sha256(block.encode("utf-8")).hexdigest()[:16]
            found_locked += 1
    if file_locked and found_locked == 0:
        locked_tests.append(f"{rel}:*")


def _scan_ts_funcs(
    cleaned: list[str], rel: str, is_test: bool, candidates: list[dict[str, Any]]
) -> tuple[int, int, int, int, int]:
    func_count = max_fsloc = sum_cog = max_cog = max_nest = brace_depth = 0
    in_func, fn_name, fn_start, fn_base, fn_cog, fn_nest = False, "", 0, 0, 0, 0
    for idx, ln in enumerate(cleaned, 1):
        m = FUNC_RE.search(ln)
        cname = (m.group(1) or m.group(2) or m.group(3)) if m else ""
        if m and not in_func and "{" in ln and cname not in CONTROL_KEYWORDS:
            func_count += 1
            in_func, fn_name, fn_start, fn_base, fn_cog, fn_nest = (
                True,
                cname or f"fn@L{idx}",
                idx,
                brace_depth,
                0,
                0,
            )
        if in_func:
            rel_nest = max(0, brace_depth - fn_base - 1)
            hits = len(FLOW_RE.findall(ln))
            if hits:
                fn_cog += hits * (1 + rel_nest)
                fn_nest = max(fn_nest, rel_nest + 1)
        brace_depth = max(0, brace_depth + ln.count("{") - ln.count("}"))
        if in_func and brace_depth <= fn_base:
            fsloc = idx - fn_start + 1
            max_fsloc, sum_cog, max_cog, max_nest = (
                max(max_fsloc, fsloc),
                sum_cog + fn_cog,
                max(max_cog, fn_cog),
                max(max_nest, fn_nest),
            )
            if not is_test and (fsloc > 80 or fn_cog > 15):
                candidates.append(
                    cand(
                        "god_function",
                        "prod",
                        "SIMPLIFY",
                        rel,
                        fn_start,
                        idx,
                        fn_name,
                        max(fsloc // 4, 10),
                        f"{fsloc} SLOC, cog={fn_cog}, nesting={fn_nest}",
                    )
                )
            in_func = False
    return func_count, max_fsloc, sum_cog, max_cog, max_nest


def scan_ts_js(target: Path, *, lock_mode: str = "standard") -> dict[str, Any]:
    if target.is_file():
        root, paths = target.parent, [target] if target.suffix in TS_EXTS else []
    else:
        root = target
        paths = [
            p
            for p in sorted(target.rglob("*"))
            if p.is_file()
            and p.suffix in TS_EXTS
            and not any(
                part in SKIP_DIRS or part.startswith(".")
                for part in p.relative_to(target).parts[:-1]
            )
        ]
    files_out, candidates, locked_tests, locked_files, locked_fp = [], [], [], [], {}
    for p in paths:
        try:
            src = p.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        rel = p.relative_to(root).as_posix()
        is_test = is_ts_test_path(rel)
        if is_test:
            _scan_ts_locked_tests(
                src, rel, locked_tests, locked_files, locked_fp, lock_mode
            )
        code_sloc, cmt_lines, blank_lines, directives, cleaned = (
            _strip_comments_and_classify(src)
        )
        ast_nodes = sum(len(TOKEN_RE.findall(ln)) for ln in cleaned)
        func_count, max_fsloc, sum_cog, max_cog, max_nest = _scan_ts_funcs(
            cleaned, rel, is_test, candidates
        )
        files_out.append(
            file_entry(
                rel,
                "ts" if p.suffix in {".ts", ".tsx"} else "js",
                is_test,
                code_sloc,
                cmt_lines,
                blank_lines,
                ast_nodes,
                func_count,
                sum(1 for ln in cleaned if EXPORT_RE.match(ln)),
                max_fsloc,
                sum_cog,
                max_cog,
                max_nest,
                directives,
            )
        )
        if not is_test and code_sloc > 400:
            candidates.append(
                cand(
                    "god_file",
                    "prod",
                    "SPLIT",
                    rel,
                    1,
                    code_sloc,
                    p.name,
                    code_sloc // 5,
                    f"{code_sloc} code SLOC (>400)",
                )
            )
    return {
        "files": files_out,
        "candidates": candidates,
        "locked_tests": sorted(set(locked_tests)),
        "locked_files": sorted(set(locked_files)),
        "locked_fingerprints": locked_fp,
    }


def enrich_optional_tools(
    target: Path, has_go: bool, has_ts: bool
) -> tuple[list[dict[str, Any]], list[str]]:
    extra: list[dict[str, Any]] = []
    unavailable: list[str] = []
    cwd = target if target.is_dir() else target.parent
    if has_go:
        if shutil.which("deadcode"):
            proc = run_cmd(["deadcode", "-test", "-json", "./..."], cwd=cwd)
            if proc.returncode == 0 and proc.stdout.strip():
                try:
                    for pkg in json.loads(proc.stdout):
                        for fn in pkg.get("Funcs", []):
                            pos = fn.get("Position", {})
                            extra.append(
                                cand(
                                    "dead_code_rta",
                                    "prod",
                                    "DELETE",
                                    pos.get("File", ""),
                                    pos.get("Line", 1),
                                    pos.get("Line", 1),
                                    fn.get("Name", ""),
                                    10,
                                    "unreachable per Go RTA deadcode",
                                )
                            )
                except json.JSONDecodeError:
                    pass
        else:
            unavailable.append("deadcode")
    if has_ts:
        if shutil.which("knip"):
            proc = run_cmd(["knip", "--reporter", "json"], cwd=cwd)
            if proc.stdout.strip():
                try:
                    for f in json.loads(proc.stdout).get("files", [])[:20]:
                        extra.append(
                            cand(
                                "unused_file",
                                "prod",
                                "DELETE",
                                f,
                                1,
                                1,
                                Path(f).name,
                                25,
                                "unused file per knip",
                            )
                        )
                except json.JSONDecodeError:
                    pass
        else:
            unavailable.append("knip")
        if not shutil.which("jscpd"):
            unavailable.append("jscpd")
    return extra, unavailable
