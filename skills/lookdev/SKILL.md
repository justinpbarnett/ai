---
name: lookdev
description: Iterative oracle-driven look development for Blender bpy models, modular GLBs, .gdshader/.tscn shaders, and VFX or video assets. Acquire and deconstruct references, synthesize procedural code through Neon and Codex CLI gpt-6.3-astra, check geometry and performance, compare standalone and mounted views, and judge with structured Opus vision (claude -p --model opus).
---

# Lookdev

Keep reference images, videos, and breakdowns under `ref_oracles/` as read-only, unshipped inputs. Put specs, frames, grids, judgments, and handoffs in a separate unshipped `work_dir`. Ship only deterministic procedural `bpy`, GPU VFX baker (`taichi` CUDA), `.gdshader`, or `.tscn` code (zero baked reference or GenAI media).

Configure `lookdev.yaml` per the [adapter contract](references/rubrics.md#adapter-contract) and start the loop with

```sh
/Library/Frameworks/Python.framework/Versions/3.13/bin/python3 \
  scripts/lookdev_loop.py --config lookdev.yaml --git-checkpoint
```

## Optional Stage -1. Acquire

When a new reference is needed, preview `scripts/acquire_oracle.py --target NAME --kind image --prompt TEXT --regime earth --budget-usd 0.04 --out-dir ref_oracles/NAME --dry-run`. Choose `--kind image|video|4view|macro` and `--regime earth|hard-vacuum|stylized` (default `earth`). Check the provider, prompt, reference hashes and estimated cost before removing `--dry-run`. Only this stage writes media and `oracle_provenance.json` inside `ref_oracles/`. Use a fresh directory per acquisition.

Video audio defaults off. Use `--audio` to enable it at twice the estimated cost. Check provider durations before submitting, especially Veo Fast (`--duration-s 4`, `6` or `8`).

## Stage 0. Deconstruct

Run `scripts/deconstruct_oracle.py` with oracle paths, `--asset-type`, and `--out` (`--dry-run` first to inspect reads and digest). Video sampling defaults to uniform. Use `--sampling event-log` for short flashes and their decay. Add `--strip-out strip.png` for a labeled strip. With `--no-opus`, inspect keyframes and `telemetry.json` beside the requested spec before running again without that flag to generate [spec.json](references/rubrics.md#specjson).

## Stage 1. Synthesize and pre-gate

Have Neon brief Codex CLI `gpt-6.3-astra` from `spec.json` (and prioritized `top_deltas` on later rounds). Run `build_cmd`, then `gate_cmd`. On failure, send `edit_cmd` a UTF-8 handoff (`<=16 KB`) containing the failing step and stderr tail, skip Opus, and re-run `build_cmd` and `gate_cmd`.

Route hard-surface `model` and `modular_component` builds to headless Blender `bpy` on `omarchy`, and route `vfx`, `hard_vacuum_vfx`, and fluids/plumes/volumetrics to headless GPU `FLIP` (`taichi` CUDA) on `omarchy` per [the GPU VFX pipeline](references/gpu-vfx-pipeline.md). Coordinate `omarchy` GPU access via `rex-bus claim omarchy-gpu` and do not launch Blender or Godot directly on macOS.

For modular GLBs, run `scripts/check_modular_asset.py --mode chassis|module --glb LOD0.glb`. Check chassis mounts with `--sockets-spec sockets.json` or module fit with `--envelope WxHxD` in meters. Supply `--lod1` and `--lod2` for triangle reduction, bounds and material checks across the LOD chain. Use `--fps-target 120 --metrics-json metrics.json` to gate measured `gpu_avg_ms` or `fps_avg`.

World bounds use the eight corners of each local bounding box. Allow for conservative extents when checking rotated, rounded parts.

## Stage 2. Compare Beauty plus Clay/Silhouette

Run `capture_cmd` with matched camera angles or timestamps. Run `scripts/compose_grid.py` (`--video-strip` for VFX or video) to produce the `#0B0D10` comparison grid. Verify any `N/A` cells against planned captures.

Append aligned installed views with `--mounted-image`. Repeat `--context-panel LABEL=PATH` for swatches or LOD views. Use `--labels` to override column headers.

## Stage 3. Judge and bound the hill-climb

Run `scripts/opus_judge.py` or `scripts/lookdev_loop.py` with the [locked rubrics](references/rubrics.md). Choose `hard_vacuum_vfx` to penalize atmospheric or buoyant motion and `modular_component` to score standalone and mounted views together. Use `--git-checkpoint` so regressions past `rollback_margin` revert automatically. Stop on the first outcome below.

* `PASS`: `overall >= target_score` and `min(axes) >= min_axis`.
* `PLATEAU`: two consecutive judged rounds after round 1 with gain `< plateau_delta`.
* `MAX_ITERS`: configured round limit reached.

Otherwise send the highest-priority `top_deltas` (axis, observation, exact fix) and `spec`, `grid`, and `judge` paths without media to `edit_cmd` and resume Stage 1 (`build_cmd`, then `gate_cmd`). Report outcome, best score, weakest axis, and grid and judgment paths.
