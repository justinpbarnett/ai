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
import { clickAndRender, disposeCanvas, makePrTab, makeSpec, pressAndRender, renderCanvas } from "./helpers.ts";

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
      lastFrame = await renderCanvas(setup);
      if (lastFrame.includes(needle)) {
        return lastFrame;
      }
    } catch (err) {
      const msg = err instanceof Error ? err.message : String(err);
      if (!msg.includes("OutputBusy")) throw err;
    }
    await act(async () => {
      await new Promise((resolve) => setTimeout(resolve, 20));
    });
  }
  return lastFrame || setup.captureCharFrame();
}

afterEach(() => {
  while (tempDirs.length > 0) {
    const d = tempDirs.pop()!;
    rmSync(d, { recursive: true, force: true });
  }
});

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
      await disposeCanvas(setup);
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
      let frame = await renderCanvas(setup);
      expect(frame).toContain("Test Canvas");
      expect(frame).toContain("Total Comp");
      expect(frame).toContain("$200,000");

      const lines = frame.split("\n");
      const toggleRow = lines.findIndex((ln) => ln.includes("Add $50k Bonus"));
      expect(toggleRow).toBeGreaterThan(0);
      frame = await clickAndRender(setup, 4, toggleRow);
      expect(frame).toContain("$250,000");

      const presetRow = frame.split("\n").findIndex((ln) => ln.includes("High Preset"));
      expect(presetRow).toBeGreaterThan(0);
      frame = await clickAndRender(setup, 4, presetRow);
      expect(frame).toContain("$350,000");

      const busRow = frame.split("\n").findIndex((ln) => ln.includes("Send Bus"));
      expect(busRow).toBeGreaterThan(0);
      frame = await clickAndRender(setup, 4, busRow, { flush: true });
      expect(spawned).toHaveLength(1);
      expect(spawned[0]!).toContain("--summary=Base=300000");
      expect(frame).toContain("sent rex-bus #91 -> chief");

      frame = await pressAndRender(setup, "2");
      expect(frame).toContain("Tracked PRs");
      expect(frame).toContain("Selected URL: https://example.com/1");

      frame = await pressAndRender(setup, "down");
      expect(frame).toContain("Selected URL: https://example.com/2");

      frame = await pressAndRender(setup, "3");
      expect(frame).toContain("@@ -10,2 +10,2 @@");
      expect(frame).toContain("-const x = 1;");
      expect(frame).toContain("+const x = 2;");

      frame = await pressAndRender(setup, "1");
      const boostRow = frame.split("\n").findIndex((ln) => ln.includes("Boost"));
      const boostCol = frame.split("\n")[boostRow]!.indexOf("Boost");
      expect(boostRow).toBeGreaterThan(0);
      expect(await clickAndRender(setup, boostCol + 1, boostRow)).toContain("2x");
    } finally {
      await disposeCanvas(setup);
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
      let frame = await renderCanvas(setup);
      expect(frame).toContain("$200");

      const inputRow = frame.split("\n").findIndex((ln) => ln.includes("100"));
      expect(inputRow).toBeGreaterThan(0);
      await clickAndRender(setup, 6, inputRow);
      await act(async () => {
        await setup.mockInput.typeText("2");
      });
      frame = await renderCanvas(setup);
      expect(frame).toContain("$2,004");
      expect(frame).not.toContain("Second Tab Content");

      await act(async () => {
        await setup.mockInput.typeText("q");
      });
      await renderCanvas(setup);
      expect(quitCalled).toBe(false);

      await pressAndRender(setup, "escape");
      expect(await pressAndRender(setup, "2")).toContain("Second Tab Content");

      await pressAndRender(setup, "1");
      await clickAndRender(setup, 6, inputRow);
      await pressAndRender(setup, "enter");
      await act(async () => {
        setup.mockInput.pressKey("q");
      });
      expect(quitCalled).toBe(true);
    } finally {
      await disposeCanvas(setup);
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
      expect(await renderCanvas(setup)).toContain("Version One");

      const v2 = {
        title: "Canvas V2",
        body: [{ type: "text", content: "Version Two Hot" }],
      };
      writeFileSync(tmpFile, JSON.stringify(v2), "utf8");
      renameSync(tmpFile, specFile);

      const frame2 = await waitForRenderedText(setup, "Version Two Hot");
      expect(frame2).toContain("Canvas V2");

      writeFileSync(tmpFile, "{broken json", "utf8");
      renameSync(tmpFile, specFile);
      const errFrame = await waitForRenderedText(setup, "Spec Validation Error");
      expect(errFrame).toContain("Invalid JSON");

      const v3 = {
        title: "Canvas V3",
        body: [{ type: "text", content: "Recovered Cleanly" }],
      };
      writeFileSync(tmpFile, JSON.stringify(v3), "utf8");
      renameSync(tmpFile, specFile);
      const okFrame = await waitForRenderedText(setup, "Recovered Cleanly");
      expect(okFrame).not.toContain("Spec Validation Error");
    } finally {
      await disposeCanvas(setup);
    }
  });

  test("narrow 44x30 iPhone portrait auto-stacks rows, hides hide_narrow columns, and avoids overflow while keeping 96x30 desktop rich", async () => {
    const responsiveSpec: RexCanvasSpec = {
      title: "PR #84: honor --tool filter in interactive mode with very long title",
      subtitle: "fix/skills-remove-tool-filter -> main · @contributor",
      badge: { text: "OPEN", tone: "accent" },
      initial_form: {},
      tabs: makePrTab([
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
      [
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
    ),
    };

    const mobile = await testRender(<RexCanvasApp initialSpec={responsiveSpec} />, {
      width: 44,
      height: 30,
    });
    try {
      const mFrame = await renderCanvas(mobile);
      const mLines = mFrame.split("\n");
      for (const ln of mLines) {
        expect(ln.length).toBeLessThanOrEqual(44);
      }
      expect(mFrame).toContain("1:PR");
      expect(mFrame).toContain("2:Diff(3)");
      expect(mFrame).toContain("3:Act");
      expect(mFrame).not.toContain("  Op   ");
      const filesRow = mLines.findIndex((ln) => ln.includes("Changed Files"));
      const summaryRow = mLines.findIndex((ln) => ln.includes("Right Summary Panel"));
      expect(filesRow).toBeGreaterThan(0);
      expect(summaryRow).toBeGreaterThan(filesRow);
    } finally {
      await disposeCanvas(mobile);
    }

    const desktop = await testRender(<RexCanvasApp initialSpec={responsiveSpec} />, {
      width: 96,
      height: 30,
    });
    try {
      const dFrame = await renderCanvas(desktop);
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
      await disposeCanvas(desktop);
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
      let frame = await renderCanvas(setup);
      for (const ln of frame.split("\n")) {
        expect(ln.length).toBeLessThanOrEqual(44);
      }
      expect(frame).toContain("Changed Files (1/3)");
      expect(frame).toContain("File");
      expect(frame).toContain("+add");
      expect(frame).toContain("-del");
      expect(frame).toContain("▸ cmd/skillsremove.go");
      expect(frame).not.toContain("● cmd/skillsremove.go");
      expect(frame).toContain("+newLineCmdWithFilter()");
      expect(frame).not.toContain("+func WithToolFilter()");
      expect(frame).not.toContain("+func TestSkillsRemove_Interactive()");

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

      const lines = frame.split("\n");
      const fileRow = lines.findIndex((ln) => ln.includes("views/skillsremove.go"));
      expect(fileRow).toBeGreaterThan(0);
      frame = await clickAndRender(setup, 4, fileRow);
      expect(frame).toContain("Changed Files (2/3)");
      expect(frame).toContain("▸ …/views/skillsremove.go");
      expect(frame).toContain("+func WithToolFilter()");
      expect(frame).not.toContain("+newLineCmdWithFilter()");

      frame = await pressAndRender(setup, "n");
      expect(frame).toContain("Changed Files (3/3)");
      expect(frame).toContain("▸ cmd/skillsremove_test.go");
      expect(frame).toContain("+func TestSkillsRemove_Interactive");
      expect(frame).toContain("() {}");
      expect(frame).not.toContain("+func WithToolFilter()");

      frame = await pressAndRender(setup, "p");
      expect(frame).toContain("Changed Files (2/3)");
      expect(frame).toContain("+func WithToolFilter()");

      frame = await pressAndRender(setup, "up");
      expect(frame).toContain("Changed Files (1/3)");
      expect(frame).toContain("+newLineCmdWithFilter()");

      frame = await pressAndRender(setup, "down");
      expect(frame).toContain("Changed Files (2/3)");
      expect(frame).toContain("+func WithToolFilter()");

      frame = await pressAndRender(setup, "2");
      expect(frame).toContain("+newLineCmdWithFilter()");
      expect(frame).not.toContain("+func WithToolFilter()");

      const viewRow = frame.split("\n").findIndex((ln) => ln.includes("view"));
      const viewCol = frame.split("\n")[viewRow]!.indexOf("view");
      frame = await clickAndRender(setup, viewCol + 1, viewRow);
      expect(frame).toContain("+func WithToolFilter()");
      expect(frame).not.toContain("+newLineCmdWithFilter()");
    } finally {
      await disposeCanvas(setup);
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
        let frame = await renderCanvas(setup);
        let lines = frame.split("\n");
        for (const ln of lines) {
          expect(ln.length).toBeLessThanOrEqual(width);
        }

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

        for (let step = 0; step < 5; step++) {
          await pressAndRender(setup, "down");
        }
        frame = setup.captureCharFrame();
        expect(frame).toContain("Changed Files (6/18)");
        expect(frame).toContain("▸ src/module_06/handler.ts");
        expect(frame).toContain("2-6 of 18 · ↑↓");
        expect(frame).toContain("+const v6 = 6;");
        expect(frame).not.toContain("+const v1 = 1;");

        lines = frame.split("\n");
        const row4 = lines.findIndex((ln) => ln.includes("src/module_04/handler.ts"));
        expect(row4).toBeGreaterThan(0);
        frame = await clickAndRender(setup, 4, row4);
        expect(frame).toContain("Changed Files (4/18)");
        expect(frame).toContain("+const v4 = 4;");
      } finally {
        await disposeCanvas(setup);
      }
    }
  });

  test("vertical PR layout keeps 4-across KPIs >=62 cols, 2x2 KPIs <62 cols, and untruncated file paths", async () => {
    const verticalPrSpec: RexCanvasSpec = {
      title: "PR #84 · render-oss/cli",
      subtitle: "fix/skills-remove-tool-filter -> main · @justinpbarnett",
      badge: { text: "OPEN", tone: "accent" },
      initial_form: { review_note: "" },
      tabs: makePrTab([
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
      ]),
    };

    for (const width of [76, 62] as const) {
      const desktop = await testRender(<RexCanvasApp initialSpec={verticalPrSpec} />, {
        width,
        height: 44,
      });
      try {
        const frame = await renderCanvas(desktop);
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
        await disposeCanvas(desktop);
      }
    }

    const mobile = await testRender(<RexCanvasApp initialSpec={verticalPrSpec} />, {
      width: 44,
      height: 44,
    });
    try {
      const mFrame = await renderCanvas(mobile);
      const mLines = mFrame.split("\n");
      for (const ln of mLines) {
        expect(ln.length).toBeLessThanOrEqual(44);
      }
      const topKpiRow = mLines.findIndex((ln) => ln.includes("Files") && ln.includes("Additions"));
      const bottomKpiRow = mLines.findIndex((ln) => ln.includes("Deletions") && ln.includes("Checks"));
      expect(topKpiRow).toBeGreaterThan(0);
      expect(bottomKpiRow).toBeGreaterThan(topKpiRow);
    } finally {
      await disposeCanvas(mobile);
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
      let frame = await renderCanvas(setup);
      expect(frame).toContain("▸ src/first.ts");
      expect(frame).toContain("PR_SUMMARY_LINE_01");
      expect(frame).not.toContain("PR_SUMMARY_LINE_28");
      expect(frame).toContain("j/k scroll · ↑↓ row · 1-3 tabs · q quit");

      frame = await pressAndRender(setup, "j", { times: 8 });
      expect(frame).not.toContain("▸ src/first.ts");
      expect(frame).toContain("PR_SUMMARY_LINE_28");

      frame = await pressAndRender(setup, "k", { times: 8 });
      expect(frame).toContain("▸ src/first.ts");
      expect(frame).toContain("PR_SUMMARY_LINE_01");

      frame = await pressAndRender(setup, "2");
      expect(frame).toContain("Changed Files (1/2)");
      expect(frame).toContain("FIRST_01 = 1;");
      expect(frame).not.toContain("FIRST_25 = 25;");
      expect(frame).toContain("j/k scroll · p/n file · 1-3 tabs · q quit");

      frame = await pressAndRender(setup, "j", { times: 6 });
      expect(frame).not.toContain("Changed Files (1/2)");
      expect(frame).not.toContain("FIRST_01 = 1;");
      expect(frame).toContain("FIRST_20 = 20;");
      expect(frame).not.toContain("SECOND_01 = 1;");

      frame = await pressAndRender(setup, "k", { times: 6 });
      expect(frame).toContain("Changed Files (1/2)");
      expect(frame).toContain("FIRST_01 = 1;");

      expect(await pressAndRender(setup, "d", { ctrl: true })).not.toContain("Changed Files (1/2)");

      expect(await pressAndRender(setup, "u", { ctrl: true })).toContain("Changed Files (1/2)");

      const pageDown = "\u001b[6~";
      const pageUp = "\u001b[5~";
      expect(await pressAndRender(setup, pageDown)).not.toContain("Changed Files (1/2)");

      expect(await pressAndRender(setup, pageUp)).toContain("Changed Files (1/2)");

      for (let step = 0; step < 3; step++) {
        await act(async () => {
          await setup.mockMouse.scroll(10, 12, "down");
        });
      }
      expect(await renderCanvas(setup)).toContain("FIRST_06 = 6;");
      expect(setup.captureCharFrame()).not.toContain("Changed Files (1/2)");

      for (let step = 0; step < 3; step++) {
        await act(async () => {
          await setup.mockMouse.scroll(10, 12, "up");
        });
      }
      expect(await renderCanvas(setup)).toContain("Changed Files (1/2)");

      expect(await pressAndRender(setup, "j", { times: 5 })).not.toContain("Changed Files (1/2)");

      frame = await pressAndRender(setup, "n");
      expect(frame).toContain("Changed Files (2/2)");
      expect(frame).toContain("SECOND_01 = 1;");
      expect(frame).not.toContain("FIRST_01 = 1;");

      expect(await pressAndRender(setup, "j", { times: 5 })).not.toContain("Changed Files (2/2)");

      frame = await pressAndRender(setup, "p");
      expect(frame).toContain("Changed Files (1/2)");
      expect(frame).toContain("FIRST_01 = 1;");

      frame = await pressAndRender(setup, "3");
      const noteRow = frame.split("\n").findIndex((ln) => ln.includes("Review Note")) + 2;
      expect(noteRow).toBeGreaterThan(2);

      await clickAndRender(setup, 8, noteRow);

      for (const ch of ["j", "k", "p", "n"]) {
        await act(async () => {
          setup.mockInput.pressKey(ch);
        });
      }
      frame = await renderCanvas(setup);
      expect(frame).toContain("NoteVal=jkpn");
      expect(frame).toContain("Preview Files (1/2)");
      expect(frame).toContain("Review Note");
    } finally {
      await disposeCanvas(setup);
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
      let frame = await renderCanvas(mobile);
      expect(frame).toContain("c comment");

      frame = await pressAndRender(mobile, "c");
      expect(frame).toContain("Comment: src/app.ts");
      for (const ln of frame.split("\n")) {
        expect(ln.length).toBeLessThanOrEqual(44);
      }

      await act(async () => {
        await mobile.mockInput.typeText("discard qpn");
      });
      frame = await pressAndRender(mobile, "escape");
      expect(frame).toContain("Comment cancelled");
      expect(frame).not.toContain("comment]");

      await pressAndRender(mobile, "c");
      await act(async () => {
        await mobile.mockInput.typeText("Guard\x1b]52;c;evil\x07 qpn");
      });
      frame = await pressAndRender(mobile, "enter");
      expect(frame).toContain("[1 comment]");
      for (const ln of frame.split("\n")) {
        expect(ln.length).toBeLessThanOrEqual(44);
      }

      await pressAndRender(mobile, "n");
      await pressAndRender(mobile, "c");
      await act(async () => {
        await mobile.mockInput.typeText("Add test");
      });
      frame = await pressAndRender(mobile, "enter");
      expect(frame).toContain("[2 comments]");
      expect(frame).toContain("S send");

      frame = await pressAndRender(mobile, "S", { flush: true });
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
      await disposeCanvas(mobile);
    }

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
      await renderCanvas(auditSetup);
      await act(async () => {
        auditSetup.mockInput.pressArrow("down");
      });
      await pressAndRender(auditSetup, "2");
      await pressAndRender(auditSetup, "c");
      await act(async () => {
        await auditSetup.mockInput.typeText("Confirm outbound block");
      });
      await act(async () => {
        auditSetup.mockInput.pressEnter();
      });
      await pressAndRender(auditSetup, "S", { flush: true });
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
      await disposeCanvas(auditSetup);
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
      await renderCanvas(decideSetup);
      await act(async () => {
        decideSetup.mockInput.pressArrow("down");
      });
      await pressAndRender(decideSetup, "c");
      await act(async () => {
        await decideSetup.mockInput.typeText("Too much VRAM");
      });
      await act(async () => {
        decideSetup.mockInput.pressEnter();
      });
      await pressAndRender(decideSetup, "S", { flush: true });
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
      await disposeCanvas(decideSetup);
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
      expect(await renderCanvas(setup)).toContain("State One");

      await pressAndRender(setup, "c");
      await act(async () => {
        await setup.mockInput.typeText("Keep across reload");
      });
      expect(await pressAndRender(setup, "enter")).toContain("[1 comment]");

      writeFileSync(specFile, '{"title":"Partial Mid-Write', "utf8");
      const errFrame = await waitForRenderedText(setup, "Spec Validation Error");
      expect(errFrame).toContain("Invalid JSON");
      expect(errFrame).toContain("[1 comment]");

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
      await disposeCanvas(setup);
    }
  });
});
