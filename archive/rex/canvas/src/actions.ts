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
import { isTaskId, MAX_ARTIFACTS, type RexAction, type Scalar, type Tone } from "./schema.ts";
import { validateOpenUrl } from "./url.ts";

export { CalcError, evaluateCalc, fmtUsd, validateCalc, validateOpenUrl };
export type { CalcContext };

export const MAX_TEMPLATE_EXPANSIONS = 256;
export const MAX_INTERPOLATED_LEN = 262_144;
export const SPAWN_TIMEOUT_MS = 15_000;
const SPAWN_GRACE_MS = 200;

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

function clampUtf8(text: string, maxBytes: number): string {
  if (Buffer.byteLength(text) <= maxBytes) return text;
  const bytes = Buffer.allocUnsafe(maxBytes);
  const written = bytes.write(text);
  return bytes.toString("utf8", 0, written);
}

async function readStreamBounded(reader: ReadableStreamDefaultReader<Uint8Array>, maxBytes: number): Promise<string> {
  const bytes = Buffer.allocUnsafe(maxBytes);
  let used = 0;
  let truncated = false;
  // Keep draining both pipes after the limit so the child can finish writing.
  while (true) {
    const { done, value: chunk } = await reader.read();
    if (done) break;
    const count = Math.min(chunk.byteLength, maxBytes - used);
    if (count < chunk.byteLength) truncated = true;
    if (count === 0) continue;
    bytes.set(chunk.subarray(0, count), used);
    used += count;
  }
  // Discard an incomplete UTF-8 character at the truncation boundary.
  const text = new TextDecoder().decode(bytes.subarray(0, used), { stream: truncated });
  // Replacement characters for malformed bytes can expand the decoded output.
  return clampUtf8(text, maxBytes);
}

export async function defaultSpawn(
  argv: string[],
  input?: string,
  maxOutput = 65536,
  timeoutMs = SPAWN_TIMEOUT_MS
): Promise<SpawnResult> {
  if (argv.length === 0) {
    throw new Error("Empty argv passed to defaultSpawn");
  }
  if (!Number.isSafeInteger(maxOutput) || maxOutput < 0) {
    throw new Error("Invalid output byte limit");
  }
  const proc = Bun.spawn(argv, {
    stdin: input === undefined ? "ignore" : new TextEncoder().encode(input),
    stdout: "pipe",
    stderr: "pipe",
  });
  const stdoutReader = proc.stdout.getReader();
  const stderrReader = proc.stderr.getReader();
  let timedOut = false;
  let escalation: ReturnType<typeof setTimeout> | undefined;
  let drainTimer: ReturnType<typeof setTimeout> | undefined;
  function kill(signal: "SIGTERM" | "SIGKILL") {
    if (proc.exitCode !== null || proc.signalCode !== null) return;
    try {
      proc.kill(signal);
    } catch {
      // The child may have exited between the check and the signal.
    }
  }
  const timer = setTimeout(() => {
    timedOut = true;
    kill("SIGTERM");
    escalation = setTimeout(() => kill("SIGKILL"), SPAWN_GRACE_MS);
  }, timeoutMs);
  const exited = proc.exited.finally(() => {
    clearTimeout(timer);
    clearTimeout(escalation);
    // Descendants may inherit the pipes and hold them open after the child exits.
    drainTimer = setTimeout(() => {
      void Promise.allSettled([stdoutReader.cancel(), stderrReader.cancel()]);
    }, SPAWN_GRACE_MS);
  });
  const [stdout, stderr, exitCode] = await Promise.all([
    readStreamBounded(stdoutReader, maxOutput),
    readStreamBounded(stderrReader, 16384),
    exited,
  ]).finally(() => clearTimeout(drainTimer));
  if (timedOut) {
    return {
      exitCode: 124,
      stdout: clampUtf8(stdout, 8192),
      stderr: `Command timed out after ${timeoutMs}ms`,
    };
  }
  return { exitCode, stdout, stderr };
}

function busRecipient(raw: string): string {
  const to = stripTerminalEscapes(raw, { singleLine: true }).trim() || "chief";
  if (to.startsWith("-") || /\s/.test(to)) throw new Error(`Invalid rex-bus recipient '${to}'`);
  return to;
}

function busSender(fromAgent?: string): string {
  const raw = fromAgent ?? process.env.REX_CANVAS_FROM ?? "rex-canvas";
  const sender = stripTerminalEscapes(raw, { singleLine: true }).trim();
  return sender && !sender.startsWith("-") && !/\s/.test(sender) ? sender : "rex-canvas";
}

function baseBusArgs(to: string, state: string, summary: string, fromAgent?: string): string[] {
  return [
    "send",
    `--to=${to}`,
    `--state=${state}`,
    `--summary=${summary}`,
    `--from=${busSender(fromAgent)}`,
    "--json",
  ];
}

export function buildRexBusArgs(
  action: Extract<RexAction, { type: "rex_bus" }>,
  ctx: ActionContext
): string[] {
  const to = busRecipient(interpolateTemplate(action.to, ctx));
  const single = (text: string) => stripTerminalEscapes(interpolateTemplate(text, ctx), { singleLine: true });
  const summary = clampString(single(action.summary).replace(/\s+/g, " ").trim() || "Canvas event", 140);
  const argv = baseBusArgs(to, action.state, summary, ctx.fromAgent);

  function addField(flag: string, value: string | undefined, limit: number) {
    if (value === undefined) return;
    const clean = clampString(single(value).trim(), limit);
    if (clean) argv.push(`--${flag}=${clean}`);
  }

  if (action.body !== undefined) {
    const body = clampString(stripTerminalEscapes(interpolateTemplate(action.body, ctx)), 65536);
    if (body) argv.push(`--body=${body}`);
  }
  addField("task-id", action.task_id, 256);
  addField("needs-decision", action.needs_decision, 512);
  if (action.reply_to !== undefined) argv.push(`--reply-to=${action.reply_to}`);
  if (action.policy !== undefined) argv.push(`--policy=${action.policy}`);
  if (action.artifacts) {
    for (const art of action.artifacts.slice(0, MAX_ARTIFACTS)) addField("artifact", art, 2048);
  }
  return argv;
}

function failure(error: unknown, prefix = ""): ActionFeedback {
  const msg = error instanceof Error ? error.message : String(error);
  return { ok: false, tone: "danger", message: stripTerminalEscapes(prefix + msg, { singleLine: true }) };
}

function commandDetail({ stderr, stdout, exitCode }: SpawnResult): string {
  const detail = stderr.trim() || stdout.trim() || `exit ${exitCode}`;
  return stripTerminalEscapes(detail, { singleLine: true });
}

function processFailure(detail: string | number, prefix: string): ActionFeedback {
  return { ok: false, tone: "danger", message: `${prefix} failed: ${detail}` };
}

async function sendRexBusCommand(
  busArgs: string[],
  target: string,
  spawn: SpawnFn
): Promise<ActionFeedback> {
  const busBin = resolveRexBusBin();
  const res = await spawn([busBin, ...busArgs]);
  if (res.exitCode !== 0) return processFailure(commandDetail(res), "rex-bus");
  let busId: number | undefined;
  try {
    const parsed = JSON.parse(res.stdout) as { id?: unknown };
    if (typeof parsed.id === "number") busId = parsed.id;
  } catch {
    busId = undefined;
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

  const jsonBody = JSON.stringify(clean, null, 2);

  if (opts.commentsOutPath) {
    try {
      writeAtomicUtf8File(opts.commentsOutPath, `${jsonBody}\n`, MAX_SPEC_BYTES);
    } catch (err) {
      return failure(err, "Failed saving comments: ");
    }
  }

  if (opts.onFlushComments) {
    try {
      await opts.onFlushComments(clean);
    } catch (err) {
      return failure(err, "Comment callback failed: ");
    }
  }

  if (opts.noBus) {
    const plural = count === 1 ? "" : "s";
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

  return sendPinnedComments(clean, jsonBody, count, opts);
}

async function sendPinnedComments(
  clean: PinnedCommentBatchPayload,
  jsonBody: string,
  count: number,
  opts: FlushCommentsOptions
): Promise<ActionFeedback> {
  let to: string;
  try {
    to = busRecipient(opts.to ?? "chief");
  } catch (err) {
    return failure(err);
  }

  const targetsPreview = clean.comments
    .slice(0, 3)
    .map((c) => c.target)
    .join(", ");
  const summary = clampString(
    `COMMENTS (${count}) ${clean.canvas_id} [${clean.view}]: ${targetsPreview}`,
    140
  );

  const args = baseBusArgs(to, "info", summary, opts.fromAgent);
  args.push(`--task-id=${clean.canvas_id}`, `--body=${clampString(jsonBody, 65536)}`);
  const res = await sendRexBusCommand(args, to, opts.spawn ?? defaultSpawn);
  if (!res.ok) return res;
  const plural = count === 1 ? "" : "s";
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
      if (!checked.ok) return failure(checked.error);
      const res = await spawn([resolveRexBin(), "open", checked.url]);
      if (res.exitCode !== 0) return processFailure(commandDetail(res), "rex open");
      return { ok: true, tone: "info", message: `Opened ${checked.url}` };
    }

    case "rex_bus": {
      let busArgs: string[];
      try {
        busArgs = buildRexBusArgs(action, ctx);
      } catch (err) {
        return failure(err);
      }
      const toArg = busArgs.find((a) => a.startsWith("--to="));
      const target = toArg ? toArg.slice("--to=".length) : action.to;
      return sendRexBusCommand(busArgs, target, spawn);
    }
  }
}

// These paths come from the launcher, never from watched JSON or a table cell.
export interface TasksRuntime {
  disabled?: boolean;
  target?: string;
  cli?: string;
  db?: string;
  live?: boolean;
}

export type TaskAction = "complete" | "approve" | "handoff";
export const TASKS_DISABLED_MESSAGE = "Tasks actions disabled outside rex-canvas tasks";

function resolveTasksCli(runtime: TasksRuntime): string | null {
  // A launched pane uses exactly the CLI selected by the Python loader, including its absence.
  if (runtime.cli != null) return runtime.cli;
  if (runtime.target !== undefined) return null;
  const preferred = process.env.TASKS_CLI || path.join(process.env.HOME || "", ".local/bin/tasks-cli");
  return Bun.which(preferred) ?? Bun.which("tasks-cli");
}

export async function dispatchTask(
  action: TaskAction,
  id: unknown,
  runtime: TasksRuntime,
  spawn: SpawnFn = defaultSpawn,
  noBus = false
): Promise<ActionFeedback & { changed?: boolean }> {
  if (runtime.disabled) {
    return { ok: false, tone: "danger", message: TASKS_DISABLED_MESSAGE };
  }
  if (!isTaskId(id) || !["complete", "approve", "handoff"].includes(action)) {
    throw new Error("Invalid task ID or action");
  }
  const cli = resolveTasksCli(runtime);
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
    return processFailure(detail || result.exitCode, action);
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
