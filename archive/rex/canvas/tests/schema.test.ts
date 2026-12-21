import { describe, expect, test } from "bun:test";
import { parseAndValidateSpec, validateSpec } from "../src/schema.ts";

describe("schema validation", () => {
  test("accepts full declarative spec with tabs and all node types", () => {
    const raw = {
      title: "Chief Command Canvas",
      subtitle: "Live workspace overview",
      badge: { text: "LIVE", tone: "emerald" },
      footer: "1-4 tabs · q quit",
      initial_form: { salary: 250000, bonus_on: true, region: "east" },
      tabs: [
        {
          id: "fleet",
          label: "Fleet",
          badge: "3",
          body: [
            {
              type: "row",
              gap: 1,
              children: [
                { type: "kpi", label: "Comp", calc: "fmt_usd(form.salary)", tone: "cyan" },
                { type: "kpi", label: "Active", value: 4, format: "number", tone: "success" },
              ],
            },
            {
              type: "card",
              title: "Summary",
              tone: "info",
              children: [
                { type: "text", content: "Region: {{form.region}}", bold: true },
                { type: "markdown", content: "- **Ready**\n- `ok`" },
              ],
            },
            {
              type: "input",
              name: "salary",
              label: "Base Salary",
              placeholder: "250000",
            },
            { type: "toggle", name: "bonus_on", label: "Include bonus" },
            {
              type: "select",
              name: "region",
              label: "Region",
              options: ["east", { label: "West", value: "west" }],
            },
            {
              type: "table",
              id: "oss",
              title: "OSS PRs",
              columns: ["repo", { key: "status", label: "Status" }],
              rows: [{ repo: "fastapi", status: "open", url: "https://github.com/fastapi/fastapi/pull/1" }],
            },
            {
              type: "row",
              children: [
                {
                  type: "button",
                  label: "Open PR",
                  tone: "accent",
                  action: { type: "open_url", url: "{{selected.oss.url}}" },
                },
                {
                  type: "button",
                  label: "Notify Chief",
                  tone: "success",
                  action: {
                    type: "rex_bus",
                    to: "chief",
                    state: "info",
                    summary: "Selected {{selected.oss.repo}}",
                  },
                },
                {
                  type: "button",
                  label: "Preset",
                  action: { type: "set_form", values: { salary: 300000 } },
                },
                {
                  type: "button",
                  label: "Reload",
                  action: { type: "reload" },
                },
              ],
            },
          ],
        },
        {
          label: "Diff",
          body: [
            {
              type: "diff",
              title: "patch.diff",
              content: "--- a/x.ts\n+++ b/x.ts\n@@ -1 +1 @@\n-old\n+new\n",
            },
          ],
        },
      ],
    };

    const res = validateSpec(raw);
    expect(res.ok).toBe(true);
    if (res.ok) {
      expect(res.spec.badge?.tone).toBe("success");
      expect(res.spec.tabs).toHaveLength(2);
    }
  });

  test("rejects missing title, missing body/tabs, and invalid JSON", () => {
    expect(parseAndValidateSpec("{not json").ok).toBe(false);
    const noTitle = validateSpec({ body: [{ type: "text", content: "hi" }] });
    expect(noTitle.ok).toBe(false);
    const emptyBody = validateSpec({ title: "Demo" });
    expect(emptyBody.ok).toBe(false);
  });

  test("rejects dangerous keys and unsupported action or node types", () => {
    const badAction = validateSpec({
      title: "Evil",
      body: [
        {
          type: "button",
          label: "Run",
          action: { type: "shell", command: "rm -rf /" },
        },
      ],
    });
    expect(badAction.ok).toBe(false);

    const badKey = validateSpec({
      title: "Evil",
      body: [{ type: "text", content: "ok", eval: "process.exit(1)" }],
    });
    expect(badKey.ok).toBe(false);

    const badCalc = validateSpec({
      title: "Bad Calc",
      body: [{ type: "kpi", label: "X", calc: "process.exit(1)" }],
    });
    expect(badCalc.ok).toBe(false);

    const badUrl = validateSpec({
      title: "Bad URL",
      body: [
        {
          type: "button",
          label: "XSS",
          action: { type: "open_url", url: "javascript:alert(1)" },
        },
      ],
    });
    expect(badUrl.ok).toBe(false);
  });

  test("validates diff_files nodes, filter_file on diff, and hide_narrow on table columns", () => {
    const okSpec = validateSpec({
      title: "PR Diff Review",
      initial_form: { selected_file: "src/a.ts" },
      body: [
        {
          type: "table",
          id: "files",
          columns: [
            { key: "op", label: "Op", width: 4, hide_narrow: true },
            { key: "path", label: "File" },
          ],
          rows: [{ op: "MOD", path: "src/a.ts" }],
        },
        {
          type: "diff_files",
          id: "pr_diff",
          title: "Files",
          bind_form: "selected_file",
          max_rows: 10,
          files: [
            { path: "src/a.ts", diff: "--- a/src/a.ts\n+++ b/src/a.ts\n@@ -1 +1 @@\n-old\n+new\n", added: 1, removed: 1 },
            { path: "src/b.ts", diff: "--- a/src/b.ts\n+++ b/src/b.ts\n@@ -2 +2 @@\n-foo\n+bar\n" },
          ],
        },
        {
          type: "diff",
          diff: "--- a/src/a.ts\n+++ b/src/a.ts\n@@ -1 +1 @@\n-a\n+b\n",
          filter_file: "{{form.selected_file}}",
        },
      ],
    });
    expect(okSpec.ok).toBe(true);
    if (okSpec.ok) {
      const dfNode = okSpec.spec.body?.[1];
      expect(dfNode?.type).toBe("diff_files");
      if (dfNode?.type === "diff_files") {
        expect(dfNode.max_rows).toBe(10);
      }
    }

    for (const badMaxRows of [0, -3, 1.5, "5"]) {
      const badDiffMax = validateSpec({
        title: "Invalid max_rows on diff_files",
        body: [
          {
            type: "diff_files",
            max_rows: badMaxRows,
            files: [{ path: "x.ts", diff: "@@ -1 +1 @@\n+x\n" }],
          },
        ],
      });
      expect(badDiffMax.ok).toBe(false);
    }

    const emptyDiffFiles = validateSpec({
      title: "Invalid diff_files",
      body: [{ type: "diff_files", title: "Empty" }],
    });
    expect(emptyDiffFiles.ok).toBe(false);

    const evilDiffFileKey = validateSpec({
      title: "Forbidden key in diff_files",
      body: [
        {
          type: "diff_files",
          files: [{ path: "x.ts", diff: "@@ -1 +1 @@\n+x\n", eval: "1+1" }],
        },
      ],
    });
    expect(evilDiffFileKey.ok).toBe(false);
  });

  test("accepts optional theme ('pattern26' | 'slate') and rejects unsupported themes", () => {
    const p26 = validateSpec({
      title: "Themed Canvas",
      theme: "pattern26",
      body: [{ type: "text", content: "hi" }],
    });
    expect(p26.ok).toBe(true);
    if (p26.ok) expect(p26.spec.theme).toBe("pattern26");

    const slate = validateSpec({
      title: "Slate Canvas",
      theme: "SLATE",
      body: [{ type: "text", content: "hi" }],
    });
    expect(slate.ok).toBe(true);
    if (slate.ok) expect(slate.spec.theme).toBe("slate");

    const badTheme = validateSpec({
      title: "Bad Theme",
      theme: "neon-pink",
      body: [{ type: "text", content: "hi" }],
    });
    expect(badTheme.ok).toBe(false);
  });

  test("validates optional canvas_id, view, and comments_to metadata safely", () => {
    const ok = validateSpec({
      title: "PR #1",
      canvas_id: "repo-pr-1\x1b]52;c;evil\x07",
      view: "PR",
      comments_to: "chief",
      body: [{ type: "text", content: "hi" }],
    });
    expect(ok.ok).toBe(true);
    if (ok.ok) {
      expect(ok.spec.canvas_id).toBe("repo-pr-1");
      expect(ok.spec.view).toBe("pr");
      expect(ok.spec.comments_to).toBe("chief");
    }

    const badTo = validateSpec({
      title: "Bad comments_to",
      comments_to: "--evil-flag",
      body: [{ type: "text", content: "hi" }],
    });
    expect(badTo.ok).toBe(false);
  });
});
