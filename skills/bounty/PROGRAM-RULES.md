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
3. **Never touch live production when local reproduction works.** For open-source software, prove the bug 100% locally in Docker or unit tests. Never send test payloads, oversized DoS bodies, or fuzzing traffic to `*.gitlab.com`, `*.mattermost.com`, or customer instances unless the program explicitly requires live testing on a designated sandbox.
4. **Never submit unverified scanner output or AI-sounding prose.** Programs now actively ban "AI slop" (verbose reports with hallucinated paths, theoretical impacts, or unverified CWE dumps). Every finding must carry exact `file:line` citations on latest upstream HEAD, a clean local reproduction, and concise human engineering prose.
5. **Honor AI disclosure policies verbatim.** If a program bans AI-generated reports or requires checking an AI-assistance box, obey it strictly—never hide or misrepresent tooling when asked.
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
| **Bugcrowd** | Enterprise OSS + SaaS (e.g., Mattermost) | Severity maps to Bugcrowd **VRT** (`P1`–`P4`). Kudos & acceptance rate gate high-paying private invites—protect signal ruthlessly. |
| **HackerOne** | Major OSS & SaaS (e.g., GitLab, Cloudflare, Teleport, Automattic) | **Signal** and **Impact** scores govern private invites. One-root-cause-per-report; check `Known Issues` and `Policy` exclusions carefully. |
| **Intigriti / YesWeHack** | European & OSS infra (e.g., Grafana) | Strict CVSS 3.1/4.0 + impact-driven triage; consistent valid VDP reports unlock private paid VIP tiers (e.g., Grafana VIP). |
| **Patchstack / Wordfence** | WordPress / PHP ecosystem plugins | Both are **official CNAs** (paid bounty + automatic CVE). Payouts scale strongly with active install count (`>=50k–100k+`) and unauthenticated vs. subscriber/contributor privilege level. |
| **Google VRP / OSS VRP** | Google products & OSS supply chain | Verify current product-bug vs. supply-chain eligibility (`bughunters.google.com`) before auditing; supply-chain / CI compromises require realistic takeover proof. |
| **Vendor VDP (e.g., Rock Talos, GHSA)** | Coordinated disclosure & named CVEs | Usually unpaid; value is coordinated hardening + named CVEs. Always respect vendor patch and grace windows before publishing any advisory. |
| **Huntr (Retired OSS Bounties)** | **Do NOT target for OSS code bounties** | Permanently shut down traditional OSS bug bounty payouts on June 30 / July 31, 2026 (pivoted to "Huntr 2.0" gamified AI challenge arena). |

## 5. Coordinated CVE Workflow (Non-CNA Vendors)

When a vendor is **not** a CNA and does not publish GitHub Security Advisories:

1. Disclose privately to the vendor first and state clearly that you plan to coordinate a CVE once patched.
2. Reserve a CVE ID privately via **MITRE CNA-LR** (`cve.org` → Report/Request → MITRE CNA-LR: CVE ID Requests) once confirmed; reserved IDs stay private until published.
3. Wait for the vendor's official patch release and any reasonable upgrade grace window.
4. Publish a clean, defensive advisory (root cause, affected/fixed versions, remediation, timeline, researcher credit—no weaponized exploit scripts) and send the public reference URL + vendor fix URL back to MITRE CNA-LR to transition the CVE from `RESERVED` → `PUBLISHED`.
