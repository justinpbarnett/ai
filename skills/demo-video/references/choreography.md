# Choreography & `scene.json` Reference

Consult when authoring `scene.json` and camera/cursor timing for `runtime/studio.html` and `runtime/render.py`.

## `scene.json` schema

```json
{
  "theme": "light",
  "duration": 24.0,
  "fps": 30,
  "fov": 34,
  "output": "feature-announcement.mp4",
  "asset_roots": [
    "/fonts=~/dev/passion/factory/web/public/fonts",
    "/pcc-icon.png=~/dev/passion/factory/web/public/pcc-icon.png"
  ],
  "tints": [
    { "t": 0.0,  "color": "#dbeafe" },
    { "t": 5.0,  "color": "#fef3c7" },
    { "t": 13.0, "color": "#ede9fe" },
    { "t": 17.5, "color": "#dcfce7" }
  ],
  "chapters": [
    { "end": 4.6,  "color": "#38bdf8", "tag": "PTP-19687", "text": "Cohesive Layout & Collapsing Filters" },
    { "end": 9.6,  "color": "#f59e0b", "tag": "PTP-20317", "text": "Staff Anniversaries · Current-Month Highlighting" }
  ],
  "keyframes": [
    { "t": 0.0,  "cam": [-2.4, 0.90, 16.4], "look": [0.0, 0.0, 0.0],  "aperture": 0.35 },
    { "t": 5.8,  "cam": [ 2.6, 0.25, 11.4], "look": [1.6, -0.55, 0.0], "aperture": 0.78 },
    { "t": 24.0, "cam": [ 1.6, 0.80, 16.4], "look": [0.0, 0.0, 0.0],  "aperture": 0.34 }
  ]
}
```

- `theme`: `"dark"` (obsidian studio, glowing rim bezel, OLED black curve) or `"light"` (alabaster gallery cyclorama, brushed silver bezel, floating drop shadow).
- `asset_roots`: optional read-only static mounts `prefix=path` (avoids duplicating licensed fonts/logos).
- `chapters`: optional screen-space lower-third callouts with progress dots; omit for pure uncaptioned promo clips.
- `preview_times`: optional array of timestamps (seconds) overriding automatic per-chapter `--preview` sampling.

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
| Hero macro | `5.0–6.5` | `1.5–2.8` | `1.20–1.50` | Short 6–10s hype clips tracking a single animated strip/widget |

## Pacing & cursor discipline

- **Hold after every click:** keep the cursor paused on or just beside the clicked control for `1.5–3.0s` while the viewer reads the resulting state.
- **Persistent cursor:** include waypoints at `t = 0.0` and `t = duration` with constant `opacity: 1` so the pointer never pops in or disappears.
- **Anchored click rings:** render the expanding click ripple at the clicked control's `[x, y]` coordinate rather than the cursor's live position so the ring stays planted when the cursor moves on.
- **Interactive studio tweaking:** run `uv run --with playwright python <skill-dir>/runtime/render.py --dir <project-dir> --serve` after rendering `frames2d/` to scrub live and tune Aperture / Tilt sliders.
