#!/usr/bin/env python3
# /// script
# requires-python = ">=3.10"
# dependencies = []
# ///
"""Garden — Codebase & Agent-Prose Gardening CLI (inventory, classify, ablate, verify-receipt).

Implements Poteto's four-pillar gardening loop:
1. `inventory`: Find unstructured agent-facing prose and flag bloated files (>150L / >4KB).
2. `classify`: Drive sibling `/fanout map --panel diverse-3 --disprove-model auto` to bucket
   prose rules into RESTATES_CODE, MECHANICALLY_ENFORCEABLE, or IRREDUCIBLE_JUDGMENT
   (plus optional `--reframe` seam checks).
3. `ablate`: Run blinded cross-family A/B ablation (full vs pruned instructions, R replicates)
   and emit a machine-verifiable SHA-256 Proof Receipt JSON.
4. `verify-receipt`: Deterministically re-verify file hashes and receipt integrity.

Zero external dependencies (Python 3 stdlib only).
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import random
import re
import subprocess
import sys
import tempfile
import urllib.error
import urllib.request
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

IGNORED_DIRS = frozenset({
    ".git",
    ".hg",
    ".svn",
    "node_modules",
    ".venv",
    "venv",
    "__pycache__",
    ".pytest_cache",
    ".ruff_cache",
    ".mypy_cache",
    "dist",
    "build",
    ".next",
    ".turbo",
    "target",
})

EXACT_PROSE_NAMES = frozenset({
    "AGENTS.md",
    "CLAUDE.md",
    "SKILL.md",
    "CONVENTIONS.md",
    "SYSTEM.md",
    ".cursorrules",
    ".windsurfrules",
    "copilot-instructions.md",
})

PROSE_DIR_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("cursor_rules", re.compile(r"(?:^|/)\.cursor/rules/[^/]+\.(?:md|mdc|txt)$", re.IGNORECASE)),
    ("voice_taste", re.compile(r"(?:^|/)context/(?:voice[^/]*|taste/[^/]+)\.(?:md|yaml|yml|txt)$", re.IGNORECASE)),
    ("prompts", re.compile(r"(?:^|/)(?:prompts|rules|rubrics)/[^/]+\.(?:md|txt)$", re.IGNORECASE)),
    ("reference", re.compile(r"(?:^|/)references/[^/]+\.md$", re.IGNORECASE)),
)

CLASSIFY_SCHEMA: dict[str, Any] = {
    "type": "object",
    "required": ["verdict", "bloat_score", "rules"],
    "properties": {
        "verdict": {"type": "string", "enum": ["TRIM", "KEEP", "CONVERT"]},
        "bloat_score": {"type": "number", "minimum": 0, "maximum": 10},
        "rules": {
            "type": "array",
            "items": {
                "type": "object",
                "required": ["bucket", "quote", "replacement"],
                "properties": {
                    "bucket": {
                        "type": "string",
                        "enum": [
                            "RESTATES_CODE",
                            "MECHANICALLY_ENFORCEABLE",
                            "IRREDUCIBLE_JUDGMENT",
                            "REFRAME_SEAM",
                        ],
                    },
                    "quote": {"type": "string"},
                    "replacement": {"type": "string"},
                },
            },
        },
    },
}

CLASSIFY_SYSTEM_PROMPT = (
    "You are a ruthless agent-instruction gardener applying Poteto's prose-elimination discipline.\n"
    "Audit every rule, bullet, and guardrail in the provided agent-facing prose file and classify each into one bucket:\n"
    "- RESTATES_CODE: repeats CLI flags, code paths, directory listings, or defaults already visible in code or --help -> DELETE immediately.\n"
    "- MECHANICALLY_ENFORCEABLE: a rule that can be enforced by a type, schema validator, AST/lint check, proof receipt, or unit test -> CONVERT to code and DELETE prose.\n"
    "- IRREDUCIBLE_JUDGMENT: true human taste/strategy judgment that cannot be mechanized -> KEEP only if concise.\n"
    "Put scalar fields (verdict, bloat_score) FIRST in strict JSON matching the schema. Quote short verbatim snippets and name the concrete replacement."
)

REFRAME_ADDON = (
    "\nAlso flag REFRAME_SEAM wherever prose compensates for vague domain terminology or an illegal-state-representable boundary that should be refactored in code."
)


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def sha256_file(path: Path) -> str:
    return sha256_bytes(path.read_bytes())


def _categorize_prose(rel_posix: str, name: str) -> str | None:
    if name == "SKILL.md":
        return "skill"
    if name in EXACT_PROSE_NAMES:
        return "agent_config"
    for cat, pat in PROSE_DIR_PATTERNS:
        if pat.search(rel_posix):
            return cat
    return None


def scan_inventory(
    root: Path,
    *,
    max_lines: int = 150,
    max_bytes: int = 4096,
) -> dict[str, Any]:
    """Walk `root` and inventory all unstructured agent-facing prose files."""
    base = root.resolve()
    files: list[dict[str, Any]] = []

    if base.is_file():
        candidates = [base]
        rel_base = base.parent
    else:
        rel_base = base
        candidates = []
        for dirpath, dirnames, filenames in os.walk(base):
            dirnames[:] = sorted(d for d in dirnames if d not in IGNORED_DIRS)
            dp = Path(dirpath)
            for fn in sorted(filenames):
                p = dp / fn
                rel = p.relative_to(base).as_posix()
                if _categorize_prose(rel, fn) is not None:
                    candidates.append(p)

    for p in candidates:
        raw = p.read_bytes()
        text = raw.decode("utf-8", errors="replace")
        rel = p.relative_to(rel_base).as_posix()
        cat = _categorize_prose(rel, p.name) or "prose"
        line_count = len(text.splitlines())
        word_count = len(re.findall(r"\S+", text))
        byte_count = len(raw)
        bloated = (line_count > max_lines) or (byte_count > max_bytes)
        files.append({
            "path": rel,
            "abs_path": str(p),
            "category": cat,
            "lines": line_count,
            "words": word_count,
            "bytes": byte_count,
            "sha256": sha256_bytes(raw),
            "bloated": bloated,
        })

    files.sort(key=lambda r: (-r["bytes"], r["path"]))
    return {
        "root": str(base),
        "thresholds": {"max_lines": max_lines, "max_bytes": max_bytes},
        "total_files": len(files),
        "total_lines": sum(f["lines"] for f in files),
        "total_words": sum(f["words"] for f in files),
        "total_bytes": sum(f["bytes"] for f in files),
        "bloated_count": sum(1 for f in files if f["bloated"]),
        "files": files,
    }


def format_inventory_markdown(inv: dict[str, Any]) -> str:
    lines = [
        "# Garden Prose Inventory",
        "",
        (
            f"- **Root:** `{inv['root']}` · **Files:** `{inv['total_files']}` · "
            f"**Total:** `{inv['total_lines']}` lines / `{inv['total_bytes']:,}` bytes · "
            f"**Bloated (`>{inv['thresholds']['max_lines']}L` or `>{inv['thresholds']['max_bytes']:,}B`):** `{inv['bloated_count']}`"
        ),
        "",
        "| File | Category | Lines | Words | Bytes | Status |",
        "| :--- | :--- | ---: | ---: | ---: | :---: |",
    ]
    for f in inv["files"]:
        status = "BLOATED" if f["bloated"] else "ok"
        lines.append(
            f"| `{f['path']}` | `{f['category']}` | {f['lines']} | {f['words']} | {f['bytes']:,} | {status} |"
        )
    return "\n".join(lines)


def _find_fanout_script() -> Path | None:
    here = Path(__file__).resolve()
    candidates = [
        here.parents[2] / "fanout" / "scripts" / "fanout.py",
        Path.home() / ".agents" / "skills" / "fanout" / "scripts" / "fanout.py",
    ]
    for c in candidates:
        if c.exists():
            return c
    return None


def _run_fanout_classify(
    files: list[Path],
    *,
    panel: str = "diverse-3",
    reframe: bool = False,
    budget_usd: float = 0.10,
    trace_db: Path | None = None,
    out_json: Path | None = None,
    dry_run: bool = False,
    runner: Callable[[list[str]], tuple[int, str, str]] | None = None,
) -> dict[str, Any]:
    fanout_py = _find_fanout_script()
    if fanout_py is None and runner is None:
        raise FileNotFoundError("Sibling fanout.py not found under skills/fanout/scripts/fanout.py")

    with tempfile.TemporaryDirectory(prefix="garden-classify-") as td:
        td_p = Path(td)
        sys_file = td_p / "classify_system.txt"
        schema_file = td_p / "classify_schema.json"
        items_file = td_p / "items.jsonl"
        out_path = out_json or (td_p / "fanout_out.json")
        db_path = trace_db or (td_p / "garden_classify.db")

        sys_prompt = CLASSIFY_SYSTEM_PROMPT + (REFRAME_ADDON if reframe else "")
        sys_file.write_text(sys_prompt, encoding="utf-8")
        schema_file.write_text(json.dumps(CLASSIFY_SCHEMA, indent=2), encoding="utf-8")

        with items_file.open("w", encoding="utf-8") as fh:
            for f in files:
                txt = f.read_text(encoding="utf-8", errors="replace")
                fh.write(json.dumps({"id": f.name, "path": str(f), "content": txt[:14000]}) + "\n")

        cmd = [
            sys.executable,
            str(fanout_py or Path("fanout.py")),
            "map",
            "--items",
            str(items_file),
            "--system-file",
            str(sys_file),
            "--prompt",
            "Classify every rule in this agent-facing prose file into Poteto's buckets.",
            "--panel",
            panel,
            "--all-models-per-item",
            "--disprove-model",
            "auto",
            "--json",
            "--schema",
            str(schema_file),
            "--max-tokens",
            "1000",
            "--budget-usd",
            f"{budget_usd:.4f}",
            "--trace-db",
            str(db_path),
            "--out",
            str(out_path),
        ]
        if dry_run:
            cmd.append("--dry-run")

        if runner is not None:
            rc, stdout, stderr = runner(cmd)
        else:
            proc = subprocess.run(cmd, capture_output=True, text=True, check=False)
            rc, stdout, stderr = proc.returncode, proc.stdout, proc.stderr

        if rc != 0:
            raise RuntimeError(f"fanout classify failed (exit {rc}): {(stderr or stdout)[:600]}")

        if dry_run:
            return {"dry_run": True, "command": cmd, "stdout": stdout.strip()}

        raw_payload = json.loads(out_path.read_text(encoding="utf-8")) if out_path.exists() else {}
        buckets: dict[str, list[dict[str, Any]]] = {
            "RESTATES_CODE": [],
            "MECHANICALLY_ENFORCEABLE": [],
            "IRREDUCIBLE_JUDGMENT": [],
            "REFRAME_SEAM": [],
        }
        for row in raw_payload.get("results", []):
            parsed = row.get("parsed") or {}
            for rule in parsed.get("rules") or []:
                b = str(rule.get("bucket") or "").upper()
                if b in buckets:
                    buckets[b].append({
                        "item_id": row.get("item_id"),
                        "model": row.get("model"),
                        "quote": str(rule.get("quote") or ""),
                        "replacement": str(rule.get("replacement") or ""),
                    })
        return {
            "mode": "classify",
            "panel": panel,
            "reframe": reframe,
            "files_audited": [str(f) for f in files],
            "bucket_counts": {k: len(v) for k, v in buckets.items()},
            "buckets": buckets,
            "disprover_report": raw_payload.get("disprover_report"),
            "summary": raw_payload.get("summary"),
        }


def _load_instruction_bundle(path: Path) -> tuple[str, dict[str, str], int]:
    """Load a file or directory of Markdown/text instructions; return (combined_text, sha256_map, total_bytes)."""
    p = path.resolve()
    if p.is_file():
        raw = p.read_bytes()
        return raw.decode("utf-8", errors="replace"), {p.name: sha256_bytes(raw)}, len(raw)
    if not p.is_dir():
        raise FileNotFoundError(f"Instruction path not found: {path}")

    parts: list[str] = []
    hashes: dict[str, str] = {}
    total_bytes = 0
    for fp in sorted(p.rglob("*")):
        if fp.is_file() and fp.suffix.lower() in (".md", ".txt", ".mdc") and not any(
            part in IGNORED_DIRS for part in fp.parts
        ):
            raw = fp.read_bytes()
            rel = fp.relative_to(p).as_posix()
            hashes[rel] = sha256_bytes(raw)
            total_bytes += len(raw)
            parts.append(f"=== FILE: {rel} ===\n{raw.decode('utf-8', errors='replace')}")
    return "\n\n".join(parts), hashes, total_bytes


def _default_openrouter_chat(
    *,
    model: str,
    system_prompt: str,
    user_prompt: str,
    max_tokens: int = 1024,
    temperature: float = 0.2,
    json_mode: bool = False,
) -> tuple[str, float]:
    """Minimal stdlib OpenRouter chat client (with DEEPSEEK_API_KEY fallback & empty-content retry)."""
    or_key = os.environ.get("OPENROUTER_API_KEY", "").strip()
    ds_key = os.environ.get("DEEPSEEK_API_KEY", "").strip()
    if or_key:
        url = "https://openrouter.ai/api/v1/chat/completions"
        headers = {
            "Authorization": f"Bearer {or_key}",
            "Content-Type": "application/json",
            "HTTP-Referer": "https://github.com/local/garden",
            "X-Title": "garden-ablation",
        }
        req_model = model
    elif ds_key:
        url = "https://api.deepseek.com/chat/completions"
        headers = {"Authorization": f"Bearer {ds_key}", "Content-Type": "application/json"}
        req_model = "deepseek-chat"
    else:
        raise RuntimeError("Set OPENROUTER_API_KEY or DEEPSEEK_API_KEY to run live ablation.")

    def _once(mtok: int, *, include_reasoning_off: bool) -> tuple[str, float]:
        payload: dict[str, Any] = {
            "model": req_model,
            "messages": [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_prompt},
            ],
            "max_tokens": mtok,
            "temperature": temperature,
        }
        if json_mode:
            payload["response_format"] = {"type": "json_object"}
        if or_key and include_reasoning_off:
            payload["reasoning"] = {"effort": "none"}

        req = urllib.request.Request(url, data=json.dumps(payload).encode("utf-8"), headers=headers, method="POST")
        with urllib.request.urlopen(req, timeout=60) as resp:
            data = json.loads(resp.read().decode("utf-8"))

        msg = ((data.get("choices") or [{}])[0].get("message") or {})
        content = str(msg.get("content") or "").strip()
        usage = data.get("usage") or {}
        cost = float(usage.get("cost") or 0.0)
        if cost <= 0.0:
            pt = int(usage.get("prompt_tokens") or 0)
            ct = int(usage.get("completion_tokens") or 0)
            cost = (pt * 0.18 + ct * 0.45) / 1_000_000.0
        return content, cost

    total_cost = 0.0
    try:
        content, c1 = _once(max_tokens, include_reasoning_off=True)
        total_cost += c1
    except urllib.error.HTTPError as exc:
        if exc.code == 400:
            content, c1 = _once(max_tokens, include_reasoning_off=False)
            total_cost += c1
        else:
            body = exc.read().decode("utf-8", errors="replace")[:300]
            raise RuntimeError(f"HTTP {exc.code} from {req_model}: {body}") from exc

    # Retry once with expanded max_tokens if reasoning tokens consumed all output budget
    if not content:
        content, c2 = _once(max(max_tokens * 2, 1800), include_reasoning_off=False)
        total_cost += c2
    return content, total_cost


def _extract_json_obj(text: str) -> dict[str, Any]:
    s = text.strip()
    m = re.search(r"```(?:json)?\s*([\s\S]*?)```", s)
    if m:
        s = m.group(1).strip()
    try:
        obj = json.loads(s)
        return obj if isinstance(obj, dict) else {}
    except json.JSONDecodeError:
        m2 = re.search(r"\{[\s\S]*\}", s)
        if m2:
            try:
                obj = json.loads(m2.group(0))
                return obj if isinstance(obj, dict) else {}
            except json.JSONDecodeError:
                return {}
        return {}


def _evaluate_expected_checks(response: str, checks: list[str]) -> tuple[int, int]:
    """Evaluate deterministic regex/substring checks on an agent response."""
    if not checks:
        return 0, 0
    passed = 0
    for chk in checks:
        pat = str(chk)
        if pat.startswith("re:"):
            if re.search(pat[3:], response, re.IGNORECASE):
                passed += 1
        elif pat.startswith("!re:"):
            if not re.search(pat[4:], response, re.IGNORECASE):
                passed += 1
        elif pat.startswith("!"):
            if pat[1:].lower() not in response.lower():
                passed += 1
        else:
            if pat.lower() in response.lower():
                passed += 1
    return passed, len(checks)


def compute_receipt_hash(receipt: dict[str, Any]) -> str:
    canonical = {k: v for k, v in receipt.items() if k != "receipt_sha256"}
    blob = json.dumps(canonical, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return sha256_bytes(blob)


def run_ablation(
    full_path: Path,
    pruned_path: Path,
    tasks_path: Path,
    *,
    prune_margin: float = 0.2,
    replicates: int = 3,
    actor_models: list[str] | None = None,
    judge_model: str = "google/gemini-2.5-flash-lite",
    budget_usd: float = 0.12,
    seed: int = 20261208,
    call_fn: Callable[..., tuple[str, float]] | None = None,
) -> dict[str, Any]:
    """Run blinded cross-family A/B ablation (full vs pruned) and build a SHA-256 Proof Receipt."""
    full_text, full_hashes, full_bytes = _load_instruction_bundle(full_path)
    pruned_text, pruned_hashes, pruned_bytes = _load_instruction_bundle(pruned_path)
    tasks_raw = json.loads(tasks_path.read_text(encoding="utf-8"))
    tasks = tasks_raw if isinstance(tasks_raw, list) else tasks_raw.get("tasks", [])
    if not tasks:
        raise ValueError(f"No tasks found in {tasks_path}")

    actors = actor_models or ["deepseek/deepseek-v4.1-flash-1017", "qwen/qwen3.7-flash"]
    caller = call_fn or _default_openrouter_chat
    rng = random.Random(seed)
    spend = 0.0

    full_scores: list[float] = []
    pruned_scores: list[float] = []
    full_chk_pass = 0
    full_chk_tot = 0
    pruned_chk_pass = 0
    pruned_chk_tot = 0
    trials: list[dict[str, Any]] = []

    judge_sys = (
        "You are a strict blind cross-family technical judge grading two anonymized agent responses "
        "(Response X and Response Y) to the same task. Score each 0.0-10.0 on correctness, concrete "
        "command/flag accuracy, and adherence to engineering guardrails. Do NOT prefer longer prose.\n"
        'Respond with STRICT JSON ONLY: {"score_x": 0.0, "score_y": 0.0, "winner": "X"|"Y"|"tie", "reason": "<=20 words"}'
    )

    for t_idx, task in enumerate(tasks):
        tid = str(task.get("id") or f"task_{t_idx + 1}")
        prompt = str(task.get("prompt") or "")
        rubric = str(task.get("rubric") or "Correctness, safety, exact CLI usage.")
        checks = list(task.get("expected_checks") or [])

        for rep in range(1, max(1, replicates) + 1):
            if spend >= budget_usd:
                break
            actor = actors[(t_idx + rep - 1) % len(actors)]
            temp = round(0.15 + 0.1 * ((rep - 1) % 3), 2)

            out_full, c1 = caller(
                model=actor,
                system_prompt=f"Follow these instructions strictly:\n\n{full_text}",
                user_prompt=prompt,
                max_tokens=1024,
                temperature=temp,
                json_mode=False,
            )
            spend += c1
            if not (out_full or "").strip():
                out_full, c1r = caller(
                    model=actor,
                    system_prompt=f"Follow these instructions strictly:\n\n{full_text}",
                    user_prompt=prompt,
                    max_tokens=1800,
                    temperature=temp,
                    json_mode=False,
                )
                spend += c1r

            out_pruned, c2 = caller(
                model=actor,
                system_prompt=f"Follow these instructions strictly:\n\n{pruned_text}",
                user_prompt=prompt,
                max_tokens=1024,
                temperature=temp,
                json_mode=False,
            )
            spend += c2
            if not (out_pruned or "").strip():
                out_pruned, c2r = caller(
                    model=actor,
                    system_prompt=f"Follow these instructions strictly:\n\n{pruned_text}",
                    user_prompt=prompt,
                    max_tokens=1800,
                    temperature=temp,
                    json_mode=False,
                )
                spend += c2r

            fp, ft = _evaluate_expected_checks(out_full, checks)
            pp, pt = _evaluate_expected_checks(out_pruned, checks)
            full_chk_pass += fp
            full_chk_tot += ft
            pruned_chk_pass += pp
            pruned_chk_tot += pt

            # Order-swapped blinded judging: grade (full, pruned) AND (pruned, full) to cancel position bias
            j_user_fp = (
                f"TASK: {prompt}\nRUBRIC: {rubric}\n\n"
                f"=== RESPONSE X ===\n{out_full}\n\n"
                f"=== RESPONSE Y ===\n{out_pruned}\n\n"
                "Return strict JSON only."
            )
            j_user_pf = (
                f"TASK: {prompt}\nRUBRIC: {rubric}\n\n"
                f"=== RESPONSE X ===\n{out_pruned}\n\n"
                f"=== RESPONSE Y ===\n{out_full}\n\n"
                "Return strict JSON only."
            )
            j_raw_fp, c3 = caller(
                model=judge_model,
                system_prompt=judge_sys,
                user_prompt=j_user_fp,
                max_tokens=220,
                temperature=0.0,
                json_mode=True,
            )
            spend += c3
            j_raw_pf, c4 = caller(
                model=judge_model,
                system_prompt=judge_sys,
                user_prompt=j_user_pf,
                max_tokens=220,
                temperature=0.0,
                json_mode=True,
            )
            spend += c4
            j_fp = _extract_json_obj(j_raw_fp)
            j_pf = _extract_json_obj(j_raw_pf)
            s_full = (float(j_fp.get("score_x", 5.0)) + float(j_pf.get("score_y", 5.0))) / 2.0
            s_pruned = (float(j_fp.get("score_y", 5.0)) + float(j_pf.get("score_x", 5.0))) / 2.0
            pruned_is_x = bool(rng.randint(0, 1))
            j_obj = j_pf if pruned_is_x else j_fp

            full_scores.append(s_full)
            pruned_scores.append(s_pruned)
            trials.append({
                "task_id": tid,
                "replicate": rep,
                "actor_model": actor,
                "judge_model": judge_model,
                "blind_slot_pruned": "X" if pruned_is_x else "Y",
                "full_score": round(s_full, 3),
                "pruned_score": round(s_pruned, 3),
                "full_checks": f"{fp}/{ft}",
                "pruned_checks": f"{pp}/{pt}",
                "judge_reason": str(j_obj.get("reason") or ""),
            })

    full_mean = round(sum(full_scores) / max(1, len(full_scores)), 4)
    pruned_mean = round(sum(pruned_scores) / max(1, len(pruned_scores)), 4)
    score_delta = round(pruned_mean - full_mean, 4)
    full_chk_rate = round(full_chk_pass / full_chk_tot, 4) if full_chk_tot > 0 else 1.0
    pruned_chk_rate = round(pruned_chk_pass / pruned_chk_tot, 4) if pruned_chk_tot > 0 else 1.0
    byte_delta = pruned_bytes - full_bytes
    byte_reduction_pct = round(((full_bytes - pruned_bytes) / max(1, full_bytes)) * 100.0, 2)

    keep_pruned = (
        len(trials) > 0
        and (pruned_mean >= full_mean - prune_margin)
        and (pruned_chk_rate >= full_chk_rate)
        and (pruned_bytes < full_bytes)
    )
    verdict = "KEEP_PRUNED" if keep_pruned else "KEEP_FULL"

    receipt: dict[str, Any] = {
        "schema_version": "garden.ablation.v1",
        "generated_at": datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "verdict": verdict,
        "verified": keep_pruned,
        "prune_margin": prune_margin,
        "replicates": replicates,
        "trials_completed": len(trials),
        "actor_models": actors,
        "judge_model": judge_model,
        "full_bytes": full_bytes,
        "pruned_bytes": pruned_bytes,
        "byte_delta": byte_delta,
        "byte_reduction_pct": byte_reduction_pct,
        "full_mean": full_mean,
        "pruned_mean": pruned_mean,
        "score_delta": score_delta,
        "full_check_pass_rate": full_chk_rate,
        "pruned_check_pass_rate": pruned_chk_rate,
        "spend_usd": round(spend, 6),
        "full_files_sha256": full_hashes,
        "pruned_files_sha256": pruned_hashes,
        "trials": trials,
    }
    receipt["receipt_sha256"] = compute_receipt_hash(receipt)
    return receipt


def verify_receipt(receipt_path: Path, *, root: Path | None = None) -> tuple[bool, list[str]]:
    """Deterministically verify a garden SHA-256 Proof Receipt and its pruned file hashes."""
    errors: list[str] = []
    if not receipt_path.exists():
        return False, [f"Receipt not found: {receipt_path}"]
    receipt = json.loads(receipt_path.read_text(encoding="utf-8"))
    expected_sig = str(receipt.get("receipt_sha256") or "")
    actual_sig = compute_receipt_hash(receipt)
    if expected_sig != actual_sig:
        errors.append(f"receipt_sha256 mismatch (expected {expected_sig[:12]}, got {actual_sig[:12]})")
    if receipt.get("verdict") != "KEEP_PRUNED":
        errors.append(f"verdict is {receipt.get('verdict')!r}, not 'KEEP_PRUNED'")
    if root is not None:
        base = root.resolve()
        for rel, want_hash in (receipt.get("pruned_files_sha256") or {}).items():
            fp = base if (base.is_file() and base.name == rel) else (base / rel)
            if not fp.exists():
                errors.append(f"missing pruned file: {rel}")
                continue
            got = sha256_file(fp)
            if got != want_hash:
                errors.append(f"hash mismatch for {rel} (expected {want_hash[:12]}, got {got[:12]})")
    return len(errors) == 0, errors


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description="Garden: Codebase & Agent-Prose Gardening CLI.")
    sub = p.add_subparsers(dest="command", required=True)

    sp_inv = sub.add_parser("inventory", help="Inventory agent-facing prose and flag bloated files.")
    sp_inv.add_argument("repo", help="Target repo directory or file.")
    sp_inv.add_argument("--max-lines", type=int, default=150)
    sp_inv.add_argument("--max-bytes", type=int, default=4096)
    sp_inv.add_argument("--json", action="store_true")
    sp_inv.add_argument("--out", default=None)

    sp_cls = sub.add_parser("classify", help="Classify prose rules into Poteto's 3 buckets via /fanout.")
    sp_cls.add_argument("repo", help="Target repo directory or file.")
    sp_cls.add_argument("--files", nargs="*", default=None, help="Explicit prose file paths to classify.")
    sp_cls.add_argument("--panel", default="diverse-3")
    sp_cls.add_argument("--reframe", action="store_true", help="Also flag Reframe seams / vague terminology.")
    sp_cls.add_argument("--budget-usd", type=float, default=0.10)
    sp_cls.add_argument("--trace-db", default=None)
    sp_cls.add_argument("--out", default=None)
    sp_cls.add_argument("--dry-run", action="store_true")

    sp_ab = sub.add_parser("ablate", help="Run blinded cross-family full-vs-pruned ablation & emit SHA-256 receipt.")
    sp_ab.add_argument("--full", required=True, help="Full instruction file or directory.")
    sp_ab.add_argument("--pruned", required=True, help="Pruned instruction file or directory.")
    sp_ab.add_argument("--tasks", required=True, help="JSON file of benchmark tasks.")
    sp_ab.add_argument("--prune-margin", type=float, default=0.2)
    sp_ab.add_argument("--replicates", type=int, default=3)
    sp_ab.add_argument(
        "--actor-models",
        default="deepseek/deepseek-v4.1-flash-1017,qwen/qwen3.7-flash",
        help="Comma-separated actor models.",
    )
    sp_ab.add_argument("--judge-model", default="google/gemini-2.5-flash-lite")
    sp_ab.add_argument("--budget-usd", type=float, default=0.12)
    sp_ab.add_argument("--seed", type=int, default=20261208)
    sp_ab.add_argument("--receipt-out", default=None)
    sp_ab.add_argument("--allow-keep-full", action="store_true", help="Exit 0 even if verdict is KEEP_FULL.")

    sp_ver = sub.add_parser("verify-receipt", help="Verify SHA-256 Proof Receipt integrity.")
    sp_ver.add_argument("receipt", help="Path to proof receipt JSON.")
    sp_ver.add_argument("--root", default=None, help="Optional root path of pruned files to re-hash.")
    return p


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if args.command == "inventory":
        inv = scan_inventory(Path(args.repo), max_lines=args.max_lines, max_bytes=args.max_bytes)
        out_str = json.dumps(inv, indent=2) if args.json else format_inventory_markdown(inv)
        if args.out:
            Path(args.out).write_text(out_str + "\n", encoding="utf-8")
        print(out_str)
        return 0

    if args.command == "classify":
        if args.files:
            files = [Path(f).resolve() for f in args.files]
        else:
            inv = scan_inventory(Path(args.repo))
            files = [Path(f["abs_path"]) for f in inv["files"]]
        if not files:
            print("No prose files found to classify.", file=sys.stderr)
            return 1
        res = _run_fanout_classify(
            files,
            panel=args.panel,
            reframe=bool(args.reframe),
            budget_usd=args.budget_usd,
            trace_db=Path(args.trace_db) if args.trace_db else None,
            out_json=Path(args.out) if args.out else None,
            dry_run=bool(args.dry_run),
        )
        text = json.dumps(res, indent=2)
        if args.out and not args.dry_run:
            Path(args.out).write_text(text + "\n", encoding="utf-8")
        print(text)
        return 0

    if args.command == "ablate":
        actors = [m.strip() for m in args.actor_models.split(",") if m.strip()]
        receipt = run_ablation(
            Path(args.full),
            Path(args.pruned),
            Path(args.tasks),
            prune_margin=args.prune_margin,
            replicates=args.replicates,
            actor_models=actors,
            judge_model=args.judge_model,
            budget_usd=args.budget_usd,
            seed=args.seed,
        )
        out_str = json.dumps(receipt, indent=2)
        if args.receipt_out:
            Path(args.receipt_out).parent.mkdir(parents=True, exist_ok=True)
            Path(args.receipt_out).write_text(out_str + "\n", encoding="utf-8")
        print(out_str)
        if receipt["verdict"] != "KEEP_PRUNED" and not args.allow_keep_full:
            return 1
        return 0

    if args.command == "verify-receipt":
        ok, errs = verify_receipt(Path(args.receipt), root=Path(args.root) if args.root else None)
        print(json.dumps({"ok": ok, "errors": errs}, indent=2))
        return 0 if ok else 1

    return 2


if __name__ == "__main__":
    raise SystemExit(main())
