/* Pattern 26 · Dot Motion Primitives
 * Zero-dependency custom elements for deterministic ASCII / dot-matrix motion.
 * Strict Pattern 26 palette: #0B0C0E ground, #141517 plane, #E7E5DF/#F2F2F0 ink,
 * #70706E muted, #2B2C31 1px rule, #FFD60A Act (<10%), #DC143C fault.
 * Square 0px corners, no shadows, no gradients, no glassmorphism.
 *
 * Custom elements:
 *   <dot-bar>      Deploy / benchmark progress strip with scrolling weave interference
 *   <dot-confirm>  Segmented micro-grid hold-to-act button with checkerboard dither edge
 *   <dot-orb>      3D Fibonacci dot-sphere (moon | ripple | drape) + 7-dot step indicator
 *   <dot-reveal>   Horizontal Bayer halftone scanline reveal for 5x7 dot-matrix numeral
 *   <dot-topo>     Isometric 3D topographic contour peak with vertical coordinate needle
 *
 * Global virtual clock:
 *   window.PatternDotMotion = { setTime(t), pause(), play(), getTime(), isPlaying(), subscribe(fn) }
 */
(function () {
  "use strict";
  if (typeof window === "undefined" || window.PatternDotMotion) return;

  var P = {
    ground: "#0B0C0E",
    plane: "#141517",
    ink: "#E7E5DF",
    bright: "#F2F2F0",
    muted: "#70706E",
    mutedLight: "#9C9A93",
    rule: "#2B2C31",
    act: "#FFD60A",
    fault: "#DC143C"
  };

  var BAYER4 = [
    [0, 8, 2, 10],
    [12, 4, 14, 6],
    [3, 11, 1, 9],
    [15, 7, 13, 5]
  ];

  // Crisp 5x7 dot-matrix glyph table
  var FONT5X7 = {
    "0": ["01110", "10001", "10011", "10101", "11001", "10001", "01110"],
    "1": ["00100", "01100", "00100", "00100", "00100", "00100", "01110"],
    "2": ["01110", "10001", "00001", "00110", "01000", "10000", "11111"],
    "3": ["11110", "00001", "00001", "01110", "00001", "00001", "11110"],
    "4": ["00010", "00110", "01010", "10010", "11111", "00010", "00010"],
    "5": ["11111", "10000", "11110", "00001", "00001", "10001", "01110"],
    "6": ["00110", "01000", "10000", "11110", "10001", "10001", "01110"],
    "7": ["11111", "00001", "00010", "00100", "01000", "01000", "01000"],
    "8": ["01110", "10001", "10001", "01110", "10001", "10001", "01110"],
    "9": ["01110", "10001", "10001", "01111", "00001", "00010", "01100"],
    "+": ["00000", "00100", "00100", "11111", "00100", "00100", "00000"],
    "-": ["00000", "00000", "00000", "11111", "00000", "00000", "00000"],
    "%": ["11001", "11010", "00010", "00100", "01000", "01011", "10011"],
    ".": ["00000", "00000", "00000", "00000", "00000", "01100", "01100"],
    "/": ["00001", "00010", "00010", "00100", "01000", "01000", "10000"],
    ":": ["00000", "00100", "00100", "00000", "00100", "00100", "00000"],
    " ": ["00000", "00000", "00000", "00000", "00000", "00000", "00000"],
    "A": ["01110", "10001", "10001", "11111", "10001", "10001", "10001"],
    "B": ["11110", "10001", "10001", "11110", "10001", "10001", "11110"],
    "C": ["01110", "10001", "10000", "10000", "10000", "10001", "01110"],
    "D": ["11110", "10001", "10001", "10001", "10001", "10001", "11110"],
    "E": ["11111", "10000", "10000", "11110", "10000", "10000", "11111"],
    "F": ["11111", "10000", "10000", "11110", "10000", "10000", "10000"],
    "G": ["01110", "10001", "10000", "10111", "10001", "10001", "01111"],
    "H": ["10001", "10001", "10001", "11111", "10001", "10001", "10001"],
    "I": ["01110", "00100", "00100", "00100", "00100", "00100", "01110"],
    "J": ["00111", "00010", "00010", "00010", "10010", "10010", "01100"],
    "K": ["10001", "10010", "10100", "11000", "10100", "10010", "10001"],
    "L": ["10000", "10000", "10000", "10000", "10000", "10000", "11111"],
    "M": ["10001", "11011", "10101", "10101", "10001", "10001", "10001"],
    "N": ["10001", "11001", "10101", "10011", "10001", "10001", "10001"],
    "O": ["01110", "10001", "10001", "10001", "10001", "10001", "01110"],
    "P": ["11110", "10001", "10001", "11110", "10000", "10000", "10000"],
    "Q": ["01110", "10001", "10001", "10001", "10101", "10010", "01101"],
    "R": ["11110", "10001", "10001", "11110", "10100", "10010", "10001"],
    "S": ["01111", "10000", "10000", "01110", "00001", "00001", "11110"],
    "T": ["11111", "00100", "00100", "00100", "00100", "00100", "00100"],
    "U": ["10001", "10001", "10001", "10001", "10001", "10001", "01110"],
    "V": ["10001", "10001", "10001", "10001", "10001", "01010", "00100"],
    "W": ["10001", "10001", "10001", "10101", "10101", "11011", "10001"],
    "X": ["10001", "10001", "01010", "00100", "01010", "10001", "10001"],
    "Y": ["10001", "10001", "01010", "00100", "00100", "00100", "00100"],
    "Z": ["11111", "00001", "00010", "00100", "01000", "10000", "11111"]
  };

  function hash2(x, y, seed) {
    var h = Math.imul(x | 0, 374761393) + Math.imul(y | 0, 668265263) + Math.imul(seed | 0, 1442695041);
    h = Math.imul(h ^ (h >>> 13), 1274126177);
    return ((h ^ (h >>> 16)) >>> 0) / 4294967296;
  }

  function clamp(v, lo, hi) {
    return v < lo ? lo : v > hi ? hi : v;
  }

  // Global deterministic virtual clock & rAF controller
  var instances = new Set();
  var listeners = new Set();
  var motionQuery = typeof window.matchMedia === "function"
    ? window.matchMedia("(prefers-reduced-motion: reduce)")
    : { matches: false };
  var reducedMotion = !!motionQuery.matches;
  var currentTime = reducedMotion ? 2.4 : 0;
  var playing = !reducedMotion;
  var rafId = 0;
  var lastNow = 0;

  function notify() {
    listeners.forEach(function (fn) {
      try { fn(currentTime, playing); } catch (e) { /* keep loop alive */ }
    });
  }

  function renderAll(t, deterministic) {
    instances.forEach(function (el) {
      if (deterministic && typeof el._onDeterministicTime === "function") {
        el._onDeterministicTime(t);
      }
      el.render(t);
    });
  }

  function tick(now) {
    if (!playing) { rafId = 0; return; }
    if (!lastNow) lastNow = now;
    var dt = Math.min(0.1, Math.max(0, (now - lastNow) / 1000));
    lastNow = now;
    currentTime += dt;
    renderAll(currentTime, false);
    notify();
    rafId = requestAnimationFrame(tick);
  }

  function ensureLoop() {
    if (playing && !rafId && instances.size > 0) {
      lastNow = 0;
      rafId = requestAnimationFrame(tick);
    }
  }

  function stopLoop() {
    if (rafId) {
      cancelAnimationFrame(rafId);
      rafId = 0;
    }
    lastNow = 0;
  }

  var api = {
    setTime: function (t) {
      var val = Number(t);
      if (!isFinite(val)) val = 0;
      playing = false;
      stopLoop();
      currentTime = val;
      renderAll(currentTime, true);
      notify();
      return currentTime;
    },
    pause: function () {
      playing = false;
      stopLoop();
      notify();
      return currentTime;
    },
    play: function () {
      playing = true;
      ensureLoop();
      notify();
      return currentTime;
    },
    getTime: function () { return currentTime; },
    isPlaying: function () { return playing; },
    subscribe: function (fn) {
      if (typeof fn === "function") listeners.add(fn);
      return function () { listeners.delete(fn); };
    }
  };
  window.PatternDotMotion = api;

  if (motionQuery && typeof motionQuery.addEventListener === "function") {
    motionQuery.addEventListener("change", function (e) {
      reducedMotion = !!e.matches;
      if (reducedMotion) {
        api.pause();
      }
    });
  }

  var BASE_SHADOW_CSS =
    ":host { display: block; width: 100%; max-width: 100%; box-sizing: border-box; contain: layout style; }" +
    "* { box-sizing: border-box; border-radius: 0; box-shadow: none; text-shadow: none; }" +
    ".frame { border: 1px solid " + P.rule + "; background: " + P.plane + "; width: 100%; overflow: hidden; }" +
    "canvas { display: block; width: 100%; background: " + P.plane + "; }" +
    ".bar-meta { display: flex; flex-wrap: wrap; justify-content: space-between; align-items: center; gap: 6px 14px; " +
      "padding: 7px 12px; background: " + P.ground + "; border-top: 1px solid " + P.rule + "; " +
      "font-family: var(--read, 'JetBrains Mono', monospace); font-size: 12.5px; line-height: 1.4; color: " + P.mutedLight + "; " +
      "font-variant-numeric: tabular-nums; }" +
    ".mark { font-family: var(--mark, 'Routed Gothic', sans-serif); text-transform: uppercase; letter-spacing: .14em; color: " + P.ink + "; font-size: 13px; }" +
    ".num { color: " + P.bright + "; font-weight: 700; }";

  class DotMotionBase extends HTMLElement {
    constructor() {
      super();
      this.attachShadow({ mode: "open" });
      this._w = 0;
      this._h = 0;
      this._dpr = 1;
      this._ro = null;
    }

    _setupCanvas(canvas, defaultH) {
      this._canvas = canvas;
      this._ctx = canvas.getContext("2d");
      this._defaultH = defaultH;
      this._syncSize();
      if (typeof ResizeObserver === "function") {
        var self = this;
        this._ro = new ResizeObserver(function () {
          if (self._syncSize()) self.render(currentTime);
        });
        this._ro.observe(canvas);
      }
    }

    _syncSize() {
      if (!this._canvas) return false;
      var rect = this._canvas.getBoundingClientRect();
      var w = Math.max(120, Math.round(rect.width || this.clientWidth || 640));
      var h = Math.max(36, Math.round(rect.height || this._defaultH || 120));
      var dpr = Math.min(2, window.devicePixelRatio || 1);
      if (w === this._w && h === this._h && dpr === this._dpr) return false;
      this._w = w;
      this._h = h;
      this._dpr = dpr;
      this._canvas.width = Math.round(w * dpr);
      this._canvas.height = Math.round(h * dpr);
      return true;
    }

    connectedCallback() {
      instances.add(this);
      this._syncSize();
      this.render(currentTime);
      ensureLoop();
    }

    disconnectedCallback() {
      instances.delete(this);
      if (this._ro) { this._ro.disconnect(); this._ro = null; }
      if (instances.size === 0) stopLoop();
    }

    render() {}
  }

  /* ========================================================================
   * 01. <dot-bar> — Deploy / benchmark progress strip
   * ======================================================================== */
  class DotBarElement extends DotMotionBase {
    static get observedAttributes() { return ["progress", "accent", "label", "height"]; }

    constructor() {
      super();
      this._progress = 0.68;
      this._accent = "act";
      this._label = "DEPLOY PIPELINE";
      this._height = 58;
      this.shadowRoot.innerHTML =
        "<style>" + BASE_SHADOW_CSS +
        "canvas { height: 58px; }" +
        "</style>" +
        "<div class='frame'>" +
          "<canvas part='canvas' aria-hidden='true'></canvas>" +
          "<div class='bar-meta'>" +
            "<span class='mark' id='lbl'></span>" +
            "<span id='stat'></span>" +
          "</div>" +
        "</div>";
      this._lblEl = this.shadowRoot.getElementById("lbl");
      this._statEl = this.shadowRoot.getElementById("stat");
      this._setupCanvas(this.shadowRoot.querySelector("canvas"), this._height);
      this._syncAttrs();
    }

    get progress() { return this._progress; }
    set progress(v) {
      var n = clamp(parseFloat(v), 0, 1);
      if (!isFinite(n)) n = 0;
      this._progress = n;
      this.setAttribute("progress", String(n));
    }

    get accent() { return this._accent; }
    set accent(v) {
      var mode = v === "ink" ? "ink" : "act";
      this._accent = mode;
      this.setAttribute("accent", mode);
    }

    attributeChangedCallback() {
      this._syncAttrs();
      this.render(currentTime);
    }

    _syncAttrs() {
      var p = parseFloat(this.getAttribute("progress"));
      this._progress = isFinite(p) ? clamp(p, 0, 1) : 0.68;
      this._accent = this.getAttribute("accent") === "ink" ? "ink" : "act";
      this._label = this.getAttribute("label") || "DEPLOY PIPELINE";
      var h = parseInt(this.getAttribute("height"), 10);
      if (isFinite(h) && h >= 36 && h <= 200) {
        this._height = h;
        this._canvas.style.height = h + "px";
        this._defaultH = h;
        this._syncSize();
      }
      this._lblEl.textContent = this._label;
      var pct = (this._progress * 100).toFixed(1) + "%";
      var accentName = this._accent === "act" ? "ACT" : "INK";
      this._statEl.innerHTML = "<span class='num'>" + pct + "</span> · " + accentName;
      this.setAttribute("role", "progressbar");
      this.setAttribute("aria-valuemin", "0");
      this.setAttribute("aria-valuemax", "100");
      this.setAttribute("aria-valuenow", String(Math.round(this._progress * 100)));
      this.setAttribute("aria-label", this._label + " " + pct);
    }

    render(t) {
      this._syncSize();
      var ctx = this._ctx, w = this._w, h = this._h, dpr = this._dpr;
      if (!ctx || w <= 0 || h <= 0) return;

      ctx.save();
      ctx.scale(dpr, dpr);
      ctx.fillStyle = P.plane;
      ctx.fillRect(0, 0, w, h);

      var padX = 10, padY = 8, pitch = 6;
      var cols = Math.max(8, Math.floor((w - padX * 2) / pitch));
      var rows = Math.max(3, Math.floor((h - padY * 2) / pitch));
      var startX = Math.floor((w - (cols - 1) * pitch) / 2);
      var startY = Math.floor((h - (rows - 1) * pitch) / 2);
      var frontCol = this._progress * (cols - 1);
      var primary = this._accent === "act" ? P.act : P.bright;
      var shift = t * 11.5;
      var flickerBucket = Math.floor(t * 5.5);
      var edgeBucket = Math.floor(t * 14);
      var halfR = (rows - 1) * 0.5;

      for (var c = 0; c < cols; c++) {
        var cx = startX + c * pitch;
        var dist = c - frontCol;

        for (var r = 0; r < rows; r++) {
          var cy = startY + r * pitch;
          var color = P.rule;
          var rad = 0.95;

          if (dist <= 0) {
            // Scrolling diamond / weave micro-dot interference in completed zone
            var sc = c - shift;
            var modC = ((sc % 8) + 8) % 8;
            var modR = ((r % 6) + 6) % 6;
            var diamond = 1 - (Math.abs(modC - 3.5) / 3.5 + Math.abs(modR - 2.5) / 2.5) * 0.5;
            var weave = 0.5 + 0.5 * Math.cos(sc * 0.72) * Math.cos((r - sc * 0.45) * 0.85);
            var energy = clamp(diamond * 0.62 + weave * 0.52, 0, 1);
            var nearEdge = dist > -2.6;

            if (nearEdge || energy > 0.77) {
              color = primary;
              rad = nearEdge ? 1.8 : 1.55;
            } else if (energy > 0.50) {
              color = this._accent === "act" ? P.ink : P.bright;
              rad = 1.25;
            } else if (energy > 0.30) {
              color = P.muted;
              rad = 1.0;
            } else {
              color = P.rule;
              rad = 0.85;
            }
          } else if (dist <= 6.5 && this._progress > 0.005) {
            // Density-falloff leading edge
            var falloff = Math.pow(1 - dist / 6.5, 1.75);
            var centerBias = 1 - Math.abs(r - halfR) / Math.max(1, halfR) * 0.3;
            var hVal = hash2(c, r, edgeBucket + 19);
            if (hVal < falloff * centerBias) {
              color = dist < 2.4 ? primary : P.ink;
              rad = 0.95 + (1 - dist / 6.5) * 0.8;
            } else {
              color = P.rule;
              rad = 0.9;
            }
          } else {
            // Sparse flickering idle dots
            var fl = hash2(c, r, flickerBucket + 97);
            if (fl > 0.945) {
              color = P.muted;
              rad = 1.15;
            } else {
              color = P.rule;
              rad = 0.9;
            }
          }

          ctx.fillStyle = color;
          ctx.beginPath();
          ctx.arc(cx, cy, rad, 0, Math.PI * 2);
          ctx.fill();
        }
      }

      // Crisp 1px frontier ticks at top and bottom of strip
      if (this._progress > 0 && this._progress < 1) {
        var fx = Math.round(startX + frontCol * pitch) + 0.5;
        ctx.strokeStyle = P.bright;
        ctx.lineWidth = 1;
        ctx.beginPath();
        ctx.moveTo(fx, 1);
        ctx.lineTo(fx, 6);
        ctx.moveTo(fx, h - 6);
        ctx.lineTo(fx, h - 1);
        ctx.stroke();
      }

      ctx.restore();
    }
  }

  /* ========================================================================
   * 02. <dot-confirm> — Segmented micro-grid hold-to-act button
   * ======================================================================== */
  class DotConfirmElement extends DotMotionBase {
    static get observedAttributes() { return ["variant", "label", "confirmed-label", "duration"]; }

    constructor() {
      super();
      this._variant = "fault";
      this._label = "HOLD TO PURGE";
      this._confirmedLabel = "PURGE CONFIRMED";
      this._duration = 1100;
      this._holding = false;
      this._confirmed = false;
      this._hold = 0;
      this._localRaf = 0;
      this._localLast = 0;

      this.shadowRoot.innerHTML =
        "<style>" + BASE_SHADOW_CSS +
        ".row { display: grid; grid-template-columns: 1fr auto; gap: 0; width: 100%; border: 1px solid " + P.rule + "; background: " + P.ground + "; }" +
        ".hold-btn { position: relative; display: block; width: 100%; height: 64px; padding: 0; margin: 0; " +
          "border: 0; background: " + P.plane + "; cursor: pointer; overflow: hidden; user-select: none; " +
          "-webkit-user-select: none; touch-action: none; }" +
        ".hold-btn:focus-visible, .reset-btn:focus-visible { outline: 2px solid " + P.ink + "; outline-offset: -2px; }" +
        ".hold-btn canvas { position: absolute; inset: 0; width: 100%; height: 100%; pointer-events: none; }" +
        ".plaque { position: relative; z-index: 1; display: inline-flex; align-items: center; gap: 8px; " +
          "padding: 5px 10px; background: " + P.ground + "; border: 1px solid " + P.rule + "; pointer-events: none; max-width: calc(100% - 16px); }" +
        ".plaque-wrap { position: relative; z-index: 1; display: flex; align-items: center; justify-content: center; " +
          "width: 100%; height: 100%; padding: 0 8px; pointer-events: none; }" +
        ".plaque-text { font-family: var(--mark, 'Routed Gothic', sans-serif); text-transform: uppercase; " +
          "letter-spacing: .12em; font-size: 13px; line-height: 18px; color: " + P.bright + "; white-space: nowrap; }" +
        ".plaque-pct { font-family: var(--read, 'JetBrains Mono', monospace); font-size: 12px; color: " + P.mutedLight + "; " +
          "font-variant-numeric: tabular-nums; min-width: 34px; text-align: right; }" +
        ".reset-btn { font-family: var(--mark, 'Routed Gothic', sans-serif); text-transform: uppercase; letter-spacing: .14em; " +
          "font-size: 13px; padding: 0 16px; background: " + P.ground + "; color: " + P.ink + "; border: 0; " +
          "border-left: 1px solid " + P.rule + "; cursor: pointer; white-space: nowrap; }" +
        ".reset-btn:hover:not(:disabled) { background: " + P.ink + "; color: " + P.ground + "; }" +
        ".reset-btn:disabled { color: " + P.muted + "; cursor: default; }" +
        "</style>" +
        "<div class='row' id='row'>" +
          "<button type='button' class='hold-btn' id='btn' aria-pressed='false'>" +
            "<canvas aria-hidden='true'></canvas>" +
            "<span class='plaque-wrap'>" +
              "<span class='plaque' id='plaque'>" +
                "<span class='plaque-text' id='txt'></span>" +
                "<span class='plaque-pct' id='pct'>0%</span>" +
              "</span>" +
            "</span>" +
          "</button>" +
          "<button type='button' class='reset-btn' id='rst' disabled>Reset</button>" +
        "</div>";

      this._row = this.shadowRoot.getElementById("row");
      this._btn = this.shadowRoot.getElementById("btn");
      this._plaque = this.shadowRoot.getElementById("plaque");
      this._txt = this.shadowRoot.getElementById("txt");
      this._pct = this.shadowRoot.getElementById("pct");
      this._rst = this.shadowRoot.getElementById("rst");

      this._setupCanvas(this.shadowRoot.querySelector("canvas"), 64);
      this._bindEvents();
      this._syncAttrs();
    }

    get variant() { return this._variant; }
    set variant(v) {
      this._variant = v === "act" ? "act" : "fault";
      this.setAttribute("variant", this._variant);
    }

    get confirmed() { return this._confirmed; }
    get holdProgress() { return this._hold; }

    setHold(p) {
      this._hold = clamp(Number(p) || 0, 0, 1);
      this._confirmed = this._hold >= 1;
      this._holding = false;
      this._updateUI();
      this.render(currentTime);
    }

    reset() {
      this._holding = false;
      this._confirmed = false;
      this._hold = 0;
      this._stopLocal();
      this._updateUI();
      this.render(currentTime);
      this.dispatchEvent(new CustomEvent("reset", { bubbles: true, detail: { variant: this._variant } }));
    }

    attributeChangedCallback() {
      this._syncAttrs();
      this.render(currentTime);
    }

    _syncAttrs() {
      this._variant = this.getAttribute("variant") === "act" ? "act" : "fault";
      this._label = this.getAttribute("label") || (this._variant === "fault" ? "HOLD TO PURGE" : "HOLD TO DEPLOY");
      this._confirmedLabel = this.getAttribute("confirmed-label") || "CONFIRMED";
      var d = parseInt(this.getAttribute("duration"), 10);
      this._duration = isFinite(d) && d >= 150 ? d : 1100;
      this._updateUI();
    }

    _accentColor() {
      return this._variant === "act" ? P.act : P.fault;
    }

    _updateUI() {
      var accent = this._accentColor();
      this._btn.setAttribute("aria-pressed", String(this._confirmed));
      this._rst.disabled = !this._confirmed && this._hold <= 0;
      if (this._confirmed) {
        this._txt.textContent = this._confirmedLabel;
        this._pct.textContent = "100%";
        this._plaque.style.borderColor = accent;
        this._plaque.style.background = this._variant === "act" ? P.act : P.fault;
        this._txt.style.color = this._variant === "act" ? P.ground : P.bright;
        this._pct.style.color = this._variant === "act" ? P.ground : P.bright;
        this._row.style.borderColor = accent;
      } else {
        this._txt.textContent = this._label;
        this._pct.textContent = Math.round(this._hold * 100) + "%";
        this._plaque.style.background = P.ground;
        this._plaque.style.borderColor = this._holding ? accent : P.rule;
        this._txt.style.color = P.bright;
        this._pct.style.color = this._holding ? accent : P.mutedLight;
        this._row.style.borderColor = this._holding ? accent : P.rule;
      }
    }

    _startHold() {
      if (this._confirmed) return;
      this._holding = true;
      this._updateUI();
      this._startLocal();
    }

    _endHold() {
      if (!this._holding) return;
      this._holding = false;
      this._updateUI();
      if (!this._confirmed && this._hold > 0) this._startLocal();
    }

    _startLocal() {
      if (this._localRaf) return;
      var self = this;
      this._localLast = 0;
      function step(now) {
        if (!self._localLast) self._localLast = now;
        var dtMs = Math.min(80, Math.max(0, now - self._localLast));
        self._localLast = now;

        if (self._holding && !self._confirmed) {
          self._hold = Math.min(1, self._hold + dtMs / self._duration);
          if (self._hold >= 1) {
            self._confirmed = true;
            self._holding = false;
            self._updateUI();
            self.render(currentTime);
            self.dispatchEvent(new CustomEvent("confirm", {
              bubbles: true,
              detail: { variant: self._variant }
            }));
            self._localRaf = 0;
            return;
          }
          self._updateUI();
          self.render(currentTime);
          self._localRaf = requestAnimationFrame(step);
        } else if (!self._holding && !self._confirmed && self._hold > 0) {
          self._hold = Math.max(0, self._hold - dtMs / (self._duration * 0.35));
          self._updateUI();
          self.render(currentTime);
          if (self._hold > 0) {
            self._localRaf = requestAnimationFrame(step);
          } else {
            self._localRaf = 0;
          }
        } else {
          self._localRaf = 0;
        }
      }
      this._localRaf = requestAnimationFrame(step);
    }

    _stopLocal() {
      if (this._localRaf) {
        cancelAnimationFrame(this._localRaf);
        this._localRaf = 0;
      }
      this._localLast = 0;
    }

    _bindEvents() {
      var self = this;
      this._btn.addEventListener("pointerdown", function (e) {
        if (e.button !== 0) return;
        e.preventDefault();
        if (self._btn.setPointerCapture) {
          try { self._btn.setPointerCapture(e.pointerId); } catch (err) { /* ignore */ }
        }
        self._startHold();
      });
      this._btn.addEventListener("pointerup", function () { self._endHold(); });
      this._btn.addEventListener("pointercancel", function () { self._endHold(); });
      this._btn.addEventListener("lostpointercapture", function () { self._endHold(); });
      this._btn.addEventListener("keydown", function (e) {
        if (e.code === "Space" || e.code === "Enter" || e.key === " " || e.key === "Enter") {
          e.preventDefault();
          if (!e.repeat) self._startHold();
        }
      });
      this._btn.addEventListener("keyup", function (e) {
        if (e.code === "Space" || e.code === "Enter" || e.key === " " || e.key === "Enter") {
          e.preventDefault();
          self._endHold();
        }
      });
      this._btn.addEventListener("blur", function () { self._endHold(); });
      this._rst.addEventListener("click", function () { self.reset(); });
    }

    disconnectedCallback() {
      this._stopLocal();
      super.disconnectedCallback();
    }

    render(t) {
      this._syncSize();
      var ctx = this._ctx, w = this._w, h = this._h, dpr = this._dpr;
      if (!ctx || w <= 0 || h <= 0) return;

      ctx.save();
      ctx.scale(dpr, dpr);
      ctx.fillStyle = P.plane;
      ctx.fillRect(0, 0, w, h);

      var pitch = 5;
      var padX = 8, padY = 6;
      var cols = Math.max(12, Math.floor((w - padX * 2) / pitch));
      var rows = Math.max(5, Math.floor((h - padY * 2) / pitch));
      var startX = Math.floor((w - (cols - 1) * pitch) / 2);
      var startY = Math.floor((h - (rows - 1) * pitch) / 2);
      var accent = this._accentColor();
      var p = this._confirmed ? 1 : this._hold;
      var fillCol = p * cols;
      var scanCol = ((t * 18) % (cols + 18)) - 9;

      for (var c = 0; c < cols; c++) {
        // Segmented column rhythm: leave a crisp 1-column gap every 6 columns for tactile segments
        var isDivider = (c % 6) === 5;
        var cx = startX + c * pitch;

        if (isDivider) {
          ctx.fillStyle = P.ground;
          ctx.fillRect(cx - 1, 0, 2, h);
          continue;
        }

        for (var r = 0; r < rows; r++) {
          var cy = startY + r * pitch;
          var filled = false;
          var isEdge = false;

          if (p >= 0.999) {
            filled = true;
          } else if (p > 0.001) {
            if (c < fillCol - 4.5) {
              filled = true;
            } else if (c <= fillCol + 2.5) {
              // Checkerboard + Bayer ordered dither leading edge
              var norm = clamp((c - (fillCol - 4.5)) / 7.0, 0, 1);
              var checker = ((c + r) & 1) * 0.52 + (BAYER4[r & 3][c & 3] / 16) * 0.48;
              if (norm < 1 - checker) {
                filled = true;
                isEdge = true;
              }
            }
          }

          if (filled) {
            ctx.fillStyle = isEdge ? P.bright : accent;
            var sz = isEdge ? 2.6 : 2.8;
            ctx.fillRect(cx - sz * 0.5, cy - sz * 0.5, sz, sz);
          } else {
            var distScan = Math.abs(c - scanCol);
            ctx.fillStyle = distScan < 2.2 ? P.muted : P.rule;
            ctx.fillRect(cx - 1, cy - 1, 2, 2);
          }
        }
      }

      ctx.restore();
    }
  }

  /* ========================================================================
   * 03. <dot-orb> — 3D Fibonacci dot-sphere + 7-dot step indicator
   * ======================================================================== */
  var ORB_STEPS = ["OBSERVE", "PLAN", "SEARCH", "PATCH", "VERIFY", "AUDIT", "SHIP"];

  class DotOrbElement extends DotMotionBase {
    static get observedAttributes() { return ["mode", "step", "dots"]; }

    constructor() {
      super();
      this._mode = "moon";
      this._pinnedStep = null;
      this._dotCount = 440;
      this._points = [];
      this._lastDrawnStep = -1;

      this.shadowRoot.innerHTML =
        "<style>" + BASE_SHADOW_CSS +
        "canvas { height: 292px; }" +
        ".steps { display: inline-flex; align-items: center; gap: 7px; }" +
        ".sdot { width: 8px; height: 8px; border: 1px solid " + P.rule + "; background: " + P.ground + "; display: inline-block; }" +
        ".sdot.done { background: " + P.ink + "; border-color: " + P.ink + "; }" +
        ".sdot.active { background: " + P.act + "; border-color: " + P.act + "; }" +
        ".right { display: inline-flex; align-items: center; gap: 10px; }" +
        ".mode-pill { border: 1px solid " + P.rule + "; padding: 1px 6px 0; color: " + P.ink + "; " +
          "font-family: var(--mark, 'Routed Gothic', sans-serif); text-transform: uppercase; letter-spacing: .14em; font-size: 12px; }" +
        "</style>" +
        "<div class='frame'>" +
          "<canvas aria-hidden='true'></canvas>" +
          "<div class='bar-meta'>" +
            "<span class='steps' id='steps' aria-label='Agent step progress'></span>" +
            "<span class='right'>" +
              "<span id='step-lbl'></span>" +
              "<span class='mode-pill' id='mode-lbl'></span>" +
            "</span>" +
          "</div>" +
        "</div>";

      this._stepsEl = this.shadowRoot.getElementById("steps");
      this._stepLbl = this.shadowRoot.getElementById("step-lbl");
      this._modeLbl = this.shadowRoot.getElementById("mode-lbl");
      this._dotEls = [];
      for (var i = 0; i < 7; i++) {
        var s = document.createElement("span");
        s.className = "sdot";
        this._stepsEl.appendChild(s);
        this._dotEls.push(s);
      }

      this._setupCanvas(this.shadowRoot.querySelector("canvas"), 292);
      this._syncAttrs();
    }

    get mode() { return this._mode; }
    set mode(v) {
      var m = (v === "ripple" || v === "drape") ? v : "moon";
      this._mode = m;
      this.setAttribute("mode", m);
    }

    get step() { return this._pinnedStep; }
    set step(v) {
      if (v === null || v === undefined || v === "" || v === "auto") {
        this._pinnedStep = null;
        this.removeAttribute("step");
      } else {
        var n = clamp(parseInt(v, 10) || 0, 0, 6);
        this._pinnedStep = n;
        this.setAttribute("step", String(n));
      }
    }

    attributeChangedCallback() {
      this._syncAttrs();
      this.render(currentTime);
    }

    _buildPoints(n) {
      var pts = [];
      var ga = Math.PI * (3 - Math.sqrt(5));
      for (var i = 0; i < n; i++) {
        var y = 1 - (2 * i + 1) / n;
        var r = Math.sqrt(Math.max(0, 1 - y * y));
        var theta = i * ga;
        var phi = Math.acos(clamp(y, -1, 1));
        pts.push({
          x: Math.cos(theta) * r,
          y: y,
          z: Math.sin(theta) * r,
          r: r,
          theta: theta,
          phi: phi
        });
      }
      this._points = pts;
    }

    _syncAttrs() {
      var m = this.getAttribute("mode");
      this._mode = (m === "ripple" || m === "drape") ? m : "moon";
      var st = this.getAttribute("step");
      if (st !== null && st !== "" && st !== "auto") {
        var n = parseInt(st, 10);
        this._pinnedStep = isFinite(n) ? clamp(n, 0, 6) : null;
      } else {
        this._pinnedStep = null;
      }
      var dc = parseInt(this.getAttribute("dots"), 10);
      var count = isFinite(dc) ? clamp(dc, 120, 900) : 440;
      if (count !== this._dotCount || this._points.length === 0) {
        this._dotCount = count;
        this._buildPoints(count);
      }
      this._modeLbl.textContent = "MODE: " + this._mode.toUpperCase();
    }

    _updateStepBar(idx) {
      if (idx === this._lastDrawnStep) return;
      this._lastDrawnStep = idx;
      for (var i = 0; i < 7; i++) {
        var cls = "sdot";
        if (i === idx) cls += " active";
        else if (i < idx) cls += " done";
        this._dotEls[i].className = cls;
      }
      this._stepLbl.innerHTML = "<span class='num'>0" + (idx + 1) + "/07</span> · " + ORB_STEPS[idx];
    }

    render(t) {
      this._syncSize();
      var ctx = this._ctx, w = this._w, h = this._h, dpr = this._dpr;
      if (!ctx || w <= 0 || h <= 0) return;

      var stepIdx = this._pinnedStep !== null ? this._pinnedStep : ((Math.floor(Math.max(0, t) * 0.65)) % 7);
      this._updateStepBar(stepIdx);

      ctx.save();
      ctx.scale(dpr, dpr);
      ctx.fillStyle = P.plane;
      ctx.fillRect(0, 0, w, h);

      // Subtle calibration corner ticks
      ctx.strokeStyle = P.rule;
      ctx.lineWidth = 1;
      var m = 12, tk = 8;
      ctx.beginPath();
      ctx.moveTo(m, m + tk); ctx.lineTo(m, m); ctx.lineTo(m + tk, m);
      ctx.moveTo(w - m - tk, m); ctx.lineTo(w - m, m); ctx.lineTo(w - m, m + tk);
      ctx.moveTo(m, h - m - tk); ctx.lineTo(m, h - m); ctx.lineTo(m + tk, h - m);
      ctx.moveTo(w - m - tk, h - m); ctx.lineTo(w - m, h - m); ctx.lineTo(w - m, h - m - tk);
      ctx.stroke();

      var cx = w * 0.5;
      var cy = h * 0.5;
      var baseR = Math.min(w, h) * 0.34;
      var rotY = t * 0.48;
      var rotX = this._mode === "drape" ? 0.34 : 0.24;
      var cosY = Math.cos(rotY), sinY = Math.sin(rotY);
      var cosX = Math.cos(rotX), sinX = Math.sin(rotX);

      // Moving key light for moon phase
      var lAng = t * 0.72 + 0.6;
      var lx = Math.cos(lAng) * 0.92;
      var ly = -0.32;
      var lz = Math.sin(lAng) * 0.92;

      var projected = new Array(this._points.length);
      var mode = this._mode;

      for (var i = 0; i < this._points.length; i++) {
        var pt = this._points[i];
        var px = pt.x, py = pt.y, pz = pt.z;
        var accentScore = 0;

        if (mode === "ripple") {
          var wave = Math.sin(pt.phi * 7.5 - t * 3.8) * (0.68 + 0.32 * Math.cos(pt.theta * 3.0 + t * 1.1));
          var scaleR = 1 + 0.21 * wave;
          px *= scaleR;
          py *= scaleR;
          pz *= scaleR;
          accentScore = wave;
        } else if (mode === "drape") {
          var fold = Math.sin(pt.y * 5.2 + t * 2.1) * Math.cos(pt.theta * 2.0 - t * 1.35);
          var dr = 0.93 + 0.25 * fold;
          px = pt.x * dr;
          pz = pt.z * dr;
          py = pt.y * 0.94 + 0.14 * Math.sin(pt.theta * 2.0 + t * 1.6) * pt.r;
          accentScore = fold;
        }

        // Rotate Y then X
        var x1 = px * cosY - pz * sinY;
        var z1 = px * sinY + pz * cosY;
        var y2 = py * cosX - z1 * sinX;
        var z2 = py * sinX + z1 * cosX;

        var fov = 3.2;
        var persp = fov / (fov - z2);
        var sx = cx + x1 * baseR * persp;
        var sy = cy + y2 * baseR * persp;

        var tone = 0;
        var isAct = false;

        if (mode === "moon") {
          var ndotl = x1 * lx + y2 * ly + z2 * lz;
          tone = clamp((ndotl + 0.25) / 1.25, 0, 1);
          // Crisp crescent specular ridge in Act yellow (<10% of dots)
          isAct = z2 > 0.15 && ndotl > 0.84;
        } else if (mode === "ripple") {
          tone = clamp(0.45 + accentScore * 0.55 + z2 * 0.18, 0, 1);
          isAct = z2 > 0.12 && accentScore > 0.78;
        } else {
          tone = clamp(0.45 + accentScore * 0.55 + z2 * 0.2, 0, 1);
          isAct = z2 > 0.1 && accentScore > 0.76;
        }

        projected[i] = {
          sx: sx,
          sy: sy,
          z: z2,
          persp: persp,
          tone: tone,
          isAct: isAct
        };
      }

      projected.sort(function (a, b) { return a.z - b.z; });

      for (var k = 0; k < projected.length; k++) {
        var q = projected[k];
        var backFade = q.z < -0.15;
        var color = P.rule;
        var rad = 0.9;

        if (q.isAct) {
          color = P.act;
          rad = 2.05 * q.persp;
        } else if (backFade) {
          color = q.tone > 0.65 ? P.muted : P.rule;
          rad = 0.85 * q.persp;
        } else if (q.tone > 0.72) {
          color = P.bright;
          rad = 1.75 * q.persp;
        } else if (q.tone > 0.45) {
          color = P.ink;
          rad = 1.38 * q.persp;
        } else if (q.tone > 0.22) {
          color = P.muted;
          rad = 1.1 * q.persp;
        } else {
          color = P.rule;
          rad = 0.9 * q.persp;
        }

        ctx.fillStyle = color;
        ctx.beginPath();
        ctx.arc(q.sx, q.sy, clamp(rad, 0.75, 2.7), 0, Math.PI * 2);
        ctx.fill();
      }

      ctx.restore();
    }
  }

  /* ========================================================================
   * 04. <dot-reveal> — Horizontal Bayer/halftone scanline reveal (5x7 numeral)
   * ======================================================================== */
  class DotRevealElement extends DotMotionBase {
    static get observedAttributes() { return ["value", "caption", "duration"]; }

    constructor() {
      super();
      this._value = "+43%";
      this._caption = "THROUGHPUT DELTA · VERIFIED PASS";
      this._duration = 2.2;
      this._origin = 0;
      this._localRaf = 0;
      this._localStart = 0;

      this.shadowRoot.innerHTML =
        "<style>" + BASE_SHADOW_CSS +
        "canvas { height: 224px; }" +
        "</style>" +
        "<div class='frame'>" +
          "<canvas aria-hidden='true'></canvas>" +
          "<div class='bar-meta'>" +
            "<span class='mark' id='cap-lbl'>BAYER 4X4 HALFTONE SCANLINE</span>" +
            "<span id='stat-lbl'></span>" +
          "</div>" +
        "</div>";

      this._statLbl = this.shadowRoot.getElementById("stat-lbl");
      this._setupCanvas(this.shadowRoot.querySelector("canvas"), 224);
      this._syncAttrs();
    }

    get value() { return this._value; }
    set value(v) {
      this._value = String(v || "+43%");
      this.setAttribute("value", this._value);
    }

    get caption() { return this._caption; }
    set caption(v) {
      this._caption = String(v || "");
      this.setAttribute("caption", this._caption);
    }

    attributeChangedCallback() {
      this._syncAttrs();
      this.render(currentTime);
    }

    _syncAttrs() {
      this._value = (this.getAttribute("value") || "+43%").toUpperCase();
      this._caption = this.getAttribute("caption") || "THROUGHPUT DELTA · VERIFIED PASS";
      var d = parseFloat(this.getAttribute("duration"));
      this._duration = isFinite(d) && d > 0.2 ? d : 2.2;
      this._statLbl.innerHTML = "<span class='num'>" + this._value + "</span> · 5X7 MATRIX";
      this.setAttribute("aria-label", this._value + " " + this._caption);
    }

    _onDeterministicTime() {
      this._stopLocalReplay();
      this._origin = 0;
    }

    _stopLocalReplay() {
      if (this._localRaf) {
        cancelAnimationFrame(this._localRaf);
        this._localRaf = 0;
      }
      this._localStart = 0;
    }

    replay() {
      this._stopLocalReplay();
      if (playing) {
        this._origin = currentTime;
        this.render(currentTime);
      } else {
        // When global clock is paused, run a self-contained replay pass cleanly
        var self = this;
        this._localStart = 0;
        function run(now) {
          if (!self._localStart) self._localStart = now;
          var elapsed = (now - self._localStart) / 1000;
          self._renderAtLocal(elapsed);
          if (elapsed < self._duration + 0.08) {
            self._localRaf = requestAnimationFrame(run);
          } else {
            self._localRaf = 0;
          }
        }
        this._localRaf = requestAnimationFrame(run);
      }
      this.dispatchEvent(new CustomEvent("replay", { bubbles: true }));
    }

    disconnectedCallback() {
      this._stopLocalReplay();
      super.disconnectedCallback();
    }

    render(t) {
      if (this._localRaf) return;
      var rt = Math.max(0, t - this._origin);
      this._renderAtLocal(rt);
    }

    _renderAtLocal(rt) {
      this._syncSize();
      var ctx = this._ctx, w = this._w, h = this._h, dpr = this._dpr;
      if (!ctx || w <= 0 || h <= 0) return;

      var u = clamp(rt / this._duration, 0, 1);

      ctx.save();
      ctx.scale(dpr, dpr);
      ctx.fillStyle = P.plane;
      ctx.fillRect(0, 0, w, h);

      var text = this._value || "+43%";
      var charCols = 5, charRows = 7, gapCols = 2;
      var totalCols = text.length * charCols + Math.max(0, text.length - 1) * gapCols;

      var topZoneH = h - 66;
      var maxPitchW = (w - 48) / Math.max(1, totalCols + 4);
      var maxPitchH = (topZoneH - 28) / (charRows + 2);
      var pitch = clamp(Math.floor(Math.min(maxPitchW, maxPitchH)), 6, 16);
      var dotR = clamp(pitch * 0.34, 2.0, 5.2);

      // Background lattice columns spanning width for clean instrument texture
      var bgCols = Math.max(totalCols + 2, Math.floor((w - 28) / pitch));
      var bgRows = charRows + 2;
      var gridW = (bgCols - 1) * pitch;
      var gridH = (bgRows - 1) * pitch;
      var originX = Math.floor((w - gridW) / 2);
      var originY = Math.floor((topZoneH - gridH) / 2) + 4;

      var glyphStartCol = Math.floor((bgCols - totalCols) / 2);
      var glyphStartRow = 1;

      // Build bitmap lookup for the hero string
      var onMap = new Uint8Array(bgCols * bgRows);
      for (var ci = 0; ci < text.length; ci++) {
        var glyph = FONT5X7[text[ci]] || FONT5X7[" "];
        var baseC = glyphStartCol + ci * (charCols + gapCols);
        for (var gr = 0; gr < charRows; gr++) {
          var rowStr = glyph[gr];
          for (var gc = 0; gc < charCols; gc++) {
            if (rowStr[gc] === "1") {
              var col = baseC + gc;
              var row = glyphStartRow + gr;
              if (col >= 0 && col < bgCols && row >= 0 && row < bgRows) {
                onMap[row * bgCols + col] = 1;
              }
            }
          }
        }
      }

      // Horizontal Bayer halftone scanline sweeps top-to-bottom across the lattice
      var scanNorm = -0.18 + u * 1.42;
      var band = 0.34;
      var resolved = u >= 0.995;

      for (var r = 0; r < bgRows; r++) {
        var ny = r / Math.max(1, bgRows - 1);
        var cy = originY + r * pitch;
        var local = (scanNorm - ny) / band;

        for (var c = 0; c < bgCols; c++) {
          var cx = originX + c * pitch;
          var isGlyph = onMap[r * bgCols + c] === 1;
          var bayer = BAYER4[r & 3][c & 3] / 16;

          if (resolved) {
            if (isGlyph) {
              ctx.fillStyle = P.act;
              ctx.beginPath();
              ctx.arc(cx, cy, dotR, 0, Math.PI * 2);
              ctx.fill();
            } else {
              ctx.fillStyle = P.rule;
              ctx.beginPath();
              ctx.arc(cx, cy, Math.max(1.0, dotR * 0.36), 0, Math.PI * 2);
              ctx.fill();
            }
          } else if (local >= 1) {
            // Above scanline: sharp resolved
            ctx.fillStyle = isGlyph ? P.act : P.rule;
            var rr = isGlyph ? dotR : Math.max(1.0, dotR * 0.36);
            ctx.beginPath();
            ctx.arc(cx, cy, rr, 0, Math.PI * 2);
            ctx.fill();
          } else if (local > 0) {
            // Inside horizontal Bayer halftone dissolve band
            if (local > bayer) {
              var edgeFlash = (local - bayer) < 0.22;
              var tScale = clamp((local - bayer) / 0.35, 0.45, 1);
              if (isGlyph) {
                ctx.fillStyle = edgeFlash ? P.bright : P.act;
                ctx.beginPath();
                ctx.arc(cx, cy, dotR * tScale, 0, Math.PI * 2);
                ctx.fill();
              } else {
                ctx.fillStyle = edgeFlash ? P.muted : P.rule;
                ctx.beginPath();
                ctx.arc(cx, cy, Math.max(1.0, dotR * 0.42), 0, Math.PI * 2);
                ctx.fill();
              }
            } else {
              // Sparse unresolved halftone seed
              var seed = hash2(c, r, 41);
              if (seed > 0.72) {
                ctx.fillStyle = P.rule;
                ctx.beginPath();
                ctx.arc(cx, cy, Math.max(0.9, dotR * 0.32), 0, Math.PI * 2);
                ctx.fill();
              }
            }
          } else {
            // Below scanline: sparse ambient dot dust
            var pre = hash2(c, r, 13);
            if (pre > 0.84) {
              ctx.fillStyle = P.rule;
              ctx.beginPath();
              ctx.arc(cx, cy, Math.max(0.85, dotR * 0.28), 0, Math.PI * 2);
              ctx.fill();
            }
          }
        }
      }

      // Active crisp 1px horizontal scanline while resolving
      if (!resolved && scanNorm >= -0.04 && scanNorm <= 1.08) {
        var scanY = Math.round(originY + clamp(scanNorm, 0, 1) * gridH) + 0.5;
        ctx.strokeStyle = P.bright;
        ctx.lineWidth = 1;
        ctx.beginPath();
        ctx.moveTo(14, scanY);
        ctx.lineTo(w - 14, scanY);
        ctx.stroke();

        ctx.fillStyle = P.act;
        ctx.fillRect(10, scanY - 2, 4, 4);
        ctx.fillRect(w - 14, scanY - 2, 4, 4);
      }

      // Dotted rule separator (Pattern 26 §4.1: 1px dim dots at 9px pitch)
      var ruleY = topZoneH + 6;
      ctx.fillStyle = P.rule;
      for (var dx = 16; dx <= w - 16; dx += 9) {
        ctx.fillRect(dx, ruleY, 1.5, 1.5);
      }

      // Caption reveal below dotted rule
      var capU = clamp((u - 0.38) / 0.55, 0, 1);
      var capStr = this._caption;
      var shownLen = resolved ? capStr.length : Math.floor(capU * capStr.length);
      var capShown = capStr.slice(0, shownLen);

      ctx.font = "400 13px 'JetBrains Mono', ui-monospace, monospace";
      ctx.textAlign = "center";
      ctx.textBaseline = "middle";
      ctx.fillStyle = resolved ? P.ink : P.mutedLight;
      ctx.fillText(capShown, w * 0.5, ruleY + 26, w - 32);

      // Progress indicator tag top-right inside canvas
      ctx.font = "400 11px 'JetBrains Mono', ui-monospace, monospace";
      ctx.textAlign = "right";
      ctx.fillStyle = resolved ? P.muted : P.act;
      ctx.fillText(resolved ? "LOCKED" : ("SCAN " + Math.round(u * 100) + "%"), w - 14, 16);

      ctx.restore();
    }
  }

  /* ========================================================================
   * 05. <dot-topo> — Isometric 3D topographic contour peak + coordinate needle
   * ======================================================================== */
  // Marching-squares edge interpolation table
  var MS_EDGES = [
    [],
    [[3, 2]],
    [[2, 1]],
    [[3, 1]],
    [[0, 1]],
    [[0, 3], [2, 1]],
    [[0, 2]],
    [[0, 3]],
    [[0, 3]],
    [[0, 2]],
    [[0, 1], [3, 2]],
    [[0, 1]],
    [[3, 1]],
    [[2, 1]],
    [[3, 2]],
    []
  ];

  class DotTopoElement extends DotMotionBase {
    static get observedAttributes() { return ["label", "unit", "peak", "levels"]; }

    constructor() {
      super();
      this._label = "PEAK ELEVATION";
      this._unit = "M";
      this._peak = 482.4;
      this._levels = 13;

      this.shadowRoot.innerHTML =
        "<style>" + BASE_SHADOW_CSS +
        "canvas { height: 320px; }" +
        "</style>" +
        "<div class='frame'>" +
          "<canvas aria-hidden='true'></canvas>" +
          "<div class='bar-meta'>" +
            "<span class='mark' id='lbl'></span>" +
            "<span id='sub-lbl'>ISOMETRIC CONTOUR · MARCHING SQUARES</span>" +
          "</div>" +
        "</div>";

      this._lblEl = this.shadowRoot.getElementById("lbl");
      this._setupCanvas(this.shadowRoot.querySelector("canvas"), 320);
      this._syncAttrs();
    }

    attributeChangedCallback() {
      this._syncAttrs();
      this.render(currentTime);
    }

    _syncAttrs() {
      this._label = this.getAttribute("label") || "PEAK ELEVATION";
      this._unit = this.getAttribute("unit") || "M";
      var pk = parseFloat(this.getAttribute("peak"));
      this._peak = isFinite(pk) && pk > 0 ? pk : 482.4;
      var lv = parseInt(this.getAttribute("levels"), 10);
      this._levels = isFinite(lv) ? clamp(lv, 6, 20) : 13;
      this._lblEl.textContent = this._label;
    }

    _heightAt(u, v, t) {
      var cx = 0.08 * Math.sin(t * 0.42);
      var cy = -0.06 * Math.cos(t * 0.34);
      var breath = 1.0 + 0.065 * Math.sin(t * 0.85);
      var dMain = (u - cx) * (u - cx) + (v - cy) * (v - cy);
      var main = breath * Math.exp(-dMain / 0.23);

      var du1 = u + 0.44, dv1 = v - 0.30;
      var shoulder = 0.42 * Math.exp(-(du1 * du1 / 0.16 + dv1 * dv1 / 0.26));

      var du2 = u - 0.46, dv2 = v + 0.34;
      var ridge = 0.26 * Math.exp(-(du2 * du2 / 0.18 + dv2 * dv2 / 0.15));

      var ripple = 0.03 * Math.sin(u * 4.5 + t * 0.7) * Math.cos(v * 4.5 - t * 0.5) * Math.exp(-(u * u + v * v));
      return Math.max(0, main + shoulder + ridge + ripple);
    }

    render(t) {
      this._syncSize();
      var ctx = this._ctx, w = this._w, h = this._h, dpr = this._dpr;
      if (!ctx || w <= 0 || h <= 0) return;

      ctx.save();
      ctx.scale(dpr, dpr);
      ctx.fillStyle = P.plane;
      ctx.fillRect(0, 0, w, h);

      // Pattern 26 §4.1: subtle 16px dot-lattice backdrop
      ctx.fillStyle = P.rule;
      for (var gx = 16; gx < w - 8; gx += 16) {
        for (var gy = 16; gy < h - 32; gy += 16) {
          ctx.fillRect(gx, gy, 1, 1);
        }
      }

      var N = 40;
      var grid = new Float32Array((N + 1) * (N + 1));
      var maxH = 0, maxU = 0, maxV = 0;

      for (var j = 0; j <= N; j++) {
        var v = -1 + (2 * j) / N;
        for (var i = 0; i <= N; i++) {
          var u = -1 + (2 * i) / N;
          var val = this._heightAt(u, v, t);
          grid[j * (N + 1) + i] = val;
          if (val > maxH) {
            maxH = val;
            maxU = u;
            maxV = v;
          }
        }
      }

      var yaw = 0.58 + t * 0.14;
      var cosY = Math.cos(yaw), sinY = Math.sin(yaw);
      var midX = w * 0.5;
      var baseY = h * 0.67;
      var span = Math.min(w * 0.35, h * 0.45);
      var scaleX = span;
      var scaleY = span * 0.46;
      var elevScale = Math.min(h * 0.34, 108);

      function project(u, v, z) {
        var rx = u * cosY - v * sinY;
        var ry = u * sinY + v * cosY;
        return [
          midX + rx * scaleX,
          baseY + ry * scaleY - z * elevScale
        ];
      }

      // Base isometric footprint diamond
      var c0 = project(-1, -1, 0);
      var c1 = project(1, -1, 0);
      var c2 = project(1, 1, 0);
      var c3 = project(-1, 1, 0);
      ctx.strokeStyle = P.rule;
      ctx.lineWidth = 1;
      ctx.beginPath();
      ctx.moveTo(c0[0], c0[1]);
      ctx.lineTo(c1[0], c1[1]);
      ctx.lineTo(c2[0], c2[1]);
      ctx.lineTo(c3[0], c3[1]);
      ctx.closePath();
      ctx.stroke();

      // Cross-axis hairlines on base plane
      var axA = project(-1, 0, 0), axB = project(1, 0, 0);
      var ayA = project(0, -1, 0), ayB = project(0, 1, 0);
      ctx.setLineDash([2, 4]);
      ctx.beginPath();
      ctx.moveTo(axA[0], axA[1]); ctx.lineTo(axB[0], axB[1]);
      ctx.moveTo(ayA[0], ayA[1]); ctx.lineTo(ayB[0], ayB[1]);
      ctx.stroke();
      ctx.setLineDash([]);

      // Marching-squares isometric 3D contours
      var levels = this._levels;
      var step = 2 / N;

      for (var lv = 0; lv < levels; lv++) {
        var frac = (lv + 1) / (levels + 1);
        var iso = 0.08 + frac * (maxH - 0.11);

        // Color discipline: base contours in #2B2C31, mid in #70706E, upper crown in thin #FFD60A hairlines
        if (frac < 0.30) {
          ctx.strokeStyle = P.rule;
          ctx.lineWidth = 1;
        } else if (frac < 0.56) {
          ctx.strokeStyle = P.muted;
          ctx.lineWidth = 1;
        } else {
          ctx.strokeStyle = P.act;
          ctx.lineWidth = frac > 0.84 ? 1.15 : 0.9;
        }

        ctx.beginPath();
        for (var r = 0; r < N; r++) {
          var v0 = -1 + r * step;
          var v1 = v0 + step;
          var row0 = r * (N + 1);
          var row1 = row0 + (N + 1);

          for (var c = 0; c < N; c++) {
            var z0 = grid[row0 + c];     // top-left
            var z1 = grid[row0 + c + 1]; // top-right
            var z2 = grid[row1 + c + 1]; // bottom-right
            var z3 = grid[row1 + c];     // bottom-left

            var idx = (z0 >= iso ? 8 : 0) | (z1 >= iso ? 4 : 0) | (z2 >= iso ? 2 : 0) | (z3 >= iso ? 1 : 0);
            var segs = MS_EDGES[idx];
            if (!segs.length) continue;

            var u0 = -1 + c * step;
            var u1 = u0 + step;

            for (var s = 0; s < segs.length; s++) {
              var eA = segs[s][0], eB = segs[s][1];
              var pA = edgePt(eA, u0, u1, v0, v1, z0, z1, z2, z3, iso);
              var pB = edgePt(eB, u0, u1, v0, v1, z0, z1, z2, z3, iso);
              var sA = project(pA[0], pA[1], iso);
              var sB = project(pB[0], pB[1], iso);
              ctx.moveTo(sA[0], sA[1]);
              ctx.lineTo(sB[0], sB[1]);
            }
          }
        }
        ctx.stroke();
      }

      // Vertical coordinate needle through true peak summit
      var pBase = project(maxU, maxV, 0);
      var pPeak = project(maxU, maxV, maxH);
      var pTip = project(maxU, maxV, maxH + 0.24);
      var tipY = Math.max(22, pTip[1]);

      // Base footprint reticle
      ctx.strokeStyle = P.muted;
      ctx.lineWidth = 1;
      ctx.strokeRect(Math.round(pBase[0]) - 3.5, Math.round(pBase[1]) - 3.5, 7, 7);

      // Needle stem
      var nx = Math.round(pPeak[0]) + 0.5;
      ctx.strokeStyle = P.bright;
      ctx.lineWidth = 1;
      ctx.beginPath();
      ctx.moveTo(nx, pBase[1]);
      ctx.lineTo(nx, tipY);
      ctx.stroke();

      // Summit apex square dot
      ctx.fillStyle = P.act;
      ctx.fillRect(nx - 2.5, Math.round(pPeak[1]) - 2.5, 5, 5);

      // Leader line + tabular elevation plaque
      var liveElev = (this._peak * (maxH / 1.08)).toFixed(1);
      var tagText = liveElev + " " + this._unit;
      ctx.font = "700 12px 'JetBrains Mono', ui-monospace, monospace";
      var tw = Math.ceil(ctx.measureText(tagText).width) + 14;
      var goLeft = nx + 18 + tw > w - 12;
      var lx1 = goLeft ? nx - 16 : nx + 16;
      var boxX = goLeft ? lx1 - tw : lx1;
      var boxY = Math.max(12, Math.round(tipY) - 11);

      ctx.strokeStyle = P.bright;
      ctx.beginPath();
      ctx.moveTo(nx, Math.round(tipY) + 0.5);
      ctx.lineTo(lx1, Math.round(tipY) + 0.5);
      ctx.stroke();

      ctx.fillStyle = P.ground;
      ctx.fillRect(boxX, boxY, tw, 22);
      ctx.strokeStyle = P.rule;
      ctx.strokeRect(boxX + 0.5, boxY + 0.5, tw - 1, 21);

      ctx.fillStyle = P.act;
      ctx.textAlign = "left";
      ctx.textBaseline = "middle";
      ctx.fillText(tagText, boxX + 7, boxY + 11.5);

      // Bottom tabular telemetry strip drawn directly on canvas
      var azDeg = String(Math.round((((yaw * 180 / Math.PI) % 360) + 360) % 360)).padStart(3, "0");
      var xFmt = (maxU >= 0 ? "+" : "") + maxU.toFixed(2);
      var yFmt = (maxV >= 0 ? "+" : "") + maxV.toFixed(2);
      var readStr = "Z " + liveElev + " " + this._unit + "  ·  X " + xFmt + "  ·  Y " + yFmt + "  ·  AZ " + azDeg + "\u00B0";

      ctx.fillStyle = P.ground;
      ctx.fillRect(0, h - 28, w, 28);
      ctx.strokeStyle = P.rule;
      ctx.beginPath();
      ctx.moveTo(0, h - 27.5);
      ctx.lineTo(w, h - 27.5);
      ctx.stroke();

      ctx.font = "400 12px 'JetBrains Mono', ui-monospace, monospace";
      ctx.fillStyle = P.ink;
      ctx.textAlign = "center";
      ctx.textBaseline = "middle";
      ctx.fillText(readStr, w * 0.5, h - 13.5, w - 20);

      ctx.restore();
    }
  }

  function interp(a, b, iso) {
    var d = b - a;
    if (Math.abs(d) < 1e-6) return 0.5;
    return clamp((iso - a) / d, 0, 1);
  }

  function edgePt(e, u0, u1, v0, v1, z0, z1, z2, z3, iso) {
    if (e === 0) return [u0 + interp(z0, z1, iso) * (u1 - u0), v0];
    if (e === 1) return [u1, v0 + interp(z1, z2, iso) * (v1 - v0)];
    if (e === 2) return [u0 + interp(z3, z2, iso) * (u1 - u0), v1];
    return [u0, v0 + interp(z0, z3, iso) * (v1 - v0)];
  }

  function defineSafe(name, ctor) {
    if (!customElements.get(name)) customElements.define(name, ctor);
  }

  defineSafe("dot-bar", DotBarElement);
  defineSafe("dot-confirm", DotConfirmElement);
  defineSafe("dot-orb", DotOrbElement);
  defineSafe("dot-reveal", DotRevealElement);
  defineSafe("dot-topo", DotTopoElement);
})();
