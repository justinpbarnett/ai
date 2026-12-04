---
name: demo-video
description: Make a deterministic 3D product demo or feature announcement video (MP4) from a web app, native UI, Rock Helix tool, or Jira ticket. Use when asked to create a launch clip, promo animation, or feature walkthrough video.
---

# Demo Video

Turn a real app or shipped feature into a crisp, deterministic 1080p 3D product video using the virtual-clock pipeline: **HTML/CSS twin → per-frame 2D capture → Three.js 3D slab + optical Depth-of-Field studio → H.264 MP4**.

Runtime tools live beside this skill under `runtime/` (`render.py`, `studio.html`, `validate_scene.py`). For `scene.json` schema, camera math, and pacing defaults, read [`references/choreography.md`](references/choreography.md).

## 1. Ground in real source & protect privacy

1. Inspect the actual target before writing markup:
   - **Web app / repo:** read the real components, CSS tokens, and typography directly.
   - **Jira ticket(s):** fetch every referenced ticket (and image attachments) first using the `ticket` skill.
   - **Rock RMS / Helix tool:** inspect live Helix endpoint templates read-only via the `rock` skill (`helix endpoint <id> --code`).
2. Populate the twin exclusively with **synthetic placeholder data** (invented names, initials avatars, generic metrics). Keep live employee rosters, customer PII, real emails, and Rock `GetImage.ashx` photo URLs out of every file.
3. Serve licensed fonts and brand marks read-only via `--asset-root` / `scene.json` `asset_roots` instead of copying binaries into the demo folder.

**Done when:** real styles/layout tokens are confirmed, every screen record is synthetic, and read-only asset mounts are identified.

## 2. Storyboard deliberate chapters

Plan one distinct feature or state change per chapter before coding:
- **Beat rhythm:** show initial state → deliberate cursor travel → click/trigger → clear visual change → **2.0–4.0s calm hold** so an unfamiliar viewer can read the result.
- **Persistent cursor:** keep the cursor visible on screen continuously from `t = 0` through `t = duration`, resting smoothly between moves with click rings anchored at the clicked target.
- **Cinema dolly framing:** move the 3D camera slowly (`<= 7.5 u/s`), settle before clicks, and keep surrounding UI context legible instead of rapid close-up whip-pans.
- **Output directory:** write generated project files (`app.html`, `scene.json`, `frames2d/`, `<name>.mp4`) into a dedicated demo folder (e.g. `build/demos/<slug>/`) and keep large media/frames out of git unless the user asks to commit them.

**Done when:** chapters, timestamps, duration, and studio theme (`dark` or `light`) are locked.

## 3. Build the deterministic HTML/CSS twin (`app.html`)

Author `app.html` at exact `1920×1080` matching the real product's design tokens and typography:
- Expose a pure `window.setTime(t)` function (`t` in seconds, `0` to `duration`) that computes every DOM state, row transition, shimmer sweep, counter roll, and cursor coordinate deterministically.
- Drive all motion from `t` (no `setInterval` or wall-clock CSS keyframes) so frame capture never drifts.
- Keep cursor opacity `1` across the full timeline and compute click targets from live `getBoundingClientRect()` coordinates.
- Place chapter captions in `scene.json` `chapters` (rendered by `studio.html` as a centered screen-space lower-third so the 3D camera never clips them).

**Done when:** `app.html` renders every chapter cleanly via `window.setTime(t)` with zero wall-clock timers.

## 4. Configure `scene.json` & pass pre-flight validation

Write `scene.json` using [`references/choreography.md`](references/choreography.md), then run the pre-flight validator:

```bash
python3 <skill-dir>/runtime/validate_scene.py <project-dir>
```

Fix every reported pacing, framing, cursor, or privacy issue until validation exits `0`.

**Done when:** `validate_scene.py` passes with zero errors.

## 5. Visually verify chapter previews first

Render one keyframe per chapter (~3 seconds on Metal WebGL):

```bash
uv run --with playwright python <skill-dir>/runtime/render.py --dir <project-dir> --preview
```

Open and visually inspect **every** preview PNG in `<project-dir>/frames3d/` using `read_file`. Check:
- Full bezel/KPIs framed with clean margins on opening and closing shots (zero edge clipping).
- Cursor visible and accurately positioned on its target; lower-third text unobstructed.
- Active feature legible in razor-sharp focus with tasteful shallow DoF on background edges.

Iterate on `app.html` or `scene.json` and re-run `--preview` until every chapter frame is clean.

**Done when:** every preview frame passes visual inspection with zero clipping, blur-on-subject, or cursor errors.

## 6. Render MP4 & verify final output

Run the full render (captures `frames2d/`, projects through Three.js 3D optical DoF, encodes H.264 `yuv420p` `+faststart` MP4, and cleans `frames3d/` while keeping `frames2d/` for interactive `--serve` tweaking):

```bash
uv run --with playwright python <skill-dir>/runtime/render.py --dir <project-dir>
```

Verify the final MP4 with `ffprobe` (exact 1920×1080, 30 fps, expected duration) and report the clickable `file://` path plus the `--serve` command if the user wants to scrub or tweak Aperture/Tilt live.

**Done when:** MP4 exists, `ffprobe` confirms dimensions/duration/codec, and the user has direct links to the video and studio files.
