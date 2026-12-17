#!/usr/bin/env python3
"""PreToolUse guardrail for the `chief` orchestrator agent.

Reads Antigravity PreToolUse camelCase JSON from stdin and writes a JSON
decision to stdout:
- `run_command`: always deny (redirect to `worker` subagent)
- edit_file / write_file: block flight-board.md and restrict drafts to
  artifactDirectoryPath, <workspace>/tmp/ or /tmp/
- invoke_subagent: redirect repeated development on one repo to Rex or Kairos
- all other tools: allow
"""

from __future__ import annotations

import fcntl
import hashlib
import importlib.util
import json
import os
import re
import sys
import time
from pathlib import Path
from typing import Any

_REPO_ROOT = Path(__file__).resolve().parents[3]


def _load_outbound_lint() -> Any:
    mod_path = _REPO_ROOT / "skills" / "draft" / "scripts" / "outbound_lint.py"
    if not mod_path.is_file():
        raise FileNotFoundError(f"Missing outbound linter: {mod_path}")
    spec = importlib.util.spec_from_file_location("_dev_ai_outbound_lint", mod_path)
    if spec is None or spec.loader is None:
        raise ImportError(f"Could not load outbound linter from {mod_path}")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


outbound_lint = _load_outbound_lint()
outbound_prose = outbound_lint.outbound_prose

RUN_COMMAND_DENY_REASON = (
    "Chief mode never runs shell commands inline. "
    "Dispatch a `worker` subagent via `invoke_subagent` and return control immediately."
)
EDIT_FILE_DENY_REASON = (
    "Chief mode only edits artifacts, `<workspace>/tmp/`, or `/tmp/`. "
    "Dispatch a `worker` subagent via `invoke_subagent` for project file edits."
)
WRITE_FILE_DENY_REASON = (
    "Chief mode only writes to artifacts, `<workspace>/tmp/`, or `/tmp/`. "
    "Dispatch a `worker` subagent via `invoke_subagent` for project file writes."
)


def _resolve_dir(raw: str) -> Path:
    return Path(os.path.expanduser(raw)).resolve(strict=False)


def _is_subagent_transcript(transcript_path: Any) -> bool:
    """Return True if the transcript clearly belongs to a spawned subagent.

    Defends against the edge case where a parent agent's hook is inherited by a
    child subagent trajectory. Fails closed (returns False) whenever the
    transcript path is absent, unreadable, or ambiguous.
    """
    if not isinstance(transcript_path, str) or not transcript_path.strip():
        return False
    path = Path(os.path.expanduser(transcript_path))
    if not path.is_file():
        return False
    try:
        with path.open("r", encoding="utf-8") as handle:
            first_line = handle.readline()
        if not first_line:
            return False
        entry = json.loads(first_line)
    except (OSError, json.JSONDecodeError, ValueError):
        return False
    if not isinstance(entry, dict):
        return False
    if entry.get("step_index") != 0 or entry.get("type") != "SYSTEM_MESSAGE":
        return False
    content = entry.get("content")
    return isinstance(content, str) and "[Message]" in content and "sender=" in content


def _resolve_artifact_dir(payload: dict[str, Any]) -> Path | None:
    artifact_dir = payload.get("artifactDirectoryPath")
    if isinstance(artifact_dir, str) and artifact_dir.strip():
        return _resolve_dir(artifact_dir)
    return None


def _tmp_write_roots(payload: dict[str, Any]) -> list[Path]:
    roots: list[Path] = [_resolve_dir("/tmp")]
    workspace_paths = payload.get("workspacePaths")
    if isinstance(workspace_paths, list):
        for ws in workspace_paths:
            if isinstance(ws, str) and ws.strip():
                roots.append((_resolve_dir(ws) / "tmp").resolve(strict=False))
    return roots


def _allowed_write_roots(payload: dict[str, Any]) -> list[Path]:
    roots = _tmp_write_roots(payload)
    artifact_dir = _resolve_artifact_dir(payload)
    if artifact_dir is not None:
        roots.append(artifact_dir)
    return roots


def _resolve_target_path(raw_path: str, payload: dict[str, Any]) -> Path | None:
    expanded = Path(os.path.expanduser(raw_path))
    if expanded.is_absolute():
        return expanded.resolve(strict=False)

    base: str | None = None
    cwd = payload.get("cwd")
    if isinstance(cwd, str) and cwd.strip():
        base = cwd
    else:
        workspace_paths = payload.get("workspacePaths")
        if isinstance(workspace_paths, list):
            for ws in workspace_paths:
                if isinstance(ws, str) and ws.strip():
                    base = ws
                    break
    if base is None:
        return None
    return (_resolve_dir(base) / expanded).resolve(strict=False)


def _extract_candidate_text(name: str, args: dict[str, Any], target: Path) -> str | None:
    if name == "write_file":
        content = args.get("Content") if args.get("Content") is not None else args.get("content")
        if not isinstance(content, str):
            return None
        if args.get("Append") and target.is_file():
            existing = target.read_text(encoding="utf-8", errors="replace")
            sep = "\n" if existing and not existing.endswith("\n") else ""
            return existing + sep + content
        return content

    if name == "edit_file":
        replacement = args.get("Replacement") if args.get("Replacement") is not None else args.get("replacement")
        old_target = args.get("Target") if args.get("Target") is not None else args.get("target")
        if not isinstance(replacement, str):
            return None
        if target.is_file():
            existing = target.read_text(encoding="utf-8", errors="replace")
            if isinstance(old_target, str) and old_target and old_target in existing:
                return existing.replace(old_target, replacement)
        return replacement

    return None


def _validate_outbound_draft(
    name: str,
    args: dict[str, Any],
    target: Path,
    payload: dict[str, Any],
) -> str | None:
    route = outbound_prose.classify_outbound_channel(
        target,
        _tmp_write_roots(payload),
        artifact_dir=_resolve_artifact_dir(payload),
    )
    if route is None:
        return None

    text = _extract_candidate_text(name, args, target)
    if text is None:
        return None

    hint = f" Run `outbound-lint --channel {route}`." if route in outbound_lint.CHANNELS else ""
    hits = outbound_prose.scan_ai_typography(text)
    if hits:
        if hint:
            hint = f" OUTBOUND_LINT_FAILED.{hint}"
        return (
            f"AI_TELL_TYPOGRAPHY in outbound draft {target.name}: "
            f"{outbound_prose.format_typography_failure(hits)}. "
            "Rewrite prose outside code blocks using plain ASCII "
            "(- only in compounds/flags/bullets, commas, colons, parentheses, periods, straight quotes) "
            f"and zero clause-joining dashes.{hint}"
        )

    if route in outbound_lint.CHANNELS:
        result = outbound_lint.lint_text(text, channel=route, repo_root=_REPO_ROOT)
        issues = result["violations"]
        if result["ste"] and not result["ste"]["passed"]:
            hint += " Fix /to-ste violations or restore ste-lint.py."
    else:
        issues = outbound_lint.scan_ai_slop(text)
    if issues:
        details = " ".join(f"{v['rule']} (line {v['line']}): {v['message']}" for v in issues)
        return f"OUTBOUND_LINT_FAILED for {target.name}: {details}{hint}"

    if route == "technical":
        ste = outbound_prose.run_ste_lint(text, mode="flavored", repo_root=_REPO_ROOT)
        if not ste.get("ok"):
            return (
                f"Outbound technical draft {target.name} failed fail-closed /to-ste gate: "
                f"{outbound_prose.format_ste_failure(ste)}"
            )
        if not ste.get("passed"):
            return (
                f"STE_LINT_FAILED for outbound technical draft {target.name}: "
                f"{outbound_prose.format_ste_failure(ste)}. "
                "Run `/to-ste` (`ste-lint.py --mode flavored`, 0 offenders and em_dash=0) "
                "before staging outbound copy."
            )

    return None


KAIROS_URL = "http://127.0.0.1:8797"
DEV_LOOP_TTL = 1800.0
_REPO = re.compile(r"""(?:(?:/[^/\s"'\x60()\[\]]+)+|~)/dev/([A-Za-z0-9._-]+)""")
_REX_LAUNCH = re.compile(
    r"\brex-spawn-track\b(?![^;\n\x60]*--(?:status|peek)\b)|--tier(?:=|\s+)neon\b|--new-session\b"
)
_KAIROS_STEER = re.compile(
    r"\bkairos\b[:\s]+(?:(?:to|for|live)\s+)?(?:steer(?:ing)?|pin(?:ning)?|canvas|plane)\b"
    r"|\b(?:steer(?:ing)?|pin(?:ning)?|canvas|plane)\b[^.!?\n]{0,60}\bkairos\b",
    re.IGNORECASE,
)
_VERB = (
    r"\b(?:implement|build|edit|fix|refactor|patch|write|create|modify|update|change|add|"
    r"remove|delete|port|migrate|rewrite|wire|integrate|commit)\b"
)
_NEGATED = re.compile(
    rf"\b(?:do\s+not|don't|never|without)\s+{_VERB}"
    rf"(?:(?:\s+files)?\s*(?:,\s*(?:(?:and|or)\s+)?|(?:and|or)\s+){_VERB})*",
    re.IGNORECASE,
)
_CHECK_ARGUMENTS = re.compile(
    r"""(?:--(?:grep|format|pretty|match)(?:=|\s+)|-[km]\s+)(?:"[^"]*"|'[^']*'|\S+)|--[\w-]+"""
)
_INSPECTION_NOUNS = re.compile(
    r"\b(?:the|a|this|that|which|latest|last|recent|current|previous)\s+"
    r"(?:build|change|commit|edit|fix|patch|refactor|update)\b"
    r"|\bcommit\s+(?:hash|sha|message|history)\b|\bbuild\s+(?:logs?|status|results?)\b",
    re.IGNORECASE,
)


def _target_repo(prompt: str, payload: dict[str, Any]) -> str | None:
    match = _REPO.search(prompt)
    if match:
        return match.group(1).rstrip(".") or None
    if re.search(r"\btmp/|\bartifacts\b", prompt, re.IGNORECASE):
        return None
    workspaces = payload.get("workspacePaths")
    if isinstance(workspaces, list):
        for path in workspaces:
            if isinstance(path, str) and (match := _REPO.search(path)):
                return match.group(1)
    return None


def _is_mutating(prompt: str) -> bool:
    intent = _CHECK_ARGUMENTS.sub(" ", prompt)
    intent = _NEGATED.sub(" ", intent)
    intent = _INSPECTION_NOUNS.sub(" ", intent)
    intent = re.sub(r"\bread-?only\b", "", intent, flags=re.IGNORECASE)
    return bool(re.search(_VERB, intent, re.IGNORECASE))


def _streak_count(entry: Any, repo: str, now: float) -> int:
    if not isinstance(entry, dict) or entry.get("repo") != repo:
        return 0
    updated = entry.get("updated_at")
    if not isinstance(updated, (float, int)) or not now - DEV_LOOP_TTL < updated <= now:
        return 0
    count = entry.get("count")
    return count if isinstance(count, int) and count > 0 else 0


def _record_dispatch(session: str, repo: str | None) -> bool:
    """Reserve one of two dispatches under lock, or clear this session on eject."""
    path = os.environ.get("CHIEF_GUARD_STATE_FILE")
    if not path:
        digest = hashlib.sha256(session.encode()).hexdigest()[:12]
        path = f"/tmp/chief-guard-devloop-{os.getuid()}-{digest}.json"

    fd = os.open(path, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "r+", encoding="utf-8") as handle:
        fcntl.flock(handle, fcntl.LOCK_EX)
        try:
            state = json.load(handle)
        except ValueError:
            state = {}
        if not isinstance(state, dict):
            state = {}

        if repo is None:
            state.pop(session, None)
        else:
            now = time.time()
            count = _streak_count(state.get(session), repo, now)
            if count >= 2:
                return False
            state[session] = {"repo": repo, "count": count + 1, "updated_at": now}

        handle.seek(0)
        json.dump(state, handle)
        handle.truncate()
        return True


def _dispatch_denial(args: dict[str, Any], payload: dict[str, Any]) -> str | None:
    agent = args.get("TypeName") or args.get("typeName") or args.get("type_name") or ""
    prompt = args.get("Prompt") or args.get("prompt") or ""
    if agent not in ("neon-lead", "worker") or not isinstance(prompt, str):
        return None

    session = str(payload.get("conversationId") or "default")
    without_urls = re.sub(r"https?://\S+", "", prompt, flags=re.IGNORECASE)
    # Repo and file names such as kairos, build or fix are not instructions.
    instructions = re.sub(r"""~?/[^\s"'\x60()\[\]]+""", " ", without_urls)
    eject = (
        _REX_LAUNCH.search(without_urls) or _KAIROS_STEER.search(instructions)
        or re.search(r"\b127\.0\.0\.1:8797\b", prompt)
    )
    repo = None if eject else _target_repo(without_urls, payload)
    if not eject and (not repo or not _is_mutating(instructions)):
        return None
    try:
        if _record_dispatch(session, repo):
            return None
    except OSError:
        if eject:
            return None
        return f"Cannot update Chief's dev-loop state. Launch an isolated Rex session or steer via Kairos ({KAIROS_URL})."
    return (
        f"Dev-loop auto-eject: 2 consecutive mutating dispatches already ran on repo '{repo}'. "
        f"Launch a Glass-Box Neon Rex track in the project session (rex-spawn-track --tier neon --anchor {repo}) "
        f"or steer via Kairos ({KAIROS_URL}) instead of turning Chief into an in-the-loop dev session."
    )


def _write_denial(name: str, args: dict[str, Any], payload: dict[str, Any]) -> str | None:
    denied = EDIT_FILE_DENY_REASON if name == "edit_file" else WRITE_FILE_DENY_REASON
    retired = f"flight-board.md is retired. Track runs in Kairos ({KAIROS_URL})."
    raw = args.get("Path") if args.get("Path") is not None else args.get("path")
    if not isinstance(raw, str) or not raw.strip():
        return denied
    if Path(raw).name == "flight-board.md":
        return retired
    target = _resolve_target_path(raw, payload)
    if target is None:
        return denied
    if target.name == "flight-board.md":
        return retired
    if not any(target != root and target.is_relative_to(root) for root in _allowed_write_roots(payload)):
        return denied
    return _validate_outbound_draft(name, args, target, payload)


def evaluate(payload: dict[str, Any]) -> dict[str, str]:
    """Evaluate a PreToolUse hook payload and return a decision dict."""
    if _is_subagent_transcript(payload.get("transcriptPath")):
        return {"decision": "allow"}

    tool_call = payload.get("toolCall")
    if not isinstance(tool_call, dict):
        return {"decision": "allow"}

    name = tool_call.get("name")
    if not isinstance(name, str):
        return {"decision": "allow"}

    if name == "run_command":
        return {"decision": "deny", "reason": RUN_COMMAND_DENY_REASON}

    args = tool_call.get("args")
    if not isinstance(args, dict):
        args = {}
    if name == "invoke_subagent":
        reason = _dispatch_denial(args, payload)
    elif name in {"edit_file", "write_file"}:
        reason = _write_denial(name, args, payload)
    else:
        return {"decision": "allow"}

    return {"decision": "deny", "reason": reason} if reason else {"decision": "allow"}


def main() -> int:
    try:
        raw = sys.stdin.read()
        payload = json.loads(raw)
        if not isinstance(payload, dict):
            raise ValueError("Payload must be a JSON object")
    except (json.JSONDecodeError, ValueError):
        result = {
            "decision": "deny",
            "reason": "Invalid PreToolUse hook payload.",
        }
    else:
        result = evaluate(payload)

    sys.stdout.write(json.dumps(result) + "\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
