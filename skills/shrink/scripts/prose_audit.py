"""Deterministic audit of agent-facing prose (AGENTS.md, skills, rules, docs)."""

from __future__ import annotations

import os
import re
from pathlib import Path
from typing import Any

from scan_common import SKIP_DIRS

PROSE_SKIP_DIRS = SKIP_DIRS | {
    "web_dist",
    "intelligence",
    "cache",
    "marketplaces",
}
ALWAYS_LOADED_NAMES = {
    "AGENTS.md",
    "CLAUDE.md",
    "GEMINI.md",
    ".cursorrules",
    ".windsurfrules",
    "copilot-instructions.md",
}
ROOT_DOC_NAMES = {"README.md", "GLOSSARY.md", "CONTRIBUTING.md"}
IMPERATIVE_RULE_RE = re.compile(
    r"^\s*(?:[-*]|\d+\.)\s+.*\b(never|must not|do not|don't|always|forbidden|must)\b",
    re.IGNORECASE,
)
ENFORCED_REF_RE = re.compile(
    r"\b(lint|linter|test|tests|ci|gate|check|invariant|compiler|typecheck|ruff|vet|mypy|pyright|eslint)\b",
    re.IGNORECASE,
)
THROWAWAY_RE = re.compile(r"(^|/)tmp/.*\.md$|[-_]prompt\.md$", re.IGNORECASE)


def _classify_tier(rel: str, name: str) -> str | None:
    parts = Path(rel).parts
    low = rel.lower()
    if name in ALWAYS_LOADED_NAMES and (
        len(parts) == 1 or (name == "copilot-instructions.md" and ".github" in parts)
    ):
        return "always_loaded"
    if (
        len(parts) >= 3
        and parts[0] in {".claude", ".cursor"}
        and parts[1] == "rules"
        and Path(name).suffix.lower() in {".md", ".mdc"}
    ):
        return "always_loaded"
    if THROWAWAY_RE.search(rel):
        return "throwaway"
    if not name.endswith(".md"):
        return None
    if (
        name == "SKILL.md"
        or any(
            seg in parts for seg in (".pi", "skills", "prompt_engineering", "prompts")
        )
        or ".claude/skills/" in low
        or ".agents/skills/" in low
    ):
        return "on_demand"
    if name in ROOT_DOC_NAMES or (len(parts) >= 2 and parts[0] == "docs"):
        return "docs"
    return None


def _count_unenforced_rules(text: str) -> int:
    in_fence = False
    hits = 0
    for line in text.splitlines():
        if line.lstrip().startswith("```"):
            in_fence = not in_fence
            continue
        if in_fence:
            continue
        if IMPERATIVE_RULE_RE.search(line) and not ENFORCED_REF_RE.search(line):
            hits += 1
    return hits


def run_prose_audit(target: Path) -> dict[str, Any]:
    root = target.resolve()
    files: list[dict[str, Any]] = []
    for dp, dns, fns in os.walk(root):
        dns[:] = sorted(d for d in dns if d not in PROSE_SKIP_DIRS)
        for fn in sorted(fns):
            p = Path(dp) / fn
            if not p.is_file() or p.is_symlink():
                continue
            rel = p.relative_to(root).as_posix()
            tier = _classify_tier(rel, fn)
            if not tier:
                continue
            raw = p.read_bytes()
            text = raw.decode("utf-8", errors="ignore")
            lines = len(text.splitlines())
            size = len(raw)
            files.append(
                {
                    "path": rel,
                    "tier": tier,
                    "lines": lines,
                    "bytes": size,
                    "est_tokens": max(1, round(size / 4)) if size else 0,
                    "unenforced_rules": _count_unenforced_rules(text)
                    if tier == "always_loaded"
                    else 0,
                }
            )

    findings: list[dict[str, Any]] = []
    by_dir_root: dict[str, dict[str, dict[str, Any]]] = {}
    pack_bytes: dict[str, tuple[int, int]] = {}

    for f in files:
        tier, rel = f["tier"], f["path"]
        if tier == "always_loaded":
            parent = str(Path(rel).parent)
            name = Path(rel).name
            if name in {"AGENTS.md", "CLAUDE.md"}:
                by_dir_root.setdefault(parent, {})[name] = f
            if f["lines"] > 120 or f["bytes"] > 6144:
                findings.append(
                    {
                        "kind": "always_loaded_bloat",
                        "path": rel,
                        "detail": f"{f['lines']}L / {f['bytes'] / 1024:.1f} KB (~{f['est_tokens']} tok) loaded every turn (>120L or >6 KB)",
                    }
                )
            if f["unenforced_rules"] >= 3:
                findings.append(
                    {
                        "kind": "enforceable_prose_rules",
                        "path": rel,
                        "detail": f"{f['unenforced_rules']} imperative rule bullets without linter/test/CI reference; convert enforceable ones to checks",
                    }
                )
        elif tier == "throwaway":
            findings.append(
                {
                    "kind": "stale_throwaway_prompt",
                    "path": rel,
                    "detail": f"throwaway prompt artifact ({f['lines']}L / {f['bytes'] / 1024:.1f} KB); delete or archive",
                }
            )
        elif tier == "on_demand":
            parts = Path(rel).parts
            pack = "/".join(parts[:3]) if len(parts) >= 3 else "/".join(parts[:2])
            cnt, b = pack_bytes.get(pack, (0, 0))
            pack_bytes[pack] = (cnt + 1, b + f["bytes"])

    for pair in by_dir_root.values():
        a, c = pair.get("AGENTS.md"), pair.get("CLAUDE.md")
        if a and c and a["lines"] > 20 and c["lines"] > 20:
            findings.append(
                {
                    "kind": "duplicate_root_instructions",
                    "path": f"{a['path']} + {c['path']}",
                    "detail": f"both AGENTS.md ({a['lines']}L) and CLAUDE.md ({c['lines']}L) carry prose; make one a thin pointer",
                }
            )

    for pack, (cnt, b) in sorted(pack_bytes.items(), key=lambda kv: -kv[1][1]):
        if b > 40 * 1024:
            findings.append(
                {
                    "kind": "large_on_demand_pack",
                    "path": pack,
                    "detail": f"{cnt} files / {b / 1024:.1f} KB; verify owning feature/skill is still active",
                }
            )

    def _tier_stats(t: str) -> dict[str, int]:
        sub = [f for f in files if f["tier"] == t]
        return {
            "files": len(sub),
            "lines": sum(f["lines"] for f in sub),
            "bytes": sum(f["bytes"] for f in sub),
            "est_tokens": sum(f["est_tokens"] for f in sub),
        }

    return {
        "target": str(root),
        "tiers": {
            t: _tier_stats(t)
            for t in ("always_loaded", "on_demand", "docs", "throwaway")
        },
        "findings": findings,
        "files": sorted(files, key=lambda f: (-f["bytes"], f["path"])),
    }


def format_prose_audit(rep: dict[str, Any]) -> str:
    lines = [f"Prose audit: {rep['target']}"]
    for tier in ("always_loaded", "on_demand", "docs", "throwaway"):
        s = rep["tiers"][tier]
        if s["files"] or tier == "always_loaded":
            lines.append(
                f"  {tier:14s}: {s['files']:2d} files | {s['lines']:5d}L | "
                f"{s['bytes'] / 1024:6.1f} KB | ~{s['est_tokens']:,} tok"
            )
    if rep["findings"]:
        lines.append("\nFindings:")
        for item in rep["findings"]:
            lines.append(f"  [{item['kind']}] {item['path']} — {item['detail']}")
    else:
        lines.append("\nFindings: none (always-loaded prose is lean).")
    return "\n".join(lines)
