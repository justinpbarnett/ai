(function () {
  "use strict";
  const E = window.ExplainerEngine;
  const fonts = {
    mono: '"IBM Plex Mono", "SF Mono", "Menlo", monospace',
    head: '"Barlow Condensed", "Avenir Next Condensed", "Arial Narrow", sans-serif'
  };
  // Every leaf is a string, so freezing each palette and the index freezes the tree.
  function palette(colors) {
    return Object.freeze({ ...fonts, voidBg: colors.ink, slateBg: colors.slate,
      chipBg: colors.slate, secStampBg: colors.slate, whiteBody: colors.white,
      softHi: colors.soft, friendly: colors.cyan, ally: colors.cyan,
      selected: colors.white, combat: colors.yellow, buffer: colors.amber,
      hostile: colors.red, ordnancePlayer: colors.cyan, ordnancePlayerHi: colors.bright,
      sensor: colors.cyan, umbra: colors.cyan, friendlyTagBg: colors.slate,
      friendlyTagText: colors.bright, hostileTagBg: colors.slate,
      hostileTagText: colors.bright, critBg: colors.red, critText: colors.bright,
      pwrOvlBg: colors.red, pwrOvlText: colors.bright, tactBg: colors.slate,
      tactText: colors.bright, infoBg: colors.slate, infoText: colors.bright,
      orderRed: colors.red, focusRed: colors.red, spillover: colors.amber,
      spillRed: colors.textRed, glowCyan: colors.cyan, glowAmber: colors.amber,
      glowRed: colors.focusRed || colors.red, glowYellow: colors.yellow, ...colors });
  }
  E.Themes = Object.freeze({
    probe: palette({
      ink: "#07080a", voidBg: "#07080a", panelBg: "#0b0d11", slate: "#0e1013",
      slateBg: "#0e1013", chipBg: "#12161c", secStampBg: "#161b22", line: "#252a30",
      bright: "#f4f7fa", white: "#f4f7fa", whiteBody: "#d8e0e8",
      soft: "#b0bcc8", softHi: "#b8c4d0",
      friendly: "#3b9eff", cyan: "#3b9eff", glowCyan: "#7cc4ff",
      ordnancePlayer: "#4da6ff", ordnancePlayerHi: "#7cc4ff",
      ally: "#39d98a", sensor: "#6e9bc4", umbra: "#8ab4d8",
      selected: "#f4f7fa", combat: "#f2c200", yellow: "#f2c200",
      buffer: "#ffb456", amber: "#ffb456",
      hostile: "#e5484d", red: "#e5484d", textRed: "#ffd6d8",
      orderRed: "#f23d38", spillover: "#ff6b2b", spillRed: "#ff6b2b",
      focusRed: "#ff2a24", glowRed: "#ff6c64",
      friendlyTagBg: "#0a1420", friendlyTagText: "#d6eaff",
      hostileTagBg: "#2b0b0d", hostileTagText: "#ffd6d8",
      critBg: "#b82228", critText: "#fff2f2",
      pwrOvlBg: "#9e1f24", pwrOvlText: "#fff0f1",
      tactBg: "#2b2205", tactText: "#fff5cc",
      infoBg: "#122b45", infoText: "#e6f3ff",
      calloutBg: "rgba(11, 13, 17, 0.94)", gridLine: "rgba(37, 42, 48, 0.24)",
      gridTick: "rgba(70, 78, 88, 0.55)", rangeArc: "rgba(37, 42, 48, 0.28)"
    }),
    pattern: palette({
      parchment: "#f7f4ee", ink: "#18181b", muted: "#52525b", accent: "#b45309",
      signal: "#0f766e", alert: "#b91c1c", panelBg: "#f7f4ee", slate: "#ebe6dc",
      line: "#d2cbbc", bright: "#18181b", white: "#18181b", soft: "#52525b",
      cyan: "#0f766e", yellow: "#b45309", amber: "#b45309", red: "#b91c1c",
      textRed: "#b91c1c", calloutBg: "rgba(247,244,238,0.96)",
      gridLine: "rgba(24,24,27,0.08)", gridTick: "rgba(24,24,27,0.3)",
      rangeArc: "rgba(24,24,27,0.12)"
    }),
    minimal: palette({
      ink: "#0a0a0c", panelBg: "#141418", slate: "#141418", line: "#2e2e36",
      bright: "#f5f5f5", white: "#ffffff", soft: "#a1a1aa", cyan: "#38bdf8",
      yellow: "#ffffff", amber: "#f59e0b", red: "#ef4444", textRed: "#f5f5f5",
      calloutBg: "rgba(20,20,24,0.96)", gridLine: "rgba(46,46,54,0.3)",
      gridTick: "rgba(161,161,170,0.4)", rangeArc: "rgba(46,46,54,0.4)"
    })
  });
  E.getTheme = (name = "probe") => Object.hasOwn(E.Themes, name) ? E.Themes[name] : E.Themes.probe;
})();
