# Workspace Formats

Templates for **Workspace mode** (validate via `study_state.py lint-workspace .`).

## `MISSION.md`
One mission per workspace; push back on vague goals before writing and revise if goals move.

```markdown
# Mission: {Topic}
## Why
{1-3 sentences on the concrete real-world outcome.}
## Success looks like
- {Specific, observable capability}
## Constraints
- {Time, budget, environment, preferences}
## Out of scope
- {Adjacent topics explicitly excluded}
```

## `RESOURCES.md`
High-trust primary sources only; annotate every link with coverage and lookup scope, log community opt-outs, and prune shallow sources.

```markdown
# {Topic} Resources
## Knowledge
- [Title – Author/Org](https://example.com) — Scope and when to use it.
## Wisdom (Communities)
- [Community Name](https://example.com) — Moderated forum; use for critique and edge cases.
## Gaps
- {Topic areas lacking a verified source}
```

## `GLOSSARY.md`
Promote terms only **after** demonstrated understanding; keep definitions tight using existing glossary terms and list rejected aliases under `_Avoid_`.

```markdown
# {Topic} Glossary
{1-2 sentence scope.}
## Terms
**Canonical Term**:
Concise definition stating what the term is.
_Avoid_: Informal alias, misleading synonym
```

## `learning-records/NNNN-slug.md` & `NOTES.md`
Record **evidence only, never mere coverage** (applied insight, prior knowledge depth, corrected misconception, mission shift). Allocate via `study_state.py new-record --title "..." --body "..." [--supersedes N]`.
- `NOTES.md`: stated pacing/medium/analogy preferences; reread before designing lessons.

## On-Demand HTML (`./lessons/` & `./reference/`)
- `./assets/study.css`: shared Tufte stylesheet linked by every HTML file (extract shared quiz/diagram widgets here).
- `./lessons/NNNN-<dash-case>.html`: one tightly-scoped ZPD skill landing one tangible win; minimal knowledge then tight feedback loop; equal-length multiple-choice options; cite `[S#]` and name one primary source to read/watch; link prerequisites; invite follow-up questions.
- `./reference/<slug>.html`: printable distilled cheat sheet paired with lessons.
