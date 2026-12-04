"""Zero-dependency Descartes extreme mutation check for Python, Go, C#, TS/JS, and PHP."""

from __future__ import annotations

import ast
import json
import os
import re
import signal
import subprocess
from pathlib import Path
from typing import Any

from py_scan import _iter_top_functions
from scan_common import run_cmd

BUILD_ERR_RE = re.compile(
    r"(\[build failed\]|\[setup failed\]|\bSyntaxError:|\bIndentationError:|"
    r"cannot find package|imported and not used|undefined:|"
    r"\berror CS\d+\b|\berror TS\d+\b|\berror\[E\d+\]|\bParse error:)"
)


def mutate_python_source(src: str, func_name: str) -> tuple[str | None, str | None]:
    """Short-circuit target Python function/method body to return None / void."""
    try:
        tree = ast.parse(src)
    except SyntaxError as exc:
        return None, f"syntax error: {exc}"
    target_node = next(
        (fn for fn, qual in _iter_top_functions(tree) if func_name in {fn.name, qual}),
        None,
    )
    if target_node is None or not target_node.body:
        return None, f"function not found: {func_name}"
    has_val_return = any(
        isinstance(n, ast.Return) and n.value is not None for n in ast.walk(target_node)
    )
    stub = "return None" if has_val_return else "return"
    first = target_node.body[0]
    lines = src.splitlines(keepends=True)
    if first.lineno == target_node.lineno:
        line = lines[first.lineno - 1]
        mutated = "".join(
            lines[: first.lineno - 1]
            + [line[: first.col_offset] + stub + "\n"]
            + lines[first.lineno :]
        )
    else:
        insert_line = min(
            [first.lineno, *(d.lineno for d in getattr(first, "decorator_list", []))]
        )
        raw_line = lines[insert_line - 1]
        leading_ws = raw_line[: len(raw_line) - len(raw_line.lstrip(" \t"))]
        lines.insert(insert_line - 1, f"{leading_ws}{stub}\n")
        mutated = "".join(lines)
    try:
        ast.parse(mutated)
    except SyntaxError as exc:
        return None, f"mutated syntax error: {exc}"
    return mutated, None


def _mutate_brace_source(
    src: str, func_name: str, suffix: str
) -> tuple[str | None, str | None]:
    """Short-circuit target C#, TS/JS/Vue, or PHP function body after its opening `{`."""
    short = func_name.split(".")[-1]
    esc = re.escape(short)
    if suffix == ".cs":
        sig_re = re.compile(
            rf"^\s*(?:(?:public|private|protected|internal|static|virtual|override|abstract|sealed|async|partial|extern|unsafe|new|readonly)\s+)*"
            rf"([\w<>,\[\]\?\.\s]+?)\s+{esc}\s*(?:<[^>]+>)?\s*\("
        )
    elif suffix == ".php":
        sig_re = re.compile(
            rf"^\s*(?:(?:public|private|protected|static|final|abstract)\s+)*function\s+&?{esc}\s*\("
        )
    else:
        sig_re = re.compile(
            rf"(?:\b(?:export\s+)?(?:async\s+)?function\s+{esc}\s*(?:<[^>]+>)?\s*\("
            rf"|\b(?:export\s+)?(?:const|let|var)\s+{esc}\s*=\s*(?:async\s*)?\([^)]*\)\s*(?::[^={{]+)?=>"
            rf"|^\s*(?:public|private|protected|static|async|override|readonly|\s)*{esc}\s*(?:<[^>]+>)?\s*\()"
        )

    lines = src.splitlines(keepends=True)
    for idx, line in enumerate(lines):
        m = sig_re.search(line)
        if not m:
            continue
        # Find opening brace on this line or within the next 4 lines (Allman / multi-line sig)
        brace_idx = None
        for k in range(idx, min(idx + 5, len(lines))):
            if ";" in lines[k] and "{" not in lines[k]:
                break
            if "{" in lines[k]:
                brace_idx = k
                break
        if brace_idx is None:
            continue
        sig_text = "".join(lines[idx : brace_idx + 1])
        if suffix == ".cs":
            ret_type = (m.group(1) or "").strip()
            is_void = ret_type == "void" or (
                "async " in line and ret_type in {"Task", "ValueTask"}
            )
            stub = (
                "if (true) { return; }" if is_void else "if (true) { return default!; }"
            )
        elif suffix == ".php":
            is_void = bool(re.search(r":\s*void\b", sig_text))
            stub = "if (true) { return; }" if is_void else "if (true) { return null; }"
        else:
            is_ts = suffix in {".ts", ".tsx", ".vue", ".svelte"}
            is_void = bool(re.search(r"\)\s*:\s*(?:void|Promise<void>)\b", sig_text))
            if is_void:
                stub = "if (true) { return; }"
            elif is_ts:
                stub = "if (true) { return undefined as any; }"
            else:
                stub = "if (true) { return undefined; }"

        bline = lines[brace_idx]
        pos = bline.find("{") + 1
        lines[brace_idx] = bline[:pos] + f"\n    {stub}\n" + bline[pos:]
        return "".join(lines), None
    return None, f"function not found: {func_name}"


def _build_mutated_source(
    fpath: Path, orig_bytes: bytes, func_name: str, go_cmd: list[str] | None
) -> tuple[str | None, str | None]:
    suf = fpath.suffix.lower()
    if suf == ".py":
        return mutate_python_source(
            orig_bytes.decode("utf-8", errors="replace"), func_name
        )
    if suf in {
        ".cs",
        ".ts",
        ".tsx",
        ".js",
        ".jsx",
        ".mjs",
        ".cjs",
        ".vue",
        ".svelte",
        ".php",
    }:
        return _mutate_brace_source(
            orig_bytes.decode("utf-8", errors="replace"), func_name, suf
        )
    if suf != ".go":
        return None, f"unsupported language for mutate-check: {suf}"
    if not go_cmd:
        return None, "go toolchain not available"
    proc = run_cmd([*go_cmd, "-mutate-loc", str(fpath), "-func", func_name], timeout=30)
    try:
        info = (
            json.loads(proc.stdout)
            if proc.stdout.strip()
            else {"found": False, "error": proc.stderr}
        )
    except json.JSONDecodeError as exc:
        return None, f"invalid go_scan output: {exc}"
    if not info.get("found"):
        return None, info.get("error", f"function not found: {func_name}")
    off = info["insert_offset"]
    return orig_bytes[:off].decode("utf-8") + "\n\t" + info[
        "return_stmt"
    ] + "\n" + orig_bytes[off:].decode("utf-8"), None


def run_mutate_check(
    fpath: Path,
    func_name: str,
    test_cmd: str,
    *,
    timeout: int,
    go_cmd: list[str] | None,
) -> tuple[dict[str, Any], int]:
    if not fpath.exists():
        return {"status": "ERROR", "error": f"file not found: {fpath}"}, 2
    orig_bytes = fpath.read_bytes()
    mutated, err = _build_mutated_source(fpath, orig_bytes, func_name, go_cmd)
    base = {"file": str(fpath), "func": func_name}
    if err or mutated is None:
        return {**base, "status": "ERROR", "error": err}, 2

    def clear_pyc() -> None:
        if fpath.suffix == ".py":
            for pyc in (fpath.parent / "__pycache__").glob(f"{fpath.stem}.*.pyc"):
                pyc.unlink(missing_ok=True)

    prev_sig = signal.getsignal(signal.SIGTERM)
    timed_out, proc = False, None
    try:
        signal.signal(
            signal.SIGTERM, lambda _s, _f: (_ for _ in ()).throw(SystemExit(143))
        )
        clear_pyc()
        fpath.write_text(mutated, encoding="utf-8")
        try:
            proc = run_cmd(
                test_cmd,
                shell=True,
                cwd=Path.cwd(),
                env={**os.environ, "PYTHONDONTWRITEBYTECODE": "1"},
                timeout=timeout,
            )
        except subprocess.TimeoutExpired:
            timed_out = True
    finally:
        fpath.write_bytes(orig_bytes)
        clear_pyc()
        signal.signal(signal.SIGTERM, prev_sig)

    if timed_out or proc is None:
        return {**base, "status": "ERROR", "error": f"timeout after {timeout}s"}, 2
    combined = (proc.stdout or "") + "\n" + (proc.stderr or "")
    if proc.returncode != 0 and BUILD_ERR_RE.search(combined):
        return {
            **base,
            "status": "ERROR",
            "test_exit_code": proc.returncode,
            "error": combined.strip()[-300:],
        }, 2
    killed = proc.returncode != 0
    return {
        **base,
        "status": "KILLED" if killed else "SURVIVED",
        "pseudo_tested": not killed,
        "test_exit_code": proc.returncode,
    }, (0 if killed else 1)
