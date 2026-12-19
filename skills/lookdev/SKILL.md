---
name: lookdev
description: Iterative oracle-driven look development for Blender bpy 3D models, .gdshader/.tscn shaders, and VFX or video assets. Deconstruct references, synthesize procedural code through Neon and Codex CLI gpt-6.3-astra, run deterministic pre-gates, compare Beauty plus Clay/Silhouette grids, and judge with structured Opus vision (claude -p --model opus).
---

# Lookdev

Keep oracle images, videos, and ephemeral de-render breakdowns under
`ref_oracles/` as read-only, unshipped inputs. Keep generated specs, sampled
frames, grids, and judgments in a separate unshipped work directory.
Reject any output with a `ref_oracles` segment in its raw or resolved path,
regardless of case. Ship only deterministic procedural code in `bpy`,
`.gdshader`, or `.tscn` form.

## Run the loop

Set up `lookdev.yaml` using the [adapter contract](references/rubrics.md#adapter-contract).
Run with the Python below or `uv run python3` in a prepared environment.
CLI scripts declare PEP 723 dependencies for direct `uv run` execution.
Keep `CLAUDECODE` and `ANTHROPIC_API_KEY` unset so `claude -p` uses the local
Claude subscription. [lookdev_common.py](scripts/lookdev_common.py) scrubs
both variables and supplies the shared schemas, hashes, and scoring rules.

```sh
/Library/Frameworks/Python.framework/Versions/3.13/bin/python3 \
  scripts/lookdev_loop.py --config lookdev.yaml --git-checkpoint
```

## Stage 0. Deconstruct

Run [deconstruct_oracle.py](scripts/deconstruct_oracle.py) with the oracle
paths, asset type, and `--out` spec path. For video, `ffprobe` measures duration
and `ffmpeg` samples evenly spaced keyframes. Use `--dry-run` to inspect the
planned reads and digest before invoking Opus.

Proceed when `spec.json` matches the [spec schema](references/rubrics.md#specjson)
and records each oracle SHA-256 plus the combined digest.

## Stage 1. Synthesize procedural code and run hard pre-gates

Have Neon brief Codex CLI `gpt-6.3-astra` on construction and acceptance
checks from the spec. Run `build_cmd`, then `gate_cmd` for geometry, shader,
and compile checks applicable to the asset.
On failure, send `edit_cmd` a handoff of at most 16 KB with the stderr tail.
Skip Opus and repeat the checks after the edit.

Proceed when both commands exit zero.

## Stage 2. Compare Beauty plus Clay/Silhouette

Run `capture_cmd` with matched camera angles or timestamps. Use
[compose_grid.py](scripts/compose_grid.py) to align each reference with
candidate beauty and clay or silhouette views. For VFX or video, use
`--video-strip` to append sampled candidate frames to the beauty column.

Proceed when the labeled `#0B0D10` grid shows the intended views in order.
Check any `N/A` cells against the planned captures.

## Stage 3. Judge with Opus and bound the hill-climb

Run [opus_judge.py](scripts/opus_judge.py) for one grid or
[lookdev_loop.py](scripts/lookdev_loop.py) for repeated rounds. Use the
[locked rubrics and judge schema](references/rubrics.md) for the asset type.
Recompute weighted `overall` from `axes`. With `--git-checkpoint`, roll back
when `overall` falls below `best_score` by more than `rollback_margin` (default 0.15).

Stop on the first applicable outcome.

* `PASS` requires both `overall >= target_score` and `min(axes.values()) >= min_axis`.
* `PLATEAU` requires two consecutive judged rounds after round 1 with gain `< plateau_delta`.
* `MAX_ITERS` ends the run at the configured round limit.

Otherwise send the highest priority fixes to the editor and resume at Stage 1.
Report the outcome, best score, weakest axis, and paths to the supporting grid and judgment.
