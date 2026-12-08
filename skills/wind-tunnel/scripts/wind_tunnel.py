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
    compute_x_algo_score,
    extract_post_signals,
    fit_calibration_profile,
    load_posts_file,
)

DEFAULT_MODEL = "deepseek/deepseek-v4.1-flash-1017"
OPENROUTER_URL = "https://openrouter.ai/api/v1/chat/completions"
MAX_CONCURRENCY_CEILING = 40
DEFAULT_MAX_CHARS = 16000
_JSON_FENCE_RE = re.compile(r"```(?:json)?\s*([\s\S]*?)```", re.IGNORECASE)
_THREAD_DIV_RE = re.compile(r"^\s*-{3,}\s*$")
_LINT_WARN_RE = re.compile(r"^\s*WARN(?:\b|:)", re.IGNORECASE | re.MULTILINE)
_LINT_FAIL_RE = re.compile(r"^\s*FAIL(?:\b|:)", re.IGNORECASE | re.MULTILINE)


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
}


def build_panel(panel_size: int = 100, seed: int = 20261208) -> list[Persona]:
    """Build a deterministic stratified panel across all 10 archetypes."""
    rng = random.Random(seed)
    archetypes = list(ARCHETYPE_SPECS.keys())
    per_arch = max(1, panel_size // len(archetypes))
    rem = max(0, panel_size - per_arch * len(archetypes))
    panel: list[Persona] = []
    idx = 0
    for a_i, arch in enumerate(archetypes):
        spec = ARCHETYPE_SPECS[arch]
        count = per_arch + (1 if a_i < rem else 0)
        for j in range(count):
            panel.append(
                Persona(
                    persona_id=f"P{idx:03d}_{arch}_{j}",
                    archetype=arch,
                    archetype_label=spec["label"],
                    platform_context=spec["contexts"][j % len(spec["contexts"])],
                    role=spec["roles"][j % len(spec["roles"])],
                    years_exp=rng.randint(3, 15),
                    self_report=spec["self_reports"][j % len(spec["self_reports"])],
                    attention_budget=spec["budgets"][j % len(spec["budgets"])],
                    action_temperament=spec["temperaments"][j % len(spec["temperaments"])],
                    pet_peeve=spec["peeves"][j % len(spec["peeves"])],
                    conversion_bar=spec["bars"][j % len(spec["bars"])],
                )
            )
            idx += 1
    return panel[:panel_size]


class SpendGuard:
    """Thread/async-safe atomic USD budget circuit breaker."""

    def __init__(self, max_usd: float) -> None:
        self.max_usd = float(max_usd)
        self.spent_usd = 0.0
        self.reserved_usd = 0.0
        self.prompt_tokens = 0
        self.completion_tokens = 0
        self.cached_tokens = 0
        self.calls_ok = 0
        self.calls_failed = 0
        self.cap_reached = False
        self._lock = asyncio.Lock()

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

    async def release(self, est: float, *, failed: bool = True) -> None:
        async with self._lock:
            self.reserved_usd = max(0.0, self.reserved_usd - est)
            if failed:
                self.calls_failed += 1


class AIMDLimiter:
    """Adaptive concurrency limiter (Inspect-style AIMD, capped <= 40)."""

    def __init__(self, initial: int = 24, min_conc: int = 4, max_conc: int = 38) -> None:
        self.min_conc = max(1, min_conc)
        self.max_conc = min(MAX_CONCURRENCY_CEILING, max(self.min_conc, max_conc))
        self.limit = min(self.max_conc, max(self.min_conc, initial))
        self.in_flight = 0
        self.streak = 0
        self._cond = asyncio.Condition()
        self._last_shrink = 0.0

    async def acquire(self) -> None:
        async with self._cond:
            while self.in_flight >= self.limit:
                await self._cond.wait()
            self.in_flight += 1

    async def release(self, *, throttle: bool = False, ok: bool = False) -> None:
        async with self._cond:
            self.in_flight = max(0, self.in_flight - 1)
            now = time.monotonic()
            if throttle and now - self._last_shrink > 2.0:
                self.limit = max(self.min_conc, int(self.limit * 0.7))
                self._last_shrink = now
                self.streak = 0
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
    """Parse JSON object from model output, tolerating fenced blocks."""
    text = raw.strip()
    m = _JSON_FENCE_RE.search(text)
    if m:
        text = m.group(1).strip()
    else:
        s, e = text.find("{"), text.rfind("}")
        if s != -1 and e > s:
            text = text[s : e + 1]
    obj = json.loads(text)
    if not isinstance(obj, dict):
        raise ValueError("Expected JSON object")
    return obj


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
        "   - `p_share_copy_link`: Copy-link share to friend DM or team chat (`ShareViaCopyLinkWeight = 20.0`).\n"
        "   - `p_follow`: Clicking Follow after reading.\n"
        "   - `p_negative`: 'Not interested' / mute / block (spam, promo fluff, insider beef, AI slop, engagement bait).\n"
        "   - `dwell_secs`: Realistic seconds spent reading (0.5-3.0s if scrolled past; 5-25s short post; 30-150s deep read).\n"
        "4. VERBATIM TRIGGER & NATURAL VOICE:\n"
        "   - Copy the exact verbatim phrase from the post that caused your decision into `trigger_line`.\n"
        "   - Write 1 unfiltered gut-reaction sentence in `internal_monologue`.\n"
        "   - Only populate `dunk_or_reply_text` when `reaction_tag` is `skeptical_reply`, `cringe_dunk`, `debate_quote`, "
        "or `constructive_reply`; otherwise set it to empty string \"\".\n\n"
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
        '  "dwell_secs": <0.0-180.0>,\n'
        '  "trigger_line": "<exact verbatim substring>",\n'
        '  "internal_monologue": "<1 unfiltered sentence>",\n'
        '  "dunk_or_reply_text": "<1-2 natural sentences if replying/dunking else empty>"\n'
        "}"
    )


def build_persona_user_prompt(
    persona: Persona,
    text: str,
    signals: dict[str, Any],
    *,
    quoted_text: str = "",
) -> str:
    """Build user prompt with shared post content FIRST for prefix-cache reuse across personas."""
    fold, body = split_fold_and_body(text)
    fmt = "X Article" if signals.get("is_article") else ("Quote Post" if quoted_text else "Post")
    meta = (
        f"Format: {fmt} | Attached Media: {'Yes' if signals.get('has_media') else 'No'} | "
        f"External Link: {'Yes' if signals.get('has_external_url') else 'No'}"
    )
    parts = [
        f"POST METADATA: {meta}",
        "",
        f"=== ABOVE THE FOLD (FIRST 240 CHARS VISIBLE WHILE SCROLLING) ===\n{fold}",
    ]
    if quoted_text:
        parts.append(f"\n=== QUOTED POST SHOWN IN CARD ===\n{quoted_text[:500]}")
    if body:
        parts.append(f"\n=== REMAINDER OF POST (ONLY READ IF YOU STOPPED) ===\n{body}")
    parts.extend([
        "",
        f"PERSONA CARD ({persona.persona_id} | {persona.archetype}):",
        f"Context: {persona.platform_context} | Role: {persona.role} ({persona.years_exp} yrs exp)",
        f'Self-Report: "{persona.self_report}"',
        f"Attention Budget: {persona.attention_budget}",
        f"Temperament: {persona.action_temperament}",
        f"Pet Peeve: {persona.pet_peeve}",
        f"Conversion Bar: {persona.conversion_bar}",
    ])
    return "\n".join(parts)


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
    temperature: float = 0.45,
) -> tuple[dict[str, Any] | None, float]:
    """Execute one OpenRouter call with SpendGuard reservation, AIMD backoff, and 402/429 retry."""
    est_in = int((len(system_prompt) + len(user_prompt)) / 3.2) + 80
    for attempt in range(5):
        await limiter.acquire()
        est = guard.estimate_cost(est_in, max_tokens)
        if not await guard.try_reserve(est):
            await limiter.release(throttle=False, ok=False)
            return None, 0.0
        throttle = False
        ok_call = False
        backoff = 0.5
        try:
            payload = {
                "model": model,
                "messages": [
                    {"role": "system", "content": system_prompt},
                    {"role": "user", "content": user_prompt},
                ],
                "temperature": temperature,
                "max_tokens": max_tokens,
                "reasoning": {"effort": "none"},
                "response_format": {"type": "json_object"},
                "session_id": session_key,
                "prompt_cache_key": session_key,
                "provider": {"quantizations": ["fp8"], "max_price": {"prompt": 0.14, "completion": 0.40}, "allow_fallbacks": True},
            }
            headers = {
                "Authorization": f"Bearer {api_key}",
                "Content-Type": "application/json",
            }
            status, raw, hdrs = await _http_post_json(session, OPENROUTER_URL, payload, headers)
            if status in (429, 402, 500, 502, 503, 504):
                await guard.release(est, failed=False)
                if status == 402 and "in_flight" not in raw and "retry-after" not in hdrs:
                    await guard.release(0.0, failed=True)
                    return None, 0.0
                throttle = status in (429, 402)
                ra = hdrs.get("retry-after", "")
                backoff = float(ra) if ra.replace(".", "", 1).isdigit() else min(8.0, 0.45 * (2**attempt) + random.uniform(0.05, 0.35))
            elif status != 200:
                await guard.release(est, failed=True)
                return None, 0.0
            else:
                data = json.loads(raw)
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
                content = str((((data.get("choices") or [{}])[0].get("message") or {}).get("content")) or "")
                parsed = extract_json_obj(content)
                ok_call = True
                return parsed, cost
        except (OSError, TimeoutError, json.JSONDecodeError, ValueError):
            await guard.release(est, failed=False)
            backoff = min(5.0, 0.35 * (2**attempt) + random.uniform(0.05, 0.25))
        finally:
            await limiter.release(throttle=throttle, ok=ok_call)
        await asyncio.sleep(backoff)

    async with guard._lock:
        guard.calls_failed += 1
    return None, 0.0


def load_profile(profile_path: Path | None) -> tuple[dict[str, float], dict[str, float]]:
    if not profile_path:
        return dict(DEFAULT_ARCHETYPE_WEIGHTS), dict(DEFAULT_ALGO_WEIGHTS)
    data = json.loads(profile_path.read_text(encoding="utf-8"))
    arch_w = data.get("archetype_weights") or dict(DEFAULT_ARCHETYPE_WEIGHTS)
    algo_w = data.get("algo_weights") or dict(DEFAULT_ALGO_WEIGHTS)
    return {**DEFAULT_ARCHETYPE_WEIGHTS, **arch_w}, {**DEFAULT_ALGO_WEIGHTS, **algo_w}


async def evaluate_draft(
    text: str,
    panel: list[Persona],
    *,
    api_key: str,
    guard: SpendGuard,
    model: str = DEFAULT_MODEL,
    archetype_weights: dict[str, float] | None = None,
    algo_weights: dict[str, float] | None = None,
    has_media: bool = False,
    is_article: bool = False,
    quoted_text: str = "",
    session_key: str = "wind-tunnel-v1",
    max_conc: int = 36,
    call_fn: CallFn | None = None,
) -> dict[str, Any]:
    """Run 1-call prefix warmup + concurrent stratified persona evaluation on one draft."""
    signals = extract_post_signals(text, has_media=has_media, is_article=is_article)
    sys_prompt = simulator_system_prompt()
    limiter = AIMDLimiter(initial=min(24, max_conc), min_conc=4, max_conc=min(MAX_CONCURRENCY_CEILING, max_conc))
    caller = call_fn or default_openrouter_call

    async def run_with_session(session: Any) -> list[dict[str, Any]]:
        async def eval_p(p: Persona) -> dict[str, Any]:
            up = build_persona_user_prompt(p, text, signals, quoted_text=quoted_text)
            raw_parsed, cost = await caller(
                session=session,
                limiter=limiter,
                guard=guard,
                api_key=api_key,
                model=model,
                system_prompt=sys_prompt,
                user_prompt=up,
                max_tokens=480,
                session_key=session_key,
                temperature=0.45,
            )
            if raw_parsed is None:
                return {"persona_id": p.persona_id, "archetype": p.archetype, "ok": False, "reaction": None, "cost": cost}
            return {
                "persona_id": p.persona_id,
                "archetype": p.archetype,
                "ok": True,
                "reaction": validate_reaction(raw_parsed),
                "cost": cost,
            }

        if not panel:
            return []
        first = await eval_p(panel[0])
        rest = await asyncio.gather(*(eval_p(p) for p in panel[1:]))
        return [first, *rest]

    if call_fn is None and aiohttp is not None:
        connector = aiohttp.TCPConnector(limit=min(48, max_conc + 8))
        async with aiohttp.ClientSession(connector=connector) as session:
            results = await run_with_session(session)
    else:
        results = await run_with_session(None)

    agg = aggregate_post_reactions(results, post_signals=signals, archetype_weights=archetype_weights)
    scores = compute_x_algo_score(agg, algo_weights=algo_weights, include_struct=True)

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

    return {
        "metrics": {**agg, **scores},
        "signals": signals,
        "top_scroll_triggers": [{"line": ln, "count": c} for ln, c in scroll_triggers.most_common(6)],
        "sample_dunks_and_replies": dunks[:10],
        "per_archetype": per_arch,
        "raw_results": results,
    }


def run_lint_command(
    lint_cmd: str,
    draft_text: str,
    *,
    strict_lint: bool = False,
) -> tuple[bool, str]:
    """Run optional external lint command against a temp draft file."""
    with tempfile.NamedTemporaryFile("w", suffix=".md", delete=False, encoding="utf-8") as tf:
        tf.write(draft_text)
        tmp_path = Path(tf.name)
    try:
        parts = shlex.split(lint_cmd) + [str(tmp_path)]
        proc = subprocess.run(parts, capture_output=True, text=True, timeout=30, check=False)
        out = (proc.stdout + "\n" + proc.stderr).strip()
        has_warn = bool(_LINT_WARN_RE.search(out))
        has_fail = bool(_LINT_FAIL_RE.search(out))
        ok = (proc.returncode == 0) and not has_fail and (not strict_lint or not has_warn)
        return ok, out[:2000]
    finally:
        tmp_path.unlink(missing_ok=True)


async def generate_rewrites(
    stage: str,
    draft_text: str,
    eval_summary: dict[str, Any],
    *,
    lint_feedback: str,
    red_team_feedback: str,
    api_key: str,
    guard: SpendGuard,
    model: str,
    caller: CallFn,
    n_candidates: int = 2,
    is_article: bool = False,
    lint_cmd: str = "",
) -> list[str]:
    """Generate targeted stage-specific candidate rewrites using simulator triggers."""
    triggers = "\n".join(f"- ({t['count']}x) {t['line']}" for t in eval_summary.get("top_scroll_triggers", [])[:5])
    dunks = "\n".join(f"- [{d['archetype']}] {d['comment']} (on: {d['trigger_line']})" for d in eval_summary.get("sample_dunks_and_replies", [])[:5])
    stage_inst = {
        "title": "Rewrite ONLY the `# Title` line (keep the rest of the body identical). Make the title pair a concrete counterintuitive tension or surprising empirical contrast with a specific artifact.",
        "hook": "Rewrite ONLY the opening 2-4 hook lines above the 240-char fold (keep any `# Title` and later sections intact). Lead with reader stakes (`you`/`your`) + immediate concrete proof or surprising delta.",
        "body": "Refine the full draft body while preserving the locked title and opening hook. Fix every quoted skepticism/dunk trigger, keep concrete numbers/caveats honest, and pack a save-worthy table or checklist.",
        "full": "Rewrite the complete short post to maximize 3-second scroll stop, save-worthy concrete utility, and zero fluff or hype.",
    }.get(stage, "Rewrite the draft to fix the top scroll-past and quote-dunk triggers.")

    has_thread_divs = bool(re.search(r"^\s*-{3,}\s*$", draft_text, re.MULTILINE))
    is_thread = has_thread_divs or ("thread" in (lint_cmd + " " + lint_feedback).lower())
    is_long_article = is_article or draft_text.lstrip().startswith("# ") or len(draft_text) >= 1500
    if is_thread:
        fmt_constraints = (
            "Preserve exact '---' thread dividers between posts; keep EVERY individual post "
            "<= 280 characters (zero char-limit overflow); fix all lint errors and warnings."
        )
    elif is_long_article:
        fmt_constraints = (
            "Preserve complete markdown article structure, headings, tables, code/commands, and empirical caveats; "
            "output the FULL revised article without summarizing or clipping sections."
        )
    else:
        fmt_constraints = "Keep single-post char limits tight (<= 280 chars unless explicitly long-form) and satisfy all lint rules."

    est_tokens = int((len(draft_text) / 3.0) * max(1, n_candidates)) + 1400
    rewrite_max_tokens = min(16000, max(6000 if is_long_article else 3200, est_tokens))

    sys_p = (
        "You are a surgical technical editor optimizing an X post or article using live Wind Tunnel audience telemetry. "
        "Keep ALL factual numbers and constraints strictly intact (never invent fake benchmarks). "
        "Return strict JSON ONLY: {\"candidates\": [\"<full revised draft text 1>\", ...]}"
    )
    user_p = (
        f"STAGE: {stage.upper()}\nINSTRUCTION: {stage_inst}\n"
        f"FORMAT CONSTRAINTS: {fmt_constraints}\n"
        f"CURRENT METRICS: stop_rate={eval_summary['metrics']['stop_rate']:.2%}, "
        f"p_bookmark={eval_summary['metrics']['p_bookmark']:.3f}, "
        f"p_dunk={eval_summary['metrics']['p_quote_dunk']:.3f}, "
        f"p_negative={eval_summary['metrics']['p_negative']:.3f}, "
        f"distribution_index={eval_summary['metrics']['distribution_index']:.1f}, "
        f"raw_score={eval_summary['metrics']['raw_score']:.3f}\n\n"
        f"TOP SCROLL-PAST TRIGGERS:\n{triggers or '(none)'}\n\n"
        f"TOP SKEPTICAL REPLIES / DUNKS:\n{dunks or '(none)'}\n\n"
        f"LINT FEEDBACK:\n{lint_feedback or 'PASS'}\n\n"
        f"RED-TEAM AUDIT:\n{red_team_feedback or '(not run)'}\n\n"
        f"Produce {n_candidates} distinct revised versions of the FULL draft text.\n\n"
        f"=== CURRENT DRAFT ===\n{draft_text}"
    )
    limiter = AIMDLimiter(initial=2, min_conc=1, max_conc=2)
    session = None
    if caller is default_openrouter_call and aiohttp is not None:
        async with aiohttp.ClientSession() as sess:
            parsed, _ = await caller(
                session=sess, limiter=limiter, guard=guard, api_key=api_key, model=model,
                system_prompt=sys_p, user_prompt=user_p, max_tokens=rewrite_max_tokens,
                session_key="wind-tunnel-rewrite", temperature=0.7,
            )
    else:
        parsed, _ = await caller(
            session=session, limiter=limiter, guard=guard, api_key=api_key, model=model,
            system_prompt=sys_p, user_prompt=user_p, max_tokens=rewrite_max_tokens,
            session_key="wind-tunnel-rewrite", temperature=0.7,
        )
    if not parsed or not isinstance(parsed.get("candidates"), list):
        return []
    return [str(c).strip() for c in parsed["candidates"] if isinstance(c, str) and len(c.strip()) >= 20][:n_candidates]


async def red_team_audit(
    draft_text: str,
    *,
    api_key: str,
    guard: SpendGuard,
    model: str,
    caller: CallFn,
) -> dict[str, Any]:
    """Audit empirical claims across the full draft for ungrounded hype or missing qualifiers."""
    sys_p = (
        "You are an adversarial technical claim auditor. Extract up to 8 key empirical/quantitative claims from the draft "
        "and classify each as `BULLETPROOF`, `NEEDS_QUALIFIER`, or `VULNERABLE_TO_DUNK`. "
        "Return strict JSON ONLY: {\"claims\": [{\"claim\": \"...\", \"verdict\": \"...\", \"fix\": \"...\"}]}"
    )
    limiter = AIMDLimiter(initial=2, min_conc=1, max_conc=2)
    if caller is default_openrouter_call and aiohttp is not None:
        async with aiohttp.ClientSession() as sess:
            parsed, _ = await caller(
                session=sess, limiter=limiter, guard=guard, api_key=api_key, model=model,
                system_prompt=sys_p, user_prompt=draft_text, max_tokens=1400,
                session_key="wind-tunnel-redteam", temperature=0.2,
            )
    else:
        parsed, _ = await caller(
            session=None, limiter=limiter, guard=guard, api_key=api_key, model=model,
            system_prompt=sys_p, user_prompt=draft_text, max_tokens=1400,
            session_key="wind-tunnel-redteam", temperature=0.2,
        )
    claims = parsed.get("claims", []) if isinstance(parsed, dict) and isinstance(parsed.get("claims"), list) else []
    vulnerable = [c for c in claims if isinstance(c, dict) and c.get("verdict") == "VULNERABLE_TO_DUNK"]
    return {"claims": claims, "vulnerable_count": len(vulnerable), "passed": len(vulnerable) == 0}


def detect_stages(text: str, stage_arg: str) -> list[str]:
    if stage_arg != "auto":
        return [s.strip() for s in stage_arg.split(",") if s.strip()]
    lines = text.strip().splitlines()
    has_title = bool(lines and lines[0].lstrip().startswith("# "))
    if has_title and len(text.strip()) >= 200:
        return ["title", "hook", "body"]
    return ["full"]


def format_diagnose_markdown(res: dict[str, Any], spent_usd: float) -> str:
    m = res["metrics"]
    lines = ["# Wind Tunnel Diagnosis", ""]
    if res.get("truncated"):
        lines.append(
            f"> **WARNING:** Draft truncated at `--max-chars` (original `{res.get('orig_chars')}` chars). "
            "Pass a higher `--max-chars` for full evaluation.\n"
        )
    lines.extend([
        f"- **Distribution Index:** `{m['distribution_index']:.1f} / 100` | **Raw Algo Score:** `{m['raw_score']:.3f}` (OON `{m['oon_score']:.3f}` · spend `${spent_usd:.4f}`)",
        f"- **3s Hook Stop Rate:** `{m['stop_rate']*100:.1f}%` · **Mean Dwell:** `{m['dwell_secs']:.1f}s`",
        f"- **Positive Signals:** Bookmark `{m['p_bookmark']*100:.1f}%` · Like `{m['p_like']*100:.1f}%` · Repost `{m['p_repost']*100:.1f}%` · Reply `{m['p_reply']*100:.1f}%` · Copy-Link Share `{m['p_share_copy_link']*100:.1f}%` · Debate Quote `{m['p_quote_debate']*100:.1f}%`",
        f"- **Negative Friction:** Quote-Dunk `{m['p_quote_dunk']*100:.1f}%` · Mute/Not-Interested `{m['p_negative']*100:.1f}%` · Bait Flags `{sum(res['signals']['bait'].values())}`",
        "",
        "## Top Scroll-Past Triggers",
    ])
    for t in res["top_scroll_triggers"]:
        lines.append(f"- `{t['count']}x` \"{t['line']}\"")
    if not res["top_scroll_triggers"]:
        lines.append("- (none)")
    lines.append("\n## Sample Skeptical Replies & Quote-Dunks")
    for d in res["sample_dunks_and_replies"][:6]:
        lines.append(f"- **[{d['archetype']} | {d['tag']}]** {d['comment']} *(on `{d['trigger_line']}`)*")
    if not res["sample_dunks_and_replies"]:
        lines.append("- (none)")
    return "\n".join(lines)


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
) -> tuple[bool, str]:
    """Gate hill-climb acceptance strictly on raw_score, p_quote_dunk, and p_negative."""
    dunk_limit = max_dunk if best_m["p_quote_dunk"] <= max_dunk else best_m["p_quote_dunk"]
    neg_limit = max_neg if best_m["p_negative"] <= max_neg else best_m["p_negative"]
    if cand_m["p_quote_dunk"] > dunk_limit + 1e-9:
        return False, f"p_quote_dunk {cand_m['p_quote_dunk']:.3f} > ceiling {dunk_limit:.3f}"
    if cand_m["p_negative"] > neg_limit + 1e-9:
        return False, f"p_negative {cand_m['p_negative']:.3f} > ceiling {neg_limit:.3f}"
    if cand_m["raw_score"] <= best_m["raw_score"]:
        return False, f"raw_score {cand_m['raw_score']:.3f} <= best {best_m['raw_score']:.3f}"
    return True, "accepted"


async def run_diagnose_cmd(args: argparse.Namespace, *, call_fn: CallFn | None = None) -> dict[str, Any]:
    text, truncated, orig_chars = _read_draft_text(Path(args.draft), args.max_chars)
    arch_w, algo_w = load_profile(Path(args.profile) if args.profile else None)
    api_key = "mock-key" if call_fn is not None else load_openrouter_key()
    guard = SpendGuard(args.budget_usd)
    panel = build_panel(args.panel_size, seed=args.seed)
    res = await evaluate_draft(
        text, panel, api_key=api_key, guard=guard, model=args.model,
        archetype_weights=arch_w, algo_weights=algo_w,
        has_media=args.has_media, is_article=args.is_article,
        quoted_text=_resolve_quoted_text(args),
        session_key=f"wt-diag-{args.seed}", call_fn=call_fn,
    )
    res["truncated"] = truncated
    res["orig_chars"] = orig_chars
    payload = {
        "mode": "diagnose",
        "spend_usd": round(guard.spent_usd, 6),
        "cache_hit_pct": round((guard.cached_tokens / max(1, guard.prompt_tokens)) * 100, 2),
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
    arch_w, algo_w = load_profile(Path(args.profile) if args.profile else None)
    api_key = "mock-key" if call_fn is not None else load_openrouter_key()
    guard = SpendGuard(args.budget_usd)
    panel = build_panel(args.panel_size, seed=args.seed)
    max_dunk = float(getattr(args, "max_dunk", 0.08))
    max_neg = float(getattr(args, "max_neg", 0.08))

    qtxt = _resolve_quoted_text(args)
    arms: list[dict[str, Any]] = []
    for idx, fpath in enumerate(args.variants):
        txt, truncated, orig_chars = _read_draft_text(Path(fpath), args.max_chars)
        res = await evaluate_draft(
            txt, panel, api_key=api_key, guard=guard, model=args.model,
            archetype_weights=arch_w, algo_weights=algo_w,
            has_media=args.has_media, is_article=args.is_article,
            quoted_text=qtxt,
            session_key=f"wt-ab-{args.seed}", call_fn=call_fn,
        )
        arms.append({
            "arm": f"Arm_{idx+1}",
            "file": fpath,
            "truncated": truncated,
            "orig_chars": orig_chars,
            "metrics": res["metrics"],
            "top_scroll_triggers": res["top_scroll_triggers"][:6],
            "per_archetype": res["per_archetype"],
            "sample_dunks_and_replies": res["sample_dunks_and_replies"],
        })

    ranked = rank_ab_arms(arms, max_dunk=max_dunk, max_neg=max_neg)
    lines = [
        "# Wind Tunnel Blind A/B Bake-Off",
        "",
        f"Ceilings: `p_quote_dunk <= {max_dunk:.2%}`, `p_negative <= {max_neg:.2%}`",
        "",
        "| Rank | Arm | File | Dist Index | Raw Score | Stop % | Bookmark % | Dunk % | Neg % | Ceiling |",
        "| :---: | :--- | :--- | ---: | ---: | ---: | ---: | ---: | ---: | :---: |",
    ]
    for rnk, a in enumerate(ranked, start=1):
        m = a["metrics"]
        ceil_lbl = "PASS" if a["ceiling_ok"] else "FLAGGED"
        lines.append(
            f"| {rnk} | {a['arm']} | `{Path(a['file']).name}` | **{m['distribution_index']:.1f}** | {m['raw_score']:.3f} | "
            f"{m['stop_rate']*100:.1f}% | {m['p_bookmark']*100:.1f}% | {m['p_quote_dunk']*100:.1f}% | "
            f"{m['p_negative']*100:.1f}% | {ceil_lbl} |"
        )
    print("\n".join(lines))
    payload = {
        "mode": "ab",
        "spend_usd": round(guard.spent_usd, 6),
        "max_dunk": max_dunk,
        "max_neg": max_neg,
        "winner": ranked[0]["file"] if ranked else None,
        "arms": arms,
    }
    if args.out_json:
        Path(args.out_json).write_text(json.dumps(payload, indent=2), encoding="utf-8")
    return payload


async def run_hillclimb_cmd(args: argparse.Namespace, *, call_fn: CallFn | None = None) -> dict[str, Any]:
    arch_w, algo_w = load_profile(Path(args.profile) if args.profile else None)
    api_key = "mock-key" if call_fn is not None else load_openrouter_key()
    guard = SpendGuard(args.budget_usd)
    caller = call_fn or default_openrouter_call
    panel = build_panel(args.panel_size, seed=args.seed)
    strict_lint = bool(getattr(args, "strict_lint", False))
    max_neg = float(getattr(args, "max_neg", 0.06))

    cur_text, truncated, orig_chars = _read_draft_text(Path(args.draft), args.max_chars)
    stages = detect_stages(cur_text, args.stages)
    history: list[dict[str, Any]] = []
    last_rt_res: dict[str, Any] = {"claims": [], "vulnerable_count": 0, "passed": True}
    last_rt_text: str | None = None

    qtxt = _resolve_quoted_text(args)
    cur_eval = await evaluate_draft(
        cur_text, panel, api_key=api_key, guard=guard, model=args.model,
        archetype_weights=arch_w, algo_weights=algo_w,
        has_media=args.has_media, is_article=args.is_article,
        quoted_text=qtxt,
        session_key=f"wt-hc-{args.seed}", call_fn=call_fn,
    )
    cur_eval["truncated"] = truncated
    cur_eval["orig_chars"] = orig_chars

    for stage in stages:
        for rnd in range(1, args.rounds + 1):
            if guard.cap_reached:
                break
            m = cur_eval["metrics"]
            lint_ok, lint_msg = (
                (True, "")
                if not args.lint_cmd
                else run_lint_command(args.lint_cmd, cur_text, strict_lint=strict_lint)
            )
            rt_res = {"passed": True, "vulnerable_count": 0, "claims": []}
            if args.red_team and stage in ("body", "full"):
                rt_res = await red_team_audit(cur_text, api_key=api_key, guard=guard, model=args.model, caller=caller)
                last_rt_res = rt_res
                last_rt_text = cur_text

            passed_gate = (
                m["stop_rate"] >= args.target_stop
                and m["p_bookmark"] >= args.target_bm
                and m["p_quote_dunk"] <= args.max_dunk
                and m["p_negative"] <= max_neg
                and lint_ok
                and rt_res["passed"]
            )
            dropped_reasons: list[str] = []
            hist_entry: dict[str, Any] = {
                "stage": stage,
                "round": rnd - 1,
                "distribution_index": m["distribution_index"],
                "raw_score": m["raw_score"],
                "stop_rate": m["stop_rate"],
                "p_bookmark": m["p_bookmark"],
                "p_quote_dunk": m["p_quote_dunk"],
                "p_negative": m["p_negative"],
                "lint_ok": lint_ok,
                "red_team_ok": rt_res["passed"],
                "gate_passed": passed_gate,
                "dropped_reasons": dropped_reasons,
            }
            history.append(hist_entry)
            if passed_gate:
                break

            rt_fb = "" if rt_res["passed"] else json.dumps([c for c in rt_res["claims"] if c.get("verdict") != "BULLETPROOF"][:4])
            cands = await generate_rewrites(
                stage, cur_text, cur_eval,
                lint_feedback=lint_msg,
                red_team_feedback=rt_fb,
                api_key=api_key, guard=guard, model=args.model, caller=caller,
                n_candidates=2, is_article=bool(args.is_article), lint_cmd=str(args.lint_cmd or ""),
            )
            best_cand_text = cur_text
            best_cand_eval = cur_eval
            for cand_idx, cand in enumerate(cands, start=1):
                if guard.cap_reached:
                    break
                if args.lint_cmd:
                    c_lint_ok, c_lint_msg = run_lint_command(args.lint_cmd, cand, strict_lint=strict_lint)
                    if not c_lint_ok:
                        reason = f"Stage {stage} round {rnd} candidate {cand_idx} dropped (lint): {c_lint_msg}"
                        print(f"[hillclimb] {reason}", file=sys.stderr)
                        dropped_reasons.append(reason)
                        continue
                ce = await evaluate_draft(
                    cand, panel, api_key=api_key, guard=guard, model=args.model,
                    archetype_weights=arch_w, algo_weights=algo_w,
                    has_media=args.has_media, is_article=args.is_article,
                    quoted_text=qtxt,
                    session_key=f"wt-hc-{args.seed}", call_fn=call_fn,
                )
                ok_accept, rej_reason = accept_hillclimb_candidate(
                    best_cand_eval["metrics"], ce["metrics"], max_dunk=args.max_dunk, max_neg=max_neg
                )
                if ok_accept:
                    best_cand_text = cand
                    best_cand_eval = ce
                else:
                    reason = f"Stage {stage} round {rnd} candidate {cand_idx} rejected ({rej_reason})"
                    print(f"[hillclimb] {reason}", file=sys.stderr)
                    dropped_reasons.append(reason)
            cur_text, cur_eval = best_cand_text, best_cand_eval
            cur_eval["truncated"] = truncated
            cur_eval["orig_chars"] = orig_chars

    if args.red_team and last_rt_text != cur_text and not guard.cap_reached:
        last_rt_res = await red_team_audit(cur_text, api_key=api_key, guard=guard, model=args.model, caller=caller)

    if args.out:
        Path(args.out).write_text(cur_text, encoding="utf-8")
    payload = {
        "mode": "hillclimb",
        "stages": stages,
        "spend_usd": round(guard.spent_usd, 6),
        "truncated": truncated,
        "orig_chars": orig_chars,
        "final_metrics": cur_eval["metrics"],
        "red_team_audit": last_rt_res,
        "red_team_claims": last_rt_res["claims"],
        "history": history,
        "final_text": cur_text,
    }
    if args.out_json:
        Path(args.out_json).write_text(json.dumps(payload, indent=2), encoding="utf-8")
    print(format_diagnose_markdown(cur_eval, guard.spent_usd))
    return payload


async def run_calibrate_cmd(args: argparse.Namespace, *, call_fn: CallFn | None = None) -> dict[str, Any]:
    posts = load_posts_file(Path(args.posts))
    by_post: dict[str, list[dict[str, Any]]] = {}
    guard = SpendGuard(args.budget_usd)

    if args.sim_cache and Path(args.sim_cache).is_file():
        cached = json.loads(Path(args.sim_cache).read_text(encoding="utf-8"))
        for row in cached:
            by_post.setdefault(str(row["post_id"]), []).append(row)
    else:
        api_key = "mock-key" if call_fn is not None else load_openrouter_key()
        panel = build_panel(args.panel_size, seed=args.seed)
        all_rows: list[dict[str, Any]] = []
        for p in posts:
            if guard.cap_reached:
                break
            res = await evaluate_draft(
                p["text"], panel, api_key=api_key, guard=guard, model=args.model,
                has_media=bool(p.get("has_media")), is_article=bool(p.get("is_article")),
                session_key=f"wt-cal-{args.seed}", call_fn=call_fn,
            )
            for row in res["raw_results"]:
                row["post_id"] = p["id"]
                all_rows.append(row)
            by_post[p["id"]] = res["raw_results"]
        if args.sim_cache:
            Path(args.sim_cache).write_text(json.dumps(all_rows, indent=2), encoding="utf-8")

    profile = fit_calibration_profile(posts, by_post, include_struct=not args.no_struct, seed=args.seed)
    profile["spend_usd"] = round(guard.spent_usd, 6)
    out_p = Path(args.profile_out)
    out_p.parent.mkdir(parents=True, exist_ok=True)
    out_p.write_text(json.dumps(profile, indent=2), encoding="utf-8")
    print(json.dumps(profile, indent=2))
    return profile


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description="Wind Tunnel social simulator and X Heavy-Ranker optimizer.")
    sub = p.add_subparsers(dest="command", required=True)

    def add_common(sp: argparse.ArgumentParser) -> None:
        sp.add_argument("--model", default=DEFAULT_MODEL)
        sp.add_argument("--panel-size", type=int, default=60)
        sp.add_argument("--budget-usd", type=float, default=0.50)
        sp.add_argument("--seed", type=int, default=20261208)
        sp.add_argument("--profile", default=None, help="Optional calibrated profile JSON.")
        sp.add_argument("--has-media", action="store_true")
        sp.add_argument("--is-article", action="store_true")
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

    sp_hc = sub.add_parser("hillclimb", help="Staged Title -> Hook -> Body iterative optimizer.")
    sp_hc.add_argument("draft", help="Path to starting draft file.")
    add_common(sp_hc)
    sp_hc.set_defaults(panel_size=40, budget_usd=0.80)
    sp_hc.add_argument("--stages", default="auto", help="auto | title,hook,body | full")
    sp_hc.add_argument("--rounds", type=int, default=2)
    sp_hc.add_argument("--lint-cmd", default=None, help="Optional deterministic linter command receiving draft file path.")
    sp_hc.add_argument("--strict-lint", action="store_true", help="Treat linter WARN lines as failures.")
    sp_hc.add_argument("--red-team", action="store_true", help="Run adversarial claim audit before passing Body/Full stage.")
    sp_hc.add_argument("--target-stop", type=float, default=0.70)
    sp_hc.add_argument("--target-bm", type=float, default=0.12)
    sp_hc.add_argument("--max-dunk", type=float, default=0.05)
    sp_hc.add_argument("--max-neg", type=float, default=0.06, help="Max negative-feedback rate ceiling (default: 0.06).")
    sp_hc.add_argument("--out", default=None, help="Output file path for winning draft.")

    sp_cal = sub.add_parser("calibrate", help="Tune weights against past X posts CSV/JSONL.")
    sp_cal.add_argument("posts", help="Path to CSV, JSONL, or JSON post history.")
    sp_cal.add_argument("--profile-out", required=True, help="Output path for tuned profile JSON.")
    sp_cal.add_argument("--sim-cache", default=None, help="Optional cached simulation JSON path.")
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
