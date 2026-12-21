---
name: lookdev
description: Oracle-driven look development for Blender bpy 3D models, modular GLBs, .gdshader/.tscn shaders, and VFX or video assets. Acquire locked references, synthesize hero 3D models directly in single-context gpt-6.3-astra (persistent for hero ships/stations, high for props) with assembly geometry auditing and parametric LODs, or run automated lookdev_loop.py for shaders/VFX/batches, and close with blind Opus vision judging (claude -p --model opus).
---

# Lookdev

Keep reference images, videos, and breakdowns under `ref_oracles/` as read-only, unshipped inputs. Put specs, frames, grids, judgments, and handoffs in a separate unshipped `work_dir`. Ship only deterministic procedural `bpy`, GPU VFX baker (`taichi` CUDA), `.gdshader`, or `.tscn` code (zero baked reference or GenAI media).

Pick the execution path by asset class:

- **3D models & modular GLBs (`model`, `modular_component`)**: Run the **Single-Context Direct Synthesis** workflow (Stages -1 -> 1 -> 2 -> 3 below). Give one continuous `gpt-6.3-astra` thread direct vision over the locked oracle and its own renders (`reasoningEffort: "persistent"` for hero ships/stations/architecture; `"high"` for smaller props/modules), audit geometry with `inspect_assembly.py` + `check_modular_asset.py`, then close with **one blind external `opus_judge.py --locked-renderer` audit** and a targeted 1-turn polish pass on the same Astra thread.
- **Shaders, VFX, video, or unattended batches (`shader`, `vfx`, `hard_vacuum_vfx`)**: Configure `lookdev.yaml` per the [adapter contract](references/rubrics.md#adapter-contract) and run the automated loop:

```sh
/Library/Frameworks/Python.framework/Versions/3.13/bin/python3 \
  scripts/lookdev_loop.py --config lookdev.yaml --git-checkpoint
```

## Optional Stage -1. Acquire

When a new reference is needed, preview `scripts/acquire_oracle.py --target NAME --kind image --prompt TEXT --regime earth --budget-usd 0.04 --out-dir ref_oracles/NAME --dry-run`. Choose `--kind image|video|4view|macro` and `--regime earth|hard-vacuum|stylized` (default `earth`). Check provider, prompt, reference hashes, and estimated cost before removing `--dry-run`. Only this stage writes media and `oracle_provenance.json` inside `ref_oracles/`. Use a fresh directory per acquisition.

Video audio defaults off (`--audio` doubles cost). Check provider durations before submitting, especially Veo Fast (`--duration-s 4`, `6` or `8`).

## Stage 0. Deconstruct (Required for `lookdev_loop.py` & Opus Judge)

Run `scripts/deconstruct_oracle.py` with oracle paths, `--asset-type`, and `--out` (`--dry-run` first to inspect reads and digest). Reconcile split planes, slots, and aft enclosures across views in `cross_view_topology`. Set `oracle_scope` to `full_match` (default) or `physics_and_palette_only` when the effect should have a different layout. Pass repeated `--ignore-oracle-aspect` flags for known 2D turnaround artifacts.

Video sampling defaults to `event-log` for `vfx` and `hard_vacuum_vfx`, and `uniform` otherwise (`--video-sampling` overrides; `--strip-out strip.png` exports a labeled strip). With `--no-opus`, inspect keyframes and `telemetry.json` before generating [spec.json](references/rubrics.md#specjson).

## Stage 1. Synthesize & Geometry Gate

Route headless Blender `bpy` builds and renders to `omarchy`, and route `vfx`, `hard_vacuum_vfx`, and fluids/plumes/volumetrics to headless GPU `FLIP` (`taichi` CUDA) on `omarchy` per [the GPU VFX pipeline](references/gpu-vfx-pipeline.md). Serialize `omarchy` GPU access via `flock` on `omarchy` (check `nvidia-smi` free VRAM first) so macOS never launches Blender or Godot directly.

### 3D Models: Single-Context Direct Synthesis (Default)

Dispatch one continuous `codex` / `gpt-6.3-astra` worker (`reasoningEffort: "persistent"` for hero ships/stations, `"high"` for minor props/modules) with:

1. Direct paths to the locked 4-view + macro oracle images and a read-only shared Cycles renderer on `omarchy`.
2. **Parametric station-table LODs**: Generate `LOD0`, `LOD1` (20-30% tris), and `LOD2` (4-10% tris) directly from shared station tables with hard `32 deg` split/weighted normals instead of destructive `DECIMATE`, verifying identical bounds and byte-identical deterministic rebuilds.
3. **Self-directed visual & geometry tight loop**: Build, inspect standardized Beauty + Clay renders alongside supplemental close-up/axial/LOD inspection angles, and pass both offline gates before declaring done:
   - `scripts/inspect_assembly.py --glb LOD0.glb --lod1 LOD1.glb --lod2 LOD2.glb --out assembly.json` (0 coplanar Z-fighting overlaps, 0 inverted closed shells, unified contact graph, tight LOD bounds parity).
   - `scripts/check_modular_asset.py --mode chassis|module --glb LOD0.glb --lod1 LOD1.glb --lod2 LOD2.glb` (plus `--sockets-spec sockets.json`, `--envelope WxHxD`, `--check-symmetry x|z`, and `--fps-target 120 --metrics-json metrics.json` when applicable).

### Automated Loop Path (`lookdev_loop.py`)

For shaders, VFX, video, or unattended batches, run `build_cmd`, `gate_cmd`, and optional `smoke_cmd`. On failure, skip capture and judging, send `edit_cmd` a UTF-8 handoff (`<=16 KB`) with the failing step and stderr tail, and retry from build.

## Stage 2. Compare Beauty plus Clay/Silhouette

Capture matched camera angles or timestamps with the locked renderer, then run `scripts/compose_grid.py` (`--video-strip` for VFX/video, `--silhouette-diff` for contours/IoU) to produce the `#0B0D10` comparison grid. Append installed views with `--mounted-image`, context swatches with `--context-panel LABEL=PATH`, and custom headers with `--labels`.

Telemetry pre-gates (`--border-alpha-max 0`, `--image-mirror-check lr --max-mirror-diff 0.03`, or `--telemetry-gate` for `hard_vacuum_vfx`) fail fast straight to handoff without calling the judge.

## Stage 3. Blind External Opus Audit & Bounded Polish

Run `scripts/opus_judge.py` with the [locked rubrics](references/rubrics.md). Pass `--locked-renderer` whenever the evaluation renderer, backdrop, or cameras are read-only so Opus scores strictly on editable asset geometry, proportions, materials, UVs, and stencils. Restrict suggested fixes with `--editable-file` / `--editable-files`, and include full-resolution Beauty/Clay views via `--extra-image`.

- **3D model direct-synthesis completion**: Run **one** blind `opus_judge.py --locked-renderer` audit on the finished GLB renders to catch blind spots (mirrored stencils, truss/bay counts, albedo/gap drift). If any concrete asset catches remain, send those exact items back to the **same** Astra thread (`t3_thread_send`) for **one** targeted polish turn, then re-verify `inspect_assembly.py` + `check_modular_asset.py` + final renders.
- **`lookdev_loop.py` stopping rules**: Use `--git-checkpoint` for automatic rollback past `rollback_margin`. Stop on first trigger: `PASS` (`overall >= target_score` and `min(axes) >= min_axis`), `PLATEAU` (two consecutive judged rounds after round 1 with gain `< plateau_delta`), or `MAX_ITERS`. Report outcome, best score, weakest axis, and grid/judgment paths.

## Batch runs

Use `--batch-config lookdev.yaml --max-parallel N` or `--config` with an `assets` list. Each asset gets a distinct `work_dir` (default `.lookdev/<asset_id>`). Saved `PASS` reports skip by default (`--no-skip-passed` forces re-run); results aggregate into `batch_report.json`.
