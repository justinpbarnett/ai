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
    throw new Error(`Invalid canvas state name '${name}': expected [A-Za-z0-9][A-Za-z0-9._-]{0,63} without '..'`);
  }
  const explicitDir = process.env.REX_CANVAS_STATE_DIR?.trim();
  const baseDir = explicitDir
    ? path.resolve(explicitDir.startsWith("~/") ? path.join(os.homedir(), explicitDir.slice(2)) : explicitDir)
    : path.join(process.env.XDG_STATE_HOME?.trim() || path.join(os.homedir(), ".local", "state"), "rex", "canvas");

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

const valueFlags = new Map<string, { field: "specPath" | "name" | "canvasId" | "commentsOutRaw"; label: string }>([
  ["--spec", { field: "specPath", label: "file path" }],
  ["--name", { field: "name", label: "state name" }],
  ["--canvas-id", { field: "canvasId", label: "value" }],
  ["--comments-out", { field: "commentsOutRaw", label: "file path" }],
]);

function readFlagValue(argv: string[], index: number) {
  const arg = argv[index]!;
  const equals = arg.indexOf("=");
  const flag = equals < 0 ? arg : arg.slice(0, equals);
  const value = arg.slice(equals + 1);
  if (equals >= 0 && flag === "--tasks-target") return { field: "target" as const, value, index };
  if (equals >= 0 && (flag === "--tasks-cli" || flag === "--tasks-db")) {
    if (!path.isAbsolute(value)) throw new Error("Tasks paths must be absolute");
    const field = flag === "--tasks-cli" ? ("cli" as const) : ("db" as const);
    return { field, value, index };
  }
  const option = valueFlags.get(flag);
  if (!option) throw new Error(`Unknown flag '${arg}'`);
  const { field, label } = option;
  if (equals < 0) {
    if (index + 1 >= argv.length) throw new Error(`${flag} requires a ${label}`);
    return { field, value: argv[index + 1]!, index: index + 1 };
  }
  if (!value && field !== "name") throw new Error(`${flag}= requires a non-empty ${label}`);
  return { field, value, index };
}

function parseFlags(argv: string[]) {
  const values = {
    specPath: "",
    name: "default",
    canvasId: "",
    commentsOutRaw: process.env.REX_CANVAS_COMMENTS_OUT?.trim() || "",
  };
  const tasks: TasksRuntime = {};
  let watch = true;
  let noBus = false;

  for (let i = 0; i < argv.length; i++) {
    const arg = argv[i]!;
    if (arg === "--help" || arg === "-h") {
      console.log(
        "Usage: bun run src/index.tsx [--spec <FILE> | --name <NAME>] [--watch|--no-watch] [--no-bus] [--comments-out <FILE>] [--canvas-id <ID>]",
      );
      process.exit(0);
    }
    if (arg === "--tasks-live") tasks.live = true;
    else if (arg === "--watch") watch = true;
    else if (arg === "--no-watch") watch = false;
    else if (arg === "--no-bus") noBus = true;
    else if (!arg.startsWith("-")) values.specPath ||= arg;
    else {
      const { field, value, index } = readFlagValue(argv, i);
      i = index;
      if (field === "target" || field === "cli" || field === "db") tasks[field] = value;
      else values[field] = value;
    }
  }
  return { ...values, tasks, watch, noBus };
}

export function parseCliArgs(argv: string[]): ParsedCliArgs {
  const { specPath, name, canvasId, tasks, watch, noBus, commentsOutRaw } = parseFlags(argv);
  // Only explicit Tasks flags authorize actions, even if a watched spec changes views.
  if (Object.keys(tasks).length === 0) tasks.disabled = true;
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
    } catch {}
    try {
      if (!renderer.isDestroyed) {
        renderer.destroy();
      }
      await renderer.closed;
    } catch {}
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
    />,
  );
}

if (import.meta.main) {
  void main();
}
