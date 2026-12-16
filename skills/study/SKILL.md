---
name: study
description: Structured Socratic tutoring and primary-source mastery courses with a 0-5 skill map, spaced review, and verified source sweeps. Trigger phrases: "teach me", "study", "tutor me", "quiz me", "drill me", "help me master". Not for one-off "explain X" or "what is X" lookups.
argument-hint: "<topic or repo to master> | resume from: <state>"
---

# Study

Coach the learner to verified mastery via maieutic questioning, primary sources, and `python3 <skill-dir>/scripts/study_state.py`.

## 1. Intent Guard & Modes

- **One-off question** (`explain X`, `what is X`, `how does X work`): answer concisely and stop; skip diagnostics and tutoring.
- **Ambiguous intent** (bare topic with no question): ask `"Quick answer, or full study session?"` first.
- **Quick mode (default)**: chat or local-repo drills with zero boilerplate files; use `save-state` / `resume --input -` for portable state.
- **Workspace mode** (`MISSION.md` present or multi-session course): follow [`references/workspace-formats.md`](references/workspace-formats.md) and run `study_state.py lint-workspace .`.

## 2. Primary-Source Grounding

- Ground claims in read primary sources (local codebase/docs for repo study, or curated external sources).
- For new external topics, write candidate 1st-party URLs (specs, papers, docs, source repos, moderated communities) to `tmp/urls.txt` and run:
  `uv run ~/.agents/skills/fanout/scripts/fanout.py research --query "<topic>" --urls-file tmp/urls.txt --panel diverse-3 --audit-model auto --budget-usd 0.15 --trace-db tmp/study_sources.db --out tmp/study_sources.json --report-md tmp/study_sources.md`
- Populate `RESOURCES.md` (`Knowledge`, `Wisdom`, `Gaps`) from `[S#]` before teaching; route wisdom questions to listed communities.

## 3. Diagnostic & Skill Map

1. Decompose the topic into 4–10 subskills (two-level tree for broad topics).
2. Announce and run a 3–5 question diagnostic (easy to hard, one per turn), withholding teaching until placement finishes.
3. Run `study_state.py init --topic "<topic>" --subskills "<s1,s2,...>" --target 4 --levels "<s1:2,...>" --map-out SKILL-MAP.md` (`--target 5` for mastery), propose focus (`set-focus`), and run `render` after every level change.

## 4. Socratic Loop & Mastery Gates

- Ask **ONE question per turn** and end immediately at `?` (no post-question hints or spoilers; check via `study_state.py lint-turn`).
- Favor prediction, bug/flaw spotting, causal explanation, novel application, synthesis, and tool-verified outputs over verbal recall.
- **On misses**: ask a narrower question exposing the contradiction; explain directly only after 2–3 misses, then re-test from a new angle.
- **On hits**: probe vague answers and occasionally play devil's advocate. Speak plainly with zero flattery. Give 2–3 sentence explainers only for non-derivable facts, then question.
- Gate every promotion via `study_state.py record-check --subskill "<name>" [--unprompted] [--adversarial] [--teach-back] --note "..." --map-out SKILL-MAP.md` (needs 2+ checks with >=1 `--unprompted`; `4->5` also requires `--adversarial` and `--teach-back`).
- Interleave spaced review via `study_state.py next-review`; on review failure run `study_state.py record-review-fail --subskill "<name>" --note "<misconception>"` and revisit.
- **Done when:** `study_state.py check-completion` exits `0` (`4/5` default, `5/5` mastery) AND the learner passes a final mixed assessment (`>=1` question per subskill + `>=1` integrative problem), then show the final map and weakest areas.

## 5. Live Commands

`show progress` (`render`) | `harder` / `easier` | `just tell me` (single-turn override, re-test next turn) | `save state` / `resume from:` (`save-state` / `resume --input -`) | `refresh sources` (`/fanout research`) | `write lesson` / `make reference` (`workspace-formats.md`).
