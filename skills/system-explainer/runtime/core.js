(function () {
  "use strict";
  const E = window.ExplainerEngine = window.ExplainerEngine || {};
  const clamp = (x, lo = 0, hi = 1) => Math.max(lo, Math.min(hi, x));
  const lerp = (a, b, p) => a + (b - a) * p;
  const invLerp = (a, b, x) => a === b ? 0 : (x - a) / (b - a);
  function smoothstep(a, b, x) {
    const u = clamp(x === undefined ? a : invLerp(a, b, x));
    return u * u * (3 - 2 * u);
  }
  const easeInCubic = u => u ** 3;
  const easeOutCubic = u => 1 - (1 - u) ** 3;
  const easeInOutCubic = u => u < 0.5 ? 4 * u ** 3 : 1 - 4 * (1 - u) ** 3;
  const easeOutBack = u => 1 + 2.70158 * (u - 1) ** 3 + 1.70158 * (u - 1) ** 2;

  function mulberry32(seed) {
    return () => {
      seed = (seed + 0x6d2b79f5) | 0;
      let z = Math.imul(seed ^ (seed >>> 15), 1 | seed);
      z ^= z + Math.imul(z ^ (z >>> 7), 61 | z);
      return ((z ^ (z >>> 14)) >>> 0) / 4294967296;
    };
  }
  function Clock(fps = 60) {
    return { fps, frameToTime: i => i / fps, timeToFrame: t => Math.round(t * fps), rng: mulberry32 };
  }

  class Spring {
    constructor({ stiffness = 144, damping = 24, mass = 1, maxSubstep = 1 / 240,
                  value = 0, velocity = 0 } = {}) {
      this.k = stiffness / mass;
      this.c = damping / mass;
      this.maxSubstep = maxSubstep > 0 ? Math.min(maxSubstep, 1 / 240) : 1 / 240;
      this.reset(value, velocity);
    }
    reset(value = 0, velocity = 0) {
      this.value = value;
      this.velocity = velocity;
    }
    step(target, dt) {
      const n = Math.max(1, Math.ceil(dt / this.maxSubstep));
      const h = Math.max(0, dt) / n;
      for (let i = 0; i < n; i++) {
        this.velocity += (this.k * (target - this.value) - this.c * this.velocity) * h;
        this.value += this.velocity * h;
      }
      return this.value;
    }
    solveAt(targetFn, t, { warmup = 2, dt = 1 / 120, initial } = {}) {
      const start = Math.max(0, t - warmup);
      const s = new Spring({ stiffness: this.k, damping: this.c, maxSubstep: this.maxSubstep });
      const value = typeof initial === "number" ? initial : initial?.value;
      s.reset(value ?? targetFn(start), initial?.velocity ?? 0);
      if (start >= t) return { value: s.value, velocity: s.velocity };
      const n = Math.ceil((t - start) / (dt > 0 ? dt : 1 / 120));
      const h = (t - start) / n;
      for (let i = 1; i <= n; i++) s.step(targetFn(start + i * h), h);
      return { value: s.value, velocity: s.velocity };
    }
  }

  class Spring2D {
    constructor(opts = {}) {
      this.x = new Spring(opts);
      this.y = new Spring(opts);
    }
    step(tx, ty, dt) {
      const x = this.x.step(tx, dt), y = this.y.step(ty, dt);
      return { x, y, vx: this.x.velocity, vy: this.y.velocity };
    }
    solveAt(targetFn, t, opts = {}) {
      const axis = key => {
        const v = opts.initial;
        const initial = v && { value: v[key], velocity: v["v" + key] };
        return this[key].solveAt(u => targetFn(u)[key], t, { ...opts, initial });
      };
      const x = axis("x"), y = axis("y");
      return { x: x.value, y: y.value, vx: x.velocity, vy: y.velocity };
    }
  }

  const contains = (b, t) => t >= b.start && t < b.end;
  class Timeline {
    constructor({ duration, beats = [], holds = [] }) {
      this.duration = duration;
      this.beats = new Map(beats.map(b => [b.name, b]));
      this.holds = holds.map(b => Array.isArray(b) ? { start: b[0], end: b[1] } : b);
    }
    beatProgress(t, name) {
      const b = this.beats.get(name);
      return b ? clamp(invLerp(b.start, b.end, t)) : 0;
    }
    inBeat(t, name) {
      return this.beats.has(name) && contains(this.beats.get(name), t);
    }
    inHold(t) { return this.holds.some(b => contains(b, t)); }
    holdBreath(t, amp = 0.005, freq = 0.6) {
      const b = this.holds.find(b => contains(b, t));
      if (!b) return 1;
      const fade = smoothstep(0, 0.25, Math.min(t - b.start, b.end - t));
      return 1 + amp * fade * Math.sin(2 * Math.PI * freq * (t - b.start));
    }
  }

  const getQueryParams = () => new URLSearchParams(window.location?.search || "");
  const flag = name => {
    if (!window.location?.search) return false;
    const v = getQueryParams().get(name);
    return v !== null && v !== "0" && v !== "false";
  };
  const isCalmMode = () => flag("calm");
  const isHeadlessMode = () => flag("headless");
  function mountControls({ duration, jumps = {}, onSeek }) {
    if (isHeadlessMode()) return;
    const play = document.querySelector("#playBtn");
    const slider = document.querySelector("#scrubber");
    const readout = document.querySelector("#timeReadout");
    let time = 0, last = 0, request = null;
    function seek(t) {
      time = clamp(t, 0, duration);
      if (slider) slider.value = time;
      if (readout) readout.textContent = time.toFixed(2) + " / " + duration.toFixed(2);
      onSeek(time);
    }
    function tick(now) {
      seek(time + Math.max(0, now - last) / 1000);
      last = now;
      if (time < duration) request = requestAnimationFrame(tick);
      else pause();
    }
    function pause() {
      cancelAnimationFrame(request);
      request = null;
      if (play) play.textContent = "Play";
    }
    play?.addEventListener("click", () => {
      if (request !== null) return pause();
      if (time >= duration) seek(0);
      play.textContent = "Pause";
      last = performance.now();
      request = requestAnimationFrame(tick);
    });
    if (slider) {
      Object.assign(slider, { min: 0, max: duration, step: "any" });
      slider.addEventListener("input", () => seek(+slider.value));
    }
    for (const el of document.querySelectorAll("[data-jump]")) {
      const key = el.dataset.jump;
      const t = Number(jumps[key] ?? key);
      if (Number.isFinite(t)) el.addEventListener("click", () => seek(t));
    }
    seek(0);
  }

  let frame;
  const QARegistry = {
    reset(t, w, h, { calm = isCalmMode(), inHold = false } = {}) {
      frame = { t, w, h, calm, inHold, boxes: [], wordCount: 0, calloutCount: 0,
        camera: { cx: w / 2, cy: h / 2, zoom: 1, rotDeg: 0, shakePx: 0, vx: 0, vy: 0, dzdt: 0 },
        spotlight: { active: false, cx: 0, cy: 0, rx: 0, ry: 0, dimAlpha: 0 } };
    },
    setCamera(cam) {
      for (const k of Object.keys(frame.camera)) frame.camera[k] = cam[k] ?? frame.camera[k];
    },
    setSpotlight(spot) { Object.assign(frame.spotlight, spot); },
    registerBox(ctx, box) {
      const text = String(box.text ?? "").trim();
      if (!text || ctx.globalAlpha < 0.12) return;
      const { x, y, w, h, role = "label", contrastTier = "primary" } = box;
      const m = ctx.getTransform();
      // The two transformed edges span all four corners, including reflected axes.
      const dx = m.a * w, dy = m.b * w, ex = m.c * h, ey = m.d * h;
      const px = m.a * x + m.c * y + m.e, py = m.b * x + m.d * y + m.f;
      const font = box.fontPx ?? Number(/([\d.]+)px/.exec(ctx.font)?.[1] ?? 10);
      frame.boxes.push({ text, role, contrastTier, fg: box.fg ?? ctx.fillStyle,
        x: Math.min(px, px + dx, px + ex, px + dx + ex),
        y: Math.min(py, py + dy, py + ey, py + dy + ey),
        w: Math.abs(dx) + Math.abs(ex), h: Math.abs(dy) + Math.abs(ey),
        fontPx: font * Math.hypot(m.a, m.b), checkCollision: box.checkCollision !== false });
      if (role === "callout") frame.calloutCount++;
      if (role === "callout" || role === "headline") frame.wordCount += text.split(/\s+/).length;
    },
    registerText(ctx, text, x, y, w, h, opts = {}) {
      QARegistry.registerBox(ctx, { ...opts, text, x, y, w, h });
    },
    snapshot() {
      return { ...frame, camera: { ...frame.camera }, spotlight: { ...frame.spotlight },
        boxes: frame.boxes.map(b => ({ ...b })) };
    }
  };
  QARegistry.reset(0, 0, 0, { calm: false });
  Object.assign(E, { clamp, lerp, invLerp, smoothstep, easeInCubic, easeOutCubic, easeInOutCubic,
    easeOutBack, mulberry32, Clock, Spring, Spring2D, Timeline, getQueryParams, isCalmMode,
    isHeadlessMode, mountControls, QARegistry });
  window.__qaState = () => window.ExplainerEngine.QARegistry.snapshot();
})();
