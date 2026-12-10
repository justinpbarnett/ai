import { existsSync, lstatSync } from "node:fs";
import os from "node:os";
import path from "node:path";
import { createCliRenderer } from "@opentui/core";
import { createRoot } from "@opentui/react";
import { RexCanvasApp } from "./App.tsx";
import { isSafeStateName } from "./sanitize.ts";
import { DEFAULT_THEME, getTheme } from "./theme.ts";

export function defaultSpecPath(name = "default"): string {
  if (!isSafeStateName(name)) {
    throw new Error(
      `Invalid canvas state name '${name}': expected [A-Za-z0-9][A-Za-z0-9._-]{0,63} without '..'`
    );
  }
  const explicitDir = process.env.REX_CANVAS_STATE_DIR?.trim();
  const baseDir = explicitDir
    ? path.resolve(explicitDir.startsWith("~/") ? path.join(os.homedir(), explicitDir.slice(2)) : explicitDir)
    : path.join(
        process.env.XDG_STATE_HOME?.trim() || path.join(os.homedir(), ".local", "state"),
        "rex",
        "canvas"
      );

  if (existsSync(baseDir) && lstatSync(baseDir).isSymbolicLink()) {
    throw new Error(`Refusing symlink canvas state directory: ${baseDir}`);
  }
  const dest = path.resolve(baseDir, `${name}.json`);
  if (path.dirname(dest) !== path.resolve(baseDir)) {
    throw new Error(`Path traversal rejected for canvas state name '${name}'`);
  }
  if (existsSync(dest) && lstatSync(dest).isSymbolicLink()) {
    throw new Error(`Refusing symlink canvas spec file: ${dest}`);
  }
  return dest;
}

export function parseCliArgs(argv: string[]): { specPath: string } {
  let specPath = "";
  let name = "default";

  for (let i = 0; i < argv.length; i++) {
    const arg = argv[i]!;
    if (arg === "--help" || arg === "-h") {
      console.log("Usage: bun run src/index.tsx [--spec <FILE> | --name <NAME>]");
      process.exit(0);
    }
    if (arg === "--spec") {
      if (i + 1 >= argv.length) {
        throw new Error("--spec requires a file path");
      }
      specPath = argv[++i]!;
      continue;
    }
    if (arg.startsWith("--spec=")) {
      specPath = arg.slice("--spec=".length);
      if (!specPath) throw new Error("--spec= requires a non-empty file path");
      continue;
    }
    if (arg === "--name") {
      if (i + 1 >= argv.length) {
        throw new Error("--name requires a state name");
      }
      name = argv[++i]!;
      continue;
    }
    if (arg.startsWith("--name=")) {
      name = arg.slice("--name=".length);
      continue;
    }
    if (arg.startsWith("-")) {
      throw new Error(`Unknown flag '${arg}'`);
    }
    if (!specPath) {
      specPath = arg;
    }
  }

  const resolved = specPath
    ? path.resolve(specPath.startsWith("~/") ? path.join(os.homedir(), specPath.slice(2)) : specPath)
    : defaultSpecPath(name);
  return { specPath: resolved };
}

async function main() {
  let specPath: string;
  try {
    ({ specPath } = parseCliArgs(process.argv.slice(2)));
  } catch (err) {
    console.error(`Error: ${err instanceof Error ? err.message : String(err)}`);
    process.exit(2);
  }

  const renderer = await createCliRenderer({
    exitOnCtrlC: true,
    useMouse: true,
    enableMouseMovement: false,
    screenMode: "alternate-screen",
    backgroundColor: getTheme(DEFAULT_THEME).bgRoot,
  });

  const root = createRoot(renderer);
  let shuttingDown = false;

  const shutdown = async () => {
    if (shuttingDown) return;
    shuttingDown = true;
    try {
      root.unmount();
    } catch {
      // Ignore unmount errors during teardown
    }
    try {
      if (!renderer.isDestroyed) {
        renderer.destroy();
      }
      await renderer.closed;
    } catch {
      // Ignore teardown race
    }
    process.exit(0);
  };

  process.once("SIGINT", () => void shutdown());
  process.once("SIGTERM", () => void shutdown());

  root.render(<RexCanvasApp specPath={specPath} onQuit={() => void shutdown()} />);
}

if (import.meta.main) {
  void main();
}
