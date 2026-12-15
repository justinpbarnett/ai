"""Model specification, provider resolution, environment loading, and cost estimation."""

from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

_NUMERIC_WEIGHT_RE = re.compile(r"^\d+(?:\.\d+)?$")

KNOWN_PROVIDERS = frozenset({"deepseek", "openrouter", "gemini", "openai", "anthropic", "local", "jev"})

PROVIDER_ENV_KEYS: dict[str, tuple[str, ...]] = {
    "deepseek": ("DEEPSEEK_API_KEY",),
    "openrouter": ("OPENROUTER_API_KEY",),
    "gemini": ("GEMINI_API_KEY", "GOOGLE_API_KEY"),
    "openai": ("OPENAI_API_KEY",),
    "anthropic": ("ANTHROPIC_API_KEY",),
    "local": (),
    "jev": ("OPENROUTER_API_KEY",),
}

PROVIDER_URLS: dict[str, str] = {
    "deepseek": "https://api.deepseek.com/v1/chat/completions",
    "openrouter": "https://openrouter.ai/api/v1/chat/completions",
    "gemini": "https://generativelanguage.googleapis.com/v1beta/openai/chat/completions",
    "openai": "https://api.openai.com/v1/chat/completions",
    "anthropic": "https://api.anthropic.com/v1/messages",
    "local": "http://localhost:11434/v1/chat/completions",
    "jev": "https://openrouter.ai/api/v1/systemone",
}

DEFAULT_JEV_MODEL = "typesafe/jev-1.14"

SYSTEM_ONE_MODELS = frozenset({
    "typesafe/jev-1.14",
    "typesafe/jev-1.13",
    "~typesafe/jev-latest",
    "~liquid/d1-latest",
    "~liquid/d1-ultra-latest",
    "~perplexity/pplx-decider-flash-latest",
    "~perplexity/pplx-decider-flash-latest:free",
    "~perplexity/pplx-decider-latest",
    "~perplexity/pplx-decider-latest:free",
    "antdigital/lingdt-decision-fast-1.0:free",
    "baseten/bison-1",
    "baseten/elephant-1",
    "baseten/groundhog-1",
    "upstage/solar-decide",
    "upstage/solar-decide-flash",
})

_JEV_PREFIX_ALIASES: dict[str, str] = {
    "jev": DEFAULT_JEV_MODEL,
    "jev-1.14": "typesafe/jev-1.14",
    "jev-1.13": "typesafe/jev-1.13",
    "jev-latest": "~typesafe/jev-latest",
    "latest": "~typesafe/jev-latest",
}

_BARE_JEV_ALIASES: dict[str, str] = {
    k: v for k, v in _JEV_PREFIX_ALIASES.items() if k != "latest"
}

# Approximate USD per 1M tokens: (input_per_m, output_per_m, cache_read_per_m).
# Used for --dry-run cost estimates and fallback when a provider omits usage.cost.
PRICING_PER_M: dict[str, tuple[float, float, float]] = {
    # DeepSeek direct & OpenRouter
    "deepseek-chat": (0.27, 1.10, 0.07),
    "deepseek-reasoner": (0.55, 2.19, 0.14),
    "deepseek/deepseek-v4.1-flash-1017": (0.020, 0.200, 0.001),
    "deepseek/deepseek-v4.1-flash-1214": (0.150, 0.600, 0.003),
    "deepseek/deepseek-v4.1-flash-1214:batch": (0.050, 0.200, 0.002),
    "deepseek/deepseek-v4.1-flash": (0.050, 0.480, 0.018),
    "deepseek/deepseek-v4-flash": (0.090, 0.180, 0.018),
    "deepseek/deepseek-v4-flash-0731": (0.0458, 0.270, 0.035),
    "deepseek/deepseek-chat": (0.320, 0.890, 0.080),
    "deepseek/deepseek-chat-v3.1": (0.250, 0.950, 0.130),
    # Qwen
    "qwen/qwen3.7-flash": (0.030, 0.130, 0.006),
    "qwen/qwen4-35b-a3b": (0.060, 0.360, 0.003),
    "qwen/qwen3.5-flash-02-23": (0.065, 0.260, 0.013),
    "qwen/qwen3-32b": (0.080, 0.280, 0.016),
    "qwen/qwen3-coder-30b-a3b-instruct": (0.070, 0.280, 0.014),
    "qwen/qwen3-235b-a22b": (0.200, 0.600, 0.040),
    # Google / Gemini / Gemma
    "google/gemini-2.5-flash-lite": (0.100, 0.400, 0.010),
    "gemini-2.5-flash-lite": (0.100, 0.400, 0.010),
    "google/gemini-3.1-flash-lite": (0.250, 1.500, 0.025),
    "google/gemma-4-26b-a4b-it": (0.0765, 0.2295, 0.015),
    "google/gemma-3-27b-it": (0.080, 0.160, 0.016),
    # Mistral
    "mistralai/mistral-small-3.2-24b-instruct": (0.075, 0.200, 0.075),
    "mistralai/mistral-small-2603": (0.150, 0.600, 0.015),
    "mistralai/mistral-nemo": (0.029, 0.030, 0.029),
    # Meta Llama
    "meta-llama/llama-4-scout": (0.100, 0.300, 0.100),
    "meta-llama/llama-4-maverick": (0.350, 1.000, 0.170),
    # Anthropic
    "anthropic/claude-haiku-5.5": (0.100, 0.500, 0.010),
    "anthropic/claude-haiku-4.5": (1.000, 5.000, 0.100),
    "claude-haiku-4-5": (1.000, 5.000, 0.100),
    # OpenAI
    "openai/gpt-5-nano": (0.050, 0.400, 0.005),
    "openai/gpt-4.1-mini": (0.400, 1.600, 0.100),
    "gpt-4.1-mini": (0.400, 1.600, 0.100),
    # GLM / MiniMax
    "z-ai/glm-5.3-flash": (0.105, 0.340, 0.020),
    "minimax/minimax-m3.1-flash": (0.075, 0.300, 0.015),
    # TypeSafe System One / OpenRouter decision classifiers (input_per_m, output_per_m=0, no cache discount)
    "typesafe/jev-1.14": (0.042, 0.0, 0.042),
    "typesafe/jev-1.13": (0.042, 0.0, 0.042),
    "~typesafe/jev-latest": (0.042, 0.0, 0.042),
    "~liquid/d1-latest": (0.020, 0.0, 0.020),
    "~liquid/d1-ultra-latest": (0.042, 0.0, 0.042),
    "~perplexity/pplx-decider-flash-latest": (0.010, 0.0, 0.010),
    "~perplexity/pplx-decider-latest": (0.020, 0.0, 0.020),
    "upstage/solar-decide": (0.050, 0.0, 0.050),
    "upstage/solar-decide-flash": (0.050, 0.0, 0.050),
}

DEFAULT_FALLBACK_PRICING = (0.15, 0.60, 0.03)
DEFAULT_DIRECT_DEEPSEEK_MODEL = "deepseek-chat"
DEFAULT_OPENROUTER_DEEPSEEK_MODEL = "deepseek/deepseek-v4.1-flash-1214"

BUILTIN_PANEL_PRESETS: dict[str, dict[str, str]] = {
    "deepseek": {
        "models": "deepseek:deepseek-chat",
        "judge": "google/gemini-2.5-flash-lite",
        "description": "Single-family DeepSeek default (direct API or auto-fallback to OpenRouter Flash).",
    },
    "jev": {
        "models": f"jev:{DEFAULT_JEV_MODEL}",
        "judge": "google/gemini-2.5-flash-lite",
        "description": "TypeSafe Jev 1.14 System One classifier via OpenRouter ($0.042/M input, $0 output) for bulk yes/no, choice, and score classification.",
    },
    "diverse-3": {
        "models": "deepseek/deepseek-v4.1-flash-1214,qwen/qwen3.7-flash,google/gemini-2.5-flash-lite",
        "judge": "anthropic/claude-haiku-5.5",
        "description": "3-family cheap OpenRouter panel (DeepSeek + Qwen + Gemini Flash-Lite) with Claude Haiku cross-family judge.",
    },
    "diverse-4": {
        "models": "deepseek/deepseek-v4.1-flash-1214,qwen/qwen3.7-flash,google/gemini-2.5-flash-lite,mistralai/mistral-small-3.2-24b-instruct",
        "judge": "anthropic/claude-haiku-5.5",
        "description": "4-family cheap OpenRouter panel (+ Mistral Small 3.2) for broad disagreement/outlier coverage.",
    },
    "cheap-fast": {
        "models": "deepseek/deepseek-v4.1-flash-1214:50,qwen/qwen3.7-flash:50",
        "judge": "google/gemini-2.5-flash-lite",
        "description": "Ultra-cheap, high-throughput 2-family panel ($0.03-$0.15/M input).",
    },
    "local-hybrid": {
        "models": "local:qwen3-8b",
        "judge": "google/gemini-2.5-flash-lite",
        "description": "Zero-marginal-cost local bulk workers paired with a cheap cloud cross-family judge.",
    },
}

# Candidate cheap cross-family auditors/disprovers ordered by reliability and cost
_CROSS_FAMILY_CANDIDATES: tuple[tuple[str, str], ...] = (
    ("anthropic", "anthropic/claude-haiku-5.5"),
    ("google", "google/gemini-2.5-flash-lite"),
    ("deepseek", "deepseek/deepseek-v4.1-flash-1214"),
    ("qwen", "qwen/qwen3.7-flash"),
    ("mistralai", "mistralai/mistral-small-3.2-24b-instruct"),
)


def _resolve_system_one_url(raw_url: str) -> str:
    url = raw_url.rstrip("/")
    if url.endswith(("/systemone", "/decisions")):
        return url
    if url.endswith("/api"):
        return f"{url}/v1/systemone"
    return f"{url}/systemone"


@dataclass(frozen=True)
class ModelSpec:
    """Normalized provider + model + panel weight specification."""

    provider: str
    model: str
    weight: float = 1.0
    base_url: str | None = None
    fallback_note: str | None = None

    @property
    def canonical(self) -> str:
        return f"{self.provider}:{self.model}"

    @property
    def is_system_one(self) -> bool:
        base_model = self.model.split(":", 1)[0]
        clean_base = base_model.lstrip("~")
        if clean_base == "typesafe/jev-router":
            return False
        if self.provider == "jev":
            return True
        return (
            self.model in SYSTEM_ONE_MODELS
            or base_model in SYSTEM_ONE_MODELS
            or clean_base.startswith("typesafe/jev-")
        )

    @property
    def family(self) -> str:
        if self.provider == "local":
            return "local"
        if "/" in self.model:
            return self.model.split("/", 1)[0].lstrip("~").lower()
        low = self.model.lower()
        if self.provider == "jev" or low.startswith("jev"):
            return "typesafe"
        for fam in ("deepseek", "gemini", "gemma", "qwen", "mistral", "llama", "claude", "gpt", "glm", "minimax"):
            if fam in low:
                return "google" if fam in ("gemini", "gemma") else ("anthropic" if fam == "claude" else ("openai" if fam == "gpt" else fam))
        return self.provider.lower()

    def endpoint_url(self) -> str:
        if self.base_url:
            url = self.base_url.rstrip("/")
            if self.is_system_one:
                return _resolve_system_one_url(url)
            if url.endswith("/chat/completions") or url.endswith("/messages"):
                return url
            return f"{url}/chat/completions"
        if self.provider == "local":
            env_url = os.environ.get("FANOUT_LOCAL_URL", "").strip()
            if env_url:
                url = env_url.rstrip("/")
                return url if url.endswith("/chat/completions") else f"{url}/chat/completions"
        if self.is_system_one:
            env_url = os.environ.get("JEV_BASE_URL", "").strip()
            if env_url:
                return _resolve_system_one_url(env_url)
            return PROVIDER_URLS["jev"]
        if self.provider == "jev":
            return PROVIDER_URLS["openrouter"]
        return PROVIDER_URLS[self.provider]


def load_dotenv_candidates(extra_paths: list[Path] | None = None) -> None:
    """Populate missing env vars from ./.env and ~/.env without overwriting process env."""
    candidates: list[Path] = [Path.cwd() / ".env", Path.home() / ".env"]
    if extra_paths:
        candidates = [*extra_paths, *candidates]
    seen: set[Path] = set()
    for path in candidates:
        try:
            resolved = path.resolve()
        except OSError:
            continue
        if resolved in seen or not resolved.is_file():
            continue
        seen.add(resolved)
        try:
            for raw_line in resolved.read_text(encoding="utf-8").splitlines():
                line = raw_line.strip()
                if not line or line.startswith("#"):
                    continue
                if line.startswith("export "):
                    line = line[7:].strip()
                if "=" not in line:
                    continue
                key, val = line.split("=", 1)
                key = key.strip()
                val = val.strip().strip('"').strip("'")
                if key and val and key not in os.environ:
                    os.environ[key] = val
        except OSError:
            continue


def get_api_key(provider: str, env: dict[str, str] | None = None) -> str:
    """Return the API key for a provider, or empty string if absent/not required."""
    if provider == "local":
        return (env or os.environ).get("FANOUT_LOCAL_API_KEY", "")
    source = env if env is not None else os.environ
    for key_name in PROVIDER_ENV_KEYS.get(provider, ()):
        val = source.get(key_name, "").strip()
        if val:
            return val
    return ""


def get_pricing(spec: ModelSpec) -> tuple[float, float, float]:
    """Return (input_per_m, output_per_m, cache_read_per_m) USD rates."""
    if spec.provider == "local" or spec.model.endswith(":free"):
        return (0.0, 0.0, 0.0)
    if spec.model in PRICING_PER_M:
        return PRICING_PER_M[spec.model]
    # Strip OpenRouter variant tags like :tee, :batch, :free
    base_model = spec.model.split(":", 1)[0]
    if base_model in PRICING_PER_M:
        return PRICING_PER_M[base_model]
    if "/" in base_model:
        tail = base_model.split("/", 1)[1]
        if tail in PRICING_PER_M:
            return PRICING_PER_M[tail]
    if spec.is_system_one:
        if spec.family == "typesafe":
            return (0.042, 0.0, 0.042)
        return (DEFAULT_FALLBACK_PRICING[0], 0.0, DEFAULT_FALLBACK_PRICING[0])
    return DEFAULT_FALLBACK_PRICING


def estimate_call_cost(
    spec: ModelSpec,
    prompt_tokens: int,
    completion_tokens: int,
    cached_tokens: int = 0,
) -> float:
    """Estimate call cost in USD from token counts and known pricing."""
    in_rate, out_rate, cache_rate = get_pricing(spec)
    prompt = max(0, prompt_tokens)
    cached = max(0, min(cached_tokens, prompt))
    uncached = max(0, prompt - cached)
    completion = max(0, completion_tokens)
    return (uncached * in_rate + cached * cache_rate + completion * out_rate) / 1_000_000.0


def _split_trailing_weight(raw: str) -> tuple[str, float]:
    """Extract optional trailing :weight while preserving OpenRouter tags like :free/:tee."""
    if ":" not in raw:
        return raw, 1.0
    head, tail = raw.rsplit(":", 1)
    if _NUMERIC_WEIGHT_RE.match(tail.strip()):
        weight = float(tail.strip())
        if weight <= 0:
            raise ValueError(f"Model weight must be > 0 in '{raw}'")
        return head.strip(), weight
    return raw.strip(), 1.0


def resolve_default_model(env: dict[str, str] | None = None) -> ModelSpec:
    """Default to direct DeepSeek when DEEPSEEK_API_KEY is present, else OpenRouter DeepSeek."""
    if get_api_key("deepseek", env):
        return ModelSpec(provider="deepseek", model=DEFAULT_DIRECT_DEEPSEEK_MODEL, weight=1.0)
    if get_api_key("openrouter", env):
        return ModelSpec(
            provider="openrouter",
            model=DEFAULT_OPENROUTER_DEEPSEEK_MODEL,
            weight=1.0,
            fallback_note="DEEPSEEK_API_KEY not set; auto-selected OpenRouter DeepSeek.",
        )
    if get_api_key("gemini", env):
        return ModelSpec(
            provider="gemini",
            model="gemini-2.5-flash-lite",
            weight=1.0,
            fallback_note="DEEPSEEK_API_KEY/OPENROUTER_API_KEY not set; auto-selected Gemini.",
        )
    if get_api_key("openai", env):
        return ModelSpec(
            provider="openai",
            model="gpt-4.1-mini",
            weight=1.0,
            fallback_note="DEEPSEEK_API_KEY/OPENROUTER_API_KEY not set; auto-selected OpenAI.",
        )
    # Return default DeepSeek spec so --dry-run works without any keys set.
    return ModelSpec(provider="deepseek", model=DEFAULT_DIRECT_DEEPSEEK_MODEL, weight=1.0)


def parse_model_spec(raw: str, env: dict[str, str] | None = None, *, allow_fallback: bool = True) -> ModelSpec:
    """Parse a single model spec string into a normalized ModelSpec.

    Supported forms:
      - deepseek:deepseek-chat[:weight]
      - deepseek/deepseek-chat[:weight]
      - openrouter:google/gemini-2.5-flash-lite[:weight]
      - openrouter/google/gemini-2.5-flash-lite[:weight]
      - google/gemini-2.5-flash-lite[:weight]       (inferred openrouter)
      - gemini:gemini-2.5-flash-lite[:weight]
      - openai:gpt-4.1-mini[:weight]
      - anthropic:claude-haiku-4-5[:weight]
      - jev[:weight] or jev:typesafe/jev-1.14[:weight]
      - local:qwen3-8b[:weight] or local:http://localhost:8080/v1|my-model[:weight]
    """
    token = raw.strip()
    if not token:
        raise ValueError("Empty model spec")
    body, weight = _split_trailing_weight(token)
    source_env = env if env is not None else os.environ

    provider: str | None = None
    model: str = body
    base_url: str | None = None

    # Handle explicit "provider:rest"
    if ":" in body:
        prefix, rest = body.split(":", 1)
        if prefix.lower() in KNOWN_PROVIDERS:
            provider = prefix.lower()
            model = rest.strip()
            if provider in ("local", "jev") and "|" in model:
                base_url, model = [p.strip() for p in model.split("|", 1)]
                if not base_url:
                    raise ValueError(f"Missing base URL before '|' in '{raw}'")
            if provider == "jev":
                model = _JEV_PREFIX_ALIASES.get(model.lower(), model)

    # Handle explicit "provider/rest"
    if provider is None and "/" in body:
        first, rest = body.split("/", 1)
        low_first = first.lower()
        if low_first == "openrouter":
            provider = "openrouter"
            model = rest.strip()
        elif low_first == "deepseek":
            if rest in ("deepseek-chat", "deepseek-reasoner") and get_api_key("deepseek", env):
                provider = "deepseek"
                model = rest
            elif get_api_key("openrouter", env):
                provider = "openrouter"
                model = body
            else:
                provider = "deepseek"
                model = rest
        elif low_first in ("gemini", "openai", "anthropic", "local", "jev"):
            provider = low_first
            model = rest.strip()
            if provider == "jev":
                model = _JEV_PREFIX_ALIASES.get(model.lower(), model)
        else:
            # Standard OpenRouter org/model syntax (e.g. qwen/qwen3.7-flash, google/gemini-2.5-flash-lite)
            provider = "openrouter"
            model = body

    if provider is None:
        # Bare model name heuristic
        low = body.lower()
        if low == "jev":
            provider = "jev"
            env_model = source_env.get("JEV_MODEL", "").strip() or DEFAULT_JEV_MODEL
            model = _JEV_PREFIX_ALIASES.get(env_model.lower(), env_model)
        elif low in _BARE_JEV_ALIASES:
            provider = "jev"
            model = _BARE_JEV_ALIASES[low]
        elif low.startswith("deepseek"):
            provider = "deepseek"
            model = body
        elif low.startswith("gemini"):
            provider = "gemini"
            model = body
        elif low.startswith(("gpt-", "o1", "o3", "o4")):
            provider = "openai"
            model = body
        elif low.startswith("claude"):
            provider = "anthropic"
            model = body
        else:
            provider = "openrouter"
            model = body

    if not model:
        raise ValueError(f"Missing model identifier in '{raw}'")

    if provider == "jev" and model.split(":", 1)[0].lstrip("~") == "typesafe/jev-router":
        provider = "openrouter"

    fallback_note: str | None = None
    if (
        allow_fallback
        and provider not in ("openrouter", "local", "jev")
        and not get_api_key(provider, env)
        and get_api_key("openrouter", env)
    ):
            org_map = {
                "deepseek": "deepseek",
                "gemini": "google",
                "openai": "openai",
                "anthropic": "anthropic",
            }
            or_model = model if "/" in model else f"{org_map[provider]}/{model}"
            fallback_note = f"{PROVIDER_ENV_KEYS[provider][0]} not set; falling back to openrouter:{or_model}"
            provider = "openrouter"
            model = or_model

    return ModelSpec(
        provider=provider,
        model=model,
        weight=weight,
        base_url=base_url,
        fallback_note=fallback_note,
    )


def parse_model_panel(
    models_arg: str | list[str] | None,
    env: dict[str, str] | None = None,
    *,
    allow_fallback: bool = True,
) -> list[ModelSpec]:
    """Parse a comma-separated string or list of model specs into a weighted panel."""
    if not models_arg:
        return [resolve_default_model(env)]
    parts = [p.strip() for p in models_arg.split(",") if p.strip()] if isinstance(models_arg, str) else list(models_arg)
    if not parts:
        return [resolve_default_model(env)]
    return [parse_model_spec(p, env=env, allow_fallback=allow_fallback) for p in parts]


def allocate_weighted_models(panel: list[ModelSpec], total_agents: int) -> list[ModelSpec]:
    """Allocate `total_agents` slots across `panel` proportionally by weight, grouped by model."""
    if total_agents <= 0:
        return []
    if len(panel) == 1:
        return [panel[0]] * total_agents

    total_w = sum(m.weight for m in panel)
    exact = [(m.weight / total_w) * total_agents for m in panel]
    counts = [int(x) for x in exact]
    remainder = total_agents - sum(counts)
    # Largest remainder method for fair deterministic rounding
    order = sorted(range(len(panel)), key=lambda i: (exact[i] - counts[i], panel[i].weight), reverse=True)
    for idx in order[:remainder]:
        counts[idx] += 1

    # Return grouped by model (never round-robin!) so shards stay contiguous
    allocated: list[ModelSpec] = []
    for spec, count in zip(panel, counts, strict=True):
        allocated.extend([spec] * count)
    return allocated


def estimate_tokens(text: str) -> int:
    """Fast character-based token estimate (~3.6 chars/token for mixed code/English)."""
    if not text:
        return 0
    return max(1, int(len(text) / 3.6) + 4)


def default_presets_path() -> Path:
    return Path.home() / ".config" / "fanout" / "presets.json"


def load_panel_presets(presets_path: Path | None = None) -> dict[str, dict[str, str]]:
    """Return built-in panel presets merged with optional ~/.config/fanout/presets.json overrides."""
    merged: dict[str, dict[str, str]] = {k: dict(v) for k, v in BUILTIN_PANEL_PRESETS.items()}
    path = presets_path or default_presets_path()
    if not path.is_file():
        return merged
    try:
        raw: Any = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return merged
    if not isinstance(raw, dict):
        return merged
    for name, val in raw.items():
        key = str(name).strip()
        if not key:
            continue
        if isinstance(val, str):
            merged[key] = {"models": val, "judge": "google/gemini-2.5-flash-lite", "description": "User preset"}
        elif isinstance(val, dict) and val.get("models"):
            entry = dict(merged.get(key, {}))
            entry["models"] = str(val["models"])
            if val.get("judge"):
                entry["judge"] = str(val["judge"])
            entry["description"] = str(val.get("description") or entry.get("description") or "User preset")
            merged[key] = entry
    return merged


def resolve_panel_preset(
    panel_name: str,
    *,
    env: dict[str, str] | None = None,
    presets_path: Path | None = None,
) -> tuple[list[ModelSpec], ModelSpec | None]:
    """Resolve a named panel preset into (models, optional_default_judge)."""
    presets = load_panel_presets(presets_path=presets_path)
    key = panel_name.strip()
    if key not in presets:
        known = ", ".join(sorted(presets.keys()))
        raise ValueError(f"Unknown panel preset '{panel_name}'. Available presets: {known}")
    cfg = presets[key]
    models_str = cfg["models"]
    # For the 'deepseek' preset without DEEPSEEK_API_KEY, prefer the cheaper Flash slug on OpenRouter
    if key == "deepseek" and models_str == "deepseek:deepseek-chat" and not get_api_key("deepseek", env):
        models = [resolve_default_model(env)]
    else:
        models = parse_model_panel(models_str, env=env)
    judge = parse_model_spec(cfg["judge"], env=env) if cfg.get("judge") else None
    return models, judge


def pick_cross_family_model(
    existing_models: list[ModelSpec],
    *,
    preferred: str | None = None,
    env: dict[str, str] | None = None,
) -> ModelSpec:
    """Pick a cheap live model from a DIFFERENT family than `existing_models` (or parse explicit `preferred`)."""
    if preferred and preferred.strip().lower() != "auto":
        return parse_model_spec(preferred, env=env)
    used_families = {m.family for m in existing_models}
    for fam, slug in _CROSS_FAMILY_CANDIDATES:
        if fam not in used_families:
            return parse_model_spec(slug, env=env)
    return parse_model_spec(_CROSS_FAMILY_CANDIDATES[0][1], env=env)
