"""Four composable swarm execution modes: map, best-of-n, evolve, and sim."""

from __future__ import annotations

import asyncio
import importlib.util
import json
import os
import random
import re
import shlex
import statistics
import subprocess
import tempfile
import time
from collections import defaultdict
from pathlib import Path
from typing import Any

from .analysis import analyze_disagreement
from .engine import AgentTask, SwarmEngine, TaskOutcome
from .models import ModelSpec, allocate_weighted_models, pick_cross_family_model


def compute_temp_schedule(n: int, temp: float = 0.2, temp_range: tuple[float, float] | None = None) -> list[float]:
    """Generate per-agent temperatures (either constant or linearly spaced across temp_range)."""
    if n <= 0:
        return []
    if temp_range is None:
        return [round(float(temp), 3)] * n
    lo, hi = temp_range
    if n == 1:
        return [round((lo + hi) / 2.0, 3)]
    step = (hi - lo) / (n - 1)
    return [round(lo + i * step, 3) for i in range(n)]


def _summarize_outcomes(outcomes: list[TaskOutcome], elapsed_s: float) -> dict[str, Any]:
    total = len(outcomes)
    ok = sum(1 for o in outcomes if o.status == "ok")
    parse_err = sum(1 for o in outcomes if o.status == "parse_error")
    err = sum(1 for o in outcomes if o.status == "error")
    budget_hit = sum(1 for o in outcomes if o.status == "budget_exceeded")
    resumed = sum(1 for o in outcomes if o.resumed)
    pt = sum(o.prompt_tokens for o in outcomes)
    ct = sum(o.cached_tokens for o in outcomes)
    out_t = sum(o.completion_tokens for o in outcomes)
    cost = sum(o.cost_usd for o in outcomes)
    return {
        "total_calls": total,
        "ok": ok,
        "parse_error": parse_err,
        "error": err,
        "budget_exceeded": budget_hit,
        "resumed": resumed,
        "prompt_tokens": pt,
        "cached_tokens": ct,
        "cache_hit_pct": round((100.0 * ct / pt), 2) if pt > 0 else 0.0,
        "completion_tokens": out_t,
        "total_cost_usd": round(cost, 6),
        "wall_s": round(elapsed_s, 2),
    }


def _outcome_to_dict(o: TaskOutcome) -> dict[str, Any]:
    return {
        "item_key": o.task.item_key,
        "item_id": o.task.item_id,
        "agent_id": o.task.agent_id,
        "phase": o.task.phase,
        "round_or_tick": o.task.round_or_tick,
        "model": o.task.spec.canonical,
        "model_family": o.task.spec.family,
        "routed_provider": o.routed_provider,
        "temperature": o.task.temperature,
        "status": o.status,
        "parse_ok": o.parse_ok,
        "prompt_tokens": o.prompt_tokens,
        "cached_tokens": o.cached_tokens,
        "completion_tokens": o.completion_tokens,
        "cost_usd": round(o.cost_usd, 6),
        "latency_ms": round(o.latency_ms, 1),
        "retries": o.retries,
        "resumed": o.resumed,
        "parsed": o.parsed,
        "raw_output": o.raw_output,
        "error": o.error,
        "metadata": o.task.metadata,
    }


# ---------------------------------------------------------------------------
# Mode 1: map (Audit / Bug-Hunting / Scoring / Personas)
# ---------------------------------------------------------------------------


def _disprover_system_prompt() -> str:
    """Static >=1,300-token cross-family falsification rubric for Stage-2 map disproving."""
    return (
        "You are an Adversarial Stage-2 Code & Findings Disprover from an independent model family.\n"
        "Your ONLY job is to FALSIFY a Stage-1 finding by reading the exact original item/source code provided.\n"
        "LLM bug finders frequently hallucinate bugs by missing guards earlier in the file, misreading Python/Lua "
        "semantics, forgetting caller invariants, or misstating regex/stdlib behavior. Assume every finding is a "
        "false positive until the exact code proves otherwise.\n\n"
        "=== FALSIFICATION PROTOCOL ===\n"
        "1. Locate the exact cited function/symbol in the provided source item.\n"
        "2. Check for existing guards, early returns, defaults, `or` fallbacks, try/except handlers, type checks, or "
        "invariants that prevent the claimed failure mode.\n"
        "3. Verify the exact trigger path: can a plausible caller or input ACTUALLY hit the bug in the given code?\n"
        "4. Classify strictly into one of three verdicts:\n"
        "   - `confirmed`: Concrete, real defect verified directly in the provided code with a valid trigger path.\n"
        "   - `refuted`: False positive — the code already handles the case, the claimed line/logic does not exist, "
        "or the claimed failure cannot happen as described.\n"
        "   - `uncertain`: Depends on external callers/config not shown in this snippet; neither clearly confirmed nor refuted.\n\n"
        "=== SEVERITY CALIBRATION FOR CONFIRMED FINDINGS ===\n"
        "- `critical`: Exploitable injection/traversal, data corruption, or guaranteed crash on normal input.\n"
        "- `high`: Real bug causing wrong results, unhandled crash on plausible edge input, hang, or broken feature.\n"
        "- `medium`: Subtle edge-case flaw, silent error masking, resource leak, or non-determinism.\n"
        "- `low`: Minor flaw with narrow impact.\n"
        "- `none`: Use `none` when `verdict` is `refuted`.\n\n"
        "=== STRICT JSON OUTPUT CONTRACT ===\n"
        "Put `verdict` FIRST. Keep `evidence` <= 30 words citing exact code symbols. Return STRICT JSON ONLY:\n"
        '{"verdict": "confirmed" | "refuted" | "uncertain", "revised_severity": "critical|high|medium|low|none", '
        '"evidence": "<exact code-grounded proof or refutation <=30 words>"}'
    )


_DISPROVER_SCHEMA: dict[str, Any] = {
    "type": "object",
    "required": ["verdict", "evidence"],
    "properties": {
        "verdict": {"type": "string", "enum": ["confirmed", "refuted", "uncertain"]},
        "revised_severity": {"type": "string"},
        "evidence": {"type": "string"},
    },
}


async def run_map(
    engine: SwarmEngine,
    *,
    models: list[ModelSpec],
    prompt: str,
    system_prompt: str = "",
    shared_context: str = "",
    items: list[dict[str, Any]] | None = None,
    personas: list[dict[str, Any]] | None = None,
    agents: int = 1,
    all_models_per_item: bool = False,
    disprove_model: ModelSpec | str | None = None,
    max_disprove: int = 24,
    max_tokens: int = 1024,
    temperature: float = 0.2,
    temp_range: tuple[float, float] | None = None,
    expect_json: bool = False,
    json_schema: dict[str, Any] | None = None,
    dry_run: bool = False,
) -> dict[str, Any]:
    """Fan out over (items x personas) or N replicated agents, with optional Stage-2 cross-family disprover."""
    t0 = time.monotonic()
    engine.register_run("map", {"models": [m.canonical for m in models], "agents": agents, "all_models_per_item": all_models_per_item})

    norm_items = items or [{"id": "item_0", "content": ""}]
    item_content_by_id = {str(it.get("id") or f"item_{i}"): str(it.get("content") or "") for i, it in enumerate(norm_items)}
    norm_personas = personas or []
    tasks: list[AgentTask] = []

    if all_models_per_item:
        combos = (
            [(it, per) for it in norm_items for per in norm_personas]
            if norm_personas
            else [(it, None) for it in norm_items]
        )
        temps = compute_temp_schedule(len(models), temp=temperature, temp_range=temp_range)
        for m_idx, spec in enumerate(models):
            for c_idx, (it, per) in enumerate(combos):
                it_id = str(it.get("id") or f"item_{c_idx}")
                per_id = str(per.get("id") or f"p{c_idx}") if per else "default"
                agent_id = f"{spec.family}_{m_idx}_{per_id}" if per else f"{spec.family}_{m_idx}"
                parts = [prompt]
                if it.get("content"):
                    parts.append(f"=== ITEM ({it_id}) ===\n{it['content']}")
                if per and per.get("content"):
                    parts.append(f"=== PERSONA ({per_id}) ===\n{per['content']}")
                tasks.append(
                    AgentTask(
                        item_key=f"map:{spec.canonical}:{it_id}:{per_id}",
                        agent_id=agent_id,
                        item_id=it_id,
                        spec=spec,
                        system_prompt=system_prompt,
                        shared_context=shared_context,
                        user_prompt="\n\n".join(p for p in parts if p),
                        phase="map",
                        max_tokens=max_tokens,
                        temperature=temps[m_idx],
                        expect_json=expect_json,
                        json_schema=json_schema,
                        metadata={"persona_id": per_id if per else None},
                    )
                )
    else:
        units: list[tuple[str, str, str, dict[str, Any]]] = []
        if norm_personas:
            for it_idx, it in enumerate(norm_items):
                it_id = str(it.get("id") or f"item_{it_idx}")
                for p_idx, per in enumerate(norm_personas):
                    per_id = str(per.get("id") or f"p{p_idx}")
                    parts = [prompt]
                    if it.get("content"):
                        parts.append(f"=== ITEM ({it_id}) ===\n{it['content']}")
                    if per.get("content"):
                        parts.append(f"=== PERSONA ({per_id}) ===\n{per['content']}")
                    units.append((it_id, per_id, "\n\n".join(p for p in parts if p), {"persona_id": per_id}))
        elif items:
            reps = max(1, agents)
            for it_idx, it in enumerate(norm_items):
                it_id = str(it.get("id") or f"item_{it_idx}")
                body = f"{prompt}\n\n=== ITEM ({it_id}) ===\n{it.get('content', '')}".strip()
                for r_idx in range(reps):
                    units.append((it_id, f"a{r_idx}", body, {"replica": r_idx}))
        else:
            reps = max(1, agents)
            for r_idx in range(reps):
                units.append(("shared", f"agent_{r_idx:03d}", f"{prompt}\n\n(Agent #{r_idx + 1} of {reps})".strip(), {"replica": r_idx}))

        allocated = allocate_weighted_models(models, len(units))
        temps = compute_temp_schedule(len(units), temp=temperature, temp_range=temp_range)
        for idx, ((it_id, ag_id, uprompt, meta), spec) in enumerate(zip(units, allocated, strict=True)):
            tasks.append(
                AgentTask(
                    item_key=f"map:{idx:04d}:{spec.canonical}:{it_id}:{ag_id}",
                    agent_id=ag_id,
                    item_id=it_id,
                    spec=spec,
                    system_prompt=system_prompt,
                    shared_context=shared_context,
                    user_prompt=uprompt,
                    phase="map",
                    max_tokens=max_tokens,
                    temperature=temps[idx],
                    expect_json=expect_json,
                    json_schema=json_schema,
                    metadata=meta,
                )
            )

    if dry_run:
        return engine.dry_run_estimate(tasks)

    outcomes = await engine.run_batch(tasks, session_scope="map")
    parsed_records = [
        {
            "item_id": o.task.item_id,
            "agent_id": o.task.agent_id,
            "model": o.task.spec.canonical,
            "model_family": o.task.spec.family,
            "parsed": o.parsed,
        }
        for o in outcomes
        if o.status == "ok" and o.parse_ok and o.parsed is not None
    ]
    disagreement = analyze_disagreement(parsed_records)

    # Optional Stage-2 Cross-Family Disprover on clustered findings
    disprover_report: dict[str, Any] | None = None
    all_outcomes: list[TaskOutcome] = list(outcomes)
    if disprove_model:
        d_spec = (
            disprove_model
            if isinstance(disprove_model, ModelSpec)
            else pick_cross_family_model(models, preferred=disprove_model)
        )
        # Prioritize consensus findings first, then single-family outliers (or raw single-model findings if 1 model ran)
        candidates_to_check: list[dict[str, Any]] = []
        for cf in disagreement.get("consensus_findings") or []:
            candidates_to_check.append({**cf, "stage1_kind": "consensus"})
        for of in disagreement.get("outlier_findings") or []:
            candidates_to_check.append({**of, "stage1_kind": "outlier"})
        if not candidates_to_check:
            # Single-model fallback: pull findings directly from parsed outputs
            for rec in parsed_records:
                p = rec["parsed"]
                if isinstance(p, dict):
                    for key in ("findings", "bugs", "issues", "vulnerabilities", "risks"):
                        if isinstance(p.get(key), list):
                            for ent in p[key]:
                                candidates_to_check.append(
                                    {
                                        "item_id": rec["item_id"],
                                        "summary": str(ent.get("title") or ent)[:180] if isinstance(ent, dict) else str(ent)[:180],
                                        "families": [rec["model_family"]],
                                        "stage1_kind": "single_model",
                                        "raw_entry": ent,
                                    }
                                )

        selected = candidates_to_check[: max(0, int(max_disprove))]
        if selected:
            d_sys = _disprover_system_prompt()
            # Group by item_id so multiple findings on the same file share item content in shared_context!
            selected.sort(key=lambda x: str(x.get("item_id", "")))
            d_tasks: list[AgentTask] = []
            for f_idx, cand in enumerate(selected):
                iid = str(cand.get("item_id") or "")
                item_src = item_content_by_id.get(iid, "")
                d_shared = f"=== ORIGINAL SOURCE ITEM ({iid}) ===\n{item_src}" if item_src else ""
                variants_txt = "\n".join(f"  - {v}" for v in (cand.get("variants") or []))
                up = (
                    f"=== STAGE-1 FINDING #{f_idx + 1} ({cand['stage1_kind']} | families={cand.get('families')}) ===\n"
                    f"Item: {iid}\n"
                    f"Summary: {cand.get('summary')}\n"
                    + (f"Variants:\n{variants_txt}\n" if variants_txt else "")
                    + "\nTry to DISPROVE this finding against the exact source item above. Return STRICT JSON ONLY."
                )
                d_tasks.append(
                    AgentTask(
                        item_key=f"map:disprove:{f_idx:03d}:{iid}:{d_spec.canonical}",
                        agent_id=f"disprover_{f_idx:03d}",
                        item_id=f"{iid}#F{f_idx + 1}",
                        spec=d_spec,
                        system_prompt=d_sys,
                        shared_context=d_shared,
                        user_prompt=up,
                        phase="map_disprove",
                        max_tokens=320,
                        temperature=0.1,
                        expect_json=True,
                        json_schema=_DISPROVER_SCHEMA,
                        metadata={"finding_idx": f_idx},
                    )
                )

            d_outs = await engine.run_batch(d_tasks, session_scope="map-disprove")
            all_outcomes.extend(d_outs)
            confirmed: list[dict[str, Any]] = []
            refuted: list[dict[str, Any]] = []
            uncertain: list[dict[str, Any]] = []
            by_fam_stats: dict[str, dict[str, int]] = defaultdict(lambda: {"confirmed": 0, "refuted": 0, "uncertain": 0})

            for cand, do in zip(selected, d_outs, strict=True):
                if do.status == "ok" and do.parse_ok and isinstance(do.parsed, dict):
                    verdict = str(do.parsed.get("verdict") or "uncertain").strip().lower()
                    rev_sev = str(do.parsed.get("revised_severity") or "")
                    ev = str(do.parsed.get("evidence") or "")
                else:
                    verdict, rev_sev, ev = "uncertain", "", do.error
                enriched = {
                    **cand,
                    "disprover_verdict": verdict,
                    "revised_severity": rev_sev,
                    "disprover_evidence": ev,
                }
                for fam in cand.get("families") or []:
                    if verdict in by_fam_stats[fam]:
                        by_fam_stats[fam][verdict] += 1
                if verdict == "confirmed":
                    confirmed.append(enriched)
                elif verdict == "refuted":
                    refuted.append(enriched)
                else:
                    uncertain.append(enriched)

            disprover_report = {
                "disprove_model": d_spec.canonical,
                "cross_family": d_spec.family not in {m.family for m in models},
                "checked": len(selected),
                "confirmed_count": len(confirmed),
                "refuted_count": len(refuted),
                "uncertain_count": len(uncertain),
                "false_positive_rate": round(len(refuted) / max(1, len(selected)), 4),
                "by_source_family": dict(by_fam_stats),
                "confirmed_findings": confirmed,
                "refuted_false_positives": refuted,
                "uncertain_findings": uncertain,
            }

    summary = _summarize_outcomes(all_outcomes, time.monotonic() - t0)
    result: dict[str, Any] = {
        "mode": "map",
        "run_id": engine.run_id,
        "summary": summary,
        "shard_telemetry": engine.shard_telemetry,
        "disagreement": disagreement,
        "results": [_outcome_to_dict(o) for o in outcomes],
    }
    if disprover_report is not None:
        result["disprover_report"] = disprover_report
    engine.update_summary(summary)
    return result


# ---------------------------------------------------------------------------
# Mode 2: best-of-n (Candidate Generation + Cross-Family Blind Judge + Synth)
# ---------------------------------------------------------------------------


_DEFAULT_ANGLES = (
    "first-principles minimalism",
    "high-throughput systems performance",
    "adversarial edge-case robustness",
    "operational simplicity and failure recovery",
    "formal invariants and correctness guarantees",
    "resource and memory efficiency",
)


def compute_judge_normalized_scores(
    judge_score_matrix: dict[str, dict[str, float]],
    candidate_ids: list[str],
) -> dict[str, dict[str, float]]:
    """Compute per-candidate raw_mean, z_score, and Borda rank score (0-10) across judges.

    Neutralizes leniency/harshness calibration bias (e.g. a +3.0pt judge vs a strict judge).
    """
    n = len(candidate_ids)
    if n == 0:
        return {}

    per_judge_z: dict[str, dict[str, float]] = {}
    per_judge_borda: dict[str, dict[str, float]] = {}
    for jkey, scores in judge_score_matrix.items():
        vals = [scores[cid] for cid in candidate_ids if cid in scores]
        if not vals:
            continue
        mean_v = sum(vals) / len(vals)
        sd_v = statistics.pstdev(vals) if len(vals) >= 2 else 0.0
        per_judge_z[jkey] = {
            cid: ((scores[cid] - mean_v) / sd_v) if sd_v > 1e-9 else 0.0
            for cid in candidate_ids
            if cid in scores
        }
        # Fractional Borda ranking (handles ties cleanly via average rank, scaled 0..10)
        present = [(cid, scores[cid]) for cid in candidate_ids if cid in scores]
        present.sort(key=lambda t: t[1])  # ascending: worst=0, best=m-1
        m = len(present)
        b_map: dict[str, float] = {}
        i = 0
        while i < m:
            j = i
            while j + 1 < m and abs(present[j + 1][1] - present[i][1]) < 1e-9:
                j += 1
            avg_rank = (i + j) / 2.0
            norm_borda = (10.0 * avg_rank / (m - 1)) if m > 1 else 5.0
            for k in range(i, j + 1):
                b_map[present[k][0]] = norm_borda
            i = j + 1
        per_judge_borda[jkey] = b_map

    out: dict[str, dict[str, float]] = {}
    for cid in candidate_ids:
        raws = [s[cid] for s in judge_score_matrix.values() if cid in s]
        zs = [zm[cid] for zm in per_judge_z.values() if cid in zm]
        bs = [bm[cid] for bm in per_judge_borda.values() if cid in bm]
        out[cid] = {
            "raw_score": round(sum(raws) / len(raws), 3) if raws else -1.0,
            "z_score": round(sum(zs) / len(zs), 4) if zs else 0.0,
            "borda_score": round(sum(bs) / len(bs), 3) if bs else -1.0,
        }
    return out


_PAIRWISE_SCHEMA: dict[str, Any] = {
    "type": "object",
    "required": ["winner", "reason"],
    "properties": {
        "winner": {"type": "string", "enum": ["A", "B", "tie"]},
        "margin": {"type": "string"},
        "reason": {"type": "string"},
    },
}


async def run_best_of_n(
    engine: SwarmEngine,
    *,
    models: list[ModelSpec],
    judge_model: ModelSpec,
    judge_models: list[ModelSpec] | None = None,
    prompt: str,
    system_prompt: str = "",
    shared_context: str = "",
    agents: int = 12,
    rubric: str = "",
    angles: list[str] | None = None,
    temp_range: tuple[float, float] = (0.2, 0.9),
    max_tokens: int = 1500,
    judge_max_tokens: int = 650,
    normalize_judges: bool = True,
    pairwise_top_k: int = 0,
    synthesize: bool = False,
    synth_model: ModelSpec | None = None,
    seed: int = 42,
    dry_run: bool = False,
) -> dict[str, Any]:
    """Generate N candidates across models/temperatures, blind-judge with z-score/Borda normalization + optional swapped-order pairwise finals."""
    t0 = time.monotonic()
    judges = list(judge_models) if judge_models else [judge_model]
    engine.register_run(
        "best-of-n",
        {
            "models": [m.canonical for m in models],
            "judge_models": [j.canonical for j in judges],
            "agents": agents,
            "normalize_judges": normalize_judges,
            "pairwise_top_k": pairwise_top_k,
        },
    )

    allocated = allocate_weighted_models(models, agents)
    temps = compute_temp_schedule(agents, temp_range=temp_range)
    angle_pool = angles if angles else list(_DEFAULT_ANGLES)

    gen_sys = system_prompt or (
        "You are an expert systems and algorithm architect competing in an anonymous blind evaluation. "
        "Deliver a complete, self-contained, technically rigorous solution that fits cleanly within the token budget. "
        "Prioritize concrete equations, exact bounds, and concise pseudocode over verbose prose so your answer never truncates."
    )
    gen_shared = f"{shared_context}\n\n{prompt}".strip() if shared_context else prompt
    gen_tasks: list[AgentTask] = []
    for idx, spec in enumerate(allocated):
        angle = angle_pool[idx % len(angle_pool)]
        up = f"Assigned design lens: {angle}. Finish ALL required sections concisely without truncation."
        gen_tasks.append(
            AgentTask(
                item_key=f"bon:gen:{idx:03d}:{spec.canonical}",
                agent_id=f"cand_{idx:03d}",
                item_id="challenge",
                spec=spec,
                system_prompt=gen_sys,
                shared_context=gen_shared,
                user_prompt=up,
                phase="generate",
                max_tokens=max_tokens,
                temperature=temps[idx],
                expect_json=False,
                metadata={"candidate_idx": idx, "angle": angle},
            )
        )

    rubric_text = rubric or (
        "Score 0-10 on: (1) correctness & edge-case safety, (2) concrete architecture/algorithm rigor & math, "
        "(3) completeness (explicitly penalize truncated or missing sections), (4) clarity & concrete sizing/bounds."
    )
    judge_sys = (
        "You are a strict, impartial blind evaluator grading anonymous solutions against a fixed rubric. "
        "You do NOT know which model or author produced each candidate. Calibrate tightly across the full 0-10 scale:\n"
        "- 9.0-10.0: Complete, mathematically sound, handles every requirement & edge case with concrete sizing.\n"
        "- 7.0-8.9: Strong architecture with minor gaps, slightly loose bounds, or one weak section.\n"
        "- 4.0-6.9: Partially complete, hand-waved math, or truncated before finishing key requirements.\n"
        "- 0.0-3.9: Fundamentally broken, contradicts requirements, or severely incomplete.\n\n"
        f"RUBRIC:\n{rubric_text}\n\n"
        "BREVITY RULE: Put scalar scores FIRST. Keep strengths and weaknesses to AT MOST 2 bullets each, <=15 words per bullet.\n"
        "Respond with STRICT JSON ONLY (zero markdown fences or extra text):\n"
        '{"score": <0.0-10.0>, "verdict": "strong|solid|weak", "correctness": <0-10>, "rigor": <0-10>, "clarity": <0-10>, '
        '"strengths": ["<=15 words"], "weaknesses": ["<=15 words"]}'
    )
    judge_shared = f"=== CHALLENGE ===\n{prompt}" + (f"\n\n=== SHARED CONTEXT ===\n{shared_context}" if shared_context else "")

    if dry_run:
        est_gen = engine.dry_run_estimate(gen_tasks)
        mock_judge_tasks = [
            AgentTask(
                item_key=f"bon:judge:{j.canonical}:{i:03d}",
                agent_id=f"judge_{j_idx}_{i:03d}",
                item_id=f"anon_{i:03d}",
                spec=j,
                system_prompt=judge_sys,
                shared_context=judge_shared,
                user_prompt=f"=== ANONYMOUS CANDIDATE #{i + 1} ===\n" + ("x" * (max_tokens * 2)),
                phase="judge",
                max_tokens=judge_max_tokens,
                temperature=0.1,
                expect_json=True,
            )
            for j_idx, j in enumerate(judges)
            for i in range(agents)
        ]
        est_judge = engine.dry_run_estimate(mock_judge_tasks)
        pw_calls = 0
        if pairwise_top_k >= 2:
            k_eff = min(agents, pairwise_top_k)
            pw_calls = k_eff * (k_eff - 1) * len(judges)
        return {
            "dry_run": True,
            "mode": "best-of-n",
            "generation_estimate": est_gen,
            "judge_estimate": est_judge,
            "pairwise_finals_calls": pw_calls,
            "total_est_cost_usd": round(est_gen["est_cost_usd"] + est_judge["est_cost_usd"], 6),
            "within_budget": (engine.budget_usd <= 0)
            or ((est_gen["est_cost_usd"] + est_judge["est_cost_usd"]) <= engine.budget_usd),
        }

    gen_outcomes = await engine.run_batch(gen_tasks, session_scope="bon-gen")
    valid_cands = [o for o in gen_outcomes if o.status == "ok" and o.raw_output.strip()]

    rng_base = random.Random(seed)
    base_shuffled = list(valid_cands)
    rng_base.shuffle(base_shuffled)
    anon_map: dict[str, TaskOutcome] = {f"CAND-{pos + 1:03d}": cand for pos, cand in enumerate(base_shuffled)}
    anon_ids = list(anon_map.keys())

    judge_tasks: list[AgentTask] = []
    judge_schema = {
        "type": "object",
        "required": ["score", "verdict"],
        "properties": {
            "score": {"type": "number", "minimum": 0, "maximum": 10},
            "verdict": {"type": "string"},
        },
    }

    for j_idx, j_spec in enumerate(judges):
        j_order = list(anon_ids)
        random.Random(seed + j_idx * 997).shuffle(j_order)
        for pos, anon_id in enumerate(j_order):
            cand = anon_map[anon_id]
            judge_tasks.append(
                AgentTask(
                    item_key=f"bon:judge:{anon_id}:{j_spec.canonical}",
                    agent_id=f"judge_{j_idx}_{pos:03d}",
                    item_id=anon_id,
                    spec=j_spec,
                    system_prompt=judge_sys,
                    shared_context=judge_shared,
                    user_prompt=f"=== ANONYMOUS CANDIDATE {anon_id} ===\n{cand.raw_output}",
                    phase="judge",
                    max_tokens=judge_max_tokens,
                    temperature=0.1,
                    expect_json=True,
                    json_schema=judge_schema,
                    metadata={"anon_id": anon_id, "source_agent_id": cand.task.agent_id, "source_model": cand.task.spec.canonical},
                )
            )

    judge_outcomes = await engine.run_batch(judge_tasks, session_scope="bon-judge")

    by_anon_evals: dict[str, list[TaskOutcome]] = defaultdict(list)
    judge_score_matrix: dict[str, dict[str, float]] = defaultdict(dict)
    for jo in judge_outcomes:
        aid = str(jo.task.item_id)
        by_anon_evals[aid].append(jo)
        if jo.status == "ok" and jo.parse_ok and isinstance(jo.parsed, dict):
            judge_score_matrix[jo.task.spec.canonical][aid] = float(jo.parsed["score"])

    norm_scores = compute_judge_normalized_scores(judge_score_matrix, anon_ids)

    ranked: list[dict[str, Any]] = []
    by_model_scores: dict[str, list[float]] = defaultdict(list)
    by_model_borda: dict[str, list[float]] = defaultdict(list)
    judge_disagreement_records: list[dict[str, Any]] = []

    for anon_id, src in anon_map.items():
        evals = by_anon_evals.get(anon_id, [])
        per_judge: dict[str, Any] = {}
        for jo in evals:
            if jo.status == "ok" and jo.parse_ok and isinstance(jo.parsed, dict):
                per_judge[jo.task.spec.canonical] = jo.parsed
                judge_disagreement_records.append(
                    {
                        "item_id": anon_id,
                        "agent_id": jo.task.agent_id,
                        "model": jo.task.spec.canonical,
                        "model_family": jo.task.spec.family,
                        "parsed": jo.parsed,
                    }
                )
        ns = norm_scores.get(anon_id, {"raw_score": -1.0, "z_score": 0.0, "borda_score": -1.0})
        if ns["raw_score"] >= 0:
            by_model_scores[src.task.spec.canonical].append(ns["raw_score"])
            by_model_borda[src.task.spec.canonical].append(ns["borda_score"])
        ranked.append(
            {
                "anon_id": anon_id,
                "agent_id": src.task.agent_id,
                "model": src.task.spec.canonical,
                "model_family": src.task.spec.family,
                "temperature": src.task.temperature,
                "angle": src.task.metadata.get("angle"),
                "truncated": src.finish_reason.lower() == "length",
                "score": ns["raw_score"],
                "z_score": ns["z_score"],
                "borda_score": ns["borda_score"],
                "judge_eval": next(iter(per_judge.values()), None) if len(judges) == 1 else per_judge,
                "judge_status": "ok" if per_judge else "parse_error",
                "output": src.raw_output,
            }
        )

    if normalize_judges and len(judges) >= 2:
        ranked.sort(key=lambda r: (r["borda_score"], r["z_score"], r["score"]), reverse=True)
    else:
        ranked.sort(key=lambda r: (r["score"], r["z_score"]), reverse=True)

    # Optional order-swapped Top-K pairwise finals (cancels judge position bias!)
    all_outcomes: list[TaskOutcome] = [*gen_outcomes, *judge_outcomes]
    pairwise_report: dict[str, Any] | None = None
    if pairwise_top_k >= 2 and len(ranked) >= 2:
        finalists = ranked[: min(pairwise_top_k, len(ranked))]
        pw_sys = (
            "You are a strict blind head-to-head evaluator comparing Candidate A vs Candidate B on the exact same challenge. "
            "Pick the superior, more complete, more mathematically rigorous solution. Do NOT favor Candidate A by position.\n"
            f"RUBRIC: {rubric_text}\n"
            'Respond with STRICT JSON ONLY: {"winner": "A" | "B" | "tie", "margin": "decisive|narrow|tie", "reason": "<=20 words"}'
        )
        pw_tasks: list[AgentTask] = []
        pairs: list[tuple[dict[str, Any], dict[str, Any]]] = []
        for i in range(len(finalists)):
            for j in range(i + 1, len(finalists)):
                pairs.append((finalists[i], finalists[j]))

        for j_spec in judges:
            for c_left, c_right in pairs:
                for order_tag, cand_a, cand_b in (("ab", c_left, c_right), ("ba", c_right, c_left)):
                    up = (
                        f"=== CANDIDATE A ===\n{cand_a['output']}\n\n"
                        f"=== CANDIDATE B ===\n{cand_b['output']}\n\n"
                        "Which candidate is superior? Return STRICT JSON ONLY."
                    )
                    pw_tasks.append(
                        AgentTask(
                            item_key=f"bon:pw:{c_left['anon_id']}_vs_{c_right['anon_id']}:{order_tag}:{j_spec.canonical}",
                            agent_id=f"pw_{j_spec.family}_{c_left['anon_id']}_{c_right['anon_id']}_{order_tag}",
                            item_id=f"{c_left['anon_id']}_vs_{c_right['anon_id']}",
                            spec=j_spec,
                            system_prompt=pw_sys,
                            shared_context=judge_shared,
                            user_prompt=up,
                            phase="pairwise_finals",
                            max_tokens=220,
                            temperature=0.1,
                            expect_json=True,
                            json_schema=_PAIRWISE_SCHEMA,
                            metadata={
                                "pair_key": (c_left["anon_id"], c_right["anon_id"], j_spec.canonical),
                                "order": order_tag,
                                "cand_a": cand_a["anon_id"],
                                "cand_b": cand_b["anon_id"],
                            },
                        )
                    )

        pw_outs = await engine.run_batch(pw_tasks, session_scope="bon-pairwise")
        all_outcomes.extend(pw_outs)

        # Group forward (ab) + swapped (ba) judgments per (pair, judge)
        by_pair_judge: dict[tuple[str, str, str], dict[str, str]] = defaultdict(dict)
        for po in pw_outs:
            pk = po.task.metadata["pair_key"]
            order_tag = po.task.metadata["order"]
            if po.status == "ok" and po.parse_ok and isinstance(po.parsed, dict):
                w = str(po.parsed.get("winner") or "tie").strip().upper()
                resolved = po.task.metadata["cand_a"] if w == "A" else (po.task.metadata["cand_b"] if w == "B" else "tie")
            else:
                resolved = "tie"
            by_pair_judge[pk][order_tag] = resolved

        pw_stats: dict[str, dict[str, float]] = {
            f["anon_id"]: {"wins": 0.0, "ties": 0.0, "losses": 0.0, "points": 0.0} for f in finalists
        }
        consistent_pairs = 0
        position_biased_pairs = 0
        matchups: list[dict[str, Any]] = []
        for (c1, c2, jkey), res_map in by_pair_judge.items():
            w_ab = res_map.get("ab", "tie")
            w_ba = res_map.get("ba", "tie")
            if w_ab == w_ba:
                consistent_pairs += 1
                outcome_winner = w_ab
            else:
                # Swapping A/B flipped the decision -> position bias -> record as a tie!
                position_biased_pairs += 1
                outcome_winner = "tie"
            if outcome_winner == c1:
                pw_stats[c1]["wins"] += 1
                pw_stats[c1]["points"] += 1.0
                pw_stats[c2]["losses"] += 1
            elif outcome_winner == c2:
                pw_stats[c2]["wins"] += 1
                pw_stats[c2]["points"] += 1.0
                pw_stats[c1]["losses"] += 1
            else:
                pw_stats[c1]["ties"] += 1
                pw_stats[c2]["ties"] += 1
                pw_stats[c1]["points"] += 0.5
                pw_stats[c2]["points"] += 0.5
            matchups.append(
                {
                    "pair": [c1, c2],
                    "judge": jkey,
                    "forward_winner": w_ab,
                    "swapped_winner": w_ba,
                    "position_consistent": w_ab == w_ba,
                    "resolved_winner": outcome_winner,
                }
            )

        for f in finalists:
            f["pairwise"] = pw_stats[f["anon_id"]]
        finalists_sorted = sorted(
            finalists,
            key=lambda r: (r["pairwise"]["points"], r["borda_score"], r["z_score"], r["score"]),
            reverse=True,
        )
        ranked = [*finalists_sorted, *ranked[len(finalists) :]]
        total_duels = consistent_pairs + position_biased_pairs
        pairwise_report = {
            "top_k": len(finalists),
            "total_swapped_pairs": total_duels,
            "position_consistent_pairs": consistent_pairs,
            "position_bias_flips": position_biased_pairs,
            "position_bias_rate": round(position_biased_pairs / max(1, total_duels), 4),
            "standings": [
                {"anon_id": f["anon_id"], "model": f["model"], "borda_score": f["borda_score"], **f["pairwise"]}
                for f in finalists_sorted
            ],
            "matchups": matchups,
        }

    synthesis_out: dict[str, Any] | None = None
    if synthesize and ranked:
        s_model = synth_model or judges[0]
        top3 = ranked[:3]
        top_block = "\n\n".join(
            f"### Top Candidate #{i + 1} (Raw {c['score']:.2f}/10 | Borda {c['borda_score']:.2f}/10)\n{c['output']}"
            for i, c in enumerate(top3)
        )
        synth_task = AgentTask(
            item_key=f"bon:synth:{s_model.canonical}",
            agent_id="synthesizer",
            item_id="synthesis",
            spec=s_model,
            system_prompt="Synthesize the strongest elements from the top candidates into one cohesive, superior final solution. Fix weaknesses noted by the judge.",
            shared_context=judge_shared,
            user_prompt=f"{top_block}\n\nProduce the definitive synthesized solution.",
            phase="synthesize",
            max_tokens=max_tokens,
            temperature=0.2,
            expect_json=False,
        )
        s_outs = await engine.run_batch([synth_task], session_scope="bon-synth")
        all_outcomes.extend(s_outs)
        synthesis_out = _outcome_to_dict(s_outs[0])

    model_scoreboard = {
        m: {
            "n": len(sc),
            "mean_score": round(sum(sc) / len(sc), 3),
            "mean_borda": round(sum(by_model_borda[m]) / len(by_model_borda[m]), 3) if by_model_borda[m] else -1.0,
            "max_score": round(max(sc), 3),
            "min_score": round(min(sc), 3),
        }
        for m, sc in sorted(by_model_scores.items(), key=lambda kv: -(sum(kv[1]) / len(kv[1])))
    }

    gen_families = {m.family for m in models}
    summary = _summarize_outcomes(all_outcomes, time.monotonic() - t0)
    summary["cross_family_judge"] = all(j.family not in gen_families for j in judges)
    summary["judges_normalized"] = normalize_judges and len(judges) >= 2
    result: dict[str, Any] = {
        "mode": "best-of-n",
        "run_id": engine.run_id,
        "summary": summary,
        "judge_model": judges[0].canonical,
        "judge_models": [j.canonical for j in judges],
        "judge_disagreement": analyze_disagreement(judge_disagreement_records) if len(judges) >= 2 else {},
        "model_scoreboard": model_scoreboard,
        "winner": ranked[0] if ranked else None,
        "ranked_candidates": ranked,
        "synthesis": synthesis_out,
        "shard_telemetry": engine.shard_telemetry,
    }
    if pairwise_report is not None:
        result["pairwise_finals"] = pairwise_report
    engine.update_summary(summary)
    return result


# ---------------------------------------------------------------------------
# Mode 3: evolve (Multi-Round Evolutionary / Hill-Climb)
# ---------------------------------------------------------------------------


_SEARCH_REPLACE_RE = re.compile(
    r"<<<<<<<\s*SEARCH\s*\n([\s\S]*?)\n=======\s*\n([\s\S]*?)\n>>>>>>>\s*REPLACE",
)
_UNIFIED_HUNK_RE = re.compile(r"^@@\s+-(\d+)(?:,(\d+))?\s+\+(\d+)(?:,(\d+))?\s+@@")


def _strip_outer_fence(text: str) -> str:
    raw = text.strip()
    if raw.startswith("```"):
        first_nl = raw.find("\n")
        last_fence = raw.rfind("```")
        if first_nl != -1 and last_fence > first_nl:
            return raw[first_nl + 1 : last_fence].strip()
    return raw


def apply_mutation_patch(parent_text: str, patch_text: str) -> tuple[str, bool]:
    """Safely apply SEARCH/REPLACE blocks or unified diffs to `parent_text`.

    Normalizes outer markdown fences on both parent and patch, rejects truncated half-patches cleanly
    (preserving `parent_text` instead of corrupting it with raw `<<<<<<< SEARCH` markers), and falls
    back cleanly when a model emits a standalone full replacement.
    """
    clean_parent = _strip_outer_fence(parent_text)
    raw = _strip_outer_fence(patch_text)

    # 1. SEARCH/REPLACE blocks
    blocks = _SEARCH_REPLACE_RE.findall(raw)
    if blocks:
        updated = clean_parent
        applied_any = False
        for old_seg, new_seg in blocks:
            if old_seg in updated:
                updated = updated.replace(old_seg, new_seg, 1)
                applied_any = True
            else:
                # Try whitespace-trimmed line matching when indentation/blank lines differ slightly
                old_stripped = old_seg.strip()
                if old_stripped and old_stripped in updated:
                    updated = updated.replace(old_stripped, new_seg.strip(), 1)
                    applied_any = True
        if applied_any:
            return updated, True
        return clean_parent, False

    # Guard: truncated SEARCH/REPLACE block (never return raw conflict markers as candidate code!)
    if "<<<<<<< SEARCH" in raw:
        return clean_parent, False

    # 2. Unified diff hunks (@@ -old_start,old_len +new_start,new_len @@)
    lines = raw.splitlines()
    if any(_UNIFIED_HUNK_RE.match(ln) for ln in lines):
        orig_lines = clean_parent.splitlines()
        out_lines: list[str] = []
        orig_idx = 0
        i = 0
        applied_hunks = 0
        while i < len(lines):
            m = _UNIFIED_HUNK_RE.match(lines[i])
            if not m:
                i += 1
                continue
            target_start = max(0, int(m.group(1)) - 1)
            if target_start > orig_idx:
                out_lines.extend(orig_lines[orig_idx:target_start])
                orig_idx = target_start
            i += 1
            while i < len(lines) and not _UNIFIED_HUNK_RE.match(lines[i]):
                ln = lines[i]
                if ln.startswith(("+++ ", "--- ")):
                    i += 1
                    continue
                if ln.startswith(" "):
                    out_lines.append(ln[1:])
                    orig_idx += 1
                elif ln.startswith("-"):
                    orig_idx += 1
                elif ln.startswith("+"):
                    out_lines.append(ln[1:])
                elif ln.startswith("\\ No newline"):
                    pass
                else:
                    break
                i += 1
            applied_hunks += 1
        if applied_hunks > 0:
            out_lines.extend(orig_lines[orig_idx:])
            return "\n".join(out_lines), True

    # 3. Fallback: model returned full replacement text
    return raw, False


def _run_eval_cmd(eval_cmd: str, candidate_text: str, timeout_s: float = 20.0) -> tuple[float, str]:
    """Run deterministic shell evaluator safely via temp file ($FANOUT_CANDIDATE_FILE + {candidate_file}/{file}) AND stdin.

    NEVER shell-interpolates raw candidate content (immune to quotes, backticks, $(), newlines).
    """
    with tempfile.NamedTemporaryFile("w", suffix=".txt", delete=False, encoding="utf-8") as tf:
        tf.write(candidate_text)
        tmp_path = Path(tf.name)
    try:
        quoted_path = shlex.quote(str(tmp_path))
        cmd = eval_cmd.replace("{candidate_file}", quoted_path).replace("{file}", quoted_path)
        env = dict(os.environ)
        env["FANOUT_CANDIDATE_FILE"] = str(tmp_path)
        proc = subprocess.run(
            cmd,
            shell=True,
            input=candidate_text,
            env=env,
            capture_output=True,
            text=True,
            timeout=timeout_s,
            check=False,
        )
        stdout = (proc.stdout or "").strip()
        stderr = (proc.stderr or "").strip()
        if proc.returncode != 0 and not stdout:
            return 0.0, f"exit={proc.returncode}: {stderr[:240]}"
        try:
            obj = json.loads(stdout)
            if isinstance(obj, dict) and "score" in obj:
                return float(obj["score"]), str(obj.get("feedback") or stderr[:200])
            if isinstance(obj, (int, float)):
                return float(obj), stderr[:200]
        except json.JSONDecodeError:
            pass
        lines = [ln.strip() for ln in stdout.splitlines() if ln.strip()]
        if lines:
            try:
                return float(lines[-1].split()[0]), "\n".join(lines[:-1])[:240]
            except ValueError:
                pass
        return 0.0, f"Unparseable eval output: {stdout[:200]}"
    except subprocess.TimeoutExpired:
        return 0.0, f"Evaluator timed out after {timeout_s}s"
    finally:
        tmp_path.unlink(missing_ok=True)


async def run_evolve(
    engine: SwarmEngine,
    *,
    models: list[ModelSpec],
    prompt: str,
    system_prompt: str = "",
    shared_context: str = "",
    rounds: int = 3,
    pop_size: int = 8,
    top_k: int = 3,
    mutation_mode: str = "full",
    eval_cmd: str | None = None,
    judge_model: ModelSpec | None = None,
    rubric: str = "",
    target_score: float | None = None,
    temp_range: tuple[float, float] = (0.3, 0.9),
    max_tokens: int = 1000,
    dry_run: bool = False,
) -> dict[str, Any]:
    """Run R rounds of generate/mutate (full or diff-patch) -> score (safe shell eval or LLM judge) -> select top-K elites."""
    t0 = time.monotonic()
    engine.register_run(
        "evolve",
        {
            "models": [m.canonical for m in models],
            "rounds": rounds,
            "pop_size": pop_size,
            "top_k": top_k,
            "mutation_mode": mutation_mode,
        },
    )
    if not eval_cmd and not judge_model:
        judge_model = models[0]

    gen_sys = system_prompt or (
        "You are an evolutionary optimizer producing candidate solutions. "
        "Output ONLY the improved candidate solution (or requested patch blocks in diff mode) with no surrounding commentary."
    )
    judge_sys = (
        "You are a strict numeric scorer. Grade the candidate on a 0-10 scale.\n"
        f"RUBRIC: {rubric or 'Correctness, completeness, conciseness, and robustness.'}\n"
        'Return STRICT JSON ONLY: {"score": <0.0-10.0>, "feedback": "<specific actionable critique>"}'
    )
    judge_schema = {"type": "object", "required": ["score"], "properties": {"score": {"type": "number"}}}

    if dry_run:
        allocated = allocate_weighted_models(models, pop_size)
        mock_tasks: list[AgentTask] = []
        for r in range(rounds):
            for idx, spec in enumerate(allocated):
                mock_tasks.append(
                    AgentTask(
                        item_key=f"evo:r{r}:gen:{idx}",
                        agent_id=f"r{r}_c{idx}",
                        item_id=f"r{r}",
                        spec=spec,
                        system_prompt=gen_sys,
                        shared_context=shared_context,
                        user_prompt=prompt + ("\n" + "x" * 600 if r > 0 else ""),
                        phase=f"evolve_r{r}",
                        round_or_tick=r,
                        max_tokens=max_tokens,
                    )
                )
            if judge_model and not eval_cmd:
                for idx in range(pop_size):
                    mock_tasks.append(
                        AgentTask(
                            item_key=f"evo:r{r}:eval:{idx}",
                            agent_id=f"r{r}_j{idx}",
                            item_id=f"r{r}_c{idx}",
                            spec=judge_model,
                            system_prompt=judge_sys,
                            shared_context=prompt,
                            user_prompt="x" * (max_tokens * 2),
                            phase=f"eval_r{r}",
                            round_or_tick=r,
                            max_tokens=300,
                            expect_json=True,
                        )
                    )
        return engine.dry_run_estimate(mock_tasks)

    elites: list[dict[str, Any]] = []
    history: list[dict[str, Any]] = []
    all_outcomes: list[TaskOutcome] = []
    allocated = allocate_weighted_models(models, pop_size)
    temps = compute_temp_schedule(pop_size, temp_range=temp_range)

    for r in range(rounds):
        gen_tasks: list[AgentTask] = []
        parent_by_agent: dict[str, str] = {}
        for idx, spec in enumerate(allocated):
            ag_id = f"r{r}_cand_{idx:03d}"
            task_shared = shared_context
            if r == 0 or not elites:
                up = f"{prompt}\n\nProduce distinct candidate #{idx + 1}."
            else:
                parent = elites[idx % len(elites)]
                parent_by_agent[ag_id] = parent["output"]
                other = elites[(idx + 1) % len(elites)] if len(elites) > 1 else None
                crossover = (
                    f"\n\nSecondary elite for optional crossover (score {other['score']:.2f}):\n{other['output']}"
                    if other and idx % 2 == 1
                    else ""
                )
                if mutation_mode == "diff":
                    clean_parent = _strip_outer_fence(parent["output"])
                    parent_by_agent[ag_id] = clean_parent
                    # Put shared prompt + clean parent elite FIRST in shared_context for high KV cache reuse across offspring!
                    task_shared = (
                        f"{shared_context}\n\n{prompt}\n\n=== PARENT ELITE (score {parent['score']:.2f}) ===\n{clean_parent}"
                    ).strip()
                    up = (
                        f"=== EVALUATOR FEEDBACK ===\n{parent['feedback']}{crossover}\n\n"
                        "Emit ONLY 1-2 targeted SEARCH/REPLACE patch blocks editing ONLY the specific 2-6 lines you want to improve "
                        "(NEVER copy the whole file into SEARCH; emit ZERO prose):\n"
                        "<<<<<<< SEARCH\n<2-6 exact contiguous lines from parent>\n=======\n<improved replacement lines>\n>>>>>>> REPLACE"
                    )
                else:
                    up = (
                        f"{prompt}\n\n=== PARENT ELITE (score {parent['score']:.2f}) ===\n{parent['output']}\n\n"
                        f"=== EVALUATOR FEEDBACK ===\n{parent['feedback']}{crossover}\n\n"
                        "Mutate and improve the parent to fix every weakness and raise the score."
                    )
            gen_tasks.append(
                AgentTask(
                    item_key=f"evo:r{r}:gen:{idx:03d}:{spec.canonical}",
                    agent_id=ag_id,
                    item_id=f"round_{r}",
                    spec=spec,
                    system_prompt=gen_sys,
                    shared_context=task_shared,
                    user_prompt=up,
                    phase=f"evolve_r{r}",
                    round_or_tick=r,
                    max_tokens=max_tokens,
                    temperature=temps[idx],
                )
            )

        gen_outs = await engine.run_batch(gen_tasks, session_scope=f"evo-r{r}")
        all_outcomes.extend(gen_outs)

        # Materialize candidate texts (applying diff patches in Gen 1+ when mutation_mode == 'diff')
        materialized: list[tuple[TaskOutcome, str, bool]] = []
        patches_applied = 0
        for o in gen_outs:
            if o.status != "ok" or not o.raw_output.strip():
                continue
            cand_text = o.raw_output
            was_patched = False
            if mutation_mode == "diff" and o.task.agent_id in parent_by_agent:
                cand_text, was_patched = apply_mutation_patch(parent_by_agent[o.task.agent_id], o.raw_output)
                if was_patched:
                    patches_applied += 1
            materialized.append((o, cand_text, was_patched))

        scored_round: list[dict[str, Any]] = []
        if eval_cmd:
            for o, cand_text, was_patched in materialized:
                sc, fb = await asyncio.to_thread(_run_eval_cmd, eval_cmd, cand_text)
                scored_round.append(
                    {
                        "round": r,
                        "agent_id": o.task.agent_id,
                        "model": o.task.spec.canonical,
                        "patched": was_patched,
                        "score": sc,
                        "feedback": fb,
                        "output": cand_text,
                    }
                )
        elif judge_model:
            j_tasks = [
                AgentTask(
                    item_key=f"evo:r{r}:eval:{o.task.agent_id}:{judge_model.canonical}",
                    agent_id=f"r{r}_judge_{i:03d}",
                    item_id=o.task.agent_id,
                    spec=judge_model,
                    system_prompt=judge_sys,
                    shared_context=f"=== TASK ===\n{prompt}",
                    user_prompt=f"=== CANDIDATE ===\n{cand_text}",
                    phase=f"eval_r{r}",
                    round_or_tick=r,
                    max_tokens=300,
                    temperature=0.1,
                    expect_json=True,
                    json_schema=judge_schema,
                )
                for i, (o, cand_text, _) in enumerate(materialized)
            ]
            j_outs = await engine.run_batch(j_tasks, session_scope=f"evo-eval-r{r}")
            all_outcomes.extend(j_outs)
            for (cand_o, cand_text, was_patched), jo in zip(materialized, j_outs, strict=True):
                sc = float(jo.parsed["score"]) if (jo.status == "ok" and jo.parse_ok and isinstance(jo.parsed, dict)) else 0.0
                fb = str(jo.parsed.get("feedback", "")) if isinstance(jo.parsed, dict) else jo.error
                scored_round.append(
                    {
                        "round": r,
                        "agent_id": cand_o.task.agent_id,
                        "model": cand_o.task.spec.canonical,
                        "patched": was_patched,
                        "score": sc,
                        "feedback": fb,
                        "output": cand_text,
                    }
                )

        pool = [*elites, *scored_round]
        pool.sort(key=lambda x: x["score"], reverse=True)
        elites = pool[: max(1, top_k)]
        round_scores = [x["score"] for x in scored_round]
        history.append(
            {
                "round": r,
                "evaluated": len(scored_round),
                "patches_applied": patches_applied,
                "round_best": round(max(round_scores), 4) if round_scores else 0.0,
                "round_mean": round(sum(round_scores) / len(round_scores), 4) if round_scores else 0.0,
                "global_best": round(elites[0]["score"], 4) if elites else 0.0,
            }
        )
        if target_score is not None and elites and elites[0]["score"] >= target_score:
            break
        if engine.guard.budget_usd > 0 and engine.guard.remaining_usd() <= 0.002:
            break

    summary = _summarize_outcomes(all_outcomes, time.monotonic() - t0)
    result = {
        "mode": "evolve",
        "run_id": engine.run_id,
        "mutation_mode": mutation_mode,
        "summary": summary,
        "rounds_completed": len(history),
        "history": history,
        "best": elites[0] if elites else None,
        "elites": elites,
        "shard_telemetry": engine.shard_telemetry,
    }
    engine.update_summary(summary)
    return result


# ---------------------------------------------------------------------------
# Mode 4: sim (Stateful Multi-Tick Simulation / Game)
# ---------------------------------------------------------------------------


def load_resolver_hook(spec_str: str) -> dict[str, Any]:
    """Load a Python simulation resolver module from `path/to/game.py[:resolve_tick]`.

    Expected exports:
      - resolve_tick(world, actions, tick) -> (new_world, tick_summary)   [REQUIRED]
      - init_world(agents, config) -> world                               [OPTIONAL]
      - build_agent_view(world, agent, tick) -> (shared_public, private)  [OPTIONAL]
      - system_prompt(world, config) -> str                               [OPTIONAL]
    """
    if ":" in spec_str and not spec_str.endswith(".py"):
        path_part, fn_name = spec_str.rsplit(":", 1)
    else:
        path_part, fn_name = spec_str, "resolve_tick"
    mod_path = Path(path_part).expanduser().resolve()
    if not mod_path.is_file():
        raise FileNotFoundError(f"Simulation resolver file not found: {mod_path}")

    mod_spec = importlib.util.spec_from_file_location(f"fanout_sim_{mod_path.stem}", mod_path)
    if mod_spec is None or mod_spec.loader is None:
        raise ImportError(f"Could not load module from {mod_path}")
    module = importlib.util.module_from_spec(mod_spec)
    mod_spec.loader.exec_module(module)

    resolve_fn = getattr(module, fn_name, None)
    if not callable(resolve_fn):
        raise AttributeError(f"Resolver '{mod_path}' does not expose callable '{fn_name}'")

    return {
        "resolve_tick": resolve_fn,
        "init_world": getattr(module, "init_world", None),
        "build_agent_view": getattr(module, "build_agent_view", None),
        "system_prompt": getattr(module, "system_prompt", None),
        "action_schema": getattr(module, "ACTION_SCHEMA", None),
    }


async def run_sim(
    engine: SwarmEngine,
    *,
    models: list[ModelSpec],
    resolver: str | dict[str, Any],
    agents: int = 12,
    ticks: int = 6,
    system_prompt: str = "",
    sim_config: dict[str, Any] | None = None,
    temperature: float = 0.4,
    max_tokens: int = 400,
    dry_run: bool = False,
) -> dict[str, Any]:
    """Run N stateful agents across T ticks with public world state, private memory, and deterministic resolver."""
    t0 = time.monotonic()
    hooks = load_resolver_hook(resolver) if isinstance(resolver, str) else resolver
    cfg = dict(sim_config or {})
    cfg.setdefault("ticks", ticks)
    cfg.setdefault("agents", agents)

    engine.register_run("sim", {"models": [m.canonical for m in models], "agents": agents, "ticks": ticks})

    allocated = allocate_weighted_models(models, agents)
    agent_roster: list[dict[str, Any]] = []
    for idx, spec in enumerate(allocated):
        agent_roster.append(
            {
                "agent_id": f"agent_{idx:02d}",
                "index": idx,
                "model": spec.canonical,
                "model_family": spec.family,
                "spec": spec,
            }
        )

    init_fn = hooks.get("init_world")
    world: dict[str, Any] = (
        init_fn(
            [{k: v for k, v in a.items() if k != "spec"} for a in agent_roster],
            cfg,
        )
        if callable(init_fn)
        else {"tick": 0, "public": {}, "private": {a["agent_id"]: [] for a in agent_roster}}
    )

    sys_fn = hooks.get("system_prompt")
    resolved_sys = system_prompt or (sys_fn(world, cfg) if callable(sys_fn) else (
        "You are an autonomous agent in a multi-tick simultaneous-action simulation. "
        "Reason strategically from the public world state and your private memory. "
        "Respond with STRICT JSON ONLY matching the action schema."
    ))
    action_schema = hooks.get("action_schema")
    view_fn = hooks.get("build_agent_view")
    resolve_fn = hooks["resolve_tick"]

    def _build_tick_tasks(cur_world: dict[str, Any], tick: int) -> list[AgentTask]:
        tick_tasks: list[AgentTask] = []
        default_public = f"=== PUBLIC WORLD STATE (TICK {tick}) ===\n{json.dumps(cur_world.get('public', cur_world), default=str)}"
        for ag in agent_roster:
            ag_clean = {k: v for k, v in ag.items() if k != "spec"}
            if callable(view_fn):
                view = view_fn(cur_world, ag_clean, tick)
                if isinstance(view, tuple) and len(view) == 2:
                    shared_pub, priv = str(view[0]), str(view[1])
                elif isinstance(view, dict):
                    shared_pub = str(view.get("shared_context") or view.get("public") or "")
                    priv = str(view.get("user_prompt") or view.get("private") or "")
                else:
                    shared_pub, priv = default_public, str(view)
            else:
                priv_mem = (cur_world.get("private") or {}).get(ag["agent_id"], [])
                shared_pub = default_public
                priv = f"=== YOUR AGENT ({ag['agent_id']} | {ag['model_family']}) ===\nPrivate memory: {json.dumps(priv_mem, default=str)}\nReturn your JSON action."

            tick_tasks.append(
                AgentTask(
                    item_key=f"sim:t{tick:02d}:{ag['agent_id']}:{ag['spec'].canonical}",
                    agent_id=ag["agent_id"],
                    item_id=f"tick_{tick:02d}",
                    spec=ag["spec"],
                    system_prompt=resolved_sys,
                    shared_context=shared_pub,
                    user_prompt=priv,
                    phase=f"sim_t{tick:02d}",
                    round_or_tick=tick,
                    max_tokens=max_tokens,
                    temperature=temperature,
                    expect_json=True,
                    json_schema=action_schema,
                )
            )
        return tick_tasks

    if dry_run:
        sample_tasks = _build_tick_tasks(world, 0)
        est_one = engine.dry_run_estimate(sample_tasks)
        return {
            "dry_run": True,
            "mode": "sim",
            "ticks": ticks,
            "agents": agents,
            "single_tick_estimate": est_one,
            "est_total_calls": est_one["total_calls"] * ticks,
            "est_total_cost_usd": round(est_one["est_cost_usd"] * ticks, 6),
            "within_budget": (engine.budget_usd <= 0) or ((est_one["est_cost_usd"] * ticks) <= engine.budget_usd),
        }

    replay_ticks: list[dict[str, Any]] = []
    all_outcomes: list[TaskOutcome] = []

    for tick in range(ticks):
        tick_tasks = _build_tick_tasks(world, tick)
        # Reuse a stable session_scope across ticks so identical system_prompt + rules stay hot in KV cache!
        tick_outcomes = await engine.run_batch(tick_tasks, session_scope="sim-world")
        all_outcomes.extend(tick_outcomes)

        actions: dict[str, Any] = {}
        action_meta: dict[str, dict[str, Any]] = {}
        for o in tick_outcomes:
            actions[o.task.agent_id] = o.parsed if (o.status == "ok" and o.parse_ok) else None
            action_meta[o.task.agent_id] = {
                "model": o.task.spec.canonical,
                "model_family": o.task.spec.family,
                "status": o.status,
                "parse_ok": o.parse_ok,
                "action": actions[o.task.agent_id],
                "error": o.error,
            }

        world, tick_summary = resolve_fn(world, actions, tick)
        replay_ticks.append(
            {
                "tick": tick,
                "actions": action_meta,
                "summary": tick_summary,
            }
        )
        if isinstance(tick_summary, dict) and tick_summary.get("halted"):
            break
        if engine.guard.budget_usd > 0 and engine.guard.remaining_usd() <= 0.002:
            break

    summary = _summarize_outcomes(all_outcomes, time.monotonic() - t0)
    summary["ticks_completed"] = len(replay_ticks)
    result = {
        "mode": "sim",
        "run_id": engine.run_id,
        "summary": summary,
        "agents": [{k: v for k, v in a.items() if k != "spec"} for a in agent_roster],
        "ticks": replay_ticks,
        "final_world": world,
        "shard_telemetry": engine.shard_telemetry,
    }
    engine.update_summary(summary)
    return result
