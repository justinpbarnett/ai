# Program Rules & Scope Reference

Consult in Stage 1 (Program & Scope Gate), Stage 3 (Scope Filter), and Stage 11 (Coordinated Disclosure).

## 1. Live Program Verification Checklist

Before auditing or testing, verify all six items directly from the program's current brief, `SECURITY.md`, or platform page:

1. **Active status:** Confirm paid bounties are currently active (not paused, migrated to another platform, or VDP-only).
2. **Exact asset scope:** Match the exact repo, branch/release version, plugin, or domain listed as in-scope. Submodules, archived repos, third-party plugins, and self-hosted forks are out of scope unless explicitly named.
3. **AI & automation policy:** Check whether the program restricts automated scanning, requires disclosing AI assistance, or prohibits AI-generated reports. Record the exact requirement in `scope.md` and honor it strictly.
4. **Safe harbor & live testing boundaries:** Prefer local Docker/unit reproduction over touching live servers. Whenever a program explicitly authorizes live testing:
   - Inject every required custom header or `User-Agent` (e.g., `X-Bug-Bounty`, `X-HackerOne-Research`).
   - Enforce strict per-host RPS and concurrency caps; back off immediately on `429`/`503`/WAF blocks.
   - Restrict IDOR/BOLA/authz testing strictly to your own registered test accounts (`principal_a` ↔ `principal_b`). Never read, modify, or enumerate another user's data.
5. **CVE authority (CNA status):** Check whether the vendor or platform is a CVE Numbering Authority (CNA) on `cve.org/PartnerInformation/ListofPartners` so you know who issues CVE IDs.
6. **Submission channel:** Confirm the exact private intake path (Bugcrowd, HackerOne, Intigriti, YesWeHack, Patchstack, Wordfence, GitHub Private Vulnerability Reporting, or vendor portal such as Rock RMS Talos). Keep all unpatched details strictly off public issues, public forks, PRs, and social media.

## 2. Anti-Ban & Reputation Protection Rules

Platforms (HackerOne, Bugcrowd, Intigriti) permanently ban or shadow-throttle researchers for automated abuse, scope violations, and AI-slop flooding—while inviting top-signal, respectful researchers into high-paying private VIP programs. Follow these non-negotiable guardrails on every engagement:

1. **Never auto-submit.** Every report must be personally verified, read word-for-word, and submitted manually by a human.
2. **Pace submissions (never flood a triage queue).** Even if an audit yields 8–10 distinct findings, submit only the **top 1–3 strongest findings first**, wait for initial triage calibration, and stagger the rest. Flooding a queue risks mass-Informative/Duplicate hits that tank Signal and trigger spam reviews.
3. **Never touch live production when a local GA instance works.** For open-source software, run the official GA release locally in Docker and reproduce end-to-end over live HTTP/WebSocket/UI. Never send test payloads, oversized DoS bodies, or fuzzing traffic to `*.gitlab.com`, `*.mattermost.com`, or customer instances unless the program explicitly designates a sandbox (e.g., `bugcrowd-*.cloud.mattermost.com`).
4. **Deliver live, human-pentester proof — never static-analysis dumps or unit-test-only PoCs.** Programs reject "AI slop" and flag unit-test-only (`go test` / PHPUnit-only) or mocked-API reports as "Not Reproducible / potentially AI-generated". Lead with concrete live HTTP/WS/UI reproduction steps runnable in 3–5 minutes against a running released instance, plus clean engineering details at the bottom.
5. **Honor AI disclosure policies verbatim.** If a program bans AI-generated reports or requires checking an AI-assistance box, obey it strictly—never hide, evade, or misrepresent tooling when asked.
6. **Zero premature or public leaks.** Never open a public GitHub issue, fork, gist, or PR containing an unpatched bug or fix diff, never paste unpatched findings into public pastebins or public channels, and never disclose details before the vendor's coordinated disclosure window closes.
7. **Zero hostility, zero begging, zero status nagging.** Do not ping before the program's published SLA window, do not argue rudely over severity or payout amounts, and never threaten public disclosure. Politely accept valid Duplicate/Informative closures—your long-term Signal score and private program invites are worth far more than any single borderline payout.

## 3. Standard Excluded / Low-Signal Vulnerability Classes

Drop candidates in these categories unless the program brief explicitly includes them or they chain into a demonstrable high-impact boundary crossing:

- Volumetric / network-layer DoS, rate-limiting omissions on non-auth endpoints, or missing account lockout.
- Missing security headers (`CSP`, `HSTS`, `X-Frame-Options`, `Referrer-Policy`), cookie flags without exploitability, or clickjacking on non-sensitive pages.
- Self-XSS, tabnabbing, open redirects without token theft/OAuth chain, or CSV formula injection unless explicitly in scope.
- Version/banner disclosure, software-update reminders, missing SPF/DKIM/DMARC, or user enumeration on public registration/login forms unless explicitly rewarded.
- Theoretical scanner warnings, dependency CVEs without demonstrated reachability in the target app, or vulnerabilities requiring physical access / pre-compromised system admin privileges.

## 4. Platform Notes

| Platform | Typical Fit | Key Rules & Quirks |
|---|---|---|
| **Bugcrowd** | Enterprise OSS + SaaS (e.g., Mattermost) | Severity maps to Bugcrowd **VRT** (`P1`–`P4`). Kudos & acceptance rate gate high-paying private invites—protect signal ruthlessly. **Bugcrowd ASE Gate (Hard Rule):** Triagers (`*_bugcrowd`) reject unit-test-only PoCs (`go test` / PHPUnit-only) and unreleased `master`/RC-only features as "Not Reproducible / potentially AI-generated". Target a released/deployed GA version and prove it end-to-end over live HTTP/WebSocket/UI against a running instance (provisioned cloud sandbox or local Docker running the GA release) with raw captures and screenshots/video. |
| **HackerOne** | Major OSS & SaaS (e.g., GitLab, Cloudflare, Teleport, Automattic) | **Signal** and **Impact** scores govern private invites. One root cause per report; check `Known Issues` and `Policy` exclusions. First-line triagers expect live end-to-end repro on a released/deployed version, not unit-test-only PoCs. |
| **Intigriti / YesWeHack** | European & OSS infra (e.g., Grafana) | Strict CVSS 3.1/4.0 + impact-driven triage; consistent valid VDP reports unlock private paid VIP tiers (e.g., Grafana VIP). Require live end-to-end repro on a released GA version. |
| **Patchstack** | WordPress / PHP ecosystem plugins | Official **CNA**. **STRICT June 1, 2026 non-mVDP scope + automatic 1-week ban** for out-of-scope submissions: outside mVDP, **rejects** sensitive data exposure, information disclosure (`CWE-200`), non-secret Broken Access Control (BAC), PII-only IDOR, and plugins with `< 1,000` active installs (unless CVSS `>= 8.5` and `>= 100` installs). Outside mVDP, **accepts** ONLY: SQLi, RCE, arbitrary file operations, PHP object injection, privilege escalation, XSS, unauthenticated/subscriber shortcode execution, and secret/hash/SQL-backup BAC. Route non-mVDP info-disclosure / non-secret BAC findings to vendor GHSA/VDP or Wordfence instead. |
| **Wordfence** | WordPress / PHP ecosystem plugins | Official **CNA** (paid bounty + CVE). Cash payouts require `>= 50k` active installs for Standard researchers (`>= 10k` Resourceful / `>= 500` 1337 tier); requires live WordPress reproduction on the official released WP.org plugin version + honest AI disclosure. |
| **Google VRP / OSS VRP** | Google products & OSS supply chain | Verify current product-bug vs. supply-chain eligibility (`bughunters.google.com`) before auditing; supply-chain / CI compromises require realistic takeover proof. |
| **Vendor VDP / GHSA** | Coordinated disclosure & named CVEs | Direct-to-maintainer intake (GitHub Private Security Advisories, Rock Talos, vendor security emails). Still subject to the **Two-Direction Release Gate** (must affect the latest stable full GA release AND remain unpatched across all newer pre-releases, hotfix branches, and HEAD) with live runtime repro. Always respect vendor patch and grace windows. |
| **Huntr (Retired OSS Bounties)** | **Do NOT target for OSS code bounties** | Permanently shut down traditional OSS bug bounty payouts on June 30 / July 31, 2026 (pivoted to "Huntr 2.0" gamified AI challenge arena). |

### 4a. Release Containment, Proof & Freshness Gates

Apply these mandatory gates before Stage 3, Stage 5, Stage 6, and Stage 10:

1. **Two-Direction Release Gate (All Open-Source Targets — Hard Rule):** For every open-source target across **all** tracks (`Bugcrowd`, `HackerOne`, `Intigriti`, `Patchstack`, `Wordfence`, `GHSA`, and `Vendor VDP`), a finding becomes a submission candidate **only if BOTH directions pass**:
   - **Direction 1 — Present & Tested on Latest Stable Full GA Release:** Verify the exact **latest stable full GA release** directly from live upstream releases/tags (excluding `-rc`, `-alpha`, `-beta`, `-dev`, `-preview`, `-nightly`, and excluding outdated older releases). The vulnerable code MUST exist in and be tested/reproduced against that latest stable full GA release (or be live-deployed on the program's designated asset).
   - **Direction 2 — Still Unpatched Forward Through HEAD:** The vulnerable code MUST STILL be unpatched across **all newer pre-releases (`alpha`/`beta`/`rc`), `hotfix-*` / `release-*` branches, open PRs, and default branch HEAD (`main`/`master`/`develop`)**.
   - **Action on failure:** Park or disqualify immediately if Direction 1 fails (unreleased `main`/`develop`/pre-release-only code -> hold until GA ships) **or** if Direction 2 fails (already patched in a newer pre-release, `hotfix-*` branch, open PR, or default HEAD -> drop as already fixed).
2. **Live End-to-End Proof Gate (`live_http` / `live_ws` / `live_e2e`):** On third-party triaged platforms, primary proof MUST exercise a running application over HTTP, WebSocket, or browser UI with raw redacted request/response transcripts (and screenshots/short recording when UI-visible). Never submit `unit_test_only` (`go test`, PHPUnit-only) or mocked-API `code_oracle` PoCs as primary proof—keep unit tests and `fix.patch` in the bottom engineering appendix only.
3. **VRT & Privilege Boundary Sanity:** Match VRT strictly to the actual privilege boundary crossed. A same-principal policy, filter, or cache bypass is **Broken Access Control / Insufficient Policy Enforcement**—never claim **Privilege Escalation** unless the attacker genuinely obtains another user's or higher role's privileges.
4. **Empirical Freshness & Shallow-Clone Gate:** Always verify the **true introducing commit** of the vulnerable logic against **full upstream commit history** (never rely on `git clone --depth 1` or other shallow clones, which clamp older commits onto the shallow boundary commit and create a false fresh age, and never confuse an unrelated recent file touch or triggering PR with newly introduced code). On mature competitive cash platforms (`Bugcrowd`, `HackerOne`, `Intigriti`, `Patchstack`, `Wordfence`):
   - **`0–14d` (`green`):** First-mover lane (`low` duplicate risk) — primary hunting focus.
   - **`15–30d` (`yellow`):** Contested window — rival sweeps start around `18–30d`; verify carefully before investing Stage 6 effort.
   - **`> 30d` (`red`):** High duplicate risk / empirically saturated (`18–46d` first-finder window on top-tier cash programs) — skip/park (`likely_duplicate_old_code`) unless strong fresh-bypass evidence exists (e.g., an incomplete fix of a recent security patch) or explicit human override.
   - **`unknown_shallow`:** Shallow-clamped or unverified blame age — never treat as `green` until verified against full upstream history.
   - **Low-competition VDP & direct-to-maintainer GHSA tracks:** Unaffected (older code remains viable where third-party cash-bounty scanner saturation is low).

## 5. Coordinated CVE Workflow (Non-CNA Vendors)

When a vendor is **not** a CNA and does not publish GitHub Security Advisories:

1. Disclose privately to the vendor first and state clearly that you plan to coordinate a CVE once patched.
2. Reserve a CVE ID privately via **MITRE CNA-LR** (`cve.org` → Report/Request → MITRE CNA-LR: CVE ID Requests) once confirmed; reserved IDs stay private until published.
3. Wait for the vendor's official patch release and any reasonable upgrade grace window.
4. Publish a clean, defensive advisory (root cause, affected/fixed versions, remediation, timeline, researcher credit—no weaponized exploit scripts) and send the public reference URL + vendor fix URL back to MITRE CNA-LR to transition the CVE from `RESERVED` → `PUBLISHED`.
