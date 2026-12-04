"""Zero-dependency Python AST + tokenize scanner and extreme-mutation helper."""

from __future__ import annotations

import ast
import hashlib
import io
import re
import tokenize
from pathlib import Path
from typing import Any

from scan_common import (
    LOCKED_BODY_RE,
    SKIP_DIRS,
    cand,
    disjoint_prod_clones,
    file_entry,
    locked_regex,
)

DIRECTIVE_RE = re.compile(
    r"^\s*#(?:!|.*coding[:=]|(?:\s*)(?:noqa|type:\s*ignore|pyright:|pylint:|pragma:|SPDX-|Copyright\b|License\b|Code generated\b|SAFETY:|INVARIANT:))",
    re.IGNORECASE,
)
KEEP_COMMENT_RE = re.compile(
    r"(^#!|coding[:=]|noqa|type:\s*ignore|pyright:|pylint:|pragma:|SPDX-|Copyright\b|License\b|Code generated\b|SAFETY:|INVARIANT:|NOTE:|TODO:|FIXME:|HACK:|BUG:|CVE-\d+|GHSA-|https?://)",
    re.IGNORECASE,
)
MOCK_NAMES = {
    "MagicMock",
    "Mock",
    "AsyncMock",
    "patch",
    "assert_called",
    "assert_called_once",
    "assert_called_with",
    "assert_called_once_with",
    "assert_any_call",
    "assert_has_calls",
}
SKIP_WRAPPER_DECORATORS = {
    "override",
    "abstractmethod",
    "property",
    "classmethod",
    "staticmethod",
}
BUILTINS_IGNORE = {
    "len",
    "str",
    "int",
    "float",
    "bool",
    "list",
    "dict",
    "set",
    "tuple",
    "range",
    "enumerate",
    "zip",
    "isinstance",
    "type",
    "print",
    "min",
    "max",
    "sum",
    "any",
    "all",
    "sorted",
    "open",
    "Path",
}
_SKIP_TOKS = {
    tokenize.NL,
    tokenize.NEWLINE,
    tokenize.INDENT,
    tokenize.DEDENT,
    tokenize.ENCODING,
    tokenize.ENDMARKER,
}


def is_py_test_path(rel: str) -> bool:
    p = Path(rel)
    return (
        p.name.startswith("test_")
        or p.name.endswith("_test.py")
        or p.name == "conftest.py"
        or "tests" in p.parts[:-1]
    )


def classify_python_lines(
    src: str,
) -> tuple[int, int, int, list[str], list[tuple[int, str]]]:
    lines = src.splitlines()
    total = len(lines)
    has_code, has_cmt = [False] * (total + 2), [False] * (total + 2)
    directives: list[str] = []
    comments: list[tuple[int, str]] = []
    try:
        for tok in tokenize.generate_tokens(io.StringIO(src).readline):
            if tok.type in _SKIP_TOKS:
                continue
            target = has_cmt if tok.type == tokenize.COMMENT else has_code
            if tok.type == tokenize.COMMENT:
                if DIRECTIVE_RE.match(tok.string):
                    directives.append(tok.string.strip())
                comments.append((tok.start[0], tok.string))
            for ln in range(tok.start[0], min(tok.end[0], total) + 1):
                target[ln] = True
    except tokenize.TokenError:
        for idx, line in enumerate(lines, 1):
            s = line.strip()
            if s.startswith("#"):
                has_cmt[idx] = True
                if DIRECTIVE_RE.match(s):
                    directives.append(s)
            elif s:
                has_code[idx] = True
    code = sum(has_code[1 : total + 1])
    cmt = sum(1 for i in range(1, total + 1) if not has_code[i] and has_cmt[i])
    return code, cmt, total - code - cmt, directives, comments


def _bool_transitions(expr: ast.expr) -> int:
    if not isinstance(expr, ast.BoolOp):
        return 0
    return 1 + sum(
        _bool_transitions(v)
        for v in expr.values
        if isinstance(v, ast.BoolOp) and type(v.op) is not type(expr.op)
    )


def _score_expr(expr: ast.AST | None, nest: int) -> tuple[int, int]:
    if expr is None:
        return 0, 0
    cog = max_nest = 0
    for node in ast.walk(expr):
        if isinstance(node, ast.IfExp):
            cog += 1 + nest
            max_nest = max(max_nest, nest + 1)
        elif isinstance(node, ast.BoolOp):
            cog += _bool_transitions(node)
        elif isinstance(
            node, (ast.ListComp, ast.SetComp, ast.DictComp, ast.GeneratorExp)
        ):
            for gen in node.generators:
                cog += 1 + nest + len(gen.ifs)
                max_nest = max(max_nest, nest + 1)
    return cog, max_nest


def calc_cog_complexity(body: list[ast.stmt]) -> tuple[int, int]:
    cog = max_nest = 0

    def add_expr(expr: ast.AST | None, nest: int) -> None:
        nonlocal cog, max_nest
        c, n = _score_expr(expr, nest)
        cog += c
        max_nest = max(max_nest, n)

    def walk(stmts: list[ast.stmt], nest: int) -> None:
        nonlocal cog, max_nest
        for st in stmts:
            if isinstance(st, ast.If):
                cog += 1 + nest
                max_nest = max(max_nest, nest + 1)
                add_expr(st.test, nest)
                walk(st.body, nest + 1)
                cur = st
                while cur.orelse:
                    cog += 1
                    if len(cur.orelse) == 1 and isinstance(cur.orelse[0], ast.If):
                        cur = cur.orelse[0]
                        add_expr(cur.test, nest)
                        walk(cur.body, nest + 1)
                    else:
                        walk(cur.orelse, nest + 1)
                        break
            elif isinstance(st, (ast.For, ast.AsyncFor, ast.While)):
                cog += 1 + nest
                max_nest = max(max_nest, nest + 1)
                if isinstance(st, ast.While):
                    add_expr(st.test, nest)
                walk(st.body, nest + 1)
                if st.orelse:
                    cog += 1
                    walk(st.orelse, nest + 1)
            elif isinstance(st, ast.Try):
                walk(st.body + st.orelse + st.finalbody, nest)
                for h in st.handlers:
                    cog += 1 + nest
                    max_nest = max(max_nest, nest + 1)
                    walk(h.body, nest + 1)
            elif isinstance(
                st, (ast.With, ast.AsyncWith, ast.FunctionDef, ast.AsyncFunctionDef)
            ):
                walk(
                    st.body,
                    nest + int(isinstance(st, (ast.FunctionDef, ast.AsyncFunctionDef))),
                )
            elif hasattr(ast, "Match") and isinstance(st, ast.Match):
                cog += 1 + nest
                max_nest = max(max_nest, nest + 1)
                for case in st.cases:
                    walk(case.body, nest + 1)
            else:
                for child in ast.iter_child_nodes(st):
                    if isinstance(child, ast.expr):
                        add_expr(child, nest)

    walk(body, 0)
    return cog, max_nest


def normalize_ast(node: ast.AST) -> str:
    return " ".join(
        "ID"
        if isinstance(c, ast.Name)
        else "LIT"
        if isinstance(c, ast.Constant)
        else "ARG"
        if isinstance(c, ast.arg)
        else type(c).__name__
        for c in ast.walk(node)
    )


def node_shingles(node: ast.AST) -> set[str]:
    toks = normalize_ast(node).split()
    return {
        f"{toks[i]}|{toks[i + 1]}|{toks[i + 2]}" for i in range(max(0, len(toks) - 2))
    }


def is_shallow_wrapper(fn: ast.FunctionDef | ast.AsyncFunctionDef) -> bool:
    if fn.name.startswith("__") and fn.name.endswith("__"):
        return False
    if any(
        (d.id if isinstance(d, ast.Name) else getattr(d, "attr", ""))
        in SKIP_WRAPPER_DECORATORS
        for d in fn.decorator_list
    ):
        return False
    body = (
        fn.body[1:]
        if fn.body
        and isinstance(fn.body[0], ast.Expr)
        and isinstance(fn.body[0].value, ast.Constant)
        else fn.body
    )
    if not body or len(body) > 2:
        return False
    last = body[-1]
    return (isinstance(last, ast.Return) and isinstance(last.value, ast.Call)) or (
        len(body) == 1
        and isinstance(last, ast.Expr)
        and isinstance(last.value, ast.Call)
    )


def _iter_py_files(target: Path) -> tuple[Path, list[Path]]:
    if target.is_file():
        return target.parent, [target] if target.suffix == ".py" else []
    return target, [
        p
        for p in sorted(target.rglob("*.py"))
        if not any(
            part in SKIP_DIRS or part.startswith(".")
            for part in p.relative_to(target).parts[:-1]
        )
    ]


def _iter_top_functions(
    tree: ast.Module,
) -> list[tuple[ast.FunctionDef | ast.AsyncFunctionDef, str]]:
    out: list[tuple[ast.FunctionDef | ast.AsyncFunctionDef, str]] = []
    for st in tree.body:
        if isinstance(st, (ast.FunctionDef, ast.AsyncFunctionDef)):
            out.append((st, st.name))
        elif isinstance(st, ast.ClassDef):
            for sub in st.body:
                if isinstance(sub, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    out.append((sub, f"{st.name}.{sub.name}"))
    return out


def _score_test_func(
    fn: ast.FunctionDef | ast.AsyncFunctionDef,
    qual: str,
    rel: str,
    trivial_syms: set[str],
) -> tuple[list[dict[str, Any]], set[str]]:
    end_ln = fn.end_lineno or fn.lineno
    sloc = end_ln - fn.lineno + 1
    asserts = mocks = priv = pub = triv = non_triv = 0
    for node in ast.walk(fn):
        if isinstance(node, ast.Assert):
            asserts += 1
        elif isinstance(node, ast.Call):
            cname = (
                node.func.attr
                if isinstance(node.func, ast.Attribute)
                else node.func.id
                if isinstance(node.func, ast.Name)
                else ""
            )
            if cname in MOCK_NAMES:
                mocks += 1
            elif cname.startswith("assert") or cname in {"raises", "fail", "approx"}:
                asserts += 1
            elif cname in {"getattr", "setattr"} or (
                cname.startswith("_") and not cname.startswith("__")
            ):
                priv += 1
            elif cname and cname not in BUILTINS_IGNORE:
                pub += 1
            if cname in trivial_syms:
                triv += 1
            elif (
                cname
                and cname not in BUILTINS_IGNORE
                and not cname.startswith("assert")
                and cname not in MOCK_NAMES
            ):
                non_triv += 1
    checks = (
        (asserts == 0, "weak_assertion_test", "0 assertions in test body"),
        (
            mocks >= 2 and asserts == 0,
            "mock_heavy_test",
            f"{mocks} mock calls with 0 value assertions",
        ),
        (
            priv > 0 and pub == 0,
            "private_whitebox_test",
            "test calls only private/reflection symbols",
        ),
        (
            triv > 0 and non_triv == 0,
            "trivial_target_test",
            "targets only trivial CC=1 helper/accessor",
        ),
    )
    found = [
        cand(kind, "test", "DELETE", rel, fn.lineno, end_ln, qual, sloc, msg)
        for cond, kind, msg in checks
        if cond
    ]
    return found, node_shingles(fn)


def _analyze_py_test(
    tree: ast.Module,
    src_lines: list[str],
    comments: list[tuple[int, str]],
    rel: str,
    trivial_syms: set[str],
    locked: list[str],
    locked_files: list[str],
    locked_fp: dict[str, str],
    candidates: list[dict[str, Any]],
    lock_mode: str = "standard",
) -> None:
    lock_re = locked_regex(lock_mode)
    file_locked = bool(lock_re.search(rel))
    if file_locked:
        locked_files.append(rel)
    test_sigs: list[tuple[str, int, int, set[str]]] = []
    locked_in_file = 0

    cmt_by_line = dict(comments)
    for fn, qual in _iter_top_functions(tree):
        if not fn.name.startswith("test_"):
            continue
        end_ln = fn.end_lineno or fn.lineno
        decs = " ".join(ast.unparse(d) for d in fn.decorator_list)
        lead_start = min([fn.lineno, *(d.lineno for d in fn.decorator_list)])
        lead_cmts: list[str] = []
        ln_cur = lead_start - 1
        while ln_cur in cmt_by_line and src_lines[ln_cur - 1].lstrip().startswith("#"):
            lead_cmts.append(cmt_by_line[ln_cur])
            ln_cur -= 1
        body_cmts = [txt for ln, txt in comments if lead_start <= ln <= end_ln]
        fn_cmts = "\n".join([*reversed(lead_cmts), *body_cmts])
        meta_blob = f"{qual}\n{ast.get_docstring(fn) or ''}\n{decs}\n{fn_cmts}"
        body_blob = "\n".join(src_lines[fn.lineno - 1 : end_ln])
        if (
            file_locked
            or lock_re.search(meta_blob)
            or LOCKED_BODY_RE.search(body_blob)
            or re.search(r"\bgiven\b", decs)
        ):
            key = f"{rel}:{qual}"
            locked.append(key)
            locked_fp[key] = hashlib.sha256(ast.dump(fn).encode("utf-8")).hexdigest()[
                :16
            ]
            locked_in_file += 1
            continue
        found, sh = _score_test_func(fn, qual, rel, trivial_syms)
        candidates.extend(found)
        if len(sh) >= 6:
            test_sigs.append((qual, fn.lineno, end_ln, sh))

    if file_locked and locked_in_file == 0:
        locked.append(f"{rel}:*")

    seen: set[int] = set()
    for i, (q_i, s_i, e_i, sh_i) in enumerate(test_sigs):
        if i in seen:
            continue
        peers: list[str] = []
        for j, (q_j, _, _, sh_j) in enumerate(test_sigs[i + 1 :], i + 1):
            if (len(sh_i & sh_j) / len(sh_i | sh_j)) > 0.75:
                peers.append(q_j)
                seen.add(j)
        if peers:
            est = max((e_i - s_i + 1) * len(peers) // 2, 3)
            candidates.append(
                cand(
                    "sibling_clone_test",
                    "test",
                    "CONSOLIDATE",
                    rel,
                    s_i,
                    e_i,
                    q_i,
                    est,
                    f"merge with {', '.join(peers)} via parametrize",
                )
            )


def _collect_func_metrics(
    tree: ast.Module,
    rel: str,
    is_test: bool,
    trivial_syms: set[str],
    clones: dict[str, list[tuple[str, int, int, bool]]],
    candidates: list[dict[str, Any]],
) -> tuple[int, int, int, int, int]:
    func_count = max_fsloc = sum_cog = max_cog = max_nest = 0
    for node, _ in _iter_top_functions(tree):
        func_count += 1
        end_ln = node.end_lineno or node.lineno
        fsloc = end_ln - node.lineno + 1
        max_fsloc = max(max_fsloc, fsloc)
        cog, nest = calc_cog_complexity(node.body)
        sum_cog += cog
        max_cog = max(max_cog, cog)
        max_nest = max(max_nest, nest)
        if not is_test:
            if cog == 0 and len(node.body) <= 2 and fsloc <= 5:
                trivial_syms.add(node.name)
            if fsloc > 80 or cog > 15:
                candidates.append(
                    cand(
                        "god_function",
                        "prod",
                        "SIMPLIFY",
                        rel,
                        node.lineno,
                        end_ln,
                        node.name,
                        max(fsloc // 4, 10),
                        f"{fsloc} SLOC, cog={cog}, nesting={nest}",
                    )
                )
            if cog == 0 and is_shallow_wrapper(node):
                candidates.append(
                    cand(
                        "shallow_wrapper",
                        "prod",
                        "INLINE",
                        rel,
                        node.lineno,
                        end_ln,
                        node.name,
                        fsloc,
                        "1-2 stmt pass-through forwarding wrapper",
                    )
                )
        norms = [normalize_ast(s) for s in node.body]
        spans = (
            [
                (
                    ";".join(norms[i : i + 5]),
                    node.body[i].lineno,
                    node.body[i + 4].end_lineno or node.body[i + 4].lineno,
                )
                for i in range(len(node.body) - 4)
            ]
            if len(node.body) >= 5
            else [(";".join(norms), node.lineno, end_ln)]
            if fsloc >= 5
            else []
        )
        for text, s_ln, e_ln in spans:
            if len(text) >= 80:
                clones.setdefault(
                    hashlib.sha256(text.encode()).hexdigest()[:16], []
                ).append((rel, s_ln, e_ln, is_test))
    return func_count, max_fsloc, sum_cog, max_cog, max_nest


def scan_python(target: Path, *, lock_mode: str = "standard") -> dict[str, Any]:
    root, paths = _iter_py_files(target)
    files_out: list[dict[str, Any]] = []
    candidates: list[dict[str, Any]] = []
    locked_tests: list[str] = []
    locked_files: list[str] = []
    locked_fp: dict[str, str] = {}
    parsed: list[tuple[str, bool, ast.Module, list[str], list[tuple[int, str]]]] = []
    prod_refs: dict[str, int] = {}
    test_refs: dict[str, int] = {}
    all_exports: set[str] = set()
    trivial_syms: set[str] = set()
    clones: dict[str, list[tuple[str, int, int, bool]]] = {}

    for p in paths:
        try:
            src = p.read_text(encoding="utf-8", errors="replace")
            tree = ast.parse(src, filename=str(p))
        except (OSError, SyntaxError):
            continue
        rel = p.relative_to(root).as_posix()
        is_test = is_py_test_path(rel)
        code_sloc, cmt_lines, blank_lines, directives, comments = classify_python_lines(
            src
        )
        parsed.append((rel, is_test, tree, src.splitlines(), comments))
        refs_bucket = test_refs if is_test else prod_refs
        ast_nodes = 0
        for node in ast.walk(tree):
            ast_nodes += 1
            if isinstance(node, ast.Name):
                refs_bucket[node.id] = refs_bucket.get(node.id, 0) + 1
            elif isinstance(node, ast.Attribute):
                refs_bucket[node.attr] = refs_bucket.get(node.attr, 0) + 1
            elif isinstance(node, ast.ImportFrom):
                for alias in node.names:
                    refs_bucket[alias.name] = refs_bucket.get(alias.name, 0) + 1
        for st in tree.body:
            if (
                isinstance(st, ast.Assign)
                and any(
                    isinstance(t, ast.Name) and t.id == "__all__" for t in st.targets
                )
                and isinstance(st.value, (ast.List, ast.Tuple, ast.Set))
            ):
                for elt in st.value.elts:
                    if isinstance(elt, ast.Constant) and isinstance(elt.value, str):
                        all_exports.add(elt.value)
        exported = sum(
            1
            for st in tree.body
            if isinstance(st, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))
            and not st.name.startswith("_")
        )
        func_count, max_fsloc, sum_cog, max_cog, max_nest = _collect_func_metrics(
            tree, rel, is_test, trivial_syms, clones, candidates
        )
        files_out.append(
            file_entry(
                rel,
                "python",
                is_test,
                code_sloc,
                cmt_lines,
                blank_lines,
                ast_nodes,
                func_count,
                exported,
                max_fsloc,
                sum_cog,
                max_cog,
                max_nest,
                directives,
            )
        )
        if not is_test:
            if code_sloc > 400:
                candidates.append(
                    cand(
                        "god_file",
                        "prod",
                        "SPLIT",
                        rel,
                        1,
                        code_sloc,
                        Path(rel).name,
                        code_sloc // 5,
                        f"{code_sloc} code SLOC (>400)",
                    )
                )
            narr = [ln for ln, text in comments if not KEEP_COMMENT_RE.search(text)]
            if len(narr) >= 5:
                candidates.append(
                    cand(
                        "narrating_comments",
                        "prod",
                        "COMMENT",
                        rel,
                        narr[0],
                        narr[-1],
                        Path(rel).name,
                        len(narr),
                        f"{len(narr)} non-directive narrating comment lines",
                    )
                )

    prod_file_count = sum(1 for _, is_t, _, _, _ in parsed if not is_t)
    for rel, is_test, tree, src_lines, comments in parsed:
        if not is_test:
            is_init = Path(rel).name == "__init__.py"
            for st in tree.body:
                if not isinstance(st, (ast.FunctionDef, ast.AsyncFunctionDef)) or (
                    st.name.startswith("__") and st.name.endswith("__")
                ):
                    continue
                p_refs = prod_refs.get(st.name, 0)
                t_refs = test_refs.get(st.name, 0)
                end_ln = st.end_lineno or st.lineno
                sloc = end_ln - st.lineno + 1
                if st.name.startswith("_"):
                    if p_refs == 0 and t_refs == 0:
                        candidates.append(
                            cand(
                                "dead_helper",
                                "prod",
                                "DELETE",
                                rel,
                                st.lineno,
                                end_ln,
                                st.name,
                                sloc,
                                "private helper with 0 references",
                            )
                        )
                    elif p_refs == 0 and t_refs > 0:
                        candidates.append(
                            cand(
                                "test_only_symbol",
                                "prod",
                                "DELETE",
                                rel,
                                st.lineno,
                                end_ln,
                                st.name,
                                sloc,
                                f"private helper called only by tests ({t_refs} test refs, 0 prod callers)",
                            )
                        )
                    elif p_refs + t_refs == 1 and sloc <= 20:
                        candidates.append(
                            cand(
                                "single_caller_helper",
                                "prod",
                                "INLINE",
                                rel,
                                st.lineno,
                                end_ln,
                                st.name,
                                max(sloc // 2, 2),
                                f"private helper ({sloc} SLOC) with 1 caller",
                            )
                        )
                elif (
                    prod_file_count >= 2
                    and not is_init
                    and not st.decorator_list
                    and st.name != "main"
                    and st.name not in all_exports
                ):
                    if p_refs == 0 and t_refs == 0:
                        candidates.append(
                            cand(
                                "dead_internal_export",
                                "prod",
                                "DELETE",
                                rel,
                                st.lineno,
                                end_ln,
                                st.name,
                                sloc,
                                "top-level function with 0 references in target",
                            )
                        )
                    elif p_refs == 0 and t_refs > 0:
                        candidates.append(
                            cand(
                                "test_only_symbol",
                                "prod",
                                "DELETE",
                                rel,
                                st.lineno,
                                end_ln,
                                st.name,
                                sloc,
                                f"top-level function called only by tests ({t_refs} test refs, 0 prod callers)",
                            )
                        )
        else:
            _analyze_py_test(
                tree,
                src_lines,
                comments,
                rel,
                trivial_syms,
                locked_tests,
                locked_files,
                locked_fp,
                candidates,
                lock_mode,
            )

    candidates.extend(disjoint_prod_clones(clones))
    return {
        "files": files_out,
        "candidates": candidates,
        "locked_tests": sorted(set(locked_tests)),
        "locked_files": sorted(set(locked_files)),
        "locked_fingerprints": locked_fp,
    }
