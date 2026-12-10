import { existsSync } from "node:fs";
import path from "node:path";
import { MAX_SPEC_BYTES, readBoundedUtf8File, readBoundedUtf8Stdin } from "./sanitize.ts";
import { parseAndValidateSpec } from "./schema.ts";

function main(): void {
  const args = process.argv.slice(2);
  let jsonOut = false;
  let target = "";

  for (const arg of args) {
    if (arg === "--json") {
      jsonOut = true;
    } else if (arg === "--help" || arg === "-h") {
      console.log("Usage: bun run src/validate.ts [--json] <FILE | ->");
      process.exit(0);
    } else if (arg.startsWith("-") && arg !== "-") {
      const errMsg = `Unknown flag: ${arg}`;
      if (jsonOut) {
        console.log(JSON.stringify({ ok: false, errors: [errMsg] }));
      } else {
        console.error(errMsg);
      }
      process.exit(2);
    } else if (!target) {
      target = arg;
    }
  }

  if (!target) {
    console.error("Error: specify a spec file path or '-' for stdin");
    process.exit(2);
  }

  let rawText = "";
  try {
    if (target === "-") {
      rawText = readBoundedUtf8Stdin(MAX_SPEC_BYTES);
    } else {
      const resolved = path.resolve(target);
      if (!existsSync(resolved)) {
        const errMsg = `File not found: ${resolved}`;
        if (jsonOut) {
          console.log(JSON.stringify({ ok: false, errors: [errMsg] }));
        } else {
          console.error(errMsg);
        }
        process.exit(1);
      }
      rawText = readBoundedUtf8File(resolved, MAX_SPEC_BYTES).text;
    }
  } catch (err) {
    const msg = err instanceof Error ? err.message : String(err);
    if (jsonOut) {
      console.log(JSON.stringify({ ok: false, errors: [msg] }));
    } else {
      console.error(msg);
    }
    process.exit(1);
  }

  const res = parseAndValidateSpec(rawText);
  if (!res.ok) {
    if (jsonOut) {
      console.log(JSON.stringify({ ok: false, errors: res.errors }));
    } else {
      for (const e of res.errors) {
        console.error(`Error: ${e}`);
      }
    }
    process.exit(1);
  }

  const payload = {
    ok: true,
    title: res.spec.title,
    tabs: res.spec.tabs?.length ?? 0,
    body_nodes: res.spec.body?.length ?? 0,
  };
  if (jsonOut) {
    console.log(JSON.stringify(payload));
  } else {
    console.log(`VALID: ${payload.title} (tabs=${payload.tabs}, body=${payload.body_nodes})`);
  }
}

main();
