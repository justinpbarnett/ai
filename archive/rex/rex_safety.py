"""Shared, standard-library-only input and output safeguards for Rex tools."""

from __future__ import annotations

import base64
import json
import os
import re
import shutil
import sys
import tempfile
from contextlib import suppress
from pathlib import Path
from typing import Any

__all__ = [
    "FORBIDDEN_IDENT_KEYS",
    "SAFE_CLI_TOKEN_RE",
    "atomic_write_text",
    "b64_utf8_clamped",
    "is_pid_alive",
    "parse_strict_json",
    "rex_bin",
    "safe_fence_block",
    "safe_json_loads",
    "sanitize_pty_line",
    "strip_terminal_escapes",
    "validate_cli_token",
    "validate_git_ref",
]

# Keep in sync with FORBIDDEN_KEYS in canvas/src/sanitize.ts.
FORBIDDEN_IDENT_KEYS = frozenset(
    {
        "eval",
        "exec",
        "command",
        "cmd",
        "shell",
        "script",
        "code",
        "handler",
        "onClick",
        "__proto__",
        "constructor",
        "prototype",
        "hasOwnProperty",
        "isPrototypeOf",
        "propertyIsEnumerable",
        "toLocaleString",
        "toString",
        "valueOf",
        "__defineGetter__",
        "__defineSetter__",
        "__lookupGetter__",
        "__lookupSetter__",
    }
)

_OSC_RE = re.compile(r"\x1b\][^\x07\x1b\x9c\r\n]*(?:\x07|\x1b\\|\x9c|(?=[\r\n])|$)")
_C1_OSC_RE = re.compile(r"\x9d[^\x07\x1b\x9c\r\n]*(?:\x07|\x1b\\|\x9c|(?=[\r\n])|$)")
_STRING_ESC_RE = re.compile(r"(?:\x1b[P_^X]|[\x90\x98\x9e\x9f]).*?(?:\x07|\x1b\\|\x9c|$)", re.DOTALL)
# Disjoint ECMA-48 parameter, intermediate and final bytes keep failed matches linear.
_CSI_RE = re.compile(r"(?:\x1b\[|\x9b)[\x30-\x3f]*[\x20-\x2f]*[\x40-\x7e]")
_ESC_SHORT_RE = re.compile(r"\x1b[ -/]*[0-~]")
_CONTROL_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f-\x9f]")
_BIDI_RE = re.compile(r"[\u061c\u200e\u200f\u202a-\u202e\u2066-\u2069]")
_LINE_SEP_RE = re.compile(r"\r\n|[\r\u2028\u2029]")
SAFE_CLI_TOKEN_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:/@-]{0,127}$")
_GIT_REF_RE = re.compile(r"[^:~^?*\[\\]+")


def strip_terminal_escapes(raw: Any, *, single_line: bool = False, keep_tabs: bool = False) -> str:
    """Remove terminal sequences and directional controls, normalizing line breaks."""
    if raw is None:
        return ""
    text = _LINE_SEP_RE.sub("\n", str(raw))
    for pattern in (_OSC_RE, _C1_OSC_RE, _STRING_ESC_RE, _CSI_RE, _ESC_SHORT_RE, _CONTROL_RE, _BIDI_RE):
        text = pattern.sub("", text)
    if single_line:
        return re.sub(r"[\n\t]+", " ", text)
    return text if keep_tabs else text.replace("\t", "  ")


def sanitize_pty_line(raw: Any, *, max_len: int | None = None) -> str:
    """Collapse a terminal message to one line before applying a character limit."""
    line = " ".join(strip_terminal_escapes(raw, single_line=True).split())
    return line if max_len is None else line[: max(0, max_len)]


def b64_utf8_clamped(text: str, max_bytes: int) -> str:
    """Encode a clean status line as ASCII base64 without splitting UTF-8 characters."""
    encoded = sanitize_pty_line(text).encode("utf-8")
    if len(encoded) > max_bytes:
        encoded = encoded[: max(0, max_bytes)].decode("utf-8", errors="ignore").rstrip().encode("utf-8")
    return base64.b64encode(encoded).decode("ascii")


def _reject_json_constant(val: str) -> Any:
    raise ValueError(f"Invalid JSON numeric constant '{val}' (NaN/Infinity disallowed)")


def parse_strict_json(raw_text: str) -> Any:
    """Parse JSON rejecting NaN/Infinity/-Infinity."""
    return json.loads(raw_text, parse_constant=_reject_json_constant)


def safe_json_loads(raw: Any, *, expected_type: type | tuple[type, ...] | None = None, default: Any = None) -> Any:
    """Return the fallback for malformed UTF-8, invalid JSON or an unexpected root type."""
    if not isinstance(raw, (str, bytes)):
        return default
    try:
        value = parse_strict_json(raw.decode("utf-8") if isinstance(raw, bytes) else raw)
    except (ValueError, TypeError, RecursionError):
        return default
    if expected_type is not None:
        types = expected_type if isinstance(expected_type, tuple) else (expected_type,)
        if isinstance(value, bool) and int in types and bool not in types:
            return default
        if not isinstance(value, types):
            return default
    return value


def is_pid_alive(pid: Any) -> bool:
    """Return true only for a positive PID the caller can signal."""
    if isinstance(pid, bool) or not isinstance(pid, int) or pid <= 0:
        return False
    try:
        os.kill(pid, 0)
    except (OSError, OverflowError):
        return False
    return True


def rex_bin() -> str:
    """Locate Rex using the explicit override, PATH, then the macOS server bundle."""
    override = os.environ.get("REX_BIN", "").strip()
    if override:
        return override
    found = shutil.which("rex")
    if found:
        return found
    bundled = (
        Path.home()
        / "Library/Application Support/com.superlogical.rex/RexServer/Versions/Current/Rex Server.app/Contents/MacOS/rex"
    )
    return str(bundled) if bundled.exists() else "rex"


def validate_cli_token(raw: Any, flag_name: str, *, pattern: re.Pattern[str] = SAFE_CLI_TOKEN_RE) -> str:
    """Reject option-like or hidden input even when a caller supplies a custom pattern."""
    if (
        not isinstance(raw, str)
        or not raw
        or raw.startswith("-")
        or re.search(r"\s", raw)
        or _CONTROL_RE.search(raw)
        or _BIDI_RE.search(raw)
        or not pattern.fullmatch(raw)
    ):
        raise ValueError(f"Invalid {flag_name} token")
    return raw


def validate_git_ref(raw: Any, flag_name: str) -> str:
    """Validate a branch or ref name for use as a single git argument."""
    ref = validate_cli_token(raw, flag_name, pattern=_GIT_REF_RE)
    if (
        ref == "@"
        or ".." in ref
        or "@{" in ref
        or ref.endswith(".")
        or any(not part or part.startswith(".") or part.endswith(".lock") for part in ref.split("/"))
    ):
        raise ValueError(f"Invalid {flag_name} ref")
    return ref


def _resolve_system_aliases(dest: Path) -> Path:
    abs_path = os.path.abspath(dest)
    if sys.platform == "darwin":
        for alias in (os.sep + "var", os.sep + "tmp"):
            if abs_path.startswith(alias + "/") and os.path.realpath(alias) == "/private" + alias:
                return Path("/private" + abs_path)
    return Path(abs_path)


def atomic_write_text(dest: Path, content: str, *, max_bytes: int = 4 * 1024 * 1024, mode: int = 0o600) -> None:
    """Replace a bounded UTF-8 file using a private temp file in the destination directory."""
    if len(content.encode("utf-8")) > max_bytes:
        raise ValueError(f"Payload exceeds {max_bytes} byte limit")
    dest = _resolve_system_aliases(dest)
    if dest.is_symlink() or any(parent.is_symlink() for parent in dest.parents):
        raise ValueError(f"Refusing symlink in destination path: {dest}")
    if dest.resolve(strict=False).parent != dest.parent.resolve(strict=False):
        raise ValueError(f"Destination escapes its parent: {dest}")
    if dest.is_dir():
        raise IsADirectoryError(f"Destination is a directory: {dest}")
    dest.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    tmp: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=dest.parent, delete=False) as handle:
            tmp = Path(handle.name)
            handle.write(content)
            handle.flush()
            os.fsync(handle.fileno())
        os.chmod(tmp, mode)
        os.replace(tmp, dest)
        tmp = None
    finally:
        if tmp is not None:
            with suppress(OSError):
                tmp.unlink()


def safe_fence_block(lines: list[str]) -> tuple[str, list[str]]:
    """Choose a Markdown fence longer than every backtick run in the original lines."""
    longest = max((len(run) for line in lines for run in re.findall(r"`+", line)), default=0)
    return "`" * max(4, longest + 1), lines
