#!/usr/bin/env python3
"""Claude Code PreToolUse guard. Inspect Bash input without executing it."""

import json
import os
import re
import subprocess
import sys
import time
from collections import deque
from collections.abc import Mapping
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any
from urllib.parse import unquote, urlparse

POLICY_KEYS = {
    "GIT_EGRESS_ALLOW_UNSAFE",
    "GIT_EGRESS_ALLOWED_HOSTS",
    "GIT_EGRESS_ALLOWED_PATHS",
    "GIT_EGRESS_ALLOWED_REMOTES",
}
CONFIG_KEY = re.compile(
    r"(?:remote\..*\.(?:url|pushurl|push|insteadof|pushinsteadof)|url\..*\.(?:insteadof|pushinsteadof))",
    re.I | re.S,
)
SCP = re.compile(r"^(?:[^@/\s]+@)?(\[[^\]]+\]|[^:/\s]+):")
ASSIGN = re.compile(r"([a-zA-Z_]\w*)(\+?=)(.*)", re.S)
VAR_REF = re.compile(r"\$(?:([a-zA-Z_]\w*)|\{([a-zA-Z_]\w*)\})")
SHELL_BINS = {"sh", "bash", "zsh", "dash", "ksh"}


class Denied(Exception):
    """A policy violation with a reason safe to show in the permission prompt."""


class ShellSyntaxError(Exception):
    pass


def config_env(name: str) -> bool:
    return name in {
        "GIT_CONFIG_PARAMETERS",
        "GIT_CONFIG_COUNT",
        "GIT_CONFIG_GLOBAL",
        "GIT_CONFIG_SYSTEM",
    } or name.startswith("GIT_CONFIG_KEY_")


def take(args: deque[str], option: str) -> str:
    if not args:
        raise Denied(f"Missing argument for {option}.")
    return args.popleft()


def check_key(key: str) -> None:
    if CONFIG_KEY.fullmatch(key.strip()) or "$" in key:
        raise Denied("Git remote and URL rewrite settings are protected.")


def check_config(args: deque[str]) -> None:
    positional = []
    mutate = read = False
    while args:
        arg = args.popleft()
        if arg == "--":
            positional.extend(args)
            break
        if arg in {"--edit", "-e"}:
            raise Denied("Interactive Git config edits could change push destinations.")
        if arg in {"--unset", "--unset-all", "--replace-all", "--add", "--set"}:
            mutate = True
        elif arg in {"--get", "--get-all", "--get-regexp", "--get-urlmatch", "--list", "-l"}:
            read = True
        elif arg in {"--file", "-f", "--blob", "--type", "--default", "--value", "--comment"}:
            take(args, arg)
        elif not arg.startswith("-"):
            positional.append(arg)
            # Legacy config stops option parsing at the key. Even a value
            # starting with '-' can change a protected setting.
            if len(positional) == 1 and CONFIG_KEY.fullmatch(arg) and args and not read:
                mutate = True
    if not positional:
        return
    if positional[0] == "edit":
        raise Denied("Interactive Git config edits could change push destinations.")
    if positional[0] in {"set", "unset"}:
        mutate = True
        positional.pop(0)
    if positional and (mutate or (not read and len(positional) >= 2)):
        check_key(positional[0])


def check_refspec(spec: str) -> None:
    if "*" in spec or spec.removeprefix("+") == ":":
        raise Denied("Wildcard and matching-all Git push refspecs are blocked.")


def push_args(args: deque[str]) -> tuple[str | None, list[str]]:
    repo = None
    positional = []
    while args:
        arg = args.popleft()
        if arg == "--":
            positional.extend(args)
            break
        flag, equals, value = arg.partition("=")
        if flag in {"--all", "--tags", "--mirror", "--branches"}:
            raise Denied(f"Broad Git push option {flag} is blocked.")
        if flag == "--repo":
            repo = value if equals else take(args, flag)
        elif arg in {"--push-option", "--receive-pack", "--exec"} or re.fullmatch(r"-[^o-]*o", arg):
            take(args, arg)
        elif not arg.startswith("-") or arg == "-":
            positional.append(arg)
        # Other options (including --signed, --recurse-submodules and
        # --force-with-lease) only accept attached values.
    if repo is None and positional:
        repo = positional.pop(0)
    for spec in positional:
        check_refspec(spec)
    return repo, positional


@dataclass
class Context:
    cwd: str | None
    git_dir: str | None = None
    config_override: bool = False
    vars: dict[str, str] = field(default_factory=dict)

    def copy(self) -> "Context":
        return replace(self, vars=dict(self.vars))

    def cd(self, path: str) -> None:
        if not path or "$" in path or any(c in path for c in "*?[") or path == "-":
            self.cwd = None
        elif os.path.isabs(path) or self.cwd is not None:
            self.cwd = os.path.realpath(os.path.join(self.cwd or "", path))


def hostname(value: str) -> str:
    return value.lower().rstrip(".")


class Guard:
    def __init__(self, env: Mapping[str, str]):
        self.env = env
        # Leave time to emit a denial before Claude's ten-second hook timeout.
        self.deadline = time.monotonic() + 9

        def entries(key: str, default: str = "") -> set[str]:
            return {s.strip() for s in env.get(key, default).split(",") if s.strip()}

        self.hosts = {"github.com", "gitlab.com", "bitbucket.org"}
        self.hosts.update(hostname(h) for h in entries("GIT_EGRESS_ALLOWED_HOSTS"))
        self.remotes = entries("GIT_EGRESS_ALLOWED_REMOTES", "origin,upstream")
        self.paths = [
            Path(os.path.realpath(p))
            for p in map(self.expand, entries("GIT_EGRESS_ALLOWED_PATHS"))
            if os.path.isabs(p)
        ]

    def expand(self, path: str) -> str:
        if (path == "~" or path.startswith("~/")) and self.env.get("HOME"):
            return self.env["HOME"] + path[1:]
        return os.path.expanduser(path)

    def destination(self, target: str, cwd: str, *, resolved: bool = False) -> bool:
        """Validate a literal destination. Return False only for a named remote."""
        if not target or "::" in target or any(c in target for c in "\r\n\0"):
            raise Denied("Invalid Git push target or remote helper.")
        host = None
        if "://" in target:
            url = urlparse(target)
            if url.scheme == "file":
                if url.netloc.lower() not in {"", "localhost"}:
                    raise Denied("Non-local file URL is blocked.")
                target = unquote(url.path)
            elif url.scheme in {"http", "https", "ssh", "git", "git+ssh", "ssh+git"}:
                host = url.hostname or ""
            else:
                raise Denied("Unsupported Git push URL scheme.")
        elif match := SCP.match(target):
            host = match[1].strip("[]")
        elif not ("/" in target or target.startswith("~") or os.path.exists(os.path.join(cwd, target))):
            if resolved:
                raise Denied("Git returned an unrecognized push URL.")
            return False
        if host is not None:
            if not host or hostname(host) not in self.hosts:
                raise Denied("Git push host is not allowlisted.")
        else:
            path = Path(os.path.realpath(os.path.join(cwd, self.expand(target))))
            if not target or "$" in target or not any(path.is_relative_to(root) for root in self.paths):
                raise Denied("Git push path is not allowlisted.")
        return True

    def lookup(self, ctx: Context, *args: str, optional: bool = False) -> list[str]:
        if not ctx.cwd:
            raise Denied("Cannot resolve the Git working directory.")
        command = ["git", "-C", ctx.cwd]
        env = {**self.env, "GIT_OPTIONAL_LOCKS": "0"}
        env.pop("GIT_DIR", None)  # The effective value is passed explicitly below.
        if ctx.git_dir is not None:
            command.append(f"--git-dir={ctx.git_dir}")
        remaining = self.deadline - time.monotonic()
        if remaining <= 0:
            raise Denied("Git push verification timed out.")
        result = subprocess.run(
            [*command, *args],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            env=env,
            timeout=min(5, remaining),
        )
        # An unset key returns 1. Git can also print unrelated platform warnings.
        if (
            optional
            and result.returncode == 1
            and not result.stdout
            and all("warning:" in line for line in result.stderr.splitlines())
        ):
            return []
        lines = result.stdout.splitlines()
        if result.returncode or not lines or not all(lines):
            raise Denied("Cannot verify the Git branch or push configuration.")
        return lines

    def push(self, ctx: Context, args: deque[str]) -> None:
        target, specs = push_args(args)
        if not ctx.cwd or (ctx.git_dir is not None and (not ctx.git_dir or "$" in ctx.git_dir)):
            raise Denied("Cannot resolve the Git working directory or Git directory.")
        if target is None:
            (branch,) = self.lookup(ctx, "symbolic-ref", "--short", "HEAD")
            remote = self.lookup(ctx, "config", "--get", f"branch.{branch}.remote", optional=True)
            (target,) = remote or ["origin"]
        if self.destination(target, ctx.cwd):
            return
        if target not in self.remotes:
            raise Denied("Git remote name is not allowlisted.")
        for url in self.lookup(ctx, "remote", "get-url", "--push", "--all", target):
            self.destination(url, ctx.cwd, resolved=True)
        if not specs:
            for spec in self.lookup(ctx, "config", "--get-all", f"remote.{target}.push", optional=True):
                check_refspec(spec)

    def git(self, ctx: Context, args: deque[str]) -> None:
        if ctx.config_override:
            raise Denied("Git configuration environment overrides are blocked.")
        while args and args[0].startswith("-"):
            arg = args.popleft()
            if arg == "--":
                break
            if arg.startswith("-C"):
                directory = arg[2:] or take(args, "-C")
                if directory:
                    ctx.cd(self.expand(directory))
            elif arg == "--git-dir" or arg.startswith("--git-dir="):
                ctx.git_dir = self.expand(take(args, arg) if arg == "--git-dir" else arg.split("=", 1)[1])
            elif arg == "--bare":
                ctx.git_dir = ctx.cwd
            elif arg.startswith("-c") or arg == "--config-env" or arg.startswith("--config-env="):
                setting = arg[2:] if arg.startswith("-c") else arg.partition("=")[2]
                check_key((setting or take(args, arg)).partition("=")[0])
            elif arg in {
                "--work-tree",
                "--namespace",
                "--super-prefix",
                "--exec-path",
                "--attr-source",
                "--list-cmds",
            }:
                take(args, arg)
            # Boolean options and other --key=value options consume no more words.
        if not args:
            return
        subcommand = args.popleft()
        if subcommand == "remote":
            action = next((a for a in args if not a.startswith("-")), None)
            if action in {"add", "set-url", "rename"}:
                raise Denied(f"Git remote {action} is blocked.")
        elif subcommand == "config":
            check_config(args)
        elif subcommand == "push":
            self.push(ctx, args)

    def expand_vars(self, text: str, ctx: Context) -> str:
        def sub(match: re.Match[str]) -> str:
            key = match.group(1) or match.group(2)
            if key in ctx.vars:
                return ctx.vars[key]
            if key in self.env:
                return self.env[key]
            return match.group(0)

        return VAR_REF.sub(sub, text)

    def assign(self, ctx: Context, name: str, op: str, value: str) -> None:
        if name in POLICY_KEYS:
            raise Denied(f"Inline changes to {name} are blocked.")
        if config_env(name):
            ctx.config_override = True
        resolved = self.expand_vars(value, ctx)
        if op == "+=":
            prev = ctx.vars.get(name, self.env.get(name, ""))
            resolved = prev + resolved
        ctx.vars[name] = resolved
        if name == "GIT_DIR":
            ctx.git_dir = self.expand(resolved)

    def _is_stdin_shell(self, words: list[str], outer: Context) -> bool:
        args = deque(words)
        ctx = outer.copy()
        while args:
            word = args.popleft()
            if match := ASSIGN.fullmatch(word):
                self.assign(ctx, *match.groups())
                continue
            word = self.expand_vars(word, ctx)
            cmd = os.path.basename(word)
            if cmd in {"!", "{", "if", "then", "while", "until", "do", "else", "elif", "fi", "done"}:
                continue
            if cmd in WRAPPERS:
                if not self.unwrap(cmd, args, ctx):
                    return False
                continue
            if cmd not in SHELL_BINS:
                return False
            while args and args[0].startswith(("-", "+")):
                opt = args.popleft()
                if opt == "--":
                    break
                if opt in {"-o", "+o", "-O", "+O", "--rcfile", "--init-file"}:
                    if args:
                        args.popleft()
                    continue
                if opt.startswith("-") and not opt.startswith("--") and "c" in opt:
                    return False
                if opt == "-s":
                    return True
            return not args or args[0] == "-"
        return False

    def simple(self, words: list[str], outer: Context, *, stdin_scripts: list[str] | None = None) -> None:
        args = deque(words)
        ctx = outer.copy()
        while args:
            word = args.popleft()
            if match := ASSIGN.fullmatch(word):
                self.assign(ctx, *match.groups())
                if not args:
                    outer.git_dir = ctx.git_dir
                    outer.config_override = ctx.config_override
                    outer.vars.update(ctx.vars)
                continue
            word = self.expand_vars(word, ctx)
            cmd = os.path.basename(word)
            if cmd in {"!", "{", "if", "then", "while", "until", "do", "else", "elif", "fi", "done"}:
                continue
            if cmd in {"export", "declare", "typeset", "local", "readonly"}:
                for arg in args:
                    if match := ASSIGN.fullmatch(arg):
                        self.assign(outer, *match.groups())
                    elif arg in POLICY_KEYS:
                        raise Denied(f"Inline export of {arg} is blocked.")
                return
            if cmd in WRAPPERS:
                if cmd in {"env", "sudo", "nohup", "xargs"}:
                    # Changes made in an external wrapper cannot affect the parent shell.
                    outer = ctx.copy()
                if not self.unwrap(cmd, args, ctx):
                    return
                continue
            if cmd in {"cd", "pushd"}:
                while args and args[0] in {"-L", "-P", "-e", "-n", "--"}:
                    args.popleft()
                default = self.env.get("HOME", "") if cmd == "cd" else ""
                path = self.expand_vars(args[0], ctx) if args else default
                ctx.cd(self.expand(path))
                outer.cwd = ctx.cwd
            elif cmd in SHELL_BINS:
                had_c = False
                read_stdin = False
                while args and args[0].startswith(("-", "+")):
                    opt = args.popleft()
                    if opt == "--":
                        break
                    if opt in {"-o", "+o", "-O", "+O", "--rcfile", "--init-file"}:
                        take(args, opt)
                    elif opt.startswith("-") and not opt.startswith("--") and "c" in opt:
                        had_c = True
                        Shell(self, take(args, opt)).run(ctx.copy())
                        break
                    elif opt == "-s":
                        read_stdin = True
                if not had_c and (read_stdin or not args or args[0] == "-") and stdin_scripts:
                    for script in stdin_scripts:
                        Shell(self, script).run(ctx.copy())
            elif cmd == "eval":
                if args and args[0] == "--":
                    args.popleft()
                Shell(self, " ".join(self.expand_vars(a, ctx) for a in args)).run(ctx)
                outer.cwd, outer.git_dir = ctx.cwd, ctx.git_dir
                outer.config_override = ctx.config_override
                outer.vars.update(ctx.vars)
            elif cmd == "git":
                self.git(ctx, deque(self.expand_vars(a, ctx) for a in args))
            return

    def unwrap(self, cmd: str, args: deque[str], ctx: Context) -> bool:
        while args and args[0].startswith("-"):
            opt = args.popleft()
            if opt == "--":
                break
            if cmd == "command" and opt in {"-v", "-V"}:
                return False
            if cmd == "sudo" and opt in {"-D", "--chdir"}:
                ctx.cd(self.expand(take(args, opt)))
                continue
            if cmd == "env":
                if opt in {"-i", "--ignore-environment", "-"}:
                    ctx.git_dir = None
                    continue
                if opt in {"-C", "--chdir"}:
                    ctx.cd(self.expand(take(args, opt)))
                    continue
                if opt.startswith(("-C", "--chdir=")):
                    ctx.cd(self.expand(opt[2:] if opt.startswith("-C") else opt.split("=", 1)[1]))
                    continue
                if opt == "-u" or opt == "--unset":
                    name = take(args, opt)
                    if name == "GIT_DIR":
                        ctx.git_dir = None
                    continue
            if opt in WRAPPERS[cmd]:
                take(args, opt)
        return True


# Only options that consume a separate word need entries here.
WRAPPERS = {
    "env": set(),
    "command": set(),
    "builtin": set(),
    "nohup": set(),
    "exec": {"-a"},
    "time": {"-f", "-o", "--format", "--output"},
    "sudo": {
        "-u",
        "-g",
        "-h",
        "-p",
        "-C",
        "-R",
        "-T",
        "-r",
        "-t",
        "-U",
        "--user",
        "--group",
        "--host",
        "--prompt",
        "--chroot",
        "--close-from",
        "--command-timeout",
        "--role",
        "--type",
        "--other-user",
    },
    "xargs": {
        "-a",
        "-d",
        "-E",
        "-I",
        "-L",
        "-n",
        "-P",
        "-s",
        "-J",
        "-R",
        "-S",
        "--arg-file",
        "--delimiter",
        "--max-lines",
        "--max-args",
        "--max-procs",
        "--max-chars",
    },
}


class Shell:
    """Scan one shell string. Only words in command position are dispatched."""

    def __init__(self, guard: Guard, text: str):
        self.guard = guard
        self.text = text
        self.i = 0

    def expansion(self, ctx: Context) -> None:
        if self.text[self.i] != "`":
            # $(...), <(...) and >(...) have their own shell and quoting state.
            self.i += 2
            self.run(ctx.copy(), nested=True)
            return
        self.i += 1
        body = []
        while self.i < len(self.text):
            c = self.text[self.i]
            self.i += 1
            if c == "`":
                Shell(self.guard, "".join(body)).run(ctx.copy())
                return
            if c == "\\" and self.text[self.i : self.i + 1] in ("\\", "$", "`"):
                c = self.text[self.i]
                self.i += 1
            body.append(c)
        raise ShellSyntaxError

    def word(self, ctx: Context, *, delimiter: bool = False) -> tuple[str, bool]:
        parts = []
        quote = ""
        quoted = False
        while self.i < len(self.text):
            c = self.text[self.i]
            if not quote and c in " \t\n;&|()<>":
                break
            if c == quote:
                quote = ""
            elif not quote and c in "\"'":
                quote = c
                quoted = True
            elif quote != "'" and c == "\\":
                self.i += 1
                if self.i == len(self.text):
                    raise ShellSyntaxError
                escaped = self.text[self.i]
                if escaped != "\n":
                    quoted = True
                    if quote and escaped not in ('"', "\\", "$", "`"):
                        parts.append("\\")
                    parts.append(escaped)
            elif not delimiter and quote != "'" and (c == "`" or self.text.startswith("$(", self.i)):
                self.expansion(ctx)
                parts.append("$()")
                continue
            else:
                parts.append(c)
            self.i += 1
        if quote:
            raise ShellSyntaxError
        return "".join(parts), quoted

    def heredoc(self, ctx: Context, delimiter: str, quoted: bool, tabs: bool) -> str:
        start = self.i
        while self.i < len(self.text):
            end = self.text.find("\n", self.i)
            if end < 0:
                end = len(self.text)
            line = self.text[self.i : end]
            if (line.lstrip("\t") if tabs else line) == delimiter:
                raw_body = self.text[start : self.i]
                if not quoted:
                    body = Shell(self.guard, raw_body)
                    while body.i < len(body.text):
                        if body.text[body.i] == "\\":
                            body.i += 2
                        elif body.text.startswith(("$(", "`"), body.i):
                            body.expansion(ctx)
                        else:
                            body.i += 1
                self.i = end + 1
                return raw_body
            self.i = end + 1
        raise ShellSyntaxError

    def run(self, ctx: Context, *, nested: bool = False) -> None:
        words: list[str] = []
        pending: list[tuple[str, bool, bool, list[str], Context]] = []
        stdin_scripts: list[str] = []
        while self.i < len(self.text):
            c = self.text[self.i]
            if c in " \t":
                self.i += 1
            elif self.text.startswith("\\\n", self.i):
                self.i += 2
            elif c == "#":
                end = self.text.find("\n", self.i)
                self.i = end if end >= 0 else len(self.text)
            elif self.text.startswith(("<(", ">("), self.i):
                self.expansion(ctx)
                words.append("$()")
            elif c in "<>" or self.text.startswith("&>", self.i):
                # Redirect operands are not arguments, but may run substitutions.
                op = next(
                    op
                    for op in ("<<<", "<<-", "<<", ">>", ">&", "<&", "<>", ">|", "&>>", "&>", "<", ">")
                    if self.text.startswith(op, self.i)
                )
                self.i += len(op)
                while self.i < len(self.text) and self.text[self.i] in " \t":
                    self.i += 1
                if op in {"<<", "<<-"}:
                    pending.append((*self.word(ctx, delimiter=True), op == "<<-", words, ctx.copy()))
                elif op == "<<<":
                    hs_word, _ = self.word(ctx)
                    stdin_scripts.append(hs_word)
                elif self.text.startswith(("<(", ">("), self.i):
                    self.expansion(ctx)
                else:
                    self.word(ctx)
            elif c in ";&|\n()":
                self.i += 1
                if c == "\n":
                    for delim, quoted, tabs, cmd_words, cmd_ctx in pending:
                        body_text = self.heredoc(ctx, delim, quoted, tabs)
                        if self.guard._is_stdin_shell(cmd_words, cmd_ctx):
                            Shell(self.guard, body_text).run(cmd_ctx.copy())
                    pending.clear()
                self.guard.simple(words, ctx, stdin_scripts=stdin_scripts)
                words = []
                stdin_scripts = []
                if c == "(":
                    self.run(ctx.copy(), nested=True)
                if c == ")":
                    if nested:
                        return
                    raise ShellSyntaxError
            else:
                word, quoted = self.word(ctx)
                if not quoted and word.isdigit() and self.text.startswith(("<", ">"), self.i):
                    continue  # file descriptor
                words.append(word)
        if nested or pending:
            raise ShellSyntaxError
        self.guard.simple(words, ctx, stdin_scripts=stdin_scripts)


def evaluate_command(
    command: str,
    cwd: str | None = None,
    env: Mapping[str, str] | None = None,
) -> tuple[bool, str]:
    """Return (permitted, denial reason). A pass leaves Claude's prompts intact."""
    try:
        env = os.environ if env is None else env
        if env.get("GIT_EGRESS_ALLOW_UNSAFE") == "1":
            return True, ""
        ctx = Context(cwd or os.getcwd(), env.get("GIT_DIR"), any(map(config_env, env)))
        Shell(Guard(env), command).run(ctx)
    except ShellSyntaxError:
        if re.search(r"\bgit\b", command, re.I) or any(key in command for key in POLICY_KEYS):
            return False, "Cannot safely parse the shell command."
    except Denied as exc:
        return False, str(exc)
    except Exception:
        return False, "Unable to verify Git egress safely."
    return True, ""


def deny(reason: str) -> dict[str, Any]:
    return {
        "hookSpecificOutput": {
            "hookEventName": "PreToolUse",
            "permissionDecision": "deny",
            "permissionDecisionReason": reason,
        }
    }


def evaluate_payload(
    payload: dict[str, Any],
    env: Mapping[str, str] | None = None,
) -> dict[str, Any] | None:
    if not isinstance(payload, dict) or not isinstance(payload.get("tool_name"), str):
        return deny("Invalid PreToolUse payload or tool name.")
    if payload["tool_name"] != "Bash":
        return None
    tool_input = payload.get("tool_input")
    if not isinstance(tool_input, dict) or not isinstance(tool_input.get("command"), str):
        return deny("Missing or invalid Bash command.")
    cwd = payload.get("cwd")
    if cwd is not None and not isinstance(cwd, str):
        return deny("Invalid Bash working directory.")
    allowed, reason = evaluate_command(tool_input["command"], cwd, env)
    return None if allowed else deny(reason)


def main() -> None:
    try:
        response = evaluate_payload(json.load(sys.stdin))
    except Exception:
        response = deny("Cannot read or evaluate PreToolUse input.")
    if response is not None:
        print(json.dumps(response))


if __name__ == "__main__":
    main()
