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

## 2. Standard Excluded / Low-Signal Vulnerability Classes

Drop candidates in these categories unless the program brief explicitly includes them or they chain into a demonstrable high-impact boundary crossing:

- Volumetric / network-layer DoS, rate-limiting omissions on non-auth endpoints, or missing account lockout.
- Missing security headers (`CSP`, `HSTS`, `X-Frame-Options`, `Referrer-Policy`), cookie flags without exploitability, or clickjacking on non-sensitive pages.
- Self-XSS, tabnabbing, open redirects without token theft/OAuth chain, or CSV formula injection unless explicitly in scope.
- Version/banner disclosure, software-update reminders, missing SPF/DKIM/DMARC, or user enumeration on public registration/login forms unless explicitly rewarded.
- Theoretical scanner warnings, dependency CVEs without demonstrated reachability in the target app, or vulnerabilities requiring physical access / pre-compromised system admin privileges.

## 3. Platform Notes

| Platform | Typical Fit | Key Rules & Quirks |
|---|---|---|
| **Bugcrowd** | Enterprise OSS + SaaS (e.g., Mattermost) | Severity maps to Bugcrowd **VRT** (`P1`–`P4`). Kudos & acceptance rate gate high-paying private invites—protect signal ruthlessly. |
| **HackerOne** | Major OSS & SaaS (e.g., GitLab, Sentry) | **Signal** and **Impact** scores govern private invites. One-root-cause-per-report; check `Known Issues` and `Policy` exclusions carefully. |
| **Intigriti / YesWeHack** | European & OSS infra (e.g., Grafana) | Strict CVSS 3.1/4.0 + impact-driven triage; concise local Docker repros perform best. |
| **Patchstack / Wordfence** | WordPress / PHP ecosystem plugins | Both are **official CNAs** (paid bounty + automatic CVE). Payouts scale strongly with active install count (`>=50k–100k+`) and unauthenticated vs. subscriber/contributor privilege level. |
| **Google VRP / OSS VRP** | Google products & OSS supply chain | Verify current product-bug vs. supply-chain eligibility (`bughunters.google.com`) before auditing; supply-chain / CI compromises require realistic takeover proof. |
| **Vendor VDP (e.g., Rock Talos, GHSA)** | Coordinated disclosure & named CVEs | Usually unpaid; value is coordinated hardening + named CVEs. Always respect vendor patch and grace windows before publishing any advisory. |

## 4. Coordinated CVE Workflow (Non-CNA Vendors)

When a vendor is **not** a CNA and does not publish GitHub Security Advisories:

1. Disclose privately to the vendor first and state clearly that you plan to coordinate a CVE once patched.
2. Reserve a CVE ID privately via **MITRE CNA-LR** (`cve.org` → Report/Request → MITRE CNA-LR: CVE ID Requests) once confirmed; reserved IDs stay private until published.
3. Wait for the vendor's official patch release and any reasonable upgrade grace window.
4. Publish a clean, defensive advisory (root cause, affected/fixed versions, remediation, timeline, researcher credit—no weaponized exploit scripts) and send the public reference URL + vendor fix URL back to MITRE CNA-LR to transition the CVE from `RESERVED` → `PUBLISHED`.
