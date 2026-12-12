"""Inter-model disagreement, fuzzy symbol/Jaccard consensus clustering, and single-family outlier analysis."""

from __future__ import annotations

import math
import re
import statistics
from collections import Counter, defaultdict
from collections.abc import Sequence
from dataclasses import dataclass, field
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
    for cat_field in _CAT_FIELDS:
        agreements: list[float] = []
        entropies: list[float] = []
        splits: list[dict[str, Any]] = []
        for item_id, item_recs in shared_items.items():
            votes: dict[str, str] = {}
            for r in item_recs:
                parsed = r.get("parsed")
                if isinstance(parsed, dict) and cat_field in parsed and parsed[cat_field] is not None:
                    val = str(parsed[cat_field]).strip().lower()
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
            categorical_out[cat_field] = {
                "items": len(agreements),
                "avg_agreement": round(sum(agreements) / len(agreements), 4),
                "avg_entropy": round(sum(entropies) / len(entropies), 4),
                "split_items": len(splits),
                "splits": splits[:15],
            }

    # 2. Numeric disagreement & per-model bias
    numeric_out: dict[str, Any] = {}
    for num_field in _NUM_FIELDS:
        stdevs: list[float] = []
        high_var: list[dict[str, Any]] = []
        per_model_vals: dict[str, list[float]] = defaultdict(list)
        for item_id, item_recs in shared_items.items():
            vals: list[tuple[str, float]] = []
            for r in item_recs:
                parsed = r.get("parsed")
                if isinstance(parsed, dict) and num_field in parsed:
                    raw_v = parsed[num_field]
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
            numeric_out[num_field] = {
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

EXPLICITNESS_RANK: dict[str, int] = {
    "verified": 4,
    "traced": 3,
    "inferred": 2,
    "heuristic": 1,
}
_MENTION_RE = re.compile(r"(?<![A-Za-z0-9_])@([A-Za-z0-9_.:-]+)")
_CAMEL_BOUNDARY_RE = re.compile(r"([a-z0-9])([A-Z])")
_ROUTING_STOPWORDS = frozenset(
    {
        "the", "and", "for", "with", "when", "that", "this", "from", "into", "can", "may",
        "not", "are", "was", "will", "use", "using", "used", "without", "your", "you",
        "item", "file", "agent", "tick", "wave", "round", "none", "true", "false", "null",
    }
)


def _normalize_explicitness(raw: Any, *, default: str = "inferred") -> str:
    val = str(raw or "").strip().lower()
    return val if val in EXPLICITNESS_RANK else default


def _normalize_str_list(raw: Any) -> list[str]:
    if raw is None:
        return []
    items = [raw] if isinstance(raw, str) else (list(raw) if isinstance(raw, (list, tuple, set)) else [])
    seen: dict[str, None] = {}
    for item in items:
        s = str(item or "").strip()
        if s:
            seen[s] = None
    return list(seen.keys())


def extract_mentions(text: str, explicit_mentions: Any = None) -> list[str]:
    """Extract normalized `@id` mentions from text and explicit mention lists."""
    seen: dict[str, str] = {}
    for raw_m in _normalize_str_list(explicit_mentions):
        clean = raw_m.lstrip("@").strip()
        if clean:
            seen.setdefault(clean.lower(), f"@{clean}")
    for m in _MENTION_RE.findall(text or ""):
        clean = m.strip().rstrip(".,;:!?)")
        if clean:
            seen.setdefault(clean.lower(), f"@{clean}")
    return list(seen.values())


@dataclass
class BlackboardEntry:
    """Structured scoped, source-linked blackboard item supporting explicitness & @mentions."""

    text: str
    scope: str = "global"
    explicitness: str = "inferred"
    sources: list[str] = field(default_factory=list)
    mentions: list[str] = field(default_factory=list)
    wave: int = 0
    item_id: str = ""
    location: str = ""
    source_model: str = ""
    source_family: str = ""
    created_at: float = 0.0

    def __post_init__(self) -> None:
        self.text = str(self.text or "").strip()
        self.scope = str(self.scope or "global").strip() or "global"
        self.explicitness = _normalize_explicitness(self.explicitness)
        self.sources = _normalize_str_list(self.sources)
        self.mentions = extract_mentions(self.text, self.mentions)
        self.item_id = str(self.item_id or "").strip()
        self.location = str(self.location or "").strip()
        self.source_model = str(self.source_model or "").strip()
        self.source_family = str(self.source_family or "").strip()

    @property
    def summary(self) -> str:
        return self.text[:240]

    def to_dict(self) -> dict[str, Any]:
        return {
            "wave": int(self.wave),
            "item_id": self.item_id,
            "location": self.location,
            "summary": self.text[:240],
            "text": self.text,
            "scope": self.scope,
            "explicitness": self.explicitness,
            "sources": list(self.sources),
            "mentions": list(self.mentions),
            "source_model": self.source_model,
            "source_family": self.source_family,
            "created_at": float(self.created_at),
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any], *, default_scope: str = "global") -> BlackboardEntry:
        text = str(data.get("text") or data.get("summary") or "").strip()
        raw_scope = str(data.get("scope") or "").strip()
        iid = str(data.get("item_id") or "").strip()
        scope = raw_scope or default_scope
        sources = _normalize_str_list(data.get("sources"))
        if not sources:
            src_cand = str(data.get("source_agent") or data.get("agent_id") or "").strip()
            if src_cand:
                sources.append(src_cand)
            elif iid:
                sources.append(iid)
        return cls(
            text=text,
            scope=scope,
            explicitness=_normalize_explicitness(data.get("explicitness")),
            sources=sources,
            mentions=extract_mentions(text, data.get("mentions")),
            wave=int(data.get("wave", 0) or 0),
            item_id=iid,
            location=str(data.get("location") or "").strip(),
            source_model=str(data.get("source_model") or "").strip(),
            source_family=str(data.get("source_family") or "").strip(),
            created_at=float(data.get("created_at", 0.0) or 0.0),
        )


def normalize_blackboard_entry(
    entry: BlackboardEntry | dict[str, Any] | str,
    *,
    default_scope: str = "global",
    per_item_scope: bool = False,
) -> dict[str, Any]:
    """Normalize a BlackboardEntry, dict, or string into a canonical blackboard dict."""
    if isinstance(entry, BlackboardEntry):
        return entry.to_dict()
    if isinstance(entry, str):
        return BlackboardEntry(text=entry.strip(), scope=default_scope).to_dict()
    iid = str(entry.get("item_id") or "").strip()
    eff_default = f"item:{iid}" if (per_item_scope and iid) else default_scope
    return BlackboardEntry.from_dict(entry, default_scope=eff_default).to_dict()


def _extract_raw_blackboard_items(
    new_records: list[dict[str, Any]],
    *,
    wave: int = 0,
    per_item: bool = True,
) -> list[dict[str, Any]]:
    """Extract raw structured blackboard entry dicts from wave/tick parsed outputs."""
    out: list[dict[str, Any]] = []
    for rec in new_records:
        parsed = rec.get("parsed")
        iid = str(rec.get("item_id") or "").strip()
        ag_id = str(rec.get("agent_id") or "").strip()
        src_model = str(rec.get("model") or "").strip()
        src_family = str(rec.get("model_family") or "").strip()
        rec_scope = str(rec.get("scope") or "").strip()
        rec_explicitness = rec.get("explicitness")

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

        parsed_scope = str(parsed.get("scope") or "").strip() if isinstance(parsed, dict) else ""
        parsed_explicitness = parsed.get("explicitness") if isinstance(parsed, dict) else None
        parsed_mentions = parsed.get("mentions") if isinstance(parsed, dict) else None
        parsed_sources = parsed.get("sources") if isinstance(parsed, dict) else None

        for raw_ent in raw_entries:
            if isinstance(raw_ent, BlackboardEntry):
                d = raw_ent.to_dict()
                d["wave"] = wave
                if not d["item_id"]:
                    d["item_id"] = iid
                out.append(d)
                continue
            feat = _extract_finding_features(raw_ent)
            if not feat["summary"]:
                continue
            ent_dict = raw_ent if isinstance(raw_ent, dict) else {}
            raw_text = str(
                ent_dict.get("text")
                or ent_dict.get("summary")
                or feat["summary"]
            ).strip()
            default_scope = f"item:{iid}" if (per_item and iid) else "global"
            scope = str(ent_dict.get("scope") or parsed_scope or rec_scope or default_scope).strip() or "global"
            explicitness = _normalize_explicitness(
                ent_dict.get("explicitness") or parsed_explicitness or rec_explicitness
            )
            sources = _normalize_str_list(ent_dict.get("sources") or parsed_sources or rec.get("sources"))
            for fallback_src in (ag_id, iid):
                if fallback_src and fallback_src not in sources:
                    sources.append(fallback_src)
            if not sources and src_model:
                sources.append(src_model)
            mentions = extract_mentions(raw_text, ent_dict.get("mentions") or parsed_mentions)
            out.append(
                BlackboardEntry(
                    text=raw_text,
                    scope=scope,
                    explicitness=explicitness,
                    sources=sources,
                    mentions=mentions,
                    wave=wave,
                    item_id=iid,
                    location=feat["loc"],
                    source_model=src_model,
                    source_family=src_family,
                ).to_dict()
            )
    return out


def consolidate_blackboard_entries(
    entries: Sequence[BlackboardEntry | dict[str, Any]],
    *,
    per_item_scope: bool = False,
) -> list[dict[str, Any]]:
    """Deterministically consolidate overlapping blackboard entries WITHIN each scope.

    Merges duplicate/overlapping entries sharing the same `scope` (retaining the highest
    `explicitness` rank `verified > traced > inferred > heuristic`, the union of `sources`,
    and the union of `@mentions`), while keeping entries with different scopes strictly isolated.
    """
    if not entries:
        return []

    clusters: list[dict[str, Any]] = []
    for raw in entries:
        ent = normalize_blackboard_entry(raw, per_item_scope=per_item_scope)
        if not ent["text"]:
            continue
        feat = {
            "loc": _normalize_location(str(ent.get("location") or "")),
            "cat": "",
            "tokens": _tokenize(str(ent.get("text") or ent.get("summary") or "")),
            "summary": str(ent.get("summary") or ent.get("text") or ""),
        }
        ent_norm_txt = re.sub(r"\s+", " ", ent["text"].lower()).strip()

        matched: dict[str, Any] | None = None
        for cl in clusters:
            if cl["entry"]["scope"] != ent["scope"]:
                continue
            if cl["norm_text"] == ent_norm_txt or _findings_match(cl["feat"], feat):
                matched = cl
                break

        if matched is None:
            clusters.append({"entry": ent, "feat": feat, "norm_text": ent_norm_txt})
            continue

        cur = matched["entry"]
        r_cur = EXPLICITNESS_RANK.get(cur["explicitness"], 0)
        r_new = EXPLICITNESS_RANK.get(ent["explicitness"], 0)
        merged_sources = _normalize_str_list([*cur.get("sources", []), *ent.get("sources", [])])
        merged_mentions = extract_mentions("", [*cur.get("mentions", []), *ent.get("mentions", [])])
        if r_new > r_cur:
            winner = dict(ent)
            winner["location"] = ent["location"] or cur["location"]
            winner["item_id"] = ent["item_id"] or cur["item_id"]
            winner["wave"] = min(int(cur.get("wave", 0)), int(ent.get("wave", 0)))
            matched["entry"] = winner
            matched["norm_text"] = ent_norm_txt
        else:
            if not cur["location"] and ent["location"]:
                cur["location"] = ent["location"]
            if not cur["item_id"] and ent["item_id"]:
                cur["item_id"] = ent["item_id"]
            cur["wave"] = min(int(cur.get("wave", 0)), int(ent.get("wave", 0)))
        matched["entry"]["sources"] = merged_sources
        matched["entry"]["mentions"] = merged_mentions
        matched["feat"]["tokens"] = matched["feat"]["tokens"] | feat["tokens"]

    return [c["entry"] for c in clusters]


def cap_blackboard_entries(
    entries: Sequence[dict[str, Any]],
    *,
    limit: int = 8,
    per_scope: bool = True,
) -> list[dict[str, Any]]:
    """Cap blackboard entries to `limit` per scope (or globally), prioritizing higher explicitness."""
    cap = max(1, int(limit))
    if not entries:
        return []
    ordered = sorted(
        entries,
        key=lambda e: (-EXPLICITNESS_RANK.get(str(e.get("explicitness", "inferred")), 0), int(e.get("wave", 0))),
    )
    counts: Counter[str] = Counter()
    kept: list[dict[str, Any]] = []
    for ent in ordered:
        sc = str(ent.get("scope") or "global") if per_scope else "__all__"
        if counts[sc] < cap:
            counts[sc] += 1
            kept.append(dict(ent))
    return kept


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
    Respects explicit `scope` isolation across entries.
    Returns `(novel_entries_to_persist, novel_count, duplicate_count)`.
    """
    cap = max(1, int(limit))
    existing_feats: list[tuple[str, dict[str, Any]]] = []
    counts_by_scope: Counter[str] = Counter()
    for ent in existing:
        norm_ent = normalize_blackboard_entry(ent, per_item_scope=per_item)
        scope = norm_ent["scope"]
        counts_by_scope[scope] += 1
        feat = {
            "loc": _normalize_location(str(norm_ent.get("location") or "")),
            "cat": "",
            "tokens": _tokenize(str(norm_ent.get("text") or norm_ent.get("summary") or "")),
            "summary": str(norm_ent.get("summary") or ""),
        }
        existing_feats.append((scope, feat))

    extracted = _extract_raw_blackboard_items(new_records, wave=wave, per_item=per_item)
    novel_out: list[dict[str, Any]] = []
    novel_count = 0
    dup_count = 0

    for ent in extracted:
        scope = ent["scope"]
        feat = {
            "loc": _normalize_location(str(ent.get("location") or "")),
            "cat": "",
            "tokens": _tokenize(str(ent.get("text") or ent.get("summary") or "")),
            "summary": str(ent.get("summary") or ""),
        }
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
            novel_out.append(ent)

    return novel_out, novel_count, dup_count


def _extract_routing_tokens(text: str) -> set[str]:
    if not text:
        return set()
    expanded = _CAMEL_BOUNDARY_RE.sub(r"\1 \2", text)
    raw_tokens = re.split(r"[^a-z0-9_]+", expanded.lower())
    out: set[str] = set()
    for tok in raw_tokens:
        if len(tok) >= 2 and tok not in _ROUTING_STOPWORDS:
            out.add(tok)
        if "_" in tok:
            for sub in tok.split("_"):
                if len(sub) >= 2 and sub not in _ROUTING_STOPWORDS:
                    out.add(sub)
    return out


def _recipient_matches_mention(recipient: dict[str, Any], mentions: Sequence[str]) -> bool:
    if not mentions:
        return False
    aliases: set[str] = set()
    for key in ("recipient_id", "agent_id", "item_id", "persona_id", "island_id", "scope"):
        val = str(recipient.get(key) or "").strip().lower()
        if val:
            aliases.add(val.lstrip("@"))
            if ":" in val:
                aliases.add(val.split(":", 1)[1].lstrip("@"))
    for extra in recipient.get("mention_aliases") or []:
        val = str(extra or "").strip().lower().lstrip("@")
        if val:
            aliases.add(val)
    for m in mentions:
        clean = str(m or "").strip().lower().lstrip("@")
        if clean and clean in aliases:
            return True
    return False


def score_for_you_heuristic(
    recipient: dict[str, Any],
    entry: BlackboardEntry | dict[str, Any],
) -> tuple[float, bool]:
    """Deterministically score relevance of a blackboard entry to a recipient agent in [0.0, 1.0].

    Returns `(score, is_direct_mention)`. Direct `@agent_id` mentions always return `(1.0, True)`.
    """
    ent = normalize_blackboard_entry(entry)
    if _recipient_matches_mention(recipient, ent.get("mentions") or []):
        return 1.0, True

    r_scope = str(recipient.get("scope") or "").strip().lower()
    e_scope = str(ent.get("scope") or "global").strip().lower()
    r_item = str(recipient.get("item_id") or "").strip().lower()
    e_item = str(ent.get("item_id") or "").strip().lower()

    score = 0.0
    if e_scope != "global" and r_scope and e_scope == r_scope:
        score += 0.45
    elif e_item and r_item and e_item == r_item:
        score += 0.42
    elif e_scope == "global":
        score += 0.08

    r_text = " ".join(
        str(recipient.get(k) or "")
        for k in ("context", "item_id", "scope", "role", "persona_id", "island_id", "agent_id")
    )
    e_text = " ".join(
        str(ent.get(k) or "")
        for k in ("text", "summary", "location", "item_id", "scope")
    )
    r_toks = _extract_routing_tokens(r_text)
    e_toks = _extract_routing_tokens(e_text)
    if r_toks and e_toks:
        inter = len(r_toks & e_toks)
        overlap_coeff = inter / max(1, min(len(r_toks), len(e_toks)))
        jacc = inter / max(1, len(r_toks | e_toks))
        score += 0.55 * (0.75 * overlap_coeff + 0.25 * jacc)

    exp_bonus = {
        "verified": 0.06,
        "traced": 0.04,
        "inferred": 0.02,
        "heuristic": 0.0,
    }.get(ent.get("explicitness", "inferred"), 0.0)
    score += exp_bonus
    return round(min(1.0, max(0.0, score)), 4), False


def route_for_you_inboxes(
    recipients: Sequence[dict[str, Any]],
    entries: Sequence[BlackboardEntry | dict[str, Any]],
    *,
    limit: int = 8,
    score_overrides: dict[tuple[str, int], float] | None = None,
    relevance_threshold: float = 0.20,
) -> tuple[dict[str, list[dict[str, Any]]], dict[str, Any]]:
    """Route top-K personally relevant blackboard entries (+ all urgent @mentions) to each recipient inbox."""
    norm_entries = [normalize_blackboard_entry(e) for e in entries]
    cap = max(0, int(limit))
    inboxes: dict[str, list[dict[str, Any]]] = {}
    overrides = score_overrides or {}

    candidates_total = len(recipients) * len(norm_entries)
    delivered_total = 0
    mentions_routed = 0

    for idx_r, rec in enumerate(recipients):
        rid = str(rec.get("recipient_id") or rec.get("agent_id") or f"rec_{idx_r}")
        mention_items: list[dict[str, Any]] = []
        scored_items: list[tuple[float, int, int, dict[str, Any]]] = []

        for idx_e, ent in enumerate(norm_entries):
            h_score, is_mention = score_for_you_heuristic(rec, ent)
            if is_mention:
                item_copy = dict(ent)
                item_copy["_for_you_score"] = 1.0
                item_copy["_mention_match"] = True
                mention_items.append(item_copy)
                mentions_routed += 1
                continue
            score = float(overrides.get((rid, idx_e), h_score))
            if score >= relevance_threshold:
                exp_rank = EXPLICITNESS_RANK.get(str(ent.get("explicitness", "inferred")), 0)
                scored_items.append((score, exp_rank, -idx_e, ent))

        scored_items.sort(key=lambda t: (t[0], t[1], t[2]), reverse=True)
        top_relevant = []
        for score, _, _, ent in scored_items[:cap]:
            item_copy = dict(ent)
            item_copy["_for_you_score"] = round(score, 4)
            item_copy["_mention_match"] = False
            top_relevant.append(item_copy)

        combined = [*mention_items, *top_relevant]
        inboxes[rid] = combined
        delivered_total += len(combined)

    drop_rate = round(max(0, candidates_total - delivered_total) / candidates_total, 4) if candidates_total > 0 else 0.0
    avg_inbox = round(delivered_total / len(recipients), 4) if recipients else 0.0
    telemetry = {
        "candidates_total": candidates_total,
        "delivered_total": delivered_total,
        "mentions_routed": mentions_routed,
        "for_you_drop_rate": drop_rate,
        "avg_inbox_items": avg_inbox,
    }
    return inboxes, telemetry


def format_blackboard_block(
    entries: list[dict[str, Any]],
    *,
    limit: int = 8,
    header: str = "=== SHARED BLACKBOARD — ALREADY FOUND (DO NOT REPEAT; FIND NEW ISSUES ONLY) ===",
) -> str:
    """Render a compact read-only suffix block for prior-wave findings (append strictly to variable user_prompt)."""
    if not entries:
        return ""
    # Always preserve all direct @mention items even beyond `limit`, plus up to `limit` regular items
    mention_items = [e for e in entries if e.get("_mention_match")]
    regular_items = [e for e in entries if not e.get("_mention_match")][: max(1, int(limit))]
    selected = [*mention_items, *regular_items]
    lines = [header]
    for idx, ent in enumerate(selected, start=1):
        iid = str(ent.get("item_id") or "").strip()
        scope = str(ent.get("scope") or "").strip()
        exp = str(ent.get("explicitness") or "").strip()
        mentions = ent.get("mentions") or []
        sources = ent.get("sources") or []
        tags: list[str] = []
        if ent.get("_mention_match"):
            tags.append("URGENT MENTION")
        if scope and scope != "global" and scope != f"item:{iid}":
            tags.append(scope)
        elif iid:
            tags.append(iid)
        if exp and exp != "inferred":
            tags.append(exp)
        if mentions and not ent.get("_mention_match"):
            tags.append(" ".join(str(m) for m in mentions[:2]))
        prefix = f"[{' | '.join(tags)}] " if tags else ""
        body = str(ent.get("text") or ent.get("summary") or "").strip()[:180]
        src_suffix = f" (src:{','.join(str(s) for s in sources[:3])})" if sources and (exp and exp != "inferred" or ent.get("_mention_match")) else ""
        lines.append(f"{idx}. {prefix}{body}{src_suffix}")
    return "\n".join(lines)
