"""Declarative UI spec generators for rex-canvas primitive views (pr, approve, fleet, decide, audit)."""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
from pathlib import Path
from typing import Any

GH_REF_RE = re.compile(r"^(?P<repo>[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+)#(?P<num>\d+)$")
GH_URL_RE = re.compile(
    r"^https?://github\.com/(?P<repo>[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+)/pull/(?P<num>\d+)(?:[/?#].*)?$"
)
GH_REMOTE_SSH_RE = re.compile(r"^git@github\.com:(?P<repo>[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+?)(?:\.git)?$")
GH_REMOTE_HTTPS_RE = re.compile(r"^https?://github\.com/(?P<repo>[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+?)(?:\.git)?/?$")
SAFE_IDENT_RE = re.compile(r"[^A-Za-z0-9_-]+")
SAFE_CALC_IDENT_RE = re.compile(r"[^A-Za-z0-9_]+")
UNSAFE_URL_CHARS_RE = re.compile(r"[\x00-\x20\x7f`$;|]|&&|\$\(")

SEVERITY_ORDER = {
    "critical": 0,
    "crit": 0,
    "p1": 0,
    "high": 1,
    "p2": 1,
    "medium": 2,
    "med": 2,
    "moderate": 2,
    "p3": 2,
    "low": 3,
    "p4": 3,
    "info": 4,
    "informational": 4,
    "note": 4,
}

SEVERITY_SHORT = {
    "critical": "CRIT",
    "crit": "CRIT",
    "p1": "CRIT",
    "high": "HIGH",
    "p2": "HIGH",
    "medium": "MED",
    "med": "MED",
    "moderate": "MED",
    "p3": "MED",
    "low": "LOW",
    "p4": "LOW",
    "info": "INFO",
    "informational": "INFO",
    "note": "INFO",
}

STATE_PRIORITY = {"blocked": 0, "error": 1, "done": 2, "working": 3, "idle": 4, "": 5}
VALID_THEMES = ("pattern26", "slate")


def apply_theme(spec: dict[str, Any], theme: str | None = None) -> dict[str, Any]:
    """Attach a validated optional theme ('pattern26' | 'slate') to a canvas spec."""
    if theme is None:
        return spec
    clean = str(theme).strip().lower()
    if not clean:
        return spec
    if clean not in VALID_THEMES:
        raise ValueError(f"Unsupported theme '{theme}' (expected pattern26 or slate).")
    return {**spec, "theme": clean}


def _clip(text: str, max_len: int) -> str:
    clean = re.sub(r"\s+", " ", (text or "").strip())
    if len(clean) <= max_len:
        return clean
    return clean[: max_len - 1] + "…" if max_len > 1 else "…"


def _safe_id(raw: str, fallback: str = "item") -> str:
    cleaned = SAFE_IDENT_RE.sub("-", (raw or "").strip()).strip("-_")
    return cleaned or fallback


def _safe_calc_ident(raw: str, fallback: str = "field") -> str:
    cleaned = SAFE_CALC_IDENT_RE.sub("_", (raw or "").strip()).strip("_")
    if not cleaned:
        return fallback
    if cleaned[0].isdigit():
        cleaned = f"f_{cleaned}"
    return cleaned


def _sanitize_http_url(url: str | None) -> str | None:
    if not url or not isinstance(url, str):
        return None
    stripped = url.strip()
    if not stripped.startswith(("https://", "http://")):
        return None
    if UNSAFE_URL_CHARS_RE.search(stripped):
        return None
    return stripped


def _run_cmd(cmd: list[str], *, cwd: Path | None = None, timeout: int = 20) -> tuple[int, str, str]:
    proc = subprocess.run(
        cmd,
        cwd=str(cwd) if cwd else None,
        text=True,
        capture_output=True,
        timeout=timeout,
        check=False,
    )
    return proc.returncode, proc.stdout, proc.stderr


def _resolve_companion_bin(name: str, env_key: str, script_dir: Path) -> str:
    override = os.environ.get(env_key, "").strip()
    if override:
        return override
    sibling = script_dir / name
    if sibling.is_file():
        return str(sibling)
    found = shutil.which(name)
    if found:
        return found
    return name


def _extract_diff_path(line: str, prefix: str) -> str:
    rest = line[len(prefix) :].strip().split("\t")[0].strip()
    if not rest or rest == "/dev/null":
        return ""
    if rest.startswith(("a/", "b/")):
        return rest[2:]
    return rest


def parse_unified_diff_files(diff_text: str) -> list[dict[str, Any]]:
    """Split a unified diff into per-file sections with deterministic +add/-del counts."""
    normalized = (diff_text or "").replace("\r\n", "\n")
    if not normalized.strip():
        return []

    blocks: list[dict[str, Any]] = []
    cur: dict[str, Any] | None = None

    def flush() -> None:
        nonlocal cur
        if cur is not None and cur["lines"]:
            blocks.append(cur)
        cur = None

    for line in normalized.split("\n"):
        if line.startswith("diff --git "):
            flush()
            parts = line[len("diff --git ") :].strip().split()
            b_part = parts[1] if len(parts) >= 2 else (parts[0] if parts else "")
            git_path = b_part[2:] if b_part.startswith(("a/", "b/")) else b_part
            cur = {"lines": [line], "git_path": git_path, "old_path": "", "new_path": "", "saw_content": False}
            continue

        if line.startswith("--- "):
            if cur is not None and cur["saw_content"]:
                flush()
            if cur is None:
                cur = {"lines": [], "git_path": "", "old_path": "", "new_path": "", "saw_content": False}
            cur["old_path"] = _extract_diff_path(line, "--- ")
            cur["lines"].append(line)
            continue

        if cur is None:
            cur = {"lines": [], "git_path": "", "old_path": "", "new_path": "", "saw_content": False}

        if line.startswith("+++ "):
            cur["new_path"] = _extract_diff_path(line, "+++ ")
            cur["lines"].append(line)
            continue

        if line.startswith(("@@", "+", "-")):
            cur["saw_content"] = True
        cur["lines"].append(line)

    flush()

    out: list[dict[str, Any]] = []
    for idx, blk in enumerate(blocks):
        lines: list[str] = blk["lines"]
        chunk = "\n".join(lines).rstrip() + "\n"
        added = 0
        removed = 0
        status = "MOD"
        for ln in lines:
            if ln.startswith("new file mode") or blk["old_path"] == "":
                if any(item.startswith("--- /dev/null") for item in lines):
                    status = "ADD"
            if ln.startswith("deleted file mode") or any(item.startswith("+++ /dev/null") for item in lines):
                status = "DEL"
            if ln.startswith("+") and not ln.startswith("+++ "):
                added += 1
            elif ln.startswith("-") and not ln.startswith("--- "):
                removed += 1
        file_path = blk["new_path"] or blk["old_path"] or blk["git_path"] or f"file-{idx + 1}.diff"
        out.append(
            {
                "path": file_path,
                "diff": chunk,
                "added": added,
                "removed": removed,
                "status": status,
            }
        )
    return out


def _summarize_markdown_excerpt(body: str, *, max_chars: int = 900) -> str:
    clean = (body or "").strip()
    if not clean:
        return "_No description provided._"
    lines: list[str] = []
    total = 0
    for raw in clean.splitlines():
        line = raw.rstrip()
        if line.startswith("<!--") and line.endswith("-->"):
            continue
        if total + len(line) + 1 > max_chars and lines:
            lines.append("…")
            break
        lines.append(line)
        total += len(line) + 1
    return "\n".join(lines).strip() or "_No description provided._"


def _normalize_gh_checks(rollup: list[dict[str, Any]]) -> list[dict[str, str]]:
    checks: list[dict[str, str]] = []
    for item in rollup:
        if not isinstance(item, dict):
            continue
        name = str(item.get("name") or item.get("context") or "check").strip()
        conclusion = str(item.get("conclusion") or "").upper()
        status = str(item.get("status") or item.get("state") or "").upper()
        if conclusion in {"SUCCESS", "NEUTRAL", "SKIPPED"} or (not conclusion and status == "SUCCESS"):
            verdict = "pass"
            label = conclusion or status or "PASS"
        elif conclusion in {"FAILURE", "TIMED_OUT", "CANCELLED", "ACTION_REQUIRED", "STARTUP_FAILURE"} or status in {
            "FAILURE",
            "ERROR",
        }:
            verdict = "fail"
            label = conclusion or status or "FAIL"
        else:
            verdict = "pending"
            label = status or conclusion or "PENDING"
        checks.append({"name": name, "verdict": verdict, "label": label})
    return checks


def load_pr_from_github(repo: str, number: int) -> dict[str, Any]:
    """Hydrate PR data from live GitHub PR via `gh pr view` and `gh pr diff`."""
    gh = shutil.which("gh") or "gh"
    fields = (
        "number,title,body,url,headRefName,baseRefName,state,isDraft,"
        "author,additions,deletions,changedFiles,files,statusCheckRollup,mergeable,reviewDecision"
    )
    rc, view_out, view_err = _run_cmd(
        [gh, "pr", "view", str(number), "--repo", repo, "--json", fields],
        timeout=25,
    )
    if rc != 0:
        raise RuntimeError(f"gh pr view failed for {repo}#{number}: {view_err.strip() or view_out.strip()}")
    meta = json.loads(view_out)

    rc_d, diff_out, diff_err = _run_cmd([gh, "pr", "diff", str(number), "--repo", repo], timeout=25)
    if rc_d != 0:
        raise RuntimeError(f"gh pr diff failed for {repo}#{number}: {diff_err.strip() or diff_out.strip()}")

    diff_files = parse_unified_diff_files(diff_out)
    diff_by_path = {f["path"]: f for f in diff_files}

    merged_files: list[dict[str, Any]] = []
    seen_paths: set[str] = set()
    for f in meta.get("files") or []:
        if not isinstance(f, dict):
            continue
        fpath = str(f.get("path") or "").strip()
        if not fpath:
            continue
        seen_paths.add(fpath)
        df = diff_by_path.get(fpath)
        added = int(f.get("additions") if f.get("additions") is not None else (df["added"] if df else 0))
        removed = int(f.get("deletions") if f.get("deletions") is not None else (df["removed"] if df else 0))
        status = str(f.get("changeType") or (df["status"] if df else "MOD")).upper()[:3]
        merged_files.append(
            {
                "path": fpath,
                "added": added,
                "removed": removed,
                "status": status,
                "diff": df["diff"] if df else f"--- a/{fpath}\n+++ b/{fpath}\n(binary or empty patch)\n",
            }
        )
    for df in diff_files:
        if df["path"] not in seen_paths:
            merged_files.append(df)

    author_obj = meta.get("author") or {}
    author = str(author_obj.get("login") or author_obj.get("name") or "unknown")
    state = "DRAFT" if meta.get("isDraft") else str(meta.get("state") or "OPEN").upper()

    return {
        "ref": f"{repo}#{number}",
        "task_id": _safe_id(f"{repo.replace('/', '-')}-pr-{number}"),
        "title": str(meta.get("title") or f"PR #{number}"),
        "header_title": f"PR #{number} · {repo}",
        "subtitle": f"{meta.get('headRefName', 'head')} -> {meta.get('baseRefName', 'main')} · @{author}",
        "state": state,
        "url": _sanitize_http_url(meta.get("url")) or f"https://github.com/{repo}/pull/{number}",
        "body": str(meta.get("body") or ""),
        "checks": _normalize_gh_checks(list(meta.get("statusCheckRollup") or [])),
        "files": merged_files,
        "additions": int(meta.get("additions") or sum(f["added"] for f in merged_files)),
        "deletions": int(meta.get("deletions") or sum(f["removed"] for f in merged_files)),
    }


def _detect_git_base_branch(repo_dir: Path, explicit_base: str | None) -> str:
    if explicit_base:
        return explicit_base
    rc, sym_out, _ = _run_cmd(["git", "-C", str(repo_dir), "symbolic-ref", "refs/remotes/origin/HEAD"])
    if rc == 0 and sym_out.strip():
        cand = sym_out.strip().removeprefix("refs/remotes/")
        if _run_cmd(["git", "-C", str(repo_dir), "rev-parse", "--verify", cand])[0] == 0:
            return cand
    for cand in ("origin/main", "main", "origin/master", "master"):
        if _run_cmd(["git", "-C", str(repo_dir), "rev-parse", "--verify", cand])[0] == 0:
            return cand
    return "HEAD~1"


def _github_url_from_remote(remote_url: str) -> str | None:
    clean = (remote_url or "").strip()
    m_ssh = GH_REMOTE_SSH_RE.match(clean)
    if m_ssh:
        return _sanitize_http_url(f"https://github.com/{m_ssh.group('repo')}")
    m_https = GH_REMOTE_HTTPS_RE.match(clean)
    if m_https:
        return _sanitize_http_url(f"https://github.com/{m_https.group('repo')}")
    return None


def load_pr_from_local_git(repo_dir: Path, *, base: str | None = None) -> dict[str, Any]:
    """Hydrate PR review data from a local git repository branch or working tree diff."""
    resolved = repo_dir.expanduser().resolve()
    if not resolved.is_dir():
        raise FileNotFoundError(f"Repository directory not found: {resolved}")
    rc_top, top_out, top_err = _run_cmd(["git", "-C", str(resolved), "rev-parse", "--show-toplevel"])
    if rc_top != 0:
        raise ValueError(f"Not a git repository: {resolved} ({top_err.strip()})")
    root = Path(top_out.strip())

    rc_br, br_out, _ = _run_cmd(["git", "-C", str(root), "rev-parse", "--abbrev-ref", "HEAD"])
    branch = br_out.strip() if rc_br == 0 and br_out.strip() else "HEAD"
    base_ref = _detect_git_base_branch(root, base)

    diff_text = ""
    summary_lines: list[str] = []
    commit_subject = ""

    base_short = base_ref.split("/")[-1]
    if branch != base_short and _run_cmd(["git", "-C", str(root), "rev-parse", "--verify", base_ref])[0] == 0:
        rc_d, d_out, _ = _run_cmd(["git", "-C", str(root), "diff", f"{base_ref}...HEAD"])
        if rc_d == 0 and d_out.strip():
            diff_text = d_out
            rc_log, log_out, _ = _run_cmd(["git", "-C", str(root), "log", "--oneline", f"{base_ref}..HEAD"])
            if rc_log == 0 and log_out.strip():
                summary_lines = log_out.strip().splitlines()
            rc_subj, subj_out, _ = _run_cmd(["git", "-C", str(root), "log", "-1", "--pretty=%s"])
            if rc_subj == 0:
                commit_subject = subj_out.strip()

    if not diff_text.strip():
        rc_wt, wt_out, _ = _run_cmd(["git", "-C", str(root), "diff", "HEAD"])
        if rc_wt == 0 and wt_out.strip():
            diff_text = wt_out
            commit_subject = f"Uncommitted changes on {branch}"
        else:
            rc_show, show_out, _ = _run_cmd(["git", "-C", str(root), "show", "--format=", "HEAD"])
            if rc_show == 0 and show_out.strip():
                diff_text = show_out
                rc_subj, subj_out, _ = _run_cmd(["git", "-C", str(root), "log", "-1", "--pretty=%s"])
                if rc_subj == 0:
                    commit_subject = subj_out.strip()

    diff_files = parse_unified_diff_files(diff_text)
    rc_rem, rem_out, _ = _run_cmd(["git", "-C", str(root), "remote", "get-url", "origin"])
    remote_url = _github_url_from_remote(rem_out) if rc_rem == 0 else None

    total_add = sum(f["added"] for f in diff_files)
    total_del = sum(f["removed"] for f in diff_files)
    repo_name = root.name
    body_text = "\n".join(f"- {ln}" for ln in summary_lines[:10]) if summary_lines else f"Local git diff in `{repo_name}` (`{branch}`)."

    return {
        "ref": f"{repo_name}:{branch}",
        "task_id": _safe_id(f"{repo_name}-{branch}"),
        "title": commit_subject or f"Local changes on {branch}",
        "header_title": f"{repo_name} ({branch})",
        "subtitle": f"{branch} vs {base_ref}",
        "state": "LOCAL",
        "url": remote_url,
        "body": body_text,
        "checks": [],
        "files": diff_files,
        "additions": total_add,
        "deletions": total_del,
    }


def load_pr_from_contrib(workdir: Path) -> dict[str, Any]:
    """Hydrate PR review data from a /contribute workdir (fix.diff + draft.md + contrib_receipt.json)."""
    wd = workdir.expanduser().resolve()
    if not wd.is_dir():
        raise FileNotFoundError(f"/contribute workdir not found: {wd}")

    receipt_path = wd / "contrib_receipt.json"
    receipt: dict[str, Any] = {}
    if receipt_path.is_file():
        receipt = json.loads(receipt_path.read_text(encoding="utf-8"))

    draft_path = wd / "draft.md"
    draft_text = draft_path.read_text(encoding="utf-8") if draft_path.is_file() else ""

    diff_path = wd / "fix.diff"
    if not diff_path.is_file():
        candidates = sorted(wd.glob("*.diff")) + sorted(wd.glob("*.patch"))
        if candidates:
            diff_path = candidates[0]
    diff_text = diff_path.read_text(encoding="utf-8") if diff_path.is_file() else ""
    diff_files = parse_unified_diff_files(diff_text)

    first_line = next((ln.lstrip("# ").strip() for ln in draft_text.splitlines() if ln.strip()), "")
    repo = str(receipt.get("repo") or wd.name)
    slug = str(receipt.get("candidate_slug") or wd.name)
    verified = bool(receipt.get("verified"))

    checks: list[dict[str, str]] = []
    if receipt:
        checks.append({"name": "contrib_receipt", "verdict": "pass" if verified else "fail", "label": "VERIFIED" if verified else "FAILED"})
        rc_checks = receipt.get("checks") or {}
        for ci in rc_checks.get("ci_checks") or []:
            if isinstance(ci, dict):
                ok = bool(ci.get("ok"))
                checks.append(
                    {
                        "name": _clip(str(ci.get("cmd") or "ci"), 34),
                        "verdict": "pass" if ok else "fail",
                        "label": "PASS" if ok else f"EXIT {ci.get('exit_code', 1)}",
                    }
                )
        if "ste_lint" in rc_checks and isinstance(rc_checks["ste_lint"], dict):
            ste_ok = bool(rc_checks["ste_lint"].get("passed"))
            checks.append({"name": "ste-lint", "verdict": "pass" if ste_ok else "fail", "label": "PASS" if ste_ok else "FAIL"})
        if "opsec_hits" in rc_checks:
            opsec_ok = len(rc_checks.get("opsec_hits") or []) == 0
            checks.append({"name": "OPSEC scan", "verdict": "pass" if opsec_ok else "fail", "label": "CLEAN" if opsec_ok else "LEAK"})

    url = _sanitize_http_url(receipt.get("issue_approved_url"))
    if not url and "/" in repo:
        url = _sanitize_http_url(f"https://github.com/{repo}")

    total_add = sum(f["added"] for f in diff_files)
    total_del = sum(f["removed"] for f in diff_files)
    receipt_sha = str(receipt.get("receipt_sha256") or "")[:12]
    summary_prefix = f"Receipt `{receipt_sha}` · `{receipt.get('submission_path', 'DIRECT_PR')}`\n\n" if receipt_sha else ""

    return {
        "ref": f"{repo}:{slug}",
        "task_id": _safe_id(f"contrib-{slug}"),
        "title": first_line or slug,
        "header_title": f"Contrib · {repo}",
        "subtitle": f"{slug} · {'VERIFIED' if verified else 'DRAFT'}",
        "state": "VERIFIED" if verified else "DRAFT",
        "url": url,
        "body": summary_prefix + (draft_text or "_No draft.md present._"),
        "checks": checks,
        "files": diff_files,
        "additions": total_add,
        "deletions": total_del,
        "artifact_paths": [str(p) for p in (diff_path, draft_path, receipt_path) if p.is_file()],
    }


def load_pr_data(
    target: str | None,
    *,
    repo_dir: str | None = None,
    contrib_dir: str | None = None,
    base: str | None = None,
) -> dict[str, Any]:
    """Resolve and hydrate PR data from GitHub PR, local git repo, or /contribute workdir."""
    if contrib_dir:
        return load_pr_from_contrib(Path(contrib_dir))
    if repo_dir:
        return load_pr_from_local_git(Path(repo_dir), base=base)
    if target:
        clean = target.strip()
        m_ref = GH_REF_RE.match(clean)
        if m_ref:
            return load_pr_from_github(m_ref.group("repo"), int(m_ref.group("num")))
        m_url = GH_URL_RE.match(clean)
        if m_url:
            return load_pr_from_github(m_url.group("repo"), int(m_url.group("num")))
        cand = Path(clean).expanduser()
        if cand.is_dir():
            if (cand / "contrib_receipt.json").is_file() or (cand / "fix.diff").is_file():
                return load_pr_from_contrib(cand)
            return load_pr_from_local_git(cand, base=base)
        raise ValueError(
            f"Unsupported PR target '{target}'. Use owner/repo#N, PR URL, --dir <REPO>, or --contrib <WORKDIR>."
        )
    return load_pr_from_local_git(Path("."), base=base)


def build_pr_spec(data: dict[str, Any], *, theme: str | None = None) -> dict[str, Any]:
    """Build a mobile-first 3-tab PR review canvas spec (1:PR, 2:Diff, 3:Act)."""
    state = str(data.get("state") or "OPEN").upper()
    badge_tone = (
        "success"
        if state in {"MERGED", "VERIFIED"}
        else "warning"
        if state == "DRAFT"
        else "danger"
        if state == "CLOSED"
        else "info"
        if state == "LOCAL"
        else "accent"
    )
    files = list(data.get("files") or [])
    checks = list(data.get("checks") or [])
    additions = int(data.get("additions") or 0)
    deletions = int(data.get("deletions") or 0)

    pass_cnt = sum(1 for c in checks if c["verdict"] == "pass")
    fail_cnt = sum(1 for c in checks if c["verdict"] == "fail")
    pend_cnt = sum(1 for c in checks if c["verdict"] == "pending")
    if not checks:
        ci_val = "none"
        ci_delta = "no runs"
        ci_tone = "neutral"
    elif fail_cnt > 0:
        ci_val = f"{fail_cnt} fail"
        ci_delta = f"{pass_cnt}/{len(checks)} pass"
        ci_tone = "danger"
    elif pend_cnt > 0:
        ci_val = f"{pend_cnt} run"
        ci_delta = f"{pass_cnt}/{len(checks)} pass"
        ci_tone = "warning"
    else:
        ci_val = f"{pass_cnt}/{len(checks)} pass"
        ci_delta = "all green"
        ci_tone = "success"

    check_nodes: list[dict[str, Any]] = []
    for chk in checks[:6]:
        icon = "✓" if chk["verdict"] == "pass" else "✗" if chk["verdict"] == "fail" else "◷"
        tone = "success" if chk["verdict"] == "pass" else "danger" if chk["verdict"] == "fail" else "warning"
        check_nodes.append(
            {
                "type": "text",
                "content": f"{icon} {chk['name']} ({chk['label']})",
                "tone": tone,
            }
        )
    if len(checks) > 6:
        check_nodes.append({"type": "text", "content": f"… +{len(checks) - 6} more checks", "dim": True})
    if not check_nodes:
        check_nodes.append({"type": "text", "content": "No CI check runs reported", "dim": True})

    file_rows = [
        {
            "file": f["path"],
            "path": f["path"],
            "delta": f"+{f.get('added', 0)}/-{f.get('removed', 0)}",
            "added": int(f.get("added", 0)),
            "removed": int(f.get("removed", 0)),
            "status": str(f.get("status") or "MOD"),
        }
        for f in files
    ]

    diff_file_nodes = [
        {
            "path": f["path"],
            "diff": f["diff"],
            "added": int(f.get("added", 0)),
            "removed": int(f.get("removed", 0)),
            "status": str(f.get("status") or "MOD"),
        }
        for f in files
        if f.get("diff")
    ]

    ref = str(data.get("ref") or "PR")
    task_id = str(data.get("task_id") or _safe_id(ref, "pr"))
    pr_url = _sanitize_http_url(data.get("url"))
    artifacts = list(data.get("artifact_paths") or [])
    if pr_url and pr_url not in artifacts:
        artifacts.insert(0, pr_url)

    action_buttons: list[dict[str, Any]] = [
        {
            "type": "button",
            "label": "Approve -> Chief",
            "tone": "success",
            "action": {
                "type": "rex_bus",
                "to": "chief",
                "state": "done",
                "task_id": task_id,
                "summary": f"APPROVE {ref} {{{{form.review_note}}}}",
                "body": (
                    f"Approved {ref}: {data.get('title', '')}\n"
                    + (f"URL: {pr_url}\n" if pr_url else "")
                    + "Focus file: {{selected.files.path}}\n"
                    + "Review note: {{form.review_note}}"
                ),
                **({"artifacts": artifacts} if artifacts else {}),
            },
        },
        {
            "type": "button",
            "label": "Request Changes -> Chief",
            "tone": "warning",
            "action": {
                "type": "rex_bus",
                "to": "chief",
                "state": "blocked",
                "task_id": task_id,
                "needs_decision": f"Changes requested for {ref}",
                "summary": f"CHANGES {ref} {{{{form.review_note}}}}",
                "body": (
                    f"Requested changes on {ref}: {data.get('title', '')}\n"
                    + (f"URL: {pr_url}\n" if pr_url else "")
                    + "Focus file: {{selected.files.path}}\n"
                    + "Review note: {{form.review_note}}"
                ),
                **({"artifacts": artifacts} if artifacts else {}),
            },
        },
    ]
    if pr_url:
        action_buttons.append(
            {
                "type": "button",
                "label": "Open in Browser",
                "tone": "info",
                "action": {"type": "open_url", "url": pr_url},
            }
        )

    tab1_body: list[dict[str, Any]] = [
        {
            "type": "row",
            "children": [
                {
                    "type": "kpi",
                    "label": "Files",
                    "value": len(files),
                    "delta": f"{len(diff_file_nodes)} with diff",
                    "tone": "info",
                },
                {
                    "type": "kpi",
                    "label": "Diff",
                    "value": f"+{additions}/-{deletions}",
                    "delta": f"{additions + deletions} churn",
                    "tone": "accent",
                },
                {
                    "type": "kpi",
                    "label": "CI",
                    "value": ci_val,
                    "delta": ci_delta,
                    "tone": ci_tone,
                },
                {
                    "type": "kpi",
                    "label": "Status",
                    "value": state,
                    "delta": _clip(ref, 18),
                    "tone": badge_tone,
                },
            ],
        },
        {
            "type": "row",
            "children": [
                {
                    "type": "column",
                    "flex": 3,
                    "children": [
                        {
                            "type": "table",
                            "id": "files",
                            "title": f"Files ({len(files)})",
                            "columns": [
                                {"key": "status", "label": "Op", "width": 4, "hide_narrow": True},
                                {"key": "file", "label": "File"},
                                {"key": "delta", "label": "+/-", "width": 10, "align": "right"},
                            ],
                            "rows": file_rows,
                            "max_rows": 14,
                        },
                        {"type": "card", "title": "Checks", "tone": ci_tone, "children": check_nodes},
                    ],
                },
                {
                    "type": "column",
                    "flex": 2,
                    "children": [
                        {
                            "type": "card",
                            "title": "Summary",
                            "tone": "neutral",
                            "gap": 1,
                            "children": [
                                {"type": "text", "content": str(data.get("title") or ref), "bold": True},
                                {"type": "markdown", "content": _summarize_markdown_excerpt(str(data.get("body") or ""))},
                            ],
                        },
                    ],
                },
            ],
        },
    ]

    tab2_body: list[dict[str, Any]] = (
        [
            {
                "type": "diff_files",
                "id": "pr_diff",
                "title": "Diff Files",
                "files": diff_file_nodes,
                "show_line_numbers": True,
            }
        ]
        if diff_file_nodes
        else [
            {
                "type": "card",
                "title": "Diff",
                "children": [{"type": "text", "content": "No textual diff hunks present.", "dim": True}],
            }
        ]
    )

    tab3_body: list[dict[str, Any]] = [
        {
            "type": "row",
            "children": [
                {
                    "type": "card",
                    "title": "Decision Target",
                    "tone": "info",
                    "children": [
                        {"type": "text", "content": f"{ref}: {data.get('title', '')}", "bold": True},
                        {"type": "text", "content": f"Branch: {data.get('subtitle', '')}", "dim": True},
                    ],
                },
                {
                    "type": "card",
                    "title": "Checks & Focus",
                    "tone": ci_tone,
                    "children": [
                        {"type": "text", "content": f"CI: {ci_val} ({ci_delta})", "bold": True},
                        {
                            "type": "text",
                            "content": "Selected file: {{selected.files.path}}" if file_rows else "No files",
                            "dim": True,
                        },
                    ],
                },
            ],
        },
        {
            "type": "input",
            "name": "review_note",
            "label": "Review Note",
            "placeholder": "LGTM or describe requested changes...",
        },
        {"type": "row", "children": action_buttons},
    ]

    return apply_theme(
        {
            "title": str(data.get("header_title") or ref),
            "subtitle": str(data.get("subtitle") or ""),
            "badge": {"text": state, "tone": badge_tone},
            "initial_form": {"review_note": ""},
            "tabs": [
                {"id": "pr", "label": "PR", "body": tab1_body},
                {
                    "id": "diff",
                    "label": "Diff",
                    **({"badge": str(len(diff_file_nodes))} if diff_file_nodes else {}),
                    "body": tab2_body,
                },
                {"id": "act", "label": "Act", "body": tab3_body},
            ],
        },
        theme,
    )


def build_approve_spec(raw_input: Any) -> dict[str, Any]:
    """Build a batch sign-off deck spec from JSON items or {title, items}."""
    if isinstance(raw_input, list):
        cfg: dict[str, Any] = {"items": raw_input}
    elif isinstance(raw_input, dict):
        cfg = raw_input
    else:
        raise ValueError("approve input must be a JSON object or array of sign-off items.")

    raw_items = cfg.get("items") or cfg.get("queue") or []
    if not isinstance(raw_items, list) or len(raw_items) == 0:
        raise ValueError("approve input requires a non-empty 'items' array.")

    to_agent = str(cfg.get("to") or "chief").strip() or "chief"
    initial_form: dict[str, Any] = {"batch_note": str(cfg.get("note") or "")}
    rows: list[dict[str, Any]] = []
    toggles: list[dict[str, Any]] = []
    approve_all_values: dict[str, Any] = {}
    skip_all_values: dict[str, Any] = {}
    calc_terms: list[str] = []
    summary_lines: list[str] = []

    for idx, raw in enumerate(raw_items):
        if not isinstance(raw, dict):
            raise ValueError(f"approve item[{idx}] must be an object.")
        item_id = _safe_id(str(raw.get("id") or f"item-{idx + 1}"), f"item-{idx + 1}")
        field_name = f"approve_{idx + 1}_{_safe_calc_ident(item_id, 'item')}"
        title = str(raw.get("title") or raw.get("name") or raw.get("summary") or item_id)
        risk_raw = str(raw.get("risk") or raw.get("severity") or "medium").lower()
        risk_tag = SEVERITY_SHORT.get(risk_raw, risk_raw.upper()[:4] or "MED")
        preview = str(raw.get("preview") or raw.get("description") or raw.get("body") or raw.get("diff") or title)
        target = str(raw.get("target") or raw.get("repo") or raw.get("scope") or "-")
        default_approved = bool(raw.get("approved", raw.get("approve", True)))

        initial_form[field_name] = default_approved
        approve_all_values[field_name] = True
        skip_all_values[field_name] = False
        calc_terms.append(f"(form.{field_name} ? 1 : 0)")
        summary_lines.append(f"- {item_id} [{risk_tag}] {title}: approved={{{{form.{field_name}}}}}")
        rows.append(
            {
                "id": item_id,
                "title": title,
                "risk": risk_tag,
                "target": target,
                "preview": preview,
            }
        )
        toggles.append(
            {
                "type": "toggle",
                "name": field_name,
                "label": f"[{risk_tag}] {_clip(title, 48)}",
                "default_value": default_approved,
            }
        )

    approved_calc = " + ".join(calc_terms)
    high_risk_cnt = sum(1 for r in rows if r["risk"] in {"CRIT", "HIGH"})

    tab1_body: list[dict[str, Any]] = [
        {
            "type": "row",
            "children": [
                {
                    "type": "kpi",
                    "label": "Queue",
                    "value": len(rows),
                    "delta": f"-> {to_agent}",
                    "tone": "info",
                },
                {
                    "type": "kpi",
                    "label": "Approved",
                    "calc": approved_calc,
                    "format": "number",
                    "tone": "success",
                },
                {
                    "type": "kpi",
                    "label": "High Risk",
                    "value": high_risk_cnt,
                    "delta": "needs care" if high_risk_cnt else "standard",
                    "tone": "warning" if high_risk_cnt else "neutral",
                },
                {
                    "type": "kpi",
                    "label": "Deck",
                    "value": "BATCH",
                    "delta": "sign-off",
                    "tone": "accent",
                },
            ],
        },
        {
            "type": "row",
            "children": [
                {
                    "type": "column",
                    "flex": 3,
                    "children": [
                        {
                            "type": "table",
                            "id": "queue",
                            "title": f"Sign-off Queue ({len(rows)})",
                            "columns": [
                                {"key": "id", "label": "ID", "width": 8},
                                {"key": "title", "label": "Item"},
                                {"key": "risk", "label": "Risk", "width": 5},
                                {"key": "target", "label": "Target", "width": 12, "hide_narrow": True},
                            ],
                            "rows": rows,
                            "max_rows": 10,
                        },
                        {
                            "type": "card",
                            "title": "Approve / Skip Toggles",
                            "tone": "accent",
                            "gap": 0,
                            "children": toggles,
                        },
                    ],
                },
                {
                    "type": "column",
                    "flex": 2,
                    "children": [
                        {
                            "type": "card",
                            "title": "Selected Preview",
                            "tone": "info",
                            "children": [
                                {"type": "text", "content": "{{selected.queue.title}} [{{selected.queue.risk}}]", "bold": True},
                                {"type": "text", "content": "Target: {{selected.queue.target}}", "dim": True},
                                {"type": "text", "content": "{{selected.queue.preview}}"},
                            ],
                        },
                    ],
                },
            ],
        },
        {
            "type": "input",
            "name": "batch_note",
            "label": "Batch Note",
            "placeholder": "Optional sign-off note...",
        },
        {
            "type": "row",
            "children": [
                {
                    "type": "button",
                    "label": "Run Approved -> Chief",
                    "tone": "success",
                    "action": {
                        "type": "rex_bus",
                        "to": to_agent,
                        "state": "done",
                        "summary": f"BATCH APPROVE ({len(rows)} items) {{{{form.batch_note}}}}",
                        "body": "Batch sign-off decisions:\n" + "\n".join(summary_lines) + "\nNote: {{form.batch_note}}",
                    },
                },
                {
                    "type": "button",
                    "label": "All ON",
                    "tone": "info",
                    "action": {"type": "set_form", "values": approve_all_values},
                },
                {
                    "type": "button",
                    "label": "All OFF",
                    "tone": "neutral",
                    "action": {"type": "set_form", "values": skip_all_values},
                },
            ],
        },
    ]

    tab2_body: list[dict[str, Any]] = [
        {
            "type": "card",
            "title": "{{selected.queue.id}} · {{selected.queue.risk}}",
            "tone": "info",
            "gap": 1,
            "children": [
                {"type": "text", "content": "{{selected.queue.title}}", "bold": True},
                {"type": "text", "content": "Target: {{selected.queue.target}}", "dim": True},
                {"type": "markdown", "content": "{{selected.queue.preview}}"},
            ],
        }
    ]

    return apply_theme(
        {
            "title": str(cfg.get("title") or "Batch Sign-off"),
            "subtitle": str(cfg.get("subtitle") or f"{len(rows)} pending decisions"),
            "badge": {"text": "APPROVE", "tone": "accent"},
            "initial_form": initial_form,
            "tabs": [
                {"id": "queue", "label": "Queue", "badge": str(len(rows)), "body": tab1_body},
                {"id": "preview", "label": "Preview", "body": tab2_body},
            ],
        },
        cfg.get("theme"),
    )


def load_fleet_data(script_dir: Path, *, host: str | None = None) -> dict[str, Any]:
    """Collect live Rex panes and unread Chief inbox items via read-only CLI calls."""
    spawn_bin = _resolve_companion_bin("rex-spawn-track", "REX_SPAWN_TRACK_BIN", script_dir)
    bus_bin = _resolve_companion_bin("rex-bus", "REX_BUS_BIN", script_dir)

    status_cmd = [spawn_bin, "--status", "--json"]
    if host:
        status_cmd += ["--host", host]
    rc_s, out_s, err_s = _run_cmd(status_cmd, timeout=15)
    panes: list[dict[str, Any]] = []
    status_warning = ""
    if rc_s == 0 and out_s.strip():
        parsed = json.loads(out_s)
        if isinstance(parsed, list):
            panes = parsed
    elif rc_s != 0:
        status_warning = err_s.strip() or out_s.strip() or f"rex-spawn-track exited {rc_s}"

    rc_b, out_b, err_b = _run_cmd([bus_bin, "inbox", "--for", "chief", "--unread", "--json"], timeout=12)
    inbox: list[dict[str, Any]] = []
    if rc_b == 0 and out_b.strip():
        parsed_b = json.loads(out_b)
        if isinstance(parsed_b, list):
            inbox = parsed_b
    elif rc_b != 0 and not status_warning:
        status_warning = err_b.strip() or out_b.strip()

    return {"panes": panes, "inbox": inbox, "warning": status_warning}


def build_fleet_spec(data: dict[str, Any], *, theme: str | None = None) -> dict[str, Any]:
    """Build live watchtower canvas spec from rex-spawn-track --status + rex-bus unread inbox."""
    panes = list(data.get("panes") or [])
    inbox = list(data.get("inbox") or [])
    warning = str(data.get("warning") or "")

    panes_sorted = sorted(
        panes,
        key=lambda p: (
            STATE_PRIORITY.get(str(p.get("state") or "").lower(), 9),
            str(p.get("session") or ""),
            str(p.get("window") or ""),
        ),
    )

    pane_rows = [
        {
            "window": str(p.get("window") or p.get("block") or p.get("block_id") or "-"),
            "state": str(p.get("state") or "idle").lower(),
            "app": str(p.get("app") or p.get("foreground") or "-"),
            "block_id": str(p.get("block_id") or ""),
            "host": str(p.get("host") or "local"),
            "session": str(p.get("session") or ""),
            "msg": str(p.get("msg") or p.get("title") or "-"),
        }
        for p in panes_sorted
    ]

    inbox_rows = [
        {
            "id": str(m.get("id") or ""),
            "from_agent": str(m.get("from_agent") or "-"),
            "state": str(m.get("state") or "info"),
            "summary": str(m.get("summary") or ""),
            "ts": str(m.get("ts") or ""),
            "needs_decision": str(m.get("needs_decision") or ""),
        }
        for m in inbox
    ]

    alerts_cnt = sum(1 for p in pane_rows if p["state"] in {"blocked", "error"})
    working_cnt = sum(1 for p in pane_rows if p["state"] == "working")
    unread_cnt = len(inbox_rows)
    badge_text = f"{alerts_cnt} ALERT" if alerts_cnt else "LIVE"
    badge_tone = "danger" if alerts_cnt else "success"

    tab1_body: list[dict[str, Any]] = [
        {
            "type": "row",
            "children": [
                {
                    "type": "kpi",
                    "label": "Panes",
                    "value": len(pane_rows),
                    "delta": "live total",
                    "tone": "info",
                },
                {
                    "type": "kpi",
                    "label": "Alerts",
                    "value": alerts_cnt,
                    "delta": "blocked/err" if alerts_cnt else "all clear",
                    "tone": "danger" if alerts_cnt else "success",
                },
                {
                    "type": "kpi",
                    "label": "Working",
                    "value": working_cnt,
                    "delta": "active",
                    "tone": "accent" if working_cnt else "neutral",
                },
                {
                    "type": "kpi",
                    "label": "Unread",
                    "value": unread_cnt,
                    "delta": "chief inbox",
                    "tone": "warning" if unread_cnt else "neutral",
                },
            ],
        },
        {
            "type": "row",
            "children": [
                {
                    "type": "column",
                    "flex": 3,
                    "children": [
                        {
                            "type": "table",
                            "id": "panes",
                            "title": f"Live Panes ({len(pane_rows)})",
                            "columns": [
                                {"key": "window", "label": "Pane"},
                                {"key": "state", "label": "State", "width": 7},
                                {"key": "app", "label": "App", "width": 9},
                                {"key": "session", "label": "Session", "width": 14, "hide_narrow": True},
                            ],
                            "rows": pane_rows,
                            "max_rows": 14,
                        },
                    ],
                },
                {
                    "type": "column",
                    "flex": 2,
                    "children": [
                        {
                            "type": "card",
                            "title": "Selected Pane",
                            "tone": "info",
                            "children": [
                                {
                                    "type": "text",
                                    "content": "{{selected.panes.host}} {{selected.panes.session}}/{{selected.panes.window}} [{{selected.panes.state}}]"
                                    if pane_rows
                                    else "No live panes found",
                                    "bold": True,
                                },
                                {
                                    "type": "text",
                                    "content": "Block: {{selected.panes.block_id}}" if pane_rows else (warning or "Waiting for panes"),
                                    "dim": True,
                                },
                                {"type": "text", "content": "{{selected.panes.msg}}" if pane_rows else ""},
                            ],
                        },
                    ],
                },
            ],
        },
        {
            "type": "row",
            "children": [
                *(
                    [
                        {
                            "type": "button",
                            "label": "Peek Selected -> Chief",
                            "tone": "accent",
                            "action": {
                                "type": "rex_bus",
                                "to": "chief",
                                "state": "info",
                                "task_id": "{{selected.panes.window}}",
                                "summary": "Peek pane {{selected.panes.window}} ({{selected.panes.block_id}})",
                                "body": (
                                    "Host: {{selected.panes.host}}\n"
                                    "Session: {{selected.panes.session}}\n"
                                    "State: {{selected.panes.state}}\n"
                                    "App: {{selected.panes.app}}\n"
                                    "Msg: {{selected.panes.msg}}"
                                ),
                            },
                        }
                    ]
                    if pane_rows
                    else []
                ),
                {"type": "button", "label": "Refresh", "tone": "neutral", "action": {"type": "reload"}},
            ],
        },
    ]

    tab2_body: list[dict[str, Any]] = [
        {
            "type": "table",
            "id": "inbox",
            "title": f"Chief Unread ({unread_cnt})",
            "columns": [
                {"key": "from_agent", "label": "From", "width": 10},
                {"key": "state", "label": "St", "width": 6},
                {"key": "summary", "label": "Summary"},
            ],
            "rows": inbox_rows,
            "max_rows": 14,
        },
        {
            "type": "card",
            "title": "Selected Message",
            "tone": "warning" if unread_cnt else "neutral",
            "children": [
                {
                    "type": "text",
                    "content": "#{{selected.inbox.id}} from {{selected.inbox.from_agent}} [{{selected.inbox.state}}]"
                    if inbox_rows
                    else "Inbox clear",
                    "bold": True,
                },
                {"type": "text", "content": "{{selected.inbox.ts}}" if inbox_rows else "", "dim": True},
                {"type": "text", "content": "{{selected.inbox.summary}}" if inbox_rows else "0 unread messages for chief."},
            ],
        },
        *(
            [
                {
                    "type": "row",
                    "children": [
                        {
                            "type": "button",
                            "label": "Read Bus -> Chief",
                            "tone": "info",
                            "action": {
                                "type": "rex_bus",
                                "to": "chief",
                                "state": "info",
                                "summary": "Inspect bus #{{selected.inbox.id}} ({{selected.inbox.from_agent}})",
                                "body": "Summary: {{selected.inbox.summary}}\nNeeds decision: {{selected.inbox.needs_decision}}",
                            },
                        }
                    ],
                }
            ]
            if inbox_rows
            else []
        ),
    ]

    return apply_theme(
        {
            "title": "Rex Fleet Watchtower",
            "subtitle": f"{len(pane_rows)} panes · {alerts_cnt} alerts · {unread_cnt} unread",
            "badge": {"text": badge_text, "tone": badge_tone},
            "tabs": [
                {"id": "panes", "label": "Panes", "badge": str(len(pane_rows)), "body": tab1_body},
                {"id": "inbox", "label": "Inbox", "badge": str(unread_cnt), "body": tab2_body},
            ],
        },
        theme,
    )


def build_decide_spec(raw_input: Any) -> dict[str, Any]:
    """Build a decision matrix spec with option cards, interactive inputs/toggles, and safe calc KPIs."""
    if not isinstance(raw_input, dict):
        raise ValueError("decide input must be a JSON object.")

    raw_options = raw_input.get("options") or []
    if not isinstance(raw_options, list) or len(raw_options) == 0:
        raise ValueError("decide input requires a non-empty 'options' array.")

    to_agent = str(raw_input.get("to") or "chief").strip() or "chief"
    initial_form: dict[str, Any] = {}
    if isinstance(raw_input.get("initial_form"), dict):
        for k, v in raw_input["initial_form"].items():
            if isinstance(v, (str, int, float, bool)):
                initial_form[_safe_calc_ident(str(k))] = v

    option_rows: list[dict[str, Any]] = []
    select_options: list[dict[str, str]] = []
    option_cards: list[dict[str, Any]] = []

    for idx, opt in enumerate(raw_options):
        if isinstance(opt, str):
            opt_obj: dict[str, Any] = {"id": f"opt-{idx + 1}", "label": opt}
        elif isinstance(opt, dict):
            opt_obj = opt
        else:
            raise ValueError(f"decide options[{idx}] must be an object or string.")

        opt_id = _safe_id(str(opt_obj.get("id") or f"opt-{idx + 1}"), f"opt-{idx + 1}")
        label = str(opt_obj.get("label") or opt_obj.get("title") or opt_obj.get("name") or opt_id)
        summary = str(opt_obj.get("summary") or opt_obj.get("description") or "")
        pros = str(opt_obj.get("pros") or "")
        cons = str(opt_obj.get("cons") or "")
        risk = str(opt_obj.get("risk") or "med")
        score = opt_obj.get("score")
        cost = opt_obj.get("cost")
        recommended = bool(opt_obj.get("recommended"))

        row: dict[str, Any] = {
            "id": opt_id,
            "label": label,
            "risk": risk,
            "summary": summary or pros or label,
            "score": float(score) if isinstance(score, (int, float)) else (len(raw_options) - idx) * 10,
            "cost": float(cost) if isinstance(cost, (int, float)) else 0,
        }
        option_rows.append(row)
        select_options.append({"label": label, "value": opt_id})

        card_children: list[dict[str, Any]] = []
        meta_parts: list[str] = []
        if score is not None:
            meta_parts.append(f"Score: {score}")
        if cost is not None:
            meta_parts.append(f"Cost: {cost}")
        if risk:
            meta_parts.append(f"Risk: {risk}")
        if meta_parts:
            card_children.append({"type": "text", "content": " · ".join(meta_parts), "tone": "accent" if recommended else "info"})
        if summary:
            card_children.append({"type": "text", "content": summary})
        if pros:
            card_children.append({"type": "text", "content": f"+ {pros}", "tone": "success"})
        if cons:
            card_children.append({"type": "text", "content": f"- {cons}", "tone": "warning"})
        if not card_children:
            card_children.append({"type": "text", "content": label})

        option_cards.append(
            {
                "type": "card",
                "title": f"{'★ ' if recommended else ''}{label}",
                "tone": "success" if recommended else "neutral",
                "children": card_children,
            }
        )

    default_choice = str(raw_input.get("default_option") or select_options[0]["value"])
    initial_form.setdefault("chosen_option", default_choice)

    input_nodes: list[dict[str, Any]] = [
        {"type": "select", "name": "chosen_option", "label": "Select Option", "options": select_options}
    ]
    form_summary_fields: list[str] = ["chosen={{form.chosen_option}}"]

    raw_inputs = raw_input.get("inputs")
    if isinstance(raw_inputs, list) and len(raw_inputs) > 0:
        for idx, inp in enumerate(raw_inputs):
            if not isinstance(inp, dict):
                raise ValueError(f"decide inputs[{idx}] must be an object.")
            fname = _safe_calc_ident(str(inp.get("name") or f"param_{idx + 1}"))
            flabel = str(inp.get("label") or fname)
            ftype = str(inp.get("type") or "input")
            if ftype == "toggle":
                dval = bool(inp.get("default_value", inp.get("value", False)))
                initial_form.setdefault(fname, dval)
                input_nodes.append({"type": "toggle", "name": fname, "label": flabel, "default_value": dval})
            elif ftype == "select":
                opts = inp.get("options") or ["yes", "no"]
                if opts:
                    first_val = opts[0]["value"] if isinstance(opts[0], dict) else str(opts[0])
                    initial_form.setdefault(fname, first_val)
                input_nodes.append({"type": "select", "name": fname, "label": flabel, "options": opts})
            else:
                val = inp.get("value", "")
                initial_form.setdefault(fname, val)
                node: dict[str, Any] = {"type": "input", "name": fname, "label": flabel}
                if inp.get("placeholder") is not None:
                    node["placeholder"] = str(inp["placeholder"])
                input_nodes.append(node)
            form_summary_fields.append(f"{fname}={{{{form.{fname}}}}}")
    else:
        initial_form.setdefault("buffer_pct", 15)
        initial_form.setdefault("confirm_ready", True)
        initial_form.setdefault("rationale", "")
        input_nodes.extend(
            [
                {"type": "input", "name": "buffer_pct", "label": "Contingency %", "placeholder": "15"},
                {"type": "toggle", "name": "confirm_ready", "label": "Ready to execute", "default_value": True},
                {"type": "input", "name": "rationale", "label": "Rationale", "placeholder": "Why this option..."},
            ]
        )
        form_summary_fields.extend(["buffer_pct={{form.buffer_pct}}", "ready={{form.confirm_ready}}", "rationale={{form.rationale}}"])

    kpi_nodes: list[dict[str, Any]] = []
    raw_kpis = raw_input.get("kpis")
    if isinstance(raw_kpis, list) and len(raw_kpis) > 0:
        for k in raw_kpis:
            if isinstance(k, dict):
                kpi_nodes.append(k)
    else:
        has_cost = any(r["cost"] > 0 for r in option_rows)
        kpi_nodes.append(
            {
                "type": "kpi",
                "label": "Score",
                "calc": "round(selected.options.score * (form.confirm_ready ? 1 : 0.5), 1)",
                "format": "number",
                "tone": "accent",
            }
        )
        if has_cost:
            kpi_nodes.append(
                {
                    "type": "kpi",
                    "label": "Est Cost",
                    "calc": "fmt_usd(selected.options.cost * (1 + (form.buffer_pct / 100)))",
                    "tone": "info",
                }
            )
        else:
            kpi_nodes.append(
                {
                    "type": "kpi",
                    "label": "Choice",
                    "calc": "form.chosen_option",
                    "tone": "info",
                }
            )

    cards_row = (
        {"type": "row", "children": option_cards}
        if len(option_cards) <= 3
        else {"type": "column", "children": option_cards}
    )

    body_tab1: list[dict[str, Any]] = [
        *(
            [{"type": "card", "title": "Question", "tone": "info", "children": [{"type": "text", "content": str(raw_input["question"])}]}]
            if raw_input.get("question")
            else []
        ),
        {"type": "row", "children": kpi_nodes},
        cards_row,
        {
            "type": "row",
            "children": [
                {
                    "type": "column",
                    "flex": 3,
                    "children": [
                        {
                            "type": "table",
                            "id": "options",
                            "title": f"Options ({len(option_rows)})",
                            "columns": [
                                {"key": "label", "label": "Option"},
                                {"key": "score", "label": "Score", "width": 6, "align": "right"},
                                {"key": "risk", "label": "Risk", "width": 6},
                                {"key": "summary", "label": "Summary", "hide_narrow": True},
                            ],
                            "rows": option_rows,
                            "max_rows": 8,
                        },
                    ],
                },
                {
                    "type": "column",
                    "flex": 2,
                    "children": [
                        {"type": "card", "title": "Parameters", "tone": "accent", "gap": 1, "children": input_nodes},
                    ],
                },
            ],
        },
        {
            "type": "row",
            "children": [
                {
                    "type": "button",
                    "label": "Lock Decision -> Chief",
                    "tone": "success",
                    "action": {
                        "type": "rex_bus",
                        "to": to_agent,
                        "state": "done",
                        "summary": "DECISION {{form.chosen_option}} (row={{selected.options.label}})",
                        "body": (
                            "Decision locked via rex-canvas decide\n"
                            "Row: {{selected.options.id}} ({{selected.options.label}})\n"
                            + "\n".join(form_summary_fields)
                        ),
                    },
                }
            ],
        },
    ]

    return apply_theme(
        {
            "title": str(raw_input.get("title") or "Decision Matrix"),
            "subtitle": str(raw_input.get("subtitle") or f"{len(option_rows)} options"),
            "badge": {"text": "DECIDE", "tone": "accent"},
            "initial_form": initial_form,
            "body": body_tab1,
        },
        raw_input.get("theme"),
    )


def build_audit_spec(raw_input: Any) -> dict[str, Any]:
    """Build a security/fuzz findings triage panel sorted by severity with file:line and proof viewer."""
    if isinstance(raw_input, list):
        cfg: dict[str, Any] = {"findings": raw_input}
    elif isinstance(raw_input, dict):
        cfg = raw_input
    else:
        raise ValueError("audit input must be a JSON object or array of findings.")

    raw_findings = cfg.get("findings") or cfg.get("items") or cfg.get("vulnerabilities") or cfg.get("results") or []
    if not isinstance(raw_findings, list) or len(raw_findings) == 0:
        raise ValueError("audit input requires a non-empty 'findings' array.")

    to_agent = str(cfg.get("to") or "chief").strip() or "chief"
    normalized: list[dict[str, Any]] = []
    for idx, f in enumerate(raw_findings):
        if not isinstance(f, dict):
            raise ValueError(f"audit finding[{idx}] must be an object.")
        sev_raw = str(f.get("severity") or f.get("sev") or "medium").strip().lower()
        rank = SEVERITY_ORDER.get(sev_raw, 5)
        sev_short = SEVERITY_SHORT.get(sev_raw, sev_raw.upper()[:4] or "MED")
        file_path = str(f.get("file") or f.get("path") or "").strip()
        line_no = f.get("line")
        loc = str(f.get("location") or "").strip()
        if not loc:
            if file_path and line_no is not None:
                loc = f"{file_path}:{line_no}"
            else:
                loc = file_path or "-"
        fid = _safe_id(str(f.get("id") or f"F-{idx + 1}"), f"F-{idx + 1}")
        title = str(f.get("title") or f.get("name") or f.get("rule") or fid)
        cwe = str(f.get("cwe") or "-")
        summary = str(f.get("summary") or f.get("description") or title)
        proof = str(f.get("proof") or f.get("poc") or f.get("evidence") or "_No proof trace attached._")
        remediation = str(f.get("remediation") or f.get("fix") or "Verify trust boundary and add regression test.")

        normalized.append(
            {
                "_rank": rank,
                "id": fid,
                "sev": sev_short,
                "severity": sev_raw,
                "title": title,
                "loc": loc,
                "file": file_path,
                "line": str(line_no or ""),
                "cwe": cwe,
                "summary": summary,
                "proof": proof,
                "remediation": remediation,
            }
        )

    normalized.sort(key=lambda r: (r["_rank"], r["id"]))
    rows = [{k: v for k, v in item.items() if k != "_rank"} for item in normalized]

    crit_high = sum(1 for r in normalized if r["_rank"] <= 1)
    top_sev = rows[0]["sev"] if rows else "NONE"
    top_tone = "danger" if normalized and normalized[0]["_rank"] <= 1 else "warning" if rows else "neutral"

    target_label = str(cfg.get("target") or cfg.get("repo") or "")
    tab1_body: list[dict[str, Any]] = [
        {
            "type": "row",
            "children": [
                {
                    "type": "kpi",
                    "label": "Findings",
                    "value": len(rows),
                    "delta": f"{crit_high} crit/high",
                    "tone": "danger" if crit_high else "info",
                },
                {
                    "type": "kpi",
                    "label": "Top Sev",
                    "value": top_sev,
                    "delta": rows[0]["id"] if rows else "-",
                    "tone": top_tone,
                },
                {
                    "type": "kpi",
                    "label": "Primary Loc",
                    "value": _clip(rows[0]["loc"], 20) if rows else "-",
                    "delta": rows[0]["cwe"] if rows else "-",
                    "tone": "info",
                },
                {
                    "type": "kpi",
                    "label": "Target",
                    "value": _clip(target_label or "audit", 18),
                    "delta": "private triage",
                    "tone": "neutral",
                },
            ],
        },
        {
            "type": "row",
            "children": [
                {
                    "type": "column",
                    "flex": 3,
                    "children": [
                        {
                            "type": "table",
                            "id": "findings",
                            "title": f"Findings ({len(rows)})",
                            "columns": [
                                {"key": "sev", "label": "Sev", "width": 5},
                                {"key": "id", "label": "ID", "width": 7, "hide_narrow": True},
                                {"key": "title", "label": "Finding"},
                                {"key": "loc", "label": "Location"},
                                {"key": "cwe", "label": "CWE", "width": 8, "hide_narrow": True},
                            ],
                            "rows": rows,
                            "max_rows": 12,
                        },
                    ],
                },
                {
                    "type": "column",
                    "flex": 2,
                    "children": [
                        {
                            "type": "card",
                            "title": "Selected Finding",
                            "tone": top_tone,
                            "children": [
                                {"type": "text", "content": "[{{selected.findings.sev}}] {{selected.findings.id}}: {{selected.findings.title}}", "bold": True},
                                {"type": "text", "content": "Loc: {{selected.findings.loc}} · {{selected.findings.cwe}}", "tone": "info"},
                                {"type": "text", "content": "{{selected.findings.summary}}"},
                            ],
                        },
                    ],
                },
            ],
        },
        {
            "type": "input",
            "name": "triage_note",
            "label": "Triage Note",
            "placeholder": "Advisory / fix / FP note...",
        },
        {
            "type": "row",
            "children": [
                {
                    "type": "button",
                    "label": "Submit Private -> Chief",
                    "tone": "danger",
                    "action": {
                        "type": "rex_bus",
                        "to": to_agent,
                        "state": "blocked",
                        "task_id": "{{selected.findings.id}}",
                        "needs_decision": "Approve private security disclosure for {{selected.findings.id}}",
                        "summary": "PRIVATE DISCLOSURE {{selected.findings.id}} [{{selected.findings.sev}}]: {{selected.findings.title}}",
                        "body": (
                            "Finding: {{selected.findings.id}} [{{selected.findings.severity}}]\n"
                            "Location: {{selected.findings.loc}} ({{selected.findings.cwe}})\n"
                            "Summary: {{selected.findings.summary}}\n"
                            "Note: {{form.triage_note}}"
                        ),
                    },
                },
                {
                    "type": "button",
                    "label": "Fix Locally -> Chief",
                    "tone": "accent",
                    "action": {
                        "type": "rex_bus",
                        "to": to_agent,
                        "state": "working",
                        "task_id": "{{selected.findings.id}}",
                        "summary": "FIX LOCALLY {{selected.findings.id}} ({{selected.findings.loc}})",
                        "body": (
                            "Location: {{selected.findings.loc}}\n"
                            "Finding: {{selected.findings.title}}\n"
                            "Remediation: {{selected.findings.remediation}}\n"
                            "Note: {{form.triage_note}}"
                        ),
                    },
                },
                {
                    "type": "button",
                    "label": "Mark FP -> Chief",
                    "tone": "neutral",
                    "action": {
                        "type": "rex_bus",
                        "to": to_agent,
                        "state": "info",
                        "task_id": "{{selected.findings.id}}",
                        "summary": "MARK FP {{selected.findings.id}}: {{selected.findings.title}}",
                        "body": (
                            "Marked false positive.\n"
                            "Location: {{selected.findings.loc}}\n"
                            "Note: {{form.triage_note}}"
                        ),
                    },
                },
            ],
        },
    ]

    tab2_body: list[dict[str, Any]] = [
        {
            "type": "card",
            "title": "{{selected.findings.id}} · {{selected.findings.loc}}",
            "tone": top_tone,
            "gap": 1,
            "children": [
                {"type": "text", "content": "[{{selected.findings.sev}}] {{selected.findings.title}}", "bold": True},
                {"type": "text", "content": "CWE: {{selected.findings.cwe}}", "tone": "info"},
                {"type": "markdown", "content": "{{selected.findings.proof}}"},
            ],
        },
        {
            "type": "card",
            "title": "Remediation",
            "tone": "success",
            "children": [{"type": "text", "content": "{{selected.findings.remediation}}"}],
        },
    ]

    return apply_theme(
        {
            "title": str(cfg.get("title") or (f"Audit · {target_label}" if target_label else "Security Audit Triage")),
            "subtitle": str(cfg.get("subtitle") or f"{len(rows)} findings · {crit_high} crit/high"),
            "badge": {"text": "AUDIT", "tone": top_tone},
            "initial_form": {"triage_note": str(cfg.get("note") or "")},
            "tabs": [
                {"id": "triage", "label": "Triage", "badge": str(len(rows)), "body": tab1_body},
                {"id": "proof", "label": "Proof", "body": tab2_body},
            ],
        },
        cfg.get("theme"),
    )


def load_json_input_arg(input_arg: str | None, stdin_isatty: bool, stdin_read: Any) -> Any:
    """Read and parse JSON input from file path or '-' stdin."""
    if input_arg is None or input_arg == "-":
        if stdin_isatty:
            raise ValueError("Provide --input <FILE> or pipe JSON via stdin ('--input -').")
        raw = stdin_read()
    else:
        path = Path(input_arg).expanduser()
        if not path.is_file():
            raise FileNotFoundError(f"Input JSON file not found: {path}")
        raw = path.read_text(encoding="utf-8")
    try:
        return json.loads(raw)
    except json.JSONDecodeError as exc:
        raise ValueError(f"Invalid JSON input: {exc}") from exc
