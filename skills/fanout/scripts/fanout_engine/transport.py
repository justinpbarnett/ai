"""Async HTTP transport (aiohttp + stdlib urllib fallback), AIMD concurrency, SpendGuard, and provider adapters."""

from __future__ import annotations

import asyncio
import json
import random
import time
import urllib.error
import urllib.request
from dataclasses import dataclass
from typing import Any

from .models import ModelSpec, estimate_call_cost, estimate_tokens, get_api_key

try:
    import aiohttp  # type: ignore[import-not-found]
except ImportError:  # pragma: no cover
    aiohttp = None  # type: ignore[assignment]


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
) -> tuple[str, dict[str, str], dict[str, Any]]:
    """Build (url, headers, payload) tailored to the target provider."""
    stripped = strip_fields or set()
    url = spec.endpoint_url()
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
        payload: dict[str, Any] = {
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

    if spec.provider == "openrouter":
        if session_key and "session_id" not in stripped:
            payload["session_id"] = session_key
        if session_key and "prompt_cache_key" not in stripped:
            payload["prompt_cache_key"] = session_key
        if reasoning_effort != "auto" and "reasoning" not in stripped:
            payload["reasoning"] = {"effort": reasoning_effort}
        if openrouter_provider and "provider" not in stripped:
            payload["provider"] = openrouter_provider

    return url, headers, payload


def parse_provider_response(spec: ModelSpec, data: dict[str, Any]) -> tuple[str, int, int, int, float, str, str]:
    """Extract (content, prompt_tokens, cached_tokens, completion_tokens, cost_usd, routed_provider, finish_reason)."""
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


def _detect_unsupported_fields(error_body: str) -> set[str]:
    low = error_body.lower()
    fields: set[str] = set()
    for field in ("reasoning", "response_format", "session_id", "prompt_cache_key", "seed", "provider", "cache_control"):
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
) -> CallResult:
    """Execute one LLM request with atomic SpendGuard, AIMD backoff, 402/429 handling, and 400/404 field-strip fallback."""
    api_key = api_key_override if api_key_override is not None else get_api_key(spec.provider)
    if spec.provider != "local" and not api_key:
        return CallResult(
            status="error",
            error=f"Missing API key for provider '{spec.provider}' (model '{spec.model}')",
        )

    eff_or_provider = resolve_openrouter_provider(spec, preset=openrouter_preset, custom_provider=openrouter_provider)
    est_in = estimate_tokens(system_prompt) + estimate_tokens(shared_context) + estimate_tokens(user_prompt) + 32
    est_cost = estimate_call_cost(spec, est_in, max_tokens, cached_tokens=0)
    strip_fields: set[str] = shard_strip_fields if shard_strip_fields is not None else set()
    last_error = ""
    last_http = 0
    t0 = time.monotonic()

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
                reasoning_effort=reasoning_effort,
                seed=seed,
                openrouter_provider=eff_or_provider,
                strip_fields=strip_fields,
            )
            call_t0 = time.monotonic()
            status, raw, hdrs = await _http_post_json(session, url, payload, headers, timeout_s=timeout_s)
            call_ms = (time.monotonic() - call_t0) * 1000.0
            last_http = status

            if status == 200:
                data = json.loads(raw)
                # OpenRouter occasionally returns HTTP 200 with an embedded {"error": {...}}
                if "error" in data and not data.get("choices") and not data.get("content"):
                    err_obj = data["error"]
                    err_msg = err_obj.get("message", str(err_obj)) if isinstance(err_obj, dict) else str(err_obj)
                    last_error = f"Provider 200-error: {err_msg[:240]}"
                    await guard.release(est_cost, failed=False)
                    backoff = min(6.0, 0.5 * (2**attempt) + random.uniform(0.05, 0.35))
                else:
                    content, pt, ct, out_t, cost, routed, finish_reason = parse_provider_response(spec, data)
                    await guard.commit(est_cost, cost, pt, out_t, ct, ok=True)
                    ok_call = True
                    return CallResult(
                        status="ok",
                        raw_output=content,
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
                last_error = f"HTTP 400: {raw[:240]}"
                newly_stripped = _detect_unsupported_fields(raw) - strip_fields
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
                last_error = f"HTTP 404 (provider filter): {raw[:200]}"
                strip_fields.add("provider")
                backoff = 0.05
            elif status in (401, 403):
                await guard.release(est_cost, failed=True)
                return CallResult(
                    status="error",
                    latency_ms=(time.monotonic() - t0) * 1000.0,
                    http_status=status,
                    retries=attempt,
                    error=f"Auth error HTTP {status}: {raw[:240]}",
                )
            else:
                await guard.release(est_cost, failed=True)
                return CallResult(
                    status="error",
                    latency_ms=(time.monotonic() - t0) * 1000.0,
                    http_status=status,
                    retries=attempt,
                    error=f"HTTP {status}: {raw[:240]}",
                )
        except (OSError, TimeoutError, json.JSONDecodeError, ValueError) as exc:
            await guard.release(est_cost, failed=False)
            last_error = f"{type(exc).__name__}: {str(exc)[:220]}"
            backoff = min(6.0, 0.4 * (2**attempt) + random.uniform(0.05, 0.3))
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
