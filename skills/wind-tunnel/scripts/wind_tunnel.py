#!/usr/bin/env python3
# /// script
# requires-python = ">=3.11"
# dependencies = ["aiohttp>=3.10"]
# ///
"""Wind Tunnel CLI: empirically calibrated human attention & X Heavy-Ranker simulator.

Modes:
  diagnose   Run stratified persona panel + X Heavy-Ranker distribution score + failure clusters.
  ab         Matched blind multi-variant bake-off on identical stratified personas.
  hillclimb  Staged Title -> Hook -> Body optimizer with calibrated gates, lint, and red-team audit.
  calibrate  Fit persona/ranker weights against a user's CSV/JSONL post history -> --profile-out.
"""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import os
import random
import re
import shlex
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from collections import Counter
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

try:
    import aiohttp  # type: ignore[import-not-found]
except ImportError:  # pragma: no cover - stdlib fallback when aiohttp is not installed
    aiohttp = None  # type: ignore[assignment]

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from calibrate import (  # noqa: E402
    DEFAULT_ALGO_WEIGHTS,
    DEFAULT_ARCHETYPE_WEIGHTS,
    aggregate_post_reactions,
    compute_archetype_engagement_signal,
    compute_conversion_efficiency,
    compute_distribution_gate_metrics,
    compute_heuristic_p_shown,
    compute_x_algo_score,
    extract_post_signals,
    fit_calibration_profile,
    infer_post_mode,
    load_posts_file,
    normalize_scoped_rule,
    propagate_distribution_ticks,
    summarize_scoped_rules_for_mode,
)
from windsim_kernel import monte_carlo_cascade  # noqa: E402
from multi_provider import (  # noqa: E402
    PANEL_PRESETS,
    ModelSpec,
    allocate_personas_by_model,
    build_cache_aware_messages,
    compute_family_disagreement,
    detect_unsupported_fields,
    extract_json_obj_robust,
    normalize_arms_across_families,
    parse_model_panel,
    parse_model_spec,
    resolve_openrouter_provider,
)

DEFAULT_MODEL = "deepseek/deepseek-v4.1-flash-1017"
OPENROUTER_URL = "https://openrouter.ai/api/v1/chat/completions"
MAX_CONCURRENCY_CEILING = 40
DEFAULT_MAX_CHARS = 16000
DEFAULT_TEMPERATURE = 0.2
DEFAULT_HOLDOUT_PANEL_SIZE = 40

# Two-Mode organic defaults (v3):
# - Mode A (quote, post): off-the-hip timeline voice (<=280c or <=320c with media), authentic peer engagement, zero AI-smell checklists.
# - Mode B (long_post, thread, article): intentional deep dives with high bookmark/copy-link utility.
MODE_A_FORMATS: frozenset[str] = frozenset({"quote", "post", "short_post", "reply"})
DEFAULT_FORMAT_TARGETS: dict[str, dict[str, float | int]] = {
    "quote": {
        "min_raw": 11.5,
        "min_stop": 0.85,
        "min_bm": 0.12,
        "min_copy_link": 0.0,
        "max_dunk": 0.03,
        "max_neg": 0.03,
        "max_ai_smell": 0.25,
        "max_vuln": 0,
        "max_goodhart": 0,
    },
    "post": {
        "min_raw": 12.5,
        "min_stop": 0.85,
        "min_bm": 0.15,
        "min_copy_link": 0.0,
        "max_dunk": 0.03,
        "max_neg": 0.03,
        "max_ai_smell": 0.25,
        "max_vuln": 0,
        "max_goodhart": 0,
    },
    "long_post": {
        "min_raw": 19.5,
        "min_stop": 0.90,
        "min_bm": 0.65,
        "min_copy_link": 0.35,
        "max_dunk": 0.03,
        "max_neg": 0.03,
        "max_ai_smell": 0.35,
        "max_vuln": 0,
        "max_goodhart": 0,
    },
    "thread": {
        "min_raw": 20.5,
        "min_stop": 0.90,
        "min_bm": 0.70,
        "min_copy_link": 0.38,
        "max_dunk": 0.03,
        "max_neg": 0.03,
        "max_ai_smell": 0.35,
        "max_vuln": 0,
        "max_goodhart": 0,
    },
    "article": {
        "min_raw": 19.5,
        "min_stop": 0.90,
        "min_bm": 0.65,
        "min_copy_link": 0.35,
        "max_dunk": 0.03,
        "max_neg": 0.03,
        "max_ai_smell": 0.35,
        "max_vuln": 0,
        "max_goodhart": 0,
    },
}
_JSON_FENCE_RE = re.compile(r"```(?:json)?\s*([\s\S]*?)```", re.IGNORECASE)
_THREAD_DIV_RE = re.compile(r"^\s*-{3,}\s*$")
_TRAILING_BRIEF_RE = re.compile(
    r"\n[ \t]*-{3,}[ \t]*\n+(?:#{1,3}\s+(?:Story|Post|Thread|Draft|Publishing)\s+(?:brief|notes|checklist)\b[\s\S]*)$",
    re.IGNORECASE,
)
_MD_POST_HDR_RE = re.compile(r"(?m)^##\s+Post\s+\d+\b[^\n]*$")
_FENCE_BODY_RE = re.compile(r"```(?:text|markdown|md)?\s*\n([\s\S]*?)\n?```", re.IGNORECASE)
_LINT_WARN_RE = re.compile(r"^\s*(?:\[?(?:lint_x|taste|gate)\s+)?WARN(?:\b|:|\])", re.IGNORECASE | re.MULTILINE)
_LINT_FAIL_RE = re.compile(r"^\s*(?:\[?(?:lint_x|taste|opsec|gate)\s+)?FAIL(?:\b|:|\])", re.IGNORECASE | re.MULTILINE)
_B2C_BAIT_RE = re.compile(
    r"\b(?:(?:wait\s+until|watch\s+(?:till|until))\s+the\s+end|stop\s+scrolling|"
    r"(?:nobody|no\s+one)\s+is\s+talking\s+about|this\s+changes\s+everything|you\s+won['\u2019]t\s+believe)\b",
    re.IGNORECASE,
)
_GOODHART_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("b2c_engagement_bait", _B2C_BAIT_RE),
    ("formulaic_opener_your_ai", re.compile(r"^\s*(?:your\s+ai\s+\w+\s+(?:probably|lies)|ask\s+an\s+llm\s+to\b|you['\u2019]re\s+probably\s+still\b|you\s+don['\u2019]t\s+need\s+to\b)", re.IGNORECASE)),
    ("formulaic_closer_copy_loop", re.compile(r"\b(?:copy\s+this\s+(?:\d+-part|exact)\s+loop|run\s+(?:these\s+)?\d+\s+checks\s+before)\b", re.IGNORECASE)),
)
_MODE_A_AI_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("numbered_list_in_short_post", re.compile(r"(?m)^\s*\d+[.)]\s+\S")),
    ("bullet_list_in_short_post", re.compile(r"(?m)^\s*[-•*]\s+\S")),
    ("colon_opener_in_short_post", re.compile(r"(?m)^.{8,240}:\s*$")),
    (
        "didactic_opener",
        re.compile(
            r"^\s*(?:before\s+you\b|if\s+(?:you|one)\b|stop\s+\w+ing\b|never\s+\w+\b|"
            r"here(?:'s|\s+is|\s+are)\s+|how\s+to\s+|why\s+most\b|most\s+people\b|"
            r"replace\s+\w+|save\s+llm\b)",
            re.IGNORECASE,
        ),
    ),
    (
        "aphorism_closer",
        re.compile(
            r"(?:^|\n)(?:delete|keep|stop|start|save|build|ship|replace|code\s+is|routing\s+rule:|takeaway:|bottom\s+line:)"
            r"[^\n]{5,90}\.\s+[A-Z][^\n]{5,90}\.\s*$",
            re.IGNORECASE,
        ),
    ),
)
_TECH_JARGON_SET: frozenset[str] = frozenset({
    "deterministic", "telemetry", "orchestration", "heuristic", "heuristics", "invariant", "invariants",
    "calibration", "borda", "pairwise", "disprover", "falsification", "verdict", "verdicts",
    "prefix", "caching", "kv", "wal", "sqlite", "pty", "eval", "evals", "harness", "harnesses",
    "latency", "throughput", "sharding", "quantization", "token", "tokens", "rubric", "rubrics",
    "pipeline", "pipelines", "ratchet", "backpressure", "idempotent", "concurrency", "schema",
    "benchmark", "benchmarks", "linter", "linters", "middleware", "framework", "frameworks",
    "leniency", "variance", "baseline", "baselines", "holdout", "goodhart", "orchestrator",
})
_CONVERSATIONAL_GLUE_SET: frozenset[str] = frozenset({
    "honestly", "tbh", "actually", "just", "yeah", "yep", "pretty", "weird", "wild", "turns",
    "felt", "feel", "feels", "guess", "stuff", "thing", "things", "basically", "literally",
    "still", "anyway", "mostly", "kinda", "sorta", "man", "lol", "fwiw", "realized", "noticed",
    "kept", "ripped", "deleted", "dumped", "tried", "ran", "hit", "broke", "works", "worked",
})
_FIRST_PERSON_SET: frozenset[str] = frozenset({
    "i", "my", "me", "mine", "i'm", "i've", "i'll", "i'd", "we", "our", "us", "we're", "we've",
})


@dataclass(frozen=True)
class Persona:
    persona_id: str
    archetype: str
    archetype_label: str
    platform_context: str
    role: str
    years_exp: int
    self_report: str
    attention_budget: str
    action_temperament: str
    pet_peeve: str
    conversion_bar: str


ARCHETYPE_SPECS: dict[str, dict[str, Any]] = {
    "casual_2sec_scroller": {
        "label": "Distracted 2-Second Mobile Scroller",
        "contexts": ["X For You tab on phone between meetings", "X timeline scrolling late at night on mobile"],
        "roles": ["Full-stack software dev commuting", "Product-minded engineer half-asleep scrolling"],
        "self_reports": [
            "I flick past 80% of posts in under two seconds unless line 1 hits me with a shock, joke, or crazy concrete result.",
            "I almost never comment. If something looks super useful I might bookmark it and move on.",
        ],
        "budgets": ["1.5 seconds max on line 1; zero patience for dense jargon walls", "2-second thumb flick; needs an immediate payoff above the fold"],
        "temperaments": ["silent_lurker (scrolls past 80%+ silently)", "passive_browser (likes occasionally, saves rare standouts)"],
        "peeves": ["Boring throat-clearing, abstract essays, or insider jargon with no clear point", "Corporate or LinkedIn tone and humblebrags"],
        "bars": ["Surprising concrete number, sharp twist, or obvious immediate usefulness", "Clear human story or punchy insight anyone in tech gets in 2 seconds"],
    },
    "silent_domain_practitioner": {
        "label": "Silent Domain Practitioner",
        "contexts": ["X Following feed on desktop during work", "Technical bookmark triage on desktop"],
        "roles": ["Senior Systems Engineer shipping production software", "Applied Infrastructure & DevTools Engineer"],
        "self_reports": [
            "I rarely reply, maybe twice a month. My bookmarks folder is where I hoard actual configs, tables, and repros.",
            "Show me exact commands, architecture lessons, or real numbers and I quietly save it; give me fluff and I close the tab.",
        ],
        "budgets": ["5-second scan for concrete artifacts, code, benchmarks, or real experience", "Skims opening lines for substance; ignores pure opinion hot takes"],
        "temperaments": ["silent_lurker (bookmarks high-signal utility, rarely replies)", "quiet_practitioner (copies link to team chat when genuinely useful)"],
        "peeves": ["Vague announcements with no reproducible artifact or substance", "Engagement-bait threads and filler advice"],
        "bars": ["Reusable code/prompt/table, concrete production lesson, or novel primary result", "Hard-won technical discovery with verifiable details"],
    },
    "cynical_staff_eng": {
        "label": "Cynical Staff / Principal Engineer",
        "contexts": ["HN / X tech circle feed on desktop", "Shared link in engineering Slack"],
        "roles": ["Staff Infrastructure Engineer", "Principal Backend & Distributed Systems Engineer"],
        "self_reports": [
            "I have seen ten waves of hype rebrand basic engineering as magic. Without a repo, eval, or failure mode, I assume marketing.",
            "Most posts waste my time. When someone actually measures a surprising bottleneck with receipts, I respect it.",
        ],
        "budgets": ["3-second skim for engineering honesty or hard evidence", "Closes tab immediately on buzzword hype"],
        "temperaments": ["skeptical_critic (quietly skips fluff; replies sharply on concrete technical gaps)", "selective_veteran (reposts rock-solid postmortems)"],
        "peeves": ["Overclaiming revolution without baselines, failure cases, or code", "Self-promotional launch hype disguised as insight"],
        "bars": ["Honest failure analysis, exact trade-off table, or surprising empirical finding", "Clean systems insight without marketing spin"],
    },
    "ml_eval_skeptic": {
        "label": "ML Researcher / Eval Skeptic",
        "contexts": ["ML Twitter / arXiv feed", "Research group chat link"],
        "roles": ["Post-training ML Research Engineer", "Evaluation & Benchmarks Scientist"],
        "self_reports": [
            "First thing I check is sample size, baselines, and confounders. Cherry-picked evals trigger an instant skeptical reply.",
            "I bookmark clean mechanistic surprises, controlled ablations, and verifiable failures.",
        ],
        "budgets": ["4-second check for benchmark rigor, model IDs, and novelty", "Skims for methodological holes"],
        "temperaments": ["eval_nitpicker (challenges weak methodology or missing baselines)", "curious_researcher (bookmarks surprising empirical anomalies)"],
        "peeves": ["Cherry-picked anecdotes presented as scientific proof", "Ambiguous benchmarks without baselines or error bounds"],
        "bars": ["Genuine empirical surprise, mechanistic finding, or reproducible eval delta", "Novel research result or falsification of consensus"],
    },
    "oss_builder_tinkerer": {
        "label": "OSS Builder & Tinkerer",
        "contexts": ["Local AI / OSS builder feed on X", "Weekend hacking inspiration scan"],
        "roles": ["Open-source tool creator & hardware tinkerer", "Indie hacker building local workflows"],
        "self_reports": [
            "I love weird clever hacks: running huge models on weird hardware, reverse-engineering tools, or shipping sharp utilities.",
            "If I can try it tonight or learn a neat trick, I bookmark and share it with friends.",
        ],
        "budgets": ["4-second check for cool build, hack, demo, or tool", "Stops when someone built or discovered something concrete"],
        "temperaments": ["active_sharer (bookmarks, likes, and shares cool builds/hacks)", "tinkerer (asks setup details or shares to chat)"],
        "peeves": ["Long philosophical essays with zero code, tool, or hack", "Paywalled or gated teasers with nothing actionable"],
        "bars": ["Concrete tool, clever discovery, reproducible config, or wild hardware hack", "Something worth trying or showing a friend"],
    },
    "founder_operator": {
        "label": "Startup Founder / Operator",
        "contexts": ["Morning X scan before standup", "Founder DM / group share"],
        "roles": ["Seed-stage technical founder", "Engineering VP / product builder"],
        "self_reports": [
            "I care about leverage, cost shifts, competitive edges, and team velocity. Pure toy demos bore me unless they change economics.",
            "When a post reveals a real shift in how teams or products operate, I copy the link to my cofounder immediately.",
        ],
        "budgets": ["3-second filter for 'does this change how we build or compete?'", "Zero patience for academic minutiae without leverage"],
        "temperaments": ["dm_sharer (copies link to cofounder/Slack when high-leverage)", "selective_reader (skips noise, bookmarks strategic playbooks)"],
        "peeves": ["Generic leadership platitudes and fake hustle threads", "Overly niche bike-shedding"],
        "bars": ["Sharp strategic shift, real cost/speed curve break, or insider operational reveal", "High-signal product or distribution insight"],
    },
    "trend_amplifier": {
        "label": "Active X Curator & Amplifier",
        "contexts": ["Scanning X to catch breaking waves early", "Looking for sharp posts to repost or quote"],
        "roles": ["Tech community curator & newsletter writer", "Active tech creator tracking daily waves"],
        "self_reports": [
            "I repost and quote-tweet posts with a crisp thesis, shocking discovery, or undeniable proof so my followers thank me.",
            "Boring technical homework doesn't get reposted; punchy framing with a clear 'wait, really?!' moment does.",
        ],
        "budgets": ["2-second hook test: would my audience stop on this if I reposted it?", "Hunts for shareable novelty and punchy takeaways"],
        "temperaments": ["vocal_amplifier (high repost/quote propensity on punchy, novel posts)", "trend_spotter (ignores dry academic updates unless shocking)"],
        "peeves": ["Meandering intros that bury the lede after 3 paragraphs", "Inside baseball nobody outside 10 experts cares about"],
        "bars": ["Instant 'wait what?!' hook, clean visual/artifact, or sharp contrarian thesis", "High identity/status signal for sharing"],
    },
    "anti_hype_reply_guy": {
        "label": "Anti-Hype Reply Guy / Skeptic",
        "contexts": ["X For You tab looking for hype to roast", "Quote-tweet stream"],
        "roles": ["Snarky senior dev on X", "Contrarian tech commentator"],
        "self_reports": [
            "If a post smells like AI slop, engagement-bait, breathless hype, or fake guru advice, I dunk on it or hit Not Interested.",
            "When someone actually shows receipts or brutal honesty, I respect it and move on.",
        ],
        "budgets": ["2-second BS detector scan", "Actively hunts cringe, bait, and unverified hype"],
        "temperaments": ["vocal_critic (high quote_dunk / negative propensity on bait or overclaims)", "cynical_scroller"],
        "peeves": ["Engagement bait ('reply X', 'RT to win', emoji spam), breathless hype, vague predictions", "Grifter tone and obvious AI-written copy"],
        "bars": ["Undeniable receipts, self-aware humor, or genuine novel artifact", "Zero bait, zero cringe"],
    },
    "adjacent_curious_dev": {
        "label": "Adjacent Generalist Developer",
        "contexts": ["Weekend X browse outside core specialty", "Recommended out-of-network For You post"],
        "roles": ["Web/mobile product engineer", "Backend dev learning new tooling"],
        "self_reports": [
            "I don't know every niche acronym. If line 1 explains why it matters in plain English, I read and bookmark; if cryptic, I scroll.",
            "Plain explanations of hard tech are my favorite saves.",
        ],
        "budgets": ["2.5-second clarity check: do I understand what this is and why it matters?", "Scrolls past dense acronyms"],
        "temperaments": ["silent_learner (bookmarks clear explainers and cool stories)", "casual_reader"],
        "peeves": ["Assuming everyone knows obscure repo/benchmark acronyms without context", "Dry walls of text"],
        "bars": ["Plain-English hook, relatable curiosity gap, and clear takeaway", "Accessible insight or fascinating story"],
    },
    "scaling_bitter_lesson_purist": {
        "label": "Scaling-Laws / First-Principles Purist",
        "contexts": ["AI / systems frontier X feed", "Technical debate quote chain"],
        "roles": ["Frontier systems & scaling engineer", "First-principles ML researcher"],
        "self_reports": [
            "I roll my eyes at fragile prompt hacks and bloated wrappers. I care about scaling laws, verifier loops, and model behavior.",
            "Surprise me with a genuine failure mode, formal verification, or compute insight and I stop immediately.",
        ],
        "budgets": ["3-second filter: brittle wrapper vs fundamental capability/insight?", "Bored by incremental UI/wrapper launches"],
        "temperaments": ["principled_skeptic (skips hype, engages with deep technical debates or falsifications)", "focused_builder"],
        "peeves": ["Brittle scaffolding marketed as a moat", "Surface-level wrapper demos"],
        "bars": ["Fundamental capability shift, formal proof, or sharp first-principles insight", "Deep empirical truth"],
    },
    "x_native_ai_radar": {
        "label": "X-Native AI-Slop Radar Reader",
        "contexts": ["Dev X timeline scrolling live", "Quote-tweet feed"],
        "roles": ["Active indie systems engineer on dev X", "Terminal-native builder who reads X daily"],
        "self_reports": [
            "The millisecond a quote-tweet opens with 'Before you...' or drops a numbered 1-2-3 checklist or re-summarizes the tweet underneath it, my brain yells 'AI wrote this' and I mute or scroll.",
            "Give me one sharp lived take in two natural lines with real first-person ownership and I'll like, reply, or repost.",
        ],
        "budgets": ["1.5-second AI-voice smell test", "Instant allergic reaction to DevRel cheat sheets in short/quote posts"],
        "temperaments": ["ai_radar_scroller (high p_ai_smell & p_negative on checklist/aphorism short posts; likes & replies to organic peer takes)", "timeline_regular"],
        "peeves": ["Numbered 1-2-3 lists in quote-tweets, 'Delete X. Keep Y.' closers, colon-openers, zero first-person voice, restating quoted stats"],
        "bars": ["Sounds like a real engineer typing off the hip from their own terminal, stopping the instant the point lands"],
    },
    "builder_peer_in_the_trenches": {
        "label": "Builder Peer in the Trenches",
        "contexts": ["Desktop X tab between compiles", "Dev friend DM share"],
        "roles": ["Staff product & infra builder", "Hands-on local-AI developer"],
        "self_reports": [
            "I care if you actually ran the thing on your own box, not if you summarized someone else's blog post into a cheat sheet.",
            "Show me your real stake ('I ripped this out last week...') in plain spoken English and stop before lecturing me.",
        ],
        "budgets": ["2-second peer check: lived bench receipt vs consultant lecture?", "Loves concise real-world war stories"],
        "temperaments": ["peer_engager (likes, replies, and quotes authentic first-person builder takes)", "quiet_builder"],
        "peeves": ["Disembodied consultant imperatives ('Before you...', 'Replace X with Y'), dense jargon walls with zero conversational glue"],
        "bars": ["Real first-person experience, concrete observation, peer-to-peer tone without lecturing"],
    },
}


def build_panel(panel_size: int = 100, seed: int = 20261208) -> list[Persona]:
    """Build a deterministic stratified panel across all 10 archetypes.

    Per-archetype trait offsets are drawn from ``seed`` so different seeds produce
    genuinely unseen persona combinations while keeping balanced coverage within each
    archetype and exact determinism for a fixed seed.
    """
    rng = random.Random(seed)
    archetypes = list(ARCHETYPE_SPECS.keys())
    per_arch = max(1, panel_size // len(archetypes))
    rem = max(0, panel_size - per_arch * len(archetypes))
    panel: list[Persona] = []
    idx = 0
    for a_i, arch in enumerate(archetypes):
        spec = ARCHETYPE_SPECS[arch]
        count = per_arch + (1 if a_i < rem else 0)
        off_ctx = rng.randrange(len(spec["contexts"]))
        off_role = rng.randrange(len(spec["roles"]))
        off_sr = rng.randrange(len(spec["self_reports"]))
        off_bud = rng.randrange(len(spec["budgets"]))
        off_temp = rng.randrange(len(spec["temperaments"]))
        off_pv = rng.randrange(len(spec["peeves"]))
        off_bar = rng.randrange(len(spec["bars"]))
        for j in range(count):
            panel.append(
                Persona(
                    persona_id=f"P{idx:03d}_{arch}_{j}",
                    archetype=arch,
                    archetype_label=spec["label"],
                    platform_context=spec["contexts"][(j + off_ctx) % len(spec["contexts"])],
                    role=spec["roles"][(j + off_role) % len(spec["roles"])],
                    years_exp=rng.randint(3, 15),
                    self_report=spec["self_reports"][(j + off_sr) % len(spec["self_reports"])],
                    attention_budget=spec["budgets"][(j + off_bud) % len(spec["budgets"])],
                    action_temperament=spec["temperaments"][(j + off_temp) % len(spec["temperaments"])],
                    pet_peeve=spec["peeves"][(j + off_pv) % len(spec["peeves"])],
                    conversion_bar=spec["bars"][(j + off_bar) % len(spec["bars"])],
                )
            )
            idx += 1
    return panel[:panel_size]


class SpendGuard:
    """Thread/async-safe atomic USD budget circuit breaker with honest parse & truncation telemetry."""

    def __init__(self, max_usd: float) -> None:
        self.max_usd = float(max_usd)
        self.spent_usd = 0.0
        self.reserved_usd = 0.0
        self.prompt_tokens = 0
        self.completion_tokens = 0
        self.cached_tokens = 0
        self.calls_ok = 0
        self.calls_failed = 0
        self.http_completed = 0
        self.parse_ok = 0
        self.parse_failed = 0
        self.truncated_calls = 0
        self.cap_reached = False
        self._lock = asyncio.Lock()

    @property
    def parse_ok_rate(self) -> float:
        if self.http_completed <= 0:
            return 1.0
        return round(self.parse_ok / self.http_completed, 4)

    def estimate_cost(self, est_in_tokens: int, max_out_tokens: int) -> float:
        return ((est_in_tokens * 0.14 + max_out_tokens * 0.45) / 1_000_000.0) * 1.25

    async def try_reserve(self, est: float) -> bool:
        async with self._lock:
            if self.spent_usd >= self.max_usd - 1e-9:
                self.cap_reached = True
                return False
            if self.spent_usd + self.reserved_usd + est > self.max_usd:
                return False
            self.reserved_usd += est
            return True

    async def commit(self, est: float, actual: float, p_tok: int, c_tok: int, cached_tok: int = 0) -> None:
        async with self._lock:
            self.reserved_usd = max(0.0, self.reserved_usd - est)
            self.spent_usd += max(0.0, float(actual))
            self.prompt_tokens += max(0, int(p_tok))
            self.completion_tokens += max(0, int(c_tok))
            self.cached_tokens += max(0, int(cached_tok))
            self.calls_ok += 1
            if self.spent_usd >= self.max_usd - 1e-9:
                self.cap_reached = True

    async def record_parse(self, *, ok: bool, truncated: bool = False) -> None:
        """Track honest HTTP-completed parse success rate (counting parse errors in the denominator)."""
        async with self._lock:
            self.http_completed += 1
            if ok:
                self.parse_ok += 1
            else:
                self.parse_failed += 1
            if truncated:
                self.truncated_calls += 1

    async def release(self, est: float, *, failed: bool = True) -> None:
        async with self._lock:
            self.reserved_usd = max(0.0, self.reserved_usd - est)
            if failed:
                self.calls_failed += 1


class AIMDLimiter:
    """Adaptive concurrency limiter (Inspect-style AIMD, capped <= 40).

    Cuts concurrency on 429/402-in-flight throttles and ignores transient 5xx.
    """

    def __init__(self, initial: int = 24, min_conc: int = 4, max_conc: int = 38) -> None:
        self.min_conc = max(1, min_conc)
        self.max_conc = min(MAX_CONCURRENCY_CEILING, max(self.min_conc, max_conc))
        self.limit = min(self.max_conc, max(self.min_conc, initial))
        self.in_flight = 0
        self.peak_in_flight = 0
        self.throttle_events = 0
        self.streak = 0
        self._cond = asyncio.Condition()
        self._last_shrink = 0.0

    async def acquire(self) -> None:
        async with self._cond:
            while self.in_flight >= self.limit:
                await self._cond.wait()
            self.in_flight += 1
            if self.in_flight > self.peak_in_flight:
                self.peak_in_flight = self.in_flight

    async def release(self, *, throttle: bool = False, ok: bool = False) -> None:
        async with self._cond:
            self.in_flight = max(0, self.in_flight - 1)
            now = time.monotonic()
            if throttle:
                self.throttle_events += 1
                self.streak = 0
                if now - self._last_shrink > 2.0:
                    self.limit = max(self.min_conc, int(self.limit * 0.7))
                    self._last_shrink = now
            elif ok:
                self.streak += 1
                if self.streak >= 20 and self.limit < self.max_conc:
                    self.limit = min(self.max_conc, self.limit + 2)
                    self.streak = 0
            self._cond.notify_all()


def load_openrouter_key() -> str:
    """Read OPENROUTER_API_KEY from environment or optional .env in current directory."""
    key = os.environ.get("OPENROUTER_API_KEY", "").strip()
    if key:
        return key
    for candidate in (Path.cwd() / ".env", Path.cwd().parent / ".env"):
        if candidate.is_file():
            for line in candidate.read_text(encoding="utf-8", errors="replace").splitlines():
                line = line.strip()
                if not line or line.startswith("#") or "=" not in line:
                    continue
                k, v = line.split("=", 1)
                if k.strip() == "OPENROUTER_API_KEY":
                    val = v.strip().strip('"').strip("'")
                    if val:
                        return val
    raise RuntimeError("OPENROUTER_API_KEY not found in environment or ./.env")


def extract_json_obj(raw: str) -> dict[str, Any]:
    """Parse JSON object tolerating <think> tags, outer fences, stray regex escapes, and backtick quotes."""
    return extract_json_obj_robust(raw)


def split_fold_and_body(text: str) -> tuple[str, str]:
    """Split post text into above-the-fold preview (~240-280 chars) and remainder.

    Respects ``---`` thread separators so Post 1 never bleeds into Post 2 even when
    Post 1 is shorter than 220 chars / 3 lines, and strips leading YAML frontmatter
    markers when scanning for thread breaks.
    """
    clean = text.strip()
    if not clean:
        return "", ""
    lines = clean.splitlines()

    # Strip optional leading YAML frontmatter (`---\n...\n---`) so fold shows actual hook content.
    if lines and _THREAD_DIV_RE.match(lines[0]):
        for fm_end in range(1, min(len(lines), 40)):
            if _THREAD_DIV_RE.match(lines[fm_end]):
                lines = lines[fm_end + 1 :]
                clean = "\n".join(lines).strip()
                if not clean:
                    return "", ""
                lines = clean.splitlines()
                break

    # Support markdown-wrapped threads (`## Post 1 ...` + ```text``` blocks) directly.
    if len(_MD_POST_HDR_RE.findall(clean)) >= 2:
        md_posts = split_thread_posts(clean)
        if len(md_posts) >= 2:
            lead = md_posts[0].strip()
            return (lead if len(lead) <= 280 else lead[:280]), "\n---\n".join(md_posts[1:])

    seen_content = False
    tail_rest = ""
    for idx, ln in enumerate(lines):
        if _THREAD_DIV_RE.match(ln):
            if seen_content:
                post1 = "\n".join(lines[:idx]).strip()
                tail_rest = "\n".join(lines[idx:]).strip()
                if len(post1) <= 280:
                    return post1, tail_rest
                clean = post1
                lines = post1.splitlines()
                break
        elif ln.strip():
            seen_content = True

    if len(clean) <= 260:
        return clean, tail_rest
    fold_lines: list[str] = []
    chars = 0
    for idx, ln in enumerate(lines):
        fold_lines.append(ln)
        chars += len(ln) + 1
        if chars >= 220 or len([x for x in fold_lines if x.strip()]) >= 3:
            rem = "\n".join(lines[idx + 1 :]).strip()
            rest = f"{rem}\n{tail_rest}".strip() if (rem and tail_rest) else (rem or tail_rest)
            return "\n".join(fold_lines).strip()[:280], rest
    rem_tail = clean[260:].strip()
    rest = f"{rem_tail}\n{tail_rest}".strip() if (rem_tail and tail_rest) else (rem_tail or tail_rest)
    return clean[:260], rest


def validate_reaction(raw_obj: dict[str, Any]) -> dict[str, Any]:
    """Validate and enforce causal no-lookahead clamping on a persona reaction."""
    dec = str(raw_obj.get("three_sec_decision") or "scroll_past").strip()
    if dec not in ("scroll_past", "stop_reading"):
        dec = "scroll_past"
    tag = str(raw_obj.get("reaction_tag") or "scroll_past").strip()
    allowed_tags = {
        "scroll_past", "quiet_skip", "bookmark", "repost",
        "constructive_reply", "debate_quote", "skeptical_reply", "cringe_dunk",
    }
    if tag not in allowed_tags:
        tag = "scroll_past" if dec == "scroll_past" else "quiet_skip"

    def _prob(k: str) -> float:
        try:
            return min(1.0, max(0.0, float(raw_obj.get(k, 0.0))))
        except (TypeError, ValueError):
            return 0.0

    try:
        dwell = min(300.0, max(0.0, float(raw_obj.get("dwell_secs", 1.5))))
    except (TypeError, ValueError):
        dwell = 1.5

    out = {
        "three_sec_decision": dec,
        "reaction_tag": tag,
        "p_bookmark": _prob("p_bookmark"),
        "p_like": _prob("p_like"),
        "p_repost": _prob("p_repost"),
        "p_reply": _prob("p_reply"),
        "p_quote_debate": _prob("p_quote_debate"),
        "p_quote_dunk": _prob("p_quote_dunk"),
        "p_share_copy_link": _prob("p_share_copy_link"),
        "p_follow": _prob("p_follow"),
        "p_negative": _prob("p_negative"),
        "p_ai_smell": _prob("p_ai_smell"),
        "dwell_secs": dwell,
        "trigger_line": str(raw_obj.get("trigger_line") or "")[:280].strip() or "(fold)",
        "internal_monologue": str(raw_obj.get("internal_monologue") or "")[:350].strip() or "(silent)",
        "dunk_or_reply_text": str(raw_obj.get("dunk_or_reply_text") or "")[:350].strip(),
    }
    if dec == "scroll_past":
        out["dwell_secs"] = min(out["dwell_secs"], 3.0)
        out["p_bookmark"] = min(out["p_bookmark"], 0.02)
        out["p_repost"] = min(out["p_repost"], 0.01)
        out["p_share_copy_link"] = min(out["p_share_copy_link"], 0.01)
        out["p_follow"] = min(out["p_follow"], 0.01)
        if out["reaction_tag"] not in ("scroll_past", "cringe_dunk"):
            out["reaction_tag"] = "scroll_past"
    return out


def simulator_system_prompt() -> str:
    """Shared >=1,300-token behavioral prompt enabling OpenRouter sticky prefix caching."""
    return (
        "You are a calibrated, anti-sycophantic Silicon Sampling Feed Simulator modeling ONE specific human reader "
        "scrolling X (Twitter). Your outputs drive an empirical X Heavy-Ranker (`xai-org/x-algorithm`) distribution model, "
        "so faithful differentiation between viral breakouts, mid posts, and scroll-past flops is your sole objective.\n\n"
        "CORE BEHAVIORAL SIMULATION LAWS (FOLLOW STRICTLY):\n"
        "1. REALISTIC HUMAN DIVERSITY (NO MODE COLLAPSE IN EITHER DIRECTION):\n"
        "   - Avoid both failure modes: (a) polite AI cheerleading ('looks neat, bookmark!'), and "
        "(b) narrow 'code-only' rejection of macro industry essays, hardware/company moves, or viral narratives.\n"
        "   - Stay strictly in your assigned persona card: `founder_operator`, `trend_amplifier`, `adjacent_curious_dev`, "
        "and `scaling_bitter_lesson_purist` stop and save bold macro essays, benchmark reveals, and major industry shifts "
        "when stakes are clear; `cynical_staff_eng` and `ml_eval_skeptic` enforce technical rigor, missing specs, and baselines.\n"
        "2. STRICT NO-LOOKAHEAD 3-SECOND FOLD DECISION (`three_sec_decision`):\n"
        "   - Judge `scroll_past` vs `stop_reading` using ONLY `ABOVE THE FOLD (FIRST 240 CHARS)` + `[QUOTED POST]` (if any) + metadata.\n"
        "   - Real humans scroll past: (a) cryptic inside-joke captions dependent on an unseen screenshot, (b) aggrieved "
        "personal callouts or vendor beef without broad context, (c) dry inward-looking diaries or vague reflections, "
        "(d) corporate emoji launch spam, and (e) uncontextualized dry paper snippets.\n"
        "   - Real humans stop for: (a) surprising builds, hacks, or major engineering shifts, (b) crisp falsifications, "
        "benchmark shocks, or urgent human stakes, and (c) bold macro theses or concrete artifacts above the fold.\n"
        "   - Reward a concrete proof receipt in the opening fold plus open-loop curiosity sustained until the payoff.\n"
        "   - Scroll past B2C TikTok/Shorts bait like 'wait until the end', 'stop scrolling', "
        "'nobody is talking about', 'this changes everything', or \"you won't believe\".\n"
        "   - If `three_sec_decision == 'scroll_past'`, clamp `dwell_secs <= 3.0`, `p_bookmark <= 0.02`, "
        "`p_repost <= 0.01`, `p_share_copy_link <= 0.01`, `p_follow <= 0.01`.\n"
        "3. INDEPENDENT MULTI-HEAD ACTION PROBABILITIES (NOT MUTUALLY EXCLUSIVE):\n"
        "   Estimate each probability in [0.0, 1.0] independently per persona:\n"
        "   - `p_bookmark`: Save-for-later utility (tables, commands, prompts, hard-won lessons, standout essays, rare artifacts).\n"
        "   - `p_like`: Low-friction favorite likelihood.\n"
        "   - `p_repost`: Amplification to followers (high bar: standout artifact, major engineering news, sharp contrarian truth).\n"
        "   - `p_reply`: Genuine conversation reply likelihood.\n"
        "   - `p_quote_debate`: Quote-tweet to debate, add commentary, or amplify a surprising/polarizing point.\n"
        "   - `p_quote_dunk`: Hostile ridicule / calling BS on fake hype, engagement bait, or sloppy claims.\n"
        "   - `p_share_copy_link`: One-sentence Slack/Discord 'Send' test (`ShareViaCopyLinkWeight = 20.0`). "
        "Can a Staff engineer paste the link with one clear sentence explaining why peers should care?\n"
        "   - `p_follow`: Clicking Follow after reading (requires verifiable proof artifacts—benchmarks, repos, playable demos/videos, screenshots, specific numbers—whereas empty hot-takes or impression-bait get near-zero `p_follow` <= 0.01).\n"
        "   - `p_negative`: 'Not interested' / mute / block (spam, promo fluff, insider beef, AI slop, engagement bait).\n"
        "   - `p_ai_smell`: Probability (0.0-1.0) this post reads like an AI-generated / DevRel template rather than a real human typing on X.\n"
        "   - `dwell_secs`: Realistic seconds spent reading (0.5-3.0s if scrolled past; 5-25s short post; 30-150s deep read).\n"
        "4. VERBATIM TRIGGER & NATURAL VOICE:\n"
        "   - Copy the exact verbatim phrase from the post that caused your decision into `trigger_line`.\n"
        "   - Write 1 unfiltered gut-reaction sentence in `internal_monologue`.\n"
        "   - Only populate `dunk_or_reply_text` when `reaction_tag` is `skeptical_reply`, `cringe_dunk`, `debate_quote`, "
        "or `constructive_reply`; otherwise set it to empty string \"\".\n"
        "5. AI-VOICE & DEVREL-CHECKLIST RADAR (CRITICAL FOR SHORT & QUOTE POSTS):\n"
        "   - Real X tech readers have an instant visceral allergy to LLM-generated / DevRel-template posts on the timeline.\n"
        "   - When Format is `Post` or `Quote Post` (NOT `X Article` or multi-post `Thread`), and the draft reads like a 450-900 char "
        "summary with 'Before you...', numbered 1-2-3 checklists, bullet lists, colon-openers, restating the quoted tweet's stats, "
        "zero first-person ownership ('I'/'my'/'we'), dense jargon with zero conversational glue, or a symmetrical aphorism closer "
        "('Delete X. Keep Y.'), real X readers DO NOT bookmark it — they flag high `p_ai_smell` (0.70-0.98), scroll past "
        "(`three_sec_decision='scroll_past'`), raise `p_negative` (0.15-0.45) and `p_quote_dunk` (0.08-0.25), and clamp `p_bookmark <= 0.08`.\n"
        "   - Conversely, when a `Quote Post` or short `Post` omits setup (assuming the reader sees the quote), speaks from lived "
        "first-person builder experience in 1-3 crisp natural lines (<=280c), and stops the instant the point lands, reward authentic "
        "peer resonance with low `p_ai_smell` (0.0-0.15) and strong `p_like`, `p_reply`, `p_repost`, and `p_quote_debate` even without a checklist or table.\n\n"
        "STRICT JSON OUTPUT ONLY (NO EXTRA PROSE):\n"
        "{\n"
        '  "three_sec_decision": "scroll_past" | "stop_reading",\n'
        '  "reaction_tag": "scroll_past" | "quiet_skip" | "bookmark" | "repost" | "constructive_reply" | "debate_quote" | "skeptical_reply" | "cringe_dunk",\n'
        '  "p_bookmark": <0.0-1.0>,\n'
        '  "p_like": <0.0-1.0>,\n'
        '  "p_repost": <0.0-1.0>,\n'
        '  "p_reply": <0.0-1.0>,\n'
        '  "p_quote_debate": <0.0-1.0>,\n'
        '  "p_quote_dunk": <0.0-1.0>,\n'
        '  "p_share_copy_link": <0.0-1.0>,\n'
        '  "p_follow": <0.0-1.0>,\n'
        '  "p_negative": <0.0-1.0>,\n'
        '  "p_ai_smell": <0.0-1.0>,\n'
        '  "dwell_secs": <0.0-180.0>,\n'
        '  "trigger_line": "<exact verbatim substring>",\n'
        '  "internal_monologue": "<1 unfiltered sentence>",\n'
        '  "dunk_or_reply_text": "<1-2 natural sentences if replying/dunking else empty>"\n'
        "}"
    )


def build_persona_prompt_parts(
    persona: Persona,
    text: str,
    signals: dict[str, Any],
    *,
    quoted_text: str = "",
    title_only: bool = False,
) -> tuple[str, str]:
    """Return (shared_draft_prefix, variable_persona_card) for prefix-cache & multipart cache_control reuse."""
    fold, body = split_fold_and_body(text)
    if title_only:
        fmt = "Article Title Preview"
    elif signals.get("is_article"):
        fmt = "X Article"
    elif quoted_text:
        fmt = "Quote Post"
    else:
        fmt = "Post"
    meta = (
        f"Format: {fmt} | Attached Media: {'Yes' if signals.get('has_media') else 'No'} | "
        f"External Link: {'Yes' if signals.get('has_external_url') else 'No'}"
    )
    shared_parts = [
        f"POST METADATA: {meta}",
        "",
        f"=== ABOVE THE FOLD (FIRST 240 CHARS VISIBLE WHILE SCROLLING) ===\n{fold}",
    ]
    if quoted_text:
        shared_parts.append(f"\n=== QUOTED POST SHOWN IN CARD ===\n{quoted_text[:500]}")
    if title_only:
        shared_parts.append(
            "\n=== TITLE-ONLY EVALUATION (JUDGE HEADLINE STOP & CLICK APPEAL ONLY) ===\n"
            "(No body text shown in this title-stage preview; judge purely whether this headline stops your scroll and earns a click.)"
        )
    elif body:
        shared_parts.append(f"\n=== REMAINDER OF POST (ONLY READ IF YOU STOPPED) ===\n{body}")

    persona_parts = [
        f"PERSONA CARD ({persona.persona_id} | {persona.archetype}):",
        f"Context: {persona.platform_context} | Role: {persona.role} ({persona.years_exp} yrs exp)",
        f'Self-Report: "{persona.self_report}"',
        f"Attention Budget: {persona.attention_budget}",
        f"Temperament: {persona.action_temperament}",
        f"Pet Peeve: {persona.pet_peeve}",
        f"Conversion Bar: {persona.conversion_bar}",
    ]
    return "\n".join(shared_parts), "\n".join(persona_parts)


def build_persona_user_prompt(
    persona: Persona,
    text: str,
    signals: dict[str, Any],
    *,
    quoted_text: str = "",
    title_only: bool = False,
) -> str:
    """Build user prompt with shared post content FIRST for prefix-cache reuse across personas."""
    shared, card = build_persona_prompt_parts(
        persona, text, signals, quoted_text=quoted_text, title_only=title_only
    )
    return f"{shared}\n\n{card}"


CallFn = Callable[..., Awaitable[tuple[dict[str, Any] | None, float]]]


async def _http_post_json(
    session: Any,
    url: str,
    payload: dict[str, Any],
    headers: dict[str, str],
    timeout_s: float = 45.0,
) -> tuple[int, str, dict[str, str]]:
    if session is not None and aiohttp is not None:
        async with session.post(
            url,
            json=payload,
            headers=headers,
            timeout=aiohttp.ClientTimeout(total=timeout_s, connect=10),
        ) as resp:
            raw = await resp.text()
            hdrs = {k.lower(): v for k, v in resp.headers.items()}
            return resp.status, raw, hdrs

    def _sync_req() -> tuple[int, str, dict[str, str]]:
        req = urllib.request.Request(
            url,
            data=json.dumps(payload).encode("utf-8"),
            headers=headers,
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=timeout_s) as r:  # noqa: S310
                return int(r.status), r.read().decode("utf-8", errors="replace"), {k.lower(): v for k, v in r.headers.items()}
        except urllib.error.HTTPError as he:
            body = he.read().decode("utf-8", errors="replace")
            return int(he.code), body, {k.lower(): v for k, v in (he.headers or {}).items()}

    return await asyncio.to_thread(_sync_req)


_DEFAULT_HTTP_POST_JSON = _http_post_json
_JEV_SYSTEM_ONE_URL = "https://openrouter.ai/api/v1/systemone"
_JEV_MODEL_ID = "typesafe/jev-1.14"
DISTRIBUTION_GATE_DROP_THRESHOLD = 0.31


async def default_openrouter_call(
    *,
    session: Any,
    limiter: AIMDLimiter,
    guard: SpendGuard,
    api_key: str,
    model: str,
    system_prompt: str,
    user_prompt: str,
    max_tokens: int,
    session_key: str,
    temperature: float = DEFAULT_TEMPERATURE,
    seed: int | None = None,
    shared_prefix: str = "",
    or_preset: str = "speed_fp8",
    shard_strip_fields: set[str] | None = None,
    retry_on_truncation: bool = True,
) -> tuple[dict[str, Any] | None, float]:
    """Execute one OpenRouter call with SpendGuard, AIMD backoff, 400/404 shard strip, multipart cache_control, and length-truncation auto-retry."""
    spec = parse_model_spec(model)
    strip_fields: set[str] = shard_strip_fields if shard_strip_fields is not None else set()
    eff_provider = resolve_openrouter_provider(spec.model, spec.family, preset=or_preset)

    async def _attempt_once(cur_max_tokens: int) -> tuple[dict[str, Any] | None, float, str, bool]:
        """Returns (parsed_obj, cost, finish_reason, http_ok)."""
        est_in = int((len(system_prompt) + len(shared_prefix) + len(user_prompt)) / 3.2) + 80
        for attempt in range(5):
            await limiter.acquire()
            est = guard.estimate_cost(est_in, cur_max_tokens)
            if not await guard.try_reserve(est):
                await limiter.release(throttle=False, ok=False)
                return None, 0.0, "", False
            throttle = False
            ok_call = False
            backoff = 0.5
            try:
                messages = build_cache_aware_messages(
                    system_prompt,
                    shared_prefix,
                    user_prompt,
                    family=spec.family,
                    strip_fields=strip_fields,
                )
                payload: dict[str, Any] = {
                    "model": spec.model,
                    "messages": messages,
                    "temperature": temperature,
                    "max_tokens": cur_max_tokens,
                }
                if "reasoning" not in strip_fields:
                    payload["reasoning"] = {"effort": "none"}
                if "response_format" not in strip_fields:
                    payload["response_format"] = {"type": "json_object"}
                if session_key and "session_id" not in strip_fields:
                    payload["session_id"] = session_key
                if session_key and "prompt_cache_key" not in strip_fields:
                    payload["prompt_cache_key"] = session_key
                if eff_provider and "provider" not in strip_fields:
                    payload["provider"] = eff_provider
                if seed is not None and "seed" not in strip_fields:
                    payload["seed"] = int(seed)
                headers = {
                    "Authorization": f"Bearer {api_key}",
                    "Content-Type": "application/json",
                    "X-Title": "wind-tunnel",
                }
                status, raw, hdrs = await _http_post_json(session, OPENROUTER_URL, payload, headers)
                if status in (429, 402, 500, 502, 503, 504):
                    await guard.release(est, failed=False)
                    if status == 402 and "in_flight" not in raw.lower() and "retry-after" not in hdrs:
                        await guard.release(0.0, failed=True)
                        return None, 0.0, "", False
                    throttle = status in (429, 402)
                    ra = hdrs.get("retry-after", "")
                    backoff = float(ra) if ra.replace(".", "", 1).isdigit() else min(8.0, 0.45 * (2**attempt) + random.uniform(0.05, 0.35))
                elif status == 400:
                    await guard.release(est, failed=False)
                    newly = detect_unsupported_fields(raw) - strip_fields
                    if newly and attempt < 4:
                        strip_fields.update(newly)
                        backoff = 0.05
                    else:
                        await guard.release(0.0, failed=True)
                        return None, 0.0, "", False
                elif (
                    status == 404
                    and "provider" in payload
                    and "provider" not in strip_fields
                    and any(tok in raw.lower() for tok in ("no endpoints found", "quantization", "provider routing"))
                    and attempt < 4
                ):
                    # OpenRouter 404 from quantization/provider routing filter -> strip provider & cache per shard
                    await guard.release(est, failed=False)
                    strip_fields.add("provider")
                    backoff = 0.05
                elif status != 200:
                    await guard.release(est, failed=True)
                    return None, 0.0, "", False
                else:
                    data = json.loads(raw)
                    if "error" in data and not data.get("choices"):
                        await guard.release(est, failed=False)
                        backoff = min(6.0, 0.45 * (2**attempt) + random.uniform(0.05, 0.35))
                    else:
                        usage = data.get("usage") or {}
                        cost = float(usage.get("cost") or 0.0)
                        pt_det = usage.get("prompt_tokens_details") or {}
                        await guard.commit(
                            est,
                            cost,
                            int(usage.get("prompt_tokens") or 0),
                            int(usage.get("completion_tokens") or 0),
                            int(pt_det.get("cached_tokens") or 0),
                        )
                        first = (data.get("choices") or [{}])[0] or {}
                        finish_reason = str(first.get("finish_reason") or "")
                        content = str((first.get("message") or {}).get("content") or "")
                        ok_call = True
                        try:
                            parsed = extract_json_obj(content)
                            return parsed, cost, finish_reason, True
                        except ValueError:
                            return None, cost, finish_reason, True
            except (OSError, TimeoutError, json.JSONDecodeError, ValueError):
                await guard.release(est, failed=False)
                backoff = min(5.0, 0.35 * (2**attempt) + random.uniform(0.05, 0.25))
            finally:
                await limiter.release(throttle=throttle, ok=ok_call)
            await asyncio.sleep(backoff)

        async with guard._lock:
            guard.calls_failed += 1
        return None, 0.0, "", False

    parsed, cost, finish_reason, http_ok = await _attempt_once(max_tokens)
    total_cost = cost
    if (
        parsed is None
        and http_ok
        and retry_on_truncation
        and finish_reason.lower() == "length"
        and not guard.cap_reached
    ):
        expanded = min(4096, max(max_tokens + 256, int(max_tokens * 1.65)))
        if expanded > max_tokens:
            parsed2, cost2, finish2, http_ok2 = await _attempt_once(expanded)
            total_cost += cost2
            if parsed2 is not None:
                await guard.record_parse(ok=True, truncated=False)
                return parsed2, total_cost
            finish_reason = finish2
            http_ok = http_ok or http_ok2

    if http_ok:
        await guard.record_parse(ok=(parsed is not None), truncated=(finish_reason.lower() == "length"))
    return parsed, total_cost


def load_profile(profile_path: Path | None) -> tuple[dict[str, float], dict[str, float]]:
    if not profile_path:
        return dict(DEFAULT_ARCHETYPE_WEIGHTS), dict(DEFAULT_ALGO_WEIGHTS)
    data = json.loads(profile_path.read_text(encoding="utf-8"))
    arch_w = data.get("archetype_weights") or dict(DEFAULT_ARCHETYPE_WEIGHTS)
    algo_w = data.get("algo_weights") or dict(DEFAULT_ALGO_WEIGHTS)
    return {**DEFAULT_ARCHETYPE_WEIGHTS, **arch_w}, {**DEFAULT_ALGO_WEIGHTS, **algo_w}


def load_profile_with_memory(
    profile_path: Path | None,
) -> tuple[dict[str, float], dict[str, float], list[dict[str, Any]]]:
    """Load profile weights alongside backwards-compatible optional scoped_memory rules."""
    if not profile_path:
        return dict(DEFAULT_ARCHETYPE_WEIGHTS), dict(DEFAULT_ALGO_WEIGHTS), []
    data = json.loads(profile_path.read_text(encoding="utf-8"))
    arch_w = data.get("archetype_weights") or dict(DEFAULT_ARCHETYPE_WEIGHTS)
    algo_w = data.get("algo_weights") or dict(DEFAULT_ALGO_WEIGHTS)
    raw_mem = data.get("scoped_memory") or []
    scoped = [normalize_scoped_rule(r) for r in raw_mem if isinstance(r, dict)] if isinstance(raw_mem, list) else []
    return {**DEFAULT_ARCHETYPE_WEIGHTS, **arch_w}, {**DEFAULT_ALGO_WEIGHTS, **algo_w}, scoped


def _simulation_args(args: argparse.Namespace) -> dict[str, Any]:
    return {
        "monte_carlo": getattr(args, "monte_carlo", 0),
        "backend": getattr(args, "backend", "auto"),
        "exposure_priors": getattr(args, "exposure_priors", None),
    }


def _resolve_distribution_args(args: argparse.Namespace) -> tuple[str, int]:
    raw_gate = str(getattr(args, "distribution_gate", "off") or "off").strip().lower()
    if raw_gate not in ("off", "jev", "heuristic"):
        raise ValueError(f"Invalid --distribution-gate '{raw_gate}'; expected off, jev, or heuristic")
    ticks = max(0, min(2, int(getattr(args, "propagation_ticks", 0) or 0)))
    return raw_gate, ticks


def _resolve_eval_mode(args: argparse.Namespace, text: str, *, quoted_text: str = "") -> str:
    raw = str(getattr(args, "content_mode", "auto") or "auto").strip().lower()
    if raw and raw != "auto":
        return raw
    return infer_post_mode(
        text,
        has_media=bool(getattr(args, "has_media", False)),
        is_article=bool(getattr(args, "is_article", False)),
        quoted_text=quoted_text,
    )


async def call_jev_distribution_gate(
    archetypes: list[str],
    text: str,
    *,
    session: Any,
    api_key: str,
    guard: SpendGuard,
    post_signals: dict[str, Any],
    quoted_text: str = "",
) -> tuple[dict[str, float], str]:
    """Batch-score For-You visibility p_shown across reader archetypes via Jev System One with heuristic fallback."""
    heur_scores = {
        a: compute_heuristic_p_shown(a, text, post_signals=post_signals, quoted_text=quoted_text)
        for a in archetypes
    }
    can_call_jev = (_http_post_json is not _DEFAULT_HTTP_POST_JSON) or bool(api_key and api_key != "mock-key")
    if not archetypes or not can_call_jev or guard.cap_reached:
        return heur_scores, f"jev:{_JEV_MODEL_ID}->heuristic_fallback"

    # Keep the shared post prefix strictly immutable first so System One prefix cache hits across archetypes.
    shared_state = f"=== DRAFT POST ===\n{text[:1600]}"
    if quoted_text:
        shared_state += f"\n\n=== QUOTED POST ===\n{quoted_text[:450]}"
    headers = {"Content-Type": "application/json", "X-Title": "wind-tunnel"}
    if api_key and api_key != "mock-key":
        headers["Authorization"] = f"Bearer {api_key}"

    async def _score_one(arch: str) -> tuple[str, float | None]:
        spec = ARCHETYPE_SPECS.get(arch, {})
        arch_card = (
            f"=== READER ARCHETYPE ({arch}) ===\n"
            f"Label: {spec.get('label', arch)}\n"
            f"Context: {'; '.join(spec.get('contexts', [])[:2])}\n"
            f"Conversion Bar: {'; '.join(spec.get('bars', [])[:1])}"
        )
        payload = {
            "model": _JEV_MODEL_ID,
            "state": f"{shared_state}\n\n{arch_card}",
            "questions": {
                "in_feed": {
                    "type": "noul",
                    "question": "Would X's For-You ranker surface this post to this reader archetype?",
                },
                "relevance": {
                    "type": "score",
                    "question": "Algorithmic relevance and engagement probability in this archetype's For-You feed.",
                    "anchors": ["very low", "low", "medium", "high", "very high"],
                },
            },
        }
        est = max(0.00001, (len(shared_state) + len(arch_card)) / 4000.0 * 0.000042)
        if not await guard.try_reserve(est):
            return arch, None
        try:
            status, raw_body, _ = await _http_post_json(session, _JEV_SYSTEM_ONE_URL, payload, headers, timeout_s=20.0)
            if status != 200:
                await guard.release(est, failed=True)
                await guard.record_parse(ok=False)
                return arch, None
            data = json.loads(raw_body)
            usage = data.get("usage") or {}
            actual_cost = usage.get("cost")
            in_tok = int(usage.get("input_tokens") or usage.get("prompt_tokens") or 0)
            out_tok = int(usage.get("output_tokens") or usage.get("completion_tokens") or 0)
            await guard.commit(
                est,
                float(actual_cost) if actual_cost is not None else est,
                in_tok,
                out_tok,
            )
            ans = data.get("answers") if isinstance(data.get("answers"), dict) else data
            noul_val: float | None = None
            score_val: float | None = None
            if isinstance(ans, dict):
                if isinstance(ans.get("in_feed"), dict) and "noul" in ans["in_feed"]:
                    noul_val = max(0.0, min(1.0, float(ans["in_feed"]["noul"])))
                elif isinstance(ans.get("relevant"), dict) and "noul" in ans["relevant"]:
                    noul_val = max(0.0, min(1.0, float(ans["relevant"]["noul"])))
                elif isinstance(ans.get("p_shown"), (int, float)):
                    noul_val = max(0.0, min(1.0, float(ans["p_shown"])))
                rel_obj = ans.get("relevance")
                if isinstance(rel_obj, dict) and "score" in rel_obj:
                    raw_s = float(rel_obj["score"])
                    score_val = max(0.0, min(1.0, raw_s / 4.0 if raw_s > 1.0 else raw_s))
                elif isinstance(rel_obj, (int, float)):
                    raw_s = float(rel_obj)
                    score_val = max(0.0, min(1.0, raw_s / 4.0 if raw_s > 1.0 else raw_s))
            parsed_p: float | None = None
            if noul_val is not None and score_val is not None:
                parsed_p = round(0.45 * noul_val + 0.55 * score_val, 4)
            elif score_val is not None:
                parsed_p = round(score_val, 4)
            elif noul_val is not None:
                parsed_p = round(noul_val, 4)
            await guard.record_parse(ok=(parsed_p is not None))
            return arch, parsed_p
        except Exception:
            await guard.release(est, failed=True)
            await guard.record_parse(ok=False)
            return arch, None

    pairs = await asyncio.gather(*(_score_one(a) for a in archetypes))
    out: dict[str, float] = {}
    used_fallback = False
    for arch, val in pairs:
        if val is None:
            used_fallback = True
            out[arch] = heur_scores[arch]
        else:
            out[arch] = val
    scorer = f"jev:{_JEV_MODEL_ID}+heuristic_fallback" if used_fallback else f"jev:{_JEV_MODEL_ID}"
    return out, scorer


async def evaluate_draft(
    text: str,
    panel: list[Persona],
    *,
    api_key: str,
    guard: SpendGuard,
    model: str = DEFAULT_MODEL,
    models: list[ModelSpec] | None = None,
    or_preset: str = "speed_fp8",
    archetype_weights: dict[str, float] | None = None,
    algo_weights: dict[str, float] | None = None,
    has_media: bool = False,
    is_article: bool = False,
    quoted_text: str = "",
    session_key: str = "wind-tunnel-v1",
    max_conc: int = 36,
    temperature: float = DEFAULT_TEMPERATURE,
    seed: int | None = None,
    title_only: bool = False,
    call_fn: CallFn | None = None,
    distribution_gate: str = "off",
    propagation_ticks: int = 0,
    monte_carlo: int = 0,
    backend: str = "auto",
    exposure_priors: dict[str, float] | None = None,
    scoped_rules: list[dict[str, Any]] | None = None,
    draft_mode: str | None = None,
) -> dict[str, Any]:
    """Run model-family-sharded 1-call prefix warmup + concurrent stratified persona evaluation on one draft."""
    signals = extract_post_signals(text, has_media=has_media, is_article=is_article, quoted_text=quoted_text)
    sys_prompt = simulator_system_prompt()
    caller = call_fn or default_openrouter_call
    model_specs = list(models) if models else [parse_model_spec(model)]
    gate_mode = str(distribution_gate or "off").strip().lower()
    if gate_mode not in ("off", "jev", "heuristic"):
        raise ValueError(f"Invalid distribution_gate '{distribution_gate}'")
    prop_ticks = max(0, min(2, int(propagation_ticks or 0)))
    resolved_mode = (
        str(draft_mode).strip().lower()
        if draft_mode and str(draft_mode).strip().lower() != "auto"
        else infer_post_mode(text, has_media=has_media, is_article=is_article, quoted_text=quoted_text)
    )

    async def _eval_persona_subset(session: Any, sub_panel: list[Persona]) -> list[dict[str, Any]]:
        shards = allocate_personas_by_model(sub_panel, model_specs)
        if not shards:
            return []

        async def _run_shard(spec: ModelSpec, shard_personas: list[Persona]) -> list[dict[str, Any]]:
            shard_lim = AIMDLimiter(
                initial=min(24, max_conc, max(1, len(shard_personas))),
                min_conc=min(4, max(1, len(shard_personas))),
                max_conc=min(MAX_CONCURRENCY_CEILING, max_conc),
            )
            shard_strip: set[str] = set()
            shard_hash = hashlib.sha1(f"{session_key}:{spec.model}".encode()).hexdigest()[:10]
            shard_session_key = session_key if len(shards) == 1 else f"{session_key}-{shard_hash}"

            async def eval_p(p: Persona) -> dict[str, Any]:
                shared_part, card_part = build_persona_prompt_parts(
                    p, text, signals, quoted_text=quoted_text, title_only=title_only
                )
                extra: dict[str, Any] = {}
                if caller is default_openrouter_call:
                    if seed is not None:
                        extra["seed"] = seed
                    extra["shared_prefix"] = shared_part
                    extra["or_preset"] = or_preset
                    extra["shard_strip_fields"] = shard_strip
                    call_user = card_part
                else:
                    call_user = f"{shared_part}\n\n{card_part}"
                raw_parsed, cost = await caller(
                    session=session,
                    limiter=shard_lim,
                    guard=guard,
                    api_key=api_key,
                    model=spec.model,
                    system_prompt=sys_prompt,
                    user_prompt=call_user,
                    max_tokens=480,
                    session_key=shard_session_key,
                    temperature=temperature,
                    **extra,
                )
                if raw_parsed is None:
                    return {
                        "persona_id": p.persona_id,
                        "archetype": p.archetype,
                        "model": spec.model,
                        "model_family": spec.family,
                        "ok": False,
                        "reaction": None,
                        "cost": cost,
                    }
                return {
                    "persona_id": p.persona_id,
                    "archetype": p.archetype,
                    "model": spec.model,
                    "model_family": spec.family,
                    "ok": True,
                    "reaction": validate_reaction(raw_parsed),
                    "cost": cost,
                }

            # 1-call prefix warmup per model family shard before releasing the remaining wave
            first = await eval_p(shard_personas[0])
            rest = await asyncio.gather(*(eval_p(p) for p in shard_personas[1:]))
            return [first, *rest]

        shard_lists = await asyncio.gather(*(_run_shard(spec, sp) for spec, sp in shards))
        merged: list[dict[str, Any]] = []
        for sl in shard_lists:
            merged.extend(sl)
        return merged

    p_shown_t0: dict[str, float] | None = None
    p_shown_final: dict[str, float] | None = None
    gate_metrics: dict[str, float] | None = None
    gate_scorer = "off"

    async def run_all(session: Any) -> list[dict[str, Any]]:
        nonlocal p_shown_t0, p_shown_final, gate_metrics, gate_scorer
        if gate_mode == "off" and not exposure_priors:
            return await _eval_persona_subset(session, panel)

        panel_archs = list(dict.fromkeys(p.archetype for p in panel))
        if exposure_priors:
            p_shown_t0 = {a: min(1.0, max(0.0, float(x))) for a, x in exposure_priors.items()}
            gate_scorer = "priors"
        elif gate_mode == "jev":
            p_shown_t0, gate_scorer = await call_jev_distribution_gate(
                panel_archs,
                text,
                session=session,
                api_key=api_key,
                guard=guard,
                post_signals=signals,
                quoted_text=quoted_text,
            )
        else:
            p_shown_t0 = {
                a: compute_heuristic_p_shown(a, text, post_signals=signals, quoted_text=quoted_text)
                for a in panel_archs
            }
            gate_scorer = "heuristic"

        active_archs = {a for a, pv in p_shown_t0.items() if pv >= DISTRIBUTION_GATE_DROP_THRESHOLD}
        if not active_archs and p_shown_t0:
            active_archs = {max(p_shown_t0, key=lambda a: p_shown_t0[a])}

        evaluated_archs = set(active_archs)
        sub_t0 = [p for p in panel if p.archetype in active_archs]
        accum = await _eval_persona_subset(session, sub_t0)

        p_cur = dict(p_shown_t0)
        for _tick in range(prop_ticks):
            eng_sig = compute_archetype_engagement_signal(accum)
            p_cur = propagate_distribution_ticks(p_cur, eng_sig, ticks=1)
            bridged_archs = {
                a for a, pv in p_cur.items()
                if a not in evaluated_archs and pv >= DISTRIBUTION_GATE_DROP_THRESHOLD
            }
            if bridged_archs and not guard.cap_reached:
                sub_bridge = [p for p in panel if p.archetype in bridged_archs]
                if sub_bridge:
                    accum.extend(await _eval_persona_subset(session, sub_bridge))
                evaluated_archs |= bridged_archs

        p_shown_final = p_cur
        gate_metrics = compute_distribution_gate_metrics(
            p_shown_t0,
            p_shown_final,
            archetype_weights=archetype_weights,
        )
        return accum

    need_session = (call_fn is None or gate_mode == "jev") and aiohttp is not None
    if need_session:
        shards_est = max(1, len(model_specs))
        connector = aiohttp.TCPConnector(limit=min(128, max_conc * shards_est + 16))
        async with aiohttp.ClientSession(connector=connector) as session:
            results = await run_all(session)
    else:
        results = await run_all(None)

    agg = aggregate_post_reactions(
        results,
        post_signals=signals,
        archetype_weights=archetype_weights,
        exposure_by_archetype=p_shown_final,
        scoped_rules=scoped_rules,
        draft_mode=resolved_mode,
    )
    scores = compute_x_algo_score(
        agg,
        algo_weights=algo_weights,
        include_struct=True,
        effective_reach=gate_metrics["effective_reach"] if gate_metrics is not None else None,
    )
    disagreement = compute_family_disagreement(
        results,
        aggregate_fn=aggregate_post_reactions,
        score_fn=compute_x_algo_score,
        post_signals=signals,
        archetype_weights=archetype_weights,
        algo_weights=algo_weights,
    )

    # Top triggers & dunks
    valid_rows = [r for r in results if r["ok"] and r["reaction"]]
    scroll_triggers = Counter(
        r["reaction"]["trigger_line"]
        for r in valid_rows
        if r["reaction"]["three_sec_decision"] == "scroll_past"
    )
    dunks = [
        {
            "persona_id": r["persona_id"],
            "archetype": r["archetype"],
            "model_family": r.get("model_family", ""),
            "tag": r["reaction"]["reaction_tag"],
            "trigger_line": r["reaction"]["trigger_line"],
            "comment": r["reaction"]["dunk_or_reply_text"] or r["reaction"]["internal_monologue"],
        }
        for r in valid_rows
        if r["reaction"]["reaction_tag"] in ("cringe_dunk", "skeptical_reply", "debate_quote")
    ]
    per_arch: dict[str, dict[str, float]] = {}
    for arch in ARCHETYPE_SPECS:
        rows_a = [r["reaction"] for r in valid_rows if r["archetype"] == arch]
        if not rows_a:
            continue
        per_arch[arch] = {
            "n": float(len(rows_a)),
            "stop_rate": round(sum(1 for x in rows_a if x["three_sec_decision"] == "stop_reading") / len(rows_a), 3),
            "p_bookmark": round(sum(x["p_bookmark"] for x in rows_a) / len(rows_a), 3),
            "p_dunk": round(sum(x["p_quote_dunk"] for x in rows_a) / len(rows_a), 3),
        }

    parse_telemetry = {
        "http_completed": guard.http_completed,
        "parse_ok": guard.parse_ok,
        "parse_failed": guard.parse_failed,
        "parse_ok_rate": guard.parse_ok_rate,
        "truncated_calls": guard.truncated_calls,
    }
    metrics_out: dict[str, Any] = {**agg, **scores}
    if gate_metrics is not None:
        metrics_out.update(gate_metrics)
    conv_diag = compute_conversion_efficiency(metrics_out, post_signals=signals)

    out_dict: dict[str, Any] = {
        "metrics": metrics_out,
        "conversion_diagnostics": conv_diag,
        "models": [s.model for s in model_specs],
        "inter_model_disagreement": disagreement,
        "parse_telemetry": parse_telemetry,
        "signals": signals,
        "top_scroll_triggers": [{"line": ln, "count": c} for ln, c in scroll_triggers.most_common(6)],
        "sample_dunks_and_replies": dunks[:10],
        "per_archetype": per_arch,
        "raw_results": results,
    }
    if gate_metrics is not None and p_shown_t0 is not None and p_shown_final is not None:
        evaluated_ids = {r.get("persona_id") for r in results}
        out_dict["distribution_gate"] = {
            "mode": gate_mode,
            "scorer": gate_scorer,
            "propagation_ticks": prop_ticks,
            "drop_threshold": DISTRIBUTION_GATE_DROP_THRESHOLD,
            "evaluated_personas": len(evaluated_ids),
            "dropped_personas_skipped": max(0, len(panel) - len(evaluated_ids)),
            "p_shown_t0": p_shown_t0,
            "p_shown_final": p_shown_final,
            **gate_metrics,
        }
        if monte_carlo > 0:
            summary = monte_carlo_cascade(
                p_shown_t0, compute_archetype_engagement_signal(results), archetype_weights,
                ticks=prop_ticks, n_simulations=monte_carlo, seed=seed if seed is not None else 20261208,
                backend=backend,
            )
            out_dict["distribution_gate"]["monte_carlo"] = metrics_out["monte_carlo"] = summary
    if scoped_rules:
        applied_summaries = summarize_scoped_rules_for_mode(scoped_rules, mode=resolved_mode)
        if applied_summaries:
            out_dict["applied_scoped_rules"] = applied_summaries
    return out_dict


def _has_quote_resummary_overlap(draft: str, quoted_text: str) -> bool:
    """Flag Mode-A quote replies that open by restating stats/noun phrases from the quoted tweet."""
    if not quoted_text.strip() or not draft.strip():
        return False
    first_sent = re.split(r"(?<=[.!?])\s+|\n", draft.strip(), maxsplit=1)[0]
    q_nums = set(re.findall(r"(?:\$?\d+(?:[.,]\d+)?%?[cCkKmM]?)", quoted_text))
    d_nums = set(re.findall(r"(?:\$?\d+(?:[.,]\d+)?%?[cCkKmM]?)", first_sent))
    if len(q_nums & d_nums) >= 2:
        return True
    stop = {"the", "and", "for", "with", "that", "this", "from", "your", "have", "about", "what", "when", "they", "their"}
    q_words = {w for w in re.findall(r"[a-z]{5,}", quoted_text.lower()) if w not in stop}
    d_words = {w for w in re.findall(r"[a-z]{5,}", first_sent.lower()) if w not in stop}
    return len(q_words & d_words) >= 5


def detect_goodhart_flags(
    text: str,
    *,
    fmt: str = "auto",
    has_quoted: bool = False,
    quoted_text: str = "",
    has_media: bool = False,
) -> list[str]:
    """Detect template-convergence clichés and Mode-A (short post / quote) AI-smell patterns.

    Mode A (`quote`, `post` without `# ` title or `---` thread dividers) strictly blocks
    numbered/bullet checklists, colon-openers, didactic openers, aphorism closers, quote
    re-summaries, length bloat (>280c / >320c with media), and disembodied jargon walls.
    Mode B (`thread`, `article`, `long_post`) permits structured lists/tables while still
    blocking formulaic cliché openers/closers and number-stuffed headlines.
    """
    _, core, _ = split_editorial_wrappers(text)
    clean = core.strip()
    if not clean:
        return []
    flags: list[str] = []
    lines = [ln.strip() for ln in clean.splitlines() if ln.strip()]
    has_h1 = bool(lines and lines[0].startswith("# "))
    is_thread_like = (not has_h1) and bool(_THREAD_DIV_RE.search(clean))
    eff_fmt = fmt.strip().lower() if fmt else "auto"
    if eff_fmt == "auto":
        if has_quoted or bool(quoted_text.strip()):
            eff_fmt = "quote"
        elif has_h1 or len(clean) >= 1500:
            eff_fmt = "article"
        elif is_thread_like:
            eff_fmt = "thread"
        else:
            eff_fmt = "post"

    first_prose = ""
    if lines:
        if has_h1:
            title = lines[0][2:].strip()
            num_tokens = re.findall(r"(?:\$?\d+(?:[.,]\d+)?%?|\b[Nn]=\d+\b)", title)
            if len(num_tokens) > 3:
                flags.append(f"number_stuffed_title ({len(num_tokens)} numbers in headline)")
            for ln in lines[1:]:
                if not ln.startswith("#") and not _THREAD_DIV_RE.match(ln):
                    first_prose = ln
                    break
        else:
            first_prose = lines[0]

    for label, pat in _GOODHART_PATTERNS:
        target = first_prose if "opener" in label else clean
        if target and pat.search(target):
            flags.append(label)

    # Mode A deterministic AI-smell detectors (quote / short standalone post)
    if eff_fmt in MODE_A_FORMATS:
        for label, pat in _MODE_A_AI_PATTERNS:
            target = first_prose if label == "didactic_opener" else clean
            if target and pat.search(target) and label not in flags:
                flags.append(label)
        char_cap = 320 if has_media else 280
        if len(clean) > char_cap:
            flags.append(f"mode_a_overlength_gt_{char_cap}c ({len(clean)}c)")
        if quoted_text and _has_quote_resummary_overlap(clean, quoted_text):
            flags.append("quote_resummary_overlap")
        words = re.findall(r"[a-z]+(?:'[a-z]+)?", clean.lower())
        n_w = len(words)
        if n_w >= 18:
            fp = sum(1 for w in words if w in _FIRST_PERSON_SET)
            jarg = sum(1 for w in words if w in _TECH_JARGON_SET)
            glue = sum(1 for w in words if w in _CONVERSATIONAL_GLUE_SET)
            jarg_rate = 100.0 * jarg / n_w
            glue_rate = 100.0 * glue / n_w
            if n_w >= 25 and fp == 0:
                flags.append("zero_first_person_disembodied_voice")
            if jarg_rate > 4.5 and glue_rate < 1.0:
                flags.append(f"jargon_wall_zero_glue (jargon={jarg_rate:.1f}/100w, glue={glue_rate:.1f}/100w)")
    return flags


def discover_lint_x_path() -> Path | None:
    """Locate sibling x/scripts/lint_x.py if installed next to this skill."""
    candidate = SCRIPT_DIR.parent.parent / "x" / "scripts" / "lint_x.py"
    return candidate if candidate.is_file() else None


def resolve_auto_lint_cmd(text: str, *, is_article: bool = False) -> str | None:
    """Build a default lint_x.py command for the draft format if sibling skill exists."""
    lx = discover_lint_x_path()
    if not lx:
        return None
    fmt = detect_draft_format(text, is_article=is_article)
    _, core, _ = split_editorial_wrappers(text)
    if fmt == "article":
        mode_flags = "--mode article"
    elif fmt == "thread":
        mode_flags = "--mode thread"
    elif len(core.strip()) > 280:
        mode_flags = "--mode post --long"
    else:
        mode_flags = "--mode post"
    return f"{shlex.quote(sys.executable)} {shlex.quote(str(lx))} {mode_flags}"


def _parse_single_gate_output(
    cmd_idx: int,
    returncode: int,
    stdout: str,
    stderr: str,
    *,
    strict_lint: bool,
) -> tuple[bool, int, int, str]:
    """Parse one gate command's exit code, JSON payload (if any), and fail/warn counts."""
    raw_out = (stdout + "\n" + stderr).strip()
    stripped_stdout = stdout.strip()
    if stripped_stdout.startswith("{"):
        try:
            obj = json.loads(stripped_stdout)
            if isinstance(obj, dict) and ("ok" in obj or "fails" in obj or "warns" in obj):
                fails = [str(x) for x in (obj.get("fails") or [])]
                warns = [str(x) for x in (obj.get("warns") or [])]
                fail_cnt = len(fails) if fails else (1 if (returncode != 0 or obj.get("ok") is False) else 0)
                warn_cnt = len(warns)
                lines = [f"[gate {cmd_idx}] ok={fail_cnt == 0} fails={fail_cnt} warns={warn_cnt}"]
                lines.extend(f"FAIL: {f}" for f in fails[:8])
                lines.extend(f"WARN: {w}" for w in warns[:8])
                ok = (fail_cnt == 0) and (not strict_lint or warn_cnt == 0)
                return ok, fail_cnt, warn_cnt, "\n".join(lines)[:1500]
        except json.JSONDecodeError:
            pass
    warn_hits = _LINT_WARN_RE.findall(raw_out)
    fail_hits = _LINT_FAIL_RE.findall(raw_out)
    fail_cnt = len(fail_hits) if fail_hits else (1 if returncode != 0 else 0)
    warn_cnt = len(warn_hits)
    ok = (fail_cnt == 0) and (not strict_lint or warn_cnt == 0)
    return ok, fail_cnt, warn_cnt, raw_out[:1500]


def _gate_input_text(cmd: str, draft_text: str) -> str:
    """Normalize wrapper metadata when invoking prose linters (`lint_x`), keeping full text for OPSEC/other gates."""
    cmd_low = cmd.lower()
    if "lint_x" not in cmd_low:
        return draft_text
    _, core, _ = split_editorial_wrappers(draft_text)
    if len(_MD_POST_HDR_RE.findall(core)) >= 2:
        posts = split_thread_posts(core)
        if len(posts) >= 2:
            return "\n---\n".join(posts)
    return core.strip() or draft_text


def run_gate_commands_detailed(
    gate_cmds: list[str],
    draft_text: str,
    *,
    strict_lint: bool = False,
) -> tuple[bool, int, int, str]:
    """Run deterministic gate commands and return (all_ok, total_fails, total_warns, msg)."""
    cmds = [c.strip() for c in gate_cmds if c and c.strip()]
    if not cmds:
        return True, 0, 0, ""
    all_ok = True
    total_fails = 0
    total_warns = 0
    outputs: list[str] = []
    tmp_paths: list[Path] = []
    written: dict[str, Path] = {}
    try:
        for idx, cmd in enumerate(cmds, start=1):
            gate_txt = _gate_input_text(cmd, draft_text)
            if gate_txt not in written:
                with tempfile.NamedTemporaryFile("w", suffix=".md", delete=False, encoding="utf-8") as tf:
                    tf.write(gate_txt)
                    p = Path(tf.name)
                written[gate_txt] = p
                tmp_paths.append(p)
            parts = shlex.split(cmd) + [str(written[gate_txt])]
            proc = subprocess.run(parts, capture_output=True, text=True, timeout=30, check=False)
            ok, f_cnt, w_cnt, msg = _parse_single_gate_output(
                idx, proc.returncode, proc.stdout, proc.stderr, strict_lint=strict_lint
            )
            total_fails += f_cnt
            total_warns += w_cnt
            if not ok:
                all_ok = False
            if msg:
                outputs.append(msg)
        return all_ok, total_fails, total_warns, "\n".join(outputs)[:2400]
    finally:
        for p in tmp_paths:
            p.unlink(missing_ok=True)


def run_gate_commands(
    gate_cmds: list[str],
    draft_text: str,
    *,
    strict_lint: bool = False,
) -> tuple[bool, str]:
    """Run one or more external deterministic gate commands against a temp draft file."""
    ok, _, _, msg = run_gate_commands_detailed(gate_cmds, draft_text, strict_lint=strict_lint)
    return ok, msg


def run_lint_command(
    lint_cmd: str,
    draft_text: str,
    *,
    strict_lint: bool = False,
) -> tuple[bool, str]:
    """Run optional external lint command against a temp draft file."""
    return run_gate_commands([lint_cmd], draft_text, strict_lint=strict_lint)


def split_frontmatter(text: str) -> tuple[str, str]:
    """Separate optional leading YAML frontmatter (`---\\n...\\n---`) from body text."""
    lines = text.splitlines(keepends=True)
    if lines and _THREAD_DIV_RE.match(lines[0]):
        for idx in range(1, min(len(lines), 40)):
            if _THREAD_DIV_RE.match(lines[idx]):
                return "".join(lines[: idx + 1]), "".join(lines[idx + 1 :]).lstrip("\n")
    return "", text


def parse_frontmatter_fields(text: str) -> dict[str, str]:
    """Extract lowercase scalar key/value pairs from leading YAML frontmatter."""
    fm, _ = split_frontmatter(text)
    fields: dict[str, str] = {}
    if not fm:
        return fields
    for ln in fm.splitlines():
        if _THREAD_DIV_RE.match(ln) or ":" not in ln:
            continue
        k, v = ln.split(":", 1)
        k_clean = k.strip().lower()
        v_clean = v.strip().strip('"').strip("'").lower()
        if k_clean and v_clean:
            fields[k_clean] = v_clean
    return fields


def split_trailing_brief(body: str) -> tuple[str, str]:
    """Separate optional trailing author brief/notes section (`---\\n## Story brief...`) from core body."""
    m = _TRAILING_BRIEF_RE.search(body)
    if not m:
        return body, ""
    return body[: m.start()].rstrip(), m.group(0).lstrip("\n")


def split_editorial_wrappers(text: str) -> tuple[str, str, str]:
    """Return (leading_frontmatter, core_publishable_body, trailing_brief_block)."""
    fm, body = split_frontmatter(text)
    core, brief = split_trailing_brief(body)
    return fm, core, brief


def _reassemble_wrappers(fm: str, core: str, brief: str) -> str:
    """Reattach preserved frontmatter prefix and trailing brief block onto mutated core prose."""
    out = core.strip()
    if fm.strip():
        sep = "\n\n" if out and not fm.endswith("\n\n") else "\n"
        out = f"{fm.rstrip()}{sep}{out}" if out else fm.strip()
    if brief.strip():
        out = f"{out.rstrip()}\n\n{brief.strip()}" if out else brief.strip()
    return out


def split_thread_posts(text: str) -> list[str]:
    """Split a thread draft on `---` dividers or `## Post N` headings, ignoring wrappers."""
    _, core, _ = split_editorial_wrappers(text)
    md_matches = list(_MD_POST_HDR_RE.finditer(core))
    if len(md_matches) >= 2:
        posts: list[str] = []
        for idx, m in enumerate(md_matches):
            end = md_matches[idx + 1].start() if idx + 1 < len(md_matches) else len(core)
            sec = core[m.end() : end]
            fenced = _FENCE_BODY_RE.search(sec)
            if fenced:
                posts.append(fenced.group(1).strip())
            else:
                cleaned_lines = [ln for ln in sec.splitlines() if not ln.strip().lower().startswith("attach:")]
                post_txt = "\n".join(cleaned_lines).strip()
                if post_txt:
                    posts.append(post_txt)
        return [p for p in posts if p]
    if not re.search(r"^\s*-{3,}\s*$", core, re.MULTILINE):
        return [core.strip()] if core.strip() else []
    return [p.strip() for p in re.split(r"(?m)^[ \t]*-{3,}[ \t]*$", core) if p.strip()]


def slice_stage_parts(stage: str, draft_text: str) -> tuple[str, str, str]:
    """Split draft_text into (locked_prefix, mutable_slice, locked_suffix) for a stage."""
    fm, core, brief = split_editorial_wrappers(draft_text)
    clean_body = core.strip()
    if stage == "title":
        lines = clean_body.splitlines()
        for idx, ln in enumerate(lines):
            if ln.strip():
                rest = "\n".join(lines[idx + 1 :]).lstrip("\n")
                return fm, ln.strip(), rest
        return fm, "", ""

    if stage == "hook":
        lines = clean_body.splitlines()
        title_line = ""
        rest_start = 0
        for idx, ln in enumerate(lines):
            if ln.strip():
                if ln.lstrip().startswith("# "):
                    title_line = ln.strip()
                    rest_start = idx + 1
                break
        after_title = "\n".join(lines[rest_start:]).strip()
        m_h2 = re.search(r"(?m)^##\s+", after_title)
        if m_h2:
            hook_slice = after_title[: m_h2.start()].strip()
            suffix = after_title[m_h2.start() :].strip()
        else:
            paras = [p.strip() for p in re.split(r"\n\s*\n", after_title) if p.strip()]
            hook_paras: list[str] = []
            wcount = 0
            for p in paras:
                if hook_paras and (len(hook_paras) >= 3 or wcount >= 120):
                    break
                hook_paras.append(p)
                wcount += len(p.split())
            hook_slice = "\n\n".join(hook_paras)
            suffix = "\n\n".join(paras[len(hook_paras) :])
        prefix = f"{fm}{title_line}".strip()
        return prefix, hook_slice, suffix

    if stage == "lead":
        posts = split_thread_posts(draft_text)
        if len(posts) >= 2:
            return fm.strip(), posts[0], "\n---\n".join(posts[1:])
        return fm.strip(), clean_body, ""

    if stage == "thread":
        posts = split_thread_posts(draft_text)
        if len(posts) >= 2:
            prefix = f"{fm}{posts[0]}".strip()
            return prefix, "\n---\n".join(posts[1:]), ""
        return fm.strip(), clean_body, ""

    return fm.strip(), clean_body, brief.strip()


def stitch_stage_candidate(stage: str, raw_candidate: str, original_text: str) -> str:
    """Deterministically reassemble a stage-mutated candidate onto locked draft sections and wrappers."""
    cand = raw_candidate.strip()
    if not cand:
        return ""
    fm, _, brief = split_editorial_wrappers(original_text)
    prefix, _, suffix = slice_stage_parts(stage, original_text)

    if stage == "title":
        cand_lines = [ln.strip() for ln in cand.splitlines() if ln.strip()]
        title_cand = cand_lines[0] if cand_lines else cand
        for ln in cand_lines:
            if ln.startswith("# "):
                title_cand = ln
                break
        title_clean = "# " + title_cand.lstrip("#").strip()
        parts = [p for p in (prefix.strip(), title_clean, suffix.strip()) if p]
        if prefix.strip() and len(parts) == 3:
            core_out = f"{prefix.strip()}\n{title_clean}\n\n{suffix.strip()}".strip()
        else:
            core_out = "\n\n".join(parts).strip()
        return f"{core_out}\n\n{brief.strip()}" if brief.strip() else core_out

    if stage == "hook":
        _, cand_core, _ = split_editorial_wrappers(cand)
        cand_body = cand_core
        if prefix:
            first_line = cand_core.splitlines()[0].strip() if cand_core.splitlines() else ""
            if first_line.lstrip().startswith("# "):
                cand_body = "\n".join(cand_core.splitlines()[1:]).strip()
            if suffix and suffix.splitlines()[0].strip().startswith("## "):
                m_h2 = re.search(r"(?m)^##\s+", cand_body)
                if m_h2:
                    cand_body = cand_body[: m_h2.start()].strip()
        parts = [p for p in (prefix.strip(), cand_body.strip(), suffix.strip()) if p]
        core_out = "\n\n".join(parts).strip()
        return f"{core_out}\n\n{brief.strip()}" if brief.strip() else core_out

    if stage == "lead":
        posts = split_thread_posts(cand)
        lead = posts[0] if posts else cand
        lead_block = f"{prefix.strip()}\n{lead}".strip() if prefix.strip() else lead
        core_out = f"{lead_block}\n---\n{suffix.strip()}" if suffix.strip() else lead_block
        return f"{core_out}\n\n{brief.strip()}" if brief.strip() else core_out

    if stage == "thread":
        posts = split_thread_posts(cand)
        if prefix:
            prefix_lead = split_thread_posts(prefix)[-1] if split_thread_posts(prefix) else prefix.strip()
            if posts and posts[0].strip() == prefix_lead.strip() and len(posts) >= 2:
                rest_block = "\n---\n".join(posts[1:])
            else:
                rest_block = "\n---\n".join(posts) if posts else cand
            core_out = f"{prefix.strip()}\n---\n{rest_block.strip()}".strip()
        else:
            core_out = cand
        return f"{core_out}\n\n{brief.strip()}" if brief.strip() else core_out

    _, cand_core, _ = split_editorial_wrappers(cand)
    return _reassemble_wrappers(fm, cand_core, brief)


def stage_eval_text(stage: str, full_text: str) -> tuple[str, bool]:
    """Return the text slice evaluated during a stage and whether it is a title-only preview."""
    if stage == "title" and len(full_text) > 500:
        _, title_line, _ = slice_stage_parts("title", full_text)
        return title_line, True
    if stage == "hook" and len(full_text) > 900:
        prefix, hook_slice, _ = slice_stage_parts("hook", full_text)
        return f"{prefix}\n\n{hook_slice}".strip(), False
    if stage == "lead":
        _, lead_slice, _ = slice_stage_parts("lead", full_text)
        return lead_slice, False
    fm, core, brief = split_editorial_wrappers(full_text)
    if brief:
        return f"{fm}{core}".strip(), False
    return full_text, False


async def generate_rewrites(
    stage: str,
    draft_text: str,
    eval_summary: dict[str, Any],
    *,
    lint_feedback: str,
    red_team_feedback: str = "",
    api_key: str,
    guard: SpendGuard,
    model: str,
    caller: CallFn,
    n_candidates: int = 2,
    is_article: bool = False,
    lint_cmd: str = "",
    lock_title_hook: bool = False,
    retry_reason: str = "",
    voice_mode: str = "",
    draft_format: str = "post",
    has_media: bool = False,
    quoted_text: str = "",
    plateau_flush: bool = False,
    scoped_hints: list[dict[str, Any]] | None = None,
) -> list[str]:
    """Generate targeted stage-specific candidate rewrites using simulator triggers and stitch cleanly."""
    triggers = "\n".join(f"- ({t['count']}x) {t['line']}" for t in eval_summary.get("top_scroll_triggers", [])[:5])
    dunks = "\n".join(f"- [{d['archetype']}] {d['comment']} (on: {d['trigger_line']})" for d in eval_summary.get("sample_dunks_and_replies", [])[:5])
    goodhart_flags = detect_goodhart_flags(
        draft_text,
        fmt=draft_format,
        has_quoted=bool(quoted_text),
        quoted_text=quoted_text,
        has_media=has_media,
    )
    is_mode_a = draft_format in MODE_A_FORMATS and not is_article and not voice_mode

    prefix, mutable_slice, suffix = slice_stage_parts(stage, draft_text)
    slice_only = stage in ("title", "hook", "lead", "thread")
    fm_fields = parse_frontmatter_fields(draft_text)
    has_thread_divs = bool(re.search(r"^\s*-{3,}\s*$", mutable_slice if not slice_only else draft_text, re.MULTILINE))
    is_thread = (
        stage in ("lead", "thread")
        or draft_format == "thread"
        or fm_fields.get("format") == "thread"
        or ("thread" in (lint_cmd + " " + lint_feedback).lower())
        or (has_thread_divs and not is_article and not voice_mode and not draft_text.lstrip().startswith("# "))
    )
    is_long_article = bool(voice_mode) or is_article or draft_format == "article" or mutable_slice.lstrip().startswith("# ") or len(mutable_slice) >= 1500

    next_h2_preview = ""
    if stage == "hook" and suffix and suffix.splitlines()[0].strip().startswith("## "):
        next_lines = [ln.strip() for ln in suffix.splitlines()[:4] if ln.strip()]
        if next_lines:
            next_h2_preview = f" Avoid duplicating the `# Title` or this opening section below: `{' / '.join(next_lines[:2])[:220]}`."

    if voice_mode == "story":
        body_inst = (
            "Refine this personal story"
            + (" while keeping the opening hook intact" if lock_title_hook else "")
            + ". Preserve chronological scenes, named family/personal details, concrete sensory anchors, and a quiet, earned ending. "
            "Never add comparison tables, checklists, synthetic skeptic Q&A blocks, or '---' tweet splits."
        )
    elif voice_mode == "essay":
        body_inst = (
            "Refine this research/reflective essay"
            + (" while keeping the `# Title` and opening hook EXACTLY intact" if lock_title_hook else "")
            + ". Preserve EVERY citation tag (`[^1]`..), verbatim quote, `## Sources` list, and epistemic uncertainty caveat faithfully; "
            "improve paragraph pacing, clarify transitions, remove thesis repetition across opener/first heading, and address supported red-team qualifiers."
        )
    else:
        body_inst = (
            "Refine the draft body"
            + (" while keeping the `# Title` and opening hook EXACTLY intact" if lock_title_hook else "")
            + ". Fix every quoted skepticism/dunk trigger and every VULNERABLE_TO_DUNK claim using only verified facts, remove any duplicate tables or meta references ('my draft'), and pack one save-worthy table or checklist."
        )

    hook_voice_extra = (
        " Preserve authentic author voice without X-thread buzzwords; do NOT restate `# Title` or the `## ` opening sentence below."
        if voice_mode
        else " Open with reader stakes (`you`/`your`) + immediate concrete delta, without duplicating tables from later sections."
    )

    if is_mode_a:
        full_inst = (
            "Write a crisp, natural off-the-hip builder post/quote-reply like a real engineer typing across a desk to peers. "
            "Anchor it in earned first-person experience ('I'/'my'/'we'), surround technical facts with plain conversational glue "
            "('honestly', 'actually', 'just', 'yeah', 'pretty', 'turns out'), and stop the instant the point lands. "
            "NEVER use numbered/bullet lists, colon-openers, 'Before you...' advice, symmetrical aphorism closers ('Delete X. Keep Y.'), "
            "or cringe slang cosplay."
        )
        if quoted_text:
            full_inst += " Assume the reader ALREADY sees the quoted tweet underneath — NEVER re-summarize its headline or stats; react mid-stream from your own lived work."
    else:
        full_inst = "Rewrite the complete post to maximize 3-second scroll stop, save-worthy utility, and zero fluff or hype."

    if plateau_flush:
        full_inst = (
            "PLATEAU FLUSH-AND-FORK: The previous draft phrasing is stiff and stalled. "
            "FLUSH the previous wording and structure completely, keep ONLY the verified core facts/numbers, "
            "and invent a genuinely different, fresher angle and opening from scratch. "
            + full_inst
        )

    stage_inst = {
        "title": "Rewrite ONLY the `# Title` headline (return ONLY the single-line title string, without the body). Pair a sharp counterintuitive tension with concrete verified proof.",
        "hook": f"Rewrite ONLY the opening 1-3 hook sentences above the fold (return ONLY those opening sentences, omitting `# Title`, body sections, and markdown tables).{hook_voice_extra}{next_h2_preview}",
        "lead": "Rewrite ONLY Post 1 (the lead tweet) of this thread (<= 280 chars, self-contained above the fold, zero em-dashes or hashtags).",
        "thread": "Rewrite ONLY Posts 2..N following the locked Post 1. Preserve '---' dividers between posts, keep EVERY post <= 280 chars, answer skeptic gaps, and include a concrete artifact/checklist.",
        "body": body_inst,
        "full": full_inst,
    }.get(stage, "Rewrite the draft to fix the top scroll-past and quote-dunk triggers.")

    if not is_mode_a and voice_mode != "essay" and stage in ("body", "thread"):
        units, filler = ("posts", "beats") if stage == "thread" else ("beats", "paragraphs")
        stage_inst += (
            f" Link {units} with 'but'/'therefore' causality and prune zero-information {filler} "
            "and setups without a payoff (Chekhov)."
        )

    if stage == "title":
        fmt_constraints = "Return crisp 7-15 word headlines only (zero em-dashes, zero hashtags, max 3 numeric tokens)."
    elif stage in ("lead", "thread") or is_thread:
        split_rule = (
            " If adding proof/caveats pushes ANY tweet past 260 chars, split it cleanly into an extra '---' post (increasing post count rather than overflowing 280 chars)."
            if stage == "thread"
            else ""
        )
        fmt_constraints = (
            "Preserve exact '---' thread dividers between posts; keep EVERY individual post "
            f"<= 280 characters (zero char-limit overflow);{split_rule} zero em-dashes or hashtags; fix all lint errors and warnings."
        )
    elif is_long_article:
        fmt_constraints = (
            "Preserve complete markdown structure, headings, citations/tables/code, and empirical caveats; "
            "output the FULL revised body without summarizing, dropping `## Sources`, or clipping."
        )
        if voice_mode == "story":
            fmt_constraints += (
                " STORY STYLE: Natural literary cadence; shorter paragraphs cleanly separated by blank lines; zero em-dashes or curly quotes; "
                "DO NOT add tables, numbered checklists, FAQ bullets, or '---' tweet cards."
            )
        elif "lint_x" in lint_cmd or "fk grade" in lint_feedback.lower() or "1-sentence" in lint_feedback.lower():
            fmt_constraints += (
                " STYLE RULES: First prose paragraph <= 20 words; mix crisp standalone 1-sentence lines cleanly without breaking verbatim academic quotes; "
                "short plain words where clarity allows; P90 paragraph <= 60w; zero em-dashes or curly quotes"
                + ("; optionally include one concise summary table only if helpful." if voice_mode == "essay" else "; >= 1.5% 'you'/'your' reader address; keep one comparison table or numbered checklist.")
            )
    elif is_mode_a:
        max_c = 320 if has_media else 280
        cur_chars = len(mutable_slice.strip())
        char_hint = (
            f" STRICT MODE-A COUNT: current draft is {cur_chars} chars (MUST cut down to <= {max_c} chars — aim 140-{max_c}c)."
            if cur_chars > max_c
            else f" Keep strictly <= {max_c} chars (aim 140-{max_c}c)."
        )
        fmt_constraints = (
            f"MODE A ORGANIC TIMELINE POST: <= {max_c} chars, ZERO numbered/bullet lists, ZERO colon-openers, "
            "ZERO 'Before you...' or 'Delete X. Keep Y.' templates, ZERO em-dashes/hashtags, earned first-person ('I'/'my'/'we'), "
            f"natural conversational glue, optional dropped trailing period.{char_hint}"
        )
    else:
        max_c = 900 if ("--long" in lint_cmd or draft_format == "long_post" or len(mutable_slice) > 280) else 280
        cur_chars = len(mutable_slice.strip())
        char_hint = (
            f" STRICT COUNT: current body is {cur_chars} chars (MUST trim >= {cur_chars - max_c} chars to fit <= {max_c})."
            if cur_chars > max_c
            else ""
        )
        fmt_constraints = f"Keep single-post char limit <= {max_c} chars, zero em-dashes/hashtags, and satisfy all lint rules.{char_hint}"
    if stage == "hook" and not voice_mode and not is_mode_a and ("lint_x" in lint_cmd or "opening hook beat" in lint_feedback.lower() or "you" in lint_feedback.lower()):
        fmt_constraints += " HOOK RULES: Paragraph 1 MUST be <= 20 words, address 'you'/'your', FK Grade <= 6.0, zero em-dashes."

    # Keep token sizing high enough for body/full rewrites while keeping slice stages crisp.
    target_text_for_tokens = mutable_slice
    est_tokens = int((len(target_text_for_tokens) / 3.0) * max(1, n_candidates)) + 1400
    rewrite_max_tokens = min(16000, max(6000 if (is_long_article and not slice_only) else 3200, est_tokens))

    if voice_mode:
        voice_guard = f"EDITORIAL VOICE PRESERVATION ({voice_mode.upper()}): Respect the author's real human cadence, scenes, and epistemic honesty; NEVER flatten into generic X-thread templates or '---' Q&A cards."
    elif is_mode_a:
        voice_guard = (
            "ORGANIC BUILDER VOICE GUARD (MODE A): Sound like a real engineer typing off the hip on X — earned 'I'/'my', "
            "conversational glue, natural punctuation, zero DevRel checklists, zero colon setups, zero aphorism closers, "
            "and ZERO cringe slang cosplay (no fake 'lmao', 'bro', 'unc', or forced all-lowercase affectation)."
        )
    else:
        voice_guard = (
            "ANTI-GOODHART VOICE GUARD: Preserve the author's concrete engineering voice and structural variety. "
            "Avoid falling back into cliché templates ('Your AI ... probably', 'Ask an LLM to ...', 'You don't need to ...', "
            "'Copy this N-part loop', 'Run N checks before...') unless the source draft authentically uses that voice."
        )
    sys_p = (
        "You are a surgical technical editor optimizing an X post, quote-reply, thread, essay, or story using live Wind Tunnel audience telemetry. "
        "Keep ALL factual numbers and constraints strictly intact (never invent fake benchmarks or erase citations). "
        f"{voice_guard} "
        'Return strict JSON ONLY: {"candidates": ["<revised slice or draft 1>", ...]}'
    )

    context_blocks: list[str] = []
    if quoted_text:
        context_blocks.append(f"=== QUOTED TWEET BEING REPLIED TO (READER ALREADY SEES THIS — DO NOT RE-SUMMARIZE) ===\n{quoted_text[:500]}")
    if slice_only:
        if prefix:
            context_blocks.append(f"=== LOCKED PREFIX (READ-ONLY, DO NOT REPEAT) ===\n{prefix}")
        context_blocks.append(f"=== MUTABLE TARGET SLICE ({stage.upper()}) ===\n{mutable_slice}")
        if suffix:
            suffix_preview = suffix[:1800] + ("\n...(truncated preview)" if len(suffix) > 1800 else "")
            context_blocks.append(f"=== LOCKED FOLLOWING SECTIONS (READ-ONLY, DO NOT REPEAT) ===\n{suffix_preview}")
    else:
        context_blocks.append(f"=== CURRENT DRAFT ===\n{mutable_slice}")

    scoped_block = ""
    if scoped_hints:
        hint_lines = [
            f"- [{h.get('scope')} | {h.get('explicitness')}] {h.get('rule')}"
            for h in scoped_hints[:4]
            if h.get("rule")
        ]
        if hint_lines:
            scoped_block = "CALIBRATED SCOPED MEMORY RULES:\n" + "\n".join(hint_lines) + "\n\n"

    user_p = (
        f"STAGE: {stage.upper()} | MODE: {draft_format.upper()}\nINSTRUCTION: {stage_inst}\n"
        f"FORMAT CONSTRAINTS: {fmt_constraints}\n"
        f"CURRENT METRICS: stop_rate={eval_summary['metrics']['stop_rate']:.2%}, "
        f"p_bookmark={eval_summary['metrics']['p_bookmark']:.3f}, "
        f"p_like={eval_summary['metrics'].get('p_like', 0.0):.3f}, "
        f"p_reply={eval_summary['metrics'].get('p_reply', 0.0):.3f}, "
        f"p_copy_link={eval_summary['metrics'].get('p_share_copy_link', 0.0):.3f}, "
        f"p_ai_smell={eval_summary['metrics'].get('p_ai_smell', 0.0):.3f}, "
        f"p_dunk={eval_summary['metrics']['p_quote_dunk']:.3f}, "
        f"p_negative={eval_summary['metrics']['p_negative']:.3f}, "
        f"conversion_efficiency={eval_summary['metrics'].get('conversion_efficiency', 0.0):.3f}, "
        f"proof_density={eval_summary['metrics'].get('proof_density', 0.0):.3f}, "
        f"distribution_index={eval_summary['metrics']['distribution_index']:.1f}, "
        f"raw_score={eval_summary['metrics']['raw_score']:.3f}\n\n"
        f"TOP SCROLL-PAST TRIGGERS:\n{triggers or '(none)'}\n\n"
        f"TOP SKEPTICAL REPLIES / DUNKS:\n{dunks or '(none)'}\n\n"
        f"{scoped_block}"
        f"LINT / GATE FEEDBACK:\n{lint_feedback or 'PASS'}\n\n"
        f"RED-TEAM AUDIT:\n{red_team_feedback or '(not run)'}\n\n"
        f"ANTI-GOODHART / AI-SMELL FLAGS:\n{', '.join(goodhart_flags) if goodhart_flags else '(none)'}\n\n"
        + (f"CORRECTIVE RETRY REQUIREMENT (PREVIOUS CANDIDATES FAILED):\n{retry_reason}\n\n" if retry_reason else "")
        + f"Produce {n_candidates} distinct revised versions of the {'target slice ONLY' if slice_only else 'FULL draft text'}.\n\n"
        + "\n\n".join(context_blocks)
    )

    async def _invoke(num_cand: int, prompt_txt: str) -> list[str]:
        limiter = AIMDLimiter(initial=2, min_conc=1, max_conc=2)
        if caller is default_openrouter_call and aiohttp is not None:
            async with aiohttp.ClientSession() as sess:
                parsed, _ = await caller(
                    session=sess, limiter=limiter, guard=guard, api_key=api_key, model=model,
                    system_prompt=sys_p, user_prompt=prompt_txt, max_tokens=rewrite_max_tokens,
                    session_key="wind-tunnel-rewrite", temperature=0.7,
                )
        else:
            parsed, _ = await caller(
                session=None, limiter=limiter, guard=guard, api_key=api_key, model=model,
                system_prompt=sys_p, user_prompt=prompt_txt, max_tokens=rewrite_max_tokens,
                session_key="wind-tunnel-rewrite", temperature=0.7,
            )
        if not parsed or not isinstance(parsed.get("candidates"), list):
            return []
        min_len = 8 if stage == "title" else 20
        raw_list = [str(c).strip() for c in parsed["candidates"] if isinstance(c, str) and len(c.strip()) >= min_len][:num_cand]
        stitched: list[str] = []
        for item in raw_list:
            full = stitch_stage_candidate(stage, item, draft_text)
            if full and full not in stitched:
                stitched.append(full)
        return stitched

    out = await _invoke(n_candidates, user_p)
    # Fallback to 1-candidate call if multi-candidate JSON truncated/failed on long drafts.
    if not out and n_candidates > 1 and not guard.cap_reached:
        single_prompt = user_p.replace(f"Produce {n_candidates} distinct revised versions", "Produce 1 revised version")
        out = await _invoke(1, single_prompt)
    return out


async def red_team_audit(
    draft_text: str,
    *,
    api_key: str,
    guard: SpendGuard,
    model: str,
    caller: CallFn,
    voice_mode: str = "",
) -> dict[str, Any]:
    """Audit empirical claims across the full draft for ungrounded hype or missing qualifiers."""
    scope_note = (
        " For personal narrative/memoir/essay prose, treat private biographical events, personal finances, and dates "
        "as BULLETPROOF unless self-contradictory; reserve VULNERABLE_TO_DUNK strictly for ungrounded external empirical metrics, "
        "misquoted citations, or unsupported general absolutes."
        if voice_mode
        else ""
    )
    sys_p = (
        "You are an adversarial technical claim auditor. Extract up to 8 key empirical/quantitative claims from the draft "
        f"and classify each as `BULLETPROOF`, `NEEDS_QUALIFIER`, or `VULNERABLE_TO_DUNK`.{scope_note} "
        "Return strict JSON ONLY: {\"claims\": [{\"claim\": \"...\", \"verdict\": \"...\", \"fix\": \"...\"}]}"
    )
    _, clean_core, _ = split_editorial_wrappers(draft_text)
    audit_text = clean_core.strip() or draft_text
    limiter = AIMDLimiter(initial=2, min_conc=1, max_conc=2)
    if caller is default_openrouter_call and aiohttp is not None:
        async with aiohttp.ClientSession() as sess:
            parsed, _ = await caller(
                session=sess, limiter=limiter, guard=guard, api_key=api_key, model=model,
                system_prompt=sys_p, user_prompt=audit_text, max_tokens=1400,
                session_key="wind-tunnel-redteam", temperature=0.2,
            )
    else:
        parsed, _ = await caller(
            session=None, limiter=limiter, guard=guard, api_key=api_key, model=model,
            system_prompt=sys_p, user_prompt=audit_text, max_tokens=1400,
            session_key="wind-tunnel-redteam", temperature=0.2,
        )
    claims = parsed.get("claims", []) if isinstance(parsed, dict) and isinstance(parsed.get("claims"), list) else []
    vulnerable = [c for c in claims if isinstance(c, dict) and c.get("verdict") == "VULNERABLE_TO_DUNK"]
    return {"claims": claims, "vulnerable_count": len(vulnerable), "passed": len(vulnerable) == 0}


def detect_voice_mode(text: str, *, preserve_voice: str = "auto", is_article: bool = False) -> str:
    """Return 'story', 'essay', or '' when strong editorial voice preservation should override X templates."""
    mode = (preserve_voice or "auto").strip().lower()
    if mode == "off":
        return ""
    fm_fields = parse_frontmatter_fields(text)
    fm_type = fm_fields.get("type", "")
    if fm_type == "story":
        return "story"
    _, core, _ = split_editorial_wrappers(text)
    if fm_type == "essay" or re.search(r"\[\^\d+\]", core) or re.search(r"(?m)^##\s+(?:Sources|References)\b", core):
        return "essay"
    if mode == "on":
        return "story" if fm_type == "story" else "essay"
    if (is_article or fm_type == "article") and len(core.strip()) >= 3500:
        return "essay"
    return ""


def detect_draft_format(
    text: str,
    *,
    is_article: bool = False,
    staged: str = "auto",
    explicit_mode: str = "auto",
    has_quoted: bool = False,
) -> str:
    """Classify draft format as 'quote', 'post', 'long_post', 'thread', or 'article'."""
    exp = (explicit_mode or "auto").strip().lower()
    if exp in ("quote", "post", "long_post", "thread", "article"):
        return exp
    mode = (staged or "auto").strip().lower()
    if mode == "article" or is_article:
        return "article"
    if mode == "thread":
        return "thread"
    if has_quoted:
        return "quote"
    fm_fields = parse_frontmatter_fields(text)
    fm_fmt = fm_fields.get("format", "")
    fm_type = fm_fields.get("type", "")
    if fm_fmt == "thread":
        return "thread"
    if fm_fmt == "quote":
        return "quote"
    if fm_fmt == "single-long":
        return "long_post"
    if fm_fmt in ("single", "post"):
        return "post"
    if fm_type in ("essay", "story", "article"):
        return "article"
    _, body, _ = split_editorial_wrappers(text)
    if len(_MD_POST_HDR_RE.findall(body)) >= 2:
        return "thread"
    lines = [ln for ln in body.strip().splitlines() if ln.strip()]
    has_title = bool(lines and lines[0].lstrip().startswith("# "))
    has_h2 = bool(re.search(r"(?m)^##\s+", body))
    if has_title and (len(body.strip()) >= 200 or has_h2):
        return "article"
    if not has_title and len(split_thread_posts(body)) >= 2:
        return "thread"
    return "post"


def resolve_hillclimb_targets(draft_text: str, args: argparse.Namespace) -> tuple[str, dict[str, Any]]:
    """Resolve Two-Mode (Mode A organic vs Mode B deep dive) targets with explicit CLI overrides."""
    staged_mode = str(getattr(args, "staged", "auto") or "auto")
    explicit_mode = str(getattr(args, "content_mode", "auto") or "auto")
    has_quoted = bool(getattr(args, "quoted_text", None) or getattr(args, "quoted_file", None))
    fmt = detect_draft_format(
        draft_text,
        is_article=bool(getattr(args, "is_article", False)),
        staged=staged_mode,
        explicit_mode=explicit_mode,
        has_quoted=has_quoted,
    )
    defaults = DEFAULT_FORMAT_TARGETS[fmt]
    from_cli = bool(getattr(args, "_from_cli", False))

    def _pick(attr: str, fallback_key: str, legacy_fallback: Any = None) -> Any:
        val = getattr(args, attr, None)
        if val is not None:
            return val
        return defaults[fallback_key] if from_cli else legacy_fallback

    targets: dict[str, Any] = {
        "min_raw": _pick("min_raw", "min_raw", None),
        "min_stop": float(_pick("target_stop", "min_stop", 0.70)),
        "min_bm": float(_pick("target_bm", "min_bm", 0.12)),
        "min_copy_link": _pick("min_copy_link", "min_copy_link", None),
        "min_dist_index": getattr(args, "min_dist_index", None),
        "max_dunk": float(_pick("max_dunk", "max_dunk", 0.05)),
        "max_neg": float(_pick("max_neg", "max_neg", 0.06)),
        "max_ai_smell": _pick("max_ai_smell", "max_ai_smell", None),
        "max_vuln": int(_pick("max_vuln", "max_vuln", 0)),
        "max_goodhart": _pick("max_goodhart", "max_goodhart", None),
    }
    if targets["min_raw"] is not None and float(targets["min_raw"]) <= 0.0:
        targets["min_raw"] = None
    if targets["min_copy_link"] is not None and float(targets["min_copy_link"]) <= 0.0:
        targets["min_copy_link"] = None
    if targets["max_ai_smell"] is not None and float(targets["max_ai_smell"]) <= 0.0:
        targets["max_ai_smell"] = None
    if targets["max_goodhart"] is not None and int(targets["max_goodhart"]) < 0:
        targets["max_goodhart"] = None
    return fmt, targets


def detect_stages(text: str, stage_arg: str = "auto", *, staged: str = "auto", is_article: bool = False) -> list[str]:
    """Detect staged optimization pipeline: article -> [title?,hook,body], thread -> [lead,thread], else [full]."""
    if stage_arg and stage_arg != "auto":
        return [s.strip() for s in stage_arg.split(",") if s.strip()]
    mode = (staged or "auto").strip().lower()
    if mode == "off":
        return ["full"]
    fmt = detect_draft_format(text, is_article=is_article, staged=mode)
    if fmt == "thread":
        return ["lead", "thread"]
    if fmt == "article":
        _, core, _ = split_editorial_wrappers(text)
        first_line = next((ln.strip() for ln in core.splitlines() if ln.strip()), "")
        return ["title", "hook", "body"] if first_line.startswith("# ") or mode == "article" else ["hook", "body"]
    return ["full"]


def _resolve_model_specs(args: argparse.Namespace) -> list[ModelSpec]:
    return parse_model_panel(
        models_arg=getattr(args, "models", None),
        panel_name=getattr(args, "panel", None),
        default_model=str(getattr(args, "model", DEFAULT_MODEL) or DEFAULT_MODEL),
    )


def _format_disagreement_section(dis: dict[str, Any] | None) -> list[str]:
    if not dis or int(dis.get("distinct_families", 0)) < 2:
        return []
    lines = [
        "",
        "## Inter-Model Disagreement",
        (
            f"- **Families:** `{dis['distinct_families']}` · **Equal-Family Raw:** `{dis['equal_family_raw_score']:.3f}` · "
            f"**Raw Spread:** `{dis['raw_score_spread']:.3f}` (stdev `{dis['raw_score_stdev']:.3f}`) · "
            f"**Max Disagreement Metric:** `{dis.get('max_disagreement_metric') or 'none'}`"
        ),
        "",
        "| Family | Valid N | Raw Score | Dist Index | Stop % | BM % | Copy % | Dunk % | Neg % |",
        "| :--- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |",
    ]
    for fam, fm in sorted((dis.get("family_means") or {}).items()):
        lines.append(
            f"| `{fam}` | {int(fm['n_valid'])} | `{fm['raw_score']:.3f}` | {fm['distribution_index']:.1f} | "
            f"{fm['stop_rate']*100:.1f}% | {fm['p_bookmark']*100:.1f}% | {fm['p_share_copy_link']*100:.1f}% | "
            f"{fm['p_quote_dunk']*100:.1f}% | {fm['p_negative']*100:.1f}% |"
        )
    return lines


def format_diagnose_markdown(res: dict[str, Any], spent_usd: float) -> str:
    m = res["metrics"]
    lines = ["# Wind Tunnel Diagnosis", ""]
    if res.get("truncated"):
        lines.append(
            f"> **WARNING:** Draft truncated at `--max-chars` (original `{res.get('orig_chars')}` chars). "
            "Pass a higher `--max-chars` for full evaluation.\n"
        )
    pt = res.get("parse_telemetry") or {}
    parse_str = (
        f" · parse `{pt['parse_ok_rate']*100:.1f}%` ({pt['parse_ok']}/{pt['http_completed']})"
        if pt.get("http_completed", 0) > 0
        else ""
    )
    proof_tags = ", ".join(((res.get("signals") or {}).get("proof_signals") or {}).get("artifact_tags") or []) or "none"
    lines.extend([
        f"- **Distribution Index:** `{m['distribution_index']:.1f} / 100` | **Raw Algo Score:** `{m['raw_score']:.3f}` (OON `{m['oon_score']:.3f}` · spend `${spent_usd:.4f}`{parse_str})",
        f"- **3s Hook Stop Rate:** `{m['stop_rate']*100:.1f}%` · **Mean Dwell:** `{m['dwell_secs']:.1f}s`",
        f"- **Positive Signals:** Bookmark `{m['p_bookmark']*100:.1f}%` · Like `{m['p_like']*100:.1f}%` · Repost `{m['p_repost']*100:.1f}%` · Reply `{m['p_reply']*100:.1f}%` · Copy-Link Share `{m['p_share_copy_link']*100:.1f}%` · Debate Quote `{m['p_quote_debate']*100:.1f}%`",
        f"- **Negative Friction:** Quote-Dunk `{m['p_quote_dunk']*100:.1f}%` · Mute/Not-Interested `{m['p_negative']*100:.1f}%` · AI Smell `{m.get('p_ai_smell', 0.0)*100:.1f}%` · Bait Flags `{sum(res['signals']['bait'].values())}`",
        f"- **Conversion Lens:** Efficiency `{m.get('conversion_efficiency', 0.0)*100:.1f}%` · Signal `{m.get('conversion_signal', 0.0):.3f}` · Proof Density `{m.get('proof_density', 0.0)*100:.1f}%` (`{proof_tags}`) · BM/Impr `{m.get('bookmark_to_impression', m['p_bookmark'])*100:.2f}%` · Bait Risk `{m.get('impression_bait_risk', 0.0)*100:.1f}%`",
    ])
    dg = res.get("distribution_gate")
    if isinstance(dg, dict):
        lines.append(
            f"- **For-You Distribution Gate (`{dg['mode']}` / `{dg['scorer']}` · ticks={dg['propagation_ticks']}):** "
            f"Effective Reach `{dg['effective_reach']*100:.1f}%` · Drop Rate `{dg['for_you_drop_rate']*100:.1f}%` · "
            f"Echo-Chamber Risk `{dg['echo_chamber_risk']:.3f}` · Bridged Reach Lift `{dg['bridged_reach_lift']*100:+.1f}%`"
        )
    if res.get("applied_scoped_rules"):
        scopes_str = ", ".join(f"{r['scope']}({r['explicitness']})" for r in res["applied_scoped_rules"][:4])
        lines.append(f"- **Applied Scoped Memory Rules:** `{scopes_str}`")
    lines.extend(_format_disagreement_section(res.get("inter_model_disagreement")))
    lines.extend([
        "",
        "## Top Scroll-Past Triggers",
    ])
    for t in res["top_scroll_triggers"]:
        lines.append(f"- `{t['count']}x` \"{t['line']}\"")
    if not res["top_scroll_triggers"]:
        lines.append("- (none)")
    lines.append("\n## Sample Skeptical Replies & Quote-Dunks")
    for d in res["sample_dunks_and_replies"][:6]:
        fam_tag = f" | {d['model_family']}" if d.get("model_family") else ""
        lines.append(f"- **[{d['archetype']}{fam_tag} | {d['tag']}]** {d['comment']} *(on `{d['trigger_line']}`)*")
    if not res["sample_dunks_and_replies"]:
        lines.append("- (none)")
    return "\n".join(lines)


async def run_order_swapped_pairwise(
    contenders: list[dict[str, str]],
    *,
    api_key: str,
    guard: SpendGuard,
    judge_models: list[ModelSpec],
    or_preset: str = "speed_fp8",
    session_key: str = "wt-pw",
    title_only: bool = False,
    voice_mode: str = "B",
    call_fn: CallFn | None = None,
) -> dict[str, Any]:
    """Run anonymized order-swapped (A,B) + (B,A) pairwise finals across judge models to cancel position bias.

    Each contender dict expects `{"id": str, "label": str, "text": str}`.
    Returns standings, matchups, consistent_wins, position_flip_ties, and position_flip_rate.
    """
    if len(contenders) < 2:
        return {
            "contenders": len(contenders),
            "total_swapped_pairs": 0,
            "consistent_wins": 0,
            "position_flip_ties": 0,
            "position_flip_rate": 0.0,
            "winner_id": contenders[0]["id"] if contenders else None,
            "standings": [],
            "matchups": [],
        }

    caller = call_fn or default_openrouter_call
    if title_only:
        pw_sys = (
            "You are a strict blind head-to-head editorial judge comparing Draft A vs Draft B for a bare headline (stop + click appeal).\n"
            "Pick the sharper headline that stops real engineering/tech readers on X without hype, clickbait, or AI slop. Do NOT favor Draft A by position.\n"
            "Respond with STRICT JSON ONLY (put winner FIRST):\n"
            '{"winner": "A" | "B" | "tie", "margin": "decisive" | "narrow" | "tie", "reason": "<=20 words"}'
        )
    elif voice_mode.upper() == "A":
        pw_sys = (
            "You are a strict X-native blind head-to-head editorial judge comparing Draft A vs Draft B for a short standalone X post or quote-repost (Mode A — off-the-hip human builder voice).\n"
            "Pick the draft that sounds unmistakably like a REAL human engineer speaking off-the-hip on X — punchy, authentic, direct, conversational, and genuinely worth liking, replying to, or reposting.\n"
            "CRITICAL AI-SMELL PENALTY: On short X posts and quotes, numbered checklists ('1. ... 2. ... 3. ...'), bullet lists, colon-opener setup lines ('Before you X, keep these 3 guards:'), "
            "didactic imperatives ('Before you...', 'Replace X...'), aphorism closers ('Delete X. Keep Y.'), and polished DevRel/LinkedIn cadence are FATAL AI-SLOP SIGNALS. "
            "ALWAYS penalize a templated AI checklist against an authentic human take — NEVER reward bullet lists or longer length in Mode A. Do NOT favor Draft A by position.\n"
            "Respond with STRICT JSON ONLY (put winner FIRST):\n"
            '{"winner": "A" | "B" | "tie", "margin": "decisive" | "narrow" | "tie", "reason": "<=20 words"}'
        )
    else:
        pw_sys = (
            "You are a strict blind head-to-head editorial judge comparing Draft A vs Draft B for an X thread/article/long-form breakdown "
            "(3-second stop rate, bookmark/copy-link utility, zero cringe/dunk risk).\n"
            "Pick the stronger draft that stops real engineering/tech readers on X, earns genuine bookmarks/shares, "
            "and avoids hype, AI slop, or dunkable overclaims. Do NOT favor Draft A by position.\n"
            "Respond with STRICT JSON ONLY (put winner FIRST):\n"
            '{"winner": "A" | "B" | "tie", "margin": "decisive" | "narrow" | "tie", "reason": "<=20 words"}'
        )

    pairs: list[tuple[dict[str, str], dict[str, str]]] = []
    for i in range(len(contenders)):
        for j in range(i + 1, len(contenders)):
            pairs.append((contenders[i], contenders[j]))

    async def _run_with_session(session: Any) -> list[tuple[tuple[str, str, str], str, str, str, dict[str, Any] | None]]:
        async def _run_judge_shard(spec: ModelSpec) -> list[tuple[tuple[str, str, str], str, str, str, dict[str, Any] | None]]:
            lim = AIMDLimiter(initial=8, min_conc=2, max_conc=16)
            strip: set[str] = set()
            shash = hashlib.sha1(f"{session_key}:{spec.model}".encode()).hexdigest()[:10]
            skey = f"{session_key}-{shash}"

            async def _eval_one(
                c_left: dict[str, str],
                c_right: dict[str, str],
                order_tag: str,
                cand_a: dict[str, str],
                cand_b: dict[str, str],
            ) -> tuple[tuple[str, str, str], str, str, str, dict[str, Any] | None]:
                up = (
                    f"=== DRAFT A ===\n{cand_a['text']}\n\n"
                    f"=== DRAFT B ===\n{cand_b['text']}\n\n"
                    "Which draft wins head-to-head? Return STRICT JSON ONLY."
                )
                extra: dict[str, Any] = {}
                if caller is default_openrouter_call:
                    extra["or_preset"] = or_preset
                    extra["shard_strip_fields"] = strip
                parsed, _ = await caller(
                    session=session,
                    limiter=lim,
                    guard=guard,
                    api_key=api_key,
                    model=spec.model,
                    system_prompt=pw_sys,
                    user_prompt=up,
                    max_tokens=220,
                    session_key=skey,
                    temperature=0.1,
                    **extra,
                )
                return ((c_left["id"], c_right["id"], spec.model), order_tag, cand_a["id"], cand_b["id"], parsed)

            jobs = [
                (c_left, c_right, order_tag, cand_a, cand_b)
                for c_left, c_right in pairs
                for order_tag, cand_a, cand_b in (("ab", c_left, c_right), ("ba", c_right, c_left))
            ]
            if not jobs:
                return []
            first = await _eval_one(*jobs[0])
            rest = await asyncio.gather(*(_eval_one(*j) for j in jobs[1:]))
            return [first, *rest]

        shard_res = await asyncio.gather(*(_run_judge_shard(s) for s in judge_models))
        flat: list[tuple[tuple[str, str, str], str, str, str, dict[str, Any] | None]] = []
        for sr in shard_res:
            flat.extend(sr)
        return flat

    if call_fn is None and aiohttp is not None:
        connector = aiohttp.TCPConnector(limit=48)
        async with aiohttp.ClientSession(connector=connector) as session:
            raw_duels = await _run_with_session(session)
    else:
        raw_duels = await _run_with_session(None)

    by_pair_judge: dict[tuple[str, str, str], dict[str, str]] = {}
    for pk, order_tag, cid_a, cid_b, parsed in raw_duels:
        w = str((parsed or {}).get("winner") or "tie").strip().upper()
        resolved = cid_a if w == "A" else (cid_b if w == "B" else "tie")
        by_pair_judge.setdefault(pk, {})[order_tag] = resolved

    stats: dict[str, dict[str, float]] = {
        c["id"]: {"wins": 0.0, "ties": 0.0, "losses": 0.0, "points": 0.0} for c in contenders
    }
    label_by_id = {c["id"]: c["label"] for c in contenders}
    consistent_wins = 0
    position_flip_ties = 0
    consistent_ties = 0
    matchups: list[dict[str, Any]] = []

    for (c1, c2, jmodel), rmap in by_pair_judge.items():
        w_ab = rmap.get("ab", "tie")
        w_ba = rmap.get("ba", "tie")
        if w_ab == w_ba:
            if w_ab == "tie":
                consistent_ties += 1
                outcome = "tie"
                status_tag = "consistent_tie"
            else:
                consistent_wins += 1
                outcome = w_ab
                status_tag = "consistent_win"
        else:
            position_flip_ties += 1
            outcome = "tie"
            status_tag = "position_flip_tie"

        if outcome == c1:
            stats[c1]["wins"] += 1.0
            stats[c1]["points"] += 1.0
            stats[c2]["losses"] += 1.0
        elif outcome == c2:
            stats[c2]["wins"] += 1.0
            stats[c2]["points"] += 1.0
            stats[c1]["losses"] += 1.0
        else:
            stats[c1]["ties"] += 1.0
            stats[c2]["ties"] += 1.0
            stats[c1]["points"] += 0.5
            stats[c2]["points"] += 0.5

        matchups.append({
            "pair": [c1, c2],
            "judge": jmodel,
            "forward_winner": w_ab,
            "swapped_winner": w_ba,
            "outcome": status_tag,
            "resolved_winner": outcome,
        })

    standings = sorted(
        [{"id": cid, "label": label_by_id[cid], **st} for cid, st in stats.items()],
        key=lambda r: (r["points"], r["wins"], -r["losses"]),
        reverse=True,
    )
    total_pairs = consistent_wins + consistent_ties + position_flip_ties
    return {
        "contenders": len(contenders),
        "judge_models": [j.model for j in judge_models],
        "total_swapped_pairs": total_pairs,
        "consistent_wins": consistent_wins,
        "consistent_ties": consistent_ties,
        "position_flip_ties": position_flip_ties,
        "position_flip_rate": round(position_flip_ties / max(1, total_pairs), 4),
        "winner_id": standings[0]["id"] if standings else None,
        "standings": standings,
        "matchups": matchups,
    }


def _resolve_quoted_text(args: argparse.Namespace) -> str:
    if getattr(args, "quoted_file", None):
        return Path(args.quoted_file).read_text(encoding="utf-8")[:600]
    return str(getattr(args, "quoted_text", "") or "")[:600]


def _read_draft_text(path: Path, max_chars: int) -> tuple[str, bool, int]:
    """Read draft text, warning loudly on stderr if truncated to max_chars."""
    raw = path.read_text(encoding="utf-8")
    orig_chars = len(raw)
    if max_chars > 0 and orig_chars > max_chars:
        print(
            f"WARNING: Input {path.name} truncated from {orig_chars} to {max_chars} chars "
            f"(omitted {orig_chars - max_chars} chars). Pass --max-chars {orig_chars} for full coverage.",
            file=sys.stderr,
        )
        return raw[:max_chars], True, orig_chars
    return raw, False, orig_chars


def rank_ab_arms(
    arms: list[dict[str, Any]],
    *,
    max_dunk: float = 0.08,
    max_neg: float = 0.08,
) -> list[dict[str, Any]]:
    """Rank A/B arms by raw_score while enforcing max-dunk and negative-feedback ceilings."""
    for arm in arms:
        m = arm["metrics"]
        arm["ceiling_ok"] = (m["p_quote_dunk"] <= max_dunk + 1e-9) and (m["p_negative"] <= max_neg + 1e-9)

    def _sort_key(arm: dict[str, Any]) -> tuple[int, float, float]:
        m = arm["metrics"]
        excess = max(0.0, m["p_quote_dunk"] - max_dunk) + max(0.0, m["p_negative"] - max_neg)
        return (0 if arm["ceiling_ok"] else 1, round(excess, 6), -m["raw_score"])

    return sorted(arms, key=_sort_key)


def accept_hillclimb_candidate(
    best_m: dict[str, float],
    cand_m: dict[str, float],
    *,
    max_dunk: float,
    max_neg: float,
    best_lint_ok: bool = True,
    cand_lint_ok: bool = True,
    best_gate_score: tuple[int, int] = (0, 0),
    cand_gate_score: tuple[int, int] = (0, 0),
) -> tuple[bool, str]:
    """Gate hill-climb acceptance on raw_score while enforcing ceilings and monotonic gate fixes."""
    if cand_gate_score > best_gate_score:
        return False, f"gate regressions {cand_gate_score} > champion {best_gate_score}"
    if not cand_lint_ok and best_lint_ok:
        return False, "candidate failed deterministic gates while champion passed"

    best_ceil_ok = (best_m["p_quote_dunk"] <= max_dunk + 1e-9) and (best_m["p_negative"] <= max_neg + 1e-9)
    cand_ceil_ok = (cand_m["p_quote_dunk"] <= max_dunk + 1e-9) and (cand_m["p_negative"] <= max_neg + 1e-9)

    # Monotonic gate progress: accept strictly fewer fails/warns if score does not collapse.
    if cand_gate_score < best_gate_score and (cand_ceil_ok or not best_ceil_ok) and cand_m["raw_score"] >= best_m["raw_score"] * 0.70:
        return True, f"accepted (improved gates {best_gate_score} -> {cand_gate_score})"

    # If champion violates a ceiling (or lint) and candidate fixes compliance without collapsing score, accept.
    if not best_ceil_ok and cand_ceil_ok and cand_m["raw_score"] >= best_m["raw_score"] * 0.75:
        return True, "accepted (fixed ceiling violation)"
    if not best_lint_ok and cand_lint_ok and cand_ceil_ok:
        return True, "accepted (fixed deterministic gates)"

    dunk_limit = max_dunk if best_m["p_quote_dunk"] <= max_dunk else best_m["p_quote_dunk"]
    neg_limit = max_neg if best_m["p_negative"] <= max_neg else best_m["p_negative"]
    if cand_m["p_quote_dunk"] > dunk_limit + 1e-9:
        return False, f"p_quote_dunk {cand_m['p_quote_dunk']:.4f} > ceiling {dunk_limit:.4f}"
    if cand_m["p_negative"] > neg_limit + 1e-9:
        return False, f"p_negative {cand_m['p_negative']:.4f} > ceiling {neg_limit:.4f}"
    if cand_m["raw_score"] <= best_m["raw_score"]:
        return False, f"raw_score {cand_m['raw_score']:.3f} <= best {best_m['raw_score']:.3f}"
    return True, "accepted"


def check_hillclimb_targets(
    stage: str,
    m: dict[str, float],
    *,
    lint_ok: bool,
    rt_vuln: int,
    red_team_enabled: bool,
    min_stop: float,
    min_bm: float,
    max_dunk: float,
    max_neg: float,
    max_ai_smell: float | None = None,
    max_vuln: int = 0,
    min_raw: float | None = None,
    min_copy_link: float | None = None,
    min_dist_index: float | None = None,
    all_stages: list[str] | None = None,
    goodhart_flags: list[str] | None = None,
    max_goodhart: int | None = None,
) -> tuple[bool, list[str]]:
    """Check whether current stage metrics & deterministic gates satisfy all explicit targets."""
    unmet: list[str] = []
    if not lint_ok:
        unmet.append("lint/gate check failed")
    if m["stop_rate"] < min_stop - 1e-9:
        unmet.append(f"stop_rate {m['stop_rate']:.3f} < min_stop {min_stop:.3f}")
    if m["p_quote_dunk"] > max_dunk + 1e-9:
        unmet.append(f"p_quote_dunk {m['p_quote_dunk']:.3f} > max_dunk {max_dunk:.3f}")
    if m["p_negative"] > max_neg + 1e-9:
        unmet.append(f"p_negative {m['p_negative']:.3f} > max_neg {max_neg:.3f}")
    if max_ai_smell is not None and m.get("p_ai_smell", 0.0) > max_ai_smell + 1e-9:
        unmet.append(f"p_ai_smell {m.get('p_ai_smell', 0.0):.3f} > max_ai_smell {max_ai_smell:.3f}")

    # Full-piece conversion, raw score, goodhart hygiene, and red-team targets apply on final/full stages
    # (or if an early stage is the only stage requested).
    is_final_scope = stage in ("body", "thread", "full") or (all_stages is not None and len(all_stages) == 1)
    if is_final_scope:
        if m["p_bookmark"] < min_bm - 1e-9:
            unmet.append(f"p_bookmark {m['p_bookmark']:.3f} < min_bm {min_bm:.3f}")
        if min_raw is not None and m["raw_score"] < min_raw - 1e-9:
            unmet.append(f"raw_score {m['raw_score']:.3f} < min_raw {min_raw:.3f}")
        if min_copy_link is not None and m.get("p_share_copy_link", 0.0) < min_copy_link - 1e-9:
            unmet.append(f"p_share_copy_link {m.get('p_share_copy_link', 0.0):.3f} < min_copy_link {min_copy_link:.3f}")
        if min_dist_index is not None and m["distribution_index"] < min_dist_index - 1e-9:
            unmet.append(f"distribution_index {m['distribution_index']:.1f} < min_dist_index {min_dist_index:.1f}")
        if red_team_enabled and rt_vuln > max_vuln:
            unmet.append(f"red_team_vuln {rt_vuln} > max_vuln {max_vuln}")
        if max_goodhart is not None and len(goodhart_flags or []) > max_goodhart:
            unmet.append(f"goodhart_flags {len(goodhart_flags or [])} > max_goodhart {max_goodhart} ({', '.join(goodhart_flags or [])})")
    return len(unmet) == 0, unmet


def format_hillclimb_markdown(payload: dict[str, Any], cur_eval: dict[str, Any]) -> str:
    """Render concise Markdown summary of hill-climb progression, final metrics, and held-out check."""
    t = payload.get("targets", {})
    fmt_lbl = payload.get("format", "auto")
    tgt_str = (
        f"raw>={t.get('min_raw') or 0:.1f} stop>={t.get('min_stop', 0)*100:.0f}% "
        f"bm>={t.get('min_bm', 0)*100:.0f}% copy>={(t.get('min_copy_link') or 0)*100:.0f}% "
        f"dunk<={t.get('max_dunk', 0)*100:.0f}% neg<={t.get('max_neg', 0)*100:.0f}%"
    )
    lines = [
        "# Wind Tunnel Staged Hill-Climb",
        "",
        f"- **Format:** `{fmt_lbl}` · **Stages:** `{' -> '.join(payload['stages'])}` · **Spend:** `${payload['spend_usd']:.4f}` · **Prefix Cache Hit:** `{payload.get('cache_hit_pct', 0.0):.1f}%`",
        f"- **Targets:** `{tgt_str}`",
        "",
        "| Stage | Rnd | Action | Raw | Stop % | BM % | Copy % | Dunk % | Neg % | RT Vuln | Gates | Cache % |",
        "| :--- | ---: | :--- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | :---: | ---: |",
    ]
    for h in payload.get("history", []):
        g_lbl = "PASS" if h.get("gate_passed") else "OPEN"
        lines.append(
            f"| `{h['stage']}` | {h['round']} | {h.get('action', 'eval')} | `{h['raw_score']:.3f}` | "
            f"{h['stop_rate']*100:.1f}% | {h['p_bookmark']*100:.1f}% | {h.get('p_share_copy_link', 0.0)*100:.1f}% | "
            f"{h['p_quote_dunk']*100:.1f}% | {h['p_negative']*100:.1f}% | {h.get('red_team_vuln', 0)} | "
            f"{g_lbl} | {h.get('cache_hit_pct', 0.0):.1f}% |"
        )
    if payload.get("holdout_metrics"):
        hm = payload["holdout_metrics"]
        gap = payload.get("goodhart_gap", 0.0)
        lines.extend([
            "",
            "## Strictly Sealed Off-Loop Holdout Validation (Unseen Persona Seeds)",
            f"- **Holdout Panel (`N={int(hm['n_valid'])}`):** Raw `{hm['raw_score']:.3f}` (`gap {gap:+.3f}` vs opt panel) · "
            f"Dist `{hm['distribution_index']:.1f}` · Stop `{hm['stop_rate']*100:.1f}%` · BM `{hm['p_bookmark']*100:.1f}%` · "
            f"Copy `{hm['p_share_copy_link']*100:.1f}%` · Dunk `{hm['p_quote_dunk']*100:.1f}%` · Neg `{hm['p_negative']*100:.1f}%` · "
            f"AI Smell `{hm.get('p_ai_smell', 0.0)*100:.1f}%` · Conv `{hm.get('conversion_efficiency', 0.0)*100:.1f}%` · "
            f"Proof `{hm.get('proof_density', 0.0)*100:.1f}%`",
            f"- **Holdout Targets Passed:** `{payload.get('holdout_targets_passed')}`",
        ])
        sh = payload.get("sealed_holdout")
        if isinstance(sh, dict):
            lines.append(
                f"- **Sealed `v0 -> final` Lift:** `{sh['v0_raw']:.3f} -> {sh['final_raw']:.3f}` "
                f"(`{sh['raw_lift']:+.3f}` raw · **`{sh['lift_per_dollar']:+.2f}` lift/$** · "
                f"AI Smell `{sh['v0_ai_smell']*100:.1f}% -> {sh['final_ai_smell']*100:.1f}%` · "
                f"sealed_off_loop=`{sh['sealed_off_loop']}`)"
            )
    if payload.get("pairwise_finals"):
        pf = payload["pairwise_finals"]
        lines.extend([
            "",
            "## Order-Swapped Pairwise Verification",
            (
                f"- **Swapped Pairs:** `{pf['total_swapped_pairs']}` · "
                f"**Consistent Wins:** `{pf['consistent_wins']}` · "
                f"**Position-Flip Ties:** `{pf['position_flip_ties']}` (`{pf['position_flip_rate']*100:.1f}%`) · "
                f"**Pairwise Winner:** `{pf.get('winner_id')}`"
            ),
        ])
    if payload.get("goodhart_flags"):
        lines.append(f"- **Anti-Goodhart Warnings:** `{', '.join(payload['goodhart_flags'])}`")
    lines.extend(["", format_diagnose_markdown(cur_eval, payload["spend_usd"])])
    return "\n".join(lines)


def build_proof_receipt(
    mode: str,
    *,
    draft_text: str,
    metrics: dict[str, Any],
    spend_usd: float,
    cache_hit_pct: float,
    parse_ok_rate: float,
    goodhart_flags: list[str] | None = None,
    sealed_holdout: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Emit a deterministic SHA-256 verification receipt for a Wind Tunnel run."""
    draft_sha = hashlib.sha256((draft_text or "").encode("utf-8")).hexdigest()
    core: dict[str, Any] = {
        "schema_version": "wind_tunnel.proof.v1",
        "mode": mode,
        "draft_sha256": draft_sha,
        "raw_score": round(float(metrics.get("raw_score", 0.0)), 4),
        "ai_smell": round(float(metrics.get("p_ai_smell", 0.0)), 4),
        "conversion_efficiency": round(float(metrics.get("conversion_efficiency", 0.0)), 4),
        "proof_density": round(float(metrics.get("proof_density", 0.0)), 4),
        "goodhart_count": len(goodhart_flags or []),
        "spend_usd": round(float(spend_usd), 6),
        "cache_hit_pct": round(float(cache_hit_pct), 2),
        "parse_ok_rate": round(float(parse_ok_rate), 4),
        "sealed_holdout_lift": sealed_holdout.get("raw_lift") if sealed_holdout else None,
        "lift_per_dollar": sealed_holdout.get("lift_per_dollar") if sealed_holdout else None,
    }
    sig = hashlib.sha256(json.dumps(core, sort_keys=True, separators=(",", ":")).encode("utf-8")).hexdigest()
    core["receipt_sha256"] = sig
    return core


async def run_diagnose_cmd(args: argparse.Namespace, *, call_fn: CallFn | None = None) -> dict[str, Any]:
    text, truncated, orig_chars = _read_draft_text(Path(args.draft), args.max_chars)
    arch_w, algo_w, scoped_rules = load_profile_with_memory(Path(args.profile) if args.profile else None)
    api_key = "mock-key" if call_fn is not None else load_openrouter_key()
    guard = SpendGuard(args.budget_usd)
    panel = build_panel(args.panel_size, seed=args.seed)
    temp = float(getattr(args, "temperature", DEFAULT_TEMPERATURE))
    title_only = bool(getattr(args, "title_only", False))
    model_specs = _resolve_model_specs(args)
    or_preset = str(getattr(args, "or_preset", "speed_fp8") or "speed_fp8")
    qtxt = _resolve_quoted_text(args)
    dist_gate, prop_ticks = _resolve_distribution_args(args)
    draft_mode = _resolve_eval_mode(args, text, quoted_text=qtxt)
    res = await evaluate_draft(
        text, panel, api_key=api_key, guard=guard, model=model_specs[0].model,
        models=model_specs, or_preset=or_preset,
        archetype_weights=arch_w, algo_weights=algo_w,
        has_media=args.has_media, is_article=args.is_article,
        quoted_text=qtxt,
        session_key=f"wt-diag-{args.seed}",
        temperature=temp, seed=args.seed, title_only=title_only,
        call_fn=call_fn,
        distribution_gate=dist_gate,
        propagation_ticks=prop_ticks,
        **_simulation_args(args),
        scoped_rules=scoped_rules,
        draft_mode=draft_mode,
    )
    res["truncated"] = truncated
    res["orig_chars"] = orig_chars
    diag_cache = round((guard.cached_tokens / max(1, guard.prompt_tokens)) * 100, 2)
    diag_gh = detect_goodhart_flags(
        text, fmt=str(getattr(args, "content_mode", "auto") or "auto"), has_quoted=bool(qtxt), has_media=bool(args.has_media)
    )
    payload = {
        "mode": "diagnose",
        "spend_usd": round(guard.spent_usd, 6),
        "cache_hit_pct": diag_cache,
        "proof_receipt": build_proof_receipt(
            "diagnose",
            draft_text=text,
            metrics=res["metrics"],
            spend_usd=guard.spent_usd,
            cache_hit_pct=diag_cache,
            parse_ok_rate=guard.parse_ok_rate,
            goodhart_flags=diag_gh,
        ),
        **res,
    }
    if args.out_json:
        Path(args.out_json).write_text(json.dumps(payload, indent=2), encoding="utf-8")
    md = format_diagnose_markdown(res, guard.spent_usd)
    if args.out_md:
        Path(args.out_md).write_text(md, encoding="utf-8")
    print(md)
    return payload


async def run_ab_cmd(args: argparse.Namespace, *, call_fn: CallFn | None = None) -> dict[str, Any]:
    arch_w, algo_w, scoped_rules = load_profile_with_memory(Path(args.profile) if args.profile else None)
    api_key = "mock-key" if call_fn is not None else load_openrouter_key()
    guard = SpendGuard(args.budget_usd)
    panel = build_panel(args.panel_size, seed=args.seed)
    max_dunk = float(getattr(args, "max_dunk", 0.08))
    max_neg = float(getattr(args, "max_neg", 0.08))
    temp = float(getattr(args, "temperature", DEFAULT_TEMPERATURE))
    title_only = bool(getattr(args, "title_only", False))
    model_specs = _resolve_model_specs(args)
    or_preset = str(getattr(args, "or_preset", "speed_fp8") or "speed_fp8")
    use_pairwise = bool(getattr(args, "pairwise", False))
    pairwise_top_k = max(2, int(getattr(args, "pairwise_top_k", 3) or 3))
    dist_gate, prop_ticks = _resolve_distribution_args(args)

    qtxt = _resolve_quoted_text(args)
    arms: list[dict[str, Any]] = []
    arm_texts: dict[str, str] = {}
    for idx, fpath in enumerate(args.variants):
        txt, truncated, orig_chars = _read_draft_text(Path(fpath), args.max_chars)
        arm_id = f"Arm_{idx+1}"
        arm_texts[arm_id] = txt
        arm_mode = _resolve_eval_mode(args, txt, quoted_text=qtxt)
        res = await evaluate_draft(
            txt, panel, api_key=api_key, guard=guard, model=model_specs[0].model,
            models=model_specs, or_preset=or_preset,
            archetype_weights=arch_w, algo_weights=algo_w,
            has_media=args.has_media, is_article=args.is_article,
            quoted_text=qtxt,
            session_key=f"wt-ab-{args.seed}",
            temperature=temp, seed=args.seed, title_only=title_only,
            call_fn=call_fn,
            distribution_gate=dist_gate,
            propagation_ticks=prop_ticks,
            **_simulation_args(args),
            scoped_rules=scoped_rules,
            draft_mode=arm_mode,
        )
        arm_entry: dict[str, Any] = {
            "arm": arm_id,
            "file": fpath,
            "truncated": truncated,
            "orig_chars": orig_chars,
            "metrics": res["metrics"],
            "conversion_diagnostics": res.get("conversion_diagnostics"),
            "inter_model_disagreement": res["inter_model_disagreement"],
            "top_scroll_triggers": res["top_scroll_triggers"][:6],
            "per_archetype": res["per_archetype"],
            "sample_dunks_and_replies": res["sample_dunks_and_replies"],
        }
        if "distribution_gate" in res:
            arm_entry["distribution_gate"] = res["distribution_gate"]
        if "applied_scoped_rules" in res:
            arm_entry["applied_scoped_rules"] = res["applied_scoped_rules"]
        arms.append(arm_entry)

    norm_info = normalize_arms_across_families(arms)
    ranked = rank_ab_arms(arms, max_dunk=max_dunk, max_neg=max_neg)
    if norm_info["normalized"]:
        # Re-rank ceiling-compliant arms using within-family Borda + z-score to prevent lenient-model swamping
        ranked.sort(
            key=lambda a: (
                0 if a["ceiling_ok"] else 1,
                round(max(0.0, a["metrics"]["p_quote_dunk"] - max_dunk) + max(0.0, a["metrics"]["p_negative"] - max_neg), 6),
                -float(a.get("borda_score", 0.0)),
                -float(a.get("z_composite", 0.0)),
                -float(a["metrics"]["raw_score"]),
            )
        )

    pairwise_finals: dict[str, Any] | None = None
    if use_pairwise and len(ranked) >= 2 and not guard.cap_reached:
        top_arms = ranked[: min(pairwise_top_k, len(ranked))]
        contenders = [
            {"id": a["arm"], "label": Path(a["file"]).name, "text": arm_texts[a["arm"]]}
            for a in top_arms
        ]
        ab_cmode = str(getattr(args, "content_mode", "auto") or "auto").strip().lower()
        if ab_cmode in MODE_A_FORMATS:
            ab_pw_voice = "A"
        elif ab_cmode in ("long_post", "thread", "article") or bool(args.is_article):
            ab_pw_voice = "B"
        else:
            # Auto-detect Mode A when arms are short/quote posts (not titled articles or --- threads)
            any_mode_b = any(
                detect_draft_format(c["text"], is_article=bool(args.is_article), has_quoted=bool(qtxt)) in ("article", "thread")
                for c in contenders
            )
            ab_pw_voice = "B" if any_mode_b else "A"
        pairwise_finals = await run_order_swapped_pairwise(
            contenders,
            api_key=api_key,
            guard=guard,
            judge_models=model_specs,
            or_preset=or_preset,
            session_key=f"wt-ab-pw-{args.seed}",
            title_only=title_only,
            voice_mode=ab_pw_voice,
            call_fn=call_fn,
        )
        # Promote ceiling-compliant pairwise winner when unambiguous
        pw_standings = {s["id"]: s for s in pairwise_finals.get("standings") or []}
        for a in top_arms:
            if a["arm"] in pw_standings:
                a["pairwise"] = pw_standings[a["arm"]]
        top_arms_sorted = sorted(
            top_arms,
            key=lambda a: (
                0 if a["ceiling_ok"] else 1,
                -float((a.get("pairwise") or {}).get("points", 0.0)),
                -float(a.get("borda_score", 0.0)),
                -float(a["metrics"]["raw_score"]),
            ),
        )
        ranked = [*top_arms_sorted, *ranked[len(top_arms) :]]

    cache_pct = round((guard.cached_tokens / max(1, guard.prompt_tokens)) * 100, 2)
    parse_str = f" · Parse: `{guard.parse_ok_rate*100:.1f}%`" if guard.http_completed > 0 else ""
    lines = [
        "# Wind Tunnel Blind A/B Bake-Off",
        "",
        f"Ceilings: `p_quote_dunk <= {max_dunk:.2%}`, `p_negative <= {max_neg:.2%}` · Spend: `${guard.spent_usd:.4f}` · Cache Hit: `{cache_pct:.1f}%`{parse_str}",
        "",
        "| Rank | Arm | File | Dist Index | Raw Score | Z-Norm | Stop % | Bookmark % | Conv % | Proof % | Dunk % | Neg % | Ceiling |",
        "| :---: | :--- | :--- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | :---: |",
    ]
    for rnk, a in enumerate(ranked, start=1):
        m = a["metrics"]
        ceil_lbl = "PASS" if a["ceiling_ok"] else "FLAGGED"
        z_str = f"{a.get('z_composite', 0.0):+.2f}" if norm_info["normalized"] else "-"
        lines.append(
            f"| {rnk} | {a['arm']} | `{Path(a['file']).name}` | **{m['distribution_index']:.1f}** | {m['raw_score']:.3f} | "
            f"{z_str} | {m['stop_rate']*100:.1f}% | {m['p_bookmark']*100:.1f}% | "
            f"{m.get('conversion_efficiency', 0.0)*100:.1f}% | {m.get('proof_density', 0.0)*100:.1f}% | "
            f"{m['p_quote_dunk']*100:.1f}% | {m['p_negative']*100:.1f}% | {ceil_lbl} |"
        )
    if pairwise_finals:
        lines.extend([
            "",
            "## Order-Swapped Pairwise Finals",
            (
                f"- **Swapped Pairs:** `{pairwise_finals['total_swapped_pairs']}` · "
                f"**Consistent Wins:** `{pairwise_finals['consistent_wins']}` · "
                f"**Position-Flip Ties:** `{pairwise_finals['position_flip_ties']}` "
                f"(`{pairwise_finals['position_flip_rate']*100:.1f}%`)"
            ),
            "",
            "| Arm | File | Wins | Ties | Losses | Points |",
            "| :--- | :--- | ---: | ---: | ---: | ---: |",
        ])
        for st in pairwise_finals["standings"]:
            lines.append(
                f"| {st['id']} | `{st['label']}` | {int(st['wins'])} | {int(st['ties'])} | {int(st['losses'])} | {st['points']:.1f} |"
            )
    if ranked and "distribution_gate" in ranked[0]:
        lines.extend([
            "",
            f"## For-You Distribution Gate (`{dist_gate}` · ticks=`{prop_ticks}`)",
        ])
        for a in ranked:
            am = a["metrics"]
            lines.append(
                f"- **{a['arm']}:** Effective Reach `{am.get('effective_reach', 1.0)*100:.1f}%` · "
                f"Drop Rate `{am.get('for_you_drop_rate', 0.0)*100:.1f}%` · "
                f"Echo Risk `{am.get('echo_chamber_risk', 0.0):.3f}` · "
                f"Bridged Lift `{am.get('bridged_reach_lift', 0.0)*100:+.1f}%`"
            )
    print("\n".join(lines))
    payload: dict[str, Any] = {
        "mode": "ab",
        "models": [s.model for s in model_specs],
        "spend_usd": round(guard.spent_usd, 6),
        "cache_hit_pct": cache_pct,
        "parse_telemetry": {
            "http_completed": guard.http_completed,
            "parse_ok": guard.parse_ok,
            "parse_failed": guard.parse_failed,
            "parse_ok_rate": guard.parse_ok_rate,
            "truncated_calls": guard.truncated_calls,
        },
        "family_normalization": norm_info,
        "max_dunk": max_dunk,
        "max_neg": max_neg,
        "winner": ranked[0]["file"] if ranked else None,
        "arms": arms,
        "proof_receipt": build_proof_receipt(
            "ab",
            draft_text=arm_texts.get(ranked[0]["arm"], "") if ranked else "",
            metrics=ranked[0]["metrics"] if ranked else {},
            spend_usd=guard.spent_usd,
            cache_hit_pct=cache_pct,
            parse_ok_rate=guard.parse_ok_rate,
        ),
    }
    if pairwise_finals is not None:
        payload["pairwise_finals"] = pairwise_finals
    if ranked and "distribution_gate" in ranked[0]:
        w_dg = ranked[0].get("distribution_gate") or {}
        payload["distribution_gate"] = {
            "mode": dist_gate,
            "scorer": w_dg.get("scorer", dist_gate),
            **({"monte_carlo": w_dg["monte_carlo"]} if "monte_carlo" in w_dg else {}),
            "propagation_ticks": prop_ticks,
            "effective_reach": ranked[0]["metrics"].get("effective_reach", 1.0),
            "for_you_drop_rate": ranked[0]["metrics"].get("for_you_drop_rate", 0.0),
            "echo_chamber_risk": ranked[0]["metrics"].get("echo_chamber_risk", 0.0),
            "bridged_reach_lift": ranked[0]["metrics"].get("bridged_reach_lift", 0.0),
        }
    if args.out_json:
        Path(args.out_json).write_text(json.dumps(payload, indent=2), encoding="utf-8")
    return payload


def _resolve_gate_cmds(args: argparse.Namespace, draft_text: str) -> list[str]:
    """Combine repeatable --gate-cmd, legacy --lint-cmd, and optional --auto-lint."""
    cmds: list[str] = [str(c).strip() for c in (getattr(args, "gate_cmd", None) or []) if str(c).strip()]
    lint_cmd = getattr(args, "lint_cmd", None)
    auto_lint = bool(getattr(args, "auto_lint", False))
    if lint_cmd:
        if str(lint_cmd).strip().lower() == "auto":
            auto_lint = True
        else:
            cmds.append(str(lint_cmd).strip())
    if auto_lint:
        resolved = resolve_auto_lint_cmd(draft_text, is_article=bool(getattr(args, "is_article", False)))
        if resolved and resolved not in cmds:
            cmds.append(resolved)
    return cmds


def _slice_hygiene_check(stage: str, full_text: str) -> str | None:
    """Return failure reason if the newly edited slice violates basic formatting hygiene."""
    _, slice_txt, _ = slice_stage_parts(stage, full_text)
    if not slice_txt:
        return "empty stage slice"
    no_code = re.sub(r"```[\s\S]*?```", "", slice_txt)
    if re.search(r"[\u2014\u2015]|(?<=\s)--(?=\s)", no_code):
        return f"{stage} slice contains prohibited emdash"
    if re.search(r"(?:^|(?<=\s))#[A-Za-z][A-Za-z0-9_]{1,}\b", no_code):
        return f"{stage} slice contains hashtag"
    if stage == "lead" and len(slice_txt.strip()) > 280:
        return f"lead slice exceeds 280 chars ({len(slice_txt.strip())})"
    if stage == "title" and len(slice_txt.strip().lstrip("# ")) > 120:
        return f"title slice exceeds 120 chars ({len(slice_txt.strip().lstrip('# '))})"
    return None


def _filter_gate_candidates(
    raw_cands: list[str],
    gate_cmds: list[str],
    *,
    strict_lint: bool,
    stage: str,
    rnd: int,
    attempt_tag: str,
    dropped_reasons: list[str],
    champ_ok: bool = True,
    champ_gate_score: tuple[int, int] = (0, 0),
    allow_equal_on_redteam: bool = False,
    champ_goodhart_count: int = 0,
    max_goodhart: int | None = None,
    draft_format: str = "auto",
    quoted_text: str = "",
    has_media: bool = False,
) -> list[tuple[int, str, bool, tuple[int, int], str]]:
    """Run deterministic gate commands over rewrite candidates with monotonic staged filtering."""
    valid: list[tuple[int, str, bool, tuple[int, int], str]] = []
    early_slice = stage in ("title", "hook", "lead")
    for cand_idx, cand in enumerate(raw_cands, start=1):
        hyg_err = _slice_hygiene_check(stage, cand) if early_slice else None
        if hyg_err:
            reason = f"Stage {stage} round {rnd}{attempt_tag} candidate {cand_idx} dropped (lint): {hyg_err}"
            print(f"[hillclimb] {reason}", file=sys.stderr)
            dropped_reasons.append(reason)
            continue
        if max_goodhart is not None:
            gh_flags = detect_goodhart_flags(
                cand,
                fmt=draft_format,
                has_quoted=bool(quoted_text),
                quoted_text=quoted_text,
                has_media=has_media,
            )
            if len(gh_flags) > max_goodhart and len(gh_flags) > champ_goodhart_count:
                reason = (
                    f"Stage {stage} round {rnd}{attempt_tag} candidate {cand_idx} "
                    f"dropped (goodhart): {', '.join(gh_flags)}"
                )
                print(f"[hillclimb] {reason}", file=sys.stderr)
                dropped_reasons.append(reason)
                continue
        c_ok, c_fails, c_warns, c_msg = run_gate_commands_detailed(gate_cmds, cand, strict_lint=strict_lint)
        c_score = (c_fails, c_warns)
        keep = c_ok
        if not keep:
            if early_slice or (allow_equal_on_redteam and c_fails == 0):
                keep = c_score <= champ_gate_score
            elif not champ_ok:
                keep = c_score < champ_gate_score
        if not keep:
            reason = f"Stage {stage} round {rnd}{attempt_tag} candidate {cand_idx} dropped (lint): {c_msg}"
            print(f"[hillclimb] {reason}", file=sys.stderr)
            dropped_reasons.append(reason)
        else:
            valid.append((cand_idx, cand, c_ok, c_score, c_msg))
    return valid


async def run_hillclimb_cmd(args: argparse.Namespace, *, call_fn: CallFn | None = None) -> dict[str, Any]:
    arch_w, algo_w, scoped_rules = load_profile_with_memory(Path(args.profile) if args.profile else None)
    api_key = "mock-key" if call_fn is not None else load_openrouter_key()
    guard = SpendGuard(args.budget_usd)
    caller = call_fn or default_openrouter_call
    strict_lint = bool(getattr(args, "strict_lint", False))
    patience = max(1, int(getattr(args, "patience", 2)))
    n_candidates = max(1, int(getattr(args, "candidates", 2)))
    holdout_size = max(0, int(getattr(args, "holdout_panel_size", DEFAULT_HOLDOUT_PANEL_SIZE)))
    temp = float(getattr(args, "temperature", DEFAULT_TEMPERATURE))
    staged_mode = str(getattr(args, "staged", "auto") or "auto")
    stage_override = str(getattr(args, "stages", "auto") or "auto")
    preserve_voice = str(getattr(args, "preserve_voice", "auto") or "auto")
    model_specs = _resolve_model_specs(args)
    primary_model = model_specs[0].model
    or_preset = str(getattr(args, "or_preset", "speed_fp8") or "speed_fp8")
    use_pairwise = bool(getattr(args, "pairwise", False))
    dist_gate, prop_ticks = _resolve_distribution_args(args)

    cur_text, truncated, orig_chars = _read_draft_text(Path(args.draft), args.max_chars)
    orig_draft_text = cur_text
    draft_format, targets = resolve_hillclimb_targets(cur_text, args)
    voice_mode = detect_voice_mode(cur_text, preserve_voice=preserve_voice, is_article=bool(args.is_article))
    min_raw = targets["min_raw"]
    min_stop = float(targets["min_stop"])
    min_bm = float(targets["min_bm"])
    min_copy_link = targets["min_copy_link"]
    min_dist_index = targets["min_dist_index"]
    max_dunk = float(targets["max_dunk"])
    max_neg = float(targets["max_neg"])
    max_ai_smell = targets.get("max_ai_smell")
    max_vuln = int(targets["max_vuln"])
    max_goodhart = targets["max_goodhart"]
    plateau_flush_rounds = max(0, int(getattr(args, "plateau_flush_rounds", 2)))
    plateau_eps = float(getattr(args, "plateau_eps", 0.3))

    stages = detect_stages(cur_text, stage_override, staged=staged_mode, is_article=bool(args.is_article))
    gate_cmds = _resolve_gate_cmds(args, cur_text)
    gate_cmd_str = " ; ".join(gate_cmds)
    history: list[dict[str, Any]] = []
    last_rt_res: dict[str, Any] = {"claims": [], "vulnerable_count": 0, "passed": True}
    last_rt_text: str | None = None

    qtxt = _resolve_quoted_text(args)
    scoped_hints = summarize_scoped_rules_for_mode(scoped_rules, mode=draft_format) if scoped_rules else []
    session_key = f"wt-hc-{args.seed}"
    panel0 = build_panel(args.panel_size, seed=args.seed)
    # Baseline full initial draft on panel0 for apples-to-apples before -> after -> holdout comparisons.
    full_init_txt, full_title_only = stage_eval_text("full", cur_text)
    cur_eval = await evaluate_draft(
        full_init_txt, panel0, api_key=api_key, guard=guard, model=primary_model,
        models=model_specs, or_preset=or_preset,
        archetype_weights=arch_w, algo_weights=algo_w,
        has_media=args.has_media, is_article=args.is_article,
        quoted_text=qtxt, session_key=session_key,
        temperature=temp, seed=args.seed, title_only=full_title_only, call_fn=call_fn,
        distribution_gate=dist_gate, propagation_ticks=prop_ticks,
        **_simulation_args(args),
        scoped_rules=scoped_rules, draft_mode=draft_format,
    )
    cur_eval["truncated"] = truncated
    cur_eval["orig_chars"] = orig_chars
    initial_metrics = dict(cur_eval["metrics"])
    last_eval_txt = full_init_txt
    last_eval_seed = args.seed

    global_round = 0
    seen_title_or_hook = False
    plateau_flushes_count = 0

    for stage in stages:
        no_improve_streak = 0
        stagnant_streak = 0
        flushed_in_stage = False
        for rnd in range(1, args.rounds + 1):
            if guard.cap_reached:
                break
            global_round += 1
            round_seed = args.seed if global_round == 1 else (args.seed + global_round * 97)
            round_panel = panel0 if round_seed == args.seed else build_panel(args.panel_size, seed=round_seed)
            eval_txt, eval_title_only = stage_eval_text(stage, cur_text)

            # Re-evaluate champion on this round's matched panel if stage slice or round seed changed.
            if eval_txt != last_eval_txt or round_seed != last_eval_seed:
                cur_eval = await evaluate_draft(
                    eval_txt, round_panel, api_key=api_key, guard=guard, model=primary_model,
                    models=model_specs, or_preset=or_preset,
                    archetype_weights=arch_w, algo_weights=algo_w,
                    has_media=args.has_media, is_article=args.is_article,
                    quoted_text=qtxt, session_key=session_key,
                    temperature=temp, seed=round_seed, title_only=eval_title_only, call_fn=call_fn,
                    distribution_gate=dist_gate, propagation_ticks=prop_ticks,
                    **_simulation_args(args),
                    scoped_rules=scoped_rules, draft_mode=draft_format,
                )
                cur_eval["truncated"] = truncated
                cur_eval["orig_chars"] = orig_chars
                last_eval_txt = eval_txt
                last_eval_seed = round_seed

            m = cur_eval["metrics"]
            lint_ok, lint_fails, lint_warns, lint_msg = run_gate_commands_detailed(
                gate_cmds, cur_text, strict_lint=strict_lint
            )
            champ_gate_score = (lint_fails, lint_warns)
            rt_res = {"passed": True, "vulnerable_count": 0, "claims": []}
            if args.red_team and stage in ("body", "thread", "full"):
                if last_rt_text == cur_text:
                    rt_res = last_rt_res
                else:
                    rt_res = await red_team_audit(
                        cur_text, api_key=api_key, guard=guard, model=args.model, caller=caller, voice_mode=voice_mode
                    )
                    last_rt_res = rt_res
                    last_rt_text = cur_text

            stage_lint_ok = (_slice_hygiene_check(stage, cur_text) is None) if stage in ("title", "hook", "lead") else lint_ok
            champ_gh_flags = detect_goodhart_flags(
                cur_text, fmt=draft_format, has_quoted=bool(qtxt), quoted_text=qtxt, has_media=bool(args.has_media)
            )
            passed_gate, unmet_reasons = check_hillclimb_targets(
                stage, m,
                lint_ok=stage_lint_ok,
                rt_vuln=int(rt_res.get("vulnerable_count", 0)),
                red_team_enabled=bool(args.red_team),
                min_stop=min_stop,
                min_bm=min_bm,
                max_dunk=max_dunk,
                max_neg=max_neg,
                max_ai_smell=max_ai_smell,
                max_vuln=max_vuln,
                min_raw=min_raw,
                min_copy_link=min_copy_link,
                min_dist_index=min_dist_index,
                all_stages=stages,
                goodhart_flags=champ_gh_flags,
                max_goodhart=max_goodhart,
            )

            # Log Round 0 baseline for the first round of this stage if targets already pass (or before rewriting).
            if rnd == 1:
                history.append({
                    "stage": stage,
                    "round": 0,
                    "action": "baseline",
                    "seed": round_seed,
                    "distribution_index": m["distribution_index"],
                    "raw_score": m["raw_score"],
                    "stop_rate": m["stop_rate"],
                    "p_bookmark": m["p_bookmark"],
                    "p_share_copy_link": m.get("p_share_copy_link", 0.0),
                    "p_quote_dunk": m["p_quote_dunk"],
                    "p_negative": m["p_negative"],
                    "p_ai_smell": m.get("p_ai_smell", 0.0),
                    "lint_ok": stage_lint_ok,
                    "lint_fails": lint_fails,
                    "lint_warns": lint_warns,
                    "red_team_ok": rt_res["passed"] and int(rt_res.get("vulnerable_count", 0)) <= max_vuln,
                    "red_team_vuln": int(rt_res.get("vulnerable_count", 0)),
                    "gate_passed": passed_gate,
                    "unmet_targets": unmet_reasons,
                    "plateau_flush_triggered": False,
                    "cache_hit_pct": round((guard.cached_tokens / max(1, guard.prompt_tokens)) * 100, 2),
                    "round_spend_usd": 0.0,
                    "dropped_reasons": [],
                })
            if passed_gate or guard.cap_reached:
                break

            spend_before = guard.spent_usd
            rt_fb = "" if rt_res["passed"] else json.dumps([c for c in rt_res["claims"] if c.get("verdict") != "BULLETPROOF"][:5])
            lock_th = seen_title_or_hook and stage == "body"

            trigger_flush = (
                plateau_flush_rounds > 0
                and stagnant_streak >= plateau_flush_rounds
                and not flushed_in_stage
            )
            fork_models_used: list[str] = []
            fork_pairwise: dict[str, Any] | None = None
            if trigger_flush:
                flushed_in_stage = True
                plateau_flushes_count += 1
                stagnant_streak = 0
                print(
                    f"[hillclimb] Stage {stage} round {rnd}: plateau flush-and-fork triggered across diverse models!",
                    file=sys.stderr,
                )
                cands = []
                # Fork 3 genuinely distinct angles/structures across diverse model families
                for fork_idx in range(3):
                    if guard.cap_reached:
                        break
                    f_model = model_specs[fork_idx % len(model_specs)].model
                    fork_models_used.append(f_model)
                    f_cands = await generate_rewrites(
                        stage, cur_text, cur_eval,
                        lint_feedback=lint_msg,
                        red_team_feedback=rt_fb,
                        api_key=api_key, guard=guard, model=f_model, caller=caller,
                        n_candidates=1, is_article=bool(args.is_article),
                        lint_cmd=gate_cmd_str, lock_title_hook=lock_th, voice_mode=voice_mode,
                        draft_format=draft_format, has_media=bool(args.has_media),
                        quoted_text=qtxt, plateau_flush=True, scoped_hints=scoped_hints,
                    )
                    cands.extend(f_cands)
            else:
                cands = await generate_rewrites(
                    stage, cur_text, cur_eval,
                    lint_feedback=lint_msg,
                    red_team_feedback=rt_fb,
                    api_key=api_key, guard=guard, model=args.model, caller=caller,
                    n_candidates=n_candidates, is_article=bool(args.is_article),
                    lint_cmd=gate_cmd_str, lock_title_hook=lock_th, voice_mode=voice_mode,
                    draft_format=draft_format, has_media=bool(args.has_media),
                    quoted_text=qtxt, plateau_flush=False, scoped_hints=scoped_hints,
                )

            dropped_reasons: list[str] = []
            valid_cands: list[tuple[int, str, bool, tuple[int, int], str]] = []

            rt_vuln_pending = bool(args.red_team) and int(rt_res.get("vulnerable_count", 0)) > max_vuln
            champ_gh_cnt = len(champ_gh_flags)
            if cands:
                valid_cands.extend(
                    _filter_gate_candidates(
                        cands, gate_cmds, strict_lint=strict_lint,
                        stage=stage, rnd=rnd, attempt_tag=" (fork)" if trigger_flush else "",
                        dropped_reasons=dropped_reasons,
                        champ_ok=lint_ok, champ_gate_score=champ_gate_score,
                        allow_equal_on_redteam=rt_vuln_pending,
                        champ_goodhart_count=champ_gh_cnt, max_goodhart=max_goodhart,
                        draft_format=draft_format, quoted_text=qtxt, has_media=bool(args.has_media),
                    )
                )
            else:
                reason = f"Stage {stage} round {rnd} candidate generation returned empty list (JSON/length failure)"
                print(f"[hillclimb] {reason}", file=sys.stderr)
                dropped_reasons.append(reason)

            # One corrective retry if 0 candidates parsed OR all candidates failed gates.
            if not valid_cands and not guard.cap_reached:
                retry_fb = "\n".join(dropped_reasons[-3:])
                print(f"[hillclimb] Stage {stage} round {rnd}: 0 surviving candidates; running 1 corrective retry.", file=sys.stderr)
                retry_cands = await generate_rewrites(
                    stage, cur_text, cur_eval,
                    lint_feedback=lint_msg,
                    red_team_feedback=rt_fb,
                    api_key=api_key, guard=guard, model=args.model, caller=caller,
                    n_candidates=1, is_article=bool(args.is_article),
                    lint_cmd=gate_cmd_str, lock_title_hook=lock_th, retry_reason=retry_fb, voice_mode=voice_mode,
                    draft_format=draft_format, has_media=bool(args.has_media),
                    quoted_text=qtxt, plateau_flush=trigger_flush, scoped_hints=scoped_hints,
                )
                if retry_cands:
                    valid_cands.extend(
                        _filter_gate_candidates(
                            retry_cands, gate_cmds, strict_lint=strict_lint,
                            stage=stage, rnd=rnd, attempt_tag=" (retry)", dropped_reasons=dropped_reasons,
                            champ_ok=lint_ok, champ_gate_score=champ_gate_score,
                            allow_equal_on_redteam=rt_vuln_pending,
                            champ_goodhart_count=champ_gh_cnt, max_goodhart=max_goodhart,
                            draft_format=draft_format, quoted_text=qtxt, has_media=bool(args.has_media),
                        )
                    )
                else:
                    dropped_reasons.append(f"Stage {stage} round {rnd} retry returned empty list")

            best_cand_text = cur_text
            best_cand_eval = cur_eval
            best_cand_lint_ok = lint_ok
            best_cand_gate_score = champ_gate_score
            champ_raw = m["raw_score"]
            improved = False

            for cand_idx, cand, c_lint_ok, c_gate_score, _ in valid_cands:
                if guard.cap_reached:
                    break
                c_eval_txt, c_title_only = stage_eval_text(stage, cand)
                ce = await evaluate_draft(
                    c_eval_txt, round_panel, api_key=api_key, guard=guard, model=primary_model,
                    models=model_specs, or_preset=or_preset,
                    archetype_weights=arch_w, algo_weights=algo_w,
                    has_media=args.has_media, is_article=args.is_article,
                    quoted_text=qtxt, session_key=session_key,
                    temperature=temp, seed=round_seed, title_only=c_title_only, call_fn=call_fn,
                    distribution_gate=dist_gate, propagation_ticks=prop_ticks,
                    **_simulation_args(args),
                    scoped_rules=scoped_rules, draft_mode=draft_format,
                )
                ok_accept, rej_reason = accept_hillclimb_candidate(
                    best_cand_eval["metrics"], ce["metrics"],
                    max_dunk=max_dunk, max_neg=max_neg,
                    best_lint_ok=best_cand_lint_ok, cand_lint_ok=c_lint_ok,
                    best_gate_score=best_cand_gate_score, cand_gate_score=c_gate_score,
                )
                if ok_accept:
                    best_cand_text = cand
                    best_cand_eval = ce
                    best_cand_lint_ok = c_lint_ok
                    best_cand_gate_score = c_gate_score
                    improved = True
                    last_eval_txt = c_eval_txt
                    last_eval_seed = round_seed
                else:
                    reason = f"Stage {stage} round {rnd} candidate {cand_idx} rejected ({rej_reason})"
                    print(f"[hillclimb] {reason}", file=sys.stderr)
                    dropped_reasons.append(reason)

            # When plateau flush-and-fork produced a challenger, verify via swapped-order pairwise before promoting!
            if trigger_flush and improved and best_cand_text != cur_text and not guard.cap_reached:
                fork_pairwise = await run_order_swapped_pairwise(
                    [
                        {"id": "champion", "label": "stalled_champion", "text": cur_text},
                        {"id": "fork", "label": "plateau_fork", "text": best_cand_text},
                    ],
                    api_key=api_key,
                    guard=guard,
                    judge_models=model_specs,
                    or_preset=or_preset,
                    session_key=f"wt-fork-pw-{args.seed}-r{rnd}",
                    voice_mode="A" if draft_format in MODE_A_FORMATS else "B",
                    call_fn=call_fn,
                )
                if fork_pairwise.get("winner_id") == "champion":
                    improved = False
                    best_cand_text = cur_text
                    best_cand_eval = cur_eval
                    dropped_reasons.append("plateau fork rejected by swapped-order pairwise check (champion held)")

            raw_gain = round(best_cand_eval["metrics"]["raw_score"] - champ_raw, 4)
            if improved:
                cur_text, cur_eval = best_cand_text, best_cand_eval
                cur_eval["truncated"] = truncated
                cur_eval["orig_chars"] = orig_chars
                no_improve_streak = 0
                stagnant_streak = 0 if raw_gain >= plateau_eps else (stagnant_streak + 1)
                if args.red_team and stage in ("body", "thread", "full") and not guard.cap_reached:
                    rt_res = await red_team_audit(
                        cur_text, api_key=api_key, guard=guard, model=args.model, caller=caller, voice_mode=voice_mode
                    )
                    last_rt_res = rt_res
                    last_rt_text = cur_text
            else:
                no_improve_streak += 1
                stagnant_streak += 1

            cm = cur_eval["metrics"]
            after_lint_ok, after_fails, after_warns, _ = (
                run_gate_commands_detailed(gate_cmds, cur_text, strict_lint=strict_lint)
                if improved
                else (lint_ok, lint_fails, lint_warns, lint_msg)
            )
            after_stage_lint_ok = (_slice_hygiene_check(stage, cur_text) is None) if stage in ("title", "hook", "lead") else after_lint_ok
            after_gh_flags = detect_goodhart_flags(
                cur_text, fmt=draft_format, has_quoted=bool(qtxt), quoted_text=qtxt, has_media=bool(args.has_media)
            )
            after_passed, after_unmet = check_hillclimb_targets(
                stage, cm,
                lint_ok=after_stage_lint_ok,
                rt_vuln=int(rt_res.get("vulnerable_count", 0)),
                red_team_enabled=bool(args.red_team),
                min_stop=min_stop,
                min_bm=min_bm,
                max_dunk=max_dunk,
                max_neg=max_neg,
                max_ai_smell=max_ai_smell,
                max_vuln=max_vuln,
                min_raw=min_raw,
                min_copy_link=min_copy_link,
                min_dist_index=min_dist_index,
                all_stages=stages,
                goodhart_flags=after_gh_flags,
                max_goodhart=max_goodhart,
            )
            hist_item: dict[str, Any] = {
                "stage": stage,
                "round": rnd,
                "action": ("fork_rewrite" if (trigger_flush and improved) else ("rewrite" if improved else ("fork_no_change" if trigger_flush else "no_change"))),
                "seed": round_seed,
                "candidates_generated": len(cands),
                "candidates_passed_gates": len(valid_cands),
                "paired_champion_raw": champ_raw,
                "best_candidate_raw": cm["raw_score"],
                "raw_delta": round(cm["raw_score"] - champ_raw, 4),
                "distribution_index": cm["distribution_index"],
                "raw_score": cm["raw_score"],
                "stop_rate": cm["stop_rate"],
                "p_bookmark": cm["p_bookmark"],
                "p_share_copy_link": cm.get("p_share_copy_link", 0.0),
                "p_quote_dunk": cm["p_quote_dunk"],
                "p_negative": cm["p_negative"],
                "p_ai_smell": cm.get("p_ai_smell", 0.0),
                "lint_ok": after_stage_lint_ok,
                "lint_fails": after_fails,
                "lint_warns": after_warns,
                "red_team_ok": rt_res["passed"] and int(rt_res.get("vulnerable_count", 0)) <= max_vuln,
                "red_team_vuln": int(rt_res.get("vulnerable_count", 0)),
                "gate_passed": after_passed,
                "unmet_targets": after_unmet,
                "plateau_flush_triggered": trigger_flush,
                "cache_hit_pct": round((guard.cached_tokens / max(1, guard.prompt_tokens)) * 100, 2),
                "round_spend_usd": round(guard.spent_usd - spend_before, 6),
                "dropped_reasons": dropped_reasons,
            }
            if trigger_flush:
                hist_item["fork_models"] = fork_models_used
                if fork_pairwise is not None:
                    hist_item["fork_pairwise"] = fork_pairwise
            history.append(hist_item)
            if after_passed:
                break
            # Allow one plateau flush-and-fork attempt before early-stopping on patience!
            can_still_flush = (
                plateau_flush_rounds > 0
                and not flushed_in_stage
                and rnd < args.rounds
                and stagnant_streak >= plateau_flush_rounds
            )
            if no_improve_streak >= patience and not can_still_flush:
                print(f"[hillclimb] Stage {stage} stopping early on plateau (patience={patience}).", file=sys.stderr)
                break

        if stage in ("title", "hook"):
            seen_title_or_hook = True

    # Ensure final_eval always reflects the FULL final draft on canonical panel0 (`args.seed`).
    full_final_txt, _ = stage_eval_text("full", cur_text)
    if (last_eval_txt != full_final_txt or last_eval_seed != args.seed) and not guard.cap_reached:
        cur_eval = await evaluate_draft(
            full_final_txt, panel0, api_key=api_key, guard=guard, model=primary_model,
            models=model_specs, or_preset=or_preset,
            archetype_weights=arch_w, algo_weights=algo_w,
            has_media=args.has_media, is_article=args.is_article,
            quoted_text=qtxt, session_key=session_key,
            temperature=temp, seed=args.seed, call_fn=call_fn,
            distribution_gate=dist_gate, propagation_ticks=prop_ticks,
            **_simulation_args(args),
            scoped_rules=scoped_rules, draft_mode=draft_format,
        )
        cur_eval["truncated"] = truncated
        cur_eval["orig_chars"] = orig_chars

    if args.red_team and last_rt_text != cur_text and not guard.cap_reached:
        last_rt_res = await red_team_audit(
            cur_text, api_key=api_key, guard=guard, model=primary_model, caller=caller, voice_mode=voice_mode
        )

    # Strictly sealed off-loop held-out validation (runs ONLY AFTER optimization exits — zero mutator leakage!).
    # Evaluates BOTH v0 and final on the exact same unseen N=40 panel to compute true sealed v0 -> final lift/$!
    holdout_eval: dict[str, Any] | None = None
    holdout_metrics: dict[str, float] | None = None
    sealed_holdout: dict[str, Any] | None = None
    goodhart_gap: float | None = None
    holdout_targets_passed: bool | None = None
    if holdout_size > 0 and not guard.cap_reached:
        holdout_seed = args.seed + 100003
        holdout_panel = build_panel(holdout_size, seed=holdout_seed)
        holdout_eval = await evaluate_draft(
            full_final_txt, holdout_panel, api_key=api_key, guard=guard, model=primary_model,
            models=model_specs, or_preset=or_preset,
            archetype_weights=arch_w, algo_weights=algo_w,
            has_media=args.has_media, is_article=args.is_article,
            quoted_text=qtxt, session_key=f"wt-sealed-final-{holdout_seed}",
            temperature=temp, seed=holdout_seed, call_fn=call_fn,
            distribution_gate=dist_gate, propagation_ticks=prop_ticks,
            **_simulation_args(args),
            scoped_rules=scoped_rules, draft_mode=draft_format,
        )
        holdout_metrics = holdout_eval["metrics"]
        goodhart_gap = round(holdout_metrics["raw_score"] - cur_eval["metrics"]["raw_score"], 4)
        final_lint_ok, _ = run_gate_commands(gate_cmds, cur_text, strict_lint=strict_lint)
        holdout_targets_passed, _ = check_hillclimb_targets(
            "full", holdout_metrics,
            lint_ok=final_lint_ok,
            rt_vuln=int(last_rt_res.get("vulnerable_count", 0)),
            red_team_enabled=bool(args.red_team),
            min_stop=min_stop,
            min_bm=min_bm,
            max_dunk=max_dunk,
            max_neg=max_neg,
            max_ai_smell=max_ai_smell,
            max_vuln=max_vuln,
            min_raw=min_raw,
            min_copy_link=min_copy_link,
            min_dist_index=min_dist_index,
            goodhart_flags=detect_goodhart_flags(
                cur_text, fmt=draft_format, has_quoted=bool(qtxt), quoted_text=qtxt, has_media=bool(args.has_media)
            ),
            max_goodhart=max_goodhart,
        )
        # Also evaluate v0 on the exact same sealed holdout panel for apples-to-apples v0 -> final lift/$
        if cur_text != orig_draft_text and not guard.cap_reached:
            v0_holdout_eval = await evaluate_draft(
                full_init_txt, holdout_panel, api_key=api_key, guard=guard, model=primary_model,
                models=model_specs, or_preset=or_preset,
                archetype_weights=arch_w, algo_weights=algo_w,
                has_media=args.has_media, is_article=args.is_article,
                quoted_text=qtxt, session_key=f"wt-sealed-v0-{holdout_seed}",
                temperature=temp, seed=holdout_seed, call_fn=call_fn,
                distribution_gate=dist_gate, propagation_ticks=prop_ticks,
                **_simulation_args(args),
                scoped_rules=scoped_rules, draft_mode=draft_format,
            )
            v0_hm = v0_holdout_eval["metrics"]
        else:
            v0_hm = holdout_metrics
        sealed_lift = round(holdout_metrics["raw_score"] - v0_hm["raw_score"], 4)
        denom_usd = guard.spent_usd if guard.spent_usd > 1e-9 else 0.0
        sealed_holdout = {
            "sealed_off_loop": True,
            "holdout_seed": holdout_seed,
            "panel_size": int(holdout_metrics["n_valid"]),
            "v0_raw": round(v0_hm["raw_score"], 4),
            "final_raw": round(holdout_metrics["raw_score"], 4),
            "raw_lift": sealed_lift,
            "lift_per_dollar": round(sealed_lift / denom_usd, 2) if denom_usd > 0 else 0.0,
            "v0_ai_smell": round(v0_hm.get("p_ai_smell", 0.0), 4),
            "final_ai_smell": round(holdout_metrics.get("p_ai_smell", 0.0), 4),
            "v0_stop_rate": round(v0_hm["stop_rate"], 4),
            "final_stop_rate": round(holdout_metrics["stop_rate"], 4),
        }

    pairwise_finals: dict[str, Any] | None = None
    if use_pairwise and cur_text != orig_draft_text and not guard.cap_reached:
        pairwise_finals = await run_order_swapped_pairwise(
            [
                {"id": "baseline", "label": "baseline_draft", "text": orig_draft_text},
                {"id": "final", "label": "optimized_draft", "text": cur_text},
            ],
            api_key=api_key,
            guard=guard,
            judge_models=model_specs,
            or_preset=or_preset,
            session_key=f"wt-hc-pw-{args.seed}",
            voice_mode="A" if draft_format in MODE_A_FORMATS else "B",
            call_fn=call_fn,
        )

    goodhart_flags = detect_goodhart_flags(
        cur_text, fmt=draft_format, has_quoted=bool(qtxt), quoted_text=qtxt, has_media=bool(args.has_media)
    )
    goodhart_ok = max_goodhart is None or len(goodhart_flags) <= max_goodhart
    cache_pct = round((guard.cached_tokens / max(1, guard.prompt_tokens)) * 100, 2)

    if args.out:
        Path(args.out).write_text(cur_text, encoding="utf-8")
    payload: dict[str, Any] = {
        "mode": "hillclimb",
        "models": [s.model for s in model_specs],
        "format": draft_format,
        "voice_mode": voice_mode or None,
        "staged": staged_mode,
        "stages": stages,
        "plateau_flushes": plateau_flushes_count,
        "targets": {
            "min_raw": min_raw,
            "min_stop": min_stop,
            "min_bm": min_bm,
            "min_copy_link": min_copy_link,
            "min_dist_index": min_dist_index,
            "max_dunk": max_dunk,
            "max_neg": max_neg,
            "max_ai_smell": max_ai_smell,
            "max_vuln": max_vuln if args.red_team else None,
            "max_goodhart": max_goodhart,
            "strict_lint": strict_lint,
            "patience": patience,
            "plateau_flush_rounds": plateau_flush_rounds,
            "plateau_eps": plateau_eps,
            "holdout_panel_size": holdout_size,
        },
        "spend_usd": round(guard.spent_usd, 6),
        "cache_hit_pct": cache_pct,
        "parse_telemetry": {
            "http_completed": guard.http_completed,
            "parse_ok": guard.parse_ok,
            "parse_failed": guard.parse_failed,
            "parse_ok_rate": guard.parse_ok_rate,
            "truncated_calls": guard.truncated_calls,
        },
        "inter_model_disagreement": cur_eval.get("inter_model_disagreement"),
        "truncated": truncated,
        "orig_chars": orig_chars,
        "initial_metrics": initial_metrics,
        "final_metrics": cur_eval["metrics"],
        "holdout_metrics": holdout_metrics,
        "sealed_holdout": sealed_holdout,
        "goodhart_gap": goodhart_gap,
        "holdout_targets_passed": holdout_targets_passed,
        "goodhart_flags": goodhart_flags,
        "goodhart_ok": goodhart_ok,
        "proof_receipt": build_proof_receipt(
            "hillclimb",
            draft_text=cur_text,
            metrics=cur_eval["metrics"],
            spend_usd=guard.spent_usd,
            cache_hit_pct=cache_pct,
            parse_ok_rate=guard.parse_ok_rate,
            goodhart_flags=goodhart_flags,
            sealed_holdout=sealed_holdout,
        ),
        "red_team_audit": last_rt_res,
        "red_team_claims": last_rt_res["claims"],
        "history": history,
        "final_text": cur_text,
    }
    if "distribution_gate" in cur_eval:
        payload["distribution_gate"] = cur_eval["distribution_gate"]
    if "applied_scoped_rules" in cur_eval:
        payload["applied_scoped_rules"] = cur_eval["applied_scoped_rules"]
    if pairwise_finals is not None:
        payload["pairwise_finals"] = pairwise_finals
    if args.out_json:
        Path(args.out_json).write_text(json.dumps(payload, indent=2), encoding="utf-8")
    print(format_hillclimb_markdown(payload, cur_eval))
    return payload


async def run_calibrate_cmd(args: argparse.Namespace, *, call_fn: CallFn | None = None) -> dict[str, Any]:
    posts = load_posts_file(Path(args.posts))
    by_post: dict[str, list[dict[str, Any]]] = {}
    guard = SpendGuard(args.budget_usd)
    temp = float(getattr(args, "temperature", DEFAULT_TEMPERATURE))

    if args.sim_cache and Path(args.sim_cache).is_file():
        cached = json.loads(Path(args.sim_cache).read_text(encoding="utf-8"))
        for row in cached:
            by_post.setdefault(str(row["post_id"]), []).append(row)
    else:
        api_key = "mock-key" if call_fn is not None else load_openrouter_key()
        panel = build_panel(args.panel_size, seed=args.seed)
        all_rows: list[dict[str, Any]] = []
        dist_gate, prop_ticks = _resolve_distribution_args(args)
        for p in posts:
            if guard.cap_reached:
                break
            res = await evaluate_draft(
                p["text"], panel, api_key=api_key, guard=guard, model=args.model,
                has_media=bool(p.get("has_media")), is_article=bool(p.get("is_article")),
                session_key=f"wt-cal-{args.seed}",
                distribution_gate=dist_gate, propagation_ticks=prop_ticks,
                **_simulation_args(args),
                temperature=temp, seed=args.seed, call_fn=call_fn,
            )
            for row in res["raw_results"]:
                row["post_id"] = p["id"]
                all_rows.append(row)
            by_post[p["id"]] = res["raw_results"]
        if args.sim_cache:
            Path(args.sim_cache).write_text(json.dumps(all_rows, indent=2), encoding="utf-8")

    out_p = Path(args.profile_out)
    prior_path = Path(args.profile) if getattr(args, "profile", None) else (out_p if out_p.is_file() else None)
    existing_profile = (
        json.loads(prior_path.read_text(encoding="utf-8"))
        if (prior_path and prior_path.is_file())
        else None
    )
    profile = fit_calibration_profile(
        posts,
        by_post,
        include_struct=not args.no_struct,
        seed=args.seed,
        existing_profile=existing_profile,
        backend=getattr(args, "backend", "auto"),
        bootstrap_samples=getattr(args, "bootstrap", 0),
    )
    profile["spend_usd"] = round(guard.spent_usd, 6)
    out_p.parent.mkdir(parents=True, exist_ok=True)
    out_p.write_text(json.dumps(profile, indent=2), encoding="utf-8")
    print(json.dumps(profile, indent=2))
    return profile


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description="Wind Tunnel social simulator and X Heavy-Ranker optimizer.")
    sub = p.add_subparsers(dest="command", required=True)

    def add_common(sp: argparse.ArgumentParser) -> None:
        sp.add_argument("--model", default=DEFAULT_MODEL)
        sp.add_argument("--models", default=None, help="Comma-separated model specs with optional :weight (e.g. deepseek/...:50,qwen/...:25,google/...:25).")
        sp.add_argument("--panel", default=None, choices=tuple(sorted(PANEL_PRESETS.keys())), help="Named heterogeneous model panel preset (deepseek | diverse-3 | diverse-4).")
        sp.add_argument("--or-preset", default="speed_fp8", choices=("speed_fp8", "cheap", "default"), help="OpenRouter routing preset for open-weight shards (default: speed_fp8).")
        sp.add_argument("--panel-size", type=int, default=60)
        sp.add_argument("--budget-usd", type=float, default=0.50)
        sp.add_argument("--seed", type=int, default=20261208)
        sp.add_argument("--temperature", type=float, default=DEFAULT_TEMPERATURE, help=f"Judge sampling temperature (default: {DEFAULT_TEMPERATURE}).")
        sp.add_argument("--profile", default=None, help="Optional calibrated profile JSON.")
        sp.add_argument(
            "--distribution-gate",
            default="off",
            choices=("off", "jev", "heuristic"),
            help="Algorithmic For-You exposure gate before persona eval (default: off).",
        )
        sp.add_argument(
            "--propagation-ticks",
            type=int,
            default=0,
            help="Simulate 0..2 quote/reply spillover ticks across bridged cohorts when distribution gate is active (default: 0).",
        )
        sp.add_argument("--monte-carlo", type=int, default=0, metavar="N", help="Simulate N stochastic cascades per gated draft.")
        sp.add_argument("--backend", choices=("auto", "c", "python"), default="auto")
        sp.add_argument("--has-media", action="store_true")
        sp.add_argument("--is-article", action="store_true")
        sp.add_argument(
            "--mode",
            dest="content_mode",
            default="auto",
            choices=("auto", "quote", "post", "long_post", "thread", "article"),
            help="Explicit Two-Mode format override: Mode A (quote | post) vs Mode B (long_post | thread | article).",
        )
        sp.add_argument("--title-only", action="store_true", help="Evaluate bare headline with explicit title-only framing.")
        sp.add_argument("--quoted-text", default=None, help="Optional quoted post text shown in card.")
        sp.add_argument("--quoted-file", default=None, help="Optional file containing quoted post text.")
        sp.add_argument("--max-chars", type=int, default=DEFAULT_MAX_CHARS, help=f"Maximum characters read from drafts (default: {DEFAULT_MAX_CHARS}).")
        sp.add_argument("--out-json", default=None)

    sp_diag = sub.add_parser("diagnose", help="Simulate audience panel and diagnose scroll-past/dunk triggers.")
    sp_diag.add_argument("draft", help="Path to draft post or article file.")
    add_common(sp_diag)
    sp_diag.set_defaults(panel_size=100)
    sp_diag.add_argument("--out-md", default=None)

    sp_ab = sub.add_parser("ab", help="Matched blind multi-variant bake-off.")
    sp_ab.add_argument("variants", nargs="+", help="Paths to 2+ candidate draft files.")
    add_common(sp_ab)
    sp_ab.set_defaults(panel_size=50)
    sp_ab.add_argument("--max-dunk", type=float, default=0.08, help="Max quote-dunk ceiling when selecting winner (default: 0.08).")
    sp_ab.add_argument("--max-neg", type=float, default=0.08, help="Max negative-feedback ceiling when selecting winner (default: 0.08).")
    sp_ab.add_argument("--pairwise", action="store_true", help="Run anonymized order-swapped (A,B)/(B,A) pairwise finals on top contenders.")
    sp_ab.add_argument("--pairwise-top-k", type=int, default=3, help="Number of top A/B contenders to enter order-swapped pairwise finals (default: 3).")

    sp_hc = sub.add_parser("hillclimb", help="Staged iterative optimizer with paired rounds, multi-gate retries, and held-out check.")
    sp_hc.add_argument("draft", help="Path to starting draft file.")
    add_common(sp_hc)
    sp_hc.set_defaults(panel_size=40, budget_usd=0.80, _from_cli=True)
    sp_hc.add_argument("--pairwise", action="store_true", help="Run order-swapped (A,B)/(B,A) pairwise verification comparing baseline vs optimized draft.")
    sp_hc.add_argument("--staged", default="auto", choices=("auto", "off", "thread", "article"), help="Staged optimization mode (default: auto).")
    sp_hc.add_argument("--stages", default="auto", help="Override stage list (auto | title,hook,body | lead,thread | full).")
    sp_hc.add_argument("--preserve-voice", default="auto", choices=("auto", "on", "off"), help="Preserve literary/essay voice instead of X-thread tables/cards (default: auto).")
    sp_hc.add_argument("--max-rounds", "--rounds", dest="rounds", type=int, default=2, help="Max rewrite rounds per stage (default: 2).")
    sp_hc.add_argument("--patience", type=int, default=2, help="Early-stop stage after N non-improving rounds (default: 2).")
    sp_hc.add_argument("--plateau-flush-rounds", type=int, default=2, help="Flush draft & fork 3 angles across models after N stagnant rounds (default: 2; 0 disables).")
    sp_hc.add_argument("--plateau-eps", type=float, default=0.3, help="Minimum raw_score gain to reset plateau flush counter (default: 0.3).")
    sp_hc.add_argument("--candidates", type=int, default=2, help="Candidate rewrites generated per round (default: 2).")
    sp_hc.add_argument("--holdout-panel-size", type=int, default=DEFAULT_HOLDOUT_PANEL_SIZE, help=f"Fresh unseen persona panel size for final validation (0 to disable; default: {DEFAULT_HOLDOUT_PANEL_SIZE}).")
    sp_hc.add_argument("--gate-cmd", action="append", default=[], help="Repeatable deterministic gate command receiving draft file path.")
    sp_hc.add_argument("--lint-cmd", default=None, help="External lint command (alias appended to --gate-cmd; 'auto' detects sibling x/scripts/lint_x.py).")
    sp_hc.add_argument("--auto-lint", action="store_true", help="Automatically run sibling x/scripts/lint_x.py if present.")
    sp_hc.add_argument("--strict-lint", action="store_true", help="Treat linter WARN lines as failures.")
    sp_hc.add_argument("--red-team", action="store_true", help="Run adversarial claim audit before passing Body/Thread/Full stage.")
    sp_hc.add_argument("--min-raw", type=float, default=None, help="Minimum Raw Algo Score target (default: 19.5 post/article, 20.5 thread; 0 disables).")
    sp_hc.add_argument("--min-stop", "--target-stop", dest="target_stop", type=float, default=None, help="Minimum 3-sec stop rate (default: 0.90).")
    sp_hc.add_argument("--min-bm", "--target-bm", dest="target_bm", type=float, default=None, help="Minimum bookmark probability (default: 0.65 post/article, 0.70 thread).")
    sp_hc.add_argument("--min-copy-link", type=float, default=None, help="Minimum share-via-copy-link probability (default: 0.35 post/article, 0.38 thread; 0 disables).")
    sp_hc.add_argument("--min-dist-index", type=float, default=None, help="Minimum Distribution Index (0-100).")
    sp_hc.add_argument("--max-dunk", type=float, default=None, help="Max quote-dunk rate ceiling (default: 0.03).")
    sp_hc.add_argument("--max-neg", type=float, default=None, help="Max negative-feedback rate ceiling (default: 0.03).")
    sp_hc.add_argument("--max-ai-smell", type=float, default=None, help="Max AI-smell probability ceiling (default: 0.25 Mode A, 0.35 Mode B; 0 disables).")
    sp_hc.add_argument("--max-vuln", type=int, default=None, help="Max allowed VULNERABLE_TO_DUNK claims when --red-team is set (default: 0).")
    sp_hc.add_argument("--max-goodhart", type=int, default=None, help="Max allowed Goodhart cliché flags (default: 0; -1 disables).")
    sp_hc.add_argument("--out", default=None, help="Output file path for winning draft.")

    sp_cal = sub.add_parser("calibrate", help="Tune weights against past X posts CSV/JSONL.")
    sp_cal.add_argument("posts", help="Path to CSV, JSONL, or JSON post history.")
    sp_cal.add_argument("--profile-out", required=True, help="Output path for tuned profile JSON.")
    sp_cal.add_argument("--sim-cache", default=None, help="Optional cached simulation JSON path.")
    sp_cal.add_argument("--bootstrap", type=int, default=0, metavar="N", help="Train resamples for 95%% intervals.")
    sp_cal.add_argument("--no-struct", action="store_true")
    add_common(sp_cal)
    sp_cal.set_defaults(panel_size=20, budget_usd=0.60)

    return p


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if args.command == "diagnose":
        asyncio.run(run_diagnose_cmd(args))
    elif args.command == "ab":
        asyncio.run(run_ab_cmd(args))
    elif args.command == "hillclimb":
        asyncio.run(run_hillclimb_cmd(args))
    elif args.command == "calibrate":
        asyncio.run(run_calibrate_cmd(args))
    return 0


if __name__ == "__main__":
    sys.exit(main())
