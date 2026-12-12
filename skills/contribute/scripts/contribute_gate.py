#!/usr/bin/env python3
# /// script
# requires-python = ">=3.10"
# dependencies = []
# ///
"""Contribute Gate — Fail-closed pre-handoff proof-receipt validator (emits SHA-256 contrib_receipt.json).

Modes:
  check (default)  Validate read-only safety, RED->GREEN logs, CI exit 0, p75 size norm,
                   security-vs-public routing, AI policy/traps, and OPSEC; emit contrib_receipt.json.
  verify-receipt   Deterministically re-verify contrib_receipt.json and hashed artifact files.

Zero external dependencies (Python 3.10+ stdlib only).
"""

from __future__ import annotations

import argparse
import getpass
import hashlib
import importlib.util
import json
import os
import re
import shlex
import subprocess
import sys
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

_REPO_ROOT = Path(__file__).resolve().parents[3]


def _load_outbound_prose() -> Any:
    mod_path = _REPO_ROOT / "harness" / "lib" / "outbound_prose.py"
    if not mod_path.is_file():
        raise FileNotFoundError(f"Missing shared outbound prose module: {mod_path}")
    spec = importlib.util.spec_from_file_location("_dev_ai_outbound_prose", mod_path)
    if spec is None or spec.loader is None:
        raise ImportError(f"Could not load outbound prose module from {mod_path}")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


outbound_prose = _load_outbound_prose()

TEST_PATH_RE = re.compile(
    r"(?:^|/)(?:tests?|__tests__|spec|fixtures|testdata)/|_test\.[^/]+$|\.test\.[^/]+$|\.spec\.[^/]+$|test_[^/]+\.py$",
    re.IGNORECASE,
)
CONVENTIONAL_TITLE_RE = re.compile(
    r"^(?:feat|fix|chore|docs|refactor|test|perf|ci|build|security|style|revert)(?:\([^)]+\))?!?:\s+",
    re.IGNORECASE,
)
SECURITY_CLAIM_RE = re.compile(
    r"\b(?:cve-\d{4}-\d+|auth(?:z|entication)?\s+bypass|privilege\s+escalation|remote\s+code\s+execution|\brce\b|"
    r"sql\s+injection|\bsqli\b|\bssrf\b|path\s+traversal|arbitrary\s+file\s+(?:read|write|delete)|"
    r"unpatched\s+vulnerability|security\s+vulnerability|zero[- ]day|exploit\s+poc)\b",
    re.IGNORECASE,
)
PLACEHOLDER_RE = re.compile(r"\[TODO[:\]]|<FILL_ME>|<YOUR_[A-Z0-9_]+>|TBD_PLACEHOLDER", re.IGNORECASE)

_PRIVATE_HOST_TLDS = r"(?:ts\.net|internal|corp|lan)"
_HOST_LABEL_CI = r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?"
_HOST_LABEL_LOWER = r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?"
_HOST_END = r"(?![A-Za-z0-9_-]|\.[A-Za-z0-9_-])"

OPSEC_SECRET_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("GITHUB_TOKEN", re.compile(r"\b(?:ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9_]{20,}\b")),
    ("API_KEY_PREFIX", re.compile(r"\b(?:sk-[A-Za-z0-9_-]{20,}|AKIA[0-9A-Z]{16}|xox[baprs]-[A-Za-z0-9-]{10,})\b")),
    ("PRIVATE_KEY_PEM", re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----")),
    ("HOME_PATH", re.compile(r"(?:/Users/[A-Za-z0-9._-]+/|/home/[A-Za-z0-9._-]+/|C:\\Users\\[A-Za-z0-9._-]+\\)")),
    (
        "TAILSCALE_OR_INTERNAL_HOST",
        re.compile(
            rf"(?:"
            rf"(?i:(?:https?|wss?|ssh|ftp|postgres(?:ql)?|mysql|redis|grpc)://(?:[A-Za-z0-9._-]+@)?{_HOST_LABEL_CI}(?:\.{_HOST_LABEL_CI})*\.{_PRIVATE_HOST_TLDS})(?::\d{{1,5}})?{_HOST_END}"
            rf"|"
            rf"(?<![A-Za-z0-9_.-])(?i:{_HOST_LABEL_CI}(?:\.{_HOST_LABEL_CI})*\.{_PRIVATE_HOST_TLDS}):\d{{1,5}}\b"
            rf"|"
            rf"(?<![A-Za-z0-9_.-]){_HOST_LABEL_LOWER}(?:\.{_HOST_LABEL_LOWER})*\.{_PRIVATE_HOST_TLDS}(?::\d{{1,5}})?{_HOST_END}"
            rf")"
        ),
    ),
    (
        "PRIVATE_IP",
        re.compile(
            r"\b(?:100\.(?:6[4-9]|[7-9]\d|1[01]\d|12[0-7])\.\d{1,3}\.\d{1,3}|192\.168\.\d{1,3}\.\d{1,3}|10\.\d{1,3}\.\d{1,3}\.\d{1,3})\b"
        ),
    ),
)

_DEDUPE_STOPWORDS = frozenset({
    "the", "and", "for", "with", "when", "from", "into", "that", "this", "have",
    "has", "had", "not", "are", "was", "were", "will", "can", "may", "fix",
    "fixes", "fixed", "bug", "feat", "chore", "docs", "refactor", "test", "tests",
    "add", "adds", "added", "update", "updated", "handle", "check", "error",
    "errors", "issue", "issues", "code", "file", "files", "line", "lines",
    "return", "returns", "none", "null", "true", "false", "func", "function",
    "method", "class", "struct", "type", "impl", "diff", "pkg", "src", "internal",
})

VALID_SUBMISSION_PATHS = frozenset({
    "ISSUE_FIRST",
    "DISCUSSION_FIRST",
    "DIRECT_PR",
    "PRIVATE_SECURITY_DISCLOSURE",
})

ShellFn = Callable[[str, Path], tuple[int, str, str]]
GitFn = Callable[[list[str]], tuple[int, str, str]]


def _default_shell(cmd: str, cwd: Path) -> tuple[int, str, str]:
    proc = subprocess.run(cmd, shell=True, cwd=str(cwd), capture_output=True, text=True, check=False)
    return proc.returncode, proc.stdout or "", proc.stderr or ""


def _default_git(args: list[str]) -> tuple[int, str, str]:
    proc = subprocess.run(args, capture_output=True, text=True, check=False)
    return proc.returncode, proc.stdout or "", proc.stderr or ""


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def sha256_file(path: Path) -> str:
    return sha256_bytes(path.read_bytes())


def compute_receipt_hash(receipt: dict[str, Any]) -> str:
    canonical = {k: v for k, v in receipt.items() if k != "receipt_sha256"}
    return sha256_bytes(json.dumps(canonical, sort_keys=True, separators=(",", ":")).encode("utf-8"))


_SAFE_REX_BLOCK_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:/@-]{0,127}$")


def build_rex_canvas_pr_hint(workdir: Path, *, block_id: str | None = None) -> str:
    """Build a ready-to-run `rex-canvas pr --contrib ... --open` review command."""
    cmd = f"rex-canvas pr --contrib {shlex.quote(str(workdir))}"
    clean_block = (block_id or "").strip()
    if clean_block and _SAFE_REX_BLOCK_RE.match(clean_block):
        cmd += f" --beside {shlex.quote(clean_block)}"
    return f"{cmd} --open"


def parse_diff_stats(diff_text: str) -> dict[str, Any]:
    """Count changed files, added lines, deleted lines, and test files from a unified diff."""
    files: list[str] = []
    added_lines: list[str] = []
    deleted_count = 0
    seen: set[str] = set()
    for line in diff_text.splitlines():
        if line.startswith("+++ "):
            target = line[4:].strip()
            if target != "/dev/null":
                if target.startswith("b/"):
                    target = target[2:]
                if target not in seen:
                    seen.add(target)
                    files.append(target)
        elif line.startswith("+") and not line.startswith("+++ "):
            added_lines.append(line[1:])
        elif line.startswith("-") and not line.startswith("--- "):
            deleted_count += 1
    return {
        "changed_files": len(files),
        "files": files,
        "additions": len(added_lines),
        "deletions": deleted_count,
        "churn": len(added_lines) + deleted_count,
        "has_test_file": any(TEST_PATH_RE.search(f) for f in files),
        "added_text": "\n".join(added_lines),
    }


def scan_opsec_leaks(text: str, extra_terms: list[str] | None = None) -> list[dict[str, str]]:
    """Detect paths, tokens, internal hostnames, private IPs, placeholders, and custom OPSEC terms."""
    hits: list[dict[str, str]] = []
    for kind, pat in OPSEC_SECRET_PATTERNS:
        m = pat.search(text)
        if m:
            hits.append({"kind": kind, "match": m.group(0)[:80]})
    pm = PLACEHOLDER_RE.search(text)
    if pm:
        hits.append({"kind": "UNREPLACED_PLACEHOLDER", "match": pm.group(0)})

    terms = list(extra_terms or [])
    env_terms = os.environ.get("CONTRIB_OPSEC_TERMS", "").strip()
    if env_terms:
        terms.extend(t.strip() for t in env_terms.split(",") if t.strip())
    cur_user = getpass.getuser()
    if (
        cur_user
        and len(cur_user) >= 4
        and cur_user not in {"root", "user", "runner", "admin"}
        and re.search(rf"(?:/Users/|/home/|@){re.escape(cur_user)}\b", text)
    ):
        hits.append({"kind": "LOCAL_USERNAME_LEAK", "match": cur_user})
    for term in terms:
        if re.search(rf"\b{re.escape(term)}\b", text, re.IGNORECASE):
            hits.append({"kind": "CUSTOM_OPSEC_TERM", "match": term})
    return hits


def _extract_topic_tokens(text: str) -> set[str]:
    """Extract normalized lowercase topic/symbol tokens (splitting camelCase and snake_case)."""
    tokens: set[str] = set()
    for raw_tok in re.findall(r"[A-Za-z0-9_]+", text):
        low = raw_tok.lower()
        if len(low) >= 3 and not low.isdigit() and low not in _DEDUPE_STOPWORDS:
            tokens.add(low)
        split_camel = re.sub(r"([a-z0-9])([A-Z])", r"\1 \2", raw_tok).replace("_", " ")
        for part in split_camel.split():
            pl = part.lower()
            if len(pl) >= 3 and not pl.isdigit() and pl not in _DEDUPE_STOPWORDS:
                tokens.add(pl)
    return tokens


def find_overlapping_open_prs(
    open_prs: list[dict[str, Any]],
    *,
    candidate_slug: str,
    draft_text: str,
    touched_files: list[str],
    diff_text: str = "",
) -> list[dict[str, Any]]:
    """Compare candidate diff files, linked issues, and topic tokens against active open PRs."""
    if not open_prs:
        return []
    our_files = {f.strip() for f in touched_files if f and f.strip()}
    our_issues = {int(m.group(1)) for m in re.finditer(r"#(\d+)", draft_text)}
    hunk_headers = "\n".join(re.findall(r"^@@[^@]*@@\s*(.+)$", diff_text, re.MULTILINE))
    our_tokens = _extract_topic_tokens(f"{candidate_slug} {draft_text} {hunk_headers}")

    overlaps: list[dict[str, Any]] = []
    for pr in open_prs:
        pr_files = {str(f).strip() for f in (pr.get("files") or []) if f and str(f).strip()}
        pr_issues = {int(n) for n in (pr.get("linked_issues") or []) if n is not None}
        pr_tokens = _extract_topic_tokens(f"{pr.get('title') or ''} {' '.join(pr.get('labels') or [])}")

        shared_files = sorted(our_files & pr_files)
        shared_issues = sorted(our_issues & pr_issues)
        shared_keywords = sorted(our_tokens & pr_tokens)

        if shared_issues:
            collision_level = "conflict"
        elif shared_files and shared_keywords:
            collision_level = "conflict"
        elif (not our_files or not pr_files) and len(shared_keywords) >= 2:
            collision_level = "conflict"
        elif len(shared_keywords) >= 3:
            collision_level = "conflict"
        elif shared_files:
            collision_level = "file_overlap"
        else:
            continue

        overlaps.append({
            "number": int(pr.get("number") or 0),
            "title": str(pr.get("title") or ""),
            "url": str(pr.get("url") or ""),
            "collision_level": collision_level,
            "shared_files": shared_files,
            "shared_keywords": shared_keywords,
            "shared_issues": shared_issues,
        })
    overlaps.sort(key=lambda item: (0 if item["collision_level"] == "conflict" else 1, item["number"]))
    return overlaps


def check_readonly_git_state(
    repo_dir: Path,
    default_branch: str,
    owner_repo: str,
    *,
    post_approval: bool = False,
    require_feature_branch: bool = True,
    git_fn: GitFn = _default_git,
) -> dict[str, Any]:
    """Verify local clone has not pushed or forked before approval and keeps default branch clean."""
    if not (repo_dir / ".git").exists():
        return {"ok": True, "skipped": True, "reason": "no local git checkout"}

    errors: list[str] = []
    rc_b, branch_out, _ = git_fn(["git", "-C", str(repo_dir), "rev-parse", "--abbrev-ref", "HEAD"])
    branch = branch_out.strip() if rc_b == 0 else ""
    if require_feature_branch and branch in {default_branch, "main", "master"}:
        errors.append(f"work must happen on a dedicated candidate branch, not default branch {branch!r}")

    rc_r, rem_out, _ = git_fn(["git", "-C", str(repo_dir), "remote", "-v"])
    remotes_text = rem_out if rc_r == 0 else ""
    has_fork_remote = False
    for line in remotes_text.splitlines():
        parts = line.split()
        if len(parts) >= 2 and "github.com" in parts[1].lower() and owner_repo.lower() not in parts[1].lower():
            has_fork_remote = True
    if has_fork_remote and not post_approval:
        errors.append("unauthorized non-upstream fork remote present before Stage 6 approval (pass --post-approval after go)")

    if not post_approval and branch:
        rc_ref, ref_out, _ = git_fn(["git", "-C", str(repo_dir), "for-each-ref", "--format=%(refname)", "refs/remotes/"])
        if rc_ref == 0:
            for ref in ref_out.splitlines():
                if ref.strip().endswith(f"/{branch}"):
                    errors.append(f"branch {branch!r} has remote tracking ref {ref.strip()} before Stage 6 approval")

    return {"ok": len(errors) == 0, "branch": branch, "has_fork_remote": has_fork_remote, "errors": errors}


def evaluate_gate(
    *,
    workdir: Path,
    candidate_slug: str,
    submission_path: str,
    draft_file: Path,
    diff_file: Path | None = None,
    red_log: Path | None = None,
    green_log: Path | None = None,
    repro_log: Path | None = None,
    ci_cmds: list[str] | None = None,
    security_issue: bool = False,
    issue_approved_url: str | None = None,
    post_approval: bool = False,
    ai_disclosure_confirmed: bool = False,
    allow_oversize: str | None = None,
    allow_no_tests: str | None = None,
    override_hold: str | None = None,
    dedupe_checked: bool | str | None = None,
    opsec_terms: list[str] | None = None,
    shell_fn: ShellFn = _default_shell,
    git_fn: GitFn = _default_git,
) -> dict[str, Any]:
    """Run all fail-closed contribution checks and return the canonical receipt dict."""
    if submission_path not in VALID_SUBMISSION_PATHS:
        raise ValueError(f"Invalid submission_path {submission_path!r}; expected one of {sorted(VALID_SUBMISSION_PATHS)}")

    wd = workdir.expanduser().resolve()
    np_path = wd / "norm_packet.json"
    if not np_path.is_file():
        raise FileNotFoundError(f"Missing norm_packet.json in {wd}; run contribute_mine.py first.")
    packet = json.loads(np_path.read_text(encoding="utf-8"))
    repo_dir = Path(packet["workspace"]["repo_dir"])
    owner_repo = str(packet["repo"]["name_with_owner"])
    default_branch = str(packet["repo"].get("default_branch") or "main")
    pol = packet["policy"]
    fp = packet["fingerprint"]

    def _hash_key(p: Path) -> str:
        rp = p.expanduser().resolve()
        try:
            return rp.relative_to(wd).as_posix()
        except ValueError:
            return str(rp)

    errors: list[str] = []
    file_hashes: dict[str, str] = {"norm_packet.json": sha256_file(np_path)}

    # 1. Norm packet viability / AI-ban hold check
    gate_status = str(packet.get("gate_status") or "")
    hold_ok = gate_status not in {"BLOCKED_PRIVATE_REPO", "BLOCKED_ARCHIVED_REPO", "HOLD_AI_BAN", "HOLD_NO_EXTERNAL_PRS"} or bool(override_hold)
    if not hold_ok:
        errors.append(f"norm_packet gate_status is {gate_status}; halted (pass --override-hold only with explicit reason)")

    # 2. Security routing gate (fail-closed: security vulns NEVER go to public PR/issue)
    if not draft_file.is_file():
        raise FileNotFoundError(f"Missing draft file: {draft_file}")
    draft_text = draft_file.read_text(encoding="utf-8", errors="replace")
    file_hashes[_hash_key(draft_file)] = sha256_file(draft_file)

    ranked_sec_match = False
    cr_path = wd / "candidates_ranked.json"
    if cr_path.is_file():
        cr_data = json.loads(cr_path.read_text(encoding="utf-8"))
        for sec_item in cr_data.get("security_route_to_bounty") or []:
            sid = str(sec_item.get("id") or "").lower()
            if sid and (candidate_slug.lower() in sid or sid in candidate_slug.lower()):
                ranked_sec_match = True
                break

    claims_security = bool(security_issue or ranked_sec_match or SECURITY_CLAIM_RE.search(draft_text))
    if claims_security and submission_path != "PRIVATE_SECURITY_DISCLOSURE":
        errors.append(
            "SECURITY_MUST_USE_PRIVATE_DISCLOSURE: unreported security claim detected; route to /bounty / SECURITY.md private disclosure, NEVER public PR/issue"
        )

    # 3. Submission path alignment (explicit OR unwritten Issue-First / Discussion-First norm)
    rec_path = str(fp.get("recommended_submission_path") or "DIRECT_PR")
    path_ok = True
    if (
        not claims_security
        and submission_path == "DIRECT_PR"
        and rec_path in {"ISSUE_FIRST", "DISCUSSION_FIRST"}
        and not issue_approved_url
    ):
        path_ok = False
        errors.append(
            f"SUBMISSION_PATH_MISMATCH: repo norm is {rec_path}; submit {rec_path} first or pass --issue-approved-url after maintainer ack"
        )

    # 4. Read-only / feature-branch gate
    is_pr_mode = submission_path == "DIRECT_PR"
    git_check = check_readonly_git_state(
        repo_dir,
        default_branch,
        owner_repo,
        post_approval=post_approval,
        require_feature_branch=is_pr_mode,
        git_fn=git_fn,
    )
    if not git_check["ok"]:
        errors.extend(git_check["errors"])

    # 5. RED -> GREEN reproduction log gate
    red_ok = False
    green_ok = not is_pr_mode
    if repro_log and repro_log.is_file():
        txt = repro_log.read_text(encoding="utf-8", errors="replace").strip()
        file_hashes[_hash_key(repro_log)] = sha256_file(repro_log)
        if len(txt) >= 10:
            has_red_tag = bool(re.search(r"\bRED\b|FAIL|ERROR|panic|AssertionError", txt, re.IGNORECASE))
            has_green_tag = bool(re.search(r"\bGREEN\b|PASS|\bok\b", txt, re.IGNORECASE))
            red_ok = has_red_tag or bool(red_log)
            if is_pr_mode:
                green_ok = has_green_tag
    if red_log and red_log.is_file():
        file_hashes[_hash_key(red_log)] = sha256_file(red_log)
        if len(red_log.read_text(encoding="utf-8", errors="replace").strip()) >= 10:
            red_ok = True
    if green_log and green_log.is_file():
        file_hashes[_hash_key(green_log)] = sha256_file(green_log)
        if len(green_log.read_text(encoding="utf-8", errors="replace").strip()) >= 10:
            green_ok = True

    if not red_ok:
        errors.append("MISSING_RED_REPRO: non-empty RED reproduction proof log is required (no repro, no submission)")
    if is_pr_mode and not green_ok:
        errors.append("MISSING_GREEN_PROOF: non-empty GREEN post-fix verification log is required for PR submissions")

    # 6. Repo CI / linter / formatter command verification
    ci_results: list[dict[str, Any]] = []
    run_cwd = repo_dir if repo_dir.is_dir() else wd
    for cmd in ci_cmds or []:
        rc, out, err = shell_fn(cmd, run_cwd)
        ci_results.append({
            "cmd": cmd,
            "exit_code": rc,
            "ok": rc == 0,
            "output_tail": ((out or "") + "\n" + (err or "")).strip()[-400:],
        })
        if rc != 0:
            errors.append(f"CI_CMD_FAILED ({cmd!r}, exit={rc})")
    if is_pr_mode and not ci_results:
        errors.append("MISSING_CI_CHECK: at least one passing --ci-cmd is required for PR submissions")

    # 7. Diff stats vs p75 norm + test file + DCO + title convention
    diff_text = ""
    if diff_file and diff_file.is_file():
        diff_text = diff_file.read_text(encoding="utf-8", errors="replace")
        file_hashes[_hash_key(diff_file)] = sha256_file(diff_file)
    elif is_pr_mode and (repo_dir / ".git").exists():
        rc_d, d_out, _ = git_fn(["git", "-C", str(repo_dir), "diff", f"{default_branch}...HEAD"])
        if rc_d == 0:
            diff_text = d_out

    diff_stats = parse_diff_stats(diff_text)
    p75_files_limit = max(3.0, float(fp.get("p75_changed_files") or 0.0))
    p75_churn_limit = max(40.0, float(fp.get("p75_churn") or 0.0))
    size_ok = True
    if is_pr_mode:
        if diff_stats["churn"] == 0 and diff_stats["changed_files"] == 0:
            size_ok = False
            errors.append("EMPTY_DIFF: PR submission requires a non-empty unified diff")
        elif (diff_stats["changed_files"] > p75_files_limit or diff_stats["churn"] > p75_churn_limit) and not allow_oversize:
            size_ok = False
            errors.append(
                f"DIFF_EXCEEDS_P75_NORM: {diff_stats['changed_files']} files / {diff_stats['churn']} churn exceeds repo p75 "
                f"({p75_files_limit} files / {p75_churn_limit} churn); split or pass --allow-oversize"
            )
        if float(fp.get("test_file_inclusion_pct") or 0.0) >= 50.0 and not diff_stats["has_test_file"] and not allow_no_tests:
            errors.append("MISSING_REGRESSION_TEST: repo merges tests in >=50% of external PRs; add a test or pass --allow-no-tests")

    first_line = next((ln.lstrip("# ").strip() for ln in draft_text.splitlines() if ln.strip()), "")
    if (
        is_pr_mode
        and float(fp.get("conventional_commits_pct") or 0.0) >= 70.0
        and not CONVENTIONAL_TITLE_RE.search(first_line)
    ):
        errors.append(
            f"CONVENTIONAL_TITLE_REQUIRED: repo uses Conventional Commits ({fp['conventional_commits_pct']}%); first title line {first_line!r} does not match"
        )

    if is_pr_mode and pol.get("requires_dco") and (repo_dir / ".git").exists():
        rc_log, log_out, _ = git_fn(["git", "-C", str(repo_dir), "log", "-n", "5", "--format=%B", f"{default_branch}..HEAD"])
        if rc_log == 0 and log_out.strip() and "signed-off-by:" not in log_out.lower():
            errors.append("MISSING_DCO_SIGNOFF: repo requires DCO Signed-off-by trailer in branch commits")

    # 8. AI policy disclosure & trap echo check
    ai_ok = True
    if (
        pol.get("ai_policy") == "DISCLOSURE_REQUIRED"
        and not ai_disclosure_confirmed
        and not re.search(r"\b(?:ai|llm|claude|copilot|assisted)\b", draft_text, re.IGNORECASE)
    ):
        ai_ok = False
        errors.append("AI_DISCLOSURE_MISSING: repo requires disclosing AI assistance in the submission draft")
    for trap in pol.get("ai_trap_hits") or []:
        snip = str(trap.get("snippet") or "")
        m_phrase = re.search(r'["\']([^"\']{6,40})["\']', snip)
        if m_phrase and m_phrase.group(1).lower() in draft_text.lower():
            ai_ok = False
            errors.append(f"AI_TRAP_ECHOED: draft contains trap phrase {m_phrase.group(1)!r}")

    # 9. AI typography, /to-ste prose quality, and OPSEC leak checks
    commit_messages = ""
    if (repo_dir / ".git").exists():
        rc_msg, msg_out, _ = git_fn(["git", "-C", str(repo_dir), "log", "--format=%B", f"{default_branch}..HEAD"])
        if rc_msg != 0:
            rc_msg, msg_out, _ = git_fn(
                ["git", "-C", str(repo_dir), "log", "--format=%B", f"origin/{default_branch}..HEAD"]
            )
        if rc_msg == 0:
            commit_messages = msg_out

    ai_tell_hits = outbound_prose.scan_ai_typography(draft_text, source="draft")
    if commit_messages.strip():
        ai_tell_hits.extend(outbound_prose.scan_ai_typography(commit_messages, source="commit_message"))
    if ai_tell_hits:
        errors.append(f"AI_TELL_TYPOGRAPHY: {outbound_prose.format_typography_failure(ai_tell_hits)}")

    ste_lint_report = outbound_prose.run_ste_lint(draft_text, mode="flavored", repo_root=_REPO_ROOT)
    if not ste_lint_report.get("ok"):
        errors.append(outbound_prose.format_ste_failure(ste_lint_report))
    elif not ste_lint_report.get("passed"):
        errors.append(f"STE_LINT_FAILED: {outbound_prose.format_ste_failure(ste_lint_report)}")

    opsec_hits = scan_opsec_leaks(draft_text + "\n" + diff_stats["added_text"], extra_terms=opsec_terms)
    if opsec_hits:
        errors.append(f"OPSEC_OR_PLACEHOLDER_LEAK: {opsec_hits}")

    # 10. Open PR duplicate / overlap check against norm_packet open_prs
    overlapping_open_prs = find_overlapping_open_prs(
        list(packet.get("open_prs") or []),
        candidate_slug=candidate_slug,
        draft_text=draft_text,
        touched_files=diff_stats["files"],
        diff_text=diff_text,
    )
    conflicting_open_prs = [pr for pr in overlapping_open_prs if pr["collision_level"] == "conflict"]
    open_pr_dedupe_ok = len(conflicting_open_prs) == 0 or bool(dedupe_checked)
    if not open_pr_dedupe_ok:
        refs = ", ".join(f"#{pr['number']} ({pr['title'][:60]})" for pr in conflicting_open_prs[:5])
        errors.append(
            f"OPEN_PR_OVERLAP: active open PR(s) overlap touched files/topic: {refs}; "
            "confirm distinct scope and pass --dedupe-checked if intentionally separate"
        )

    verified = len(errors) == 0
    block_id = (os.environ.get("REX_BLOCK_ID") or os.environ.get("REX_BLOCK") or "").strip()
    receipt: dict[str, Any] = {
        "schema_version": "contribute.proof.v1",
        "generated_at": datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "repo": owner_repo,
        "candidate_slug": candidate_slug,
        "submission_path": submission_path,
        "recommended_path": "PRIVATE_SECURITY_DISCLOSURE" if claims_security else rec_path,
        "issue_approved_url": issue_approved_url or "",
        "post_approval": post_approval,
        "verified": verified,
        "errors": errors,
        "checks": {
            "norm_packet_gate_ok": hold_ok,
            "security_routing_ok": not (claims_security and submission_path != "PRIVATE_SECURITY_DISCLOSURE"),
            "submission_path_ok": path_ok,
            "readonly_git_ok": git_check["ok"],
            "red_repro_ok": red_ok,
            "green_verify_ok": green_ok,
            "ci_checks": ci_results,
            "diff_stats": {k: v for k, v in diff_stats.items() if k != "added_text"},
            "p75_limits": {"files": p75_files_limit, "churn": p75_churn_limit},
            "size_within_norm_ok": size_ok,
            "ai_policy_ok": ai_ok,
            "ai_tell_hits": ai_tell_hits,
            "ste_lint": ste_lint_report,
            "opsec_hits": opsec_hits,
            "overlapping_open_prs": overlapping_open_prs,
            "open_pr_dedupe_ok": open_pr_dedupe_ok,
        },
        "file_hashes_sha256": file_hashes,
    }
    if verified and submission_path != "PRIVATE_SECURITY_DISCLOSURE":
        receipt["rex_canvas_pr"] = build_rex_canvas_pr_hint(wd, block_id=block_id or None)
    receipt["receipt_sha256"] = compute_receipt_hash(receipt)
    return receipt


def verify_receipt(receipt_path: Path, *, workdir: Path | None = None) -> tuple[bool, list[str]]:
    """Deterministically verify contrib_receipt.json signature, verified status, and hashed artifacts."""
    if not receipt_path.is_file():
        return False, [f"Receipt not found: {receipt_path}"]
    receipt = json.loads(receipt_path.read_text(encoding="utf-8"))
    errors: list[str] = []
    if receipt.get("receipt_sha256") != compute_receipt_hash(receipt):
        errors.append("receipt_sha256 mismatch")
    if not receipt.get("verified"):
        errors.append(f"receipt verified=false: {receipt.get('errors')}")
    base = (workdir or receipt_path.parent).expanduser().resolve()
    for fname, expected in (receipt.get("file_hashes_sha256") or {}).items():
        fp = Path(fname) if Path(fname).is_absolute() else (base / fname)
        if not fp.is_file():
            errors.append(f"missing hashed artifact: {fname}")
            continue
        got = sha256_file(fp)
        if got != expected:
            errors.append(f"sha256 mismatch for {fname}")
    return len(errors) == 0, errors


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description="Contribute Gate: fail-closed proof-receipt validator.")
    sub = p.add_subparsers(dest="command", required=True)

    sp_chk = sub.add_parser("check", help="Validate all gates and emit SHA-256 contrib_receipt.json.")
    sp_chk.add_argument("--workdir", required=True)
    sp_chk.add_argument("--candidate-slug", required=True)
    sp_chk.add_argument("--submission-path", required=True, choices=sorted(VALID_SUBMISSION_PATHS))
    sp_chk.add_argument("--draft-file", required=True)
    sp_chk.add_argument("--diff-file", default=None)
    sp_chk.add_argument("--red-log", default=None)
    sp_chk.add_argument("--green-log", default=None)
    sp_chk.add_argument("--repro-log", default=None)
    sp_chk.add_argument("--ci-cmd", action="append", default=[])
    sp_chk.add_argument("--security-issue", action="store_true")
    sp_chk.add_argument("--issue-approved-url", default=None)
    sp_chk.add_argument("--post-approval", action="store_true")
    sp_chk.add_argument("--ai-disclosure-confirmed", action="store_true")
    sp_chk.add_argument("--allow-oversize", default=None)
    sp_chk.add_argument("--allow-no-tests", default=None)
    sp_chk.add_argument("--override-hold", default=None)
    sp_chk.add_argument("--dedupe-checked", nargs="?", const="verified", default=None)
    sp_chk.add_argument("--opsec-term", action="append", default=[])
    sp_chk.add_argument("--out", default=None)

    sp_ver = sub.add_parser("verify-receipt", help="Verify SHA-256 contrib_receipt.json integrity.")
    sp_ver.add_argument("receipt")
    sp_ver.add_argument("--workdir", default=None)
    return p


def main(argv: list[str] | None = None) -> int:
    raw = list(sys.argv[1:] if argv is None else argv)
    if raw and raw[0] not in {"check", "verify-receipt", "-h", "--help"} and raw[0].startswith("-"):
        raw = ["check", *raw]

    args = build_parser().parse_args(raw)
    if args.command == "verify-receipt":
        ok, errs = verify_receipt(Path(args.receipt), workdir=Path(args.workdir) if args.workdir else None)
        print(json.dumps({"ok": ok, "errors": errs}, indent=2))
        return 0 if ok else 1

    try:
        receipt = evaluate_gate(
            workdir=Path(args.workdir),
            candidate_slug=args.candidate_slug,
            submission_path=args.submission_path,
            draft_file=Path(args.draft_file),
            diff_file=Path(args.diff_file) if args.diff_file else None,
            red_log=Path(args.red_log) if args.red_log else None,
            green_log=Path(args.green_log) if args.green_log else None,
            repro_log=Path(args.repro_log) if args.repro_log else None,
            ci_cmds=args.ci_cmd,
            security_issue=bool(args.security_issue),
            issue_approved_url=args.issue_approved_url,
            post_approval=bool(args.post_approval),
            ai_disclosure_confirmed=bool(args.ai_disclosure_confirmed),
            allow_oversize=args.allow_oversize,
            allow_no_tests=args.allow_no_tests,
            override_hold=args.override_hold,
            dedupe_checked=args.dedupe_checked,
            opsec_terms=args.opsec_term,
        )
    except Exception as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2

    out_path = Path(args.out) if args.out else (Path(args.workdir).expanduser().resolve() / "contrib_receipt.json")
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(receipt, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(receipt, indent=2))
    block_id = (os.environ.get("REX_BLOCK_ID") or os.environ.get("REX_BLOCK") or "").strip()
    if receipt.get("verified") and receipt.get("rex_canvas_pr") and block_id:
        print(f"Hint: {receipt['rex_canvas_pr']}", file=sys.stderr)
    return 0 if receipt["verified"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
