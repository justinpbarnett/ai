import { describe, expect, test } from "bun:test";
import { testRender } from "@opentui/react/test-utils";
import { act } from "react";
import { RexCanvasApp } from "../src/App.tsx";
import type { RexCanvasSpec } from "../src/schema.ts";
import {
  DEFAULT_THEME,
  getMarkdownSyntaxStyles,
  getTheme,
  PATTERN26_THEME,
  SLATE_THEME,
  THEME,
  toneStyle,
} from "../src/theme.ts";

(globalThis as Record<string, unknown>).IS_REACT_ACT_ENVIRONMENT = true;

function parseHexRgb(hex: string): [number, number, number] {
  const m = /^#([0-9a-fA-F]{6})$/.exec(hex.trim());
  if (!m) throw new Error(`Invalid hex color: ${hex}`);
  const val = Number.parseInt(m[1]!, 16);
  return [(val >> 16) & 0xff, (val >> 8) & 0xff, val & 0xff];
}

function relativeLuminance(hex: string): number {
  const [r, g, b] = parseHexRgb(hex).map((ch) => {
    const s = ch / 255;
    return s <= 0.03928 ? s / 12.92 : Math.pow((s + 0.055) / 1.055, 2.4);
  });
  return 0.2126 * r! + 0.7152 * g! + 0.0722 * b!;
}

function contrastRatio(fgHex: string, bgHex: string): number {
  const l1 = relativeLuminance(fgHex);
  const l2 = relativeLuminance(bgHex);
  const lighter = Math.max(l1, l2);
  const darker = Math.min(l1, l2);
  return (lighter + 0.05) / (darker + 0.05);
}

function rgbaToHex(rgba: { toInts(): number[] }): string {
  const [r, g, b] = rgba.toInts();
  return (
    "#" +
    [r ?? 0, g ?? 0, b ?? 0]
      .map((n) => n.toString(16).padStart(2, "0"))
      .join("")
      .toUpperCase()
  );
}

function makeThemeSpec(theme?: "pattern26" | "slate"): RexCanvasSpec {
  return {
    title: "Pattern 26 Review",
    subtitle: "fix/theme -> main · @justinpbarnett",
    badge: { text: "OPEN", tone: "accent" },
    ...(theme ? { theme } : {}),
    initial_form: { note: "" },
    tabs: [
      {
        id: "main",
        label: "PR",
        body: [
          {
            type: "row",
            children: [
              { type: "kpi", label: "Files", value: 2, delta: "with diff", tone: "info" },
              { type: "kpi", label: "CI", value: "2/2 pass", delta: "all green", tone: "success" },
              { type: "kpi", label: "Status", value: "OPEN", delta: "#84", tone: "accent" },
            ],
          },
          {
            type: "table",
            id: "files",
            title: "Files (2)",
            columns: [
              { key: "op", label: "Op", width: 4, hide_narrow: true },
              { key: "file", label: "File" },
            ],
            rows: [
              { op: "MOD", file: "src/theme.ts" },
              { op: "MOD", file: "src/App.tsx" },
            ],
          },
          {
            type: "input",
            name: "note",
            label: "Review Note",
            placeholder: "LGTM...",
          },
          {
            type: "row",
            children: [
              { type: "button", label: "Ship", tone: "accent", action: { type: "reload" } },
              { type: "button", label: "Hold", tone: "danger", action: { type: "reload" } },
            ],
          },
          {
            type: "diff",
            title: "src/theme.ts",
            diff: "--- a/src/theme.ts\n+++ b/src/theme.ts\n@@ -1,2 +1,2 @@\n-old = 1\n+new = 2\n",
          },
        ],
      },
      {
        id: "act",
        label: "Act",
        badge: "1",
        body: [{ type: "text", content: "Action pane", tone: "warning" }],
      },
    ],
  };
}

describe("Pattern 26 theme tokens, contrast, and rendering", () => {
  test("defaults to pattern26 with exact tokens from design standard", () => {
    expect(DEFAULT_THEME).toBe("pattern26");
    expect(THEME).toBe(PATTERN26_THEME);
    expect(getTheme()).toBe(PATTERN26_THEME);
    expect(getTheme("pattern26")).toBe(PATTERN26_THEME);
    expect(getTheme("slate")).toBe(SLATE_THEME);

    expect(PATTERN26_THEME.bgRoot).toBe("#0B0C0E");
    expect(PATTERN26_THEME.bgPanel).toBe("#141517");
    expect(PATTERN26_THEME.bgElevated).toBe("#1C1D20");
    expect(PATTERN26_THEME.bgRowSelected).toBe("#262624");
    expect(PATTERN26_THEME.borderSubtle).toBe("#2B2C31");
    expect(PATTERN26_THEME.textBright).toBe("#F2F2F0");
    expect(PATTERN26_THEME.textPrimary).toBe("#E7E5DF");
    expect(PATTERN26_THEME.textSecondary).toBe("#A9A9A5");
    expect(PATTERN26_THEME.textMuted).toBe("#9C9A93");
    expect(PATTERN26_THEME.borderFocused).toBe("#FFD60A");
    expect(PATTERN26_THEME.diffAddedFg).toBe("#22C55E");
    expect(PATTERN26_THEME.diffRemovedFg).toBe("#E5484D");
    expect(PATTERN26_THEME.diffHunkFg).toBe("#FFD60A");
    expect(PATTERN26_THEME.borderStyle).toBe("single");
    expect(PATTERN26_THEME.activeBorderStyle).toBe("heavy");
    expect(PATTERN26_THEME.brandMark).toBe("■");

    expect(toneStyle("accent").fg).toBe("#FFD60A");
    expect(toneStyle("accent").badgeBg).toBe("#FFD60A");
    expect(toneStyle("accent").badgeFg).toBe("#0B0C0E");
    expect(toneStyle("success").fg).toBe("#22C55E");
    expect(toneStyle("warning").fg).toBe("#FFD60A");
    expect(toneStyle("danger").fg).toBe("#E5484D");
    expect(toneStyle("danger").border).toBe("#DC143C");

    const md = getMarkdownSyntaxStyles(PATTERN26_THEME);
    expect(md["markup.heading.1"]).toEqual({ fg: "#FFD60A", bold: true });
    expect(md["markup.link"]).toEqual({ fg: "#E7E5DF", underline: true });
  });

  test("meets WCAG AA (>= 4.5:1) contrast across all Pattern 26 text, diff, and tone pairs", () => {
    const pairs: Array<[string, string, string]> = [
      ["textBright/bgRoot", PATTERN26_THEME.textBright, PATTERN26_THEME.bgRoot],
      ["textPrimary/bgRoot", PATTERN26_THEME.textPrimary, PATTERN26_THEME.bgRoot],
      ["textSecondary/bgRoot", PATTERN26_THEME.textSecondary, PATTERN26_THEME.bgRoot],
      ["textMuted/bgRoot", PATTERN26_THEME.textMuted, PATTERN26_THEME.bgRoot],
      ["textPrimary/bgPanel", PATTERN26_THEME.textPrimary, PATTERN26_THEME.bgPanel],
      ["textSecondary/bgPanel", PATTERN26_THEME.textSecondary, PATTERN26_THEME.bgPanel],
      ["textMuted/bgPanel", PATTERN26_THEME.textMuted, PATTERN26_THEME.bgPanel],
      ["textSecondary/bgElevated", PATTERN26_THEME.textSecondary, PATTERN26_THEME.bgElevated],
      ["textBright/bgInput", PATTERN26_THEME.textBright, PATTERN26_THEME.bgInput],
      ["textMuted/bgInput", PATTERN26_THEME.textMuted, PATTERN26_THEME.bgInput],
      ["selectedRow/bgRowSelected", PATTERN26_THEME.tones.accent.fg, PATTERN26_THEME.bgRowSelected],
      ["diffAdded", PATTERN26_THEME.diffAddedFg, PATTERN26_THEME.diffAddedBg],
      ["diffRemoved", PATTERN26_THEME.diffRemovedFg, PATTERN26_THEME.diffRemovedBg],
      ["diffHunk", PATTERN26_THEME.diffHunkFg, PATTERN26_THEME.diffHunkBg],
      ["diffMeta", PATTERN26_THEME.diffMetaFg, PATTERN26_THEME.diffMetaBg],
      ["diffContext", PATTERN26_THEME.diffContextFg, PATTERN26_THEME.bgPanel],
    ];

    for (const [toneName, pal] of Object.entries(PATTERN26_THEME.tones)) {
      pairs.push([`tone.${toneName}.bg`, pal.fg, pal.bg]);
      pairs.push([`tone.${toneName}.pillBg`, pal.fg, pal.pillBg]);
      pairs.push([`tone.${toneName}.badge`, pal.badgeFg, pal.badgeBg]);
    }

    for (const [label, fg, bg] of pairs) {
      const ratio = contrastRatio(fg, bg);
      expect(ratio, `${label} (${fg} on ${bg}) contrast ${ratio.toFixed(2)}:1`).toBeGreaterThanOrEqual(4.5);
    }
  });

  test("renders Pattern 26 square borders and hex colors in 44x32 mobile and 96x32 desktop, and supports slate opt-in", async () => {
    const mobile = await testRender(<RexCanvasApp initialSpec={makeThemeSpec()} />, {
      width: 44,
      height: 36,
    });
    try {
      await act(async () => {
        await mobile.renderOnce();
      });
      const mFrame = mobile.captureCharFrame();
      for (const ln of mFrame.split("\n")) {
        expect(ln.length).toBeLessThanOrEqual(44);
      }
      // Sharp Pattern 26 corners (single + heavy active), zero rounded corners
      expect(mFrame).toContain("■ Pattern 26 Review");
      expect(mFrame).toContain("┏");
      expect(mFrame).toContain("┌");
      expect(mFrame).not.toContain("╭");
      expect(mFrame).not.toContain("╰");

      const spans = mobile.captureSpans();
      const fgColors = new Set<string>();
      const bgColors = new Set<string>();
      for (const line of spans.lines) {
        for (const span of line.spans) {
          fgColors.add(rgbaToHex(span.fg));
          bgColors.add(rgbaToHex(span.bg));
        }
      }
      expect(bgColors.has("#0B0C0E")).toBe(true);
      expect(bgColors.has("#141517")).toBe(true);
      expect(bgColors.has("#FFD60A")).toBe(true); // inverted header OPEN badge
      expect(fgColors.has("#FFD60A")).toBe(true);
      expect(fgColors.has("#22C55E")).toBe(true);
      expect(fgColors.has("#E5484D")).toBe(true);
    } finally {
      await mobile.dispose();
    }

    const desktop = await testRender(<RexCanvasApp initialSpec={makeThemeSpec()} />, {
      width: 96,
      height: 36,
    });
    try {
      await act(async () => {
        await desktop.renderOnce();
      });
      const dFrame = desktop.captureCharFrame();
      expect(dFrame).toContain("p26 · rex-canvas");
      expect(dFrame).not.toContain("╭");
    } finally {
      await desktop.dispose();
    }

    const slate = await testRender(<RexCanvasApp initialSpec={makeThemeSpec("slate")} />, {
      width: 58,
      height: 28,
    });
    try {
      await act(async () => {
        await slate.renderOnce();
      });
      const sFrame = slate.captureCharFrame();
      expect(sFrame).toContain("◆ Pattern 26 Review");
      expect(sFrame).toContain("╭");
    } finally {
      await slate.dispose();
    }
  });
});
