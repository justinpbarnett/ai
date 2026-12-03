# Submission Report Format & Signal Reference

Consult in Stage 8 (Platform Shape & Signal Audit) and Stage 9 (Draft Submission Package).

## 1. Signal & Writing Rules

Triagers reject verbose, speculative, AI-sounding reports on sight. Every drafted submission must pass these five checks:

1. **Lead with concrete impact in 2–3 sentences:** State who the attacker is, what boundary they cross, and what unauthorized action or data they gain.
2. **Prove it cleanly:** Provide copy-pasteable local reproduction steps (Docker version/image or exact commit SHA, setup commands, request/test, observed vs. expected result) that a triager can run in under 5 minutes.
3. **Zero AI filler:** Write in crisp, direct technical prose (ASD-STE100 style). Cut marketing adjectives ("critical catastrophic flaw"), throat-clearing, and generic remediation lectures.
4. **One root cause per report:** Split distinct vulnerabilities into separate submission files so each is triaged and rewarded independently. Collapse multiple endpoints sharing one root cause into one stronger report listing every affected path.
5. **Conservative severity & honest caveats:** Score CVSS 3.1/4.0 and VRT honestly—state exact preconditions, required roles, and any mitigating factors upfront. Triagers reward accuracy with higher trust and faster payouts.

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

<2–4 sentences describing the minimal, idiomatic defensive fix (plus a short diff snippet if locally verified green).>

## Disclosures *(include only if required by program policy)*

- Testing performed exclusively in an isolated local environment against synthetic test accounts.
- <Add honest AI-assisted code-review disclosure if requested by the program brief.>
```

## 4. Multi-Submission Batch Index (`INDEX.md`)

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
