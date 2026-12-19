---
name: lookdev
description: Iterative oracle-driven look development for Blender bpy 3D models, .gdshader/.tscn shaders, and VFX or video assets. Deconstruct references, synthesize procedural code through Neon and Codex CLI gpt-6.3-astra, run deterministic pre-gates, compare Beauty plus Clay/Silhouette grids, and judge with structured Opus vision (claude -p --model opus).
---

# Lookdev

Keep reference images, videos, and breakdowns under `ref_oracles/` as read-only, unshipped inputs. Put specs, frames, grids, judgments, and handoffs in a separate unshipped `work_dir`. Ship only deterministic procedural `bpy`, `.gdshader`, or `.tscn` code (zero baked reference or GenAI media).

Configure `lookdev.yaml` per the [adapter contract](references/rubrics.md#adapter-contract), then run:

```sh
/Library/Frameworks/Python.framework/Versions/3.13/bin/python3 \
  scripts/lookdev_loop.py --config lookdev.yaml --git-checkpoint
```

## Stage 0. Deconstruct

Run `scripts/deconstruct_oracle.py` with oracle paths, `--asset-type`, and `--out` (`--dry-run` first to inspect reads and digest). For video, `ffmpeg` samples evenly spaced keyframes. Proceed when `spec.json` satisfies [spec.json](references/rubrics.md#specjson).

## Stage 1. Synthesize and pre-gate

Have Neon brief Codex CLI `gpt-6.3-astra` from `spec.json` (and prioritized `top_deltas` on later rounds). Run `build_cmd`, then `gate_cmd`. On failure, send `edit_cmd` a UTF-8 handoff (`<=16 KB`) containing the failing step and stderr tail, skip Opus, and re-run `build_cmd` and `gate_cmd`.

## Stage 2. Compare Beauty plus Clay/Silhouette

Run `capture_cmd` with matched camera angles or timestamps. Run `scripts/compose_grid.py` (`--video-strip` for VFX or video) to produce the `#0B0D10` comparison grid. Verify any `N/A` cells against planned captures.

## Stage 3. Judge and bound the hill-climb

Run `scripts/opus_judge.py` or `scripts/lookdev_loop.py` with the [locked rubrics](references/rubrics.md). Use `--git-checkpoint` so regressions past `rollback_margin` revert automatically. Stop on the first outcome:

* `PASS`: `overall >= target_score` and `min(axes) >= min_axis`.
* `PLATEAU`: two consecutive judged rounds after round 1 with gain `< plateau_delta`.
* `MAX_ITERS`: configured round limit reached.

Otherwise send the highest-priority `top_deltas` (axis, observation, exact fix; `spec`, `grid`, and `judge` paths, no media) to `edit_cmd` and resume Stage 1 (`build_cmd`, then `gate_cmd`). Report outcome, best score, weakest axis, and grid and judgment paths.
