(function () {
  "use strict";
  const E = window.ExplainerEngine;
  const fonts = {
    mono: '"IBM Plex Mono", "SF Mono", "Menlo", monospace',
    head: '"Barlow Condensed", "Avenir Next Condensed", "Arial Narrow", sans-serif'
  };
  // Every leaf is a string, so freezing each palette and the index freezes the tree.
  function palette(colors) {
    return Object.freeze({ ...fonts, orderRed: colors.red, focusRed: colors.red,
      spillRed: colors.textRed, glowCyan: colors.cyan, glowAmber: colors.amber,
      glowRed: colors.focusRed || colors.red, glowYellow: colors.yellow, ...colors });
  }
  E.Themes = Object.freeze({
    probe: palette({
      ink: "#07080a", panelBg: "#0b0d11", slate: "#0e1013", line: "#252a30",
      bright: "#e6e4dc", white: "#c5c9cc", soft: "#9aa2ab", cyan: "#6ddbf1",
      yellow: "#f2c200", amber: "#ffb456", red: "#e5484d", textRed: "#ff746c",
      orderRed: "#f23d38", spillRed: "#ff6c64", focusRed: "#ff3329",
      calloutBg: "rgba(11, 13, 17, 0.94)", gridLine: "rgba(37, 42, 48, 0.30)",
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
