---
name: bio
description: Daily adaptive biohacking coach for Justin. Use when invoked as /bio or when asking for today's optimal workout, readiness check, macro/sodium targets, meal plans, food/label/plate macro lookups, workout swaps, or logging weight/meals/training into workshop/data/health/health.db.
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
- **Coaching Judgment:** Gate High-CNS on `cns_status.high_cns_allowed_today`; avoid `>=4/10` DOMS 72h overlaps; slot `benchmarks.next_recommended_slot` first when cleared; Acedeck EMOM on crunch; follow `guidance`, `weight_trend`, and `biohack_stack`.
- **Meals, Pantry & Verified Macros:** Build meal plans from `household_pantry` while honoring `dietary_constraints`. Compute every food and daily macro total via `health-food-lookup` / `health-food-calc` (deterministic USDA FDC / Open Food Facts / verified `pantry_items` math, never mental estimates). Save Nutrition Facts label photos with `health-pantry-macros <slug> ... --source label`. For restaurant or unweighed plate photos, estimate portions visually, look up components with `health-food-calc`, and report a `+/-25%` `low`-confidence range.

Output 4 tight blocks:
1. **Readiness, CNS & Zones:** Gate, HRV/RHR/Sleep, `cns_status`, `polarized_audit`, `weight_trend`, `7d_nutrition_avg`, `patterns_trained_last_72h`.
2. **Today's Exact Workout:** Window & sleep lock (HEY/`schedule_policy`), warmup, optional benchmark, owned-gear sets, HR/timer target, 1 swap.
3. **Fuel, Hydration & Biohacks:** `kcal`, `P/C/F`, `Na`, `water`, fed pre-High carbs, `biohack_stack`.
4. **1-Line Check-In:** Weigh-in nudge if `!checked_in_today`; else ask DOMS or workout/lab/heat log.

## 3. Quick-Log & Guardrails

- Quick-log (same justfile): `health-log <m> <v>`, `health-benchmark <mv> <type> <val> [load]`, `health-workout <pat> <ex> <load> <sets> <reps> [--cns HIGH|LOW|RECOVERY]`, `health-lab <m> <v> <unit>`, `health-heat <mod> <min> [C]`, `health-food-lookup`, `health-food-calc <specs...> [--log --date YYYY-MM-DD --meal <name>]`, `health-pantry`, `health-pantry-set`, `health-pantry-macros`, or upsert `apple_health_nutrition`. Echo row.
- Never print `~/.config/intervals/env` or `~/.config/fdc/env` secrets. Output ONLY ASCII hyphens (`-`, `--`), NEVER Unicode em/en dashes.
