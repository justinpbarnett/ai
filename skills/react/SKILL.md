---
name: react
description: Turn a URL, Signal Radar alert ID, or pasted post/comment/drama into a grounded human reaction draft (quote-repost, short post, 4-5 post thread, or LinkedIn cross-post) gated by workspace Taste, lint_x.py, and OPSEC checks. Use when reacting to a breaking launch, tweet, quote-tweet, comment swell, or alert.
argument-hint: "<url | alert:<id> | pasted text> [--format quote|post|thread|linkedin]"
---

# React (Grounded Reactionmaxxing)

Turn a breaking post, launch, or alert into a ready-to-paste reaction rooted in verified 1st-party facts and the user's real opinion. Never invent opinions or auto-post.

## 1. Ingest & Capture Human Gut Take

1. Pull source context: `python3 <skill-dir>/scripts/react_helper.py context <input> --workspace .` and verify any linked 1st-party repo/paper/release notes.
2. If the user supplied their opinion, confirm their stance in one line. Otherwise ask 3 sharp questions in one turn and wait:
   - What made you stop scrolling (agree, call BS, or deeper twist)?
   - What hands-on blind spot are they missing from your real experience?
   - Who is the audience, and what single concrete receipt or rule should they keep?

## 2. Load Taste & Pick Two-Mode Format

Load workspace Taste dynamically: `python3 <skill-dir>/scripts/react_helper.py taste --workspace . --topic "<keywords>"`.
- **`quote` (Mode A default, `<= 280c` / `<= 320c` with visual):** Off-the-hip 1–3 sentence reaction adding fresh first-hand proof. Earned `"I"`/`"my"` encouraged; zero checklists, colon-openers, quote re-summaries, or aphorism closers.
- **`post` (Mode A, `<= 280c`):** One punchy spoken-prose reaction with a concrete receipt.
- **`thread` (Mode B, 4–5 × `<= 280c`, `---` separated):** Setup, 1st-party reality check, proof, and a save-worthy artifact.
- **`linkedin`:** `<= 210c` opener before `...see more`, zero X handles/numbering, plain closing question.

## 3. Gate & Deliver

Run both deterministic gates on a scratch file until exit `0`:
```bash
python3 <skill-dir>/scripts/react_helper.py gate <draft-file> --workspace . --format <quote|post|thread|linkedin>
python3 <skill-dir>/../x/scripts/lint_x.py --mode <quote|post|thread> [--has-media] <draft-file>
```
Return ready-to-paste fenced copy with exact char counts, optional visual path (`../x/scripts/render_card.py`), and offer to fold final posted edits back into Taste memory.
