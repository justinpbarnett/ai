import type { StyleDefinitionInput } from "@opentui/core";
import type { Tone } from "./schema.ts";

export interface TonePalette {
  fg: string;
  bg: string;
  border: string;
  pillBg: string;
}

export const THEME = {
  bgRoot: "#0a0e14",
  bgPanel: "#0f151f",
  bgElevated: "#161f2e",
  bgInput: "#111824",
  bgInputFocused: "#162235",
  bgRowAlt: "#0c121b",
  bgRowSelected: "#112b3c",
  borderSubtle: "#233044",
  borderMuted: "#1a2434",
  borderFocused: "#38bdf8",
  textBright: "#f8fafc",
  textPrimary: "#e6edf3",
  textSecondary: "#94a3b8",
  textMuted: "#64748b",
  diffAddedFg: "#34d399",
  diffAddedBg: "#0b241b",
  diffRemovedFg: "#fb7185",
  diffRemovedBg: "#2b121a",
  diffHunkFg: "#38bdf8",
  diffHunkBg: "#101d30",
  diffMetaFg: "#fbbf24",
  diffMetaBg: "#161f2e",
  diffContextFg: "#cbd5e1",
} as const;

export const TONE_PALETTE: Record<Tone, TonePalette> = {
  neutral: { fg: "#cbd5e1", bg: "#141c29", border: "#28364d", pillBg: "#1b2638" },
  accent: { fg: "#22d3ee", bg: "#0d2533", border: "#0891b2", pillBg: "#113347" },
  info: { fg: "#38bdf8", bg: "#0e2438", border: "#0284c7", pillBg: "#12314d" },
  success: { fg: "#34d399", bg: "#0c281f", border: "#059669", pillBg: "#10382a" },
  warning: { fg: "#fbbf24", bg: "#291f0a", border: "#d97706", pillBg: "#3b2c0d" },
  danger: { fg: "#fb7185", bg: "#2c1119", border: "#e11d48", pillBg: "#3f1723" },
};

export function toneStyle(tone?: Tone): TonePalette {
  return TONE_PALETTE[tone ?? "neutral"];
}

export const MARKDOWN_SYNTAX_STYLES: Record<string, StyleDefinitionInput> = {
  default: { fg: THEME.textPrimary },
  "markup.heading": { fg: "#38bdf8", bold: true },
  "markup.heading.1": { fg: "#22d3ee", bold: true },
  "markup.heading.2": { fg: "#38bdf8", bold: true },
  "markup.heading.3": { fg: "#a78bfa", bold: true },
  "markup.strong": { fg: THEME.textBright, bold: true },
  "markup.italic": { fg: "#cbd5e1", italic: true },
  "markup.raw": { fg: "#fbbf24", bg: "#171d29" },
  "markup.raw.block": { fg: "#e2e8f0", bg: "#111824" },
  "markup.list": { fg: "#34d399" },
  "markup.quote": { fg: "#94a3b8", italic: true },
  "markup.link": { fg: "#22d3ee", underline: true },
  "markup.link.url": { fg: "#64748b" },
  conceal: { fg: "#475569" },
};
