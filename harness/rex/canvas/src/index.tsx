import { existsSync, lstatSync } from "node:fs";
import os from "node:os";
import path from "node:path";
import { createCliRenderer } from "@opentui/core";
import { createRoot } from "@opentui/react";
import type { PinnedCommentBatchPayload, TasksRuntime } from "./actions.ts";
import { RexCanvasApp } from "./App.tsx";
import { isSafeStateName, stripTerminalEscapes } from "./sanitize.ts";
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

export interface ParsedCliArgs {
  specPath: string;
  canvasId: string;
  tasks: TasksRuntime;
  watch: boolean;
  noBus: boolean;
  commentsOutPath?: string;
}

function expandHomePath(raw: string): string {
  return path.resolve(raw.startsWith("~/") ? path.join(os.homedir(), raw.slice(2)) : raw);
}

export function parseCliArgs(argv: string[]): ParsedCliArgs {
  let specPath = "";
  let name = "default";
  let canvasId = "";
  const tasks: TasksRuntime = {};
  let watch = true;
  let noBus = false;
  let commentsOutRaw = process.env.REX_CANVAS_COMMENTS_OUT?.trim() || "";

  for (let i = 0; i < argv.length; i++) {
    const arg = argv[i]!;
    if (arg === "--help" || arg === "-h") {
      console.log(
        "Usage: bun run src/index.tsx [--spec <FILE> | --name <NAME>] [--watch|--no-watch] [--no-bus] [--comments-out <FILE>] [--canvas-id <ID>]"
      );
      process.exit(0);
    }
    if (arg.startsWith("--tasks-target=")) {
      tasks.target = arg.slice("--tasks-target=".length);
      continue;
    }
    if (arg === "--tasks-live") {
      tasks.live = true;
      continue;
    }
    if (arg.startsWith("--tasks-cli=") || arg.startsWith("--tasks-db=")) {
      const value = arg.slice(arg.indexOf("=") + 1);
      if (!path.isAbsolute(value)) throw new Error("Tasks paths must be absolute");
      if (arg.startsWith("--tasks-cli=")) tasks.cli = value;
      else tasks.db = value;
      continue;
    }
    if (arg === "--watch") {
      watch = true;
      continue;
    }
    if (arg === "--no-watch") {
      watch = false;
      continue;
    }
    if (arg === "--no-bus") {
      noBus = true;
      continue;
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
    if (arg === "--canvas-id") {
      if (i + 1 >= argv.length) {
        throw new Error("--canvas-id requires a value");
      }
      canvasId = argv[++i]!;
      continue;
    }
    if (arg.startsWith("--canvas-id=")) {
      canvasId = arg.slice("--canvas-id=".length);
      if (!canvasId) throw new Error("--canvas-id= requires a non-empty value");
      continue;
    }
    if (arg === "--comments-out") {
      if (i + 1 >= argv.length) {
        throw new Error("--comments-out requires a file path");
      }
      commentsOutRaw = argv[++i]!;
      continue;
    }
    if (arg.startsWith("--comments-out=")) {
      commentsOutRaw = arg.slice("--comments-out=".length);
      if (!commentsOutRaw) throw new Error("--comments-out= requires a non-empty file path");
      continue;
    }
    if (arg.startsWith("-")) {
      throw new Error(`Unknown flag '${arg}'`);
    }
    if (!specPath) {
      specPath = arg;
    }
  }

  const resolved = specPath ? expandHomePath(specPath) : defaultSpecPath(name);
  let commentsOutPath: string | undefined;
  if (commentsOutRaw) {
    const outResolved = expandHomePath(commentsOutRaw);
    if (existsSync(outResolved) && lstatSync(outResolved).isSymbolicLink()) {
      throw new Error(`Refusing symlink comments output file: ${outResolved}`);
    }
    commentsOutPath = outResolved;
  }
  const cleanCanvasId =
    stripTerminalEscapes(canvasId, { singleLine: true }).trim() ||
    (specPath ? path.basename(resolved, path.extname(resolved)) : name);

  return {
    specPath: resolved,
    tasks,
    canvasId: cleanCanvasId,
    watch,
    noBus,
    commentsOutPath,
  };
}

async function main() {
  let cliArgs: ParsedCliArgs;
  try {
    cliArgs = parseCliArgs(process.argv.slice(2));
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
  const flushedBatches: PinnedCommentBatchPayload[] = [];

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
    if (cliArgs.noBus && !cliArgs.commentsOutPath && flushedBatches.length > 0) {
      for (const batch of flushedBatches) {
        process.stdout.write(`${JSON.stringify(batch)}\n`);
      }
    }
    process.exit(0);
  };

  process.once("SIGINT", () => void shutdown());
  process.once("SIGTERM", () => void shutdown());

  root.render(
    <RexCanvasApp
      specPath={cliArgs.specPath}
      tasks={cliArgs.tasks}
      canvasId={cliArgs.canvasId}
      watch={cliArgs.watch}
      noBus={cliArgs.noBus}
      commentsOutPath={cliArgs.commentsOutPath}
      onFlushComments={
        cliArgs.noBus && !cliArgs.commentsOutPath
          ? (batch) => {
              flushedBatches.push(batch);
            }
          : undefined
      }
      onQuit={() => void shutdown()}
    />
  );
}

if (import.meta.main) {
  void main();
}
