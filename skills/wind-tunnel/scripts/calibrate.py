#!/usr/bin/env python3
"""Zero-dependency calibration, Spearman validation, and X Heavy-Ranker scoring module.

Can run standalone against a user CSV/JSONL post history + cached simulation output,
or be imported by ``wind_tunnel.py`` for the ``calibrate`` subcommand and scoring math.
"""

from __future__ import annotations

import argparse
import csv
import hashlib
import json
import math
import re
import statistics
import sys
from collections import defaultdict
from pathlib import Path
from typing import Any

ARCHETYPE_MACRO: dict[str, str] = {
    "casual_2sec_scroller": "scroller",
    "adjacent_curious_dev": "scroller",
    "silent_domain_practitioner": "practitioner",
    "oss_builder_tinkerer": "practitioner",
    "founder_operator": "practitioner",
    "builder_peer_in_the_trenches": "practitioner",
    "cynical_staff_eng": "skeptic",
    "ml_eval_skeptic": "skeptic",
    "scaling_bitter_lesson_purist": "skeptic",
    "x_native_ai_radar": "skeptic",
    "anti_hype_reply_guy": "amplifier_critic",
    "trend_amplifier": "amplifier_critic",
}

ARCHETYPE_TO_SEGMENT: dict[str, str] = {
    "silent_domain_practitioner": "infra_engineer",
    "cynical_staff_eng": "infra_engineer",
    "oss_builder_tinkerer": "indie_builder",
    "builder_peer_in_the_trenches": "indie_builder",
    "ml_eval_skeptic": "ml_researcher",
    "scaling_bitter_lesson_purist": "ml_researcher",
    "founder_operator": "founder_operator",
    "trend_amplifier": "broad_tech",
    "casual_2sec_scroller": "broad_tech",
    "adjacent_curious_dev": "broad_tech",
    "anti_hype_reply_guy": "skeptic_critic",
    "x_native_ai_radar": "skeptic_critic",
}

# Adjacency / quote-reply spillover bridge weights across X feed cohorts
ARCHETYPE_BRIDGE_GRAPH: dict[str, tuple[tuple[str, float], ...]] = {
    "casual_2sec_scroller": (("adjacent_curious_dev", 0.35), ("trend_amplifier", 0.25)),
    "adjacent_curious_dev": (("casual_2sec_scroller", 0.45), ("oss_builder_tinkerer", 0.30)),
    "silent_domain_practitioner": (("cynical_staff_eng", 0.50), ("oss_builder_tinkerer", 0.40), ("builder_peer_in_the_trenches", 0.35), ("trend_amplifier", 0.25)),
    "oss_builder_tinkerer": (("builder_peer_in_the_trenches", 0.55), ("silent_domain_practitioner", 0.40), ("adjacent_curious_dev", 0.35), ("trend_amplifier", 0.35)),
    "founder_operator": (("trend_amplifier", 0.45), ("builder_peer_in_the_trenches", 0.35), ("casual_2sec_scroller", 0.25)),
    "builder_peer_in_the_trenches": (("x_native_ai_radar", 0.45), ("oss_builder_tinkerer", 0.45), ("silent_domain_practitioner", 0.35), ("trend_amplifier", 0.30)),
    "cynical_staff_eng": (("silent_domain_practitioner", 0.45), ("ml_eval_skeptic", 0.40), ("anti_hype_reply_guy", 0.35)),
    "ml_eval_skeptic": (("scaling_bitter_lesson_purist", 0.55), ("cynical_staff_eng", 0.40), ("silent_domain_practitioner", 0.30)),
    "scaling_bitter_lesson_purist": (("ml_eval_skeptic", 0.55), ("founder_operator", 0.30), ("trend_amplifier", 0.25)),
    "x_native_ai_radar": (("builder_peer_in_the_trenches", 0.50), ("anti_hype_reply_guy", 0.45), ("trend_amplifier", 0.40)),
    "anti_hype_reply_guy": (("x_native_ai_radar", 0.50), ("cynical_staff_eng", 0.35), ("casual_2sec_scroller", 0.25)),
    "trend_amplifier": (("casual_2sec_scroller", 0.55), ("adjacent_curious_dev", 0.50), ("founder_operator", 0.40), ("x_native_ai_radar", 0.35), ("oss_builder_tinkerer", 0.30)),
}

# Baseline visibility prior + topic affinity terms per archetype for deterministic For-You gate
ARCHETYPE_AFFINITY: dict[str, tuple[float, frozenset[str]]] = {
    "casual_2sec_scroller": (0.28, frozenset({"fast", "crazy", "shocking", "simple", "story", "bug", "free", "ai", "app", "hack", "today", "built", "wow", "dead", "killed"})),
    "adjacent_curious_dev": (0.26, frozenset({"why", "explained", "simple", "how", "guide", "story", "dev", "web", "app", "tool", "learn", "turns", "works"})),
    "silent_domain_practitioner": (0.38, frozenset({"config", "table", "benchmark", "latency", "throughput", "memory", "sqlite", "cache", "kv", "kernel", "cpu", "gpu", "trace", "postmortem", "production", "cmd", "cli", "flags", "repro"})),
    "oss_builder_tinkerer": (0.36, frozenset({"oss", "open", "repo", "github", "local", "hack", "tool", "cli", "script", "hardware", "mac", "gpu", "model", "ollama", "vllm", "llama", "shipped", "built"})),
    "founder_operator": (0.30, frozenset({"cost", "price", "margin", "revenue", "team", "velocity", "growth", "users", "market", "competitor", "startup", "launch", "economics", "leverage", "speed", "dollar"})),
    "builder_peer_in_the_trenches": (0.42, frozenset({"honestly", "ripped", "deleted", "tested", "measured", "harness", "box", "terminal", "agent", "agents", "eval", "broken", "shipped", "noticed", "fixed", "weekend"})),
    "cynical_staff_eng": (0.32, frozenset({"baseline", "failure", "tradeoff", "architecture", "distributed", "lock", "race", "consistency", "latency", "postmortem", "overhead", "bottleneck", "memory", "production", "scale"})),
    "ml_eval_skeptic": (0.26, frozenset({"eval", "evals", "benchmark", "ablation", "baseline", "sample", "holdout", "spearman", "accuracy", "pass", "score", "dataset", "contamination", "variance", "control", "stat"})),
    "scaling_bitter_lesson_purist": (0.24, frozenset({"scaling", "compute", "verifier", "rl", "training", "frontier", "model", "weights", "tokens", "inference", "distill", "reasoning", "bitter", "search"})),
    "x_native_ai_radar": (0.46, frozenset({"ai", "llm", "agent", "agents", "prompt", "prompts", "claude", "codex", "deepseek", "qwen", "gemini", "x", "quote", "thread", "slop", "harness"})),
    "anti_hype_reply_guy": (0.32, frozenset({"revolutionary", "gamechanger", "insane", "100x", "10x", "dead", "replace", "everyone", "always", "never", "secret", "hack", "ai", "agents"})),
    "trend_amplifier": (0.34, frozenset({"breaking", "wild", "huge", "new", "released", "drop", "benchmark", "chart", "percent", "million", "10x", "2x", "faster", "cheaper", "open"})),
}

SCOPED_EXPLICITNESS_RANK: dict[str, int] = {
    "empirical_csv": 3,
    "holdout_ab": 2,
    "inferred": 1,
}

DEFAULT_ARCHETYPE_WEIGHTS: dict[str, float] = {
    "casual_2sec_scroller": 0.275,
    "x_native_ai_radar": 0.130,
    "builder_peer_in_the_trenches": 0.105,
    "silent_domain_practitioner": 0.095,
    "oss_builder_tinkerer": 0.075,
    "cynical_staff_eng": 0.065,
    "founder_operator": 0.060,
    "trend_amplifier": 0.070,
    "anti_hype_reply_guy": 0.050,
    "ml_eval_skeptic": 0.035,
    "adjacent_curious_dev": 0.020,
    "scaling_bitter_lesson_purist": 0.020,
}

# Empirically calibrated X Phoenix / Heavy-Ranker weights + v3 organic AI-smell penalty.
DEFAULT_ALGO_WEIGHTS: dict[str, float] = {
    "w_stop": 2.71,
    "w_bm": 4.78,
    "w_copy": 12.13,
    "w_repost": 2.59,
    "w_like": 0.96,
    "w_reply": 3.95,
    "w_debate": 5.16,
    "w_follow": 2.79,
    "w_dwell": 1.87,
    "w_dunk": -0.90,
    "w_neg": 19.37,
    "w_ai_smell": 6.50,
    "w_media": 0.35,
    "w_article": 0.15,
    "w_ext_url": 0.25,
    "skip_exp": 2.0,
    "oon_multiplier": 0.75,
}

DEFAULT_MACRO_MULTIPLIERS: dict[str, float] = {
    "scroller": 1.0,
    "practitioner": 1.0,
    "skeptic": 1.0,
    "amplifier_critic": 1.0,
}

# Grounded in empirical X conversion divergence (300K impressions -> 10 followers vs 83K -> 562 followers).
LOW_CONVERSION_FOLLOWS_PER_1K = round(10.0 / 300.0, 4)
HIGH_CONVERSION_FOLLOWS_PER_1K = round(562.0 / 83.0, 4)
CONVERSION_BENCHMARK_RATIO_X = round((562.0 / 83.0) / (10.0 / 300.0), 1)

# Engagement-bait regexes mirroring xai-org/x-algorithm PROMOTES_REPLIES / SHARES / CLICKS labels.
_CODE_SPAN_RE = re.compile(r"```[\s\S]*?```|`[^`\n]+`")
_ANALYTICAL_QUOTES_RES = (
    re.compile(r'(^|[\s(\[:,])"([^"\n]{1,160})"(?=\s|$|[.,;:!?)\]])'),
    re.compile(r"(^|[\s(\[:,])\u201c([^\u201d\n]{1,160})\u201d(?=\s|$|[.,;:!?)\]])"),
    re.compile(r"(^|[\s(\[:,])'((?:[^'\n]|(?<=\w)'(?=\w)){1,160}?)'(?=\s|$|[.,;:!?)\]])"),
    re.compile(r"(^|[\s(\[:,])\u2018((?:[^\u2019\n]|(?<=\w)\u2019(?=\w)){1,160}?)\u2019(?=\s|$|[.,;:!?)\]])"),
)
_BAIT_REPLIES_RE = re.compile(
    r"(?:\b(?:reply\s+(?:with\s+your\b|with\s+<Q>|below\b)|"
    r"(?:drop|leave)\s+(?:a\s+comment|your\s+(?:thoughts|answer|take|favorite|stack))\b|"
    r"tell\s+me\s+(?:below|in\s+the\s+replies)\b|"
    r"what\s+do\s+you\s+think\?\s*reply\b)|"
    r"\bcomment\s+(?:<Q>|below\b|your\b))",
    re.IGNORECASE,
)
_BAIT_UPPER_COMMENT_RE = re.compile(
    r"\b(?:[Cc]omment|COMMENT)\s+[A-Z0-9_-]{2,16}\s+(?:[Bb]elow|for\s+the|to\s+get)\b"
)
_BAIT_SHARES_RE = re.compile(
    r"\b(?:rt\s+to\s+win|retweet\s+to|repost\s+if\s+you|share\s+this\s+to\s+win|"
    r"like\s+and\s+retweet|giveaway)\b",
    re.IGNORECASE,
)
_BAIT_CLICKS_RE = re.compile(
    r"\b(?:bookmark\s+this\b|save\s+this\s+(?:post|thread|for\s+later)\b|"
    r"(?:you\s+)?must\s+(?:save|bookmark)\s+this\b|"
    r"don['\u2019]t\s+scroll\s+past\b|read\s+till\s+the\s+end\b)",
    re.IGNORECASE,
)
_URL_RE = re.compile(r"https?://(?!(?:x\.com|twitter\.com|t\.co)/)\S+", re.IGNORECASE)
_STRIP_URL_RE = re.compile(r"https?://\S+", re.IGNORECASE)
_PROOF_METRIC_UNIT_RE = re.compile(
    r"\b\d+(?:[.,]\d+)?\s*(?:ms|us|ns|secs?|mins?|hrs?|fps|hz|khz|mhz|ghz|"
    r"tok/s|tokens?/s|gb/s|mb/s|kib|mib|gib|kb|mb|gb|tb|bytes?|px|loc|watts?|spp|vcpus?)\b"
    r"|\b\d+\.\d+s\b"
    r"|\b\d+(?:[.,]\d+)?-(?:min|sec|hr|hour|bit|layer|param)\b",
    re.IGNORECASE,
)
_PROOF_PCT_RE = re.compile(
    r"(?<![A-Za-z0-9])[+-]?\d+(?:[.,]\d+)?%(?!\s+(?:true|agree|facts|real|sure|false|worth|honest)\b)",
    re.IGNORECASE,
)
_PROOF_RATIO_RE = re.compile(r"(?<![\d/])\b\d{1,5}/\d{1,5}\b(?![\d/])|\bN\s*=\s*\d+\b")
_PROOF_DOLLAR_RE = re.compile(r"\$\d+(?:[.,]\d+)?[kKmMbB]?\b")
_PROOF_SPEEDUP_RE = re.compile(
    r"\b\d+(?:\.\d+)?x\s+(?:faster|slower|speedup|smaller|cheaper|higher|lower|reduction|lift|baseline|"
    r"more\s+(?:tokens|calls|tasks)|less\s+(?:ram|memory|time))\b",
    re.IGNORECASE,
)
_PROOF_NUMERIC_TECH_RE = re.compile(
    r"\b(?:\d{3,4}x\d{3,4}|1080p|1440p|2160p|4k|rtx\s*\d{4}|gtx\s*\d{4}|"
    r"m[1-5]\s*(?:max|pro|ultra)?|h100|h200|b200|a100|4090|3090|c99|c\+\+|webgl2?|"
    r"arxiv:\d{4}\.\d+|sha-?256|ebu\s*r128)\b",
    re.IGNORECASE,
)
_PROOF_REPO_URL_RE = re.compile(
    r"https?://(?:github\.com|gitlab\.com|codeberg\.org|huggingface\.co|arxiv\.org|gist\.github\.com)/\S+"
    r"|\barxiv:\d{4}\.\d+\b",
    re.IGNORECASE,
)
_PROOF_CLI_FILE_RE = re.compile(
    r"(?:^|\s)--[a-z][a-z0-9-]{2,}\b"
    r"|\b[\w-]+\.(?:py|c|h|m|go|rs|ts|tsx|js|mjs|sh|sql|json|jsonl|tsv|csv|md|html|glb|mp4|png|webp|so)\b"
    r"|\b(?:pytest|ruff|cargo|uv\s+run|go\s+test|make\s+-C|npm\s+(?:test|run)|ffmpeg|ffprobe|clang|git\s+(?:diff|log|status|commit))\b",
    re.IGNORECASE,
)
_PROOF_TABLE_CITE_RE = re.compile(r"(?m)^\|.*\|\s*\n\|[\s:|-]+\||\[\^\d+\]")
_PROOF_REPO_WORD_RE = re.compile(
    r"\b(?:repo|repository|open[- ]source(?:d)?|source\s+code|binary|commit\s+[0-9a-f]{7,})\b",
    re.IGNORECASE,
)
_PROOF_MD_IMG_RE = re.compile(r"!\[[^\]]*\]\([^)]+\)")
_PROOF_DEMO_MEDIA_RE = re.compile(
    r"\b(?:mp4|webm|mov|gif|png|webp|glb|screenshots?|screen\s*recording|turntable|playtest|playable|"
    r"demo\s+(?:video|reel|clip|app)|live\s+demo|walkthrough|diff\s+image|flamegraph|pareto|chart|figure|"
    r"sound\s+sheet|storyboard)\b",
    re.IGNORECASE,
)
_PROOF_RIGOR_RE = re.compile(
    r"\b(?:benchmark(?:s|ed)?|ablation(?:s)?|baseline(?:s)?|holdout|held-out|control(?:led)?|"
    r"spearman|psnr|ssim|parity|determinis(?:tic|m)|sanitizer|asan|ubsan|postmortem|"
    r"repro(?:ducible)?|swe-bench|eval(?:s)?)\b",
    re.IGNORECASE,
)
_HOT_TAKE_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    (
        "hot_take_framing",
        re.compile(
            r"\b(?:unpopular\s+opinion|hot\s+take|controversial\s+take|nobody\s+(?:is\s+)?talking\s+about|"
            r"everyone\s+is\s+sleeping\s+on|wake\s+up|let\s+that\s+sink\s+in|mark\s+my\s+words|read\s+that\s+again)\b",
            re.IGNORECASE,
        ),
    ),
    (
        "vague_prediction_hype",
        re.compile(
            r"\b(?:in\s+\d+\s+(?:months?|years?),?\s+(?:every|all|most|no\s+one)|"
            r"will\s+replace\s+(?:every|all)|is\s+dead\b|everything\s+(?:is|will\s+be)\s+(?:obsolete|replaced)|"
            r"game[- ]?changer|revolutionary)\b",
            re.IGNORECASE,
        ),
    ),
    (
        "hollow_announcement",
        re.compile(
            r"\b(?:big\s+things\s+coming|stay\s+tuned|thrilled\s+to\s+announce|excited\s+to\s+share|"
            r"can['\u2019]?t\s+wait\s+to\s+show)\b",
            re.IGNORECASE,
        ),
    ),
    (
        "engagement_prompt",
        re.compile(
            r"\b(?:agree\?|do\s+you\s+agree|change\s+my\s+mind|thoughts\?|who\s+else\b|am\s+i\s+wrong)\b",
            re.IGNORECASE,
        ),
    ),
)


def _strip_code_and_analytical_quotes(text: str) -> str:
    """Mask code spans and quoted example strings so meta/tech prose does not trigger bait flags."""
    cleaned = _CODE_SPAN_RE.sub(" <CODE> ", text)
    for pat in _ANALYTICAL_QUOTES_RES:
        cleaned = pat.sub(r"\1 <Q> ", cleaned)
    return cleaned


def detect_engagement_bait(text: str) -> dict[str, bool]:
    """Detect deterministic engagement-bait signals (PROMOTES_REPLIES/SHARES/CLICKS)."""
    cta_text = _strip_code_and_analytical_quotes(text)
    return {
        "promotes_replies": bool(_BAIT_REPLIES_RE.search(cta_text) or _BAIT_UPPER_COMMENT_RE.search(cta_text)),
        "promotes_shares": bool(_BAIT_SHARES_RE.search(cta_text)),
        "promotes_clicks": bool(_BAIT_CLICKS_RE.search(cta_text)),
    }


def extract_proof_signals(
    text: str,
    *,
    has_media: bool = False,
    is_article: bool = False,
    quoted_text: str = "",
    bait: dict[str, bool] | None = None,
) -> dict[str, Any]:
    """Score deterministic verifiable proof artifacts vs. generic impression-bait commentary."""
    _ = is_article, quoted_text
    clean = text.strip()
    if not clean:
        return {
            "numeric_receipts": 0,
            "has_code_or_repo": False,
            "has_demo_or_media": bool(has_media),
            "has_benchmark_rigor": False,
            "artifact_tags": ["demo_or_media"] if has_media else [],
            "proof_density": round(0.18 if has_media else 0.0, 4),
            "impression_bait_hits": [],
            "impression_bait_risk": 0.0,
        }

    prose_no_urls = _STRIP_URL_RE.sub(" ", clean)
    receipt_tokens: set[str] = set()
    for pat in (
        _PROOF_METRIC_UNIT_RE,
        _PROOF_PCT_RE,
        _PROOF_RATIO_RE,
        _PROOF_DOLLAR_RE,
        _PROOF_SPEEDUP_RE,
        _PROOF_NUMERIC_TECH_RE,
    ):
        for m in pat.finditer(prose_no_urls):
            tok = re.sub(r"\s+", " ", m.group(0).strip().lower())
            if tok:
                receipt_tokens.add(tok)
    numeric_receipts = len(receipt_tokens)
    num_pts = (0.0, 0.14, 0.24, 0.32, 0.36)[min(4, numeric_receipts)]

    code_cats = 0
    if _PROOF_REPO_URL_RE.search(clean):
        code_cats += 1
    if _CODE_SPAN_RE.search(clean):
        code_cats += 1
    if _PROOF_CLI_FILE_RE.search(prose_no_urls):
        code_cats += 1
    if _PROOF_TABLE_CITE_RE.search(clean):
        code_cats += 1
    if code_cats == 0 and _PROOF_REPO_WORD_RE.search(prose_no_urls) and (numeric_receipts >= 1 or has_media):
        code_cats += 1
    has_code_or_repo = code_cats > 0
    code_pts = min(0.26, 0.14 * code_cats)

    demo_hits = _PROOF_DEMO_MEDIA_RE.findall(prose_no_urls)
    has_md_img = bool(_PROOF_MD_IMG_RE.search(clean))
    has_demo_or_media = bool(has_media) or has_md_img or bool(demo_hits)
    has_attached_visual = bool(has_media) or has_md_img
    media_pts = (0.18 if has_attached_visual else 0.0) + (
        0.08 if (demo_hits and has_attached_visual) else (0.14 if demo_hits else 0.0)
    )
    media_pts = min(0.24, media_pts)

    rigor_hits = {m.group(0).lower() for m in _PROOF_RIGOR_RE.finditer(prose_no_urls)}
    has_concrete_anchor = numeric_receipts >= 1 or has_code_or_repo or has_demo_or_media
    has_benchmark_rigor = bool(rigor_hits) and has_concrete_anchor
    rigor_pts = min(0.16, 0.08 * len(rigor_hits)) if has_concrete_anchor else min(0.06, 0.04 * len(rigor_hits))

    raw_proof = min(1.0, num_pts + code_pts + media_pts + rigor_pts)
    n_words = len(re.findall(r"\S+", prose_no_urls))
    if n_words > 120 and numeric_receipts <= 1 and not has_code_or_repo and not has_demo_or_media:
        raw_proof *= 0.70
    proof_density = round(min(1.0, max(0.0, raw_proof)), 4)

    artifact_tags: list[str] = []
    if numeric_receipts > 0:
        artifact_tags.append("specific_numbers")
    if has_code_or_repo:
        artifact_tags.append("code_or_repo")
    if has_demo_or_media:
        artifact_tags.append("demo_or_media")
    if has_benchmark_rigor:
        artifact_tags.append("benchmark_rigor")

    bait_dict = bait if bait is not None else detect_engagement_bait(clean)
    cta_text = _strip_code_and_analytical_quotes(prose_no_urls)
    bait_hits: list[str] = [k for k, v in bait_dict.items() if v]
    hot_take_hits: list[str] = [lbl for lbl, pat in _HOT_TAKE_PATTERNS if pat.search(cta_text)]
    bait_hits.extend(hot_take_hits)

    cta_pts = min(0.70, 0.35 * sum(1 for v in bait_dict.values() if v))
    hot_scale = 0.5 if proof_density >= 0.35 else 1.0
    hot_pts = min(0.60, 0.25 * len(hot_take_hits)) * hot_scale
    unbacked_bonus = 0.15 if (proof_density == 0.0 and hot_take_hits) else 0.0
    if unbacked_bonus:
        bait_hits.append("unbacked_hot_take")
    impression_bait_risk = round(min(1.0, max(0.0, cta_pts + hot_pts + unbacked_bonus)), 4)

    return {
        "numeric_receipts": numeric_receipts,
        "has_code_or_repo": has_code_or_repo,
        "has_demo_or_media": has_demo_or_media,
        "has_benchmark_rigor": has_benchmark_rigor,
        "artifact_tags": artifact_tags,
        "proof_density": proof_density,
        "impression_bait_hits": bait_hits,
        "impression_bait_risk": impression_bait_risk,
    }


def extract_post_signals(
    text: str,
    *,
    has_media: bool = False,
    is_article: bool = False,
    has_external_url: bool | None = None,
    quoted_text: str = "",
) -> dict[str, Any]:
    """Extract deterministic structural and proof-artifact features from a post without external calls."""
    clean = text.strip()
    ext_url = bool(_URL_RE.search(clean)) if has_external_url is None else bool(has_external_url)
    bait = detect_engagement_bait(clean)
    article_flag = bool(is_article) or (clean.startswith("# ") and len(clean) >= 1800)
    proof_signals = extract_proof_signals(
        clean,
        has_media=bool(has_media),
        is_article=article_flag,
        quoted_text=quoted_text,
        bait=bait,
    )
    return {
        "has_media": bool(has_media),
        "is_article": article_flag,
        "has_external_url": ext_url,
        "bait": bait,
        "any_bait": any(bait.values()),
        "proof_density": proof_signals["proof_density"],
        "impression_bait_risk": proof_signals["impression_bait_risk"],
        "proof_signals": proof_signals,
    }


def average_ranks(vals: list[float]) -> list[float]:
    """Compute average ranks (1-based) handling ties identically to scipy.stats.rankdata."""
    n = len(vals)
    if n == 0:
        return []
    indexed = sorted(enumerate(vals), key=lambda x: x[1])
    ranks = [0.0] * n
    i = 0
    while i < n:
        j = i
        while j + 1 < n and indexed[j + 1][1] == indexed[i][1]:
            j += 1
        avg_r = (i + j) / 2.0 + 1.0
        for k in range(i, j + 1):
            ranks[indexed[k][0]] = avg_r
        i = j + 1
    return ranks


def pearson_corr(xs: list[float], ys: list[float]) -> float:
    """Compute Pearson correlation coefficient."""
    n = len(xs)
    if n < 2 or len(ys) != n:
        return 0.0
    mx = sum(xs) / n
    my = sum(ys) / n
    num = sum((x - mx) * (y - my) for x, y in zip(xs, ys, strict=True))
    dx = math.sqrt(sum((x - mx) ** 2 for x in xs))
    dy = math.sqrt(sum((y - my) ** 2 for y in ys))
    if dx < 1e-12 or dy < 1e-12:
        return 0.0
    return num / (dx * dy)


def spearman_rank_corr(xs: list[float], ys: list[float]) -> float:
    """Compute tie-adjusted Spearman rank correlation coefficient."""
    if len(xs) < 2 or len(xs) != len(ys):
        return 0.0
    return pearson_corr(average_ranks(xs), average_ranks(ys))


def spearman_p_value(rho: float, n: int) -> float:
    """Approximate two-sided p-value for Spearman rank correlation."""
    if n <= 2:
        return 1.0
    if abs(rho) >= 1.0 - 1e-12:
        return 0.0
    t_stat = abs(rho) * math.sqrt((n - 2) / max(1e-12, 1.0 - rho * rho))
    return math.erfc(t_stat / math.sqrt(2.0))


def top_quartile_recall(preds: list[float], targets: list[float]) -> float:
    """Compute fraction of top-25% actual outcomes captured in top-25% predictions."""
    n = len(preds)
    if n == 0 or len(targets) != n:
        return 0.0
    k = max(1, round(n * 0.25))
    top_true = set(sorted(range(n), key=lambda i: targets[i], reverse=True)[:k])
    top_pred = set(sorted(range(n), key=lambda i: preds[i], reverse=True)[:k])
    return len(top_true & top_pred) / k


def compute_heuristic_p_shown(
    archetype: str,
    post_text: str,
    *,
    post_signals: dict[str, Any] | None = None,
    quoted_text: str = "",
) -> float:
    """Estimate deterministic For-You exposure probability p_shown in [0.0, 1.0] for an archetype."""
    sig = post_signals if post_signals is not None else extract_post_signals(post_text)
    prior, kw_set = ARCHETYPE_AFFINITY.get(archetype, (0.30, frozenset()))
    combined = f"{post_text}\n{quoted_text}".lower()[:4000]
    tokens = set(re.findall(r"[a-z0-9_]+", combined))
    hits = len(tokens & kw_set)
    p = prior + 0.16 * min(4, hits) + (0.04 if hits >= 2 else 0.0)
    if sig.get("has_media") or sig.get("is_article"):
        if ARCHETYPE_MACRO.get(archetype) in ("practitioner", "amplifier_critic"):
            p += 0.08
        else:
            p += 0.05
    if sig.get("has_external_url"):
        p *= 0.78
    if sig.get("any_bait"):
        p *= 0.72
    if archetype == "casual_2sec_scroller" and sig.get("word_count", 0) > 220 and not sig.get("is_article"):
        p -= 0.08
    return round(min(0.98, max(0.04, p)), 4)


def compute_archetype_engagement_signal(reactions: list[dict[str, Any]]) -> dict[str, float]:
    """Compute per-archetype quote/repost/reply spillover propensity in [0.0, 1.0] from simulated reactions."""
    grouped: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for item in reactions:
        if not item.get("ok", True):
            continue
        rx = item.get("reaction") if isinstance(item.get("reaction"), dict) else item
        if not isinstance(rx, dict):
            continue
        arch = str(item.get("archetype") or rx.get("archetype") or "").strip()
        if arch:
            grouped[arch].append(rx)

    out: dict[str, float] = {}
    for arch, rows in grouped.items():
        n = len(rows)
        repost = sum(float(r.get("p_repost", 0.0)) for r in rows) / n
        debate = sum(float(r.get("p_quote_debate", 0.0)) for r in rows) / n
        reply = sum(float(r.get("p_reply", 0.0)) for r in rows) / n
        copy_l = sum(float(r.get("p_share_copy_link", 0.0)) for r in rows) / n
        bm = sum(float(r.get("p_bookmark", 0.0)) for r in rows) / n
        dunk = sum(float(r.get("p_quote_dunk", 0.0)) for r in rows) / n
        stop = sum(1.0 if r.get("three_sec_decision") == "stop_reading" else 0.0 for r in rows) / n
        raw_eng = 0.30 * repost + 0.25 * debate + 0.18 * reply + 0.15 * copy_l + 0.12 * bm + 0.08 * dunk
        sig = raw_eng * (0.40 + 0.60 * stop)
        out[arch] = round(min(1.0, max(0.0, sig)), 4)
    return out


def propagate_distribution_ticks(
    base_p_shown: dict[str, float],
    engagement_by_archetype: dict[str, float],
    *,
    ticks: int = 0,
) -> dict[str, float]:
    """Simulate 0..2 quote/reply spillover ticks across bridged audience archetypes."""
    n_ticks = max(0, min(2, int(ticks)))
    cur = {k: round(min(1.0, max(0.0, float(v))), 4) for k, v in base_p_shown.items()}
    if n_ticks == 0 or not cur:
        return cur

    for _ in range(n_ticks):
        incoming: dict[str, list[float]] = defaultdict(list)
        for src, p_src in cur.items():
            if p_src <= 1e-6:
                continue
            eng = max(0.0, float(engagement_by_archetype.get(src, 0.0)) - 0.10) / 0.90
            if eng <= 1e-6:
                continue
            for dst, edge_w in ARCHETYPE_BRIDGE_GRAPH.get(src, ()):
                if dst not in cur:
                    continue
                spill = min(0.95, p_src * eng * float(edge_w) * 0.65)
                if spill > 1e-6:
                    incoming[dst].append(spill)
        nxt: dict[str, float] = {}
        for arch, p_old in cur.items():
            spills = incoming.get(arch)
            if not spills:
                nxt[arch] = p_old
                continue
            no_bridge = 1.0
            for s in spills:
                no_bridge *= max(0.0, 1.0 - s)
            p_bridge = 1.0 - no_bridge
            nxt[arch] = round(min(1.0, p_old + (1.0 - p_old) * p_bridge), 4)
        cur = nxt
    return cur


def compute_distribution_gate_metrics(
    p_shown_t0: dict[str, float],
    p_shown_final: dict[str, float],
    *,
    archetype_weights: dict[str, float] | None = None,
) -> dict[str, float]:
    """Compute weighted effective_reach, for_you_drop_rate, echo_chamber_risk, and bridged_reach_lift."""
    arch_w = archetype_weights or DEFAULT_ARCHETYPE_WEIGHTS
    keys = list(p_shown_final.keys() or p_shown_t0.keys())
    if not keys:
        return {
            "effective_reach": 1.0,
            "for_you_drop_rate": 0.0,
            "echo_chamber_risk": 0.0,
            "bridged_reach_lift": 0.0,
        }
    wsum = sum(max(1e-6, float(arch_w.get(a, 0.08))) for a in keys) or 1.0
    reach_t0 = sum(max(1e-6, float(arch_w.get(a, 0.08))) * float(p_shown_t0.get(a, 0.0)) for a in keys) / wsum
    reach_fin = sum(max(1e-6, float(arch_w.get(a, 0.08))) * float(p_shown_final.get(a, 0.0)) for a in keys) / wsum

    seg_exp: dict[str, float] = defaultdict(float)
    for a in keys:
        seg = ARCHETYPE_TO_SEGMENT.get(a, "broad_tech")
        seg_exp[seg] += max(1e-6, float(arch_w.get(a, 0.08))) * max(0.0, float(p_shown_final.get(a, 0.0)))
    tot_exp = sum(seg_exp.values())
    n_segs = max(2, len(set(ARCHETYPE_TO_SEGMENT.values())))
    if tot_exp <= 1e-9:
        echo_risk = 1.0
    else:
        hhi = sum((v / tot_exp) ** 2 for v in seg_exp.values())
        norm_hhi = (hhi - (1.0 / n_segs)) / (1.0 - (1.0 / n_segs))
        echo_risk = min(1.0, max(0.0, norm_hhi))

    return {
        "effective_reach": round(min(1.0, max(0.0, reach_fin)), 4),
        "for_you_drop_rate": round(min(1.0, max(0.0, 1.0 - reach_fin)), 4),
        "echo_chamber_risk": round(echo_risk, 4),
        "bridged_reach_lift": round(max(0.0, reach_fin - reach_t0), 4),
    }


def post_content_hash(post: dict[str, Any]) -> str:
    """Compute a deterministic content+metric hash for invalidating edited/deleted CSV rows."""
    pid = str(post.get("id") or post.get("post_id") or "")
    norm_text = re.sub(r"\s+", " ", str(post.get("text") or "").strip())
    payload = {
        "id": pid,
        "text": norm_text,
        "views": int(post.get("views", 0) or 0),
        "bookmarks": int(post.get("bookmarks", 0) or 0),
        "likes": int(post.get("likes", 0) or 0),
        "replies": int(post.get("replies", 0) or 0),
        "reposts": int(post.get("reposts", 0) or 0),
    }
    return hashlib.sha256(json.dumps(payload, sort_keys=True).encode("utf-8")).hexdigest()[:16]


def infer_post_mode(
    text: str,
    *,
    has_media: bool = False,
    is_article: bool = False,
    quoted_text: str = "",
) -> str:
    """Infer canonical Wind Tunnel format mode for calibration scoping."""
    stripped = (text or "").strip()
    if is_article or (stripped.startswith("# ") and len(stripped) >= 1800):
        return "article"
    if "\n---\n" in stripped:
        return "thread"
    if (quoted_text or "").strip():
        return "quote"
    if len(stripped) > 320:
        return "long_post"
    _ = has_media
    return "post"


def _clean_source_ids(raw: Any) -> list[str]:
    if raw is None:
        return []
    seq = [raw] if isinstance(raw, str) else (list(raw) if isinstance(raw, (list, tuple, set)) else [])
    seen: dict[str, None] = {}
    for item in seq:
        s = str(item or "").strip()
        if s:
            seen[s] = None
    return list(seen.keys())


def _normalize_weight_delta(raw: Any) -> dict[str, float]:
    if isinstance(raw, dict):
        out: dict[str, float] = {}
        for k, v in raw.items():
            if isinstance(v, (int, float)) and not isinstance(v, bool):
                out[str(k)] = round(float(v), 4)
        return out
    if isinstance(raw, (int, float)) and not isinstance(raw, bool):
        return {"bias": round(float(raw), 4)}
    return {}


def normalize_scoped_rule(raw: dict[str, Any]) -> dict[str, Any]:
    """Normalize a scoped calibration memory entry into canonical schema."""
    raw_scope = str(raw.get("scope_key") or "").strip()
    mode = str(raw.get("mode") or "").strip().lower()
    segment = str(raw.get("audience_segment") or raw.get("segment") or "").strip().lower()
    if raw_scope and "/" in raw_scope:
        s_mode, s_seg = raw_scope.split("/", 1)
        if not mode:
            mode = s_mode.strip().lower()
        if not segment:
            segment = s_seg.strip().lower()
    mode = mode or "post"
    segment = segment or "infra_engineer"
    exp = str(raw.get("explicitness") or "inferred").strip().lower()
    if exp not in SCOPED_EXPLICITNESS_RANK:
        exp = "inferred"
    src_ids = _clean_source_ids(raw.get("source_post_ids"))
    raw_hashes = raw.get("source_hashes")
    src_hashes = (
        {str(k): str(v) for k, v in raw_hashes.items() if str(k) in src_ids}
        if isinstance(raw_hashes, dict)
        else {}
    )
    out: dict[str, Any] = {
        "scope_key": f"{mode}/{segment}",
        "mode": mode,
        "audience_segment": segment,
        "rule": str(raw.get("rule") or "").strip(),
        "weight_delta": _normalize_weight_delta(raw.get("weight_delta")),
        "explicitness": exp,
        "source_post_ids": src_ids,
    }
    if src_hashes:
        out["source_hashes"] = src_hashes
    if raw.get("needs_reeval"):
        out["needs_reeval"] = True
    return out


_SCOPED_RULE_STOP = frozenset(
    {
        "post", "posts", "quote", "thread", "article", "long", "rule", "avoid", "prefer",
        "always", "never", "with", "from", "that", "this", "more", "less", "high", "low",
        "keep", "make", "for", "and", "the",
    }
)


def _scoped_rules_overlap(a: dict[str, Any], b: dict[str, Any]) -> bool:
    if a["scope_key"] != b["scope_key"]:
        return False
    na = re.sub(r"\s+", " ", a["rule"].lower()).strip()
    nb = re.sub(r"\s+", " ", b["rule"].lower()).strip()
    if na and nb:
        if na == nb or (len(na) >= 12 and na in nb) or (len(nb) >= 12 and nb in na):
            return True
    ta = {w for w in re.findall(r"[a-z0-9_]{3,}", na) if w not in _SCOPED_RULE_STOP}
    tb = {w for w in re.findall(r"[a-z0-9_]{3,}", nb) if w not in _SCOPED_RULE_STOP}
    if ta and tb:
        jacc = len(ta & tb) / len(ta | tb)
        if jacc >= 0.40:
            return True
    ka = set((a.get("weight_delta") or {}).keys())
    kb = set((b.get("weight_delta") or {}).keys())
    if ka and ka == kb and (len(ta & tb) >= 1 or not (ta or tb)):
        return True
    return False


def consolidate_scoped_memory(rules: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Consolidate overlapping rules within each (mode, audience_segment) keeping highest explicitness.

    Rules in distinct `(mode, audience_segment)` scopes are never merged so contradictory
    tactical lessons across formats or audience segments safely coexist.
    """
    if not rules:
        return []
    clusters: list[dict[str, Any]] = []
    for raw in rules:
        r = normalize_scoped_rule(raw)
        if not r["rule"] and not r["weight_delta"]:
            continue
        matched_idx: int | None = None
        for idx, cur in enumerate(clusters):
            if _scoped_rules_overlap(cur, r):
                matched_idx = idx
                break
        if matched_idx is None:
            clusters.append(r)
            continue

        cur = clusters[matched_idx]
        rank_cur = SCOPED_EXPLICITNESS_RANK.get(cur["explicitness"], 0)
        rank_new = SCOPED_EXPLICITNESS_RANK.get(r["explicitness"], 0)
        merged_sources = _clean_source_ids([*cur.get("source_post_ids", []), *r.get("source_post_ids", [])])
        merged_hashes = {**(cur.get("source_hashes") or {}), **(r.get("source_hashes") or {})}
        if rank_new > rank_cur:
            winner = dict(r)
        elif rank_new == rank_cur and (
            (cur.get("needs_reeval") and not r.get("needs_reeval"))
            or (
                bool(cur.get("needs_reeval")) == bool(r.get("needs_reeval"))
                and len(r.get("source_post_ids", [])) > len(cur.get("source_post_ids", []))
            )
        ):
            winner = dict(r)
        else:
            winner = dict(cur)
        winner["source_post_ids"] = merged_sources
        if merged_hashes:
            winner["source_hashes"] = {k: v for k, v in merged_hashes.items() if k in merged_sources}
        winner.pop("needs_reeval", None)
        if cur.get("needs_reeval") and r.get("needs_reeval"):
            winner["needs_reeval"] = True
        clusters[matched_idx] = winner

    clusters.sort(
        key=lambda x: (
            x["mode"],
            x["audience_segment"],
            -SCOPED_EXPLICITNESS_RANK.get(x["explicitness"], 0),
            x["rule"],
        )
    )
    return clusters


def invalidate_removed_sources(
    rules: list[dict[str, Any]],
    current_posts: list[dict[str, Any]],
    *,
    return_report: bool = False,
) -> list[dict[str, Any]] | tuple[list[dict[str, Any]], dict[str, Any]]:
    """Withdraw rules whose source_post_ids were deleted/edited, or mark partially pruned rules for re-evaluation."""
    cur_hashes: dict[str, str] = {}
    for idx, p in enumerate(current_posts):
        pid = str(p.get("id") or p.get("post_id") or f"row_{idx}").strip()
        if pid:
            cur_hashes[pid] = post_content_hash({**p, "id": pid})

    surviving: list[dict[str, Any]] = []
    withdrawn: list[dict[str, Any]] = []
    reevaluated: list[dict[str, Any]] = []

    for raw in rules:
        r = normalize_scoped_rule(raw)
        srcs = list(r.get("source_post_ids") or [])
        if not srcs:
            surviving.append(r)
            continue
        hashes = r.get("source_hashes") or {}
        valid_srcs: list[str] = []
        removed_or_edited: list[str] = []
        for pid in srcs:
            if pid not in cur_hashes:
                removed_or_edited.append(pid)
                continue
            if hashes and pid in hashes and hashes[pid] != cur_hashes[pid]:
                removed_or_edited.append(pid)
                continue
            valid_srcs.append(pid)

        if not valid_srcs:
            w_copy = dict(r)
            w_copy["invalidated_sources"] = removed_or_edited
            withdrawn.append(w_copy)
            continue

        updated = dict(r)
        if removed_or_edited:
            updated["source_post_ids"] = valid_srcs
            if hashes:
                updated["source_hashes"] = {k: hashes[k] for k in valid_srcs if k in hashes}
            updated["needs_reeval"] = True
            reevaluated.append(updated["scope_key"])
        surviving.append(updated)

    if return_report:
        return surviving, {
            "withdrawn_count": len(withdrawn),
            "withdrawn": withdrawn,
            "reevaluated_scopes": reevaluated,
        }
    return surviving


def extract_scoped_calibration_rules(
    posts: list[dict[str, Any]],
    reactions_by_post: dict[str, list[dict[str, Any]]],
) -> list[dict[str, Any]]:
    """Derive empirical (mode, audience_segment) calibration rules backed by source_post_ids."""
    by_mode: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for p in posts:
        if p.get("views", 0) <= 0 or not reactions_by_post.get(p["id"]):
            continue
        mode = str(p.get("mode") or "").strip().lower() or infer_post_mode(
            p.get("text", ""),
            has_media=bool(p.get("has_media")),
            is_article=bool(p.get("is_article")),
            quoted_text=str(p.get("quoted_text") or ""),
        )
        by_mode[mode].append(p)

    rules: list[dict[str, Any]] = []
    metric_cfg = (
        ("p_bookmark", "w_bm", "Bookmark density drives high reach", "Low bookmark saves hurt reach"),
        ("stop_rate", "w_stop", "3s hook stops boost reach", "Weak 3s hook slows distribution"),
        ("p_share_copy_link", "w_copy", "Copy-link shares amplify reach", "Low shareability caps spread"),
        ("p_quote_debate", "w_debate", "Constructive quote debates widen reach", "Zero debate lift"),
        ("p_quote_dunk", "w_dunk", "Provocative framing increases engagement", "Quote-dunks suppress reach"),
        ("p_negative", "w_neg", "Low negative friction lifts reach", "Negative mute friction suppresses reach"),
    )

    for mode, mode_posts in by_mode.items():
        if len(mode_posts) < 2:
            continue
        scored = sorted(
            mode_posts,
            key=lambda p: math.log1p(p["views"]) + 0.5 * math.log1p(p["bookmarks"]),
        )
        mid = len(scored) // 2
        lows = scored[:mid]
        highs = scored[mid:]
        src_ids = [str(p["id"]) for p in mode_posts]
        src_hashes = {str(p["id"]): post_content_hash(p) for p in mode_posts}

        def _seg_means(group: list[dict[str, Any]]) -> dict[str, dict[str, float]]:
            seg_acc: dict[str, list[dict[str, float]]] = defaultdict(list)
            for p in group:
                per_seg_rows: dict[str, list[dict[str, Any]]] = defaultdict(list)
                for row in reactions_by_post.get(p["id"], []):
                    if not row.get("ok", True):
                        continue
                    rx = row.get("reaction") if isinstance(row.get("reaction"), dict) else row
                    if not isinstance(rx, dict):
                        continue
                    arch = str(row.get("archetype") or rx.get("archetype") or "silent_domain_practitioner")
                    seg = ARCHETYPE_TO_SEGMENT.get(arch, "broad_tech")
                    per_seg_rows[seg].append(rx)
                for seg, rows in per_seg_rows.items():
                    n = len(rows)
                    seg_acc[seg].append({
                        "stop_rate": sum(1.0 if r.get("three_sec_decision") == "stop_reading" else 0.0 for r in rows) / n,
                        "p_bookmark": sum(float(r.get("p_bookmark", 0.0)) for r in rows) / n,
                        "p_share_copy_link": sum(float(r.get("p_share_copy_link", 0.0)) for r in rows) / n,
                        "p_quote_debate": sum(float(r.get("p_quote_debate", 0.0)) for r in rows) / n,
                        "p_quote_dunk": sum(float(r.get("p_quote_dunk", 0.0)) for r in rows) / n,
                        "p_negative": sum(float(r.get("p_negative", 0.0)) for r in rows) / n,
                    })
            means: dict[str, dict[str, float]] = {}
            for seg, dicts in seg_acc.items():
                means[seg] = {
                    k: sum(d[k] for d in dicts) / len(dicts)
                    for k in dicts[0]
                }
            return means

        hi_seg = _seg_means(highs)
        lo_seg = _seg_means(lows)
        for seg in sorted(set(hi_seg) & set(lo_seg)):
            best_diff = 0.0
            best_entry: tuple[str, float, str] | None = None
            for feat_k, w_k, pos_msg, neg_msg in metric_cfg:
                diff = hi_seg[seg][feat_k] - lo_seg[seg][feat_k]
                if abs(diff) > abs(best_diff):
                    best_diff = diff
                    sign_adj = -1.0 if w_k == "w_neg" else 1.0
                    delta = round(max(-1.8, min(1.8, sign_adj * diff * 2.5)), 4)
                    msg = pos_msg if diff >= 0 else neg_msg
                    best_entry = (w_k, delta, f"{msg} in {mode}/{seg}")
            if best_entry and abs(best_entry[1]) >= 0.05:
                w_k, delta, rule_txt = best_entry
                rules.append(
                    normalize_scoped_rule({
                        "mode": mode,
                        "audience_segment": seg,
                        "rule": rule_txt,
                        "weight_delta": {w_k: delta},
                        "explicitness": "empirical_csv",
                        "source_post_ids": src_ids,
                        "source_hashes": src_hashes,
                    })
                )
    return consolidate_scoped_memory(rules)


def match_scoped_rules(
    scoped_memory: list[dict[str, Any]] | None,
    *,
    mode: str | None = None,
    audience_segments: set[str] | None = None,
) -> list[dict[str, Any]]:
    """Return scoped calibration rules matching the active content mode and optional audience segments."""
    if not scoped_memory:
        return []
    m_norm = str(mode or "").strip().lower()
    if not m_norm or m_norm == "auto":
        return []
    matched: list[dict[str, Any]] = []
    for raw in scoped_memory:
        r = normalize_scoped_rule(raw)
        if r["mode"] != m_norm and r["mode"] != "all":
            continue
        if audience_segments is not None and r["audience_segment"] not in audience_segments:
            continue
        matched.append(r)
    matched.sort(key=lambda x: -SCOPED_EXPLICITNESS_RANK.get(x["explicitness"], 0))
    return matched


def summarize_scoped_rules_for_mode(
    scoped_memory: list[dict[str, Any]] | None,
    *,
    mode: str | None = None,
    limit: int = 6,
) -> list[dict[str, Any]]:
    """Return compact matching rules ordered by explicitness for prompt/telemetry display."""
    matched = match_scoped_rules(scoped_memory, mode=mode)
    return [
        {
            "scope": r["scope_key"],
            "explicitness": r["explicitness"],
            "rule": r["rule"],
            "weight_delta": r["weight_delta"],
            "sources": len(r["source_post_ids"]),
        }
        for r in matched[: max(1, int(limit))]
    ]


def aggregate_post_reactions(
    reactions: list[dict[str, Any]],
    *,
    post_signals: dict[str, Any],
    archetype_weights: dict[str, float] | None = None,
    macro_multipliers: dict[str, float] | None = None,
    exposure_by_archetype: dict[str, float] | None = None,
    scoped_rules: list[dict[str, Any]] | None = None,
    draft_mode: str | None = None,
) -> dict[str, float]:
    """Aggregate per-persona simulator reactions into weighted X Heavy-Ranker features."""
    valid = [r for r in reactions if r.get("ok", True) and isinstance(r.get("reaction") or r, dict)]
    proof_density = float(post_signals.get("proof_density", 0.0))
    bait_risk = float(
        post_signals.get(
            "impression_bait_risk",
            (post_signals.get("proof_signals") or {}).get(
                "impression_bait_risk", 1.0 if post_signals.get("any_bait") else 0.0
            ),
        )
    )
    if not valid:
        return {
            "n_valid": 0.0,
            "stop_rate": 0.0,
            "p_bookmark": 0.0,
            "p_like": 0.0,
            "p_repost": 0.0,
            "p_reply": 0.0,
            "p_quote_debate": 0.0,
            "p_quote_dunk": 0.0,
            "p_share_copy_link": 0.0,
            "p_follow": 0.0,
            "p_negative": 0.0,
            "p_ai_smell": 0.0,
            "dwell_secs": 0.0,
            "dwell_log": 0.0,
            "bm_sd": 0.0,
            "has_media": 1.0 if post_signals.get("has_media") else 0.0,
            "is_article": 1.0 if post_signals.get("is_article") else 0.0,
            "has_external_url": 1.0 if post_signals.get("has_external_url") else 0.0,
            "any_bait": 1.0 if post_signals.get("any_bait") else 0.0,
            "proof_density": proof_density,
            "impression_bait_risk": bait_risk,
            "bookmark_to_impression": 0.0,
        }

    base_w = archetype_weights or DEFAULT_ARCHETYPE_WEIGHTS
    macro_m = macro_multipliers or DEFAULT_MACRO_MULTIPLIERS
    raw_ws: list[float] = []
    vis_ws: list[float] = []
    parsed_list: list[dict[str, Any]] = []
    archs_list: list[str] = []
    for item in valid:
        rx = item["reaction"] if "reaction" in item and isinstance(item["reaction"], dict) else item
        arch = str(item.get("archetype") or rx.get("archetype") or "silent_domain_practitioner")
        w = max(1e-6, float(base_w.get(arch, 0.1)) * float(macro_m.get(ARCHETYPE_MACRO.get(arch, "practitioner"), 1.0)))
        exp_mult = max(0.0, float(exposure_by_archetype.get(arch, 1.0))) if exposure_by_archetype is not None else 1.0
        raw_ws.append(w)
        vis_ws.append(w * exp_mult)
        parsed_list.append(rx)
        archs_list.append(arch)

    ws = vis_ws if sum(vis_ws) > 1e-9 else raw_ws
    wsum = sum(ws) or 1.0

    def wavg(key: str, default: float = 0.0) -> float:
        return sum(w * float(r.get(key, default)) for w, r in zip(ws, parsed_list, strict=True)) / wsum

    stop_rate = sum(
        w * (1.0 if r.get("three_sec_decision") == "stop_reading" else 0.0)
        for w, r in zip(ws, parsed_list, strict=True)
    ) / wsum

    bait = post_signals.get("bait") or {}
    reply_mult = 0.0 if bait.get("promotes_replies") else 1.0
    share_mult = 0.0 if bait.get("promotes_shares") else 1.0
    click_mult = 0.25 if bait.get("promotes_clicks") else 1.0

    dwell_secs = wavg("dwell_secs", 0.0)
    dwell_log = (
        sum(w * math.log1p(max(0.0, float(r.get("dwell_secs", 0.0)))) for w, r in zip(ws, parsed_list, strict=True))
        / wsum
    ) * click_mult
    bm_vals = [float(r.get("p_bookmark", 0.0)) for r in parsed_list]
    bm_sd = statistics.stdev(bm_vals) if len(bm_vals) >= 2 else 0.0

    p_bm = wavg("p_bookmark", 0.0)
    out: dict[str, float] = {
        "n_valid": float(len(parsed_list)),
        "stop_rate": stop_rate,
        "p_bookmark": p_bm,
        "p_like": wavg("p_like", 0.0),
        "p_repost": wavg("p_repost", 0.0) * share_mult,
        "p_reply": wavg("p_reply", 0.0) * reply_mult,
        "p_quote_debate": wavg("p_quote_debate", 0.0),
        "p_quote_dunk": wavg("p_quote_dunk", 0.0),
        "p_share_copy_link": wavg("p_share_copy_link", 0.0) * share_mult,
        "p_follow": wavg("p_follow", 0.0),
        "p_negative": wavg("p_negative", 0.0),
        "p_ai_smell": wavg("p_ai_smell", 0.0),
        "dwell_secs": dwell_secs,
        "dwell_log": dwell_log,
        "bm_sd": bm_sd,
        "has_media": 1.0 if post_signals.get("has_media") else 0.0,
        "is_article": 1.0 if post_signals.get("is_article") else 0.0,
        "has_external_url": 1.0 if post_signals.get("has_external_url") else 0.0,
        "any_bait": 1.0 if post_signals.get("any_bait") else 0.0,
        "proof_density": proof_density,
        "impression_bait_risk": bait_risk,
        "bookmark_to_impression": round(p_bm, 4),
    }

    if scoped_rules and draft_mode and draft_mode != "auto":
        matching = match_scoped_rules(scoped_rules, mode=draft_mode)
        if matching:
            seg_rows: dict[str, list[tuple[float, dict[str, Any]]]] = defaultdict(list)
            for w, arch, rx in zip(ws, archs_list, parsed_list, strict=True):
                seg = ARCHETYPE_TO_SEGMENT.get(arch, "broad_tech")
                seg_rows[seg].append((w, rx))
            scoped_delta = 0.0
            for r in matching:
                seg = r["audience_segment"]
                rows = seg_rows.get(seg)
                if not rows:
                    continue
                seg_wsum = sum(w for w, _ in rows)
                if seg_wsum <= 1e-9:
                    continue
                seg_share = seg_wsum / wsum
                seg_feats = {
                    "w_stop": sum(w * (1.0 if x.get("three_sec_decision") == "stop_reading" else 0.0) for w, x in rows) / seg_wsum,
                    "w_bm": sum(w * float(x.get("p_bookmark", 0.0)) for w, x in rows) / seg_wsum,
                    "w_copy": (sum(w * float(x.get("p_share_copy_link", 0.0)) for w, x in rows) / seg_wsum) * share_mult,
                    "w_repost": (sum(w * float(x.get("p_repost", 0.0)) for w, x in rows) / seg_wsum) * share_mult,
                    "w_like": sum(w * float(x.get("p_like", 0.0)) for w, x in rows) / seg_wsum,
                    "w_reply": (sum(w * float(x.get("p_reply", 0.0)) for w, x in rows) / seg_wsum) * reply_mult,
                    "w_debate": sum(w * float(x.get("p_quote_debate", 0.0)) for w, x in rows) / seg_wsum,
                    "w_follow": sum(w * float(x.get("p_follow", 0.0)) for w, x in rows) / seg_wsum,
                    "w_dwell": (sum(w * math.log1p(max(0.0, float(x.get("dwell_secs", 0.0)))) for w, x in rows) / seg_wsum) * click_mult,
                    "w_dunk": sum(w * float(x.get("p_quote_dunk", 0.0)) for w, x in rows) / seg_wsum,
                    "w_neg": -(sum(w * float(x.get("p_negative", 0.0)) for w, x in rows) / seg_wsum),
                    "w_ai_smell": -(sum(w * float(x.get("p_ai_smell", 0.0)) for w, x in rows) / seg_wsum),
                    "bias": 1.0,
                    "bonus": 1.0,
                }
                for fk, dv in (r.get("weight_delta") or {}).items():
                    scoped_delta += seg_share * float(dv) * seg_feats.get(fk, 0.0)
            out["scoped_engage_delta"] = round(scoped_delta, 4)
    return out


def compute_conversion_efficiency(
    features: dict[str, Any],
    *,
    post_signals: dict[str, Any] | None = None,
    real_metrics: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Score follower/bookmark conversion efficiency vs. hollow impression-bait reach."""
    sig = post_signals or {}
    psig = sig.get("proof_signals") or {}
    proof_density = min(1.0, max(0.0, float(features.get("proof_density", sig.get("proof_density", 0.0)))))
    bait_risk = min(
        1.0,
        max(
            0.0,
            float(
                features.get(
                    "impression_bait_risk",
                    psig.get(
                        "impression_bait_risk",
                        1.0 if (features.get("any_bait") or sig.get("any_bait")) else 0.0,
                    ),
                )
            ),
        ),
    )

    stop_rate = min(1.0, max(0.0, float(features.get("stop_rate", 0.0))))
    p_bm = min(1.0, max(0.0, float(features.get("p_bookmark", 0.0))))
    p_follow = min(1.0, max(0.0, float(features.get("p_follow", 0.0))))
    p_copy = min(1.0, max(0.0, float(features.get("p_share_copy_link", 0.0))))
    p_like = min(1.0, max(0.0, float(features.get("p_like", 0.0))))
    p_debate = min(1.0, max(0.0, float(features.get("p_quote_debate", 0.0))))
    p_dunk = min(1.0, max(0.0, float(features.get("p_quote_dunk", 0.0))))
    p_neg = min(1.0, max(0.0, float(features.get("p_negative", 0.0))))
    p_ai = min(1.0, max(0.0, float(features.get("p_ai_smell", 0.0))))
    n_valid = float(features.get("n_valid", 0.0))

    has_behavior = n_valid > 0 or any(
        float(features.get(k, 0.0)) > 0.0
        for k in ("stop_rate", "p_bookmark", "p_follow", "p_share_copy_link", "p_like")
    )
    has_proof_feat = ("proof_density" in features) or (post_signals is not None)
    artifact_conv = max(0.0, min(1.0, proof_density - 0.55 * bait_risk))

    if has_behavior:
        follow_norm = min(1.0, p_follow / 0.25)
        bm_norm = min(1.0, p_bm / 0.65)
        copy_norm = min(1.0, p_copy / 0.35)
        raw_intent = 0.40 * follow_norm + 0.38 * bm_norm + 0.22 * copy_norm
        attn_gate = 0.25 + 0.75 * stop_rate
        friction = 0.50 * p_dunk + 0.65 * p_neg + 0.25 * p_ai
        shallow_buzz = max(0.0, 0.65 * p_like + 0.35 * p_debate - 1.2 * (p_bm + p_follow))
        shallow_penalty = min(0.22, 0.35 * shallow_buzz)
        behavioral_conv = max(0.0, min(1.0, raw_intent * attn_gate - friction - shallow_penalty))
    else:
        behavioral_conv = 0.0

    if real_metrics and int(real_metrics.get("views", 0) or 0) > 0:
        views = max(1, int(real_metrics.get("views", 0) or 0))
        bms = max(0, int(real_metrics.get("bookmarks", 0) or 0))
        likes = max(0, int(real_metrics.get("likes", 0) or 0))
        followers = max(0, int(real_metrics.get("followers", 0) or 0))
        bm_to_impr = bms / views
        bm_to_like = bms / max(1, likes) if (bms > 0 or likes > 0) else 0.0
        follows_per_1k = (followers / views) * 1000.0
        bm_rate_score = min(1.0, bm_to_impr / 0.02)
        if followers > 0:
            follow_rate_score = min(
                1.0,
                math.log1p(follows_per_1k) / math.log1p(HIGH_CONVERSION_FOLLOWS_PER_1K),
            )
            conv_signal = max(
                0.0,
                min(1.0, 0.55 * follow_rate_score + 0.30 * bm_rate_score + 0.15 * artifact_conv),
            )
        else:
            conv_signal = max(
                0.0,
                min(1.0, 0.60 * bm_rate_score + 0.20 * min(1.0, bm_to_like) + 0.20 * artifact_conv),
            )
        conv_eff = max(0.0, min(1.0, conv_signal * (1.0 - 0.25 * bait_risk)))
        est_follows_per_1k = (
            follows_per_1k
            if followers > 0
            else (
                LOW_CONVERSION_FOLLOWS_PER_1K
                + (HIGH_CONVERSION_FOLLOWS_PER_1K - LOW_CONVERSION_FOLLOWS_PER_1K) * (conv_eff**1.5)
            )
        )
    else:
        bm_to_impr = float(features.get("bookmark_to_impression", p_bm))
        bm_to_like = (p_bm / max(0.02, p_like)) if (p_bm > 0 or p_like > 0) else 0.0
        if has_behavior and has_proof_feat:
            conv_signal = max(0.0, min(1.0, 0.52 * behavioral_conv + 0.48 * artifact_conv - 0.12 * bait_risk))
        elif has_behavior:
            conv_signal = behavioral_conv
        else:
            conv_signal = artifact_conv
        vanity_gap = (
            max(0.0, 0.55 * p_like + 0.45 * p_debate - (p_bm + 1.5 * p_follow + 0.5 * proof_density))
            if has_behavior
            else 0.0
        )
        conv_eff = max(0.0, min(1.0, conv_signal * (1.0 - 0.35 * bait_risk) - 0.25 * vanity_gap))
        est_follows_per_1k = (
            LOW_CONVERSION_FOLLOWS_PER_1K
            + (HIGH_CONVERSION_FOLLOWS_PER_1K - LOW_CONVERSION_FOLLOWS_PER_1K) * (conv_eff**1.5)
        )

    if conv_eff >= 0.55 and bait_risk < 0.30:
        tier = "high_conversion_artifact"
    elif conv_eff >= 0.25 and bait_risk < 0.50:
        tier = "moderate_utility"
    else:
        tier = "low_conversion_impression_bait"

    return {
        "bookmark_to_impression": round(bm_to_impr, 5),
        "bookmark_to_like": round(bm_to_like, 4),
        "proof_density": round(proof_density, 4),
        "impression_bait_risk": round(bait_risk, 4),
        "conversion_signal": round(conv_signal, 4),
        "conversion_efficiency": round(conv_eff, 4),
        "estimated_follows_per_1k": round(est_follows_per_1k, 4),
        "conversion_tier": tier,
    }


def compute_x_algo_score(
    features: dict[str, float],
    algo_weights: dict[str, float] | None = None,
    *,
    include_struct: bool = True,
    effective_reach: float | None = None,
    scoped_engage_delta: float | None = None,
) -> dict[str, float]:
    """Compute X Heavy-Ranker raw, multiplicative-gated, and OON-adjusted distribution scores."""
    w = {**DEFAULT_ALGO_WEIGHTS, **(algo_weights or {})}
    eff_delta = float(
        scoped_engage_delta if scoped_engage_delta is not None else features.get("scoped_engage_delta", 0.0)
    )
    engage = (
        w["w_stop"] * features["stop_rate"]
        + w["w_bm"] * features["p_bookmark"]
        + w["w_copy"] * features["p_share_copy_link"]
        + w["w_repost"] * features["p_repost"]
        + w["w_like"] * features["p_like"]
        + w["w_reply"] * features["p_reply"]
        + w.get("w_debate", 0.0) * features.get("p_quote_debate", 0.0)
        + w["w_follow"] * features["p_follow"]
        + w["w_dwell"] * features["dwell_log"]
        + w["w_dunk"] * features["p_quote_dunk"]
        - w["w_neg"] * features["p_negative"]
        - w.get("w_ai_smell", 0.0) * features.get("p_ai_smell", 0.0)
        + eff_delta
    )
    if include_struct:
        engage += (
            w["w_media"] * features["has_media"]
            + w["w_article"] * features["is_article"]
            - w["w_ext_url"] * features["has_external_url"]
        )
    skip_gate = (0.15 + 0.85 * max(0.0, min(1.0, features["stop_rate"]))) ** max(0.0, w["skip_exp"])
    conditional_raw = skip_gate * engage if engage >= 0 else engage
    if effective_reach is not None:
        r = max(0.0, min(1.0, float(effective_reach)))
        reach_gate = 0.0 if r <= 1e-9 else (0.20 + 0.80 * r)
        raw_score = conditional_raw * reach_gate if conditional_raw >= 0 else conditional_raw
    else:
        reach_gate = 1.0
        raw_score = conditional_raw
    oon_score = raw_score * w.get("oon_multiplier", 0.75) if raw_score >= 0 else raw_score
    # Normalized 0..100 human-readable distribution index widened to preserve contrast across 15..25 raw scores
    # (strictly monotone in raw_score so Spearman rank correlation is invariant).
    clamped = max(-30.0, min(45.0, raw_score))
    norm_score = 100.0 / (1.0 + math.exp(-0.16 * (clamped - 8.5)))
    conv = compute_conversion_efficiency(features)
    result = {
        "raw_score": round(raw_score, 4),
        "oon_score": round(oon_score, 4),
        "distribution_index": round(norm_score, 2),
        "skip_gate": round(skip_gate, 4),
        "proof_density": conv["proof_density"],
        "impression_bait_risk": conv["impression_bait_risk"],
        "bookmark_to_impression": conv["bookmark_to_impression"],
        "conversion_signal": conv["conversion_signal"],
        "conversion_efficiency": conv["conversion_efficiency"],
        "estimated_follows_per_1k": conv["estimated_follows_per_1k"],
    }
    if effective_reach is not None:
        result["conditional_raw_score"] = round(conditional_raw, 4)
        result["reach_gate"] = round(reach_gate, 4)
    return result


def load_posts_file(path: Path) -> list[dict[str, Any]]:
    """Load posts + recorded metrics from CSV, JSONL, or JSON."""
    if not path.is_file():
        raise FileNotFoundError(f"Posts file not found: {path}")

    def _int(val: Any) -> int:
        if val is None or val == "":
            return 0
        s = str(val).replace(",", "").strip()
        try:
            return max(0, int(float(s)))
        except ValueError:
            return 0

    def _bool(val: Any) -> bool:
        if isinstance(val, bool):
            return val
        return str(val or "").strip().lower() in ("1", "true", "yes", "y")

    def _normalize_row(raw: dict[str, Any], idx: int) -> dict[str, Any]:
        low_map = {str(k).strip().lower(): v for k, v in raw.items()}
        text = str(
            low_map.get("text")
            or low_map.get("text_eval")
            or low_map.get("post text")
            or low_map.get("post_text")
            or low_map.get("content")
            or low_map.get("body")
            or ""
        ).strip()
        pid = str(
            low_map.get("post_id")
            or low_map.get("id")
            or low_map.get("post link")
            or low_map.get("url")
            or f"row_{idx}"
        )
        # Extract status id from URL if present
        m = re.search(r"/status/(\d+)", pid)
        if m:
            pid = m.group(1)
        views = _int(low_map.get("views") or low_map.get("impressions"))
        likes = _int(low_map.get("likes") or low_map.get("favorites"))
        bookmarks = _int(low_map.get("bookmarks") or low_map.get("saves"))
        replies = _int(low_map.get("replies"))
        reposts = _int(low_map.get("reposts") or low_map.get("retweets"))
        followers = _int(
            low_map.get("followers")
            or low_map.get("new_followers")
            or low_map.get("new follows")
            or low_map.get("follows")
        )
        return {
            "id": pid,
            "text": text,
            "views": views,
            "likes": likes,
            "bookmarks": bookmarks,
            "replies": replies,
            "reposts": reposts,
            "followers": followers,
            "has_media": _bool(low_map.get("has_media") or low_map.get("has_visual_card")),
            "is_article": _bool(low_map.get("is_article")),
            "has_external_url": low_map.get("has_external_url") if "has_external_url" in low_map else None,
        }

    suffix = path.suffix.lower()
    rows: list[dict[str, Any]] = []
    if suffix == ".csv":
        with path.open("r", encoding="utf-8-sig", newline="") as f:
            reader = csv.DictReader(f)
            for idx, r in enumerate(reader):
                norm = _normalize_row(r, idx)
                if norm["text"]:
                    rows.append(norm)
    elif suffix == ".jsonl":
        for idx, line in enumerate(path.read_text(encoding="utf-8").splitlines()):
            if line.strip():
                norm = _normalize_row(json.loads(line), idx)
                if norm["text"]:
                    rows.append(norm)
    elif suffix == ".json":
        data = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(data, dict) and "posts" in data:
            data = data["posts"]
        if not isinstance(data, list):
            raise ValueError("JSON posts file must be a list of objects or {'posts': [...]}")
        for idx, r in enumerate(data):
            norm = _normalize_row(r, idx)
            if norm["text"]:
                rows.append(norm)
    else:
        raise ValueError(f"Unsupported posts format: {suffix} (expected .csv, .jsonl, or .json)")
    return rows


def stratified_train_holdout_split(posts: list[dict[str, Any]], train_ratio: float = 0.6) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Split posts stratified by view rank (3 of every 5 to train when 0.6)."""
    ordered = sorted(posts, key=lambda r: r["views"])
    train: list[dict[str, Any]] = []
    holdout: list[dict[str, Any]] = []
    if abs(train_ratio - 0.6) < 0.05 and len(ordered) >= 10:
        for idx, r in enumerate(ordered):
            if idx % 5 in (0, 2, 4):
                train.append(r)
            else:
                holdout.append(r)
    else:
        cutoff = max(1, int(round(len(ordered) * train_ratio)))
        for idx, r in enumerate(ordered):
            if (idx * 10) % 10 < int(train_ratio * 10) and len(train) < cutoff:
                train.append(r)
            else:
                holdout.append(r)
    return train, holdout


def summarize_conversion_diagnostics(
    posts: list[dict[str, Any]],
    reactions_by_post: dict[str, list[dict[str, Any]]] | None = None,
    macro_multipliers: dict[str, float] | None = None,
) -> dict[str, Any]:
    """Summarize empirical bookmark-to-impression, proof-density, and follower-conversion diagnostics."""
    benchmark_ref = {
        "low_conversion_follows_per_1k": LOW_CONVERSION_FOLLOWS_PER_1K,
        "high_conversion_follows_per_1k": HIGH_CONVERSION_FOLLOWS_PER_1K,
        "benchmark_ratio_x": CONVERSION_BENCHMARK_RATIO_X,
    }
    valid_posts = [p for p in posts if int(p.get("views", 0) or 0) > 0]
    if not valid_posts:
        return {
            "n_posts": 0,
            "has_follower_data": False,
            "benchmark_reference": benchmark_ref,
        }

    records: list[dict[str, Any]] = []
    tot_views = 0
    tot_bms = 0
    tot_likes = 0
    tot_follows = 0
    rx_map = reactions_by_post or {}
    macro_m = macro_multipliers or DEFAULT_MACRO_MULTIPLIERS

    for p in valid_posts:
        sig = extract_post_signals(
            str(p.get("text") or ""),
            has_media=bool(p.get("has_media")),
            is_article=bool(p.get("is_article")),
            has_external_url=p.get("has_external_url"),
        )
        rows = rx_map.get(str(p.get("id") or ""))
        if rows:
            feat = aggregate_post_reactions(
                rows,
                post_signals=sig,
                archetype_weights=DEFAULT_ARCHETYPE_WEIGHTS,
                macro_multipliers=macro_m,
            )
        else:
            feat = {
                "proof_density": sig["proof_density"],
                "impression_bait_risk": sig["impression_bait_risk"],
                "any_bait": 1.0 if sig.get("any_bait") else 0.0,
            }
        conv = compute_conversion_efficiency(feat, post_signals=sig, real_metrics=p)
        v = max(1, int(p.get("views", 0) or 0))
        b = max(0, int(p.get("bookmarks", 0) or 0))
        lk = max(0, int(p.get("likes", 0) or 0))
        fl = max(0, int(p.get("followers", 0) or 0))
        tot_views += v
        tot_bms += b
        tot_likes += lk
        tot_follows += fl
        records.append({
            "views": v,
            "bookmarks": b,
            "likes": lk,
            "followers": fl,
            "proof_density": conv["proof_density"],
            "impression_bait_risk": conv["impression_bait_risk"],
            "bookmark_to_impression": b / v,
            "follows_per_1k": (fl / v) * 1000.0,
            "conversion_efficiency": conv["conversion_efficiency"],
            "conversion_signal": conv["conversion_signal"],
        })

    has_follower_data = tot_follows > 0
    out: dict[str, Any] = {
        "n_posts": len(records),
        "total_views": tot_views,
        "total_bookmarks": tot_bms,
        "total_likes": tot_likes,
        "total_followers": tot_follows,
        "has_follower_data": has_follower_data,
        "bookmark_to_impression": round(tot_bms / max(1, tot_views), 5),
        "bookmark_to_like": round(tot_bms / max(1, tot_likes), 4),
        "mean_proof_density": round(statistics.mean(r["proof_density"] for r in records), 4),
        "mean_conversion_efficiency": round(statistics.mean(r["conversion_efficiency"] for r in records), 4),
        "benchmark_reference": benchmark_ref,
    }
    if has_follower_data:
        out["follows_per_1k_impressions"] = round((tot_follows / max(1, tot_views)) * 1000.0, 4)

    if len(records) >= 2:
        ordered = sorted(records, key=lambda r: (r["proof_density"], -r["impression_bait_risk"]))
        mid = len(ordered) // 2
        low_c = ordered[:mid]
        high_c = ordered[mid:]
        lo_bm = sum(r["bookmarks"] for r in low_c) / max(1, sum(r["views"] for r in low_c))
        hi_bm = sum(r["bookmarks"] for r in high_c) / max(1, sum(r["views"] for r in high_c))
        out["high_proof_vs_low_proof"] = {
            "high_proof_n": len(high_c),
            "low_proof_n": len(low_c),
            "high_proof_mean_density": round(statistics.mean(r["proof_density"] for r in high_c), 4),
            "low_proof_mean_density": round(statistics.mean(r["proof_density"] for r in low_c), 4),
            "high_proof_bm_to_impression": round(hi_bm, 5),
            "low_proof_bm_to_impression": round(lo_bm, 5),
            "bm_rate_lift_x": round(hi_bm / lo_bm, 2) if lo_bm > 1e-9 else None,
        }
        if has_follower_data:
            lo_fl = (sum(r["followers"] for r in low_c) / max(1, sum(r["views"] for r in low_c))) * 1000.0
            hi_fl = (sum(r["followers"] for r in high_c) / max(1, sum(r["views"] for r in high_c))) * 1000.0
            out["high_proof_vs_low_proof"].update({
                "high_proof_follows_per_1k": round(hi_fl, 4),
                "low_proof_follows_per_1k": round(lo_fl, 4),
                "follower_conversion_lift_x": round(hi_fl / lo_fl, 2) if lo_fl > 1e-9 else None,
            })
    return out


def fit_calibration_profile(
    posts: list[dict[str, Any]],
    reactions_by_post: dict[str, list[dict[str, Any]]],
    *,
    include_struct: bool = True,
    seed: int = 20261208,
    existing_profile: dict[str, Any] | None = None,
    backend: str = "auto",
    bootstrap_samples: int = 0,
) -> dict[str, Any]:
    """Optimize X Heavy-Ranker weights + macro archetype multipliers on Train and validate on Holdout."""
    prev_memory = [
        r for r in ((existing_profile or {}).get("scoped_memory") or []) if isinstance(r, dict)
    ]
    surviving_prev, inv_report = invalidate_removed_sources(prev_memory, posts, return_report=True)
    nonzero = [p for p in posts if p["views"] > 0 and reactions_by_post.get(p["id"])]
    if len(nonzero) < 5:
        fresh_small = extract_scoped_calibration_rules(nonzero, reactions_by_post)
        merged_small = consolidate_scoped_memory([*surviving_prev, *fresh_small])
        return {
            "status": "insufficient_data",
            "n_posts": len(nonzero),
            "min_required": 5,
            "algo_weights": dict(DEFAULT_ALGO_WEIGHTS),
            "macro_multipliers": dict(DEFAULT_MACRO_MULTIPLIERS),
            "archetype_weights": dict(DEFAULT_ARCHETYPE_WEIGHTS),
            "conversion_diagnostics": summarize_conversion_diagnostics(nonzero, reactions_by_post),
            "scoped_memory": merged_small,
            "memory_invalidation": inv_report,
        }

    use_split = len(nonzero) >= 10
    if use_split:
        train, holdout = stratified_train_holdout_split(nonzero, 0.6)
    else:
        train, holdout = nonzero, []

    def featurize(ds: list[dict[str, Any]], macro_m: dict[str, float]) -> list[dict[str, float]]:
        out: list[dict[str, float]] = []
        for p in ds:
            sig = extract_post_signals(
                p["text"],
                has_media=bool(p.get("has_media")),
                is_article=bool(p.get("is_article")),
                has_external_url=p.get("has_external_url"),
            )
            out.append(
                aggregate_post_reactions(
                    reactions_by_post[p["id"]],
                    post_signals=sig,
                    archetype_weights=DEFAULT_ARCHETYPE_WEIGHTS,
                    macro_multipliers=macro_m,
                )
            )
        return out

    def eval_split(ds: list[dict[str, Any]], w: dict[str, float], macro_m: dict[str, float]) -> dict[str, Any]:
        if not ds:
            return {}
        feats = featurize(ds, macro_m)
        preds = [compute_x_algo_score(f, w, include_struct=include_struct)["raw_score"] for f in feats]
        lv = [math.log1p(p["views"]) for p in ds]
        lbm = [math.log1p(p["bookmarks"]) for p in ds]
        eng = [(p["likes"] + 4 * p["bookmarks"] + 4 * p["replies"] + 3 * p["reposts"]) / max(1, p["views"]) for p in ds]
        bm_rates = [p["bookmarks"] / max(1, p["views"]) for p in ds]
        proofs = [f.get("proof_density", 0.0) for f in feats]
        convs = [
            compute_conversion_efficiency(f, real_metrics=p)["conversion_efficiency"]
            for f, p in zip(feats, ds, strict=True)
        ]
        rho_lv = spearman_rank_corr(preds, lv)
        rho_bm = spearman_rank_corr(preds, lbm)
        rho_eng = spearman_rank_corr(preds, eng)
        split_out: dict[str, Any] = {
            "n": len(ds),
            "rho_log_views": round(rho_lv, 4),
            "p_log_views": round(spearman_p_value(rho_lv, len(ds)), 5),
            "rho_log_bookmarks": round(rho_bm, 4),
            "rho_eng_rate": round(rho_eng, 4),
            "top25_views_recall": round(top_quartile_recall(preds, lv), 4),
            "mean_bm_sd": round(statistics.mean(f["bm_sd"] for f in feats), 4),
            "mean_bookmark_to_impression": round(statistics.mean(bm_rates), 5),
            "mean_proof_density": round(statistics.mean(proofs), 4),
            "mean_conversion_efficiency": round(statistics.mean(convs), 4),
            "rho_proof_vs_bm_rate": round(spearman_rank_corr(proofs, bm_rates), 4),
        }
        if any(int(p.get("followers", 0) or 0) > 0 for p in ds):
            follows_1k = [(int(p.get("followers", 0) or 0) / max(1, p["views"])) * 1000.0 for p in ds]
            split_out["mean_follows_per_1k"] = round(statistics.mean(follows_1k), 4)
            split_out["rho_conv_vs_follows_per_1k"] = round(spearman_rank_corr(convs, follows_1k), 4)
        return split_out

    baseline_macro = dict(DEFAULT_MACRO_MULTIPLIERS)
    baseline_weights = dict(DEFAULT_ALGO_WEIGHTS)
    before_train = eval_split(train, baseline_weights, baseline_macro)
    before_holdout = eval_split(holdout, baseline_weights, baseline_macro)

    # Import lazily so the standalone scoring helpers remain usable on their own.
    import windsim_kernel as kernel

    tr_lv = [math.log1p(p["views"]) for p in train]
    tr_lbm = [math.log1p(p["bookmarks"]) for p in train]
    lv_ranks, lbm_ranks = average_ranks(tr_lv), average_ranks(tr_lbm)
    feats_tr = featurize(train, baseline_macro)
    fit = kernel.calibrate_weights_fast(
        feats_tr, tr_lv, tr_lbm, lv_ranks, lbm_ranks, baseline_weights,
        include_struct=include_struct, seed=seed, backend=backend, n_bootstrap=bootstrap_samples,
        holdout_features=featurize(holdout, baseline_macro) if bootstrap_samples else [],
        holdout_lv=[math.log1p(p["views"]) for p in holdout] if bootstrap_samples else [],
    )
    best_w = fit["algo_weights"]
    best_m = dict(baseline_macro)

    def objective(fs: list[dict[str, float]]) -> float:
        return kernel.objective(fs, best_w, baseline_weights, lv_ranks, lbm_ranks, include_struct)

    # Compare macro candidates with the same Python reductions even after a native fit.
    best_obj = objective(feats_tr)

    # Tune 4 macro-cohort multipliers on Train only (bounded in [0.35, 2.2])
    for step in (0.35, 0.15):
        for mk in list(best_m.keys()):
            for mult in (1.0 - step, 1.0 + step):
                cand_m = dict(best_m)
                cand_m[mk] = min(2.2, max(0.35, cand_m[mk] * mult))
                cand_f = featurize(train, cand_m)
                val = objective(cand_f)
                if val > best_obj:
                    best_m, best_obj = cand_m, val

    # Fold macro multipliers into concrete normalized archetype weights for profile portability
    raw_arch_w = {
        arch: DEFAULT_ARCHETYPE_WEIGHTS[arch] * best_m[ARCHETYPE_MACRO[arch]]
        for arch in DEFAULT_ARCHETYPE_WEIGHTS
    }
    tot_w = sum(raw_arch_w.values()) or 1.0
    norm_arch_w = {k: round(v / tot_w, 5) for k, v in raw_arch_w.items()}

    fresh_scoped = extract_scoped_calibration_rules(nonzero, reactions_by_post)
    merged_scoped = consolidate_scoped_memory([*surviving_prev, *fresh_scoped])

    return {
        "status": "calibrated",
        **({"bootstrap_ci": fit["bootstrap_ci"]} if bootstrap_samples > 0 else {}),
        "n_posts": len(nonzero),
        "train_n": len(train),
        "holdout_n": len(holdout),
        "before_train": before_train,
        "after_train": eval_split(train, best_w, best_m),
        "before_holdout": before_holdout,
        "after_holdout": eval_split(holdout, best_w, best_m),
        "conversion_diagnostics": summarize_conversion_diagnostics(nonzero, reactions_by_post, best_m),
        "algo_weights": {k: round(v, 4) for k, v in best_w.items()},
        "macro_multipliers": {k: round(v, 4) for k, v in best_m.items()},
        "archetype_weights": norm_arch_w,
        "scoped_memory": merged_scoped,
        "memory_invalidation": inv_report,
    }


def _parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    p = argparse.ArgumentParser(description="Calibrate Wind Tunnel weights against real X post history.")
    p.add_argument("--posts", required=True, help="Path to CSV, JSONL, or JSON of posts with real views/bookmarks/likes.")
    p.add_argument("--sim-results", required=True, help="Path to cached Wind Tunnel raw simulation JSON.")
    p.add_argument("--profile-out", required=True, help="Output path for tuned local profile JSON.")
    p.add_argument("--existing-profile", default=None, help="Optional prior profile JSON to preserve/invalidate scoped memory.")
    p.add_argument("--bootstrap", type=int, default=0, metavar="N", help="Train resamples for 95%% intervals.")
    p.add_argument("--backend", choices=("auto", "c", "python"), default="auto")
    p.add_argument("--no-struct", action="store_true", help="Exclude structural metadata weights (media/article/ext_url).")
    return p.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = _parse_args(argv)
    posts = load_posts_file(Path(args.posts))
    sim_raw = json.loads(Path(args.sim_results).read_text(encoding="utf-8"))
    if isinstance(sim_raw, dict) and "results" in sim_raw:
        sim_raw = sim_raw["results"]
    by_post: dict[str, list[dict[str, Any]]] = {}
    for row in sim_raw:
        pid = str(row.get("post_id") or "")
        if pid:
            by_post.setdefault(pid, []).append(row)

    out_path = Path(args.profile_out)
    prior_path = Path(args.existing_profile) if args.existing_profile else (out_path if out_path.is_file() else None)
    existing_profile = json.loads(prior_path.read_text(encoding="utf-8")) if (prior_path and prior_path.is_file()) else None
    profile = fit_calibration_profile(
        posts, by_post, include_struct=not args.no_struct, existing_profile=existing_profile,
        backend=args.backend, bootstrap_samples=args.bootstrap,
    )
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(profile, indent=2), encoding="utf-8")
    print(json.dumps(profile, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
