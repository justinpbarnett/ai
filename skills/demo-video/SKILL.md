---
name: demo-video
description: Make a deterministic 3D product demo or feature announcement video (MP4/HEVC/ProRes) from a live URL, screenshot, web app, native UI, or Jira ticket. Use when asked to create a launch clip, macro reveal, promo animation, or feature walkthrough video.
---

# Demo Video

Turn a live URL, screenshot, or shipped feature into a deterministic 3D product video with optical Depth-of-Field, optional RGB subpixel macro shaders, EBU R128 48 kHz audio, and an inspectable Sound Sheet PNG.

Runtime tools live beside this skill under `runtime/` (`render.py`, `studio.html`, `validate_scene.py`, `sound_sheet.py`). For `scene.json` schema, camera math, Dolly presets, and audio cues, read [`references/choreography.md`](references/choreography.md).

## Choose the right workflow

| Goal | Workflow | Backend |
| --- | --- | --- |
| **60-second launch reel** from a live URL or screenshot (macro reveal, orbit, hero tilt, 4K 60fps HDR) | `--url <url>` or `--image <path>` fast path | Auto-selects native **`dolly`** if installed (`~/.local/bin/dolly`), else **`three`**; pass **`--backend metal`** for zero-dep C99 + Apple Metal 4K rendering |
| **Interactive feature walkthrough** (animated cursors, clicks, DOM state changes, multi-chapter callouts) | Deterministic `app.html` (`window.setTime(t)`) + `scene.json` | **`three`** (Three.js 3D DoF + `sound_sheet.py`) or **`--backend metal`** (native GPU pass after 2D capture or with declarative `cursor`/`clicks`) |
| **Interactive co-direction** in a native 3D cinema studio (agent + human live editing) | `dolly open <dir>` + `dolly mcp <dir> --attach` | **`dolly`** |

## Fast Path: 60-second `--url` or `--image` reel

Skip authoring `app.html` completely when turning a live app URL or high-res screenshot into a 3D launch clip:

```bash
# Preview keyframes + 2x2 shader passes + Sound Sheet PNG first (~1-3s)
python3 <skill-dir>/runtime/render.py \
  --dir build/demos/<slug> --image path/to/screenshot.png \
  --backend metal --scored --preview --debug-passes

# Full 4K 60fps scored render via clean-room Apple Metal (zero npm/Playwright/Chromium)
python3 <skill-dir>/runtime/render.py \
  --dir build/demos/<slug> --image path/to/screenshot.png \
  --backend metal --4k --fps 60 --codec h264 --scored
```

Pass `--backend metal` (zero-dependency C99 + Apple Metal offline 4K renderer, auto-built from `runtime/metal/`, supporting `--codec h264|hevc10|prores4444`, `--debug-passes`, `--preview`, `--scored`), `--backend dolly` (native Zig/SDL3), or `--backend three` explicitly to override auto-detection.

## Full Walkthrough Pipeline (`app.html` + `scene.json`)

### 1. Ground in real source & protect privacy

1. Inspect the actual target before writing markup:
   - **Web app / repo:** read the real components, CSS tokens, and typography directly.
   - **Issue / ticket:** fetch every referenced ticket (and image attachments) first.
2. Populate the twin exclusively with **synthetic placeholder data** (invented names, initials avatars, generic metrics). Keep live employee rosters, customer PII, real emails, and internal photo URLs out of every file.
3. Serve licensed fonts and brand marks read-only via `--asset-root` / `scene.json` `asset_roots` instead of copying binaries into the demo folder.

**Done when:** real styles/layout tokens are confirmed, every screen record is synthetic, and read-only asset mounts are identified.

### 2. Storyboard deliberate chapters

Plan one distinct feature or state change per chapter before coding:
- **Beat rhythm:** show initial state → deliberate cursor travel → click/trigger → clear visual change → **2.0–4.0s calm hold** so an unfamiliar viewer can read the result.
- **Persistent cursor:** keep the cursor visible on screen continuously from `t = 0` through `t = duration`, resting smoothly between moves with click rings anchored at the clicked target.
- **Cinema dolly framing:** move the 3D camera slowly (`<= 7.5 u/s`), settle before clicks, and keep surrounding UI context legible instead of rapid close-up whip-pans.
- **Output directory:** write generated project files (`app.html`, `scene.json`, `frames2d/`, `<name>.mp4`) into a dedicated demo folder (e.g. `build/demos/<slug>/`) and keep large media/frames out of git unless the user asks to commit them.

**Done when:** chapters, timestamps, duration, studio theme (`dark` or `light`), surface (`none` | `lcd` | `oled`), and audio cues are locked.

### 3. Build the deterministic HTML/CSS twin (`app.html`)

Author `app.html` at exact `1920×1080` matching the real product's design tokens and typography:
- Expose a pure `window.setTime(t)` function (`t` in seconds, `0` to `duration`) that computes every DOM state, row transition, shimmer sweep, counter roll, and cursor coordinate deterministically.
- Drive all motion from `t` (no `setInterval` or wall-clock CSS keyframes) so frame capture never drifts.
- Keep cursor opacity `1` across the full timeline and compute click targets from live `getBoundingClientRect()` coordinates.
- Place chapter captions in `scene.json` `chapters` (rendered by `studio.html` as a centered screen-space lower-third so the 3D camera never clips them).

**Done when:** `app.html` renders every chapter cleanly via `window.setTime(t)` with zero wall-clock timers.

### 4. Configure `scene.json` & pass pre-flight validation

Write `scene.json` using [`references/choreography.md`](references/choreography.md), then run the pre-flight validator:

```bash
python3 <skill-dir>/runtime/validate_scene.py <project-dir>
```

Fix every reported pacing, framing, surface, audio-cue, cursor, or privacy issue until validation exits `0`.

**Done when:** `validate_scene.py` passes with zero errors.

### 5. Visually verify chapter previews, shader passes & Sound Sheet

Render chapter keyframes (plus optional `--debug-passes` 2×2 Scene/Depth/CoC/Final grid and `--scored` Sound Sheet PNG):

```bash
uv run --with playwright python <skill-dir>/runtime/render.py --dir <project-dir> --preview --scored
```

Open and visually inspect **every** preview PNG in `<project-dir>/frames3d/` (and `<project-dir>/sound-sheet.png` when scored) using `read_file`. Check:
- Full bezel/KPIs framed with clean margins on opening and closing shots (zero edge clipping).
- Cursor visible and accurately positioned on its target; lower-third text unobstructed.
- Active feature legible in razor-sharp focus with tasteful shallow DoF on background edges (use `--debug-passes` if focus plane looks off).
- Sound Sheet onset markers align cleanly with chapter transitions and camera whooshes with no clipping.

Iterate on `app.html` or `scene.json` and re-run `--preview` until every check passes.

**Done when:** every preview frame and Sound Sheet passes visual inspection.

### 6. Render final video & verify output

Run the full render (supports `--4k`, `--fps 60`, `--scored`, `--codec h264|hevc10|prores4444` on Dolly):

```bash
uv run --with playwright python <skill-dir>/runtime/render.py --dir <project-dir> --scored
```

Verify the final video with `ffprobe` (exact resolution, fps, duration, and audio stream when scored) and report the clickable `file://` path plus the `--serve` command (or `dolly mcp <dir> --attach` for Dolly projects) if the user wants live studio tweaking.

**Done when:** video exists, `ffprobe` confirms streams/dimensions/duration, and the user has direct links to the video and studio files.
