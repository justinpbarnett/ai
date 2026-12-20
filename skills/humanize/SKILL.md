---
name: humanize
description: Draft, rewrite, or humanize any outbound message or bylined prose, including Slack messages, DMs, emails, Jira tickets and comments, PR descriptions and comments, essays, posts, newsletters, and announcements.
---

## 1. Clarify with /to-ste

Apply `/to-ste` first. Resolve ambiguity, name the actor, cut hedging, and shorten bloated sentences.
For technical prose, tickets, and PRs, run `ste-lint.py --mode flavored` until it reports zero offenders.
Use `/to-ste` alone for formal specs and ADRs.

## 2. Match the medium and voice

When the user specifies a medium, shape the draft to fit it.

- `slack` (chat and DMs) or `comment` (Jira and PR replies). Lead with the ask or result. Write like a coworker with casual contractions and plain punctuation. Keep to 55 words, 3 sentences, and 2 bullets at most.
- `email`. Use a direct coworker tone. Limit the body to 2 short paragraphs, or 1 with up to 3 bullets. Keep the whole email within 120 words.
- `ticket` (Jira or issue descriptions) or `pr` (PR descriptions). Use concise, active sentences in flavored STE.
- `post`, `essay`, `newsletter`, or `announcement`. Take a clear stance, name real reactions, and vary sentence rhythm sharply. Use "I" when it reflects the author's experience.

Match a voice sample's sentence-length variation, everyday diction, paragraph openings, punctuation habits, tics, and transitions. Otherwise, remove all 29 AI tells in [TELLS.md](TELLS.md).
Keep concrete facts. Use only facts, citations, studies, and names from the source. Drop vague claims the source cannot support.
Audit once more for AI cadence or symmetry and revise those passages directly.

## 3. Gate and deliver

For `slack`, `comment`, `email`, `ticket`, or `pr`, run `outbound-lint --channel <ch> --file <tmp_path>` or pipe the text to `outbound-lint --channel <ch> --stdin`. Fix every offender and rerun until exit 0.
Save copyable prose longer than 3 lines to `<workspace>/tmp/<slug>.md`. Include the channel in the slug when applicable and return a `file://` link.
Print 1-2 line Slack or comment replies inline.
