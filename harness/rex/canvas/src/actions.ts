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
import type { RexAction, Scalar, Tone } from "./schema.ts";
import { validateOpenUrl } from "./url.ts";

export { CalcError, evaluateCalc, fmtUsd, validateCalc, validateOpenUrl };
export type { CalcContext };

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

export type SpawnFn = (argv: string[]) => Promise<SpawnResult>;

export interface ActionCallbacks {
  setFormValues: (values: Record<string, Scalar>) => void;
  reloadSpec: () => void;
  spawn?: SpawnFn;
}

const TEMPLATE_RE = /\{\{([^{}]+)\}\}/g;

export function interpolateTemplate(raw: string, ctx: ActionContext): string {
  return raw.replace(TEMPLATE_RE, (_full, inner: string) => {
    const trimmed = inner.trim();
    const parts = trimmed.split(".");
    const val = resolveSafePath(parts, ctx);
    return val === undefined ? "" : String(val);
  });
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

export async function defaultSpawn(argv: string[]): Promise<SpawnResult> {
  if (argv.length === 0) {
    throw new Error("Empty argv passed to defaultSpawn");
  }
  const proc = Bun.spawn(argv, {
    stdin: "ignore",
    stdout: "pipe",
    stderr: "pipe",
  });
  const [stdout, stderr, exitCode] = await Promise.all([
    new Response(proc.stdout).text(),
    new Response(proc.stderr).text(),
    proc.exited,
  ]);
  return { exitCode, stdout, stderr };
}

export function buildRexBusArgs(
  action: Extract<RexAction, { type: "rex_bus" }>,
  ctx: ActionContext
): string[] {
  const to = interpolateTemplate(action.to, ctx).trim() || "chief";
  const summary =
    interpolateTemplate(action.summary, ctx).replace(/\s+/g, " ").trim() || "Canvas event";
  const fromAgent = (ctx.fromAgent ?? process.env.REX_CANVAS_FROM ?? "rex-canvas").trim() || "rex-canvas";

  const argv: string[] = [
    "send",
    "--to",
    to,
    "--state",
    action.state,
    "--summary",
    summary,
    "--from",
    fromAgent,
    "--json",
  ];

  if (action.body !== undefined) {
    const body = interpolateTemplate(action.body, ctx);
    if (body) argv.push("--body", body);
  }
  if (action.task_id !== undefined) {
    const taskId = interpolateTemplate(action.task_id, ctx).trim();
    if (taskId) argv.push("--task-id", taskId);
  }
  if (action.needs_decision !== undefined) {
    const decision = interpolateTemplate(action.needs_decision, ctx).trim();
    if (decision) argv.push("--needs-decision", decision);
  }
  if (action.reply_to !== undefined) {
    argv.push("--reply-to", String(action.reply_to));
  }
  if (action.policy !== undefined) {
    argv.push("--policy", action.policy);
  }
  if (action.artifacts) {
    for (const art of action.artifacts) {
      const resolved = interpolateTemplate(art, ctx).trim();
      if (resolved) argv.push("--artifact", resolved);
    }
  }
  return argv;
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
        next[k] = typeof v === "string" ? interpolateTemplate(v, ctx) : v;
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
      const resolved = interpolateTemplate(action.url, ctx).trim();
      const checked = validateOpenUrl(resolved);
      if (!checked.ok) {
        return { ok: false, tone: "danger", message: checked.error };
      }
      const rexBin = resolveRexBin();
      const res = await spawn([rexBin, "open", checked.url]);
      if (res.exitCode !== 0) {
        const detail = res.stderr.trim() || res.stdout.trim() || `exit ${res.exitCode}`;
        return { ok: false, tone: "danger", message: `rex open failed: ${detail}` };
      }
      return { ok: true, tone: "info", message: `Opened ${checked.url}` };
    }

    case "rex_bus": {
      const busBin = resolveRexBusBin();
      const busArgs = buildRexBusArgs(action, ctx);
      const res = await spawn([busBin, ...busArgs]);
      if (res.exitCode !== 0) {
        const detail = res.stderr.trim() || res.stdout.trim() || `exit ${res.exitCode}`;
        return { ok: false, tone: "danger", message: `rex-bus failed: ${detail}` };
      }
      let busId: number | undefined;
      try {
        const parsed = JSON.parse(res.stdout) as { id?: unknown };
        if (typeof parsed.id === "number") busId = parsed.id;
      } catch {
        // Non-JSON output fallback
      }
      const toIdx = busArgs.indexOf("--to");
      const target = toIdx >= 0 ? busArgs[toIdx + 1] : action.to;
      return {
        ok: true,
        tone: "success",
        busId,
        message: busId !== undefined ? `sent rex-bus #${busId} -> ${target}` : `sent rex-bus -> ${target}`,
      };
    }
  }
}
