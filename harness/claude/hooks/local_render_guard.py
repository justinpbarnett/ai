#!/usr/bin/env python3
"""Keep direct Godot and Blender launches off the local Mac."""

import json
import os
import re
import sys
from collections import deque
from dataclasses import replace

from git_egress_guard import (
    ASSIGN, WRAPPERS, Context, Denied, Guard, Shell, ShellSyntaxError, deny, take,
)

REASON = (
    "Offload Godot and Blender work to omarchy via bash tools/omarchy_probe.sh. "
    "For Justin's manual playtest, use PROBE_INTERACTIVE_PLAYTEST=1 ~/.local/bin/probe."
)
SENSITIVE = re.compile(r"(?:godot|blender)\.app|/opt/homebrew/(?:bin/(?:godot|blender)|caskroom/blender)", re.I)
APPS = {"godot", "blender", "godot.app", "blender.app"}
BUNDLES = ("/applications/godot.app/", "/applications/blender.app/", "/opt/homebrew/caskroom/blender/")


def blocked_path(word: str, ctx: Context) -> bool:
    path = os.path.normpath(os.path.join(ctx.cwd or "", word)).lower()
    if path.startswith("//"):
        path = path[1:]
    if path in {"/opt/homebrew/bin/godot", "/opt/homebrew/bin/blender"}:
        return True
    return (path + "/").startswith(BUNDLES)


def opens_renderer(args: deque[str]) -> bool:
    options = True
    while args:
        arg = args.popleft()
        if options and arg == "--args":
            break
        if options and arg == "--":
            options = False
            continue
        if options and arg.startswith("-"):
            if arg in {"-b", "--env", "--stdin", "--stdout", "--stderr", "--arch"}:
                take(args, arg)
                continue
            match = re.fullmatch(r"-[enFgjhRWts]*a(.*)", arg)
            if not match:
                continue
            arg = match[1] or take(args, arg)
        if os.path.basename(os.path.normpath(arg)).lower() in APPS:
            return True
    return False


class RenderGuard(Guard):
    """Reuse the Git hook's shell scanner and wrapper parsing, without Git policy."""

    def simple(self, words: list[str], outer: Context) -> None:
        args = deque(words)
        ctx = replace(outer)
        while args:
            word = args.popleft()
            if ASSIGN.fullmatch(word) or word in {"!", "{", "if", "then", "while", "until", "do", "else", "elif"}:
                continue
            if blocked_path(word, ctx):
                raise Denied(REASON)
            cmd = os.path.basename(word).lower()
            if cmd in WRAPPERS:
                if cmd in {"env", "sudo", "nohup", "xargs"}:
                    outer = replace(ctx)
                if not self.unwrap(cmd, args, ctx):
                    return
                continue
            if cmd == "open" and opens_renderer(args):
                raise Denied(REASON)
            if cmd in {"cd", "pushd"}:
                while args and args[0] in {"-L", "-P", "-e", "-n", "--"}:
                    args.popleft()
                outer.cd(self.expand(args[0] if args else "~"))
            elif cmd in {"sh", "bash", "zsh"}:
                while args and args[0].startswith(("-", "+")):
                    opt = args.popleft()
                    if opt == "--":
                        break
                    if opt in {"-o", "+o", "-O", "+O", "--rcfile", "--init-file"}:
                        take(args, opt)
                    elif re.fullmatch(r"-[^-]*c.*", opt):
                        Shell(self, take(args, opt)).run(ctx)
                        break
            elif cmd == "eval":
                if args and args[0] == "--":
                    args.popleft()
                Shell(self, " ".join(args)).run(outer)
            return


def main() -> None:
    if sys.platform != "darwin" and os.getenv("LOCAL_RENDER_GUARD_FORCE_DARWIN") != "1":
        return
    try:
        payload = json.load(sys.stdin)
        if payload.get("tool_name") != "Bash":
            return
        command = payload["tool_input"]["command"]
        ctx = Context(payload.get("cwd") or os.getcwd())
        Shell(RenderGuard(os.environ), command).run(ctx)
    except (ShellSyntaxError, RecursionError):
        if SENSITIVE.search(command):
            print(json.dumps(deny(REASON)))
    except (Denied, ValueError, KeyError, TypeError, AttributeError, OSError):
        print(json.dumps(deny(REASON)))


if __name__ == "__main__":
    main()
