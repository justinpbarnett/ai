---
name: bio
description: Use for /bio, readiness, workouts and swaps, macro/sodium targets, meal plans, pantry checks, food/label/plate macros, or logging weight/meals/training.
argument-hint: "[today | swap <reason> | log <metric> <value> [note]]"
---

# Bio

## 1. Sync & Gather Context

```bash
just -f /Users/justin.barnett/dev/workshop/justfile health-intervals-sync --days 3 || true
just -f /Users/justin.barnett/dev/workshop/justfile health-coach --json
hey event week --all --jq '.data[]|{cal:.calendar.name,title,starts_at,ends_at,all_day,location}' || true
```

Use `hey event day YYYY-MM-DD` on Sat (`UTC->ET`). Treat `health-coach` JSON (`phase`, `hr_zones`, `equipment`, `shoulder_guardrails`, `schedule_policy`, `household_pantry`) as hard limits.

## 2. Optimize Prescription

Combine `gate`, `guidance`, `cns_status`, `schedule_policy`, `recent_7d`, HEY events, and DOMS/time:

- **Schedule & NEAT:** Map HEY `515 (Office)` events onto `schedule_policy` (`sleep_lock`, `baar_split_rule`, `heat_bath_policy`, `standard_2_office` vs `three_office_fallback` exact slots/caps); use `desk_treadmill`/`step_telemetry` so low WFH wrist steps never flag sedentary.
- **Coaching Judgment:** Gate High-CNS on `cns_status.high_cns_allowed_today`; exclude `>=4/10` DOMS overlaps for 72h; slot `benchmarks.next_recommended_slot` first when cleared; Acedeck EMOM on crunch; follow `guidance`, `weight_trend`, and `biohack_stack`.
- **Meals, Pantry & Verified Macros:** Build meal plans from `household_pantry` while honoring `dietary_constraints`. Compute every food and daily macro total via `health-food-lookup` / `health-food-calc` (deterministic USDA FDC / Open Food Facts / verified `pantry_items` math only). Save Nutrition Facts label photos with `health-pantry-macros <slug> ... --source label`. For restaurant or unweighed plate photos, estimate portions visually, look up components with `health-food-calc`, and report a `+/-25%` `low`-confidence range.

## 3. Quick-Log & Guardrails

- Quick-log (same justfile): `health-log <m> <v>`, `health-benchmark <mv> <type> <val> [load]`, `health-workout <pat> <ex> <load> <sets> <reps> [--cns HIGH|LOW|RECOVERY]`, `health-lab <m> <v> <unit>`, `health-heat <mod> <min> [C]`, `health-food-lookup`, `health-food-calc <specs...> [--log --date YYYY-MM-DD --meal <name>]`, `health-pantry`, `health-pantry-set`, `health-pantry-macros`, or upsert `apple_health_nutrition`.
- Redact and never print `~/.config/intervals/env` or `~/.config/fdc/env` secrets. Use only ASCII hyphens (`-`, `--`), never Unicode em/en dashes.

## 4. Mobile Replies

Format for narrow mobile screens (~38-42 chars): keep tables/code blocks <=38 chars and <=4 columns, prose short, kcal and macro grams as integers, and one active Target (rest or train) from today's schedule and gate.
Reserve SQL names, row IDs, raw specs, UTC timestamps, DB links, and full inventories for explicit debug requests.

### Nutrition, Meal Plans & Quick-Logs

Lead food logs, meal plans, suggestions, and macro/pantry checks with this Daily Macro Scoreboard:

```text
       Now -> After Target      Left
kcal  1120 -> 1466    2000       534
P      80g -> 153g    142g  11g over
C     110g -> 110g    214g      104g
F      40g ->  46g     64g       18g
```

`Now` = logged totals after edits. Show `Now -> After` for proposals only (`After` = `Now` + named meal); omit `After` on logs/status. `Left` = `Target` minus `After` (else `Now`); show excess as `11g over`.

Confirm logs/edits in plain English (alone for nonfood): meal kcal, `P/C/F`, and stock change (e.g., `Logged lunch: 11.5 oz chicken (346 kcal, 73P/0C/6F). Freezer: 12 bags left.`). Add only requested advice; mention maintenance/protein bands only when relevant (e.g., dinner headroom), and sodium/water only when due (salty meal, heat, sweat, deficit).

### Full Daily Briefing

For bare `/bio`, `/bio today`, readiness, or workout plans, give four tight blocks:

1. **Readiness, CNS & Zones:** Gate, HRV/RHR/Sleep, `cns_status`, `polarized_audit`, `weight_trend`, `7d_nutrition_avg`, `patterns_trained_last_72h`.
2. **Today's Exact Workout:** Window & sleep lock (HEY/`schedule_policy`), warmup, optional benchmark, owned-gear sets, HR/timer target, 1 swap.
3. **Fuel, Hydration & Biohacks:** Active Target (`kcal`, `P/C/F`), `Na`, `water`, fed pre-High carbs, `biohack_stack`.
4. **1-Line Check-In:** Weigh-in nudge if `!checked_in_today`; else ask DOMS or workout/lab/heat log.
