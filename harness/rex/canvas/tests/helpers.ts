import type { testRender } from "@opentui/react/test-utils";
import { act } from "react";
import type { RexCanvasSpec, RexNode, RexTabSpec } from "../src/schema.ts";

(globalThis as Record<string, unknown>).IS_REACT_ACT_ENVIRONMENT = true;

type CanvasSetup = Awaited<ReturnType<typeof testRender>>;

export async function renderCanvas(setup: CanvasSetup, { flush = false } = {}): Promise<string> {
  await act(async () => {
    if (flush) await setup.flush();
    await setup.renderOnce();
  });
  return setup.captureCharFrame();
}

export async function disposeCanvas(setup: CanvasSetup): Promise<void> {
  await act(async () => {
    await setup.dispose();
  });
}

export async function pressAndRender(
  setup: CanvasSetup,
  key: string,
  { times = 1, ctrl = false, flush = false } = {}
): Promise<string> {
  const { mockInput } = setup;
  for (let step = 0; step < times; step++) {
    await act(async () => {
      if (key === "tab") mockInput.pressTab();
      else if (key === "enter") mockInput.pressEnter();
      else if (key === "up" || key === "down") mockInput.pressArrow(key);
      else if (key === "escape") {
        mockInput.pressEscape();
        // Raw mode needs time to distinguish Escape from the start of a key sequence.
        await new Promise((resolve) => setTimeout(resolve, 90));
      } else {
        mockInput.pressKey(key, ctrl ? { ctrl } : undefined);
      }
    });
  }
  return renderCanvas(setup, { flush });
}

export async function clickAndRender(setup: CanvasSetup, x: number, y: number, { flush = false } = {}): Promise<string> {
  await act(async () => {
    await setup.mockMouse.click(x, y);
  });
  return renderCanvas(setup, { flush });
}

export function makePrTab(body: RexNode[], extraTabs: RexTabSpec[] = []): RexTabSpec[] {
  return [{ id: "pr", label: "PR", body }, ...extraTabs];
}

function makeCompTab(): RexTabSpec {
  return {
    id: "calc",
    label: "Comp",
    body: [
      {
        type: "row",
        children: [
          {
            type: "kpi",
            label: "Total Comp",
            calc: "fmt_usd(form.base + (form.include_bonus ? 50000 : 0))",
            tone: "accent",
          },
          {
            type: "kpi",
            label: "Mode",
            calc: "form.mode == 'boost' ? '2x' : '1x'",
            tone: "info",
          },
        ],
      },
      { type: "toggle", name: "include_bonus", label: "Add $50k Bonus" },
      {
        type: "select",
        name: "mode",
        label: "Multiplier",
        options: [
          { label: "Standard", value: "standard" },
          { label: "Boost", value: "boost" },
        ],
      },
      {
        type: "button",
        label: "High Preset",
        tone: "success",
        action: { type: "set_form", values: { base: 300000, include_bonus: true } },
      },
      {
        type: "button",
        label: "Send Bus",
        tone: "accent",
        action: { type: "rex_bus", to: "chief", state: "done", summary: "Base={{form.base}}" },
      },
    ],
  };
}

function makeSecondaryTabs(): RexTabSpec[] {
  return [
    {
      id: "oss",
      label: "OSS",
      badge: "2",
      body: [
        {
          type: "table",
          id: "oss",
          title: "Tracked PRs",
          columns: [
            { key: "repo", label: "Repo" },
            { key: "status", label: "Status" },
          ],
          rows: [
            { repo: "alpha/one", status: "open", url: "https://example.com/1" },
            { repo: "beta/two", status: "ready", url: "https://example.com/2" },
          ],
        },
        { type: "text", content: "Selected URL: {{selected.oss.url}}" },
      ],
    },
    {
      id: "diff",
      label: "Diff",
      body: [
        {
          type: "diff",
          title: "src/app.ts",
          diff: "--- a/src/app.ts\n+++ b/src/app.ts\n@@ -10,2 +10,2 @@\n-const x = 1;\n+const x = 2;\n",
        },
      ],
    },
  ];
}

export function makeSpec(): RexCanvasSpec {
  return {
    title: "Test Canvas",
    subtitle: "Interactive verification",
    badge: { text: "LIVE", tone: "success" },
    initial_form: { base: 200000, include_bonus: false, mode: "standard" },
    tabs: [makeCompTab(), ...makeSecondaryTabs()],
  };
}
