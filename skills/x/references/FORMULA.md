# X Build-in-Public Formula Reference

Core thesis (for accounts under 10K followers): **bookmarks per 100 likes** is the clearest signal of lasting value. Replies create momentary buzz; bookmarks prove a stranger felt loss aversion (*"If I scroll past this table/checklist/command, I might never find it again"*).

Combine **reader outcome first** ("the quarter-inch hole") with **first-hand builder proof second** (*"I just tested this on..."*). Generic advice dies at 800 views; real first-hand numbers earn saves and follows.

## 1. Three 3-second hook patterns (first 3 lines)

Start line 1 about the reader (`you`/`your`), then ground line 2 in your real test/run:

1. **Challenge a common belief (pattern interrupt)**
   - Pattern: `Stop [common habit]. I just tested [thing] on [setup] and [surprising opposite result]. Here's what to check instead:`
   - Example: `Stop picking your local LLM quant by tok/s and perplexity. I just tested a 3-bit quant on my RTX 3090 that ran 1.35x faster and still finished coding tasks 23% slower.`

2. **Show a surprising concrete number (proof-first)**
   - Pattern: `[Concrete stat]. [Second stat]. [Sharp takeaway for your setup]:`
   - Example: `10/12 solved. 1 single RTX 3090. $0 in API calls. Here's the exact 4-slot setup you can copy:`

3. **Offer a clear reader result (direct utility)**
   - Pattern: `If you're [hitting problem], use this [N]-step [table/checklist/setup] to [specific result]:`
   - Example: `If your team is drowning in AI agent PRs, split them into these 2 lanes so bug fixes review in 30 seconds:`

## 2. Four bookmark-worthy formats + Pattern 26 x dot-matrix visuals

Package the session's insight into at least one reusable artifact:

| Format | Best for | Renderer / Tool |
| :--- | :--- | :--- |
| **Comparison scorecard (`16:9`)** | Benchmarks, A/B tradeoffs, before/after configs | `scripts/render_card.py` (`template: "scorecard"`) |
| **Vertical swipe deck (`1080x1920`)** | 4-8 step playbooks, architecture breakdowns | `scripts/render_card.py` (`template: "deck"`) |
| **Step-by-step checklist** | Debugging playbooks, setup sequences, guardrails | Plain numbered list (`1.`..`4.`) inside post/thread |
| **Short concrete clip** | UI wins, terminal workflows, speed demos | `/demo-video` or clean 20s terminal capture |

Visual signature (**Pattern 26 x RAVEN dot-matrix**): `#0B0C0E` structural ground, `#141517` card plane, `#F2F2F0` bright ink, `#70706E` dim, `#FFD60A` electric yellow act accent (<10% of surface, only on the hero dot-matrix number or winning signal), optional `#DC143C` crimson for regressions, dotted rules, dot-strip progress gauges, subtle halftone lattice accent, and clean `@handle` watermark on every card/slide.

Never use cheap bookmark bait (`"100 AI tools you MUST save!"`, `"Bookmark this thread"`). Real utility earns saves.

## 3. Format sizing & winner-extension loop

- **`post` (short):** strictly `<= 280` chars (aim `160-255`). Pair with a 16:9 scorecard PNG.
- **`post --long` / `quote <url>`:** `400-900` chars. Keep the opening hook + key proof cleanly above the `240`-char `"Show more"` fold. Quote-reposting trending launches with your own independent test borrows active distribution without spam.
- **`thread`:** 3-7 posts separated by `---`, every post `<= 280` chars.
- **`deck`:** Short punchy intro post (`<= 280` chars) + 4-8 vertical `1080x1920` carousel slides (`SWIPE ->` footer + `@handle` watermark on every slide).
- **`v2` / self-quote follow-up:** When a post earns strong bookmarks per 100 likes, don't abandon it:
  1. **Self-quote** it days later with fresh follow-up data (e.g., adding the control run or V2 results).
  2. **Ship a V2 full edition** turning a breakout insight into a scorecard, vertical deck, or Essai X Article.
- **`article`:** 800-1,800 words (Grade 5-7, `FK <= 7.8`, `Ease >= 68`, `>= 40%` 1S beats, `P90 <= 60w`, `##` every ~200w, >=1 markdown table/checklist, plus 3 `<= 280`-char companion teasers).

## 4. Profile & conversion hygiene (3-second test)

- Keep a **4-line pinned intro post** + real human photo, refreshed at major milestones: *who you are / what you build / concrete proof / who you want to connect with*.
- Stamp a subtle `@handle` watermark on every standalone card and carousel slide so reshares bring visitors back to your profile.
- Track results in a lightweight ledger (`date`, `url`, `format`, `views`, `likes`, `bookmarks`, `bm_per_100_likes`, `v2_status`) — double down on formats scoring `>= 50` bookmarks per 100 likes.

## 5. 30-second pre-post checklist

1. Does line 1 speak to the reader (`you`/`your`) and line 2 ground it in first-hand proof?
2. Does the hook challenge a belief, show a surprising number, or promise a specific result?
3. Is there a concrete table, checklist, command, or Pattern 26 visual card a stranger would hate to lose?
4. Are all numbers, quotes, and behaviors verified from this session (zero fabrication)?
5. Is every private repo, client name, local path, IP, secret, and embargo stripped?
6. Zero emdashes, zero hashtags, zero emojis, zero cheap bookmark bait, zero AI-slop tells?
7. Why would a stranger save this post, and can they tell in 3 seconds why to follow?
