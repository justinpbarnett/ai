"""Async HTTP transport (aiohttp + stdlib urllib fallback), AIMD concurrency, SpendGuard, and provider adapters."""

from __future__ import annotations

import asyncio
import json
import math
import random
import re
import time
import urllib.error
import urllib.request
from dataclasses import dataclass
from typing import Any

from .models import PROVIDER_ENV_KEYS, ModelSpec, estimate_call_cost, estimate_tokens, get_api_key

try:
    import aiohttp  # type: ignore[import-not-found]
except ImportError:  # pragma: no cover
    aiohttp = None  # type: ignore[assignment]

_TRANSIENT_HTTP_EXCS: tuple[type[BaseException], ...] = (
    (OSError, TimeoutError, json.JSONDecodeError, ValueError, aiohttp.ClientError)
    if aiohttp is not None
    else (OSError, TimeoutError, json.JSONDecodeError, ValueError)
)


class AIMDLimiter:
    """Inspect-style AIMD adaptive concurrency limiter.

    Starts conservative, ramps up while 429/402-in-flight throttles are zero, cuts x0.75 on
    rate-limit throttle with a cooldown, and ignores transient 5xx.
    """

    def __init__(
        self,
        initial: int = 16,
        min_conc: int = 2,
        max_conc: int = 120,
        cooldown_s: float = 12.0,
    ) -> None:
        self.min_conc = max(1, min_conc)
        self.max_conc = max(self.min_conc, max_conc)
        self.limit = max(self.min_conc, min(initial, self.max_conc))
        self.cooldown_s = cooldown_s
        self.in_flight = 0
        self.peak_in_flight = 0
        self.throttle_events = 0
        self._success_streak = 0
        self._last_cut = 0.0
        self._cond = asyncio.Condition()

    async def acquire(self) -> None:
        async with self._cond:
            while self.in_flight >= self.limit:
                await self._cond.wait()
            self.in_flight += 1
            if self.in_flight > self.peak_in_flight:
                self.peak_in_flight = self.in_flight

    async def release(self, *, throttle: bool = False, ok: bool = True) -> None:
        async with self._cond:
            self.in_flight = max(0, self.in_flight - 1)
            now = time.monotonic()
            if throttle:
                self.throttle_events += 1
                self._success_streak = 0
                if now - self._last_cut >= self.cooldown_s:
                    self.limit = max(self.min_conc, int(self.limit * 0.75))
                    self._last_cut = now
            elif ok:
                self._success_streak += 1
                # Slow-start doubling below half ceiling, then additive +2 per window
                threshold = max(4, self.limit // 2)
                if self._success_streak >= threshold and self.limit < self.max_conc:
                    if self.limit < self.max_conc // 2:
                        self.limit = min(self.max_conc, max(self.limit + 2, int(self.limit * 1.5)))
                    else:
                        self.limit = min(self.max_conc, self.limit + 2)
                    self._success_streak = 0
            self._cond.notify_all()


class SpendGuard:
    """Atomic pre-dispatch USD budget circuit breaker across concurrent workers."""

    def __init__(self, budget_usd: float) -> None:
        self.budget_usd = max(0.0, float(budget_usd))
        self.spent_usd = 0.0
        self.reserved_usd = 0.0
        self.prompt_tokens = 0
        self.cached_tokens = 0
        self.completion_tokens = 0
        self.calls_ok = 0
        self.calls_failed = 0
        self.budget_blocked = 0
        self._lock = asyncio.Lock()

    async def try_reserve(self, est_cost: float) -> bool:
        est = max(0.0, float(est_cost))
        async with self._lock:
            if self.budget_usd > 0 and (self.spent_usd + self.reserved_usd + est) > self.budget_usd:
                self.budget_blocked += 1
                return False
            self.reserved_usd += est
            return True

    async def commit(
        self,
        est_cost: float,
        actual_cost: float,
        prompt_tokens: int = 0,
        completion_tokens: int = 0,
        cached_tokens: int = 0,
        *,
        ok: bool = True,
    ) -> None:
        async with self._lock:
            self.reserved_usd = max(0.0, self.reserved_usd - max(0.0, est_cost))
            self.spent_usd += max(0.0, actual_cost)
            self.prompt_tokens += max(0, prompt_tokens)
            self.completion_tokens += max(0, completion_tokens)
            self.cached_tokens += max(0, cached_tokens)
            if ok:
                self.calls_ok += 1
            else:
                self.calls_failed += 1

    async def release(self, est_cost: float, *, failed: bool = False) -> None:
        async with self._lock:
            self.reserved_usd = max(0.0, self.reserved_usd - max(0.0, est_cost))
            if failed:
                self.calls_failed += 1

    def remaining_usd(self) -> float:
        return max(0.0, self.budget_usd - (self.spent_usd + self.reserved_usd))


@dataclass
class CallResult:
    status: str  # ok | error | budget_exceeded
    raw_output: str = ""
    reasoning_content: str = ""
    prompt_tokens: int = 0
    cached_tokens: int = 0
    completion_tokens: int = 0
    cost_usd: float = 0.0
    latency_ms: float = 0.0
    http_status: int = 0
    finish_reason: str = ""
    retries: int = 0
    routed_provider: str = ""
    error: str = ""


_OPEN_WEIGHT_FAMILIES = frozenset({"deepseek", "qwen", "mistralai", "meta-llama", "z-ai", "minimax"})
_FP8_VERIFIED_FAMILIES = frozenset({"deepseek"})


def resolve_openrouter_provider(
    spec: ModelSpec,
    preset: str = "default",
    custom_provider: dict[str, Any] | None = None,
) -> dict[str, Any] | None:
    """Resolve OpenRouter `provider` routing prefs without applying unsupported quantization filters."""
    if custom_provider:
        return custom_provider
    if spec.provider != "openrouter" or preset == "default":
        return None
    if preset == "speed_fp8":
        if spec.family in _FP8_VERIFIED_FAMILIES:
            return {
                "quantizations": ["fp8"],
                "max_price": {"prompt": 0.14, "completion": 0.40},
                "allow_fallbacks": True,
            }
        if spec.family in _OPEN_WEIGHT_FAMILIES:
            return {"sort": "throughput", "allow_fallbacks": True}
    if preset == "cheap" and spec.family in _OPEN_WEIGHT_FAMILIES:
        return {"sort": "price", "allow_fallbacks": True}
    return None


async def _http_post_json(
    session: Any,
    url: str,
    payload: dict[str, Any],
    headers: dict[str, str],
    timeout_s: float = 60.0,
) -> tuple[int, str, dict[str, str]]:
    if session is not None and aiohttp is not None:
        timeout = aiohttp.ClientTimeout(total=timeout_s, connect=15)
        async with session.post(url, json=payload, headers=headers, timeout=timeout) as resp:
            raw = await resp.text()
            hdrs = {k.lower(): v for k, v in resp.headers.items()}
            return int(resp.status), raw, hdrs

    def _sync_req() -> tuple[int, str, dict[str, str]]:
        req = urllib.request.Request(
            url,
            data=json.dumps(payload).encode("utf-8"),
            headers=headers,
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=timeout_s) as r:  # noqa: S310
                return (
                    int(r.status),
                    r.read().decode("utf-8", errors="replace"),
                    {k.lower(): v for k, v in r.headers.items()},
                )
        except urllib.error.HTTPError as he:
            body = he.read().decode("utf-8", errors="replace")
            return int(he.code), body, {k.lower(): v for k, v in (he.headers or {}).items()}

    return await asyncio.to_thread(_sync_req)


_JSON_SCHEMA_MARKER = "=== REQUIRED JSON SCHEMA ==="
_INLINE_CHOICES_RE = re.compile(r"(?im)^(?:choices|options)\s*:\s*(.+)$")
_ITEM_OR_PERSONA_SPLIT_RE = re.compile(r"(?:\A|\n\n)(===\s*(?:ITEM|PERSONA)\s*\()")
_SYSTEM_ONE_MAX_CRITERIA = 255


def _strip_schema_boilerplate(system_prompt: str) -> str:
    if _JSON_SCHEMA_MARKER in system_prompt:
        return system_prompt.split(_JSON_SCHEMA_MARKER, 1)[0].strip()
    return system_prompt.strip()


def _primary_schema_type(prop_schema: dict[str, Any] | None) -> Any:
    if not isinstance(prop_schema, dict):
        return None
    raw_t = prop_schema.get("type")
    if isinstance(raw_t, list) and raw_t:
        return next((t for t in raw_t if t != "null"), raw_t[0])
    return raw_t


def _is_auto_confidence_prop(name: str, prop_schema: dict[str, Any] | None) -> bool:
    if name != "confidence" or not isinstance(prop_schema, dict):
        return False
    if _primary_schema_type(prop_schema) != "number":
        return False
    if any(k in prop_schema for k in ("enum", "x-anchors", "anchors", "criteria")):
        return False
    lo = prop_schema.get("minimum", 0.0)
    hi = prop_schema.get("maximum", 1.0)
    return isinstance(lo, (int, float)) and isinstance(hi, (int, float)) and lo <= 0.0 and hi >= 1.0


def _is_auto_probabilities_prop(name: str, prop_schema: dict[str, Any] | None) -> bool:
    if name != "probabilities" or not isinstance(prop_schema, dict):
        return False
    return _primary_schema_type(prop_schema) == "object" and not prop_schema.get("required")


def _split_user_prompt_sections(user_prompt: str) -> tuple[str, str]:
    match = _ITEM_OR_PERSONA_SPLIT_RE.search(user_prompt)
    if match:
        return user_prompt[: match.start()].strip(), user_prompt[match.start(1) :].strip()
    return user_prompt.strip(), ""


def _split_system_one_inputs(
    system_prompt: str,
    shared_context: str,
    user_prompt: str,
    *,
    explicit_state: Any = None,
    has_explicit_questions: bool = False,
) -> tuple[str, str, Any]:
    """Separate (instructions, prompt_part, state) cleanly for TypeSafe System One."""
    clean_sys = _strip_schema_boilerplate(system_prompt)
    prompt_part, item_block = _split_user_prompt_sections(user_prompt)
    shared_clean = shared_context.strip()

    state_parts: list[str] = []
    if has_explicit_questions:
        instructions = ""
        if clean_sys:
            state_parts.append(clean_sys)
    elif len(clean_sys) > 600 and prompt_part:
        state_parts.append(clean_sys)
        instructions = prompt_part
    else:
        instructions = "\n\n".join(p for p in (clean_sys, prompt_part) if p).strip()

    if shared_clean:
        state_parts.append(shared_clean)

    if explicit_state is not None and explicit_state != "":
        if isinstance(explicit_state, (dict, list)) and not state_parts and not item_block:
            return instructions, prompt_part, explicit_state
        state_parts.append(explicit_state if isinstance(explicit_state, str) else json.dumps(explicit_state))

    if item_block:
        state_parts.append(item_block)

    state = "\n\n".join(state_parts).strip()
    if not state:
        state = prompt_part or clean_sys
    return instructions, prompt_part, state


def _parse_explicit_questions(task_prompt: str) -> tuple[dict[str, dict[str, Any]], Any] | None:
    text = task_prompt.strip()
    if not text.startswith("{"):
        return None
    try:
        parsed = json.loads(text)
    except json.JSONDecodeError:
        return None
    if not isinstance(parsed, dict) or not isinstance(parsed.get("questions"), dict) or not parsed["questions"]:
        return None
    out: dict[str, dict[str, Any]] = {}
    for qid, q in parsed["questions"].items():
        if not isinstance(q, dict):
            continue
        q_norm = dict(q)
        if q_norm.get("type") in ("bool", "boolean"):
            q_norm["type"] = "noul"
        out[str(qid)] = q_norm
    if not out:
        return None
    return out, parsed.get("state")


def _try_parse_explicit_questions(task_prompt: str) -> dict[str, dict[str, Any]] | None:
    parsed = _parse_explicit_questions(task_prompt)
    return parsed[0] if parsed is not None else None


def _score_bounds_and_anchors(prop_schema: dict[str, Any]) -> tuple[list[str], float, float]:
    ptype = _primary_schema_type(prop_schema)
    has_min = "minimum" in prop_schema
    has_max = "maximum" in prop_schema
    if has_min and not isinstance(prop_schema["minimum"], (int, float)):
        raise ValueError("System One (jev) score 'minimum' must be numeric")
    if has_max and not isinstance(prop_schema["maximum"], (int, float)):
        raise ValueError("System One (jev) score 'maximum' must be numeric")

    explicit = prop_schema.get("x-anchors")
    if explicit is None:
        explicit = prop_schema.get("anchors")
    if explicit is None and isinstance(prop_schema.get("criteria"), list):
        explicit = prop_schema["criteria"]

    if explicit is not None:
        if not isinstance(explicit, list) or len(explicit) < 2 or len(explicit) > _SYSTEM_ONE_MAX_CRITERIA:
            raise ValueError(
                f"System One (jev) score anchors/criteria must be a list of 2..{_SYSTEM_ONE_MAX_CRITERIA} items"
            )
        anchors = [str(a) for a in explicit]
        if has_min and has_max:
            lo = float(prop_schema["minimum"])
            hi = float(prop_schema["maximum"])
        elif has_min:
            lo = float(prop_schema["minimum"])
            hi = lo + float(len(anchors) - 1)
        elif has_max:
            hi = float(prop_schema["maximum"])
            lo = min(0.0, hi - float(len(anchors) - 1))
        else:
            lo, hi = 0.0, float(len(anchors) - 1)
        if lo >= hi:
            raise ValueError(f"System One (jev) score requires minimum < maximum, got {lo} >= {hi}")
        return anchors, lo, hi

    if has_min or has_max:
        if has_min and has_max:
            lo = float(prop_schema["minimum"])
            hi = float(prop_schema["maximum"])
        elif has_min:
            lo = float(prop_schema["minimum"])
            hi = lo + 10.0
        else:
            hi = float(prop_schema["maximum"])
            lo = 0.0 if hi > 0.0 else (hi - 10.0)
        if lo >= hi:
            raise ValueError(f"System One (jev) score requires minimum < maximum, got {lo} >= {hi}")
        if ptype == "integer" and 1 <= (hi - lo) <= 10 and lo.is_integer() and hi.is_integer():
            anchors = [str(v) for v in range(int(lo), int(hi) + 1)]
        else:
            anchors = ["very low", "low", "medium", "high", "very high"]
        return anchors, lo, hi

    return ["very low", "low", "medium", "high", "very high"], 0.0, 10.0


def _schema_to_system_one_questions(
    json_schema: dict[str, Any],
    base_instructions: str,
) -> dict[str, dict[str, Any]]:
    """Translate a scalar-classification JSON Schema into System One questions."""
    if json_schema.get("type") not in (None, "object"):
        raise ValueError(f"System One (jev) requires an object schema, got type={json_schema.get('type')!r}")
    props = json_schema.get("properties")
    if not isinstance(props, dict) or not props:
        raise ValueError("System One (jev) requires non-empty schema 'properties' when --schema is supplied")

    required = set(json_schema.get("required") or [])
    questions: dict[str, dict[str, Any]] = {}
    unsupported: list[tuple[str, str]] = []

    for name, sub in props.items():
        if not isinstance(sub, dict):
            unsupported.append((str(name), type(sub).__name__))
            continue
        ptype = _primary_schema_type(sub)
        if len(props) > 1 and (_is_auto_confidence_prop(name, sub) or _is_auto_probabilities_prop(name, sub)):
            continue

        desc = str(sub.get("description") or "").strip()
        q_instr = (
            f"{base_instructions}\n\nField '{name}': {desc}".strip()
            if (base_instructions and desc)
            else (desc or base_instructions or f"Classify '{name}'.")
        )

        if ptype == "boolean":
            questions[name] = {"type": "noul", "instructions": q_instr}
        elif "enum" in sub and isinstance(sub["enum"], list) and len(sub["enum"]) >= 2:
            if len(sub["enum"]) > _SYSTEM_ONE_MAX_CRITERIA:
                raise ValueError(
                    f"System One (jev) choice field '{name}' exceeds {_SYSTEM_ONE_MAX_CRITERIA} enum values"
                )
            raw_crit = sub.get("x-criteria") or sub.get("criteria")
            if isinstance(raw_crit, dict):
                criteria = {str(v): str(raw_crit.get(str(v), v)) for v in sub["enum"] if str(v)}
            else:
                criteria = {str(v): str(v) for v in sub["enum"] if str(v)}
            if len(criteria) < 2:
                raise ValueError(f"System One (jev) choice field '{name}' requires at least 2 distinct non-empty enum values")
            questions[name] = {"type": "choice", "instructions": q_instr, "criteria": criteria}
        elif ptype in ("integer", "number"):
            anchors, _, _ = _score_bounds_and_anchors(sub)
            questions[name] = {"type": "score", "instructions": q_instr, "criteria": anchors}
        else:
            unsupported.append((name, str(ptype)))

    req_unsupported = [(n, t) for n, t in unsupported if n in required]
    if req_unsupported:
        bad_name, bad_type = req_unsupported[0]
        raise ValueError(
            f"System One (jev) only supports boolean, enum choice, and bounded numeric score fields — "
            f"cannot generate freeform/array field '{bad_name}' (type={bad_type!r})."
        )
    if not questions:
        if unsupported:
            bad_name, bad_type = unsupported[0]
            raise ValueError(
                f"System One (jev) only supports boolean, enum choice, and bounded numeric score fields — "
                f"cannot generate freeform/array field '{bad_name}' (type={bad_type!r})."
            )
        raise ValueError(
            "System One (jev) requires at least one boolean, enum choice, or bounded numeric score property in --schema"
        )
    return questions


def _plain_prompt_to_system_one_questions(instructions: str) -> dict[str, dict[str, Any]]:
    match = _INLINE_CHOICES_RE.search(instructions)
    if match:
        raw_opts = list(dict.fromkeys(opt.strip() for opt in re.split(r"[,|]+", match.group(1)) if opt.strip()))
        if 2 <= len(raw_opts) <= 12:
            return {
                "decision": {
                    "type": "choice",
                    "instructions": instructions,
                    "criteria": {opt: opt for opt in raw_opts},
                }
            }
    return {
        "decision": {
            "type": "noul",
            "instructions": instructions or "Does this item satisfy the prompt criteria?",
        }
    }


def _require_finite_float(raw_val: Any, label: str) -> float:
    if raw_val is None or isinstance(raw_val, bool):
        raise ValueError(f"System One answer missing numeric '{label}'")
    try:
        val = float(raw_val)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"System One answer has invalid numeric '{label}': {raw_val!r}") from exc
    if not math.isfinite(val):
        raise ValueError(f"System One answer has non-finite '{label}': {raw_val!r}")
    return val


def _infer_system_one_answer_type(ans: dict[str, Any]) -> str | None:
    atype = ans.get("type")
    if isinstance(atype, str) and atype:
        return atype
    if "noul" in ans:
        return "noul"
    if "choice" in ans or "selected" in ans:
        return "choice"
    if "score" in ans:
        return "score"
    return None


def _extract_choice_value(ans: dict[str, Any]) -> str:
    val = ans.get("choice")
    if val is None:
        val = ans.get("selected")
    if val is None:
        raise ValueError("System One 'choice' answer missing 'choice'/'selected'")
    return str(val)


def _extract_system_one_confidence(ans: dict[str, Any]) -> float:
    atype = _infer_system_one_answer_type(ans)
    if atype == "noul":
        raw_conf = ans.get("confidence")
        if raw_conf is not None and not isinstance(raw_conf, bool):
            return round(_require_finite_float(raw_conf, "confidence"), 4)
        p = _require_finite_float(ans.get("noul") if ans.get("noul") is not None else 0.0, "noul")
        return round(abs(2.0 * p - 1.0), 4)
    raw_conf = ans.get("confidence")
    if raw_conf is None:
        return 0.0
    return round(_require_finite_float(raw_conf, "confidence"), 4)


def _extract_system_one_probabilities(ans: dict[str, Any]) -> dict[str, float]:
    atype = _infer_system_one_answer_type(ans)
    if atype == "noul":
        p = _require_finite_float(ans.get("noul") if ans.get("noul") is not None else 0.0, "noul")
        return {"yes": round(p, 4), "no": round(1.0 - p, 4)}
    probs = ans.get("probabilities")
    if isinstance(probs, dict):
        out: dict[str, float] = {}
        for k, v in probs.items():
            out[str(k)] = _require_finite_float(v, f"probabilities[{k!r}]")
        return out
    return {}


def _convert_system_one_answer(
    ans: dict[str, Any],
    prop_schema: dict[str, Any] | None = None,
) -> Any:
    atype = _infer_system_one_answer_type(ans)
    ptype = _primary_schema_type(prop_schema)

    if atype == "noul":
        p = _require_finite_float(ans.get("noul"), "noul")
        if prop_schema is not None and ptype not in (None, "boolean"):
            return "yes" if p >= 0.5 else "no"
        return p >= 0.5

    if atype == "choice":
        raw_choice = _extract_choice_value(ans)
        if prop_schema and isinstance(prop_schema.get("enum"), list):
            for item in prop_schema["enum"]:
                if str(item) == raw_choice:
                    return item
        if ptype == "integer":
            try:
                return int(raw_choice)
            except ValueError as exc:
                raise ValueError(f"System One choice {raw_choice!r} is not a valid integer") from exc
        if ptype == "number":
            return _require_finite_float(raw_choice, "choice")
        return raw_choice

    if atype == "score":
        raw_score = _require_finite_float(ans.get("score"), "score")
        if prop_schema:
            anchors, lo, hi = _score_bounds_and_anchors(prop_schema)
            span = max(1, len(anchors) - 1)
            scaled = lo + (max(0.0, min(float(span), raw_score)) / span) * (hi - lo)
            if ptype == "integer":
                return int(round(scaled))
            return round(scaled, 4)
        return raw_score

    raise ValueError(f"Unknown System One answer type: {atype!r}")


def build_provider_request(
    *,
    spec: ModelSpec,
    api_key: str,
    system_prompt: str,
    user_prompt: str,
    shared_context: str = "",
    max_tokens: int,
    temperature: float,
    session_key: str,
    expect_json: bool = False,
    reasoning_effort: str = "none",
    seed: int | None = None,
    openrouter_provider: dict[str, Any] | None = None,
    strip_fields: set[str] | None = None,
    json_schema: dict[str, Any] | None = None,
) -> tuple[str, dict[str, str], dict[str, Any]]:
    """Build (url, headers, payload) tailored to the target provider."""
    stripped = strip_fields or set()
    url = spec.endpoint_url()

    if spec.is_system_one:
        headers = {"Content-Type": "application/json", "X-Title": "fanout"}
        if api_key:
            headers["Authorization"] = f"Bearer {api_key}"
        prompt_head, _ = _split_user_prompt_sections(user_prompt)
        explicit = _parse_explicit_questions(prompt_head)
        instructions, _, state = _split_system_one_inputs(
            system_prompt,
            shared_context,
            user_prompt,
            explicit_state=explicit[1] if explicit is not None else None,
            has_explicit_questions=explicit is not None,
        )
        if explicit is not None:
            questions = explicit[0]
        elif json_schema is not None:
            questions = _schema_to_system_one_questions(json_schema, instructions)
        else:
            questions = _plain_prompt_to_system_one_questions(instructions)
        payload: dict[str, Any] = {
            "model": spec.model,
            "state": state,
            "questions": questions,
        }
        return url, headers, payload

    full_user = f"{shared_context}\n\n{user_prompt}".strip() if (shared_context and user_prompt) else (shared_context or user_prompt)

    if spec.provider == "anthropic":
        headers = {
            "x-api-key": api_key,
            "anthropic-version": "2023-06-01",
            "Content-Type": "application/json",
        }
        user_content: Any = full_user
        if shared_context and user_prompt and estimate_tokens(shared_context) >= 900:
            user_content = [
                {"type": "text", "text": shared_context, "cache_control": {"type": "ephemeral"}},
                {"type": "text", "text": user_prompt},
            ]
        payload = {
            "model": spec.model,
            "max_tokens": max_tokens,
            "temperature": temperature,
            "messages": [{"role": "user", "content": user_content}],
        }
        if system_prompt:
            payload["system"] = [
                {
                    "type": "text",
                    "text": system_prompt,
                    "cache_control": {"type": "ephemeral"},
                }
            ]
        return url, headers, payload

    # OpenAI-compatible path: deepseek, openrouter, gemini, openai, local
    headers = {"Content-Type": "application/json"}
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"
    if spec.provider == "openrouter":
        headers["X-Title"] = "fanout"

    use_or_cache_ctrl = (
        spec.provider == "openrouter"
        and spec.family in ("anthropic", "google")
        and "cache_control" not in stripped
        and (estimate_tokens(system_prompt) + estimate_tokens(shared_context)) >= 900
    )

    messages: list[dict[str, Any]] = []
    if system_prompt:
        if use_or_cache_ctrl and estimate_tokens(system_prompt) >= 900:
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

    if use_or_cache_ctrl and shared_context and user_prompt:
        messages.append(
            {
                "role": "user",
                "content": [
                    {"type": "text", "text": shared_context, "cache_control": {"type": "ephemeral"}},
                    {"type": "text", "text": user_prompt},
                ],
            }
        )
    else:
        messages.append({"role": "user", "content": full_user})

    payload = {
        "model": spec.model,
        "messages": messages,
        "max_tokens": max_tokens,
        "temperature": temperature,
    }
    if expect_json and "response_format" not in stripped:
        payload["response_format"] = {"type": "json_object"}
    if seed is not None and "seed" not in stripped:
        payload["seed"] = int(seed)

    eff_reasoning = (reasoning_effort or "none").strip().lower() or "none"

    if spec.provider == "openrouter":
        if session_key and "session_id" not in stripped:
            payload["session_id"] = session_key
        if session_key and "prompt_cache_key" not in stripped:
            payload["prompt_cache_key"] = session_key
        if eff_reasoning != "auto" and "reasoning" not in stripped:
            payload["reasoning"] = {"effort": eff_reasoning}
        if openrouter_provider and "provider" not in stripped:
            payload["provider"] = openrouter_provider
    elif spec.provider == "local":
        if eff_reasoning == "none":
            if "chat_template_kwargs" not in stripped:
                payload["chat_template_kwargs"] = {"enable_thinking": False}
        elif eff_reasoning != "auto" and "reasoning_effort" not in stripped:
            payload["reasoning_effort"] = eff_reasoning

    return url, headers, payload


def parse_provider_response(
    spec: ModelSpec,
    data: dict[str, Any],
    *,
    json_schema: dict[str, Any] | None = None,
) -> tuple[str, int, int, int, float, str, str]:
    """Extract (content, prompt_tokens, cached_tokens, completion_tokens, cost_usd, routed_provider, finish_reason)."""
    if spec.is_system_one:
        answers = data.get("answers")
        if not isinstance(answers, dict) or not answers:
            raise ValueError("System One response missing 'answers'")
        raw_usage = data.get("usage")
        usage = raw_usage if isinstance(raw_usage, dict) else {}
        try:
            prompt_tokens = int(usage.get("input_tokens") or usage.get("prompt_tokens") or 0)
            completion_tokens = int(usage.get("output_tokens") or usage.get("completion_tokens") or 0)
            reported_cost = usage.get("cost")
            cost = (
                float(reported_cost)
                if reported_cost is not None
                else estimate_call_cost(spec, prompt_tokens, completion_tokens, 0)
            )
        except (TypeError, ValueError) as exc:
            raise ValueError(f"System One response has invalid usage metrics: {usage!r}") from exc
        routed_provider = str(data.get("provider") or "TypeSafe")

        if json_schema is not None and isinstance(json_schema.get("properties"), dict):
            out_obj: dict[str, Any] = {}
            answered_items: list[tuple[str, dict[str, Any]]] = []
            for key, sub in json_schema["properties"].items():
                ans = answers.get(key)
                if isinstance(ans, dict):
                    answered_items.append((key, ans))
                    out_obj[key] = _convert_system_one_answer(ans, sub if isinstance(sub, dict) else None)
            if (
                "confidence" not in out_obj
                and answered_items
                and _is_auto_confidence_prop("confidence", json_schema["properties"].get("confidence"))
            ):
                out_obj["confidence"] = min(_extract_system_one_confidence(a) for _, a in answered_items)
            if (
                "probabilities" not in out_obj
                and answered_items
                and _is_auto_probabilities_prop("probabilities", json_schema["properties"].get("probabilities"))
            ):
                if len(answered_items) == 1:
                    out_obj["probabilities"] = _extract_system_one_probabilities(answered_items[0][1])
                else:
                    out_obj["probabilities"] = {k: _extract_system_one_probabilities(a) for k, a in answered_items}
            content = json.dumps(out_obj)
        elif len(answers) == 1 and isinstance(answers.get("decision"), dict):
            ans = answers["decision"]
            atype = _infer_system_one_answer_type(ans)
            if atype == "noul":
                p = _require_finite_float(ans.get("noul"), "noul")
                content = json.dumps(
                    {
                        "answer": p >= 0.5,
                        "verdict": "yes" if p >= 0.5 else "no",
                        "probability_yes": p,
                        "confidence": _extract_system_one_confidence(ans),
                    }
                )
            elif atype == "choice":
                choice = _extract_choice_value(ans)
                content = json.dumps(
                    {
                        "answer": choice,
                        "verdict": choice,
                        "confidence": _extract_system_one_confidence(ans),
                        "probabilities": _extract_system_one_probabilities(ans),
                    }
                )
            else:
                content = json.dumps(
                    {
                        "score": _convert_system_one_answer(ans),
                        "confidence": _extract_system_one_confidence(ans),
                        "probabilities": _extract_system_one_probabilities(ans),
                        "legend": ans.get("legend") or {},
                    }
                )
        else:
            out_obj = {k: _convert_system_one_answer(v) for k, v in answers.items() if isinstance(v, dict)}
            out_obj["answers"] = answers
            content = json.dumps(out_obj)

        return content, prompt_tokens, 0, completion_tokens, cost, routed_provider, "stop"

    if spec.provider == "anthropic":
        blocks = data.get("content") or []
        parts = [str(b.get("text") or "") for b in blocks if isinstance(b, dict) and b.get("type") == "text"]
        content = "\n".join(parts)
        usage = data.get("usage") or {}
        cache_read = int(usage.get("cache_read_input_tokens") or 0)
        cache_create = int(usage.get("cache_creation_input_tokens") or 0)
        base_in = int(usage.get("input_tokens") or 0)
        prompt_tokens = base_in + cache_read + cache_create
        completion_tokens = int(usage.get("output_tokens") or 0)
        cost = estimate_call_cost(spec, prompt_tokens, completion_tokens, cache_read)
        raw_stop = str(data.get("stop_reason") or "")
        finish_reason = "length" if raw_stop == "max_tokens" else raw_stop
        return content, prompt_tokens, cache_read, completion_tokens, cost, "anthropic", finish_reason

    choices = data.get("choices") or [{}]
    first = choices[0] or {}
    msg = first.get("message") or {}
    content = str(msg.get("content") or "")
    finish_reason = str(first.get("finish_reason") or "")
    usage = data.get("usage") or {}
    prompt_tokens = int(usage.get("prompt_tokens") or 0)
    completion_tokens = int(usage.get("completion_tokens") or 0)
    pt_det = usage.get("prompt_tokens_details") or {}
    cached_tokens = int(
        pt_det.get("cached_tokens")
        or usage.get("prompt_cache_hit_tokens")
        or 0
    )
    reported_cost = usage.get("cost")
    if reported_cost is not None:
        cost = float(reported_cost)
    else:
        cost = estimate_call_cost(spec, prompt_tokens, completion_tokens, cached_tokens)
    routed_provider = str(data.get("provider") or spec.provider)
    return content, prompt_tokens, cached_tokens, completion_tokens, cost, routed_provider, finish_reason


def _extract_reasoning_content(spec: ModelSpec, data: dict[str, Any]) -> str:
    if spec.is_system_one or spec.provider == "anthropic":
        return ""
    choices = data.get("choices") or [{}]
    first = choices[0] or {}
    msg = first.get("message") or {}
    return str(msg.get("reasoning_content") or msg.get("reasoning") or "")


def _detect_unsupported_fields(error_body: str) -> set[str]:
    low = error_body.lower()
    fields: set[str] = set()
    for field in (
        "reasoning",
        "reasoning_effort",
        "chat_template_kwargs",
        "response_format",
        "session_id",
        "prompt_cache_key",
        "seed",
        "provider",
        "cache_control",
    ):
        if field in low:
            fields.add(field)
    return fields


async def execute_llm_call(
    *,
    session: Any,
    limiter: AIMDLimiter,
    guard: SpendGuard,
    spec: ModelSpec,
    system_prompt: str,
    user_prompt: str,
    shared_context: str = "",
    max_tokens: int,
    temperature: float,
    session_key: str,
    expect_json: bool = False,
    reasoning_effort: str = "none",
    seed: int | None = None,
    timeout_s: float = 60.0,
    max_retries: int = 4,
    openrouter_provider: dict[str, Any] | None = None,
    openrouter_preset: str = "default",
    shard_strip_fields: set[str] | None = None,
    api_key_override: str | None = None,
    json_schema: dict[str, Any] | None = None,
) -> CallResult:
    """Execute one LLM request with atomic SpendGuard, AIMD backoff, 402/429 handling, and 400/404 field-strip fallback."""
    api_key = api_key_override if api_key_override is not None else get_api_key(spec.provider)
    if spec.provider != "local" and not api_key:
        env_hint = "/".join(PROVIDER_ENV_KEYS.get(spec.provider, ())) or "API key"
        return CallResult(
            status="error",
            error=f"Missing API key ({env_hint}) for provider '{spec.provider}' (model '{spec.model}')",
        )

    eff_or_provider = resolve_openrouter_provider(spec, preset=openrouter_preset, custom_provider=openrouter_provider)
    est_in = estimate_tokens(system_prompt) + estimate_tokens(shared_context) + estimate_tokens(user_prompt) + 32
    est_cost = estimate_call_cost(spec, est_in, 0 if spec.is_system_one else max_tokens, cached_tokens=0)
    strip_fields: set[str] = shard_strip_fields if shard_strip_fields is not None else set()
    eff_reasoning = (reasoning_effort or "none").strip().lower() or "none"
    last_error = ""
    last_http = 0
    t0 = time.monotonic()

    try:
        build_provider_request(
            spec=spec,
            api_key=api_key,
            system_prompt=system_prompt,
            user_prompt=user_prompt,
            shared_context=shared_context,
            max_tokens=max_tokens,
            temperature=temperature,
            session_key=session_key,
            expect_json=expect_json,
            reasoning_effort=eff_reasoning,
            seed=seed,
            openrouter_provider=eff_or_provider,
            strip_fields=strip_fields,
            json_schema=json_schema,
        )
    except ValueError as exc:
        async with guard._lock:
            guard.calls_failed += 1
        return CallResult(
            status="error",
            latency_ms=(time.monotonic() - t0) * 1000.0,
            error=str(exc)[:240],
        )

    for attempt in range(max_retries + 1):
        await limiter.acquire()
        if not await guard.try_reserve(est_cost):
            await limiter.release(throttle=False, ok=False)
            return CallResult(
                status="budget_exceeded",
                latency_ms=(time.monotonic() - t0) * 1000.0,
                retries=attempt,
                error=f"Budget cap ${guard.budget_usd:.4f} reached (spent=${guard.spent_usd:.4f}, reserved=${guard.reserved_usd:.4f})",
            )

        throttle = False
        ok_call = False
        reserved = True
        backoff = 0.0
        try:
            url, headers, payload = build_provider_request(
                spec=spec,
                api_key=api_key,
                system_prompt=system_prompt,
                user_prompt=user_prompt,
                shared_context=shared_context,
                max_tokens=max_tokens,
                temperature=temperature,
                session_key=session_key,
                expect_json=expect_json,
                reasoning_effort=eff_reasoning,
                seed=seed,
                openrouter_provider=eff_or_provider,
                strip_fields=strip_fields,
                json_schema=json_schema,
            )
            call_t0 = time.monotonic()
            status, raw, hdrs = await _http_post_json(session, url, payload, headers, timeout_s=timeout_s)
            call_ms = (time.monotonic() - call_t0) * 1000.0
            last_http = status

            if status == 200:
                data = json.loads(raw)
                if not isinstance(data, dict):
                    raise ValueError(f"Provider returned non-object JSON payload: {type(data).__name__}")
                # OpenRouter occasionally returns HTTP 200 with an embedded {"error": {...}}
                if "error" in data and not data.get("choices") and not data.get("content") and not data.get("answers"):
                    err_obj = data["error"]
                    err_msg = err_obj.get("message", str(err_obj)) if isinstance(err_obj, dict) else str(err_obj)
                    last_error = f"Provider 200-error: {err_msg[:240]}"
                    await guard.release(est_cost, failed=False)
                    reserved = False
                    backoff = min(6.0, 0.5 * (2**attempt) + random.uniform(0.05, 0.35))
                else:
                    content, pt, ct, out_t, cost, routed, finish_reason = parse_provider_response(
                        spec,
                        data,
                        json_schema=json_schema,
                    )
                    reasoning_txt = _extract_reasoning_content(spec, data)
                    await guard.commit(est_cost, cost, pt, out_t, ct, ok=True)
                    reserved = False
                    ok_call = True
                    return CallResult(
                        status="ok",
                        raw_output=content,
                        reasoning_content=reasoning_txt,
                        prompt_tokens=pt,
                        cached_tokens=ct,
                        completion_tokens=out_t,
                        cost_usd=cost,
                        latency_ms=call_ms,
                        http_status=200,
                        finish_reason=finish_reason,
                        retries=attempt,
                        routed_provider=routed,
                    )
            elif status in (429, 402, 500, 502, 503, 504):
                await guard.release(est_cost, failed=False)
                reserved = False
                last_error = f"HTTP {status}: {raw[:240]}"
                if status == 402 and "in_flight" not in raw.lower() and "retry-after" not in hdrs:
                    await guard.release(0.0, failed=True)
                    return CallResult(
                        status="error",
                        latency_ms=(time.monotonic() - t0) * 1000.0,
                        http_status=status,
                        retries=attempt,
                        error=f"Fatal HTTP 402 (credits/limit): {raw[:240]}",
                    )
                throttle = status in (429, 402)
                ra = hdrs.get("retry-after", "").strip()
                if ra.replace(".", "", 1).isdigit():
                    backoff = min(20.0, float(ra) + random.uniform(0.05, 0.3))
                else:
                    backoff = min(10.0, 0.5 * (2**attempt) + random.uniform(0.05, 0.4))
            elif status == 400:
                await guard.release(est_cost, failed=False)
                reserved = False
                last_error = f"HTTP 400: {raw[:240]}"
                raw_low = raw.lower()
                if (
                    spec.provider == "local"
                    and eff_reasoning == "medium"
                    and payload.get("reasoning_effort") == "medium"
                    and "supported levels" in raw_low
                    and "low" in raw_low
                    and attempt < max_retries
                ):
                    # Some local templates (e.g. Qwen4 llama.cpp) support low/high/xhigh but reject medium
                    eff_reasoning = "low"
                    backoff = 0.05
                else:
                    if spec.is_system_one:
                        newly_stripped: set[str] = set()
                    else:
                        sent_fields = set(payload.keys()) | {"cache_control"}
                        newly_stripped = (_detect_unsupported_fields(raw) & sent_fields) - strip_fields
                    if newly_stripped and attempt < max_retries:
                        strip_fields.update(newly_stripped)
                        backoff = 0.05
                    else:
                        await guard.release(0.0, failed=True)
                        return CallResult(
                            status="error",
                            latency_ms=(time.monotonic() - t0) * 1000.0,
                            http_status=status,
                            retries=attempt,
                            error=last_error,
                        )
            elif (
                status == 404
                and any(tok in raw.lower() for tok in ("no longer available", "not a valid model", "model not found"))
            ):
                # Retired or unknown model slug: fail fast immediately with actionable hint
                await guard.release(est_cost, failed=True)
                reserved = False
                return CallResult(
                    status="error",
                    latency_ms=(time.monotonic() - t0) * 1000.0,
                    http_status=status,
                    retries=attempt,
                    error=f"Model unavailable HTTP 404 ({spec.model}): {raw[:180]} (check `fanout.py --list-presets`)",
                )
            elif (
                status == 404
                and "provider" in payload
                and "provider" not in strip_fields
                and any(tok in raw.lower() for tok in ("no endpoints found", "quantization", "provider routing"))
                and attempt < max_retries
            ):
                # OpenRouter returned 404 because routing/quantization filter matched 0 endpoints; drop filter & retry
                await guard.release(est_cost, failed=False)
                reserved = False
                last_error = f"HTTP 404 (provider filter): {raw[:200]}"
                strip_fields.add("provider")
                backoff = 0.05
            elif status in (401, 403):
                await guard.release(est_cost, failed=True)
                reserved = False
                return CallResult(
                    status="error",
                    latency_ms=(time.monotonic() - t0) * 1000.0,
                    http_status=status,
                    retries=attempt,
                    error=f"Auth error HTTP {status}: {raw[:240]}",
                )
            else:
                await guard.release(est_cost, failed=True)
                reserved = False
                return CallResult(
                    status="error",
                    latency_ms=(time.monotonic() - t0) * 1000.0,
                    http_status=status,
                    retries=attempt,
                    error=f"HTTP {status}: {raw[:240]}",
                )
        except _TRANSIENT_HTTP_EXCS as exc:
            if reserved:
                await guard.release(est_cost, failed=False)
                reserved = False
            last_error = f"{type(exc).__name__}: {str(exc)[:220]}"
            backoff = min(6.0, 0.4 * (2**attempt) + random.uniform(0.05, 0.3))
        except BaseException:
            if reserved:
                await guard.release(est_cost, failed=False)
                reserved = False
            raise
        finally:
            await limiter.release(throttle=throttle, ok=ok_call)

        if attempt < max_retries:
            await asyncio.sleep(backoff)

    async with guard._lock:
        guard.calls_failed += 1
    return CallResult(
        status="error",
        latency_ms=(time.monotonic() - t0) * 1000.0,
        http_status=last_http,
        retries=max_retries,
        error=last_error or "Exhausted retries",
    )
