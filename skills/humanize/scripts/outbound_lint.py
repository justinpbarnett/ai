#!/usr/bin/env python3
"""Check outbound copy against its channel's style and length limits."""

from __future__ import annotations

import importlib.util
import re
import sys
from pathlib import Path
from typing import Any

_REPO_ROOT = Path(__file__).resolve().parents[3]
CHANNELS = ("slack", "comment", "email", "ticket", "pr")


def _load(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    if spec is None or spec.loader is None:
        raise ImportError(f"Cannot load {path}")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


outbound_prose = _load("_dev_ai_outbound_prose", _REPO_ROOT / "harness" / "lib" / "outbound_prose.py")


def _phrases(terms: str) -> re.Pattern[str]:
    alternatives = "|".join(r"\s+".join(map(re.escape, term.split())) for term in terms.split("|"))
    return re.compile(r"(?<![A-Za-z0-9_])(?:" + alternatives + r")(?![A-Za-z0-9_])", re.I | re.ASCII)


_SLOP = _phrases(
    "delve|delves|delved|delving|streamline|streamlines|streamlined|streamlining|"
    "leverage|leverages|leveraged|leveraging|synergy|synergies|synergize|synergistic|"
    "holistic|holistically|tapestry|beacon|testament|pivotal|paramount|underscore|"
    "underscores|underscoring|foster|fosters|fostering|interplay|intricate|garner|"
    "garners|garnered|embark|ever-evolving|evolving landscape|fast-paced|game-changer|"
    "game-changing|groundbreaking|cutting-edge|state-of-the-art|best-in-class|world-class|"
    "enterprise-grade|mission-critical|value-added|value-add|thought leadership|"
    "paradigm shift|actionable insights|seamlessly|seamless|effortlessly|effortless|"
    "supercharge|unleash|empower|empowers|empowered|empowering|utilize|utilizes|utilized|"
    "utilizing|utilization|facilitate|facilitates|facilitated|facilitating|stakeholder|"
    "stakeholders|cross-functional|robust solution|comprehensive guide|comprehensive overview|"
    "deep dive|dive into|dives into|diving into|circle back|touch base|move the needle|"
    "low-hanging fruit|boil the ocean|double down|drill down|spearhead|catalyze|revolutionize|"
    "transformative|indelible mark|vibrant|rich heritage|unprecedented|myriad|plethora|"
    "aforementioned|henceforth|therein|whilst|amongst|furthermore|moreover|additionally|"
    "consequently|nevertheless|in conclusion|to summarize|in summary"
)
_FILLER = _phrases(
    "i hope this finds you well|hope this email finds you well|hope you're doing well|"
    "hope you are doing well|i hope this helps|happy to help|glad to help|i'd be happy to|"
    "i would be happy to|more than happy to|always happy to|please don't hesitate to reach out|"
    "don't hesitate to reach out|do not hesitate to reach out|feel free to reach out|"
    "please feel free to|reach out if you have any questions|let me know if you have any questions|"
    "please let me know if you have any questions|if you have any questions or concerns|"
    "if you need anything else|thank you for your patience|thank you for your time and consideration|"
    "thanks for bringing this to my attention|great question|that's a great question|"
    "you're absolutely right|you are absolutely right|here's a breakdown|here's what you need to know|"
    "without further ado|let's dive in|it's worth noting|it is worth noting|it is important to note|"
    "it's important to note|it should be noted|please note that|in today's fast-paced|at its core|"
    "due to the fact that|at this point in time|in order to|as per my last email|going forward|"
    "moving forward|at the end of the day|has the ability to|have the ability to|"
    "the future looks bright|exciting times ahead|the real question is"
)
_EMOJI = re.compile(
    r"[\U0001F300-\U0001FAFF\u2600-\u26FF\u2700-\u27BF]"
    r"(?:\uFE0F|\u200D[\U0001F300-\U0001FAFF\u2600-\u26FF\u2700-\u27BF\uFE0F]*)*"
)
_CERTAINLY = re.compile(r"(?:^\s*|[.!?]\s+)(certainly\s*[!,])", re.I)
_FLAG = re.compile(r"(?:^|(?<=[\s(\[]))--?[A-Za-z][\w-]*(?:=[^\s)\],;]+)?")
_BULLET = re.compile(r"^\s*(?:[-*+]|\d+[.)])\s+")
_INLINE_HEADER = re.compile(_BULLET.pattern + r"\*\*[^*\n]{1,40}:\*\*")
_HEADER = re.compile(r"^\s*#{1,6}(?:\s|$)")
_WORD = re.compile(r"[A-Za-z0-9]+(?:['\u2019-][A-Za-z0-9]+)*")
_MASK = re.compile(r"(?<=\d)\.(?=\d)|\b(?:e\.g|i\.e|etc|vs|Dr|Mr|Mrs|Ms|Jr|Sr)\.", re.I)
_SENTENCE_END = re.compile(r"[.!?]+(?:\s|$)")


def _violation(rule: str, match: str, line: int, message: str, *, code: str | None = None) -> dict:
    return {"rule": rule, "code": code or rule, "match": match, "line": line, "message": message}


def scan_ai_slop(text: str) -> list[dict]:
    return _scan_phrases(outbound_prose.strip_markdown_code(text, inline=" code ", url="url"))


def _scan_phrases(prose: str) -> list[dict]:
    prose = _FLAG.sub("flag", prose.replace("\u2019", "'"))
    hits = []
    for rule, pattern in (
        ("AI_SLOP", _SLOP),
        ("AI_FILLER", _FILLER),
        ("AI_FILLER", _CERTAINLY),
        ("DECORATIVE_EMOJI", _EMOJI),
    ):
        offset, line = 0, 1
        for match in pattern.finditer(prose):
            group = match.lastindex or 0
            line += prose.count("\n", offset, match.start(group))
            offset = match.start(group)
            phrase = " ".join(match[group].split())
            message = (
                "Remove decorative emoji."
                if rule == "DECORATIVE_EMOJI"
                else f"Remove or rewrite '{phrase}'."
            )
            hits.append(_violation(rule, phrase, line, message))
    return hits


def _paragraph_starts(lines: list[str], email: bool) -> list[int]:
    """Count contiguous prose runs, keeping the original source line numbers."""
    body = [(i, line.strip()) for i, line in enumerate(lines, 1) if line.strip()]
    if email:
        if body and re.match(r"subject:", body[0][1], re.I):
            body.pop(0)
        if body and re.fullmatch(r"(?:hi|hey|hello|dear)\b.*,", body[0][1], re.I):
            body.pop(0)
        closing = r"(?:thanks|best|cheers),"
        if body and re.fullmatch(closing + r"(?:\s+[\w.' -]+)?", body[-1][1], re.I):
            body.pop()
        elif len(body) >= 2 and body[-2][0] + 1 == body[-1][0] and re.fullmatch(closing, body[-2][1], re.I):
            del body[-2:]
    starts = []
    previous = -1
    for number, line in body:
        if _BULLET.match(line):
            continue
        if number != previous + 1:
            starts.append(number)
        previous = number
    return starts


def _lint_ste(text: str, repo_root: Path) -> dict:
    from contextlib import redirect_stdout
    from io import StringIO

    try:
        script = outbound_prose.find_ste_lint_script(repo_root=repo_root)
        if script is None or not script.is_file():
            raise FileNotFoundError(f"ste-lint.py script not found ({script or 'no candidate path'})")
        # Keep stdout reserved for a single CLI report or guard decision.
        with redirect_stdout(StringIO()):
            ste_lint = _load("_dev_ai_ste_lint", script)
            data = ste_lint.lint(text, mode="flavored")
        if (
            type(data["passed"]) is not bool
            or type(data["total"]) is not int
            or type(data["em_dash(slop-marker)"]) is not int
        ):
            raise ValueError("Invalid ste-lint.py result")
        report = outbound_prose.summarize_ste(data, script, "flavored")
        report["passed"] = data["passed"] and report["passed"]
        return report
    except (Exception, SystemExit) as exc:
        # An invalid override must deny the draft without terminating the hook.
        return {"ok": False, "passed": False, "error": str(exc)}


def lint_text(text: str, *, channel: str, repo_root: Path = _REPO_ROOT) -> dict[str, Any]:
    if channel not in CHANNELS:
        raise ValueError(f"Unknown channel {channel!r}")

    issues = []
    if not text.strip():
        issues.append(_violation("EMPTY", "", 1, "Write a message."))
    for hit in outbound_prose.scan_ai_typography(text):
        issues.append(
            _violation(
                "AI_TELL_TYPOGRAPHY",
                hit["match"],
                hit["line"],
                outbound_prose.format_typography_failure([hit]),
                code=hit["kind"],
            )
        )
    prose = outbound_prose.strip_markdown_code(text, inline=" code ", url="url")
    issues.extend(_scan_phrases(prose))
    lines = prose.splitlines()
    words = len(_WORD.findall(prose))
    masked = _MASK.sub(lambda m: m[0].replace(".", "_"), prose)
    sentences = sum(bool(part.strip()) for part in _SENTENCE_END.split(masked))
    bullets = [n for n, line in enumerate(lines, 1) if _BULLET.match(line)]
    email = channel == "email"
    paragraphs = _paragraph_starts(lines, email)
    ste = None

    if channel in ("ticket", "pr"):
        ste = _lint_ste(text, repo_root)
        if not ste["passed"]:
            rule = "STE_LINT_FAILED" if ste["ok"] else "STE_LINT_UNAVAILABLE"
            issues.append(_violation(rule, "ste-lint.py", 1, outbound_prose.format_ste_failure(ste)))
    else:
        for n, line in enumerate(lines, 1):
            if _HEADER.match(line):
                issues.append(_violation("NO_MARKDOWN_HEADERS", line.strip(), n, "Remove the heading."))
            if match := _INLINE_HEADER.match(line):
                issues.append(
                    _violation("INLINE_HEADER_BULLET", match[0].strip(), n, "Remove the bold label.")
                )

        word_limit = 120 if email else 55
        bullet_limit = 3 if email else 2
        if words > word_limit:
            issues.append(_violation("WORD_BUDGET", str(words), 1, f"Use at most {word_limit} words."))
        if not email and sentences > 3:
            issues.append(_violation("SENTENCE_BUDGET", str(sentences), 1, "Use at most 3 sentences."))
        if len(bullets) > bullet_limit:
            issues.append(
                _violation(
                    "BULLET_WALL",
                    str(len(bullets)),
                    bullets[bullet_limit],
                    f"Use at most {bullet_limit} bullets.",
                )
            )
        paragraph_limit = 1 if bullets else 2
        if email and len(paragraphs) > paragraph_limit:
            issues.append(
                _violation(
                    "PARAGRAPH_BUDGET",
                    str(len(paragraphs)),
                    paragraphs[paragraph_limit],
                    f"Use at most {paragraph_limit} body paragraph(s).",
                )
            )

    return {
        "ok": not issues,
        "passed": not issues,
        "channel": channel,
        "words": words,
        "sentences": sentences,
        "paragraphs": len(paragraphs),
        "bullets": len(bullets),
        "violations": sorted(issues, key=lambda v: v["line"]),
        "ste": ste,
    }


def main(argv: list[str] | None = None) -> int:
    import argparse

    class Parser(argparse.ArgumentParser):
        def error(self, message):
            super().error(message.encode("ascii", "backslashreplace").decode("ascii"))

    parser = Parser(prog="outbound-lint", description=__doc__, allow_abbrev=False)
    parser.add_argument("--channel", required=True, choices=CHANNELS)
    source = parser.add_mutually_exclusive_group()
    source.add_argument("--file", type=Path)
    source.add_argument("--stdin", action="store_true")
    parser.add_argument("--json", action="store_true")
    parser.add_argument("--check", action="store_true", help="Exit 1 on any violation (default).")
    args = parser.parse_args(argv)
    try:
        text = args.file.read_text(encoding="utf-8") if args.file else sys.stdin.read()
    except (OSError, UnicodeError) as exc:
        parser.error(str(exc))

    result = lint_text(text, channel=args.channel)
    stats = "channel={channel} words={words} sentences={sentences}".format(**result)
    if not args.json and result["passed"]:
        print(f"PASS {stats}")
        return 0

    import json

    if args.json:
        print(json.dumps(result))
    else:
        for issue in result["violations"]:
            match = json.dumps(issue["match"])[1:-1]
            print(
                f"FAIL {stats} line={issue['line']} rule={issue['rule']} "
                f"match={match} msg={json.dumps(issue['message'])}"
            )
    return 0 if result["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
