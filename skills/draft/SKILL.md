---
name: draft
description: Draft or refine any external message, including Jira tickets, summaries and descriptions, Jira or PR comments, emails, Slack messages, DMs and PR descriptions. Use for new copy, rewrites and replies.
---

# Draft

1. Pick the channel. Default to `comment` for short replies and `slack` for chat or DMs. Use `email` for mail, `ticket` for Jira or issue text and `pr` for PR descriptions. A reply on a ticket or PR is a `comment`.
2. Write one pass with `/to-ste` clarity and `/humanize` voice. Sound like a coworker. Lead with the ask or result. Use short active sentences, plain punctuation and casual contractions in chat, comments and mail. Cut corporate fluff and exclamation marks used for cheerleading.
3. Run `outbound-lint --channel <ch> --file <tmp_path>` or pipe the copy to `outbound-lint --channel <ch> --stdin`. Fix every offender and rerun until exit 0.
4. Save copyable drafts longer than 3 lines to `<workspace>/tmp/<slug>.md`. Include the channel in the slug and give a `file://` link. Print 1-2 line Slack or comment replies inline.
5. Keep `/to-ste` for formal specs and ADRs. Use `/humanize` for long-form essays and X posts.
