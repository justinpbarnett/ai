import { describe, expect, test } from "bun:test";
import { readdirSync, readFileSync, statSync } from "node:fs";
import path from "node:path";

function listSourceFiles(dir: string): string[] {
  const out: string[] = [];
  for (const entry of readdirSync(dir)) {
    const full = path.join(dir, entry);
    const st = statSync(full);
    if (st.isDirectory()) {
      out.push(...listSourceFiles(full));
    } else if (/\.(ts|tsx|js|jsx)$/.test(entry)) {
      out.push(full);
    }
  }
  return out;
}

const FORBIDDEN_IMPORTS = new Set(["child_process", "node:child_process"]);

export function scanCompiledSource(filePath: string, sourceText: string): string[] {
  const loader = filePath.endsWith(".tsx") ? "tsx" : "ts";
  const transpiler = new Bun.Transpiler({ loader });
  const scanned = transpiler.scan(sourceText);
  const violations: string[] = [];
  const baseName = path.basename(filePath);

  for (const imp of scanned.imports) {
    if (FORBIDDEN_IMPORTS.has(imp.path)) {
      violations.push(`forbidden import '${imp.path}'`);
    }
  }

  // transformSync strips all TypeScript types and comments using Bun's Zig parser.
  const jsCode = transpiler.transformSync(sourceText);
  const checks: { name: string; re: RegExp; allowedFiles?: Set<string> }[] = [
    { name: "eval(", re: /\beval\s*\(/ },
    { name: "new Function(", re: /\bnew\s+Function\s*\(/ },
    { name: "Function(", re: /(?:^|[^.\w$])Function\s*\(/ },
    { name: "shell: true", re: /\bshell\s*:\s*true\b/ },
    { name: "sh -c / bash -c", re: /["'`](?:\/bin\/)?(?:ba|z)?sh["'`]\s*,\s*["'`]-c["'`]/ },
    { name: "execSync(", re: /\bexecSync\s*\(/ },
    { name: "dangerouslySetInnerHTML", re: /\bdangerouslySetInnerHTML\b/ },
    { name: "innerHTML", re: /\.innerHTML\b/ },
    { name: "Math.min/max spread", re: /\bMath\.(?:min|max)\s*\(\s*\.\.\./ },
    { name: "raw new URL outside url.ts", re: /\bnew\s+URL\s*\(/, allowedFiles: new Set(["url.ts"]) },
    {
      name: "unbounded readFileSync outside sanitize.ts",
      re: /\breadFileSync\s*\(/,
      allowedFiles: new Set(["sanitize.ts"]),
    },
  ];

  for (const { name, re, allowedFiles } of checks) {
    if (allowedFiles?.has(baseName)) continue;
    if (re.test(jsCode)) {
      violations.push(`forbidden construct '${name}'`);
    }
  }
  return violations;
}

describe("static security guardrails", () => {
  test("canvas src contains zero eval, shell execution, spread min/max, or bypassed trust boundaries", () => {
    const srcDir = path.resolve(import.meta.dir, "../src");
    const files = listSourceFiles(srcDir);
    expect(files.length).toBeGreaterThanOrEqual(6);

    for (const file of files) {
      const content = readFileSync(file, "utf8");
      const violations = scanCompiledSource(file, content);
      expect(violations, `${file}: ${violations.join(", ")}`).toEqual([]);
    }
  });

  test("static guard catches every banned bug class in negative samples", () => {
    expect(scanCompiledSource("bad.ts", "import cp from 'node:child_process'; void cp;")).toContain(
      "forbidden import 'node:child_process'"
    );
    expect(scanCompiledSource("bad.ts", "const x = eval('1+1'); void x;")).toContain(
      "forbidden construct 'eval('"
    );
    expect(scanCompiledSource("bad.ts", "const m = Math.min(...arr); void m;")).toContain(
      "forbidden construct 'Math.min/max spread'"
    );
    expect(scanCompiledSource("bad.ts", "const u = new URL('https://x.com'); void u;")).toContain(
      "forbidden construct 'raw new URL outside url.ts'"
    );
    expect(scanCompiledSource("bad.ts", "const s = readFileSync('/tmp/x', 'utf8'); void s;")).toContain(
      "forbidden construct 'unbounded readFileSync outside sanitize.ts'"
    );
  });
});
