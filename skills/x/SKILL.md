---
name: x
description: Draft a bookmark-worthy X post, thread, or X Article from the current session's work to build in public. Use when asked to turn session work into an X post, thread, or article.
argument-hint: "[post | thread | article] [optional focus or angle]"
---

# X (Build in Public)

Turn what was just built, debugged, measured, or learned in this session into a ready-to-post X **post**, **thread**, or **X Article** optimized for **bookmarks** ("the hole, not the drill"), verified by `scripts/lint_x.py`. Never auto-post to X.

## 1. Mine session proof & run the OPSEC gate

Pull concrete evidence directly from the current session (and `git diff` / `git log` / test logs in the working repo when relevant):
- **The tension:** what broke, surprised you, or beat expectations.
- **Hard numbers:** exact before/after metrics, latency, pass rates, cost, or sizes observed in this session. Never invent numbers, quotes, or results.
- **The reusable artifact:** one concrete table, checklist, command, config, or decision rule a builder would hate to lose by scrolling past.

**OPSEC gate (hard stop):** Strip employer/client names, private repo names or URLs, local home paths (`/Users/...`), Tailscale/internal IPs, tokens/secrets, and any unreleased or embargoed security findings. If the session is strictly confidential, say what must stay private and propose an abstracted engineering lesson before drafting.

**Done when:** concrete session proof, exact verified numbers, and a clean public-safe scope are established.

## 2. Pick format & load the formula

1. Read `references/FORMULA.md` for hook templates, format sizing, visual/watermark rules, and the pre-post checklist.
2. Read `~/dev/workshop/context/voice.md` if it exists (author voice and X formula source of truth).
3. Choose the format from the user's arguments or the session's material:
   - **`post`** (default for one crisp proof + compact artifact): one `<= 280`-char post (or `--long` 400-900 char post when a mini checklist/table needs space).
   - **`thread`** (3-7 posts, every post `<= 280` chars): step-by-step debugging arc or build walkthrough with at least one save-worthy checklist/table post.
   - **`article`** (800-1,800 words + 3 `<= 280`-char companion teasers): deep benchmark or architecture breakdown. If the topic needs external primary-source citations and local Essai is healthy (`essai health`), offer to route through `/essai --voice x-article`; otherwise draft directly from the session's own primary data.

**Done when:** format and the single bookmark-worthy artifact are locked before writing.

## 3. Draft to the formula

Write in plain Grade 5-7 builder English (keep real technical nouns intact; replace academic nominalizations with everyday 1-2 syllable verbs; natural contractions; parenthetical asides welcome):

- **Reader-first opening 3 lines:** Replace `I` with `you` in the opening beats. Lead with the reader's outcome using one of the 3 hook patterns in `references/FORMULA.md` (challenge a common belief, show a surprising number, or promise a specific result).
- **Package the artifact:** Put the core insight into a reusable format (comparison table, numbered checklist, concrete command/config, or decision rule).
- **Visual beat rhythm:** 1-2 sentence beats separated by blank lines; pair 4-8 word punches next to clear 14-22 word explanations.
- **Clean copy:** Zero emdashes (`—` or prose `--`), zero hashtags, zero emojis, zero cheap bookmark bait (`bookmark this`, `you MUST save`), and zero AI-slop clichés.

**Done when:** a complete draft (plus 3 companion teasers for `article`) is written strictly from verified session facts.

## 4. Lint deterministically & humanize

Run the deterministic linter from this skill's directory against the draft:

```bash
python3 <skill-dir>/scripts/lint_x.py --mode <post|thread|article> [--long] <draft-file>
```

- Fix every `FAIL` (character limits, emdashes, hashtags, emojis, bookmark bait, AI tells, OPSEC leaks, wall-of-text beats) and re-run until exit `0`.
- Resolve `WARN` findings (diary-only `I` opening hook, Grade > 7.8, low `you` address).
- If `~/.agents/skills/humanize/TELLS.md` exists, do one fast pass against its tells so the cadence sounds like a real builder talking to a peer.

**Done when:** `lint_x.py` exits `0` with zero `FAIL`s and the voice reads naturally.

## 5. Deliver ready-to-paste copy & pre-post check

Return:
1. **Final copy** in clean fenced blocks with exact character counts for every `<= 280`-char post, thread beat, or companion teaser.
2. **One visual/media suggestion** (high-contrast comparison card, terminal screenshot, architecture diagram, or short demo clip with a subtle handle/brand watermark when appropriate).
3. **2-question pre-post check:**
   - Why would a stranger save this post?
   - Can a profile visitor tell in 3 seconds why to follow?

Only write the draft to disk (for example `~/dev/workshop/build/content/x/YYYY-MM-DD-<slug>.md`) if the user asks to save it.
