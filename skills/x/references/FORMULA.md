# X Build-in-Public Formula Reference

Core thesis (for accounts under 10K followers): **bookmarks per 100 likes** is the clearest signal of lasting value. Replies create momentary buzz; bookmarks prove a stranger felt loss aversion (*"If I scroll past this table/checklist/command, I might never find it again"*).

Combine **reader outcome first** ("the quarter-inch hole") with **first-hand builder proof second** (*"I just tested this on..."*). Generic advice dies at 800 views; real first-hand numbers earn saves and follows.

## 0. Voice calibration (casual, direct, 3rd-5th grade)

Write like you're explaining something cool you just ran into to your younger self or a builder friend in a DM (never lecturing from a stage or writing a LinkedIn playbook):

- **3rd-5th grade reading level:** Explain complex technical ideas simply without talking down. Keep real tech nouns (`RTX 3090`, `KV cache`, `Playwright`), and keep the words around them short and everyday.
- **Parentheses for asides:** Drop real reactions, dry humor, and side thoughts in parentheses (like this).
- **Unpolished & direct:** Use natural contractions, plain verbs (`use`, `cut`, `broke`, `tried`), and zero filler or corporate buzzwords. Skip slick X growth-bro templates (`"Stop doing X."`, `"Here's the 4-part system:"`).

Quick calibration:
- *Too polished / stiff:* `Stop picking your local LLM quant by tok/s. Across 12 production evaluations, a 3-bit quant introduced 43% token bloat. Here's the 4-point framework to optimize your stack:`
- *Casual (target):* `Faster tok/s doesn't mean faster coding. I ran a 3-bit quant on my 3090 that was 1.35x faster on paper and still finished tasks 23% slower (it just burned way more tokens getting stuck). Check these 4 numbers before you switch:`

## 1. Three 3-second hook patterns (first 3 lines)

Start about the reader (`you`/`your`) in plain, casual talk, then ground line 2 in what you actually tried:

1. **Flip a common belief (pattern interrupt)**
   - Pattern: `[Plain claim about what the reader assumes]. I just tried [thing] on [setup] and [what actually happened] ([quick aside]).`
   - Example: `Faster tok/s won't always speed up your coding agent. I just ran a 3-bit quant on my 3090 that was 1.35x faster on paper and still finished tasks 23% slower (turns out it burned 43% more tokens getting stuck).`

2. **Show a surprising real number (proof-first)**
   - Pattern: `[Concrete result/numbers]. If you're [doing X], here's the exact setup that actually worked:`
   - Example: `10/12 solved on one RTX 3090 with $0 in API calls. If you're trying to run local coding models at home, here's the exact 4-slot setup I used:`

3. **Solve a real pain point directly (direct utility)**
   - Pattern: `If you're [hitting real annoyance], [simple fix] cuts it down to [concrete result]:`
   - Example: `Once your coding agents start shipping real volume, reviewing all their PRs becomes the real wall. Splitting them into 2 lanes got our bug-fix reviews down to 30 seconds:`

## 2. Four bookmark-worthy formats + visual-first Pattern 26 x ASCII dot system

**Visual-first rule:** Convey as much information as possible as a chart, graph, or high-res ASCII dot image instead of text. Package the session's insight into at least one reusable visual artifact:

| Format | Best for | Renderer / Tool |
| :--- | :--- | :--- |
| **Chart-first graphic (`16:9`)** | A/B deltas, tradeoffs, Pareto frontiers | `scripts/render_card.py` (`template: "charts"` with `delta_chart`, `paired_bars`, or `scatter`) |
| **Comparison scorecard (`16:9`)** | Multi-row benchmarks + high-res subject art | `scripts/render_card.py` (`template: "scorecard"` + `art_map`/`art_subject`) |
| **Vertical data deck (`1080x1920`)** | 3-6 slide visual playbooks (charts > bullets) | `scripts/render_card.py` (`template: "deck"` with `delta_chart`/`paired_bars`/`scatter`/`art_map`) |
| **Short concrete clip** | UI wins, terminal workflows, speed demos | `/demo-video` or clean 20s terminal capture |

Visual signature (**Pattern 26 §4.1 x RAVEN dot-matrix**): `#0B0C0E` structural ground, `#141517` dot-grid plane with subtle abstract topographic dot-contour backdrop, `#F2F2F0` bright ink, `#70706E` dim, `#FFD60A` electric yellow act accent (<10% of surface, only on the 5x7 dot-matrix hero number, gains, or Pareto leader), `#DC143C` crimson for regressions/traps, dotted rules, dot-strip gauges, **high-res ASCII dot-art subjects (`photo_halftone.py` or procedural dot-art — prefer dot-art over raw photoreal renders)**, and clean `@handle` watermark on every card/slide.

**Phone-first simplicity (`375px` rule):** 99% of X readers view horizontal graphics on a phone screen. Strip corner badges/tooltips and lower-third summary text, keep text inside graphics minimal (or zero when surrounding post/article prose explains the visual), and scale any remaining labels up so every element reads cleanly when downscaled to `375px` wide.

Never use cheap bookmark bait (`"100 AI tools you MUST save!"`, `"Bookmark this thread"`). Real utility earns saves.

## 3. Format sizing & winner-extension loop

- **`post` (short):** strictly `<= 280` chars (aim `160-255`). Pair with a 16:9 scorecard PNG.
- **`post --long` / `quote <url>`:** `400-900` chars. Keep the opening hook + key proof cleanly above the `240`-char `"Show more"` fold. Quote-reposting trending launches with your own independent test borrows active distribution without spam.
- **`thread`:** 3-7 posts separated by `---`, every post `<= 280` chars.
- **`deck`:** Short punchy intro post (`<= 280` chars) + 4-8 vertical `1080x1920` carousel slides (`SWIPE ->` footer + `@handle` watermark on every slide).
- **`v2` / self-quote follow-up:** When a post earns strong bookmarks per 100 likes, don't abandon it:
  1. **Self-quote** it days later with fresh follow-up data (e.g., adding the control run or V2 results).
  2. **Ship a V2 full edition** turning a breakout insight into a scorecard, vertical deck, or Essai X Article.
- **`article`:** 800-1,800 words (3rd-5th grade casual prose; `FK <= 6.0` target / `<= 8.0` hard ceiling with tech nouns, `Ease >= 72`, `>= 40%` 1S beats, `P90 <= 60w`, `##` every ~200w, >=1 markdown table/checklist, plus 3 `<= 280`-char companion teasers).

## 4. Profile & conversion hygiene (3-second test)

- Keep a **4-line pinned intro post** + real human photo, refreshed at major milestones: *who you are / what you build / concrete proof / who you want to connect with*.
- Stamp a subtle `@handle` watermark on every standalone card and carousel slide so reshares bring visitors back to your profile.
- Track results in a lightweight ledger (`date`, `url`, `format`, `views`, `likes`, `bookmarks`, `bm_per_100_likes`, `v2_status`), and double down on formats scoring `>= 50` bookmarks per 100 likes.

## 5. 30-second pre-post checklist

1. Does line 1 speak to the reader (`you`/`your`) and line 2 ground it in first-hand proof?
2. Does it sound casual and direct (3rd-5th grade reading level, like explaining it to your younger self or a friend, parentheses for asides) instead of corporate or polished?
3. Does the hook flip a belief, show a surprising number, or solve a real pain point directly?
4. Is there a concrete table, checklist, command, or Pattern 26 visual card a stranger would hate to lose?
5. Are all numbers, quotes, and behaviors verified from this session (zero fabrication)?
6. Is every private repo, client name, local path, IP, secret, and embargo stripped?
7. Zero emdashes, zero hashtags, zero emojis, zero cheap bookmark bait, zero filler phrases or AI-slop tells?
8. Why would a stranger save this post, and can they tell in 3 seconds why to follow?
