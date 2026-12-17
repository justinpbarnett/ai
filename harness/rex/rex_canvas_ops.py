from __future__ import annotations

import math
import re
import sys
from collections import Counter
from heapq import nsmallest
from pathlib import Path
from typing import Any

import rex_canvas_views as views
from rex_canvas_views import (
    MAX_INPUT_BYTES, MAX_SPEC_ITEMS, MAX_TABLE_ROWS, SEVERITY_ORDER, SEVERITY_SHORT, STATE_PRIORITY,
    Node, _bus_button, _button, _card, _clean_multi, _clean_single, _clip, _column, _kpi,
    _neutralize_templates, _resolve_companion_bin, _row, _safe_calc_ident, _safe_id,
    _tab, _table, _text, _width, apply_theme, parse_strict_json, validate_agent_name,
)

_bound_views: Any = None


def _views() -> Any:
    return _bound_views or sys.modules.get("rex_canvas_views") or views


def _first(data: Node, *keys: str, default: Any = "") -> Any:
    return next((data[k] for k in keys if data.get(k)), default)


def _items(view: str, key: str, values: Any) -> list[Any]:
    if not isinstance(values, list) or not values:
        raise ValueError(f"{view} input requires a non-empty '{key}' array.")
    if len(values) > MAX_SPEC_ITEMS:
        raise ValueError(f"{view} input exceeds max {key} limit ({MAX_SPEC_ITEMS}).")
    return values


def _deck(cfg: Node, view: str, heading: tuple[str, str, str], form: Node, **content: Any) -> Node:
    to, title, subtitle = heading
    tone = str(content.pop("tone", "accent"))
    canvas_id = content.pop("canvas_id", None)
    return apply_theme({
        "title": _clean_single(cfg.get("title") or title, 256) or title,
        "canvas_id": canvas_id or _safe_id(str(cfg.get("title") or view), view),
        "view": view, **({"comments_to": to} if to != "chief" else {}),
        "subtitle": _clean_single(cfg.get("subtitle") or subtitle, 256),
        "badge": {"text": view.upper(), "tone": tone}, "initial_form": form, **content,
    }, cfg.get("theme"))


def _approval(raw: Any, idx: int) -> tuple[Node, Node]:
    if not isinstance(raw, dict):
        raise ValueError(f"approve item[{idx}] must be an object.")
    fallback = f"item-{idx + 1}"
    item_id = _safe_id(str(raw.get("id") or fallback), fallback)
    field = f"approve_{idx + 1}_{_safe_calc_ident(item_id, 'item')}"
    title = _clean_single(_first(raw, "title", "name", "summary", default=item_id), 512) or item_id
    risk = _clean_single(_first(raw, "risk", "severity", default="medium"), 32).lower()
    tag = SEVERITY_SHORT.get(risk, risk.upper()[:4] or "MED")
    preview = _clean_multi(_first(raw, "preview", "description", "body", "diff", default=title), 16384)
    target = _clean_single(_first(raw, "target", "repo", "scope", default="-"), 256) or "-"
    row = {"id": item_id, "title": title, "risk": tag, "target": target, "preview": preview}
    toggle = {"type": "toggle", "name": field, "label": f"[{tag}] {_clip(title, 64)}",
              "default_value": bool(raw.get("approved", raw.get("approve", True)))}
    return row, toggle


def _approval_actions(rows: list[Node], fields: list[str], to: str) -> Node:
    lines = [
        f"- {r['id']} [{r['risk']}] {_neutralize_templates(r['title'])}: approved={{{{form.{field}}}}}"
        for r, field in zip(rows, fields, strict=True)
    ]
    return _row(
        _bus_button("Run Approved -> Chief", "success", to, "done",
                    summary=f"BATCH APPROVE ({len(rows)} items) {{{{form.batch_note}}}}",
                    body="Batch sign-off decisions:\n" + "\n".join(lines) + "\nNote: {{form.batch_note}}"),
        _button("All ON", {"type": "set_form", "values": dict.fromkeys(fields, True)}, tone="info"),
        _button("All OFF", {"type": "set_form", "values": dict.fromkeys(fields, False)}, tone="neutral"),
    )


def _queue_metrics(rows: list[Node], fields: list[str], to: str) -> Node:
    high = sum(r["risk"] in {"CRIT", "HIGH"} for r in rows)
    calc = " + ".join(f"(form.{name} ? 1 : 0)" for name in fields)
    return _row(
        _kpi("Queue", len(rows), f"-> {to}", "info", interpolate=False),
        {"type": "kpi", "label": "Approved", "calc": calc, "format": "number", "tone": "success"},
        _kpi("High Risk", high, "needs care" if high else "standard", "warning" if high else "neutral"),
        _kpi("Deck", "BATCH", "sign-off", "accent"),
    )


def build_approve_spec(raw_input: Any) -> Node:
    cfg = {"items": raw_input} if isinstance(raw_input, list) else raw_input
    if not isinstance(cfg, dict):
        raise ValueError("approve input must be a JSON object or array of sign-off items.")
    items = _items("approve", "items", _first(cfg, "items", "queue"))
    to = validate_agent_name(cfg.get("to"))
    rows, toggles = [], []
    form = {"batch_note": _clean_multi(cfg.get("note") or "", 4096)}
    for idx, raw in enumerate(items):
        row, toggle = _approval(raw, idx)
        rows.append(row)
        toggles.append(toggle)
        form[toggle["name"]] = toggle["default_value"]
    fields = [t["name"] for t in toggles]
    target = _text("Target: {{selected.queue.target}}", dim=True)
    body = [
        _queue_metrics(rows, fields, to),
        _table("queue", f"Sign-off Queue ({len(rows)})", [
            _column("id", "ID", width=_width(rows, "id", 8, 14)), _column("title", "Item"),
            _column("risk", "Risk", width=5), _column("target", "Target", width=_width(rows, "target", 10, 18), hide_narrow=True),
        ], rows, 10),
        _card("Selected Preview", [_text("{{selected.queue.title}} [{{selected.queue.risk}}]", bold=True),
                                   target, _text("{{selected.queue.preview}}")], tone="info"),
        _card("Approve / Skip Toggles", toggles, tone="accent", gap=0),
        {"type": "input", "name": "batch_note", "label": "Batch Note", "placeholder": "Optional sign-off note..."},
        _approval_actions(rows, fields, to),
    ]
    preview = _card("{{selected.queue.id}} · {{selected.queue.risk}}", [
        _text("{{selected.queue.title}}", bold=True), target.copy(), {"type": "markdown", "content": "{{selected.queue.preview}}"},
    ], tone="info", gap=1)
    return _deck(cfg, "approve", (to, "Batch Sign-off", f"{len(rows)} pending decisions"), form,
                 tabs=[_tab("queue", "Queue", body, len(rows)), _tab("preview", "Preview", [preview])])


def _fleet_query(cmd: list[str], source: str, warnings: list[str], timeout: int = 12) -> list[Node]:
    rc, out, err = _views()._run_cmd(cmd, timeout=timeout)
    if len(out.encode("utf-8", errors="replace")) > MAX_INPUT_BYTES:
        warning = f"Output from {source} exceeds {MAX_INPUT_BYTES} byte limit"
    elif rc:
        warning = err.strip() or out.strip() or f"{source} exited {rc}"
    else:
        try:
            parsed = parse_strict_json(out)
            if not isinstance(parsed, list):
                raise ValueError("expected a list")
            return [item for item in parsed if isinstance(item, dict)]
        except ValueError as exc:
            warning = f"Invalid JSON from {source}: {exc}"
    warnings.append(_neutralize_templates(_clean_single(warning, 512)))
    return []


def load_fleet_data(script_dir: Path, *, host: str | None = None) -> dict[str, Any]:
    spawn_bin = _resolve_companion_bin("rex-spawn-track", "REX_SPAWN_TRACK_BIN", script_dir)
    bus_bin = _resolve_companion_bin("rex-bus", "REX_BUS_BIN", script_dir)

    status_cmd = [spawn_bin, "--status", "--json"]
    if host is not None:
        clean_host = _clean_single(host, 128).strip()
        if not clean_host or clean_host.startswith("-") or re.search(r"\s", clean_host):
            raise ValueError(f"Invalid --host '{host}'")
        status_cmd.append(f"--host={clean_host}")
    warnings = []
    panes = _fleet_query(status_cmd, "rex-spawn-track", warnings, timeout=15)
    inbox = _fleet_query([bus_bin, "inbox", "--for", "chief", "--unread", "--json"], "rex-bus inbox", warnings)
    sessions = _fleet_query([bus_bin, "who", "--json"], "rex-bus who", warnings)
    chat = _fleet_query([bus_bin, "tail", "--limit", "20", "--json"], "rex-bus tail", warnings)
    return {"panes": panes, "inbox": inbox, "sessions": sessions, "chat": chat, "warning": next(filter(bool, warnings), "")}


def _fleet_text(value: Any, limit: int = 128) -> str:
    return _neutralize_templates(_clean_single(value, limit)) or "-"


def _fleet_names(values: Any) -> str:
    if isinstance(values, list):
        # Bus mentions carry token metadata, while aliases are plain strings.
        values = ", ".join(str(v.get("token") or "") if isinstance(v, dict) else str(v) for v in values)
    return _fleet_text(values, 512)


def _pane_rows(panes: list[Node]) -> list[Node]:
    panes_sorted = nsmallest(MAX_TABLE_ROWS, panes, key=lambda p: (
        STATE_PRIORITY.get(_clean_single(p.get("state") or "", 24).lower(), 9),
        _clean_single(p.get("session") or "", 128), _clean_single(p.get("window") or "", 128),
    ))

    return [
        {
            "window": _fleet_text(p.get("window") or p.get("block") or p.get("block_id")),
            "state": _fleet_text(p.get("state") or "idle", 24).lower(),
            "app": _fleet_text(p.get("app") or p.get("foreground"), 64),
            "block_id": _fleet_text(p.get("block_id")),
            "host": _fleet_text(p.get("host") or "local", 64),
            "session": _fleet_text(p.get("session")),
            "msg": _fleet_text(p.get("msg") or p.get("title"), 1024),
        }
        for p in panes_sorted
    ]


def _panes_tab(panes: list[Node], metrics: Node, warning: str) -> Node:
    rows = _pane_rows(panes)
    actions = []
    if rows:
        actions.append(_bus_button(
            "Peek Selected -> Chief", "accent", "chief", "info", task_id="{{selected.panes.window}}",
            summary="Peek pane {{selected.panes.window}} ({{selected.panes.block_id}})",
            body="Host: {{selected.panes.host}}\nSession: {{selected.panes.session}}\nState: {{selected.panes.state}}\n"
                 "App: {{selected.panes.app}}\nMsg: {{selected.panes.msg}}",
        ))
    actions.append(_button("Refresh", {"type": "reload"}, tone="neutral"))
    selected = "{{selected.panes.host}} {{selected.panes.session}}/{{selected.panes.window}} [{{selected.panes.state}}]"
    return _tab("panes", "Panes", [
        metrics,
        _table("panes", f"Live Panes ({len(panes)})", [
            _column("window", "Pane"), _column("state", "State", width=7),
            _column("app", "App", width=_width(rows, "app", 7, 14)), _column("session", "Session", hide_narrow=True),
        ], rows),
        _card("Selected Pane", [
            _text(selected if rows else "No live panes found", bold=True),
            _text("Block: {{selected.panes.block_id}}" if rows else (warning or "Waiting for panes"), dim=True),
            _text("{{selected.panes.msg}}" if rows else ""),
        ], tone="info"),
        _row(*actions),
    ], len(panes))


def _inbox_tab(inbox: list[Node]) -> Node:
    rows = [
        {
            "id": _fleet_text(m.get("id"), 32),
            "from_agent": _fleet_text(m.get("from_agent"), 64),
            "state": _fleet_text(m.get("state") or "info", 24),
            "summary": _fleet_text(m.get("summary"), 512),
            "ts": _fleet_text(m.get("ts"), 64),
            "needs_decision": _fleet_text(m.get("needs_decision"), 512),
        }
        for m in inbox[:MAX_TABLE_ROWS]
    ]

    body = [
        _table("inbox", f"Chief Unread ({len(inbox)})", [
            _column("from_agent", "From", width=10), _column("state", "St", width=6), _column("summary", "Summary"),
        ], rows),
        _card("Selected Message", [
            _text("#{{selected.inbox.id}} from {{selected.inbox.from_agent}} [{{selected.inbox.state}}]" if rows else "Inbox clear", bold=True),
            _text("{{selected.inbox.ts}}" if rows else "", dim=True),
            _text("{{selected.inbox.summary}}" if rows else "0 unread messages for chief."),
        ], tone="warning" if inbox else "neutral"),
    ]
    if rows:
        body.append(_row(_bus_button(
            "Read Bus -> Chief", "info", "chief", "info", summary="Inspect bus #{{selected.inbox.id}} ({{selected.inbox.from_agent}})",
            body="Summary: {{selected.inbox.summary}}\nNeeds decision: {{selected.inbox.needs_decision}}",
        )))
    return _tab("inbox", "Inbox", body, len(inbox))


def _roster_tab(sessions: list[Node]) -> Node:
    role_order = {"chief": 0, "neon": 1, "worker": 2, "interactive": 3}
    sessions_sorted = nsmallest(
        MAX_TABLE_ROWS,
        sessions,
        key=lambda s: (
            role_order.get(_fleet_text(s.get("role"), 32).lower(), 4),
            _fleet_text(s.get("handle")).casefold(),
        ),
    )
    rows = [
        {
            "handle": _fleet_text(session.get("handle")),
            "role": _fleet_text(session.get("role"), 32),
            "harness": _fleet_text(session.get("harness"), 64),
            "unread": _fleet_text(session.get("unread_mentions") or 0, 16),
            "window_label": _fleet_text(session.get("window_label")),
            "aliases": _fleet_names(session.get("aliases")),
            "pending": _fleet_text(session.get("pending_wakes") or 0, 16),
            "block_id": _fleet_text(session.get("block_id")),
            "session_id": _fleet_text(session.get("session_id")),
        }
        for session in sessions_sorted
    ]

    return _tab("roster", "Roster", [
        _table("roster", f"Active Sessions ({len(sessions)})", [
            _column("handle", "Handle"), _column("role", "Role", width=11), _column("harness", "Harness", width=9),
            _column("unread", "Unread", width=6, align="right"), _column("window_label", "Window", hide_narrow=True),
        ], rows),
        _card("Selected Session", [
            _text("{{selected.roster.handle}} [{{selected.roster.role}}] ({{selected.roster.harness}})" if rows else "No active sessions", bold=True),
            _text("Block: {{selected.roster.block_id}} · Window: {{selected.roster.window_label}}" if rows else "", dim=True),
            _text("Aliases: {{selected.roster.aliases}} · Pending wakes: {{selected.roster.pending}}" if rows else ""),
        ]),
        _row(_button("Refresh", {"type": "reload"})),
    ], len(sessions))


def _chat_tab(chat: list[Node]) -> Node:
    rows = [
        {
            "id": _fleet_text(message.get("id"), 32),
            "from_agent": _fleet_text(message.get("from_agent")),
            "to_agent": _fleet_text(message.get("to_agent")),
            "state": _fleet_text(message.get("state"), 24),
            "summary": _fleet_text(message.get("summary"), 512),
            "ts": _fleet_text(message.get("ts"), 64),
            "channel": _fleet_text(message.get("channel")),
            "mentions": _fleet_names(message.get("mentions")),
        }
        for message in chat[:MAX_TABLE_ROWS]
    ]

    selected = "#{{selected.chat.id}} {{selected.chat.from_agent}} -> {{selected.chat.to_agent}} [{{selected.chat.state}}]"
    details = "{{selected.chat.ts}} · channel: {{selected.chat.channel}} · mentions: {{selected.chat.mentions}}"
    return _tab("chat", "Chat", [
        _table("chat", f"Recent Room Chat ({len(chat)})", [
            _column("from_agent", "From", width=12), _column("to_agent", "To", width=12),
            _column("state", "St", width=7), _column("summary", "Summary"),
        ], rows, 20),
        _card("Selected Chat Entry", [
            _text(selected if rows else "No chat messages", bold=True), _text(details if rows else "", dim=True),
            _text("{{selected.chat.summary}}" if rows else ""),
        ]),
        _row(_button("Refresh", {"type": "reload"})),
    ], len(chat))


def build_fleet_spec(data: dict[str, Any], *, theme: str | None = None) -> dict[str, Any]:
    def records(key: str) -> list[dict[str, Any]]:
        return [item for item in data.get(key) or [] if isinstance(item, dict)]

    panes, inbox = records("panes"), records("inbox")
    sessions, chat = records("sessions"), records("chat")
    warning = _neutralize_templates(_clean_single(data.get("warning") or "", 512))

    # Live totals include valid records beyond the renderer's per-table limit.
    states = Counter(_clean_single(p.get("state") or "idle", 24).lower() for p in panes)
    alerts_cnt = states["blocked"] + states["error"]
    working_cnt, unread_cnt = states["working"], len(inbox)
    badge_text = f"{alerts_cnt} ALERT" if alerts_cnt else "LIVE"
    badge_tone = "danger" if alerts_cnt else "success"
    metrics = _row(
        _kpi("Panes", len(panes), "live total", "info"),
        _kpi("Alerts", alerts_cnt, "blocked/err" if alerts_cnt else "all clear", badge_tone),
        _kpi("Working", working_cnt, "active", "accent" if working_cnt else "neutral"),
        _kpi("Unread", unread_cnt, "chief inbox", "warning" if unread_cnt else "neutral"),
    )
    return apply_theme({
        "title": "Rex Fleet Watchtower", "canvas_id": "fleet", "view": "fleet",
        "subtitle": f"{len(panes)} panes · {alerts_cnt} alerts · {unread_cnt} unread · {len(sessions)} sessions · {len(chat)} chat",
        "badge": {"text": badge_text, "tone": badge_tone},
        "tabs": [_panes_tab(panes, metrics, warning), _inbox_tab(inbox), _roster_tab(sessions), _chat_tab(chat)],
    }, theme)


def _finite(value: Any) -> bool:
    return type(value) in (int, float) and math.isfinite(float(value))


def _option(raw: Any, idx: int, count: int) -> tuple[Node, Node]:
    opt = {"label": raw} if isinstance(raw, str) else raw
    if not isinstance(opt, dict):
        raise ValueError(f"decide options[{idx}] must be an object or string.")
    fallback = f"opt-{idx + 1}"
    key = _safe_id(str(opt.get("id") or fallback), fallback)
    label = _clean_single(_first(opt, "label", "title", "name", default=key), 256) or key
    risk = _clean_single(opt.get("risk") or "med", 32) or "med"
    summary = _clean_multi(_first(opt, "summary", "description"), 4096)
    pros = _clean_single(opt.get("pros") or "", 512)
    score, cost = opt.get("score"), opt.get("cost")
    row = {"id": key, "label": label, "risk": risk, "summary": summary or pros or label,
           "score": float(score) if _finite(score) else float((count - idx) * 10),
           "cost": float(cost) if _finite(cost) else 0.0}
    return row, _option_card(opt, row, summary, pros)


def _option_card(opt: Node, row: Node, summary: str, pros: str) -> Node:
    recommended = opt.get("recommended")
    meta = [f"{key.title()}: {opt[key]}" for key in ("score", "cost") if _finite(opt.get(key))]
    meta.append(f"Risk: {row['risk']}")
    children = [_text(" · ".join(meta), tone="accent" if recommended else "info", interpolate=False)]
    if summary:
        children.append(_text(summary, interpolate=False))
    if pros:
        children.append(_text(f"+ {pros}", tone="success", interpolate=False))
    if cons := _clean_single(opt.get("cons") or "", 512):
        children.append(_text(f"- {cons}", tone="warning", interpolate=False))
    return _card(("★ " if recommended else "") + row["label"], children, tone="success" if recommended else "neutral")


def _select_options(raw: Any) -> list[Any]:
    options = []
    for o in raw[:100] if isinstance(raw, list) else []:
        if isinstance(o, dict) and "label" in o and "value" in o:
            options.append({"label": _clean_single(o["label"], 256), "value": _clean_single(o["value"], 256)})
        elif value := _clean_single(o, 256):
            options.append(value)
    return options or ["yes", "no"]


def _parameter(inp: Node, name: str, form: Node) -> Node:
    kind = _clean_single(inp.get("type") or "input", 32)
    node = {"name": name, "label": _clean_single(inp.get("label") or name, 128) or name}
    if kind == "toggle":
        default = bool(inp.get("default_value", inp.get("value", False)))
        form.setdefault(name, default)
        return {"type": "toggle", **node, "default_value": default}
    if kind == "select":
        options = _select_options(inp.get("options"))
        form.setdefault(name, options[0]["value"] if isinstance(options[0], dict) else options[0])
        return {"type": "select", **node, "options": options}
    value = inp.get("value")
    if isinstance(value, str):
        value = _clean_multi(value, 4096)
    elif not isinstance(value, bool) and not _finite(value):
        value = ""
    form.setdefault(name, value)
    if inp.get("placeholder") is not None:
        node["placeholder"] = _clean_single(inp["placeholder"], 256)
    return {"type": "input", **node}


def _initial_form(initial: Any) -> Node:
    if not isinstance(initial, dict):
        return {}
    return {
        _safe_calc_ident(str(key)): _clean_multi(value, 4096) if isinstance(value, str) else value
        for key, value in initial.items() if isinstance(value, (str, int, bool)) or _finite(value)
    }


def _parameters(cfg: Node, rows: list[Node]) -> tuple[Node, list[Node], str]:
    form = _initial_form(cfg.get("initial_form"))
    choice = rows[0]["id"]
    form.setdefault("chosen_option", _clean_single(cfg.get("default_option") or choice, 128) or choice)
    options = [{"label": row["label"], "value": row["id"]} for row in rows]
    nodes = [{"type": "select", "name": "chosen_option", "label": "Select Option", "options": options}]
    fields = ["chosen={{form.chosen_option}}"]
    inputs = cfg.get("inputs")
    defaults = not isinstance(inputs, list) or not inputs
    if defaults:
        inputs = [
            {"name": "buffer_pct", "label": "Contingency %", "placeholder": "15", "value": 15},
            {"type": "toggle", "name": "confirm_ready", "label": "Ready to execute", "default_value": True},
            {"name": "rationale", "label": "Rationale", "placeholder": "Why this option..."},
        ]
    for idx, inp in enumerate(inputs[:100]):
        if not isinstance(inp, dict):
            raise ValueError(f"decide inputs[{idx}] must be an object.")
        name = _safe_calc_ident(str(inp.get("name") or f"param_{idx + 1}"))
        nodes.append(_parameter(inp, name, form))
        alias = "ready" if name == "confirm_ready" and defaults else name
        fields.append(f"{alias}={{{{form.{name}}}}}")
    return form, nodes, "\n".join(fields)


def _decision_metrics(kpis: Any, rows: list[Node]) -> Node:
    if isinstance(kpis, list) and kpis:
        return _row(*(k for k in kpis[:16] if isinstance(k, dict)))
    score = {"type": "kpi", "label": "Score", "format": "number", "tone": "accent",
             "calc": "round(selected.options.score * (form.confirm_ready ? 1 : 0.5), 1)"}
    if any(r["cost"] > 0 for r in rows):
        return _row(score, {"type": "kpi", "label": "Est Cost", "tone": "info",
                            "calc": "fmt_usd(selected.options.cost * (1 + (form.buffer_pct / 100)))"})
    return _row(score, {"type": "kpi", "label": "Choice", "calc": "form.chosen_option", "tone": "info"})


def build_decide_spec(raw_input: Any) -> Node:
    if not isinstance(raw_input, dict):
        raise ValueError("decide input must be a JSON object.")
    options = _items("decide", "options", raw_input.get("options"))
    to = validate_agent_name(raw_input.get("to"))
    rows, cards = [], []
    for idx, opt in enumerate(options):
        row, card = _option(opt, idx, len(options))
        rows.append(row)
        cards.append(card)
    form, inputs, summary = _parameters(raw_input, rows)
    body = []
    if question := raw_input.get("question"):
        body.append(_card("Question", [_text(_clean_multi(question, 4096), interpolate=False)], tone="info"))
    body.extend([
        _decision_metrics(raw_input.get("kpis"), rows), {"type": "column", "children": cards},
        _table("options", f"Options ({len(rows)})", [
            _column("label", "Option"), _column("score", "Score", width=6, align="right"),
            _column("risk", "Risk", width=6), _column("summary", "Summary", hide_narrow=True),
        ], rows, 8),
        _card("Parameters", inputs, tone="accent", gap=1),
        _row(_bus_button("Lock Decision -> Chief", "success", to, "done",
                         summary="DECISION {{form.chosen_option}} (row={{selected.options.label}})",
                         body="Decision locked via rex-canvas decide\nRow: {{selected.options.id}} ({{selected.options.label}})\n" + summary)),
    ])
    return _deck(raw_input, "decide", (to, "Decision Matrix", f"{len(rows)} options"), form, body=body)


def _finding(f: Any, idx: int) -> Node:
    if not isinstance(f, dict):
        raise ValueError(f"audit finding[{idx}] must be an object.")
    severity = _clean_single(_first(f, "severity", "sev", default="medium"), 32).strip().lower() or "medium"
    path = _clean_single(_first(f, "file", "path"), 512).strip()
    line = _clean_single(f["line"], 24).strip() if f.get("line") is not None else ""
    loc = _clean_single(f.get("location") or "", 512).strip()
    fid = _safe_id(str(f.get("id") or f"F-{idx + 1}"), f"F-{idx + 1}")
    title = _clean_single(_first(f, "title", "name", "rule", default=fid), 512) or fid
    return {
        "id": fid, "sev": SEVERITY_SHORT.get(severity, severity.upper()[:4]), "severity": severity,
        "title": title, "loc": loc or (f"{path}:{line}" if path and line else path or "-"),
        "file": path, "line": line, "cwe": _clean_single(f.get("cwe") or "-", 64) or "-",
        "summary": _clean_multi(_first(f, "summary", "description", default=title), 4096),
        "proof": _clean_multi(_first(f, "proof", "poc", "evidence", default="_No proof trace attached._"), 32768),
        "remediation": _clean_multi(_first(f, "remediation", "fix", default="Verify trust boundary and add regression test."), 4096),
    }


def _audit_actions(to: str) -> Node:
    task = "{{selected.findings.id}}"
    return _row(
        _bus_button("Submit Private -> Chief", "danger", to, "blocked", task_id=task,
                    needs_decision="Approve private security disclosure for {{selected.findings.id}}",
                    summary="PRIVATE DISCLOSURE {{selected.findings.id}} [{{selected.findings.sev}}]: {{selected.findings.title}}",
                    body="Finding: {{selected.findings.id}} [{{selected.findings.severity}}]\n"
                         "Location: {{selected.findings.loc}} ({{selected.findings.cwe}})\n"
                         "Summary: {{selected.findings.summary}}\nNote: {{form.triage_note}}"),
        _bus_button("Fix Locally -> Chief", "accent", to, "working", task_id=task,
                    summary="FIX LOCALLY {{selected.findings.id}} ({{selected.findings.loc}})",
                    body="Location: {{selected.findings.loc}}\nFinding: {{selected.findings.title}}\n"
                         "Remediation: {{selected.findings.remediation}}\nNote: {{form.triage_note}}"),
        _bus_button("Mark FP -> Chief", "neutral", to, "info", task_id=task,
                    summary="MARK FP {{selected.findings.id}}: {{selected.findings.title}}",
                    body="Marked false positive.\nLocation: {{selected.findings.loc}}\nNote: {{form.triage_note}}"),
    )


def _triage(rows: list[Node], high: int, target: str, tone: str, to: str) -> Node:
    top = rows[0]
    return _tab("triage", "Triage", [
        _row(
            _kpi("Findings", len(rows), f"{high} crit/high", "danger" if high else "info"),
            _kpi("Top Sev", top["sev"], top["id"], tone),
            _kpi("Primary Loc", _clip(top["loc"], 20), top["cwe"], "info", interpolate=False),
            _kpi("Target", _clip(target or "audit", 18), "private triage", "neutral", interpolate=False),
        ),
        _table("findings", f"Findings ({len(rows)})", [
            _column("sev", "Sev", width=5), _column("id", "ID", width=_width(rows, "id", 6, 12), hide_narrow=True),
            _column("title", "Finding"), _column("loc", "Location"),
            _column("cwe", "CWE", width=_width(rows, "cwe", 7, 12), hide_narrow=True),
        ], rows, 12),
        _card("Selected Finding", [
            _text("[{{selected.findings.sev}}] {{selected.findings.id}}: {{selected.findings.title}}", bold=True),
            _text("Loc: {{selected.findings.loc}} · {{selected.findings.cwe}}", tone="info"),
            _text("{{selected.findings.summary}}"),
        ], tone=tone),
        {"type": "input", "name": "triage_note", "label": "Triage Note", "placeholder": "Advisory / fix / FP note..."},
        _audit_actions(to),
    ], len(rows))


def build_audit_spec(raw_input: Any) -> Node:
    cfg = {"findings": raw_input} if isinstance(raw_input, list) else raw_input
    if not isinstance(cfg, dict):
        raise ValueError("audit input must be a JSON object or array of findings.")
    findings = _items("audit", "findings", _first(cfg, "findings", "items", "vulnerabilities", "results"))
    to = validate_agent_name(cfg.get("to"))
    rows = [_finding(f, i) for i, f in enumerate(findings)]
    rows.sort(key=lambda r: (SEVERITY_ORDER.get(r["severity"], 5), r["id"]))
    high = sum(SEVERITY_ORDER.get(r["severity"], 5) <= 1 for r in rows)
    tone = "danger" if high else "warning"
    target = _clean_single(_first(cfg, "target", "repo"), 128)
    proof = _tab("proof", "Proof", [
        _card("{{selected.findings.id}} · {{selected.findings.loc}}", [
            _text("[{{selected.findings.sev}}] {{selected.findings.title}}", bold=True),
            _text("CWE: {{selected.findings.cwe}}", tone="info"), {"type": "markdown", "content": "{{selected.findings.proof}}"},
        ], tone=tone, gap=1),
        _card("Remediation", [_text("{{selected.findings.remediation}}")], tone="success"),
    ])
    title = f"Audit · {target}" if target else "Security Audit Triage"
    return _deck(cfg, "audit", (to, title, f"{len(rows)} findings · {high} crit/high"),
                 {"triage_note": _clean_multi(cfg.get("note") or "", 4096)}, tone=tone,
                 canvas_id=_safe_id(target or "audit", "audit"), tabs=[_triage(rows, high, target, tone, to), proof])
