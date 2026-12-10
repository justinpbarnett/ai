import { describe, expect, test } from "bun:test";
import {
  buildRexBusArgs,
  CalcError,
  evaluateCalc,
  executeAction,
  fmtUsd,
  interpolateTemplate,
  validateCalc,
  validateOpenUrl,
  type ActionContext,
} from "../src/actions.ts";

const CTX: ActionContext = {
  form: {
    salary: 240000,
    bonus_pct: 15,
    include_equity: true,
    equity_annual: "60,000",
    tier: "senior",
  },
  selected: {
    oss: {
      repo: "pydantic/pydantic",
      pr: "#9912",
      url: "https://github.com/pydantic/pydantic/pull/9912?w=1#files",
      stars: 21000,
    },
  },
};

describe("safe arithmetic evaluator (zero eval)", () => {
  test("evaluates arithmetic, comparisons, ternaries, and whitelisted functions", () => {
    expect(evaluateCalc("form.salary + (form.salary * form.bonus_pct / 100)", CTX)).toBe(276000);
    expect(
      evaluateCalc(
        "fmt_usd(form.salary + (form.include_equity ? form.equity_annual : 0))",
        CTX
      )
    ).toBe("$300,000");
    expect(evaluateCalc("min(10, 4, 25)", CTX)).toBe(4);
    expect(evaluateCalc("max(10, 4, 25)", CTX)).toBe(25);
    expect(evaluateCalc("round(123.456, 2)", CTX)).toBe(123.46);
    expect(evaluateCalc("form.salary >= 200000 ? 'high' : 'base'", CTX)).toBe("high");
    expect(evaluateCalc("form.tier == 'senior' ? 1 : 0", CTX)).toBe(1);
    expect(evaluateCalc("selected.oss.stars > 10000 && form.include_equity", CTX)).toBe(true);
    expect(fmtUsd(-1250)).toBe("-$1,250");
  });

  test("rejects every code injection vector and prototype traversal", () => {
    const payloads = [
      "process.exit(1)",
      "eval('1+1')",
      "Function('return 1')()",
      "new Function('return 1')()",
      "globalThis.Bun.spawn(['id'])",
      "Bun.spawn(['ls'])",
      "form.__proto__",
      "form.constructor",
      "constructor.constructor('return process')()",
      "form.salary = 999",
      "form.salary; process.exit(1)",
      "(() => 42)()",
      "require('fs')",
      "unknown_fn(1)",
      "other.field + 1",
    ];
    for (const expr of payloads) {
      expect(() => validateCalc(expr)).toThrow(CalcError);
      expect(() => evaluateCalc(expr, CTX)).toThrow(CalcError);
    }
  });
});

describe("safe URL validation", () => {
  test("permits valid http and https URLs", () => {
    const ok1 = validateOpenUrl("https://github.com/pydantic/pydantic/pull/9912?w=1#files");
    expect(ok1.ok).toBe(true);
    const ok2 = validateOpenUrl("http://localhost:8080/health");
    expect(ok2.ok).toBe(true);
  });

  test("rejects javascript:, file:, data:, and shell metacharacter injection payloads", () => {
    const badUrls = [
      "javascript:alert(1)",
      "JAVASCRIPT:alert(document.cookie)",
      "file:///etc/passwd",
      "data:text/html,<script>alert(1)</script>",
      "ftp://example.com/file",
      "https://example.com; rm -rf /",
      "https://example.com/$(whoami)",
      "https://example.com/`id`",
      "https://example.com && whoami",
      "https://example.com|cat /etc/passwd",
      "https://example.com/a\nrm -rf /",
      "   ",
    ];
    for (const raw of badUrls) {
      const res = validateOpenUrl(raw);
      expect(res.ok).toBe(false);
    }
  });
});

describe("template interpolation & rex-bus argv builder", () => {
  test("interpolates form and selected paths safely without prototype leak", () => {
    expect(interpolateTemplate("PR {{selected.oss.pr}} in {{selected.oss.repo}}", CTX)).toBe(
      "PR #9912 in pydantic/pydantic"
    );
    expect(interpolateTemplate("{{form.__proto__}}|{{form.missing}}", CTX)).toBe("|");
  });

  test("builds strict argv array for rex-bus send and executes without shell", async () => {
    const argv = buildRexBusArgs(
      {
        type: "rex_bus",
        to: "chief",
        state: "blocked",
        summary: "Approve PR {{selected.oss.pr}} for {{form.tier}}",
        body: "Salary={{form.salary}}",
        task_id: "OSS-1",
        needs_decision: "Merge or close?",
        artifacts: ["{{selected.oss.url}}"],
        policy: "enqueue",
      },
      { ...CTX, fromAgent: "rex-canvas" }
    );

    expect(argv).toEqual([
      "send",
      "--to",
      "chief",
      "--state",
      "blocked",
      "--summary",
      "Approve PR #9912 for senior",
      "--from",
      "rex-canvas",
      "--json",
      "--body",
      "Salary=240000",
      "--task-id",
      "OSS-1",
      "--needs-decision",
      "Merge or close?",
      "--policy",
      "enqueue",
      "--artifact",
      "https://github.com/pydantic/pydantic/pull/9912?w=1#files",
    ]);

    const spawned: string[][] = [];
    const feedback = await executeAction(
      {
        type: "rex_bus",
        to: "chief",
        state: "info",
        summary: "Ping {{selected.oss.repo}}",
      },
      CTX,
      {
        setFormValues: () => {},
        reloadSpec: () => {},
        spawn: async (cmd) => {
          spawned.push(cmd);
          return { exitCode: 0, stdout: JSON.stringify({ id: 77 }), stderr: "" };
        },
      }
    );
    expect(spawned).toHaveLength(1);
    expect(spawned[0]![0]).toContain("rex-bus");
    expect(spawned[0]!.slice(1)).toContain("Ping pydantic/pydantic");
    expect(feedback.ok).toBe(true);
    expect(feedback.busId).toBe(77);
    expect(feedback.message).toBe("sent rex-bus #77 -> chief");
  });

  test("open_url action interpolates selected URL, validates, and invokes rex open argv", async () => {
    const spawned: string[][] = [];
    const okRes = await executeAction(
      { type: "open_url", url: "{{selected.oss.url}}" },
      CTX,
      {
        setFormValues: () => {},
        reloadSpec: () => {},
        spawn: async (cmd) => {
          spawned.push(cmd);
          return { exitCode: 0, stdout: "", stderr: "" };
        },
      }
    );
    expect(okRes.ok).toBe(true);
    expect(spawned[0]!.slice(1)).toEqual([
      "open",
      "https://github.com/pydantic/pydantic/pull/9912?w=1#files",
    ]);

    const blockedRes = await executeAction(
      { type: "open_url", url: "{{selected.bad.url}}" },
      {
        form: {},
        selected: { bad: { url: "javascript:alert(1)" } },
      },
      {
        setFormValues: () => {},
        reloadSpec: () => {},
        spawn: async () => {
          throw new Error("spawn must never be called for disallowed schemes");
        },
      }
    );
    expect(blockedRes.ok).toBe(false);
    expect(blockedRes.tone).toBe("danger");
  });
});
