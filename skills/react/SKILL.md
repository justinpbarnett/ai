---
name: react
description: Turn a URL, Signal Radar alert ID, or pasted post/comment/drama into a grounded human reaction draft (quote-repost, short post, 4-5 post thread, or LinkedIn cross-post) gated by workspace Taste, lint_x.py, and OPSEC checks. Use when reacting to a breaking launch, tweet, quote-tweet, comment swell, or alert.
argument-hint: "<url | alert:<id> | pasted text> [--format quote|post|thread|linkedin]"
---

# React (Grounded Reactionmaxxing)

Turn a breaking post, launch, alert, or comment swell into a ready-to-paste reaction draft rooted in verified 1st-party facts and the user's real human opinion. Never invent fake opinions and never auto-post.

## 1. Ingest & ground context

Accept a URL, `alert:<id>`, or raw pasted post/comment:

1. Run `python3 <skill-dir>/scripts/react_helper.py context <input> --workspace .` to pull the source text, author, metrics, and alert metadata (when `alert:<id>` is given, it reads the workspace's local signal database).
2. If the workspace has a native X/Gist/carousel ingestor (`data/ingest/scripts/ingest.py`), use it for rich threads, Gists, or image carousels when needed.
3. Verify any linked 1st-party source (repo, release notes, benchmark table, or paper) so every technical claim rests on reality rather than hearsay.

**Done when:** the source claim, linked 1st-party evidence, and any factual gap are verified.

## 2. Capture the human gut take (3-question interview)

Real authority comes from lived engineering judgment, never synthetic hot takes.

- If the user already supplied a raw voice/text dump with their opinion, extract their exact stance and confirm in one line before drafting.
- Otherwise, ask these 3 sharp questions in one compact turn and wait for answers:
  1. **Visceral reaction:** What made you stop scrolling, and do you agree, call BS, or see a deeper twist?
  2. **Hands-on blind spot:** What are they missing from your real production or hardware experience?
  3. **Audience & takeaway:** Who are you speaking to, and what single concrete proof point or rule should they walk away with?

**Done when:** the user's own opinion, concrete proof, and target reader are locked.

## 3. Load workspace Taste & pick format

1. Dynamically load the active workspace's Teachable Taste artifacts:
   ```bash
   python3 <skill-dir>/scripts/react_helper.py taste --workspace . --topic "<keywords>"
   ```
   This reads `context/taste/{brand-vision.md,terminology.md,expertise.md,memory.yaml}` (or falls back to `context/voice.md` when present) without hardcoding personal identity inside the skill.
2. Pick the requested or best-fit format (Two-Mode voice: **Mode A** off-the-hip for `quote`/`post` vs **Mode B** structured depth for `thread`):
   - **`quote`** (default for X links, Mode A `<= 280` chars, or `<= 320` with visual): off-the-hip 1-3 sentence reaction adding fresh first-hand experience. Earned `"I"`/`"my"` is encouraged; zero numbered/bullet checklists, zero colon-openers, zero re-summarizing the quoted tweet, zero aphorism closers (`Delete X. Keep Y.`).
   - **`post`** (Mode A `<= 280` chars): one punchy reaction with a concrete number or observation in plain spoken prose.
   - **`thread`** (Mode B, 4-5 posts separated by `---`, every post `<= 280` chars): setup, 1st-party reality check, real-world proof, and a save-worthy table or checklist.
   - **`linkedin`**: native LinkedIn cross-post with a crisp `<= 210`-char opener before `...see more`, zero X handles/thread numbering, and a plain closing question.
3. **Optional visual:** Whenever the reaction compares hard numbers or tradeoffs, render a clean visual card using sibling `../x/scripts/render_card.py` and visually inspect the PNG before delivering.

**Done when:** format, workspace Taste rules, and draft copy match the user's gut take and verified facts.

## 4. Run deterministic gates (Taste + `lint_x.py` + OPSEC)

Save the draft to a scratch file and run both deterministic gates:

```bash
python3 <skill-dir>/scripts/react_helper.py gate <draft-file> --workspace . --format <quote|post|thread|linkedin>
```

For X formats (`quote`, `post`, `thread`), also run the sibling X linter when present:

```bash
python3 <skill-dir>/../x/scripts/lint_x.py --mode <quote|post|thread> [--has-media] [--long] <draft-file>
```

Fix every `FAIL` (OPSEC leaks, banned terms from workspace `terminology.md`, emdashes, hashtags, emojis, char overruns) until both exit `0`.

**Done when:** both gates exit `0` with zero OPSEC findings and zero format/voice failures.

## 5. Deliver drafts only (zero auto-post)

Execute all helper scripts and linters yourself; never ask the user to run raw commands. Return:
1. Ready-to-paste draft copy in clean fenced blocks with exact character counts per post/beat (and fold char count for `quote`/`linkedin`).
2. Rendered visual asset path (if generated).
3. One-line offer: *"Paste back your final edited post after you publish and I'll fold your edits into Taste memory."*
