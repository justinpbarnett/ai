#!/usr/bin/env python3
"""Local `claude -p` CLI fallback runner for /kaggle judges and competitors.

Uses the local machine's Claude subscription instead of metered API keys or
host-platform third-party quotas (e.g. when Antigravity returns 429 on Claude).
Strips CLAUDECODE and ANTHROPIC_API_KEY from the child environment and disables
MCP servers / slash commands for fast, lean execution.
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

EMPTY_MCP_CONFIG = '{"mcpServers":{}}'


def build_env(base_env: dict[str, str] | None = None) -> dict[str, str]:
    env = dict(os.environ if base_env is None else base_env)
    env.pop("CLAUDECODE", None)
    env.pop("ANTHROPIC_API_KEY", None)
    return env


def build_command(
    *,
    mode: str,
    prompt: str,
    model: str = "opus",
    effort: str = "high",
    schema_json: str | None = None,
    add_dirs: list[str] | None = None,
    resume: str | None = None,
    read_only_tools: str = "Read,Glob,Grep",
) -> list[str]:
    cmd = [
        "claude",
        "-p",
        prompt,
        "--model",
        model,
        "--effort",
        effort,
        "--output-format",
        "json",
        "--disable-slash-commands",
        "--strict-mcp-config",
        "--mcp-config",
        EMPTY_MCP_CONFIG,
    ]
    if schema_json:
        cmd.extend(["--json-schema", schema_json])
    for d in add_dirs or []:
        cmd.extend(["--add-dir", d])

    if mode == "judge":
        cmd.extend(
            [
                "--no-session-persistence",
                "--tools",
                read_only_tools,
                "--allowedTools",
                read_only_tools,
            ]
        )
    elif mode == "compete":
        cmd.append("--dangerously-skip-permissions")
        if resume:
            cmd.extend(["--resume", resume])
    else:
        raise ValueError(f"Unsupported mode '{mode}'. Use 'judge' or 'compete'.")
    return cmd


def parse_envelope(stdout: str) -> dict[str, Any]:
    raw = json.loads(stdout)
    if raw.get("is_error"):
        raise RuntimeError(f"claude -p returned error: {raw.get('result') or raw}")
    payload = raw.get("structured_output")
    if payload is None and isinstance(raw.get("result"), str):
        try:
            payload = json.loads(raw["result"])
        except json.JSONDecodeError:
            payload = raw["result"]
    return {
        "session_id": raw.get("session_id"),
        "duration_ms": raw.get("duration_ms"),
        "model_usage": raw.get("modelUsage"),
        "payload": payload,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Run local `claude -p` as a /kaggle judge or competitor.")
    parser.add_argument("mode", choices=["judge", "compete"], help="Read-only blind judge or worktree competitor.")
    parser.add_argument("--prompt", help="Prompt text (or pass --prompt-file / stdin).")
    parser.add_argument("--prompt-file", help="Path to prompt text file.")
    parser.add_argument("--model", default="opus", help="Claude CLI model alias/id (default: opus).")
    parser.add_argument("--effort", default="high", help="Effort level (default: high).")
    parser.add_argument("--schema-file", help="Path to JSON Schema file for structured output.")
    parser.add_argument("--add-dir", action="append", default=[], help="Extra directories Claude may inspect.")
    parser.add_argument("--cwd", default=None, help="Working directory (required for isolated competitor worktree).")
    parser.add_argument("--resume", default=None, help="Session ID to resume in compete mode.")
    parser.add_argument("--raw", action="store_true", help="Output wrapper metadata + payload instead of payload only.")
    args = parser.parse_args(argv)

    if args.prompt is not None:
        prompt = args.prompt
    elif args.prompt_file:
        prompt = Path(args.prompt_file).read_text(encoding="utf-8")
    else:
        prompt = sys.stdin.read()

    if not prompt.strip():
        raise SystemExit("Prompt must be non-empty.")

    schema_json = Path(args.schema_file).read_text(encoding="utf-8") if args.schema_file else None

    cmd = build_command(
        mode=args.mode,
        prompt=prompt,
        model=args.model,
        effort=args.effort,
        schema_json=schema_json,
        add_dirs=args.add_dir,
        resume=args.resume,
    )
    proc = subprocess.run(
        cmd,
        cwd=args.cwd,
        env=build_env(),
        capture_output=True,
        text=True,
    )
    if proc.returncode != 0:
        sys.stderr.write(proc.stderr or proc.stdout)
        return proc.returncode

    parsed = parse_envelope(proc.stdout)
    out = parsed if args.raw or args.mode == "compete" else parsed["payload"]
    print(json.dumps(out, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
