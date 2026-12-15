"""Shared anti-AI-tell typography and /to-ste validation for outbound prose.

Used by both `skills/contribute/scripts/contribute_gate.py` and
`harness/agents/chief/guard.py` so outbound public PRs, issues, advisories,
emails, and copyable drafts enforce the exact same fail-closed rules without
duplicating regexes or code-stripping logic.
"""

from __future__ import annotations

import os
import re
import sys
from pathlib import Path
from typing import Any

PROSE_EXTENSIONS = frozenset({"", ".md", ".markdown", ".txt", ".rst"})

_INLINE_CODE_RE = re.compile(r"(?<!`)(`+)(?!`)[^\n]*?(?<!`)\1(?!`)")
_MD_LINK_RE = re.compile(r"\[([^\]]+)\]\([^)\s]+\)")
_URL_RE = re.compile(r"https?://\S+")
_HR_RE = re.compile(r"^\s*[-*=_](?:\s*[-*=_]){2,}\s*$")
_TABLE_SEP_RE = re.compile(r"^\s*\|?(?:\s*:?-+:?\s*\|)+\s*:?-+:?\s*\|?\s*$")
_BULLET_PREFIX_RE = re.compile(
    r"^\s*(?:>\s*)*(?:(?:[-*+]|\d+[.)])\s+(?:\[[ xX]\]\s+)?|[-*+]\s*$)"
)
_TABLE_DASH_CELL_RE = re.compile(r"(?<=\|)\s*-{1,2}\s*(?=\||$)")
_PROSE_DASH_RE = re.compile(r"(?<=[ \t])--?(?=[ \t\r\n]|$)")

_UNICODE_TYPOGRAPHY_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("EM_DASH", re.compile(r"\u2014")),
    ("EN_DASH", re.compile(r"\u2013")),
    ("HORIZONTAL_BAR", re.compile(r"\u2015")),
    ("CURLY_QUOTE", re.compile(r"[\u201c\u201d\u2018\u2019]")),
    ("ELLIPSIS_CHAR", re.compile(r"\u2026")),
    ("NBSP", re.compile(r"\u00a0")),
)

_OUTBOUND_DIRS = frozenset({"oss-walkthrough", "outbound", "submissions", "drafts"})
_SOCIAL_TOKENS = frozenset({"tweet", "linkedin", "social", "dm", "xpost"})
_TECHNICAL_TOKENS = frozenset({
    "draft",
    "issue",
    "pr",
    "prbody",
    "advisory",
    "email",
    "comment",
    "reply",
    "bounty",
    "report",
    "jira",
    "ticket",
    "message",
    "outreach",
    "announcement",
    "changelog",
})
_TECHNICAL_SUBSTRINGS = (
    "draft",
    "issue",
    "pr_body",
    "pr-body",
    "prbody",
    "advisory",
    "email",
    "comment",
    "reply",
    "bounty",
    "jira",
    "ticket",
)


def strip_markdown_code(text: str, *, inline: str = " ", url: str = " ") -> str:
    """Preserve line numbers and optionally count inline spans and URLs as words."""
    out: list[str] = []
    in_fence = False
    fence_char = ""
    fence_len = 0

    for line in text.splitlines():
        if not in_fence:
            m = re.match(r"^\s*(`{3,})[^`]*$", line) or re.match(r"^\s*(~{3,}).*$", line)
            if m:
                in_fence = True
                fence_char = m.group(1)[0]
                fence_len = len(m.group(1))
                out.append("")
                continue
            out.append(line)
        elif re.match(rf"^\s*{re.escape(fence_char)}{{{fence_len},}}\s*$", line):
            in_fence = False
            fence_char = ""
            fence_len = 0
            out.append("")
        else:
            out.append("")

    stripped = "\n".join(out)
    stripped = _INLINE_CODE_RE.sub(inline, stripped)
    stripped = _MD_LINK_RE.sub(r"\1", stripped)
    return _URL_RE.sub(url, stripped)


def scan_ai_typography(text: str, *, source: str | None = None) -> list[dict[str, Any]]:
    """Detect Unicode em/en dashes, curly quotes, ellipsis, NBSP, and spaced prose dashes.

    Fenced code blocks, inline code spans, URLs, markdown bullets, horizontal rules,
    table dividers, compound hyphenated words, arrows, and CLI flags (`--flag`, `-v`)
    are preserved without false positives.
    """
    prose = strip_markdown_code(text)
    hits: list[dict[str, Any]] = []

    for number, line in enumerate(prose.splitlines(), 1):
        if not line.strip() or _HR_RE.match(line) or _TABLE_SEP_RE.match(line):
            continue
        snippet = line.strip()[:80]
        for kind, pat in _UNICODE_TYPOGRAPHY_PATTERNS:
            m = pat.search(line)
            if m:
                item = {"kind": kind, "match": m.group(0), "context": snippet, "line": number}
                if source:
                    item["source"] = source
                hits.append(item)

        prose_line = _BULLET_PREFIX_RE.sub("", line)
        prose_line = _TABLE_DASH_CELL_RE.sub(" ", prose_line)
        pm = _PROSE_DASH_RE.search(prose_line)
        if pm:
            item = {"kind": "PROSE_DASH_CLAUSE", "match": pm.group(0), "context": snippet, "line": number}
            if source:
                item["source"] = source
            hits.append(item)

    return hits


def find_ste_lint_script(repo_root: Path | None = None) -> Path | None:
    """Locate `ste-lint.py` from explicit env override, local skills, or home links."""
    env_override = os.environ.get("STE_LINT_SCRIPT", "").strip()
    if env_override:
        return Path(env_override).expanduser()

    candidates: list[Path] = []
    if repo_root is not None:
        candidates.append(repo_root / "skills" / "to-ste" / "scripts" / "ste-lint.py")
    home = Path.home()
    candidates.append(home / ".agents" / "skills" / "to-ste" / "scripts" / "ste-lint.py")
    candidates.append(home / ".claude" / "skills" / "to-ste" / "scripts" / "ste-lint.py")
    if repo_root is not None:
        candidates.append(
            repo_root.parent
            / "passion"
            / "tech-skills"
            / "plugins"
            / "general"
            / "skills"
            / "to-ste"
            / "scripts"
            / "ste-lint.py"
        )

    for candidate in candidates:
        if candidate.is_file():
            return candidate
    return None


def run_ste_lint(
    text: str,
    *,
    mode: str = "flavored",
    script_path: Path | None = None,
    repo_root: Path | None = None,
    timeout_seconds: float = 3.0,
) -> dict[str, Any]:
    """Run `ste-lint.py --mode <mode> --json` and fail closed on missing/failing output."""
    import json
    import subprocess

    resolved = script_path if script_path is not None else find_ste_lint_script(repo_root=repo_root)
    if resolved is None or not resolved.is_file():
        return {
            "ok": False,
            "passed": False,
            "error": f"ste-lint.py script not found ({resolved or 'no candidate path'})",
            "script": str(resolved) if resolved is not None else "",
        }

    try:
        proc = subprocess.run(
            [sys.executable, str(resolved), "--mode", mode, "--json"],
            input=text,
            text=True,
            capture_output=True,
            check=False,
            timeout=timeout_seconds,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        return {
            "ok": False,
            "passed": False,
            "error": f"ste-lint.py execution error: {exc}",
            "script": str(resolved),
        }

    if proc.returncode != 0:
        return {
            "ok": False,
            "passed": False,
            "error": f"ste-lint.py exited with {proc.returncode}: {(proc.stderr or '').strip()[:200]}",
            "script": str(resolved),
        }

    try:
        data = json.loads(proc.stdout)
    except json.JSONDecodeError as exc:
        return {
            "ok": False,
            "passed": False,
            "error": f"ste-lint.py returned invalid JSON: {exc}",
            "script": str(resolved),
        }
    if not isinstance(data, dict):
        return {
            "ok": False,
            "passed": False,
            "error": "ste-lint.py JSON payload must be an object",
            "script": str(resolved),
        }

    return summarize_ste(data, resolved, mode)


def summarize_ste(data: dict[str, Any], resolved: Path, mode: str) -> dict[str, Any]:
    """Give the CLI and in-process STE runners the same categories and samples."""
    em_dash = int(data.get("em_dash(slop-marker)", 0) or 0)
    total = int(data.get("total", 0) or 0)
    total_per100w = float(data.get("total_per100w", 0.0) or 0.0)
    raw_violations = data.get("violations")
    violations = raw_violations if isinstance(raw_violations, dict) else {}
    offenders = {k: int(val) for k, val in violations.items() if val}
    passed = em_dash == 0 and total == 0 and total_per100w == 0.0 and not offenders

    samples = {
        key: data[key]
        for key in (
            "sample_long",
            "sample_passive",
            "sample_contraction",
            "sample_marketing",
            "sample_banned",
            "sample_em_dash",
            "sample_curly_quote",
        )
        if data.get(key)
    }

    return {
        "ok": True,
        "passed": passed,
        "script": str(resolved),
        "mode": mode,
        "words": int(data.get("words", 0) or 0),
        "sentences": int(data.get("sentences", 0) or 0),
        "em_dash": em_dash,
        "total": total,
        "total_per100w": total_per100w,
        "offenders": offenders,
        "samples": samples,
    }


def classify_tmp_outbound_target(
    target: Path,
    tmp_roots: list[Path],
    artifact_dir: Path | None = None,
) -> str:
    """Classify a `tmp/` target as `'none'`, `'social'`, or `'technical'`.

    Files under `artifact_dir` and non-prose formats (JSON, YAML, diffs, logs, code)
    return `'none'`. Outbound technical drafts (`issue`, `pr_body`, `pr-*`, `draft`,
    `advisory`, `email`, `comment`, `reply`, `tmp/oss-walkthrough/*`, etc.) require
    both typography hygiene and `ste-lint.py --mode flavored`. Social/DM drafts
    (`x-post`, `tweet`, `linkedin`, `dm`, `post.md`) require strict typography hygiene.
    """
    if artifact_dir is not None and (target == artifact_dir or target.is_relative_to(artifact_dir)):
        return "none"

    matched_root: Path | None = None
    for root in tmp_roots:
        if target != root and target.is_relative_to(root):
            matched_root = root
            break
    if matched_root is None:
        return "none"

    if target.suffix.lower() not in PROSE_EXTENSIONS:
        return "none"

    rel = target.relative_to(matched_root)
    rel_dirs = {part.lower() for part in rel.parts[:-1]}
    raw_tokens = [tok for tok in re.split(r"[-_./\s]+", rel.with_suffix("").as_posix().lower()) if tok]
    tokens = [re.sub(r"\d+$", "", tok) or tok for tok in raw_tokens]
    token_set = set(tokens)
    stem_lower = target.stem.lower()

    has_x_post = any(
        tokens[i] == "x" and tokens[i + 1] == "post" for i in range(len(tokens) - 1)
    )
    is_release_note = any(
        tokens[i] == "release" and tokens[i + 1] in {"note", "notes"} for i in range(len(tokens) - 1)
    )

    if has_x_post or (token_set & _SOCIAL_TOKENS):
        return "social"

    if (
        (rel_dirs & _OUTBOUND_DIRS)
        or (token_set & _TECHNICAL_TOKENS)
        or any(sub in stem_lower for sub in _TECHNICAL_SUBSTRINGS)
        or stem_lower.startswith(("pr-", "pr_"))
        or is_release_note
    ):
        return "technical"

    if "post" in token_set and "mortem" not in token_set and not stem_lower.startswith(("post_", "post-run")):
        return "social"

    return "none"


def classify_outbound_channel(
    target: Path, tmp_roots: list[Path], artifact_dir: Path | None = None
) -> str | None:
    """Prefer the audience of a reply over the type of document it discusses."""
    if artifact_dir is not None and target.is_relative_to(artifact_dir):
        return None
    if target.suffix.lower() not in PROSE_EXTENSIONS:
        return None
    # A workspace may itself live under the system temporary directory.
    roots = (p for p in tmp_roots if target != p and target.is_relative_to(p))
    root = max(roots, key=lambda p: len(p.parts), default=None)
    if root is None:
        return None

    relative = target.relative_to(root).with_suffix("").as_posix().lower()
    tokens = {token.rstrip("0123456789") for token in re.split(r"[-_./\s]+", relative)}
    if tokens & {"comment", "reply"}:
        return "comment"
    if tokens & {"slack", "dm"}:
        return "slack"
    if tokens & {"email", "mail"}:
        return "email"
    if tokens & {"pr", "prbody"} or target.stem.lower().startswith(("pr-", "pr_")):
        return "pr"
    if tokens & {"ticket", "jira", "issue", "myissue"}:
        return "ticket"

    # Retain the existing social, technical and scratch-file conventions.
    kind = classify_tmp_outbound_target(target, [root], artifact_dir)
    return None if kind == "none" else kind


def format_typography_failure(hits: list[dict[str, Any]]) -> str:
    """Format a concise summary of AI typography hits for fail-closed error messages."""
    preview = "; ".join(f"{h['kind']} ({h['context']})" for h in hits[:4])
    extra = f" (+{len(hits) - 4} more)" if len(hits) > 4 else ""
    return f"{preview}{extra}"


def format_ste_failure(report: dict[str, Any]) -> str:
    """Format a concise human-readable failure summary from `run_ste_lint` output."""
    if not report.get("ok"):
        return f"STE_LINT_UNAVAILABLE: {report.get('error', 'unknown error')}"
    parts = [
        f"em_dash={report.get('em_dash', 0)}",
        f"total_per100w={report.get('total_per100w', 0.0)}",
    ]
    offenders = report.get("offenders") or {}
    if offenders:
        parts.append(f"offenders={offenders}")
    samples = report.get("samples") or {}
    if samples:
        parts.append(f"samples={samples}")
    return ", ".join(parts)
