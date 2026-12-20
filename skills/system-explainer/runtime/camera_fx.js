(function () {
  "use strict";
  const E = window.ExplainerEngine;
  const { clamp, lerp, mulberry32, smoothstep } = E;
  const TAU = 2 * Math.PI;
  // Leave a few ulps for rounding when the two components are recombined.
  const limit = (x, y, max) => Math.min(1, max * (1 - 4 * Number.EPSILON) / (Math.hypot(x, y) || 1));

  function impactShake(t, hitTimes = [], { amp = 6, freq = 18, decay = 0.12 } = {}) {
    let x = 0, y = 0;
    for (const hit of hitTimes) {
      const age = t - hit;
      if (age < 0) continue;
      const a = amp * Math.exp(-age / Math.max(0.001, decay));
      const phase = TAU * freq * age;
      x += a * Math.cos(phase);
      y += a * Math.sin(phase * 1.31 + 0.7);
    }
    const scale = limit(x, y, 8);
    return { x: x * scale, y: y * scale, mag: Math.hypot(x * scale, y * scale) };
  }

  function evaluate(t, w, h, targetAt, opts = {}) {
    const { baseW = w, baseH = h, stiffness = 144, damping = 24, warmup = 2 } = opts;
    const mx = baseW / 2, my = baseH / 2;
    if (opts.calm || E.isCalmMode()) {
      return { cx: mx, cy: my, zoom: 1, rotDeg: 0, shakeX: 0, shakeY: 0,
        shakePx: 0, vx: 0, vy: 0, dzdt: 0 };
    }
    // Before zero the initial pose is held at rest unless the track supplies pre-roll.
    // Replay the prefix before the final warmup window too: a capped pan can take
    // longer than two seconds. Dropping that prefix would teleport at a camera cut.
    const start = opts.allowNegativeTime && !opts.initial ? -warmup : 0;
    const pose = opts.initial || targetAt(start);
    const v = opts.preRollVelocity || {};
    const maxSpeed = 0.18 * baseW;
    let cx = pose.cx ?? mx, cy = pose.cy ?? my;
    let zoom = clamp(pose.zoom ?? 1, 0.85, 2), rotDeg = clamp(pose.rotDeg ?? 0, -2.5, 2.5);
    let vx = v.vx ?? 0, vy = v.vy ?? 0, dzdt = clamp(v.dzdt ?? 0, -0.9, 0.9), vr = 0;
    const scale = limit(vx, vy, maxSpeed);
    vx *= scale;
    vy *= scale;
    const count = Math.ceil((t - start) * 240);
    for (let i = 1; i <= count; i++) {
      const tau = Math.min(t, start + i / 240);
      const dt = Math.min(1 / 240, tau - (start + (i - 1) / 240));
      const goal = targetAt(tau);
      vx += (stiffness * ((goal.cx ?? mx) - cx) - damping * vx) * dt;
      vy += (stiffness * ((goal.cy ?? my) - cy) - damping * vy) * dt;
      const factor = limit(vx, vy, maxSpeed);
      vx *= factor;
      vy *= factor;
      cx += vx * dt;
      cy += vy * dt;
      const z = clamp(goal.zoom ?? 1, 0.85, 2);
      dzdt = clamp(dzdt + (stiffness * (z - zoom) - damping * dzdt) * dt, -0.9, 0.9);
      zoom = clamp(zoom + dzdt * dt, 0.85, 2);
      if ((zoom === 2 && dzdt > 0) || (zoom === 0.85 && dzdt < 0)) dzdt = 0;
      const r = clamp(goal.rotDeg ?? 0, -2.5, 2.5);
      vr += (stiffness * (r - rotDeg) - damping * vr) * dt;
      rotDeg = clamp(rotDeg + vr * dt, -2.5, 2.5);
    }
    const shake = impactShake(t, opts.hitTimes, opts.shake);
    return { cx, cy, zoom, rotDeg, shakeX: shake.x, shakeY: shake.y, shakePx: shake.mag, vx, vy, dzdt };
  }
  function applyTransform(ctx, s, baseW, baseH) {
    ctx.translate(baseW / 2 + s.shakeX, baseH / 2 + s.shakeY);
    ctx.rotate(s.rotDeg * Math.PI / 180);
    ctx.scale(s.zoom, s.zoom);
    ctx.translate(-s.cx, -s.cy);
  }
  function worldToScreen(wx, wy, s, baseW, baseH) {
    const a = s.rotDeg * Math.PI / 180, x = wx - s.cx, y = wy - s.cy;
    return {
      x: baseW / 2 + s.shakeX + s.zoom * (x * Math.cos(a) - y * Math.sin(a)),
      y: baseH / 2 + s.shakeY + s.zoom * (x * Math.sin(a) + y * Math.cos(a))
    };
  }
  class CameraRig {}
  Object.assign(CameraRig.prototype, { evaluate, impactShake, applyTransform, worldToScreen });
  Object.assign(CameraRig, CameraRig.prototype);

  class Spotlight {
    draw(ctx, w, h, focus, opts = {}) {
      const dimAlpha = clamp(opts.dimAlpha ?? focus?.dimAlpha ?? 0.62, 0, 0.72);
      if (!focus?.active || dimAlpha <= 0.01) {
        E.QARegistry.setSpotlight({ active: false, dimAlpha: 0 });
        return;
      }
      const { cx, cy, rx, ry = rx } = focus;
      const feather = clamp(opts.feather ?? 0.32, 0.01, 1);
      E.QARegistry.setSpotlight({ active: true, cx, cy, rx, ry, dimAlpha });
      ctx.save();
      ctx.translate(cx, cy);
      ctx.scale(rx, ry);
      const grad = ctx.createRadialGradient(0, 0, 0, 0, 0, 1);
      grad.addColorStop(1 - feather, "rgba(0,0,0,0)");
      grad.addColorStop(1, "#000");
      ctx.globalAlpha *= dimAlpha;
      ctx.fillStyle = grad;
      ctx.fillRect(-cx / rx, -cy / ry, w / rx, h / ry);
      ctx.restore();
    }
  }
  Spotlight.draw = Spotlight.prototype.draw;

  class BloomAndOptics {
    prepareGlow(w, h) {
      const canvas = this._glowCanvas ||= document.createElement("canvas");
      if (canvas.width !== Math.ceil(w / 2)) canvas.width = Math.ceil(w / 2);
      if (canvas.height !== Math.ceil(h / 2)) canvas.height = Math.ceil(h / 2);
      const ctx = canvas.getContext("2d");
      ctx.setTransform(0.5, 0, 0, 0.5, 0, 0);
      ctx.clearRect(0, 0, canvas.width * 2, canvas.height * 2);
      return { canvas, ctx, scale: 0.5 };
    }
    compositeGlow(ctx, w, h, { blurPx = 10, intensity = 0.85 } = {}) {
      if (!this._glowCanvas) return;
      ctx.save();
      ctx.globalCompositeOperation = "lighter";
      ctx.globalAlpha = clamp(intensity);
      if ("filter" in ctx) {
        ctx.filter = "blur(" + blurPx + "px)";
        ctx.drawImage(this._glowCanvas, 0, 0, w, h);
      } else {
        ctx.globalAlpha *= 0.5;
        const d = blurPx / 5;
        ctx.drawImage(this._glowCanvas, -d, -d, w + 2 * d, h + 2 * d);
        ctx.drawImage(this._glowCanvas, d, d, w - 2 * d, h - 2 * d);
      }
      ctx.restore();
    }
    drawVignette(ctx, w, h, strength = 0.36) {
      ctx.save();
      ctx.translate(w / 2, h / 2);
      ctx.scale(w, h);
      const g = ctx.createRadialGradient(0, 0, 0.24, 0, 0, 0.71);
      g.addColorStop(0, "rgba(0,0,0,0)");
      g.addColorStop(1, "#000");
      ctx.fillStyle = g;
      ctx.globalAlpha *= clamp(strength);
      ctx.fillRect(-0.5, -0.5, 1, 1);
      ctx.restore();
    }
    drawGrain(ctx, w, h, t, { alpha = 0.02, seed = 1337 } = {}) {
      const tile = this._tile ||= document.createElement("canvas");
      if (seed !== this._seed) {
        tile.width = tile.height = 128;
        const c = tile.getContext("2d"), img = c.createImageData(128, 128);
        const random = mulberry32(seed);
        for (let i = 0; i < img.data.length; i += 4) {
          img.data[i] = img.data[i + 1] = img.data[i + 2] = random() * 255;
          img.data[i + 3] = 255;
        }
        c.putImageData(img, 0, 0);
        this._seed = seed;
        this._grain = ctx.createPattern(tile, "repeat");
      }
      const shift = mulberry32(seed + Math.round(t * 60));
      const x = Math.floor(shift() * 128), y = Math.floor(shift() * 128);
      ctx.save();
      ctx.translate(-x, -y);
      ctx.globalAlpha *= clamp(alpha);
      ctx.fillStyle = this._grain;
      ctx.fillRect(x, y, w, h);
      ctx.restore();
    }
  }

  const defaults = Object.freeze({});
  class ParticlePool {
    constructor(capacity = 256) {
      this.samples = new Float32Array(4 * capacity);
      const random = mulberry32(91);
      for (let i = 0; i < this.samples.length; i++) this.samples[i] = random();
    }
    drawBurst(ctx, glowCtx, x, y, age, opts = defaults) {
      const { duration = 0.7, color = "#ffb456", speed = 180, spread = TAU, size = 3,
        rewind = 0, seed = 0, count = 32, angle = 0 } = opts;
      if (age < 0 || age > duration) return;
      const u = age / duration * (1 - smoothstep(rewind));
      const d = speed * duration * (u - 0.45 * u * u);
      const buf = this.samples, n = Math.min(count, buf.length / 4);
      for (let pass = 0; pass < (glowCtx ? 2 : 1); pass++) {
        const c = pass ? glowCtx : ctx;
        c.save();
        c.fillStyle = color;
        c.globalAlpha *= (1 - u * u) * (pass ? 0.65 : 1);
        for (let i = 0; i < n; i++) {
          const j = ((i + (seed >>> 0)) % (buf.length / 4)) * 4;
          const a = angle + spread * (buf[j] - 0.5) + (spread === TAU ? seed * 2.4 : 0);
          const r = d * (0.3 + buf[j + 1]), s = size * (0.4 + buf[j + 2]);
          c.save();
          c.translate(x + r * Math.cos(a), y + r * Math.sin(a));
          c.rotate(a + (i % 3 ? 0 : u * buf[j + 3] * 9));
          c.beginPath();
          c.moveTo(s, 0);
          c.lineTo(-s * (i % 3 ? 4 : 1), -s * 0.5);
          c.lineTo(-s, s * 0.5);
          c.fill();
          c.restore();
        }
        c.restore();
      }
    }
    drawShockRing(ctx, glowCtx, x, y, age, opts = defaults) {
      const { duration = 0.45, color = "#ffb456", radius = 90, width = 3 } = opts;
      if (age < 0 || age >= duration) return;
      const u = age / duration;
      for (let pass = 0; pass < (glowCtx ? 2 : 1); pass++) {
        const c = pass ? glowCtx : ctx;
        c.save();
        c.globalAlpha *= (1 - u) ** 2;
        c.strokeStyle = c.fillStyle = color;
        c.lineWidth = width * (pass ? 3 : 1);
        c.beginPath();
        c.arc(x, y, radius * E.easeOutCubic(u), 0, TAU);
        c.stroke();
        c.globalAlpha *= 0.26;
        c.fill();
        c.restore();
      }
    }
    drawRibbonTrail(ctx, glowCtx, x0, y0, x1, y1, progress, opts = defaults) {
      const { isRail, width = isRail ? 5 : 3, tailLen = isRail ? 260 : 96,
        color = "#6ddbf1", headColor = "#fff" } = opts;
      const dx = x1 - x0, dy = y1 - y0, p = clamp(progress);
      const len = Math.min(tailLen, Math.hypot(dx, dy) * p);
      for (let pass = 0; pass < (glowCtx ? 2 : 1); pass++) {
        const c = pass ? glowCtx : ctx, a = c.globalAlpha;
        c.save();
        c.translate(lerp(x0, x1, p), lerp(y0, y1, p));
        c.rotate(Math.atan2(dy, dx));
        c.fillStyle = color;
        for (let i = 0; i < 12; i++) {
          const f = 1 - i / 12, thick = width * f * (pass ? 3 : 1);
          c.globalAlpha = a * f;
          c.fillRect(-len * (i + 1) / 12, -thick / 2, len / 12 + 0.5, thick);
        }
        c.globalAlpha = a;
        c.fillStyle = headColor;
        c.beginPath();
        c.arc(0, 0, width, 0, TAU);
        c.fill();
        c.restore();
      }
    }
  }

  // Class-level calls share one allocation. Instances isolate independent canvases.
  for (const Type of [ParticlePool, BloomAndOptics]) {
    const shared = new Type();
    for (const key of Object.getOwnPropertyNames(Type.prototype)) {
      if (key !== "constructor") Type[key] = shared[key].bind(shared);
    }
  }
  Object.assign(E, { CameraRig, impactShake, applyTransform, worldToScreen, Spotlight, BloomAndOptics, ParticlePool });
})();
