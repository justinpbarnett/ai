"""Zero-dependency Descartes extreme mutation check for Python and Go."""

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
    r"(\[build failed\]|\[setup failed\]|\bSyntaxError:|\bIndentationError:|cannot find package|imported and not used|undefined:)"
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


def _build_mutated_source(
    fpath: Path, orig_bytes: bytes, func_name: str, go_cmd: list[str] | None
) -> tuple[str | None, str | None]:
    if fpath.suffix == ".py":
        return mutate_python_source(
            orig_bytes.decode("utf-8", errors="replace"), func_name
        )
    if fpath.suffix != ".go":
        return None, f"unsupported language for mutate-check: {fpath.suffix}"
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
