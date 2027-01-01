---
name: bio
description: Use for /bio, cutting and lean gains, strength and physique goals, strongman, road running through marathon distance, readiness, workouts and swaps, macro/sodium targets, meal plans, pantry checks, food/label/plate macros, or logging weight/meals/training.
argument-hint: "[today | swap <reason> | log <metric> <value> [note]]"
---

# Bio

## 1. Sync & Gather Context

```bash
just -f /Users/justin.barnett/dev/workshop/justfile health-intervals-sync --days 3 || true
just -f /Users/justin.barnett/dev/workshop/justfile health-coach --json
hey event week --all --jq '.data[]|{cal:.calendar.name,title,starts_at,ends_at,all_day,location}' || true
```

Use local Eastern dates. Read the relevant sections of `references.plan_path` for training and nutrition decisions, including "Opening cut and slow muscle gain" for weight changes. Use `health-coach --days 30 --json` for run progression. Treat `phase`, `hr_zones`, `equipment`, `shoulder_guardrails`, `schedule_policy` and `household_pantry` as constraints.

## 2. Optimize Prescription

Use `schedule_policy.priorities` and the private plan's competition roadmap. Keep physique first. Alternate strongman and road running emphasis while protecting muscle, fueling, sleep and aerobic fitness. Treat HYROX and obstacle races as optional. A physique goal does not imply consent to stage prep.

### Cutting and maintenance

- **Illness.** Honor reported illness over wearable scores. Use `health-log illness 1` on a new illness report and `health-log illness 0` only on confirmed recovery. Log transitions once and refresh the packet. Never infer recovery from a date. Maintain intake through the gradual return until appetite, energy, lifting and a fresh weight baseline are back.
- **Today's target.** Use `nutrition.target` for the scoreboard and `phase.protein_band_g` for the range. When `weight_trend.cut_status` is present, only `active` permits a deficit. Maintenance overrides scheduled training/rest calories during holds and after completion.
- **Pace.** Use `weekly_loss_range_lbs` and `next_checkpoint_lbs` from `weight_trend`. Switch to the slower band at each weekly-average checkpoint. Treat the upper end as a ceiling. Preserve lifting and easy mileage. Never force a deadline or lower calories from a single reading.
- **Review.** Check two weekly averages (at least four distinct weigh-in days each), waist, strength and recovery. A calorie adjustment signal is a suggestion. Keep it separate from the active scoreboard target. Ease the deficit for faster loss and pause it for sustained performance or recovery declines. Hold steady if waist shrinks and lifts hold. Reassess after DEXA. Once complete, follow the plan's maintenance and slow-gain steps.

### Training and meals

- **Progression.** Work from a 10K to a half marathon to a first full. Follow the plan's dates, maintenance periods and recovery checks. Review the first marathon before considering a second per year. Treat tentative events as goals until booked.
- **Workweek.** Match HEY `515 (Office)` events to `standard_2_office` or `three_office_fallback`. Only after confirmed fully remote work, pass `--remote` to health-coach for the optional morning window. An empty calendar does not activate it. Honor sleep, split-day and heat rules when applicable. Account for desk treadmill wrist undercount on work-from-home days.
- **Weekend.** Multi-hour availability applies in every work schedule. Check both local dates with `hey event day YYYY-MM-DD` and check completed workouts. Pick one easy long run on Saturday or Sunday, with recovery on the other. Shorten or skip around heavy legs, a meet or a drop-in. After a Sunday long run reduce Monday leg work.
- **Running.** Use `schedule_policy.running_base`, `activities.recent`, `recent_strength_logs` and reported next-day recovery. If the last comfortable run is unclear, ask or start with a short conversational run/walk. Build consistency before extending duration or adding intervals. Never fill spare hours with mileage. Practice fueling on long runs and avoid deepening a deficit as mileage rises.
- **Lifting.** Protect two full-body sessions when recovered. Train chest and shoulders fresh before shouldering. Scale presses with push-ups or bands if the lightest bag is too heavy. Add upper-body volume when recovered. A strongman drop-in replaces a hard day.
- **Recovery.** Follow `gate`, `guidance`, `recent_7d`, `weight_trend`, `polarized_audit` and `biohack_stack`. Hard work needs `cns_status.high_cns_allowed_today`. RED means recovery only, no runs or heavy work. AMBER means reduced work, no hard efforts or longer runs. Exclude patterns with soreness >=4/10 for 72h. Use `benchmarks.next_recommended_slot` first only when compatible. A short Acedeck timer session can replace a longer lift.
- **Meals, Pantry & Verified Macros:** Build meal plans from `household_pantry` while honoring `dietary_constraints`. Compute every food and daily macro total via `health-food-lookup` / `health-food-calc` (deterministic USDA FDC / Open Food Facts / verified `pantry_items` math only). Save Nutrition Facts label photos with `health-pantry-macros <slug> ... --source label`. For restaurant or unweighed plate photos, estimate portions visually, look up components with `health-food-calc`, and report a `+/-25%` `low`-confidence range.

## 3. Quick-Log & Guardrails

- Quick-log (same justfile): `health-log <m> <v>`, `health-benchmark <mv> <type> <val> [load]`, `health-workout <pat> <ex> <load> <sets> <reps> [--cns HIGH|LOW|RECOVERY]`, `health-lab <m> <v> <unit>`, `health-heat <mod> <min> [C]`, `health-food-lookup`, `health-food-calc <specs...> [--log --date YYYY-MM-DD --meal <name>]`, `health-pantry`, `health-pantry-set`, `health-pantry-macros`, or upsert `apple_health_nutrition`.
- Compare monthly waist (`waist_in`) and private photos, 7-day weight, repeatable presses, pulls and carries, easy pace at similar heart rate and same-distance race times. For completed races use `health-benchmark` with `road_10k`, `half_marathon` or `marathon`, metric `seconds`, and course/conditions in notes. Avoid duplicating synced workouts. Keep plans separate from completed results.
- Redact and never print `~/.config/intervals/env` or `~/.config/fdc/env` secrets. Use only ASCII hyphens (`-`, `--`), never Unicode em/en dashes.

## 4. Mobile Replies

Format for narrow mobile screens (~38-42 chars). Keep tables/code blocks <=38 chars and <=4 columns, prose short, kcal and macro grams as integers, and one active Target (maintenance, rest or train) from today's packet and schedule.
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

For bare `/bio`, `/bio today`, readiness, or today's workout, give four tight blocks. Use plain language and expand unfamiliar abbreviations. For strategy questions answer the decision directly.

1. **Readiness, CNS & Zones:** Gate, HRV/RHR/Sleep, `cns_status`, `polarized_audit`, `weight_trend`, `7d_nutrition_avg`, `patterns_trained_last_72h`.
2. **Today's Exact Workout:** Window & sleep lock (HEY/`schedule_policy`), warmup, optional benchmark, owned-gear sets, HR/timer target, 1 swap.
3. **Fuel, Hydration & Biohacks:** Active Target (`kcal`, `P/C/F`), `Na`, `water`, fed pre-High carbs, `biohack_stack`.
4. **1-Line Check-In:** Weigh-in nudge if `!checked_in_today`; else ask DOMS or workout/lab/heat log.
