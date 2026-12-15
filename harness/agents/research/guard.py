#!/usr/bin/env python3
"""Restrict the research PreToolUse hook to inspection and bounded fanout runs."""

from __future__ import annotations

import json
import re
import shlex
import sys
from pathlib import Path

DENY = {
    "decision": "deny",
    "reason": "Status: needs-worker. Research permits read-only inspection and fanout in tmp only.",
}
ALLOW = {"decision": "allow"}
FANOUT = Path("skills/fanout/scripts/fanout.py")
PATH_FLAGS = {"--trace-db", "--resume", "--out", "--report-md"}
COMMAND_FLAGS = {"--eval-cmd", "--search-cmd"}
HELP = {"-h", "--help", "--list-presets"}
FIND_ACTIONS = {"-exec", "-execdir", "-ok", "-okdir", "-delete", "-fls", "-fprint", "-fprint0", "-fprintf"}
GIT_COMMANDS = {"status", "log", "diff", "show", "ls-files", "rev-parse", "branch", "tag"}
GIT_BLOCKED = {
    "--exec-path", "--force", "--delete", "--output", "--ext-diff", "--textconv",
    "--config-env",
}
REF_LIST_FLAGS = {
    "-a", "-r", "-v", "-vv", "-av", "-avv", "-l", "--list", "--all",
    "--remotes", "--show-current", "--sort", "--format", "--contains",
    "--merged", "--no-merged", "--points-at", "--verbose",
}


def _git_inspection(args: list[str]) -> bool:
    if not args or args[0] not in GIT_COMMANDS:
        return False
    # Both branch and tag can create refs with just a positional name.
    ref_command = args[0] in {"branch", "tag"}
    listing = False
    for arg in args[1:]:
        flag = arg.partition("=")[0]
        if flag.startswith("--") and flag != "--" and any(opt.startswith(flag) for opt in GIT_BLOCKED):
            return False
        if re.match(r"^-[cdDmMfo]", flag):
            return False
        if ref_command:
            if arg in {"-l", "--list"}:
                listing = True
            elif flag not in REF_LIST_FLAGS and (not listing or arg.startswith("-")):
                return False
    return True


def _inspection(argv: list[str]) -> bool:
    cmd, *args = argv
    if cmd == "find":
        return FIND_ACTIONS.isdisjoint(args)
    if cmd == "git":
        return _git_inspection(args)
    if cmd == "rg":
        return not any(a.partition("=")[0] in {"--pre", "--hostname-bin"} for a in args)
    if cmd == "file":
        return not any(a.startswith("--comp") or re.match(r"^-[^-]*C", a) for a in args)
    return cmd in {"grep", "ls", "cat", "head", "tail", "wc", "stat", "which"}


def _temporary(value: str, cwd: Path | None, workspaces: list[Path]) -> bool:
    if not value.strip() or value.startswith(("-", "~")) or ".." in Path(value).parts:
        return False
    path = Path(value)
    if not path.is_absolute():
        if cwd is None:
            return False
        path = cwd / path
    target = path.resolve(strict=False)
    parent = path.parent.resolve(strict=False)
    bases = workspaces.copy()
    if cwd and any(cwd.is_relative_to(ws) for ws in workspaces):
        bases.append(cwd)
    roots = [base / "tmp" for base in bases]
    # A checkout can itself live under /tmp. Do not let that relax its policy.
    if not any(path.is_relative_to(ws) or target.is_relative_to(ws) for ws in workspaces):
        roots.append(Path("/tmp").resolve())
    return any(
        not root.is_symlink() and target != root and target.is_relative_to(root) and parent.is_relative_to(root)
        for root in roots
    )


def _fanout(argv: list[str], cwd: Path | None, workspaces: list[Path]) -> bool:
    if argv[:2] == ["uv", "run"]:
        argv = argv[2:]
    elif argv[0] in {"python", "python3"}:
        argv = argv[1:]
    elif "/" not in argv[0]:
        return False  # A bare executable name would be looked up on PATH.
    if len(argv) < 2 or argv[0].startswith("-") or not argv[0].endswith("fanout.py"):
        return False
    script = Path(argv[0]).expanduser()
    if not script.is_absolute():
        if cwd is None:
            return False
        script = cwd / script
    allowed = [Path.home() / ".agents" / FANOUT, *(ws / FANOUT for ws in workspaces)]
    if script.resolve() not in {p.resolve() for p in allowed}:
        return False

    _, mode, *args = argv
    if mode in HELP:
        return not args
    if mode not in {"research", "map", "best-of-n", "trace-audit"}:
        return False

    has_trace = False
    options = iter(args)
    for arg in options:
        flag, equals, value = arg.partition("=")
        # argparse accepts unique prefixes, including shortened output and shell flags.
        if flag.startswith("--") and any(opt.startswith(flag) for opt in PATH_FLAGS | COMMAND_FLAGS):
            if flag not in PATH_FLAGS:
                return False
            if not equals:
                value = next(options, "")
            if not _temporary(value, cwd, workspaces):
                return False
            if flag in {"--trace-db", "--resume"}:
                has_trace = True
        elif mode == "trace-audit":
            # The positional DB opens a writable SQLite TraceStore even for audits.
            if flag == "--run-id":
                if not equals and next(options, "-").startswith("-"):
                    return False
            elif flag not in HELP | {"--json"} and not _temporary(arg, cwd, workspaces):
                return False
    return mode == "trace-audit" or has_trace or not (HELP | {"--dry-run"}).isdisjoint(args)


def _command(line: str, payload: dict) -> bool:
    if not isinstance(line, str) or re.search(r"[\x00\r\n;|`$<>]", line):
        return False
    # Keep quoted patterns literal. Unquoted expansion can introduce new options.
    unquoted = re.sub(r"""'[^']*'|"(?:[^"\\]|\\.)*"|\\.""", "", line)
    if re.search(r"[#*?\[{}()]", unquoted):
        return False
    # Quoted or escaped tildes would be literal relative paths in the shell.
    if re.search(r"""['"\\]~""", line):
        return False
    roots = payload.get("workspacePaths", [])
    if not isinstance(roots, list):
        return False
    workspaces = [Path(p).expanduser().resolve() for p in roots if isinstance(p, str) and p.strip()]
    cwd = workspaces[0] if workspaces else None
    if payload.get("cwd"):
        cwd = Path(payload["cwd"]).expanduser().resolve()

    prefix, separator, command = line.partition("&&")
    if separator:
        parts = shlex.split(prefix)
        if len(parts) != 2 or parts[0] != "cd" or not parts[1] or parts[1].startswith("-") or "&" in prefix:
            return False
        directory = Path(parts[1]).expanduser()
        if not directory.is_absolute():
            if cwd is None:
                return False
            directory = cwd / directory
        cwd = directory.resolve()
    else:
        command = prefix
    if "&" in command:
        return False
    argv = shlex.split(command)
    return bool(argv) and (_inspection(argv) or _fanout(argv, cwd, workspaces))


def evaluate(payload: dict) -> dict[str, str]:
    call = payload.get("toolCall") if isinstance(payload, dict) else None
    if not isinstance(call, dict):
        return DENY
    name = call.get("name")
    if not isinstance(name, str) or not name or name in {"edit_file", "write_file"}:
        return DENY
    if name != "run_command":
        return ALLOW
    args = call.get("args")
    if not isinstance(args, dict):
        return DENY
    commands = [args[key] for key in ("CommandLine", "commandLine", "command") if key in args]
    try:
        if len(commands) == 1 and _command(commands[0], payload):
            return ALLOW
    except (OSError, RuntimeError, TypeError, ValueError):
        pass
    return DENY


def main() -> None:
    try:
        result = evaluate(json.load(sys.stdin))
    except (ValueError, RecursionError):
        result = DENY
    print(json.dumps(result))


if __name__ == "__main__":
    main()
