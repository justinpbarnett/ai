"""Robust JSON extraction (outer fences, thinking tags, regex-escape repair, truncation check, balanced braces) and lightweight schema validation."""

from __future__ import annotations

import json
import re
from typing import Any

_THINK_BLOCK_RE = re.compile(r"<think>[\s\S]*?</think>", re.IGNORECASE)
_CODE_FENCE_RE = re.compile(r"```(?:json|JSON)?\s*\n([\s\S]*?)```")
# Matches a single backslash followed by a character that is NOT a valid JSON escape
_INVALID_JSON_ESCAPE_RE = re.compile(r'(?<!\\)\\([^"\\/bfnrtu])')
# Matches inline markdown backtick code spans (`...`) that may contain unescaped double quotes
_BACKTICK_SPAN_RE = re.compile(r"`([^`\n]{1,300})`")


def strip_thinking_tags(text: str) -> str:
    """Remove leaked <think>...</think> reasoning blocks if present."""
    return _THINK_BLOCK_RE.sub("", text).strip()


def repair_invalid_json_escapes(text: str) -> str:
    """Escape stray backslashes (e.g. regex \\s, \\d, \\w) inside JSON string literals."""
    return _INVALID_JSON_ESCAPE_RE.sub(r"\\\\\1", text)


def repair_unescaped_code_quotes(text: str) -> str:
    """Escape unescaped double quotes inside inline backtick code spans (e.g. `metric["kind"]`)."""
    def _fix_span(match: re.Match[str]) -> str:
        inner = match.group(1)
        if '"' not in inner:
            return match.group(0)
        # Escape quotes not already preceded by a backslash
        fixed = re.sub(r'(?<!\\)"', r'\\"', inner)
        return f"`{fixed}`"

    return _BACKTICK_SPAN_RE.sub(_fix_span, text)


def _is_truncated_root(text: str) -> bool:
    """Detect whether a string beginning with '{' or '[' is truncated (unbalanced delimiters)."""
    stripped = text.lstrip()
    if not stripped or stripped[0] not in "{[":
        return False
    opener = stripped[0]
    closer = "}" if opener == "{" else "]"
    depth = 0
    in_str = False
    escaped = False
    for ch in stripped:
        if in_str:
            if escaped:
                escaped = False
            elif ch == "\\":
                escaped = True
            elif ch == '"':
                in_str = False
        else:
            if ch == '"':
                in_str = True
            elif ch == opener:
                depth += 1
            elif ch == closer:
                depth -= 1
                if depth == 0:
                    return False
    return depth > 0 or in_str


def _iter_balanced_json_candidates(text: str) -> list[str]:
    """Scan balanced {...} and [...] blocks respecting JSON string escaping."""
    candidates: list[str] = []
    n = len(text)
    i = 0
    while i < n:
        ch = text[i]
        if ch in "{[":
            stack = [ch]
            in_str = False
            escaped = False
            j = i + 1
            while j < n and stack:
                c = text[j]
                if in_str:
                    if escaped:
                        escaped = False
                    elif c == "\\":
                        escaped = True
                    elif c == '"':
                        in_str = False
                else:
                    if c == '"':
                        in_str = True
                    elif c in "{[":
                        stack.append(c)
                    elif (c == "}" and stack[-1] == "{") or (c == "]" and stack[-1] == "["):
                        stack.pop()
                    elif c in "}]":
                        break
                j += 1
            if not stack:
                candidates.append(text[i:j])
                i = j
                continue
        i += 1
    return candidates


def extract_json(raw: str, expect_type: type | tuple[type, ...] | None = None) -> Any:
    """Extract and parse JSON from LLM text output, tolerating fences, prose, <think> blocks, and stray regex escapes.

    Raises ValueError (with 'Truncated JSON' prefix when root object/array is cut off mid-stream).
    """
    if not raw or not raw.strip():
        raise ValueError("Empty model output")

    text = strip_thinking_tags(raw).strip()

    def _try_parse(candidate: str) -> tuple[bool, Any]:
        rep_esc = repair_invalid_json_escapes(candidate)
        rep_both = repair_unescaped_code_quotes(rep_esc)
        for attempt_text in (candidate, rep_esc, rep_both):
            try:
                parsed = json.loads(attempt_text)
            except json.JSONDecodeError:
                continue
            if expect_type is not None and not isinstance(parsed, expect_type):
                return False, None
            return True, parsed
        return False, None

    # 1. Direct parse (strict, then invalid-escape repair)
    ok, parsed = _try_parse(text)
    if ok:
        return parsed

    # 2. Outer markdown fence (if entire response is fenced)
    fenced_inner: str | None = None
    if text.startswith("```"):
        first_nl = text.find("\n")
        last_fence = text.rfind("```")
        if first_nl != -1 and last_fence > first_nl:
            fenced_inner = text[first_nl + 1 : last_fence].strip()
            ok, parsed = _try_parse(fenced_inner)
            if ok:
                return parsed
        elif first_nl != -1:
            # Unclosed code fence (likely max_tokens truncation)
            fenced_inner = text[first_nl + 1 :].strip()

    # 3. Guard against returning a nested child object from a truncated root JSON object/array!
    root_probe = fenced_inner if fenced_inner is not None else text
    if _is_truncated_root(root_probe):
        raise ValueError(f"Truncated JSON output (unbalanced delimiters): {root_probe[:160]!r}")

    # 4. Any fenced block (prefer last valid block in case prose showed an example first)
    fences = _CODE_FENCE_RE.findall(text)
    for block in reversed(fences):
        ok, parsed = _try_parse(block.strip())
        if ok:
            return parsed

    # 5. Balanced brace/bracket scan (prefer largest valid block, tie-breaking by later position)
    balanced = _iter_balanced_json_candidates(text)
    valid_candidates: list[tuple[int, int, Any]] = []
    for idx, cand in enumerate(balanced):
        ok, parsed = _try_parse(cand)
        if ok:
            valid_candidates.append((len(cand), idx, parsed))
    if valid_candidates:
        valid_candidates.sort(key=lambda t: (t[0], t[1]), reverse=True)
        return valid_candidates[0][2]

    raise ValueError(f"Could not extract valid JSON from output: {text[:160]!r}")


def _matches_json_type(val: Any, expected: str) -> bool:
    if expected == "object":
        return isinstance(val, dict)
    if expected == "array":
        return isinstance(val, list)
    if expected == "string":
        return isinstance(val, str)
    if expected == "boolean":
        return isinstance(val, bool)
    if expected == "integer":
        return isinstance(val, int) and not isinstance(val, bool)
    if expected == "number":
        return isinstance(val, (int, float)) and not isinstance(val, bool)
    if expected == "null":
        return val is None
    return True


def validate_json_schema(data: Any, schema: dict[str, Any], path: str = "$") -> list[str]:
    """Validate `data` against a lightweight JSON Schema subset (zero external dependencies)."""
    errors: list[str] = []
    expected_type = schema.get("type")
    if isinstance(expected_type, str):
        if not _matches_json_type(data, expected_type):
            errors.append(f"{path}: expected type '{expected_type}', got {type(data).__name__}")
            return errors
    elif isinstance(expected_type, list) and not any(_matches_json_type(data, t) for t in expected_type):
        errors.append(f"{path}: expected one of {expected_type}, got {type(data).__name__}")
        return errors

    if "enum" in schema and data not in schema["enum"]:
        errors.append(f"{path}: value {data!r} not in enum {schema['enum']!r}")

    if isinstance(data, (int, float)) and not isinstance(data, bool):
        if "minimum" in schema and data < schema["minimum"]:
            errors.append(f"{path}: {data} < minimum {schema['minimum']}")
        if "maximum" in schema and data > schema["maximum"]:
            errors.append(f"{path}: {data} > maximum {schema['maximum']}")

    if isinstance(data, dict):
        for req_key in schema.get("required", []):
            if req_key not in data:
                errors.append(f"{path}: missing required key '{req_key}'")
        props = schema.get("properties", {})
        if isinstance(props, dict):
            for key, sub_schema in props.items():
                if key in data and isinstance(sub_schema, dict):
                    errors.extend(validate_json_schema(data[key], sub_schema, path=f"{path}.{key}"))

    if isinstance(data, list) and isinstance(schema.get("items"), dict):
        item_schema = schema["items"]
        for idx, item in enumerate(data):
            errors.extend(validate_json_schema(item, item_schema, path=f"{path}[{idx}]"))

    return errors


def check_schema_scalar_first(schema: dict[str, Any]) -> list[str]:
    """Warn if a root object schema places array/object fields before scalar verdicts/scores.

    Putting scalar fields (verdict, score, status) first prevents mid-stream token truncation
    from dropping the verdict before it is emitted.
    """
    props = schema.get("properties")
    if not isinstance(props, dict) or not props:
        return []
    warnings: list[str] = []
    seen_complex: list[str] = []
    scalar_types = {"string", "number", "integer", "boolean"}
    for key, sub in props.items():
        if not isinstance(sub, dict):
            continue
        t = sub.get("type")
        t_set = {t} if isinstance(t, str) else (set(t) if isinstance(t, list) else set())
        if t_set & {"array", "object"}:
            seen_complex.append(str(key))
        elif seen_complex and (t_set & scalar_types):
            warnings.append(
                f"scalar field '{key}' declared after complex field(s) {seen_complex}; "
                "move scalar verdicts/scores first so truncation cannot drop them"
            )
    return warnings


def coerce_array_to_schema_object(parsed: Any, schema: dict[str, Any] | None) -> Any:
    """Wrap a bare JSON array `[...]` into `{array_key: [...]}` if schema expects an object wrapping that array.

    Recovers clean model outputs (e.g., Gemini Flash-Lite emitting a top-level list of findings)
    ONLY when wrapping satisfies the schema with zero validation errors.
    """
    if not isinstance(parsed, list) or not isinstance(schema, dict) or schema.get("type") != "object":
        return parsed
    props = schema.get("properties")
    if not isinstance(props, dict):
        return parsed
    array_keys = [
        k for k, sub in props.items()
        if isinstance(sub, dict) and sub.get("type") == "array"
    ]
    if not array_keys:
        return parsed
    preferred = [k for k in ("findings", "items", "claims", "rules", "evidence", "results") if k in array_keys]
    candidates = preferred if preferred else (array_keys if len(array_keys) == 1 else [])
    for key in candidates:
        wrapped = {key: parsed}
        if not validate_json_schema(wrapped, schema):
            return wrapped
    return parsed
