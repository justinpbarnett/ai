---
name: x
description: Draft a bookmark-worthy X post, quote repost, thread, carousel deck, or X Article from the current session's work to build in public. Use when asked to turn session work into an X post, quote, thread, visual deck, V2 follow-up, or article.
argument-hint: "[post | quote <url> | v2 <prev> | thread | deck | article] [optional focus]"
---

# X (Build in Public)

Turn verified session work into ready-to-paste X copy + optional Pattern 26 visual cards, verified by `scripts/lint_x.py`. Never auto-post.

## 1. Gather Proof & Run OPSEC Gate

Mine concrete session tension, exact observed numbers (never invent metrics/quotes), and one reusable takeaway. For `quote <url>`, fetch the source post (`api.fxtwitter.com/<user>/status/<id>`) and add independent first-hand proof without re-summarizing it.

**OPSEC hard stop:** Strip employer/client names, private repos/URLs, local home paths (`/Users/...`), Tailscale/internal IPs, tokens/secrets, and embargoed vulnerabilities.

## 2. Pick Two-Mode Format & Voice

Load workspace `context/voice.md` / `context/taste/*` if present and [`references/FORMULA.md`](references/FORMULA.md):
- **Mode A (`quote` / short `post`, default `<= 280c`, `<= 320c` with `--has-media`):** Off-the-hip builder talk in 1–3 plain sentences. Earned `"I"`/`"my"` and conversational glue are encouraged; zero numbered/bullet checklists, zero colon-openers, zero aphorism closers (`Delete X. Keep Y.`).
- **Mode B (`post --long <= 900c`, `thread` 3–7 × `<= 280c`, `deck`, `article` 800–1,800w):** Casual 3rd–5th grade prose with reader-first opening, parentheses for side thoughts, and at least one concrete table, checklist, command, or visual artifact.
- **Hard hygiene (enforced by `lint_x.py`):** Straight ASCII quotes; zero emdashes (`—`/`--`), hashtags, emojis, cheap bookmark bait, or AI-slop tells.

## 3. Lint, Render Visuals & Deliver

1. Run deterministic lint until exit `0` with zero unresolved `WARN`s:
   ```bash
   python3 <skill-dir>/scripts/lint_x.py --mode <quote|post|thread|article> [--has-media] [--long] <draft-file>
   ```
2. Prefer charts/cards over dense prose: render Pattern 26 dot-matrix PNGs via `scripts/render_card.py <spec.json> --out <path>` and visually inspect every PNG.
3. Check `but`/`therefore` beats and the one-sentence "Send" test (FORMULA sections 3 and 5). Return final copy in fenced blocks with exact character counts, visual asset path, and the 2-question check (*why save?* / *why follow in 3 seconds?*). Only write drafts/ledger entries on request.
