import os from "node:os";
import path from "node:path";
import { createCliRenderer } from "@opentui/core";
import { createRoot } from "@opentui/react";
import { RexCanvasApp } from "./App.tsx";
import { DEFAULT_THEME, getTheme } from "./theme.ts";

function defaultSpecPath(name = "default"): string {
  const base = process.env.XDG_STATE_HOME?.trim() || path.join(os.homedir(), ".local", "state");
  const safeName = name.replace(/[^A-Za-z0-9._-]+/g, "-") || "default";
  return path.join(base, "rex", "canvas", `${safeName}.json`);
}

function parseCliArgs(argv: string[]): { specPath: string } {
  let specPath = "";
  let name = "default";

  for (let i = 0; i < argv.length; i++) {
    const arg = argv[i]!;
    if (arg === "--help" || arg === "-h") {
      console.log("Usage: bun run src/index.tsx [--spec <FILE> | --name <NAME>]");
      process.exit(0);
    }
    if (arg === "--spec" && i + 1 < argv.length) {
      specPath = argv[++i]!;
      continue;
    }
    if (arg.startsWith("--spec=")) {
      specPath = arg.slice("--spec=".length);
      continue;
    }
    if (arg === "--name" && i + 1 < argv.length) {
      name = argv[++i]!;
      continue;
    }
    if (arg.startsWith("--name=")) {
      name = arg.slice("--name=".length);
      continue;
    }
    if (!arg.startsWith("-") && !specPath) {
      specPath = arg;
    }
  }

  const resolved = specPath
    ? path.resolve(specPath.startsWith("~/") ? path.join(os.homedir(), specPath.slice(2)) : specPath)
    : defaultSpecPath(name);
  return { specPath: resolved };
}

async function main() {
  const { specPath } = parseCliArgs(process.argv.slice(2));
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

void main();
