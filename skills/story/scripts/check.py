#!/usr/bin/env python3
"""Check explicit manuscript constraints. No style scores or automated rewrites."""

import argparse
import re
import sys
from pathlib import Path


def check(
    text,
    *,
    minimum=None,
    maximum=None,
    first=None,
    last=None,
    keep=(),
    avoid=(),
    count_lines=(),
    paragraphs=None,
    keep_each=(),
    replace_only=None,
):
    text = text.strip()
    words = len(text.split())
    issues = []
    if not words:
        issues.append("Empty text")
    if minimum is not None and words < minimum:
        issues.append(f"Short by {minimum - words} words")
    if maximum is not None and words > maximum:
        issues.append(f"Over by {words - maximum} words")
    if first is not None and not text.startswith(first):
        issues.append("Wrong opening text")
    if last is not None and not text.endswith(last):
        issues.append("Wrong closing text")
    if replace_only is not None:
        original, old = replace_only
        original = original.strip()
        if not old or old not in original or original.find(old) != original.rfind(old):
            raise ValueError("Select one unique, nonempty span in the original")
        before, _, after = original.partition(old)
        if not text.startswith(before) or not text.endswith(after):
            issues.append("Text outside the selected span changed")
        elif len(text) < len(before) + len(after):
            issues.append("The unchanged portions overlap")
        else:
            new = text[len(before) : len(text) - len(after)]
            if not new.strip() or new.strip() == old.strip():
                issues.append("The requested replacement is missing or unchanged")
    for index, fragment in enumerate(keep, start=1):
        if not fragment or fragment not in text:
            issues.append(f"Missing or altered protected text {index}")
    for index, fragment in enumerate(avoid, start=1):
        if not fragment:
            raise ValueError("Excluded text must be nonempty")
        if fragment in text:
            issues.append(f"Found excluded text {index}")
    if paragraphs is not None or keep_each:
        blocks = re.split(r"\r?\n(?:[ \t]*\r?\n)+", text) if text else []
        if paragraphs is not None:
            if paragraphs < 1:
                raise ValueError("Paragraph count must be positive")
            if len(blocks) != paragraphs:
                issues.append(f"Expected {paragraphs} paragraphs, found {len(blocks)}")
        for index, fragment in enumerate(keep_each, start=1):
            if not fragment:
                raise ValueError("Protected text must be nonempty")
            for n, block in enumerate(blocks, start=1):
                if fragment not in block:
                    issues.append(f"Paragraph {n} missing protected text {index}")
    for expected, pattern in count_lines:
        expected = int(expected)
        if expected < 0:
            raise ValueError("Line counts must be nonnegative")
        match = re.compile(pattern).fullmatch
        actual = sum(bool(match(line)) for line in text.splitlines())
        if actual != expected:
            issues.append(
                f"Expected {expected} lines matching {pattern!r}, found {actual}"
            )
    return words, issues


def main():
    parser = argparse.ArgumentParser(
        description=__doc__,
        epilog="Counts whitespace-delimited words. Literal tests are case-sensitive. "
        "Outer whitespace is ignored. Example: %(prog)s draft.txt --min 240 "
        "--max 320 --keep 'Muir' --count-lines 3 'Chapter [0-9]+'",
    )
    parser.add_argument(
        "path", help="Plain text file containing the requested unit, or - for stdin"
    )
    parser.add_argument("--min", type=int, dest="minimum")
    parser.add_argument("--max", type=int, dest="maximum")
    parser.add_argument("--first", help="Required literal prefix")
    parser.add_argument("--last", help="Required literal suffix")
    parser.add_argument(
        "--replace-only",
        nargs=2,
        metavar=("ORIGINAL_FILE", "OLD_TEXT"),
        help="Require a replacement of one unique span and preserve all surrounding text.",
    )
    parser.add_argument(
        "--paragraphs",
        type=int,
        help="Require N paragraphs separated by blank lines",
        metavar="N",
    )
    parser.add_argument(
        "--keep-each",
        action="append",
        default=[],
        metavar="TEXT",
        help="Require literal text in every paragraph. Repeatable.",
    )
    parser.add_argument(
        "--keep",
        action="append",
        default=[],
        help="Literal text to preserve. Repeatable.",
    )
    parser.add_argument(
        "--avoid",
        action="append",
        default=[],
        help="Literal text to exclude. Repeatable.",
    )
    parser.add_argument(
        "--count-lines",
        nargs=2,
        action="append",
        default=[],
        metavar=("N", "REGEX"),
        help="Require N whole lines matching the pattern. Repeatable.",
    )
    options = vars(parser.parse_args())
    path = options.pop("path")
    lo, hi = options["minimum"], options["maximum"]
    if any(n is not None and n < 0 for n in [lo, hi]) or (
        lo is not None and hi is not None and lo > hi
    ):
        parser.error("Invalid word range")
    try:
        if options["replace_only"] is not None:
            original, old = options["replace_only"]
            options["replace_only"] = (
                Path(original).read_text(encoding="utf-8-sig"),
                old,
            )
        text = (
            sys.stdin.read()
            if path == "-"
            else Path(path).read_text(encoding="utf-8-sig")
        )
        count, issues = check(text, **options)
    except (OSError, ValueError, re.error) as exc:
        parser.error(str(exc))
    print(f"{count} whitespace-delimited words")
    for issue in issues:
        print(issue, file=sys.stderr)
    return 1 if issues else 0


if __name__ == "__main__":
    raise SystemExit(main())
