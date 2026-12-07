# Competition Rubrics & Hard DQ Gates

Pick one domain preset (weights sum to `1.00`) or customize weights before Round 1. Judges score each axis `0.0–10.0` with concrete evidence (`file:line`, measurements, or screenshot observations).

## Calibration Anchor (Zero Grade Inflation)

| Score | Meaning |
| :--- | :--- |
| `9.5–10.0` | Exceptional; production-ready, clean, edge-case hardened, nothing meaningful left to fix |
| `9.0–9.4` | Shippable winner; passes all DQ gates, zero known defects, minor polish optional |
| `7.5–8.9` | Solid working implementation, but concrete defects or missing edge cases remain |
| `5.0–7.4` | Functional core with notable architectural, visual, or reliability gaps |
| `0.0–4.9` | Broken, incomplete, or superficial |
| `0.0 (DQ)` | Failed any hard DQ gate (automatic zero regardless of rubric scores) |

## Universal Hard DQ Gates

Any single failure sets the entry's total score to `0.0` (`dq: true`):

1. Build, compile, typecheck, or linter command exits non-zero.
2. Existing or newly required test suite fails or skips assertions.
3. Leaves `TODO` / `FIXME` / placeholder stubs or reverts unrelated files.
4. Self-reported passing outputs contradict independent re-execution.
5. **(UI / Visual / CAD / Graphic tasks)** Missing real rendered screenshots, or rendered screenshots show raw unrendered markdown/syntax, clipped/overflowing text, broken interactive controls, or overlapping geometry. For static graphics/cards destined for feeds (e.g., X/social), also inspect a **`375px`-wide phone downscale** via `read_file` — penalize/DQ cluttered corner badges, lower-third caption strips, or tiny prose that fails phone legibility.

## Blockers vs. Nits (Anti-Drift Rule)

To prevent moving-goalpost loops across rounds, every judge must separate:
- **`blockers`:** Spec violations, correctness/security bugs, layout breaks, illegible text, or unaddressed prior-round blockers. Any remaining blocker legitimately holds an entry below `9.0`.
- **`nits`:** Optional polish or speculative micro-optimizations (e.g., non-spec edge cases). Log them for the author without withholding `9.0+` or resetting a leader near the bar.

---

## Preset 1: Systems / Backend / Architecture (`systems`)

Default Judge: Code/Systems judge (e.g., Gemini 4 Neon / `pro`).

| Axis | Key | Weight | What Judges Verify |
| :--- | :--- | :---: | :--- |
| Correctness & Edge Cases | `correctness` | `0.35` | Spec fidelity, concurrency/error handling, fail-closed guards, zero regressions |
| Architecture & Modularity | `architecture` | `0.25` | Deep modules, clean boundaries, minimal coupling, idiomatic design |
| Verification & Tests | `verification` | `0.20` | Deterministic tests covering failure modes and bug classes, not just happy paths |
| Performance & Resources | `performance` | `0.10` | Latency, memory/allocation discipline, absence of unnecessary I/O or bloat |
| Maintainability & Clarity | `maintainability` | `0.10` | Minimal diff footprint, readable naming, zero dead code |

## Preset 2: UI / Visual / UX (`ui`)

Default Judge: Visual/UX judge (e.g., Claude Fable / Opus). Requires `read_file` visual inspection of rendered screenshots across desktop (`1440x900`) and mobile/narrow (`390x844`) viewports with messy real-world payloads.

| Axis | Key | Weight | What Judges Verify |
| :--- | :--- | :---: | :--- |
| Visual Craft & Hierarchy | `visual_craft` | `0.30` | Typography, spacing, contrast, focal clarity, zero AI-slop aesthetics |
| Edge-Case & Responsive Rendering | `responsive` | `0.25` | Long text wrapping, tables/code blocks, zero overflow/clipping at all viewports |
| Interaction & Accessibility | `interaction` | `0.20` | Focus states, keyboard navigation, clear affordances, zero layout shift |
| Spec Fidelity | `spec_fidelity` | `0.15` | Every user flow and state (loading, empty, error) handled cleanly |
| Code Cleanliness | `code_cleanliness` | `0.10` | Reusable tokens/styles, zero brittle pixel hacks |

## Preset 3: Hybrid Full-Stack / Product Feature (`hybrid`)

Run **both judges in parallel** on their assigned axes; combine via `score_round.py`:

- **Code/Systems Judge (`0.50` total):**
  - `correctness` (`0.25`)
  - `architecture` (`0.15`)
  - `verification` (`0.10`)
- **UI/Visual/UX Judge (`0.50` total):**
  - `visual_craft` (`0.20`)
  - `responsive` (`0.15`)
  - `interaction` (`0.15`)

## Preset 4: Performance / Optimization / Benchmarking (`perf`)

Default Judge: Code/Systems judge. Requires repeatable A/B measurements against baseline on identical hardware/inputs.

| Axis | Key | Weight | What Judges Verify |
| :--- | :--- | :---: | :--- |
| Measured Improvement | `speedup` | `0.40` | Wall-clock latency, throughput, memory/VRAM, or end-to-end task completion gain |
| Correctness & Parity | `correctness` | `0.30` | Bit-exact or spec-equivalent output, zero accuracy regression |
| Measurement Rigor | `rigor` | `0.15` | Warmup, multiple trials/medians, controlled variables, reproducible command |
| Simplicity & Subtraction | `simplicity` | `0.15` | Clean minimal patch; favors deleting complexity over adding fragile tuning knobs |

## Preset 5: Algorithm / CLI / Tooling (`cli`)

Default Judge: Code/Systems judge.

| Axis | Key | Weight | What Judges Verify |
| :--- | :--- | :---: | :--- |
| Accuracy & Edge Cases | `accuracy` | `0.35` | Handles malformed inputs, empty sets, unicode, large scale cleanly |
| Ergonomics & Output | `ergonomics` | `0.25` | Clear CLI flags, exit codes, actionable error messages, machine-readable output |
| Deterministic Tests | `tests` | `0.25` | Standalone fast unit + integration tests |
| Footprint & Zero Bloat | `footprint` | `0.15` | Minimal dependencies, fast startup, crisp code |
