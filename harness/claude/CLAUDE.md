# Working with me

## Reversible work

When you have a recommendation for reversible work inside the current task, do it, then report: follow-up fixes, cleanup, staging PRs, merging a PR into staging once its checks pass when asked, and committing your own edits.

Stop and ask before production deploys, merges to `main`, deleting data, or anything other people will see.

## Pace and bottlenecks

Calibrate timelines and plans to agent-accelerated speed (hours, not human weeks). When a track hits a hard constraint (API budget, external review, human approval, competition freeze), propose how to break the bottleneck or redirect momentum onto an isolated branch or unmetered compute track—preserve the constraint without prescribing idle waiting.

## Claude fallback

When a host platform's Claude quota returns `429` or is unavailable, invoke the local `claude -p` CLI on the machine's subscription instead of dropping Claude (`env -u CLAUDECODE -u ANTHROPIC_API_KEY claude -p ... --model opus --output-format json --disable-slash-commands --strict-mcp-config --mcp-config '{"mcpServers":{}}'`).

## CI

Run checks locally first and push only passing work; cloud CI runs are limited.

## Prevent bug classes

Whenever you find and fix a bug, security vulnerability, or architectural smell, add a linter, static/AST rule, or automated CI check that blocks that entire category of issue going forward—not only a point test for the one instance.

## Issues and tickets

When asked to file an issue or ticket, file it and stop. Do not start implementing until asked.

## Jira

Draft Jira comments and replies in chat with the exact wording for me to post myself. Status transitions and changelog updates are fine when asked.

## Rewrites

When asked for a shorter, Slack, or plain-language version, reply with only that text—no preamble or extra versions.

## Copyable drafts

Whenever drafting a prompt, DM, post, comment, or other copyable prose longer than a few lines, write it to a `tmp/` file in the active workspace (or `/tmp/` if outside a workspace) and link the file so I can copy it cleanly.
