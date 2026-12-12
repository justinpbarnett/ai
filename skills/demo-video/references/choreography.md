# Choreography, Dolly & `scene.json` Reference

Consult when authoring `scene.json`, audio cues, Dolly stages, or camera/cursor timing for `runtime/studio.html` and `runtime/render.py`.

## `scene.json` schema (`three` backend)

```json
{
  "theme": "light",
  "surface": "oled",
  "duration": 24.0,
  "fps": 30,
  "fov": 34,
  "output": "feature-announcement.mp4",
  "asset_roots": [
    "/fonts=~/dev/myapp/web/public/fonts",
    "/logo.png=~/dev/myapp/web/public/logo.png"
  ],
  "tints": [
    { "t": 0.0,  "color": "#dbeafe" },
    { "t": 5.0,  "color": "#fef3c7" },
    { "t": 13.0, "color": "#ede9fe" },
    { "t": 17.5, "color": "#dcfce7" }
  ],
  "chapters": [
    { "end": 4.6,  "color": "#38bdf8", "tag": "APP-101", "text": "Cohesive Layout & Collapsing Filters" },
    { "end": 9.6,  "color": "#f59e0b", "tag": "APP-104", "text": "Team Milestones · Current-Month Highlighting" }
  ],
  "keyframes": [
    { "t": 0.0,  "cam": [-2.4, 0.90, 16.4], "look": [0.0, 0.0, 0.0],  "aperture": 0.35 },
    { "t": 5.8,  "cam": [ 2.6, 0.25, 11.4], "look": [1.6, -0.55, 0.0], "aperture": 0.78 },
    { "t": 24.0, "cam": [ 1.6, 0.80, 16.4], "look": [0.0, 0.0, 0.0],  "aperture": 0.34 }
  ],
  "audio": {
    "bed_gain": 0.012,
    "target_lufs": -16.0,
    "cues": [
      { "t": 0.2, "kind": "whoosh", "duration": 0.6 },
      { "t": 4.6, "kind": "chime" },
      { "t": 6.1, "kind": "click" }
    ]
  }
}
```

- `theme`: `"dark"` (obsidian studio, glowing rim bezel, OLED black curve) or `"light"` (alabaster gallery cyclorama, brushed silver bezel, floating drop shadow).
- `surface`: `"none"` (default smooth plane), `"lcd"`, or `"oled"` (anti-shimmer RGB subpixel mask + glass sheen that smoothly blends in on macro close-ups where focus distance `< 11.5`).
- `source_image` / `source_url`: optional fast-path fields that let `render.py` skip `app.html` and project a single screenshot or live URL capture across all frames.
- `allow_macro_endpoints`: set `true` only for macro reels that intentionally open or close tighter than `cam.z = 14.5`.
- `asset_roots`: optional read-only static mounts `prefix=path` (avoids duplicating licensed fonts/logos).
- `chapters`: optional screen-space lower-third callouts with progress dots; omit for pure uncaptioned promo clips.
- `preview_times`: optional array of timestamps (seconds) overriding automatic per-chapter `--preview` sampling.
- `audio`: optional 48 kHz procedural sound bed + cue markers (`click`, `chime`, `whoosh`), leveled to EBU R128 (`target_lufs`, default `-16.0`) and rendered visually to `sound-sheet.png` via `runtime/sound_sheet.py`. When `--scored` is passed without explicit `cues`, chimes auto-seed on chapter boundaries and whooshes auto-seed on camera moves `>= 3.0` world units.
- `bloom` / `hdr` *(optional, `--backend metal`)*: `"bloom": 0.0..1.0` enables half-res separable highlight bloom (default `0.0`); `"hdr": true` (or `--hdr`) enables Rec.2020 SMPTE ST 2084 PQ transfer with BT.2020/PQ stream tags for `--codec hevc10`.
- `cursor` / `clicks` *(optional, `--backend metal`)*: declarative procedural pointer waypoints (`[{"t": 0.0, "x": 320, "y": 240, "opacity": 1.0}]` in `1920×1080` px) and anchored click ripples (`[{"t": 1.2, "x": 640, "y": 420, "duration": 0.55, "color": "#38bdf8"}]`) rendered directly in the Metal screen shader without authoring `app.html`.

## Metal backend (macOS default / `--backend metal`)

Clean-room zero-dependency C99 + Objective-C / Apple Metal + `WKWebView` pipeline (`runtime/metal/demo-metal` & `demo-capture`, auto-built via `make -C runtime/metal release` on macOS — zero Node, zero npm, zero Playwright, zero Chromium):
- **Pass 1 capture (`demo-capture`):** Native offscreen `WKWebView` captures live `--url` (`1x` or `2x` for `--4k`) and deterministic `app.html` (`window.setTime(t)`) frame sequences with `--asset-root` mounts.
- **Pass 2 3D & DoF (`demo-metal`):** Matches `studio.html` camera Catmull-Rom splines, `dark`/`light` studio themes, `none`/`lcd`/`oled` anti-shimmer RGB subpixels + glass sheen, world-space Depth-of-Field (4x MSAA scene + depth/CoC + 24-tap Vogel bokeh), optional highlight bloom, screen-space CoreText lower-third chapter pill, and `--debug-passes` 2×2 grid.
- **Interactive studio (`--serve`):** Launches a native macOS `NSWindow` + `MTKView` scrubber (`Space` play/pause, `Left`/`Right` step, `P` passes, `Up`/`Down` aperture, `[`/`]` tilt, `Q`/`Esc` quit).
- **Direct `ffmpeg` POSIX pipe:** Streams GPU-converted BT.709 `NV12` (`--codec h264` VideoToolbox) or `RGBA16` (`--codec hevc10` with optional `--hdr` BT.2020/PQ, `--codec prores4444`) directly to `ffmpeg` without writing intermediate PNGs, with optional `--scored` 48 kHz audio muxing.

## Dolly backend (`--backend dolly` / auto on `--url` & `--image`)

When the native `dolly` binary (`0xBreadguy/dolly`, installed at `~/.local/bin/dolly`) is available:
- **Presets (`--preset`):** `macro_reveal`, `cinematic_orbit`, `focus_rack`, `hero_tilt`.
- **Codecs (`--codec`):** `h264`, `hevc10` (10-bit HDR), `prores4444`.
- **Optical passes (`--debug-passes`):** maps to `dolly render --mode passes` (or `studio.html?mode=passes` on Three.js) showing a 2×2 Scene / Depth / CoC Blur Mask / Final breakdown.
- **Audio & cue audit (`--scored`):** invokes `dolly bounce --sound-sheet sound-sheet.png` and `dolly render --verify-cues`.
- **MCP co-director:** run `dolly open <dir>` and attach an agent with `dolly mcp <dir> --attach` for live camera/lighting/lens direction.

## 1920×1080 → Three.js world coordinates

The 2D UI plane spans `16.0 × 9.0` world units centered at `(0, 0, 0)`:

```text
worldX = (px / 1920 - 0.5) * 16.0    // left = -8.0, center = 0.0, right = +8.0
worldY = (0.5 - py / 1080) * 9.0     // top  = +4.5, center = 0.0, bottom = -4.5
```

## Camera framing presets (`fov: 34`)

| Shot type | `cam.z` | Horizontal offset `|cam.x - look.x|` | `aperture` | Use when |
| --- | --- | --- | --- | --- |
| Full slab hero | `16.0–16.8` | `1.6–2.8` | `0.34–0.50` | Opening establish, closing settle, full-page layout changes |
| Calm wide-medium | `12.5–14.2` | `1.5–2.6` | `0.45–0.55` | Watching a toolbar toggle affect a far-side table column |
| Focused detail | `10.5–11.8` | `1.0–2.4` | `0.70–0.85` | Highlighting a specific row group while keeping context readable |
| Hero macro | `5.0–6.5` | `1.5–2.8` | `1.20–1.50` | Short 6–10s hype clips tracking a single animated strip/widget (`allow_macro_endpoints: true`) |

## Pacing & cursor discipline

- **Hold after every click:** keep the cursor paused on or just beside the clicked control for `1.5–3.0s` while the viewer reads the resulting state.
- **Persistent cursor:** include waypoints at `t = 0.0` and `t = duration` with constant `opacity: 1` so the pointer never pops in or disappears.
- **Anchored click rings:** render the expanding click ripple at the clicked control's `[x, y]` coordinate rather than the cursor's live position so the ring stays planted when the cursor moves on.
- **Interactive studio tweaking:** run `uv run --with playwright python <skill-dir>/runtime/render.py --dir <project-dir> --serve` after rendering `frames2d/` to scrub live and tune Aperture / Tilt sliders.
