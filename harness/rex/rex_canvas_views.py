from __future__ import annotations

import functools
from importlib import import_module
import os
import re
import shutil
import sqlite3 as sqlite3
import stat
import subprocess
import sys
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

# SourceFileLoader may load this file without adding its directory to sys.path.
if (_script_dir := str(Path(__file__).resolve().parent)) not in sys.path:
    sys.path.insert(0, _script_dir)

from rex_safety import (
    FORBIDDEN_IDENT_KEYS,
    parse_strict_json,
    strip_terminal_escapes,
)

MAX_INPUT_BYTES = 4 * 1024 * 1024
MAX_TABLE_ROWS = 2000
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
    if theme is None:
        return spec
    clean = str(theme).strip().lower()
    if not clean:
        return spec
    if clean not in VALID_THEMES:
        raise ValueError(f"Unsupported theme '{theme}' (expected pattern26 or slate).")
    return {**spec, "theme": clean}


def _clean_single(raw: Any, max_len: int = 4096) -> str:
    cleaned = strip_terminal_escapes(raw, single_line=True)
    return cleaned[:max_len] if len(cleaned) > max_len else cleaned


def _clean_multi(raw: Any, max_len: int = 524_288) -> str:
    cleaned = strip_terminal_escapes(raw, single_line=False)
    return cleaned[:max_len] if len(cleaned) > max_len else cleaned


def _neutralize_templates(raw: str) -> str:
    # Longer runs contain overlapping template delimiters.
    return re.sub(r"(?<=\{)(?=\{)|(?<=\})(?=\})", " ", raw)


def validate_gh_repo(repo: str) -> str:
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
    clean = _clean_single(raw, 128).strip()
    if not clean:
        return default
    if clean.startswith("-") or re.search(r"\s", clean):
        raise ValueError(f"Invalid agent recipient '{clean}'")
    return clean


def read_bounded_text(path: Path, *, max_bytes: int = MAX_INPUT_BYTES, strict_utf8: bool = True) -> str:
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


_read_bounded_text = read_bounded_text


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


def load_json_input_arg(input_arg: str | None, stdin_isatty: bool, stdin_read: Any) -> Any:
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
        raw = read_bounded_text(path, max_bytes=MAX_INPUT_BYTES, strict_utf8=True)
    try:
        return parse_strict_json(raw)
    except ValueError as exc:
        raise ValueError(f"Invalid JSON input: {exc}") from exc



Node = dict[str, Any]


def _field(value: Any, fallback: str, limit: int) -> str:
    return _clean_single(value or fallback, limit).strip() or fallback


def _text(content: str, **attrs: Any) -> Node:
    return {"type": "text", "content": content, **attrs}


def _row(*children: Node) -> Node:
    return {"type": "row", "children": list(children)}


def _card(title: str, children: list[Node], **attrs: Any) -> Node:
    return {"type": "card", "title": title, **attrs, "children": children}


def _kpi(label: str, value: Any, delta: str, tone: str, **attrs: Any) -> Node:
    return {"type": "kpi", "label": label, "value": value, "delta": delta, "tone": tone, **attrs}


def _button(label: str, action: Node, **attrs: Any) -> Node:
    return {"type": "button", "label": label, **attrs, "action": action}


def _bus_button(label: str, tone: str, to: str, state: str, **fields: Any) -> Node:
    return _button(label, {"type": "rex_bus", "to": to, "state": state, **fields}, tone=tone)


def _column(key: str, label: str, **attrs: Any) -> Node:
    return {"key": key, "label": label, **attrs}


def _width(rows: list[Node], key: str, minimum: int, maximum: int) -> int:
    longest = max((len(row[key]) for row in rows), default=minimum)
    return max(minimum, min(maximum, longest))


def _table(key: str, title: str, columns: list[Node], rows: list[Node], max_rows: int = 14) -> Node:
    return {"type": "table", "id": key, "title": title, "columns": columns, "rows": rows, "max_rows": max_rows}


def _tab(key: str, label: str, body: list[Node], count: int | None = None) -> Node:
    badge = {"badge": str(count)} if count is not None else {}
    return {"id": key, "label": label, **badge, "body": body}


# Lazy re-exports let each domain import the shared primitives independently.
_DOMAINS = {
    "rex_canvas_pr": (
        "parse_unified_diff_files", "load_pr_from_github", "load_pr_from_local_git",
        "load_pr_from_contrib", "load_pr_data", "build_pr_spec",
    ),
    "rex_canvas_ops": (
        "build_approve_spec", "load_fleet_data", "build_fleet_spec", "build_decide_spec", "build_audit_spec",
    ),
    "rex_canvas_tasks": ("TASKS_DB", "TASK_LANES", "TASK_SCOPES", "resolve_tasks_cli", "load_tasks_data", "build_tasks_spec"),
}


_SELF_MODULE = sys.modules.get(__name__)


def _wrap_domain_fn(fn: Any, domain_mod: Any) -> Any:
    @functools.wraps(fn)
    def _bound(*args: Any, **kwargs: Any) -> Any:
        prev = getattr(domain_mod, "_bound_views", None)
        domain_mod._bound_views = _SELF_MODULE or sys.modules.get(__name__)
        try:
            return fn(*args, **kwargs)
        finally:
            domain_mod._bound_views = prev

    return _bound


def __getattr__(name: str) -> Any:
    for module, exports in _DOMAINS.items():
        if name in exports:
            domain_mod = import_module(module)
            value = getattr(domain_mod, name)
            if callable(value):
                value = _wrap_domain_fn(value, domain_mod)
            globals()[name] = value
            return value
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
