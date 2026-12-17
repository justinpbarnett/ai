from __future__ import annotations

import importlib.machinery
import importlib.util
import os
import re
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path
from types import ModuleType
from typing import Any

_REX_DIR = Path(__file__).resolve().parent
if str(_REX_DIR) not in sys.path:
    sys.path.insert(0, str(_REX_DIR))

import rex_safety  # noqa: E402

STATE_PRIORITY = {"blocked": 0, "error": 1, "done": 2, "working": 3, "idle": 4, "": 5}


def block_key(value: str) -> str:
    return value.strip().lower().removeprefix("block:")


def state_dir() -> Path:
    base = os.environ.get("XDG_STATE_HOME") or str(Path.home() / ".local" / "state")
    path = Path(base) / "rex"
    path.mkdir(parents=True, exist_ok=True)
    return path


def load_sibling(
    module_name: str, script_name: str, *, cache: dict[str, ModuleType] | None = None
) -> ModuleType:
    if cache is not None and module_name in cache:
        return cache[module_name]
    module = sys.modules.get(module_name)
    if module is None:
        loader = importlib.machinery.SourceFileLoader(module_name, str(_REX_DIR / script_name))
        spec = importlib.util.spec_from_loader(module_name, loader)
        if spec is None:
            raise ImportError(f"Cannot load {script_name}")
        module = importlib.util.module_from_spec(spec)
        sys.modules[module_name] = module
        loaded = False
        try:
            loader.exec_module(module)
            loaded = True
        finally:
            if not loaded:
                sys.modules.pop(module_name, None)
    if cache is not None:
        cache[module_name] = module
    return module


def rex_run(
    args: list[str], *, timeout: int = 12, rex_bin_fn: Callable[[], str] = rex_safety.rex_bin
) -> str:
    proc = subprocess.run([rex_bin_fn(), *args], text=True, capture_output=True, timeout=timeout, check=False)
    if proc.returncode != 0:
        raise RuntimeError(proc.stderr.strip() or proc.stdout.strip() or f"rex {' '.join(args)} failed")
    return proc.stdout


def rex_json(
    args: list[str], *, timeout: int = 12, rex_bin_fn: Callable[[], str] = rex_safety.rex_bin
) -> Any:
    raw = rex_run(args, timeout=timeout, rex_bin_fn=rex_bin_fn)
    return rex_safety.parse_strict_json(raw) if raw.strip() else {}


PROMPT_SETTLE_SECONDS = 1.5
PROMPT_CAPTURE_LINES = 40
_RULE_RE = re.compile(r"^\s*[─━═\-⎯_]{10,}\s*$")
_PROMPT_LINE_RE = re.compile("^\\s*([>\u276f])(.*)$")
_FOOTER_RE = re.compile(r"^\s*(?:\? for shortcuts|esc to cancel|●|○|└|⎿|auto\s*·|shift\+tab|ctrl\+)", re.IGNORECASE)
_ACTIVE_WORKING_FOOTER_RE = re.compile(r"\besc to (?:cancel|interrupt)\b", re.IGNORECASE)


def _boxed_failure_reason(inner: list[str], first_p: int, top_i: int) -> str | None:
    if top_i >= 0 and any(ln.strip() for ln in inner[:first_p]):
        return "prompt_has_text"
    if any(ln.strip() for ln in inner[first_p + 1 :]):
        return "prompt_multiline_draft"
    match = _PROMPT_LINE_RE.match(inner[first_p])
    if match and match.group(2).strip():
        return "prompt_has_text"
    return None


def _has_unexpected_footer(tail: list[str]) -> bool:
    return any(ln.strip() and not (_RULE_RE.match(ln) or _FOOTER_RE.match(ln)) for ln in tail)


def _check_boxed_prompt(window: list[str], working: bool) -> tuple[bool, str, str] | None:
    rule_idxs = [i for i, ln in enumerate(window) if _RULE_RE.match(ln)]
    # A tall draft can leave only its bottom rule in the capture.
    if len(rule_idxs) == 1:
        rule_idxs.insert(0, -1)
    for pos in range(len(rule_idxs) - 1, 0, -1):
        top_i, bot_i = rule_idxs[pos - 1], rule_idxs[pos]
        inner = window[top_i + 1 : bot_i]
        first_p = next((i for i, ln in enumerate(inner) if _PROMPT_LINE_RE.match(ln)), None)
        if first_p is None:
            continue
        if fail := _boxed_failure_reason(inner, first_p, top_i):
            return (False, fail, "")
        if top_i < 0:
            break  # A partial box cannot establish an empty prompt.
        if working:
            return (False, "tui_working", "")
        if _has_unexpected_footer(window[bot_i + 1 :]):
            return (False, "unexpected_prompt_footer", "")
        return (True, "empty_prompt", "\n".join(ln.rstrip() for ln in window[top_i : bot_i + 1]))
    return None


def _check_borderless_prompt(window: list[str], working: bool) -> tuple[bool, str, str]:
    # Borderless prompts may be followed by blank lines or recognized footers.
    idx = len(window) - 1
    while idx >= 0 and not _PROMPT_LINE_RE.match(window[idx]) and (
        not window[idx].strip() or _FOOTER_RE.match(window[idx]) or _ACTIVE_WORKING_FOOTER_RE.search(window[idx])
    ):
        idx -= 1
    bottom = window[idx] if idx >= 0 else ""
    match = _PROMPT_LINE_RE.match(bottom)
    if match and match.group(2).strip():
        return (False, "prompt_has_text", "")
    if working:
        return (False, "tui_working", "")
    if not match:
        return (False, "no_prompt_found", "")
    return (True, "empty_prompt", bottom.rstrip())


def analyze_prompt_lines(lines: list[str] | None) -> tuple[bool, str, str]:
    if lines is None or not any(ln.strip() for ln in lines):
        return (False, "capture_empty", "")
    window = list(lines[-PROMPT_CAPTURE_LINES:])
    non_empty_tail = [ln for ln in window if ln.strip()][-4:]
    working = any(_ACTIVE_WORKING_FOOTER_RE.search(ln) for ln in non_empty_tail)
    boxed = _check_boxed_prompt(window, working)
    return boxed if boxed is not None else _check_borderless_prompt(window, working)
