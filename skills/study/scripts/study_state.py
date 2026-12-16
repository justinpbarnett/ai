#!/usr/bin/env python3
# /// script
# requires-python = ">=3.10"
# dependencies = []
# ///
"""Study Skill State Machine, Spaced-Review Selector, and Workspace Linter.

Python 3 stdlib-only CLI enforcing mechanical invariants for `/study`:
- Deterministic 0-5 subskill state and promotion/demotion gates
- Jane Street ASCII skill map rendering (`U+2588` / `U+2591`)
- Spaced-review subskill selection (`next-review`)
- Portable save/resume state serialization
- Completion gating (`check-completion`)
- Workspace linting (`RESOURCES.md`, `GLOSSARY.md`, `MISSION.md`, `learning-records/`,
  and `*.json`/`*.html` equal-length quiz choice verification)
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from datetime import UTC, datetime
from html.parser import HTMLParser
from pathlib import Path
from typing import Any

MAX_LEVEL = 5
MIN_LEVEL = 0
DEFAULT_STATE_PATH = Path("study_state.json")
STATE_SCHEMA = "study.state.v1"

IGNORED_LINT_DIRS = frozenset({
    ".git",
    ".hg",
    ".svn",
    "__pycache__",
    ".pytest_cache",
    ".ruff_cache",
    ".venv",
    "venv",
    "node_modules",
    "tmp",
})

QUIZ_CONTAINER_RE = re.compile(r"(?:quiz|question|choices|options|multiple[-_]?choice)", re.I)
LIST_QUIZ_RE = re.compile(r"(?:quiz|question|choice|option|answer|mc)", re.I)
QUIZ_ITEM_RE = re.compile(r"(?:^|[\s_-])(?:choice|option|answer)(?:$|[\s_-])", re.I)
BARE_URL_RE = re.compile(r"(?<!\]\()(?<!href=\")(?<!href=')(https?://[^\s<>)\]]+)")
MD_LINK_RE = re.compile(r"\[([^\]]+)\]\((https?://[^)\s]+|[^)\s]+)\)")
TERM_HEADER_RE = re.compile(r"^\*\*([^*\n]+)\*\*:\s*(.*)$")
AVOID_RE = re.compile(r"^_Avoid_:\s*(.*)$", re.I)
LR_FILENAME_RE = re.compile(r"^\d{4}-[a-z0-9-]+\.md$")
LR_STATUS_RE = re.compile(r"^(?:active|superseded by LR-\d{4})$", re.I)
FLATTERY_RE = re.compile(
    r"\b(?:great try|good try|good effort|good guess|nice try|great question|"
    r"awesome job|well done|fantastic job|you nailed it|brilliant try)\b",
    re.I,
)


def _now_iso() -> str:
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _load_state(path: Path) -> dict[str, Any]:
    if not path.is_file():
        raise FileNotFoundError(f"State file not found: {path}")
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict) or "subskills" not in data:
        raise ValueError(f"Invalid study state file: {path}")
    return data


def _save_state_file(path: Path, state: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(state, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")


def _resolve_subskill(state: dict[str, Any], name: str) -> dict[str, Any]:
    target = name.strip()
    subskills: list[dict[str, Any]] = state["subskills"]
    for sub in subskills:
        if sub["name"] == target:
            return sub
    lower_matches = [sub for sub in subskills if sub["name"].lower() == target.lower()]
    if len(lower_matches) == 1:
        return lower_matches[0]
    valid = ", ".join(s["name"] for s in subskills)
    raise ValueError(f"Unknown subskill {name!r}. Valid subskills: {valid}")


def render_skill_map(state: dict[str, Any]) -> str:
    """Render the exact Jane Street ASCII skill map using U+2588 / U+2591."""
    topic = str(state.get("topic") or "Study")
    subskills: list[dict[str, Any]] = state.get("subskills") or []
    current_focus = state.get("current_focus")

    total_points = sum(int(s.get("level", 0)) for s in subskills)
    max_points = MAX_LEVEL * len(subskills)
    overall_pct = round((100.0 * total_points) / max_points) if max_points > 0 else 0
    overall_filled = max(0, min(10, round(overall_pct / 10.0)))
    overall_bar = ("█" * overall_filled) + ("░" * (10 - overall_filled))

    name_col = max(22, max((len(str(s["name"])) for s in subskills), default=10) + 2)
    rows: list[str] = []
    for sub in subskills:
        name = str(sub["name"])
        level = max(MIN_LEVEL, min(MAX_LEVEL, int(sub.get("level", 0))))
        filled = level * 2
        bar = ("█" * filled) + ("░" * (10 - filled))
        tags: list[str] = []
        if level >= 5:
            tags.append("* mastered")
        elif level >= 4:
            tags.append("* independent")
        if current_focus and name == current_focus:
            tags.append("<- current focus")
        suffix = ("  " + "  ".join(tags)) if tags else ""
        rows.append(f"{name:<{name_col}}[{bar}]  {level}/5{suffix}")

    left = f"Topic: {topic}"
    right = f"overall: {overall_bar} {overall_pct}%"
    min_header_width = len(left) + 2 + len(right)
    width = max(65, min_header_width, max((len(r) for r in rows), default=0))
    gap = max(2, width - len(left) - len(right))
    header = f"{left}{' ' * gap}{right}"
    divider = "-" * width
    return "\n".join([header, divider, *rows, divider])


def _write_map_out(map_out: Path | None, topic: str, rendered: str) -> None:
    if map_out is None:
        return
    map_out.parent.mkdir(parents=True, exist_ok=True)
    if map_out.suffix.lower() == ".md":
        content = f"# {topic} — Skill Map\n\n```text\n{rendered}\n```\n"
    else:
        content = rendered + "\n"
    map_out.write_text(content, encoding="utf-8")


def _parse_subskills(raw: str) -> list[str]:
    names: list[str] = []
    seen: set[str] = set()
    for part in raw.split(","):
        cleaned = part.strip()
        if not cleaned:
            continue
        key = cleaned.lower()
        if key in seen:
            raise ValueError(f"Duplicate subskill: {cleaned!r}")
        seen.add(key)
        names.append(cleaned)
    if not names:
        raise ValueError("At least one subskill is required.")
    return names


def _parse_levels(raw: str | None, valid_names: list[str]) -> dict[str, int]:
    if not raw or not raw.strip():
        return {}
    by_lower = {name.lower(): name for name in valid_names}
    parsed: dict[str, int] = {}
    for entry in raw.split(","):
        item = entry.strip()
        if not item:
            continue
        if ":" not in item:
            raise ValueError(f"Invalid level spec {item!r}; expected 'subskill:level'.")
        name_part, level_part = item.rsplit(":", 1)
        canonical = by_lower.get(name_part.strip().lower())
        if canonical is None:
            raise ValueError(f"Unknown subskill in --levels: {name_part.strip()!r}")
        try:
            lvl = int(level_part.strip())
        except ValueError as exc:
            raise ValueError(f"Invalid integer level in {item!r}") from exc
        if not (MIN_LEVEL <= lvl <= MAX_LEVEL):
            raise ValueError(f"Level must be between {MIN_LEVEL} and {MAX_LEVEL}, got {lvl}")
        parsed[canonical] = lvl
    return parsed


def cmd_init(args: argparse.Namespace) -> dict[str, Any]:
    topic = args.topic.strip()
    if not topic:
        raise ValueError("--topic must be non-empty.")
    if not (1 <= args.target <= MAX_LEVEL):
        raise ValueError(f"--target must be between 1 and {MAX_LEVEL}.")
    names = _parse_subskills(args.subskills)
    level_overrides = _parse_levels(args.levels, names)

    subskills = [
        {
            "name": name,
            "level": level_overrides.get(name, 0),
            "checks": [],
            "last_assessed_turn": 0,
            "review_count": 0,
            "misconceptions": [],
        }
        for name in names
    ]

    if args.focus:
        focus_match = next((s["name"] for s in subskills if s["name"].lower() == args.focus.strip().lower()), None)
        if focus_match is None:
            raise ValueError(f"--focus subskill {args.focus!r} not found in --subskills.")
        current_focus = focus_match
    else:
        below = [s["name"] for s in subskills if s["level"] < args.target]
        current_focus = below[0] if below else subskills[0]["name"]

    state: dict[str, Any] = {
        "schema": STATE_SCHEMA,
        "topic": topic,
        "target": int(args.target),
        "current_focus": current_focus,
        "turn": 0,
        "subskills": subskills,
        "material_covered": [],
        "notes": [],
        "history": [{"turn": 0, "event": "init", "ts": _now_iso()}],
    }

    state_path = Path(args.state)
    _save_state_file(state_path, state)
    rendered = render_skill_map(state)
    _write_map_out(Path(args.map_out) if args.map_out else None, topic, rendered)
    return {
        "ok": True,
        "event": "init",
        "topic": topic,
        "target": state["target"],
        "current_focus": current_focus,
        "subskill_count": len(subskills),
        "map": rendered,
    }


def _promotion_requirements(level: int, checks: list[dict[str, Any]]) -> list[str]:
    if level >= MAX_LEVEL:
        return ["already at maximum level 5/5"]
    reqs: list[str] = []
    if len(checks) < 2:
        reqs.append(f"need {2 - len(checks)} more independent check(s) at level {level} ({len(checks)}/2)")
    if not any(bool(c.get("unprompted")) for c in checks):
        reqs.append("need >= 1 --unprompted recall check at current level")
    if level == 4:
        if not any(bool(c.get("adversarial")) for c in checks):
            reqs.append("need --adversarial edge-case check for level 5")
        if not any(bool(c.get("teach_back")) for c in checks):
            reqs.append("need --teach-back explanation check for level 5")
    return reqs


def cmd_record_check(args: argparse.Namespace) -> dict[str, Any]:
    state_path = Path(args.state)
    state = _load_state(state_path)
    sub = _resolve_subskill(state, args.subskill)

    state["turn"] = int(state.get("turn", 0)) + 1
    turn = state["turn"]
    sub["last_assessed_turn"] = turn
    is_review = bool(state.get("current_focus") and sub["name"] != state["current_focus"])
    if is_review:
        sub["review_count"] = int(sub.get("review_count", 0)) + 1

    note = (args.note or "").strip()
    current_level = int(sub["level"])
    ts = _now_iso()

    if current_level >= MAX_LEVEL:
        state.setdefault("history", []).append({
            "turn": turn,
            "event": "check",
            "subskill": sub["name"],
            "level": current_level,
            "promoted": False,
            "note": note,
            "ts": ts,
        })
        _save_state_file(state_path, state)
        rendered = render_skill_map(state)
        _write_map_out(Path(args.map_out) if args.map_out else None, state["topic"], rendered)
        return {
            "ok": True,
            "subskill": sub["name"],
            "level": current_level,
            "promoted": False,
            "already_max": True,
            "checks_at_level": len(sub.get("checks", [])),
            "remaining_requirements": [],
            "is_review": is_review,
            "map": rendered,
        }

    check_entry = {
        "at_level": current_level,
        "unprompted": bool(args.unprompted),
        "adversarial": bool(args.adversarial),
        "teach_back": bool(args.teach_back),
        "note": note,
        "turn": turn,
        "ts": ts,
    }
    sub.setdefault("checks", []).append(check_entry)
    if note:
        state.setdefault("material_covered", []).append(f"{sub['name']}: {note}")

    remaining = _promotion_requirements(current_level, sub["checks"])
    promoted = False
    from_level = current_level
    if not remaining:
        sub["level"] = current_level + 1
        sub["checks"] = []
        promoted = True

    state.setdefault("history", []).append({
        "turn": turn,
        "event": "check",
        "subskill": sub["name"],
        "from_level": from_level,
        "to_level": sub["level"],
        "promoted": promoted,
        "unprompted": bool(args.unprompted),
        "adversarial": bool(args.adversarial),
        "teach_back": bool(args.teach_back),
        "is_review": is_review,
        "note": note,
        "ts": ts,
    })

    _save_state_file(state_path, state)
    rendered = render_skill_map(state)
    _write_map_out(Path(args.map_out) if args.map_out else None, state["topic"], rendered)
    return {
        "ok": True,
        "subskill": sub["name"],
        "from_level": from_level,
        "level": sub["level"],
        "promoted": promoted,
        "already_max": False,
        "checks_at_level": len(sub["checks"]),
        "remaining_requirements": remaining,
        "is_review": is_review,
        "map": rendered,
    }


def cmd_record_review_fail(args: argparse.Namespace) -> dict[str, Any]:
    state_path = Path(args.state)
    state = _load_state(state_path)
    sub = _resolve_subskill(state, args.subskill)

    state["turn"] = int(state.get("turn", 0)) + 1
    turn = state["turn"]
    ts = _now_iso()
    note = (args.note or "").strip()

    from_level = int(sub["level"])
    new_level = max(MIN_LEVEL, from_level - 1)
    sub["level"] = new_level
    sub["checks"] = []
    sub["last_assessed_turn"] = turn
    sub["review_count"] = int(sub.get("review_count", 0)) + 1
    if note:
        sub.setdefault("misconceptions", []).append({"turn": turn, "note": note, "ts": ts})

    state.setdefault("history", []).append({
        "turn": turn,
        "event": "review_fail",
        "subskill": sub["name"],
        "from_level": from_level,
        "to_level": new_level,
        "note": note,
        "ts": ts,
    })

    _save_state_file(state_path, state)
    rendered = render_skill_map(state)
    _write_map_out(Path(args.map_out) if args.map_out else None, state["topic"], rendered)
    return {
        "ok": True,
        "subskill": sub["name"],
        "from_level": from_level,
        "level": new_level,
        "checks_reset": True,
        "note": note,
        "map": rendered,
    }


def cmd_set_focus(args: argparse.Namespace) -> dict[str, Any]:
    state_path = Path(args.state)
    state = _load_state(state_path)
    sub = _resolve_subskill(state, args.subskill)
    state["current_focus"] = sub["name"]
    _save_state_file(state_path, state)
    rendered = render_skill_map(state)
    _write_map_out(Path(args.map_out) if args.map_out else None, state["topic"], rendered)
    return {
        "ok": True,
        "current_focus": sub["name"],
        "map": rendered,
    }


def cmd_render(args: argparse.Namespace) -> dict[str, Any]:
    state = _load_state(Path(args.state))
    rendered = render_skill_map(state)
    _write_map_out(Path(args.map_out) if args.map_out else None, state["topic"], rendered)
    total = sum(int(s.get("level", 0)) for s in state["subskills"])
    max_pts = MAX_LEVEL * len(state["subskills"])
    pct = round((100.0 * total) / max_pts) if max_pts > 0 else 0
    return {
        "ok": True,
        "topic": state["topic"],
        "overall_pct": pct,
        "current_focus": state.get("current_focus"),
        "map": rendered,
    }


def cmd_next_review(args: argparse.Namespace) -> dict[str, Any]:
    state = _load_state(Path(args.state))
    turn = int(state.get("turn", 0))
    focus = state.get("current_focus")

    candidates: list[tuple[tuple[int, int, int, int], dict[str, Any], int]] = []
    for idx, sub in enumerate(state["subskills"]):
        lvl = int(sub.get("level", 0))
        if lvl < 1 or sub["name"] == focus:
            continue
        last_turn = int(sub.get("last_assessed_turn", 0))
        staleness = max(0, turn - last_turn)
        rev_count = int(sub.get("review_count", 0))
        key = (-staleness, rev_count, lvl, idx)
        candidates.append((key, sub, staleness))

    if not candidates:
        return {
            "ok": True,
            "subskill": None,
            "reason": "no eligible non-focus subskill with level >= 1",
        }

    candidates.sort(key=lambda item: item[0])
    _, chosen, staleness = candidates[0]
    return {
        "ok": True,
        "subskill": chosen["name"],
        "level": chosen["level"],
        "staleness_turns": staleness,
        "review_count": int(chosen.get("review_count", 0)),
        "misconceptions": chosen.get("misconceptions", []),
    }


def build_portable_state(state: dict[str, Any]) -> dict[str, Any]:
    compact_subs: list[dict[str, Any]] = []
    for s in state["subskills"]:
        entry: dict[str, Any] = {
            "name": s["name"],
            "level": int(s.get("level", 0)),
            "last_assessed_turn": int(s.get("last_assessed_turn", 0)),
            "review_count": int(s.get("review_count", 0)),
        }
        if s.get("checks"):
            entry["checks"] = s["checks"]
        if s.get("misconceptions"):
            entry["misconceptions"] = s["misconceptions"]
        compact_subs.append(entry)

    payload: dict[str, Any] = {
        "schema": STATE_SCHEMA,
        "topic": state["topic"],
        "target": int(state.get("target", 4)),
        "current_focus": state.get("current_focus"),
        "turn": int(state.get("turn", 0)),
        "subskills": compact_subs,
    }
    if state.get("material_covered"):
        payload["material_covered"] = state["material_covered"]
    if state.get("notes"):
        payload["notes"] = state["notes"]
    return payload


def cmd_save_state(args: argparse.Namespace) -> dict[str, Any]:
    state = _load_state(Path(args.state))
    return build_portable_state(state)


def _extract_resume_payload(raw_text: str) -> dict[str, Any]:
    text = raw_text.strip()
    if text.lower().startswith("resume from:"):
        text = text.split(":", 1)[1].strip()
    fence = re.search(r"```(?:json)?\s*([\s\S]*?)```", text)
    if fence:
        text = fence.group(1).strip()
    obj = json.loads(text)
    if not isinstance(obj, dict) or "topic" not in obj or "subskills" not in obj:
        raise ValueError("Invalid saved state block: missing 'topic' or 'subskills'.")
    return obj


def cmd_resume(args: argparse.Namespace) -> dict[str, Any]:
    raw = sys.stdin.read() if args.input == "-" else Path(args.input).read_text(encoding="utf-8")
    obj = _extract_resume_payload(raw)

    target = int(obj.get("target", 4))
    if not (1 <= target <= MAX_LEVEL):
        raise ValueError(f"Invalid target level in resume state: {target}")

    normalized_subs: list[dict[str, Any]] = []
    for s in obj["subskills"]:
        lvl = int(s.get("level", 0))
        if not (MIN_LEVEL <= lvl <= MAX_LEVEL):
            raise ValueError(f"Invalid subskill level {lvl} for {s.get('name')!r}")
        normalized_subs.append({
            "name": str(s["name"]).strip(),
            "level": lvl,
            "checks": list(s.get("checks") or []),
            "last_assessed_turn": int(s.get("last_assessed_turn", 0)),
            "review_count": int(s.get("review_count", 0)),
            "misconceptions": list(s.get("misconceptions") or []),
        })
    if not normalized_subs:
        raise ValueError("Saved state contains zero subskills.")

    names = {s["name"] for s in normalized_subs}
    focus = obj.get("current_focus")
    if focus not in names:
        below = [s["name"] for s in normalized_subs if s["level"] < target]
        focus = below[0] if below else normalized_subs[0]["name"]

    restored: dict[str, Any] = {
        "schema": STATE_SCHEMA,
        "topic": str(obj["topic"]).strip(),
        "target": target,
        "current_focus": focus,
        "turn": int(obj.get("turn", 0)),
        "subskills": normalized_subs,
        "material_covered": list(obj.get("material_covered") or []),
        "notes": list(obj.get("notes") or []),
        "history": list(obj.get("history") or []) + [{"turn": int(obj.get("turn", 0)), "event": "resume", "ts": _now_iso()}],
    }

    state_path = Path(args.state)
    _save_state_file(state_path, restored)
    rendered = render_skill_map(restored)
    _write_map_out(Path(args.map_out) if args.map_out else None, restored["topic"], rendered)
    return {
        "ok": True,
        "event": "resume",
        "topic": restored["topic"],
        "target": target,
        "current_focus": focus,
        "map": rendered,
    }


def cmd_check_completion(args: argparse.Namespace) -> dict[str, Any]:
    state = _load_state(Path(args.state))
    target = int(state.get("target", 4))
    missing = [
        {"name": s["name"], "level": int(s["level"]), "target": target}
        for s in state["subskills"]
        if int(s["level"]) < target
    ]
    return {
        "ok": True,
        "complete": len(missing) == 0,
        "topic": state["topic"],
        "target": target,
        "missing": missing,
    }


# ---------------------------------------------------------------------------
# Workspace & Quiz Linting
# ---------------------------------------------------------------------------


class _HTMLQuizExtractor(HTMLParser):
    """Extract quiz choice groups, stylesheets, and source links from HTML."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.stack: list[tuple[str, dict[str, str]]] = []
        self.list_stack: list[dict[str, Any]] = []
        self.fieldset_stack: list[dict[str, Any]] = []
        self.current_item: dict[str, Any] | None = None
        self.in_script_json = False
        self.script_buf: list[str] = []

        self.choice_groups: list[tuple[str, list[str]]] = []
        self.json_blocks: list[str] = []
        self.stylesheets: list[str] = []
        self.links: list[str] = []

    def _attr(self, attrs: list[tuple[str, str | None]]) -> dict[str, str]:
        return {k.lower(): (v or "") for k, v in attrs}

    def _attr_sig(self, d: dict[str, str]) -> str:
        return " ".join([d.get("class", ""), d.get("id", ""), d.get("data-quiz", ""), d.get("role", "")])

    def _in_quiz_context(self) -> bool:
        return any(QUIZ_CONTAINER_RE.search(self._attr_sig(a)) for _, a in self.stack)

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        t = tag.lower()
        d = self._attr(attrs)
        self.stack.append((t, d))

        if t == "link" and "stylesheet" in d.get("rel", "").lower() and d.get("href"):
            self.stylesheets.append(d["href"])
        if t == "a" and d.get("href"):
            self.links.append(d["href"])

        if t == "script" and "json" in d.get("type", "").lower():
            self.in_script_json = True
            self.script_buf = []

        sig = self._attr_sig(d)
        if t in ("ul", "ol") and (LIST_QUIZ_RE.search(sig) or self._in_quiz_context()):
            self.list_stack.append({"tag": t, "label": sig.strip() or t, "items": []})
        elif t in ("fieldset", "form", "div") and QUIZ_CONTAINER_RE.search(sig):
            self.fieldset_stack.append({"tag": t, "label": sig.strip() or t, "items": []})

        if t == "li" and self.list_stack and self.current_item is None:
            self.current_item = {"owner": "list", "tag": "li", "buf": [], "depth": len(self.stack)}
        elif (
            t in ("label", "button")
            and self.fieldset_stack
            and self.current_item is None
            and (t == "label" or QUIZ_ITEM_RE.search(sig) or self._in_quiz_context())
        ):
            self.current_item = {"owner": "fieldset", "tag": t, "buf": [], "depth": len(self.stack)}
        elif t == "div" and self.fieldset_stack and self.current_item is None and QUIZ_ITEM_RE.search(sig):
            self.current_item = {"owner": "fieldset", "tag": "div", "buf": [], "depth": len(self.stack)}

    def handle_data(self, data: str) -> None:
        if self.in_script_json:
            self.script_buf.append(data)
        if self.current_item is not None:
            self.current_item["buf"].append(data)

    def handle_endtag(self, tag: str) -> None:
        t = tag.lower()
        if t == "script" and self.in_script_json:
            self.json_blocks.append("".join(self.script_buf))
            self.in_script_json = False
            self.script_buf = []

        if self.current_item is not None and t == self.current_item["tag"] and len(self.stack) == self.current_item["depth"]:
            text = " ".join("".join(self.current_item["buf"]).split())
            if self.current_item["owner"] == "list" and self.list_stack:
                self.list_stack[-1]["items"].append(text)
            elif self.current_item["owner"] == "fieldset" and self.fieldset_stack:
                self.fieldset_stack[-1]["items"].append(text)
            self.current_item = None

        if t in ("ul", "ol") and self.list_stack and self.list_stack[-1]["tag"] == t:
            grp = self.list_stack.pop()
            if len(grp["items"]) >= 2:
                self.choice_groups.append((grp["label"], grp["items"]))
        elif self.fieldset_stack and self.fieldset_stack[-1]["tag"] == t:
            grp = self.fieldset_stack.pop()
            if len(grp["items"]) >= 2:
                self.choice_groups.append((grp["label"], grp["items"]))

        if self.stack:
            self.stack.pop()


def _check_choice_balance(choices: list[str], file_label: str, context: str) -> list[dict[str, Any]]:
    violations: list[dict[str, Any]] = []
    cleaned = [" ".join(str(c).split()) for c in choices]
    if len(cleaned) < 2:
        return violations
    if any(not c for c in cleaned):
        violations.append({
            "file": file_label,
            "rule": "QUIZ_EMPTY_CHOICE",
            "message": f"{context}: empty quiz choice found.",
        })
        return violations

    word_counts = [len(c.split()) for c in cleaned]
    if any(w >= 3 for w in word_counts):
        lengths = [len(c) for c in cleaned]
        min_len = min(lengths)
        max_len = max(lengths)
        ratio = max_len / max(1, min_len)
        if ratio > 1.5:
            violations.append({
                "file": file_label,
                "rule": "QUIZ_CHOICE_IMBALANCE",
                "message": (
                    f"{context}: choice length ratio {ratio:.2f} > 1.5 "
                    f"(min={min_len}, max={max_len} chars). Keep choices equal in length."
                ),
            })
    return violations


def _extract_json_quiz_choices(node: Any, path_prefix: str = "$") -> list[tuple[str, list[str]]]:
    groups: list[tuple[str, list[str]]] = []
    if isinstance(node, dict):
        for key in ("choices", "options", "answers", "alternatives"):
            val = node.get(key)
            if isinstance(val, list) and len(val) >= 2:
                extracted: list[str] = []
                valid = True
                for item in val:
                    if isinstance(item, str):
                        extracted.append(item)
                    elif isinstance(item, dict):
                        txt = item.get("text") or item.get("label") or item.get("choice") or item.get("value")
                        if isinstance(txt, str):
                            extracted.append(txt)
                        else:
                            valid = False
                            break
                    else:
                        valid = False
                        break
                if valid and len(extracted) >= 2:
                    groups.append((f"{path_prefix}.{key}", extracted))
        for k, v in node.items():
            if isinstance(v, (dict, list)):
                groups.extend(_extract_json_quiz_choices(v, f"{path_prefix}.{k}"))
    elif isinstance(node, list):
        for idx, item in enumerate(node):
            if isinstance(item, (dict, list)):
                groups.extend(_extract_json_quiz_choices(item, f"{path_prefix}[{idx}]"))
    return groups


def _lint_resources(path: Path, rel: str) -> list[dict[str, Any]]:
    violations: list[dict[str, Any]] = []
    lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    in_fence = False
    i = 0
    while i < len(lines):
        line = lines[i]
        s = line.strip()
        if s.startswith("```"):
            in_fence = not in_fence
            i += 1
            continue
        if in_fence:
            i += 1
            continue

        if BARE_URL_RE.search(line):
            violations.append({
                "file": rel,
                "line": i + 1,
                "rule": "RESOURCES_BARE_URL",
                "message": "Use annotated markdown links `[title](url)` rather than bare URLs.",
            })

        if re.match(r"^\s*[-*+]\s+", line) and MD_LINK_RE.search(line):
            remainder = MD_LINK_RE.sub("", re.sub(r"^\s*[-*+]\s+", "", line)).strip(" -–—:;.,")
            note_words = len(re.findall(r"\w+", remainder))
            j = i + 1
            while j < len(lines):
                nxt = lines[j].strip()
                if not nxt or nxt.startswith("#") or re.match(r"^\s*[-*+]\s+", lines[j]):
                    break
                note_words += len(re.findall(r"\w+", nxt))
                j += 1
            if note_words < 3:
                violations.append({
                    "file": rel,
                    "line": i + 1,
                    "rule": "RESOURCES_UNANNOTATED_ENTRY",
                    "message": "Annotate every resource entry with what it covers and when to use it.",
                })
        i += 1
    return violations


def _lint_glossary(path: Path, rel: str) -> list[dict[str, Any]]:
    violations: list[dict[str, Any]] = []
    lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    in_terms = False
    has_terms_heading = False
    entries = 0

    i = 0
    while i < len(lines):
        line = lines[i]
        s = line.strip()
        if s.startswith("## "):
            in_terms = s[3:].strip().lower() == "terms"
            if in_terms:
                has_terms_heading = True
            i += 1
            continue
        if not in_terms or not s or s.startswith("#"):
            i += 1
            continue

        m = TERM_HEADER_RE.match(s)
        if m:
            entries += 1
            term_name = m.group(1).strip()
            inline_def = m.group(2).strip()
            def_lines: list[str] = [inline_def] if inline_def else []
            j = i + 1
            while j < len(lines):
                ns = lines[j].strip()
                if not ns or ns.startswith("#") or TERM_HEADER_RE.match(ns):
                    break
                am = AVOID_RE.match(ns)
                if am:
                    if not am.group(1).strip():
                        violations.append({
                            "file": rel,
                            "line": j + 1,
                            "rule": "GLOSSARY_EMPTY_AVOID",
                            "message": f"Term {term_name!r} has an empty `_Avoid_:` line.",
                        })
                else:
                    def_lines.append(ns)
                j += 1
            full_def = " ".join(def_lines).strip()
            if len(re.findall(r"\w+", full_def)) < 3:
                violations.append({
                    "file": rel,
                    "line": i + 1,
                    "rule": "GLOSSARY_SHORT_DEF",
                    "message": f"Term {term_name!r} needs a canonical 1-2 sentence definition (>= 3 words).",
                })
            sentence_count = len(re.findall(r"[.!?](?:\s|$)", full_def))
            if sentence_count > 3:
                violations.append({
                    "file": rel,
                    "line": i + 1,
                    "rule": "GLOSSARY_VERBOSE_DEF",
                    "message": f"Term {term_name!r} definition has {sentence_count} sentences; keep tight (1-2 sentences).",
                })
            i = j
            continue

        if not s.startswith("<!--"):
            violations.append({
                "file": rel,
                "line": i + 1,
                "rule": "GLOSSARY_NONCANONICAL_ENTRY",
                "message": "Use canonical `**Term**:` definition structure under `## Terms`.",
            })
        i += 1

    if not has_terms_heading or entries == 0:
        violations.append({
            "file": rel,
            "line": 1,
            "rule": "GLOSSARY_MISSING_TERMS",
            "message": "GLOSSARY.md must contain a `## Terms` section with at least one `**Term**:` entry.",
        })
    return violations


def _lint_mission(path: Path, rel: str) -> list[dict[str, Any]]:
    text = path.read_text(encoding="utf-8", errors="replace")
    lines = text.splitlines()
    violations: list[dict[str, Any]] = []
    if not re.search(r"^#\s+Mission:", text, re.M):
        violations.append({
            "file": rel,
            "line": 1,
            "rule": "MISSION_TITLE",
            "message": "MISSION.md should begin with `# Mission: {Topic}`.",
        })
    for heading in ("## Why", "## Success looks like"):
        if heading.lower() not in text.lower():
            violations.append({
                "file": rel,
                "line": 1,
                "rule": "MISSION_MISSING_SECTION",
                "message": f"MISSION.md missing required section `{heading}`.",
            })
    non_empty = [ln for ln in lines if ln.strip()]
    if len(non_empty) > 30:
        violations.append({
            "file": rel,
            "line": 31,
            "rule": "MISSION_TOO_LONG",
            "message": f"MISSION.md has {len(non_empty)} non-empty lines; keep under one screen (<= 30).",
        })
    m_succ = re.search(r"^##\s+Success looks like\s*$([\s\S]*?)(?:^##\s+|\Z)", text, re.M | re.I)
    if m_succ and not re.search(r"^\s*[-*+]\s+\S+", m_succ.group(1), re.M):
        violations.append({
            "file": rel,
            "line": 1,
            "rule": "MISSION_MEASURABLE_OUTCOME",
            "message": "`## Success looks like` needs at least one concrete bullet outcome.",
        })
    return violations


def _lint_learning_records(lr_dir: Path, base: Path) -> list[dict[str, Any]]:
    violations: list[dict[str, Any]] = []
    seen_nums: dict[str, str] = {}
    for fp in sorted(lr_dir.glob("*.md")):
        rel = fp.relative_to(base).as_posix()
        if not LR_FILENAME_RE.match(fp.name):
            violations.append({
                "file": rel,
                "line": 1,
                "rule": "LEARNING_RECORD_FILENAME",
                "message": "Learning record filename must match `NNNN-slug.md`.",
            })
        else:
            num = fp.name[:4]
            if num in seen_nums:
                violations.append({
                    "file": rel,
                    "line": 1,
                    "rule": "LEARNING_RECORD_DUPLICATE_NUM",
                    "message": f"Duplicate record prefix {num} (already used by {seen_nums[num]}).",
                })
            else:
                seen_nums[num] = fp.name
        text = fp.read_text(encoding="utf-8", errors="replace")
        body_lines = [ln.strip() for ln in text.splitlines() if ln.strip() and not ln.strip().startswith("#")]
        if not body_lines:
            violations.append({
                "file": rel,
                "line": 1,
                "rule": "LEARNING_RECORD_EMPTY",
                "message": "Learning record must contain demonstrated evidence beyond the title.",
            })
        for idx, line in enumerate(text.splitlines(), 1):
            m = re.match(r"^status:\s*(.+)$", line.strip(), re.I)
            if m and not LR_STATUS_RE.match(m.group(1).strip()):
                violations.append({
                    "file": rel,
                    "line": idx,
                    "rule": "LEARNING_RECORD_STATUS",
                    "message": "Status must be `active` or `superseded by LR-NNNN`.",
                })
    return violations


def lint_workspace(target: Path) -> dict[str, Any]:
    base = target.resolve()
    if not base.exists():
        raise FileNotFoundError(f"Workspace path not found: {target}")

    violations: list[dict[str, Any]] = []
    checked_files: list[str] = []

    res_path = base / "RESOURCES.md"
    if res_path.is_file():
        checked_files.append("RESOURCES.md")
        violations.extend(_lint_resources(res_path, "RESOURCES.md"))

    glo_path = base / "GLOSSARY.md"
    if glo_path.is_file():
        checked_files.append("GLOSSARY.md")
        violations.extend(_lint_glossary(glo_path, "GLOSSARY.md"))

    mis_path = base / "MISSION.md"
    if mis_path.is_file():
        checked_files.append("MISSION.md")
        violations.extend(_lint_mission(mis_path, "MISSION.md"))

    lr_dir = base / "learning-records"
    if lr_dir.is_dir():
        for fp in sorted(lr_dir.glob("*.md")):
            checked_files.append(fp.relative_to(base).as_posix())
        violations.extend(_lint_learning_records(lr_dir, base))

    has_assets = (base / "assets").is_dir()

    for fp in sorted(base.rglob("*")):
        if not fp.is_file():
            continue
        rel_parts = fp.relative_to(base).parts
        if any(part in IGNORED_LINT_DIRS for part in rel_parts[:-1]):
            continue
        rel = fp.relative_to(base).as_posix()
        suffix = fp.suffix.lower()

        if suffix == ".json" and fp.name != "study_state.json":
            checked_files.append(rel)
            try:
                data = json.loads(fp.read_text(encoding="utf-8"))
            except json.JSONDecodeError as exc:
                violations.append({"file": rel, "line": exc.lineno, "rule": "JSON_PARSE", "message": str(exc)})
                continue
            for ctx, choices in _extract_json_quiz_choices(data):
                violations.extend(_check_choice_balance(choices, rel, ctx))

        elif suffix in (".html", ".htm"):
            checked_files.append(rel)
            html_text = fp.read_text(encoding="utf-8", errors="replace")
            parser = _HTMLQuizExtractor()
            parser.feed(html_text)
            parser.close()
            for ctx, choices in parser.choice_groups:
                violations.extend(_check_choice_balance(choices, rel, ctx))
            for block_idx, raw_json in enumerate(parser.json_blocks, 1):
                try:
                    data = json.loads(raw_json)
                except json.JSONDecodeError:
                    continue
                for ctx, choices in _extract_json_quiz_choices(data, f"<script[{block_idx}]>"):
                    violations.extend(_check_choice_balance(choices, rel, ctx))

            if rel.startswith("lessons/"):
                if has_assets and not any("assets/" in href for href in parser.stylesheets):
                    violations.append({
                        "file": rel,
                        "line": 1,
                        "rule": "LESSON_SHARED_CSS",
                        "message": "Lesson HTML must link the shared stylesheet under `./assets/`.",
                    })
                if not any(href.startswith(("http://", "https://")) for href in parser.links) and "primary source" not in html_text.lower():
                    violations.append({
                        "file": rel,
                        "line": 1,
                        "rule": "LESSON_PRIMARY_SOURCE",
                        "message": "Lesson HTML must cite a primary source link or source reference.",
                    })

    return {
        "ok": True,
        "passed": len(violations) == 0,
        "workspace": str(base),
        "checked_files": checked_files,
        "violation_count": len(violations),
        "violations": violations,
    }


def cmd_lint_workspace(args: argparse.Namespace) -> dict[str, Any]:
    return lint_workspace(Path(args.dir))


def lint_socratic_turn(text: str) -> dict[str, Any]:
    """Validate single-question termination and zero-flattery on a tutoring turn."""
    stripped = text.strip()
    violations: list[dict[str, str]] = []

    flat = FLATTERY_RE.search(stripped)
    if flat:
        violations.append({
            "rule": "TURN_FLATTERY",
            "message": f"Remove flattery phrase {flat.group(0)!r}; keep feedback plain and direct.",
        })

    # Strip fenced code blocks and inline code before counting question marks
    prose = re.sub(r"```[\s\S]*?```", "", stripped)
    prose = re.sub(r"`[^`]*`", "", prose).strip()
    q_count = prose.count("?")
    if q_count == 0:
        violations.append({
            "rule": "TURN_NO_QUESTION",
            "message": "Tutoring turn must end with a single question.",
        })
    else:
        if q_count > 1:
            violations.append({
                "rule": "TURN_MULTIPLE_QUESTIONS",
                "message": f"Found {q_count} questions; ask ONE question per turn.",
            })
        tail = prose.rsplit("?", 1)[1].strip(" \"'`).")
        if tail:
            violations.append({
                "rule": "TURN_TRAILING_TEXT",
                "message": "End message immediately at the question mark with no trailing hints.",
            })

    return {
        "ok": True,
        "passed": len(violations) == 0,
        "question_count": q_count,
        "violation_count": len(violations),
        "violations": violations,
    }


def cmd_lint_turn(args: argparse.Namespace) -> dict[str, Any]:
    if args.text is not None:
        raw = args.text
    elif args.input == "-":
        raw = sys.stdin.read()
    else:
        raw = Path(args.input).read_text(encoding="utf-8")
    return lint_socratic_turn(raw)


def cmd_new_record(args: argparse.Namespace) -> dict[str, Any]:
    lr_dir = Path(args.dir) / "learning-records"
    lr_dir.mkdir(parents=True, exist_ok=True)
    max_num = 0
    for fp in lr_dir.glob("*.md"):
        m = re.match(r"^(\d{4})-", fp.name)
        if m:
            max_num = max(max_num, int(m.group(1)))
    next_num = max_num + 1
    slug = re.sub(r"[^a-z0-9]+", "-", args.title.strip().lower()).strip("-") or "note"
    filename = f"{next_num:04d}-{slug}.md"
    out_path = lr_dir / filename
    body = args.body.strip()
    if not body:
        raise ValueError("--body must be non-empty.")
    content = f"status: active\n\n# {args.title.strip()}\n\n{body}\n"
    out_path.write_text(content, encoding="utf-8")

    superseded_path = None
    if args.supersedes:
        target_prefix = f"{int(args.supersedes):04d}-"
        for fp in lr_dir.glob(f"{target_prefix}*.md"):
            old_txt = fp.read_text(encoding="utf-8")
            new_status = f"status: superseded by LR-{next_num:04d}"
            if re.match(r"^status:\s*.+$", old_txt, re.M | re.I):
                old_txt = re.sub(r"^status:\s*.+$", new_status, old_txt, count=1, flags=re.M | re.I)
            else:
                old_txt = f"{new_status}\n\n{old_txt}"
            fp.write_text(old_txt, encoding="utf-8")
            superseded_path = str(fp)

    return {
        "ok": True,
        "path": str(out_path),
        "record_id": f"LR-{next_num:04d}",
        "superseded": superseded_path,
    }


# ---------------------------------------------------------------------------
# CLI formatting & dispatch
# ---------------------------------------------------------------------------


def _print_human(command: str, res: dict[str, Any]) -> None:
    if command == "render":
        print(res["map"])
        return
    if command == "save-state":
        print(json.dumps(res, ensure_ascii=False, separators=(",", ":")))
        return
    if command in ("init", "resume", "set-focus"):
        print(res["map"])
        return
    if command == "record-check":
        if res.get("already_max"):
            print(f"{res['subskill']} is already at 5/5 (max).")
        elif res["promoted"]:
            print(f"PROMOTED {res['subskill']}: {res['from_level']}/5 -> {res['level']}/5")
        else:
            reqs = "; ".join(res["remaining_requirements"])
            print(f"CHECK RECORDED {res['subskill']} ({res['level']}/5, {res['checks_at_level']}/2 checks): remaining: {reqs}")
        print(res["map"])
        return
    if command == "record-review-fail":
        print(f"DEMOTED {res['subskill']}: {res['from_level']}/5 -> {res['level']}/5 (checks reset)")
        print(res["map"])
        return
    if command == "next-review":
        if res["subskill"] is None:
            print(res["reason"])
        else:
            print(
                f"NEXT REVIEW: {res['subskill']} (level {res['level']}/5, "
                f"staleness={res['staleness_turns']} turns, reviews={res['review_count']})"
            )
        return
    if command == "check-completion":
        if res["complete"]:
            print(f"COMPLETE: all subskills for {res['topic']!r} reached >= {res['target']}/5.")
        else:
            missing = ", ".join(f"{m['name']} ({m['level']}/{m['target']})" for m in res["missing"])
            print(f"INCOMPLETE: below target {res['target']}/5 -> {missing}")
        return
    if command in ("lint-workspace", "lint-turn"):
        if res["passed"]:
            extra = f"{len(res['checked_files'])} file(s) checked, " if "checked_files" in res else ""
            print(f"PASS ({extra}0 violations)")
        else:
            for v in res["violations"]:
                loc = f"{v['file']}:{v.get('line', 1)}" if "file" in v else "turn"
                print(f"FAIL {loc} [{v['rule']}] {v['message']}")
        return
    if command == "new-record":
        print(f"CREATED {res['record_id']} -> {res['path']}")
        return


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description="Study skill state machine & workspace linter.")
    sub = p.add_subparsers(dest="command", required=True)

    sp_init = sub.add_parser("init", help="Initialize a study skill map.")
    sp_init.add_argument("--topic", required=True)
    sp_init.add_argument("--subskills", required=True, help="Comma-separated subskill names.")
    sp_init.add_argument("--target", type=int, default=4, help="Target mastery level (1-5, default 4).")
    sp_init.add_argument("--levels", default=None, help="Optional initial levels, e.g. 'a:2,b:0'.")
    sp_init.add_argument("--focus", default=None, help="Optional starting focus subskill.")
    sp_init.add_argument("--state", default=str(DEFAULT_STATE_PATH))
    sp_init.add_argument("--map-out", default=None)
    sp_init.add_argument("--json", action="store_true")

    sp_chk = sub.add_parser("record-check", help="Record an independent mastery check.")
    sp_chk.add_argument("--subskill", required=True)
    sp_chk.add_argument("--unprompted", action="store_true")
    sp_chk.add_argument("--adversarial", action="store_true")
    sp_chk.add_argument("--teach-back", action="store_true")
    sp_chk.add_argument("--note", default="")
    sp_chk.add_argument("--state", default=str(DEFAULT_STATE_PATH))
    sp_chk.add_argument("--map-out", default=None)
    sp_chk.add_argument("--json", action="store_true")

    sp_fail = sub.add_parser("record-review-fail", help="Demote a subskill after failed spaced review.")
    sp_fail.add_argument("--subskill", required=True)
    sp_fail.add_argument("--note", default="")
    sp_fail.add_argument("--state", default=str(DEFAULT_STATE_PATH))
    sp_fail.add_argument("--map-out", default=None)
    sp_fail.add_argument("--json", action="store_true")

    sp_foc = sub.add_parser("set-focus", help="Set the current focus subskill.")
    sp_foc.add_argument("--subskill", required=True)
    sp_foc.add_argument("--state", default=str(DEFAULT_STATE_PATH))
    sp_foc.add_argument("--map-out", default=None)
    sp_foc.add_argument("--json", action="store_true")

    sp_ren = sub.add_parser("render", help="Render the Jane Street ASCII skill map.")
    sp_ren.add_argument("--state", default=str(DEFAULT_STATE_PATH))
    sp_ren.add_argument("--map-out", default=None)
    sp_ren.add_argument("--json", action="store_true")

    sp_rev = sub.add_parser("next-review", help="Select the best non-focus subskill for spaced review.")
    sp_rev.add_argument("--state", default=str(DEFAULT_STATE_PATH))
    sp_rev.add_argument("--json", action="store_true")

    sp_save = sub.add_parser("save-state", help="Export compact portable state JSON.")
    sp_save.add_argument("--state", default=str(DEFAULT_STATE_PATH))
    sp_save.add_argument("--json", action="store_true")

    sp_res = sub.add_parser("resume", help="Restore study state from saved JSON or stdin ('-').")
    sp_res.add_argument("--input", required=True, help="Input file path or '-' for stdin.")
    sp_res.add_argument("--state", default=str(DEFAULT_STATE_PATH))
    sp_res.add_argument("--map-out", default=None)
    sp_res.add_argument("--json", action="store_true")

    sp_cmp = sub.add_parser("check-completion", help="Exit 0 only if all subskills reached target.")
    sp_cmp.add_argument("--state", default=str(DEFAULT_STATE_PATH))
    sp_cmp.add_argument("--json", action="store_true")

    sp_lint = sub.add_parser("lint-workspace", help="Validate workspace files and quiz choices.")
    sp_lint.add_argument("dir", nargs="?", default=".")
    sp_lint.add_argument("--json", action="store_true")

    sp_turn = sub.add_parser("lint-turn", help="Validate Socratic turn: 1 question, no trailing hints, zero flattery.")
    sp_turn.add_argument("--text", default=None)
    sp_turn.add_argument("--input", default="-")
    sp_turn.add_argument("--json", action="store_true")

    sp_rec = sub.add_parser("new-record", help="Create next sequential learning-records/NNNN-slug.md.")
    sp_rec.add_argument("--dir", default=".")
    sp_rec.add_argument("--title", required=True)
    sp_rec.add_argument("--body", required=True)
    sp_rec.add_argument("--supersedes", type=int, default=None, help="Optional NNNN number to mark superseded.")
    sp_rec.add_argument("--json", action="store_true")

    return p


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    dispatch = {
        "init": cmd_init,
        "record-check": cmd_record_check,
        "record-review-fail": cmd_record_review_fail,
        "set-focus": cmd_set_focus,
        "render": cmd_render,
        "next-review": cmd_next_review,
        "save-state": cmd_save_state,
        "resume": cmd_resume,
        "check-completion": cmd_check_completion,
        "lint-workspace": cmd_lint_workspace,
        "lint-turn": cmd_lint_turn,
        "new-record": cmd_new_record,
    }
    try:
        res = dispatch[args.command](args)
    except (FileNotFoundError, ValueError, json.JSONDecodeError) as exc:
        if getattr(args, "json", False):
            print(json.dumps({"ok": False, "error": str(exc)}))
        else:
            print(f"ERROR: {exc}", file=sys.stderr)
        return 2

    if getattr(args, "json", False):
        print(json.dumps(res, indent=2, ensure_ascii=False))
    else:
        _print_human(args.command, res)

    if args.command == "check-completion":
        return 0 if res["complete"] else 1
    if args.command in ("lint-workspace", "lint-turn"):
        return 0 if res["passed"] else 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
