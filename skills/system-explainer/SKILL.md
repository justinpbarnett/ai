---
name: system-explainer
description: Build silent 60fps 16:9 and 9:16 visual system explainer videos using a deterministic HTML5 Canvas engine, uncheatable pixel QA gates, and parallel Chromium shard rendering. Use for algorithm breakdowns, architecture walkthroughs, Probe tactical mechanics explainers, and Toy Lab to Live War clips.
---

# System explainer

Read references/grammar-and-api.md before authoring an episode.

1. **Ground the explanation.** Trace each number to its source file and check the
   units, constants, and example calculation. Match the design tokens to the
   source UI. Choose `probe`, `pattern`, or `minimal` and keep color meanings fixed.

2. **Author the episode.** Write a declarative `<episode>/index.html` in <= 320
   lines. Load these classic scripts in order, then define `window.EXPLAINER_META`
   and `window.renderFrame(t, w, h)`.

   ```html
   <script src="../runtime/core.js"></script>
   <script src="../runtime/themes.js"></script>
   <script src="../runtime/camera_fx.js"></script>
   <script src="../runtime/probe_draw.js"></script>
   ```

   Start live motion on Frame 0. Register visible text as you draw it. Seek
   forward and back to confirm the same frame renders identically in both layouts.

3. **Run pre-flight.** Run `scripts/qa_gate.py` for 16:9 and 9:16. Inspect each
   `qa_contact_<aspect>.jpg` at full size. Require exit 0, zero collisions, and
   passes for the Frame-0 hook, edge-map motion, APCA contrast, and safe area.
   Fix the scene and rerun both layouts after a failure.

4. **Render both MP4s.** Run `scripts/render_explainer.py` at 60fps with parallel
   Chromium shards. Keep output silent by default. Use `--splice-after <live.mp4>`
   for live footage, `--calm` for a static camera, or `--audio` for requested sound.

5. **Verify delivery.** Run the following for each output.

   ```sh
   ffprobe -v error -show_entries stream=codec_type,codec_name,pix_fmt,r_frame_rate -of json "$mp4"
   ```

   Confirm `h264`, `yuv420p`, `60/1` fps, and 0 audio streams unless `--audio`
   was used. Visually audit both 2x4 contact sheets for a clear hook, readable
   causal steps, a continuous rewind, and a legible final comparison.
