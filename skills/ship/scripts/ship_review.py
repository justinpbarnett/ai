#!/usr/bin/env python3
"""Deterministic seam classifier and blind cross-family Opus diff gate for /ship."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

BLIND_OPUS_PROMPT = (
    "You are a blind cross-family senior systems code reviewer (Opus). "
    "Review the attached unified git diff for REAL high/medium severity bugs, "
    "race conditions, security/lifecycle flaws, or broken invariants. Ignore style nits. "
    'Return strictly valid JSON: {"high_bugs": [{"file": "...", "symbol": "...", '
    '"title": "...", "why": "..."}], "medium_bugs": [{"file": "...", "symbol": "...", '
    '"title": "...", "why": "..."}], "overall_score_0_to_10": <number>, "ship_ready": <bool>}.'
)

MAX_REPAIR_BYTES = 15 * 1024


def git(repo: Path, *args: str, env=None, data=None) -> bytes:
    return subprocess.run(
        ["git", "--no-optional-locks", "--literal-pathspecs", *args],
        cwd=repo,
        env=env,
        input=data,
        capture_output=True,
        check=True,
    ).stdout


def resolve_base(repo: Path, ref: str) -> str:
    """Freeze a moving ref once. An unborn branch starts at Git's empty tree."""
    try:
        return git(repo, "rev-parse", "--verify", "--end-of-options", ref + "^{}").decode().strip()
    except subprocess.CalledProcessError:
        if ref != "HEAD":
            raise
        branch = git(repo, "symbolic-ref", "HEAD").decode().strip()
        if git(repo, "for-each-ref", "--format=%(refname)", branch):
            raise
        return git(repo, "hash-object", "-t", "tree", "--stdin", data=b"").decode().strip()


def review_patch(repo: Path, base: str, paths: list[str]) -> tuple[bytes, list[str]]:
    """Include named new files without staging anything in the caller's index."""
    scope = ["--", *paths]
    new = git(repo, "ls-files", "--others", "--exclude-standard", "-z", *scope)
    names = [os.fsdecode(p) for p in new.split(b"\0") if p]
    explicit = {os.path.normpath(p) for p in paths}
    if any(name not in explicit for name in names):
        raise ValueError("Untracked files in scope. List the exact task files after -- before review.")

    def diff(env=None):
        options = ["diff", "--no-ext-diff", "--no-textconv", "--no-color", "--no-renames"]
        files = git(repo, *options, "--name-only", "-z", base, *scope, env=env)
        patch = git(repo, *options, base, *scope, env=env)
        return patch, [os.fsdecode(p) for p in files.split(b"\0") if p]

    if not names:
        return diff()

    # Preserve staged additions, deletions and modes, including in linked worktrees.
    with tempfile.TemporaryDirectory(prefix="ship-review-") as tmp:
        index = Path(os.fsdecode(git(repo, "rev-parse", "--git-path", "index").rstrip(b"\n")))
        private = Path(tmp) / "index"
        if (repo / index).exists():
            shutil.copyfile(repo / index, private)
        env = {**os.environ, "GIT_INDEX_FILE": str(private)}
        git(
            repo, "add", "--intent-to-add", "--pathspec-from-file=-", "--pathspec-file-nul", env=env, data=new
        )
        return diff(env)


def classify_files(files: list[str], *, coupled: bool | None = None) -> dict[str, object]:
    cleaned = [f.strip() for f in files if f.strip()]
    dirs = {str(Path(f).parent) for f in cleaned}
    count = len(cleaned)
    if count <= 1:
        route = "single_high"
        reason = "single-file focused change"
    elif coupled is True or (coupled is None and count <= 4 and len(dirs) <= 2):
        route = "single_persistent"
        reason = f"{count} coupled files across {len(dirs)} dir(s); single context avoids cross-file drift"
    elif count >= 3 and len(dirs) >= 3 and coupled is not True:
        route = "parallel_high"
        reason = f"{count} files across {len(dirs)} disjoint directories; safe for parallel slices"
    else:
        route = "single_persistent"
        reason = f"{count} interacting files; default to single-context capped persistent"
    return {
        "route": route,
        "file_count": count,
        "dir_count": len(dirs),
        "reason": reason,
        "recommended_effort": "persistent" if route == "single_persistent" else "high",
        "max_wall_minutes": 60 if route == "single_persistent" else 20,
        "max_compactions": 2 if route == "single_persistent" else 0,
        "blind_opus_review_required": True,
    }


def extract_json_payload(raw: str) -> dict[str, object]:
    """Parse claude -p --output-format json envelope or raw fenced JSON."""
    text = raw.strip()
    try:
        outer = json.loads(text)
    except ValueError:
        outer = None
    if isinstance(outer, dict) and isinstance(outer.get("result"), str):
        text = outer["result"].strip()
    fence = re.search(r"```(?:json)?\s*(\{.*\})\s*```", text, re.S)
    if fence:
        text = fence.group(1)
    else:
        start = text.find("{")
        end = text.rfind("}")
        if start >= 0 and end > start:
            text = text[start : end + 1]
    parsed = json.loads(text)
    if not isinstance(parsed, dict):
        raise ValueError("Opus review payload is not a JSON object")
    if not isinstance(parsed.get("ship_ready"), bool):
        raise ValueError("Expected a boolean ship_ready verdict")
    for key in ("high_bugs", "medium_bugs"):
        if not isinstance(parsed.get(key), list):
            raise ValueError(f"Expected a list of {key}")
    score = parsed.get("overall_score_0_to_10")
    if type(score) not in (int, float) or not 0 <= score <= 10:
        raise ValueError("Expected a numeric Opus score from 0 to 10")
    return parsed


def build_repair_brief(review: dict[str, object], gate_cmd: str) -> str:
    lines = [
        "# Blind Cross-Family Repair Brief (1 Targeted Turn)",
        "",
        f"- **Blind Opus Score:** `{review.get('overall_score_0_to_10')}/10` | `ship_ready={review.get('ship_ready')}`",
        f"- **Required Verification Gate:** `{gate_cmd}`",
        "",
        "Fix every valid HIGH and MEDIUM defect below, add regression tests for each, and re-run the gate.",
        "",
    ]
    for label, key in (("HIGH Bugs", "high_bugs"), ("MEDIUM Bugs", "medium_bugs")):
        items = review.get(key) or []
        if not items:
            continue
        lines.append(f"## {label}")
        for idx, bug in enumerate(items, 1):
            if isinstance(bug, dict):
                lines.append(
                    f"{idx}. **`{bug.get('file', '?')}` (`{bug.get('symbol', '?')}`):** "
                    f"{bug.get('title', '')} - {bug.get('why', '')}"
                )
            else:
                lines.append(f"{idx}. {bug}")
        lines.append("")
    text = "\n".join(lines).rstrip() + "\n"
    raw = text.encode("utf-8")
    if len(raw) > MAX_REPAIR_BYTES:
        text = raw[: MAX_REPAIR_BYTES - 32].decode("utf-8", errors="ignore") + "\n\n[truncated to 15KB]\n"
    return text


def run_review(args: argparse.Namespace) -> tuple[int, dict]:
    if args.repair_round not in (0, 1):
        return 4, {
            "status": "escalate",
            "reason": "Only the initial review and one repair review are allowed.",
        }
    repo = Path(args.repo).expanduser().resolve()
    base = resolve_base(repo, args.base)
    patch, files = review_patch(repo, base, args.paths)
    candidate = {
        "base": base,
        "repair_round": args.repair_round,
        "gate_cmd": args.gate_cmd,
        "files": files,
        "diff_bytes": len(patch),
        "diff_sha256": hashlib.sha256(patch).hexdigest(),
    }

    # Keep project instructions, skill hooks and tool access out of the blind review.
    command = [
        args.claude_bin,
        "-p",
        BLIND_OPUS_PROMPT,
        "--model",
        args.model,
        "--output-format",
        "json",
        "--safe-mode",
        "--tools",
        "",
        "--no-session-persistence",
        "--disable-slash-commands",
        "--strict-mcp-config",
        "--mcp-config",
        '{"mcpServers":{}}',
    ]
    if args.dry_run:
        return 0, {
            "dry_run": True,
            "repo": str(repo),
            **candidate,
            "claude_cmd": command,
        }

    if not patch.strip():
        raise ValueError("Empty git diff. Check the original base and task files.")

    gate_proc = subprocess.run(args.gate_cmd, cwd=repo, shell=True, capture_output=True, text=True)
    if gate_proc.returncode != 0:
        return 1, {
            "status": "gate_failed",
            "gate_exit_code": gate_proc.returncode,
            "gate_tail": (gate_proc.stdout + "\n" + gate_proc.stderr)[-2000:],
            **candidate,
        }

    if review_patch(repo, base, args.paths) != (patch, files):
        raise ValueError("The patch changed during local checks. Verify the new candidate before review.")

    env = dict(os.environ)
    env.pop("CLAUDECODE", None)
    env.pop("ANTHROPIC_API_KEY", None)
    claude_proc = subprocess.run(
        command,
        cwd=repo,
        input=patch,
        env=env,
        capture_output=True,
        timeout=args.timeout,
        check=False,
    )
    if claude_proc.returncode != 0:
        error = claude_proc.stderr[:500].decode(errors="replace")
        raise ValueError(f"Blind Opus review failed ({claude_proc.returncode}): {error}")

    if review_patch(repo, base, args.paths) != (patch, files):
        raise ValueError("The patch changed during blind review. Recheck the new candidate.")
    review = extract_json_payload(claude_proc.stdout.decode())
    high_count = len(review["high_bugs"])
    ready = review["ship_ready"] and high_count == 0
    status, code = "ship_ready", 0
    if not ready:
        status, code = ("escalate", 4) if args.repair_round else ("needs_repair", 3)

    repair_path = Path(args.out).with_suffix(".repair.md")
    if status == "needs_repair":
        repair_path.parent.mkdir(parents=True, exist_ok=True)
        repair_path.write_text(build_repair_brief(review, args.gate_cmd), encoding="utf-8")

    receipt_src = json.dumps({"diff_sha256": candidate["diff_sha256"], "review": review}, sort_keys=True)
    return code, {
        "status": status,
        "gate_exit_code": 0,
        **candidate,
        "high_bugs_count": high_count,
        "medium_bugs_count": len(review["medium_bugs"]),
        "overall_score_0_to_10": review["overall_score_0_to_10"],
        "ship_ready": ready,
        "repair_brief": str(repair_path) if status == "needs_repair" else None,
        "review": review,
        "proof_receipt": hashlib.sha256(receipt_src.encode("utf-8")).hexdigest(),
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_cls = sub.add_parser("classify", help="Classify routing tier from target file paths")
    p_cls.add_argument("--files", nargs="+", required=True)
    p_cls.add_argument("--coupled", choices=("yes", "no", "auto"), default="auto")

    p_start = sub.add_parser("start", help="Print the fixed review base before the first edit or commit")
    p_start.add_argument("--repo", default=".")
    p_start.add_argument("--base", default="HEAD", help="Starting Git ref (default: HEAD)")

    p_rev = sub.add_parser("review", help="Run deterministic gate + blind Opus diff review")
    p_rev.add_argument("--repo", default=".")
    p_rev.add_argument("--base", required=True, help="Original object ID printed by start")
    p_rev.add_argument("--gate-cmd", required=True)
    p_rev.add_argument("--out", required=True)
    p_rev.add_argument("--model", default="opus")
    p_rev.add_argument("--claude-bin", default="claude")
    p_rev.add_argument("--timeout", type=int, default=300)
    p_rev.add_argument(
        "--repair-round",
        type=int,
        default=0,
        help="Current repair round (0=initial, 1=final repair; >1 escalates)",
    )
    p_rev.add_argument("--dry-run", action="store_true")
    p_rev.add_argument("paths", nargs="*", help="Task files. Name untracked additions explicitly after --.")

    args = parser.parse_args(argv)
    if args.cmd == "classify":
        coupled = None if args.coupled == "auto" else (args.coupled == "yes")
        print(json.dumps(classify_files(args.files, coupled=coupled), indent=2))
        return 0
    try:
        if args.cmd == "start":
            print(resolve_base(Path(args.repo).expanduser().resolve(), args.base))
            return 0
        code, report = run_review(args)
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        error = (
            exc.stderr.decode(errors="replace").strip()
            if isinstance(exc, subprocess.CalledProcessError)
            else str(exc)
        )
        print(f"Ship failed: {error}", file=sys.stderr)
        if args.cmd != "review":
            return 2
        code, report = 2, {"status": "review_failed", "reason": error}

    raw = json.dumps(report, indent=2)
    if not args.dry_run:
        out = Path(args.out)
        try:
            out.parent.mkdir(parents=True, exist_ok=True)
            out.write_text(raw + "\n", encoding="utf-8")
        except OSError as exc:
            print(f"Cannot write review report: {exc}", file=sys.stderr)
            return 2
    print(raw)
    return code


if __name__ == "__main__":
    raise SystemExit(main())
