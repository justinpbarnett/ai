"""Multi-provider panel sharding, robust JSON repair, OpenRouter caching, and inter-model disagreement helpers.

Ported from fanout v4.1 patterns with zero external dependencies (Python 3.11+ stdlib only).
"""

from __future__ import annotations

import json
import re
import statistics
from collections import defaultdict
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

_NUMERIC_WEIGHT_RE = re.compile(r"^\d+(?:\.\d+)?$")
_THINK_BLOCK_RE = re.compile(r"<think>[\s\S]*?</think>", re.IGNORECASE)
_CODE_FENCE_RE = re.compile(r"```(?:json|JSON)?\s*\n([\s\S]*?)```")
_INVALID_JSON_ESCAPE_RE = re.compile(r'(?<!\\)\\([^"\\/bfnrtu])')
_BACKTICK_SPAN_RE = re.compile(r"`([^`\n]{1,300})`")

PANEL_PRESETS: dict[str, list[str]] = {
    "deepseek": ["deepseek/deepseek-v4.1-flash-1017"],
    "diverse-3": [
        "deepseek/deepseek-v4.1-flash-1017",
        "qwen/qwen3.7-flash",
        "google/gemini-2.5-flash-lite",
    ],
    "diverse-4": [
        "deepseek/deepseek-v4.1-flash-1017",
        "qwen/qwen3.7-flash",
        "google/gemini-2.5-flash-lite",
        "mistralai/mistral-small-3.2-24b-instruct",
    ],
}

_OPEN_WEIGHT_FAMILIES = frozenset({"deepseek", "qwen", "mistralai", "meta-llama", "z-ai", "minimax"})
_FP8_VERIFIED_FAMILIES = frozenset({"deepseek"})


@dataclass(frozen=True)
class ModelSpec:
    """Normalized OpenRouter model + panel weight specification."""

    model: str
    weight: float = 1.0

    @property
    def family(self) -> str:
        if "/" in self.model:
            return self.model.split("/", 1)[0].lower()
        low = self.model.lower()
        for fam in ("deepseek", "gemini", "gemma", "qwen", "mistral", "llama", "claude", "gpt", "glm", "minimax"):
            if fam in low:
                if fam in ("gemini", "gemma"):
                    return "google"
                if fam == "claude":
                    return "anthropic"
                if fam == "gpt":
                    return "openai"
                return fam
        return "other"


def _split_trailing_weight(raw: str) -> tuple[str, float]:
    """Parse optional trailing `:weight` while preserving OpenRouter variant tags (`:free`, `:tee`)."""
    token = raw.strip()
    if ":" not in token:
        return token, 1.0
    head, tail = token.rsplit(":", 1)
    if _NUMERIC_WEIGHT_RE.match(tail.strip()):
        weight = float(tail.strip())
        if weight <= 0:
            raise ValueError(f"Model weight must be > 0 in '{raw}'")
        return head.strip(), weight
    return token, 1.0


def parse_model_spec(raw: str) -> ModelSpec:
    """Parse one model spec string (accepting optional `openrouter:` / `openrouter/` prefix and `:weight`)."""
    body, weight = _split_trailing_weight(raw)
    if body.lower().startswith("openrouter:"):
        body = body.split(":", 1)[1].strip()
    elif body.lower().startswith("openrouter/"):
        body = body.split("/", 1)[1].strip()
    if not body:
        raise ValueError(f"Empty model spec '{raw}'")
    return ModelSpec(model=body, weight=weight)


def parse_model_panel(
    *,
    models_arg: str | list[str] | None = None,
    panel_name: str | None = None,
    default_model: str = "deepseek/deepseek-v4.1-flash-1017",
) -> list[ModelSpec]:
    """Resolve `--models` or `--panel` into a weighted list of ModelSpecs."""
    if models_arg:
        raw_parts = [p.strip() for p in models_arg.split(",") if p.strip()] if isinstance(models_arg, str) else list(models_arg)
        if raw_parts:
            return [parse_model_spec(p) for p in raw_parts]
    if panel_name:
        key = panel_name.strip().lower()
        if key not in PANEL_PRESETS:
            known = ", ".join(sorted(PANEL_PRESETS.keys()))
            raise ValueError(f"Unknown --panel '{panel_name}'. Available presets: {known}")
        return [parse_model_spec(m) for m in PANEL_PRESETS[key]]
    return [parse_model_spec(default_model)]


def allocate_personas_by_model(
    personas: list[Any],
    specs: list[ModelSpec],
) -> list[tuple[ModelSpec, list[Any]]]:
    """Shard personas contiguously by model family using largest-remainder weighting and archetype stratification.

    Groups all personas for each model into one contiguous shard (never round-robinning API calls),
    while cycling across archetypes so every model family evaluates a balanced mix of reader archetypes.
    """
    n = len(personas)
    if n == 0 or not specs:
        return []
    if len(specs) == 1:
        return [(specs[0], list(personas))]

    total_w = sum(s.weight for s in specs)
    exact = [(s.weight / total_w) * n for s in specs]
    counts = [int(x) for x in exact]
    rem = n - sum(counts)
    order = sorted(range(len(specs)), key=lambda i: (exact[i] - counts[i], specs[i].weight), reverse=True)
    for idx in order[:rem]:
        counts[idx] += 1

    # Deal personas in archetype-interleaved order into model buckets so each shard gets balanced archetypes,
    # while execution still runs one contiguous shard per model family!
    buckets: list[list[Any]] = [[] for _ in specs]
    target_counts = list(counts)
    m_cursor = 0
    for p in personas:
        for _ in range(len(specs)):
            if len(buckets[m_cursor]) < target_counts[m_cursor]:
                buckets[m_cursor].append(p)
                m_cursor = (m_cursor + 1) % len(specs)
                break
            m_cursor = (m_cursor + 1) % len(specs)

    return [(spec, bucket) for spec, bucket in zip(specs, buckets, strict=True) if bucket]


def estimate_tokens(text: str) -> int:
    if not text:
        return 0
    return max(1, int(len(text) / 3.6) + 4)


def resolve_openrouter_provider(
    model: str,
    family: str,
    preset: str = "speed_fp8",
) -> dict[str, Any] | None:
    """Resolve OpenRouter `provider` routing prefs without sending unsupported quantization filters to closed APIs."""
    del model  # reserved for future model-specific overrides
    if preset == "default":
        return None
    if preset == "speed_fp8":
        if family in _FP8_VERIFIED_FAMILIES:
            return {
                "quantizations": ["fp8"],
                "max_price": {"prompt": 0.14, "completion": 0.40},
                "allow_fallbacks": True,
            }
        if family in _OPEN_WEIGHT_FAMILIES:
            return {"sort": "throughput", "allow_fallbacks": True}
        return None
    if preset == "cheap" and family in _OPEN_WEIGHT_FAMILIES:
        return {"sort": "price", "allow_fallbacks": True}
    return None


def build_cache_aware_messages(
    system_prompt: str,
    shared_prefix: str,
    variable_suffix: str,
    *,
    family: str,
    strip_fields: set[str] | None = None,
) -> list[dict[str, Any]]:
    """Build OpenRouter messages with explicit multipart `cache_control` for Google/Anthropic shards."""
    stripped = strip_fields or set()
    full_user = f"{shared_prefix}\n\n{variable_suffix}".strip() if (shared_prefix and variable_suffix) else (shared_prefix or variable_suffix)
    use_cache_ctrl = (
        family in ("anthropic", "google")
        and "cache_control" not in stripped
        and (estimate_tokens(system_prompt) + estimate_tokens(shared_prefix)) >= 900
    )

    messages: list[dict[str, Any]] = []
    if system_prompt:
        if use_cache_ctrl and estimate_tokens(system_prompt) >= 900:
            messages.append(
                {
                    "role": "system",
                    "content": [
                        {
                            "type": "text",
                            "text": system_prompt,
                            "cache_control": {"type": "ephemeral"},
                        }
                    ],
                }
            )
        else:
            messages.append({"role": "system", "content": system_prompt})

    if use_cache_ctrl and shared_prefix and variable_suffix:
        messages.append(
            {
                "role": "user",
                "content": [
                    {"type": "text", "text": shared_prefix, "cache_control": {"type": "ephemeral"}},
                    {"type": "text", "text": variable_suffix},
                ],
            }
        )
    else:
        messages.append({"role": "user", "content": full_user})
    return messages


def detect_unsupported_fields(error_body: str) -> set[str]:
    low = error_body.lower()
    fields: set[str] = set()
    for field in ("reasoning", "response_format", "session_id", "prompt_cache_key", "seed", "provider", "cache_control"):
        if field in low:
            fields.add(field)
    return fields


# ---------------------------------------------------------------------------
# Bulletproof JSON Extraction & Repair (ported from fanout v4.1)
# ---------------------------------------------------------------------------


def strip_thinking_tags(text: str) -> str:
    return _THINK_BLOCK_RE.sub("", text).strip()


def repair_invalid_json_escapes(text: str) -> str:
    """Escape stray backslashes (e.g. regex \\s, \\d, \\w) inside JSON string literals."""
    return _INVALID_JSON_ESCAPE_RE.sub(r"\\\\\1", text)


def repair_unescaped_code_quotes(text: str) -> str:
    """Escape unescaped double quotes inside inline backtick code spans (e.g. `metric["kind"]`)."""
    def _fix_span(match: re.Match[str]) -> str:
        inner = match.group(1)
        if '"' not in inner:
            return match.group(0)
        fixed = re.sub(r'(?<!\\)"', r'\\"', inner)
        return f"`{fixed}`"

    return _BACKTICK_SPAN_RE.sub(_fix_span, text)


def is_truncated_root(text: str) -> bool:
    """Detect whether a string starting with '{' or '[' is truncated (unbalanced delimiters)."""
    stripped = text.lstrip()
    if not stripped or stripped[0] not in "{[":
        return False
    opener = stripped[0]
    closer = "}" if opener == "{" else "]"
    depth = 0
    in_str = False
    escaped = False
    for ch in stripped:
        if in_str:
            if escaped:
                escaped = False
            elif ch == "\\":
                escaped = True
            elif ch == '"':
                in_str = False
        else:
            if ch == '"':
                in_str = True
            elif ch == opener:
                depth += 1
            elif ch == closer:
                depth -= 1
                if depth == 0:
                    return False
    return depth > 0 or in_str


def _iter_balanced_objects(text: str) -> list[str]:
    candidates: list[str] = []
    n = len(text)
    i = 0
    while i < n:
        if text[i] == "{":
            stack = ["{"]
            in_str = False
            escaped = False
            j = i + 1
            while j < n and stack:
                c = text[j]
                if in_str:
                    if escaped:
                        escaped = False
                    elif c == "\\":
                        escaped = True
                    elif c == '"':
                        in_str = False
                else:
                    if c == '"':
                        in_str = True
                    elif c in "{[":
                        stack.append(c)
                    elif (c == "}" and stack[-1] == "{") or (c == "]" and stack[-1] == "["):
                        stack.pop()
                    elif c in "}]":
                        break
                j += 1
            if not stack:
                candidates.append(text[i:j])
                i = j
                continue
        i += 1
    return candidates


def extract_json_obj_robust(raw: str) -> dict[str, Any]:
    """Parse JSON object tolerating <think> blocks, fences, stray regex escapes, and inline backtick quotes.

    Raises ValueError('Truncated JSON ...') rather than plucking a nested child dict when root JSON is truncated.
    """
    if not raw or not raw.strip():
        raise ValueError("Empty model output")

    text = strip_thinking_tags(raw).strip()

    def _try_parse(candidate: str) -> dict[str, Any] | None:
        rep_esc = repair_invalid_json_escapes(candidate)
        rep_both = repair_unescaped_code_quotes(rep_esc)
        for attempt in (candidate, rep_esc, rep_both):
            try:
                obj = json.loads(attempt)
            except json.JSONDecodeError:
                continue
            if isinstance(obj, dict):
                return obj
        return None

    direct = _try_parse(text)
    if direct is not None:
        return direct

    fenced_inner: str | None = None
    if text.startswith("```"):
        first_nl = text.find("\n")
        last_fence = text.rfind("```")
        if first_nl != -1 and last_fence > first_nl:
            fenced_inner = text[first_nl + 1 : last_fence].strip()
            parsed = _try_parse(fenced_inner)
            if parsed is not None:
                return parsed
        elif first_nl != -1:
            fenced_inner = text[first_nl + 1 :].strip()

    probe = fenced_inner if fenced_inner is not None else text
    if is_truncated_root(probe):
        raise ValueError(f"Truncated JSON object (unbalanced delimiters): {probe[:140]!r}")

    for block in reversed(_CODE_FENCE_RE.findall(text)):
        parsed = _try_parse(block.strip())
        if parsed is not None:
            return parsed

    valid: list[tuple[int, int, dict[str, Any]]] = []
    for idx, cand in enumerate(_iter_balanced_objects(text)):
        parsed = _try_parse(cand)
        if parsed is not None:
            valid.append((len(cand), idx, parsed))
    if valid:
        valid.sort(key=lambda t: (t[0], t[1]), reverse=True)
        return valid[0][2]

    raise ValueError(f"Expected JSON object from output: {text[:140]!r}")


# ---------------------------------------------------------------------------
# Per-Family Calibration & Inter-Model Disagreement Analytics
# ---------------------------------------------------------------------------


def compute_family_disagreement(
    results: list[dict[str, Any]],
    *,
    aggregate_fn: Callable[..., dict[str, Any]],
    score_fn: Callable[..., dict[str, float]],
    post_signals: dict[str, Any],
    archetype_weights: dict[str, float] | None = None,
    algo_weights: dict[str, float] | None = None,
) -> dict[str, Any]:
    """Compute per-model-family score breakdowns, equal-family composite, and disagreement spread."""
    by_family: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for row in results:
        if row.get("ok") and row.get("reaction"):
            fam = str(row.get("model_family") or "default")
            by_family[fam].append(row)

    if not by_family:
        return {
            "distinct_families": 0,
            "family_means": {},
            "raw_score_spread": 0.0,
            "raw_score_stdev": 0.0,
            "metric_spreads": {},
            "max_disagreement_metric": None,
            "equal_family_raw_score": 0.0,
        }

    family_means: dict[str, dict[str, float]] = {}
    for fam, rows in sorted(by_family.items()):
        agg = aggregate_fn(rows, post_signals=post_signals, archetype_weights=archetype_weights)
        sc = score_fn(agg, algo_weights=algo_weights, include_struct=True)
        family_means[fam] = {
            "n_valid": float(agg["n_valid"]),
            "raw_score": round(float(sc["raw_score"]), 3),
            "distribution_index": round(float(sc["distribution_index"]), 2),
            "stop_rate": round(float(agg["stop_rate"]), 3),
            "p_bookmark": round(float(agg["p_bookmark"]), 3),
            "p_share_copy_link": round(float(agg["p_share_copy_link"]), 3),
            "p_quote_dunk": round(float(agg["p_quote_dunk"]), 3),
            "p_negative": round(float(agg["p_negative"]), 3),
        }

    raw_vals = [fm["raw_score"] for fm in family_means.values()]
    raw_spread = round(max(raw_vals) - min(raw_vals), 3) if len(raw_vals) >= 2 else 0.0
    raw_stdev = round(statistics.pstdev(raw_vals), 3) if len(raw_vals) >= 2 else 0.0

    prob_metrics = ("stop_rate", "p_bookmark", "p_share_copy_link", "p_quote_dunk", "p_negative")
    metric_spreads: dict[str, float] = {}
    for mk in prob_metrics:
        vals = [fm[mk] for fm in family_means.values()]
        metric_spreads[mk] = round(max(vals) - min(vals), 3) if len(vals) >= 2 else 0.0

    max_metric = max(metric_spreads, key=lambda k: metric_spreads[k]) if (len(family_means) >= 2 and metric_spreads) else None

    return {
        "distinct_families": len(family_means),
        "family_means": family_means,
        "raw_score_spread": raw_spread,
        "raw_score_stdev": raw_stdev,
        "metric_spreads": metric_spreads,
        "max_disagreement_metric": max_metric,
        "equal_family_raw_score": round(sum(raw_vals) / len(raw_vals), 3),
    }


def normalize_arms_across_families(arms: list[dict[str, Any]]) -> dict[str, Any]:
    """Compute within-family z-score & Borda rank composites across A/B arms to neutralize leniency bias.

    Mutates each arm in-place to add `z_composite` and `borda_score` when >= 2 arms share model families.
    """
    if len(arms) < 2:
        return {"normalized": False, "families": []}

    fam_matrix: dict[str, dict[str, float]] = defaultdict(dict)
    for arm in arms:
        aid = str(arm["arm"])
        dis = arm.get("inter_model_disagreement") or {}
        for fam, fm in (dis.get("family_means") or {}).items():
            fam_matrix[fam][aid] = float(fm["raw_score"])

    if not fam_matrix:
        return {"normalized": False, "families": []}

    arm_ids = [str(a["arm"]) for a in arms]
    per_fam_z: dict[str, dict[str, float]] = {}
    per_fam_borda: dict[str, dict[str, float]] = {}

    for fam, scores in fam_matrix.items():
        vals = [scores[aid] for aid in arm_ids if aid in scores]
        if len(vals) < 2:
            continue
        mean_v = sum(vals) / len(vals)
        sd_v = statistics.pstdev(vals)
        per_fam_z[fam] = {
            aid: ((scores[aid] - mean_v) / sd_v) if sd_v > 1e-9 else 0.0
            for aid in arm_ids
            if aid in scores
        }
        present = sorted(((aid, scores[aid]) for aid in arm_ids if aid in scores), key=lambda t: t[1])
        m = len(present)
        b_map: dict[str, float] = {}
        i = 0
        while i < m:
            j = i
            while j + 1 < m and abs(present[j + 1][1] - present[i][1]) < 1e-9:
                j += 1
            avg_rank = (i + j) / 2.0
            norm_b = (10.0 * avg_rank / (m - 1)) if m > 1 else 5.0
            for k in range(i, j + 1):
                b_map[present[k][0]] = norm_b
            i = j + 1
        per_fam_borda[fam] = b_map

    for arm in arms:
        aid = str(arm["arm"])
        zs = [zm[aid] for zm in per_fam_z.values() if aid in zm]
        bs = [bm[aid] for bm in per_fam_borda.values() if aid in bm]
        arm["z_composite"] = round(sum(zs) / len(zs), 4) if zs else 0.0
        arm["borda_score"] = round(sum(bs) / len(bs), 3) if bs else 0.0

    return {"normalized": len(per_fam_z) >= 2, "families": sorted(per_fam_z.keys())}
