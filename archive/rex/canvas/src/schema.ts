import { isSafeIdentifier, MAX_SPEC_BYTES } from "./sanitize.ts";
import {
  Fields, checkForbiddenKeys, isPlainObject, isScalar, parseTone, pushError,
  sanitizeMulti, sanitizeSingle, validateNodeList, type ValidationCtx,
} from "./schema_nodes.ts";
import type {
  BadgeSpec, BusPolicy, BusState, RexAction, RexCanvasSpec, RexTabSpec, Scalar, SchemaValidationResult, ThemeName,
} from "./schema_types.ts";
import { validateOpenUrlSpec } from "./url.ts";

export {
  MAX_TREE_DEPTH, MAX_NODE_COUNT, MAX_TABLE_COLUMNS, MAX_TABLE_ROWS, MAX_DIFF_FILES, MAX_SELECT_OPTIONS,
} from "./schema_nodes.ts";
export * from "./schema_types.ts";

export const MAX_TABS = 20;
export const MAX_ARTIFACTS = 32;

const VALID_BUS_STATES = new Set<BusState>(["working", "done", "blocked", "error", "info", "steer"]);

function validateFields(raw: unknown, path: string, ctx: ValidationCtx, required: boolean) {
  const values: Record<string, Scalar> = {};
  if (!required && raw === undefined) return values;
  if (!isPlainObject(raw) || (required && !Object.keys(raw).length)) {
    const expected = required ? "a non-empty object" : "an object";
    pushError(ctx, `${path}: must be ${expected} of scalar values`);
    return null;
  }
  checkForbiddenKeys(raw, path, ctx);
  for (const [key, value] of Object.entries(raw)) {
    if (!isSafeIdentifier(key)) {
      pushError(ctx, `${path}.${key}: invalid or forbidden ${required ? "form " : ""}field name`);
    } else if (!isScalar(value)) {
      pushError(ctx, `${path}.${key}: value must be string, number, or boolean`);
    } else {
      values[key] = typeof value === "string" ? sanitizeMulti(value, 65536) : value;
    }
  }
  return values;
}

function parseRecipient(f: Fields, key: "to" | "comments_to"): string | undefined {
  const raw = f.raw[key];
  const bus = key === "to";
  if (raw === undefined) return bus ? "chief" : undefined;
  if (typeof raw !== "string") return f.error(key, bus ? "must be a non-empty string" : "must be a string");
  const to = sanitizeSingle(raw, 128).trim();
  if (!to || to.startsWith("-") || /\s/.test(to)) {
    return f.error(key, `must be a valid ${bus ? "non-empty " : ""}recipient without whitespace or leading '-'`);
  }
  return to;
}

function parseBusState(f: Fields): BusState {
  const { state } = f.raw;
  if (state === undefined) return "info";
  if (typeof state === "string" && VALID_BUS_STATES.has(state as BusState)) return state as BusState;
  f.error("state", `must be one of ${Array.from(VALID_BUS_STATES).join(", ")}`);
  return "info";
}

function parseBusPolicy(f: Fields): BusPolicy | undefined {
  const { policy } = f.raw;
  if (policy === undefined || policy === "steer" || policy === "enqueue") return policy;
  return f.error("policy", "must be 'steer' or 'enqueue'");
}

function parseArtifacts(f: Fields): string[] | undefined {
  const { artifacts } = f.raw;
  if (artifacts === undefined) return undefined;
  if (!Array.isArray(artifacts) || artifacts.some((a) => typeof a !== "string")) {
    return f.error("artifacts", "must be an array of strings");
  }
  if (artifacts.length > MAX_ARTIFACTS) return f.error("artifacts", `exceeds max count (${MAX_ARTIFACTS})`);
  return artifacts.map((a) => sanitizeSingle(a, 2048).trim()).filter(Boolean);
}

function validateBusAction(f: Fields): RexAction {
  const summary = f.required("summary", 256).trim();
  const to = parseRecipient(f, "to") ?? "chief";
  const state = parseBusState(f);
  const { body, reply_to } = f.raw;
  if (body !== undefined && typeof body !== "string") f.error("body", "must be a string");
  const task_id = f.text("task_id", 256);
  const needs_decision = f.text("needs_decision", 512);
  const artifacts = parseArtifacts(f);
  if (reply_to !== undefined && (typeof reply_to !== "number" || !Number.isInteger(reply_to) || reply_to <= 0)) {
    f.error("reply_to", "must be a positive integer");
  }
  return {
    type: "rex_bus", to, state, summary,
    body: typeof body === "string" ? sanitizeMulti(body, 65536) : undefined,
    task_id, needs_decision, artifacts,
    reply_to: typeof reply_to === "number" ? reply_to : undefined,
    policy: parseBusPolicy(f),
  };
}

function validateUrlAction(f: Fields): RexAction | null {
  const { url } = f.raw;
  if (typeof url !== "string" || !url.trim()) {
    f.error("url", "must be a non-empty string");
    return null;
  }
  const check = validateOpenUrlSpec(url);
  if (check.ok) return { type: "open_url", url };
  f.error("url", check.error);
  return null;
}

function validateAction(raw: unknown, path: string, ctx: ValidationCtx): RexAction | null {
  if (!isPlainObject(raw)) {
    pushError(ctx, `${path}: action must be an object`);
    return null;
  }
  const f = new Fields(raw, path, ctx);
  const { type } = raw;
  if (typeof type !== "string" || !type) {
    f.error("type", "missing action type");
    return null;
  }
  switch (type) {
    case "reload":
      return { type };
    case "open_url":
      return validateUrlAction(f);
    case "set_form": {
      const values = validateFields(raw.values, `${path}.values`, ctx, true);
      return values ? { type, values } : null;
    }
    case "rex_bus":
      return validateBusAction(f);
    default:
      f.error("type", `unsupported action '${type}' (allowed: rex_bus, open_url, set_form, reload)`);
      return null;
  }
}

function parseMetadata(f: Fields, key: "canvas_id" | "view", limit: number): string | undefined {
  const value = f.text(key, limit)?.trim();
  if (value === "") return f.error(key, "must be a non-empty string");
  return value;
}

function parseTheme(f: Fields): ThemeName | undefined {
  const { theme } = f.raw;
  if (theme === undefined) return undefined;
  if (typeof theme !== "string") return f.error("theme", "must be 'pattern26' or 'slate'");
  const name = theme.trim().toLowerCase();
  if (name === "pattern26" || name === "slate") return name;
  return f.error("theme", `unsupported theme '${theme}' (allowed: pattern26, slate)`);
}

function parseBadge(f: Fields): BadgeSpec | undefined {
  const { badge } = f.raw;
  if (badge === undefined) return undefined;
  if (typeof badge === "string") {
    const text = sanitizeSingle(badge, 64).trim();
    return text ? { text, tone: "accent" } : undefined;
  }
  if (!isPlainObject(badge) || typeof badge.text !== "string") {
    return f.error("badge", "must be a string or { text, tone? }");
  }
  checkForbiddenKeys(badge, "spec.badge", f.ctx);
  const text = sanitizeSingle(badge.text, 64).trim();
  if (!text) return f.error("badge", "text must be non-empty");
  const tone = parseTone(badge.tone, "spec.badge.tone", f.ctx, "accent") ?? "accent";
  return { text, tone };
}

function validateTab(raw: unknown, index: number, ctx: ValidationCtx): RexTabSpec | undefined {
  const path = `spec.tabs[${index}]`;
  if (!isPlainObject(raw)) {
    pushError(ctx, `${path}: tab must be an object`);
    return undefined;
  }
  const f = new Fields(raw, path, ctx);
  const label = f.required("label", 128).trim();
  if (raw.id !== undefined && !isSafeIdentifier(raw.id)) f.error("id", "must be a safe identifier [A-Za-z0-9_-]+");
  const badge = f.text("badge", 32);
  const body = validateNodeList(raw.body, `${path}.body`, ctx, 1);
  if (!body.length) f.error("body", "tab body must contain at least one node");
  return {
    id: typeof raw.id === "string" ? raw.id : `tab-${index + 1}`,
    label: label || `Tab ${index + 1}`, badge, body,
  };
}

function validateLayout(f: Fields) {
  const { raw, ctx } = f;
  const hasTabs = raw.tabs !== undefined;
  if (!hasTabs && raw.body === undefined) {
    pushError(ctx, "spec: must define either 'tabs' (non-empty array) or 'body' (array of nodes)");
  }
  const entries = hasTabs ? f.list("tabs", MAX_TABS, "tab count") : undefined;
  const tabs = entries?.map((tab, i) => validateTab(tab, i, ctx)).filter((tab) => tab !== undefined);
  const body = raw.body === undefined ? undefined : validateNodeList(raw.body, "spec.body", ctx, 1);
  if (!hasTabs && body?.length === 0) {
    f.error("body", "must contain at least one node when tabs is omitted");
  }
  return { tabs, body };
}

export function isTaskId(value: unknown): value is number {
  return typeof value === "number" && Number.isSafeInteger(value) && value > 0;
}

function validateTaskRows(rows: Record<string, Scalar>[], ids: Set<number>, ctx: ValidationCtx): void {
  for (const row of rows) {
    if (!isTaskId(row.id) || ids.has(row.id)) {
      pushError(ctx, "Tasks: expected unique positive integer task IDs");
    } else {
      ids.add(row.id);
    }
    if (typeof row.title !== "string" || !row.title.trim()) pushError(ctx, "Tasks: missing task title");
  }
}

const TASKS_LAYOUT = [
  ["board", "my_hands", "approve_review", "blocked"],
  ["projects", "projects"],
  ["gate", "connectors", "promoted", "noise"],
];

function validateTasksForm(form: Record<string, Scalar>, ctx: ValidationCtx): void {
  if (!["all", "work", "personal"].includes(String(form.scope))) {
    pushError(ctx, "spec.initial_form.scope: invalid Tasks scope");
  }
  if (typeof form.wins_today !== "number" || !Number.isSafeInteger(form.wins_today) || form.wins_today < 0) {
    pushError(ctx, "spec.initial_form.wins_today: expected a non-negative integer");
  }
}

function validateTasksLayout(spec: RexCanvasSpec, ctx: ValidationCtx): void {
  const { initial_form, tabs, body } = spec;
  validateTasksForm(initial_form, ctx);
  if (body || tabs?.length !== TASKS_LAYOUT.length) pushError(ctx, "Tasks requires Board, Projects and Gate tabs");
  const ids = new Set<number>();
  TASKS_LAYOUT.forEach(([id, ...tables], index) => {
    const tab = tabs?.[index];
    if (tab?.id !== id || tab.body.length !== tables.length) {
      pushError(ctx, `spec.tabs[${index}]: expected Tasks tab '${id}'`);
      return;
    }
    tab.body.forEach((table, i) => {
      if (table.type !== "table" || table.id !== tables[i]) {
        pushError(ctx, `Tasks: expected table '${tables[i]}'`);
      } else if (id === "board") {
        validateTaskRows(table.rows, ids, ctx);
      }
    });
  });
}

export function validateSpec(raw: unknown): SchemaValidationResult {
  if (!isPlainObject(raw)) return { ok: false, errors: ["spec root must be a JSON object"] };
  const ctx: ValidationCtx = { errors: [], nodeCount: 0, limitReported: false, validateAction };
  const f = new Fields(raw, "spec", ctx);
  const title = f.required("title", 512).trim();
  const canvas_id = parseMetadata(f, "canvas_id", 128);
  const view = parseMetadata(f, "view", 64)?.toLowerCase();
  const comments_to = parseRecipient(f, "comments_to");
  const subtitle = f.text("subtitle", 1024);
  const footer = f.text("footer", 512);
  const theme = parseTheme(f);
  const badge = parseBadge(f);
  const initial_form = validateFields(raw.initial_form, "spec.initial_form", ctx, false) ?? {};
  const spec: RexCanvasSpec = {
    title,
    ...(canvas_id ? { canvas_id } : {}),
    ...(view ? { view } : {}),
    ...(comments_to ? { comments_to } : {}),
    subtitle,
    badge,
    ...(theme ? { theme } : {}),
    footer,
    initial_form,
    ...validateLayout(f),
  };
  if (view === "tasks") validateTasksLayout(spec, ctx);
  return ctx.errors.length ? { ok: false, errors: ctx.errors } : { ok: true, spec };
}

export function parseAndValidateSpec(jsonText: string): SchemaValidationResult {
  if (typeof jsonText !== "string") {
    return { ok: false, errors: ["spec input must be a UTF-8 JSON string"] };
  }
  const byteLen = Buffer.byteLength(jsonText, "utf8");
  if (byteLen > MAX_SPEC_BYTES) {
    return {
      ok: false,
      errors: [`Spec exceeds ${MAX_SPEC_BYTES} byte limit (${byteLen} bytes)`],
    };
  }
  let parsed: unknown;
  try {
    parsed = JSON.parse(jsonText);
  } catch (err) {
    const msg = err instanceof Error ? err.message : String(err);
    return { ok: false, errors: [`Invalid JSON: ${msg}`] };
  }
  return validateSpec(parsed);
}
