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

function scanCompiledSource(filePath: string, sourceText: string): string[] {
  const loader = filePath.endsWith(".tsx") ? "tsx" : "ts";
  const transpiler = new Bun.Transpiler({ loader });
  const scanned = transpiler.scan(sourceText);
  const violations: string[] = [];

  for (const imp of scanned.imports) {
    if (FORBIDDEN_IMPORTS.has(imp.path)) {
      violations.push(`forbidden import '${imp.path}'`);
    }
  }

  // transformSync strips all TypeScript types and comments using Bun's Zig parser.
  const jsCode = transpiler.transformSync(sourceText);
  const checks: { name: string; re: RegExp }[] = [
    { name: "eval(", re: /\beval\s*\(/ },
    { name: "new Function(", re: /\bnew\s+Function\s*\(/ },
    { name: "Function(", re: /(?:^|[^.\w$])Function\s*\(/ },
    { name: "shell: true", re: /\bshell\s*:\s*true\b/ },
    { name: "sh -c / bash -c", re: /["'`](?:\/bin\/)?(?:ba|z)?sh["'`]\s*,\s*["'`]-c["'`]/ },
    { name: "execSync(", re: /\bexecSync\s*\(/ },
  ];

  for (const { name, re } of checks) {
    if (re.test(jsCode)) {
      violations.push(`forbidden construct '${name}'`);
    }
  }
  return violations;
}

describe("static security guardrails", () => {
  test("canvas src contains zero eval, new Function, shell execution, or child_process", () => {
    const srcDir = path.resolve(import.meta.dir, "../src");
    const files = listSourceFiles(srcDir);
    expect(files.length).toBeGreaterThanOrEqual(5);

    for (const file of files) {
      const content = readFileSync(file, "utf8");
      const violations = scanCompiledSource(file, content);
      expect(violations, `${file}: ${violations.join(", ")}`).toEqual([]);
    }
  });
});
