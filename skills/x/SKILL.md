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

1. Read `~/dev/workshop/context/voice.md` if it exists (author voice, tone, and X formula source of truth), plus workspace `context/taste/*` (vision, terminology, stances, living edit memory) when present.
2. Read `references/FORMULA.md` for casual voice calibration, hook patterns, format sizing, visual card/deck specs, and the pre-post checklist.
3. Choose the format (Two-Mode voice: **Mode A** off-the-hip for `quote`/`post` vs **Mode B** structured depth for `--long`/`thread`/`article`):
   - **`quote <url>`** (Mode A default `<= 280` chars, or `<= 320` with `--has-media`): off-the-hip first-hand reaction or concrete pushback. Natural `"I"`/`"my"` is encouraged; zero numbered/bullet checklists, zero colon-openers, zero re-summarizing the quoted tweet.
   - **`post`** (Mode A `<= 280` chars, or `<= 320` with visual): one sharp builder observation or receipt in plain spoken prose (zero checklists or aphorism closers). Use `post --long` (Mode B `<= 900` chars) only when a structured breakdown is genuinely warranted.
   - **`v2 <prev>`**: extend a winning post via a self-quote follow-up with new data or a V2 expanded edition.
   - **`thread`** (Mode B, 3-7 posts, every post `<= 280` chars): step-by-step build or debugging arc with at least one save-worthy checklist/table post.
   - **`deck`**: short intro post + 4-8 vertical `1080x1920` Pattern 26 x dot-matrix carousel slides rendered via `scripts/render_card.py`.
   - **`article`** (Mode B, 800-1,800 words + 3 `<= 280`-char teasers): deep benchmark or architecture breakdown (offer `/essai --voice x-article` when external primary sources are needed and `essai health` is OK).

**Done when:** format and the single bookmark-worthy artifact are locked before writing.

## 3. Draft in a casual voice

Write casual, direct, unpolished copy at a **3rd-5th grade reading level**, like explaining something cool you just learned to your younger self or a builder friend. Keep real technical nouns intact, use everyday words and natural contractions, and explain hard ideas simply without talking down:

- **Two-Mode voice:** For **Mode A** (`quote` / short `post`), sound like you just paused typing to drop a real builder take in 1-3 plain sentences with earned `"I"`/`"my"` and conversational glue (`honestly`, `turns out`, `actually`) — never checklists, colon-openers, or aphorism closers (`Delete X. Keep Y.`). For **Mode B** (`post --long`, `thread`, `article`), lead with reader value (`you`/`your`) and package a concrete table, checklist, command, or rule a stranger would hate to lose.
- **Casual, human tone:** Sound like a real person talking, not a polished copywriter, press release, or LinkedIn playbook. Use parentheses for side thoughts and real commentary (like this).
- **Rhythm:** Short 1-2 sentence beats with blank lines between them; mix quick punches with plain explanations.
- **Clean copy (hard guardrails):** Use straight ASCII quotes. Skip emdashes (`—` or spaced `--`), hashtags, emojis, cheap bookmark bait (`bookmark this`, `you MUST save`), filler phrases, and corporate/AI-slop buzzwords.

**Done when:** a complete draft reads like casual builder talk (never corporate or overly polished) and uses only verified session facts.

## 4. Lint deterministically, render visuals, & humanize

1. Run the deterministic linter from this skill's directory:
   ```bash
   python3 <skill-dir>/scripts/lint_x.py --mode <quote|post|thread|article> [--has-media] [--long] <draft-file>
   ```
   Fix every `FAIL` and resolve `WARN` items until exit `0`. Do one fast read-aloud voice pass (plus `~/.agents/skills/humanize/TELLS.md` if it exists): cut any phrasing that sounds stiff, corporate, or copywriter-slick.
2. **Visual-first rule:** Convey as much information as possible as charts, graphs, or images rather than prose. Whenever the session has metrics, deltas, tradeoffs, or steps, render a Pattern 26 x high-res ASCII dot-art PNG via `scripts/render_card.py <spec.json> --out <path>` using `charts` (`delta_chart`, `paired_bars`, or `scatter` Pareto plot), `scorecard`, or vertical `1080x1920` `deck`, combining ambient dot-contour backdrops, 5x7 dot-matrix hero numerals, and either a real high-res dot map (`art_map` via `ascii-art/scripts/photo_halftone.py`) or a built-in 3D shaded dot-art subject (`art_subject`: `torus` or `terrain`). Visually inspect every rendered PNG before delivering.

**Done when:** `lint_x.py` exits `0` with zero `FAIL`s and zero unresolved voice/style `WARN`s, and any rendered PNG is visually verified.

## 5. Deliver ready-to-paste copy & pre-post check

Return:
1. **Final copy** in clean fenced blocks with exact character counts for every `<= 280`-char post/beat/teaser (or `<= 900` long post + fold char count).
2. **Visual asset** (rendered PNG path or concrete visual/watermark suggestion).
3. **2-question pre-post check:**
   - Why would a stranger save this post (`bookmarks per 100 likes`)?
   - Can a profile visitor tell in 3 seconds why to follow?

Only write drafts to disk or append to `~/dev/workshop/build/content/x/ledger.tsv` if the user asks to save/log them.
