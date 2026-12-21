---
name: lookdev
description: Oracle-driven look development for Blender bpy 3D models, modular GLBs, .gdshader/.tscn shaders, and VFX/video assets using single-context Astra synthesis or lookdev_loop.py plus blind Opus vision judging.
---

# Lookdev

Keep reference media in read-only unshipped `ref_oracles/`. Put specs, frames, grids, judgments, and handoffs in a separate unshipped `work_dir`. Ship only deterministic procedural `bpy`, GPU VFX (`taichi` CUDA), `.gdshader`, or `.tscn` code (zero GenAI media baked into assets).

Route Blender `bpy` builds/renders and GPU `FLIP` VFX/plumes (`references/gpu-vfx-pipeline.md`) to `omarchy`, serializing GPU access via `flock` on `omarchy` (check `nvidia-smi` free VRAM first); never launch Blender or Godot locally on macOS.

## Execution Path by Asset Class

- **3D models & modular GLBs (`model`, `modular_component`):** Single-Context Direct Synthesis (one continuous `codex` / `gpt-6.3-astra` thread with direct vision over locked oracles + its own renders: `reasoningEffort: "persistent"` capped `<=60m`/`<=2` compactions for hero ships/stations; `"high"` for minor props/modules) -> offline geometry gates -> **1 blind external `opus_judge.py --locked-renderer` audit** -> **1 targeted polish turn** on the same thread.
- **Shaders, VFX, video, or unattended batches (`shader`, `vfx`, `hard_vacuum_vfx`):** Configure `lookdev.yaml` per [adapter contract](references/rubrics.md#adapter-contract) and run `scripts/lookdev_loop.py --config lookdev.yaml --git-checkpoint` (see `--help` for batch flags).

## Optional Stage -1: Acquire Oracle

Preview `scripts/acquire_oracle.py --dry-run` (see `--help` for `--kind`, `--regime`, `--duration-s`, and `--budget-usd`) before writing media and `oracle_provenance.json` into a fresh `ref_oracles/NAME` directory.

## Stage 0: Deconstruct (Required for `lookdev_loop.py` & Opus Judge)

Run `scripts/deconstruct_oracle.py` (`--dry-run` first) to build [spec.json](references/rubrics.md#specjson), reconciling split planes/slots across views in `cross_view_topology` and setting `oracle_scope` (`full_match` or `physics_and_palette_only`).

## Stage 1: Synthesize & Geometry Gates

- **3D Direct Synthesis:** Supply locked 4-view + macro oracle paths and a read-only Cycles renderer on `omarchy`. Build `LOD0`/`LOD1`/`LOD2` parametrically from shared station tables with hard `32 deg` split/weighted normals (avoid destructive `DECIMATE`) and byte-identical rebuilds. Before declaring done, pass both `scripts/inspect_assembly.py` (0 coplanar overlaps, 0 inverted closed shells, unified contact graph, tight LOD parity) and `scripts/check_modular_asset.py` (see `--help`).
- **Automated Loop (`lookdev_loop.py`):** Runs `build_cmd`, `gate_cmd`, and optional `smoke_cmd`; on failure skips judging and passes a `<=16 KB` stderr handoff to `edit_cmd`.

## Stage 2: Compare & Telemetry Pre-Gates

Capture matched camera angles/timestamps on the locked renderer and compose `#0B0D10` comparison grids with `scripts/compose_grid.py` (`--help` for strip/silhouette/mounted flags). Fail fast straight to handoff on telemetry pre-gates (`border-alpha`, mirror symmetry, `hard_vacuum_vfx`) before invoking the judge.

## Stage 3: Blind External Opus Audit & Stopping

Run `scripts/opus_judge.py` with [locked rubrics](references/rubrics.md) and `--locked-renderer` whenever the evaluation renderer/cameras are read-only so Opus scores strictly editable asset geometry, proportions, materials, UVs, and stencils.

- **3D direct synthesis:** Send concrete blind Opus catches back to the same Astra thread (`t3_thread_send`) for 1 polish turn, then re-verify `inspect_assembly.py` + `check_modular_asset.py` + final renders.
- **`lookdev_loop.py`:** Auto-rolls back past `rollback_margin` (`--git-checkpoint`) and stops on `PASS`, `PLATEAU`, or `MAX_ITERS`. Report outcome, best score, weakest axis, and grid/judgment paths.
