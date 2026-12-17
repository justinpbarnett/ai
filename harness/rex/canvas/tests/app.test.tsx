import { afterEach, describe, expect, test } from "bun:test";
import { execFileSync } from "node:child_process";
import { mkdtempSync, readFileSync, renameSync, rmSync, writeFileSync } from "node:fs";
import os from "node:os";
import path from "node:path";
import { testRender } from "@opentui/react/test-utils";
import { act } from "react";
import type { PinnedCommentBatchPayload } from "../src/actions.ts";
import { RexCanvasApp } from "../src/App.tsx";
import { parseAndValidateSpec, type RexCanvasSpec } from "../src/schema.ts";

(globalThis as Record<string, unknown>).IS_REACT_ACT_ENVIRONMENT = true;

const tempDirs: string[] = [];

async function waitForRenderedText(
  setup: Awaited<ReturnType<typeof testRender>>,
  needle: string,
  timeoutMs = 1500
): Promise<string> {
  const deadline = Date.now() + timeoutMs;
  let lastFrame = "";
  while (Date.now() < deadline) {
    try {
      await act(async () => {
        await setup.renderOnce();
      });
      lastFrame = setup.captureCharFrame();
      if (lastFrame.includes(needle)) {
        return lastFrame;
      }
    } catch (err) {
      const msg = err instanceof Error ? err.message : String(err);
      if (!msg.includes("OutputBusy")) throw err;
    }
    await new Promise((resolve) => setTimeout(resolve, 20));
  }
  return lastFrame || setup.captureCharFrame();
}

afterEach(() => {
  while (tempDirs.length > 0) {
    const d = tempDirs.pop()!;
    rmSync(d, { recursive: true, force: true });
  }
});

function makeSpec(): RexCanvasSpec {
  return {
    title: "Test Canvas",
    subtitle: "Interactive verification",
    badge: { text: "LIVE", tone: "success" },
    initial_form: {
      base: 200000,
      include_bonus: false,
      mode: "standard",
    },
    tabs: [
      {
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
            action: {
              type: "rex_bus",
              to: "chief",
              state: "done",
              summary: "Base={{form.base}}",
            },
          },
        ],
      },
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
          {
            type: "text",
            content: "Selected URL: {{selected.oss.url}}",
          },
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
    ],
  };
}

describe("RexCanvasApp OpenTUI rendering & interactions", () => {
  test("switches fleet roster and chat selections in a 58-col split", async () => {
    const data = {
      panes: [],
      inbox: [],
      sessions: [
        { handle: "lead", role: "chief", harness: "claude" },
        {
          handle: "alpha", role: "worker", harness: "codex",
          block_id: "b2", window_label: "api", aliases: ["dev"], pending_wakes: 2,
        },
      ],
      chat: [
        { id: 8, from_agent: "lead", to_agent: "alpha", state: "info", summary: "Run tests" },
        {
          id: 9, from_agent: "alpha", to_agent: "lead", state: "done", summary: "Tests passed",
          ts: "12:00", channel: "room", mentions: [{ token: "@lead" }],
        },
      ],
    };
    // Exercise the CLI's actual table widths and selected-row bindings.
    const build = `
import json, sys
from rex_canvas_views import build_fleet_spec
print(json.dumps(build_fleet_spec(json.load(sys.stdin))))
`;
    const result = parseAndValidateSpec(execFileSync("python3", ["-B", "-c", build], {
      cwd: path.resolve(import.meta.dir, "../.."),
      input: JSON.stringify(data),
      encoding: "utf8",
    }));
    if (!result.ok) throw new Error(result.errors.join("\n"));
    const setup = await testRender(<RexCanvasApp initialSpec={result.spec} />, { width: 58, height: 34 });

    try {
      expect(await waitForRenderedText(setup, "Live Panes")).toContain("Live Panes");
      await act(async () => { setup.mockInput.pressKey("3"); });
      let frame = await waitForRenderedText(setup, "Active Sessions (2)");
      expect(frame).toContain("lead [chief] (claude)");
      expect(frame).toMatch(/alpha +worker/);
      await act(async () => { setup.mockInput.pressArrow("down"); });
      frame = await waitForRenderedText(setup, "alpha [worker] (codex)");
      expect(frame).toContain("alpha [worker] (codex)");
      expect(frame).toContain("Block: b2 · Window: api");
      expect(frame).toContain("Aliases: dev · Pending wakes: 2");

      await act(async () => { setup.mockInput.pressKey("4"); });
      frame = await waitForRenderedText(setup, "Recent Room Chat (2)");
      expect(frame).toContain("Run tests");
      expect(frame).toContain("Tests passed");
      expect(frame).toContain("#8 lead -> alpha [info]");
      await act(async () => { setup.mockInput.pressArrow("down"); });
      frame = await waitForRenderedText(setup, "#9 alpha -> lead [done]");
      expect(frame).toContain("#9 alpha -> lead [done]");
      expect(frame).toContain("12:00 · channel: room · mentions: @lead");
      expect(frame.split("Selected Chat Entry")[1]).toContain("Tests passed");
    } finally {
      await act(async () => { await setup.dispose(); });
    }
  });

  test("renders tabs, evaluates live calc on toggle/preset/bus click, and switches tabs in 58-col split", async () => {
    const spawned: string[][] = [];
    const setup = await testRender(
      <RexCanvasApp
        initialSpec={makeSpec()}
        spawnFn={async (argv) => {
          spawned.push(argv);
          return { exitCode: 0, stdout: JSON.stringify({ id: 91 }), stderr: "" };
        }}
      />,
      { width: 58, height: 34 }
    );

    try {
      await act(async () => {
        await setup.renderOnce();
      });
      let frame = setup.captureCharFrame();
      expect(frame).toContain("Test Canvas");
      expect(frame).toContain("Total Comp");
      expect(frame).toContain("$200,000");

      // Click toggle & preset buttons by locating their coordinates in frame
      const lines = frame.split("\n");
      const toggleRow = lines.findIndex((ln) => ln.includes("Add $50k Bonus"));
      expect(toggleRow).toBeGreaterThan(0);
      await act(async () => {
        await setup.mockMouse.click(4, toggleRow);
      });
      await act(async () => {
        await setup.renderOnce();
      });
      frame = setup.captureCharFrame();
      expect(frame).toContain("$250,000");

      const presetRow = frame.split("\n").findIndex((ln) => ln.includes("High Preset"));
      expect(presetRow).toBeGreaterThan(0);
      await act(async () => {
        await setup.mockMouse.click(4, presetRow);
      });
      await act(async () => {
        await setup.renderOnce();
      });
      frame = setup.captureCharFrame();
      expect(frame).toContain("$350,000");

      // Trigger rex-bus callback button
      const busRow = frame.split("\n").findIndex((ln) => ln.includes("Send Bus"));
      expect(busRow).toBeGreaterThan(0);
      await act(async () => {
        await setup.mockMouse.click(4, busRow);
      });
      await act(async () => {
        await setup.flush();
        await setup.renderOnce();
      });
      frame = setup.captureCharFrame();
      expect(spawned).toHaveLength(1);
      expect(spawned[0]!).toContain("--summary=Base=300000");
      expect(frame).toContain("sent rex-bus #91 -> chief");

      // Switch to tab 2 (OSS) and move table selection down
      await act(async () => {
        setup.mockInput.pressKey("2");
      });
      await act(async () => {
        await setup.renderOnce();
      });
      frame = setup.captureCharFrame();
      expect(frame).toContain("Tracked PRs");
      expect(frame).toContain("Selected URL: https://example.com/1");

      await act(async () => {
        setup.mockInput.pressArrow("down");
      });
      await act(async () => {
        await setup.renderOnce();
      });
      frame = setup.captureCharFrame();
      expect(frame).toContain("Selected URL: https://example.com/2");

      // Switch to tab 3 (Diff)
      await act(async () => {
        setup.mockInput.pressKey("3");
      });
      await act(async () => {
        await setup.renderOnce();
      });
      frame = setup.captureCharFrame();
      expect(frame).toContain("@@ -10,2 +10,2 @@");
      expect(frame).toContain("-const x = 1;");
      expect(frame).toContain("+const x = 2;");

      // Switch back to tab 1 and click Boost select pill -> KPI flips to 2x
      await act(async () => {
        setup.mockInput.pressKey("1");
      });
      await act(async () => {
        await setup.renderOnce();
      });
      frame = setup.captureCharFrame();
      const boostRow = frame.split("\n").findIndex((ln) => ln.includes("Boost"));
      const boostCol = frame.split("\n")[boostRow]!.indexOf("Boost");
      expect(boostRow).toBeGreaterThan(0);
      await act(async () => {
        await setup.mockMouse.click(boostCol + 1, boostRow);
      });
      await act(async () => {
        await setup.renderOnce();
      });
      expect(setup.captureCharFrame()).toContain("2x");
    } finally {
      await setup.dispose();
    }
  });

  test("focused input captures digits/letters without triggering tab or quit shortcuts", async () => {
    let quitCalled = false;
    const setup = await testRender(
      <RexCanvasApp
        initialSpec={{
          title: "Input Focus Test",
          initial_form: { salary: "100" },
          tabs: [
            {
              id: "t1",
              label: "Main",
              body: [
                { type: "kpi", label: "Double", calc: "fmt_usd(form.salary * 2)" },
                { type: "input", name: "salary", label: "Salary" },
              ],
            },
            {
              id: "t2",
              label: "Other",
              body: [{ type: "text", content: "Second Tab Content" }],
            },
          ],
        }}
        onQuit={() => {
          quitCalled = true;
        }}
      />,
      { width: 56, height: 22 }
    );

    try {
      await act(async () => {
        await setup.renderOnce();
      });
      let frame = setup.captureCharFrame();
      expect(frame).toContain("$200");

      const inputRow = frame.split("\n").findIndex((ln) => ln.includes("100"));
      expect(inputRow).toBeGreaterThan(0);
      await act(async () => {
        await setup.mockMouse.click(6, inputRow);
      });
      await act(async () => {
        await setup.renderOnce();
      });
      await act(async () => {
        await setup.mockInput.typeText("2");
      });
      await act(async () => {
        await setup.renderOnce();
      });
      frame = setup.captureCharFrame();
      expect(frame).toContain("$2,004");
      expect(frame).not.toContain("Second Tab Content");

      // Typing 'q' inside focused input must not quit
      await act(async () => {
        await setup.mockInput.typeText("q");
      });
      await act(async () => {
        await setup.renderOnce();
      });
      expect(quitCalled).toBe(false);

      // Escape blurs input (wait briefly for raw-mode ESC disambiguation timer) so '2' switches tab
      await act(async () => {
        setup.mockInput.pressEscape();
        await new Promise((resolve) => setTimeout(resolve, 90));
      });
      await act(async () => {
        await setup.renderOnce();
      });
      await act(async () => {
        setup.mockInput.pressKey("2");
      });
      await act(async () => {
        await setup.renderOnce();
      });
      expect(setup.captureCharFrame()).toContain("Second Tab Content");

      // Switch back to tab 1, click input, press Enter -> blurs immediately and 'q' quits
      await act(async () => {
        setup.mockInput.pressKey("1");
      });
      await act(async () => {
        await setup.renderOnce();
      });
      await act(async () => {
        await setup.mockMouse.click(6, inputRow);
      });
      await act(async () => {
        await setup.renderOnce();
      });
      await act(async () => {
        setup.mockInput.pressEnter();
      });
      await act(async () => {
        await setup.renderOnce();
      });
      await act(async () => {
        setup.mockInput.pressKey("q");
      });
      expect(quitCalled).toBe(true);
    } finally {
      await setup.dispose();
    }
  });

  test("atomic hot-reload updates canvas and shows inline error card on invalid spec", async () => {
    const dir = mkdtempSync(path.join(os.tmpdir(), "rex-canvas-test-"));
    tempDirs.push(dir);
    const specFile = path.join(dir, "live.json");
    const tmpFile = path.join(dir, "live.json.tmp");

    const v1 = {
      title: "Canvas V1",
      body: [{ type: "text", content: "Version One" }],
    };
    writeFileSync(specFile, JSON.stringify(v1), "utf8");

    const setup = await testRender(<RexCanvasApp specPath={specFile} pollIntervalMs={20} />, {
      width: 64,
      height: 18,
    });

    try {
      await act(async () => {
        await setup.renderOnce();
      });
      expect(setup.captureCharFrame()).toContain("Version One");

      // Atomic swap to V2
      const v2 = {
        title: "Canvas V2",
        body: [{ type: "text", content: "Version Two Hot" }],
      };
      writeFileSync(tmpFile, JSON.stringify(v2), "utf8");
      renameSync(tmpFile, specFile);

      const frame2 = await waitForRenderedText(setup, "Version Two Hot");
      expect(frame2).toContain("Canvas V2");

      // Write broken JSON -> inline error card instead of crash
      writeFileSync(tmpFile, "{broken json", "utf8");
      renameSync(tmpFile, specFile);
      const errFrame = await waitForRenderedText(setup, "Spec Validation Error");
      expect(errFrame).toContain("Invalid JSON");

      // Recover atomically to V3
      const v3 = {
        title: "Canvas V3",
        body: [{ type: "text", content: "Recovered Cleanly" }],
      };
      writeFileSync(tmpFile, JSON.stringify(v3), "utf8");
      renameSync(tmpFile, specFile);
      const okFrame = await waitForRenderedText(setup, "Recovered Cleanly");
      expect(okFrame).not.toContain("Spec Validation Error");
    } finally {
      await setup.dispose();
    }
  });

  test("narrow 44x30 iPhone portrait auto-stacks rows, hides hide_narrow columns, and avoids overflow while keeping 96x30 desktop rich", async () => {
    const responsiveSpec: RexCanvasSpec = {
      title: "PR #84: honor --tool filter in interactive mode with very long title",
      subtitle: "fix/skills-remove-tool-filter -> main · @contributor",
      badge: { text: "OPEN", tone: "accent" },
      initial_form: {},
      tabs: [
        {
          id: "pr",
          label: "PR",
          body: [
            {
              type: "row",
              children: [
                { type: "kpi", label: "Files", value: 3, delta: "+102/-2", tone: "info" },
                { type: "kpi", label: "CI", value: "2/2 pass", delta: "green", tone: "success" },
                { type: "kpi", label: "Status", value: "OPEN", tone: "accent" },
              ],
            },
            {
              type: "row",
              children: [
                {
                  type: "column",
                  flex: 3,
                  children: [
                    {
                      type: "table",
                      id: "files",
                      title: "Changed Files",
                      columns: [
                        { key: "op", label: "Op", width: 4, hide_narrow: true },
                        { key: "file", label: "File" },
                        { key: "delta", label: "+/-", width: 8, align: "right" },
                      ],
                      rows: [
                        { op: "MOD", file: "cmd/skillsremove.go", delta: "+1/-1" },
                        { op: "ADD", file: "cmd/skillsremove_test.go", delta: "+82/-0" },
                      ],
                    },
                  ],
                },
                {
                  type: "column",
                  flex: 2,
                  children: [
                    {
                      type: "card",
                      title: "Right Summary Panel",
                      children: [{ type: "text", content: "Sidepanel Details Here" }],
                    },
                  ],
                },
              ],
            },
            {
              type: "row",
              children: [
                {
                  type: "button",
                  label: "Approve -> Chief",
                  tone: "success",
                  action: { type: "reload" },
                },
                {
                  type: "button",
                  label: "Request Changes -> Chief",
                  tone: "warning",
                  action: { type: "reload" },
                },
              ],
            },
          ],
        },
        {
          id: "diff",
          label: "Diff",
          badge: "3",
          body: [{ type: "text", content: "Diff Tab" }],
        },
        {
          id: "act",
          label: "Act",
          body: [{ type: "text", content: "Act Tab" }],
        },
      ],
    };

    // 1. Mobile 44x30 portrait check
    const mobile = await testRender(<RexCanvasApp initialSpec={responsiveSpec} />, {
      width: 44,
      height: 30,
    });
    try {
      await act(async () => {
        await mobile.renderOnce();
      });
      const mFrame = mobile.captureCharFrame();
      const mLines = mFrame.split("\n");
      for (const ln of mLines) {
        expect(ln.length).toBeLessThanOrEqual(44);
      }
      expect(mFrame).toContain("1:PR");
      expect(mFrame).toContain("2:Diff(3)");
      expect(mFrame).toContain("3:Act");
      // hide_narrow 'Op' header should be omitted on 44-col mobile
      expect(mFrame).not.toContain("  Op   ");
      // Left table and Right summary panel must auto-stack vertically (Right Summary below Changed Files)
      const filesRow = mLines.findIndex((ln) => ln.includes("Changed Files"));
      const summaryRow = mLines.findIndex((ln) => ln.includes("Right Summary Panel"));
      expect(filesRow).toBeGreaterThan(0);
      expect(summaryRow).toBeGreaterThan(filesRow);
    } finally {
      await mobile.dispose();
    }

    // 2. Desktop 96x30 wide check: side-by-side columns & hide_narrow column visible
    const desktop = await testRender(<RexCanvasApp initialSpec={responsiveSpec} />, {
      width: 96,
      height: 30,
    });
    try {
      await act(async () => {
        await desktop.renderOnce();
      });
      const dFrame = desktop.captureCharFrame();
      const dLines = dFrame.split("\n");
      for (const ln of dLines) {
        expect(ln.length).toBeLessThanOrEqual(96);
      }
      expect(dFrame).toContain("Op");
      const filesRow = dLines.findIndex((ln) => ln.includes("Changed Files"));
      const summaryRow = dLines.findIndex((ln) => ln.includes("Right Summary Panel"));
      expect(filesRow).toBeGreaterThan(0);
      expect(summaryRow).toBe(filesRow);
    } finally {
      await desktop.dispose();
    }
  });

  test("diff_files Changed Files list and diff filter_file isolate a single file diff at 44x30", async () => {
    const multiDiff = [
      "diff --git a/cmd/skillsremove.go b/cmd/skillsremove.go",
      "--- a/cmd/skillsremove.go",
      "+++ b/cmd/skillsremove.go",
      "@@ -59,3 +59,3 @@ func run() {",
      "-oldLineCmd()",
      "+newLineCmdWithFilter()",
      "diff --git a/pkg/tui/views/skillsremove.go b/pkg/tui/views/skillsremove.go",
      "--- a/pkg/tui/views/skillsremove.go",
      "+++ b/pkg/tui/views/skillsremove.go",
      "@@ -86,2 +86,5 @@ func New() {",
      "+func WithToolFilter() {}",
      "diff --git a/cmd/skillsremove_test.go b/cmd/skillsremove_test.go",
      "--- /dev/null",
      "+++ b/cmd/skillsremove_test.go",
      "@@ -0,0 +1,4 @@",
      "+func TestSkillsRemove_Interactive() {}",
    ].join("\n");

    const spec: RexCanvasSpec = {
      title: "Per-File Diff Switcher",
      initial_form: { picked_file: "cmd/skillsremove.go" },
      tabs: [
        {
          id: "files",
          label: "Diff",
          badge: "3",
          body: [
            {
              type: "diff_files",
              id: "pr_diff",
              title: "Changed Files",
              diff: multiDiff,
            },
          ],
        },
        {
          id: "filtered",
          label: "Bound",
          body: [
            {
              type: "select",
              name: "picked_file",
              options: [
                { label: "cmd", value: "cmd/skillsremove.go" },
                { label: "view", value: "pkg/tui/views/skillsremove.go" },
              ],
            },
            {
              type: "diff",
              diff: multiDiff,
              filter_file: "{{form.picked_file}}",
            },
          ],
        },
      ],
    };

    const setup = await testRender(<RexCanvasApp initialSpec={spec} />, { width: 44, height: 30 });
    try {
      await act(async () => {
        await setup.renderOnce();
      });
      let frame = setup.captureCharFrame();
      for (const ln of frame.split("\n")) {
        expect(ln.length).toBeLessThanOrEqual(44);
      }
      // Renders Changed Files table (File, +add, -del) instead of pill buttons, with diff underneath
      expect(frame).toContain("Changed Files (1/3)");
      expect(frame).toContain("File");
      expect(frame).toContain("+add");
      expect(frame).toContain("-del");
      expect(frame).toContain("▸ cmd/skillsremove.go");
      expect(frame).not.toContain("● cmd/skillsremove.go");
      expect(frame).toContain("+newLineCmdWithFilter()");
      expect(frame).not.toContain("+func WithToolFilter()");
      expect(frame).not.toContain("+func TestSkillsRemove_Interactive()");

      // Verify Pattern 26 active row highlight (#262624 bg + #FFD60A indicator/fg)
      const spans = setup.captureSpans();
      const activeLineIdx = frame.split("\n").findIndex((ln) => ln.includes("▸ cmd/skillsremove.go"));
      expect(activeLineIdx).toBeGreaterThan(0);
      const activeSpans = spans.lines[activeLineIdx]?.spans ?? [];
      const toHex = (rgba: { toInts(): number[] }) =>
        "#" +
        rgba
          .toInts()
          .slice(0, 3)
          .map((n) => n.toString(16).padStart(2, "0"))
          .join("")
          .toUpperCase();
      expect(activeSpans.some((sp) => toHex(sp.bg) === "#262624" && toHex(sp.fg) === "#FFD60A")).toBe(true);

      // Click the second row in Changed Files (compacted cleanly to …/views/skillsremove.go on 44-col mobile)
      const lines = frame.split("\n");
      const fileRow = lines.findIndex((ln) => ln.includes("views/skillsremove.go"));
      expect(fileRow).toBeGreaterThan(0);
      await act(async () => {
        await setup.mockMouse.click(4, fileRow);
      });
      await act(async () => {
        await setup.renderOnce();
      });
      frame = setup.captureCharFrame();
      expect(frame).toContain("Changed Files (2/3)");
      expect(frame).toContain("▸ …/views/skillsremove.go");
      expect(frame).toContain("+func WithToolFilter()");
      expect(frame).not.toContain("+newLineCmdWithFilter()");

      // Press 'n' to advance to file 3
      await act(async () => {
        setup.mockInput.pressKey("n");
      });
      await act(async () => {
        await setup.renderOnce();
      });
      frame = setup.captureCharFrame();
      expect(frame).toContain("Changed Files (3/3)");
      expect(frame).toContain("▸ cmd/skillsremove_test.go");
      expect(frame).toContain("+func TestSkillsRemove_Interactive");
      expect(frame).toContain("() {}");
      expect(frame).not.toContain("+func WithToolFilter()");

      // Press 'p' to move back to file 2, then ArrowUp to move back to file 1, then ArrowDown to file 2
      await act(async () => {
        setup.mockInput.pressKey("p");
      });
      await act(async () => {
        await setup.renderOnce();
      });
      frame = setup.captureCharFrame();
      expect(frame).toContain("Changed Files (2/3)");
      expect(frame).toContain("+func WithToolFilter()");

      await act(async () => {
        setup.mockInput.pressArrow("up");
      });
      await act(async () => {
        await setup.renderOnce();
      });
      frame = setup.captureCharFrame();
      expect(frame).toContain("Changed Files (1/3)");
      expect(frame).toContain("+newLineCmdWithFilter()");

      await act(async () => {
        setup.mockInput.pressArrow("down");
      });
      await act(async () => {
        await setup.renderOnce();
      });
      frame = setup.captureCharFrame();
      expect(frame).toContain("Changed Files (2/3)");
      expect(frame).toContain("+func WithToolFilter()");

      // Switch to tab 2 (Bound diff using filter_file + select pill)
      await act(async () => {
        setup.mockInput.pressKey("2");
      });
      await act(async () => {
        await setup.renderOnce();
      });
      frame = setup.captureCharFrame();
      expect(frame).toContain("+newLineCmdWithFilter()");
      expect(frame).not.toContain("+func WithToolFilter()");

      const viewRow = frame.split("\n").findIndex((ln) => ln.includes("view"));
      const viewCol = frame.split("\n")[viewRow]!.indexOf("view");
      await act(async () => {
        await setup.mockMouse.click(viewCol + 1, viewRow);
      });
      await act(async () => {
        await setup.renderOnce();
      });
      frame = setup.captureCharFrame();
      expect(frame).toContain("+func WithToolFilter()");
      expect(frame).not.toContain("+newLineCmdWithFilter()");
    } finally {
      await setup.dispose();
    }
  });

  test("diff_files renders untruncated desktop filenames and max_rows scrolling on many-file PRs", async () => {
    const manyFiles = Array.from({ length: 18 }, (_, i) => {
      const idx = i + 1;
      const filePath =
        idx === 2
          ? "pkg/tui/views/skillsremove_long_path.go"
          : `src/module_${String(idx).padStart(2, "0")}/handler.ts`;
      return {
        path: filePath,
        status: "MOD",
        added: idx,
        removed: idx % 3,
        diff: `--- a/${filePath}\n+++ b/${filePath}\n@@ -1,1 +1,2 @@\n-const v${idx} = 0;\n+const v${idx} = ${idx};\n`,
      };
    });

    const spec: RexCanvasSpec = {
      title: "Large PR Diff",
      initial_form: { focused_diff: manyFiles[0]!.path },
      tabs: [
        {
          id: "diff",
          label: "Diff",
          badge: "18",
          body: [
            {
              type: "diff_files",
              id: "pr_diff",
              title: "Changed Files",
              max_rows: 5,
              bind_form: "focused_diff",
              files: manyFiles,
            },
          ],
        },
      ],
    };

    for (const width of [76, 62] as const) {
      const setup = await testRender(<RexCanvasApp initialSpec={spec} />, { width, height: 34 });
      try {
        await act(async () => {
          await setup.renderOnce();
        });
        let frame = setup.captureCharFrame();
        let lines = frame.split("\n");
        for (const ln of lines) {
          expect(ln.length).toBeLessThanOrEqual(width);
        }

        // Changed Files table renders header, untruncated long path, max_rows window (1-5 of 18), and diff below
        expect(frame).toContain("Changed Files (1/18)");
        expect(frame).toContain("File");
        expect(frame).toContain("+add");
        expect(frame).toContain("-del");
        expect(frame).toContain("pkg/tui/views/skillsremove_long_path.go");
        expect(frame).toContain("1-5 of 18 · ↑↓");
        expect(frame).not.toContain("src/module_06/handler.ts");
        expect(frame).toContain("+const v1 = 1;");

        const tableRow = lines.findIndex((ln) => ln.includes("Changed Files (1/18)"));
        const diffRow = lines.findIndex((ln) => ln.includes("src/module_01/handler.ts (+1/-1)"));
        expect(tableRow).toBeGreaterThan(0);
        expect(diffRow).toBeGreaterThan(tableRow);

        // Navigate down past max_rows=5 -> scrolls window to 2-6 of 18 and selects file 6
        for (let step = 0; step < 5; step++) {
          await act(async () => {
            setup.mockInput.pressArrow("down");
          });
          await act(async () => {
            await setup.renderOnce();
          });
        }
        frame = setup.captureCharFrame();
        expect(frame).toContain("Changed Files (6/18)");
        expect(frame).toContain("▸ src/module_06/handler.ts");
        expect(frame).toContain("2-6 of 18 · ↑↓");
        expect(frame).toContain("+const v6 = 6;");
        expect(frame).not.toContain("+const v1 = 1;");

        // Click visible row 4 (src/module_04/handler.ts) -> selects 4/18 and updates diff
        lines = frame.split("\n");
        const row4 = lines.findIndex((ln) => ln.includes("src/module_04/handler.ts"));
        expect(row4).toBeGreaterThan(0);
        await act(async () => {
          await setup.mockMouse.click(4, row4);
        });
        await act(async () => {
          await setup.renderOnce();
        });
        frame = setup.captureCharFrame();
        expect(frame).toContain("Changed Files (4/18)");
        expect(frame).toContain("+const v4 = 4;");
      } finally {
        await setup.dispose();
      }
    }
  });

  test("vertical PR layout keeps 4-across KPIs >=62 cols, 2x2 KPIs <62 cols, and untruncated file paths", async () => {
    const verticalPrSpec: RexCanvasSpec = {
      title: "PR #84 · render-oss/cli",
      subtitle: "fix/skills-remove-tool-filter -> main · @justinpbarnett",
      badge: { text: "OPEN", tone: "accent" },
      initial_form: { review_note: "" },
      tabs: [
        {
          id: "pr",
          label: "PR",
          body: [
            {
              type: "row",
              children: [
                { type: "kpi", label: "Files", value: 3, delta: "3 diffs", tone: "info" },
                { type: "kpi", label: "Additions", value: "+102", delta: "1 new", tone: "success" },
                { type: "kpi", label: "Deletions", value: "-2", delta: "removed", tone: "danger" },
                { type: "kpi", label: "Checks", value: "2/2 pass", delta: "all green", tone: "success" },
              ],
            },
            {
              type: "card",
              title: "Summary",
              tone: "neutral",
              gap: 1,
              children: [
                { type: "text", content: "skills remove: honor --tool filter in interactive mode", bold: true },
                { type: "text", content: "Preserves other tools when --tool is passed interactively." },
              ],
            },
            {
              type: "table",
              id: "files",
              title: "Changed Files (3)",
              columns: [
                { key: "status", label: "Op", width: 4, hide_narrow: true },
                { key: "file", label: "File" },
                { key: "delta", label: "+/-", width: 7, align: "right" },
              ],
              rows: [
                { status: "MOD", file: "cmd/skillsremove.go", delta: "+1/-1" },
                { status: "ADD", file: "cmd/skillsremove_test.go", delta: "+82/-0" },
                { status: "MOD", file: "pkg/tui/views/skillsremove_long_path.go", delta: "+19/-1" },
              ],
            },
            {
              type: "card",
              title: "CI Checks (2)",
              tone: "success",
              children: [
                { type: "text", content: "✓ Socket Security: Project Report (SUCCESS)", tone: "success" },
                { type: "text", content: "✓ Socket Security: Pull Request Alerts (SUCCESS)", tone: "success" },
              ],
            },
          ],
        },
      ],
    };

    // Half-screen desktop (76 cols) AND narrowest desktop (62 cols):
    // 4-across KPIs on same line, vertical Summary -> Changed Files -> CI Checks, full filenames untruncated.
    for (const width of [76, 62] as const) {
      const desktop = await testRender(<RexCanvasApp initialSpec={verticalPrSpec} />, {
        width,
        height: 44,
      });
      try {
        await act(async () => {
          await desktop.renderOnce();
        });
        const frame = desktop.captureCharFrame();
        const lines = frame.split("\n");
        for (const ln of lines) {
          expect(ln.length).toBeLessThanOrEqual(width);
        }

        const kpiRow = lines.findIndex((ln) => ln.includes("Files") && ln.includes("Additions"));
        expect(kpiRow).toBeGreaterThan(0);
        expect(lines[kpiRow]).toContain("Deletions");
        expect(lines[kpiRow]).toContain("Checks");

        const summaryRow = lines.findIndex((ln) => ln.includes("─ Summary ─"));
        const filesRow = lines.findIndex((ln) => ln.includes("─ Changed Files (3) ─"));
        const checksRow = lines.findIndex((ln) => ln.includes("─ CI Checks (2) ─"));
        expect(summaryRow).toBeGreaterThan(kpiRow);
        expect(filesRow).toBeGreaterThan(summaryRow);
        expect(checksRow).toBeGreaterThan(filesRow);

        expect(frame).toContain("pkg/tui/views/skillsremove_long_path.go");
        expect(frame).toContain("✓ Socket Security: Pull Request Alerts (SUCCESS)");
      } finally {
        await desktop.dispose();
      }
    }

    // Narrow mobile (44 cols): 2x2 KPIs and clean vertical cards with zero overflow
    const mobile = await testRender(<RexCanvasApp initialSpec={verticalPrSpec} />, {
      width: 44,
      height: 44,
    });
    try {
      await act(async () => {
        await mobile.renderOnce();
      });
      const mFrame = mobile.captureCharFrame();
      const mLines = mFrame.split("\n");
      for (const ln of mLines) {
        expect(ln.length).toBeLessThanOrEqual(44);
      }
      const topKpiRow = mLines.findIndex((ln) => ln.includes("Files") && ln.includes("Additions"));
      const bottomKpiRow = mLines.findIndex((ln) => ln.includes("Deletions") && ln.includes("Checks"));
      expect(topKpiRow).toBeGreaterThan(0);
      expect(bottomKpiRow).toBeGreaterThan(topKpiRow);
    } finally {
      await mobile.dispose();
    }
  });

  test("j/k scroll main and diff views without changing file, p/n switch files and reset scroll, and focused input still accepts j/k/p/n", async () => {
    const makeDiff = (prefix: string, count: number) =>
      [
        `--- a/${prefix}.ts`,
        `+++ b/${prefix}.ts`,
        `@@ -1,1 +1,${count} @@`,
        "-const legacy = true;",
        ...Array.from({ length: count }, (_, i) => `+const ${prefix}_${String(i + 1).padStart(2, "0")} = ${i + 1};`),
      ].join("\n");

    const prLines = Array.from({ length: 30 }, (_, i) => `PR_SUMMARY_LINE_${String(i + 1).padStart(2, "0")}`).join("\n");
    const scrollSpec: RexCanvasSpec = {
      title: "Scroll & File Nav",
      subtitle: "j/k scroll vs p/n file",
      badge: { text: "OPEN", tone: "accent" },
      initial_form: { review_note: "" },
      tabs: [
        {
          id: "pr",
          label: "PR",
          body: [
            {
              type: "table",
              id: "files",
              title: "Files",
              columns: [{ key: "file", label: "File" }],
              rows: [{ file: "src/first.ts" }, { file: "src/second.ts" }],
            },
            { type: "text", content: prLines },
          ],
        },
        {
          id: "diff",
          label: "Diff",
          badge: "2",
          body: [
            {
              type: "diff_files",
              id: "pr_diff",
              title: "Changed Files",
              files: [
                { path: "src/first.ts", status: "MOD", added: 35, removed: 1, diff: makeDiff("FIRST", 35) },
                { path: "src/second.ts", status: "MOD", added: 35, removed: 1, diff: makeDiff("SECOND", 35) },
              ],
            },
          ],
        },
        {
          id: "act",
          label: "Act",
          body: [
            { type: "input", name: "review_note", label: "Review Note" },
            { type: "text", content: "NoteVal={{form.review_note}}" },
            {
              type: "diff_files",
              id: "act_diff",
              title: "Preview Files",
              files: [
                { path: "src/first.ts", status: "MOD", added: 35, removed: 1, diff: makeDiff("ACT1", 35) },
                { path: "src/second.ts", status: "MOD", added: 35, removed: 1, diff: makeDiff("ACT2", 35) },
              ],
            },
          ],
        },
      ],
    };

    const setup = await testRender(<RexCanvasApp initialSpec={scrollSpec} />, { width: 68, height: 22 });
    try {
      await act(async () => {
        await setup.renderOnce();
      });

      // 1. Tab 1 (PR with table): j/k scrolls viewport smoothly without switching table row
      let frame = setup.captureCharFrame();
      expect(frame).toContain("▸ src/first.ts");
      expect(frame).toContain("PR_SUMMARY_LINE_01");
      expect(frame).not.toContain("PR_SUMMARY_LINE_28");
      expect(frame).toContain("j/k scroll · ↑↓ row · 1-3 tabs · q quit");

      for (let step = 0; step < 8; step++) {
        await act(async () => {
          setup.mockInput.pressKey("j");
        });
      }
      await act(async () => {
        await setup.renderOnce();
      });
      frame = setup.captureCharFrame();
      expect(frame).not.toContain("▸ src/first.ts");
      expect(frame).toContain("PR_SUMMARY_LINE_28");

      for (let step = 0; step < 8; step++) {
        await act(async () => {
          setup.mockInput.pressKey("k");
        });
      }
      await act(async () => {
        await setup.renderOnce();
      });
      frame = setup.captureCharFrame();
      expect(frame).toContain("▸ src/first.ts");
      expect(frame).toContain("PR_SUMMARY_LINE_01");

      // 2. Tab 2 (Diff): footer hint + j/k scroll diff content WITHOUT changing selected file
      await act(async () => {
        setup.mockInput.pressKey("2");
      });
      await act(async () => {
        await setup.renderOnce();
      });
      frame = setup.captureCharFrame();
      expect(frame).toContain("Changed Files (1/2)");
      expect(frame).toContain("FIRST_01 = 1;");
      expect(frame).not.toContain("FIRST_25 = 25;");
      expect(frame).toContain("j/k scroll · p/n file · 1-3 tabs · q quit");

      // Press j 6 times -> scrolls down ~18 lines, file stays 1/2
      for (let step = 0; step < 6; step++) {
        await act(async () => {
          setup.mockInput.pressKey("j");
        });
      }
      await act(async () => {
        await setup.renderOnce();
      });
      frame = setup.captureCharFrame();
      expect(frame).not.toContain("Changed Files (1/2)");
      expect(frame).not.toContain("FIRST_01 = 1;");
      expect(frame).toContain("FIRST_20 = 20;");
      expect(frame).not.toContain("SECOND_01 = 1;");

      // Press k 6 times -> scrolls back to top, file still 1/2
      for (let step = 0; step < 6; step++) {
        await act(async () => {
          setup.mockInput.pressKey("k");
        });
      }
      await act(async () => {
        await setup.renderOnce();
      });
      frame = setup.captureCharFrame();
      expect(frame).toContain("Changed Files (1/2)");
      expect(frame).toContain("FIRST_01 = 1;");

      // Ctrl+d / Ctrl+u and PageDown / PageUp and mouse wheel scroll naturally
      await act(async () => {
        setup.mockInput.pressKey("d", { ctrl: true });
      });
      await act(async () => {
        await setup.renderOnce();
      });
      expect(setup.captureCharFrame()).not.toContain("Changed Files (1/2)");

      await act(async () => {
        setup.mockInput.pressKey("u", { ctrl: true });
      });
      await act(async () => {
        await setup.renderOnce();
      });
      expect(setup.captureCharFrame()).toContain("Changed Files (1/2)");

      await act(async () => {
        setup.mockInput.pressKey("\u001b[6~"); // PageDown
      });
      await act(async () => {
        await setup.renderOnce();
      });
      expect(setup.captureCharFrame()).not.toContain("Changed Files (1/2)");

      await act(async () => {
        setup.mockInput.pressKey("\u001b[5~"); // PageUp
      });
      await act(async () => {
        await setup.renderOnce();
      });
      expect(setup.captureCharFrame()).toContain("Changed Files (1/2)");

      for (let step = 0; step < 3; step++) {
        await act(async () => {
          await setup.mockMouse.scroll(10, 12, "down");
        });
      }
      await act(async () => {
        await setup.renderOnce();
      });
      expect(setup.captureCharFrame()).toContain("FIRST_06 = 6;");
      expect(setup.captureCharFrame()).not.toContain("Changed Files (1/2)");

      for (let step = 0; step < 3; step++) {
        await act(async () => {
          await setup.mockMouse.scroll(10, 12, "up");
        });
      }
      await act(async () => {
        await setup.renderOnce();
      });
      expect(setup.captureCharFrame()).toContain("Changed Files (1/2)");

      // 3. Scroll down with j, then press 'n' -> switches to file 2 AND resets scroll to top
      for (let step = 0; step < 5; step++) {
        await act(async () => {
          setup.mockInput.pressKey("j");
        });
      }
      await act(async () => {
        await setup.renderOnce();
      });
      expect(setup.captureCharFrame()).not.toContain("Changed Files (1/2)");

      await act(async () => {
        setup.mockInput.pressKey("n");
      });
      await act(async () => {
        await setup.renderOnce();
      });
      frame = setup.captureCharFrame();
      expect(frame).toContain("Changed Files (2/2)");
      expect(frame).toContain("SECOND_01 = 1;");
      expect(frame).not.toContain("FIRST_01 = 1;");

      // Scroll down on file 2, then press 'p' -> returns to file 1 AND resets scroll to top
      for (let step = 0; step < 5; step++) {
        await act(async () => {
          setup.mockInput.pressKey("j");
        });
      }
      await act(async () => {
        await setup.renderOnce();
      });
      expect(setup.captureCharFrame()).not.toContain("Changed Files (2/2)");

      await act(async () => {
        setup.mockInput.pressKey("p");
      });
      await act(async () => {
        await setup.renderOnce();
      });
      frame = setup.captureCharFrame();
      expect(frame).toContain("Changed Files (1/2)");
      expect(frame).toContain("FIRST_01 = 1;");

      // 4. Tab 3 (Act): focused input receives j, k, p, n literally without scrolling or switching files
      await act(async () => {
        setup.mockInput.pressKey("3");
      });
      await act(async () => {
        await setup.renderOnce();
      });
      frame = setup.captureCharFrame();
      const noteRow = frame.split("\n").findIndex((ln) => ln.includes("Review Note")) + 2;
      expect(noteRow).toBeGreaterThan(2);

      await act(async () => {
        await setup.mockMouse.click(8, noteRow);
      });
      await act(async () => {
        await setup.renderOnce();
      });

      for (const ch of ["j", "k", "p", "n"]) {
        await act(async () => {
          setup.mockInput.pressKey(ch);
        });
      }
      await act(async () => {
        await setup.renderOnce();
      });
      frame = setup.captureCharFrame();
      expect(frame).toContain("NoteVal=jkpn");
      expect(frame).toContain("Preview Files (1/2)");
      expect(frame).toContain("Review Note");
    } finally {
      await setup.dispose();
    }
  });

  test("pins inline comments (c -> Enter/Esc) with [N comments] badge, flushes batch (S) in pr/audit/decide, and stays within 44x30 bounds", async () => {
    const prSpec: RexCanvasSpec = {
      title: "PR #84 · owner/repo",
      canvas_id: "owner-repo-pr-84",
      view: "pr",
      badge: { text: "OPEN", tone: "accent" },
      initial_form: { review_note: "" },
      tabs: [
        {
          id: "diff",
          label: "Diff",
          badge: "2",
          body: [
            {
              type: "diff_files",
              id: "pr_diff",
              title: "Changed Files",
              files: [
                {
                  path: "src/app.ts",
                  status: "MOD",
                  added: 2,
                  removed: 1,
                  diff: "--- a/src/app.ts\n+++ b/src/app.ts\n@@ -10,2 +10,3 @@ func main() {\n-const x = 1;\n+const x = 2;\n+const y = 3;\n",
                },
                {
                  path: "src/cli.ts",
                  status: "MOD",
                  added: 1,
                  removed: 0,
                  diff: "--- a/src/cli.ts\n+++ b/src/cli.ts\n@@ -42,1 +42,2 @@\n+checkFlag();\n",
                },
              ],
            },
          ],
        },
      ],
    };

    const spawned: string[][] = [];
    const mobile = await testRender(
      <RexCanvasApp
        initialSpec={prSpec}
        spawnFn={async (argv) => {
          spawned.push(argv);
          return { exitCode: 0, stdout: JSON.stringify({ id: 303 }), stderr: "" };
        }}
      />,
      { width: 44, height: 30 }
    );

    try {
      await act(async () => {
        await mobile.renderOnce();
      });
      let frame = mobile.captureCharFrame();
      expect(frame).toContain("c comment");

      // 1. Open comment composer on file 1, type text with q/j/k/p/n, then Esc -> cancelled, no badge
      await act(async () => {
        setupKey(mobile, "c");
      });
      await act(async () => {
        await mobile.renderOnce();
      });
      frame = mobile.captureCharFrame();
      expect(frame).toContain("Comment: src/app.ts");
      for (const ln of frame.split("\n")) {
        expect(ln.length).toBeLessThanOrEqual(44);
      }

      await act(async () => {
        await mobile.mockInput.typeText("discard qpn");
      });
      await act(async () => {
        mobile.mockInput.pressEscape();
        await new Promise((resolve) => setTimeout(resolve, 90));
      });
      await act(async () => {
        await mobile.renderOnce();
      });
      frame = mobile.captureCharFrame();
      expect(frame).toContain("Comment cancelled");
      expect(frame).not.toContain("comment]");

      // 2. Pin comment 1 on src/app.ts (contains Esc sequence + reserved shortcut letters qpn)
      await act(async () => {
        setupKey(mobile, "c");
      });
      await act(async () => {
        await mobile.renderOnce();
      });
      await act(async () => {
        await mobile.mockInput.typeText("Guard\x1b]52;c;evil\x07 qpn");
      });
      await act(async () => {
        mobile.mockInput.pressEnter();
      });
      await act(async () => {
        await mobile.renderOnce();
      });
      frame = mobile.captureCharFrame();
      expect(frame).toContain("[1 comment]");
      for (const ln of frame.split("\n")) {
        expect(ln.length).toBeLessThanOrEqual(44);
      }

      // 3. Navigate to file 2 (n) and pin comment 2 -> badge updates to [2 comments]
      await act(async () => {
        setupKey(mobile, "n");
      });
      await act(async () => {
        await mobile.renderOnce();
      });
      await act(async () => {
        setupKey(mobile, "c");
      });
      await act(async () => {
        await mobile.renderOnce();
      });
      await act(async () => {
        await mobile.mockInput.typeText("Add test");
      });
      await act(async () => {
        mobile.mockInput.pressEnter();
      });
      await act(async () => {
        await mobile.renderOnce();
      });
      frame = mobile.captureCharFrame();
      expect(frame).toContain("[2 comments]");
      expect(frame).toContain("S send");

      // 4. Press S (Shift+S) -> flushes both comments via rex-bus, clears badge, shows toast
      await act(async () => {
        mobile.mockInput.pressKey("S");
      });
      await act(async () => {
        await mobile.flush();
        await mobile.renderOnce();
      });
      frame = mobile.captureCharFrame();
      expect(spawned).toHaveLength(1);
      const bodyArg = spawned[0]!.find((a) => a.startsWith("--body="));
      expect(bodyArg).toBeDefined();
      const payload = JSON.parse(bodyArg!.slice("--body=".length)) as PinnedCommentBatchPayload;
      expect(payload.canvas_id).toBe("owner-repo-pr-84");
      expect(payload.view).toBe("pr");
      expect(payload.comments).toHaveLength(2);
      expect(payload.comments[0]!.target).toBe("src/app.ts");
      expect(payload.comments[0]!.location).toContain("src/app.ts:10");
      expect(payload.comments[0]!.text).toBe("Guard qpn");
      expect(payload.comments[1]!.target).toBe("src/cli.ts");
      expect(payload.comments[1]!.location).toContain("src/cli.ts:42");
      expect(payload.comments[1]!.text).toBe("Add test");
      expect(frame).not.toContain("[2 comments]");
      expect(frame).toContain("Sent 2 comments #303 -> chief");
    } finally {
      await mobile.dispose();
    }

    // 5. Audit & Decide views focus finding / option + --no-bus callback file output
    const dir = mkdtempSync(path.join(os.tmpdir(), "rex-canvas-nobus-"));
    tempDirs.push(dir);
    const outFile = path.join(dir, "audit-comments.json");
    const auditSpec: RexCanvasSpec = {
      title: "Security Audit",
      canvas_id: "audit-api",
      view: "audit",
      badge: { text: "AUDIT", tone: "danger" },
      initial_form: {},
      tabs: [
        {
          id: "triage",
          label: "Triage",
          body: [
            {
              type: "table",
              id: "findings",
              title: "Findings (2)",
              columns: [
                { key: "sev", label: "Sev", width: 5 },
                { key: "title", label: "Finding" },
              ],
              rows: [
                { id: "F-CRIT", sev: "CRIT", title: "Auth bypass", loc: "auth.py:44" },
                { id: "F-HIGH", sev: "HIGH", title: "SSRF webhook", loc: "hook.py:89" },
              ],
            },
          ],
        },
        {
          id: "proof",
          label: "Proof",
          body: [{ type: "text", content: "Proof for {{selected.findings.id}}" }],
        },
      ],
    };

    const auditSetup = await testRender(
      <RexCanvasApp initialSpec={auditSpec} noBus={true} commentsOutPath={outFile} />,
      { width: 76, height: 24 }
    );
    try {
      await act(async () => {
        await auditSetup.renderOnce();
      });
      await act(async () => {
        auditSetup.mockInput.pressArrow("down");
      });
      await act(async () => {
        auditSetup.mockInput.pressKey("2"); // even from Proof tab, focuses selected finding!
      });
      await act(async () => {
        await auditSetup.renderOnce();
      });
      await act(async () => {
        setupKey(auditSetup, "c");
      });
      await act(async () => {
        await auditSetup.renderOnce();
      });
      await act(async () => {
        await auditSetup.mockInput.typeText("Confirm outbound block");
      });
      await act(async () => {
        auditSetup.mockInput.pressEnter();
      });
      await act(async () => {
        auditSetup.mockInput.pressKey("S");
      });
      await act(async () => {
        await auditSetup.flush();
        await auditSetup.renderOnce();
      });
      const written = JSON.parse(readFileSync(outFile, "utf8")) as PinnedCommentBatchPayload;
      expect(written).toEqual({
        canvas_id: "audit-api",
        view: "audit",
        comments: [
          {
            target: "F-HIGH",
            location: "hook.py:89",
            text: "Confirm outbound block",
          },
        ],
      });
      expect(auditSetup.captureCharFrame()).toContain("Flushed 1 comment (audit-comments.json)");
    } finally {
      await auditSetup.dispose();
    }

    const decideOut: PinnedCommentBatchPayload[] = [];
    const decideSpec: RexCanvasSpec = {
      title: "Queue Choice",
      canvas_id: "decide-queue",
      view: "decide",
      badge: { text: "DECIDE", tone: "accent" },
      initial_form: {},
      body: [
        {
          type: "table",
          id: "options",
          title: "Options (2)",
          columns: [
            { key: "label", label: "Option" },
            { key: "risk", label: "Risk", width: 6 },
          ],
          rows: [
            { id: "bounded", label: "Bounded 4-Slot", risk: "low" },
            { id: "burst", label: "Burst 8-Slot", risk: "high" },
          ],
        },
      ],
    };
    const decideSetup = await testRender(
      <RexCanvasApp
        initialSpec={decideSpec}
        noBus={true}
        onFlushComments={(payload) => {
          decideOut.push(payload);
        }}
      />,
      { width: 76, height: 22 }
    );
    try {
      await act(async () => {
        await decideSetup.renderOnce();
      });
      await act(async () => {
        decideSetup.mockInput.pressArrow("down");
      });
      await act(async () => {
        setupKey(decideSetup, "c");
      });
      await act(async () => {
        await decideSetup.renderOnce();
      });
      await act(async () => {
        await decideSetup.mockInput.typeText("Too much VRAM");
      });
      await act(async () => {
        decideSetup.mockInput.pressEnter();
      });
      await act(async () => {
        decideSetup.mockInput.pressKey("S");
      });
      await act(async () => {
        await decideSetup.flush();
        await decideSetup.renderOnce();
      });
      expect(decideOut).toEqual([
        {
          canvas_id: "decide-queue",
          view: "decide",
          comments: [
            {
              target: "burst",
              location: "burst (Burst 8-Slot)",
              text: "Too much VRAM",
            },
          ],
        },
      ]);
    } finally {
      await decideSetup.dispose();
    }
  });

  test("debounced ~150ms fs.watch hot-reload coalesces saves, survives partial mid-write JSON, and preserves pinned comments", async () => {
    const dir = mkdtempSync(path.join(os.tmpdir(), "rex-canvas-watch-"));
    tempDirs.push(dir);
    const specFile = path.join(dir, "live.json");

    writeFileSync(
      specFile,
      JSON.stringify({
        title: "Watch V1",
        view: "pr",
        body: [
          {
            type: "table",
            id: "files",
            columns: [{ key: "file", label: "File" }],
            rows: [{ file: "src/v1.ts", delta: "+1/-0" }],
          },
          { type: "text", content: "State One" },
        ],
      }),
      "utf8"
    );

    const setup = await testRender(<RexCanvasApp specPath={specFile} />, { width: 64, height: 22 });
    try {
      await act(async () => {
        await setup.renderOnce();
      });
      expect(setup.captureCharFrame()).toContain("State One");

      // Pin a comment before reload to verify reload preserves pinned comments
      await act(async () => {
        setup.mockInput.pressKey("c");
      });
      await act(async () => {
        await setup.renderOnce();
      });
      await act(async () => {
        await setup.mockInput.typeText("Keep across reload");
      });
      await act(async () => {
        setup.mockInput.pressEnter();
      });
      await act(async () => {
        await setup.renderOnce();
      });
      expect(setup.captureCharFrame()).toContain("[1 comment]");

      // Write malformed mid-write partial JSON directly -> no crash, shows inline validation error
      writeFileSync(specFile, '{"title":"Partial Mid-Write', "utf8");
      const errFrame = await waitForRenderedText(setup, "Spec Validation Error");
      expect(errFrame).toContain("Invalid JSON");
      expect(errFrame).toContain("[1 comment]");

      // Rapidly save V2 then V3 inside <40ms -> ~150ms debounce coalesces cleanly onto V3
      writeFileSync(
        specFile,
        JSON.stringify({
          title: "Watch V2",
          view: "pr",
          body: [{ type: "text", content: "State Two Transient" }],
        }),
        "utf8"
      );
      await new Promise((r) => setTimeout(r, 20));
      writeFileSync(
        specFile,
        JSON.stringify({
          title: "Watch V3",
          view: "pr",
          body: [{ type: "text", content: "State Three Final" }],
        }),
        "utf8"
      );

      const finalFrame = await waitForRenderedText(setup, "State Three Final");
      expect(finalFrame).toContain("Watch V3");
      expect(finalFrame).not.toContain("Spec Validation Error");
      expect(finalFrame).toContain("[1 comment]");
    } finally {
      await setup.dispose();
    }
  });
});

function setupKey(setup: Awaited<ReturnType<typeof testRender>>, key: string): void {
  setup.mockInput.pressKey(key);
}
