# GPU VFX & FLIP Bake Pipeline

## Backend Routing
- Route rigid hard-surface `model` and `modular_component` assets to headless Blender `bpy` on `omarchy`.
- Route `vfx`, `hard_vacuum_vfx`, fluids, plasma detonations, cryo-vents, plumes, and soft volumetrics to headless GPU `FLIP` / PIC-particle simulation on `omarchy` (never Blender Mantaflow).

## Verified Runtime (`omarchy`, RTX 3090)
- Run `uv run --python 3.12 --with taichi --with pillow --with numpy <baker.py>`.
- Verified benchmark: `taichi 1.7.4` CUDA executes `64` frames (`256x256`, `64K` particles) in `~3-4s` (`3.35s`) at `~400 MiB` (`392 MiB`) peak VRAM delta with zero `nvcc` dependency.
- Cap Taichi's CUDA allocator cleanly (`ti.init(arch=ti.cuda, device_memory_GB=0.25)`) so co-resident GPU workloads stay intact.

## Multi-Agent GPU Coordination
- Check `nvidia-smi` free VRAM first.
- Acquire `rex-bus claim omarchy-gpu --ttl 240` before launching any GPU bake on `omarchy` and always execute `rex-bus release omarchy-gpu` in a `finally` / `EXIT` trap block.

## Physics Regimes
- `--regime hard-vacuum`: enforce `gravity = 0`, `buoyancy = 0`, supersonic radial/ballistic expansion, non-decelerating spall/sparks, Stefan-Boltzmann blackbody cooling (`12000K -> 4500K -> 1800K`), and zero curling air smoke.
- `--regime earth`: enforce standard gravity, vorticity confinement, thermal buoyancy, and aerodynamic drag.

## Required Deterministic Outputs
Ship the deterministic procedural Python generator script (zero GenAI media); export:
- `flipbook_albedo_emissive.png`: `1024x1024` `8x8` RGBA blackbody/albedo flipbook.
- `flipbook_flow_normal.png`: `1024x1024` `8x8` optical-flow motion vectors (`RG`, normalized `0.5 = zero`) plus directional lighting normal/depth (`B`) ready for Godot 4.8 `GPUParticles3D` / `.gdshader`.
- `preview_split.mp4`: `60 fps` `Beauty | Flow Vectors` split-view loop for Stage 2 `--video-strip` judging.

## Lookdev loop

1. Reconcile split planes, slots and enclosures across views in `cross_view_topology`. For a cone using a fireball reference, set `oracle_scope: physics_and_palette_only` to allow a different layout. Review `spec_conflicts` and limit proposed fixes to baker sources with `editable_files` (loop `--editable-file`, judge `--editable-files`).
2. After build and gate, use Stage 0.5 `smoke_cmd` for a quick bake check. Failure skips capture and judging. For `vfx` and `hard_vacuum_vfx`, the loop defaults to `event-log` sampling. Grids align peak flashes at `t0` and show `N/A` for missing offsets. Use `--video-sampling uniform` for steady motion or `--silhouette-diff` to compare contours.
3. Inspect `grid_telemetry_round_N.json` for clip samples and `telemetry_round_N.json` for candidate metrics. The hard-vacuum `--telemetry-gate` defaults to zero clipped border alpha, shadow p05 at most 12, expansion ratio at least 1 and radius drop at most 0.15. Supply a candidate video for radius checks. Explicit thresholds override defaults and activate the pre-gate independently. Violations skip judging.
4. The loop adds full-resolution Beauty and Clay stills via `--extra-image` for grids over two rows or at least three candidate panels. Revisit the simulation design on `PERSISTENT_DELTA`. Check that `edit_cmd` changed the generator if the loop warns of an empty Git diff.

For multiple bakes, use `--batch-config bakes.yaml --max-parallel N`. Each entry in `assets` overrides shared defaults. Use separate work directories. Saved `PASS` runs are skipped unless `--no-skip-passed` is set. Shared Git trees with checkpoints run sequentially. See `batch_report.json` beside the config.

## 3DGS / `gsplat` Caveat
- Reserve `gsplat` strictly for soft volumetric nebulae or dust clouds (never rigid hard-surface meshes).
- `gsplat.rasterization` requires the CUDA toolkit (`nvcc`) on the GPU host and disables itself (`No CUDA toolkit found`) if `nvcc` is absent.
