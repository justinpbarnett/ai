# Lookdev contracts

## Locked rubrics

Score each axis 0 to 10. Compare matched views or frames, cite visible differences, and use measured timings for cost claims.

### `model` (3D ships, props, architecture)

| Axis | Label | Weight |
| --- | --- | --- |
| `silhouette_proportions` | Silhouette & Proportions | `0.30` |
| `modular_structural_detail` | Modular/Structural Detail | `0.25` |
| `material_surface_response` | Material/Surface Response | `0.25` |
| `in_engine_readability` | In-Engine Readability | `0.20` |

Mandatory pre-scoring checks

1. **Oracle Image Outranks `spec.json` (`SPEC_DRIFT`)**. Compare Candidate Beauty and Clay/Silhouette directly against the Oracle Image before reading the spec. If the spec contradicts the image, put `spec_drift: true` in `notes`, cite the conflict in `top_deltas` and `clay_findings`, score against the image and cap `silhouette_proportions <= 5.5`.
2. **Cross-View 3D Consistency Check**. Verify the same 3D orientation in Side Profile (`F01`) and Dorsal Plan (`F02`). A vertical port/starboard trench in plan should leave the side profile closed.
3. **Bilateral Silhouette & Tail/Bow Alignment Check**. Compare port and starboard stern/bow contours, especially tails flanking engines, against the oracle in Clay/Silhouette. An obvious tail mismatch or broken alignment caps `silhouette_proportions <= 6.0`. Apply the lower cap when both checks trigger.
4. **Locked Renderer Separation (`--locked-renderer`)**. When the evaluation renderer, world backdrop, lights, or cameras are read-only, score ONLY asset geometry, proportions, materials, UVs, and stencils. Record any camera or backdrop mismatch inside `notes` without deducting axis scores or consuming `top_deltas` slots.

### `vfx` (beams, plumes, explosions, particles)

| Axis | Label | Weight |
| --- | --- | --- |
| `motion_timing_curve` | Motion & Timing Curve | `0.30` |
| `luminance_color_temperature` | Luminance/Color Temperature | `0.25` |
| `silhouette_noise_detail` | Silhouette/Noise Detail | `0.25` |
| `frame_time_readability` | Frame-Time & Readability | `0.20` |

### `shader` (planets, environments, materials)

| Axis | Label | Weight |
| --- | --- | --- |
| `macro_lighting_silhouette` | Macro Lighting & Silhouette | `0.30` |
| `micro_surface_closeup_fidelity` | Micro-Surface/Close-Up Fidelity | `0.25` |
| `physical_color_accuracy` | Physical/Color Accuracy | `0.25` |
| `gpu_cost_stability` | GPU Cost & Stability | `0.20` |

### `hard_vacuum_vfx` (zero-gravity effects in vacuum)

| Axis | Label | Weight |
| --- | --- | --- |
| `vacuum_kinematics_timing` | Vacuum Kinematics & Timing | `0.30` |
| `optical_spectrum_blackbody` | Optical Spectrum & Blackbody | `0.25` |
| `zero_g_morphology_detail` | Zero-G Morphology & Detail | `0.25` |
| `in_engine_readability` | In-Engine Readability | `0.20` |

Apply automatic hard-fail penalties for teardrop buoyant flames, curling smoke plumes, decelerating sparks, aerodynamic missile banking, or grey ambient fill. Cap each affected axis at `<= 3.0`.

### `modular_component` (interchangeable parts)

| Axis | Label | Weight |
| --- | --- | --- |
| `socket_collar_fit` | Socket & Collar Fit | `0.30` |
| `mounted_scale_coherence` | Mounted Scale Coherence | `0.25` |
| `material_swatch_match` | Material Swatch Match | `0.25` |
| `lod_silhouette_readability` | LOD Silhouette Readability | `0.20` |

Evaluate standalone views and any mounted-in-context panels. Check collar clearance and relative scale against the host.

Mandatory pre-scoring checks

1. **Oracle Image Outranks `spec.json` (`SPEC_DRIFT`)**. Compare Candidate Beauty and Clay/Silhouette directly against the Oracle Image before reading the spec. If the spec contradicts the image, put `spec_drift: true` in `notes`, cite the conflict in `top_deltas` and `clay_findings`, score against the image and cap `lod_silhouette_readability <= 5.5`.
2. **Cross-View 3D Consistency Check**. Verify the same 3D orientation in Side Profile (`F01`) and Dorsal Plan (`F02`). A vertical port/starboard trench in plan should leave the side profile closed.
3. **Bilateral Silhouette & Tail/Bow Alignment Check**. Compare port and starboard stern/bow contours, especially tails flanking engines, against the oracle in Clay/Silhouette. An obvious tail mismatch or broken alignment caps `lod_silhouette_readability <= 6.0`. Apply the lower cap when both checks trigger.

## Schemas

### `spec.json`

Opus fields: `asset_type`, `summary`, `silhouette_notes`, `structural_components` (`name`, `proportion`, `placement`, `construction`), `materials` (`name`, `albedo_hex`, `roughness`, `metallic`, `notes`), `lighting_and_color`, `motion_notes`, `acceptance_checks`.
Local receipts: `oracle_files` (`path`, `kind`, `sha256`), `oracle_digest`, optional `keyframe_paths`.

### `judge_round_N.json`

Opus fields: `overall`, `axes` (4 rubric keys), `pass`, `top_deltas` (max 3: `axis`, `observation`, `exact_fix`), `clay_findings`, `notes`.
Local fields: `asset_type`, `target_score`, `min_axis`, `min_axis_score`, `raw_llm_overall`, `grid_sha256`, `spec_sha256`.

## Adapter contract

One asset per `lookdev.yaml`. Required: `asset_id`, `asset_type`, `oracle_paths`, `build_cmd`, `gate_cmd`, `capture_cmd`, `beauty_glob` or `beauty_paths` (or `video_strip`), and `astra_brief_cmd` or `edit_cmd`. Optional (see `scripts/lookdev_loop.py --help` for full flags): `clay_glob`/`clay_paths`, `target_score` (`8.8`), `min_axis` (`8.0`), `max_iters` (`5`), `plateau_delta` (`0.2`), `rollback_margin` (`0.15`), `locked_renderer` (`false`), `work_dir`, `context`, `title`, `labels`, `video_strip`, `video_frames`, `git_checkpoint`, `base_dir`, `cell_width`, `cell_height`, `judge_extra_images`.

Handoffs are UTF-8, max 16 KB (`16,384` bytes), no embedded media. Identify asset, round, failing step + stderr tail (or `overall`, `axes`, prioritized `top_deltas`), and local `spec`/`grid`/`judge` paths. Tokens: `{handoff}`, `{round}`, `{work_dir}`, `{spec}`, `{grid}`, `{judge}`, `{asset_id}`.
