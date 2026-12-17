from __future__ import annotations

import os
import re
import shutil
import sqlite3
import subprocess
import sys
from collections import Counter
from contextlib import closing
from pathlib import Path
from typing import Any

import rex_canvas_views as views
from rex_canvas_views import (
    MAX_INPUT_BYTES, MAX_TABLE_ROWS, Node, _clean_multi, _clean_single,
    apply_theme, load_json_input_arg, parse_strict_json,
)

_bound_views: Any = None


def _views() -> Any:
    return _bound_views or sys.modules.get("rex_canvas_views") or views

TASKS_DB = Path.home() / "dev/workshop/data/db/todo.db"
TASK_SCOPES = ("all", "work", "personal")
TASK_LANES = ("my_hands", "approve_review", "blocked", "queued", "agents_active")


def resolve_tasks_cli(cli: str | Path | None = None) -> str | None:
    for override in (cli, os.environ.get("TASKS_CLI")):
        if override:
            candidate = Path(override).expanduser()
            if candidate.is_file() and os.access(candidate, os.X_OK):
                return str(candidate.absolute())
            if resolved := shutil.which(str(override)):
                return resolved
    return shutil.which(str(Path.home() / ".local/bin/tasks-cli")) or shutil.which("tasks-cli")


_TASK_TABLE_QUERIES = {
    "projects": "SELECT * FROM projects",
    "connectors": "SELECT * FROM connectors",
    "gate_events": "SELECT * FROM gate_events",
}


def _snapshot_rows(db: sqlite3.Connection, tables: set[str], table: str, scope: str) -> list[Node]:
    if table not in tables:
        return []
    query = _TASK_TABLE_QUERIES[table]
    params: tuple[str, ...] = ()
    if table == "gate_events":
        columns = {r[1] for r in db.execute("PRAGMA table_info(gate_events)")}
        if "created_at" in columns:
            query += " WHERE date(created_at,'localtime') = date('now','localtime')"
        if scope != "all" and "task_id" in columns:
            query += " AND" if "created_at" in columns else " WHERE"
            query += " task_id IN (SELECT id FROM tasks WHERE scope=?)"
            params = (scope,)
    return [dict(r) for r in db.execute(query, params)]


def _board_snapshot(db: sqlite3.Connection, scope: str) -> tuple[Node, Counter, Counter]:
    data: dict[str, Any] = {lane: [] for lane in TASK_LANES}
    task_columns = {r[1] for r in db.execute("PRAGMA table_info(tasks)")}
    query = "SELECT * FROM tasks WHERE lane NOT IN ('done', 'dropped') AND (?='all' OR scope=?)"
    if "priority" in task_columns:
        query += " ORDER BY priority, id"
    noise: Counter[str] = Counter()
    counts: Counter[tuple[Any, str]] = Counter()
    for record in db.execute(query, (scope, scope)):
        task = dict(record)
        lane, status = task.get("lane"), task.get("status")
        if status in ("done", "dropped", "snoozed"):
            continue
        if lane == "noise_filtered":
            noise[task.get("filter_category") or "Other"] += 1
            continue
        if status == "blocked":
            lane = "blocked"
        elif lane == "agents_handling":
            lane = "agents_active"
        if lane in TASK_LANES:
            data[lane].append(task)
            counts[task.get("project_id"), lane] += 1
    if "completed_at" in task_columns:
        data["wins_today"] = db.execute(
            "SELECT count(*) FROM tasks WHERE lane='done' AND date(completed_at,'localtime')"
            " = date('now','localtime') AND (?='all' OR scope=?)",
            (scope, scope),
        ).fetchone()[0]
    return data, counts, noise


def _tasks_sqlite(path: Path, scope: str) -> dict[str, Any]:
    if not path.is_file():
        return {"note": "No Tasks database yet."}
    # Use a read-only URI so opening a board can never create or migrate the database.
    sqlite = getattr(_views(), "sqlite3", sqlite3)
    with closing(sqlite.connect(path.resolve().as_uri() + "?mode=ro", uri=True, timeout=2)) as db:
        db.row_factory = sqlite.Row
        db.execute("BEGIN")
        if db.execute("PRAGMA user_version").fetchone()[0] < 2:
            return {"note": "Waiting for the Tasks V2 database."}
        tables = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}

        data, counts, noise = _board_snapshot(db, scope)
        data["projects"] = _snapshot_rows(db, tables, "projects", scope)
        for project in data["projects"]:
            for key, lane in (
                ("hands", "my_hands"),
                ("approve", "approve_review"),
                ("agents", "agents_active"),
                ("blocked", "blocked"),
            ):
                project[key + "_count"] = counts[project["id"], lane]
        data["gate"] = {
            "connectors": _snapshot_rows(db, tables, "connectors", scope),
            "promoted_today": [
                event
                for event in _snapshot_rows(db, tables, "gate_events", scope)
                if not event.get("undone") and event.get("to_lane") in (*TASK_LANES, "agents_handling")
            ],
            "noise_categories": dict(noise),
        }
        return data


def _tasks_from_cli(binary: str, db: str | Path | None, scope: str) -> Node:
    db_args = ["--db", str(Path(db).expanduser().absolute())] if db else []

    def request(*args: str) -> dict[str, Any]:
        code, out, err = _views()._run_cmd([binary, *args, "--json", *db_args], timeout=6)
        if code or len(out.encode()) > MAX_INPUT_BYTES:
            raise ValueError(_clean_single(err, 256) or "Tasks snapshot unavailable")
        result = parse_strict_json(out)
        if not isinstance(result, dict):
            raise ValueError("Expected a Tasks JSON object")
        return result

    try:
        data = request("board", "--scope", scope)
    except (ValueError, OSError, subprocess.TimeoutExpired):
        data = {"note": "Tasks board unavailable. Check tasks-cli and the database."}
    else:
        try:
            data["gate"] = request("gate", "status")
        except (ValueError, OSError, subprocess.TimeoutExpired):
            pass  # Older CLIs only include gate_summary on the board.
    return data


def load_tasks_data(
    *, db: str | Path | None = None, cli: str | Path | None = None, scope: str = "all", input_arg: str | None = None
) -> dict[str, Any]:
    if scope not in TASK_SCOPES:
        raise ValueError("Invalid Tasks scope")
    if input_arg is not None:
        data = load_json_input_arg(input_arg, sys.stdin.isatty(), sys.stdin.read)
    elif binary := _views().resolve_tasks_cli(cli):
        data = _tasks_from_cli(binary, db, scope)
    else:
        try:
            data = _tasks_sqlite(Path(db or _views().TASKS_DB).expanduser(), scope)
        except sqlite3.Error:
            data = {"note": "Tasks database unavailable. Try again shortly."}

    if not isinstance(data, dict):
        raise ValueError("Expected a Tasks board JSON object")
    data["scope"] = scope
    for lane in (*TASK_LANES, "projects"):
        data[lane] = _task_rows(data.get(lane), scope)
    return data


def _task_rows(raw: Any, scope: str = "all") -> list[dict[str, Any]]:
    if not isinstance(raw, list):
        return []
    return [r for r in raw if isinstance(r, dict) and (scope == "all" or r.get("scope") == scope)]


def _task_count(value: Any, default: int = 0) -> int:
    return value if type(value) is int and 0 <= value <= 2**53 - 1 else default


def _task_text(raw: Any, *, multi: bool = False) -> str:
    text = _clean_multi(raw, 65536) if multi else _clean_single(raw)
    return text.replace("\u2014", "-")


def _task_table(key: str, title: str, columns: list[str], rows: list[dict[str, Any]]) -> dict[str, Any]:
    return {"type": "table", "id": key, "title": title, "columns": columns, "rows": rows}


def _promoted_table(gate: Node, scope: str) -> Node:
    today = gate.get("promoted_today")
    events = today if isinstance(today, list) else gate.get("promoted", gate.get("gate_events"))
    eligible_events = [
        e for e in _task_rows(events)
        if not e.get("undone") and (not e.get("scope") or scope in ("all", e["scope"]))
    ]
    promoted = [
        {
            "route": _task_text(e.get("source_type") or e.get("source")).upper()
            + " -> "
            + _task_text(e.get("to_lane") or e.get("lane")).replace("_", " ").upper(),
            "title": _task_text(e.get("title")),
            "scope": _task_text(e.get("scope")),
        }
        for e in eligible_events[:MAX_TABLE_ROWS]
    ]
    count = _task_count(today, len(eligible_events))
    return _task_table("promoted", f"PROMOTED TODAY ({count})", ["route", "title"], promoted)


def _noise_table(gate: Node) -> Node:
    categories = gate.get("noise_categories", gate.get("noise", []))
    if isinstance(categories, dict):
        categories = [{"category": key, "count": n} for key, n in categories.items()]
    category_rows = _task_rows(categories)
    noise = [
        {
            "category": _task_text(c.get("category") or c.get("filter_category") or c.get("name")),
            "count": _task_count(c.get("count")),
        }
        for c in category_rows[:MAX_TABLE_ROWS]
    ]
    total = _task_count(gate.get("noise_count"), sum(_task_count(c.get("count")) for c in category_rows))
    ttl = _task_count(gate.get("ttl_days"), 14)
    return _task_table("noise", f"AUTO-FILTERED NOISE ({total}) | TTL {ttl}d", ["category", "count"], noise)


def _gate_tables(data: dict[str, Any]) -> list[dict[str, Any]]:
    gate = {}
    for source in (data, data.get("gate_summary"), data.get("gate")):
        if isinstance(source, dict):
            gate.update(source)
    connectors = [
        {
            "label": _task_text(c.get("label") or c.get("id") or c.get("source_type")),
            "status": _task_text(c.get("status") or "unknown").upper(),
            "detail": _task_text(c.get("detail")),
        }
        for c in _task_rows(gate.get("connectors"))[:MAX_TABLE_ROWS]
    ]
    return [
        _task_table("connectors", "CONNECTORS", ["label", "status", "detail"], connectors),
        _promoted_table(gate, data.get("scope", "all")),
        _noise_table(gate),
    ]


def _project_rows(data: Node, scope: str) -> tuple[list[Node], dict[str, str]]:
    projects = []
    names = {}
    for project in _task_rows(data.get("projects"), scope):
        if project.get("status") in ("paused", "done"):
            continue
        project_id = _task_text(project.get("id"))
        name = _task_text(project.get("name"))
        if project_id:
            names[project_id] = name
        if len(projects) >= MAX_TABLE_ROWS:
            continue
        row = {"id": project_id, "name": name}
        row.update({k: _task_text(project.get(k)) for k in ("scope", "status", "due_label")})
        pct = min(100, _task_count(project.get("progress_pct")))
        hands, approvals, agents = (_task_count(project.get(k + "_count")) for k in ("hands", "approve", "agents"))
        row["progress"] = "[" + "■" * (pct // 10) + "_" * (10 - pct // 10) + f"] {pct}%"
        row["counts"] = f"{hands} Hands | {approvals} Approve | {agents} Agent{'s' if agents != 1 else ''}"
        projects.append(row)
    return projects, names


def _receipt(task: Node) -> str:
    badges = task.get("proof_badges") or task.get("proof_badges_json")
    if isinstance(badges, str):
        try:
            badges = parse_strict_json(badges)
        except ValueError:
            badges = []
    proof = [_task_text(b) for b in badges if isinstance(b, str) and b] if isinstance(badges, list) else []
    summary = _task_text(task.get("proof_summary"))
    if re.search(r"\bPASS\b", summary) and not re.search(r"\bFAIL(?:ED)?\b", summary):
        summary = "[PASS] " + summary.removeprefix("[PASS] ")
    return "\n".join(f"[PASS] {b.removeprefix('[PASS] ')}" for b in proof[:100]) or summary


def _board_item(task: Node, lane: str, names: dict[str, str]) -> Node:
    task_id = _task_count(task.get("id"))
    if not task_id:
        raise ValueError("Task id must be a positive safe integer")
    item: dict[str, Any] = {
        k: _task_text(task.get(k))
        for k in (
            "title",
            "scope",
            "source_type",
            "due_label",
            "claimed_by",
            "blocked_host",
        )
    }
    item["id"] = task_id
    item["urgent"] = bool(task.get("urgent")) or item["due_label"].upper() == "TODAY"
    item["source"] = _task_text(task.get("source_url") or task.get("source_channel") or item["source_type"])
    item["excerpt"] = _task_text(task.get("source_excerpt") or task.get("description"), multi=True)
    pid = _task_text(task.get("project_id"))
    item["project"] = _task_text(task.get("project_name") or names.get(pid, pid))
    if lane == "approve_review":
        item["receipt"] = _receipt(task)
        item["diff_snippet"] = _task_text(task.get("diff_snippet"), multi=True)
        item["reply_draft"] = _task_text(task.get("reply_draft"), multi=True)
    if lane == "blocked":
        item["blocked_reason"] = _task_text(task.get("blocked_reason"), multi=True)
    return item


def build_tasks_spec(data: dict[str, Any], *, theme: str | None = None) -> dict[str, Any]:
    scope = data.get("scope", "all")
    if scope not in TASK_SCOPES:
        raise ValueError("Invalid Tasks scope")
    projects, names = _project_rows(data, scope)
    board = []
    for lane, label in (("my_hands", "MY HANDS"), ("approve_review", "APPROVE"), ("blocked", "BLOCKED")):
        tasks = _task_rows(data.get(lane), scope)
        rows = [_board_item(task, lane, names) for task in tasks[:MAX_TABLE_ROWS]]
        n = len(tasks)
        title = f"{label} ({n})"
        if lane == "my_hands":
            title = f"{label} ({n}/5) [" + "■" * min(n, 5) + "_" * max(0, 5 - n) + "]"
        board.append(_task_table(lane, title, ["title", "source_type", "due_label"], rows))
    return apply_theme(
        {
            "view": "tasks",
            "title": "REX-CANVAS // TASKS",
            "subtitle": _task_text(data.get("note")),
            "initial_form": {"scope": scope, "wins_today": _task_count(data.get("wins_today"))},
            "tabs": [
                {"id": "board", "label": "Board", "body": board},
                {
                    "id": "projects",
                    "label": "Projects",
                    "body": [
                        _task_table("projects", "PROJECTS", ["name", "scope", "status", "progress", "counts"], projects)
                    ],
                },
                {"id": "gate", "label": "Gate", "body": _gate_tables(data)},
            ],
            "footer": "[j/k] move  [x] done  [a] approve  [h] hand to agent  [c] copy  [p] projects  [g] gate",
        },
        theme or "slate",
    )
