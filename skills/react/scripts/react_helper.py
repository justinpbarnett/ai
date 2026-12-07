#!/usr/bin/env python3
"""Generic, public-safe deterministic helper for the /react skill.

Zero third-party dependencies (Python 3 stdlib only). Dynamically discovers workspace
Taste files (`context/taste/*` or `context/voice.md`), reads Signal Radar alerts from
a local SQLite DB when `alert:<id>` is passed, fetches X/web context via read-only GET,
and runs deterministic format, banned-term, and OPSEC gates.

STRICT ZERO AUTO-POSTING: No write/publish social API calls exist in this script.
"""

from __future__ import annotations

import argparse
import html
import json
import re
import sqlite3
import sys
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable
from pathlib import Path
from typing import Any

_X_STATUS_RE = re.compile(
    r"https?://(?:www\.|mobile\.)?(?:x\.com|twitter\.com)/([A-Za-z0-9_]+)/status/(\d+)",
    re.IGNORECASE,
)
_ALERT_ID_RE = re.compile(r"^alert:(\d+)$", re.IGNORECASE)
_EMDASH_RE = re.compile(r"[\u2014\u2015]|(?<=\s)--(?=\s)")
_HASHTAG_RE = re.compile(r"(?:^|(?<=\s))#[A-Za-z][A-Za-z0-9_]{1,}\b")
_EMOJI_RE = re.compile(
    "["
    "\U0001f300-\U0001f5ff"
    "\U0001f600-\U0001f64f"
    "\U0001f680-\U0001f6ff"
    "\U0001f900-\U0001f9ff"
    "\U0001fa00-\U0001faff"
    "\u2600-\u27bf"
    "]+"
)
_THREAD_SEP_RE = re.compile(r"(?m)^[ \t]*---+[ \t]*$")
_TITLE_RE = re.compile(r"<title[^>]*>(.*?)</title>", re.IGNORECASE | re.DOTALL)
_TERM_LINE_RE = re.compile(r"^- \*\*(?P<term>[^*\n]+?)\*\*: (?P<definition>\S.*)$")

_GENERIC_OPSEC_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("local home path", re.compile(r"(?:/Users/[A-Za-z0-9._-]+/|/home/[A-Za-z0-9._-]+/)")),
    ("tailscale host", re.compile(r"\b[a-z0-9-]+\.tail[a-z0-9]+\.ts\.net\b", re.IGNORECASE)),
    (
        "private IP",
        re.compile(
            r"\b(?:100\.(?:6[4-9]|[7-9]\d|1[01]\d|12[0-7])\.\d{1,3}\.\d{1,3}|"
            r"192\.168\.\d{1,3}\.\d{1,3}|10\.\d{1,3}\.\d{1,3}\.\d{1,3})\b"
        ),
    ),
    (
        "CVE or embargo",
        re.compile(r"\b(?:CVE-\d{4}-\d{4,7}|embargoed\s+vuln(?:erability)?)\b", re.IGNORECASE),
    ),
    (
        "secret or API token",
        re.compile(
            r"\b(?:sk-[A-Za-z0-9_-]{20,}|ghp_[A-Za-z0-9]{20,}|gho_[A-Za-z0-9]{20,}|"
            r"AIza[0-9A-Za-z_-]{25,}|xox[baprs]-[A-Za-z0-9-]{15,}|AKIA[0-9A-Z]{16}|"
            r"\d{8,10}:[A-Za-z0-9_-]{35})\b"
        ),
    ),
)


def _default_http_get(url: str, timeout: float = 12.0) -> tuple[int, str]:
    parsed = urllib.parse.urlsplit(url)
    if parsed.scheme not in ("http", "https"):
        raise ValueError(f"Unsupported URL scheme: {parsed.scheme!r}")
    req = urllib.request.Request(
        url,
        headers={"User-Agent": "react-skill-helper/1.0 (read-only)"},
        method="GET",
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:  # noqa: S310
        body = resp.read(250_000).decode("utf-8", errors="replace")
        return int(resp.status), body


def load_alert_from_db(alert_id: int, workspace: Path) -> dict[str, Any]:
    db_path = workspace / "data" / "signal" / "signal.db"
    if not db_path.is_file():
        return {"ok": False, "error": f"Signal DB not found at {db_path}"}
    conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    try:
        row = conn.execute(
            """
            SELECT a.id AS alert_id, a.sent_at, i.url, i.author, i.title, i.content,
                   i.source_type, i.source_name, c.label, c.credibility,
                   c.wave_velocity, c.pillar_fit, c.composite_score,
                   c.summary_2line, c.fact_check, c.suggested_angle
            FROM alerts a
            JOIN items i ON i.id = a.item_id
            JOIN classifications c ON c.id = a.classification_id
            WHERE a.id = ?
            """,
            (alert_id,),
        ).fetchone()
        if not row:
            return {"ok": False, "error": f"Alert {alert_id} not found"}
        return {"ok": True, "kind": "signal_alert", **dict(row)}
    finally:
        conn.close()


def fetch_context(
    raw_input: str,
    *,
    workspace: Path,
    http_get: Callable[[str], tuple[int, str]] | None = None,
) -> dict[str, Any]:
    """Ingest context from an alert:<id>, X URL, generic web URL, or raw pasted text."""
    text = (raw_input or "").strip()
    if not text:
        return {"ok": False, "error": "empty input"}

    m_alert = _ALERT_ID_RE.match(text)
    if m_alert:
        return load_alert_from_db(int(m_alert.group(1)), workspace)

    fetcher = http_get or _default_http_get
    m_x = _X_STATUS_RE.match(text)
    if m_x:
        handle, status_id = m_x.group(1), m_x.group(2)
        api_url = f"https://api.fxtwitter.com/{handle}/status/{status_id}"
        try:
            status, body = fetcher(api_url)
            if status == 200:
                data = json.loads(body)
                tweet = data.get("tweet") or {}
                author = tweet.get("author") or {}
                return {
                    "ok": True,
                    "kind": "x_post",
                    "url": text,
                    "author": f"@{author.get('screen_name') or handle}",
                    "text": str(tweet.get("text") or ""),
                    "metrics": {
                        "likes": tweet.get("likes", 0),
                        "retweets": tweet.get("retweets", 0),
                        "replies": tweet.get("replies", 0),
                        "views": tweet.get("views", 0),
                    },
                    "created_at": tweet.get("created_at", ""),
                }
        except (urllib.error.URLError, ValueError, json.JSONDecodeError) as exc:
            return {"ok": False, "kind": "x_post", "url": text, "error": str(exc)}

    parsed = urllib.parse.urlsplit(text)
    if parsed.scheme in ("http", "https") and parsed.netloc:
        try:
            status, body = fetcher(text)
            title_m = _TITLE_RE.search(body)
            title = html.unescape(title_m.group(1).strip()) if title_m else text
            plain = re.sub(r"<script[\s\S]*?</script>|<style[\s\S]*?</style>|<[^>]+>", " ", body)
            snippet = " ".join(html.unescape(plain).split())[:1200]
            return {
                "ok": status < 400,
                "kind": "web_url",
                "url": text,
                "status": status,
                "title": title,
                "snippet": snippet,
            }
        except (urllib.error.URLError, ValueError) as exc:
            return {"ok": False, "kind": "web_url", "url": text, "error": str(exc)}

    return {"ok": True, "kind": "raw_text", "text": text}


def _parse_banned_terms(terminology_md: str) -> list[str]:
    banned: list[str] = []
    in_banned = False
    for line in terminology_md.splitlines():
        if line.startswith("## "):
            in_banned = line[3:].strip().lower() == "banned terms"
            continue
        if in_banned:
            m = _TERM_LINE_RE.match(line.strip())
            if m:
                banned.append(m.group("term").strip())
    return banned


def discover_workspace_taste(workspace: Path, *, topic: str = "") -> dict[str, Any]:
    """Dynamically load Taste files from the active workspace without hardcoding user data."""
    taste_dir = workspace / "context" / "taste"
    voice_path = workspace / "context" / "voice.md"
    result: dict[str, Any] = {
        "workspace": str(workspace),
        "has_taste_dir": taste_dir.is_dir(),
        "files_loaded": [],
        "vision": "",
        "terminology": "",
        "banned_terms": [],
        "expertise": "",
        "memory_raw": "",
        "voice": "",
    }

    if taste_dir.is_dir():
        for fname, key in (
            ("brand-vision.md", "vision"),
            ("terminology.md", "terminology"),
            ("expertise.md", "expertise"),
            ("memory.yaml", "memory_raw"),
        ):
            fpath = taste_dir / fname
            if fpath.is_file():
                content = fpath.read_text(encoding="utf-8")
                result[key] = content
                result["files_loaded"].append(str(fpath.relative_to(workspace)))
        if result["terminology"]:
            result["banned_terms"] = _parse_banned_terms(result["terminology"])

    if voice_path.is_file():
        result["voice"] = voice_path.read_text(encoding="utf-8")
        result["files_loaded"].append(str(voice_path.relative_to(workspace)))

    result["topic"] = topic
    return result


def _load_workspace_opsec_scanner(workspace: Path):
    """Optionally load workspace-specific opsec.py if present, alongside generic checks."""
    opsec_script = workspace / "data" / "signal" / "scripts" / "opsec.py"
    if not opsec_script.is_file():
        return None
    import importlib.util

    spec = importlib.util.spec_from_file_location("workspace_opsec", str(opsec_script))
    if not spec or not spec.loader:
        return None
    mod = importlib.util.module_from_spec(spec)
    sys.modules["workspace_opsec"] = mod
    spec.loader.exec_module(mod)
    return mod


def gate_draft(
    text: str,
    *,
    workspace: Path,
    fmt: str = "quote",
) -> dict[str, Any]:
    """Deterministically gate a reaction draft against format caps, Taste banned terms, and OPSEC."""
    cleaned = (text or "").strip()
    fails: list[str] = []
    warns: list[str] = []
    stats: dict[str, Any] = {"format": fmt, "total_chars": len(cleaned)}

    if not cleaned:
        return {"ok": False, "fails": ["empty draft"], "warns": [], "stats": stats}

    # 1. Format sizing checks
    if fmt == "post":
        if len(cleaned) > 280:
            fails.append(f"post exceeds 280 chars ({len(cleaned)} chars)")
    elif fmt == "quote":
        if len(cleaned) > 900:
            fails.append(f"quote-repost exceeds 900 chars ({len(cleaned)} chars)")
        first_block = re.split(r"\n\s*\n", cleaned, maxsplit=1)[0].strip()
        stats["fold_chars"] = len(first_block)
        if len(first_block) > 240:
            warns.append(f"opening block is {len(first_block)} chars (keep <= 240 above 'Show more')")
    elif fmt == "thread":
        posts = [p.strip() for p in _THREAD_SEP_RE.split(cleaned) if p.strip()]
        stats["post_count"] = len(posts)
        stats["post_chars"] = [len(p) for p in posts]
        if len(posts) < 3 or len(posts) > 7:
            warns.append(f"thread has {len(posts)} posts (target 4-5 posts)")
        for idx, p in enumerate(posts, start=1):
            if len(p) > 280:
                fails.append(f"thread post {idx} exceeds 280 chars ({len(p)} chars)")
    elif fmt == "linkedin":
        first_block = re.split(r"\n\s*\n", cleaned, maxsplit=1)[0].strip()
        stats["fold_chars"] = len(first_block)
        if len(first_block) > 210:
            warns.append(f"LinkedIn opener is {len(first_block)} chars (keep <= 210 before '...see more')")
        if re.search(r"(?m)^\s*1/\d*\s", cleaned):
            fails.append("LinkedIn draft contains X thread numbering ('1/')")

    # 2. Voice hygiene
    no_code = re.sub(r"```[\s\S]*?```", "", cleaned)
    if _EMDASH_RE.search(no_code):
        fails.append("contains prohibited emdash (— or spaced --)")
    if _HASHTAG_RE.search(no_code):
        fails.append("contains prohibited hashtag(s)")
    if _EMOJI_RE.search(no_code):
        fails.append("contains prohibited emoji")

    # 3. Dynamic workspace Taste banned terms
    taste = discover_workspace_taste(workspace)
    for banned in taste["banned_terms"]:
        if re.search(rf"(?<!\w){re.escape(banned)}(?!\w)", no_code, re.IGNORECASE):
            fails.append(f"workspace terminology banned term found: {banned!r}")

    # 4. Generic + workspace OPSEC checks
    for kind, pat in _GENERIC_OPSEC_PATTERNS:
        if pat.search(cleaned):
            fails.append(f"OPSEC leak ({kind})")

    ws_opsec = _load_workspace_opsec_scanner(workspace)
    if ws_opsec is not None:
        for finding in ws_opsec.scan_opsec(cleaned):
            msg = f"workspace OPSEC [{finding.rule_id}]: {finding.match!r}"
            if msg not in fails:
                fails.append(msg)

    return {"ok": len(fails) == 0, "fails": fails, "warns": warns, "stats": stats}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Generic deterministic helper for /react skill")
    sub = parser.add_subparsers(dest="command", required=True)

    p_ctx = sub.add_parser("context", help="Pull context from URL, alert:<id>, or pasted text")
    p_ctx.add_argument("input")
    p_ctx.add_argument("--workspace", type=Path, default=Path.cwd())

    p_taste = sub.add_parser("taste", help="Discover and print workspace Taste files")
    p_taste.add_argument("--workspace", type=Path, default=Path.cwd())
    p_taste.add_argument("--topic", default="")

    p_gate = sub.add_parser("gate", help="Gate a reaction draft against format, Taste, and OPSEC")
    p_gate.add_argument("file", nargs="?")
    p_gate.add_argument("--workspace", type=Path, default=Path.cwd())
    p_gate.add_argument("--format", dest="fmt", choices=("quote", "post", "thread", "linkedin"), default="quote")

    args = parser.parse_args(argv)
    if args.command == "context":
        res = fetch_context(args.input, workspace=args.workspace)
        print(json.dumps(res, indent=2))
        return 0 if res.get("ok") else 1

    if args.command == "taste":
        res = discover_workspace_taste(args.workspace, topic=args.topic)
        print(json.dumps(res, indent=2))
        return 0

    if args.command == "gate":
        text = Path(args.file).read_text(encoding="utf-8") if args.file else sys.stdin.read()
        res = gate_draft(text, workspace=args.workspace, fmt=args.fmt)
        print(json.dumps(res, indent=2))
        return 0 if res["ok"] else 1

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
