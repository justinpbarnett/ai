# Submission Report Format & Signal Reference

Consult in Stage 8 (Platform Shape & Signal Audit) and Stage 9 (Draft Submission Package).

## 1. Signal, Tone & Maintainer-First Rules

Triagers reject verbose, speculative, AI-sounding reports on sight—and remember the rare researchers who make an engineer's job effortless. Every drafted submission must pass these seven checks:

1. **Lead with concrete impact in 2–3 sentences:** State who the attacker is, what boundary they cross, and what unauthorized action or data they gain.
2. **Prove it cleanly:** Provide minimal local reproduction steps (Docker image or exact commit SHA, synthetic accounts, observed vs. expected result) that a triager can run in under 5 minutes.
3. **Zero AI filler, `to-ste`-linted technical prose:** Run the `to-ste` skill (`~/.agents/skills/to-ste/SKILL.md`, `flavored` mode) on every drafted report and verify it with `python3 ~/.agents/skills/to-ste/scripts/ste-lint.py`. Require `em_dash=0` and zero banned/marketing/passive/contraction/hedge violations; keep instructions ≤20 words and descriptive sentences ≤25 words while leaving fenced code, diffs, and identifiers untouched. Cut marketing adjectives ("critical catastrophic flaw"), throat-clearing, and condescending remediation lectures. Sound like a helpful peer engineer submitting an internal security ticket.
4. **One root cause per report:** Split distinct vulnerabilities into separate submission files so each is triaged and rewarded independently. Collapse multiple endpoints sharing one root cause into one stronger report listing every affected path.
5. **Conservative severity & honest caveats:** Score CVSS 3.1/4.0 and VRT honestly—state exact preconditions, required roles, default-vs-optional config flags, and mitigating factors upfront. Under-claiming slightly and getting upgraded builds maximum trust.
6. **Make fixing effortless (even when not asked):** For open-source targets, include:
   - **Related Code Paths Checked:** list any affected sibling endpoints collapsed into the report *and* 2–3 confirmed-safe siblings so the engineer doesn't waste time re-auditing them.
   - **Minimal verified patch diff (`git diff`):** idiomatic, tightly scoped to the bug, tested locally against the package's existing test suite (zero drive-by refactors, never pushed publicly).
   - **Drop-in regression test:** a minimal test snippet matching the repo's test framework that fails before the patch and passes after.
7. **Warm, low-pressure closing:** End with a brief, polite offer to help verify a candidate patch or answer follow-up questions—never ask for a bounty or rush triage.

## 2. Pre-Submission Redaction Checklist

Before finalizing any draft or proof file, verify zero leakage of:
- Real API keys, session cookies, JWTs, OAuth tokens, or webhook secrets (replace with `<REDACTED_TOKEN>`).
- Personal emails, local usernames, home paths (`/Users/...`), private Tailscale/LAN IPs, or unrelated internal hostnames.
- Any real user or production data (all proof must come from synthetic local test accounts).

## 3. Standalone Submission Template (`<slug>.md`)

Adapt section headings to the target platform's form fields (e.g., Bugcrowd VRT category, HackerOne Weakness/Asset, Patchstack plugin slug + tested version).

```markdown
# <Concise, factual title: [Vulnerability Class] in [Component/Endpoint] allows [Attacker Role] to [Concrete Impact]>

- **Program / Platform:** <Program Name> (<Bugcrowd / HackerOne / Intigriti / Patchstack / VDP>)
- **Target Asset / Repo:** `<owner/repo>` (verified on commit `<sha>` / version `<vX.Y.Z>`)
- **Vulnerability Class / CWE:** <CWE-XXX — Name>
- **Suggested Severity:** <VRT P1–P4> | **CVSS 3.1:** `<score>` (`<vector>`)
- **Attacker Role / Preconditions:** <Unauthenticated / Guest / Standard User / Delegated Role + exact config preconditions>
- **Estimated Payout / Value:** <Optional internal note for human review — remove before pasting>

## Summary

<2–3 direct sentences: what fails, where in the code, and what an attacker with the stated preconditions can read, modify, or disrupt.>

## Root Cause

- **Entry point:** `<path/to/file>:<line>` (`<handler>`)
- **Missing or bypassed check:** `<path/to/file>:<line>` (`<function>`)
- **Why it fails:** <Concise trace of how input reaches the privileged operation or data leak, citing any contrasting code path where the project already enforces the invariant.>

## Steps to Reproduce (Isolated Local Environment)

### Environment
- Repo / Image: `<repo>@<sha>` or `<docker image/tag>`
- Accounts: `user_a` (<role>), `user_b` (<role>)

### Steps
1. <Exact setup step>
2. <Exact trigger command or request using synthetic/redacted credentials>
3. <Exact observation>

### Expected Behavior
<What authorization or safety invariant should happen (e.g., HTTP 403 / empty result / rejected request).>

### Actual Behavior
<Exact observed response/output proving the boundary crossing.>

## Impact

<Concrete security impact scoped strictly to what the reproduction proves—no speculative chaining unless reproduced.>

## Proof Artifacts

- Redacted request/response or failing test output: `<slug>-proof/<artifact>`

## Recommended Fix

<2–4 sentences describing the minimal, idiomatic defensive fix.>

### Suggested Patch *(Locally Verified Against `<commit>`, Existing Tests Passing)*
```diff
<Minimal unified git diff — zero unrelated formatting or refactor changes>
```

### Suggested Regression Test
```<lang>
<Minimal drop-in unit/integration test matching repo conventions: fails on upstream HEAD, passes with patch>
```

## Related Code Paths Checked *(Optional — Saves Maintainer Audit Time)*

- **Also affected (covered by this report/fix):** `<file:line>` (`<sibling_fn>`)
- **Checked & confirmed safe:** `<file:line>` (`<safe_sibling_fn>` — already enforces `<guard>`)

## Disclosures *(include only if required by program policy)*

- Testing performed exclusively in an isolated local environment against synthetic test accounts.
- <Add honest AI-assisted code-review disclosure if requested by the program brief.>

---
*Thanks for taking a look at this—happy to answer any questions, adjust scope/severity if your internal threat model scores it differently, or re-test a candidate patch whenever convenient.*
```

## 4. Triage Communication Etiquette (Stage 11 Templates)

- **When asked for clarification:** Reply concisely with exact `file:line`, config flag, or redacted request/response. Thank the triager for checking.
- **When politely clarifying severity (once only):** *"Thanks for the fast triage! One quick detail that might affect the CVSS `<metric>` rating: `<single concrete fact/proof>`. Totally defer to your team's final call either way."*
- **When closed as Duplicate / Informative:** *"Understood—thanks for the quick review and glad it's already tracked! Happy to help verify once patched if useful."*
- **When a patch ships:** Re-run your local repro against the patched commit/release and leave a 2-line confirmation (*"Verified fixed on `<commit/tag>`—my local repro now returns `403`. Thanks for the clean fix!"*).

## 5. Multi-Submission Batch Index (`INDEX.md`)

When a run produces multiple surviving submissions, write `~/dev/bounties/<repo>/submissions/<YYYYMMDD>/INDEX.md`:

```markdown
# Bounty Batch — <owner/repo> (<YYYY-MM-DD>)

- **Program:** <name> (<portal URL>)
- **Upstream HEAD:** `<sha>` (<date>)
- **Scope Verified:** `<YYYY-MM-DD>` (`../../scope.md`)

| # | Slug | Root Cause / Title | VRT / CVSS | Repro (2x Red) | Est. Value | Draft |
|---|---|---|---|:---:|---:|---|
| 1 | `<slug>` | <title> | `P3 / 6.5` | Pass | `$300` | [`<slug>.md`](<slug>.md) |

## Discarded / Deferred Candidates
- `<candidate>` — dropped at Stage <N>: <one-line reason>

## Expected Triager Objections & Notes
- `<slug>`: <honest caveat or framing tip>
```
