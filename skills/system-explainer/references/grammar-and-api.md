# Episode grammar and Canvas API

## Six retention laws

1. **Open on cause and effect.** Frame 0 shows a live system and a moving camera.
   Within 0.4s, a visible change should raise the question the episode answers.
   Replace static title cards with a short label beside the moving subject.
2. **Keep the camera continuous.** Spring toward a subject in world coordinates.
   Keep zoom in [0.85, 2.0], |dz/dt| <= 0.9/s, |rotation| <= 2.5 deg,
   shake <= 8px, and ||v_pan|| <= 0.18 * W/s for base width W. With `--calm`,
   lock the camera at center and 1x. Keep the causal action visible.
3. **Spotlight one step.** Dim the world around one feathered elliptical cutout.
   Follow the active cause, then its effect. Paint readable labels after dimming.
4. **Rewind from Act 1 into Act 2.** Keep IDs, geometry, seeds, and color meanings
   stable. Reverse the same event ages through the morph seam. Reassemble the
   same hull, replay the same inputs, then change the rule under examination.
5. **Write for silent autoplay.** Use <= 5 simultaneous floating callouts. Count
   headline and callout words together. Prefer short verbs and numbers beside
   their referents. Keep text within 4% safe margins on every side. Check APCA
   against the final pixels after dimming, bloom, and overlays. Target |Lc| >= 60
   for primary and >= 48 for secondary text.
6. **Connect Toy Lab to Live War.** Use `--splice-after <clip.mp4>` for a 0.35s
   cross-dissolve into the corresponding live action. Match framing, resolution,
   60fps, and yuv420p across the seam.

## Episode contract

Put `index.html` one directory below the skill root. Load the four classic
scripts in SKILL.md order. All names below belong to `window.ExplainerEngine`
(`E`). Use seconds, pixels, radians for hull angles, degrees for camera rotation,
and fractions in [0, 1] for progress. A frame must be reproducible after any seek.

The episode owns `window.EXPLAINER_META` and `window.renderFrame(t, w, h)`.
Use a serializable metadata object. The example gives the duration in seconds,
frame rate, theme name, beat names and intervals, and intentional holds. Derive
portrait layout from `h > w`. Draw synchronously to one visible canvas. The
runtime supplies `window.__qaState()`. A minimal live scene follows.

```html
<canvas id="stage"></canvas>
<script>
const E = window.ExplainerEngine, D = E.ProbeDraw;
const canvas = document.getElementById("stage"), ctx = canvas.getContext("2d");
const meta = window.EXPLAINER_META = {
  duration: 4, fps: 60, theme: "probe",
  beats: [{ name: "bid", start: 0, end: 2 }], holds: []
};
const timeline = new E.Timeline(meta);
window.renderFrame = function (t, w, h) {
  if (canvas.width !== w) canvas.width = w;
  if (canvas.height !== h) canvas.height = h;
  E.QARegistry.reset(t, w, h, { inHold: timeline.inHold(t) });
  const target = u => ({ cx: w * (0.5 + 0.06 * Math.sin(u)), cy: h / 2, zoom: 1.02 });
  const cam = E.CameraRig.evaluate(t, w, h, target, {
    initial: { cx: w / 2, cy: h / 2, zoom: 0.94 }, preRollVelocity: { dzdt: 0.2 }
  });
  E.QARegistry.setCamera(cam);
  D.drawVoidGrid(ctx, w, h, cam);
  ctx.save();
  E.CameraRig.applyTransform(ctx, cam, w, h);
  const y = h / 2, x = w * (0.2 + 0.12 * Math.sin(t * 2));
  D.drawAuctionVector(ctx, x, y, w * 0.75, y, "EVAL", { t });
  D.drawFriendlyShip(ctx, x, y, { id: "FRG-1", thruster: 0.9 });
  D.drawHostileShip(ctx, w * 0.75, y);
  ctx.restore();
  D.drawProgressBar(ctx, w, h, t, meta.duration, E.getTheme(meta.theme).cyan, "BID SCAN", h > w);
};
E.mountControls({ duration: meta.duration, onSeek: t => window.renderFrame(t, 1280, 720) });
</script>
```

## Time, math, and controls

- `clamp(x, lo=0, hi=1)`, `lerp(a,b,p)`, `invLerp(a,b,x)` (unbounded, 0 for
  equal endpoints), `smoothstep(p)` or `smoothstep(a,b,x)` (clamped).
- `easeInCubic(p)`, `easeOutCubic(p)`, `easeInOutCubic(p)`, `easeOutBack(p)`.
  Supply normalized progress. Back easing overshoots.
- `mulberry32(seed)` returns a generator of floats in [0,1). `Clock(fps=60)`
  exposes `fps`, `frameToTime(i)`, `timeToFrame(t)` (nearest), and `rng(seed)`.
  Seed each event independently so skipping earlier frames changes no draws.
- `new Spring({stiffness=144,damping=24,mass=1,maxSubstep=1/240,value=0,velocity=0})`
  integrates velocity before position in steps <= 1/240s. `reset(value,velocity)`
  sets state. `step(target,dt)` mutates state and returns the value. For shards,
  `solveAt(targetFn,t,{warmup=2,dt=1/120,initial})` returns `{value,velocity}`
  with no state changes. Initial is a number or state at max(0,t-warmup).
  It defaults to the first target with zero velocity.
- `new Spring2D(opts)` uses the same tuning. `step(tx,ty,dt)` and
  `solveAt(targetFn,t,opts)` return `{x,y,vx,vy}`. Supply a target returning
  `{x,y}` and optional initial state with the same position and optional velocities.
- `new Timeline({duration,beats=[],holds=[]})` takes beats of `{name,start,end}`
  and holds of `{start,end}` or `[start,end]`. Intervals exclude the end.
  `beatProgress(t,name)` clamps to [0,1]. `inBeat(t,name)` and `inHold(t)`
  return booleans. `holdBreath(t,amp=0.005,freq=0.6)` returns a scale multiplier
  centered on 1 during holds and exactly 1 outside.
- `getQueryParams()` returns URLSearchParams. `isCalmMode()` reads `?calm=1`
  and `isHeadlessMode()` reads `?headless=1`. Headless skips
  `mountControls({duration,jumps,onSeek})`. Preview calls `onSeek(0)`, then
  binds optional `#playBtn`, `#scrubber`, `#timeReadout`, and `[data-jump]`.
  Use seconds or a key in the `jumps` map for each jump.

## Camera and optical layers

- `CameraRig.evaluate(t,w,h,targetAt,opts)` returns
  `{cx,cy,zoom,rotDeg,shakeX,shakeY,shakePx,vx,vy,dzdt}`. Supply a pure
  `targetAt(tau)` returning `{cx,cy,zoom,rotDeg}` in `baseW,baseH` (default w,h).
  Options include `initial` pose, `preRollVelocity:{vx,vy,dzdt}`, `stiffness`,
  `damping`, `hitTimes`, `shake`, and `calm`. The initial pose is held until
  zero. For a negative-time track, omit initial and set `allowNegativeTime:true`
  for `warmup` seconds (default 2). Keep the track cheap. Evaluation replays
  the prefix before the last two seconds to preserve long speed-limited pans.
- `impactShake(t,hitTimes,{amp=6,freq=18,decay=0.12})` returns `{x,y,mag}`.
  `applyTransform(ctx,state,baseW,baseH)` appends the world transform.
  `worldToScreen(wx,wy,state,baseW,baseH)` returns matching `{x,y}` in base
  units. Apply any outer scale separately. These three functions also live on
  `CameraRig`. Its methods work on an instance as well.
- `Spotlight.draw(ctx,w,h,{active,cx,cy,rx,ry},{dimAlpha=0.62,feather=0.32})`
  draws and records one screen-space ellipse. Alpha clamps to [0,0.72].
  Missing or inactive focus and alpha <= 0.01 disable dimming.
- Use `new BloomAndOptics()` for each independent glow buffer.
  `prepareGlow(w,h)` clears and returns `{canvas,ctx,scale:0.5}`. Apply the
  same camera transform to both contexts inside save/restore pairs.
  `compositeGlow(mainCtx,w,h,{blurPx=10,intensity=0.85})` adds the upscaled
  result. Finish world rendering with `drawVignette(ctx,w,h,strength=0.36)`
  and `drawGrain(ctx,w,h,t,{alpha=0.02,seed=1337})`. Keep grain subtle.
- `new ParticlePool(capacity=256)` preallocates seeded samples. Both optics
  and particle methods also work directly on their classes with shared buffers.
  Use null for an unused glowCtx. Age is time since the event.
  - `drawBurst(ctx,glowCtx,x,y,age,opts)` accepts seed, count, speed (px/s),
    angle, spread (radians), color, size, duration, and rewind (1 at origin).
  - `drawShockRing(ctx,glowCtx,x,y,age,opts)` takes radius, width, color, duration.
  - `drawRibbonTrail(ctx,glowCtx,x0,y0,x1,y1,progress,opts)` takes width,
    tailLen (px), color, headColor, and isRail.

## Themes and ProbeDraw

`Themes` contains frozen `probe`, `pattern`, and `minimal` maps. `getTheme(name)`
defaults to Probe. Pattern uses parchment for the background and ink for text.
Probe uses ink for space and panelBg for cards. Use bright, cyan, yellow, or
amber for primary labels. Both soft and textRed measure about |Lc| 51 on
panelBg, so reserve them for secondary text. Use red, orderRed, or focusRed
for marks. Probe uses square corners, 1px line borders, 3px accent
bars, registration crosses, mono for data, and head for headlines.

Call the following on `E.ProbeDraw`. Each signature starts with `ctx`, omitted
below. Options are optional. Set `opts.theme` to a palette or name, `t` to
episode time for pulses and dashes, and `glowCtx` for luminous effects.
Text registers automatically. Reserve `register:false` for duplicate passes.

| Method after ctx | Placement and options |
| --- | --- |
| `drawRegistration(x,y,col,r)` | Centered plus tick. |
| `drawVoidGrid(w,h,cam,opts)` | Screen backdrop, pan parallax, grid step in px. |
| `drawCadPanel(x,y,w,h,accentColor,opts)` | Top left. Optional bg, border, ticks. |
| `drawBrackets(cx,cy,w,h,arm,col,width)` | Centered L corners. |
| `drawSectorBadge(x,y,h,code,opts)` | Top left. Optional w and fontPx. Returns width. |
| `drawSharpTag(cx,cy,text,accent,textCol,fontPx,opts)` | Centered callout, optional maxW. Returns {x,y,w,h}. |
| `drawFriendlyShip(x,y,opts)` | cls FRG or ESC, size, angle, recoil in px, hpFrac, thruster, id, fontPx, deadFrac, reassemble. ID sits above right. |
| `drawHostileShip(x,y,opts)` | size, angle, reticle, shatterP. Reverse from 1 to 0 to reassemble. |
| `drawAuctionVector(x0,y0,x1,y1,mode,opts)` | progress, width, tag, tagAt threshold, tagAccent, tagTextCol, fontPx, absolute tagPos or midpoint tagOffset as {x,y}. |
| `drawCommittedBar(x,y,w,h,hpFrac,committedFrac,capMult,statusText,opts)` | HP and commitment in units of full HP. White cap tick. Set saturated for flash and inside for inline status. |
| `drawEnemyCard(en,opts)` | en has x,y,w,h,name,cls,hpFrac,committedFrac,capMult,statusText,statusColor,saturated. Override geometry or saturated in opts. Status goes below the bar. |
| `drawShot(x0,y0,x1,y1,progress,isRail,color,opts)` | Ribbon options plus recoil in px. |
| `drawExplosion(x,y,age,scale,col,opts)` | Ring and burst options. Set burst to false for ring only. |
| `drawCursorClick(x,y,age,label,opts)` | Click brackets with optional tag, duration and fontPx. |
| `drawTopBarAndToasts(w,h,portrait,modeSpec,kpis,toasts,opts)` | modeSpec and toasts use strings or {text,accent,color}. Each KPI is a string or {label,value,accent,color} registered once. Portrait uses three rows. |
| `drawComparisonCard(cx,cy,w,h,title,rows,footer,opts)` | Centered headline, rows of {label,value,accent,color}, footer. Both cards and top bars accept code for SIM-01. |
| `drawRewindOverlay(w,h,p,label,opts)` | Sweep and badge at optional y. Default label is "<< REWIND // 0.38MS AUCTION". |
| `drawProgressBar(w,h,t,duration,color,footerLabel,portrait)` | Bottom track with optional footer inside safe margins. |

Vector modes preserve meaning through rewind. `PRIMARY` is solid order red,
`SPILLOVER` dashed spill red, `FOCUS_LOCK` solid focus red with two pulsing
rings, and `EVAL` a dashed cyan scan.

## QA contract

Call `QARegistry.reset(t,w,h,{calm,inHold})` once before any drawing.
Call `setCamera(cam)` for the actual camera and `setSpotlight(spot)` for a
custom spotlight. The built-in spotlight records itself. For custom text,
call `registerBox(ctx,box)` or `registerText(ctx,text,x,y,w,h,opts)` while
the drawing transform and alpha are active. Use local top-left bounds.
Options are role, fontPx (defaults to the canvas font), checkCollision
(default true), contrastTier (primary or secondary), and fg (foreground CSS
color). Register one compound KPI as one label, e.g. `OVERKILL 68%`.

`window.__qaState()` returns `QARegistry.snapshot()` with this shape.

```js
{
  t, w, h, calm, inHold,
  camera: { cx, cy, zoom, rotDeg, shakePx, vx, vy, dzdt },
  spotlight: { active, cx, cy, rx, ry, dimAlpha },
  wordCount, calloutCount,
  boxes: [{ text, x, y, w, h, role, fontPx, checkCollision, contrastTier, fg }]
}
```

Bounds enclose all four transformed corners, including offscreen extents.
Font size includes transform scale. Empty text and global alpha below 0.12
are ignored. Only `callout` and `headline` contribute words. Each `callout`
adds one to calloutCount. Use `label` for HUD data and callsigns.
