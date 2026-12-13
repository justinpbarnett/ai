import { existsSync } from "node:fs";
import path from "node:path";
import {
  CalcError,
  evaluateCalc,
  fmtUsd,
  resolveSafePath,
  validateCalc,
  type CalcContext,
  type CalcScalar,
} from "./calc.ts";
import {
  MAX_SPEC_BYTES,
  clampString,
  isSafeIdentifier,
  stripTerminalEscapes,
  writeAtomicUtf8File,
} from "./sanitize.ts";
import { isTaskId, type RexAction, type Scalar, type Tone } from "./schema.ts";
import { validateOpenUrl } from "./url.ts";

export { CalcError, evaluateCalc, fmtUsd, validateCalc, validateOpenUrl };
export type { CalcContext };

export const MAX_TEMPLATE_EXPANSIONS = 256;
export const MAX_INTERPOLATED_LEN = 262_144;
export const SPAWN_TIMEOUT_MS = 15_000;

export interface ActionContext {
  form: Record<string, Scalar>;
  selected: Record<string, Record<string, Scalar>>;
  fromAgent?: string;
}

export interface ActionFeedback {
  ok: boolean;
  tone: Tone;
  message: string;
  busId?: number;
}

export interface SpawnResult {
  exitCode: number;
  stdout: string;
  stderr: string;
}

export type SpawnFn = (argv: string[], input?: string) => Promise<SpawnResult>;

export interface ActionCallbacks {
  setFormValues: (values: Record<string, Scalar>) => void;
  reloadSpec: () => void;
  spawn?: SpawnFn;
}

export interface PinnedComment {
  target: string;
  location: string;
  text: string;
}

export interface PinnedCommentBatchPayload {
  canvas_id: string;
  view: string;
  comments: PinnedComment[];
}

export interface FlushCommentsOptions {
  to?: string;
  fromAgent?: string;
  noBus?: boolean;
  commentsOutPath?: string;
  spawn?: SpawnFn;
  onFlushComments?: (payload: PinnedCommentBatchPayload) => void | Promise<void>;
}

const TEMPLATE_RE = /\{\{([^{}]+)\}\}/g;

export function interpolateTemplate(raw: string, ctx: ActionContext): string {
  if (typeof raw !== "string" || raw.length === 0) return "";
  const re = new RegExp(TEMPLATE_RE.source, "g");
  let out = "";
  let lastIndex = 0;
  let expansions = 0;
  let match: RegExpExecArray | null;

  while ((match = re.exec(raw)) !== null) {
    const start = match.index;
    const prefix = raw.slice(lastIndex, start);
    if (out.length + prefix.length >= MAX_INTERPOLATED_LEN) {
      return (out + prefix).slice(0, MAX_INTERPOLATED_LEN);
    }
    out += prefix;
    lastIndex = start + match[0].length;

    if (expansions >= MAX_TEMPLATE_EXPANSIONS) {
      break;
    }
    expansions++;

    const trimmed = (match[1] ?? "").trim();
    const parts = trimmed.split(".");
    const val = resolveSafePath(parts, ctx);
    const rep = val === undefined ? "" : String(val);
    if (out.length + rep.length >= MAX_INTERPOLATED_LEN) {
      return (out + rep).slice(0, MAX_INTERPOLATED_LEN);
    }
    out += rep;
  }

  const tail = raw.slice(lastIndex);
  if (out.length + tail.length > MAX_INTERPOLATED_LEN) {
    return (out + tail).slice(0, MAX_INTERPOLATED_LEN);
  }
  return out + tail;
}

export function resolveRexBusBin(): string {
  const override = process.env.REX_BUS_BIN?.trim();
  if (override) return override;
  const onPath = Bun.which("rex-bus");
  if (onPath) return onPath;
  const repoSibling = path.resolve(import.meta.dir, "../../rex-bus");
  if (existsSync(repoSibling)) return repoSibling;
  return "rex-bus";
}

export function resolveRexBin(): string {
  const override = process.env.REX_BIN?.trim();
  if (override) return override;
  const onPath = Bun.which("rex");
  if (onPath) return onPath;
  const home = process.env.HOME ?? "";
  const macApp = path.join(
    home,
    "Library/Application Support/com.superlogical.rex/RexServer/Versions/Current/Rex Server.app/Contents/MacOS/rex"
  );
  if (home && existsSync(macApp)) return macApp;
  return "rex";
}

export async function defaultSpawn(argv: string[], input?: string, maxOutput = 65536): Promise<SpawnResult> {
  if (argv.length === 0) {
    throw new Error("Empty argv passed to defaultSpawn");
  }
  const proc = Bun.spawn(argv, {
    stdin: input === undefined ? "ignore" : new TextEncoder().encode(input),
    stdout: "pipe",
    stderr: "pipe",
  });
  let timedOut = false;
  const timer = setTimeout(() => {
    timedOut = true;
    try {
      proc.kill();
    } catch {
      // Ignore already-exited process
    }
  }, SPAWN_TIMEOUT_MS);
  try {
    const [stdout, stderr, exitCode] = await Promise.all([
      new Response(proc.stdout).text(),
      new Response(proc.stderr).text(),
      proc.exited,
    ]);
    if (timedOut) {
      return {
        exitCode: 124,
        stdout: clampString(stdout, 8192),
        stderr: `Command timed out after ${SPAWN_TIMEOUT_MS}ms`,
      };
    }
    return {
      exitCode,
      stdout: clampString(stdout, maxOutput),
      stderr: clampString(stderr, 16384),
    };
  } finally {
    clearTimeout(timer);
  }
}

export function buildRexBusArgs(
  action: Extract<RexAction, { type: "rex_bus" }>,
  ctx: ActionContext
): string[] {
  const to =
    stripTerminalEscapes(interpolateTemplate(action.to, ctx), { singleLine: true }).trim() || "chief";
  if (to.startsWith("-") || /\s/.test(to)) {
    throw new Error(`Invalid rex-bus recipient '${to}'`);
  }

  const summary =
    clampString(
      stripTerminalEscapes(interpolateTemplate(action.summary, ctx), { singleLine: true })
        .replace(/\s+/g, " ")
        .trim() || "Canvas event",
      140
    );

  const rawFrom = stripTerminalEscapes(
    ctx.fromAgent ?? process.env.REX_CANVAS_FROM ?? "rex-canvas",
    { singleLine: true }
  ).trim();
  const fromAgent = rawFrom && !rawFrom.startsWith("-") && !/\s/.test(rawFrom) ? rawFrom : "rex-canvas";

  const argv: string[] = [
    "send",
    `--to=${to}`,
    `--state=${action.state}`,
    `--summary=${summary}`,
    `--from=${fromAgent}`,
    "--json",
  ];

  if (action.body !== undefined) {
    const body = clampString(stripTerminalEscapes(interpolateTemplate(action.body, ctx)), 65536);
    if (body) argv.push(`--body=${body}`);
  }
  if (action.task_id !== undefined) {
    const taskId = clampString(
      stripTerminalEscapes(interpolateTemplate(action.task_id, ctx), { singleLine: true }).trim(),
      256
    );
    if (taskId) argv.push(`--task-id=${taskId}`);
  }
  if (action.needs_decision !== undefined) {
    const decision = clampString(
      stripTerminalEscapes(interpolateTemplate(action.needs_decision, ctx), { singleLine: true }).trim(),
      512
    );
    if (decision) argv.push(`--needs-decision=${decision}`);
  }
  if (action.reply_to !== undefined) {
    argv.push(`--reply-to=${action.reply_to}`);
  }
  if (action.policy !== undefined) {
    argv.push(`--policy=${action.policy}`);
  }
  if (action.artifacts) {
    for (const art of action.artifacts.slice(0, 32)) {
      const resolved = clampString(
        stripTerminalEscapes(interpolateTemplate(art, ctx), { singleLine: true }).trim(),
        2048
      );
      if (resolved) argv.push(`--artifact=${resolved}`);
    }
  }
  return argv;
}

async function sendRexBusCommand(
  busArgs: string[],
  target: string,
  spawn: SpawnFn
): Promise<ActionFeedback> {
  const busBin = resolveRexBusBin();
  const res = await spawn([busBin, ...busArgs]);
  if (res.exitCode !== 0) {
    const detail = stripTerminalEscapes(res.stderr.trim() || res.stdout.trim() || `exit ${res.exitCode}`, {
      singleLine: true,
    });
    return { ok: false, tone: "danger", message: `rex-bus failed: ${detail}` };
  }
  let busId: number | undefined;
  try {
    const parsed = JSON.parse(res.stdout) as { id?: unknown };
    if (typeof parsed.id === "number") busId = parsed.id;
  } catch {
    // Non-JSON output fallback
  }
  return {
    ok: true,
    tone: "success",
    busId,
    message: stripTerminalEscapes(
      busId !== undefined ? `sent rex-bus #${busId} -> ${target}` : `sent rex-bus -> ${target}`,
      { singleLine: true }
    ),
  };
}

export function sanitizePinnedCommentBatch(payload: PinnedCommentBatchPayload): PinnedCommentBatchPayload {
  const canvasId =
    clampString(stripTerminalEscapes(payload.canvas_id, { singleLine: true }).trim(), 128) || "default";
  const view =
    clampString(stripTerminalEscapes(payload.view, { singleLine: true }).trim(), 64) || "canvas";
  const comments: PinnedComment[] = [];
  for (const c of payload.comments) {
    const text = clampString(stripTerminalEscapes(c.text, { singleLine: true }).trim(), 2048);
    if (!text) continue;
    comments.push({
      target: clampString(stripTerminalEscapes(c.target, { singleLine: true }).trim(), 512) || "item",
      location: clampString(stripTerminalEscapes(c.location, { singleLine: true }).trim(), 512) || "canvas",
      text,
    });
  }
  return { canvas_id: canvasId, view, comments };
}

export async function flushPinnedComments(
  rawPayload: PinnedCommentBatchPayload,
  opts: FlushCommentsOptions = {}
): Promise<ActionFeedback> {
  const clean = sanitizePinnedCommentBatch(rawPayload);
  const count = clean.comments.length;
  if (count === 0) {
    return { ok: false, tone: "info", message: "No pinned comments to send (press c to comment)" };
  }

  const plural = count === 1 ? "" : "s";
  const jsonBody = JSON.stringify(clean, null, 2);

  if (opts.commentsOutPath) {
    try {
      writeAtomicUtf8File(opts.commentsOutPath, `${jsonBody}\n`, MAX_SPEC_BYTES);
    } catch (err) {
      const msg = err instanceof Error ? err.message : String(err);
      return {
        ok: false,
        tone: "danger",
        message: stripTerminalEscapes(`Failed saving comments: ${msg}`, { singleLine: true }),
      };
    }
  }

  if (opts.onFlushComments) {
    try {
      await opts.onFlushComments(clean);
    } catch (err) {
      const msg = err instanceof Error ? err.message : String(err);
      return {
        ok: false,
        tone: "danger",
        message: stripTerminalEscapes(`Comment callback failed: ${msg}`, { singleLine: true }),
      };
    }
  }

  if (opts.noBus) {
    const destLabel = opts.commentsOutPath ? path.basename(opts.commentsOutPath) : "stdout/headless";
    return {
      ok: true,
      tone: "success",
      message: stripTerminalEscapes(
        `Flushed ${count} comment${plural} (${destLabel})`,
        { singleLine: true }
      ),
    };
  }

  const to = stripTerminalEscapes(opts.to ?? "chief", { singleLine: true }).trim() || "chief";
  if (to.startsWith("-") || /\s/.test(to)) {
    return {
      ok: false,
      tone: "danger",
      message: stripTerminalEscapes(`Invalid rex-bus recipient '${to}'`, { singleLine: true }),
    };
  }
  const rawFrom = stripTerminalEscapes(
    opts.fromAgent ?? process.env.REX_CANVAS_FROM ?? "rex-canvas",
    { singleLine: true }
  ).trim();
  const fromAgent = rawFrom && !rawFrom.startsWith("-") && !/\s/.test(rawFrom) ? rawFrom : "rex-canvas";

  const targetsPreview = clean.comments
    .slice(0, 3)
    .map((c) => c.target)
    .join(", ");
  const summary = clampString(
    `COMMENTS (${count}) ${clean.canvas_id} [${clean.view}]: ${targetsPreview}`,
    140
  );

  const busArgs: string[] = [
    "send",
    `--to=${to}`,
    "--state=info",
    `--summary=${summary}`,
    `--from=${fromAgent}`,
    "--json",
    `--task-id=${clean.canvas_id}`,
    `--body=${clampString(jsonBody, 65536)}`,
  ];

  const res = await sendRexBusCommand(busArgs, to, opts.spawn ?? defaultSpawn);
  if (!res.ok) return res;
  return {
    ...res,
    message: stripTerminalEscapes(
      res.busId !== undefined
        ? `Sent ${count} comment${plural} #${res.busId} -> ${to}`
        : `Sent ${count} comment${plural} -> ${to}`,
      { singleLine: true }
    ),
  };
}

export async function executeAction(
  action: RexAction,
  ctx: ActionContext,
  callbacks: ActionCallbacks
): Promise<ActionFeedback> {
  const spawn = callbacks.spawn ?? defaultSpawn;

  switch (action.type) {
    case "set_form": {
      const next: Record<string, CalcScalar> = {};
      for (const [k, v] of Object.entries(action.values)) {
        if (!isSafeIdentifier(k)) continue;
        next[k] =
          typeof v === "string"
            ? clampString(stripTerminalEscapes(interpolateTemplate(v, ctx)), 65536)
            : v;
      }
      callbacks.setFormValues(next);
      return {
        ok: true,
        tone: "success",
        message: `Applied ${Object.keys(next).length} field${Object.keys(next).length === 1 ? "" : "s"}`,
      };
    }

    case "reload": {
      callbacks.reloadSpec();
      return { ok: true, tone: "info", message: "Reloaded canvas spec" };
    }

    case "open_url": {
      const resolved = interpolateTemplate(action.url, ctx);
      const checked = validateOpenUrl(resolved);
      if (!checked.ok) {
        return {
          ok: false,
          tone: "danger",
          message: stripTerminalEscapes(checked.error, { singleLine: true }),
        };
      }
      const rexBin = resolveRexBin();
      const res = await spawn([rexBin, "open", checked.url]);
      if (res.exitCode !== 0) {
        const detail = stripTerminalEscapes(res.stderr.trim() || res.stdout.trim() || `exit ${res.exitCode}`, {
          singleLine: true,
        });
        return { ok: false, tone: "danger", message: `rex open failed: ${detail}` };
      }
      return { ok: true, tone: "info", message: `Opened ${checked.url}` };
    }

    case "rex_bus": {
      let busArgs: string[];
      try {
        busArgs = buildRexBusArgs(action, ctx);
      } catch (err) {
        const msg = err instanceof Error ? err.message : String(err);
        return {
          ok: false,
          tone: "danger",
          message: stripTerminalEscapes(msg, { singleLine: true }),
        };
      }
      const toArg = busArgs.find((a) => a.startsWith("--to="));
      const target = toArg ? toArg.slice("--to=".length) : action.to;
      return sendRexBusCommand(busArgs, target, spawn);
    }
  }
}

// These paths come from the launcher, never from watched JSON or a table cell.
export interface TasksRuntime {
  target?: string;
  cli?: string;
  db?: string;
  live?: boolean;
}

export type TaskAction = "complete" | "approve" | "handoff";

export async function dispatchTask(
  action: TaskAction,
  id: unknown,
  runtime: TasksRuntime,
  spawn: SpawnFn = defaultSpawn,
  noBus = false
): Promise<ActionFeedback & { changed?: boolean }> {
  if (!isTaskId(id) || !["complete", "approve", "handoff"].includes(action)) {
    throw new Error("Invalid task ID or action");
  }
  // A launched pane uses exactly the CLI selected by the Python loader, including its absence.
  const cli = runtime.cli ?? (runtime.target ? null :
    Bun.which(process.env.TASKS_CLI || path.join(process.env.HOME || "", ".local/bin/tasks-cli")) ??
    Bun.which("tasks-cli"));
  if (!cli) {
    if (noBus) return { ok: false, tone: "warning", message: "tasks-cli unavailable. Bus disabled." };
    const args = buildRexBusArgs({
      type: "rex_bus", to: "chief", state: "info", task_id: String(id),
      summary: `Tasks: ${action} #${id}`, body: JSON.stringify({ action, task_id: id }),
    }, { form: {}, selected: {} });
    return sendRexBusCommand(args, "chief", spawn);
  }
  const argv = [cli, action, "--task-id", String(id)];
  if (runtime.db) argv.push("--db", runtime.db);
  const result = await spawn(argv);
  if (result.exitCode !== 0) {
    const detail = stripTerminalEscapes(result.stderr || result.stdout, { singleLine: true }).trim();
    return { ok: false, tone: "danger", message: `${action} failed: ${detail || result.exitCode}` };
  }
  return { ok: true, changed: true, tone: "success", message: `#${id} ${action} succeeded` };
}

export async function copyTask(text: string, spawn: SpawnFn = defaultSpawn): Promise<ActionFeedback> {
  const clean = stripTerminalEscapes(text).replace(/\u2014/g, "-");
  try {
    if ((await spawn(["pbcopy"], clean)).exitCode === 0) {
      return { ok: true, tone: "success", message: "Copied to clipboard" };
    }
  } catch {
    // pbcopy is optional outside macOS.
  }
  return { ok: false, tone: "warning", message: "Clipboard unavailable. Select the text to copy." };
}
