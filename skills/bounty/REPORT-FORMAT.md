# Submission Report Format & Signal Reference

Consult in Stage 8 (Platform Shape & Signal Audit) and Stage 9 (Draft Submission Package).

## 1. Two-Audience Split & Human-Grade Packaging

Different readers triage different channels. Match the structure to the first human who opens the report so it reads like a skilled human pentester or security engineer rather than a static-analysis bot dump:

### Audience A: Third-Party Triaged Platforms (`Bugcrowd`, `HackerOne`, `Intigriti`, `Patchstack`, `Wordfence`)
First-line triagers reproduce bugs **live** in 3–5 minutes using a browser, Burp Suite, or `curl` against a running released app (or provisioned test sandbox). They do **not** clone source repos or compile unit tests.

- **Lead with live behavior, not source code:** Start with a natural, plain-English **Summary** (2–3 sentences, zero internal symbol dumps), followed immediately by **Steps to Reproduce** against a running GA instance, **Observed vs. Expected HTTP/UI Evidence** (raw redacted request/response excerpts + screenshots/video when UI-visible), and concrete **Impact + conservative VRT/CVSS**.
- **Put code analysis at the bottom:** Place `file:line` root cause, **Related Code Paths Checked**, optional verified `fix.patch`, and optional regression tests in a dedicated bottom section (`## Technical Root Cause & Suggested Fix (For Engineering)`). Triagers skip straight to reproducing; vendor engineers appreciate the ready patch after triage hands it over.
- **VRT sanity:** Match VRT strictly to the actual privilege boundary crossed. Never label a same-principal policy/filter bypass as **Privilege Escalation**.
- **Target Location hygiene:** Ensure the platform's Target/Asset field matches the exact GA version or sandbox URL where the reproduction ran.

### Audience B: Direct-to-Maintainer Intake (`GitHub Private Security Advisories / GHSA`, `Vendor VDP`)
Maintainers own the codebase and jump straight from live verification to patching.

- Still require a **live runtime reproduction on the released GA version** whenever a runnable server/image exists.
- Keep the concise impact summary and live reproduction upfront, followed directly by exact `file:line` root cause, **Related Code Paths Checked**, minimal verified `fix.patch`, and drop-in regression test.

### Universal Signal Rules (Both Audiences)
1. **Natural technical English (`to-ste`, `flavored` mode):** Run `to-ste` (`~/.agents/skills/to-ste/SKILL.md`, `flavored` mode) and verify with `python3 ~/.agents/skills/to-ste/scripts/ste-lint.py --mode flavored <file>`. Require `em_dash=0` and zero banned, marketing, passive, contraction, or hedge violations; keep instructions <=20 words and descriptive sentences <=25 words (leaving fenced code, diffs, and identifiers untouched). Use `to-ste` for clarity and brevity—keep **Summary**, **Steps to Reproduce**, and **Impact** in natural, flowing prose rather than robotic bullet-soup, repetitive bold-label lists, or heavy internal symbol jargon (`Class::method()` walls).
2. **One root cause per report:** Split distinct vulnerabilities into separate submission files so each is triaged and rewarded independently. Collapse sibling endpoints sharing one root cause into one stronger report.
3. **Conservative severity & honest caveats:** State exact preconditions, required roles, default-vs-optional config flags, and mitigating factors upfront. Under-claiming slightly and getting upgraded builds maximum trust.
4. **Honest AI disclosure:** Follow the platform's AI-assistance policy and checkboxes verbatim—never hide or misrepresent tooling when asked.
5. **Warm, low-pressure closing:** End with one brief, polite sentence offering to clarify questions or re-test a candidate patch—never ask for a bounty or rush triage.

## 2. Pre-Submission Redaction Checklist

Before finalizing any draft or proof file, verify zero leakage of:
- Real API keys, session cookies, JWTs, OAuth tokens, or webhook secrets (replace with `<REDACTED_TOKEN>`).
- Personal emails, local usernames, home paths (`/Users/...`), private Tailscale/LAN IPs, or unrelated internal hostnames.
- Real user or production data (all proof must come from synthetic test accounts).
- Dangling local proof paths (`<slug>-proof/...`) or wrong-platform jargon inside pasted form-field text.

## 3A. Third-Party Triaged Submission Template (`Bugcrowd / HackerOne / Intigriti / Patchstack / Wordfence`)

Adapt headings to the platform's exact form fields (e.g., Bugcrowd Description/VRT/Target, HackerOne Description/Impact/Weakness, Patchstack/Wordfence plugin slug + tested GA version).

```markdown
# <Plain-English title: [Vulnerability Class] in [Feature/Endpoint] Allows [Attacker Role] to [Concrete Impact]>

- **Program / Platform:** <Program Name> (<Bugcrowd / HackerOne / Intigriti / Patchstack / Wordfence>)
- **Target Location / Version:** `<exact deployed URL, plugin slug, or repo>` (tested on GA release `<vX.Y.Z>`)
- **Vulnerability Class / CWE:** <CWE-XXX — Name>
- **Suggested Severity:** <VRT P1–P4 matching actual privilege boundary> | **CVSS 3.1:** `<score>` (`<vector>`)
- **Preconditions:** <Unauthenticated / Subscriber / Standard User + default vs. opt-in config>

## Summary

<2–3 natural plain-English sentences: who the attacker is, what endpoint or feature misbehaves on the released application, and what unauthorized data or action they gain. Avoid internal function names or file paths here.>

## Preconditions & Test Setup

- Running instance: `<official GA Docker image / WP.org release vX.Y.Z / authorized sandbox URL>`
- Test accounts: `user_a` (<role>), `user_b` (<role>)
- Configuration: `<default settings, or exact admin setting enabled>`

## Steps to Reproduce

1. Sign in as `user_b` and create `<target resource>` (note its ID).
2. Sign in as `user_a` (or send an unauthenticated request) using a browser, Burp Suite, or `curl`.
3. Send the following live request against the running instance:

```http
<Exact minimal raw HTTP/WebSocket request or curl command runnable in 3–5 minutes>
```

4. Observe `<exact unauthorized response or UI behavior>`.

## Observed vs. Expected Result

**Observed:**
```http
<Exact redacted live HTTP/WebSocket response excerpt proving the boundary crossing>
```
*(Attach redacted screenshot or short screen recording when UI-visible.)*

**Expected:**
<Exact expected HTTP status (e.g., `403 Forbidden`) or empty/sanitized response.>

## Impact

<2–4 concrete, plain-English sentences describing the real-world impact proven by the live reproduction—scoped honestly to the verified preconditions and privilege boundary.>

## Technical Root Cause & Suggested Fix (For Engineering)

- **Root cause:** `<path/to/file>:<line>` (`<handler/function>`) — <2–3 concise sentences tracing why the check fails and citing any contrasting path that already enforces the boundary.>
- **Related paths checked:** Also affects `<sibling endpoints>`; confirmed safe on `<safe siblings>`.
- **Suggested fix:** <1–2 sentences describing the minimal patch.>

```diff
<Optional minimal unified git diff — locally verified green on GA release and upstream HEAD>
```

## Disclosures *(include only if required by program policy)*

- All testing ran in an isolated local environment (or designated test sandbox) using synthetic test accounts.
- <Honest AI-assistance disclosure matching the program's required checkbox or wording.>

---
*Thanks for reviewing this report. Happy to answer questions, adjust severity if your internal model scores it differently, or re-test a candidate fix whenever helpful.*
```

## 3B. Direct-to-Maintainer Submission Template (`GHSA / Vendor VDP`)

```markdown
# <Concise, factual title: [Vulnerability Class] in [Component/Endpoint] Allows [Attacker Role] to [Concrete Impact]>

- **Program / Platform:** <GitHub Private Security Advisories (`owner/repo`) / Vendor VDP>
- **Target Asset / Repo:** `<owner/repo>` (verified on GA release `<vX.Y.Z>`, commit `<sha>`, and upstream `<default-branch>` `<sha>`)
- **Vulnerability Class / CWE:** <CWE-XXX — Name>
- **Suggested Severity:** <Low / Medium / High / Critical> | **CVSS 3.1:** `<score>` (`<vector>`)
- **Preconditions:** <Attacker role + default vs. opt-in configuration>

## Summary

<2–3 direct sentences: what fails, what boundary breaks, and what an attacker with the stated preconditions can read, modify, or disrupt.>

## Steps to Reproduce (Isolated Local Environment)

### Environment
- Running GA instance: `<official release/Docker image>` on `127.0.0.1`
- Accounts: `user_a` (<role>), `user_b` (<role>)

### Steps
1. <Exact setup step>
2. <Exact live HTTP/GraphQL/CLI trigger using synthetic credentials>
3. <Exact observation>

### Expected vs. Actual Behavior
- **Expected:** <Invariant that should hold (e.g., `403` / `[]` / `null`).>
- **Actual:** <Exact observed output across two clean runs.>

## Impact

<Concrete security impact scoped strictly to what the reproduction proves.>

## Root Cause & Related Code Paths Checked

- **Entry point:** `<path/to/file>:<line>` (`<handler>`)
- **Missing or bypassed check:** `<path/to/file>:<line>` (`<function>`)
- **Also affected (covered by fix):** `<sibling paths>`
- **Checked & confirmed safe:** `<safe siblings>`

## Recommended Fix

<2–3 sentences describing the minimal, idiomatic defensive fix.>

### Suggested Patch *(Locally Verified on `<vX.Y.Z>` and `git apply --check` on `<default-branch>`)*
```diff
<Minimal unified git diff — zero unrelated formatting or refactor changes>
```

### Suggested Regression Test
```<lang>
<Minimal drop-in test matching repo conventions: fails before patch, passes after>
```

## Disclosures *(include only if required by program policy)*

- All testing ran in an isolated local environment (`127.0.0.1`) using synthetic accounts and content.
- <Honest AI-assistance disclosure if requested.>

---
*Thanks for reviewing this report. Happy to answer questions, adjust severity, or open a PR with the fix and regression test in a temporary private fork.*
```

## 4. Triage Communication Etiquette (Stage 11 Templates)

- **When asked for clarification:** Reply concisely with the exact live HTTP capture, `file:line`, or config flag. Thank the triager for checking.
- **When politely clarifying severity (once only):** *"Thanks for the fast triage! One quick detail that might affect the CVSS `<metric>` rating: `<single concrete fact/proof>`. Totally defer to your team's final call either way."*
- **When closed as Duplicate / Informative / Not Applicable:** Accept gracefully without arguing (*"Understood, thanks for the quick review! Happy to help verify once patched if useful."*) unless there is an indisputable factual mistake on a GA live repro.
- **When a patch ships:** Re-run your live repro against the patched release and leave a 2-line confirmation (*"Verified fixed on `<tag/commit>` — the live request now returns `403`. Thanks for the clean fix!"*).

## 5. Multi-Submission Batch Index (`INDEX.md`)

When a run produces multiple surviving submissions, write `~/dev/bounties/<repo>/submissions/<YYYYMMDD>/INDEX.md`:

```markdown
# Bounty Batch: <owner/repo> (<YYYY-MM-DD>)

- **Program:** <name> (<portal URL>)
- **Released GA Version Verified:** `<vX.Y.Z>` (`<sha>`, `<date>`)
- **Upstream HEAD:** `<sha>` (`<date>`)
- **Scope Verified:** `<YYYY-MM-DD>` (`../../scope.md`)

| # | Slug | Root Cause / Title | VRT / CVSS | Live Repro (2x Red) | Status | Draft |
|---|---|---|---|---:|---|---|
| 1 | `<slug>` | <title> | `P3 / 5.3` | Pass (`<vX.Y.Z>`) | Ready | [`<slug>.md`](<slug>.md) |

## Discarded / Deferred Candidates
- `<candidate>`: dropped/held at Stage <N> (<one-line reason>)

## Expected Triager Notes
- `<slug>`: <honest caveat or framing tip>
```
