"""4-stage grounded evidence sweep (`fanout research` / `run_research`).

Stages:
  1. Gather & Source Registry: polite concurrent HTTP/local reading + clean HTML->text + [S1]..[Sn] index.
  2. Heterogeneous Claim Extraction: prefix-sharded fan-out + programmatic [S#] citation & quote grounding gate.
  3. Cross-Family Adversarial Fact-Check: independent model family grades supported/weakly_supported/contradicted/unverified.
  4. Cited Synthesis Report: Markdown (--report-md) + structured JSON (--out) with consensus, outliers, disputed, and gaps.
"""

from __future__ import annotations

import asyncio
import glob
import html
import json
import re
import subprocess
import time
import urllib.error
import urllib.parse
import urllib.request
from collections import defaultdict
from dataclasses import dataclass
from html.parser import HTMLParser
from pathlib import Path
from typing import Any

from .analysis import _jaccard, _tokenize
from .engine import AgentTask, SwarmEngine, TaskOutcome, parse_safe_command_argv
from .models import ModelSpec, pick_cross_family_model
from .transport import aiohttp

_TRANSIENT_FETCH_EXCS: tuple[type[BaseException], ...] = (
    (OSError, TimeoutError, ValueError, aiohttp.ClientError)
    if aiohttp is not None
    else (OSError, TimeoutError, ValueError)
)

_DEFAULT_USER_AGENT = "fanout-research/1.0 (polite-http-fetcher)"
_WS_RE = re.compile(r"[ \t]+")
_NL_RE = re.compile(r"\n{3,}")
_SOURCE_ID_RE = re.compile(r"^S\d+$")
_NORM_QUOTE_RE = re.compile(r"[^a-z0-9]+")
_BLOCKED_MARKERS = (
    "captcha",
    "verify you are human",
    "cf-browser-verification",
    "attention required! | cloudflare",
    "access denied",
)


class _CleanHTMLTextParser(HTMLParser):
    """Zero-dependency HTML -> clean text + <title> extractor skipping scripts/styles/nav/footer."""

    _SKIP_TAGS = frozenset({"script", "style", "noscript", "svg", "nav", "footer", "aside", "iframe"})
    _BLOCK_TAGS = frozenset({"p", "div", "section", "article", "h1", "h2", "h3", "h4", "h5", "h6", "li", "tr", "br", "pre", "blockquote"})

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self._skip_depth = 0
        self._in_title = False
        self._title_captured = False
        self.title_parts: list[str] = []
        self.text_parts: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        low = tag.lower()
        if low in self._SKIP_TAGS:
            self._skip_depth += 1
        elif low == "title" and self._skip_depth == 0 and not self._title_captured:
            self._in_title = True
        elif self._skip_depth == 0 and low in self._BLOCK_TAGS:
            self.text_parts.append("\n")

    def handle_endtag(self, tag: str) -> None:
        low = tag.lower()
        if low in self._SKIP_TAGS and self._skip_depth > 0:
            self._skip_depth -= 1
        elif low == "title" and self._in_title:
            self._in_title = False
            self._title_captured = True
        elif self._skip_depth == 0 and low in self._BLOCK_TAGS:
            self.text_parts.append("\n")

    def handle_data(self, data: str) -> None:
        if self._in_title and self._skip_depth == 0:
            self.title_parts.append(data)
        if self._skip_depth == 0:
            self.text_parts.append(data)


def html_to_clean_text(raw_html: str) -> tuple[str, str]:
    """Extract (title, clean_text) from an HTML document using Python stdlib only."""
    parser = _CleanHTMLTextParser()
    parser.feed(raw_html)
    parser.close()
    title = _WS_RE.sub(" ", html.unescape("".join(parser.title_parts))).strip()
    joined = "".join(parser.text_parts)
    lines = [_WS_RE.sub(" ", ln).strip() for ln in joined.splitlines()]
    clean = _NL_RE.sub("\n\n", "\n".join(ln for ln in lines if ln)).strip()
    return title, clean


@dataclass
class SourceRecord:
    source_id: str
    title: str
    uri: str
    kind: str  # url | file
    text: str
    chars: int

    def to_meta(self) -> dict[str, Any]:
        return {
            "source_id": self.source_id,
            "title": self.title,
            "uri": self.uri,
            "kind": self.kind,
            "chars": self.chars,
        }


def _canonicalize_url(url: str) -> str:
    raw = url.strip()
    if not raw:
        return ""
    try:
        parsed = urllib.parse.urlsplit(raw)
        _ = parsed.port
    except ValueError:
        return ""
    # Drop fragment and trailing slash for clean deduplication
    path = parsed.path.rstrip("/") or "/"
    return urllib.parse.urlunsplit((parsed.scheme.lower(), parsed.netloc.lower(), path, parsed.query, ""))


def _looks_blocked(status: int, content_type: str, body: str) -> str | None:
    if status in (401, 403, 429, 451):
        return f"HTTP {status} (access/rate-gated — skipped politely)"
    if status >= 400:
        return f"HTTP {status}"
    low = body[:6000].lower()
    if "html" in content_type.lower() and any(m in low for m in _BLOCKED_MARKERS):
        return "Anti-bot/CAPTCHA interstitial detected — skipped politely"
    return None


async def _fetch_single_url(
    session: Any,
    url: str,
    *,
    timeout_s: float = 15.0,
    max_chars: int = 14000,
) -> tuple[dict[str, Any] | None, str | None]:
    headers = {"User-Agent": _DEFAULT_USER_AGENT, "Accept": "text/html,text/plain,application/json;q=0.9,*/*;q=0.5"}
    try:
        if session is not None and aiohttp is not None:
            timeout = aiohttp.ClientTimeout(total=timeout_s, connect=8)
            async with session.get(url, headers=headers, timeout=timeout, allow_redirects=True) as resp:
                status = int(resp.status)
                ctype = str(resp.headers.get("Content-Type") or "")
                chunks: list[bytes] = []
                total_read = 0
                async for chunk in resp.content.iter_chunked(32_768):
                    chunks.append(chunk)
                    total_read += len(chunk)
                    if total_read >= 350_000:
                        break
                raw_bytes = b"".join(chunks)[:350_000]
                body = raw_bytes.decode("utf-8", errors="replace")
        else:
            def _sync_get() -> tuple[int, str, str]:
                req = urllib.request.Request(url, headers=headers, method="GET")
                try:
                    with urllib.request.urlopen(req, timeout=timeout_s) as r:  # noqa: S310
                        return int(r.status), str(r.headers.get("Content-Type") or ""), r.read(350_000).decode("utf-8", errors="replace")
                except urllib.error.HTTPError as he:
                    return int(he.code), str((he.headers or {}).get("Content-Type") or ""), he.read(4096).decode("utf-8", errors="replace")

            status, ctype, body = await asyncio.to_thread(_sync_get)

        blocked_reason = _looks_blocked(status, ctype, body)
        if blocked_reason:
            return None, blocked_reason

        if "html" in ctype.lower() or body.lstrip().lower().startswith(("<!doctype html", "<html")):
            title, text = html_to_clean_text(body)
        else:
            title = urllib.parse.urlsplit(url).path.rsplit("/", 1)[-1] or url
            text = body.strip()

        if len(text) < 40:
            return None, "Empty or minimal text content (<40 chars)"
        if len(text) > max_chars:
            text = text[:max_chars] + f"\n[...TRUNCATED at {max_chars} chars...]"
        return {"title": title or url, "uri": url, "kind": "url", "text": text}, None
    except _TRANSIENT_FETCH_EXCS as exc:
        return None, f"{type(exc).__name__}: {str(exc)[:160]}"


def _run_search_cmd(search_cmd: str, query: str, timeout_s: float = 20.0) -> tuple[list[str], list[Path], str | None]:
    """Run an optional external search hook returning URLs/file paths via safe argv execution (never shell=True)."""
    try:
        argv = parse_safe_command_argv(
            search_cmd,
            substitutions={"{query}": query},
            cmd_name="search_cmd",
        )
    except ValueError as exc:
        return [], [], str(exc)

    try:
        proc = subprocess.run(
            argv,
            shell=False,
            input=query if "{query}" not in search_cmd else None,
            capture_output=True,
            text=True,
            timeout=timeout_s,
            check=False,
        )
    except subprocess.TimeoutExpired:
        return [], [], f"search_cmd timed out after {timeout_s}s"
    except OSError as exc:
        return [], [], f"search_cmd failed: {exc}"
    if proc.returncode != 0 and not proc.stdout.strip():
        return [], [], f"search_cmd exit={proc.returncode}: {proc.stderr.strip()[:160]}"

    urls: list[str] = []
    files: list[Path] = []
    raw = proc.stdout.strip()
    if not raw:
        return urls, files, None

    def _consume(entry: Any) -> None:
        val = str(entry.get("url") or entry.get("uri") or entry.get("path") or "") if isinstance(entry, dict) else str(entry)
        val = val.strip()
        if not val:
            return
        if val.startswith(("http://", "https://")):
            urls.append(val)
        else:
            p = Path(val).expanduser()
            if p.is_file():
                files.append(p)

    try:
        parsed = json.loads(raw)
        if isinstance(parsed, list):
            for e in parsed:
                _consume(e)
            return urls, files, None
    except json.JSONDecodeError:
        pass

    for line in raw.splitlines():
        ln = line.strip()
        if not ln or ln.startswith("#"):
            continue
        try:
            _consume(json.loads(ln))
        except json.JSONDecodeError:
            _consume(ln)
    return urls, files, None


async def gather_sources(
    *,
    query: str,
    urls: list[str] | None = None,
    urls_file: str | Path | None = None,
    corpus_dir: str | Path | None = None,
    globs: list[str] | None = None,
    search_cmd: str | None = None,
    max_sources: int = 16,
    max_source_chars: int = 14000,
    fetch_timeout_s: float = 15.0,
) -> tuple[list[SourceRecord], list[dict[str, str]]]:
    """Gather, deduplicate, and index [S1]..[Sn] from URLs, local corpus/globs, and optional search hook."""
    url_list: list[str] = list(urls or [])
    file_list: list[Path] = []
    skipped: list[dict[str, str]] = []

    if urls_file:
        up = Path(urls_file).expanduser()
        if up.is_file():
            for ln in up.read_text(encoding="utf-8", errors="replace").splitlines():
                s = ln.strip()
                if s and not s.startswith("#"):
                    url_list.append(s)

    if search_cmd:
        s_urls, s_files, s_err = await asyncio.to_thread(_run_search_cmd, search_cmd, query)
        url_list.extend(s_urls)
        file_list.extend(s_files)
        if s_err:
            skipped.append({"uri": "search_cmd", "reason": s_err})

    if corpus_dir:
        cdir = Path(corpus_dir).expanduser().resolve()
        if cdir.is_dir():
            for p in sorted(cdir.rglob("*")):
                if p.is_file() and p.suffix.lower() in (".md", ".txt", ".rst", ".html", ".htm", ".json", ".py", ".ts", ".js", ".go", ".rs", ".lua"):
                    file_list.append(p)

    for pat in globs or []:
        for matched in sorted(glob.glob(str(Path(pat).expanduser()), recursive=True)):
            p = Path(matched).resolve()
            if p.is_file():
                file_list.append(p)

    # Deduplicate URLs & files preserving order
    dedup_urls: list[str] = []
    seen_urls: set[str] = set()
    for u in url_list:
        raw_u = u.strip()
        if not raw_u:
            continue
        canon = _canonicalize_url(raw_u)
        if not canon:
            skipped.append({"uri": raw_u, "reason": "Malformed URL"})
            continue
        if canon not in seen_urls:
            seen_urls.add(canon)
            dedup_urls.append(raw_u)

    dedup_files: list[Path] = []
    seen_files: set[Path] = set()
    for f in file_list:
        rf = f.resolve()
        if rf not in seen_files:
            seen_files.add(rf)
            dedup_files.append(rf)

    raw_sources: list[dict[str, Any]] = []

    # Read local files first
    for fpath in dedup_files[:max_sources]:
        try:
            text = fpath.read_text(encoding="utf-8", errors="replace").strip()
            if fpath.suffix.lower() in (".html", ".htm"):
                title, text = html_to_clean_text(text)
            else:
                first_h = next((ln.lstrip("# ").strip() for ln in text.splitlines() if ln.strip().startswith("#")), "")
                title = first_h or fpath.name
            if len(text) < 20:
                skipped.append({"uri": str(fpath), "reason": "Empty or minimal file (<20 chars)"})
                continue
            if len(text) > max_source_chars:
                text = text[:max_source_chars] + f"\n[...TRUNCATED at {max_source_chars} chars...]"
            try:
                disp = str(fpath.relative_to(Path.cwd()))
            except ValueError:
                disp = fpath.name
            raw_sources.append({"title": title, "uri": disp, "kind": "file", "text": text})
        except OSError as exc:
            skipped.append({"uri": str(fpath), "reason": str(exc)[:140]})

    # Fetch URLs concurrently (respecting remaining max_sources budget)
    rem_budget = max(0, max_sources - len(raw_sources))
    target_urls = dedup_urls[:rem_budget]
    if target_urls:
        sem = asyncio.Semaphore(8)

        async def _bounded_fetch(session: Any, u: str) -> tuple[str, dict[str, Any] | None, str | None]:
            async with sem:
                rec, err = await _fetch_single_url(session, u, timeout_s=fetch_timeout_s, max_chars=max_source_chars)
                return u, rec, err

        if aiohttp is not None:
            connector = aiohttp.TCPConnector(limit=12, ttl_dns_cache=120)
            async with aiohttp.ClientSession(connector=connector) as session:
                fetched = await asyncio.gather(*(_bounded_fetch(session, u) for u in target_urls))
        else:
            fetched = await asyncio.gather(*(_bounded_fetch(None, u) for u in target_urls))

        for u, rec, err in fetched:
            if rec is not None:
                raw_sources.append(rec)
            else:
                skipped.append({"uri": u, "reason": err or "Fetch failed"})

    indexed: list[SourceRecord] = []
    for idx, src in enumerate(raw_sources, start=1):
        indexed.append(
            SourceRecord(
                source_id=f"S{idx}",
                title=src["title"],
                uri=src["uri"],
                kind=src["kind"],
                text=src["text"],
                chars=len(src["text"]),
            )
        )
    return indexed, skipped


def _normalize_for_quote_match(text: str) -> str:
    return _NORM_QUOTE_RE.sub(" ", text.lower()).strip()


def check_quote_grounding(quote: str, source_texts: list[str]) -> bool:
    """Deterministically verify whether a verbatim quote (or a 6-word anchor slice) appears in cited sources."""
    norm_q = _normalize_for_quote_match(quote)
    if len(norm_q) < 12:
        return False
    norm_sources = [_normalize_for_quote_match(t) for t in source_texts]
    if any(norm_q in ns for ns in norm_sources):
        return True
    # Allow minor ellipsis splits while requiring an exact contiguous 6-word match
    words = norm_q.split()
    if len(words) >= 6:
        anchor = " ".join(words[:6])
        if any(anchor in ns for ns in norm_sources):
            return True
    return False


def _extract_excerpt(quote: str, source_text: str, window: int = 1200) -> str:
    """Return the most relevant excerpt around a quote (or opening window) for adversarial fact-checking."""
    if quote:
        idx = source_text.lower().find(quote[:40].lower())
        if idx != -1:
            lo = max(0, idx - window // 3)
            hi = min(len(source_text), idx + window)
            return source_text[lo:hi]
    return source_text[:window]


def _research_extract_system_prompt() -> str:
    """Static >=1,350-token extraction rubric so every model family hits KV prefix caching across source batches."""
    return (
        "You are a Principal Evidence Analyst performing strict, source-grounded claim extraction for a multi-model research sweep.\n"
        "Your outputs feed an automated citation-grounding gate AND an independent adversarial fact-checker from a different model family. "
        "Any fabricated citation, unsupported leap, or paraphrased 'verbatim' quote will be programmatically quarantined or refuted.\n\n"
        "=== STRICT EXTRACTION & CITATION RULES ===\n"
        "1. ONLY extract claims explicitly supported by the provided source documents [S1]..[Sn]. NEVER import outside knowledge.\n"
        "2. Every single claim MUST include `source_ids`: a non-empty JSON array of exact IDs like [\"S1\"] or [\"S2\", \"S4\"] matching "
        "ONLY the source headers provided in the current batch. Never invent an ID.\n"
        "3. Every single claim MUST include `verbatim_quote`: an EXACT, contiguous substring copied word-for-word (10-30 words) "
        "directly from one of the cited sources in `source_ids`. Do NOT alter words, do NOT insert '[...]' ellipses inside the quote.\n"
        "4. Prioritize HIGH-SIGNAL concrete facts:\n"
        "   - Quantitative benchmarks, latency/throughput numbers, token/memory limits, pricing, version numbers, dates.\n"
        "   - Architectural mechanisms, hard constraints, trade-offs, failure modes, and security/reliability guarantees.\n"
        "   - Direct comparisons or contradictions between sources (e.g., Source S1 claims X while Source S3 reports Y).\n"
        "5. Avoid fluff, marketing adjectives, generic definitions, and redundant restatements.\n"
        "6. Extract AT MOST 6 highest-signal claims per batch. If the provided sources contain ZERO relevant evidence for the query, "
        "return an empty `claims` array and note the gap in `evidence_gaps`.\n\n"
        "=== CLAIM CATEGORIES ===\n"
        "Classify each claim into exactly one category:\n"
        "- `metric`: concrete numeric benchmark, pricing, latency, throughput, limit, or date.\n"
        "- `architecture`: design mechanism, protocol, data structure, or system invariant.\n"
        "- `limitation`: explicit caveat, failure mode, scaling cliff, incompatibility, or security risk.\n"
        "- `comparison`: explicit trade-off or behavioral contrast across options.\n"
        "- `fact`: other verifiable factual statement directly answering the research query.\n\n"
        "=== CONFIDENCE CALIBRATION ===\n"
        "- `high`: explicit primary statement or numeric measurement directly stated in the source text.\n"
        "- `medium`: clearly supported by the source but qualified by scope, version, or conditions.\n"
        "- `low`: indirect, ambiguous, or single-mention claim requiring corroboration.\n\n"
        "=== ANTI-HALLUCINATION CHECKLIST (VERIFY BEFORE EMITTING) ===\n"
        "- Does every `source_id` in `source_ids` appear verbatim as a `=== SOURCE [S#]` header in the prompt?\n"
        "- Can you Ctrl+F your `verbatim_quote` inside that exact source text with zero edits?\n"
        "- Did you preserve exact units (ms vs s, KB vs MB, per-1M vs per-1K, % vs ratio)?\n"
        "- Are any double quotes inside code snippets properly JSON-escaped (or written with single quotes)?\n"
        "- Are claim summaries crisp (<= 30 words each) so the JSON completes cleanly without truncation?\n\n"
        "=== STRICT JSON OUTPUT CONTRACT ===\n"
        "Respond with a SINGLE valid JSON object and ZERO surrounding markdown fences or prose:\n"
        "{\n"
        '  "claims": [\n'
        "    {\n"
        '      "claim": "<crisp factual statement <=30 words>",\n'
        '      "category": "metric" | "architecture" | "limitation" | "comparison" | "fact",\n'
        '      "source_ids": ["S1"],\n'
        '      "verbatim_quote": "<exact contiguous 10-30 word substring from cited source>",\n'
        '      "numbers_dates": "<exact numbers/dates/versions mentioned or empty string>",\n'
        '      "confidence": "high" | "medium" | "low"\n'
        "    }\n"
        "  ],\n"
        '  "evidence_gaps": ["<concrete aspect of the query NOT answered by these sources>"]\n'
        "}"
    )


def _research_audit_system_prompt() -> str:
    """Static >=1,150-token cross-family adversarial fact-check rubric so AWS Bedrock/OpenRouter Haiku hits KV cache."""
    return (
        "You are an Adversarial Cross-Family Fact-Checker auditing claims extracted by other LLM families.\n"
        "Your job is FALSIFICATION FIRST: verify whether the exact cited source excerpt truly entails the claim, "
        "without overclaiming, inverting conditions, mixing up units, conflating defaults with hard ceilings, or "
        "extrapolating beyond the literal source text.\n\n"
        "=== VERDICT DEFINITIONS (APPLY STRICTLY) ===\n"
        "1. `supported`: The cited source excerpt DIRECTLY and UNAMBIGUOUSLY establishes the claim, including all numbers, "
        "scope qualifiers, version caveats, and directional comparisons. Zero unstated logical leaps are required.\n"
        "2. `weakly_supported`: The core idea appears in the excerpt, BUT the claim omits a crucial condition/caveat, "
        "broadens a specific example into a universal rule, blurs a default setting with an immutable limit, or relies "
        "on an indirect implication rather than an explicit statement.\n"
        "3. `contradicted`: The cited source excerpt says the OPPOSITE, reports different numbers or units, explicitly "
        "notes an exception that invalidates the claim, or disproves the claimed causal mechanism.\n"
        "4. `unverified`: The cited excerpt does NOT contain enough information to confirm or refute the claim "
        "(wrong citation ID, truncated/missing numbers, or claim imported outside prior knowledge absent from the excerpt).\n\n"
        "=== ADVERSARIAL AUDIT CHECKLIST (RUN EVERY CHECK) ===\n"
        "- UNIT & NUMBER CHECK: Verify every integer, float, version number, ratio, percentage, and unit (ms vs s, KB vs MB, "
        "pages vs bytes, per-host vs total) matches the excerpt verbatim.\n"
        "- DEFAULT VS HARD LIMIT CHECK: Many LLM extractors mistake a library default (e.g., 'defaults to 100 connections') "
        "for a hard architectural ceiling ('maximum 100 connections'). Downgrade to `weakly_supported` or `contradicted`.\n"
        "- SCOPE & CAVEAT CHECK: Did the extractor turn a conditional ('when WAL is enabled on a local filesystem') into an "
        "unconditional universal claim? If a key precondition was dropped, grade `weakly_supported`.\n"
        "- ENTITY & ATTRIBUTION CHECK: Did the extractor attribute a behavior of Library A to Library B, or mix up two "
        "similarly named parameters (e.g., `max_connections` vs `max_keepalive_connections`, `timeout` vs `sock_connect`)?\n"
        "- QUOTE ALIGNMENT CHECK: Read the verbatim quote inside the surrounding excerpt context. Does the full sentence "
        "or next sentence qualify, negate, or reverse what the isolated quote appears to say?\n"
        "- NEGATIVE CLAIM CHECK: Claims saying 'X is not supported' or 'never happens' require explicit negative wording in "
        "the excerpt; absence of mention in an excerpt is `unverified`, NOT `supported`.\n\n"
        "=== CALIBRATION EXAMPLES ===\n"
        "- Excerpt: 'By default, max_connections=100; set None to disable.' | Claim: 'Hard limit is 100 connections.' -> `contradicted`.\n"
        "- Excerpt: 'WAL is faster in most scenarios except large transactions.' | Claim: 'WAL is always faster.' -> `weakly_supported`.\n"
        "- Excerpt: 'All processes using WAL must be on the same host; does not work over NFS.' | Claim: 'WAL requires same-host shared memory and fails on network filesystems.' -> `supported`.\n"
        "- Excerpt: 'ClientSession pools connections.' | Claim: 'ClientSession benchmarks at 50K RPS.' -> `unverified`.\n\n"
        "=== STRICT JSON OUTPUT CONTRACT ===\n"
        "Put `verdict` FIRST. Keep `evidence` and `contradiction_note` <= 25 words each. Return STRICT JSON ONLY:\n"
        "{\n"
        '  "verdict": "supported" | "weakly_supported" | "contradicted" | "unverified",\n'
        '  "confidence": "high" | "medium" | "low",\n'
        '  "evidence": "<concise justification grounded strictly in the provided source excerpt>",\n'
        '  "contradiction_note": "<exact caveat, unit mismatch, or empty string if cleanly supported>"\n'
        "}"
    )


_EXTRACT_SCHEMA: dict[str, Any] = {
    "type": "object",
    "required": ["claims"],
    "properties": {
        "claims": {
            "type": "array",
            "items": {
                "type": "object",
                "required": ["claim", "source_ids"],
                "properties": {
                    "claim": {"type": "string"},
                    "category": {"type": "string"},
                    "source_ids": {"type": "array"},
                    "verbatim_quote": {"type": ["string", "null"]},
                    "numbers_dates": {"type": ["string", "array", "null"]},
                    "confidence": {"type": "string"},
                },
            },
        },
        "evidence_gaps": {"type": "array"},
    },
}

_AUDIT_SCHEMA: dict[str, Any] = {
    "type": "object",
    "required": ["verdict", "evidence"],
    "properties": {
        "verdict": {"type": "string", "enum": ["supported", "weakly_supported", "contradicted", "unverified"]},
        "confidence": {"type": "string"},
        "evidence": {"type": "string"},
        "contradiction_note": {"type": "string"},
    },
}


def _cluster_grounded_claims(raw_claims: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Cluster semantically matching grounded claims across model families into consensus vs single-family outliers."""
    clusters: list[dict[str, Any]] = []
    for cl in raw_claims:
        tokens = _tokenize(f"{cl['claim']} {cl.get('numbers_dates', '')}")
        sids = set(cl["source_ids"])
        matched = None
        for existing in clusters:
            sim = _jaccard(existing["_tokens"], tokens)
            overlap_src = bool(existing["_sids"] & sids)
            if (overlap_src and sim >= 0.28) or sim >= 0.45:
                matched = existing
                break
        if matched is None:
            clusters.append(
                {
                    "claim_id": f"C{len(clusters) + 1:02d}",
                    "claim": cl["claim"],
                    "category": cl.get("category", "fact"),
                    "source_ids": sorted(sids),
                    "verbatim_quote": cl.get("verbatim_quote", ""),
                    "numbers_dates": cl.get("numbers_dates", ""),
                    "quote_grounded": bool(cl.get("quote_grounded", False)),
                    "extracted_by_families": [cl["model_family"]],
                    "extracted_by_models": [cl["model"]],
                    "count": 1,
                    "_tokens": set(tokens),
                    "_sids": set(sids),
                }
            )
        else:
            if cl["model_family"] not in matched["extracted_by_families"]:
                matched["extracted_by_families"].append(cl["model_family"])
            if cl["model"] not in matched["extracted_by_models"]:
                matched["extracted_by_models"].append(cl["model"])
            matched["count"] += 1
            matched["_sids"].update(sids)
            matched["source_ids"] = sorted(matched["_sids"])
            matched["_tokens"].update(tokens)
            # Prefer a claim variant that passed deterministic quote grounding
            if cl.get("quote_grounded") and not matched["quote_grounded"]:
                matched["quote_grounded"] = True
                matched["verbatim_quote"] = cl.get("verbatim_quote", "")

    out: list[dict[str, Any]] = []
    for c in clusters:
        c["extracted_by_families"] = sorted(c["extracted_by_families"])
        c["extracted_by_models"] = sorted(c["extracted_by_models"])
        c["is_consensus"] = len(c["extracted_by_families"]) >= 2
        c.pop("_tokens", None)
        c.pop("_sids", None)
        out.append(c)
    out.sort(key=lambda x: (-len(x["extracted_by_families"]), -int(x["quote_grounded"]), -x["count"], x["claim_id"]))
    return out


def render_research_markdown(result: dict[str, Any]) -> str:
    """Render Stage-4 cited Markdown research report with sources, verified consensus/outliers, disputes, and gaps."""
    sources = result.get("sources") or []
    src_lookup = {s["source_id"]: s for s in sources}
    claims = result.get("audited_claims") or []
    quarantined = result.get("quarantined_claims") or []
    gaps = result.get("evidence_gaps") or []
    skipped = result.get("skipped_sources") or []
    summary = result.get("summary") or {}

    def _cite_links(sids: list[str]) -> str:
        parts = []
        for sid in sids:
            meta = src_lookup.get(sid)
            if meta and meta["kind"] == "url":
                parts.append(f"[[{sid}]]({meta['uri']})")
            elif meta:
                parts.append(f"`[{sid}]`")
            else:
                parts.append(f"[{sid}]")
        return " ".join(parts)

    verified_consensus = [c for c in claims if c.get("audit_verdict") == "supported" and c.get("is_consensus")]
    verified_outliers = [c for c in claims if c.get("audit_verdict") == "supported" and not c.get("is_consensus")]
    disputed = [c for c in claims if c.get("audit_verdict") in ("weakly_supported", "contradicted")]
    unverified = [c for c in claims if c.get("audit_verdict") not in ("supported", "weakly_supported", "contradicted")]

    lines = [
        f"# Research Sweep: {result.get('query', '')}",
        "",
        (
            f"- **Sources Indexed:** {len(sources)} (`{len(skipped)}` skipped/blocked) | "
            f"**Extractor Families:** {', '.join(result.get('extractor_families') or [])} | "
            f"**Cross-Family Auditor:** `{result.get('audit_model')}`"
        ),
        (
            f"- **Claims Audited:** {len(claims)} (`{len(verified_consensus)}` verified consensus, "
            f"`{len(verified_outliers)}` verified single-family outliers, `{len(disputed)}` disputed/weak, "
            f"`{len(unverified)}` unverified, `{len(quarantined)}` citation-quarantined)"
        ),
        (
            f"- **Telemetry:** {summary.get('total_calls', 0)} calls, "
            f"cache={summary.get('cache_hit_pct', 0.0):.2f}%, "
            f"wall={summary.get('wall_s', 0.0):.2f}s, **cost=${summary.get('total_cost_usd', 0.0):.6f}**"
        ),
        "",
        "## Verified Consensus Findings (2+ Model Families & Fact-Checked)",
    ]
    if verified_consensus:
        for c in verified_consensus:
            fams = "+".join(c["extracted_by_families"])
            q_tag = "quote-verified" if c.get("quote_grounded") else "paraphrased"
            lines.append(
                f"- **{c['claim_id']}** ({c['category']} | {fams} | {q_tag}): {c['claim']} {_cite_links(c['source_ids'])}"
            )
            if c.get("verbatim_quote"):
                lines.append(f"  > \"{c['verbatim_quote']}\"")
    else:
        lines.append("- *(None)*")

    lines.extend(["", "## Verified Single-Family Outlier Catches"])
    if verified_outliers:
        for c in verified_outliers:
            fam = c["extracted_by_families"][0]
            lines.append(f"- **{c['claim_id']}** (`{fam}` | {c['category']}): {c['claim']} {_cite_links(c['source_ids'])}")
    else:
        lines.append("- *(None)*")

    lines.extend(["", "## Disputed, Weakly Supported, or Contradicted Claims"])
    if disputed:
        for c in disputed:
            note = c.get("audit_contradiction_note") or c.get("audit_evidence") or ""
            lines.append(
                f"- **{c['claim_id']}** [`{c['audit_verdict'].upper()}`]: {c['claim']} {_cite_links(c['source_ids'])} — *{note}*"
            )
    else:
        lines.append("- *(None)*")

    lines.extend(["", "## Evidence Gaps, Unverified & Quarantined Claims"])
    if unverified:
        for c in unverified:
            lines.append(f"- **[UNVERIFIED {c['claim_id']}]** {c['claim']} {_cite_links(c['source_ids'])} — *{c.get('audit_evidence', '')}*")
    if quarantined:
        lines.append(f"- **Citation-Quarantined Claims:** {len(quarantined)} dropped programmatically for missing/invalid `[S#]` IDs.")
    for g in gaps[:10]:
        lines.append(f"- **Gap:** {g}")
    if skipped:
        for sk in skipped[:8]:
            lines.append(f"- **Skipped Source:** `{sk['uri']}` ({sk['reason']})")
    if not (unverified or quarantined or gaps or skipped):
        lines.append("- *(No major evidence gaps detected)*")

    lines.extend(["", "## Source Registry", "", "| ID | Title | Location | Chars |", "|---|---|---|---:|"])
    for s in sources:
        loc = f"[{s['uri']}]({s['uri']})" if s["kind"] == "url" else f"`{s['uri']}`"
        title_clean = str(s["title"]).replace("|", "/")[:80]
        lines.append(f"| `{s['source_id']}` | {title_clean} | {loc} | {s['chars']:,} |")

    return "\n".join(lines) + "\n"


async def run_research(
    engine: SwarmEngine,
    *,
    models: list[ModelSpec],
    query: str,
    urls: list[str] | None = None,
    urls_file: str | Path | None = None,
    corpus_dir: str | Path | None = None,
    globs: list[str] | None = None,
    search_cmd: str | None = None,
    audit_model: ModelSpec | str = "auto",
    sources_per_batch: int = 3,
    max_sources: int = 16,
    max_source_chars: int = 14000,
    max_audit_claims: int = 24,
    max_tokens: int = 900,
    temperature: float = 0.2,
    report_md: str | Path | None = None,
    dry_run: bool = False,
) -> dict[str, Any]:
    """Execute the 4-stage grounded multi-model research sweep."""
    t0 = time.monotonic()
    sys_one_models = [m.canonical for m in models if m.is_system_one]
    if sys_one_models:
        raise ValueError(
            f"research requires generative claim-extraction models; System One classifier(s) {sys_one_models} only support `map` classification"
        )
    resolved_audit = (
        audit_model
        if isinstance(audit_model, ModelSpec)
        else pick_cross_family_model(models, preferred=audit_model)
    )
    if resolved_audit.is_system_one:
        raise ValueError(
            f"research audit requires freeform JSON evidence; System One classifier '{resolved_audit.canonical}' cannot be used as audit_model"
        )
    engine.register_run(
        "research",
        {
            "query": query,
            "models": [m.canonical for m in models],
            "audit_model": resolved_audit.canonical,
            "max_sources": max_sources,
        },
    )

    # Stage 1: Gather & Index [S1]..[Sn]
    sources, skipped = await gather_sources(
        query=query,
        urls=urls,
        urls_file=urls_file,
        corpus_dir=corpus_dir,
        globs=globs,
        search_cmd=search_cmd,
        max_sources=max_sources,
        max_source_chars=max_source_chars,
    )
    if not sources:
        return {
            "mode": "research",
            "run_id": engine.run_id,
            "query": query,
            "sources": [],
            "skipped_sources": skipped,
            "audited_claims": [],
            "quarantined_claims": [],
            "evidence_gaps": ["No readable sources gathered."],
            "summary": {"total_calls": 0, "ok": 0, "total_cost_usd": 0.0, "wall_s": round(time.monotonic() - t0, 2)},
        }

    # Chunk sources into batches so every model family scans every source cleanly without context overload
    chunk_size = max(1, int(sources_per_batch))
    chunks: list[list[SourceRecord]] = [sources[i : i + chunk_size] for i in range(0, len(sources), chunk_size)]
    extract_sys = _research_extract_system_prompt()
    extract_shared = f"=== RESEARCH QUERY ===\n{query}"

    extract_tasks: list[AgentTask] = []
    for spec in models:
        for c_idx, chunk in enumerate(chunks):
            ids_label = ",".join(s.source_id for s in chunk)
            src_block = "\n\n".join(
                f"=== SOURCE [{s.source_id}] | {s.title} | {s.uri} ===\n{s.text}" for s in chunk
            )
            extract_tasks.append(
                AgentTask(
                    item_key=f"res:extract:{spec.canonical}:b{c_idx:02d}:{ids_label}",
                    agent_id=f"{spec.family}_b{c_idx:02d}",
                    item_id=f"batch_{c_idx:02d}",
                    spec=spec,
                    system_prompt=extract_sys,
                    shared_context=extract_shared,
                    user_prompt=(
                        f"Batch {c_idx + 1} of {len(chunks)} (sources: {ids_label}). "
                        "Extract concrete, strictly grounded claims for the query from these sources. "
                        "Only list `evidence_gaps` for details missing within THIS batch's own topic scope:\n\n"
                        f"{src_block}"
                    ),
                    phase="research_extract",
                    max_tokens=max_tokens,
                    temperature=temperature,
                    expect_json=True,
                    json_schema=_EXTRACT_SCHEMA,
                    metadata={"source_ids": [s.source_id for s in chunk]},
                )
            )

    audit_sys = _research_audit_system_prompt()
    if dry_run:
        est_ext = engine.dry_run_estimate(extract_tasks)
        est_claims = min(max_audit_claims, len(chunks) * 5)
        mock_aud = [
            AgentTask(
                item_key=f"res:audit:mock_{i:02d}",
                agent_id=f"auditor_{i:02d}",
                item_id=f"C{i + 1:02d}",
                spec=resolved_audit,
                system_prompt=audit_sys,
                shared_context=extract_shared,
                user_prompt="x" * 1600,
                phase="research_audit",
                max_tokens=300,
                temperature=0.1,
                expect_json=True,
            )
            for i in range(est_claims)
        ]
        est_aud = engine.dry_run_estimate(mock_aud)
        tot = round(est_ext["est_cost_usd"] + est_aud["est_cost_usd"], 6)
        return {
            "dry_run": True,
            "mode": "research",
            "sources_gathered": len(sources),
            "sources_skipped": len(skipped),
            "extract_estimate": est_ext,
            "audit_estimate": est_aud,
            "total_est_cost_usd": tot,
            "within_budget": (engine.budget_usd <= 0) or (tot <= engine.budget_usd),
        }

    # Stage 2: Heterogeneous Claim Extraction + Programmatic Citation Grounding Gate
    extract_outcomes = await engine.run_batch(extract_tasks, session_scope="res-extract")
    valid_source_map = {s.source_id: s for s in sources}
    grounded_raw: list[dict[str, Any]] = []
    quarantined: list[dict[str, Any]] = []
    gaps_seen: list[str] = []

    for o in extract_outcomes:
        if o.status != "ok" or not o.parse_ok or not isinstance(o.parsed, dict):
            continue
        for g in o.parsed.get("evidence_gaps") or []:
            gs = str(g).strip()
            if gs and gs not in gaps_seen:
                gaps_seen.append(gs)

        allowed_batch_sids = set(o.task.metadata.get("source_ids") or valid_source_map.keys())
        for raw_cl in o.parsed.get("claims") or []:
            if not isinstance(raw_cl, dict):
                continue
            claim_txt = str(raw_cl.get("claim") or "").strip()
            raw_sids = raw_cl.get("source_ids")
            if not claim_txt or not isinstance(raw_sids, list):
                quarantined.append({"model": o.task.spec.canonical, "claim": claim_txt, "reason": "Missing claim or source_ids list"})
                continue
            clean_sids = [str(s).strip().upper().strip("[]") for s in raw_sids if isinstance(s, str)]
            valid_sids = [s for s in clean_sids if _SOURCE_ID_RE.match(s) and s in valid_source_map and s in allowed_batch_sids]
            invalid_sids = [s for s in clean_sids if s not in valid_sids]
            if not valid_sids:
                quarantined.append(
                    {
                        "model": o.task.spec.canonical,
                        "model_family": o.task.spec.family,
                        "claim": claim_txt,
                        "raw_source_ids": clean_sids,
                        "reason": f"Invalid or out-of-batch source_ids: {invalid_sids or clean_sids}",
                    }
                )
                continue

            quote = str(raw_cl.get("verbatim_quote") or "").strip()
            raw_nd = raw_cl.get("numbers_dates")
            if isinstance(raw_nd, list):
                numbers_dates = ", ".join(str(x).strip() for x in raw_nd if str(x).strip())
            else:
                numbers_dates = str(raw_nd or "").strip()
            cited_texts = [valid_source_map[sid].text for sid in valid_sids]
            quote_ok = check_quote_grounding(quote, cited_texts) if quote else False
            grounded_raw.append(
                {
                    "claim": claim_txt,
                    "category": str(raw_cl.get("category") or "fact").strip().lower(),
                    "source_ids": valid_sids,
                    "verbatim_quote": quote,
                    "numbers_dates": numbers_dates,
                    "confidence": str(raw_cl.get("confidence") or "medium").strip().lower(),
                    "quote_grounded": quote_ok,
                    "model": o.task.spec.canonical,
                    "model_family": o.task.spec.family,
                }
            )

    clustered = _cluster_grounded_claims(grounded_raw)[:max_audit_claims]

    # Stage 3: Cross-Family Adversarial Fact-Check
    audit_tasks: list[AgentTask] = []
    for cl in clustered:
        excerpts = []
        for sid in cl["source_ids"][:3]:
            src = valid_source_map[sid]
            ex = _extract_excerpt(cl.get("verbatim_quote", ""), src.text, window=1400)
            excerpts.append(f"--- SOURCE [{sid}] ({src.title}) ---\n{ex}")
        up = (
            f"=== CLAIM TO AUDIT ({cl['claim_id']}) ===\n"
            f"Claim: {cl['claim']}\n"
            f"Category: {cl['category']} | Cited IDs: {cl['source_ids']} | Quote match: {cl['quote_grounded']}\n"
            f"Verbatim Quote: \"{cl.get('verbatim_quote', '')}\"\n"
            f"Numbers/Dates: {cl.get('numbers_dates', '')}\n\n"
            f"=== CITED SOURCE EXCERPTS ===\n" + "\n\n".join(excerpts)
        )
        audit_tasks.append(
            AgentTask(
                item_key=f"res:audit:{cl['claim_id']}:{resolved_audit.canonical}",
                agent_id=f"auditor_{cl['claim_id']}",
                item_id=cl["claim_id"],
                spec=resolved_audit,
                system_prompt=audit_sys,
                shared_context=extract_shared,
                user_prompt=up,
                phase="research_audit",
                max_tokens=350,
                temperature=0.1,
                expect_json=True,
                json_schema=_AUDIT_SCHEMA,
            )
        )

    audit_outcomes = await engine.run_batch(audit_tasks, session_scope="res-audit")
    audit_by_id = {o.task.item_id: o for o in audit_outcomes}

    audited_claims: list[dict[str, Any]] = []
    verdict_counts: dict[str, int] = defaultdict(int)
    for cl in clustered:
        ao = audit_by_id.get(cl["claim_id"])
        if ao and ao.status == "ok" and ao.parse_ok and isinstance(ao.parsed, dict):
            verdict = str(ao.parsed.get("verdict") or "unverified").strip().lower()
            ev = str(ao.parsed.get("evidence") or "").strip()
            cnote = str(ao.parsed.get("contradiction_note") or "").strip()
        else:
            verdict = "unverified"
            ev = ao.error if ao else "Audit not executed"
            cnote = ""
        verdict_counts[verdict] += 1
        audited_claims.append(
            {
                **cl,
                "audit_verdict": verdict,
                "audit_evidence": ev,
                "audit_contradiction_note": cnote,
            }
        )

    all_outcomes: list[TaskOutcome] = [*extract_outcomes, *audit_outcomes]
    pt = sum(o.prompt_tokens for o in all_outcomes)
    ct = sum(o.cached_tokens for o in all_outcomes)
    summary = {
        "total_calls": len(all_outcomes),
        "ok": sum(1 for o in all_outcomes if o.status == "ok"),
        "parse_error": sum(1 for o in all_outcomes if o.status == "parse_error"),
        "error": sum(1 for o in all_outcomes if o.status == "error"),
        "budget_exceeded": sum(1 for o in all_outcomes if o.status == "budget_exceeded"),
        "sources_indexed": len(sources),
        "sources_skipped": len(skipped),
        "raw_claims_grounded": len(grounded_raw),
        "claims_quarantined": len(quarantined),
        "claims_audited": len(audited_claims),
        "verdict_counts": dict(verdict_counts),
        "cross_family_audit": resolved_audit.family not in {m.family for m in models},
        "prompt_tokens": pt,
        "cached_tokens": ct,
        "cache_hit_pct": round((100.0 * ct / pt), 2) if pt > 0 else 0.0,
        "completion_tokens": sum(o.completion_tokens for o in all_outcomes),
        "total_cost_usd": round(sum(o.cost_usd for o in all_outcomes), 6),
        "wall_s": round(time.monotonic() - t0, 2),
    }

    result: dict[str, Any] = {
        "mode": "research",
        "run_id": engine.run_id,
        "query": query,
        "extractor_models": [m.canonical for m in models],
        "extractor_families": sorted({m.family for m in models}),
        "audit_model": resolved_audit.canonical,
        "summary": summary,
        "sources": [s.to_meta() for s in sources],
        "skipped_sources": skipped,
        "audited_claims": audited_claims,
        "quarantined_claims": quarantined,
        "evidence_gaps": gaps_seen,
        "shard_telemetry": engine.shard_telemetry,
    }
    md_text = render_research_markdown(result)
    result["report_markdown"] = md_text
    if report_md:
        rp = Path(report_md).expanduser()
        rp.parent.mkdir(parents=True, exist_ok=True)
        rp.write_text(md_text, encoding="utf-8")
    engine.update_summary(summary)
    return result
