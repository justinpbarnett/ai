from __future__ import annotations

import re
import shutil
import sys
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import rex_canvas_views as views
from rex_canvas_views import (
    GH_REF_RE, GH_URL_RE, GH_REMOTE_HTTPS_RE, GH_REMOTE_SSH_RE, _field,
    MAX_FILE_DIFF_CHARS, MAX_PR_FILES, MAX_TOTAL_DIFF_CHARS, Node,
    _bus_button, _button, _card, _clean_multi, _clean_single, _clip, _column, _kpi,
    _neutralize_templates, _row, _safe_id, _sanitize_http_url, _tab, _table, _text, _width,
    apply_theme, parse_strict_json, read_bounded_text, validate_gh_repo, validate_git_base,
)

_bound_views: Any = None


def _views() -> Any:
    return _bound_views or sys.modules.get("rex_canvas_views") or views

_HUNK_HEADER_RE = re.compile(r"^@@\s+-(\d+)(?:,(\d+))?\s+\+(\d+)(?:,(\d+))?\s+@@(.*)$")


def _extract_diff_path(line: str, prefix: str) -> str:
    rest = _clean_single(line[len(prefix) :], 1024).strip().split("\t")[0].strip()
    if not rest or rest == "/dev/null":
        return ""
    if rest.startswith(("a/", "b/")):
        return rest[2:]
    return rest


@dataclass
class _Patch:
    lines: list[str] = field(default_factory=list)
    git_path: str = ""
    old_path: str = ""
    new_path: str = ""
    added: int = 0
    removed: int = 0
    old_remaining: int = 0
    new_remaining: int = 0
    saw_content: bool = False

    @property
    def in_hunk(self) -> bool:
        return self.old_remaining > 0 or self.new_remaining > 0

    def append(self, line: str) -> None:
        self.lines.append(line)
        if line.startswith("diff --git "):
            parts = line[len("diff --git "):].split()
            path = parts[1] if len(parts) >= 2 else next(iter(parts), "")
            self.git_path = _clean_single(path[2:] if path.startswith(("a/", "b/")) else path, 1024)
            return
        if not self.in_hunk and line.startswith("--- "):
            self.old_path = _extract_diff_path(line, "--- ")
        elif not self.in_hunk and line.startswith("+++ "):
            self.new_path = _extract_diff_path(line, "+++ ")
        elif match := _HUNK_HEADER_RE.match(line):
            self.old_remaining = int(match.group(2) or 1)
            self.new_remaining = int(match.group(4) or 1)
            self.saw_content = True
        elif not line.startswith("\\ No newline at end of file"):
            self._count_line(line)

    def _count_line(self, line: str) -> None:
        # Within a hunk, SQL comments can look just like file headers.
        if not self.in_hunk and line.startswith(("@@", "+", "-")):
            self.saw_content = True
        if line.startswith("+"):
            self.added += 1
        else:
            self.old_remaining = max(0, self.old_remaining - 1)
        if line.startswith("-"):
            self.removed += 1
        else:
            self.new_remaining = max(0, self.new_remaining - 1)

    def render(self, index: int, remaining: int) -> Node:
        chunk = "\n".join(self.lines).rstrip() + "\n"
        if len(chunk) > MAX_FILE_DIFF_CHARS:
            chunk = chunk[:MAX_FILE_DIFF_CHARS].rstrip() + "\n… (file diff truncated)\n"
        if len(chunk) > remaining:
            if remaining < 120:
                chunk = "--- a/truncated\n+++ b/truncated\n(total diff budget reached)\n"
            else:
                chunk = chunk[:remaining].rstrip() + "\n… (total diff truncated)\n"
        status = "MOD"
        if any(line.startswith(("new file mode", "--- /dev/null")) for line in self.lines):
            status = "ADD"
        elif any(line.startswith(("deleted file mode", "+++ /dev/null")) for line in self.lines):
            status = "DEL"
        path = self.new_path or self.old_path or self.git_path or f"file-{index}.diff"
        return {"path": _clean_single(path, 1024), "diff": chunk, "added": self.added,
                "removed": self.removed, "status": status}


def parse_unified_diff_files(diff_text: str) -> list[Node]:
    normalized = _clean_multi(diff_text or "", max_len=MAX_TOTAL_DIFF_CHARS * 2)
    if not normalized.strip():
        return []
    files = []
    patch = _Patch()
    remaining = MAX_TOTAL_DIFF_CHARS
    for line in normalized.split("\n"):
        header = line.startswith("--- ") and not patch.in_hunk and patch.saw_content
        if patch.lines and (line.startswith("diff --git ") or header):
            entry = patch.render(len(files) + 1, remaining)
            files.append(entry)
            if len(files) == MAX_PR_FILES:
                return files
            remaining -= len(entry["diff"])
            patch = _Patch()
        patch.append(line)
    files.append(patch.render(len(files) + 1, remaining))
    return files


def _summarize_markdown_excerpt(body: str, *, max_chars: int = 1150) -> str:
    clean = _clean_multi(body or "", max_len=max_chars * 4).strip()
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


def _check_verdict(conclusion: str, status: str) -> tuple[str, str]:
    if conclusion in {"SUCCESS", "NEUTRAL", "SKIPPED"} or (not conclusion and status == "SUCCESS"):
        return "pass", conclusion or status
    if conclusion in {"FAILURE", "TIMED_OUT", "CANCELLED", "ACTION_REQUIRED", "STARTUP_FAILURE"} or status in {"FAILURE", "ERROR"}:
        return "fail", conclusion or status
    return "pending", status or conclusion or "PENDING"


def _normalize_gh_checks(rollup: list[dict[str, Any]]) -> list[dict[str, str]]:
    checks: list[dict[str, str]] = []
    for item in rollup:
        if not isinstance(item, dict):
            continue
        name = _clean_single(item.get("name") or item.get("context") or "check", 128).strip() or "check"
        conclusion = _clean_single(item.get("conclusion") or "", 40).upper()
        status = _clean_single(item.get("status") or item.get("state") or "", 40).upper()
        verdict, label = _check_verdict(conclusion, status)
        checks.append({"name": name, "verdict": verdict, "label": label})
    return checks


def _merge_files(meta: Node, diff_files: list[Node]) -> list[Node]:
    diff_by_path = {f["path"]: f for f in diff_files}

    merged_files: list[dict[str, Any]] = []
    seen_paths: set[str] = set()
    for f in (meta.get("files") or [])[:MAX_PR_FILES]:
        if not isinstance(f, dict):
            continue
        fpath = _clean_single(f.get("path") or "", 1024).strip()
        if not fpath:
            continue
        seen_paths.add(fpath)
        patch = diff_by_path.get(fpath, {})
        added = f.get("additions")
        removed = f.get("deletions")
        status = _clean_single(f.get("changeType") or patch.get("status", "MOD"), 16).upper()[:3]
        merged_files.append({
            "path": fpath, "status": status or "MOD",
            "added": max(0, int(added if added is not None else patch.get("added", 0))),
            "removed": max(0, int(removed if removed is not None else patch.get("removed", 0))),
            "diff": patch.get("diff", f"--- a/{fpath}\n+++ b/{fpath}\n(binary or empty patch)\n"),
        })
    merged_files.extend(df for df in diff_files if df["path"] not in seen_paths)
    return merged_files[:MAX_PR_FILES]


def _github_metadata(gh: str, safe_repo: str, number: int) -> Node:
    fields = (
        "number,title,body,url,headRefName,baseRefName,state,isDraft,"
        "author,additions,deletions,changedFiles,files,statusCheckRollup,mergeable,reviewDecision"
    )
    rc, view_out, view_err = _views()._run_cmd(
        [gh, "pr", "view", str(number), f"--repo={safe_repo}", "--json", fields],
        timeout=25,
    )
    if rc != 0:
        raise RuntimeError(
            f"gh pr view failed for {safe_repo}#{number}: {_clean_single(view_err or view_out, 512).strip()}"
        )
    try:
        meta = parse_strict_json(view_out)
    except ValueError as exc:
        raise RuntimeError(f"Invalid JSON from gh pr view for {safe_repo}#{number}: {exc}") from exc
    if not isinstance(meta, dict):
        raise RuntimeError(f"Unexpected payload from gh pr view for {safe_repo}#{number}")
    return meta


def load_pr_from_github(repo: str, number: int) -> dict[str, Any]:
    safe_repo = validate_gh_repo(repo)
    if not isinstance(number, int) or isinstance(number, bool) or number <= 0:
        raise ValueError(f"Invalid GitHub PR number '{number}'")
    gh = shutil.which("gh") or "gh"
    meta = _github_metadata(gh, safe_repo, number)
    rc_d, diff_out, diff_err = _views()._run_cmd([gh, "pr", "diff", str(number), f"--repo={safe_repo}"], timeout=25)
    if rc_d != 0:
        raise RuntimeError(
            f"gh pr diff failed for {safe_repo}#{number}: {_clean_single(diff_err or diff_out, 512).strip()}"
        )

    merged_files = _merge_files(meta, parse_unified_diff_files(diff_out))
    return _github_review(safe_repo, number, meta, merged_files)


def _github_review(safe_repo: str, number: int, meta: Node, merged_files: list[Node]) -> Node:
    author_obj = meta.get("author") if isinstance(meta.get("author"), dict) else {}
    author = _field(author_obj.get("login") or author_obj.get("name"), "unknown", 64)
    state = "DRAFT" if meta.get("isDraft") else (_clean_single(meta.get("state") or "OPEN", 24).upper() or "OPEN")
    head_ref = _field(meta.get("headRefName"), "head", 128)
    base_ref = _field(meta.get("baseRefName"), "main", 128)

    return {
        "ref": f"{safe_repo}#{number}",
        "task_id": _safe_id(f"{safe_repo.replace('/', '-')}-pr-{number}"),
        "title": _field(meta.get("title"), f"PR #{number}", 512),
        "header_title": f"PR #{number} · {safe_repo}",
        "subtitle": f"{head_ref} -> {base_ref} · @{author}",
        "state": state,
        "url": _sanitize_http_url(meta.get("url")) or f"https://github.com/{safe_repo}/pull/{number}",
        "body": _clean_multi(meta.get("body") or "", 65536),
        "checks": _normalize_gh_checks(list(meta.get("statusCheckRollup") or [])),
        **_file_stats(merged_files, meta),
    }


def _file_stats(files: list[Node], meta: Node | None = None) -> Node:
    meta = meta or {}
    return {
        "files": files,
        "additions": max(0, int(meta.get("additions") or sum(f["added"] for f in files))),
        "deletions": max(0, int(meta.get("deletions") or sum(f["removed"] for f in files))),
    }


def _git(root: Path, *args: str) -> str:
    rc, out, _ = _views()._run_cmd(["git", "-C", str(root), *args], timeout=20)
    return out if rc == 0 else ""


def _detect_git_base_branch(repo_dir: Path, explicit_base: str | None) -> str:
    if explicit_base is not None:
        return validate_git_base(explicit_base)
    rc, sym_out, _ = _views()._run_cmd(["git", "-C", str(repo_dir), "symbolic-ref", "refs/remotes/origin/HEAD"])
    if rc == 0 and sym_out.strip():
        cand = sym_out.strip().removeprefix("refs/remotes/")
        if not cand.startswith("-") and _views()._run_cmd(["git", "-C", str(repo_dir), "rev-parse", "--verify", "--", cand])[0] == 0:
            return cand
    for cand in ("origin/main", "main", "origin/master", "master"):
        if _views()._run_cmd(["git", "-C", str(repo_dir), "rev-parse", "--verify", "--", cand])[0] == 0:
            return cand
    return "HEAD~1"


def _github_url_from_remote(remote_url: str) -> str | None:
    clean = (remote_url or "").strip()
    match = GH_REMOTE_SSH_RE.match(clean) or GH_REMOTE_HTTPS_RE.match(clean)
    return _sanitize_http_url(f"https://github.com/{match.group('repo')}") if match else None


def _local_diff(root: Path, branch: str, base: str) -> tuple[str, str, list[str]]:
    if branch != base.split("/")[-1] and _views()._run_cmd(["git", "-C", str(root), "rev-parse", "--verify", "--", base])[0] == 0:
        diff = _git(root, "diff", f"{base}...HEAD", "--")
        if diff.strip():
            log = _git(root, "log", "--oneline", f"{base}..HEAD", "--")
            lines = [_clean_single(line, 256) for line in log.strip().splitlines()]
            return diff, _clean_single(_git(root, "log", "-1", "--pretty=%s"), 512).strip(), lines
    diff = _git(root, "diff", "HEAD", "--")
    if diff.strip():
        return diff, f"Uncommitted changes on {branch}", []
    diff = _git(root, "show", "--format=", "HEAD", "--")
    subject = _git(root, "log", "-1", "--pretty=%s") if diff.strip() else ""
    return diff, _clean_single(subject, 512).strip(), []


def load_pr_from_local_git(repo_dir: Path, *, base: str | None = None) -> dict[str, Any]:
    resolved = repo_dir.expanduser().resolve()
    if not resolved.is_dir():
        raise FileNotFoundError(f"Repository directory not found: {resolved}")
    rc_top, top_out, top_err = _views()._run_cmd(["git", "-C", str(resolved), "rev-parse", "--show-toplevel"])
    if rc_top != 0:
        raise ValueError(f"Not a git repository: {resolved} ({_clean_single(top_err, 256).strip()})")
    root = Path(top_out.strip())

    rc_br, br_out, _ = _views()._run_cmd(["git", "-C", str(root), "rev-parse", "--abbrev-ref", "HEAD"])
    branch = _clean_single(br_out.strip(), 128) if rc_br == 0 and br_out.strip() else "HEAD"
    base_ref = _detect_git_base_branch(root, base)
    diff_text, commit_subject, summary_lines = _local_diff(root, branch, base_ref)
    diff_files = parse_unified_diff_files(diff_text)
    remote_url = _github_url_from_remote(_git(root, "remote", "get-url", "origin"))
    repo_name = _clean_single(root.name, 128)
    body_text = "\n".join(f"- {ln}" for ln in summary_lines[:10]) if summary_lines else f"Local git diff in `{repo_name}` (`{branch}`)."

    return {
        "ref": f"{repo_name}:{branch}",
        "task_id": _safe_id(f"{repo_name}-{branch}"),
        "title": commit_subject or f"Local changes on {branch}",
        "header_title": f"{repo_name} ({branch})",
        "subtitle": f"{branch} vs {_clean_single(base_ref, 128)}",
        "state": "LOCAL",
        "url": remote_url,
        "body": body_text,
        "checks": [],
        **_file_stats(diff_files),
    }


def _receipt_check(name: str, ok: bool, passed: str, failed: str) -> Node:
    return {"name": name, "verdict": "pass" if ok else "fail", "label": passed if ok else failed}


def _contrib_checks(receipt: Node) -> list[Node]:
    if not receipt:
        return []
    checks = [_receipt_check("contrib_receipt", bool(receipt.get("verified")), "VERIFIED", "FAILED")]
    results = receipt.get("checks")
    if not isinstance(results, dict):
        return checks
    ci_list = results.get("ci_checks")
    if isinstance(ci_list, list):
        for ci in ci_list[:20]:
            if not isinstance(ci, dict):
                continue
            code = ci.get("exit_code")
            failure = "UNKNOWN (exit code lost)" if code is None else f"EXIT {_clean_single(code, 12)}"
            checks.append(_receipt_check(_clip(str(ci.get("cmd") or "ci"), 34), bool(ci.get("ok")), "PASS", failure))
    if isinstance(lint := results.get("ste_lint"), dict):
        checks.append(_receipt_check("ste-lint", bool(lint.get("passed")), "PASS", "FAIL"))
    if "opsec_hits" in results:
        checks.append(_receipt_check("OPSEC scan", not results["opsec_hits"], "CLEAN", "LEAK"))
    return checks


def _read_receipt(receipt_path: Path) -> Node:
    receipt: dict[str, Any] = {}
    if receipt_path.is_file():
        raw_receipt = read_bounded_text(receipt_path)
        try:
            parsed_receipt = parse_strict_json(raw_receipt)
        except ValueError as exc:
            raise ValueError(f"Invalid contrib_receipt.json: {exc}") from exc
        if not isinstance(parsed_receipt, dict):
            raise ValueError("contrib_receipt.json must be a JSON object")
        receipt = parsed_receipt
    return receipt


def _contrib_diff_path(wd: Path) -> Path:
    diff_path = wd / "fix.diff"
    if not diff_path.is_file():
        candidates = sorted(wd.glob("*.diff")) + sorted(wd.glob("*.patch"))
        if candidates:
            diff_path = candidates[0]
    return diff_path


def load_pr_from_contrib(workdir: Path) -> dict[str, Any]:
    wd = workdir.expanduser().resolve()
    if not wd.is_dir():
        raise FileNotFoundError(f"/contribute workdir not found: {wd}")

    receipt_path = wd / "contrib_receipt.json"
    receipt = _read_receipt(receipt_path)
    draft_path = wd / "draft.md"
    draft_text = _clean_multi(read_bounded_text(draft_path, strict_utf8=False), 65536) if draft_path.is_file() else ""
    diff_path = _contrib_diff_path(wd)
    diff_text = read_bounded_text(diff_path, strict_utf8=False) if diff_path.is_file() else ""
    diff_files = parse_unified_diff_files(diff_text)

    return _contrib_review(wd, receipt, draft_text, diff_files, [diff_path, draft_path, receipt_path])


def _contrib_review(wd: Path, receipt: Node, draft_text: str, diff_files: list[Node], paths: list[Path]) -> Node:
    first_line = next((_clean_single(ln.lstrip("# ").strip(), 256) for ln in draft_text.splitlines() if ln.strip()), "")
    repo = _field(receipt.get("repo"), wd.name, 160)
    slug = _field(receipt.get("candidate_slug"), wd.name, 128)
    verified = bool(receipt.get("verified"))

    url = _sanitize_http_url(receipt.get("issue_approved_url"))
    if not url and "/" in repo:
        url = _sanitize_http_url(f"https://github.com/{repo}")

    receipt_sha = _clean_single(receipt.get("receipt_sha256") or "", 16)[:12]
    sub_path = _clean_single(receipt.get("submission_path", "DIRECT_PR"), 40)
    summary_prefix = f"Receipt `{receipt_sha}` · `{sub_path}`\n\n" if receipt_sha else ""

    return {
        "ref": f"{repo}:{slug}",
        "task_id": _safe_id(f"contrib-{slug}"),
        "title": first_line or slug,
        "header_title": f"Contrib · {repo}",
        "subtitle": f"{slug} · {'VERIFIED' if verified else 'DRAFT'}",
        "state": "VERIFIED" if verified else "DRAFT",
        "url": url,
        "body": summary_prefix + (draft_text or "_No draft.md present._"),
        "checks": _contrib_checks(receipt),
        **_file_stats(diff_files),
        "artifact_paths": [str(p) for p in paths if p.is_file()],
    }


def load_pr_data(
    target: str | None,
    *,
    repo_dir: str | None = None,
    contrib_dir: str | None = None,
    base: str | None = None,
) -> dict[str, Any]:
    if contrib_dir:
        return load_pr_from_contrib(Path(contrib_dir))
    if repo_dir:
        return load_pr_from_local_git(Path(repo_dir), base=base)
    if target:
        clean = _clean_single(target, 512).strip()
        m_ref = GH_REF_RE.match(clean) or GH_URL_RE.match(clean)
        if m_ref:
            return load_pr_from_github(m_ref.group("repo"), int(m_ref.group("num")))
        if not clean.startswith("-"):
            cand = Path(clean).expanduser()
            if cand.is_dir():
                if (cand / "contrib_receipt.json").is_file() or (cand / "fix.diff").is_file():
                    return load_pr_from_contrib(cand)
                return load_pr_from_local_git(cand, base=base)
        raise ValueError(
            f"Unsupported PR target '{target}'. Use owner/repo#N, PR URL, --dir <REPO>, or --contrib <WORKDIR>."
        )
    return load_pr_from_local_git(Path("."), base=base)


def _file_rows(files: list[Node]) -> tuple[list[Node], list[Node]]:
    rows, diffs = [], []
    for file in files:
        if not isinstance(file, dict):
            continue
        path = _clean_single(file.get("path") or "", 1024)
        added = max(0, int(file.get("added", 0)))
        removed = max(0, int(file.get("removed", 0)))
        common = {"path": path, "added": added, "removed": removed, "status": _clean_single(file.get("status") or "MOD", 16)}
        rows.append({"file": path, "delta": f"+{added}/-{removed}", **common})
        if file.get("diff"):
            diffs.append({**common, "diff": _clean_multi(file["diff"], MAX_FILE_DIFF_CHARS + 256)})
    return rows, diffs


def _checks(checks: list[Node]) -> tuple[Node, Node]:
    counts = Counter()
    nodes = []
    for index, check in enumerate(checks):
        if not isinstance(check, dict):
            continue
        verdict = str(check.get("verdict") or "")
        counts[verdict] += 1
        if index < 10:
            icon, tone = {"pass": ("✓", "success"), "fail": ("✗", "danger")}.get(verdict, ("◷", "warning"))
            name = _clean_single(check.get("name") or "check", 128)
            label = _clean_single(check.get("label") or "", 40)
            nodes.append(_text(f"{icon} {name}" + (f" ({label})" if label else ""), tone=tone, interpolate=False))
    if len(checks) > 10:
        nodes.append(_text(f"… +{len(checks) - 10} more checks", dim=True))
    title = f"CI Checks ({len(checks)})" if checks else "CI Checks"
    kpi = _checks_kpi(counts, len(checks))
    return kpi, _card(title, nodes or [_text("No CI check runs reported", dim=True)], tone=kpi["tone"])


def _checks_kpi(counts: Counter, total: int) -> Node:
    passed = f"{counts['pass']}/{total} pass"
    if not total:
        return _kpi("Checks", "none", "no runs", "neutral")
    if counts["fail"]:
        return _kpi("Checks", f"{counts['fail']} fail", passed, "danger")
    if counts["pending"]:
        return _kpi("Checks", f"{counts['pending']} run", passed, "warning")
    return _kpi("Checks", passed, "all green", "success")


def _review_buttons(data: Node, task_id: str, ref: str, title: str) -> Node:
    ref, title = _neutralize_templates(ref), _neutralize_templates(title)
    url = _sanitize_http_url(data.get("url"))
    artifacts = [value for a in data.get("artifact_paths") or [] if (value := _clean_single(a, 1024))]
    if url and url not in artifacts:
        artifacts.insert(0, url)
    details = (f"URL: {url}\n" if url else "") + "Focus file: {{selected.files.path}}\nReview note: {{form.review_note}}"
    common = {"task_id": task_id}
    if artifacts:
        common["artifacts"] = artifacts
    buttons = [
        _bus_button("Approve -> Chief", "success", "chief", "done", **common,
                    summary=f"APPROVE {ref} {{{{form.review_note}}}}", body=f"Approved {ref}: {title}\n{details}"),
        _bus_button("Request Changes -> Chief", "warning", "chief", "blocked", **common,
                    needs_decision=f"Changes requested for {ref}", summary=f"CHANGES {ref} {{{{form.review_note}}}}",
                    body=f"Requested changes on {ref}: {title}\n{details}"),
    ]
    if url:
        buttons.append(_button("Open in Browser", {"type": "open_url", "url": url}, tone="info"))
    return _row(*buttons)


def _metrics(data: Node, files: list[Node], diffs: list[Node], ci: Node) -> Node:
    statuses = Counter(str(f.get("status") or "").upper() for f in files if isinstance(f, dict))
    added, removed = statuses["ADD"], statuses["DEL"]
    additions = max(0, int(data.get("additions") or 0))
    deletions = max(0, int(data.get("deletions") or 0))
    return _row(
        _kpi("Files", len(files), f"{len(diffs)} diffs", "info"),
        _kpi("Additions", f"+{additions}", f"{added} new" if added else "added", "success"),
        _kpi("Deletions", f"-{deletions}", f"{removed} del" if removed else "removed", "danger" if deletions else "neutral"),
        ci,
    )


def build_pr_spec(data: Node, *, theme: str | None = None) -> Node:
    state = _clean_single(data.get("state") or "OPEN", 32).upper() or "OPEN"
    tones = {"MERGED": "success", "VERIFIED": "success", "DRAFT": "warning", "CLOSED": "danger", "LOCAL": "info"}
    files = list(data.get("files") or [])[:MAX_PR_FILES]
    rows, diffs = _file_rows(files)
    ci, checks = _checks(list(data.get("checks") or []))
    ref = _clean_single(data.get("ref") or "PR", 256)
    title = _clean_single(data.get("title") or "", 512)
    subtitle = _clean_single(data.get("subtitle") or "", 512)
    task_id = _safe_id(str(data.get("task_id") or ref), "pr")
    overview = [
        _metrics(data, files, diffs, ci),
        _card("Summary", [
            _text(_clean_single(data.get("title") or ref, 512), bold=True, interpolate=False),
            {"type": "markdown", "content": _summarize_markdown_excerpt(str(data.get("body") or "")), "interpolate": False},
        ], tone="neutral", gap=1),
        _table("files", f"Changed Files ({len(files)})", [
            _column("status", "Op", width=4, hide_narrow=True), _column("file", "File"),
            _column("delta", "+/-", width=_width(rows, "delta", 7, 16), align="right"),
        ], rows),
        checks,
    ]
    diff = {"type": "diff_files", "id": "pr_diff", "title": "Changed Files", "files": diffs,
            "show_line_numbers": True, "max_rows": 14} if diffs else _card("Diff", [_text("No textual diff hunks present.", dim=True)])
    actions = [
        _card("Decision Target", [_text(f"{ref}: {title}", bold=True, interpolate=False),
                                  _text(f"Branch: {subtitle}", dim=True, interpolate=False)], tone="info"),
        _card("Checks & Focus", [
            _text(f"CI: {ci['value']} ({ci['delta']})", bold=True, interpolate=False),
            _text("Selected file: {{selected.files.path}}" if rows else "No files", dim=True),
        ], tone=ci["tone"]),
        {"type": "input", "name": "review_note", "label": "Review Note", "placeholder": "LGTM or describe requested changes..."},
        _review_buttons(data, task_id, ref, title),
    ]
    return apply_theme({
        "title": _clean_single(data.get("header_title") or ref, 256), "canvas_id": task_id,
        "view": "pr", "subtitle": subtitle, "badge": {"text": state, "tone": tones.get(state, "accent")},
        "initial_form": {"review_note": ""},
        "tabs": [_tab("pr", "PR", overview), _tab("diff", "Diff", [diff], len(diffs) or None), _tab("act", "Act", actions)],
    }, theme)
