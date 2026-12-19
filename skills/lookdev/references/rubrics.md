# Lookdev contracts

## Locked rubrics

Score each axis from 0 to 10. Compare matched views or frames and cite
visible differences. Use measured timings for cost claims.

### `model` (3D ships, props, architecture)

| Axis | Label | Weight |
| --- | --- | --- |
| `silhouette_proportions` | Silhouette & Proportions | `0.30` |
| `modular_structural_detail` | Modular/Structural Detail | `0.25` |
| `material_surface_response` | Material/Surface Response | `0.25` |
| `in_engine_readability` | In-Engine Readability | `0.20` |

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

## JSON schemas

Objects contain exactly the listed fields. Fields are required unless marked
optional. `asset_type` is the selected string `model`, `vfx`, or `shader`.
Hashes are lowercase SHA-256 hex strings. Scores are finite numbers in [0, 10].
The CLI adds metadata locally after validating the Opus response.

### `spec.json`

| Opus field | JSON type and constraints |
| --- | --- |
| `asset_type` | Selected asset type |
| `summary` | String with at least one non-whitespace character |
| `silhouette_notes` | String |
| `structural_components` | Array of objects with string fields `name`, `proportion`, `placement`, `construction` |
| `materials` | Array of objects with strings `name`, `albedo_hex` (`#RRGGBB`), `notes` and numbers `roughness`, `metallic` in [0, 1] |
| `lighting_and_color` | String |
| `motion_notes` | Array of strings in time order |
| `acceptance_checks` | Array of strings |

| Local field | JSON type and constraints |
| --- | --- |
| `oracle_files` | Array of objects with strings `path` (absolute), `kind` (`image` or `video`), `sha256` (file hash) |
| `oracle_digest` | Hash of compact JSON encoding the sorted array of `[basename, sha256]` pairs, retaining duplicates |
| `keyframe_paths` | Optional array of absolute PNG path strings in input and sample order |

### `judge_round_N.json`

| Opus field | JSON type and persisted value |
| --- | --- |
| `overall` | Score recomputed as the weighted sum of axis scores rounded to four decimals |
| `axes` | Object with exactly the four keys for the selected rubric, each mapped to a score |
| `pass` | Boolean recomputed as `overall >= target_score` and `min_axis_score >= min_axis` |
| `top_deltas` | Array of up to three objects with strings `axis` (rubric key), `observation`, `exact_fix`, highest priority first |
| `clay_findings` | Array of strings |
| `notes` | String |

| Local field | JSON type and constraints |
| --- | --- |
| `asset_type` | Selected asset type |
| `target_score` | Required overall score |
| `min_axis` | Required score for every axis |
| `min_axis_score` | Lowest observed axis score |
| `raw_llm_overall` | Original overall score from Opus |
| `grid_sha256` | Hash of the judged PNG |
| `spec_sha256` | Hash of the input spec file |

## Adapter contract

Define one asset in `lookdev.yaml`. Use trusted project commands and keep
all generated files in the unshipped work area.

| Required field or choice | Value |
| --- | --- |
| `asset_id`, `asset_type` | Stable asset identifier string and selected rubric name |
| `oracle_paths` | Nonempty list of image or video paths under `ref_oracles/` |
| `build_cmd` | Command to build the procedural candidate |
| `gate_cmd` | Command returning zero when all hard checks pass |
| `capture_cmd` | Command producing matched candidate views or frames |
| `beauty_glob` or `beauty_paths` | Capture pattern or ordered path list. A `video_strip` can supply beauty frames alone |
| `clay_glob` or `clay_paths` | Pattern or ordered path list for clay or silhouette captures when available |
| `astra_brief_cmd` or `edit_cmd` | Command passing the handoff to Codex CLI `gpt-6.3-astra` |

| Optional field | Value or default |
| --- | --- |
| `target_score` | Overall threshold, `8.8` |
| `min_axis` | Per-axis threshold, `8.0` |
| `max_iters` | Positive integer round limit, `5` |
| `plateau_delta` | Minimum gain to avoid a low-gain round, `0.2` |
| `work_dir` | Directory for specs, frames, grids, judgments, and handoffs |
| `context` | Project constraints as inline text or a text file path |
| `title`, `labels` | Grid title string and column labels in display order |
| `video_strip` | Candidate video path to append to the beauty column |
| `video_frames` | Positive integer samples per video |
| `git_checkpoint` | Boolean enabling Git checkpoints and regression rollback |
| `rollback_margin` | Allowed drop from the best score, `0.15` |

### Handoff and placeholders

Limit each UTF-8 handoff to 16 KB (16,384 bytes). Identify the asset and
round. For a failed command, include the failing step and stderr tail.
For a judged round, give the scores and prioritized observations with exact
fixes. Link the relevant local artifacts by path. Keep media out of the handoff.

| Command token | Substitution |
| --- | --- |
| `{handoff}` | Editor handoff file path |
| `{round}` | Current round number |
| `{work_dir}` | Run directory |
| `{spec}` | Stage 0 spec path |
| `{grid}` | Current comparison PNG path |
| `{judge}` | Current judgment JSON path |
| `{asset_id}` | Configured asset identifier |
