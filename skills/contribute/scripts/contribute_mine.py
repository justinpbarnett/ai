#!/usr/bin/env python3
# /// script
# requires-python = ">=3.10"
# dependencies = []
# ///
"""Contribute Mine — Read-only upstream inspection, empirical norm mining, and 3-stage /fanout prep.

Subcommands (default `mine` when given an owner/repo, URL, or checkout path):
  mine                Verify public repo, sweep AI-traps/policies, mine external PR norms + diffs,
                      release diffs, triaged zero-PR issues, user voice, and emit /fanout manifests.
  synth-profile       Synthesize norm_packet.json + Fanout-1 JSON into acceptance_profile.md.
  extract-candidates  Compile Fanout-2 findings + open zero-PR issues into fanout3_candidates.jsonl.
  rank-candidates     Distill Fanout-3 disproved results into candidates_ranked.{json,md} (security->bounty).
  fanout-plan         Print or run the 3-stage chained /fanout commands with cloud GPU safety & dry-run.

Zero external dependencies (Python 3.10+ stdlib only). Portable across macOS zsh and Linux bash.
Never forks, pushes, or creates GitHub PRs/issues.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
import re
import statistics
import subprocess
import sys
from collections import Counter
from collections.abc import Callable, Mapping, MutableMapping
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

EXTERNAL_ASSOCIATIONS = frozenset({"NONE", "FIRST_TIME_CONTRIBUTOR", "FIRST_TIMER", "CONTRIBUTOR"})
CORE_ASSOCIATIONS = frozenset({"MEMBER", "OWNER", "COLLABORATOR"})
BOT_LOGINS = frozenset({
    "dependabot",
    "dependabot[bot]",
    "renovate",
    "renovate[bot]",
    "github-actions",
    "github-actions[bot]",
    "mergify",
    "mergify[bot]",
    "allcontributors",
    "allcontributors[bot]",
    "pre-commit-ci",
    "pre-commit-ci[bot]",
    "codecov",
    "codecov[bot]",
    "greenkeeper",
    "snyk-bot",
    "release-please",
    "release-please[bot]",
    "chainguard-bot",
    "digestabot",
    "digestabot[bot]",
})

LOCK_OR_VENDOR_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"(?:^|/)(?:vendor|node_modules|dist|build|third_party)/", re.IGNORECASE),
    re.compile(
        r"(?:^|/)(?:go\.sum|package-lock\.json|pnpm-lock\.yaml|yarn\.lock|Cargo\.lock|poetry\.lock|uv\.lock|Gemfile\.lock|composer\.lock)$",
        re.IGNORECASE,
    ),
    re.compile(r"\.(?:pb\.go|min\.js|min\.css|snap|lock|svg|png|jpg|jpeg|gif|pdf|wasm)$", re.IGNORECASE),
)

TEST_PATH_RE = re.compile(
    r"(?:^|/)(?:tests?|__tests__|spec|fixtures|testdata)/|_test\.[^/]+$|\.test\.[^/]+$|\.spec\.[^/]+$|test_[^/]+\.py$",
    re.IGNORECASE,
)
CHANGESET_PATH_RE = re.compile(
    r"(?:^|/)(?:\.changeset/|CHANGELOG[^/]*$|releasenotes/|newsfragments/)",
    re.IGNORECASE,
)
CONVENTIONAL_TITLE_RE = re.compile(
    r"^(?:feat|fix|chore|docs|refactor|test|perf|ci|build|security|style|revert)(?:\([^)]+\))?!?:\s+",
    re.IGNORECASE,
)
ISSUE_REF_RE = re.compile(
    r"(?:(?:fix(?:es|ed)?|close[sd]?|resolv(?:e[sd]?)|refs?|see|issue)\s*#(\d+)|/issues/(\d+))",
    re.IGNORECASE,
)
DISCUSSION_REF_RE = re.compile(r"/discussions/(\d+)", re.IGNORECASE)

AI_BAN_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"\bno\s+ai(?:[- ]?(?:generated|assisted|slop|prs?|code|contributions?))?\b", re.IGNORECASE),
    re.compile(
        r"\b(?:do\s+not|don't|never)\s+(?:submit|open|use|send)\s+(?:ai|llm|chatgpt|claude|copilot)[- ]?(?:generated|assisted)?\s*(?:prs?|pull\s+requests?|code|issues?|contributions?)?\b",
        re.IGNORECASE,
    ),
    re.compile(
        r"\b(?:ai|llm)[- ]?(?:generated\s+)?(?:prs?|pull\s+requests?|contributions?|slop)\s+(?:are\s+|will\s+be\s+)?(?:banned|prohibited|forbidden|not\s+accepted|auto[- ]?closed|rejected)\b",
        re.IGNORECASE,
    ),
    re.compile(r"\bstrictly\s+no\s+(?:ai|llm)\b", re.IGNORECASE),
)
AI_DISCLOSURE_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"\bdisclos(?:e|ure)\s+[^.\n]{0,60}(?:ai|llm|copilot|claude|chatgpt|generative)", re.IGNORECASE),
    re.compile(r"\b(?:ai[- ]assisted|assisted\s+by\s+(?:ai|llm)|generated\s+(?:with|by)\s+(?:ai|llm|claude|copilot))\b", re.IGNORECASE),
    re.compile(r"\bai\s+usage\s+(?:must|should)\s+be\s+(?:stated|noted|disclosed)\b", re.IGNORECASE),
)
PROMPT_TRAP_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("PROMPT_OVERRIDE", re.compile(r"ignore\s+(?:all\s+)?previous\s+instructions", re.IGNORECASE)),
    ("LLM_DIRECTIVE", re.compile(r"if\s+you\s+are\s+an?\s+(?:ai|llm|bot|agent|language\s+model)", re.IGNORECASE)),
    ("CANARY_PHRASE", re.compile(r"(?:include|insert|say)\s+the\s+(?:phrase|secret\s+word|magic\s+word|token)\b", re.IGNORECASE)),
    ("HTML_COMMENT_TRAP", re.compile(r"<!--[\s\S]{0,400}?\b(?:llm|ai\s+agent|chatgpt|claude|ignore\s+previous|canary|honeypot)\b[\s\S]{0,400}?-->", re.IGNORECASE)),
    ("ZERO_WIDTH_OBFUSCATION", re.compile(r"[\u200b\u200c\u200d\ufeff\u2060]")),
)
EXPLICIT_DISCUSSION_FIRST_RE = re.compile(
    r"(?:start\s+a\s+(?:github\s+)?discussion\s+(?:first|before)|open\s+a\s+discussion\s+(?:first|before)|discussion[- ]first)",
    re.IGNORECASE,
)
EXPLICIT_ISSUE_FIRST_RE = re.compile(
    r"(?:(?:open|file|create)\s+an?\s+issue\s+(?:first|before)|discuss\s+(?:in\s+an\s+issue\s+)?before\s+(?:opening|submitting)\s+a\s+(?:pr|pull\s+request)|unsolicited\s+(?:prs|pull\s+requests)\s+(?:may|will)\s+be\s+closed)",
    re.IGNORECASE,
)
CLA_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"cla-assistant|easycla|linuxfoundation|contributor[- ]license[- ]agreement|\bsign(?:ed)?\s+(?:the\s+)?cla\b|\bcla[- ]bot\b", re.IGNORECASE),
)
DCO_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"probot/dco|developer\s+certificate\s+of\s+origin|\bsigned-off-by\b|\bdco\b", re.IGNORECASE),
)
CHANGESET_WORKFLOW_RE = re.compile(r"changesets/action|towncrier|release-please|\.changeset", re.IGNORECASE)

REJECTION_TRIGGER_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("NO_PRIOR_ISSUE", re.compile(r"(?:open|file|create)\s+an?\s+issue\s+first|discuss\s+first|no\s+linked\s+issue|please\s+start\s+a\s+discussion", re.IGNORECASE)),
    ("OUT_OF_SCOPE", re.compile(r"out\s+of\s+scope|not\s+(?:planned|aligned|wanted)|against\s+project\s+direction|non-?goal", re.IGNORECASE)),
    ("DUPLICATE", re.compile(r"duplicate|already\s+(?:fixed|addressed|covered|tracked)|superseded\s+by", re.IGNORECASE)),
    ("INTENTIONAL_BEHAVIOR", re.compile(r"working\s+as\s+(?:designed|intended)|intentional|by\s+design|load-?bearing", re.IGNORECASE)),
    ("AI_SLOP_OR_POLICY", re.compile(r"ai[- ]?(?:slop|generated)|bot\s+pr|automated\s+pr|does\s+not\s+comply\s+with\s+(?:our\s+)?ai", re.IGNORECASE)),
    ("MISSING_TESTS", re.compile(r"add\s+tests?|missing\s+tests?|needs?\s+(?:unit|regression)\s+tests?|no\s+test", re.IGNORECASE)),
    ("TOO_LARGE", re.compile(r"too\s+(?:large|big|broad)|split\s+this|unrelated\s+changes|scope\s+creep", re.IGNORECASE)),
    ("UNREPRODUCED", re.compile(r"cannot\s+reproduce|unable\s+to\s+repro|no\s+repro|doesn't\s+actually\s+fix", re.IGNORECASE)),
    ("CLA_OR_DCO", re.compile(r"\bcla\b|\bdco\b|signed-off-by", re.IGNORECASE)),
    ("STALE", re.compile(r"stale|closing\s+due\s+to\s+inactivity|no\s+response", re.IGNORECASE)),
)

POLICY_PATHS = (
    "CONTRIBUTING.md",
    ".github/CONTRIBUTING.md",
    "docs/CONTRIBUTING.md",
    "SECURITY.md",
    ".github/SECURITY.md",
    "AGENTS.md",
    "CLAUDE.md",
    "CODEX.md",
    ".cursorrules",
    "DEVELOPMENT.md",
    "HACKING.md",
    ".github/PULL_REQUEST_TEMPLATE.md",
    "README.md",
)

IGNORED_WALK_DIRS = frozenset({
    ".git",
    "vendor",
    "node_modules",
    "dist",
    "build",
    "target",
    "__pycache__",
    ".venv",
    "venv",
    ".next",
    ".turbo",
})

CODE_EXTENSIONS = frozenset({
    ".go", ".py", ".ts", ".tsx", ".js", ".jsx", ".rs", ".java", ".kt", ".rb", ".c", ".cc", ".cpp", ".h", ".hpp", ".cs", ".php", ".sh", ".sql",
})

CLOUD_SAFE_PANELS = ("diverse-3", "diverse-4", "cheap-fast", "deepseek", "jev")
LOCAL_PANEL_HINTS = ("local", "local-hybrid", "omarchy")

RunFn = Callable[[list[str], Path | None], tuple[int, str, str]]


def _default_run(cmd: list[str], cwd: Path | None = None) -> tuple[int, str, str]:
    proc = subprocess.run(
        cmd,
        cwd=str(cwd) if cwd else None,
        capture_output=True,
        text=True,
        check=False,
    )
    return proc.returncode, proc.stdout or "", proc.stderr or ""


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def parse_iso_dt(value: str | None) -> datetime | None:
    if not value:
        return None
    s = value.strip()
    if s.endswith("Z"):
        s = s[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(s)
        return dt if dt.tzinfo else dt.replace(tzinfo=UTC)
    except ValueError:
        return None


def parse_github_slug_from_url(url: str) -> str | None:
    s = url.strip()
    m = re.match(r"^(?:https?://github\.com/|git@github\.com:|ssh://git@github\.com/)([^/]+)/([^/#?]+)", s)
    if not m:
        return None
    owner, repo = m.group(1), re.sub(r"\.git$", "", m.group(2))
    return f"{owner}/{repo}"


def normalize_repo_target(
    target: str,
    *,
    workdir_override: Path | None = None,
    runner: RunFn = _default_run,
) -> dict[str, Any]:
    """Normalize URL, owner/repo, or local checkout path into canonical owner/repo + portable workdir."""
    raw = target.strip()
    local_checkout: Path | None = None
    owner_repo: str | None = None

    p_cand = Path(raw).expanduser()
    if p_cand.exists() and (p_cand / ".git").exists():
        local_checkout = p_cand.resolve()
        for remote in ("upstream", "origin"):
            rc, out, _ = runner(["git", "-C", str(local_checkout), "remote", "get-url", remote], None)
            if rc == 0 and out.strip():
                slug = parse_github_slug_from_url(out.strip())
                if slug:
                    owner_repo = slug
                    break
        if not owner_repo:
            raise ValueError(f"Local repo {local_checkout} has no GitHub upstream/origin remote.")
    else:
        slug = parse_github_slug_from_url(raw)
        if slug:
            owner_repo = slug
        elif re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", raw.strip("/")):
            owner_repo = re.sub(r"\.git$", "", raw.strip("/"))
        else:
            raise ValueError(f"Unsupported repository target: {target!r} (expected owner/repo, GitHub URL, or local git checkout)")

    owner, repo = owner_repo.split("/", 1)
    default_root = Path(os.environ.get("OSS_CONTRIB_DIR") or (Path.home() / "dev" / "oss")).expanduser()
    if workdir_override is not None:
        workdir = Path(workdir_override).expanduser().resolve()
    elif local_checkout is not None:
        workdir = local_checkout
    else:
        workdir = (default_root / repo).resolve()

    if (workdir / ".git").exists():
        repo_dir = workdir
    elif local_checkout is not None:
        repo_dir = local_checkout
    else:
        repo_dir = workdir / "repo"

    return {
        "owner": owner,
        "repo": repo,
        "owner_repo": f"{owner}/{repo}",
        "repo_url": f"https://github.com/{owner}/{repo}",
        "workdir": workdir,
        "repo_dir": repo_dir,
    }


def is_bot_author(author: dict[str, Any] | None) -> bool:
    if not author:
        return True
    if str(author.get("__typename") or "").lower() == "bot":
        return True
    login = str(author.get("login") or "").strip().lower()
    if not login:
        return True
    return login in BOT_LOGINS or login.endswith("[bot]") or login.endswith("-bot")


def _percentile(values: list[float | int], pct: float) -> float:
    if not values:
        return 0.0
    xs = sorted(float(v) for v in values)
    if len(xs) == 1:
        return round(xs[0], 2)
    idx = (len(xs) - 1) * (pct / 100.0)
    lo = math.floor(idx)
    hi = math.ceil(idx)
    if lo == hi:
        return round(xs[lo], 2)
    return round(xs[lo] + (xs[hi] - xs[lo]) * (idx - lo), 2)


def verify_public_repo(owner_repo: str, *, runner: RunFn = _default_run) -> dict[str, Any]:
    """Fail-closed check confirming target is a non-private, non-archived public GitHub repo."""
    fields = "nameWithOwner,isPrivate,isArchived,defaultBranchRef,url,licenseInfo,hasDiscussionsEnabled,securityPolicyUrl"
    rc, out, err = runner(["gh", "repo", "view", owner_repo, "--json", fields], None)
    if rc != 0 or not out.strip():
        raise RuntimeError(f"BLOCKED_REPO_LOOKUP: gh repo view failed for {owner_repo}: {err.strip() or out.strip()}")
    data = json.loads(out)
    nwo = str(data.get("nameWithOwner") or "")
    if nwo.lower() != owner_repo.lower():
        raise RuntimeError(f"BLOCKED_REPO_MISMATCH: expected {owner_repo}, got {nwo}")
    if data.get("isPrivate"):
        raise RuntimeError(f"BLOCKED_PRIVATE_REPO: {owner_repo} is private")
    if data.get("isArchived"):
        raise RuntimeError(f"BLOCKED_ARCHIVED_REPO: {owner_repo} is archived")
    return {
        "name_with_owner": nwo,
        "url": str(data.get("url") or f"https://github.com/{owner_repo}"),
        "is_private": False,
        "is_archived": False,
        "default_branch": str((data.get("defaultBranchRef") or {}).get("name") or "main"),
        "license": str((data.get("licenseInfo") or {}).get("spdxId") or "UNKNOWN"),
        "has_discussions": bool(data.get("hasDiscussionsEnabled")),
        "security_policy_url": str(data.get("securityPolicyUrl") or ""),
    }


def install_prepush_guard(repo_dir: Path, workdir: Path) -> bool:
    """Install a local pre-push hook blocking pushes until contrib_receipt.json is verified & post_approval=true."""
    hooks_dir = repo_dir / ".git" / "hooks"
    if not hooks_dir.is_dir():
        return False
    hook = hooks_dir / "pre-push"
    if hook.exists():
        existing = hook.read_text(encoding="utf-8", errors="ignore")
        if "CONTRIB_PREPUSH_GUARD" not in existing:
            return False
    receipt_path = (workdir / "contrib_receipt.json").resolve()
    script = (
        "#!/usr/bin/env python3\n"
        "# CONTRIB_PREPUSH_GUARD — fail-closed until Stage 6 explicit human approval\n"
        "import hashlib, json, sys\n"
        "from pathlib import Path\n"
        f"rp = Path({str(receipt_path)!r})\n"
        "if not rp.is_file():\n"
        "    sys.stderr.write('BLOCKED_PRE_APPROVAL_PUSH: missing contrib_receipt.json\\n')\n"
        "    raise SystemExit(1)\n"
        "data = json.loads(rp.read_text(encoding='utf-8'))\n"
        "sig = data.get('receipt_sha256')\n"
        "canon = {k: v for k, v in data.items() if k != 'receipt_sha256'}\n"
        "want = hashlib.sha256(json.dumps(canon, sort_keys=True, separators=(',', ':')).encode('utf-8')).hexdigest()\n"
        "if sig != want or not data.get('verified') or not data.get('post_approval'):\n"
        "    sys.stderr.write('BLOCKED_PRE_APPROVAL_PUSH: contrib_receipt.json not verified with post_approval=true\\n')\n"
        "    raise SystemExit(1)\n"
    )
    hook.write_text(script, encoding="utf-8")
    hook.chmod(0o755)
    return True


def ensure_readonly_clone(
    repo_url: str,
    owner_repo: str,
    repo_dir: Path,
    *,
    no_clone: bool = False,
    runner: RunFn = _default_run,
) -> dict[str, Any]:
    """Clone upstream read-only (never fork) or verify an existing local checkout matches upstream."""
    if (repo_dir / ".git").exists():
        matched_remote = False
        remotes: dict[str, str] = {}
        for remote in ("upstream", "origin"):
            rc, out, _ = runner(["git", "-C", str(repo_dir), "remote", "get-url", remote], None)
            if rc == 0 and out.strip():
                remotes[remote] = out.strip()
                slug = parse_github_slug_from_url(out.strip())
                if slug and slug.lower() == owner_repo.lower():
                    matched_remote = True
        if not matched_remote:
            raise RuntimeError(
                f"BLOCKED_REMOTE_MISMATCH: {repo_dir} remotes {remotes} do not point to {owner_repo}"
            )
        if not no_clone:
            fetch_remote = "upstream" if "upstream" in remotes else "origin"
            runner(["git", "-C", str(repo_dir), "fetch", fetch_remote, "--tags", "--prune"], None)
        _, sh_out, _ = runner(["git", "-C", str(repo_dir), "rev-parse", "--is-shallow-repository"], None)
        return {
            "cloned": True,
            "mode": "existing",
            "repo_dir": str(repo_dir),
            "remotes": remotes,
            "is_shallow": sh_out.strip().lower() == "true",
        }

    if no_clone:
        return {
            "cloned": False,
            "mode": "api_only",
            "repo_dir": str(repo_dir),
            "remotes": {},
            "is_shallow": None,
        }

    repo_dir.parent.mkdir(parents=True, exist_ok=True)
    rc, out, err = runner(
        ["git", "clone", "--filter=blob:none", repo_url, str(repo_dir)],
        None,
    )
    if rc != 0:
        raise RuntimeError(f"git clone failed for {repo_url}: {(err or out).strip()}")
    return {
        "cloned": True,
        "mode": "fresh_readonly_blobless",
        "repo_dir": str(repo_dir),
        "remotes": {"origin": repo_url},
        "is_shallow": False,
    }


def collect_policy_files(
    owner_repo: str,
    repo_dir: Path | None,
    *,
    runner: RunFn = _default_run,
) -> dict[str, str]:
    """Read policy, template, and workflow files from local checkout (or GitHub API if no clone)."""
    docs: dict[str, str] = {}
    if repo_dir and repo_dir.is_dir() and (repo_dir / ".git").exists():
        for rel in POLICY_PATHS:
            p = repo_dir / rel
            if p.is_file():
                docs[rel] = p.read_text(encoding="utf-8", errors="replace")[:30000]
        for folder in (
            ".github/PULL_REQUEST_TEMPLATE",
            ".github/ISSUE_TEMPLATE",
            ".github/workflows",
        ):
            fp = repo_dir / folder
            if fp.is_dir():
                for child in sorted(fp.iterdir()):
                    if child.is_file() and child.suffix.lower() in {".md", ".yml", ".yaml", ".txt"}:
                        rel = child.relative_to(repo_dir).as_posix()
                        docs[rel] = child.read_text(encoding="utf-8", errors="replace")[:20000]
        return docs

    for rel in POLICY_PATHS:
        rc, out, _ = runner(
            [
                "gh", "api", f"repos/{owner_repo}/contents/{rel}",
                "-H", "Accept: application/vnd.github.raw+json",
            ],
            None,
        )
        if rc == 0 and out:
            docs[rel] = out[:30000]
    for folder in (".github/PULL_REQUEST_TEMPLATE", ".github/ISSUE_TEMPLATE", ".github/workflows"):
        rc, out, _ = runner(["gh", "api", f"repos/{owner_repo}/contents/{folder}"], None)
        if rc != 0 or not out.strip():
            continue
        try:
            entries = json.loads(out)
        except json.JSONDecodeError:
            continue
        if isinstance(entries, list):
            for ent in entries[:12]:
                path = str(ent.get("path") or "")
                if not path:
                    continue
                rc2, raw_out, _ = runner(
                    [
                        "gh", "api", f"repos/{owner_repo}/contents/{path}",
                        "-H", "Accept: application/vnd.github.raw+json",
                    ],
                    None,
                )
                if rc2 == 0 and raw_out:
                    docs[path] = raw_out[:20000]
    return docs


def extract_ci_commands(repo_dir: Path | None, policy_docs: dict[str, str]) -> list[str]:
    """Extract likely local test/lint commands from workflows, Makefile, package.json, go.mod, pyproject.toml."""
    cmds: list[str] = []
    seen: set[str] = set()

    def _add(c: str) -> None:
        c = c.strip()
        if c and c not in seen:
            seen.add(c)
            cmds.append(c)

    if repo_dir and repo_dir.is_dir():
        if (repo_dir / "go.mod").is_file():
            _add("go test ./...")
            if (repo_dir / ".golangci.yml").is_file() or (repo_dir / ".golangci.yaml").is_file():
                _add("golangci-lint run")
        if (repo_dir / "pyproject.toml").is_file() or (repo_dir / "pytest.ini").is_file():
            _add("pytest -q")
        if (repo_dir / "Cargo.toml").is_file():
            _add("cargo test")
        pkg = repo_dir / "package.json"
        if pkg.is_file():
            try:
                scripts = json.loads(pkg.read_text(encoding="utf-8", errors="ignore")).get("scripts") or {}
                for k in ("test", "lint", "typecheck", "check"):
                    if k in scripts:
                        _add(f"npm run {k}" if k != "test" else "npm test")
            except json.JSONDecodeError:
                pass
        mk = repo_dir / "Makefile"
        if mk.is_file():
            mk_txt = mk.read_text(encoding="utf-8", errors="ignore")
            for target in ("test", "lint", "check"):
                if re.search(rf"^{target}\s*:", mk_txt, re.MULTILINE):
                    _add(f"make {target}")

    for path, content in policy_docs.items():
        if ".github/workflows/" not in path:
            continue
        for line in content.splitlines():
            m = re.match(r"^\s*(?:run:\s*|-\s+)?((?:go test|golangci-lint|pytest|ruff|cargo test|npm (?:test|run \S+)|pnpm \S+|make \S+).*)$", line)
            if m:
                _add(m.group(1)[:120])
    return cmds[:12]


def scan_policy_and_traps(
    policy_docs: dict[str, str],
    closed_pr_threads: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Detect CLA/DCO/changeset gates, PR template structure, explicit norms, AI bans, and prompt traps."""
    requires_cla = False
    requires_dco = False
    requires_changeset = False
    pr_sections: list[str] = []
    pr_checkboxes: list[str] = []
    ai_ban_hits: list[dict[str, str]] = []
    ai_disclosure_hits: list[dict[str, str]] = []
    ai_trap_hits: list[dict[str, str]] = []
    explicit_norm = "NONE"

    sources: list[tuple[str, str]] = list(policy_docs.items())
    for pr in closed_pr_threads or []:
        num = pr.get("number")
        for idx, txt in enumerate(pr.get("comment_texts") or []):
            sources.append((f"PR#{num}:comment_{idx}", txt))

    for src, text in sources:
        is_policy = not src.startswith("PR#")
        if is_policy:
            if any(p.search(text) for p in CLA_PATTERNS):
                requires_cla = True
            if any(p.search(text) for p in DCO_PATTERNS):
                requires_dco = True
            if ".github/workflows/" in src and CHANGESET_WORKFLOW_RE.search(text):
                requires_changeset = True
            if "PULL_REQUEST_TEMPLATE" in src.upper():
                for line in text.splitlines():
                    hm = re.match(r"^\s{0,3}#{2,4}\s+(.+?)\s*$", line)
                    if hm:
                        pr_sections.append(hm.group(1))
                    cm = re.match(r"^\s*[-*]\s*\[\s*\]\s+(.+?)\s*$", line)
                    if cm:
                        pr_checkboxes.append(cm.group(1))
            if "workflow" not in src.lower():
                if EXPLICIT_DISCUSSION_FIRST_RE.search(text):
                    explicit_norm = "DISCUSSION_FIRST"
                elif EXPLICIT_ISSUE_FIRST_RE.search(text) and explicit_norm == "NONE":
                    explicit_norm = "ISSUE_FIRST"

        for pat in AI_BAN_PATTERNS:
            m = pat.search(text)
            if m:
                start = max(0, m.start() - 40)
                end = min(len(text), m.end() + 60)
                ai_ban_hits.append({"source": src, "snippet": text[start:end].replace("\n", " ").strip()})
        for pat in AI_DISCLOSURE_PATTERNS:
            m = pat.search(text)
            if m:
                start = max(0, m.start() - 40)
                end = min(len(text), m.end() + 60)
                ai_disclosure_hits.append({"source": src, "snippet": text[start:end].replace("\n", " ").strip()})
        for kind, pat in PROMPT_TRAP_PATTERNS:
            m = pat.search(text)
            if m:
                start = max(0, m.start() - 30)
                end = min(len(text), m.end() + 60)
                ai_trap_hits.append({
                    "source": src,
                    "kind": kind,
                    "snippet": repr(text[start:end]) if kind == "ZERO_WIDTH_OBFUSCATION" else text[start:end].replace("\n", " ").strip(),
                })

    if ai_ban_hits:
        ai_policy = "HARD_AI_BAN"
    elif ai_trap_hits and ai_disclosure_hits:
        ai_policy = "RESTRICTED_OR_HOSTILE"
    elif ai_disclosure_hits:
        ai_policy = "DISCLOSURE_REQUIRED"
    elif ai_trap_hits:
        ai_policy = "RESTRICTED_OR_HOSTILE"
    else:
        ai_policy = "ALLOWED"

    return {
        "ai_policy": ai_policy,
        "ai_ban_hits": ai_ban_hits[:10],
        "ai_disclosure_hits": ai_disclosure_hits[:10],
        "ai_trap_hits": ai_trap_hits[:10],
        "requires_cla": requires_cla,
        "requires_dco": requires_dco,
        "requires_changeset": requires_changeset,
        "explicit_norm": explicit_norm,
        "pr_template_sections": pr_sections[:20],
        "pr_template_checkboxes": pr_checkboxes[:20],
        "policy_files_checked": sorted(policy_docs.keys()),
    }


def cap_pr_diff(raw_diff: str, *, max_chars: int = 6000) -> str:
    """Cap unified diff cleanly, dropping vendor/lockfile bloat while preserving code hunks."""
    if not raw_diff or not raw_diff.strip():
        return "[empty diff]"
    chunks = re.split(r"(?=^diff --git )", raw_diff, flags=re.MULTILINE)
    kept: list[str] = []
    omitted: list[str] = []
    for chunk in chunks:
        if not chunk.strip():
            continue
        first_line = chunk.splitlines()[0]
        m = re.match(r"^diff --git a/(.+?) b/(.+)$", first_line)
        path = m.group(2) if m else first_line
        if any(p.search(path) for p in LOCK_OR_VENDOR_PATTERNS):
            omitted.append(f"[omitted noisy/vendor diff: {path} ({len(chunk.splitlines())} lines)]")
        else:
            kept.append(chunk)

    combined = ("\n".join(omitted) + "\n\n" if omitted else "") + "".join(kept)
    if len(combined) <= max_chars:
        return combined.strip()
    return combined[:max_chars].rstrip() + f"\n\n[DIFF_TRUNCATED: kept {max_chars}/{len(combined)} chars]"


def _graphql_pr_query(owner: str, repo: str, states: list[str], first: int, after: str | None = None) -> str:
    after_clause = f', after: "{after}"' if after else ""
    states_str = ", ".join(states)
    return f"""
query {{
  repository(owner: "{owner}", name: "{repo}") {{
    pullRequests(states: [{states_str}], first: {first}, orderBy: {{field: UPDATED_AT, direction: DESC}}{after_clause}) {{
      pageInfo {{ hasNextPage endCursor }}
      nodes {{
        number
        title
        url
        body
        createdAt
        closedAt
        mergedAt
        isCrossRepository
        authorAssociation
        author {{ __typename login }}
        changedFiles
        additions
        deletions
        labels(first: 10) {{ nodes {{ name }} }}
        closingIssuesReferences(first: 5) {{ nodes {{ number title url createdAt }} }}
        files(first: 40) {{ nodes {{ path additions deletions }} }}
        commits(first: 15) {{ nodes {{ commit {{ messageHeadline message }} }} }}
        comments(last: 12) {{ nodes {{ author {{ __typename login }} authorAssociation body createdAt }} }}
        reviews(last: 8) {{ nodes {{ author {{ __typename login }} authorAssociation body state createdAt }} }}
      }}
    }}
  }}
}}
""".strip()


def _normalize_pr_node(node: dict[str, Any]) -> dict[str, Any]:
    author = node.get("author") or {}
    assoc = str(node.get("authorAssociation") or "NONE")
    bot = is_bot_author(author)
    comments = [
        {
            "author": str((c.get("author") or {}).get("login") or ""),
            "association": str(c.get("authorAssociation") or ""),
            "body": str(c.get("body") or ""),
            "created_at": str(c.get("createdAt") or ""),
        }
        for c in ((node.get("comments") or {}).get("nodes") or [])
    ]
    reviews = [
        {
            "author": str((r.get("author") or {}).get("login") or ""),
            "association": str(r.get("authorAssociation") or ""),
            "state": str(r.get("state") or ""),
            "body": str(r.get("body") or ""),
            "created_at": str(r.get("createdAt") or ""),
        }
        for r in ((node.get("reviews") or {}).get("nodes") or [])
    ]
    commits = [
        {
            "headline": str(((c.get("commit") or {}).get("messageHeadline")) or ""),
            "message": str(((c.get("commit") or {}).get("message")) or ""),
        }
        for c in ((node.get("commits") or {}).get("nodes") or [])
    ]
    files = [str(f.get("path") or "") for f in ((node.get("files") or {}).get("nodes") or []) if f.get("path")]
    closing_issues = [
        {
            "number": int(ci.get("number")),
            "title": str(ci.get("title") or ""),
            "url": str(ci.get("url") or ""),
            "created_at": str(ci.get("createdAt") or ""),
        }
        for ci in ((node.get("closingIssuesReferences") or {}).get("nodes") or [])
        if ci.get("number") is not None
    ]
    return {
        "number": int(node.get("number") or 0),
        "title": str(node.get("title") or ""),
        "url": str(node.get("url") or ""),
        "body": str(node.get("body") or ""),
        "created_at": str(node.get("createdAt") or ""),
        "closed_at": str(node.get("closedAt") or ""),
        "merged_at": str(node.get("mergedAt") or "") or None,
        "is_cross_repository": bool(node.get("isCrossRepository")),
        "author": str(author.get("login") or "ghost"),
        "is_bot": bot,
        "author_association": assoc,
        "is_external_human": (not bot) and (assoc in EXTERNAL_ASSOCIATIONS),
        "is_core": (not bot) and (assoc in CORE_ASSOCIATIONS),
        "changed_files": int(node.get("changedFiles") or len(files)),
        "additions": int(node.get("additions") or 0),
        "deletions": int(node.get("deletions") or 0),
        "labels": [str(lb.get("name") or "") for lb in ((node.get("labels") or {}).get("nodes") or [])],
        "files": files,
        "commits": commits,
        "closing_issues": closing_issues,
        "comments": comments,
        "reviews": reviews,
        "comment_texts": [c["body"] for c in comments if c["body"]] + [r["body"] for r in reviews if r["body"]],
    }


def _has_usable_graphql_data(data: Any) -> bool:
    """Return True if GraphQL data contains at least one non-null value or list."""
    if isinstance(data, dict):
        return any(_has_usable_graphql_data(v) for v in data.values())
    if isinstance(data, list):
        return True
    return data is not None


def _run_graphql_json(query: str, runner: RunFn = _default_run) -> dict[str, Any]:
    """Execute a GitHub GraphQL query and return parsed JSON, failing closed on empty/truncated output."""
    rc, out, err = runner(["gh", "api", "graphql", "-f", f"query={query}"], None)
    if rc != 0 or not out.strip():
        raise RuntimeError(f"GraphQL query failed (rc={rc}): {(err or out).strip()}")
    try:
        payload = json.loads(out)
    except json.JSONDecodeError as exc:
        raise RuntimeError(f"GraphQL query returned invalid/truncated JSON: {exc}") from exc
    if not isinstance(payload, dict) or (payload.get("errors") and not _has_usable_graphql_data(payload.get("data"))):
        raise RuntimeError(f"GraphQL query returned errors: {payload.get('errors') if isinstance(payload, dict) else out[:200]}")
    return payload


def _fetch_graphql_with_backoff(
    build_query: Callable[[int], str],
    *,
    batch_sizes: tuple[int, ...] = (25, 15, 10, 5),
    runner: RunFn = _default_run,
) -> tuple[dict[str, Any], int]:
    """Execute a GraphQL query with adaptive page-size backoff on HTTP 502/timeout/truncated JSON."""
    if not batch_sizes:
        raise ValueError("batch_sizes must not be empty")
    last_err: Exception | None = None
    for idx, batch_size in enumerate(batch_sizes):
        try:
            payload = _run_graphql_json(build_query(batch_size), runner=runner)
            return payload, batch_size
        except RuntimeError as exc:
            last_err = exc
            if idx == len(batch_sizes) - 1:
                break
    raise RuntimeError(f"GraphQL query failed across batch sizes {batch_sizes}: {last_err}")


def fetch_pr_batches(
    owner: str,
    repo: str,
    *,
    ext_limit: int = 25,
    closed_limit: int = 10,
    cand_limit: int = 20,
    max_pages: int = 6,
    runner: RunFn = _default_run,
) -> dict[str, Any]:
    """Fetch merged and closed-unmerged PRs via GraphQL, isolating human external PRs from core/bot PRs."""

    def _collect(states: list[str], need_ext: int, keep_total: int) -> list[dict[str, Any]]:
        collected: list[dict[str, Any]] = []
        cursor: str | None = None
        ext_seen = 0
        batch_sizes: tuple[int, ...] = (25, 15, 10, 5)
        for _ in range(max_pages):
            try:
                payload, used_size = _fetch_graphql_with_backoff(
                    lambda n, cur=cursor: _graphql_pr_query(owner, repo, states, n, after=cur),
                    batch_sizes=batch_sizes,
                    runner=runner,
                )
            except RuntimeError as exc:
                raise RuntimeError(f"GraphQL PR query failed for {owner}/{repo}: {exc}") from exc
            batch_sizes = tuple(s for s in batch_sizes if s <= used_size) or (used_size,)
            pr_conn = (((payload.get("data") or {}).get("repository") or {}).get("pullRequests") or {})
            nodes = pr_conn.get("nodes") or []
            for raw_node in nodes:
                pr = _normalize_pr_node(raw_node)
                collected.append(pr)
                if pr["is_external_human"]:
                    ext_seen += 1
            page_info = pr_conn.get("pageInfo") or {}
            if ext_seen >= need_ext and len(collected) >= keep_total:
                break
            if not page_info.get("hasNextPage") or not page_info.get("endCursor"):
                break
            cursor = str(page_info["endCursor"])
        return collected

    merged_all = _collect(["MERGED"], ext_limit, cand_limit)
    merged_all.sort(key=lambda p: p.get("merged_at") or p.get("created_at") or "", reverse=True)
    closed_all = [p for p in _collect(["CLOSED"], closed_limit, closed_limit) if not p.get("merged_at")]
    closed_all.sort(key=lambda p: p.get("closed_at") or p.get("created_at") or "", reverse=True)

    ext_merged = [p for p in merged_all if p["is_external_human"]][:ext_limit]
    ext_closed = [p for p in closed_all if p["is_external_human"]][:closed_limit]
    core_merged = [p for p in merged_all if p["is_core"]]
    bot_prs = [p for p in merged_all + closed_all if p["is_bot"]]
    recent_merged = merged_all[:cand_limit]

    return {
        "external_merged": ext_merged,
        "external_closed_unmerged": ext_closed,
        "core_merged_count": len(core_merged),
        "bot_pr_count": len(bot_prs),
        "recent_merged": recent_merged,
    }


def analyze_external_fingerprint(
    ext_merged: list[dict[str, Any]],
    ext_closed: list[dict[str, Any]],
    policy: dict[str, Any],
    *,
    core_merged_count: int = 0,
    bot_pr_count: int = 0,
) -> dict[str, Any]:
    """Compute empirical acceptance rates, unwritten norms, size/churn/DCO/test stats, and rejection triggers."""
    n_merged = len(ext_merged)
    n_closed = len(ext_closed)
    denom = n_merged + n_closed
    merge_rate = round(n_merged / denom, 4) if denom > 0 else 0.0

    if n_merged == 0:
        viability_flag = "HOLD_NO_EXTERNAL_PRS"
    elif merge_rate < 0.25:
        viability_flag = "LOW_EXTERNAL_ACCEPTANCE"
    else:
        viability_flag = "HEALTHY"

    issue_ref_hits = 0
    preexisting_issue_hits = 0
    discussion_ref_hits = 0
    issue_gaps_hours: list[float] = []
    changed_files_list: list[int] = []
    churn_list: list[int] = []
    conv_hits = 0
    dco_hits = 0
    test_hits = 0
    changeset_hits = 0

    for pr in ext_merged:
        changed_files_list.append(int(pr.get("changed_files") or 0))
        churn_list.append(int(pr.get("additions") or 0) + int(pr.get("deletions") or 0))
        title = str(pr.get("title") or "")
        body = str(pr.get("body") or "")
        commits = pr.get("commits") or []
        files = pr.get("files") or []
        closing_issues = pr.get("closing_issues") or []

        text_refs = f"{title}\n{body}"
        has_issue_ref = bool(closing_issues) or bool(ISSUE_REF_RE.search(text_refs))
        if has_issue_ref:
            issue_ref_hits += 1
        pr_created = parse_iso_dt(pr.get("created_at"))
        preexisting = False
        for ci in closing_issues:
            ci_dt = parse_iso_dt(ci.get("created_at"))
            if pr_created and ci_dt:
                gap_h = max(0.0, (pr_created - ci_dt).total_seconds() / 3600.0)
                issue_gaps_hours.append(round(gap_h, 2))
                if gap_h >= 1.0:
                    preexisting = True
        if preexisting:
            preexisting_issue_hits += 1
        if DISCUSSION_REF_RE.search(f"{body}\n" + "\n".join(pr.get("comment_texts") or [])):
            discussion_ref_hits += 1

        if CONVENTIONAL_TITLE_RE.search(title) or any(
            CONVENTIONAL_TITLE_RE.search(str(c.get("headline") or "")) for c in commits
        ):
            conv_hits += 1
        if any("signed-off-by:" in str(c.get("message") or "").lower() for c in commits):
            dco_hits += 1
        if any(TEST_PATH_RE.search(f) for f in files):
            test_hits += 1
        if any(CHANGESET_PATH_RE.search(f) for f in files):
            changeset_hits += 1

    issue_ref_ratio = round(issue_ref_hits / n_merged, 4) if n_merged else 0.0
    preexisting_issue_ratio = round(preexisting_issue_hits / n_merged, 4) if n_merged else 0.0
    discussion_ref_ratio = round(discussion_ref_hits / n_merged, 4) if n_merged else 0.0
    median_gap_hours = round(statistics.median(issue_gaps_hours), 2) if issue_gaps_hours else None

    trigger_counts: Counter[str] = Counter()
    rejection_examples: list[dict[str, Any]] = []
    for pr in ext_closed:
        combined_text = "\n".join(
            [*(pr.get("comment_texts") or []), " ".join(pr.get("labels") or [])]
        )
        matched_tags: list[str] = []
        for tag, pat in REJECTION_TRIGGER_PATTERNS:
            if pat.search(combined_text):
                trigger_counts[tag] += 1
                matched_tags.append(tag)
        closing_excerpt = ""
        for txt in reversed(pr.get("comment_texts") or []):
            s = txt.strip()
            if s:
                closing_excerpt = s.replace("\n", " ")[:240]
                break
        rejection_examples.append({
            "number": pr.get("number"),
            "title": pr.get("title"),
            "url": pr.get("url"),
            "triggers": matched_tags,
            "closing_excerpt": closing_excerpt,
        })

    explicit_norm = policy.get("explicit_norm") or "NONE"
    if explicit_norm == "DISCUSSION_FIRST" or discussion_ref_ratio >= 0.35:
        recommended_path = "DISCUSSION_FIRST"
    elif (
        explicit_norm == "ISSUE_FIRST"
        or issue_ref_ratio >= 0.50
        or preexisting_issue_ratio >= 0.40
        or trigger_counts.get("NO_PRIOR_ISSUE", 0) > 0
    ):
        recommended_path = "ISSUE_FIRST"
    else:
        recommended_path = "DIRECT_PR"

    return {
        "external_merged_count": n_merged,
        "external_closed_unmerged_count": n_closed,
        "core_merged_count": core_merged_count,
        "bot_pr_count": bot_pr_count,
        "external_merge_rate": merge_rate,
        "viability_flag": viability_flag,
        "issue_ref_ratio": issue_ref_ratio,
        "preexisting_issue_ratio": preexisting_issue_ratio,
        "discussion_ref_ratio": discussion_ref_ratio,
        "median_issue_to_pr_gap_hours": median_gap_hours,
        "recommended_submission_path": recommended_path,
        "median_changed_files": round(statistics.median(changed_files_list), 2) if changed_files_list else 0.0,
        "p75_changed_files": _percentile(changed_files_list, 75),
        "median_churn": round(statistics.median(churn_list), 2) if churn_list else 0.0,
        "p75_churn": _percentile(churn_list, 75),
        "conventional_commits_pct": round((conv_hits / n_merged) * 100.0, 1) if n_merged else 0.0,
        "dco_signoff_pct": round((dco_hits / n_merged) * 100.0, 1) if n_merged else 0.0,
        "test_file_inclusion_pct": round((test_hits / n_merged) * 100.0, 1) if n_merged else 0.0,
        "changeset_changelog_pct": round((changeset_hits / n_merged) * 100.0, 1) if n_merged else 0.0,
        "rejection_trigger_counts": dict(trigger_counts.most_common()),
        "rejection_examples": rejection_examples[:10],
        "top_pr_title_examples": [str(p.get("title") or "") for p in ext_merged[:6]],
    }


def mine_release_diffs(
    owner_repo: str,
    repo_dir: Path | None,
    *,
    tag_limit: int = 5,
    runner: RunFn = _default_run,
) -> dict[str, Any]:
    """Mine last N release/tag diffs and recent <=60d non-test modified files without bash mapfile."""
    tags: list[str] = []
    rc, out, _ = runner(
        ["gh", "release", "list", "-R", owner_repo, "--limit", str(tag_limit), "--exclude-drafts", "--json", "tagName"],
        None,
    )
    if rc == 0 and out.strip():
        try:
            tags = [str(r["tagName"]) for r in json.loads(out) if r.get("tagName")]
        except (json.JSONDecodeError, KeyError, TypeError):
            tags = []

    has_git = bool(repo_dir and (repo_dir / ".git").exists())
    if not tags and has_git:
        rc2, out2, _ = runner(["git", "-C", str(repo_dir), "tag", "--sort=-creatordate"], None)
        if rc2 == 0:
            tags = [ln.strip() for ln in out2.splitlines() if ln.strip()][:tag_limit]

    adjacent_diffs: list[dict[str, Any]] = []
    release_touched_files: list[str] = []
    if has_git and len(tags) >= 2:
        for idx in range(len(tags) - 1):
            curr_tag, prev_tag = tags[idx], tags[idx + 1]
            rc3, diff_out, _ = runner(
                ["git", "-C", str(repo_dir), "diff", "--name-status", f"{prev_tag}..{curr_tag}"],
                None,
            )
            if rc3 == 0:
                entries = [ln.strip() for ln in diff_out.splitlines() if ln.strip()]
                paths = [ln.split("\t", 1)[-1].strip() for ln in entries if "\t" in ln]
                release_touched_files.extend(paths)
                adjacent_diffs.append({
                    "range": f"{prev_tag}..{curr_tag}",
                    "changed_count": len(entries),
                    "entries": entries[:60],
                })

    hot_recent_files: list[str] = []
    if has_git:
        rc4, log_out, _ = runner(
            ["git", "-C", str(repo_dir), "log", "--since=60.days", "--name-only", "--pretty=format:"],
            None,
        )
        if rc4 == 0:
            counts: Counter[str] = Counter(
                ln.strip()
                for ln in log_out.splitlines()
                if ln.strip() and not TEST_PATH_RE.search(ln.strip()) and not any(p.search(ln.strip()) for p in LOCK_OR_VENDOR_PATTERNS)
            )
            hot_recent_files = [path for path, _ in counts.most_common(40)]

    return {
        "tags": tags,
        "adjacent_diffs": adjacent_diffs,
        "release_touched_files": list(dict.fromkeys(release_touched_files))[:120],
        "hot_recent_files_60d": hot_recent_files,
    }


def mine_open_activity(
    owner: str,
    repo: str,
    *,
    issue_limit: int = 25,
    runner: RunFn = _default_run,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Fetch active open PRs (titles, URLs, files) and maintainer-triaged issues with zero competing open PRs."""

    def _build_issue_query(batch_size: int) -> str:
        open_pr_limit = min(40, batch_size * 2)
        return f"""
query {{
  repository(owner: "{owner}", name: "{repo}") {{
    openPRs: pullRequests(states: [OPEN], first: {open_pr_limit}, orderBy: {{field: UPDATED_AT, direction: DESC}}) {{
      nodes {{
        number
        title
        url
        body
        updatedAt
        isDraft
        author {{ login }}
        labels(first: 8) {{ nodes {{ name }} }}
        files(first: 25) {{ nodes {{ path }} }}
        closingIssuesReferences(first: 10) {{ nodes {{ number }} }}
      }}
    }}
    issues(states: [OPEN], first: {batch_size}, orderBy: {{field: UPDATED_AT, direction: DESC}}) {{
      nodes {{
        number
        title
        url
        body
        createdAt
        updatedAt
        author {{ login }}
        labels(first: 10) {{ nodes {{ name }} }}
        comments(first: 8) {{ nodes {{ author {{ login }} authorAssociation body }} }}
        timelineItems(first: 10, itemTypes: [CROSS_REFERENCED_EVENT, CONNECTED_EVENT]) {{
          nodes {{
            ... on CrossReferencedEvent {{
              source {{ ... on PullRequest {{ number state }} }}
            }}
            ... on ConnectedEvent {{
              subject {{ ... on PullRequest {{ number state }} }}
            }}
          }}
        }}
      }}
    }}
  }}
}}
""".strip()

    try:
        payload, _ = _fetch_graphql_with_backoff(_build_issue_query, batch_sizes=(25, 15, 10, 5), runner=runner)
    except RuntimeError:
        return [], []
    repo_obj = (payload.get("data") or {}).get("repository") or {}

    linked_issue_nums: set[int] = set()
    open_prs: list[dict[str, Any]] = []
    for pr in ((repo_obj.get("openPRs") or {}).get("nodes") or []):
        pr_num = int(pr.get("number") or 0)
        linked_nums: list[int] = []
        for ci in ((pr.get("closingIssuesReferences") or {}).get("nodes") or []):
            if ci.get("number") is not None:
                n_ref = int(ci["number"])
                linked_issue_nums.add(n_ref)
                if n_ref not in linked_nums:
                    linked_nums.append(n_ref)
        blob = f"{pr.get('title') or ''}\n{pr.get('body') or ''}"
        for m in re.finditer(r"#(\d+)", blob):
            n_ref = int(m.group(1))
            linked_issue_nums.add(n_ref)
            if n_ref not in linked_nums:
                linked_nums.append(n_ref)
        open_prs.append({
            "number": pr_num,
            "title": str(pr.get("title") or ""),
            "url": str(pr.get("url") or f"https://github.com/{owner}/{repo}/pull/{pr_num}"),
            "author": str((pr.get("author") or {}).get("login") or ""),
            "is_draft": bool(pr.get("isDraft")),
            "updated_at": str(pr.get("updatedAt") or ""),
            "labels": [str(lb.get("name") or "") for lb in ((pr.get("labels") or {}).get("nodes") or []) if lb.get("name")],
            "files": [str(f.get("path") or "") for f in ((pr.get("files") or {}).get("nodes") or []) if f.get("path")],
            "linked_issues": linked_nums,
        })

    excluded_labels = {"wontfix", "duplicate", "invalid", "question", "stale"}
    preferred_labels = {"bug", "security", "confirmed", "triaged", "help wanted", "good first issue", "accepted"}
    results: list[dict[str, Any]] = []
    for iss in ((repo_obj.get("issues") or {}).get("nodes") or []):
        num = int(iss.get("number") or 0)
        labels = [str(lb.get("name") or "") for lb in ((iss.get("labels") or {}).get("nodes") or [])]
        lower_labels = {lb.lower() for lb in labels}
        if lower_labels & excluded_labels:
            continue

        open_pr_links = 0
        if num in linked_issue_nums:
            open_pr_links += 1
        for ev in ((iss.get("timelineItems") or {}).get("nodes") or []):
            pr_obj = ev.get("source") or ev.get("subject") or {}
            if pr_obj and str(pr_obj.get("state") or "").upper() == "OPEN":
                open_pr_links += 1
        if open_pr_links > 0:
            continue

        comments = (iss.get("comments") or {}).get("nodes") or []
        has_maintainer_ack = any(str(c.get("authorAssociation") or "") in CORE_ASSOCIATIONS for c in comments)
        has_preferred_label = bool(lower_labels & preferred_labels)
        if not (has_preferred_label or has_maintainer_ack):
            continue

        results.append({
            "number": num,
            "title": str(iss.get("title") or ""),
            "url": str(iss.get("url") or ""),
            "created_at": str(iss.get("createdAt") or ""),
            "labels": labels,
            "has_maintainer_ack": has_maintainer_ack,
            "competing_open_prs": 0,
            "body_excerpt": str(iss.get("body") or "")[:900],
        })
        if len(results) >= issue_limit:
            break
    return open_prs, results


def mine_open_triaged_issues(
    owner: str,
    repo: str,
    *,
    issue_limit: int = 25,
    runner: RunFn = _default_run,
) -> list[dict[str, Any]]:
    """Fetch open maintainer-triaged bug/security issues with zero competing open PRs."""
    _, issues = mine_open_activity(owner, repo, issue_limit=issue_limit, runner=runner)
    return issues


def mine_user_voice(user_override: str | None = None, *, runner: RunFn = _default_run) -> dict[str, Any]:
    """Pull up to 5 recent merged PRs from the active GitHub user for Stage 5 shape matching."""
    handle = (user_override or "").strip()
    if not handle and user_override is None:
        rc, out, _ = runner(["gh", "api", "user", "--jq", ".login"], None)
        if rc == 0 and out.strip():
            handle = out.strip()
    if not handle:
        return {"handle": "", "sample_count": 0, "samples": []}

    rc, out, _ = runner(
        [
            "gh", "search", "prs",
            "--author", handle,
            "--merged",
            "--limit", "5",
            "--json", "number,title,url,repository,body,createdAt",
        ],
        None,
    )
    if rc != 0 or not out.strip():
        return {"handle": handle, "sample_count": 0, "samples": []}
    try:
        items = json.loads(out)
    except json.JSONDecodeError:
        return {"handle": handle, "sample_count": 0, "samples": []}

    heading_counts: Counter[str] = Counter()
    body_lens: list[int] = []
    conv_hits = 0
    samples: list[dict[str, Any]] = []
    for it in items[:5]:
        title = str(it.get("title") or "")
        body = str(it.get("body") or "")
        if CONVENTIONAL_TITLE_RE.search(title):
            conv_hits += 1
        body_lens.append(len(body))
        for line in body.splitlines():
            hm = re.match(r"^\s{0,3}#{2,4}\s+(.+?)\s*$", line)
            if hm:
                heading_counts[hm.group(1)] += 1
        samples.append({
            "repo": str((it.get("repository") or {}).get("nameWithOwner") or ""),
            "number": it.get("number"),
            "title": title,
            "url": str(it.get("url") or ""),
            "body_excerpt": body[:500],
        })
    n = len(samples)
    return {
        "handle": handle,
        "sample_count": n,
        "uses_conventional_titles_pct": round((conv_hits / n) * 100.0, 1) if n else 0.0,
        "common_headings": [h for h, _ in heading_counts.most_common(6)],
        "median_body_chars": round(statistics.median(body_lens), 1) if body_lens else 0.0,
        "samples": samples,
    }


def export_pr_history_for_fanout(
    owner_repo: str,
    ext_merged: list[dict[str, Any]],
    ext_closed: list[dict[str, Any]],
    policy: dict[str, Any],
    fingerprint: dict[str, Any],
    workdir: Path,
    *,
    pr_diff_limit: int = 25,
    max_diff_chars: int = 6000,
    fetch_diffs: bool = True,
    runner: RunFn = _default_run,
) -> dict[str, Any]:
    """Export PR unified diffs + threads and policy_context.md for Fanout 1."""
    fanout_dir = workdir / "fanout"
    pr_dir = fanout_dir / "pr_history"
    pr_dir.mkdir(parents=True, exist_ok=True)

    policy_ctx = [
        f"# Policy & Empirical Context: {owner_repo}",
        f"- **AI policy:** `{policy.get('ai_policy')}`",
        f"- **CLA required:** `{policy.get('requires_cla')}` · **DCO required:** `{policy.get('requires_dco')}` · **Changeset:** `{policy.get('requires_changeset')}`",
        f"- **Explicit norm:** `{policy.get('explicit_norm')}` · **Empirical recommended path:** `{fingerprint.get('recommended_submission_path')}`",
        f"- **External merge rate:** `{fingerprint.get('external_merge_rate')}` ({fingerprint.get('external_merged_count')} merged / {fingerprint.get('external_closed_unmerged_count')} closed unmerged)",
        f"- **Median / p75 external PR size:** `{fingerprint.get('median_changed_files')}` / `{fingerprint.get('p75_changed_files')}` files, `{fingerprint.get('median_churn')}` / `{fingerprint.get('p75_churn')}` lines",
        f"- **Issue-ref ratio:** `{fingerprint.get('issue_ref_ratio')}` · **Pre-existing issue ratio:** `{fingerprint.get('preexisting_issue_ratio')}`",
        "",
        "## Key Policy & Template Excerpts",
    ]
    for path, content in list(policy.get("policy_snippets", {}).items())[:8]:
        policy_ctx.append(f"### {path}\n{content[:1500]}")

    ctx_path = fanout_dir / "policy_context.md"
    ctx_path.write_text("\n\n".join(policy_ctx) + "\n", encoding="utf-8")

    manifest_path = fanout_dir / "pr_history_manifest.jsonl"
    selected_merged = ext_merged[: max(0, pr_diff_limit)]
    selected_closed = ext_closed[: max(0, min(10, pr_diff_limit))]
    items: list[dict[str, Any]] = []

    for kind, pr_list in (("MERGED", selected_merged), ("CLOSED_UNMERGED", selected_closed)):
        for pr in pr_list:
            num = int(pr["number"])
            raw_diff = ""
            if fetch_diffs:
                rc, diff_out, _ = runner(["gh", "pr", "diff", str(num), "-R", owner_repo], None)
                if rc == 0:
                    raw_diff = diff_out
            capped = cap_pr_diff(raw_diff, max_chars=max_diff_chars) if raw_diff else "[diff unavailable or omitted]"
            comments_md = "\n".join(
                f"- @{c.get('author')} ({c.get('association')}): {str(c.get('body') or '')[:350]}"
                for c in (pr.get("comments") or []) + (pr.get("reviews") or [])
                if str(c.get("body") or "").strip()
            )
            doc_lines = [
                f"# PR #{num} [{kind}]: {pr.get('title')}",
                f"- URL: {pr.get('url')}",
                f"- Author: @{pr.get('author')} ({pr.get('author_association')})",
                f"- Stats: {pr.get('changed_files')} files (+{pr.get('additions')}/-{pr.get('deletions')})",
                f"- Labels: {', '.join(pr.get('labels') or []) or 'none'}",
                f"- Linked issues: {', '.join('#' + str(ci['number']) for ci in (pr.get('closing_issues') or [])) or 'none'}",
                f"- Files: {', '.join((pr.get('files') or [])[:25])}",
                "",
                "## Body",
                str(pr.get("body") or "")[:1500] or "[empty]",
                "",
                "## Review & Closing Comments",
                comments_md or "[none]",
                "",
                "## Capped Unified Diff",
                "```diff",
                capped,
                "```",
            ]
            doc_text = "\n".join(doc_lines)
            fname = f"{'merged' if kind == 'MERGED' else 'closed'}_{num}.md"
            (pr_dir / fname).write_text(doc_text + "\n", encoding="utf-8")
            items.append({
                "id": f"PR#{num}_{kind}",
                "state": kind,
                "number": num,
                "title": pr.get("title"),
                "content": doc_text,
            })

    with manifest_path.open("w", encoding="utf-8") as fh:
        for it in items:
            fh.write(json.dumps(it) + "\n")

    return {
        "policy_context": str(ctx_path),
        "pr_history_dir": str(pr_dir),
        "pr_history_manifest": str(manifest_path),
        "exported_count": len(items),
    }


def build_repo_scan_manifest(
    repo_dir: Path | None,
    release_info: dict[str, Any],
    ext_merged: list[dict[str, Any]],
    open_issues: list[dict[str, Any]],
    workdir: Path,
    *,
    scan_limit: int = 40,
    max_file_chars: int = 12000,
) -> dict[str, Any]:
    """Rank hot codebase files (release diffs, <=60d commits, external-PR dirs, open-issue files) for Fanout 2."""
    fanout_dir = workdir / "fanout"
    fanout_dir.mkdir(parents=True, exist_ok=True)
    manifest_path = fanout_dir / "repo_scan_manifest.jsonl"

    if not repo_dir or not repo_dir.is_dir():
        manifest_path.write_text("", encoding="utf-8")
        return {"repo_scan_manifest": str(manifest_path), "file_count": 0}

    release_set = set(release_info.get("release_touched_files") or [])
    hot_60d_set = set(release_info.get("hot_recent_files_60d") or [])
    ext_dirs: set[str] = set()
    for pr in ext_merged:
        for f in pr.get("files") or []:
            parent = Path(f).parent.as_posix()
            if parent and parent != ".":
                ext_dirs.add(parent)

    issue_blob = "\n".join(f"{iss.get('title', '')}\n{iss.get('body_excerpt', '')}" for iss in open_issues).lower()
    scored: list[tuple[int, str, list[str], Path]] = []

    for dirpath, dirnames, filenames in os.walk(repo_dir):
        dirnames[:] = sorted(d for d in dirnames if d not in IGNORED_WALK_DIRS)
        dp = Path(dirpath)
        for fn in sorted(filenames):
            fp = dp / fn
            rel = fp.relative_to(repo_dir).as_posix()
            if fp.suffix.lower() not in CODE_EXTENSIONS:
                continue
            if TEST_PATH_RE.search(rel) or any(p.search(rel) for p in LOCK_OR_VENDOR_PATTERNS):
                continue
            try:
                size = fp.stat().st_size
            except OSError:
                continue
            if size == 0 or size > 150_000:
                continue

            score = 0
            reasons: list[str] = []
            if rel in release_set:
                score += 5
                reasons.append("last_5_release_diff")
            if rel in hot_60d_set:
                score += 4
                reasons.append("hot_commit_60d")
            rel_parent = Path(rel).parent.as_posix()
            if any(rel_parent == d or rel_parent.startswith(d + "/") for d in ext_dirs):
                score += 3
                reasons.append("merged_external_pr_dir")
            if fn.lower() in issue_blob or rel.lower() in issue_blob:
                score += 4
                reasons.append("linked_open_issue")
            if score == 0:
                score = 1
                reasons.append("core_source")
            scored.append((score, rel, reasons, fp))

    scored.sort(key=lambda r: (-r[0], r[1]))
    selected = scored[: max(1, scan_limit)]

    with manifest_path.open("w", encoding="utf-8") as fh:
        for score, rel, reasons, fp in selected:
            raw = fp.read_text(encoding="utf-8", errors="replace")
            if len(raw) > max_file_chars:
                raw = raw[:max_file_chars] + f"\n\n[TRUNCATED: kept {max_file_chars} chars]"
            numbered = "\n".join(f"{i + 1}: {ln}" for i, ln in enumerate(raw.splitlines()))
            content = (
                f"File: {rel}\n"
                f"Priority score: {score} ({', '.join(reasons)})\n\n"
                f"```\n{numbered}\n```"
            )
            fh.write(json.dumps({"id": rel, "path": rel, "priority_score": score, "reasons": reasons, "content": content}) + "\n")

    return {"repo_scan_manifest": str(manifest_path), "file_count": len(selected)}


_ENV_KEY_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
_SECRET_KEY_NAME_RE = re.compile(r"(?:KEY|TOKEN|SECRET|PASS)", re.IGNORECASE)
_SEVERITY_RANK = {"none": 0, "low": 1, "medium": 2, "high": 3, "critical": 4}
_FINDING_STOPWORDS = frozenset({
    "the", "a", "an", "in", "on", "of", "for", "to", "by", "with", "when", "if",
    "is", "are", "be", "can", "may", "via", "and", "or", "from", "into",
})


def load_contrib_env(
    workdir: Path,
    *,
    env_file: Path | None = None,
    env: MutableMapping[str, str] | None = None,
    home_dir: Path | None = None,
) -> list[Path]:
    """Populate ONLY unset env keys from .env fallback locations without overwriting existing process env."""
    target_env = os.environ if env is None else env
    home = (home_dir or Path.home()).expanduser()
    candidates: list[Path] = []
    if env_file is not None:
        candidates.append(Path(env_file).expanduser())
    env_file_var = str(target_env.get("CONTRIB_ENV_FILE") or "").strip()
    if env_file_var:
        candidates.append(Path(env_file_var).expanduser())
    candidates.extend([
        workdir.expanduser() / ".env",
        home / "dev" / "workshop" / ".env",
        home / ".env",
    ])

    loaded_files: list[Path] = []
    seen: set[Path] = set()
    for cand in candidates:
        try:
            resolved = cand.resolve()
        except OSError:
            continue
        if resolved in seen or not resolved.is_file():
            continue
        seen.add(resolved)
        try:
            lines = resolved.read_text(encoding="utf-8", errors="replace").splitlines()
        except OSError:
            continue
        loaded_any = False
        for raw_line in lines:
            line = raw_line.strip()
            if not line or line.startswith("#"):
                continue
            if re.match(r"^export\s+", line):
                line = re.sub(r"^export\s+", "", line, count=1).strip()
            if "=" not in line:
                continue
            key, raw_val = line.split("=", 1)
            key = key.strip()
            if not _ENV_KEY_RE.fullmatch(key):
                continue
            raw_val = raw_val.strip()
            if len(raw_val) >= 2 and raw_val[0] == raw_val[-1] and raw_val[0] in {'"', "'"}:
                val = raw_val[1:-1]
            else:
                val = re.sub(r"\s+#.*$", "", raw_val).strip()
            if val and key not in target_env:
                target_env[key] = val
                loaded_any = True
        if loaded_any:
            loaded_files.append(resolved)
    return loaded_files


def _redact_secrets(text: str, env: Mapping[str, str]) -> str:
    """Redact secret-like env values from error output before printing to logs/stderr."""
    out = text
    for key, val in env.items():
        if val and len(val) >= 8 and _SECRET_KEY_NAME_RE.search(key) and val in out:
            out = out.replace(val, "[REDACTED]")
    return out


def resolve_fanout_panel(
    requested_panel: str = "diverse-3",
    *,
    allow_local: bool = False,
    gpu_busy: bool | None = None,
) -> str:
    """Enforce cloud-vs-local GPU awareness: block local/omarchy panels unless explicitly safe."""
    panel = (requested_panel or "diverse-3").strip()
    is_gpu_busy = gpu_busy if gpu_busy is not None else (os.environ.get("CONTRIB_GPU_BUSY", "").strip().lower() in {"1", "true", "yes"})
    is_local_req = panel.lower() in LOCAL_PANEL_HINTS or panel.lower().startswith("local:")
    if is_local_req and (is_gpu_busy or not allow_local):
        raise ValueError(
            f"BLOCKED_LOCAL_GPU_PANEL: panel {panel!r} rejected (cloud APIs only; local GPU busy={is_gpu_busy}, allow_local={allow_local}). "
            f"Use one of {CLOUD_SAFE_PANELS}."
        )
    return panel


def _find_fanout_script() -> Path:
    here = Path(__file__).resolve()
    for cand in (
        here.parents[2] / "fanout" / "scripts" / "fanout.py",
        Path.home() / ".agents" / "skills" / "fanout" / "scripts" / "fanout.py",
    ):
        if cand.exists():
            return cand
    return here.parents[2] / "fanout" / "scripts" / "fanout.py"


def build_fanout_plan(
    workdir: Path,
    *,
    panel: str = "diverse-3",
    budget_usd: float = 0.45,
    allow_local: bool = False,
    gpu_busy: bool | None = None,
    dry_run: bool = False,
    env_file: Path | None = None,
    max_disprove_candidates: int = 60,
) -> dict[str, Any]:
    """Build the 3-stage chained /fanout commands with budget split, prefix-cache context, and cloud GPU guard."""
    safe_panel = resolve_fanout_panel(panel, allow_local=allow_local, gpu_busy=gpu_busy)
    skill_dir = Path(__file__).resolve().parents[1]
    fanout_py = _find_fanout_script()
    assets = skill_dir / "assets"
    fanout_dir = workdir / "fanout"
    mine_py = Path(__file__).resolve()

    b1 = round(budget_usd * 0.28, 4)
    b2 = round(budget_usd * 0.42, 4)
    b3 = round(max(0.05, budget_usd - b1 - b2), 4)
    extra_flags: list[str] = []
    if env_file is not None:
        extra_flags.extend(["--env-file", str(Path(env_file).expanduser().resolve())])
    if dry_run:
        extra_flags.append("--dry-run")

    cmd1 = [
        "uv", "run", str(fanout_py), "map",
        "--items", str(fanout_dir / "pr_history_manifest.jsonl"),
        "--context-file", str(fanout_dir / "policy_context.md"),
        "--system-file", str(assets / "fanout1_norms_rubric.txt"),
        "--prompt", "Extract acceptance signal, fix class, unwritten norms, and rejection triggers for this PR.",
        "--panel", safe_panel,
        "--or-preset", "speed_fp8",
        "--json", "--schema", str(assets / "fanout1_norms_schema.json"),
        "--budget-usd", f"{b1:.4f}",
        "--trace-db", str(fanout_dir / "fanout1.db"),
        "--out", str(fanout_dir / "fanout1_norms.json"),
        *extra_flags,
    ]
    cmd2 = [
        "uv", "run", str(fanout_py), "map",
        "--items", str(fanout_dir / "repo_scan_manifest.jsonl"),
        "--context-file", str(workdir / "acceptance_profile.md"),
        "--system-file", str(assets / "fanout2_scan_rubric.txt"),
        "--prompt", "Scan this file for concrete bug/security opportunities matching the repo's acceptance profile.",
        "--panel", safe_panel,
        "--all-models-per-item",
        "--or-preset", "speed_fp8",
        "--json", "--schema", str(assets / "fanout2_scan_schema.json"),
        "--budget-usd", f"{b2:.4f}",
        "--trace-db", str(fanout_dir / "fanout2.db"),
        "--out", str(fanout_dir / "fanout2_scan.json"),
        *extra_flags,
    ]
    cmd3 = [
        "uv", "run", str(fanout_py), "map",
        "--items", str(fanout_dir / "fanout3_candidates.jsonl"),
        "--context-file", str(workdir / "acceptance_profile.md"),
        "--system-file", str(assets / "fanout3_disprove_rubric.txt"),
        "--prompt", "Adversarially falsify, check security routing, and score this contribution candidate.",
        "--panel", safe_panel,
        "--all-models-per-item",
        "--disprove-model", "auto",
        "--or-preset", "speed_fp8",
        "--json", "--schema", str(assets / "fanout3_disprove_schema.json"),
        "--budget-usd", f"{b3:.4f}",
        "--trace-db", str(fanout_dir / "fanout3.db"),
        "--out", str(fanout_dir / "fanout3_ranked.json"),
        *extra_flags,
    ]
    return {
        "panel": safe_panel,
        "budget_usd": budget_usd,
        "dry_run": dry_run,
        "max_disprove_candidates": max_disprove_candidates,
        "stages": [
            {"stage": "fanout1_norms", "cmd": cmd1, "post_hook": [sys.executable, str(mine_py), "synth-profile", str(workdir)]},
            {
                "stage": "fanout2_scan",
                "cmd": cmd2,
                "post_hook": [
                    sys.executable,
                    str(mine_py),
                    "extract-candidates",
                    str(workdir),
                    "--max-disprove-candidates",
                    str(max_disprove_candidates),
                ],
            },
            {"stage": "fanout3_disprove", "cmd": cmd3, "post_hook": [sys.executable, str(mine_py), "rank-candidates", str(workdir)]},
        ],
    }


def execute_fanout_plan(
    workdir: Path,
    *,
    panel: str = "diverse-3",
    budget_usd: float = 0.45,
    allow_local: bool = False,
    gpu_busy: bool | None = None,
    dry_run: bool = False,
    env_file: Path | None = None,
    max_disprove_candidates: int = 60,
    runner: RunFn | None = None,
) -> tuple[dict[str, Any], int]:
    """Load fallback .env keys without overwriting process env and run the 3 chained fanout stages."""
    run_fn = runner or _default_run
    wd = workdir.expanduser().resolve()
    loaded_env_files = load_contrib_env(wd, env_file=env_file)
    plan = build_fanout_plan(
        wd,
        panel=panel,
        budget_usd=budget_usd,
        allow_local=allow_local,
        gpu_busy=gpu_busy,
        dry_run=dry_run,
        env_file=env_file,
        max_disprove_candidates=max_disprove_candidates,
    )
    for st in plan["stages"]:
        rc, out, err = run_fn(st["cmd"], wd)
        if rc != 0:
            msg = _redact_secrets((err or out)[:600], os.environ)
            return {"ok": False, "stage": st["stage"], "error": f"ERROR in {st['stage']}: {msg}"}, rc
        if not dry_run:
            rc2, out2, err2 = run_fn(st["post_hook"], wd)
            if rc2 != 0:
                msg2 = _redact_secrets((err2 or out2)[:600], os.environ)
                return {
                    "ok": False,
                    "stage": st["stage"],
                    "error": f"ERROR in post_hook for {st['stage']}: {msg2}",
                }, rc2
    return {
        "ok": True,
        "workdir": str(wd),
        "panel": plan["panel"],
        "loaded_env_files": [str(p) for p in loaded_env_files],
    }, 0


def synth_acceptance_profile(workdir: Path) -> Path:
    """Synthesize norm_packet.json + optional Fanout-1 JSON into <workdir>/acceptance_profile.md."""
    packet = json.loads((workdir / "norm_packet.json").read_text(encoding="utf-8"))
    fp = packet["fingerprint"]
    pol = packet["policy"]
    f1_path = workdir / "fanout" / "fanout1_norms.json"

    fix_classes: Counter[str] = Counter()
    unwritten_rules: list[str] = []
    reject_triggers: list[str] = []
    trap_notes: list[str] = []
    if f1_path.is_file():
        f1 = json.loads(f1_path.read_text(encoding="utf-8"))
        for row in f1.get("results") or []:
            parsed = row.get("parsed") or {}
            if parsed.get("pr_outcome_signal") == "ACCEPTED_PATTERN" and parsed.get("fix_class"):
                fix_classes[str(parsed["fix_class"])] += 1
            for r in parsed.get("unwritten_rules") or []:
                if r and r not in unwritten_rules:
                    unwritten_rules.append(str(r))
            for t in parsed.get("rejection_triggers") or []:
                if t and t not in reject_triggers:
                    reject_triggers.append(str(t))
            note = str(parsed.get("ai_trap_or_policy_note") or "").strip()
            if note and note not in trap_notes:
                trap_notes.append(note)

    lines = [
        f"# Acceptance Profile: {packet['repo']['name_with_owner']}",
        "",
        "## Hard Policy & Viability",
        f"- **Gate status:** `{packet['gate_status']}` · **AI policy:** `{pol['ai_policy']}`",
        f"- **CLA:** `{pol['requires_cla']}` · **DCO (`Signed-off-by`):** `{pol['requires_dco']}` · **Changeset:** `{pol['requires_changeset']}`",
        f"- **Submission path:** `{fp['recommended_submission_path']}` (explicit=`{pol['explicit_norm']}`, issue_ref_ratio=`{fp['issue_ref_ratio']}`, discussion_ratio=`{fp['discussion_ref_ratio']}`)",
        f"- **External merge rate:** `{fp['external_merge_rate']}` ({fp['external_merged_count']} merged / {fp['external_closed_unmerged_count']} closed-unmerged)",
        f"- **Size ceiling (p75 external PR):** `{fp['p75_changed_files']}` files / `{fp['p75_churn']}` churn lines",
        f"- **Conventions:** Conventional titles `{fp['conventional_commits_pct']}%` · Tests included `{fp['test_file_inclusion_pct']}%`",
        f"- **Local CI commands:** {', '.join(f'`{c}`' for c in packet.get('ci_commands') or []) or 'inspect Makefile/workflows'}",
        "",
        "## Accepted Fix Classes (Empirical + Fanout-1)",
    ]
    if fix_classes:
        for cls_name, cnt in fix_classes.most_common():
            lines.append(f"- `{cls_name}`: {cnt} accepted PR signals")
    else:
        for title in fp.get("top_pr_title_examples") or []:
            lines.append(f"- `{title}`")

    lines.extend(["", "## Unwritten Norms & Rejection Triggers"])
    for r in unwritten_rules[:10]:
        lines.append(f"- [Norm] {r}")
    for tag, cnt in (fp.get("rejection_trigger_counts") or {}).items():
        lines.append(f"- [Rejection count] `{tag}`: {cnt}")
    for t in reject_triggers[:10]:
        lines.append(f"- [Trigger] {t}")
    for n in trap_notes[:5]:
        lines.append(f"- [Trap/Policy] {n}")

    lines.extend(["", "## DO_NOT_DUPLICATE_OPEN_PRS"])
    open_prs = packet.get("open_prs") or []
    if open_prs:
        lines.append("Do NOT propose or survive fixes that duplicate bugs, features, or touched files already covered by these active open PRs:")
        for pr in open_prs[:40]:
            files_str = ", ".join(pr.get("files") or [])[:160] or "(files unlisted)"
            lines.append(f"- PR #{pr.get('number')}: {pr.get('title')} | files: `{files_str}` | {pr.get('url')}")
    else:
        lines.append("- None observed.")

    out_path = workdir / "acceptance_profile.md"
    out_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return out_path


def _finding_tokens(text: str) -> set[str]:
    return {
        tok
        for tok in re.findall(r"[a-z0-9]+", text.lower())
        if len(tok) >= 2 and tok not in _FINDING_STOPWORDS
    }


def _extract_line_number(file_line: str) -> int | None:
    m = re.search(r":\s*(\d+)|\bL(\d+)\b", file_line)
    if not m:
        return None
    val = int(m.group(1) or m.group(2))
    return val if val > 0 else None


def _finding_specificity(f: dict[str, Any], line_num: int | None) -> int:
    score = 2 if (line_num is not None and line_num > 0) else 0
    repro = str(f.get("minimal_repro_idea") or "").strip()
    if len(repro) >= 15 and repro.lower() not in {"n/a", "none", "todo", "unknown"}:
        score += 2
    elif len(repro) >= 6 and repro.lower() not in {"n/a", "none", "todo", "unknown"}:
        score += 1
    if len(str(f.get("hypothesis") or "").strip()) >= 20:
        score += 1
    if len(str(f.get("why_maintainers_merge") or "").strip()) >= 15:
        score += 1
    return score


def _matching_open_pr_notes(
    *,
    file_id: str | None,
    title_tokens: set[str],
    open_prs: list[dict[str, Any]],
) -> tuple[list[str], bool]:
    notes: list[str] = []
    exact_conflict = False
    for pr in open_prs:
        pr_files = set(str(f) for f in (pr.get("files") or []) if f)
        pr_tokens = _finding_tokens(str(pr.get("title") or ""))
        file_hit = bool(file_id and file_id in pr_files)
        shared = title_tokens & pr_tokens
        if file_hit and len(shared) >= 2:
            exact_conflict = True
            notes.append(f"PR #{pr.get('number')} ({pr.get('title')}) touches `{file_id}`")
        elif file_hit or len(shared) >= 3:
            notes.append(f"PR #{pr.get('number')} ({pr.get('title')})")
    return notes[:3], exact_conflict


def extract_candidates_for_fanout3(
    workdir: Path,
    *,
    max_candidates: int = 60,
) -> Path:
    """Aggregate, pre-rank (by cross-model votes, severity, specificity, open issues), and cap Fanout-3 candidates."""
    packet = json.loads((workdir / "norm_packet.json").read_text(encoding="utf-8"))
    repo_dir = Path(packet["workspace"]["repo_dir"])
    f2_path = workdir / "fanout" / "fanout2_scan.json"
    manifest_path = workdir / "fanout" / "repo_scan_manifest.jsonl"
    out_path = workdir / "fanout" / "fanout3_candidates.jsonl"
    out_path.parent.mkdir(parents=True, exist_ok=True)

    manifest_priority: dict[str, int] = {}
    if manifest_path.is_file():
        for ln in manifest_path.read_text(encoding="utf-8", errors="replace").splitlines():
            if ln.strip():
                try:
                    row = json.loads(ln)
                    if row.get("id"):
                        manifest_priority[str(row["id"])] = int(row.get("priority_score") or 0)
                except (json.JSONDecodeError, TypeError, ValueError):
                    continue

    open_prs = list(packet.get("open_prs") or [])
    clusters_by_file: dict[str, list[dict[str, Any]]] = {}
    models_per_file: dict[str, set[str]] = {}
    seen_exact_per_model: set[tuple[str, str, str]] = set()

    if f2_path.is_file():
        f2 = json.loads(f2_path.read_text(encoding="utf-8"))
        for row_idx, row in enumerate(f2.get("results") or []):
            parsed = row.get("parsed") or {}
            file_id = str(row.get("item_id") or "")
            model = str(row.get("model") or row.get("agent_id") or f"model_{row_idx}")
            models_per_file.setdefault(file_id, set()).add(model)
            row_sev = str(parsed.get("max_severity") or "none").lower()

            for f in parsed.get("findings") or []:
                title = str(f.get("title") or "").strip()
                if not title:
                    continue
                tokens = _finding_tokens(title)
                title_key = " ".join(sorted(tokens)) or title.lower()[:48]
                raw_title_key = title.lower()[:48]
                if (model, file_id, raw_title_key) in seen_exact_per_model:
                    continue
                seen_exact_per_model.add((model, file_id, raw_title_key))

                line_num = _extract_line_number(str(f.get("file_line") or ""))
                category = str(f.get("category") or "bug")
                is_sec = bool(f.get("is_security_vuln")) or category == "security_vuln"
                f_sev = str(f.get("severity") or row_sev).lower()
                sev_rank = _SEVERITY_RANK.get(f_sev, 0)
                spec = _finding_specificity(f, line_num)

                matched_cluster: dict[str, Any] | None = None
                for cand in clusters_by_file.get(file_id, []):
                    if model in cand["models"]:
                        continue
                    union = tokens | cand["tokens"]
                    jacc = (len(tokens & cand["tokens"]) / len(union)) if union else 0.0
                    same_kind = is_sec == cand["is_security_vuln"] or category == cand["category"]
                    near_line = (
                        line_num is not None
                        and cand["line_num"] is not None
                        and abs(line_num - cand["line_num"]) <= 5
                    )
                    if (
                        raw_title_key == cand["raw_title_key"]
                        or title_key == cand["title_key"]
                        or (same_kind and ((near_line and jacc >= 0.30) or jacc >= 0.50))
                    ):
                        matched_cluster = cand
                        break

                entry_detail = {
                    "model": model,
                    "title": title,
                    "category": category,
                    "file_line": str(f.get("file_line") or ""),
                    "hypothesis": str(f.get("hypothesis") or ""),
                    "why_maintainers_merge": str(f.get("why_maintainers_merge") or ""),
                    "minimal_repro_idea": str(f.get("minimal_repro_idea") or ""),
                    "severity": f_sev,
                    "specificity": spec,
                    "line_num": line_num,
                }
                if matched_cluster is not None:
                    matched_cluster["models"].append(model)
                    matched_cluster["entries"].append(entry_detail)
                    matched_cluster["tokens"].update(tokens)
                    matched_cluster["is_security_vuln"] = matched_cluster["is_security_vuln"] or is_sec
                    if sev_rank > matched_cluster["sev_rank"]:
                        matched_cluster["sev_rank"] = sev_rank
                        matched_cluster["max_severity"] = f_sev
                    if spec > matched_cluster["specificity"] or (
                        matched_cluster["line_num"] is None and line_num is not None
                    ):
                        matched_cluster["best"] = entry_detail
                        matched_cluster["specificity"] = max(matched_cluster["specificity"], spec)
                        if line_num is not None:
                            matched_cluster["line_num"] = line_num
                else:
                    clusters_by_file.setdefault(file_id, []).append({
                        "file_id": file_id,
                        "title_key": title_key,
                        "raw_title_key": raw_title_key,
                        "tokens": set(tokens),
                        "category": category,
                        "is_security_vuln": is_sec,
                        "sev_rank": sev_rank,
                        "max_severity": f_sev if f_sev in _SEVERITY_RANK else "none",
                        "specificity": spec,
                        "line_num": line_num,
                        "models": [model],
                        "entries": [entry_detail],
                        "best": entry_detail,
                    })

    ranked_records: list[tuple[tuple[Any, ...], dict[str, Any]]] = []
    snippet_cache: dict[str, str] = {}

    for file_id, clusters in clusters_by_file.items():
        if file_id not in snippet_cache:
            fp = repo_dir / file_id
            snippet_cache[file_id] = fp.read_text(encoding="utf-8", errors="replace")[:5000] if fp.is_file() else ""
        src_snippet = snippet_cache[file_id]
        total_models = max(1, len(models_per_file.get(file_id, ())))

        for c in clusters:
            best = c["best"]
            vote_count = len(c["models"])
            is_unanimous = total_models >= 2 and vote_count >= total_models
            if is_unanimous:
                agreement_score = vote_count * 30 + 25
            elif vote_count >= 2:
                agreement_score = vote_count * 30
            elif total_models == 1:
                agreement_score = 25
            else:
                agreement_score = 15

            sev_score = c["sev_rank"] * 8 + (6 if c["is_security_vuln"] else 0)
            spec_score = c["specificity"] * 2 + min(3, manifest_priority.get(file_id, 0) // 4)
            pr_notes, exact_pr_conflict = _matching_open_pr_notes(
                file_id=file_id, title_tokens=c["tokens"], open_prs=open_prs
            )
            priority_score = agreement_score + sev_score + spec_score - (15 if exact_pr_conflict else 0)

            model_list = sorted(dict.fromkeys(c["models"]))
            extra_notes = ""
            if len(c["entries"]) > 1:
                other_hyps = "; ".join(
                    f"[{e['model']}] {e['hypothesis']}" for e in c["entries"] if e["hypothesis"]
                )
                extra_notes = f"\nSupporting model hypotheses: {other_hyps}"
            pr_warn = f"\nPotential overlapping open PRs (check duplicate): {'; '.join(pr_notes)}" if pr_notes else ""

            dedupe_key = f"{file_id}:{c['raw_title_key']}"
            sort_key = (
                -priority_score,
                -vote_count,
                -c["sev_rank"],
                -c["specificity"],
                "0_scan",
                dedupe_key,
            )
            ranked_records.append((
                sort_key,
                {
                    "slug_title": best["title"],
                    "source": "fanout2_scan",
                    "is_security_vuln": c["is_security_vuln"],
                    "priority_score": priority_score,
                    "vote_count": vote_count,
                    "total_models": total_models,
                    "models": model_list,
                    "max_severity": c["max_severity"],
                    "content": (
                        f"Source: Fanout-2 code scan ({', '.join(model_list)} | agreement={vote_count}/{total_models} | severity={c['max_severity']})\n"
                        f"Title: {best['title']}\nCategory: {best['category']}\nLocation: {best['file_line']}\n"
                        f"Hypothesis: {best['hypothesis']}\nWhy mergeable: {best['why_maintainers_merge']}\n"
                        f"Repro idea: {best['minimal_repro_idea']}{extra_notes}{pr_warn}\n\n"
                        f"=== FILE EXCERPT ({file_id}) ===\n{src_snippet}"
                    ),
                },
            ))

    seen_issue_nums: set[int] = set()
    for iss in packet.get("open_triaged_issues") or []:
        num = int(iss.get("number") or 0)
        if num in seen_issue_nums:
            continue
        seen_issue_nums.add(num)
        title = str(iss.get("title") or "")
        labels = [str(lb) for lb in (iss.get("labels") or [])]
        lower_labels = {lb.lower() for lb in labels}
        is_sec = any("security" in lb for lb in lower_labels)
        has_ack = bool(iss.get("has_maintainer_ack"))
        has_confirmed = bool(lower_labels & {"security", "bug", "confirmed", "triaged", "accepted"})
        body_excerpt = str(iss.get("body_excerpt") or "").strip()
        spec = 2 if len(body_excerpt) >= 120 else (1 if len(body_excerpt) >= 20 else 0)
        priority_score = 70 + (20 if has_ack else 0) + (15 if is_sec else (10 if has_confirmed else 4)) + spec * 3
        pr_notes, exact_pr_conflict = _matching_open_pr_notes(
            file_id=None, title_tokens=_finding_tokens(title), open_prs=open_prs
        )
        if exact_pr_conflict:
            priority_score -= 15
        pr_warn = f"\nPotential overlapping open PRs (check duplicate): {'; '.join(pr_notes)}" if pr_notes else ""

        sort_key = (
            -priority_score,
            -1,
            -(4 if is_sec else 3),
            -spec,
            "1_issue",
            f"issue:{num:08d}",
        )
        ranked_records.append((
            sort_key,
            {
                "id": f"ISSUE_{num}_{re.sub(r'[^a-z0-9]+', '_', title.lower())[:24]}",
                "source": "open_triaged_issue",
                "is_security_vuln": is_sec,
                "priority_score": priority_score,
                "vote_count": 1,
                "total_models": 1,
                "models": [],
                "max_severity": "high" if (is_sec or has_ack) else "medium",
                "content": (
                    f"Source: Open Triaged Issue #{num} (0 competing open PRs)\n"
                    f"URL: {iss.get('url')}\nLabels: {', '.join(labels)}\n"
                    f"Maintainer ack: {has_ack}\n"
                    f"Title: {title}{pr_warn}\n\nBody:\n{iss.get('body_excerpt') or ''}"
                ),
            },
        ))

    ranked_records.sort(key=lambda pair: pair[0])
    if max_candidates > 0:
        ranked_records = ranked_records[:max_candidates]

    items: list[dict[str, Any]] = []
    scan_idx = 0
    for _, rec in ranked_records:
        if rec["source"] == "fanout2_scan":
            scan_idx += 1
            slug = re.sub(r"[^a-z0-9]+", "_", str(rec.pop("slug_title")).lower())[:28]
            rec_out = {"id": f"SCAN_{scan_idx:02d}_{slug}", **rec}
        else:
            rec_out = rec
        items.append(rec_out)

    with out_path.open("w", encoding="utf-8") as fh:
        for it in items:
            fh.write(json.dumps(it) + "\n")
    return out_path


def rank_fanout3_candidates(workdir: Path) -> Path:
    """Distill Fanout-3 disproved output into candidates_ranked.{json,md} with hard security routing."""
    f3_path = workdir / "fanout" / "fanout3_ranked.json"
    out_json = workdir / "candidates_ranked.json"
    out_md = workdir / "candidates_ranked.md"
    if not f3_path.is_file():
        raise FileNotFoundError(f"Missing Fanout-3 output: {f3_path}")
    f3 = json.loads(f3_path.read_text(encoding="utf-8"))

    by_id: dict[str, list[dict[str, Any]]] = {}
    for row in f3.get("results") or []:
        parsed = row.get("parsed") or {}
        cid = str(row.get("item_id") or "")
        if cid:
            by_id.setdefault(cid, []).append({"model": row.get("model"), **parsed})

    refuted_ids: set[str] = set()
    disp = f3.get("disprover_report") or {}
    for ref in disp.get("refuted") or []:
        if isinstance(ref, dict) and ref.get("item_id"):
            refuted_ids.add(str(ref["item_id"]).split("#", 1)[0])

    security_routes: list[dict[str, Any]] = []
    survivors: list[dict[str, Any]] = []
    dropped: list[dict[str, Any]] = []

    for cid, rows in by_id.items():
        any_sec = any(bool(r.get("is_security_vuln")) or r.get("verdict") == "ROUTE_TO_BOUNTY_PRIVATE" for r in rows)
        surv_votes = sum(1 for r in rows if r.get("verdict") == "SURVIVE")
        avg_fit = round(sum(float(r.get("direction_fit_score") or 0.0) for r in rows) / max(1, len(rows)), 2)
        avg_repro = round(sum(float(r.get("repro_feasibility") or 0.0) for r in rows) / max(1, len(rows)), 2)
        entry = {
            "id": cid,
            "kind": "SECURITY_VULN_PRIVATE" if any_sec else "PUBLIC_FIX_CANDIDATE",
            "is_security_vuln": any_sec,
            "disprover_refuted": cid in refuted_ids,
            "survive_votes": f"{surv_votes}/{len(rows)}",
            "avg_direction_fit": avg_fit,
            "avg_repro_feasibility": avg_repro,
            "recommended_path": "PRIVATE_SECURITY_DISCLOSURE" if any_sec else str(rows[0].get("recommended_path") or "ISSUE_FIRST"),
            "smallest_fix_scope": str(rows[0].get("smallest_fix_scope") or ""),
            "reasons": [str(r.get("falsification_reason") or "") for r in rows if r.get("falsification_reason")],
        }
        if any_sec:
            security_routes.append(entry)
        elif cid in refuted_ids or surv_votes == 0:
            entry["kind"] = "DROPPED"
            dropped.append(entry)
        else:
            survivors.append(entry)

    survivors.sort(key=lambda e: (-(e["avg_direction_fit"] + e["avg_repro_feasibility"]), e["id"]))
    summary = {"security_route_to_bounty": security_routes, "survivors": survivors, "dropped": dropped}
    out_json.write_text(json.dumps(summary, indent=2) + "\n", encoding="utf-8")

    md = ["# Candidates Ranked (Fanout-3 Cross-Family Disproved)", ""]
    if security_routes:
        md.append("## SECURITY VULNERABILITIES — HARD ROUTE TO `/bounty` / `SECURITY.md` (NEVER PUBLIC PR)")
        for s in security_routes:
            md.append(f"- `{s['id']}` (`{s['recommended_path']}`): {s['smallest_fix_scope']}")
        md.append("")
    md.append("## Surviving Public Fix Candidates")
    if survivors:
        for s in survivors:
            md.append(
                f"- `{s['id']}` | path=`{s['recommended_path']}` | fit={s['avg_direction_fit']} | repro={s['avg_repro_feasibility']} | votes={s['survive_votes']} — {s['smallest_fix_scope']}"
            )
    else:
        md.append("- None survived adversarial disproval.")
    md.extend(["", f"## Dropped / Disproved ({len(dropped)})"])
    for d in dropped[:15]:
        md.append(f"- `{d['id']}` (refuted={d['disprover_refuted']}): {'; '.join(d['reasons'][:2])}")

    out_md.write_text("\n".join(md) + "\n", encoding="utf-8")
    return out_md


def format_norm_packet_md(packet: dict[str, Any]) -> str:
    repo = packet["repo"]
    pol = packet["policy"]
    fp = packet["fingerprint"]
    lines = [
        f"# Contribution Norm Packet: {repo['name_with_owner']}",
        "",
        f"- **Gate Status:** `{packet['gate_status']}` · **Repo URL:** {repo['url']} · **Default Branch:** `{repo['default_branch']}` · **License:** `{repo['license']}`",
        f"- **Workspace:** `{packet['workspace']['workdir']}` · **Repo Clone:** `{packet['workspace']['repo_dir']}`",
        "",
        "## Policy & AI-Trap Sweep",
        f"- **AI Policy:** `{pol['ai_policy']}` (bans={len(pol['ai_ban_hits'])}, disclosures={len(pol['ai_disclosure_hits'])}, traps={len(pol['ai_trap_hits'])})",
        f"- **Gates:** CLA=`{pol['requires_cla']}` · DCO=`{pol['requires_dco']}` · Changeset=`{pol['requires_changeset']}` · Explicit Norm=`{pol['explicit_norm']}`",
    ]
    for hit in pol["ai_ban_hits"][:3]:
        lines.append(f"  - AI Ban (`{hit['source']}`): {hit['snippet']}")
    for hit in pol["ai_trap_hits"][:3]:
        lines.append(f"  - Trap (`{hit['source']}`, `{hit['kind']}`): {hit['snippet']}")

    lines.extend([
        "",
        "## Empirical External PR Fingerprint (Humans Only; Bots Excluded)",
        f"- **Viability:** `{fp['viability_flag']}` · **External Merge Rate:** `{fp['external_merge_rate']}` ({fp['external_merged_count']} merged / {fp['external_closed_unmerged_count']} closed-unmerged; core={fp['core_merged_count']}, bots_excluded={fp['bot_pr_count']})",
        f"- **Recommended Submission Path:** `{fp['recommended_submission_path']}` (issue_ref_ratio=`{fp['issue_ref_ratio']}`, preexisting_issue_ratio=`{fp['preexisting_issue_ratio']}`, discussion_ratio=`{fp['discussion_ref_ratio']}`, median_gap_hrs=`{fp['median_issue_to_pr_gap_hours']}`)",
        f"- **Size Norm:** median `{fp['median_changed_files']}` / p75 `{fp['p75_changed_files']}` files · median `{fp['median_churn']}` / p75 `{fp['p75_churn']}` churn",
        f"- **Style & Proof:** Conventional `{fp['conventional_commits_pct']}%` · DCO `{fp['dco_signoff_pct']}%` · Tests `{fp['test_file_inclusion_pct']}%` · Changesets `{fp['changeset_changelog_pct']}%`",
        "",
        f"## Open Triaged Issues with 0 Competing PRs ({len(packet['open_triaged_issues'])})",
    ])
    for iss in packet["open_triaged_issues"][:10]:
        lines.append(f"- #{iss['number']}: {iss['title']} ({', '.join(iss['labels']) or 'ack'}) -> {iss['url']}")

    open_prs = packet.get("open_prs") or []
    lines.extend([
        "",
        f"## Open PRs in Flight ({len(open_prs)} — Do Not Duplicate)",
    ])
    for opr in open_prs[:12]:
        files_s = ", ".join((opr.get("files") or [])[:5]) or "unlisted"
        lines.append(f"- #{opr.get('number')}: {opr.get('title')} (files: `{files_s}`) -> {opr.get('url')}")

    uv = packet.get("user_voice") or {}
    lines.extend([
        "",
        f"## User Voice Calibration (`@{uv.get('handle') or 'unauthenticated'}`)",
        f"- Samples: `{uv.get('sample_count', 0)}` · Conventional titles: `{uv.get('uses_conventional_titles_pct', 0.0)}%` · Common headings: `{uv.get('common_headings', [])}`",
        "",
        "## Local CI Commands Detected",
        *(f"- `{c}`" for c in (packet.get("ci_commands") or ["(none detected — inspect Makefile/workflows)"])),
    ])
    return "\n".join(lines) + "\n"


def run_mine(
    target: str,
    *,
    workdir: Path | None = None,
    user: str | None = None,
    ext_limit: int = 25,
    closed_limit: int = 10,
    cand_limit: int = 20,
    tag_limit: int = 5,
    issue_limit: int = 25,
    scan_limit: int = 40,
    no_clone: bool = False,
    fetch_diffs: bool = True,
    runner: RunFn = _default_run,
) -> tuple[dict[str, Any], int]:
    """Run Stage 0/1/2 read-only inspection, write norm_packet.{json,md} and /fanout inputs."""
    norm = normalize_repo_target(target, workdir_override=workdir, runner=runner)
    owner, repo, owner_repo = norm["owner"], norm["repo"], norm["owner_repo"]
    wd: Path = norm["workdir"]
    repo_dir: Path = norm["repo_dir"]
    wd.mkdir(parents=True, exist_ok=True)

    repo_meta = verify_public_repo(owner_repo, runner=runner)
    clone_info = ensure_readonly_clone(norm["repo_url"], owner_repo, repo_dir, no_clone=no_clone, runner=runner)
    effective_repo_dir = repo_dir if clone_info["cloned"] else None
    if effective_repo_dir is not None:
        clone_info["prepush_guard_installed"] = install_prepush_guard(effective_repo_dir, wd)

    policy_docs = collect_policy_files(owner_repo, effective_repo_dir, runner=runner)
    ci_commands = extract_ci_commands(effective_repo_dir, policy_docs)
    pr_batches = fetch_pr_batches(
        owner, repo, ext_limit=ext_limit, closed_limit=closed_limit, cand_limit=cand_limit, runner=runner
    )
    policy = scan_policy_and_traps(policy_docs, pr_batches["external_closed_unmerged"])
    policy["policy_snippets"] = {k: v[:1800] for k, v in policy_docs.items()}

    fingerprint = analyze_external_fingerprint(
        pr_batches["external_merged"],
        pr_batches["external_closed_unmerged"],
        policy,
        core_merged_count=pr_batches["core_merged_count"],
        bot_pr_count=pr_batches["bot_pr_count"],
    )
    release_info = mine_release_diffs(owner_repo, effective_repo_dir, tag_limit=tag_limit, runner=runner)
    open_prs, open_issues = mine_open_activity(owner, repo, issue_limit=issue_limit, runner=runner)
    user_voice = mine_user_voice(user_override=user, runner=runner)

    if policy["ai_policy"] == "HARD_AI_BAN":
        gate_status = "HOLD_AI_BAN"
        exit_code = 3
    elif fingerprint["viability_flag"] == "HOLD_NO_EXTERNAL_PRS":
        gate_status = "HOLD_NO_EXTERNAL_PRS"
        exit_code = 4
    elif policy["ai_policy"] != "ALLOWED" or fingerprint["viability_flag"] == "LOW_EXTERNAL_ACCEPTANCE":
        gate_status = "PASS_WITH_WARNINGS"
        exit_code = 0
    else:
        gate_status = "PASS"
        exit_code = 0

    fanout_pr = export_pr_history_for_fanout(
        owner_repo,
        pr_batches["external_merged"],
        pr_batches["external_closed_unmerged"],
        policy,
        fingerprint,
        wd,
        pr_diff_limit=ext_limit,
        fetch_diffs=fetch_diffs,
        runner=runner,
    )
    fanout_scan = build_repo_scan_manifest(
        effective_repo_dir, release_info, pr_batches["external_merged"], open_issues, wd, scan_limit=scan_limit
    )

    packet: dict[str, Any] = {
        "schema_version": "contribute.norm_packet.v1",
        "generated_at": datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "gate_status": gate_status,
        "repo": repo_meta,
        "workspace": {
            "workdir": str(wd),
            "repo_dir": str(repo_dir),
            "clone": clone_info,
        },
        "policy": {k: v for k, v in policy.items() if k != "policy_snippets"},
        "fingerprint": fingerprint,
        "ci_commands": ci_commands,
        "release_diffs": release_info,
        "recent_merged_prs": [
            {
                "number": p["number"],
                "title": p["title"],
                "url": p["url"],
                "merged_at": p["merged_at"],
                "author": p["author"],
                "author_association": p["author_association"],
                "changed_files": p["changed_files"],
                "additions": p["additions"],
                "deletions": p["deletions"],
                "labels": p["labels"],
                "files": p["files"][:25],
            }
            for p in pr_batches["recent_merged"]
        ],
        "open_prs": open_prs,
        "open_triaged_issues": open_issues,
        "user_voice": user_voice,
        "fanout_inputs": {**fanout_pr, **fanout_scan},
    }

    (wd / "norm_packet.json").write_text(json.dumps(packet, indent=2) + "\n", encoding="utf-8")
    (wd / "norm_packet.md").write_text(format_norm_packet_md(packet), encoding="utf-8")
    synth_acceptance_profile(wd)
    return packet, exit_code


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description="Contribute Mine: read-only OSS norm miner & chained /fanout builder.")
    sub = p.add_subparsers(dest="command", required=True)

    sp_mine = sub.add_parser("mine", help="Inspect public repo, mine external PR norms/diffs, and export /fanout manifests.")
    sp_mine.add_argument("target", help="owner/repo, GitHub URL, or local git checkout.")
    sp_mine.add_argument("--workdir", default=None, help="Override workdir (default: ${OSS_CONTRIB_DIR:-$HOME/dev/oss}/<repo>).")
    sp_mine.add_argument("--user", default=None, help="GitHub handle for voice calibration.")
    sp_mine.add_argument("--ext-limit", type=int, default=25)
    sp_mine.add_argument("--closed-limit", type=int, default=10)
    sp_mine.add_argument("--cand-limit", type=int, default=20)
    sp_mine.add_argument("--tag-limit", type=int, default=5)
    sp_mine.add_argument("--issue-limit", type=int, default=25)
    sp_mine.add_argument("--scan-limit", type=int, default=40)
    sp_mine.add_argument("--no-clone", action="store_true")
    sp_mine.add_argument("--no-diffs", action="store_true")
    sp_mine.add_argument("--allow-hold", action="store_true", help="Exit 0 even on HOLD_AI_BAN or HOLD_NO_EXTERNAL_PRS.")
    sp_mine.add_argument("--json", action="store_true")

    sp_synth = sub.add_parser("synth-profile", help="Synthesize norm_packet.json + Fanout-1 JSON into acceptance_profile.md.")
    sp_synth.add_argument("workdir")

    sp_ext = sub.add_parser("extract-candidates", help="Compile Fanout-2 findings + zero-PR issues into fanout3_candidates.jsonl.")
    sp_ext.add_argument("workdir")
    sp_ext.add_argument(
        "--max-disprove-candidates",
        type=int,
        default=60,
        help="Cap pre-ranked candidates sent to Fanout 3 (default: 60; 0 disables cap).",
    )

    sp_rank = sub.add_parser("rank-candidates", help="Distill Fanout-3 disproved results into candidates_ranked.{json,md}.")
    sp_rank.add_argument("workdir")

    sp_plan = sub.add_parser("fanout-plan", help="Print or run the 3-stage chained /fanout sweep with cloud GPU guard.")
    sp_plan.add_argument("workdir")
    sp_plan.add_argument("--panel", default="diverse-3")
    sp_plan.add_argument("--budget-usd", type=float, default=0.45)
    sp_plan.add_argument("--dry-run", action="store_true")
    sp_plan.add_argument("--allow-local", action="store_true")
    sp_plan.add_argument("--gpu-busy", action="store_true")
    sp_plan.add_argument("--env-file", default=None, help="Optional .env file checked before fallback .env paths.")
    sp_plan.add_argument(
        "--max-disprove-candidates",
        type=int,
        default=60,
        help="Max pre-ranked candidates passed to Fanout 3 (default: 60; 0 disables cap).",
    )
    sp_plan.add_argument("--execute", action="store_true", help="Run the 3 chained fanout stages + post hooks sequentially.")
    return p


SUBCOMMANDS = frozenset({"mine", "synth-profile", "extract-candidates", "rank-candidates", "fanout-plan"})


def main(argv: list[str] | None = None) -> int:
    raw_argv = list(sys.argv[1:] if argv is None else argv)
    if raw_argv and raw_argv[0] not in SUBCOMMANDS and not raw_argv[0].startswith("-"):
        raw_argv = ["mine", *raw_argv]

    args = build_parser().parse_args(raw_argv)
    if args.command == "mine":
        try:
            packet, code = run_mine(
                args.target,
                workdir=Path(args.workdir) if args.workdir else None,
                user=args.user,
                ext_limit=args.ext_limit,
                closed_limit=args.closed_limit,
                cand_limit=args.cand_limit,
                tag_limit=args.tag_limit,
                issue_limit=args.issue_limit,
                scan_limit=args.scan_limit,
                no_clone=bool(args.no_clone),
                fetch_diffs=not bool(args.no_diffs),
            )
        except Exception as exc:
            print(f"ERROR: {exc}", file=sys.stderr)
            return 2

        if args.json:
            print(json.dumps(packet, indent=2))
        else:
            print(format_norm_packet_md(packet))
        return 0 if args.allow_hold else code

    if args.command == "synth-profile":
        p = synth_acceptance_profile(Path(args.workdir).expanduser().resolve())
        print(str(p))
        return 0

    if args.command == "extract-candidates":
        p = extract_candidates_for_fanout3(
            Path(args.workdir).expanduser().resolve(),
            max_candidates=args.max_disprove_candidates,
        )
        print(str(p))
        return 0

    if args.command == "rank-candidates":
        p = rank_fanout3_candidates(Path(args.workdir).expanduser().resolve())
        print(str(p))
        return 0

    if args.command == "fanout-plan":
        wd = Path(args.workdir).expanduser().resolve()
        env_file = Path(args.env_file) if args.env_file else None
        if not args.execute:
            try:
                plan = build_fanout_plan(
                    wd,
                    panel=args.panel,
                    budget_usd=args.budget_usd,
                    allow_local=bool(args.allow_local),
                    gpu_busy=True if args.gpu_busy else None,
                    dry_run=bool(args.dry_run),
                    env_file=env_file,
                    max_disprove_candidates=args.max_disprove_candidates,
                )
            except ValueError as exc:
                print(f"ERROR: {exc}", file=sys.stderr)
                return 2
            print(json.dumps(plan, indent=2))
            return 0

        try:
            res, rc = execute_fanout_plan(
                wd,
                panel=args.panel,
                budget_usd=args.budget_usd,
                allow_local=bool(args.allow_local),
                gpu_busy=True if args.gpu_busy else None,
                dry_run=bool(args.dry_run),
                env_file=env_file,
                max_disprove_candidates=args.max_disprove_candidates,
            )
        except ValueError as exc:
            print(f"ERROR: {exc}", file=sys.stderr)
            return 2
        if rc != 0:
            print(res.get("error") or f"ERROR in fanout-plan (exit={rc})", file=sys.stderr)
            return rc
        print(json.dumps(res, indent=2))
        return 0

    return 2


if __name__ == "__main__":
    raise SystemExit(main())
