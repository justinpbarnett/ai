"""Declarative UI spec generators for rex-canvas primitive views (pr, approve, fleet, decide, audit, tasks)."""

from __future__ import annotations

import json
import math
import os
import re
import shutil
import sqlite3
import stat
import subprocess
import sys
from collections import Counter
from contextlib import closing
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

MAX_INPUT_BYTES = 4 * 1024 * 1024
MAX_PR_FILES = 150
MAX_FILE_DIFF_CHARS = 48_000
MAX_TOTAL_DIFF_CHARS = 1_500_000
MAX_SPEC_ITEMS = 500

GH_OWNER_RE = re.compile(r"^[A-Za-z0-9](?:[A-Za-z0-9-]{0,38})$")
GH_REPO_NAME_RE = re.compile(r"^[A-Za-z0-9_](?:[A-Za-z0-9_.-]{0,99})$")
GH_REF_RE = re.compile(
    r"^(?P<repo>[A-Za-z0-9](?:[A-Za-z0-9-]{0,38})/[A-Za-z0-9_](?:[A-Za-z0-9_.-]{0,99}))#(?P<num>[1-9]\d{0,9})$"
)
GH_URL_RE = re.compile(
    r"^https?://github\.com/(?P<repo>[A-Za-z0-9](?:[A-Za-z0-9-]{0,38})/[A-Za-z0-9_](?:[A-Za-z0-9_.-]{0,99}))/pull/(?P<num>[1-9]\d{0,9})(?:[/?#].*)?$"
)
GH_REMOTE_SSH_RE = re.compile(
    r"^git@github\.com:(?P<repo>[A-Za-z0-9](?:[A-Za-z0-9-]{0,38})/[A-Za-z0-9_](?:[A-Za-z0-9_.-]{0,99}))(?:\.git)?$"
)
GH_REMOTE_HTTPS_RE = re.compile(
    r"^https?://github\.com/(?P<repo>[A-Za-z0-9](?:[A-Za-z0-9-]{0,38})/[A-Za-z0-9_](?:[A-Za-z0-9_.-]{0,99}))(?:\.git)?/?$"
)
GIT_BASE_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._/~^@-]{0,255}$")
SAFE_IDENT_RE = re.compile(r"[^A-Za-z0-9_-]+")
SAFE_CALC_IDENT_RE = re.compile(r"[^A-Za-z0-9_]+")
UNSAFE_URL_CHARS_RE = re.compile(
    r"[\x00-\x20\x7f-\x9f\s\u061c\u200e\u200f\u202a-\u202e\u2066-\u2069`$;|]|&&|\$\("
)

_OSC_RE = re.compile(r"\x1b\][^\x07\x1b\x9c\r\n]*(?:\x07|\x1b\\|\x9c|(?=[\r\n])|$)")
_C1_OSC_RE = re.compile(r"\x9d[^\x07\x1b\x9c\r\n]*(?:\x07|\x1b\\|\x9c|(?=[\r\n])|$)")
_STRING_ESC_RE = re.compile(r"(?:\x1b[P_^X]|[\x90\x9e\x9f]).*?(?:\x07|\x1b\\|\x9c|$)", re.DOTALL)
_CSI_RE = re.compile(r"(?:\x1b\[|\x9b)[\[\]()#;?0-9:]*[ -/]*[@-~]")
_ESC_SHORT_RE = re.compile(r"\x1b[ -/]*[0-~]")
_CONTROL_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f-\x9f]")
_BIDI_RE = re.compile(r"[\u061c\u200e\u200f\u202a-\u202e\u2066-\u2069]")
_HUNK_HEADER_RE = re.compile(r"^@@\s+-(\d+)(?:,(\d+))?\s+\+(\d+)(?:,(\d+))?\s+@@(.*)$")
FORBIDDEN_IDENT_KEYS = frozenset(
    {
        "__proto__",
        "constructor",
        "prototype",
        "hasOwnProperty",
        "isPrototypeOf",
        "propertyIsEnumerable",
        "toLocaleString",
        "toString",
        "valueOf",
        "eval",
        "exec",
        "command",
        "cmd",
        "shell",
        "script",
        "code",
        "handler",
        "onClick",
    }
)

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


def strip_terminal_escapes(raw: Any, *, single_line: bool = False, keep_tabs: bool = False) -> str:
    """Strip ANSI/OSC/CSI/DCS/APC escapes, control chars, NUL/CR, and BiDi overrides."""
    if raw is None:
        return ""
    text = str(raw).replace("\r\n", "\n").replace("\r", "\n")
    text = _OSC_RE.sub("", text)
    text = _C1_OSC_RE.sub("", text)
    text = _STRING_ESC_RE.sub("", text)
    text = _CSI_RE.sub("", text)
    text = _ESC_SHORT_RE.sub("", text)
    text = text.replace("\x1b", "")
    text = _CONTROL_RE.sub("", text)
    text = _BIDI_RE.sub("", text)
    if single_line:
        text = re.sub(r"[\n\t]+", " ", text)
    elif not keep_tabs:
        text = text.replace("\t", "  ")
    return text


def _clean_single(raw: Any, max_len: int = 4096) -> str:
    cleaned = strip_terminal_escapes(raw, single_line=True)
    return cleaned[:max_len] if len(cleaned) > max_len else cleaned


def _clean_multi(raw: Any, max_len: int = 524_288) -> str:
    cleaned = strip_terminal_escapes(raw, single_line=False)
    return cleaned[:max_len] if len(cleaned) > max_len else cleaned


def _neutralize_templates(raw: str) -> str:
    """Prevent untrusted PR/audit strings from expanding as canvas {{...}} templates."""
    return raw.replace("{{", "{ {").replace("}}", "} }")


def _reject_json_constant(val: str) -> Any:
    raise ValueError(f"Invalid JSON numeric constant '{val}' (NaN/Infinity disallowed)")


def parse_strict_json(raw_text: str) -> Any:
    """Parse JSON rejecting NaN/Infinity/-Infinity."""
    return json.loads(raw_text, parse_constant=_reject_json_constant)


def validate_gh_repo(repo: str) -> str:
    """Validate GitHub owner/repo slug against traversal and flag injection."""
    clean = _clean_single(repo, 200).strip()
    if not clean or clean.startswith("-") or ".." in clean or clean.endswith("."):
        raise ValueError(f"Invalid GitHub repo '{repo}'")
    parts = clean.split("/")
    if len(parts) != 2:
        raise ValueError(f"Invalid GitHub repo '{repo}'")
    owner, name = parts
    if (
        not GH_OWNER_RE.match(owner)
        or not GH_REPO_NAME_RE.match(name)
        or name in {".", ".."}
        or name.endswith(".")
    ):
        raise ValueError(f"Invalid GitHub repo '{repo}'")
    return clean


def validate_git_base(base: str) -> str:
    """Validate git base ref against option injection and traversal."""
    clean = _clean_single(base, 256).strip()
    if (
        not clean
        or clean.startswith("-")
        or clean.startswith(":")
        or ".." in clean
        or clean.endswith("/")
        or clean.endswith(".")
        or not GIT_BASE_RE.match(clean)
    ):
        raise ValueError(f"Invalid git base ref '{base}'")
    return clean


def validate_agent_name(raw: Any, default: str = "chief") -> str:
    """Validate rex-bus recipient agent name against flag injection and escapes."""
    clean = _clean_single(raw, 128).strip()
    if not clean:
        return default
    if clean.startswith("-") or re.search(r"\s", clean):
        raise ValueError(f"Invalid agent recipient '{clean}'")
    return clean


def _read_bounded_text(path: Path, *, max_bytes: int = MAX_INPUT_BYTES, strict_utf8: bool = True) -> str:
    fd = os.open(path, os.O_RDONLY | getattr(os, "O_NONBLOCK", 0))
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            raise ValueError(f"Path must be a regular file: {path}")
        if st.st_size > max_bytes:
            raise ValueError(f"Input file exceeds {max_bytes} byte limit ({st.st_size} bytes)")
        chunks: list[bytes] = []
        total = 0
        while True:
            chunk = os.read(fd, 65536)
            if not chunk:
                break
            total += len(chunk)
            if total > max_bytes:
                raise ValueError(f"Input file exceeds {max_bytes} byte limit")
            chunks.append(chunk)
    finally:
        os.close(fd)
    data = b"".join(chunks)
    if strict_utf8:
        try:
            return data.decode("utf-8", errors="strict")
        except UnicodeDecodeError as exc:
            raise ValueError(f"Input file is not valid UTF-8: {exc}") from exc
    return data.decode("utf-8", errors="replace")


def _clip(text: str, max_len: int) -> str:
    clean = re.sub(r"\s+", " ", _clean_single(text, max_len * 2).strip())
    if len(clean) <= max_len:
        return clean
    return clean[: max_len - 1] + "…" if max_len > 1 else "…"


def _safe_id(raw: str, fallback: str = "item") -> str:
    cleaned = SAFE_IDENT_RE.sub("-", _clean_single(raw, 128).strip()).strip("-_")
    if not cleaned or cleaned in FORBIDDEN_IDENT_KEYS:
        return fallback
    return cleaned


def _safe_calc_ident(raw: str, fallback: str = "field") -> str:
    cleaned = SAFE_CALC_IDENT_RE.sub("_", _clean_single(raw, 128).strip()).strip("_")
    if not cleaned:
        return fallback
    if cleaned[0].isdigit():
        cleaned = f"f_{cleaned}"
    if cleaned in FORBIDDEN_IDENT_KEYS:
        return fallback
    return cleaned


def _sanitize_http_url(url: str | None) -> str | None:
    if not url or not isinstance(url, str):
        return None
    stripped = url.strip()
    if not stripped or len(stripped) > 4096 or stripped.startswith("-"):
        return None
    if UNSAFE_URL_CHARS_RE.search(stripped):
        return None
    try:
        parsed = urlsplit(stripped)
    except ValueError:
        return None
    if parsed.scheme.lower() not in {"http", "https"}:
        return None
    if not parsed.hostname or parsed.username is not None or parsed.password is not None:
        return None
    return stripped


def _run_cmd(cmd: list[str], *, cwd: Path | None = None, timeout: int = 20) -> tuple[int, str, str]:
    proc = subprocess.run(
        cmd,
        cwd=str(cwd) if cwd else None,
        encoding="utf-8",
        errors="replace",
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
    rest = _clean_single(line[len(prefix) :], 1024).strip().split("\t")[0].strip()
    if not rest or rest == "/dev/null":
        return ""
    if rest.startswith(("a/", "b/")):
        return rest[2:]
    return rest


def parse_unified_diff_files(diff_text: str) -> list[dict[str, Any]]:
    """Split a unified diff into per-file sections with deterministic +add/-del counts."""
    normalized = _clean_multi(diff_text or "", max_len=MAX_TOTAL_DIFF_CHARS * 2)
    if not normalized.strip():
        return []

    blocks: list[dict[str, Any]] = []
    cur: dict[str, Any] | None = None
    old_rem = 0
    new_rem = 0

    def flush() -> None:
        nonlocal cur, old_rem, new_rem
        if cur is not None and cur["lines"]:
            blocks.append(cur)
        cur = None
        old_rem = 0
        new_rem = 0

    for line in normalized.split("\n"):
        if line.startswith("diff --git "):
            flush()
            parts = line[len("diff --git ") :].strip().split()
            b_part = parts[1] if len(parts) >= 2 else (parts[0] if parts else "")
            git_path = _clean_single(b_part[2:] if b_part.startswith(("a/", "b/")) else b_part, 1024)
            cur = {"lines": [line], "git_path": git_path, "old_path": "", "new_path": "", "saw_content": False}
            continue

        in_active_hunk = old_rem > 0 or new_rem > 0

        if not in_active_hunk and line.startswith("--- "):
            if cur is not None and cur["saw_content"]:
                flush()
            if cur is None:
                cur = {"lines": [], "git_path": "", "old_path": "", "new_path": "", "saw_content": False}
            cur["old_path"] = _extract_diff_path(line, "--- ")
            cur["lines"].append(line)
            continue

        if cur is None:
            cur = {"lines": [], "git_path": "", "old_path": "", "new_path": "", "saw_content": False}

        if not in_active_hunk and line.startswith("+++ "):
            cur["new_path"] = _extract_diff_path(line, "+++ ")
            cur["lines"].append(line)
            continue

        hunk_match = _HUNK_HEADER_RE.match(line)
        if hunk_match:
            old_rem = int(hunk_match.group(2)) if hunk_match.group(2) is not None else 1
            new_rem = int(hunk_match.group(4)) if hunk_match.group(4) is not None else 1
            cur["saw_content"] = True
            cur["lines"].append(line)
            continue

        if line.startswith("\\ No newline at end of file"):
            cur["lines"].append(line)
            continue

        if in_active_hunk:
            if line.startswith("-"):
                if old_rem > 0:
                    old_rem -= 1
            elif line.startswith("+"):
                if new_rem > 0:
                    new_rem -= 1
            else:
                if old_rem > 0:
                    old_rem -= 1
                if new_rem > 0:
                    new_rem -= 1
        elif line.startswith(("@@", "+", "-")):
            cur["saw_content"] = True
        cur["lines"].append(line)

    flush()

    out: list[dict[str, Any]] = []
    total_diff_chars = 0
    for idx, blk in enumerate(blocks[:MAX_PR_FILES]):
        lines: list[str] = blk["lines"]
        raw_chunk = "\n".join(lines).rstrip() + "\n"
        if len(raw_chunk) > MAX_FILE_DIFF_CHARS:
            chunk = raw_chunk[:MAX_FILE_DIFF_CHARS].rstrip() + "\n… (file diff truncated)\n"
        else:
            chunk = raw_chunk
        if total_diff_chars + len(chunk) > MAX_TOTAL_DIFF_CHARS:
            remaining = max(0, MAX_TOTAL_DIFF_CHARS - total_diff_chars)
            if remaining < 120:
                chunk = "--- a/truncated\n+++ b/truncated\n(total diff budget reached)\n"
            else:
                chunk = chunk[:remaining].rstrip() + "\n… (total diff truncated)\n"
        total_diff_chars += len(chunk)

        added = 0
        removed = 0
        status = "MOD"
        blk_old_rem = 0
        blk_new_rem = 0
        is_new = any(item.startswith(("new file mode", "--- /dev/null")) for item in lines)
        is_del = any(item.startswith(("deleted file mode", "+++ /dev/null")) for item in lines)
        if is_new:
            status = "ADD"
        elif is_del:
            status = "DEL"
        for ln in lines:
            hm = _HUNK_HEADER_RE.match(ln)
            if hm:
                blk_old_rem = int(hm.group(2)) if hm.group(2) is not None else 1
                blk_new_rem = int(hm.group(4)) if hm.group(4) is not None else 1
                continue
            if blk_old_rem > 0 or blk_new_rem > 0:
                if ln.startswith("+"):
                    added += 1
                    if blk_new_rem > 0:
                        blk_new_rem -= 1
                elif ln.startswith("-"):
                    removed += 1
                    if blk_old_rem > 0:
                        blk_old_rem -= 1
                elif not ln.startswith("\\ No newline"):
                    if blk_old_rem > 0:
                        blk_old_rem -= 1
                    if blk_new_rem > 0:
                        blk_new_rem -= 1
            else:
                if ln.startswith("+") and not ln.startswith("+++ "):
                    added += 1
                elif ln.startswith("-") and not ln.startswith("--- "):
                    removed += 1
        file_path = _clean_single(blk["new_path"] or blk["old_path"] or blk["git_path"] or f"file-{idx + 1}.diff", 1024)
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


def _normalize_gh_checks(rollup: list[dict[str, Any]]) -> list[dict[str, str]]:
    checks: list[dict[str, str]] = []
    for item in rollup:
        if not isinstance(item, dict):
            continue
        name = _clean_single(item.get("name") or item.get("context") or "check", 128).strip() or "check"
        conclusion = _clean_single(item.get("conclusion") or "", 40).upper()
        status = _clean_single(item.get("status") or item.get("state") or "", 40).upper()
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
    safe_repo = validate_gh_repo(repo)
    if not isinstance(number, int) or isinstance(number, bool) or number <= 0:
        raise ValueError(f"Invalid GitHub PR number '{number}'")
    gh = shutil.which("gh") or "gh"
    fields = (
        "number,title,body,url,headRefName,baseRefName,state,isDraft,"
        "author,additions,deletions,changedFiles,files,statusCheckRollup,mergeable,reviewDecision"
    )
    rc, view_out, view_err = _run_cmd(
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

    rc_d, diff_out, diff_err = _run_cmd([gh, "pr", "diff", str(number), f"--repo={safe_repo}"], timeout=25)
    if rc_d != 0:
        raise RuntimeError(
            f"gh pr diff failed for {safe_repo}#{number}: {_clean_single(diff_err or diff_out, 512).strip()}"
        )

    diff_files = parse_unified_diff_files(diff_out)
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
        df = diff_by_path.get(fpath)
        added = int(f.get("additions") if f.get("additions") is not None else (df["added"] if df else 0))
        removed = int(f.get("deletions") if f.get("deletions") is not None else (df["removed"] if df else 0))
        status = _clean_single(f.get("changeType") or (df["status"] if df else "MOD"), 16).upper()[:3]
        merged_files.append(
            {
                "path": fpath,
                "added": max(0, added),
                "removed": max(0, removed),
                "status": status or "MOD",
                "diff": df["diff"] if df else f"--- a/{fpath}\n+++ b/{fpath}\n(binary or empty patch)\n",
            }
        )
    for df in diff_files:
        if len(merged_files) >= MAX_PR_FILES:
            break
        if df["path"] not in seen_paths:
            merged_files.append(df)

    author_obj = meta.get("author") if isinstance(meta.get("author"), dict) else {}
    author = _clean_single(author_obj.get("login") or author_obj.get("name") or "unknown", 64).strip() or "unknown"
    state = "DRAFT" if meta.get("isDraft") else (_clean_single(meta.get("state") or "OPEN", 24).upper() or "OPEN")
    head_ref = _clean_single(meta.get("headRefName") or "head", 128).strip() or "head"
    base_ref = _clean_single(meta.get("baseRefName") or "main", 128).strip() or "main"

    return {
        "ref": f"{safe_repo}#{number}",
        "task_id": _safe_id(f"{safe_repo.replace('/', '-')}-pr-{number}"),
        "title": _clean_single(meta.get("title") or f"PR #{number}", 512).strip() or f"PR #{number}",
        "header_title": f"PR #{number} · {safe_repo}",
        "subtitle": f"{head_ref} -> {base_ref} · @{author}",
        "state": state,
        "url": _sanitize_http_url(meta.get("url")) or f"https://github.com/{safe_repo}/pull/{number}",
        "body": _clean_multi(meta.get("body") or "", 65536),
        "checks": _normalize_gh_checks(list(meta.get("statusCheckRollup") or [])),
        "files": merged_files,
        "additions": max(0, int(meta.get("additions") or sum(f["added"] for f in merged_files))),
        "deletions": max(0, int(meta.get("deletions") or sum(f["removed"] for f in merged_files))),
    }


def _detect_git_base_branch(repo_dir: Path, explicit_base: str | None) -> str:
    if explicit_base is not None:
        return validate_git_base(explicit_base)
    rc, sym_out, _ = _run_cmd(["git", "-C", str(repo_dir), "symbolic-ref", "refs/remotes/origin/HEAD"])
    if rc == 0 and sym_out.strip():
        cand = sym_out.strip().removeprefix("refs/remotes/")
        if not cand.startswith("-") and _run_cmd(["git", "-C", str(repo_dir), "rev-parse", "--verify", "--", cand])[0] == 0:
            return cand
    for cand in ("origin/main", "main", "origin/master", "master"):
        if _run_cmd(["git", "-C", str(repo_dir), "rev-parse", "--verify", "--", cand])[0] == 0:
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
        raise ValueError(f"Not a git repository: {resolved} ({_clean_single(top_err, 256).strip()})")
    root = Path(top_out.strip())

    rc_br, br_out, _ = _run_cmd(["git", "-C", str(root), "rev-parse", "--abbrev-ref", "HEAD"])
    branch = _clean_single(br_out.strip(), 128) if rc_br == 0 and br_out.strip() else "HEAD"
    base_ref = _detect_git_base_branch(root, base)

    diff_text = ""
    summary_lines: list[str] = []
    commit_subject = ""

    base_short = base_ref.split("/")[-1]
    if branch != base_short and _run_cmd(["git", "-C", str(root), "rev-parse", "--verify", "--", base_ref])[0] == 0:
        rc_d, d_out, _ = _run_cmd(["git", "-C", str(root), "diff", f"{base_ref}...HEAD", "--"])
        if rc_d == 0 and d_out.strip():
            diff_text = d_out
            rc_log, log_out, _ = _run_cmd(["git", "-C", str(root), "log", "--oneline", f"{base_ref}..HEAD", "--"])
            if rc_log == 0 and log_out.strip():
                summary_lines = [_clean_single(ln, 256) for ln in log_out.strip().splitlines()]
            rc_subj, subj_out, _ = _run_cmd(["git", "-C", str(root), "log", "-1", "--pretty=%s"])
            if rc_subj == 0:
                commit_subject = _clean_single(subj_out, 512).strip()

    if not diff_text.strip():
        rc_wt, wt_out, _ = _run_cmd(["git", "-C", str(root), "diff", "HEAD", "--"])
        if rc_wt == 0 and wt_out.strip():
            diff_text = wt_out
            commit_subject = f"Uncommitted changes on {branch}"
        else:
            rc_show, show_out, _ = _run_cmd(["git", "-C", str(root), "show", "--format=", "HEAD", "--"])
            if rc_show == 0 and show_out.strip():
                diff_text = show_out
                rc_subj, subj_out, _ = _run_cmd(["git", "-C", str(root), "log", "-1", "--pretty=%s"])
                if rc_subj == 0:
                    commit_subject = _clean_single(subj_out, 512).strip()

    diff_files = parse_unified_diff_files(diff_text)
    rc_rem, rem_out, _ = _run_cmd(["git", "-C", str(root), "remote", "get-url", "origin"])
    remote_url = _github_url_from_remote(rem_out) if rc_rem == 0 else None

    total_add = sum(f["added"] for f in diff_files)
    total_del = sum(f["removed"] for f in diff_files)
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
        raw_receipt = _read_bounded_text(receipt_path, max_bytes=MAX_INPUT_BYTES, strict_utf8=True)
        try:
            parsed_receipt = parse_strict_json(raw_receipt)
        except ValueError as exc:
            raise ValueError(f"Invalid contrib_receipt.json: {exc}") from exc
        if not isinstance(parsed_receipt, dict):
            raise ValueError("contrib_receipt.json must be a JSON object")
        receipt = parsed_receipt

    draft_path = wd / "draft.md"
    draft_text = (
        _clean_multi(_read_bounded_text(draft_path, max_bytes=MAX_INPUT_BYTES, strict_utf8=False), 65536)
        if draft_path.is_file()
        else ""
    )

    diff_path = wd / "fix.diff"
    if not diff_path.is_file():
        candidates = sorted(wd.glob("*.diff")) + sorted(wd.glob("*.patch"))
        if candidates:
            diff_path = candidates[0]
    diff_text = (
        _read_bounded_text(diff_path, max_bytes=MAX_INPUT_BYTES, strict_utf8=False)
        if diff_path.is_file()
        else ""
    )
    diff_files = parse_unified_diff_files(diff_text)

    first_line = next((_clean_single(ln.lstrip("# ").strip(), 256) for ln in draft_text.splitlines() if ln.strip()), "")
    repo = _clean_single(receipt.get("repo") or wd.name, 160).strip() or wd.name
    slug = _clean_single(receipt.get("candidate_slug") or wd.name, 128).strip() or wd.name
    verified = bool(receipt.get("verified"))

    checks: list[dict[str, str]] = []
    if receipt:
        checks.append({"name": "contrib_receipt", "verdict": "pass" if verified else "fail", "label": "VERIFIED" if verified else "FAILED"})
        rc_checks = receipt.get("checks")
        if isinstance(rc_checks, dict):
            ci_list = rc_checks.get("ci_checks")
            if isinstance(ci_list, list):
                for ci in ci_list[:20]:
                    if isinstance(ci, dict):
                        ok = bool(ci.get("ok"))
                        code = ci.get("exit_code")
                        failure = "UNKNOWN (exit code lost)" if code is None else f"EXIT {_clean_single(code, 12)}"
                        checks.append(
                            {
                                "name": _clip(str(ci.get("cmd") or "ci"), 34),
                                "verdict": "pass" if ok else "fail",
                                "label": "PASS" if ok else failure,
                            }
                        )
            if "ste_lint" in rc_checks and isinstance(rc_checks["ste_lint"], dict):
                ste_ok = bool(rc_checks["ste_lint"].get("passed"))
                checks.append({"name": "ste-lint", "verdict": "pass" if ste_ok else "fail", "label": "PASS" if ste_ok else "FAIL"})
            if "opsec_hits" in rc_checks:
                opsec_hits = rc_checks.get("opsec_hits")
                opsec_ok = len(opsec_hits) == 0 if isinstance(opsec_hits, list) else not bool(opsec_hits)
                checks.append({"name": "OPSEC scan", "verdict": "pass" if opsec_ok else "fail", "label": "CLEAN" if opsec_ok else "LEAK"})

    url = _sanitize_http_url(receipt.get("issue_approved_url"))
    if not url and "/" in repo:
        url = _sanitize_http_url(f"https://github.com/{repo}")

    total_add = sum(f["added"] for f in diff_files)
    total_del = sum(f["removed"] for f in diff_files)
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
        clean = _clean_single(target, 512).strip()
        m_ref = GH_REF_RE.match(clean)
        if m_ref:
            return load_pr_from_github(m_ref.group("repo"), int(m_ref.group("num")))
        m_url = GH_URL_RE.match(clean)
        if m_url:
            return load_pr_from_github(m_url.group("repo"), int(m_url.group("num")))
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


def build_pr_spec(data: dict[str, Any], *, theme: str | None = None) -> dict[str, Any]:
    """Build a mobile-first 3-tab PR review canvas spec (1:PR, 2:Diff, 3:Act)."""
    state = _clean_single(data.get("state") or "OPEN", 32).upper() or "OPEN"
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
    files = list(data.get("files") or [])[:MAX_PR_FILES]
    checks = list(data.get("checks") or [])
    additions = max(0, int(data.get("additions") or 0))
    deletions = max(0, int(data.get("deletions") or 0))

    pass_cnt = sum(1 for c in checks if isinstance(c, dict) and c.get("verdict") == "pass")
    fail_cnt = sum(1 for c in checks if isinstance(c, dict) and c.get("verdict") == "fail")
    pend_cnt = sum(1 for c in checks if isinstance(c, dict) and c.get("verdict") == "pending")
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
    for chk in checks[:10]:
        if not isinstance(chk, dict):
            continue
        verdict = str(chk.get("verdict") or "pending")
        icon = "✓" if verdict == "pass" else "✗" if verdict == "fail" else "◷"
        tone = "success" if verdict == "pass" else "danger" if verdict == "fail" else "warning"
        chk_name = _clean_single(chk.get("name") or "check", 128)
        chk_label = _clean_single(chk.get("label") or "", 40)
        check_nodes.append(
            {
                "type": "text",
                "content": f"{icon} {chk_name} ({chk_label})" if chk_label else f"{icon} {chk_name}",
                "tone": tone,
                "interpolate": False,
            }
        )
    if len(checks) > 10:
        check_nodes.append({"type": "text", "content": f"… +{len(checks) - 10} more checks", "dim": True})
    if not check_nodes:
        check_nodes.append({"type": "text", "content": "No CI check runs reported", "dim": True})

    file_rows = [
        {
            "file": _clean_single(f.get("path") or "", 1024),
            "path": _clean_single(f.get("path") or "", 1024),
            "delta": f"+{max(0, int(f.get('added', 0)))}/-{max(0, int(f.get('removed', 0)))}",
            "added": max(0, int(f.get("added", 0))),
            "removed": max(0, int(f.get("removed", 0))),
            "status": _clean_single(f.get("status") or "MOD", 16),
        }
        for f in files
        if isinstance(f, dict)
    ]

    diff_file_nodes = [
        {
            "path": _clean_single(f.get("path") or "", 1024),
            "diff": _clean_multi(f.get("diff") or "", MAX_FILE_DIFF_CHARS + 256),
            "added": max(0, int(f.get("added", 0))),
            "removed": max(0, int(f.get("removed", 0))),
            "status": _clean_single(f.get("status") or "MOD", 16),
        }
        for f in files
        if isinstance(f, dict) and f.get("diff")
    ]

    ref = _clean_single(data.get("ref") or "PR", 256)
    pr_title = _clean_single(data.get("title") or ref, 512)
    pr_subtitle = _clean_single(data.get("subtitle") or "", 512)
    pr_header = _clean_single(data.get("header_title") or ref, 256)
    pr_body = _summarize_markdown_excerpt(str(data.get("body") or ""))
    safe_ref_tmpl = _neutralize_templates(ref)
    safe_title_tmpl = _neutralize_templates(_clean_single(data.get("title") or "", 512))
    task_id = _safe_id(str(data.get("task_id") or ref), "pr")
    pr_url = _sanitize_http_url(data.get("url"))
    artifacts = [_clean_single(a, 1024) for a in (data.get("artifact_paths") or []) if _clean_single(a, 1024)]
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
                "summary": f"APPROVE {safe_ref_tmpl} {{{{form.review_note}}}}",
                "body": (
                    f"Approved {safe_ref_tmpl}: {safe_title_tmpl}\n"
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
                "needs_decision": f"Changes requested for {safe_ref_tmpl}",
                "summary": f"CHANGES {safe_ref_tmpl} {{{{form.review_note}}}}",
                "body": (
                    f"Requested changes on {safe_ref_tmpl}: {safe_title_tmpl}\n"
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

    add_files_cnt = sum(1 for f in files if isinstance(f, dict) and str(f.get("status") or "").upper() == "ADD")
    del_files_cnt = sum(1 for f in files if isinstance(f, dict) and str(f.get("status") or "").upper() == "DEL")
    delta_col_width = max(7, min(16, max((len(r["delta"]) for r in file_rows), default=7)))

    tab1_body: list[dict[str, Any]] = [
        {
            "type": "row",
            "children": [
                {
                    "type": "kpi",
                    "label": "Files",
                    "value": len(files),
                    "delta": f"{len(diff_file_nodes)} diffs",
                    "tone": "info",
                },
                {
                    "type": "kpi",
                    "label": "Additions",
                    "value": f"+{additions}",
                    "delta": f"{add_files_cnt} new" if add_files_cnt else "added",
                    "tone": "success",
                },
                {
                    "type": "kpi",
                    "label": "Deletions",
                    "value": f"-{deletions}",
                    "delta": f"{del_files_cnt} del" if del_files_cnt else "removed",
                    "tone": "danger" if deletions > 0 else "neutral",
                },
                {
                    "type": "kpi",
                    "label": "Checks",
                    "value": ci_val,
                    "delta": ci_delta,
                    "tone": ci_tone,
                },
            ],
        },
        {
            "type": "card",
            "title": "Summary",
            "tone": "neutral",
            "gap": 1,
            "children": [
                {"type": "text", "content": pr_title, "bold": True, "interpolate": False},
                {"type": "markdown", "content": pr_body, "interpolate": False},
            ],
        },
        {
            "type": "table",
            "id": "files",
            "title": f"Changed Files ({len(files)})",
            "columns": [
                {"key": "status", "label": "Op", "width": 4, "hide_narrow": True},
                {"key": "file", "label": "File"},
                {"key": "delta", "label": "+/-", "width": delta_col_width, "align": "right"},
            ],
            "rows": file_rows,
            "max_rows": 14,
        },
        {
            "type": "card",
            "title": f"CI Checks ({len(checks)})" if checks else "CI Checks",
            "tone": ci_tone,
            "children": check_nodes,
        },
    ]

    tab2_body: list[dict[str, Any]] = (
        [
            {
                "type": "diff_files",
                "id": "pr_diff",
                "title": "Changed Files",
                "files": diff_file_nodes,
                "show_line_numbers": True,
                "max_rows": 14,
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
            "type": "card",
            "title": "Decision Target",
            "tone": "info",
            "children": [
                {"type": "text", "content": f"{ref}: {_clean_single(data.get('title') or '', 512)}", "bold": True, "interpolate": False},
                {"type": "text", "content": f"Branch: {pr_subtitle}", "dim": True, "interpolate": False},
            ],
        },
        {
            "type": "card",
            "title": "Checks & Focus",
            "tone": ci_tone,
            "children": [
                {"type": "text", "content": f"CI: {ci_val} ({ci_delta})", "bold": True, "interpolate": False},
                {
                    "type": "text",
                    "content": "Selected file: {{selected.files.path}}" if file_rows else "No files",
                    "dim": True,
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
            "title": pr_header,
            "canvas_id": task_id,
            "view": "pr",
            "subtitle": pr_subtitle,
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
    if len(raw_items) > MAX_SPEC_ITEMS:
        raise ValueError(f"approve input exceeds max items limit ({MAX_SPEC_ITEMS}).")

    to_agent = validate_agent_name(cfg.get("to"), "chief")
    initial_form: dict[str, Any] = {"batch_note": _clean_multi(cfg.get("note") or "", 4096)}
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
        title = _clean_single(raw.get("title") or raw.get("name") or raw.get("summary") or item_id, 512) or item_id
        risk_raw = _clean_single(raw.get("risk") or raw.get("severity") or "medium", 32).lower()
        risk_tag = SEVERITY_SHORT.get(risk_raw, risk_raw.upper()[:4] or "MED")
        preview = _clean_multi(
            raw.get("preview") or raw.get("description") or raw.get("body") or raw.get("diff") or title,
            16384,
        )
        target = _clean_single(raw.get("target") or raw.get("repo") or raw.get("scope") or "-", 256) or "-"
        default_approved = bool(raw.get("approved", raw.get("approve", True)))

        initial_form[field_name] = default_approved
        approve_all_values[field_name] = True
        skip_all_values[field_name] = False
        calc_terms.append(f"(form.{field_name} ? 1 : 0)")
        safe_title_tmpl = _neutralize_templates(title)
        summary_lines.append(f"- {item_id} [{risk_tag}] {safe_title_tmpl}: approved={{{{form.{field_name}}}}}")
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
                "label": f"[{risk_tag}] {_clip(title, 64)}",
                "default_value": default_approved,
            }
        )

    approved_calc = " + ".join(calc_terms)
    high_risk_cnt = sum(1 for r in rows if r["risk"] in {"CRIT", "HIGH"})
    id_col_width = max(8, min(14, max((len(r["id"]) for r in rows), default=8)))
    target_col_width = max(10, min(18, max((len(r["target"]) for r in rows), default=10)))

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
                    "interpolate": False,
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
            "type": "table",
            "id": "queue",
            "title": f"Sign-off Queue ({len(rows)})",
            "columns": [
                {"key": "id", "label": "ID", "width": id_col_width},
                {"key": "title", "label": "Item"},
                {"key": "risk", "label": "Risk", "width": 5},
                {"key": "target", "label": "Target", "width": target_col_width, "hide_narrow": True},
            ],
            "rows": rows,
            "max_rows": 10,
        },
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
        {
            "type": "card",
            "title": "Approve / Skip Toggles",
            "tone": "accent",
            "gap": 0,
            "children": toggles,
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
            "title": _clean_single(cfg.get("title") or "Batch Sign-off", 256) or "Batch Sign-off",
            "canvas_id": _safe_id(str(cfg.get("title") or "approve"), "approve"),
            "view": "approve",
            **({"comments_to": to_agent} if to_agent != "chief" else {}),
            "subtitle": _clean_single(cfg.get("subtitle") or f"{len(rows)} pending decisions", 256),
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
    """Collect panes, unread Chief messages, active sessions and room chat via read-only CLI calls."""
    spawn_bin = _resolve_companion_bin("rex-spawn-track", "REX_SPAWN_TRACK_BIN", script_dir)
    bus_bin = _resolve_companion_bin("rex-bus", "REX_BUS_BIN", script_dir)

    status_cmd = [spawn_bin, "--status", "--json"]
    if host is not None:
        clean_host = _clean_single(host, 128).strip()
        if not clean_host or clean_host.startswith("-") or re.search(r"\s", clean_host):
            raise ValueError(f"Invalid --host '{host}'")
        status_cmd.append(f"--host={clean_host}")
    status_warning = ""

    def query(cmd: list[str], timeout: int = 12) -> list[dict[str, Any]]:
        nonlocal status_warning
        rc, out, err = _run_cmd(cmd, timeout=timeout)
        source = "rex-spawn-track" if cmd[0] == spawn_bin else f"rex-bus {cmd[1]}"
        if rc:
            warning = err.strip() or out.strip() or f"{source} exited {rc}"
        else:
            try:
                parsed = parse_strict_json(out)
                if not isinstance(parsed, list):
                    raise ValueError("expected a list")
                return [item for item in parsed if isinstance(item, dict)]
            except ValueError as exc:
                warning = f"Invalid JSON from {source}: {exc}"
        status_warning = status_warning or _neutralize_templates(_clean_single(warning, 512))
        return []

    panes = query(status_cmd, timeout=15)
    inbox = query([bus_bin, "inbox", "--for", "chief", "--unread", "--json"])
    sessions = query([bus_bin, "who", "--json"])
    chat = query([bus_bin, "tail", "--limit", "20", "--json"])
    return {"panes": panes, "inbox": inbox, "sessions": sessions, "chat": chat, "warning": status_warning}


def _fleet_text(value: Any, limit: int = 128) -> str:
    return _neutralize_templates(_clean_single(value, limit)) or "-"


def _fleet_names(values: Any) -> str:
    if isinstance(values, list):
        # Bus mentions carry token metadata, while aliases are plain strings.
        values = ", ".join(str(v.get("token") or "") if isinstance(v, dict) else str(v) for v in values)
    return _fleet_text(values, 512)


def build_fleet_spec(data: dict[str, Any], *, theme: str | None = None) -> dict[str, Any]:
    """Build the fleet watchtower from pane status and read-only bus snapshots."""
    panes = [p for p in (data.get("panes") or []) if isinstance(p, dict)]
    inbox = [m for m in (data.get("inbox") or []) if isinstance(m, dict)]
    warning = _clean_single(data.get("warning") or "", 512)

    panes_sorted = sorted(
        panes,
        key=lambda p: (
            STATE_PRIORITY.get(_clean_single(p.get("state") or "", 24).lower(), 9),
            _clean_single(p.get("session") or "", 128),
            _clean_single(p.get("window") or "", 128),
        ),
    )

    pane_rows = [
        {
            "window": _clean_single(p.get("window") or p.get("block") or p.get("block_id") or "-", 128) or "-",
            "state": _clean_single(p.get("state") or "idle", 24).lower() or "idle",
            "app": _clean_single(p.get("app") or p.get("foreground") or "-", 64) or "-",
            "block_id": _clean_single(p.get("block_id") or "", 128),
            "host": _clean_single(p.get("host") or "local", 64) or "local",
            "session": _clean_single(p.get("session") or "", 128),
            "msg": _clean_single(p.get("msg") or p.get("title") or "-", 1024) or "-",
        }
        for p in panes_sorted
    ]

    inbox_rows = [
        {
            "id": _clean_single(m.get("id") or "", 32),
            "from_agent": _clean_single(m.get("from_agent") or "-", 64) or "-",
            "state": _clean_single(m.get("state") or "info", 24) or "info",
            "summary": _clean_single(m.get("summary") or "", 512),
            "ts": _clean_single(m.get("ts") or "", 64),
            "needs_decision": _clean_single(m.get("needs_decision") or "", 512),
        }
        for m in inbox
    ]

    session_rows = [
        {
            "handle": _fleet_text(session.get("handle")),
            "role": _fleet_text(session.get("role"), 32),
            "harness": _fleet_text(session.get("harness"), 64),
            "unread": _fleet_text(session.get("unread_mentions") or 0, 16),
            "window_label": _fleet_text(session.get("window_label")),
            "aliases": _fleet_names(session.get("aliases")),
            "pending": _fleet_text(session.get("pending_wakes") or 0, 16),
            "block_id": _fleet_text(session.get("block_id")),
            "session_id": _fleet_text(session.get("session_id")),
        }
        for session in data.get("sessions") or []
        if isinstance(session, dict)
    ]
    role_order = {"chief": 0, "neon": 1, "worker": 2, "interactive": 3}
    session_rows.sort(key=lambda row: (role_order.get(row["role"].lower(), 4), row["handle"].casefold()))

    chat_rows = [
        {
            "id": _fleet_text(message.get("id"), 32),
            "from_agent": _fleet_text(message.get("from_agent")),
            "to_agent": _fleet_text(message.get("to_agent")),
            "state": _fleet_text(message.get("state"), 24),
            "summary": _fleet_text(message.get("summary"), 512),
            "ts": _fleet_text(message.get("ts"), 64),
            "channel": _fleet_text(message.get("channel")),
            "mentions": _fleet_names(message.get("mentions")),
        }
        for message in data.get("chat") or []
        if isinstance(message, dict)
    ]

    alerts_cnt = sum(1 for p in pane_rows if p["state"] in {"blocked", "error"})
    working_cnt = sum(1 for p in pane_rows if p["state"] == "working")
    unread_cnt = len(inbox_rows)
    badge_text = f"{alerts_cnt} ALERT" if alerts_cnt else "LIVE"
    badge_tone = "danger" if alerts_cnt else "success"
    app_col_width = max(7, min(14, max((len(r["app"]) for r in pane_rows), default=7)))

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
            "type": "table",
            "id": "panes",
            "title": f"Live Panes ({len(pane_rows)})",
            "columns": [
                {"key": "window", "label": "Pane"},
                {"key": "state", "label": "State", "width": 7},
                {"key": "app", "label": "App", "width": app_col_width},
                {"key": "session", "label": "Session", "hide_narrow": True},
            ],
            "rows": pane_rows,
            "max_rows": 14,
        },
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

    roster_body = [
        {
            "type": "table",
            "id": "roster",
            "title": f"Active Sessions ({len(session_rows)})",
            "columns": [
                {"key": "handle", "label": "Handle"},
                {"key": "role", "label": "Role", "width": 11},
                {"key": "harness", "label": "Harness", "width": 9},
                {"key": "unread", "label": "Unread", "width": 6, "align": "right"},
                {"key": "window_label", "label": "Window", "hide_narrow": True},
            ],
            "rows": session_rows,
            "max_rows": 14,
        },
        {
            "type": "card",
            "title": "Selected Session",
            "children": [
                {
                    "type": "text",
                    "content": "{{selected.roster.handle}} [{{selected.roster.role}}] ({{selected.roster.harness}})"
                    if session_rows else "No active sessions",
                    "bold": True,
                },
                {
                    "type": "text",
                    "content": "Block: {{selected.roster.block_id}} · Window: {{selected.roster.window_label}}"
                    if session_rows else "",
                    "dim": True,
                },
                {
                    "type": "text",
                    "content": "Aliases: {{selected.roster.aliases}} · Pending wakes: {{selected.roster.pending}}"
                    if session_rows else "",
                },
            ],
        },
        {
            "type": "row",
            "children": [{"type": "button", "label": "Refresh", "action": {"type": "reload"}}],
        },
    ]

    chat_body = [
        {
            "type": "table",
            "id": "chat",
            "title": f"Recent Room Chat ({len(chat_rows)})",
            "columns": [
                {"key": "from_agent", "label": "From", "width": 12},
                {"key": "to_agent", "label": "To", "width": 12},
                {"key": "state", "label": "St", "width": 7},
                {"key": "summary", "label": "Summary"},
            ],
            "rows": chat_rows,
            "max_rows": 20,
        },
        {
            "type": "card",
            "title": "Selected Chat Entry",
            "children": [
                {
                    "type": "text",
                    "content": "#{{selected.chat.id}} {{selected.chat.from_agent}} -> {{selected.chat.to_agent}} [{{selected.chat.state}}]"
                    if chat_rows else "No chat messages",
                    "bold": True,
                },
                {
                    "type": "text",
                    "content": "{{selected.chat.ts}} · channel: {{selected.chat.channel}} · mentions: {{selected.chat.mentions}}"
                    if chat_rows else "",
                    "dim": True,
                },
                {"type": "text", "content": "{{selected.chat.summary}}" if chat_rows else ""},
            ],
        },
        {
            "type": "row",
            "children": [{"type": "button", "label": "Refresh", "action": {"type": "reload"}}],
        },
    ]

    return apply_theme(
        {
            "title": "Rex Fleet Watchtower",
            "canvas_id": "fleet",
            "view": "fleet",
            "subtitle": (
                f"{len(pane_rows)} panes · {alerts_cnt} alerts · {unread_cnt} unread · "
                f"{len(session_rows)} sessions · {len(chat_rows)} chat"
            ),
            "badge": {"text": badge_text, "tone": badge_tone},
            "tabs": [
                {"id": "panes", "label": "Panes", "badge": str(len(pane_rows)), "body": tab1_body},
                {"id": "inbox", "label": "Inbox", "badge": str(unread_cnt), "body": tab2_body},
                {"id": "roster", "label": "Roster", "badge": str(len(session_rows)), "body": roster_body},
                {"id": "chat", "label": "Chat", "badge": str(len(chat_rows)), "body": chat_body},
            ],
        },
        theme,
    )


def _finite_float_or(val: Any, fallback: float) -> float:
    if isinstance(val, (int, float)) and not isinstance(val, bool) and math.isfinite(float(val)):
        return float(val)
    return fallback


def _safe_scalar_or(val: Any, fallback: str | int | float | bool) -> str | int | float | bool:
    if isinstance(val, bool):
        return val
    if isinstance(val, (int, float)):
        return val if math.isfinite(float(val)) else fallback
    if isinstance(val, str):
        return _clean_multi(val, 4096)
    return fallback


def build_decide_spec(raw_input: Any) -> dict[str, Any]:
    """Build a decision matrix spec with option cards, interactive inputs/toggles, and safe calc KPIs."""
    if not isinstance(raw_input, dict):
        raise ValueError("decide input must be a JSON object.")

    raw_options = raw_input.get("options") or []
    if not isinstance(raw_options, list) or len(raw_options) == 0:
        raise ValueError("decide input requires a non-empty 'options' array.")
    if len(raw_options) > MAX_SPEC_ITEMS:
        raise ValueError(f"decide input exceeds max options limit ({MAX_SPEC_ITEMS}).")

    to_agent = validate_agent_name(raw_input.get("to"), "chief")
    initial_form: dict[str, Any] = {}
    if isinstance(raw_input.get("initial_form"), dict):
        for k, v in raw_input["initial_form"].items():
            if isinstance(v, (str, int, float, bool)):
                if isinstance(v, float) and not math.isfinite(v):
                    continue
                initial_form[_safe_calc_ident(str(k))] = _clean_multi(v, 4096) if isinstance(v, str) else v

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
        label = _clean_single(opt_obj.get("label") or opt_obj.get("title") or opt_obj.get("name") or opt_id, 256) or opt_id
        summary = _clean_multi(opt_obj.get("summary") or opt_obj.get("description") or "", 4096)
        pros = _clean_single(opt_obj.get("pros") or "", 512)
        cons = _clean_single(opt_obj.get("cons") or "", 512)
        risk = _clean_single(opt_obj.get("risk") or "med", 32) or "med"
        score = opt_obj.get("score")
        cost = opt_obj.get("cost")
        recommended = bool(opt_obj.get("recommended"))

        safe_score = _finite_float_or(score, float((len(raw_options) - idx) * 10))
        safe_cost = _finite_float_or(cost, 0.0)
        row: dict[str, Any] = {
            "id": opt_id,
            "label": label,
            "risk": risk,
            "summary": summary or pros or label,
            "score": safe_score,
            "cost": safe_cost,
        }
        option_rows.append(row)
        select_options.append({"label": label, "value": opt_id})

        card_children: list[dict[str, Any]] = []
        meta_parts: list[str] = []
        if score is not None and not isinstance(score, bool) and isinstance(score, (int, float)) and math.isfinite(float(score)):
            meta_parts.append(f"Score: {score}")
        if cost is not None and not isinstance(cost, bool) and isinstance(cost, (int, float)) and math.isfinite(float(cost)):
            meta_parts.append(f"Cost: {cost}")
        if risk:
            meta_parts.append(f"Risk: {risk}")
        if meta_parts:
            card_children.append(
                {
                    "type": "text",
                    "content": " · ".join(meta_parts),
                    "tone": "accent" if recommended else "info",
                    "interpolate": False,
                }
            )
        if summary:
            card_children.append({"type": "text", "content": summary, "interpolate": False})
        if pros:
            card_children.append({"type": "text", "content": f"+ {pros}", "tone": "success", "interpolate": False})
        if cons:
            card_children.append({"type": "text", "content": f"- {cons}", "tone": "warning", "interpolate": False})
        if not card_children:
            card_children.append({"type": "text", "content": label, "interpolate": False})

        option_cards.append(
            {
                "type": "card",
                "title": f"{'★ ' if recommended else ''}{label}",
                "tone": "success" if recommended else "neutral",
                "children": card_children,
            }
        )

    default_choice = _clean_single(raw_input.get("default_option") or select_options[0]["value"], 128) or select_options[0]["value"]
    initial_form.setdefault("chosen_option", default_choice)

    input_nodes: list[dict[str, Any]] = [
        {"type": "select", "name": "chosen_option", "label": "Select Option", "options": select_options}
    ]
    form_summary_fields: list[str] = ["chosen={{form.chosen_option}}"]

    raw_inputs = raw_input.get("inputs")
    if isinstance(raw_inputs, list) and len(raw_inputs) > 0:
        for idx, inp in enumerate(raw_inputs[:100]):
            if not isinstance(inp, dict):
                raise ValueError(f"decide inputs[{idx}] must be an object.")
            fname = _safe_calc_ident(str(inp.get("name") or f"param_{idx + 1}"))
            flabel = _clean_single(inp.get("label") or fname, 128) or fname
            ftype = _clean_single(inp.get("type") or "input", 32)
            if ftype == "toggle":
                dval = bool(inp.get("default_value", inp.get("value", False)))
                initial_form.setdefault(fname, dval)
                input_nodes.append({"type": "toggle", "name": fname, "label": flabel, "default_value": dval})
            elif ftype == "select":
                raw_opts = inp.get("options")
                opts_list = raw_opts if isinstance(raw_opts, list) and len(raw_opts) > 0 else ["yes", "no"]
                norm_opts: list[Any] = []
                for o in opts_list[:100]:
                    if isinstance(o, dict) and "label" in o and "value" in o:
                        norm_opts.append(
                            {
                                "label": _clean_single(o["label"], 256),
                                "value": _clean_single(o["value"], 256),
                            }
                        )
                    else:
                        clean_o = _clean_single(o, 256)
                        if clean_o:
                            norm_opts.append(clean_o)
                if not norm_opts:
                    norm_opts = ["yes", "no"]
                first_val = norm_opts[0]["value"] if isinstance(norm_opts[0], dict) else str(norm_opts[0])
                initial_form.setdefault(fname, first_val)
                input_nodes.append({"type": "select", "name": fname, "label": flabel, "options": norm_opts})
            else:
                val = _safe_scalar_or(inp.get("value", ""), "")
                initial_form.setdefault(fname, val)
                node: dict[str, Any] = {"type": "input", "name": fname, "label": flabel}
                if inp.get("placeholder") is not None:
                    node["placeholder"] = _clean_single(inp["placeholder"], 256)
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
        for k in raw_kpis[:16]:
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

    cards_stack = {"type": "column", "children": option_cards}

    body_tab1: list[dict[str, Any]] = [
        *(
            [
                {
                    "type": "card",
                    "title": "Question",
                    "tone": "info",
                    "children": [{"type": "text", "content": _clean_multi(raw_input["question"], 4096), "interpolate": False}],
                }
            ]
            if raw_input.get("question")
            else []
        ),
        {"type": "row", "children": kpi_nodes},
        cards_stack,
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
        {"type": "card", "title": "Parameters", "tone": "accent", "gap": 1, "children": input_nodes},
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
            "title": _clean_single(raw_input.get("title") or "Decision Matrix", 256) or "Decision Matrix",
            "canvas_id": _safe_id(str(raw_input.get("title") or "decide"), "decide"),
            "view": "decide",
            **({"comments_to": to_agent} if to_agent != "chief" else {}),
            "subtitle": _clean_single(raw_input.get("subtitle") or f"{len(option_rows)} options", 256),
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
    if len(raw_findings) > MAX_SPEC_ITEMS:
        raise ValueError(f"audit input exceeds max findings limit ({MAX_SPEC_ITEMS}).")

    to_agent = validate_agent_name(cfg.get("to"), "chief")
    normalized: list[dict[str, Any]] = []
    for idx, f in enumerate(raw_findings):
        if not isinstance(f, dict):
            raise ValueError(f"audit finding[{idx}] must be an object.")
        sev_raw = _clean_single(f.get("severity") or f.get("sev") or "medium", 32).strip().lower() or "medium"
        rank = SEVERITY_ORDER.get(sev_raw, 5)
        sev_short = SEVERITY_SHORT.get(sev_raw, sev_raw.upper()[:4] or "MED")
        file_path = _clean_single(f.get("file") or f.get("path") or "", 512).strip()
        line_no = f.get("line")
        clean_line = _clean_single(line_no, 24).strip() if line_no is not None else ""
        loc = _clean_single(f.get("location") or "", 512).strip()
        if not loc:
            if file_path and clean_line:
                loc = f"{file_path}:{clean_line}"
            else:
                loc = file_path or "-"
        fid = _safe_id(str(f.get("id") or f"F-{idx + 1}"), f"F-{idx + 1}")
        title = _clean_single(f.get("title") or f.get("name") or f.get("rule") or fid, 512) or fid
        cwe = _clean_single(f.get("cwe") or "-", 64) or "-"
        summary = _clean_multi(f.get("summary") or f.get("description") or title, 4096)
        proof = _clean_multi(f.get("proof") or f.get("poc") or f.get("evidence") or "_No proof trace attached._", 32768)
        remediation = _clean_multi(
            f.get("remediation") or f.get("fix") or "Verify trust boundary and add regression test.",
            4096,
        )

        normalized.append(
            {
                "_rank": rank,
                "id": fid,
                "sev": sev_short,
                "severity": sev_raw,
                "title": title,
                "loc": loc,
                "file": file_path,
                "line": clean_line,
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

    target_label = _clean_single(cfg.get("target") or cfg.get("repo") or "", 128)
    id_col_width = max(6, min(12, max((len(r["id"]) for r in rows), default=6)))
    cwe_col_width = max(7, min(12, max((len(r["cwe"]) for r in rows), default=7)))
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
                    "interpolate": False,
                },
                {
                    "type": "kpi",
                    "label": "Target",
                    "value": _clip(target_label or "audit", 18),
                    "delta": "private triage",
                    "tone": "neutral",
                    "interpolate": False,
                },
            ],
        },
        {
            "type": "table",
            "id": "findings",
            "title": f"Findings ({len(rows)})",
            "columns": [
                {"key": "sev", "label": "Sev", "width": 5},
                {"key": "id", "label": "ID", "width": id_col_width, "hide_narrow": True},
                {"key": "title", "label": "Finding"},
                {"key": "loc", "label": "Location"},
                {"key": "cwe", "label": "CWE", "width": cwe_col_width, "hide_narrow": True},
            ],
            "rows": rows,
            "max_rows": 12,
        },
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

    default_title = f"Audit · {target_label}" if target_label else "Security Audit Triage"
    return apply_theme(
        {
            "title": _clean_single(cfg.get("title") or default_title, 256) or default_title,
            "canvas_id": _safe_id(target_label or "audit", "audit"),
            "view": "audit",
            **({"comments_to": to_agent} if to_agent != "chief" else {}),
            "subtitle": _clean_single(cfg.get("subtitle") or f"{len(rows)} findings · {crit_high} crit/high", 256),
            "badge": {"text": "AUDIT", "tone": top_tone},
            "initial_form": {"triage_note": _clean_multi(cfg.get("note") or "", 4096)},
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
        try:
            raw = stdin_read(MAX_INPUT_BYTES + 1)
        except TypeError:
            raw = stdin_read()
        if len(raw.encode("utf-8")) > MAX_INPUT_BYTES:
            raise ValueError(f"JSON stdin input exceeds {MAX_INPUT_BYTES} byte limit")
    else:
        path = Path(input_arg).expanduser()
        if not path.is_file():
            raise FileNotFoundError(f"Input JSON file not found: {path}")
        raw = _read_bounded_text(path, max_bytes=MAX_INPUT_BYTES, strict_utf8=True)
    try:
        return parse_strict_json(raw)
    except ValueError as exc:
        raise ValueError(f"Invalid JSON input: {exc}") from exc


TASKS_DB = Path.home() / "dev/workshop/data/db/todo.db"
TASK_SCOPES = ("all", "work", "personal")
TASK_LANES = ("my_hands", "approve_review", "blocked", "queued", "agents_active")


def resolve_tasks_cli(cli: str | Path | None = None) -> str | None:
    for override in (cli, os.environ.get("TASKS_CLI")):
        if override:
            candidate = Path(override).expanduser()
            if candidate.is_file() and os.access(candidate, os.X_OK):
                return str(candidate.absolute())
            if resolved := shutil.which(str(override)):
                return resolved
    return shutil.which(str(Path.home() / ".local/bin/tasks-cli")) or shutil.which("tasks-cli")


def _tasks_sqlite(path: Path, scope: str) -> dict[str, Any]:
    """Read one consistent snapshot. Never create, migrate or update a Tasks database."""
    if not path.is_file():
        return {"note": "No Tasks database yet."}
    with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True, timeout=2)) as db:
        db.row_factory = sqlite3.Row
        db.execute("BEGIN")
        if db.execute("PRAGMA user_version").fetchone()[0] < 2:
            return {"note": "Waiting for the Tasks V2 database."}
        tables = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}

        def rows(table: str) -> list[dict[str, Any]]:
            if table not in tables:
                return []
            query = f"SELECT * FROM {table}"
            params: tuple[str, ...] = ()
            if table == "gate_events":
                columns = {r[1] for r in db.execute("PRAGMA table_info(gate_events)")}
                if "created_at" in columns:
                    query += " WHERE date(created_at,'localtime') = date('now','localtime')"
                if scope != "all" and "task_id" in columns:
                    query += " AND" if "created_at" in columns else " WHERE"
                    query += " task_id IN (SELECT id FROM tasks WHERE scope=?)"
                    params = (scope,)
            return [dict(r) for r in db.execute(query, params)]

        data: dict[str, Any] = {lane: [] for lane in TASK_LANES}
        task_columns = {r[1] for r in db.execute("PRAGMA table_info(tasks)")}
        query = "SELECT * FROM tasks WHERE lane NOT IN ('done', 'dropped') AND (?='all' OR scope=?)"
        if "priority" in task_columns:
            query += " ORDER BY priority, id"
        noise: Counter[str] = Counter()
        counts: Counter[tuple[Any, str]] = Counter()
        for record in db.execute(query, (scope, scope)):
            task = dict(record)
            lane, status = task.get("lane"), task.get("status")
            if status in ("done", "dropped", "snoozed"):
                continue
            if lane == "noise_filtered":
                noise[task.get("filter_category") or "Other"] += 1
                continue
            if status == "blocked":
                lane = "blocked"
            elif lane == "agents_handling":
                lane = "agents_active"
            if lane in TASK_LANES:
                data[lane].append(task)
                counts[task.get("project_id"), lane] += 1
        if "completed_at" in task_columns:
            data["wins_today"] = db.execute(
                "SELECT count(*) FROM tasks WHERE lane='done' AND date(completed_at,'localtime')"
                " = date('now','localtime') AND (?='all' OR scope=?)",
                (scope, scope),
            ).fetchone()[0]
        data["projects"] = rows("projects")
        for project in data["projects"]:
            for key, lane in (
                ("hands", "my_hands"),
                ("approve", "approve_review"),
                ("agents", "agents_active"),
                ("blocked", "blocked"),
            ):
                project[key + "_count"] = counts[project["id"], lane]
        data["gate"] = {
            "connectors": rows("connectors"),
            "promoted_today": [
                event
                for event in rows("gate_events")
                if not event.get("undone") and event.get("to_lane") in (*TASK_LANES, "agents_handling")
            ],
            "noise_categories": dict(noise),
        }
        return data


def load_tasks_data(
    *, db: str | Path | None = None, cli: str | Path | None = None, scope: str = "all", input_arg: str | None = None
) -> dict[str, Any]:
    if scope not in TASK_SCOPES:
        raise ValueError("Invalid Tasks scope")
    if input_arg is not None:
        data = load_json_input_arg(input_arg, sys.stdin.isatty(), sys.stdin.read)
    elif binary := resolve_tasks_cli(cli):
        db_args = ["--db", str(Path(db).expanduser().absolute())] if db else []

        def request(*args: str) -> dict[str, Any]:
            code, out, err = _run_cmd([binary, *args, "--json", *db_args], timeout=6)
            if code or len(out.encode()) > MAX_INPUT_BYTES:
                raise ValueError(_clean_single(err, 256) or "Tasks snapshot unavailable")
            result = parse_strict_json(out)
            if not isinstance(result, dict):
                raise ValueError("Expected a Tasks JSON object")
            return result

        try:
            data = request("board", "--scope", scope)
        except (ValueError, OSError, subprocess.TimeoutExpired):
            data = {"note": "Tasks board unavailable. Check tasks-cli and the database."}
        else:
            try:
                data["gate"] = request("gate", "status")
            except (ValueError, OSError, subprocess.TimeoutExpired):
                pass  # Older CLIs only include gate_summary on the board.
    else:
        try:
            data = _tasks_sqlite(Path(db or TASKS_DB).expanduser(), scope)
        except sqlite3.Error:
            data = {"note": "Tasks database unavailable. Try again shortly."}

    if not isinstance(data, dict):
        raise ValueError("Expected a Tasks board JSON object")
    data["scope"] = scope
    for lane in (*TASK_LANES, "projects"):
        data[lane] = _task_rows(data.get(lane), scope)
    return data


def _task_rows(raw: Any, scope: str = "all") -> list[dict[str, Any]]:
    if not isinstance(raw, list):
        return []
    return [r for r in raw if isinstance(r, dict) and (scope == "all" or r.get("scope") == scope)]


def _task_count(value: Any, default: int = 0) -> int:
    return value if type(value) is int and 0 <= value <= 2**53 - 1 else default


def _task_text(raw: Any, *, multi: bool = False) -> str:
    text = _clean_multi(raw, 65536) if multi else _clean_single(raw)
    return text.replace("\u2014", "-")


def _task_table(key: str, title: str, columns: list[str], rows: list[dict[str, Any]]) -> dict[str, Any]:
    return {"type": "table", "id": key, "title": title, "columns": columns, "rows": rows}


def _gate_tables(data: dict[str, Any]) -> list[dict[str, Any]]:
    gate = {}
    for source in (data, data.get("gate_summary"), data.get("gate")):
        if isinstance(source, dict):
            gate.update(source)
    connectors = [
        {
            "label": _task_text(c.get("label") or c.get("id") or c.get("source_type")),
            "status": _task_text(c.get("status") or "unknown").upper(),
            "detail": _task_text(c.get("detail")),
        }
        for c in _task_rows(gate.get("connectors"))
    ]
    today = gate.get("promoted_today")
    events = today if isinstance(today, list) else gate.get("promoted", gate.get("gate_events"))
    promoted = [
        {
            "route": _task_text(e.get("source_type") or e.get("source")).upper()
            + " -> "
            + _task_text(e.get("to_lane") or e.get("lane")).replace("_", " ").upper(),
            "title": _task_text(e.get("title")),
            "scope": _task_text(e.get("scope")),
        }
        for e in _task_rows(events)
        if not e.get("undone") and (not e.get("scope") or data.get("scope", "all") in ("all", e["scope"]))
    ]
    categories = gate.get("noise_categories", gate.get("noise", []))
    if isinstance(categories, dict):
        categories = [{"category": key, "count": n} for key, n in categories.items()]
    noise = [
        {
            "category": _task_text(c.get("category") or c.get("filter_category") or c.get("name")),
            "count": _task_count(c.get("count")),
        }
        for c in _task_rows(categories)
    ]
    total = _task_count(gate.get("noise_count"), sum(c["count"] for c in noise))
    ttl = _task_count(gate.get("ttl_days"), 14)
    return [
        _task_table("connectors", "CONNECTORS", ["label", "status", "detail"], connectors),
        _task_table("promoted", f"PROMOTED TODAY ({_task_count(today, len(promoted))})", ["route", "title"], promoted),
        _task_table("noise", f"AUTO-FILTERED NOISE ({total}) | TTL {ttl}d", ["category", "count"], noise),
    ]


def build_tasks_spec(data: dict[str, Any], *, theme: str | None = None) -> dict[str, Any]:
    """Use ordinary canvas tables, with inspect fields kept as non-displayed cells."""
    scope = data.get("scope", "all")
    if scope not in TASK_SCOPES:
        raise ValueError("Invalid Tasks scope")
    projects = []
    for project in _task_rows(data.get("projects"), scope):
        if project.get("status") in ("paused", "done"):
            continue
        row = {k: _task_text(project.get(k)) for k in ("id", "name", "scope", "status", "due_label")}
        pct = min(100, _task_count(project.get("progress_pct")))
        hands, approvals, agents = (_task_count(project.get(k + "_count")) for k in ("hands", "approve", "agents"))
        row["progress"] = "[" + "■" * (pct // 10) + "_" * (10 - pct // 10) + f"] {pct}%"
        row["counts"] = f"{hands} Hands | {approvals} Approve | {agents} Agent{'s' if agents != 1 else ''}"
        projects.append(row)
    names = {p["id"]: p["name"] for p in projects if p["id"]}
    board = []
    for lane, label in (("my_hands", "MY HANDS"), ("approve_review", "APPROVE"), ("blocked", "BLOCKED")):
        rows = []
        for task in _task_rows(data.get(lane), scope):
            task_id = _task_count(task.get("id"))
            if not task_id:
                raise ValueError("Task id must be a positive safe integer")
            item: dict[str, Any] = {
                k: _task_text(task.get(k))
                for k in (
                    "title",
                    "scope",
                    "source_type",
                    "due_label",
                    "claimed_by",
                    "blocked_host",
                )
            }
            item["id"] = task_id
            item["urgent"] = bool(task.get("urgent")) or item["due_label"].upper() == "TODAY"
            item["source"] = _task_text(task.get("source_url") or task.get("source_channel") or item["source_type"])
            item["excerpt"] = _task_text(task.get("source_excerpt") or task.get("description"), multi=True)
            pid = _task_text(task.get("project_id"))
            item["project"] = _task_text(task.get("project_name") or names.get(pid, pid))
            if lane == "approve_review":
                badges = task.get("proof_badges") or task.get("proof_badges_json")
                if isinstance(badges, str):
                    try:
                        badges = parse_strict_json(badges)
                    except ValueError:
                        badges = []
                proof = [_task_text(b) for b in badges if isinstance(b, str) and b] if isinstance(badges, list) else []
                summary = _task_text(task.get("proof_summary"))
                if re.search(r"\bPASS\b", summary) and not re.search(r"\bFAIL(?:ED)?\b", summary):
                    summary = "[PASS] " + summary.removeprefix("[PASS] ")
                item["receipt"] = "\n".join(f"[PASS] {b.removeprefix('[PASS] ')}" for b in proof[:100]) or summary
                item["diff_snippet"] = _task_text(task.get("diff_snippet"), multi=True)
                item["reply_draft"] = _task_text(task.get("reply_draft"), multi=True)
            if lane == "blocked":
                item["blocked_reason"] = _task_text(task.get("blocked_reason"), multi=True)
            rows.append(item)
        n = len(rows)
        title = f"{label} ({n})"
        if lane == "my_hands":
            title = f"{label} ({n}/5) [" + "■" * min(n, 5) + "_" * max(0, 5 - n) + "]"
        board.append(_task_table(lane, title, ["title", "source_type", "due_label"], rows))
    return apply_theme(
        {
            "view": "tasks",
            "title": "REX-CANVAS // TASKS",
            "subtitle": _task_text(data.get("note")),
            "initial_form": {"scope": scope, "wins_today": _task_count(data.get("wins_today"))},
            "tabs": [
                {"id": "board", "label": "Board", "body": board},
                {
                    "id": "projects",
                    "label": "Projects",
                    "body": [
                        _task_table("projects", "PROJECTS", ["name", "scope", "status", "progress", "counts"], projects)
                    ],
                },
                {"id": "gate", "label": "Gate", "body": _gate_tables(data)},
            ],
            "footer": "[j/k] move  [x] done  [a] approve  [h] hand to agent  [c] copy  [p] projects  [g] gate",
        },
        theme or "slate",
    )
