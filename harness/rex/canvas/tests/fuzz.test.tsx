import { afterEach, describe, expect, test } from "bun:test";
import { lstatSync, mkdtempSync, readdirSync, renameSync, rmSync, symlinkSync, writeFileSync } from "node:fs";
import os from "node:os";
import path from "node:path";
import { testRender } from "@opentui/react/test-utils";
import { act } from "react";
import {
  buildRexBusArgs,
  defaultSpawn,
  dispatchTask,
  executeAction,
  interpolateTemplate,
} from "../src/actions.ts";
import { RexCanvasApp } from "../src/App.tsx";
import {
  CalcError,
  evaluateCalc,
  MAX_CALC_DEPTH,
  MAX_CALC_LENGTH,
  MAX_CALC_TOKENS,
  validateCalc,
} from "../src/calc.ts";
import { defaultSpecPath, parseCliArgs } from "../src/index.tsx";
import {
  MAX_SPEC_BYTES,
  readBoundedUtf8File,
  stripTerminalEscapes,
  writeAtomicUtf8File,
} from "../src/sanitize.ts";
import {
  MAX_NODE_COUNT,
  MAX_TREE_DEPTH,
  parseAndValidateSpec,
  validateSpec,
  type RexCanvasSpec,
} from "../src/schema.ts";
import { validateOpenUrl, validateOpenUrlSpec } from "../src/url.ts";

(globalThis as Record<string, unknown>).IS_REACT_ACT_ENVIRONMENT = true;

const tempDirs: string[] = [];

function makeTempDir(): string {
  const dir = mkdtempSync(path.join(os.tmpdir(), "rex-canvas-fuzz-"));
  tempDirs.push(dir);
  return dir;
}

function makePrng(seed: number): () => number {
  let state = seed >>> 0;
  return () => {
    state = (Math.imul(1664525, state) + 1013904223) >>> 0;
    return state / 0x100000000;
  };
}

afterEach(() => {
  while (tempDirs.length > 0) {
    const dir = tempDirs.pop()!;
    rmSync(dir, { recursive: true, force: true });
  }
});

describe("Surface 1: Terminal escape / OSC / C1 / BiDi sanitization", () => {
  test("handles long incomplete CSI sequences in under 50ms and normalizes Unicode separators", () => {
    const input = "\x1b[" + "#".repeat(50_000) + "!";
    const start = performance.now();
    const cleaned = stripTerminalEscapes(input, { singleLine: true });
    const elapsed = performance.now() - start;
    expect(elapsed).toBeLessThan(50);
    expect(cleaned).toBe(input.slice(2));
    expect(stripTerminalEscapes("a\u2028b\u2029c", { singleLine: true })).toBe("a b c");
    expect(stripTerminalEscapes("a\u2028b\u2029c")).toBe("a\nb\nc");
  });

  test("strips OSC 52, OSC 7501, C1 CSI/OSC, DCS/APC, NUL, CR, and BiDi overrides", () => {
    const payloads = [
      "PR\x1b]52;c;ZXZpbA==\x07Title",
      "PR\x1b]7501;state=done\x1b\\Title",
      "Unterminated\x1b]52;c;ZXZpbA==\nNextLine",
      "\x9d7501;evil\x9cClean",
      "A\x1b[31mRed\x1b[0m\x9b2JB",
      "X\x1bP1$r0m\x1b\\Y\x1b_app\x1b\\Z\x1b^pm\x9cW",
      "Reset\x1bcTail",
      "Trojan\u202eSource\u2066Isolate\u2069\u200fEnd",
      "Null\x00Byte\x07Bel\x08Bs\r\nCRLF",
    ];
    for (const raw of payloads) {
      const multi = stripTerminalEscapes(raw, { singleLine: false });
      const single = stripTerminalEscapes(raw, { singleLine: true });
      for (const out of [multi, single]) {
        expect(out).not.toMatch(/[\x00-\x08\x0b-\x1f\x7f-\x9f]/);
        expect(out).not.toMatch(/[\u061c\u200e\u200f\u202a-\u202e\u2066-\u2069]/);
        expect(out).not.toContain("ZXZpbA==");
        expect(out).not.toContain("7501");
      }
      expect(single).not.toContain("\n");
    }
  });

  test("random fuzz strings never leak control/escape/BiDi bytes through stripTerminalEscapes", () => {
    const rnd = makePrng(42);
    const alphabet = [
      "a",
      "b",
      "1",
      " ",
      "\n",
      "\r",
      "\t",
      "\x00",
      "\x07",
      "\x1b",
      "]",
      "[",
      ";",
      "\\",
      "\x9b",
      "\x9d",
      "\x9c",
      "\u202e",
      "\u2066",
      "\u2069",
    ];
    for (let i = 0; i < 200; i++) {
      let s = "";
      const len = 1 + Math.floor(rnd() * 80);
      for (let j = 0; j < len; j++) {
        s += alphabet[Math.floor(rnd() * alphabet.length)];
      }
      const cleaned = stripTerminalEscapes(s, { singleLine: true });
      expect(cleaned).not.toMatch(/[\x00-\x1f\x7f-\x9f\u061c\u200e\u200f\u202a-\u202e\u2066-\u2069]/);
    }
  });

  test("schema and App render strip OSC/CSI/BiDi before reaching OpenTUI", async () => {
    const res = validateSpec({
      title: "Fix\x1b]52;c;ZXZpbA==\x07\r\nTitle",
      subtitle: "branch\x9b2J -> main\u202e",
      badge: "OPEN\x1b]7501;pwn\x07",
      body: [
        { type: "text", content: "Safe\x1b[31mBody\x00\u202eText" },
        {
          type: "diff",
          title: "src/\x1b]52;c;abc\x07file.ts",
          diff: "--- a/x\n+++ b/x\n@@ -1 +1 @@\n-\x1b]7501;bad\x07old\n+new\x9b2J\n",
        },
      ],
    });
    expect(res.ok).toBe(true);
    if (!res.ok) return;
    expect(res.spec.title).toBe("Fix Title");

    const setup = await testRender(<RexCanvasApp initialSpec={res.spec} />, { width: 56, height: 24 });
    try {
      await act(async () => {
        await setup.renderOnce();
      });
      const frame = setup.captureCharFrame();
      expect(frame).toContain("Fix Title");
      expect(frame).toContain("SafeBodyText");
      expect(frame).not.toContain("ZXZpbA==");
      expect(frame).not.toContain("7501");
      expect(frame).not.toContain("[31m");
      expect(frame).not.toMatch(/[\x00-\x08\x0b-\x1f\x7f-\x9f\u202e]/);
    } finally {
      await setup.dispose();
    }
  });

  test("rejects title that becomes empty after stripping escapes", () => {
    const res = validateSpec({
      title: "\x1b]52;c;ZXZpbA==\x07\x9b2J",
      body: [{ type: "text", content: "ok" }],
    });
    expect(res.ok).toBe(false);
  });
});

describe("Surface 2: Path traversal, symlink escape, and CLI flag checks", () => {
  test("atomic writes reject symlink ancestors and dangling output links before creating files", () => {
    const dir = makeTempDir();
    const link = path.join(dir, "link");
    symlinkSync(dir, link);
    expect(() => writeAtomicUtf8File(path.join(link, "nested", "out"), "unsafe")).toThrow(/symlink/i);
    const dangling = path.join(dir, "dangling");
    symlinkSync(path.join(dir, "missing"), dangling);
    expect(() => writeAtomicUtf8File(dangling, "unsafe")).toThrow(/symlink/i);
    expect(lstatSync(dangling).isSymbolicLink()).toBe(true);
    expect(readdirSync(dir).sort()).toEqual(["dangling", "link"]);
  });

  test("concurrent atomic writers publish one complete private file without temp leftovers", async () => {
    const dir = path.join(makeTempDir(), "nested");
    const dest = path.join(dir, "out.json");
    const tokens = ["a", "b", "c", "d"];
    const writer = `
      import { writeAtomicUtf8File } from "./src/sanitize.ts";
      const [, dest, token] = process.argv;
      for (let i = 0; i < 4; i++) writeAtomicUtf8File(dest, token.repeat(65536));
    `;
    const children = tokens.map((token) => Bun.spawn([process.execPath, "-e", writer, dest, token], {
      cwd: path.resolve(import.meta.dir, ".."),
      stderr: "inherit",
    }));
    expect(await Promise.all(children.map((child) => child.exited))).toEqual([0, 0, 0, 0]);
    const stat = lstatSync(dest);
    expect(stat.isFile()).toBe(true);
    expect(stat.mode & 0o777).toBe(0o600);
    expect(tokens.map((token) => token.repeat(65536))).toContain(readBoundedUtf8File(dest).text);
    expect(readdirSync(dir)).toEqual(["out.json"]);
  });

  test("a plain spec cannot enable Tasks dispatch, mutation keys, or scope refresh", async () => {
    const specFile = path.join(makeTempDir(), "tasks.json");
    const fixture = Bun.spawnSync([
      path.resolve(import.meta.dir, "../../rex-canvas"), "tasks", "--input",
      path.join(import.meta.dir, "tasks-board.json"), "--dry-run",
    ]);
    expect(fixture.exitCode).toBe(0);
    writeFileSync(specFile, fixture.stdout);
    const { tasks, specPath } = parseCliArgs(["--spec", specFile]);
    expect(tasks.disabled).toBe(true);
    const calls: string[][] = [];
    const spawn = async (argv: string[]) => {
      calls.push(argv);
      return { exitCode: 0, stdout: "", stderr: "" };
    };
    expect(await dispatchTask("approve", 5, tasks, spawn)).toEqual({
      ok: false, tone: "danger", message: "Tasks actions disabled outside rex-canvas tasks",
    });
    const setup = await testRender(
      <RexCanvasApp specPath={specPath} watch={false} tasks={tasks} spawnFn={spawn} />,
      { width: 120, height: 30 }
    );
    try {
      await act(async () => { await setup.renderOnce(); });
      expect(setup.captureCharFrame()).toContain("Tasks actions disabled outside rex-canvas tasks.");
      expect(setup.captureCharFrame()).toContain("VERIFICATION RECEIPT");
      for (const key of ["a", "k", "x", "h", "tab"]) {
        await act(async () => {
          if (key === "tab") setup.mockInput.pressTab();
          else setup.mockInput.pressKey(key);
        });
        await act(async () => { await setup.renderOnce(); });
        if (key === "k") expect(setup.captureCharFrame()).toContain("EXTRACTED MESSAGE");
      }
      expect(setup.captureCharFrame()).toContain("[ALL]");
      expect(calls).toEqual([]);
    } finally {
      await act(async () => { await setup.dispose(); });
    }
  });

  test("each Tasks flag opts in and an empty target still prevents CLI discovery", async () => {
    for (const flag of ["--tasks-target=", "--tasks-cli=/test/cli", "--tasks-db=/test/db", "--tasks-live"]) {
      expect(parseCliArgs(["--spec", "spec.json", flag]).tasks.disabled).not.toBe(true);
    }
    const previous = process.env.TASKS_CLI;
    process.env.TASKS_CLI = process.execPath;
    try {
      const result = await dispatchTask("complete", 1, { target: "" }, async () => {
        throw new Error("unexpected spawn");
      }, true);
      expect(result.ok).toBe(false);
    } finally {
      if (previous === undefined) delete process.env.TASKS_CLI;
      else process.env.TASKS_CLI = previous;
    }
  });

  test("defaultSpecPath rejects traversal names and symlink state dirs/files", () => {
    const dir = makeTempDir();
    const prevEnv = process.env.REX_CANVAS_STATE_DIR;
    process.env.REX_CANVAS_STATE_DIR = dir;
    try {
      for (const bad of ["../../evil", "../x", "..", ".", "-flag", "a/b", "a\\b", "bad\x00name", "a".repeat(80)]) {
        expect(() => defaultSpecPath(bad)).toThrow();
      }
      const outside = path.join(path.dirname(dir), "outside.json");
      writeFileSync(outside, '{"title":"outside","body":[{"type":"text","content":"x"}]}', "utf8");
      symlinkSync(outside, path.join(dir, "sym.json"));
      expect(() => defaultSpecPath("sym")).toThrow(/symlink/i);
    } finally {
      if (prevEnv === undefined) delete process.env.REX_CANVAS_STATE_DIR;
      else process.env.REX_CANVAS_STATE_DIR = prevEnv;
    }
  });

  test("parseCliArgs rejects unknown flags, missing flag values, and symlink comments-out", () => {
    expect(() => parseCliArgs(["--unknown"])).toThrow();
    expect(() => parseCliArgs(["--name"])).toThrow();
    expect(() => parseCliArgs(["--spec"])).toThrow();
    expect(() => parseCliArgs(["--spec="])).toThrow();
    expect(() => parseCliArgs(["--comments-out"])).toThrow();
    expect(() => parseCliArgs(["--comments-out="])).toThrow();
    expect(() => parseCliArgs(["--canvas-id"])).toThrow();
    expect(() => parseCliArgs(["--canvas-id="])).toThrow();

    const dir = makeTempDir();
    const specFile = path.join(dir, "spec.json");
    writeFileSync(specFile, '{"title":"A","body":[{"type":"text","content":"x"}]}', "utf8");
    const parsed = parseCliArgs([
      "--spec",
      specFile,
      "--no-watch",
      "--no-bus",
      "--canvas-id",
      "my\x1b]52;c;x\x07-canvas",
      "--comments-out",
      path.join(dir, "out.json"),
    ]);
    expect(parsed.watch).toBe(false);
    expect(parsed.noBus).toBe(true);
    expect(parsed.canvasId).toBe("my-canvas");
    expect(parsed.commentsOutPath).toBe(path.join(dir, "out.json"));

    const realOut = path.join(dir, "real-out.json");
    writeFileSync(realOut, "{}", "utf8");
    const symOut = path.join(dir, "sym-out.json");
    symlinkSync(realOut, symOut);
    expect(() => parseCliArgs(["--spec", specFile, "--comments-out", symOut])).toThrow(/symlink/i);
  });

  test("readBoundedUtf8File rejects oversized files, symlinks when requested, and invalid UTF-8", () => {
    const dir = makeTempDir();
    const badUtf8 = path.join(dir, "bad.json");
    writeFileSync(badUtf8, Buffer.from([0x7b, 0xff, 0xfe, 0x7d]));
    expect(() => readBoundedUtf8File(badUtf8, MAX_SPEC_BYTES)).toThrow();

    const target = path.join(dir, "real.json");
    writeFileSync(target, '{"title":"ok","body":[{"type":"text","content":"hi"}]}', "utf8");
    const link = path.join(dir, "link.json");
    symlinkSync(target, link);
    expect(() => readBoundedUtf8File(link, MAX_SPEC_BYTES, { rejectSymlink: true })).toThrow(/symlink/i);

    const big = path.join(dir, "big.json");
    writeFileSync(big, "x".repeat(256), "utf8");
    expect(() => readBoundedUtf8File(big, 128)).toThrow(/limit/i);
  });
});

describe("defaultSpawn", () => {
  test("drains noisy pipes while bounding UTF-8 bytes on both streams", async () => {
    const child = `
      process.stdout.write("😀".repeat(262144));
      process.stderr.write("é".repeat(524288));
    `;
    const result = await defaultSpawn([process.execPath, "-e", child], undefined, 11);
    expect(result.exitCode).toBe(0);
    expect(result.stdout).toBe("😀😀");
    expect(result.stderr).toBe("é".repeat(8192));
  });

  test("escalates after SIGTERM when a timed-out child keeps running", async () => {
    const child = `
      process.on("SIGTERM", () => console.log("received TERM" + "😀".repeat(3000)));
      setTimeout(() => console.log("still running"), 3000);
    `;
    const start = performance.now();
    const result = await defaultSpawn([process.execPath, "-e", child], undefined, 16384, 500);
    expect(performance.now() - start).toBeLessThan(2500);
    expect(result.exitCode).toBe(124);
    expect(result.stderr).toBe("Command timed out after 500ms");
    const prefix = "received TERM";
    expect(result.stdout).toBe(prefix + "😀".repeat(Math.floor((8192 - prefix.length) / 4)));
  });

  test("returns after the child exits even if a descendant inherits both pipes", async () => {
    const child = `
      Bun.spawn([process.execPath, "-e", "setTimeout(() => {}, 2500)"], {
        stdout: "inherit", stderr: "inherit",
      }).unref();
      console.log("done");
    `;
    const start = performance.now();
    const result = await defaultSpawn([process.execPath, "-e", child]);
    expect(performance.now() - start).toBeLessThan(2000);
    expect(result.exitCode).toBe(0);
    expect(result.stdout.trim()).toBe("done");
  });
});

describe("Surface 3: calc depth/overflow, prototype pollution, template cap, and open_url/rex_bus smuggling", () => {
  test("enforces nesting depth, token count, length, and arg count limits in calc", () => {
    expect(() => validateCalc("(".repeat(MAX_CALC_DEPTH + 10) + "1" + ")".repeat(MAX_CALC_DEPTH + 10))).toThrow(
      CalcError
    );
    expect(() => validateCalc("!".repeat(MAX_CALC_DEPTH + 5) + "true")).toThrow(CalcError);
    expect(() => validateCalc("1 ? 2 : ".repeat(MAX_CALC_DEPTH + 5) + "3")).toThrow(CalcError);
    expect(() => validateCalc("1 + ".repeat(MAX_CALC_TOKENS) + "1")).toThrow(CalcError);
    expect(() => validateCalc("1".repeat(MAX_CALC_LENGTH + 10))).toThrow(CalcError);
    expect(() => validateCalc(`min(${new Array(40).fill("1").join(",")})`)).toThrow(CalcError);

    // Flat sum of 100 terms stays well under depth/token caps
    const flatSum = Array.from({ length: 100 }, (_, i) => `(form.f${i} ? 1 : 0)`).join(" + ");
    expect(() => validateCalc(flatSum)).not.toThrow();
    expect(evaluateCalc(flatSum, { form: { f0: true, f99: true }, selected: {} })).toBe(2);
  });

  test("calc safely clamps division/modulo by zero, NaN, Infinity, and -0", () => {
    const ctx = { form: { big: 1e308, tiny: 1e-308, nan: Number.NaN, negZero: -0 }, selected: {} };
    expect(evaluateCalc("10 / 0", ctx)).toBe(0);
    expect(evaluateCalc("10 % 0", ctx)).toBe(0);
    expect(evaluateCalc("10 / -0", ctx)).toBe(0);
    expect(evaluateCalc("form.big * 10", ctx)).toBe(0);
    expect(evaluateCalc("form.big / form.tiny", ctx)).toBe(0);
    expect(evaluateCalc("form.nan + 5", ctx)).toBe(5);
    expect(Object.is(evaluateCalc("-0", ctx), 0)).toBe(true);
    expect(evaluateCalc("'abc' == 0", ctx)).toBe(false);
    expect(evaluateCalc("'100' == 100", ctx)).toBe(true);
  });

  test("rejects __proto__, constructor, prototype across initial_form, set_form, table columns, and nodes", () => {
    const badSpecs = [
      '{"title":"A","initial_form":{"__proto__":"x"},"body":[{"type":"text","content":"x"}]}',
      '{"title":"A","initial_form":{"constructor":"x"},"body":[{"type":"text","content":"x"}]}',
      '{"title":"A","body":[{"type":"table","id":"t","columns":["__proto__"],"rows":[["v"]]}]}',
      '{"title":"A","body":[{"type":"table","id":"__proto__","columns":["a"],"rows":[]}]}',
      '{"title":"A","body":[{"type":"button","label":"B","action":{"type":"set_form","values":{"__proto__":"x"}}}]}',
      '{"title":"A","body":[{"type":"button","label":"B","action":{"type":"set_form","values":{"prototype":"x"}}}]}',
      '{"title":"A","body":[{"type":"input","name":"constructor"}]}',
      '{"title":"A","body":[{"type":"toggle","name":"__proto__","label":"X"}]}',
    ];
    for (const jsonText of badSpecs) {
      expect(parseAndValidateSpec(jsonText).ok).toBe(false);
    }
  });

  test("template interpolation stays bounded and non-recursive", () => {
    const selfCtx = { form: { a: "{{form.b}}", b: "{{form.a}}" }, selected: {} };
    expect(interpolateTemplate("{{form.a}}", selfCtx)).toBe("{{form.b}}");

    const amp = interpolateTemplate("{{form.a}}".repeat(2000), { form: { a: "x".repeat(2000) }, selected: {} });
    expect(amp.length).toBeLessThanOrEqual(262_144);
  });

  test("open_url and rex_bus block smuggling, leading hyphens, and newlines", async () => {
    const badSpecs = [
      "-https://example.com",
      "--flag={{form.u}}",
      "file:///etc/passwd",
      "javascript:alert(1)",
      "https://user:pass@example.com",
      "https://example.com/\x9b2J",
      "https://example.com/\u202eevil",
      "foo{{form.a}}:bar",
    ];
    for (const u of badSpecs) {
      expect(validateOpenUrlSpec(u).ok).toBe(false);
    }
    expect(validateOpenUrl("https://example.com/ok\r\n").ok).toBe(false);
    expect(validateOpenUrl("https://user:pass@example.com/").ok).toBe(false);

    const trailingNl = await executeAction(
      { type: "open_url", url: "https://example.com/{{form.q}}" },
      { form: { q: "x\n" }, selected: {} },
      {
        setFormValues: () => {},
        reloadSpec: () => {},
        spawn: async () => {
          throw new Error("spawn must not be called");
        },
      }
    );
    expect(trailingNl.ok).toBe(false);

    expect(() =>
      buildRexBusArgs({ type: "rex_bus", to: "--evil", state: "info", summary: "ok" }, { form: {}, selected: {} })
    ).toThrow();
    const safeBus = buildRexBusArgs(
      {
        type: "rex_bus",
        to: "chief",
        state: "info",
        summary: "-flag\x1b]52;c;ZXZpbA==\x07",
        body: "--body-file=/etc/passwd\nline2",
        needs_decision: "-confirm",
        task_id: "-T1",
        artifacts: ["-art"],
      },
      { form: {}, selected: {} }
    );
    expect(safeBus).toContain("--summary=-flag");
    expect(safeBus).toContain("--body=--body-file=/etc/passwd\nline2");
    expect(safeBus).toContain("--task-id=-T1");
    expect(safeBus).toContain("--needs-decision=-confirm");
    expect(safeBus).toContain("--artifact=-art");
  });
});

describe("Surface 4: Schema recursion, malformed hot-reload, SQL diffs, and tiny terminal bounds", () => {
  test("rejects deeply nested trees, excessive node counts, and oversized specs without stack overflow", () => {
    let deep: Record<string, unknown> = { type: "text", content: "leaf" };
    for (let i = 0; i < MAX_TREE_DEPTH + 10; i++) {
      deep = { type: "card", children: [deep] };
    }
    const deepRes = validateSpec({ title: "Deep", body: [deep] });
    expect(deepRes.ok).toBe(false);

    const many = Array.from({ length: MAX_NODE_COUNT + 50 }, (_, i) => ({
      type: "text",
      content: `item ${i}`,
    }));
    const manyRes = validateSpec({ title: "Many", body: many });
    expect(manyRes.ok).toBe(false);

    const huge = '{"title":"Huge","body":[{"type":"text","content":"' + "a".repeat(MAX_SPEC_BYTES + 10) + '"}]}';
    expect(parseAndValidateSpec(huge).ok).toBe(false);
  });

  test("handles malformed UTF-8 and concurrent atomic swaps cleanly without crashing", async () => {
    const dir = makeTempDir();
    const specFile = path.join(dir, "view.json");
    const tmpFile = path.join(dir, ".view.json.tmp");

    writeFileSync(
      specFile,
      JSON.stringify({ title: "Initial", body: [{ type: "text", content: "Ready" }] }),
      "utf8"
    );

    const setup = await testRender(<RexCanvasApp specPath={specFile} pollIntervalMs={15} />, {
      width: 44,
      height: 20,
    });
    try {
      await act(async () => {
        await setup.renderOnce();
      });
      expect(setup.captureCharFrame()).toContain("Ready");

      // Write invalid UTF-8 bytes atomically -> inline error card, no crash
      writeFileSync(tmpFile, Buffer.from([0x7b, 0xff, 0xfe, 0x7d]));
      renameSync(tmpFile, specFile);
      await new Promise((r) => setTimeout(r, 40));
      await act(async () => {
        await setup.renderOnce();
      });
      const errFrame = setup.captureCharFrame();
      expect(errFrame).toContain("● err");
      expect(errFrame).toContain("Invalid byte");

      // Concurrent rapid atomic swaps settle cleanly on latest valid spec
      for (let i = 1; i <= 6; i++) {
        writeFileSync(
          tmpFile,
          JSON.stringify({ title: `Swap ${i}`, body: [{ type: "text", content: `Round ${i}` }] }),
          "utf8"
        );
        renameSync(tmpFile, specFile);
      }
      await new Promise((r) => setTimeout(r, 60));
      await act(async () => {
        await setup.renderOnce();
      });
      const finalFrame = setup.captureCharFrame();
      expect(finalFrame).toContain("Round 6");
      expect(finalFrame).not.toContain("Spec Error");
    } finally {
      await setup.dispose();
    }
  });

  test("renders SQL/Markdown --- lines inside hunks without splitting diff files", async () => {
    const sqlDiff = [
      "diff --git a/query.sql b/query.sql",
      "--- a/query.sql",
      "+++ b/query.sql",
      "@@ -1,2 +1,1 @@",
      "--- old sql comment",
      " SELECT 1;",
    ].join("\n");
    const spec: RexCanvasSpec = {
      title: "SQL Diff",
      initial_form: {},
      body: [{ type: "diff_files", id: "df", diff: sqlDiff }],
    };
    const setup = await testRender(<RexCanvasApp initialSpec={spec} />, { width: 64, height: 22 });
    try {
      await act(async () => {
        await setup.renderOnce();
      });
      const frame = setup.captureCharFrame();
      expect(frame).toContain("Files (1/1)");
      expect(frame).toContain("--- old sql comment");
      expect(frame).not.toContain("old sql comment (+");
    } finally {
      await setup.dispose();
    }
  });

  test("renders empty tables/diffs cleanly and respects 20x10, 44x36, and 160x48 viewport bounds", async () => {
    const spec: RexCanvasSpec = {
      title: "Bounds Matrix With Very Long Title For Stress",
      subtitle: "feature/very-long-branch-name -> main · @user",
      badge: { text: "VERIFIED", tone: "success" },
      initial_form: {},
      tabs: [
        {
          id: "empty",
          label: "Overview",
          badge: "0",
          body: [
            {
              type: "row",
              children: [
                { type: "kpi", label: "Files", value: 0, delta: "empty", tone: "info" },
                { type: "kpi", label: "CI", value: "none", tone: "neutral" },
              ],
            },
            {
              type: "table",
              id: "files",
              title: "Changed Files (0)",
              columns: [
                { key: "op", label: "Op", width: 4, hide_narrow: true },
                { key: "path", label: "Path" },
              ],
              rows: [],
            },
          ],
        },
        {
          id: "diff",
          label: "Diff",
          body: [{ type: "diff", title: "patch.diff", diff: "--- a/a\n+++ b/a\n@@ -1 +1 @@\n-a\n+b\n" }],
        },
      ],
    };

    for (const [w, h] of [
      [20, 10],
      [44, 36],
      [160, 48],
    ] as const) {
      const setup = await testRender(<RexCanvasApp initialSpec={spec} />, { width: w, height: h });
      try {
        await act(async () => {
          await setup.renderOnce();
        });
        const frame = setup.captureCharFrame();
        const lines = frame.split("\n");
        for (const ln of lines) {
          expect(ln.length).toBeLessThanOrEqual(w);
        }
        expect(frame).toContain("■");
      } finally {
        await setup.dispose();
      }
    }
  });
});
