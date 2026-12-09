"""Inter-model disagreement, fuzzy symbol/Jaccard consensus clustering, and single-family outlier analysis."""

from __future__ import annotations

import math
import re
import statistics
from collections import Counter, defaultdict
from typing import Any

_CAT_FIELDS = ("verdict", "severity", "decision", "action", "winner", "status", "category", "label", "risk_level")
_NUM_FIELDS = ("score", "overall_score", "rating", "severity_score", "confidence", "quality", "rank")
_LIST_FIELDS = ("findings", "bugs", "issues", "vulnerabilities", "risks", "defects", "rules", "evidence")
_NORM_TOKEN_RE = re.compile(r"[^a-z0-9]+")
_STOPWORDS = frozenset(
    {
        "the", "and", "for", "with", "when", "that", "this", "from", "into", "can", "may",
        "not", "are", "was", "will", "use", "using", "used", "without", "potential", "possible",
        "bug", "issue", "error", "failure", "invalid", "missing", "incorrect", "handling",
    }
)


def _tokenize(text: str) -> set[str]:
    return {t for t in _NORM_TOKEN_RE.split(text.lower()) if len(t) > 2 and t not in _STOPWORDS}


def _normalize_location(raw_loc: str) -> str:
    """Extract canonical symbol/function/line anchor from noisy location strings like 'foo.bar (line 42)'."""
    clean = raw_loc.strip().lower()
    if not clean:
        return ""
    # Strip trailing parentheticals or branch notes
    base = re.split(r"[\s(,:]+", clean)[0]
    # Keep final dotted symbol name (e.g. Class.method -> method, module.func -> func)
    if "." in base:
        base = base.rsplit(".", 1)[-1]
    return re.sub(r"[^a-z0-9_]", "", base)


def _extract_finding_features(entry: Any) -> dict[str, Any]:
    if isinstance(entry, str):
        summary = entry.strip()[:180]
        return {"loc": "", "cat": "", "tokens": _tokenize(summary), "summary": summary}

    if isinstance(entry, dict):
        loc_raw = str(entry.get("line") or entry.get("location") or entry.get("symbol") or entry.get("file") or "").strip()
        title = str(
            entry.get("title")
            or entry.get("bug")
            or entry.get("issue")
            or entry.get("summary")
            or entry.get("description")
            or entry.get("message")
            or entry.get("quote")
            or ""
        ).strip()
        mech = str(entry.get("mechanism") or entry.get("replacement") or "").strip()
        sev = str(entry.get("severity") or entry.get("bucket") or "").strip()
        cat = str(entry.get("category") or entry.get("bucket") or entry.get("type") or "").strip().lower()
        prefix = f"[{sev}] " if sev else ""
        loc_part = f"({loc_raw}) " if loc_raw else ""
        summary = f"{prefix}{loc_part}{title}".strip()[:180]
        return {
            "loc": _normalize_location(loc_raw),
            "cat": cat,
            "tokens": _tokenize(f"{title} {mech[:100]}"),
            "summary": summary,
        }

    s = str(entry)[:140]
    return {"loc": "", "cat": "", "tokens": _tokenize(s), "summary": s}


def _jaccard(a: set[str], b: set[str]) -> float:
    if not a or not b:
        return 0.0
    union = len(a | b)
    return (len(a & b) / union) if union else 0.0


def _findings_match(f1: dict[str, Any], f2: dict[str, Any]) -> bool:
    """Return True if two findings describe the same underlying defect across differently worded models."""
    sim = _jaccard(f1["tokens"], f2["tokens"])
    same_loc = bool(f1["loc"] and f2["loc"] and f1["loc"] == f2["loc"])
    same_cat = bool(f1["cat"] and f2["cat"] and f1["cat"] == f2["cat"])
    if same_loc and (sim >= 0.14 or same_cat):
        return True
    return sim >= 0.34


def _shannon_entropy(counts: Counter[str]) -> float:
    total = sum(counts.values())
    if total <= 0:
        return 0.0
    ent = 0.0
    for c in counts.values():
        p = c / total
        if p > 0:
            ent -= p * math.log2(p)
    return ent


def analyze_disagreement(records: list[dict[str, Any]]) -> dict[str, Any]:
    """Analyze multi-model agreement, score variance, and single-family outlier catches."""
    if not records:
        return {
            "items_compared": 0,
            "distinct_models": 0,
            "distinct_families": 0,
            "categorical": {},
            "numeric": {},
            "consensus_findings": [],
            "outlier_findings": [],
        }

    by_item: dict[str, list[dict[str, Any]]] = defaultdict(list)
    models_seen: set[str] = set()
    families_seen: set[str] = set()
    for rec in records:
        models_seen.add(str(rec.get("model") or "unknown"))
        families_seen.add(str(rec.get("model_family") or "unknown"))
        by_item[str(rec.get("item_id") or "default")].append(rec)

    shared_items = {k: v for k, v in by_item.items() if len(v) >= 2}
    if not shared_items:
        return {
            "items_compared": 0,
            "distinct_models": len(models_seen),
            "distinct_families": len(families_seen),
            "categorical": {},
            "numeric": {},
            "consensus_findings": [],
            "outlier_findings": [],
        }

    # 1. Categorical disagreement
    categorical_out: dict[str, Any] = {}
    for field in _CAT_FIELDS:
        agreements: list[float] = []
        entropies: list[float] = []
        splits: list[dict[str, Any]] = []
        for item_id, item_recs in shared_items.items():
            votes: dict[str, str] = {}
            for r in item_recs:
                parsed = r.get("parsed")
                if isinstance(parsed, dict) and field in parsed and parsed[field] is not None:
                    val = str(parsed[field]).strip().lower()
                    if val:
                        fam_lbl = str(r.get("model_family") or "unknown")
                        ag_lbl = str(r.get("agent_id") or f"a{len(votes)}")
                        votes[f"{fam_lbl}:{ag_lbl}"] = val
            if len(votes) < 2:
                continue
            counts = Counter(votes.values())
            plurality = counts.most_common(1)[0][1] / len(votes)
            agreements.append(plurality)
            entropies.append(_shannon_entropy(counts))
            if len(counts) > 1:
                splits.append(
                    {
                        "item_id": item_id,
                        "distribution": dict(counts),
                        "votes": votes,
                        "agreement": round(plurality, 3),
                    }
                )
        if agreements:
            categorical_out[field] = {
                "items": len(agreements),
                "avg_agreement": round(sum(agreements) / len(agreements), 4),
                "avg_entropy": round(sum(entropies) / len(entropies), 4),
                "split_items": len(splits),
                "splits": splits[:15],
            }

    # 2. Numeric disagreement & per-model bias
    numeric_out: dict[str, Any] = {}
    for field in _NUM_FIELDS:
        stdevs: list[float] = []
        high_var: list[dict[str, Any]] = []
        per_model_vals: dict[str, list[float]] = defaultdict(list)
        for item_id, item_recs in shared_items.items():
            vals: list[tuple[str, float]] = []
            for r in item_recs:
                parsed = r.get("parsed")
                if isinstance(parsed, dict) and field in parsed:
                    raw_v = parsed[field]
                    if isinstance(raw_v, (int, float)) and not isinstance(raw_v, bool):
                        fv = float(raw_v)
                        mod_lbl = str(r.get("model") or "unknown")
                        vals.append((mod_lbl, fv))
                        per_model_vals[mod_lbl].append(fv)
            if len(vals) < 2:
                continue
            nums = [v for _, v in vals]
            sd = statistics.pstdev(nums)
            stdevs.append(sd)
            span = max(nums) - min(nums)
            threshold = 1.0 if max(abs(x) for x in nums) > 1.5 else 0.15
            if sd >= threshold:
                high_var.append(
                    {
                        "item_id": item_id,
                        "mean": round(sum(nums) / len(nums), 3),
                        "stdev": round(sd, 3),
                        "range": round(span, 3),
                        "by_model": {m: round(v, 3) for m, v in vals},
                    }
                )
        if stdevs:
            numeric_out[field] = {
                "items": len(stdevs),
                "avg_stdev": round(sum(stdevs) / len(stdevs), 4),
                "high_variance_items": len(high_var),
                "per_model_mean": {m: round(sum(vs) / len(vs), 3) for m, vs in sorted(per_model_vals.items())},
                "divergent_items": sorted(high_var, key=lambda x: x["stdev"], reverse=True)[:15],
            }

    # 3. Findings / bug-hunting consensus vs single-family outlier catches (fuzzy symbol-anchor + Jaccard clustering)
    consensus_findings: list[dict[str, Any]] = []
    outlier_findings: list[dict[str, Any]] = []
    for item_id, item_recs in shared_items.items():
        clusters: list[dict[str, Any]] = []
        item_families = {str(r.get("model_family") or "unknown") for r in item_recs}
        for r in item_recs:
            parsed = r.get("parsed")
            if not isinstance(parsed, dict):
                continue
            fam = str(r.get("model_family") or "unknown")
            mod = str(r.get("model") or "unknown")
            for lf in _LIST_FIELDS:
                entries = parsed.get(lf)
                if not isinstance(entries, list):
                    continue
                for entry in entries:
                    feat = _extract_finding_features(entry)
                    if not feat["summary"]:
                        continue
                    matched_cluster = None
                    for cl in clusters:
                        if _findings_match(cl["rep"], feat):
                            matched_cluster = cl
                            break
                    if matched_cluster is None:
                        clusters.append(
                            {
                                "item_id": item_id,
                                "rep": feat,
                                "summary": feat["summary"],
                                "families": {fam},
                                "models": {mod},
                                "variants": [f"{fam}: {feat['summary']}"],
                                "count": 1,
                            }
                        )
                    else:
                        matched_cluster["families"].add(fam)
                        matched_cluster["models"].add(mod)
                        matched_cluster["count"] += 1
                        matched_cluster["rep"]["tokens"] = matched_cluster["rep"]["tokens"] | feat["tokens"]
                        if len(matched_cluster["variants"]) < 4:
                            matched_cluster["variants"].append(f"{fam}: {feat['summary']}")

        for cl in clusters:
            fams = sorted(cl["families"])
            mods = sorted(cl["models"])
            entry_out = {
                "item_id": cl["item_id"],
                "location": cl["rep"]["loc"],
                "summary": cl["summary"],
                "families": fams,
                "models": mods,
                "count": cl["count"],
            }
            if len(fams) >= 2:
                entry_out["variants"] = cl["variants"]
                consensus_findings.append(entry_out)
            elif len(item_families) >= 2:
                entry_out["model_family"] = fams[0]
                outlier_findings.append(entry_out)

    consensus_findings.sort(key=lambda x: (-len(x["families"]), -x["count"], x["item_id"]))
    outlier_findings.sort(key=lambda x: (x["item_id"], x["model_family"]))

    return {
        "items_compared": len(shared_items),
        "distinct_models": len(models_seen),
        "distinct_families": len(families_seen),
        "categorical": categorical_out,
        "numeric": numeric_out,
        "consensus_findings": consensus_findings,
        "outlier_findings": outlier_findings,
    }


_BLACKBOARD_EXTRA_LIST_FIELDS = ("hypotheses", "insights", "observations", "proposals", "evidence")
_BLACKBOARD_SCALAR_FIELDS = ("hypothesis", "insight", "rationale", "private_note", "proposal", "summary")


def dedupe_blackboard_entries(
    existing: list[dict[str, Any]],
    new_records: list[dict[str, Any]],
    *,
    wave: int = 0,
    limit: int = 8,
    per_item: bool = True,
) -> tuple[list[dict[str, Any]], int, int]:
    """Extract and deduplicate novel findings/hypotheses against prior blackboard entries.

    Uses the same fuzzy symbol-anchor + Jaccard matcher as `analyze_disagreement` so
    reworded duplicates across waves are rejected instead of polluting the blackboard.
    Returns `(novel_entries_to_persist, novel_count, duplicate_count)`.
    """
    cap = max(1, int(limit))
    existing_feats: list[tuple[str, dict[str, Any]]] = []
    counts_by_scope: Counter[str] = Counter()
    for ent in existing:
        iid = str(ent.get("item_id") or "")
        scope = iid if per_item else "__global__"
        counts_by_scope[scope] += 1
        feat = {
            "loc": _normalize_location(str(ent.get("location") or "")),
            "cat": "",
            "tokens": _tokenize(str(ent.get("summary") or "")),
            "summary": str(ent.get("summary") or ""),
        }
        existing_feats.append((scope, feat))

    novel_out: list[dict[str, Any]] = []
    novel_count = 0
    dup_count = 0

    for rec in new_records:
        parsed = rec.get("parsed")
        iid = str(rec.get("item_id") or "")
        scope = iid if per_item else "__global__"
        src_model = str(rec.get("model") or "")
        src_family = str(rec.get("model_family") or "")

        raw_entries: list[Any] = []
        if isinstance(parsed, dict):
            for lf in (*_LIST_FIELDS, *_BLACKBOARD_EXTRA_LIST_FIELDS):
                val = parsed.get(lf)
                if isinstance(val, list):
                    raw_entries.extend(val)
            if not raw_entries:
                for sf in _BLACKBOARD_SCALAR_FIELDS:
                    val = parsed.get(sf)
                    if isinstance(val, str) and val.strip():
                        raw_entries.append(val.strip())
                        break
        elif isinstance(parsed, list):
            raw_entries.extend(parsed)

        for raw_ent in raw_entries:
            feat = _extract_finding_features(raw_ent)
            if not feat["summary"]:
                continue
            is_dup = False
            for ex_scope, ex_feat in existing_feats:
                if ex_scope == scope and _findings_match(ex_feat, feat):
                    is_dup = True
                    break
            if is_dup:
                dup_count += 1
                continue
            novel_count += 1
            existing_feats.append((scope, feat))
            if counts_by_scope[scope] < cap:
                counts_by_scope[scope] += 1
                novel_out.append(
                    {
                        "wave": wave,
                        "item_id": iid,
                        "location": feat["loc"],
                        "summary": feat["summary"],
                        "source_model": src_model,
                        "source_family": src_family,
                    }
                )

    return novel_out, novel_count, dup_count


def format_blackboard_block(entries: list[dict[str, Any]], *, limit: int = 8) -> str:
    """Render a compact read-only suffix block for prior-wave findings (append strictly to variable user_prompt)."""
    if not entries:
        return ""
    capped = entries[: max(1, int(limit))]
    lines = ["=== SHARED BLACKBOARD — ALREADY FOUND (DO NOT REPEAT; FIND NEW ISSUES ONLY) ==="]
    for idx, ent in enumerate(capped, start=1):
        iid = str(ent.get("item_id") or "").strip()
        prefix = f"[{iid}] " if iid else ""
        lines.append(f"{idx}. {prefix}{str(ent.get('summary') or '').strip()[:180]}")
    return "\n".join(lines)
