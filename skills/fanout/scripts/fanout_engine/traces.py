"""SQLite WAL durable trace store, crash-safe resume, and trace-audit analytics."""

from __future__ import annotations

import json
import math
import sqlite3
import time
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any

from .analysis import analyze_disagreement

SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS runs (
    run_id TEXT PRIMARY KEY,
    mode TEXT NOT NULL,
    created_at REAL NOT NULL,
    config_json TEXT NOT NULL,
    summary_json TEXT
);

CREATE TABLE IF NOT EXISTS traces (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id TEXT NOT NULL,
    item_key TEXT NOT NULL,
    phase TEXT NOT NULL,
    round_or_tick INTEGER NOT NULL DEFAULT 0,
    agent_id TEXT NOT NULL,
    item_id TEXT NOT NULL DEFAULT '',
    provider TEXT NOT NULL,
    model TEXT NOT NULL,
    model_family TEXT NOT NULL,
    routed_provider TEXT NOT NULL DEFAULT '',
    temperature REAL NOT NULL DEFAULT 0.2,
    prompt_tokens INTEGER NOT NULL DEFAULT 0,
    cached_tokens INTEGER NOT NULL DEFAULT 0,
    completion_tokens INTEGER NOT NULL DEFAULT 0,
    latency_ms REAL NOT NULL DEFAULT 0.0,
    cost_usd REAL NOT NULL DEFAULT 0.0,
    status TEXT NOT NULL,
    http_status INTEGER NOT NULL DEFAULT 0,
    finish_reason TEXT NOT NULL DEFAULT '',
    retries INTEGER NOT NULL DEFAULT 0,
    parse_ok INTEGER NOT NULL DEFAULT 1,
    raw_output TEXT NOT NULL DEFAULT '',
    parsed_json TEXT,
    error TEXT NOT NULL DEFAULT '',
    created_at REAL NOT NULL,
    UNIQUE(run_id, item_key)
);

CREATE INDEX IF NOT EXISTS idx_traces_run_phase ON traces(run_id, phase);
CREATE INDEX IF NOT EXISTS idx_traces_model ON traces(model);

CREATE TABLE IF NOT EXISTS blackboard (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id TEXT NOT NULL,
    wave INTEGER NOT NULL DEFAULT 0,
    item_id TEXT NOT NULL DEFAULT '',
    location TEXT NOT NULL DEFAULT '',
    summary TEXT NOT NULL,
    text TEXT NOT NULL DEFAULT '',
    scope TEXT NOT NULL DEFAULT 'global',
    explicitness TEXT NOT NULL DEFAULT 'inferred',
    sources_json TEXT NOT NULL DEFAULT '[]',
    mentions_json TEXT NOT NULL DEFAULT '[]',
    source_model TEXT NOT NULL DEFAULT '',
    source_family TEXT NOT NULL DEFAULT '',
    created_at REAL NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_blackboard_run ON blackboard(run_id, wave);
"""


class TraceStore:
    """Crash-safe SQLite WAL store for per-call telemetry and deterministic resume."""

    def __init__(self, db_path: str | Path) -> None:
        self.path = Path(db_path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(str(self.path), timeout=10.0)
        self._conn.row_factory = sqlite3.Row
        self._conn.execute("PRAGMA journal_mode=WAL;")
        self._conn.execute("PRAGMA synchronous=NORMAL;")
        self._conn.execute("PRAGMA busy_timeout=5000;")
        self._conn.executescript(SCHEMA_SQL)
        # Backward-compatible migration for v1 DBs lacking finish_reason
        cols = {str(r["name"]) for r in self._conn.execute("PRAGMA table_info(traces)").fetchall()}
        if "finish_reason" not in cols:
            self._conn.execute("ALTER TABLE traces ADD COLUMN finish_reason TEXT NOT NULL DEFAULT ''")
        # Backward-compatible migration for structured blackboard columns
        bb_cols = {str(r["name"]) for r in self._conn.execute("PRAGMA table_info(blackboard)").fetchall()}
        for col_name, col_def in (
            ("text", "TEXT NOT NULL DEFAULT ''"),
            ("scope", "TEXT NOT NULL DEFAULT 'global'"),
            ("explicitness", "TEXT NOT NULL DEFAULT 'inferred'"),
            ("sources_json", "TEXT NOT NULL DEFAULT '[]'"),
            ("mentions_json", "TEXT NOT NULL DEFAULT '[]'"),
        ):
            if col_name not in bb_cols:
                self._conn.execute(f"ALTER TABLE blackboard ADD COLUMN {col_name} {col_def}")
        self._conn.commit()

    def close(self) -> None:
        self._conn.close()

    def __enter__(self) -> TraceStore:
        return self

    def __exit__(self, *_: Any) -> None:
        self.close()

    def register_run(self, run_id: str, mode: str, config: dict[str, Any]) -> None:
        self._conn.execute(
            "INSERT OR IGNORE INTO runs (run_id, mode, created_at, config_json) VALUES (?, ?, ?, ?)",
            (run_id, mode, time.time(), json.dumps(config, default=str)),
        )
        self._conn.commit()

    def update_run_summary(self, run_id: str, summary: dict[str, Any]) -> None:
        self._conn.execute(
            "UPDATE runs SET summary_json = ? WHERE run_id = ?",
            (json.dumps(summary, default=str), run_id),
        )
        self._conn.commit()

    def get_completed(self, run_id: str, *, require_parse_ok: bool = False) -> dict[str, dict[str, Any]]:
        """Load completed trace rows keyed by item_key for instant --resume skipping."""
        cond = "status = 'ok' AND parse_ok = 1" if require_parse_ok else "status = 'ok'"
        rows = self._conn.execute(
            f"SELECT * FROM traces WHERE run_id = ? AND {cond}",
            (run_id,),
        ).fetchall()
        return {str(r["item_key"]): dict(r) for r in rows}

    def get_latest_run_id(self, mode: str | None = None) -> str | None:
        if mode is not None:
            row = self._conn.execute(
                "SELECT run_id FROM runs WHERE mode = ? ORDER BY created_at DESC LIMIT 1",
                (mode,),
            ).fetchone()
        else:
            row = self._conn.execute(
                "SELECT run_id FROM runs ORDER BY created_at DESC LIMIT 1",
            ).fetchone()
        return str(row["run_id"]) if row else None

    def record_trace(self, row: dict[str, Any]) -> None:
        self._conn.execute(
            """
            INSERT INTO traces (
                run_id, item_key, phase, round_or_tick, agent_id, item_id,
                provider, model, model_family, routed_provider, temperature,
                prompt_tokens, cached_tokens, completion_tokens, latency_ms,
                cost_usd, status, http_status, finish_reason, retries, parse_ok,
                raw_output, parsed_json, error, created_at
            ) VALUES (
                :run_id, :item_key, :phase, :round_or_tick, :agent_id, :item_id,
                :provider, :model, :model_family, :routed_provider, :temperature,
                :prompt_tokens, :cached_tokens, :completion_tokens, :latency_ms,
                :cost_usd, :status, :http_status, :finish_reason, :retries, :parse_ok,
                :raw_output, :parsed_json, :error, :created_at
            )
            ON CONFLICT(run_id, item_key) DO UPDATE SET
                routed_provider=excluded.routed_provider,
                prompt_tokens=excluded.prompt_tokens,
                cached_tokens=excluded.cached_tokens,
                completion_tokens=excluded.completion_tokens,
                latency_ms=excluded.latency_ms,
                cost_usd=excluded.cost_usd,
                status=excluded.status,
                http_status=excluded.http_status,
                finish_reason=excluded.finish_reason,
                retries=excluded.retries,
                parse_ok=excluded.parse_ok,
                raw_output=excluded.raw_output,
                parsed_json=excluded.parsed_json,
                error=excluded.error,
                created_at=excluded.created_at
            """,
            {
                "run_id": row["run_id"],
                "item_key": row["item_key"],
                "phase": row.get("phase", "map"),
                "round_or_tick": int(row.get("round_or_tick", 0)),
                "agent_id": row.get("agent_id", ""),
                "item_id": row.get("item_id", ""),
                "provider": row["provider"],
                "model": row["model"],
                "model_family": row["model_family"],
                "routed_provider": row.get("routed_provider", ""),
                "temperature": float(row.get("temperature", 0.2)),
                "prompt_tokens": int(row.get("prompt_tokens", 0)),
                "cached_tokens": int(row.get("cached_tokens", 0)),
                "completion_tokens": int(row.get("completion_tokens", 0)),
                "latency_ms": float(row.get("latency_ms", 0.0)),
                "cost_usd": float(row.get("cost_usd", 0.0)),
                "status": row["status"],
                "http_status": int(row.get("http_status", 0)),
                "finish_reason": str(row.get("finish_reason", "")),
                "retries": int(row.get("retries", 0)),
                "parse_ok": 1 if row.get("parse_ok", True) else 0,
                "raw_output": str(row.get("raw_output", "")),
                "parsed_json": (
                    json.dumps(row["parsed_json"], default=str)
                    if row.get("parsed_json") is not None and not isinstance(row.get("parsed_json"), str)
                    else row.get("parsed_json")
                ),
                "error": str(row.get("error", "")),
                "created_at": float(row.get("created_at", time.time())),
            },
        )
        self._conn.commit()

    def fetch_traces(self, run_id: str | None = None) -> list[dict[str, Any]]:
        if run_id is not None:
            rows = self._conn.execute(
                "SELECT * FROM traces WHERE run_id = ? ORDER BY id ASC",
                (run_id,),
            ).fetchall()
        else:
            rows = self._conn.execute("SELECT * FROM traces ORDER BY id ASC").fetchall()
        return [dict(r) for r in rows]

    def _insert_blackboard_rows(self, run_id: str, entries: list[dict[str, Any]]) -> int:
        now = time.time()
        inserted = 0
        for ent in entries:
            text_val = str(ent.get("text") or ent.get("summary") or "").strip()
            summary = str(ent.get("summary") or text_val).strip()
            if not summary:
                continue
            sources = ent.get("sources") or []
            mentions = ent.get("mentions") or []
            self._conn.execute(
                """
                INSERT INTO blackboard (
                    run_id, wave, item_id, location, summary, text, scope,
                    explicitness, sources_json, mentions_json, source_model, source_family, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    run_id,
                    int(ent.get("wave", 0)),
                    str(ent.get("item_id", "")),
                    str(ent.get("location", "")),
                    summary[:240],
                    text_val,
                    str(ent.get("scope") or "global"),
                    str(ent.get("explicitness") or "inferred"),
                    json.dumps(list(sources), default=str),
                    json.dumps(list(mentions), default=str),
                    str(ent.get("source_model", "")),
                    str(ent.get("source_family", "")),
                    float(ent.get("created_at") or now),
                ),
            )
            inserted += 1
        return inserted

    def append_blackboard(self, run_id: str, entries: list[dict[str, Any]]) -> int:
        """Persist novel deduplicated blackboard entries into SQLite WAL."""
        if not entries:
            return 0
        inserted = self._insert_blackboard_rows(run_id, entries)
        self._conn.commit()
        return inserted

    def replace_blackboard(self, run_id: str, entries: list[dict[str, Any]]) -> int:
        """Atomically replace persisted blackboard rows for a run after consolidation."""
        self._conn.execute("DELETE FROM blackboard WHERE run_id = ?", (run_id,))
        inserted = self._insert_blackboard_rows(run_id, entries) if entries else 0
        self._conn.commit()
        return inserted

    @staticmethod
    def _hydrate_blackboard_row(row: sqlite3.Row) -> dict[str, Any]:
        d = dict(row)
        d["text"] = str(d.get("text") or d.get("summary") or "")
        d["scope"] = str(d.get("scope") or "global")
        d["explicitness"] = str(d.get("explicitness") or "inferred")
        for src_col, dst_key in (("sources_json", "sources"), ("mentions_json", "mentions")):
            raw_j = d.pop(src_col, "[]")
            try:
                parsed = json.loads(raw_j) if isinstance(raw_j, str) else raw_j
                d[dst_key] = list(parsed) if isinstance(parsed, list) else []
            except (json.JSONDecodeError, TypeError):
                d[dst_key] = []
        return d

    def fetch_blackboard(
        self,
        run_id: str,
        *,
        item_id: str | None = None,
        limit: int = 8,
    ) -> list[dict[str, Any]]:
        """Read top-K blackboard entries for a run (optionally scoped to one item_id)."""
        cap = max(1, int(limit))
        if item_id is not None:
            rows = self._conn.execute(
                "SELECT * FROM blackboard WHERE run_id = ? AND item_id = ? ORDER BY id ASC LIMIT ?",
                (run_id, item_id, cap),
            ).fetchall()
        else:
            rows = self._conn.execute(
                "SELECT * FROM blackboard WHERE run_id = ? ORDER BY id ASC LIMIT ?",
                (run_id, cap),
            ).fetchall()
        return [self._hydrate_blackboard_row(r) for r in rows]


def _percentile(values: list[float], pct: float) -> float:
    if not values:
        return 0.0
    s = sorted(values)
    if len(s) == 1:
        return s[0]
    k = (len(s) - 1) * (pct / 100.0)
    f = math.floor(k)
    c = math.ceil(k)
    if f == c:
        return s[int(k)]
    return s[f] + (s[c] - s[f]) * (k - f)


def audit_traces(db_path: str | Path, run_id: str | None = None) -> dict[str, Any]:
    """Compute per-model cache hit %, p50/p95 latency, accurate parse/retry/truncation rates, spend, and disagreement metrics."""
    with TraceStore(db_path) as store:
        rows = store.fetch_traces(run_id=run_id)

    total = len(rows)
    if total == 0:
        return {
            "db_path": str(db_path),
            "run_id": run_id,
            "total_calls": 0,
            "overall": {},
            "by_model": {},
            "by_phase": {},
            "top_errors": [],
            "slowest_calls": [],
            "disagreement": {},
        }

    status_counts = Counter(r["status"] for r in rows)
    total_prompt = sum(int(r["prompt_tokens"]) for r in rows)
    total_cached = sum(int(r["cached_tokens"]) for r in rows)
    total_comp = sum(int(r["completion_tokens"]) for r in rows)
    total_cost = sum(float(r["cost_usd"]) for r in rows)
    total_retries = sum(int(r["retries"]) for r in rows)
    retried_calls = sum(1 for r in rows if int(r["retries"]) > 0)
    # Include both 'ok' and 'parse_error' in HTTP-completed denominator so parse failures are never hidden!
    http_completed = sum(1 for r in rows if r["status"] in ("ok", "parse_error"))
    parse_ok_calls = sum(1 for r in rows if r["status"] == "ok" and int(r["parse_ok"]) == 1)
    ok_calls = sum(1 for r in rows if r["status"] == "ok")
    truncated_calls = sum(1 for r in rows if str(r.get("finish_reason") or "").lower() == "length")
    all_lats = [float(r["latency_ms"]) for r in rows if float(r["latency_ms"]) > 0]

    by_model_rows: dict[str, list[dict[str, Any]]] = defaultdict(list)
    by_phase_rows: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for r in rows:
        key = f"{r['provider']}:{r['model']}"
        by_model_rows[key].append(r)
        by_phase_rows[str(r["phase"])].append(r)

    by_model: dict[str, dict[str, Any]] = {}
    for mkey, mrows in sorted(by_model_rows.items()):
        m_n = len(mrows)
        m_ok = sum(1 for r in mrows if r["status"] == "ok")
        m_http_done = sum(1 for r in mrows if r["status"] in ("ok", "parse_error"))
        m_parse = sum(1 for r in mrows if r["status"] == "ok" and int(r["parse_ok"]) == 1)
        m_trunc = sum(1 for r in mrows if str(r.get("finish_reason") or "").lower() == "length")
        m_retried = sum(1 for r in mrows if int(r["retries"]) > 0)
        m_pt = sum(int(r["prompt_tokens"]) for r in mrows)
        m_ct = sum(int(r["cached_tokens"]) for r in mrows)
        m_out = sum(int(r["completion_tokens"]) for r in mrows)
        m_cost = sum(float(r["cost_usd"]) for r in mrows)
        m_lats = [float(r["latency_ms"]) for r in mrows if float(r["latency_ms"]) > 0]
        routed = Counter(str(r["routed_provider"]) for r in mrows if r["routed_provider"])
        parse_ok_rate = round(m_parse / m_http_done, 4) if m_http_done > 0 else 0.0
        by_model[mkey] = {
            "family": mrows[0]["model_family"],
            "calls": m_n,
            "ok_rate": round(m_ok / m_n, 4),
            "http_ok_rate": round(m_http_done / m_n, 4),
            "parse_ok_rate": parse_ok_rate,
            "parse_fail_rate": round(1.0 - parse_ok_rate, 4),
            "truncated_calls": m_trunc,
            "retry_rate": round(m_retried / m_n, 4),
            "prompt_tokens": m_pt,
            "cached_tokens": m_ct,
            "completion_tokens": m_out,
            "cache_hit_pct": round((100.0 * m_ct / m_pt), 2) if m_pt > 0 else 0.0,
            "p50_latency_ms": round(_percentile(m_lats, 50), 1),
            "p95_latency_ms": round(_percentile(m_lats, 95), 1),
            "max_latency_ms": round(max(m_lats), 1) if m_lats else 0.0,
            "cost_usd": round(m_cost, 6),
            "routed_providers": dict(routed),
        }

    by_phase: dict[str, dict[str, Any]] = {}
    for pkey, prows in sorted(by_phase_rows.items()):
        p_pt = sum(int(r["prompt_tokens"]) for r in prows)
        p_ct = sum(int(r["cached_tokens"]) for r in prows)
        p_cost = sum(float(r["cost_usd"]) for r in prows)
        p_lats = [float(r["latency_ms"]) for r in prows if float(r["latency_ms"]) > 0]
        by_phase[pkey] = {
            "calls": len(prows),
            "ok": sum(1 for r in prows if r["status"] == "ok"),
            "cache_hit_pct": round((100.0 * p_ct / p_pt), 2) if p_pt > 0 else 0.0,
            "p50_latency_ms": round(_percentile(p_lats, 50), 1),
            "p95_latency_ms": round(_percentile(p_lats, 95), 1),
            "cost_usd": round(p_cost, 6),
        }

    error_counts = Counter(
        f"[{r['status']}] {r['model']}: {r['error'][:140]}"
        for r in rows
        if r["status"] != "ok" or int(r["parse_ok"]) == 0
    )

    slowest = sorted(rows, key=lambda r: float(r["latency_ms"]), reverse=True)[:5]
    slowest_summary = [
        {
            "agent_id": r["agent_id"],
            "item_id": r["item_id"],
            "model": f"{r['provider']}:{r['model']}",
            "phase": r["phase"],
            "latency_ms": round(float(r["latency_ms"]), 1),
            "retries": int(r["retries"]),
            "finish_reason": str(r.get("finish_reason") or ""),
            "status": r["status"],
        }
        for r in slowest
    ]

    parsed_records: list[dict[str, Any]] = []
    for r in rows:
        if r["status"] == "ok" and int(r["parse_ok"]) == 1 and r["parsed_json"]:
            try:
                parsed_obj = json.loads(r["parsed_json"])
            except json.JSONDecodeError:
                continue
            parsed_records.append(
                {
                    "item_id": r["item_id"] or r["phase"],
                    "agent_id": r["agent_id"],
                    "model": f"{r['provider']}:{r['model']}",
                    "model_family": r["model_family"],
                    "parsed": parsed_obj,
                }
            )
    disagreement = analyze_disagreement(parsed_records)

    overall_parse_ok = round(parse_ok_calls / http_completed, 4) if http_completed > 0 else 0.0
    return {
        "db_path": str(db_path),
        "run_id": run_id,
        "total_calls": total,
        "overall": {
            "status_counts": dict(status_counts),
            "ok_rate": round(ok_calls / total, 4),
            "http_ok_rate": round(http_completed / total, 4),
            "parse_ok_rate": overall_parse_ok,
            "parse_fail_rate": round(1.0 - overall_parse_ok, 4),
            "truncated_calls": truncated_calls,
            "retry_rate": round(retried_calls / total, 4),
            "total_retries": total_retries,
            "prompt_tokens": total_prompt,
            "cached_tokens": total_cached,
            "completion_tokens": total_comp,
            "cache_hit_pct": round((100.0 * total_cached / total_prompt), 2) if total_prompt > 0 else 0.0,
            "p50_latency_ms": round(_percentile(all_lats, 50), 1),
            "p95_latency_ms": round(_percentile(all_lats, 95), 1),
            "total_cost_usd": round(total_cost, 6),
        },
        "by_model": by_model,
        "by_phase": by_phase,
        "top_errors": [{"error": k, "count": v} for k, v in error_counts.most_common(10)],
        "slowest_calls": slowest_summary,
        "disagreement": disagreement,
    }


def format_audit_report(audit: dict[str, Any]) -> str:
    """Render a compact Markdown audit table for human & agent inspection."""
    if audit.get("total_calls", 0) == 0:
        return f"No trace rows found in `{audit.get('db_path')}`."

    ov = audit["overall"]
    lines = [
        f"## Trace Audit: `{audit['db_path']}`",
        (
            f"- **Calls:** {audit['total_calls']} (ok={ov['ok_rate']*100:.1f}%, "
            f"parse_ok={ov['parse_ok_rate']*100:.1f}%, truncated={ov.get('truncated_calls', 0)}, "
            f"retry={ov['retry_rate']*100:.1f}%)"
        ),
        (
            f"- **Tokens & Cache:** prompt={ov['prompt_tokens']:,}, "
            f"cached={ov['cached_tokens']:,} (**{ov['cache_hit_pct']:.2f}%**), "
            f"completion={ov['completion_tokens']:,}"
        ),
        (
            f"- **Latency & Cost:** p50={ov['p50_latency_ms']:.0f}ms, "
            f"p95={ov['p95_latency_ms']:.0f}ms, **total=${ov['total_cost_usd']:.6f}**"
        ),
        "",
        "| Model | Calls | OK% | Parse% | Trunc | Retry% | Cache% | p50 (ms) | p95 (ms) | Cost ($) | Routed |",
        "|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---|",
    ]
    for mkey, stats in audit["by_model"].items():
        routed = ", ".join(f"{k}:{v}" for k, v in stats["routed_providers"].items()) or "-"
        lines.append(
            f"| `{mkey}` | {stats['calls']} | {stats['ok_rate']*100:.1f}% | "
            f"{stats['parse_ok_rate']*100:.1f}% | {stats.get('truncated_calls', 0)} | "
            f"{stats['retry_rate']*100:.1f}% | {stats['cache_hit_pct']:.1f}% | "
            f"{stats['p50_latency_ms']:.0f} | {stats['p95_latency_ms']:.0f} | "
            f"${stats['cost_usd']:.5f} | {routed} |"
        )

    if audit.get("top_errors"):
        lines.append("")
        lines.append("### Errors / Parse Failures")
        for err in audit["top_errors"][:5]:
            lines.append(f"- ({err['count']}x) {err['error']}")

    dis = audit.get("disagreement") or {}
    if dis.get("items_compared", 0) > 0:
        lines.append("")
        lines.append(
            f"### Inter-Model Disagreement ({dis['items_compared']} shared items, "
            f"{dis['distinct_families']} model families)"
        )
        for field, fstats in (dis.get("categorical") or {}).items():
            lines.append(
                f"- Categorical `{field}`: avg agreement {fstats['avg_agreement']*100:.1f}% "
                f"({fstats['split_items']} split items)"
            )
        for field, fstats in (dis.get("numeric") or {}).items():
            lines.append(
                f"- Numeric `{field}`: mean stdev {fstats['avg_stdev']:.3f} "
                f"(high-variance items: {fstats['high_variance_items']})"
            )
        if dis.get("consensus_findings") or dis.get("outlier_findings"):
            lines.append(
                f"- Findings: **{len(dis.get('consensus_findings') or [])} consensus** (2+ families), "
                f"**{len(dis.get('outlier_findings') or [])} single-family outliers**"
            )
            for cf in (dis.get("consensus_findings") or [])[:5]:
                lines.append(f"  - [CONSENSUS {'+'.join(cf['families'])}] `{cf['item_id']}`: {cf['summary']}")
            for out in (dis.get("outlier_findings") or [])[:5]:
                lines.append(f"  - [OUTLIER {out['model_family']}] `{out['item_id']}`: {out['summary']}")

    return "\n".join(lines)
