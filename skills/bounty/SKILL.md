---
name: bounty
description: Vet, locally reproduce, and package responsible bug bounty or vulnerability disclosure submissions (HackerOne, Bugcrowd, Intigriti, Patchstack, Wordfence, GHSA, VDP) using an 11-stage pipeline. Use when auditing a target for bounties, verifying a security finding, drafting or polishing a vulnerability report/advisory, or handling triage follow-up.
argument-hint: "[program URL, repo URL/path, or owner/repo] [optional focus, --from=<stage>, or --candidate=<slug>]"
---

# Bounty

Method first. Stack second. Be the researcher every security team wants to invite back: polite, concise, locally verified, conservative on severity, and genuinely helpful to the engineer fixing the bug. Keep every unpatched finding **private** until coordinated disclosure completes, and stop at human review before any external submission.

Three hard gates control the pipeline:

1. **Stage 1 — Scope & policy (`in-scope`).** Confirm active program rules, asset eligibility, and AI/automation policy before auditing.
2. **Stage 6 — Local reproduction & fix verification (`red → green`).** Prove every candidate **red** on the latest upstream version in an isolated environment, and whenever source is available, prepare a minimal defensive fix diff + regression test that turns it **green** locally. No repro, no submission.
3. **Stage 8 — Signal, etiquette & anti-ban check (`signal`).** Match accepted platform disclosures, verify conservative CVSS/VRT severity, strip all filler, and enforce batch-pacing and anti-ban rules.

## Input

- `argument`: Program brief URL, public GitHub repo URL (`https://github.com/owner/repo`), `owner/repo`, or an explicit local checkout path.
- `focus` *(optional)*: Specific subsystem, bug class, or candidate hint (e.g., `authz`, `mcp`, `oauth`, `graphql`).
- `--from=<stage>`: Resume from a later stage (`6`, `8`, `9`, `10`, or `11`).
- `--candidate=<slug>`: Narrow execution to one surviving candidate slug.

## Ownership

- **Automation** runs Stages 1–9 and prepares Stage 11 drafts.
- **Human** owns Stage 10 viability review, final submission clicks, and every external message on Bugcrowd, HackerOne, Intigriti, Patchstack, Wordfence, or vendor VDPs.

## Setup

1. Normalize the target to a program identifier and (for source-available targets) `owner/repo` + `https://github.com/<owner>/<repo>`.
2. Keep all work **private** under `~/dev/bounties/<repo>/` (clone upstream read-only with `git clone --filter=blob:none` or a full clone so `git blame` commit history is intact for Stage 5 code-age gating; avoid `--depth 1` on mature bounty targets—never create a public fork, never push unpatched findings to a public repo, never open public issues or PRs; GitHub's GHSA **temporary private fork** is the one safe exception once an advisory exists).
3. If an explicit local checkout path is passed, verify its remote and compare against the latest upstream default branch before hunting so stale forks never produce already-patched findings.
4. Check for `raven` (`command -v raven` or `~/dev/raven`) and local Docker (`docker info`) to support glass-box scanning and isolated verification.
5. Create `~/dev/bounties/<repo>/submissions/<YYYYMMDD>/` for surviving drafts and proof artifacts.

**Done when:** target repo/program is normalized, clean private workspace exists on latest upstream HEAD, and local tooling (`raven`, Docker, language toolchains) is inventoried.

## Stage 1: Program & scope gate (`in-scope`)

Read [PROGRAM-RULES.md](PROGRAM-RULES.md) before proceeding. Verify the live program directly from its official brief or `SECURITY.md`—never rely on memory because programs pause, move platforms, or tighten AI rules frequently.

Record in `~/dev/bounties/<repo>/scope.md`:
- Platform & status (active paid bounty vs. VDP, paused/closed check, CNA status).
- Exact in-scope repos, branches/versions, and deployed assets.
- Program rules: required headers/User-Agent, rate limits, test-account-only boundaries, safe harbor, and **AI-assistance / automation disclosure policy**.
- Out-of-scope / excluded vulnerability classes and non-qualifying severities.

If the target has no active program (or forbids the planned research method), stop and ask the user whether to proceed as VDP-only or pick another target.

**Done when:** `scope.md` locks in-scope assets, active payout/VDP status, AI/automation policy, and excluded classes.

## Stage 2: Mine candidates (evidence-first)

Anchor every candidate in concrete code or diff evidence—never invent hypotheses from intuition alone.

1. **Fresh-change mining (highest zero-day yield):** inspect the last 20 merged PRs and recent release/tag diffs on upstream (`gh pr list -R <owner/repo> --state merged --limit 20`, `git log -n 30 --oneline`) to pinpoint newly added endpoints, auth changes, parsers, plugins, AI/MCP integrations, and webhooks.
2. **Automated glass-box & advisory sweep:** when `raven` is available, run `raven --json glassbox analyze --repo <workspace>` and `raven advisory match` (offline) to map routes, unauthenticated endpoints, trust boundaries, and sinks.
3. **Parallel adversarial source audit:** when the host supports subagents and the repo has >15 source files, fan out 2–4 read-only subagents sharded by disjoint trust boundary (e.g., Authz/BOLA/RBAC/RAG, SSRF/OAuth/Webhooks/MCP, File-Ops/Artifacts/Parsers/Media, GraphQL/SQL/State-Machines). Require every subagent to trace the **full call chain** (router middleware → handler → permissions → service → store) and discard false positives.

Log each raw candidate with: one-sentence hypothesis, trust boundary crossed, exact `file:line` call chain, evidence anchor, and suspected CWE.

**Done when:** recent diffs, automated scan, and every in-scope trust boundary have been audited, and every candidate carries exact `file:line` evidence.

## Stage 3: Scope & program-fit filter

Filter every raw candidate against `scope.md` and [PROGRAM-RULES.md](PROGRAM-RULES.md). Drop immediately if it:
- Falls into the program's excluded vulnerability classes (e.g., self-XSS, missing headers, volumetric DoS, theoretical/non-exploitable lint warnings).
- Requires non-default insecure configuration or trusted-admin-only privileges with no boundary crossing.
- Targets test fixtures, dev-only scripts, or out-of-scope plugins/submodules.

**Done when:** every surviving candidate is strictly `in-scope` under the program's published rules.

## Stage 4: Adversarial skeptic interview

Interrogate each surviving candidate relentlessly before investing reproduction time:

1. What exact security boundary is crossed (attacker role → unauthorized capability or data)?
2. Does every middleware, router guard, secondary permission check, and **upstream caller/token issuer** (e.g., Rails auth service for a microservice, host app RBAC for a plugin) actually permit this end-to-end?
3. What would falsify the claim?
4. What is the smallest deterministic local reproduction on the latest upstream version?
5. Could tests, comments, or docs show this behavior is intentional?
6. Does this share a root cause with another candidate, and are there sibling endpoints/queries with the same pattern? Collapse shared root causes into one stronger submission listing every affected path (and note confirmed-safe siblings so maintainers don't re-audit them); keep distinct root causes separate.

Drop every candidate that fails any question. Assign each survivor a concise `<slug>`.

**Done when:** every survivor has passed all six questions, shared root causes are collapsed, and distinct submissions have slugs.

## Stage 5: Upstream cross-check, code-age & dedupe

Before reproducing, verify each survivor is net-new on latest upstream and passes the legacy-dupe gate:
- Confirm the vulnerable code exists on the **latest upstream default branch / latest release tag** (critical when starting from a fork or pinned version).
- **Mandatory `git blame` code-age gate (`likely_duplicate_old_code`):** Run `git blame --porcelain -L <line>,<line> -- <file>` on the vulnerable lines and record `code_age_days` (`<= 30d` = `low` dupe risk, `31–60d` = `medium`, `> 60d` or `unknown` = `high`). On mature public cash programs (HackerOne, Bugcrowd, Huntr), **auto-park static-HEAD findings with `code_age_days > 60` (or `unknown`)** in `~/.raven/ledger.db` (`--park-reason likely_duplicate_old_code`) and stop before Stage 6—old unpatched bugs on mega-programs frequently duplicate private or closed-`Informative` reports that never appear in public advisories. Proceed only for net-new watched diffs (`<= 60d`), VDP/defensive targets, niche plugins, or an explicit human override.
- Search the repo's GitHub Security Advisories, recent commits/PRs, release notes, and public CVE/OSV databases for the affected file/function.
- Drop anything already patched, publicly disclosed, or under an existing advisory.

**Done when:** every surviving candidate is confirmed present and unpatched on latest upstream HEAD, has a verified `code_age_days` passing the legacy-dupe gate (or explicit human override), and has no prior advisory or CVE.

## Stage 6: Reproduce locally (`red` — Hard Gate 2)

**No repro, no submission.** Prove every surviving candidate **red** in an isolated local environment (Docker Compose on `127.0.0.1`, local test server, or failing integration test against unmodified upstream).

Rules:
- Keep all testing strictly local or within explicitly authorized test environments using only your own test accounts (`principal_a` ↔ `principal_b`). Never probe production instances, public cloud services, or other users' data—especially when a local Docker/unit reproduction is possible.
- Require **2× clean, deterministic red runs** with zero flakiness (`raven finding bounty-check` when using RAVEN).
- Save minimal, redacted proof artifacts (exact command sequence, HTTP request/response excerpts, server logs, or failing test output) inside `~/dev/bounties/<repo>/submissions/<YYYYMMDD>/<slug>-proof/`.
- **Engineer-ready fix & regression test (strong maintainer signal):** For source-available targets, write a minimal, idiomatic defensive patch (no unrelated refactors) + a drop-in regression test matching the repo's test style, verify locally that the repro flips **red → green** and existing package tests stay green, export the clean unified diff (`git diff`) into the report, and revert the local working tree so the clone stays clean. Never push or open a public PR with an unpatched fix.
- Drop any candidate that fails to reproduce cleanly.

**Done when:** every surviving candidate has 2× verified **red** local proof on latest upstream HEAD, saved redacted evidence, and (for OSS targets) a clean locally verified minimal fix diff + regression test.

## Stage 7: Re-examine intentional behavior & calibrate severity

Take a skeptical second look at each reproduced finding:
- Re-check unit/integration tests and architecture docs for intentional tradeoffs; note any nuance honestly in the report so the triager trusts your judgment.
- Score CVSS 3.1/4.0 and platform VRT (`P1`–`P4`) **conservatively** using realistic preconditions and blast radius. Under-claiming slightly and getting upgraded builds **signal**; inflating severity gets reports downgraded or rejected.

**Done when:** every finding has a verified, conservative CVSS/VRT score and honest preconditions.

## Stage 8: Platform shape & signal audit (`signal` — Hard Gate 3)

Read [REPORT-FORMAT.md](REPORT-FORMAT.md) and `~/.agents/skills/to-ste/SKILL.md` (`to-ste`, `flavored` mode) before drafting.
- Review 3–5 recent disclosed advisories or accepted reports for the same program/platform to match expected section order, conciseness, and impact framing.
- Apply **signal** hygiene via `to-ste` (`flavored` mode): crisp active-voice technical English, zero AI filler, zero em-dashes, concrete impact, exact `file:line` root cause, and a verified defensive fix.
- Run a secret/PII leak check over every draft and proof artifact (strip real tokens, cookies, local usernames, and internal hostnames).
- Verify any required program disclosures (e.g., AI-tool disclosure if the program brief requires it).

**Done when:** platform template, `to-ste` rules, disclosures, and leak-free evidence rules are locked for every survivor.

## Stage 9: Draft submission package(s)

Produce **one standalone, copy-paste-ready Markdown file per distinct root cause** under `~/dev/bounties/<repo>/submissions/<YYYYMMDD>/<slug>.md`, plus a master `INDEX.md` ranking all submissions in the batch by `signal` and expected payout.

Each submission file must follow [REPORT-FORMAT.md](REPORT-FORMAT.md) and include:
- Platform-matched title
- Executive summary (2–3 sentences, impact first)
- Affected component, repo, version/commit SHA, CWE, and conservative CVSS/VRT
- Preconditions and attacker role
- Exact step-by-step local reproduction (clean, minimal, reproducible by a triager in <5 minutes)
- Observed vs. expected behavior + redacted proof excerpts
- Root cause (`file:line` call chain) and **Related Code Paths Checked** (affected siblings collapsed here + confirmed-safe siblings to save engineer time)
- Concrete defensive remediation: minimal unified patch diff + drop-in regression test snippet (verified green locally when possible)
- Program-required disclosures (if any) + brief, polite, collaborative closing note

After drafting each submission file (and any split form-field paste files), run the `to-ste` (`flavored` mode) pass and verify it with `python3 ~/.agents/skills/to-ste/scripts/ste-lint.py <file>`. Fix offenders until `em_dash=0`, banned/marketing/passive/contraction/hedge counts are `0`, instructions are ≤20 words, and descriptive sentences are ≤25 words (leaving fenced code, diffs, and inline identifiers untouched).

**Done when:** every surviving root cause has a complete, leak-checked, `ste-lint.py`-verified submission file and `INDEX.md` summarizes the full batch.

## Stage 10: Human viability review, pacing & manual submit (Hard Stop)

Stop here and hand off cleanly. Never submit to any external platform automatically.

Present to the human:
- Ranked batch table (`# | Slug | Target | VRT / CVSS | Est. Value | Local Repro | Fix Diff | File`)
- **Recommended submission pacing:** Never flood a program with a large batch at once. Recommend submitting the **top 1–3 strongest, cleanest findings first**, waiting for initial triage calibration, and staggering remaining reports so triage queues aren't overwhelmed and any shared scope nuance is caught early.
- Summary of discarded candidates and why (proves filtering rigor)
- Expected triager objections or duplicate risks per finding
- Exact submission portal URL and any program rules (AI disclosure, custom headers, SLA expectations) to double-check before clicking Submit

Wait for explicit human review, edits, and confirmation that submissions were sent.

## Stage 11: Triage follow-up & coordinated disclosure (`--from=11`)

When resumed after triager feedback, vendor questions, or patch release:
1. **Be the easiest researcher to work with:** Reply promptly, appreciatively, and concisely with direct code/repro evidence. Never nag before the program's published SLA window, never demand higher bounties, and never threaten disclosure.
2. **Handle disagreements with evidence, once:** If you believe impact was misunderstood, present one calm, factual clarification with concrete proof—then accept the program's final severity or duplicate/informative ruling gracefully to protect long-term **signal** and private-invite eligibility.
3. **Offer pre-release fix verification & GHSA temporary private fork PRs:**
   - When submitting via **GitHub Security Advisories (GHSA)** and a temporary private fork (`<owner>/<repo>-ghsa-xxxx-xxxx-xxxx`) is created, clone it privately into `~/dev/bounties/<repo>-ghsa-<id>/`, verify `isPrivate == true`, branch off the default branch, apply the minimal defensive fix (+ regression test if the repo has a test suite), run the repo's exact CI/linter checks locally, and stop for human approval before pushing the branch and opening the private PR inside the advisory.
   - When the vendor shares a candidate patch or ships a fix, re-run your local repro to confirm **red → green**, check for sibling bypasses (any net-new bypass starts a fresh run), and thank the team once confirmed.
4. For accepted bugs on non-CNA vendors, track coordinated CVE reservation/publication via MITRE CNA-LR only after the vendor's patch and agreed grace window (see [PROGRAM-RULES.md](PROGRAM-RULES.md)).

## Output format

```text
Target: <program / owner/repo>
Program: <platform, paid/VDP, CNA status, portal URL>
Private workspace: ~/dev/bounties/<repo>
Upstream HEAD: <sha> (<date>)
Resume stage: <full run or N>

Stage 1 (scope): <in-scope / stopped>
Stage 2 (mined): <count> raw candidates
Stage 3 (scope fit): <count> in-scope
Stage 4 (skeptic): <count> survived interview (<count> collapsed)
Stage 5 (dedupe): <count> unpatched on latest upstream
Stage 6 (repro): <count> verified red (2x clean)
Stage 7 (calibrated): <severity breakdown>
Stage 8 (signal): leak-checked, platform-shaped, to-ste linted (<per100w>)
Stage 9 (drafted): <count> submission files in ~/dev/bounties/<repo>/submissions/<YYYYMMDD>/
Stage 10: paused for human viability review & manual submit

Submissions ready:
- <slug> (<VRT / CVSS>, est. <$range>) -> <file path>

Next action:
- Review drafts and submit manually at <portal URL>
```
