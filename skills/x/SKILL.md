---
name: x
description: Draft a bookmark-worthy X post, quote repost, thread, carousel deck, or X Article from the current session's work to build in public. Use when asked to turn session work into an X post, quote, thread, visual deck, V2 follow-up, or article.
argument-hint: "[post | quote <url> | v2 <prev> | thread | deck | article] [optional focus]"
---

# X (Build in Public)

Turn what was just built, debugged, measured, or tested in this session into ready-to-post X copy (plus optional Pattern 26 x dot-matrix visual cards or vertical carousels), optimized for **bookmarks** ("the hole, not the drill") and verified by `scripts/lint_x.py`. Never auto-post to X.

## 1. Mine session proof & run the OPSEC gate

Pull concrete evidence directly from the current session (and `git diff` / `git log` / benchmark outputs in the working repo when relevant):
- **The tension:** what broke, surprised you, or flipped a common assumption.
- **Hard numbers:** exact before/after metrics, latency, pass rates, token counts, cost, or sizes observed in this session. Never invent numbers, quotes, or results.
- **The reusable artifact:** one concrete table, checklist, command, config, or decision rule a builder would hate to lose by scrolling past.
- If `quote <url>` was passed, fetch the quoted post cleanly (e.g., `api.fxtwitter.com/<user>/status/<id>`) so the draft adds fresh independent data without repeating what the quoted post already says.

**OPSEC gate (hard stop):** Strip employer/client names, private repo names or URLs, local home paths (`/Users/...`), Tailscale/internal IPs, tokens/secrets, and any unreleased or embargoed security findings. If the session is confidential, say what must stay private and propose an abstracted engineering lesson before drafting.

**Done when:** verified session proof, exact numbers, and a clean public-safe scope are locked.

## 2. Pick format & load the formula

1. Read `references/FORMULA.md` for hook templates, format sizing, visual card/deck specs, and the pre-post checklist.
2. Read `~/dev/workshop/context/voice.md` if it exists (author voice and X formula source of truth).
3. Choose the format from arguments or the session's material:
   - **`post`** (`<= 280` chars, or `--long <= 900` chars): one crisp insight + compact checklist/table.
   - **`quote <url>`** (default `--long <= 900` chars): independent first-hand test or reality check quoting a trending launch/claim, with the core hook + proof above the 240-char `"Show more"` fold.
   - **`v2 <prev>`**: extend a winning post via a self-quote follow-up with new data or a V2 expanded edition.
   - **`thread`** (3-7 posts, every post `<= 280` chars): step-by-step build or debugging arc with at least one save-worthy checklist/table post.
   - **`deck`**: short intro post + 4-8 vertical `1080x1920` Pattern 26 x dot-matrix carousel slides rendered via `scripts/render_card.py`.
   - **`article`** (800-1,800 words + 3 `<= 280`-char teasers): deep benchmark or architecture breakdown (offer `/essai --voice x-article` when external primary sources are needed and `essai health` is OK).

**Done when:** format and the single bookmark-worthy artifact are locked before writing.

## 3. Draft to the formula

Write in plain Grade 5-7 builder English (keep real technical nouns intact; everyday 1-2 syllable verbs; natural contractions; parenthetical asides welcome):

- **Reader-first line 1 + first-hand proof line 2:** Open with the reader's outcome (`you`/`your`, using one of the 3 hooks in `references/FORMULA.md`), then anchor immediately in authentic first-person builder experience (*"I just tested this on..."*, *"Across N production runs..."*).
- **Package the artifact:** Put the core takeaway into a concrete table, numbered checklist, command/config, or decision rule.
- **Visual beat rhythm:** 1-2 sentence beats separated by blank lines; pair 4-8 word punches next to clear 14-22 word explanations.
- **Clean copy:** Zero emdashes (`—` or prose `--`), zero hashtags, zero emojis, zero cheap bookmark bait (`bookmark this`, `you MUST save`), and zero AI-slop clichés.

**Done when:** a complete draft is written strictly from verified session facts.

## 4. Lint deterministically, render visuals, & humanize

1. Run the deterministic linter from this skill's directory:
   ```bash
   python3 <skill-dir>/scripts/lint_x.py --mode <post|thread|article> [--long] <draft-file>
   ```
   Fix every `FAIL` and resolve `WARN` items until exit `0`. If `~/.agents/skills/humanize/TELLS.md` exists, do one fast voice pass.
2. **Visual-first rule:** Convey as much information as possible as charts, graphs, or images rather than prose. Whenever the session has metrics, deltas, tradeoffs, or steps, render a Pattern 26 x high-res ASCII dot-art PNG via `scripts/render_card.py <spec.json> --out <path>` using `charts` (`delta_chart`, `paired_bars`, or `scatter` Pareto plot), `scorecard`, or vertical `1080x1920` `deck`—combining ambient dot-contour backdrops, 5x7 dot-matrix hero numerals, and either a real high-res dot map (`art_map` via `ascii-art/scripts/photo_halftone.py`) or a built-in 3D shaded dot-art subject (`art_subject`: `torus` or `terrain`). Visually inspect every rendered PNG before delivering.

**Done when:** `lint_x.py` exits `0` with zero `FAIL`s and any rendered PNG is visually verified.

## 5. Deliver ready-to-paste copy & pre-post check

Return:
1. **Final copy** in clean fenced blocks with exact character counts for every `<= 280`-char post/beat/teaser (or `<= 900` long post + fold char count).
2. **Visual asset** (rendered PNG path or concrete visual/watermark suggestion).
3. **2-question pre-post check:**
   - Why would a stranger save this post (`bookmarks per 100 likes`)?
   - Can a profile visitor tell in 3 seconds why to follow?

Only write drafts to disk or append to `~/dev/workshop/build/content/x/ledger.tsv` if the user asks to save/log them.
