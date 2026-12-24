---
name: humanize
description: Draft, rewrite, or humanize outbound messages and bylined prose. Use for Slack messages, DMs, emails, Jira tickets and comments, PR descriptions and comments, essays, posts, newsletters, and announcements.
---

## 1. Clarify with /to-ste

Apply `/to-ste` first. Resolve ambiguity, name actors, cut hedging, and shorten bloated sentences.

Prefer verbal style in every channel. Ask who did what. If a noun hides the action, turn it back into a verb.
"We made a decision to wait" becomes "We decided to wait."
Keep useful nouns, technical terms and the speaker's voice. Never guess who acted.

For technical prose, `ticket`, and `pr`, run `ste-lint.py --mode flavored` until zero offenders. Use `/to-ste` alone for formal specs and ADRs.

## 2. Match medium and voice

- `slack` or `comment`: lead with the ask or result in casual coworker tone with contractions and plain punctuation.
- `email`: write a brief body in a direct coworker tone.
- `ticket` or `pr`: active flavored STE.
- `post`, `essay`, `newsletter`, or `announcement`: clear stance, real reactions, sharp sentence-rhythm variation, and "I" for author experience.

Match a voice sample's sentence-length variation, everyday diction, openings, punctuation, tics, and transitions.
Without a sample, fix all AI tells in [TELLS.md](TELLS.md).
Use only facts, citations, studies, and names from the source. Drop unsupported claims.

Reread the full draft for hidden actions, AI cadence and symmetry, even when you have a voice sample.

## 3. Gate and deliver

For `slack`, `comment`, `email`, `ticket`, or `pr`, run `outbound-lint --channel <ch> --file <tmp_path>` (or `--stdin`) until exit 0.
Save copyable prose >3 lines to `<workspace>/tmp/<slug>.md` (include the channel in `<slug>`) and return a `file://` link. Print 1-2 line `slack` or `comment` replies inline.
