---
name: bounty
description: Vet, locally reproduce, and package responsible bug bounty or vulnerability disclosure submissions (HackerOne, Bugcrowd, Intigriti, Patchstack, Wordfence, GHSA, VDP) using an 11-stage pipeline. Use when auditing a target for bounties, verifying a security finding, drafting or polishing a vulnerability report/advisory, or handling triage follow-up.
argument-hint: "[program URL, repo URL/path, or owner/repo] [optional focus, --from=<stage>, or --candidate=<slug>]"
---

# Bounty

Method first. Stack second. Be the researcher every security team wants to invite back: polite, concise, locally verified, conservative on severity, and genuinely helpful to the engineer fixing the bug. Keep every unpatched finding **private** until coordinated disclosure completes, and stop at human review before any external submission.

Three hard gates control the pipeline:

1. **Stage 1 — Scope & policy (`in-scope`).** Confirm active program rules, GA asset eligibility, platform scope cutoffs, and AI/automation policy before auditing.
2. **Stage 6 — Live end-to-end reproduction & fix verification (`red → green`).** Prove every candidate **red** live against the **latest stable full GA release** (confirmed still unpatched across all newer pre-releases, hotfix branches, and HEAD; no unit-test-only PoCs on third-party triaged platforms), and whenever source is available, prepare a minimal defensive fix diff + regression test that turns it **green** locally. No live repro, no submission.
3. **Stage 8 — Audience-matched packaging, signal & anti-ban check (`signal`).** Match the reader (pentester-first live repro for third-party triagers vs. maintainer-first for GHSA/VDP), verify conservative CVSS/VRT privilege-boundary sanity, strip all filler, and enforce batch-pacing and honest disclosure rules.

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

1. **Fresh-change mining (highest zero-day yield):** inspect the last 20 merged PRs and recent release/tag diffs on upstream (`gh pr list -R <owner/repo> --state merged --limit 20`, `git log -n 30 --oneline`) to pinpoint newly added endpoints, auth changes, parsers, plugins, AI/MCP integrations, and webhooks. On mature competitive cash programs (`Bugcrowd`, `HackerOne`, `Intigriti`, `Patchstack`, `Wordfence`), prioritize **net-new vulnerable logic introduced within the last `0–14 days`** (green first-mover lane)—not legacy code sitting in a file that merely received a recent refactor or unrelated PR.
2. **Automated glass-box & advisory sweep:** when `raven` is available, run `raven --json glassbox analyze --repo <workspace>` and `raven advisory match` (offline) to map routes, unauthenticated endpoints, trust boundaries, and sinks.
3. **Parallel adversarial source audit:** when the host supports subagents and the repo has >15 source files, fan out 2–4 read-only subagents sharded by disjoint trust boundary (e.g., Authz/BOLA/RBAC/RAG, SSRF/OAuth/Webhooks/MCP, File-Ops/Artifacts/Parsers/Media, GraphQL/SQL/State-Machines). Require every subagent to trace the **full call chain** (router middleware → handler → permissions → service → store) and discard false positives.

Log each raw candidate with: one-sentence hypothesis, trust boundary crossed, exact `file:line` call chain, evidence anchor, and suspected CWE.

**Done when:** recent diffs, automated scan, and every in-scope trust boundary have been audited, and every candidate carries exact `file:line` evidence.

## Stage 3: Scope & program-fit filter

Filter every raw candidate against `scope.md` and [PROGRAM-RULES.md](PROGRAM-RULES.md) (including Section 4a). Drop or park immediately if it:
- Falls into the program's excluded vulnerability classes (e.g., self-XSS, missing headers, volumetric DoS, theoretical/non-exploitable lint warnings) or fails a hard platform scope cutoff (e.g., Patchstack June 1, 2026 non-mVDP exclusions and `< 1,000` install floor; Wordfence cash install tiers).
- Fails the **Two-Direction Release Gate** on an open-source target (all platforms, including `GHSA` and `Vendor VDP`):
  - **Direction 1 fail:** Exists **only** on unreleased `main`/`master`/`develop`, `-rc`, `-alpha`, `-beta`, or `-dev` branches (not in the **latest stable full GA release**) -> park/hold until GA ships.
  - **Direction 2 fail:** Exists on an older release or latest GA, **but is already patched** in any newer pre-release (`alpha`/`beta`/`rc`), `hotfix-*`/`release-*` branch, open PR, or default HEAD -> drop immediately.
- Requires non-default insecure configuration or trusted-admin-only privileges with no boundary crossing.
- Targets test fixtures, dev-only scripts, or out-of-scope plugins/submodules.

**Done when:** every surviving candidate is strictly `in-scope`, clears platform scope cutoffs, and passes both directions of the Two-Direction Release Gate.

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

## Stage 5: Upstream cross-check, Two-Direction Release Gate, code-age & dedupe

Before reproducing, verify each survivor passes **both** directions of the Two-Direction Release Gate, clears the legacy-dupe gate, and has zero prior advisories:
- **Two-Direction Release Gate (Mandatory for ALL Open-Source Targets):**
  1. **Direction 1 (Latest Stable Full GA Release):** Query live upstream releases/tags to identify the exact **latest stable full GA release** (never alpha/beta/rc, never an outdated release) and confirm the vulnerable code ships in that exact GA tag. If the bug only exists on unreleased `main`/`master`/`develop` or pre-release tags, **park/disqualify** until GA ships.
  2. **Direction 2 (Unpatched Forward Through HEAD):** Inspect **every newer pre-release (`alpha`/`beta`/`rc`), `hotfix-*` / `release-*` branch, open PR, and default branch HEAD (`main`/`master`/`develop`)** and confirm the vulnerable code is **still unpatched across all of them**. If already fixed in any newer pre-release, hotfix branch, open PR, or HEAD, **disqualify/drop** immediately.
  3. **Gate Rule:** Only findings passing **BOTH Direction 1 and Direction 2** advance to Stage 6 as submission candidates. Record exact verified GA tag, checked pre-release/hotfix refs, and HEAD SHA.
- **Empirical Freshness & Shallow-Clone Gate (`likely_duplicate_old_code`):** Always verify true introducing commit age on **full upstream commit history** (`git rev-parse --is-shallow-repository` must be `false`, or verify via upstream GitHub GraphQL / GitLab `blame` APIs). **Never** trust `git blame` from `git clone --depth 1` or other shallow clones—shallow clones clamp older commits onto the shallow boundary commit and create a false "fresh" age (`unknown_shallow`, never treated as `green`). Blame the **actual commit that introduced the vulnerable logic**, not an unrelated recent file touch or triggering PR ("freshness illusion"). Classify true blame age into empirical bands:
  - **`0–14d` (`green` — First-Mover Lane):** Priority submission window on competitive cash programs (`low` duplicate risk).
  - **`15–30d` (`yellow` — Contested Window):** Proceed with caution; rival hunters begin sweeping newly introduced or PR-surfaced code around `18–30d`.
  - **`> 30d` (`red` — High Duplicate Risk / Saturated):** On mature competitive cash platforms (`Bugcrowd`, `HackerOne`, `Intigriti`, `Patchstack`, `Wordfence`), code older than `30d` is empirically saturated (`18–46d` first-finder window; legacy code frequently duplicates private or closed-`Informative` reports that never appear in public advisories). Flag as `high` duplicate risk and **auto-park** (`--park-reason likely_duplicate_old_code`) before Stage 6 unless strong fresh-bypass evidence exists (e.g., an incomplete recent security patch or newly introduced bypass path) or an explicit human override is given.
  - **`unknown_shallow` / `unknown`:** Never label `green`; resolve against full upstream history before advancing to Stage 6.
  - **Low-competition VDP / GHSA / CVE tracks:** Unaffected—older code remains viable on lower-competition direct-to-maintainer VDP and OSS GHSA tracks.
- Search the repo's GitHub Security Advisories, recent commits/PRs, release notes, and public CVE/OSV databases for the affected file/function.
- Drop anything already patched, publicly disclosed, or under an existing advisory.

**Done when:** every surviving candidate passes **both** directions of the Two-Direction Release Gate (present in latest stable full GA AND still unpatched across all newer pre-releases, hotfix branches, open PRs, and default HEAD), has a verified `code_age_days` passing the legacy-dupe gate (or explicit human override), and has no prior advisory or CVE.

## Stage 6: Live end-to-end reproduction (`red` — Hard Gate 2)

**No live repro, no submission.** Prove every surviving candidate **red** end-to-end against a running instance of the **latest stable full GA release** (not an alpha/beta/rc or outdated version; run via local Docker Compose on `127.0.0.1` or an explicitly authorized program test sandbox), and verify the same vulnerable code path remains unpatched across newer pre-releases, hotfix branches, and default HEAD.

Rules:
- **Live triager-reproducible PoC gate (`live_http` / `live_ws` / `live_e2e`):** On third-party triaged platforms (`Bugcrowd`, `HackerOne`, `Intigriti`, `Patchstack`, `Wordfence`), primary proof **MUST** run live over HTTP, WebSocket, or browser UI against a running GA instance so a triager can verify it in 3–5 minutes without cloning or compiling source. Capture concrete, redacted raw HTTP/WS requests and responses (plus screenshots or a short recording when UI-visible). **Do not** submit unit-test-only (`go test`, PHPUnit-only) or mocked-API PoCs as primary proof on third-party platforms—triagers close them as "Not Reproducible / potentially AI-generated".
- Keep all testing strictly local or within explicitly authorized test environments using only your own test accounts (`principal_a` ↔ `principal_b`). Never probe production instances, public cloud services, or other users' data when a local GA Docker reproduction works.
- Require **2× clean, deterministic red runs** with zero flakiness (`raven finding bounty-check` when using RAVEN).
- Save minimal, redacted proof artifacts (exact live request/response transcripts, screenshots, server logs) inside `~/dev/bounties/<repo>/submissions/<YYYYMMDD>/<slug>-proof/`.
- **Engineer-ready fix & regression test:** For source-available targets, write a minimal, idiomatic defensive patch (no unrelated refactors) + a drop-in regression test matching the repo's test style, verify locally that the live repro flips **red → green** and existing package tests stay green, export the clean unified diff (`git diff`), and revert the local working tree. Place this cleanly in the bottom engineering appendix on third-party platforms (or main fix section on GHSA/VDP). Never push or open a public PR with an unpatched fix.
- Drop any candidate that fails to reproduce cleanly end-to-end.

**Done when:** every surviving candidate has 2× verified live **red** runs on the **latest stable full GA release** (still unpatched through newer pre-releases, hotfix branches, and default HEAD) with redacted HTTP/WS/UI transcripts (not unit-test-only on third-party platforms), and (for OSS targets) a locally verified minimal fix diff + regression test.

## Stage 7: Re-examine intentional behavior, VRT sanity & calibrate severity

Take a skeptical second look at each reproduced finding:
- Re-check unit/integration tests and architecture docs for intentional tradeoffs; note any nuance honestly in the report so the triager trusts your judgment.
- **VRT & privilege-boundary sanity:** Match VRT strictly to the actual privilege boundary crossed—never classify a same-principal policy, filter, or cache bypass as **Privilege Escalation** (which requires crossing into another user's or higher role's privileges).
- Score CVSS 3.1/4.0 and platform VRT (`P1`–`P4`) **conservatively** using realistic preconditions and blast radius. Under-claiming slightly and getting upgraded builds **signal**; inflating severity gets reports downgraded or rejected.

**Done when:** every finding has a verified, conservative CVSS/VRT score matching its actual privilege boundary and honest preconditions.

## Stage 8: Audience shape & signal audit (`signal` — Hard Gate 3)

Read [REPORT-FORMAT.md](REPORT-FORMAT.md) and `~/.agents/skills/to-ste/SKILL.md` (`to-ste`, `flavored` mode) before drafting.
- **Select the audience template (Section 1 & 3 of [REPORT-FORMAT.md](REPORT-FORMAT.md)):**
  - *Third-Party Triaged Platforms (`Bugcrowd`, `HackerOne`, `Intigriti`, `Patchstack`, `Wordfence`):* Use **Template 3A** (pentester-first: plain-English Summary -> 3–5 min live HTTP/WS/UI Steps -> Observed vs. Expected Evidence -> Impact -> bottom Engineering Root Cause & Fix appendix).
  - *Direct-to-Maintainer (`GHSA`, `Vendor VDP`):* Use **Template 3B** (concise impact + live GA runtime repro -> `file:line` root cause & Related Code Paths Checked -> verified `fix.patch` + drop-in regression test).
- Review 3–5 recent disclosed advisories or accepted reports for the same program/platform to match expected section order, conciseness, and impact framing.
- Apply **signal** hygiene via `to-ste` (`flavored` mode): crisp active-voice technical English, zero AI filler, zero em-dashes, natural flowing prose in Summary/Steps/Impact (avoid robotic bullet-soup or heavy internal symbol jargon at the top of third-party reports).
- Run a secret/PII leak check over every draft and proof artifact (strip real tokens, cookies, local usernames, internal hostnames, and dangling local paths inside form-paste files).
- Lock honest program disclosures (including required platform AI-assistance checkboxes—never deceptive).

**Done when:** audience template (3A vs. 3B), natural `to-ste` prose rules, honest disclosures, and leak-free evidence rules are locked for every survivor.

## Stage 9: Draft submission package(s)

Produce **one standalone, copy-paste-ready Markdown file per distinct root cause** under `~/dev/bounties/<repo>/submissions/<YYYYMMDD>/<slug>.md` (plus platform form-field paste files in `tmp/` when splitting Summary/Description/PoC/Impact), and a master `INDEX.md` ranking all submissions in the batch by `signal` and expected payout.

Each submission file must follow its matching template (**3A** or **3B**) in [REPORT-FORMAT.md](REPORT-FORMAT.md), with:
- Plain-English platform-matched title, exact Target Location matching the reproduced GA version/asset, CWE, and conservative VRT/CVSS
- Concrete 3–5 minute live reproduction steps runnable against a running GA instance + redacted raw HTTP/WS/UI proof excerpts
- Honest preconditions, concrete impact scoped strictly to what the repro proved, and program-required disclosures
- Verified minimal `fix.patch` diff, `Related Code Paths Checked`, and drop-in regression test (in the bottom engineering appendix for Template 3A; main fix section for Template 3B)

After drafting each submission file and form-paste file, run `python3 ~/.agents/skills/to-ste/scripts/ste-lint.py --mode flavored <file>`. Fix offenders until `em_dash=0` and banned/marketing/passive/contraction/hedge/length counts are `0` (`0.00/100w`), leaving fenced code, diffs, and inline identifiers untouched.

**Done when:** every surviving root cause has a complete, audience-matched, leak-checked, `ste-lint.py`-verified submission file and `INDEX.md` summarizes the full batch.

## Stage 10: Human viability review, pre-submit gate & manual submit (Hard Stop)

Stop here and hand off cleanly. Never submit to any external platform automatically.

Present to the human:
- Ranked batch table (`# | Slug | Target | VRT / CVSS | Est. Value | Live GA Repro | Fix Diff | File`)
- **Mandatory 5-Point Pre-Submit Verification Checklist** (every item must explicitly show `PASS` before clicking Submit):
  1. **Two-Direction Release Gate PASS?** Vulnerable code confirmed AND reproduced on the **latest stable full GA release** (not alpha/beta/rc, not an outdated release — or live-deployed on the program's designated asset) **AND** verified still unpatched across **all newer pre-releases (`alpha`/`beta`/`rc`), `hotfix-*`/`release-*` branches, open PRs, and default HEAD**.
  2. **Target Location matches repro target?** Platform asset/URL/version field matches the exact instance where the PoC ran.
  3. **Live HTTP/WS/UI repro (not unit-test-only)?** Triager can reproduce live in 3–5 minutes against a running app with raw HTTP/WS/UI captures attached.
  4. **VRT matches actual privilege boundary?** Conservative VRT/CVSS matches the real boundary crossed (same-principal policy bypass != Privilege Escalation).
  5. **Passes platform scope cutoff & disclosures?** Clears Patchstack June 1, 2026 non-mVDP rules, Wordfence install tiers, and honest AI-assistance checkbox/disclosure rules.
- **Recommended submission pacing:** Submit only the **top 1–3 strongest, cleanest findings first**, wait for initial triage calibration, and stagger remaining reports.
- Summary of discarded/held candidates and why (proves filtering rigor)
- Expected triager objections or duplicate risks per finding
- Exact submission portal URL and any program rules (AI checkbox, custom headers, SLA expectations) to double-check before clicking Submit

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
Stage 5 (GA & dedupe): <count> unpatched on GA + upstream (<count> held/parked)
Stage 6 (live repro): <count> verified red live on GA (2x clean, <proof_type>)
Stage 7 (calibrated): <severity breakdown; VRT boundary verified>
Stage 8 (signal): leak-checked, audience-matched (3A/3B), to-ste linted (<per100w>)
Stage 9 (drafted): <count> submission files in ~/dev/bounties/<repo>/submissions/<YYYYMMDD>/
Stage 10: 5-point pre-submit checklist PASS — paused for human review & manual submit

Submissions ready:
- <slug> (<VRT / CVSS>, est. <$range>) -> <file path>

Next action:
- Review drafts and submit manually at <portal URL>
```
