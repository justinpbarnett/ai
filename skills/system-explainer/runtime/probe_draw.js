(function () {
  "use strict";
  const E = window.ExplainerEngine;
  const { clamp, lerp, QARegistry: qa, ParticlePool: fx } = E;
  const probe = E.Themes.probe;
  const theme = o => typeof o.theme === "string" ? E.getTheme(o.theme) : o.theme || probe;
  const pulse = t => 0.5 + 0.5 * Math.cos(12 * (t || 0));
  const TAU = 2 * Math.PI;

  function line(c, x, y, x1, y1, color, width = 1) {
    c.strokeStyle = color;
    c.lineWidth = width;
    c.beginPath();
    c.moveTo(x, y);
    c.lineTo(x1, y1);
    c.stroke();
  }
  function ring(c, x, y, r, color, width = 1) {
    c.strokeStyle = color;
    c.lineWidth = width;
    c.beginPath();
    c.arc(x, y, r, 0, TAU);
    c.stroke();
  }
  function hull(c, points, fill, stroke) {
    c.beginPath();
    for (let i = 0; i < points.length; i += 2) c.lineTo(points[i], points[i + 1]);
    c.closePath();
    c.fillStyle = fill;
    c.fill();
    if (stroke) {
      c.strokeStyle = stroke;
      c.lineWidth = 1.5;
      c.stroke();
    }
  }
  const font = (px, family) => "700 " + px + "px " + family;
  function measure(c, text, px, family) {
    c.save();
    c.font = font(px, family);
    const w = c.measureText(text).width;
    c.restore();
    return Math.ceil(w);
  }
  // Use the same anchor, fit width and transform for painting and QA.
  function label(c, text, x, y, px, fg, o, maxW = Infinity, align = "left", family = theme(o).mono) {
    if (text == null || text === "" || maxW <= 0) return;
    c.save();
    c.font = font(px, family);
    c.textAlign = "left";
    c.textBaseline = "alphabetic";
    const m = c.measureText(text), w = Math.min(maxW, m.width);
    const left = x - w * (align === "left" ? 0 : align === "right" ? 1 : 0.5);
    const baseline = y + (m.actualBoundingBoxAscent - m.actualBoundingBoxDescent) / 2;
    c.fillStyle = fg;
    c.fillText(text, left, baseline, w);
    if (o.register !== false) {
      const p = theme(o);
      const secondary = fg === p.soft || fg === probe.textRed;
      qa.registerText(c, text, left, y - px / 2, w, px, { fg, fontPx: px,
        role: o.role || "label", checkCollision: o.checkCollision,
        contrastTier: o.contrastTier || (secondary ? "secondary" : "primary") });
    }
    c.restore();
  }

  function drawRegistration(c, x, y, col = probe.gridTick, r = 4) {
    c.save();
    line(c, x - r, y, x + r, y, col);
    line(c, x, y - r, x, y + r, col);
    c.restore();
  }
  function drawVoidGrid(c, w, h, cam = {}, o = {}) {
    const p = theme(o), step = Math.max(24, o.step ?? 96);
    const x = w / 2 - ((cam.cx ?? w / 2) - w / 2) * 0.18;
    const y = h / 2 - ((cam.cy ?? h / 2) - h / 2) * 0.18;
    c.save();
    c.fillStyle = p.parchment || p.ink;
    c.fillRect(0, 0, w, h);
    for (let i = x % step; i < w; i += step) {
      line(c, i, 0, i, h, p.gridLine);
      for (let j = y % step; j < h; j += step) drawRegistration(c, i, j, p.gridTick, 3);
    }
    for (let j = y % step; j < h; j += step) line(c, 0, j, w, j, p.gridLine);
    for (let r = step * 1.5; r < Math.hypot(w, h); r += step * 1.5) ring(c, x, y, r, p.rangeArc);
    c.setLineDash([12, 8, 2, 8]);
    line(c, x, 0, x, h, p.gridTick);
    line(c, 0, y, w, y, p.gridTick);
    c.restore();
  }
  function drawCadPanel(c, x, y, w, h, accentColor, o = {}) {
    const p = theme(o);
    c.save();
    c.fillStyle = o.bg || p.panelBg;
    c.fillRect(x, y, w, h);
    c.lineWidth = 1;
    c.strokeStyle = o.border || p.line;
    c.strokeRect(x + 0.5, y + 0.5, w - 1, h - 1);
    if (accentColor) {
      c.fillStyle = accentColor;
      c.fillRect(x, y, 3, h);
    }
    if (o.ticks) {
      for (const dx of [0, w]) for (const dy of [0, h]) drawRegistration(c, x + dx, y + dy, p.soft);
    }
    c.restore();
  }
  function drawBrackets(c, cx, cy, w, h, arm = 8, col = probe.selected, width = 2, halo = probe.ink) {
    const strokeSet = halo ? [[halo, width + 2], [col, width]] : [[col, width]];
    for (const [stroke, lw] of strokeSet) {
      c.save();
      c.lineWidth = lw;
      c.strokeStyle = stroke;
      c.beginPath();
      for (const sx of [-1, 1]) for (const sy of [-1, 1]) {
        const x = cx + sx * w / 2, y = cy + sy * h / 2;
        c.moveTo(x - sx * arm, y);
        c.lineTo(x, y);
        c.lineTo(x, y - sy * arm);
      }
      c.stroke();
      c.restore();
    }
  }
  function drawSectorBadge(c, x, y, h, code = "SIM-01", o = {}) {
    const p = theme(o), px = o.fontPx || Math.round(h * 0.44);
    const w = o.w || measure(c, code, px, p.mono) + Math.round(h * 0.72);
    c.save();
    c.fillStyle = o.bg || p.secStampBg || p.slate;
    c.fillRect(x, y, w, h);
    c.strokeStyle = o.border || p.line;
    c.lineWidth = 1;
    c.strokeRect(x + 0.5, y + 0.5, w - 1, h - 1);
    label(c, code, x + w / 2, y + h / 2, px, o.color || p.white, o, w - 12, "center");
    c.restore();
    return w;
  }
  function drawSharpTag(c, cx, cy, text, accent, textCol, fontPx = 18, o = {}) {
    const p = theme(o), h = Math.ceil(fontPx * 1.8);
    const w = Math.min(o.maxW || Infinity, measure(c, text, fontPx, p.mono) + 26);
    const x = cx - w / 2, y = cy - h / 2;
    drawCadPanel(c, x, y, w, h, accent, { ...o, bg: o.bg || p.calloutBg, border: o.border || p.line });
    label(c, text, cx + 1, cy, fontPx, textCol || p.white, { role: "callout", ...o }, w - 20, "center");
    return { x, y, w, h };
  }

  function drawFriendlyShip(c, x, y, o = {}) {
    const p = theme(o), angle = o.angle ?? 0, scale = (o.size || 48) / 48;
    const dead = clamp((o.deadFrac || 0) * (1 - clamp(o.reassemble || 0)));
    const esc = (o.cls || o.type) === "ESC";
    const recoil = o.recoil || 0;
    const hp = clamp(o.hpFrac ?? 1);
    const hullBlue = p.friendly || p.cyan;
    const coreTint = p.friendlyTagText || p.bright;
    const barCol = hp < 0.35 ? p.hostile : hp < 0.7 ? p.buffer : hullBlue;
    c.save();
    c.translate(x - recoil * Math.cos(angle), y - recoil * Math.sin(angle));
    c.scale(scale, scale);
    c.globalAlpha *= 1 - dead;
    drawBrackets(c, 0, 0, 58, 58, 9, p.selected || p.white, 2, p.ink);
    c.fillStyle = p.line;
    c.fillRect(-37, -25, 4, 50);
    c.fillStyle = barCol;
    c.fillRect(-37, 25, 4, -50 * hp);
    if (o.thruster > 0) {
      for (const plume of o.glowCtx ? [c, o.glowCtx] : [c]) {
        plume.save();
        if (plume !== c) {
          plume.translate(x - recoil * Math.cos(angle), y - recoil * Math.sin(angle));
          plume.scale(scale, scale);
          plume.globalAlpha *= 1 - dead;
        }
        plume.rotate(angle);
        plume.globalCompositeOperation = "lighter";
        plume.globalAlpha *= clamp(o.thruster);
        hull(plume, [-13, -6, -18 - 24 * o.thruster, 0, -13, 6], p.ordnancePlayer || hullBlue);
        hull(plume, [-14, -3, -27, 0, -14, 3], p.ordnancePlayerHi || coreTint);
        plume.restore();
      }
    }
    c.save();
    c.rotate(angle);
    c.scale(1 - 0.55 * dead, 1 - 0.55 * dead);
    if (esc) {
      hull(c, [-19, 0, 0, -17, 20, 0, 0, 17], p.friendlyTagBg || p.slate, hullBlue);
      ring(c, 0, 0, 7, coreTint, 2);
      line(c, 2, 0, 24, 0, hullBlue, 4);
    } else {
      hull(c, [-17, -13, 21, -13, 25, -7, 1, -5, 1, 5, 25, 7, 21, 13, -17, 13], p.friendlyTagBg || p.slate, hullBlue);
      line(c, -11, -8, -11, 8, hullBlue, 4);
      line(c, -4, 0, 10, 0, coreTint, 3);
    }
    c.restore();
    // Retire the callsign before the hull fades through low-contrast alpha.
    if (o.id && dead < 0.25 && o.registerTag !== false) {
      const px = o.fontPx || 15, hTag = Math.ceil(px * 1.56), w = measure(c, o.id, px, p.mono) + 18;
      const chipBg = p.friendlyTagBg || p.slate, chipText = p.friendlyTagText || p.white;
      if (o.portrait) {
        const ty = 38;
        line(c, 0, 29, 8, ty, p.selected || hullBlue);
        drawCadPanel(c, -w / 2, ty, w, hTag, hullBlue, { bg: chipBg, border: hullBlue });
        label(c, o.id, 1, ty + hTag / 2, px, chipText,
          { ...o, role: "label", contrastTier: "secondary" }, w - 8, "center");
      } else {
        line(c, 20, -20, 40, -40, p.selected || hullBlue);
        line(c, 40, -40, 49, -40, hullBlue);
        drawCadPanel(c, 49, -40 - hTag / 2, w, hTag, hullBlue, { bg: chipBg, border: hullBlue });
        label(c, o.id, 58, -40, px, chipText, { ...o, role: "label", contrastTier: "secondary" });
      }
    }
    c.restore();
  }

  function drawHostileShip(c, x, y, o = {}) {
    const p = theme(o), u = E.smoothstep(o.shatterP ?? 0);
    c.save();
    c.translate(x, y);
    const scale = (o.size || 48) / 48;
    c.scale(scale, scale);
    c.globalAlpha *= 1 - u;
    for (const side of [-1, 1]) {
      c.save();
      c.rotate(o.angle ?? Math.PI);
      c.translate(-side * 13 * u, side * 35 * u);
      c.rotate(side * 1.1 * u);
      c.scale(1, side);
      hull(c, [22, 0, -13, 16, -7, 6, -20, 3, -18, 0], p.hostile || p.red, p.orderRed);
      line(c, -7, 3, 6, 2, p.ink, 2);
      c.restore();
    }
    // hostile_diamond_x stays upright regardless of hull heading.
    if (o.reticle !== false) {
      hull(c, [0, -32, 32, 0, 0, 32, -32, 0], "transparent", p.hostile || p.orderRed);
      for (const sx of [-1, 1]) for (const sy of [-1, 1]) {
        line(c, 12 * sx, 12 * sy, 22 * sx, 22 * sy, p.hostile || p.orderRed, 2);
      }
    }
    c.restore();
  }

  function drawAuctionVector(c, x0, y0, x1, y1, mode, o = {}) {
    const p = theme(o), lock = mode === "FOCUS_LOCK", scan = mode === "EVAL";
    const spill = mode === "SPILLOVER", progress = clamp(o.progress ?? 1);
    const col = lock ? p.focusRed : scan ? (p.sensor || p.friendly) : spill ? (p.spillover || p.spillRed) : p.orderRed;
    const x = lerp(x0, x1, progress), y = lerp(y0, y1, progress);
    const t = o.t || 0;
    for (const layer of o.glowCtx ? [c, o.glowCtx] : [c]) {
      layer.save();
      if (spill) layer.globalAlpha *= 0.72;
      if (scan || spill) {
        layer.setLineDash(scan ? [5, 7] : [13, 7]);
        layer.lineDashOffset = -t * (scan ? 75 : 36);
      }
      line(layer, x0, y0, x, y, col, (o.width || (lock ? 3 : spill ? 1.8 : 2)) * (layer === c ? 1 : 2));
      layer.restore();
    }
    c.save();
    if (spill) c.globalAlpha *= 0.85;
    const r = lock ? 14 + pulse(t) * 4 : spill ? 6.5 : 8.5;
    ring(c, x, y, r, col, lock ? 2.2 : 1.7);
    if (lock) {
      ring(c, x, y, r + 6, col, 1.8);
      ring(c, x, y, r + 11, col, 1);
    }
    drawRegistration(c, x, y, col, r * 0.6);
    if (o.tag && progress >= (o.tagAt ?? 0.55)) {
      const offset = o.tagOffset || { x: 0, y: -25 };
      const tx = o.tagPos?.x ?? (x0 + x1) / 2 + offset.x;
      const ty = o.tagPos?.y ?? (y0 + y1) / 2 + offset.y;
      const tagBg = lock ? p.critBg : spill ? p.tactBg : scan ? p.infoBg : p.calloutBg;
      const tagFg = lock ? p.critText : spill ? p.tactText : scan ? p.infoText : p.white;
      drawSharpTag(c, tx, ty, o.tag, o.tagAccent || col, o.tagTextCol || tagFg,
        o.fontPx || 16, { ...o, bg: o.tagBg || tagBg, border: o.tagBorder || col });
    }
    c.restore();
  }

  function drawCommittedBar(c, x, y, w, h, hpFrac, committedFrac, capMult = 1, statusText, o = {}) {
    const p = theme(o), flash = o.saturated && pulse(o.t) > 0.5;
    const full = Math.max(1, capMult * 1.12);
    const committed = w * clamp(committedFrac / full);
    c.save();
    c.fillStyle = p.slate;
    c.fillRect(x, y, w, h);
    c.fillStyle = p.hostile || p.red;
    c.fillRect(x, y, w * clamp(hpFrac / full), h);
    c.save();
    c.beginPath();
    c.rect(x, y, committed, h);
    c.clip();
    for (let dx = -h; dx < committed; dx += 7) {
      line(c, x + dx, y + h, x + dx + h, y, flash ? p.yellow : p.buffer, 3);
    }
    c.restore();
    c.strokeStyle = flash ? p.yellow : o.saturated ? p.buffer : p.line;
    c.lineWidth = 1;
    c.strokeRect(x + 0.5, y + 0.5, w - 1, h - 1);
    const cap = x + w * clamp(capMult / full);
    line(c, cap, y - 3, cap, y + h + 3, p.white, 2);
    if (o.inside) label(c, statusText, x + w / 2, y + h / 2, h * 0.7, p.white, o, w - 8, "center");
    c.restore();
  }
  function drawEnemyCard(c, en, o = {}) {
    const p = theme(o), x = o.x ?? en.x, y = o.y ?? en.y;
    const w = o.w ?? en.w ?? 264, h = o.h ?? en.h ?? 126;
    const cap = en.capMult ?? 1, saturated = o.saturated ?? en.saturated;
    const px = Math.min(h * 0.135, w * 0.072), left = x + 15, inner = w - 30;
    const status = saturated ? "SATURATED" : en.statusText || en.status || "TRACKING";
    const dotCol = saturated ? (pulse(o.t) > 0.5 ? p.yellow : p.amber) : en.dotColor || en.statusAccent || p.friendly;
    const textCol = saturated ? (pulse(o.t) > 0.5 ? p.tactText : p.amber) : en.statusColor || p.friendlyTagText;
    const style = { ...o, role: "label", saturated, inside: false };
    drawCadPanel(c, x, y, w, h, saturated ? p.amber : en.cardAccent || p.hostile, style);
    label(c, en.name, left, y + h * 0.175, px * 1.35, p.white, style, inner, "left", p.head);
    label(c, en.cls + " // CAP " + cap.toFixed(2) + "X", left, y + h * 0.39, px, p.soft, style, inner);
    drawCommittedBar(c, left, y + h * 0.54, inner, h * 0.13, en.hpFrac ?? 1,
      en.committedFrac ?? 0, cap, status, style);
    c.save();
    c.fillStyle = dotCol;
    c.fillRect(left, y + h * 0.84 - 4, 8, 8);
    label(c, status, left + 16, y + h * 0.84, px, textCol, style, inner - 16);
    c.restore();
  }

  function drawShot(c, x0, y0, x1, y1, progress, isRail, color, o = {}) {
    const a = Math.atan2(y1 - y0, x1 - x0), d = o.recoil || 0;
    fx.drawRibbonTrail(c, o.glowCtx, x0 - d * Math.cos(a), y0 - d * Math.sin(a), x1, y1,
      progress, { ...o, isRail, color: color || theme(o).ordnancePlayer || theme(o).cyan });
  }
  function drawExplosion(c, x, y, age, scale = 1, col, o = {}) {
    const color = col || theme(o).amber;
    fx.drawShockRing(c, o.glowCtx, x, y, age, { radius: 84 * scale, width: 3 * scale, ...o, color });
    if (o.burst !== false) {
      fx.drawBurst(c, o.glowCtx, x, y, age, { speed: 230 * scale, size: 3 * scale, ...o, color });
    }
  }
  function drawCursorClick(c, x, y, age, text, o = {}) {
    const p = theme(o), u = age / (o.duration || 0.65);
    if (u < 0 || u >= 1) return;
    const size = 36 + 34 * (1 - E.easeOutCubic(u));
    c.save();
    c.globalAlpha *= 1 - E.smoothstep(0.72, 1, u);
    drawBrackets(c, x, y, size, size, 10, p.selected || p.white, 3, p.ink);
    drawRegistration(c, x, y, p.combat);
    c.restore();
    if (text && u < 0.9) {
      drawSharpTag(c, x, y - 56, text, p.focusRed, p.critText, o.fontPx || 16,
        { ...o, bg: p.critBg, border: p.glowRed });
    }
  }

  const pad = w => Math.max(44, Math.ceil(w * 0.044));
  const top = h => Math.max(46, Math.ceil(h * 0.046));
  function drawTopBarAndToasts(c, w, h, portrait, modeSpec, kpis = [], toasts = [], o = {}) {
    const p = theme(o), padX = pad(w), topY = top(h), span = w - 2 * padX;
    const height = Math.round(clamp(Math.min(w, h) * 0.048, 32, 60));
    const gap = Math.round(height * 0.2), px = Math.round(height * 0.42);
    const mode = typeof modeSpec === "string" ? { text: modeSpec } : modeSpec;
    const style = { ...o, role: "label" };
    // De-boxed continuous slate header strip matching vs_hud.gd.
    drawCadPanel(c, padX, topY, span, height, null, { bg: p.slateBg || p.slate, border: p.line });
    const badge = drawSectorBadge(c, padX + 4, topY + 4, height - 8, o.code || "SIM-01", style);
    const modeX = padX + badge + gap + 4;
    const modeW = portrait || !kpis.length ? w - padX - 4 - modeX : Math.floor(span * 0.27);
    drawCadPanel(c, modeX, topY + 4, modeW, height - 8, mode.accent || p.friendly,
      { bg: mode.bg || p.infoBg, border: mode.border || mode.accent || p.friendly });
    label(c, mode.text || mode.label, modeX + 14, topY + height / 2, px, mode.color || p.infoText,
      style, modeW - 24);
    const start = portrait ? padX : modeX + modeW + gap;
    const rowY = portrait ? topY + height + gap : topY;
    if (portrait && kpis.length) {
      drawCadPanel(c, padX, rowY, span, height, null, { bg: p.slateBg || p.slate, border: p.line });
    }
    const pitch = (w - padX - start) / Math.max(1, kpis.length);
    kpis.forEach((k, i) => {
      const x = start + i * pitch, cellW = pitch;
      const text = typeof k === "string" ? k : k.label + " " + k.value;
      c.save();
      if (i > 0 || !portrait) line(c, x, rowY + 6, x, rowY + height - 6, p.line);
      c.fillStyle = k.accent || p.friendly;
      c.fillRect(x + 8, rowY + 8, 3, height - 16);
      c.restore();
      label(c, text, x + 20, rowY + height / 2, px, k.color || p.white, style, cellW - 28, "left");
    });
    const toastY = rowY + height + gap, toastH = Math.ceil(px * 1.8);
    const colW = portrait ? (span + gap) / Math.max(1, toasts.length) - gap : span;
    toasts.forEach((item, i) => {
      const text = typeof item === "string" ? item : item.text;
      const width = Math.min(colW, measure(c, text, px, p.mono) + 28);
      const right = portrait ? padX + (i + 1) * (colW + gap) - gap : w - padX;
      const y = toastY + toastH / 2 + (portrait ? 0 : i * (toastH + gap));
      drawSharpTag(c, right - width / 2, y, text, item.accent || p.combat, item.color || p.tactText,
        px, { ...o, role: "badge", maxW: colW, bg: item.bg || p.tactBg, border: item.border || item.accent || p.combat });
    });
  }

  function drawComparisonCard(c, cx, cy, w, h, title, rows, footer, o = {}) {
    const p = theme(o), x = cx - w / 2, y = cy - h / 2;
    const inset = Math.round(w * 0.05), left = x + inset, inner = w - 2 * inset;
    const unit = Math.min(h * 0.05, w * 0.044);
    const style = { ...o, role: "label" };
    drawCadPanel(c, x, y, w, h, p.friendly, { ticks: true, ...o });
    drawSectorBadge(c, left, y + h * 0.06, unit * 1.5, o.code || "SIM-01", style);
    label(c, title, left, y + h * 0.245, unit * 1.65, p.white,
      { ...o, role: "headline" }, inner, "left", p.head);
    const pitch = h * 0.48 / Math.max(1, rows.length);
    const px = Math.min(unit * 0.86, pitch * 0.48);
    c.save();
    rows.forEach((row, i) => {
      const y0 = y + h * 0.34 + i * pitch, mid = y0 + pitch / 2;
      line(c, left, y0, left + inner, y0, p.line);
      c.fillStyle = row.accent || p.friendly;
      c.fillRect(left, mid - px * 0.55, 3, px * 1.1);
      label(c, row.label, left + 14, mid, px, p.white, style, inner * 0.36 - 14);
      if (row.naive && row.probe) {
        const bpx = Math.round(px * 0.84), bh = Math.ceil(bpx * 1.62);
        const bw = Math.min(inner * 0.41, measure(c, row.probe, bpx, p.mono) + 22);
        const nw = Math.min(inner * 0.17, measure(c, row.naive, bpx, p.mono) + 20);
        const rx = left + inner - bw, nx = rx - 40 - nw;
        drawCadPanel(c, nx, mid - bh / 2, nw, bh, p.hostile, { bg: p.hostileTagBg, border: p.hostile });
        label(c, row.naive, nx + nw / 2, mid, bpx, p.hostileTagText, style, nw - 12, "center");
        label(c, "->", rx - 20, mid, bpx, p.soft, style, 26, "center");
        drawCadPanel(c, rx, mid - bh / 2, bw, bh, row.probeAccent || p.ally,
          { bg: row.probeBg || p.infoBg, border: row.probeBorder || p.friendly });
        label(c, row.probe, rx + bw / 2, mid, bpx, row.probeColor || p.ally, style, bw - 12, "center");
      } else {
        label(c, row.value, left + inner, mid, px, row.color || p.white, style, inner * 0.54, "right");
      }
    });
    c.restore();
    label(c, footer, left, y + h * 0.91, unit * 0.81, p.soft, style, inner);
  }
  function drawRewindOverlay(c, w, h, progress, text = "<< REWIND // 0.38MS AUCTION", o = {}) {
    const u = clamp(progress), p = theme(o), px = Math.round(Math.min(w, h) * 0.024);
    if (u === 0 || u === 1) return;
    c.save();
    const edge = c.createLinearGradient(0, 0, w, 0);
    edge.addColorStop(0, p.friendly);
    edge.addColorStop(0.24, "transparent");
    edge.addColorStop(0.76, "transparent");
    edge.addColorStop(1, p.amber);
    c.globalAlpha *= 0.15 * Math.sin(Math.PI * u);
    c.fillStyle = edge;
    c.fillRect(0, 0, w, h);
    for (let j = 0; j < 12; j++) line(c, 0, u * h - j * 4, w, u * h - j * 4, p.friendly);
    c.restore();
    drawSharpTag(c, w / 2, o.y ?? h * 0.22, text, p.friendly, p.infoText, px,
      { ...o, maxW: w - 2 * pad(w), bg: p.infoBg, border: p.friendly });
  }
  function drawProgressBar(c, w, h, t, duration, color = probe.friendly, footerLabel, portrait) {
    const x = pad(w), y = h - top(h) - 4;
    const px = Math.round(Math.min(w, h) * (portrait ? 0.022 : 0.018));
    c.save();
    c.fillStyle = probe.line;
    c.fillRect(x, y, w - 2 * x, 4);
    c.fillStyle = color;
    c.fillRect(x, y, (w - 2 * x) * clamp(t / duration), 4);
    label(c, footerLabel, x, y - px, px, probe.soft, {}, w - 2 * x);
    c.restore();
  }

  E.ProbeDraw = { drawRegistration, drawVoidGrid, drawCadPanel, drawBrackets, drawSectorBadge,
    drawFriendlyShip, drawHostileShip, drawAuctionVector, drawCommittedBar, drawEnemyCard,
    drawShot, drawExplosion, drawCursorClick, drawSharpTag, drawTopBarAndToasts,
    drawComparisonCard, drawRewindOverlay, drawProgressBar };
})();
