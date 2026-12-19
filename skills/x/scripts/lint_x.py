#!/usr/bin/env python3
"""Deterministic linter for X build-in-public drafts (post, thread, article).

Zero external dependencies (Python 3 stdlib only). Checks length limits,
emdashes (ignoring CLI --flags and markdown horizontal rules), hashtags,
emojis, bookmark and B2C engagement bait, AI-slop/filler tells, stiff corporate
phrasing, OPSEC/secret leaks, reader-first opening hooks, and casual
3rd-5th grade readability/pacing.
"""

from __future__ import annotations

import argparse
import json
import math
import re
import statistics
import sys
from pathlib import Path
from typing import Any

# Prose emdash: unicode emdash/horizontal bar, or spaced `--` (never CLI `--flag` or `---`).
_EMDASH_RE = re.compile(r"[\u2014\u2015]|(?<=\s)--(?=\s)")
# Hashtags like #AI or #BuildInPublic (not markdown `# Heading` and not `#123` issue refs or `#FFD60A` hex).
_HASHTAG_RE = re.compile(r"(?:^|(?<=\s))#[A-Za-z][A-Za-z0-9_]{1,}\b")
_EMOJI_RE = re.compile(
    "["
    "\U0001f300-\U0001f5ff"
    "\U0001f600-\U0001f64f"
    "\U0001f680-\U0001f6ff"
    "\U0001f700-\U0001f77f"
    "\U0001f780-\U0001f7ff"
    "\U0001f800-\U0001f8ff"
    "\U0001f900-\U0001f9ff"
    "\U0001fa00-\U0001faff"
    "\u2600-\u27bf"
    "]+"
)
_BOOKMARK_BAIT_RE = re.compile(
    r"\b(?:bookmark\s+this|you\s+must\s+save|must\s+save\s+this|"
    r"save\s+this\s+(?:post|thread|now|before)|don['\u2019]t\s+scroll\s+past)\b",
    re.IGNORECASE,
)
_B2C_BAIT_RE = re.compile(
    r"\b(?:(?:wait\s+until|watch\s+(?:till|until))\s+the\s+end|"
    r"stop\s+scrolling|(?:nobody|no\s+one)\s+is\s+talking\s+about|"
    r"this\s+changes\s+everything|you\s+won['\u2019]t\s+believe)\b",
    re.IGNORECASE,
)
_CURLY_QUOTE_RE = re.compile(r"[\u201c\u201d\u2018\u2019]")
_AI_TELLS_RE = re.compile(
    r"\b(?:"
    r"delve|tapestry|pivotal|underscores?|testament|vibrant|groundbreaking|"
    r"game[- ]changer|seamlessly|unlock the power|in today'?s fast[- ]paced|"
    r"let'?s dive in|without further ado|at its core|it'?s not just about|"
    r"not only .{1,40} but also|synergy|thought leadership|mission[- ]critical|"
    r"value[- ]add|best[- ]in[- ]class|paradigm shift|actionable insights?|"
    r"in order to|due to the fact that|at this point in time|it is important to note"
    r")\b",
    re.IGNORECASE,
)
_STIFF_CORPORATE_RE = re.compile(
    r"\b(?:"
    r"utiliz(?:e|es|ed|ing)|leverag(?:e|es|ed|ing)|facilitat(?:e|es|ed|ing)|"
    r"streamlin(?:e|es|ed|ing)|empower(?:s|ed|ing)?|stakeholders?|"
    r"cross[- ]functional|client[- ]facing|data[- ]driven|furthermore|moreover|"
    r"additionally|consequently|nevertheless|here'?s what you need to know|"
    r"here'?s a breakdown|comprehensive guide|robust solution"
    r")\b",
    re.IGNORECASE,
)

# OPSEC / secret leak checks (build-in-public guardrail).
_OPSEC_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("local home path", re.compile(r"(?:/Users/[A-Za-z0-9._-]+/|/home/[A-Za-z0-9._-]+/)")),
    (
        "Tailscale CGNAT IP",
        re.compile(r"\b100\.(?:6[4-9]|[7-9]\d|1[01]\d|12[0-7])\.\d{1,3}\.\d{1,3}\b"),
    ),
    (
        "API key or token",
        re.compile(
            r"\b(?:sk-[A-Za-z0-9_-]{20,}|ghp_[A-Za-z0-9]{20,}|gho_[A-Za-z0-9]{20,}|"
            r"AIza[0-9A-Za-z_-]{25,}|xox[baprs]-[A-Za-z0-9-]{15,}|AKIA[0-9A-Z]{16})\b"
        ),
    ),
)

_SELF_CONGRAT_RE = re.compile(
    r"\b(?:"
    r"(?:i['\u2019]?m|we['\u2019]?re)\s+(?:so\s+)?(?:thrilled|excited|proud|humbled|honored|delighted)\s+to\s+(?:announce|share)|"
    r"(?:thrilled|excited|proud|humbled)\s+to\s+(?:announce|share)|"
    r"huge\s+milestone|big\s+announcement"
    r")\b",
    re.IGNORECASE,
)
_MODE_A_NUMBERED_RE = re.compile(r"(?m)^\s*\d+[.)]\s+\S")
_MODE_A_BULLET_RE = re.compile(r"(?m)^\s*[-•*]\s+\S")
_MODE_A_COLON_OPENER_RE = re.compile(r"(?m)^.{8,240}:\s*$")
_MODE_A_DIDACTIC_RE = re.compile(
    r"^\s*(?:before\s+you\b|if\s+(?:you|one)\b|stop\s+\w+ing\b|never\s+\w+\b|"
    r"here(?:'s|\s+is|\s+are)\s+|how\s+to\s+|why\s+most\b|most\s+people\b|"
    r"replace\s+\w+|save\s+llm\b)",
    re.IGNORECASE,
)
_MODE_A_APHORISM_CLOSER_RE = re.compile(
    r"(?:^|\n)(?:delete|keep|stop|start|save|build|ship|replace|code\s+is|routing\s+rule:|takeaway:|bottom\s+line:)"
    r"[^\n]{5,90}\.\s+[A-Z][^\n]{5,90}\.\s*$",
    re.IGNORECASE,
)
_TECH_JARGON_WORDS = frozenset({
    "deterministic", "telemetry", "orchestration", "heuristic", "heuristics", "invariant", "invariants",
    "calibration", "borda", "pairwise", "disprover", "falsification", "verdict", "verdicts",
    "prefix", "caching", "kv", "wal", "sqlite", "pty", "eval", "evals", "harness", "harnesses",
    "latency", "throughput", "sharding", "quantization", "token", "tokens", "rubric", "rubrics",
    "pipeline", "pipelines", "ratchet", "backpressure", "idempotent", "concurrency", "schema",
    "benchmark", "benchmarks", "linter", "linters", "middleware", "framework", "frameworks",
    "leniency", "variance", "baseline", "baselines", "holdout", "goodhart", "orchestrator",
})
_GLUE_WORDS = frozenset({
    "honestly", "tbh", "actually", "just", "yeah", "yep", "pretty", "weird", "wild", "turns",
    "felt", "feel", "feels", "guess", "stuff", "thing", "things", "basically", "literally",
    "still", "anyway", "mostly", "kinda", "sorta", "man", "lol", "fwiw", "realized", "noticed",
    "kept", "ripped", "deleted", "dumped", "tried", "ran", "hit", "broke", "works", "worked",
})

_YOU_WORDS = {"you", "your", "you're", "you'll", "you've", "you'd", "yourself", "yours"}
_I_WORDS = {"i", "my", "i'm", "i've", "i'll", "i'd", "me", "mine", "myself", "we", "our", "we're", "we've"}
_WORD_RE = re.compile(r"[A-Za-z][A-Za-z'’\-]*")
_SENT_SPLIT_RE = re.compile(r"(?<=[.!?])\s+(?=[A-Za-z0-9\"'(])")
_THREAD_SEP_RE = re.compile(r"(?m)^[ \t]*---+[ \t]*$")


def _count_syllables(word: str) -> int:
    w = re.sub(r"[^a-z]", "", word.lower())
    if not w:
        return 0
    if len(w) <= 3:
        return 1
    w = re.sub(r"(?:es|ed|e)$", "", w) or w
    groups = re.findall(r"[aeiouy]+", w)
    return max(1, len(groups))


def _strip_code_and_tables(text: str) -> str:
    cleaned = re.sub(r"```[\s\S]*?```", "\n", text)
    cleaned = re.sub(r"(?m)^[ \t]*#{1,6}\s+.*$", "\n", cleaned)
    cleaned = re.sub(r"(?m)^[ \t]*(?:---+|\*\*\*+|___+)[ \t]*$", "\n", cleaned)
    cleaned = re.sub(r"(?m)^[ \t]*\|.*\|[ \t]*$", "\n", cleaned)
    cleaned = re.sub(r"\[([^\]]+)\]\([^)]+\)", r"\1", cleaned)
    cleaned = re.sub(r"[*_`]+", "", cleaned)
    cleaned = re.sub(r"\n{3,}", "\n\n", cleaned)
    return cleaned.strip()


def _split_sentences(para: str) -> list[str]:
    parts = [s.strip() for s in _SENT_SPLIT_RE.split(para.strip()) if s.strip()]
    return parts or ([para.strip()] if para.strip() else [])


def compute_metrics(text: str) -> dict[str, float]:
    prose = _strip_code_and_tables(text)
    paragraphs = [p.strip() for p in re.split(r"\n\s*\n", prose) if p.strip()]
    if not paragraphs:
        return {
            "words": 0.0,
            "fk_grade": 0.0,
            "flesch_ease": 0.0,
            "one_sent_pct": 0.0,
            "p90_wpp": 0.0,
            "first_beat_words": 0.0,
            "you_pct": 0.0,
            "opening_you_count": 0.0,
            "opening_i_count": 0.0,
        }

    para_word_counts: list[int] = []
    para_sent_counts: list[int] = []
    sent_word_counts: list[int] = []
    all_words: list[str] = []
    opening_words: list[str] = []
    total_syllables = 0

    for para in paragraphs:
        p_words = _WORD_RE.findall(para)
        if not p_words:
            continue
        if len(para_word_counts) < 2:
            opening_words.extend(p_words)
        para_word_counts.append(len(p_words))
        valid_sents = 0
        for sent in _split_sentences(para):
            s_words = _WORD_RE.findall(sent)
            if not s_words:
                continue
            valid_sents += 1
            sent_word_counts.append(len(s_words))
            all_words.extend(s_words)
            total_syllables += sum(_count_syllables(w) for w in s_words)
        para_sent_counts.append(max(1, valid_sents))

    total_words = len(all_words)
    total_sentences = len(sent_word_counts)
    if total_words == 0 or total_sentences == 0:
        return {
            "words": 0.0,
            "fk_grade": 0.0,
            "flesch_ease": 0.0,
            "one_sent_pct": 0.0,
            "p90_wpp": 0.0,
            "first_beat_words": 0.0,
            "you_pct": 0.0,
            "opening_you_count": 0.0,
            "opening_i_count": 0.0,
        }

    avg_wps = total_words / total_sentences
    spw = total_syllables / total_words
    fk_grade = max(0.0, 0.39 * avg_wps + 11.8 * spw - 15.59)
    flesch_ease = max(0.0, min(100.0, 206.835 - 1.015 * avg_wps - 84.6 * spw))

    sorted_wpp = sorted(para_word_counts)
    if len(sorted_wpp) == 1:
        p90_wpp = float(sorted_wpp[0])
    else:
        pos = 0.9 * (len(sorted_wpp) - 1)
        lo = int(math.floor(pos))
        hi = int(math.ceil(pos))
        p90_wpp = sorted_wpp[lo] + (pos - lo) * (sorted_wpp[hi] - sorted_wpp[lo])

    one_sent_pct = 100.0 * sum(1 for c in para_sent_counts if c == 1) / len(para_sent_counts)
    norm_all = [w.lower().replace("\u2019", "'") for w in all_words]
    norm_open = [w.lower().replace("\u2019", "'") for w in opening_words]
    you_pct = 100.0 * sum(1 for w in norm_all if w in _YOU_WORDS) / total_words

    return {
        "words": float(total_words),
        "fk_grade": round(fk_grade, 2),
        "flesch_ease": round(flesch_ease, 2),
        "one_sent_pct": round(one_sent_pct, 1),
        "med_wpp": round(float(statistics.median(para_word_counts)), 1),
        "p90_wpp": round(p90_wpp, 1),
        "first_beat_words": float(para_word_counts[0]),
        "you_pct": round(you_pct, 2),
        "opening_you_count": float(sum(1 for w in norm_open if w in _YOU_WORDS)),
        "opening_i_count": float(sum(1 for w in norm_open if w in _I_WORDS)),
    }


def _scan_common(text: str, *, label: str) -> tuple[list[str], list[str]]:
    fails: list[str] = []
    warns: list[str] = []
    text_no_code = re.sub(r"```[\s\S]*?```", "", text)

    if _EMDASH_RE.search(text_no_code):
        fails.append(f"{label}: contains prohibited emdash (— or spaced --)")
    if _HASHTAG_RE.search(text_no_code):
        tags = sorted(set(_HASHTAG_RE.findall(text_no_code)))
        fails.append(f"{label}: contains hashtag(s): {', '.join(tags[:4])}")
    if _EMOJI_RE.search(text_no_code):
        fails.append(f"{label}: contains emoji")
    if _BOOKMARK_BAIT_RE.search(text_no_code):
        hit = _BOOKMARK_BAIT_RE.search(text_no_code)
        fails.append(f"{label}: contains cheap bookmark bait ({hit.group(0)!r})")
    if hit := _B2C_BAIT_RE.search(text_no_code):
        fails.append(f"{label}: contains B2C engagement bait ({hit.group(0)!r})")
    if _CURLY_QUOTE_RE.search(text_no_code):
        warns.append(f"{label}: contains curly quotes (use straight ASCII quotes)")
    tell_matches = sorted({m.group(0).lower() for m in _AI_TELLS_RE.finditer(text_no_code)})
    if tell_matches:
        fails.append(f"{label}: triggers AI-slop tell(s): {', '.join(tell_matches[:5])}")
    stiff_matches = sorted({m.group(0).lower() for m in _STIFF_CORPORATE_RE.finditer(text_no_code)})
    if stiff_matches:
        warns.append(
            f"{label}: stiff/corporate phrasing ({', '.join(stiff_matches[:5])}); swap for casual plain English"
        )

    if _SELF_CONGRAT_RE.search(text_no_code):
        hit = _SELF_CONGRAT_RE.search(text_no_code)
        warns.append(f"{label}: self-congratulatory announcement phrasing ({hit.group(0)!r}); lead with the concrete result")

    for kind, pattern in _OPSEC_PATTERNS:
        if pattern.search(text):
            fails.append(f"{label}: potential OPSEC leak ({kind})")

    return fails, warns


def _scan_mode_a_ai_smell(text: str, *, label: str) -> tuple[list[str], list[str]]:
    """Mode-A (short post / quote) AI-smell checks: block checklists, colon-openers, aphorism closers, jargon walls."""
    fails: list[str] = []
    warns: list[str] = []
    text_no_code = re.sub(r"```[\s\S]*?```", "", text)

    if _MODE_A_NUMBERED_RE.search(text_no_code):
        fails.append(f"{label}: numbered list in Mode-A short post/quote (write organic prose or switch to --mode thread)")
    if _MODE_A_BULLET_RE.search(text_no_code):
        fails.append(f"{label}: bullet list in Mode-A short post/quote (write organic prose or switch to --mode thread)")
    if _MODE_A_COLON_OPENER_RE.search(text_no_code):
        fails.append(f"{label}: colon-opener setup line in Mode-A short post/quote (say the take straight)")
    if _MODE_A_APHORISM_CLOSER_RE.search(text_no_code):
        fails.append(f"{label}: aphorism closer ('Delete X. Keep Y.') reads like templated AI copy")
    if _MODE_A_DIDACTIC_RE.search(text_no_code):
        warns.append(f"{label}: didactic opener ('Before you...' / 'Here's...' / 'Replace...') sounds like DevRel copy")

    words = [w.lower().replace("\u2019", "'") for w in _WORD_RE.findall(text_no_code)]
    if len(words) >= 14:
        fp_cnt = sum(1 for w in words if w in _I_WORDS)
        jargon_per_100 = 100.0 * sum(1 for w in words if w in _TECH_JARGON_WORDS) / len(words)
        glue_per_100 = 100.0 * sum(1 for w in words if w in _GLUE_WORDS) / len(words)
        if fp_cnt == 0 and jargon_per_100 >= 8.0 and glue_per_100 < 1.0:
            warns.append(
                f"{label}: disembodied jargon wall ({jargon_per_100:.1f} jargon/100w, 0 first-person, 0 conversational glue)"
            )

    return fails, warns


def _has_reusable_artifact(text: str) -> bool:
    has_table = bool(re.search(r"(?m)^[ \t]*\|.+\|[ \t]*\n[ \t]*\|[ \t:|\-]+\|[ \t]*$", text))
    has_numbered = len(re.findall(r"(?m)^[ \t]*\d+\.\s+\S", text)) >= 3
    has_bullets = len(re.findall(r"(?m)^[ \t]*[-*]\s+\S", text)) >= 3
    has_code = "```" in text
    return has_table or has_numbered or has_bullets or has_code


def lint_text(
    text: str,
    *,
    mode: str,
    long_post: bool = False,
    has_media: bool = False,
) -> dict[str, Any]:
    cleaned = (text or "").strip()
    fails: list[str] = []
    warns: list[str] = []
    summary: dict[str, Any] = {"mode": mode}

    if not cleaned:
        return {"ok": False, "fails": ["empty draft"], "warns": [], "summary": summary}

    if mode in ("post", "quote"):
        f, w = _scan_common(cleaned, label=mode)
        fails.extend(f)
        warns.extend(w)
        char_len = len(cleaned)
        max_chars = 900 if long_post else (320 if has_media else 280)
        summary["chars"] = char_len
        summary["max_chars"] = max_chars
        summary["voice_mode"] = "B" if long_post else "A"
        if char_len < 15:
            fails.append(f"{mode}: too short ({char_len} chars)")
        if char_len > max_chars:
            fails.append(f"{mode}: exceeds {max_chars} chars ({char_len} chars)")
        if long_post:
            first_block = re.split(r"\n\s*\n", cleaned, maxsplit=1)[0].strip()
            summary["fold_hook_chars"] = len(first_block)
            if len(first_block) > 240:
                warns.append(
                    f"{mode}: opening block before blank line is {len(first_block)} chars (keep <= 240 chars above 'Show more')"
                )
        else:
            # Mode A (short standalone post / quote): natural 'I'/'my' is encouraged; flag AI checklist/template smell.
            af, aw = _scan_mode_a_ai_smell(cleaned, label=mode)
            fails.extend(af)
            warns.extend(aw)
        m = compute_metrics(cleaned)
        summary["metrics"] = m
        if m["words"] >= 20 and m["fk_grade"] > 7.5:
            warns.append(
                f"{mode}: FK Grade {m['fk_grade']:.1f} reads formal/dense (aim for casual plain prose)"
            )

    elif mode == "thread":
        posts = [p.strip() for p in _THREAD_SEP_RE.split(cleaned) if p.strip()]
        summary["post_count"] = len(posts)
        summary["post_chars"] = [len(p) for p in posts]
        if len(posts) < 2:
            fails.append("thread: split thread posts with `---` on its own line (found < 2 posts)")
        for idx, post in enumerate(posts, start=1):
            label = f"post {idx}"
            f, w = _scan_common(post, label=label)
            fails.extend(f)
            warns.extend(w)
            if len(post) > 280:
                fails.append(f"{label}: exceeds 280 chars ({len(post)} chars)")
            elif len(post) < 20:
                fails.append(f"{label}: too short ({len(post)} chars)")
        if posts:
            m1 = compute_metrics(posts[0])
            if m1["opening_i_count"] > 0 and m1["opening_you_count"] == 0:
                warns.append(
                    "post 1: opening hook focuses on 'I' with zero 'you'/'your' reader address"
                )
            m_all = compute_metrics("\n\n".join(posts))
            summary["metrics"] = m_all
            if m_all["words"] >= 25 and m_all["fk_grade"] > 7.5:
                warns.append(
                    f"thread: FK Grade {m_all['fk_grade']:.1f} reads formal/dense (aim for casual 3rd-5th grade prose)"
                )
        if not _has_reusable_artifact(cleaned):
            warns.append(
                "thread: no clear reusable checklist, table, or code snippet detected (add a save-worthy artifact)"
            )

    elif mode == "article":
        f, w = _scan_common(cleaned, label="article")
        fails.extend(f)
        warns.extend(w)
        m = compute_metrics(cleaned)
        summary["metrics"] = m
        summary["has_artifact"] = _has_reusable_artifact(cleaned)
        if m["fk_grade"] > 8.0:
            fails.append(f"article: FK Grade {m['fk_grade']:.1f} exceeds hard ceiling (8.0)")
        elif m["fk_grade"] > 6.0:
            warns.append(f"article: FK Grade {m['fk_grade']:.1f} above casual target (<= 6.0)")
        if m["p90_wpp"] > 85:
            fails.append(f"article: wall of text (P90 paragraph length {m['p90_wpp']:.0f}w > 85w)")
        elif m["p90_wpp"] > 60:
            warns.append(f"article: P90 paragraph length {m['p90_wpp']:.0f}w (target <= 60w)")
        if m["one_sent_pct"] < 40.0:
            warns.append(f"article: 1-sentence beats at {m['one_sent_pct']:.0f}% (target >= 40%)")
        if m["first_beat_words"] > 30:
            warns.append(f"article: opening hook beat is {m['first_beat_words']:.0f}w (target <= 20w)")
        if m["you_pct"] < 0.8:
            warns.append(f"article: direct reader address ('you'/'your') is {m['you_pct']:.1f}% (target >= 1.5%)")
        if m["opening_i_count"] > 0 and m["opening_you_count"] == 0:
            warns.append(
                "article: opening 2 beats focus on 'I' with zero 'you'/'your' reader address"
            )
        if not summary["has_artifact"]:
            warns.append(
                "article: no comparison table, numbered checklist, or code block found (add 1 save-worthy artifact)"
            )
    else:
        fails.append(f"unknown mode: {mode}")

    return {"ok": len(fails) == 0, "fails": fails, "warns": warns, "summary": summary}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Lint an X build-in-public draft.")
    parser.add_argument("file", nargs="?", help="Path to markdown/text draft (or omit to read stdin)")
    parser.add_argument("--mode", choices=("quote", "post", "thread", "article"), default="post")
    parser.add_argument("--long", action="store_true", help="Allow X Premium Mode-B long post (<= 900 chars)")
    parser.add_argument("--has-media", action="store_true", help="Allow <= 320 chars on Mode-A post/quote with attached visual")
    parser.add_argument("--json", action="store_true", help="Emit JSON output")
    args = parser.parse_args(argv)

    text = Path(args.file).read_text(encoding="utf-8") if args.file else sys.stdin.read()

    result = lint_text(text, mode=args.mode, long_post=args.long, has_media=args.has_media)
    if args.json:
        print(json.dumps(result, indent=2))
    else:
        status = "PASS" if result["ok"] else "FAIL"
        print(f"[{status}] mode={args.mode} summary={json.dumps(result['summary'])}")
        for item in result["fails"]:
            print(f"  FAIL: {item}")
        for item in result["warns"]:
            print(f"  WARN: {item}")

    return 0 if result["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
