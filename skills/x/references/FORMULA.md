# X Build-in-Public Formula Reference

Core thesis (for accounts under 10K followers): **bookmarks > likes** is the strongest signal of lasting value. Replies create momentary buzz; bookmarks prove a stranger felt loss aversion (*"If I scroll past this table/checklist/command, I might never find it again"*).

Sell the quarter-inch hole (the reader's outcome), never the quarter-inch drill (your diary).

## 1. Three 3-second hook patterns (first 3 lines)

Start by replacing `I` with `you` in the opening 2 beats. Pick one pattern:

1. **Challenge a common belief (pattern interrupt)**
   - Pattern: `Most builders think [common approach] fixes [problem]. Here is why [unexpected approach] actually beats it:`
   - Example: `Most teams upgrade to a pricier model when their coding agent stalls. Swapping your test loop beats a model swap by 16 points:`

2. **Show a surprising concrete number (proof-first)**
   - Pattern: `[Concrete stat]. [Second stat]. [Sharp takeaway that explains why]:`
   - Example: `73.3% on SWE-bench Pro. 1 single RTX 3090. $0 in API calls. Here is the exact 4-slot setup:`

3. **Offer a clear reader result (direct utility)**
   - Pattern: `Stop [wasted effort]. Use this [N]-step [table/checklist/setup] to get [specific result] in [timeframe]:`
   - Example: `Stop letting local LLM batch jobs starve your live traffic. Use this 3-lane admission proxy to hold 0ms p0 wait times:`

## 2. Four bookmark-worthy formats

Package the session's insight into at least one reusable artifact:

| Format | Best for | Build-in-public example |
| :--- | :--- | :--- |
| **Comparison table** | Benchmarks, tradeoffs, before/after configs | Model/harness score + latency + cost matrix |
| **Step-by-step checklist** | Debugging playbooks, setup sequences, guardrails | 5-step checklist to stop agent regressions |
| **High-contrast visual / diagram** | Architecture, flowcharts, before/after state | Clean 3-box request-flow card or halftone cover |
| **Short concrete how-to / clip** | UI wins, terminal workflows, speed demos | 20-second terminal or product demo clip |

Never use cheap bookmark bait (`"100 AI tools you MUST save!"`, `"Bookmark this thread"`). Real utility earns saves; bait gets saved and forgotten.

## 3. Format sizing

- **`post` (short):** 1 standalone post, strictly `<= 280` chars (aim `160-255` chars). Best paired with a crisp table screenshot, terminal snippet, or diagram card.
- **`post --long`:** 400-900 chars (X Premium long post). Opening 2 beats must stand on their own above the `"Show more"` fold (`<= 240` chars before the first blank line), followed by a tight numbered checklist or mini table.
- **`thread`:** 3-7 posts separated by `---`, every post `<= 280` chars:
  - Post 1: Reader-first hook + concrete promise/proof (no `"1/7"` clutter needed; clear standalone value).
  - Posts 2-(N-1): One beat or step per post; at least one post delivers the reusable checklist, table, or exact command.
  - Final post: Crisp takeaway or decision rule (no begging for likes/retweets).
- **`article`:** 800-1,800 words:
  - Headline: 4-11 word declarative or practical How/Why statement (never an academic question).
  - Beat 1 (`<= 20w`) + Beat 2 (`<= 30w`): reader-first hook + tension/stakes.
  - Body: Grade 5-7 readability (`FK <= 7.8`, `Ease >= 68`), 1-2 sentence visual beats (`>= 40%` 1-sentence beats, `P90 <= 60w`), `##` subheadings every ~180-220 words, plus at least one markdown comparison table or numbered checklist.
  - Companion teasers: 3 distinct `<= 280`-char posts (`proof_first`, `pattern_interrupt`, `direct_takeaway`).

## 4. Turning views into followers

Views without attribution leak followers:
- On standalone charts, tables, or diagrams, include a clean, subtle handle/brand watermark so screenshots carry your name when reshared.
- Keep profile photo, banner, bio, pinned post, and recent posts aligned so a stranger knows what you build in 3 seconds.

## 5. 30-second pre-post checklist

1. Are the first 3 lines about the reader (`you`/`your`) instead of me?
2. Does the hook challenge a belief, show a surprising number, or promise a specific result?
3. Is there a concrete table, checklist, command, or visual a stranger would hate to lose?
4. Are all numbers, quotes, and behaviors verified from this session (zero fabrication)?
5. Is every private repo, client name, local path, IP, secret, and embargo stripped?
6. Zero emdashes, zero hashtags, zero emojis, zero cheap bookmark bait, zero AI-slop tells?
7. Why would a stranger save this post, and can they tell in 3 seconds why to follow?
