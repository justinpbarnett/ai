#!/usr/bin/env python3
"""Zero-dependency calibration, Spearman validation, and X Heavy-Ranker scoring module.

Can run standalone against a user CSV/JSONL post history + cached simulation output,
or be imported by ``wind_tunnel.py`` for the ``calibrate`` subcommand and scoring math.
"""

from __future__ import annotations

import argparse
import csv
import json
import math
import random
import re
import statistics
import sys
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


def extract_post_signals(
    text: str,
    *,
    has_media: bool = False,
    is_article: bool = False,
    has_external_url: bool | None = None,
) -> dict[str, Any]:
    """Extract deterministic structural features from a post without external calls."""
    clean = text.strip()
    ext_url = bool(_URL_RE.search(clean)) if has_external_url is None else bool(has_external_url)
    bait = detect_engagement_bait(clean)
    return {
        "has_media": bool(has_media),
        "is_article": bool(is_article) or (clean.startswith("# ") and len(clean) >= 1800),
        "has_external_url": ext_url,
        "bait": bait,
        "any_bait": any(bait.values()),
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


def aggregate_post_reactions(
    reactions: list[dict[str, Any]],
    *,
    post_signals: dict[str, Any],
    archetype_weights: dict[str, float] | None = None,
    macro_multipliers: dict[str, float] | None = None,
) -> dict[str, float]:
    """Aggregate per-persona simulator reactions into weighted X Heavy-Ranker features."""
    valid = [r for r in reactions if r.get("ok", True) and isinstance(r.get("reaction") or r, dict)]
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
        }

    base_w = archetype_weights or DEFAULT_ARCHETYPE_WEIGHTS
    macro_m = macro_multipliers or DEFAULT_MACRO_MULTIPLIERS
    ws: list[float] = []
    parsed_list: list[dict[str, Any]] = []
    for item in valid:
        rx = item["reaction"] if "reaction" in item and isinstance(item["reaction"], dict) else item
        arch = str(item.get("archetype") or rx.get("archetype") or "silent_domain_practitioner")
        w = float(base_w.get(arch, 0.1)) * float(macro_m.get(ARCHETYPE_MACRO.get(arch, "practitioner"), 1.0))
        ws.append(max(1e-6, w))
        parsed_list.append(rx)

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

    return {
        "n_valid": float(len(parsed_list)),
        "stop_rate": stop_rate,
        "p_bookmark": wavg("p_bookmark", 0.0),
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
    }


def compute_x_algo_score(
    features: dict[str, float],
    algo_weights: dict[str, float] | None = None,
    *,
    include_struct: bool = True,
) -> dict[str, float]:
    """Compute X Heavy-Ranker raw, multiplicative-gated, and OON-adjusted distribution scores."""
    w = {**DEFAULT_ALGO_WEIGHTS, **(algo_weights or {})}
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
    )
    if include_struct:
        engage += (
            w["w_media"] * features["has_media"]
            + w["w_article"] * features["is_article"]
            - w["w_ext_url"] * features["has_external_url"]
        )
    skip_gate = (0.15 + 0.85 * max(0.0, min(1.0, features["stop_rate"]))) ** max(0.0, w["skip_exp"])
    raw_score = skip_gate * engage if engage >= 0 else engage
    oon_score = raw_score * w.get("oon_multiplier", 0.75) if raw_score >= 0 else raw_score
    # Normalized 0..100 human-readable distribution index widened to preserve contrast across 15..25 raw scores
    # (strictly monotone in raw_score so Spearman rank correlation is invariant).
    clamped = max(-30.0, min(45.0, raw_score))
    norm_score = 100.0 / (1.0 + math.exp(-0.16 * (clamped - 8.5)))
    return {
        "raw_score": round(raw_score, 4),
        "oon_score": round(oon_score, 4),
        "distribution_index": round(norm_score, 2),
        "skip_gate": round(skip_gate, 4),
    }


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
        followers = _int(low_map.get("followers"))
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


def fit_calibration_profile(
    posts: list[dict[str, Any]],
    reactions_by_post: dict[str, list[dict[str, Any]]],
    *,
    include_struct: bool = True,
    seed: int = 20261208,
) -> dict[str, Any]:
    """Optimize X Heavy-Ranker weights + macro archetype multipliers on Train and validate on Holdout."""
    nonzero = [p for p in posts if p["views"] > 0 and reactions_by_post.get(p["id"])]
    if len(nonzero) < 5:
        return {
            "status": "insufficient_data",
            "n_posts": len(nonzero),
            "min_required": 5,
            "algo_weights": dict(DEFAULT_ALGO_WEIGHTS),
            "macro_multipliers": dict(DEFAULT_MACRO_MULTIPLIERS),
            "archetype_weights": dict(DEFAULT_ARCHETYPE_WEIGHTS),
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
        rho_lv = spearman_rank_corr(preds, lv)
        rho_bm = spearman_rank_corr(preds, lbm)
        rho_eng = spearman_rank_corr(preds, eng)
        return {
            "n": len(ds),
            "rho_log_views": round(rho_lv, 4),
            "p_log_views": round(spearman_p_value(rho_lv, len(ds)), 5),
            "rho_log_bookmarks": round(rho_bm, 4),
            "rho_eng_rate": round(rho_eng, 4),
            "top25_views_recall": round(top_quartile_recall(preds, lv), 4),
            "mean_bm_sd": round(statistics.mean(f["bm_sd"] for f in feats), 4),
        }

    baseline_macro = dict(DEFAULT_MACRO_MULTIPLIERS)
    baseline_weights = dict(DEFAULT_ALGO_WEIGHTS)
    before_train = eval_split(train, baseline_weights, baseline_macro)
    before_holdout = eval_split(holdout, baseline_weights, baseline_macro)

    # Regularized rank optimization strictly on Train
    lv_ranks = average_ranks([math.log1p(p["views"]) for p in train])
    lbm_ranks = average_ranks([math.log1p(p["bookmarks"]) for p in train])
    tr_lv = [math.log1p(p["views"]) for p in train]
    tr_lbm = [math.log1p(p["bookmarks"]) for p in train]

    tunable_keys = [
        "w_stop", "w_bm", "w_copy", "w_repost", "w_like", "w_reply", "w_debate",
        "w_follow", "w_dwell", "w_dunk", "w_neg", "skip_exp",
    ]
    if include_struct:
        tunable_keys.extend(["w_media", "w_article", "w_ext_url"])

    feats_tr = featurize(train, baseline_macro)

    def objective(w: dict[str, float], fs: list[dict[str, float]]) -> float:
        preds = [compute_x_algo_score(f, w, include_struct=include_struct)["raw_score"] for f in fs]
        s_lv = spearman_rank_corr(preds, tr_lv)
        p_lv = pearson_corr(preds, lv_ranks)
        s_bm = spearman_rank_corr(preds, tr_lbm)
        p_bm = pearson_corr(preds, lbm_ranks)
        l2 = 0.0015 * sum((w[k] - baseline_weights[k]) ** 2 for k in tunable_keys)
        return 0.55 * p_lv + 0.25 * s_lv + 0.15 * s_bm + 0.05 * p_bm - l2

    best_w = dict(baseline_weights)
    best_m = dict(baseline_macro)
    best_obj = objective(best_w, feats_tr)
    rng = random.Random(seed)

    for restart in range(20):
        cur = dict(baseline_weights)
        if restart > 0:
            for k in tunable_keys:
                if k == "skip_exp":
                    cur[k] = rng.choice([0.0, 0.25, 0.5, 1.0])
                elif k in ("w_dunk", "w_article"):
                    cur[k] = rng.uniform(-4.0, 4.0)
                else:
                    cur[k] = max(0.0, baseline_weights[k] * rng.uniform(0.3, 2.2) + rng.uniform(-0.2, 0.6))
        cur_obj = objective(cur, feats_tr)
        for step_scale in (0.5, 0.2, 0.08):
            for _ in range(2):
                for k in tunable_keys:
                    step = step_scale * max(1.0, abs(cur[k]))
                    for delta in (-step, step):
                        cand = dict(cur)
                        cand[k] = cand[k] + delta
                        if k == "skip_exp":
                            cand[k] = min(2.0, max(0.0, cand[k]))
                        elif k not in ("w_dunk", "w_article"):
                            cand[k] = max(0.0, cand[k])
                        val = objective(cand, feats_tr)
                        if val > cur_obj:
                            cur, cur_obj = cand, val
        if cur_obj > best_obj:
            best_w, best_obj = cur, cur_obj

    # Tune 4 macro-cohort multipliers on Train only (bounded in [0.35, 2.2])
    for step in (0.35, 0.15):
        for mk in list(best_m.keys()):
            for mult in (1.0 - step, 1.0 + step):
                cand_m = dict(best_m)
                cand_m[mk] = min(2.2, max(0.35, cand_m[mk] * mult))
                cand_f = featurize(train, cand_m)
                val = objective(best_w, cand_f)
                if val > best_obj:
                    best_m, best_obj = cand_m, val

    # Fold macro multipliers into concrete normalized archetype weights for profile portability
    raw_arch_w = {
        arch: DEFAULT_ARCHETYPE_WEIGHTS[arch] * best_m[ARCHETYPE_MACRO[arch]]
        for arch in DEFAULT_ARCHETYPE_WEIGHTS
    }
    tot_w = sum(raw_arch_w.values()) or 1.0
    norm_arch_w = {k: round(v / tot_w, 5) for k, v in raw_arch_w.items()}

    return {
        "status": "calibrated",
        "n_posts": len(nonzero),
        "train_n": len(train),
        "holdout_n": len(holdout),
        "before_train": before_train,
        "after_train": eval_split(train, best_w, best_m),
        "before_holdout": before_holdout,
        "after_holdout": eval_split(holdout, best_w, best_m),
        "algo_weights": {k: round(v, 4) for k, v in best_w.items()},
        "macro_multipliers": {k: round(v, 4) for k, v in best_m.items()},
        "archetype_weights": norm_arch_w,
    }


def _parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    p = argparse.ArgumentParser(description="Calibrate Wind Tunnel weights against real X post history.")
    p.add_argument("--posts", required=True, help="Path to CSV, JSONL, or JSON of posts with real views/bookmarks/likes.")
    p.add_argument("--sim-results", required=True, help="Path to cached Wind Tunnel raw simulation JSON.")
    p.add_argument("--profile-out", required=True, help="Output path for tuned local profile JSON.")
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

    profile = fit_calibration_profile(posts, by_post, include_struct=not args.no_struct)
    out_path = Path(args.profile_out)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(profile, indent=2), encoding="utf-8")
    print(json.dumps(profile, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
