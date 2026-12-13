import type { BorderStyle, StyleDefinitionInput } from "@opentui/core";
import type { ThemeName, Tone } from "./schema.ts";

export interface TonePalette {
  fg: string;
  bg: string;
  border: string;
  pillBg: string;
  badgeFg: string;
  badgeBg: string;
}

export interface CanvasTheme {
  name: ThemeName;
  brandMark: string;
  borderStyle: BorderStyle;
  activeBorderStyle: BorderStyle;
  footerTag: string;
  bgRoot: string;
  bgPanel: string;
  bgElevated: string;
  bgInput: string;
  bgInputFocused: string;
  bgRowAlt: string;
  bgRowSelected: string;
  borderSubtle: string;
  borderMuted: string;
  borderInput: string;
  borderFocused: string;
  textBright: string;
  textPrimary: string;
  textSecondary: string;
  textMuted: string;
  diffTitleFg: string;
  diffAddedFg: string;
  diffAddedBg: string;
  diffRemovedFg: string;
  diffRemovedBg: string;
  diffHunkFg: string;
  diffHunkBg: string;
  diffMetaFg: string;
  diffMetaBg: string;
  diffContextFg: string;
  tones: Record<Tone, TonePalette>;
}

export const DEFAULT_THEME: ThemeName = "pattern26";

/**
 * Pattern 26 screen & instrument-brutalism palette grounded in:
 * - ~/dev/design/STANDARD.md (§1.2 Screen, §4.1 Static reference boards)
 * - ~/dev/design/decisions.md (lines 37, 86, 103)
 * - skills/pattern-html/kit/style.css
 * - skills/x/scripts/render_card.py
 */
export const PATTERN26_THEME: CanvasTheme = {
  name: "pattern26",
  brandMark: "■",
  borderStyle: "single",
  activeBorderStyle: "heavy",
  footerTag: "p26 · rex-canvas",
  bgRoot: "#0B0C0E",
  bgPanel: "#141517",
  bgElevated: "#1C1D20",
  bgInput: "#0E0F11",
  bgInputFocused: "#1C1D20",
  bgRowAlt: "#101113",
  bgRowSelected: "#262624",
  borderSubtle: "#2B2C31",
  borderMuted: "#232428",
  borderInput: "#70706E",
  borderFocused: "#FFD60A",
  textBright: "#F2F2F0",
  textPrimary: "#E7E5DF",
  textSecondary: "#A9A9A5",
  textMuted: "#9C9A93",
  diffTitleFg: "#F2F2F0",
  diffAddedFg: "#22C55E",
  diffAddedBg: "#0B1A11",
  diffRemovedFg: "#E5484D",
  diffRemovedBg: "#180A0C",
  diffHunkFg: "#FFD60A",
  diffHunkBg: "#1B180A",
  diffMetaFg: "#A9A9A5",
  diffMetaBg: "#1C1D20",
  diffContextFg: "#E7E5DF",
  tones: {
    neutral: {
      fg: "#E7E5DF",
      bg: "#141517",
      border: "#2B2C31",
      pillBg: "#1C1D20",
      badgeFg: "#E7E5DF",
      badgeBg: "#2B2C31",
    },
    accent: {
      fg: "#FFD60A",
      bg: "#141517",
      border: "#FFD60A",
      pillBg: "#262624",
      badgeFg: "#0B0C0E",
      badgeBg: "#FFD60A",
    },
    info: {
      fg: "#F2F2F0",
      bg: "#141517",
      border: "#9C9A93",
      pillBg: "#1C1D20",
      badgeFg: "#0B0C0E",
      badgeBg: "#E7E5DF",
    },
    success: {
      fg: "#22C55E",
      bg: "#0B1A11",
      border: "#22C55E",
      pillBg: "#0B1A11",
      badgeFg: "#0B0C0E",
      badgeBg: "#22C55E",
    },
    warning: {
      fg: "#FFD60A",
      bg: "#1B180A",
      border: "#FFD60A",
      pillBg: "#1B180A",
      badgeFg: "#0B0C0E",
      badgeBg: "#FFD60A",
    },
    danger: {
      fg: "#E5484D",
      bg: "#180A0C",
      border: "#DC143C",
      pillBg: "#180A0C",
      badgeFg: "#0B0C0E",
      badgeBg: "#E5484D",
    },
  },
};

export const SLATE_THEME: CanvasTheme = {
  name: "slate",
  brandMark: "◆",
  borderStyle: "rounded",
  activeBorderStyle: "rounded",
  footerTag: "rex-canvas",
  bgRoot: "#0a0e14",
  bgPanel: "#0f151f",
  bgElevated: "#161f2e",
  bgInput: "#111824",
  bgInputFocused: "#162235",
  bgRowAlt: "#0c121b",
  bgRowSelected: "#112b3c",
  borderSubtle: "#233044",
  borderMuted: "#1a2434",
  borderInput: "#233044",
  borderFocused: "#38bdf8",
  textBright: "#f8fafc",
  textPrimary: "#e6edf3",
  textSecondary: "#94a3b8",
  textMuted: "#64748b",
  diffTitleFg: "#38bdf8",
  diffAddedFg: "#34d399",
  diffAddedBg: "#0b241b",
  diffRemovedFg: "#fb7185",
  diffRemovedBg: "#2b121a",
  diffHunkFg: "#38bdf8",
  diffHunkBg: "#101d30",
  diffMetaFg: "#fbbf24",
  diffMetaBg: "#161f2e",
  diffContextFg: "#cbd5e1",
  tones: {
    neutral: {
      fg: "#cbd5e1",
      bg: "#141c29",
      border: "#28364d",
      pillBg: "#1b2638",
      badgeFg: "#cbd5e1",
      badgeBg: "#1b2638",
    },
    accent: {
      fg: "#22d3ee",
      bg: "#0d2533",
      border: "#0891b2",
      pillBg: "#113347",
      badgeFg: "#22d3ee",
      badgeBg: "#113347",
    },
    info: {
      fg: "#38bdf8",
      bg: "#0e2438",
      border: "#0284c7",
      pillBg: "#12314d",
      badgeFg: "#38bdf8",
      badgeBg: "#12314d",
    },
    success: {
      fg: "#34d399",
      bg: "#0c281f",
      border: "#059669",
      pillBg: "#10382a",
      badgeFg: "#34d399",
      badgeBg: "#10382a",
    },
    warning: {
      fg: "#fbbf24",
      bg: "#291f0a",
      border: "#d97706",
      pillBg: "#3b2c0d",
      badgeFg: "#fbbf24",
      badgeBg: "#3b2c0d",
    },
    danger: {
      fg: "#fb7185",
      bg: "#2c1119",
      border: "#e11d48",
      pillBg: "#3f1723",
      badgeFg: "#fb7185",
      badgeBg: "#3f1723",
    },
  },
};

export const THEMES: Record<ThemeName, CanvasTheme> = {
  pattern26: PATTERN26_THEME,
  slate: SLATE_THEME,
};

export const THEME: CanvasTheme = PATTERN26_THEME;
export const TONE_PALETTE: Record<Tone, TonePalette> = PATTERN26_THEME.tones;

export function getTheme(name?: ThemeName): CanvasTheme {
  return name && name in THEMES ? THEMES[name] : PATTERN26_THEME;
}

export function toneStyle(tone?: Tone, theme: CanvasTheme | ThemeName = PATTERN26_THEME): TonePalette {
  const resolved = typeof theme === "string" ? getTheme(theme) : theme;
  return resolved.tones[tone ?? "neutral"];
}

export function getMarkdownSyntaxStyles(
  theme: CanvasTheme = PATTERN26_THEME
): Record<string, StyleDefinitionInput> {
  if (theme.name === "slate") {
    return {
      default: { fg: theme.textPrimary },
      "markup.heading": { fg: "#38bdf8", bold: true },
      "markup.heading.1": { fg: "#22d3ee", bold: true },
      "markup.heading.2": { fg: "#38bdf8", bold: true },
      "markup.heading.3": { fg: "#a78bfa", bold: true },
      "markup.strong": { fg: theme.textBright, bold: true },
      "markup.italic": { fg: "#cbd5e1", italic: true },
      "markup.raw": { fg: "#fbbf24", bg: "#171d29" },
      "markup.raw.block": { fg: "#e2e8f0", bg: "#111824" },
      "markup.list": { fg: "#34d399" },
      "markup.quote": { fg: "#94a3b8", italic: true },
      "markup.link": { fg: "#22d3ee", underline: true },
      "markup.link.url": { fg: "#64748b" },
      conceal: { fg: "#475569" },
    };
  }
  return {
    default: { fg: theme.textPrimary },
    "markup.heading": { fg: theme.textBright, bold: true },
    "markup.heading.1": { fg: theme.tones.accent.fg, bold: true },
    "markup.heading.2": { fg: theme.textBright, bold: true },
    "markup.heading.3": { fg: theme.textPrimary, bold: true },
    "markup.strong": { fg: theme.textBright, bold: true },
    "markup.italic": { fg: theme.textPrimary, italic: true },
    "markup.raw": { fg: theme.tones.accent.fg, bg: theme.bgElevated },
    "markup.raw.block": { fg: theme.textPrimary, bg: theme.bgInput },
    "markup.list": { fg: theme.tones.accent.fg },
    "markup.quote": { fg: theme.textMuted, italic: true },
    "markup.link": { fg: theme.textPrimary, underline: true },
    "markup.link.url": { fg: theme.textMuted },
    conceal: { fg: "#70706E" },
  };
}

export const MARKDOWN_SYNTAX_STYLES: Record<string, StyleDefinitionInput> =
  getMarkdownSyntaxStyles(PATTERN26_THEME);

// Workshop V2. Keep the standard Slate palette unchanged for other canvas views.
export const TASKS_THEME = {
  ...SLATE_THEME,
  bgRoot: "#0C0E10",
  bgPanel: "#141619",
  bgRowSelected: "#191F24",
  borderSubtle: "#262A30",
  borderMuted: "#435059",
  textPrimary: "#EDEDEF",
  textMuted: "#8A9099",
  borderFocused: "#E5A93C",
  diffAddedFg: "#22C55E",
  diffRemovedFg: "#E5484D",
};
