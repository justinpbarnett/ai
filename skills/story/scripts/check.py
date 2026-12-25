#!/usr/bin/env python3
"""Check explicit manuscript constraints. No style scores or automated rewrites."""

import argparse
import sys
from pathlib import Path


def check(text, *, minimum=None, maximum=None, first=None, last=None, keep=()):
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
    for index, fragment in enumerate(keep, start=1):
        if not fragment or fragment not in text:
            issues.append(f"Missing or altered protected text {index}")
    return words, issues


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "path", help="Plain text file containing the requested unit, or - for stdin"
    )
    parser.add_argument("--min", type=int, dest="minimum")
    parser.add_argument("--max", type=int, dest="maximum")
    parser.add_argument("--first", help="Required literal prefix")
    parser.add_argument("--last", help="Required literal suffix")
    parser.add_argument(
        "--keep",
        action="append",
        default=[],
        help="Literal text to preserve. Repeatable.",
    )
    options = vars(parser.parse_args())
    path = options.pop("path")
    lo, hi = options["minimum"], options["maximum"]
    if any(n is not None and n < 0 for n in [lo, hi]) or (
        lo is not None and hi is not None and lo > hi
    ):
        parser.error("Invalid word range")
    try:
        text = (
            sys.stdin.read()
            if path == "-"
            else Path(path).read_text(encoding="utf-8-sig")
        )
    except (OSError, UnicodeError) as exc:
        parser.error(str(exc))
    count, issues = check(text, **options)
    print(f"{count} whitespace-delimited words")
    for issue in issues:
        print(issue, file=sys.stderr)
    return 1 if issues else 0


if __name__ == "__main__":
    raise SystemExit(main())
