"""Deterministic keep/revert gate enforcement and TSV ledger writer."""

from __future__ import annotations

import hashlib
import io
import re
import shutil
import tokenize
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from scan_common import run_cmd

SKIP_PATTERNS = re.compile(
    r"(?:\b(?:[tbf]\.Skip(?:f|Now)?|pytest\.mark\.(?:skip|skipif|xfail)|unittest\.skip(?:If|Unless)?|skipTest|"
    r"(?:it|test|describe)\.skip|test\.fixme|xit|Assert\.Inconclusive|markTestSkipped|markTestIncomplete)\b|"
    r"\[(?:Fact|Theory|TestMethod)\s*\([^)]*\bSkip\s*=|\[Ignore\b|#\[ignore\b)"
)
LEDGER_HEADER = "timestamp\tcommit\tlane\tverdict\tdelta_sloc\tdelta_ast\tdelta_comments\tdelta_cog\thypothesis\treasons\n"


def file_sha256(path: Path) -> str:
    try:
        return hashlib.sha256(path.read_bytes()).hexdigest()[:16]
    except OSError:
        return ""


def _strip_py_comments_and_strings(src: str) -> str:
    buf = [list(ln) for ln in src.splitlines(keepends=True)]
    try:
        for tok in tokenize.generate_tokens(io.StringIO(src).readline):
            if tok.type not in {tokenize.COMMENT, tokenize.STRING}:
                continue
            (sl, sc), (el, ec) = tok.start, tok.end
            for ln in range(sl, min(el, len(buf)) + 1):
                row = buf[ln - 1]
                for col in range(
                    sc if ln == sl else 0, min(ec if ln == el else len(row), len(row))
                ):
                    if row[col] not in "\r\n":
                        row[col] = " "
    except tokenize.TokenError:
        return "\n".join(
            ln for ln in src.splitlines() if not ln.lstrip().startswith("#")
        )
    return "".join("".join(row) for row in buf)


def _strip_cstyle_comments_and_strings(src: str) -> str:
    out: list[str] = []
    i, n, in_str, in_block = 0, len(src), None, False
    while i < n:
        ch, nxt = src[i], src[i + 1] if i + 1 < n else ""
        if in_block:
            if ch == "*" and nxt == "/":
                in_block, i = False, i + 2
            else:
                if ch == "\n":
                    out.append("\n")
                i += 1
        elif in_str:
            if ch == "\\" and in_str != "`" and i + 1 < n:
                i += 2
            else:
                if ch == in_str:
                    in_str = None
                elif ch == "\n":
                    out.append("\n")
                i += 1
        elif ch == "/" and nxt == "/":
            nl = src.find("\n", i)
            i = n if nl < 0 else nl
        elif ch == "/" and nxt == "*":
            in_block, i = True, i + 2
        elif ch in {"'", '"', "`"}:
            in_str, i = ch, i + 1
            out.append(" ")
        else:
            out.append(ch)
            i += 1
    return "".join(out)


def count_skips(path: Path) -> int:
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return 0
    code_only = (
        _strip_py_comments_and_strings(text)
        if path.suffix == ".py"
        else _strip_cstyle_comments_and_strings(text)
    )
    return len(SKIP_PATTERNS.findall(code_only))


def attach_file_fingerprints(target: Path, files: list[dict[str, Any]]) -> None:
    root = target.parent if target.is_file() else target
    for entry in files:
        fpath = root / entry["path"]
        entry["sha256"] = file_sha256(fpath)
        entry["skip_count"] = count_skips(fpath) if entry.get("is_test") else 0


def _has_config(root: Path, names: tuple[str, ...]) -> bool:
    for d in (root, *root.parents):
        if any((d / n).exists() for n in names):
            return True
        if (d / ".git").exists():
            break
    return False


def _has_dotnet_project(root: Path) -> bool:
    for d in (root, *root.parents):
        if any(d.glob("*.sln")) or any(d.glob("*.csproj")):
            return True
        if (d / ".git").exists():
            break
    return False


def canonical_format_files(root: Path, files: list[dict[str, Any]]) -> list[str]:
    """Format strictly the provided file entries (in-lane touched files only)."""
    ran: list[str] = []

    def paths_for(*langs: str) -> list[str]:
        return [
            str(root / f["path"])
            for f in files
            if f.get("lang") in langs and (root / f["path"]).exists()
        ]

    go_paths = paths_for("go")
    py_paths = paths_for("python")
    rs_paths = paths_for("rust")
    sh_paths = paths_for("shell")
    web_paths = paths_for("ts", "js", "vue", "svelte")
    cs_paths = paths_for("csharp")

    if go_paths and shutil.which("gofmt"):
        run_cmd(["gofmt", "-w", *go_paths])
        ran.append("gofmt -w")
    if py_paths and shutil.which("ruff"):
        run_cmd(["ruff", "format", "--no-cache", *py_paths])
        ran.append("ruff format --no-cache")
    if rs_paths and shutil.which("rustfmt"):
        run_cmd(["rustfmt", *rs_paths])
        ran.append("rustfmt")
    if sh_paths and shutil.which("shfmt"):
        run_cmd(["shfmt", "-w", *sh_paths])
        ran.append("shfmt -w")
    if (
        web_paths
        and shutil.which("prettier")
        and _has_config(
            root,
            (
                ".prettierrc",
                ".prettierrc.json",
                ".prettierrc.js",
                ".prettierrc.cjs",
                ".prettierrc.yml",
                "prettier.config.js",
                "prettier.config.mjs",
            ),
        )
    ):
        run_cmd(["prettier", "--write", *web_paths], cwd=root)
        ran.append("prettier --write")
    if cs_paths and shutil.which("dotnet") and _has_dotnet_project(root):
        rels = [
            f["path"]
            for f in files
            if f.get("lang") == "csharp" and (root / f["path"]).exists()
        ]
        run_cmd(["dotnet", "format", "whitespace", "--include", *rels], cwd=root)
        ran.append("dotnet format whitespace")
    return ran


def git_head(cwd: Path) -> str:
    proc = run_cmd(["git", "rev-parse", "--short", "HEAD"], cwd=cwd, timeout=15)
    return proc.stdout.strip() if proc.returncode == 0 else "nogit"


def ensure_git_exclude(cwd: Path, entry: str = ".shrink/") -> bool:
    """Append entry to .git/info/exclude without touching tracked .gitignore."""
    if not cwd.exists():
        return False
    proc = run_cmd(["git", "rev-parse", "--git-dir"], cwd=cwd, timeout=15)
    if proc.returncode != 0:
        return False
    git_dir = Path(proc.stdout.strip())
    if not git_dir.is_absolute():
        git_dir = (cwd / git_dir).resolve()
    exclude = git_dir / "info" / "exclude"
    exclude.parent.mkdir(parents=True, exist_ok=True)
    existing = exclude.read_text(encoding="utf-8") if exclude.exists() else ""
    if entry not in {ln.strip() for ln in existing.splitlines()}:
        prefix = "" if (not existing or existing.endswith("\n")) else "\n"
        with exclude.open("a", encoding="utf-8") as fh:
            fh.write(f"{prefix}{entry}\n")
    return True


def changed_files(
    base_files: dict[str, dict[str, Any]],
    curr_files: dict[str, dict[str, Any]],
) -> tuple[list[str], list[str], list[str]]:
    modified = [
        p
        for p in curr_files
        if p in base_files
        and curr_files[p].get("sha256") != base_files[p].get("sha256")
    ]
    return (
        sorted(modified),
        sorted(p for p in curr_files if p not in base_files),
        sorted(p for p in base_files if p not in curr_files),
    )


def _check_lane_isolation(
    lane: str,
    baseline: dict[str, Any],
    current: dict[str, Any],
    base_files: dict[str, dict[str, Any]],
    curr_files: dict[str, dict[str, Any]],
    modified: list[str],
    added: list[str],
    touched: list[str],
) -> list[str]:
    reasons: list[str] = []
    if lane == "prod":
        bad = [
            p
            for p in touched
            if (curr_files.get(p) or base_files.get(p) or {}).get("is_test")
        ]
        return (
            [
                f"lane_isolation: prod lane forbids editing test files: {', '.join(bad[:5])}"
            ]
            if bad
            else []
        )

    bad_prod = [
        p
        for p in touched
        if not (curr_files.get(p) or base_files.get(p) or {}).get("is_test")
    ]
    if bad_prod:
        reasons.append(
            f"lane_isolation: test lane forbids editing prod files: {', '.join(bad_prod[:5])}"
        )

    base_locked = set(baseline.get("locked_tests", []))
    missing = sorted(base_locked - set(current.get("locked_tests", [])))
    if missing:
        reasons.append(f"locked_test_deleted: {', '.join(missing[:5])}")

    locked_files = set(baseline.get("locked_files", [])) | {
        item[:-2] for item in base_locked if item.endswith(":*")
    }
    touched_locked = sorted(locked_files & set(touched))
    if touched_locked:
        reasons.append(f"locked_test_file_modified: {', '.join(touched_locked[:5])}")

    curr_fp = current.get("locked_fingerprints", {})
    mutated = sorted(
        k
        for k, v in baseline.get("locked_fingerprints", {}).items()
        if k in curr_fp and curr_fp[k] != v
    )
    if mutated:
        reasons.append(f"locked_test_weakened: {', '.join(mutated[:5])}")

    for p in modified + added:
        if (curr_files.get(p) or {}).get("is_test"):
            delta = curr_files[p].get("skip_count", 0) - (base_files.get(p) or {}).get(
                "skip_count", 0
            )
            if delta > 0:
                reasons.append(
                    f"test_skip_added: {p} added {delta} skip/xfail marker(s)"
                )
    return reasons


def _check_anti_golf(
    bm: dict[str, Any],
    cm: dict[str, Any],
    base_files: dict[str, dict[str, Any]],
    curr_files: dict[str, dict[str, Any]],
    modified: list[str],
) -> list[str]:
    reasons: list[str] = []
    base_ast = max(bm.get("total_ast_nodes", 0), 1)
    ast_drop = (base_ast - cm.get("total_ast_nodes", 0)) / base_ast
    bd_g = bm.get("avg_ast_nodes_per_line", 0.0)
    dj_g = ((cm.get("avg_ast_nodes_per_line", 0.0) - bd_g) / bd_g) if bd_g > 0 else 0.0
    if dj_g > 0.12 and ast_drop < 0.02:
        reasons.append(
            f"anti_golf: global avg_ast_nodes_per_line jumped {dj_g * 100:.1f}% with only {ast_drop * 100:.1f}% AST drop"
        )
    for p in modified:
        bf, cf = base_files[p], curr_files[p]
        bd = bf.get("avg_ast_nodes_per_line", 0.0)
        f_drop = (max(bf.get("ast_nodes", 0), 1) - cf.get("ast_nodes", 0)) / max(
            bf.get("ast_nodes", 0), 1
        )
        f_jump = ((cf.get("avg_ast_nodes_per_line", 0.0) - bd) / bd) if bd > 0 else 0.0
        if f_jump > 0.12 and f_drop < 0.02:
            reasons.append(
                f"anti_golf: {p} density jumped {f_jump * 100:.1f}% with only {f_drop * 100:.1f}% file AST drop"
            )
        for key in ("max_func_cog", "max_nesting"):
            if cf.get(key, 0) > bf.get(key, 0):
                reasons.append(
                    f"anti_golf: {p} {key} increased {bf.get(key)} -> {cf.get(key)}"
                )
    for key in ("max_func_cog", "max_nesting"):
        if cm.get(key, 0) > bm.get(key, 0):
            reasons.append(f"anti_golf: {key} increased {bm.get(key)} -> {cm.get(key)}")
    return reasons


def _check_anti_collapse(
    bm: dict[str, Any],
    cm: dict[str, Any],
    base_files: dict[str, dict[str, Any]],
    curr_files: dict[str, dict[str, Any]],
    modified: list[str],
) -> list[str]:
    reasons: list[str] = []
    b_max, c_max = bm.get("max_file_sloc", 0), cm.get("max_file_sloc", 0)
    cap = max(b_max, 400) * 1.05
    if c_max > cap:
        reasons.append(f"anti_collapse: max_file_sloc {c_max} exceeds cap {cap:.0f}")
    if cm.get("files_over_400", 0) > bm.get("files_over_400", 0):
        reasons.append(
            f"anti_collapse: files_over_400 increased {bm.get('files_over_400')} -> {cm.get('files_over_400')}"
        )
    if cm.get("file_count", 0) < bm.get("file_count", 0):
        if c_max > max(b_max, 400):
            reasons.append(
                f"anti_collapse: file count dropped {bm.get('file_count')}->{cm.get('file_count')} while max_file_sloc grew to {c_max}"
            )
        elif (
            cm.get("gini_file_sloc", 0.0) > bm.get("gini_file_sloc", 0.0) + 0.05
            and c_max > b_max + 40
        ):
            reasons.append(
                "anti_collapse: distinct modules collapsed into larger file (gini spike)"
            )
    for p in modified:
        bs, cs = base_files[p].get("code_sloc", 0), curr_files[p].get("code_sloc", 0)
        if bs > 400 and cs > bs + 30:
            reasons.append(f"anti_collapse: god file {p} grew {bs} -> {cs} SLOC (>+30)")
    return reasons


def _append_ledger(
    ledger_path: Path,
    commit: str,
    lane: str,
    verdict: str,
    deltas: dict[str, int],
    hypothesis: str,
    reasons: list[str],
) -> None:
    ledger_path.parent.mkdir(parents=True, exist_ok=True)
    if not ledger_path.exists():
        ledger_path.write_text(LEDGER_HEADER, encoding="utf-8")
    ts = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    hyp = hypothesis.replace("\t", " ").replace("\n", " ").strip()
    rsn = "; ".join(reasons).replace("\t", " ").replace("\n", " ")
    row = f"{ts}\t{commit}\t{lane}\t{verdict}\t{deltas['code_sloc']}\t{deltas['ast_nodes']}\t{deltas['comment_lines']}\t{deltas['sum_cog_complexity']}\t{hyp}\t{rsn}\n"
    with ledger_path.open("a", encoding="utf-8") as fh:
        fh.write(row)


def evaluate_gate(
    *,
    lane: str,
    baseline: dict[str, Any],
    current: dict[str, Any],
    test_cmd: str,
    cwd: Path,
    allow_comment_only: bool = False,
    allow_split: bool = False,
    hypothesis: str = "",
    ledger_path: Path | None = None,
) -> dict[str, Any]:
    reasons: list[str] = []
    if (
        baseline.get("target")
        and current.get("target")
        and baseline["target"] != current["target"]
    ):
        reasons.append(
            f"scope_mismatch: baseline={baseline['target']} current={current['target']}"
        )

    bm, cm = baseline["metrics"], current["metrics"]
    base_files = {f["path"]: f for f in baseline.get("files", [])}
    curr_files = {f["path"]: f for f in current.get("files", [])}
    modified, added, deleted = changed_files(base_files, curr_files)
    touched = sorted(set(modified + added + deleted))

    reasons.extend(
        _check_lane_isolation(
            lane, baseline, current, base_files, curr_files, modified, added, touched
        )
    )
    # Diff directive multisets across the target so moving a function + its directive
    # into a new sibling file during a SPLIT is preserved, while deletion still fails.
    base_dirs = Counter(d for f in base_files.values() for d in f.get("directives", []))
    curr_dirs = Counter(d for f in curr_files.values() for d in f.get("directives", []))
    lost_dirs = list((base_dirs - curr_dirs).elements())
    if lost_dirs:
        reasons.append(f"directive_deleted: removed {lost_dirs[0]!r}")

    reasons.extend(_check_anti_golf(bm, cm, base_files, curr_files, modified))
    reasons.extend(_check_anti_collapse(bm, cm, base_files, curr_files, modified))

    ast_key = "prod_ast_nodes" if lane == "prod" else "test_ast_nodes"
    b_ast, c_ast = (
        bm.get(ast_key, bm.get("total_ast_nodes", 0)),
        cm.get(ast_key, cm.get("total_ast_nodes", 0)),
    )
    split_improved = (
        allow_split
        and lane == "prod"
        and (
            cm.get("files_over_400", 0) < bm.get("files_over_400", 0)
            or cm.get("max_file_sloc", 0) <= bm.get("max_file_sloc", 0) - 50
        )
        and c_ast <= int(b_ast * 1.02) + 50
    )
    if not (
        c_ast < b_ast
        or split_improved
        or (
            allow_comment_only
            and cm.get("comment_lines", 0) < bm.get("comment_lines", 0)
            and c_ast <= b_ast
        )
    ):
        reasons.append(
            f"no_improvement: {ast_key} {b_ast} -> {c_ast} (comment_lines {bm.get('comment_lines')} -> {cm.get('comment_lines')})"
        )

    test_exit_code: int | None = None
    test_tail = ""
    if not reasons and test_cmd.strip():
        proc = run_cmd(test_cmd, shell=True, cwd=cwd, timeout=None)
        test_exit_code = proc.returncode
        if proc.returncode != 0:
            test_tail = (proc.stdout + "\n" + proc.stderr).strip()[-400:]
            reasons.append(f"test_failed: exit code {proc.returncode}")

    verdict = "KEEP" if not reasons else "REVERT"
    deltas = {
        "code_sloc": cm.get("total_code_sloc", 0) - bm.get("total_code_sloc", 0),
        "ast_nodes": cm.get("total_ast_nodes", 0) - bm.get("total_ast_nodes", 0),
        "lane_ast_nodes": c_ast - b_ast,
        "comment_lines": cm.get("comment_lines", 0) - bm.get("comment_lines", 0),
        "sum_cog_complexity": cm.get("sum_cog_complexity", 0)
        - bm.get("sum_cog_complexity", 0),
        "max_file_sloc": cm.get("max_file_sloc", 0) - bm.get("max_file_sloc", 0),
    }
    if ledger_path is not None:
        _append_ledger(
            ledger_path,
            current.get("git_head") or git_head(cwd),
            lane,
            verdict,
            deltas,
            hypothesis,
            reasons,
        )

    out: dict[str, Any] = {
        "verdict": verdict,
        "lane": lane,
        "reasons": reasons,
        "deltas": deltas,
        "touched_files": touched,
        "test_exit_code": test_exit_code,
        "metrics": cm,
    }
    if test_tail:
        out["test_output_tail"] = test_tail
    return out


def build_report(
    baseline: dict[str, Any],
    current: dict[str, Any],
    ledger_path: Path | None = None,
) -> dict[str, Any]:
    """Summarize cumulative deltas, ledger counts, and per-lane plateau status."""
    bm, cm = baseline["metrics"], current["metrics"]
    keys = (
        "total_code_sloc",
        "prod_code_sloc",
        "test_code_sloc",
        "total_ast_nodes",
        "comment_lines",
        "sum_cog_complexity",
        "max_file_sloc",
        "files_over_400",
    )
    summary: dict[str, dict[str, Any]] = {}
    for k in keys:
        b, c = bm.get(k, 0), cm.get(k, 0)
        delta = c - b
        pct = round((delta / b) * 100.0, 2) if b else 0.0
        summary[k] = {"before": b, "after": c, "delta": delta, "pct": pct}

    rows: list[dict[str, Any]] = []
    if ledger_path and ledger_path.exists():
        for ln in ledger_path.read_text(encoding="utf-8").splitlines()[1:]:
            parts = ln.split("\t")
            if len(parts) < 9:
                continue
            try:
                d_sloc, d_ast = int(parts[4]), int(parts[5])
            except ValueError:
                continue
            rows.append(
                {
                    "lane": parts[2],
                    "verdict": parts[3],
                    "delta_code_sloc": d_sloc,
                    "delta_ast_nodes": d_ast,
                    "hypothesis": parts[8],
                }
            )

    lanes: dict[str, dict[str, Any]] = {}
    for lane in ("prod", "test"):
        lrows = [r for r in rows if r["lane"] == lane]
        keeps = [r for r in lrows if r["verdict"] == "KEEP"]
        reverts = [r for r in lrows if r["verdict"] == "REVERT"]
        base_ast = max(
            bm.get("prod_ast_nodes" if lane == "prod" else "test_ast_nodes", 0)
            or bm.get("total_ast_nodes", 0),
            1,
        )
        reason = ""
        if len(lrows) >= 2 and all(r["verdict"] == "REVERT" for r in lrows[-2:]):
            reason = "2 consecutive REVERTs"
        elif len(keeps) >= 2 and all(
            (-r["delta_ast_nodes"] / base_ast) < 0.02 for r in keeps[-2:]
        ):
            reason = "2 consecutive KEEPs <2% AST drop"
        lanes[lane] = {
            "keeps": len(keeps),
            "reverts": len(reverts),
            "plateau_reached": bool(reason),
            "plateau_reason": reason,
        }

    return {
        "target": current.get("target") or baseline.get("target", ""),
        "lock_mode": baseline.get("lock_mode", "standard"),
        "summary": summary,
        "lanes": lanes,
        "iterations": len(rows),
    }


def format_report_md(rep: dict[str, Any]) -> str:
    """Format a build_report payload as a concise Before/After markdown table."""
    s = rep["summary"]
    lines = [
        "| Metric | Before | After | Delta |",
        "|---|---:|---:|---:|",
    ]
    labels = (
        ("total_code_sloc", "Total Code SLOC"),
        ("prod_code_sloc", "Prod Code SLOC"),
        ("test_code_sloc", "Test Code SLOC"),
        ("total_ast_nodes", "Total AST Nodes"),
        ("comment_lines", "Comment Lines"),
        ("sum_cog_complexity", "Cognitive Complexity"),
        ("max_file_sloc", "Max File SLOC"),
        ("files_over_400", "Files >400 SLOC"),
    )
    for k, label in labels:
        row = s[k]
        sign = "+" if row["delta"] > 0 else ""
        lines.append(
            f"| {label} | {row['before']} | {row['after']} | {sign}{row['delta']} ({sign}{row['pct']}%) |"
        )
    lines.append("")
    for lane in ("prod", "test"):
        st = rep["lanes"][lane]
        plat = (
            f"PLATEAU ({st['plateau_reason']})" if st["plateau_reached"] else "active"
        )
        lines.append(
            f"- Lane `{lane}`: {st['keeps']} KEEP, {st['reverts']} REVERT — {plat}"
        )
    return "\n".join(lines)
