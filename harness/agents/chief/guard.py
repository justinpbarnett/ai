#!/usr/bin/env python3
"""PreToolUse guardrail for the `chief` orchestrator agent.

Reads Antigravity PreToolUse camelCase JSON from stdin and writes a JSON
decision to stdout:
- `run_command`: always deny (redirect to `worker` subagent)
- `edit_file` / `write_file`: allow only inside `artifactDirectoryPath`,
  `<workspace>/tmp/`, or `/tmp/`; otherwise deny (redirect to `worker` subagent)
- all other tools: allow
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path
from typing import Any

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


def _allowed_write_roots(payload: dict[str, Any]) -> list[Path]:
    roots: list[Path] = [_resolve_dir("/tmp")]

    artifact_dir = payload.get("artifactDirectoryPath")
    if isinstance(artifact_dir, str) and artifact_dir.strip():
        roots.append(_resolve_dir(artifact_dir))

    workspace_paths = payload.get("workspacePaths")
    if isinstance(workspace_paths, list):
        for ws in workspace_paths:
            if isinstance(ws, str) and ws.strip():
                roots.append((_resolve_dir(ws) / "tmp").resolve(strict=False))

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


def _is_allowed_path(args: dict[str, Any], payload: dict[str, Any]) -> bool:
    raw_path = args.get("Path")
    if raw_path is None:
        raw_path = args.get("path")
    if not isinstance(raw_path, str) or not raw_path.strip():
        return False

    target = _resolve_target_path(raw_path, payload)
    if target is None:
        return False

    for root in _allowed_write_roots(payload):
        if target != root and target.is_relative_to(root):
            return True
    return False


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

    if name == "edit_file":
        args = tool_call.get("args")
        if isinstance(args, dict) and _is_allowed_path(args, payload):
            return {"decision": "allow"}
        return {"decision": "deny", "reason": EDIT_FILE_DENY_REASON}

    if name == "write_file":
        args = tool_call.get("args")
        if isinstance(args, dict) and _is_allowed_path(args, payload):
            return {"decision": "allow"}
        return {"decision": "deny", "reason": WRITE_FILE_DENY_REASON}

    return {"decision": "allow"}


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
