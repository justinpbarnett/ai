import { CalcError, validateCalc } from "./calc.ts";
import {
  clampString,
  FORBIDDEN_KEYS,
  isSafeIdentifier,
  MAX_LABEL_FIELD_LEN,
  MAX_SPEC_BYTES,
  MAX_TEXT_FIELD_LEN,
  stripTerminalEscapes,
} from "./sanitize.ts";
import { validateOpenUrlSpec } from "./url.ts";

export type Tone = "neutral" | "accent" | "success" | "warning" | "danger" | "info";
export type ThemeName = "pattern26" | "slate";
export type Scalar = string | number | boolean;

export type BusState = "working" | "done" | "blocked" | "error" | "info" | "steer";
export type BusPolicy = "steer" | "enqueue";

export const MAX_TREE_DEPTH = 24;
export const MAX_NODE_COUNT = 1500;
export const MAX_TABS = 20;
export const MAX_TABLE_COLUMNS = 32;
export const MAX_TABLE_ROWS = 2000;
export const MAX_DIFF_FILES = 250;
export const MAX_SELECT_OPTIONS = 100;
export const MAX_ARTIFACTS = 32;
const MAX_ERRORS = 64;

export type RexAction =
  | {
      type: "rex_bus";
      to: string;
      state: BusState;
      summary: string;
      body?: string;
      task_id?: string;
      needs_decision?: string;
      artifacts?: string[];
      reply_to?: number;
      policy?: BusPolicy;
    }
  | {
      type: "open_url";
      url: string;
    }
  | {
      type: "set_form";
      values: Record<string, Scalar>;
    }
  | {
      type: "reload";
    };

export interface TableColumnSpec {
  key: string;
  label: string;
  width?: number;
  align?: "left" | "right";
  hide_narrow?: boolean;
}

export interface SelectOptionSpec {
  label: string;
  value: string;
}

export interface DiffFileSpec {
  path: string;
  diff: string;
  status?: string;
  added?: number;
  removed?: number;
  filetype?: string;
}

export type RexNode =
  | { type: "row"; gap?: number; children: RexNode[] }
  | { type: "column"; gap?: number; flex?: number; children: RexNode[] }
  | {
      type: "card";
      title?: string;
      subtitle?: string;
      tone?: Tone;
      gap?: number;
      interpolate?: boolean;
      children: RexNode[];
    }
  | {
      type: "kpi";
      label: string;
      value?: string | number;
      delta?: string;
      tone?: Tone;
      calc?: string;
      format?: "usd" | "number" | "pct" | "text";
      interpolate?: boolean;
    }
  | { type: "text"; content: string; tone?: Tone; bold?: boolean; dim?: boolean; interpolate?: boolean }
  | { type: "markdown"; content: string; conceal?: boolean; interpolate?: boolean }
  | {
      type: "diff";
      diff: string;
      title?: string;
      filetype?: string;
      view?: "unified" | "split";
      show_line_numbers?: boolean;
      filter_file?: string;
    }
  | {
      type: "diff_files";
      id?: string;
      title?: string;
      diff?: string;
      files?: DiffFileSpec[];
      show_line_numbers?: boolean;
      bind_form?: string;
      max_rows?: number;
    }
  | {
      type: "table";
      id: string;
      title?: string;
      columns: TableColumnSpec[];
      rows: Record<string, Scalar>[];
      max_rows?: number;
      selectable?: boolean;
    }
  | { type: "input"; name: string; label?: string; placeholder?: string; value?: string }
  | { type: "toggle"; name: string; label: string; default_value?: boolean }
  | { type: "select"; name: string; label?: string; options: SelectOptionSpec[] }
  | { type: "button"; label: string; tone?: Tone; action: RexAction };

export interface RexTabSpec {
  id: string;
  label: string;
  badge?: string;
  body: RexNode[];
}

export interface BadgeSpec {
  text: string;
  tone: Tone;
}

export interface RexCanvasSpec {
  title: string;
  canvas_id?: string;
  view?: string;
  comments_to?: string;
  subtitle?: string;
  badge?: BadgeSpec;
  theme?: ThemeName;
  footer?: string;
  initial_form: Record<string, Scalar>;
  tabs?: RexTabSpec[];
  body?: RexNode[];
}

export type SchemaValidationResult =
  | { ok: true; spec: RexCanvasSpec }
  | { ok: false; errors: string[] };

const TONE_MAP: Record<string, Tone> = {
  neutral: "neutral",
  default: "neutral",
  muted: "neutral",
  accent: "accent",
  cyan: "accent",
  info: "info",
  success: "success",
  emerald: "success",
  warning: "warning",
  amber: "warning",
  danger: "danger",
  rose: "danger",
  error: "danger",
};

const VALID_BUS_STATES = new Set<BusState>(["working", "done", "blocked", "error", "info", "steer"]);
const VALID_BUS_POLICIES = new Set<BusPolicy>(["steer", "enqueue"]);
const VALID_KPI_FORMATS = new Set(["usd", "number", "pct", "text"]);
const VALID_THEMES = new Set<ThemeName>(["pattern26", "slate"]);

interface ValidationCtx {
  errors: string[];
  nodeCount: number;
  limitReported: boolean;
}

function pushError(ctx: ValidationCtx, msg: string): void {
  if (ctx.errors.length < MAX_ERRORS) {
    ctx.errors.push(stripTerminalEscapes(msg, { singleLine: true }));
  }
}

function consumeNodeQuota(ctx: ValidationCtx): boolean {
  ctx.nodeCount++;
  if (ctx.nodeCount > MAX_NODE_COUNT) {
    if (!ctx.limitReported) {
      ctx.limitReported = true;
      pushError(ctx, `spec: total node count exceeds limit (${MAX_NODE_COUNT})`);
    }
    return false;
  }
  return true;
}

function sanitizeSingle(raw: string, maxLen: number = MAX_LABEL_FIELD_LEN): string {
  return clampString(stripTerminalEscapes(raw, { singleLine: true }), maxLen);
}

function sanitizeMulti(raw: string, maxLen: number = MAX_TEXT_FIELD_LEN): string {
  return clampString(stripTerminalEscapes(raw, { singleLine: false }), maxLen);
}

function isPlainObject(val: unknown): val is Record<string, unknown> {
  return typeof val === "object" && val !== null && !Array.isArray(val);
}

function isScalar(val: unknown): val is Scalar {
  if (typeof val === "string" || typeof val === "boolean") return true;
  return typeof val === "number" && Number.isFinite(val);
}

function checkForbiddenKeys(obj: Record<string, unknown>, path: string, ctx: ValidationCtx): void {
  for (const key of Object.keys(obj)) {
    if (FORBIDDEN_KEYS.has(key)) {
      pushError(ctx, `${path}.${key}: disallowed key '${key}'`);
    }
  }
}

function parseTone(raw: unknown, path: string, ctx: ValidationCtx, fallback?: Tone): Tone | undefined {
  if (raw === undefined) return fallback;
  if (typeof raw !== "string") {
    pushError(ctx, `${path}: tone must be a string`);
    return fallback;
  }
  const mapped = TONE_MAP[raw.trim().toLowerCase()];
  if (!mapped) {
    pushError(ctx, `${path}: unsupported tone '${raw}'`);
    return fallback;
  }
  return mapped;
}

function parseNonNegativeNum(raw: unknown, path: string, ctx: ValidationCtx): number | undefined {
  if (raw === undefined) return undefined;
  if (typeof raw !== "number" || !Number.isFinite(raw) || raw < 0) {
    pushError(ctx, `${path}: must be a non-negative finite number`);
    return undefined;
  }
  return raw;
}

function parseMaxRows(raw: unknown, path: string, ctx: ValidationCtx, cap: number): number | undefined {
  if (raw === undefined) return undefined;
  if (typeof raw !== "number" || !Number.isInteger(raw) || raw <= 0) {
    pushError(ctx, `${path}: must be a positive integer`);
    return undefined;
  }
  return Math.min(cap, raw);
}

function validateAction(raw: unknown, path: string, ctx: ValidationCtx): RexAction | null {
  if (!isPlainObject(raw)) {
    pushError(ctx, `${path}: action must be an object`);
    return null;
  }
  checkForbiddenKeys(raw, path, ctx);
  const type = raw.type;
  if (typeof type !== "string" || !type) {
    pushError(ctx, `${path}.type: missing action type`);
    return null;
  }

  switch (type) {
    case "reload":
      return { type: "reload" };

    case "open_url": {
      if (typeof raw.url !== "string" || !raw.url.trim()) {
        pushError(ctx, `${path}.url: must be a non-empty string`);
        return null;
      }
      const urlCheck = validateOpenUrlSpec(raw.url);
      if (!urlCheck.ok) {
        pushError(ctx, `${path}.url: ${urlCheck.error}`);
        return null;
      }
      return { type: "open_url", url: raw.url };
    }

    case "set_form": {
      if (!isPlainObject(raw.values) || Object.keys(raw.values).length === 0) {
        pushError(ctx, `${path}.values: must be a non-empty object of scalar values`);
        return null;
      }
      checkForbiddenKeys(raw.values, `${path}.values`, ctx);
      const values: Record<string, Scalar> = {};
      for (const [k, v] of Object.entries(raw.values)) {
        if (!isSafeIdentifier(k)) {
          pushError(ctx, `${path}.values.${k}: invalid or forbidden form field name`);
          continue;
        }
        if (!isScalar(v)) {
          pushError(ctx, `${path}.values.${k}: value must be string, number, or boolean`);
          continue;
        }
        values[k] = typeof v === "string" ? sanitizeMulti(v, 65536) : v;
      }
      return { type: "set_form", values };
    }

    case "rex_bus": {
      let summary = "";
      if (typeof raw.summary !== "string") {
        pushError(ctx, `${path}.summary: must be a non-empty string`);
      } else {
        summary = sanitizeSingle(raw.summary, 256).trim();
        if (!summary) {
          pushError(ctx, `${path}.summary: must be a non-empty string`);
        }
      }
      const rawTo = raw.to === undefined ? "chief" : raw.to;
      let to = "chief";
      if (typeof rawTo !== "string") {
        pushError(ctx, `${path}.to: must be a non-empty string`);
      } else {
        to = sanitizeSingle(rawTo, 128).trim();
        if (!to || to.startsWith("-") || /\s/.test(to)) {
          pushError(ctx, `${path}.to: must be a valid non-empty recipient without whitespace or leading '-'`);
        }
      }
      const state = raw.state === undefined ? "info" : raw.state;
      if (typeof state !== "string" || !VALID_BUS_STATES.has(state as BusState)) {
        pushError(ctx, `${path}.state: must be one of ${Array.from(VALID_BUS_STATES).join(", ")}`);
      }
      if (raw.body !== undefined && typeof raw.body !== "string") {
        pushError(ctx, `${path}.body: must be a string`);
      }
      if (raw.task_id !== undefined && typeof raw.task_id !== "string") {
        pushError(ctx, `${path}.task_id: must be a string`);
      }
      if (raw.needs_decision !== undefined && typeof raw.needs_decision !== "string") {
        pushError(ctx, `${path}.needs_decision: must be a string`);
      }
      let artifacts: string[] | undefined;
      if (raw.artifacts !== undefined) {
        if (!Array.isArray(raw.artifacts) || raw.artifacts.some((a) => typeof a !== "string")) {
          pushError(ctx, `${path}.artifacts: must be an array of strings`);
        } else if (raw.artifacts.length > MAX_ARTIFACTS) {
          pushError(ctx, `${path}.artifacts: exceeds max count (${MAX_ARTIFACTS})`);
        } else {
          artifacts = raw.artifacts.map((a) => sanitizeSingle(a, 2048).trim()).filter(Boolean);
        }
      }
      if (
        raw.reply_to !== undefined &&
        (typeof raw.reply_to !== "number" || !Number.isInteger(raw.reply_to) || raw.reply_to <= 0)
      ) {
        pushError(ctx, `${path}.reply_to: must be a positive integer`);
      }
      if (
        raw.policy !== undefined &&
        (typeof raw.policy !== "string" || !VALID_BUS_POLICIES.has(raw.policy as BusPolicy))
      ) {
        pushError(ctx, `${path}.policy: must be 'steer' or 'enqueue'`);
      }
      return {
        type: "rex_bus",
        to,
        state: (typeof state === "string" && VALID_BUS_STATES.has(state as BusState) ? state : "info") as BusState,
        summary,
        body: typeof raw.body === "string" ? sanitizeMulti(raw.body, 65536) : undefined,
        task_id: typeof raw.task_id === "string" ? sanitizeSingle(raw.task_id, 256) : undefined,
        needs_decision:
          typeof raw.needs_decision === "string" ? sanitizeSingle(raw.needs_decision, 512) : undefined,
        artifacts,
        reply_to: typeof raw.reply_to === "number" ? raw.reply_to : undefined,
        policy: raw.policy === "steer" || raw.policy === "enqueue" ? raw.policy : undefined,
      };
    }

    default:
      pushError(ctx, `${path}.type: unsupported action '${type}' (allowed: rex_bus, open_url, set_form, reload)`);
      return null;
  }
}

function validateNode(raw: unknown, path: string, ctx: ValidationCtx, depth: number): RexNode | null {
  if (depth > MAX_TREE_DEPTH) {
    pushError(ctx, `${path}: node tree exceeds max nesting depth (${MAX_TREE_DEPTH})`);
    return null;
  }
  if (!consumeNodeQuota(ctx)) {
    return null;
  }
  if (!isPlainObject(raw)) {
    pushError(ctx, `${path}: node must be an object`);
    return null;
  }
  checkForbiddenKeys(raw, path, ctx);

  const type = raw.type;
  if (typeof type !== "string" || !type) {
    pushError(ctx, `${path}.type: missing node type`);
    return null;
  }

  switch (type) {
    case "row":
    case "column": {
      if (!Array.isArray(raw.children) || raw.children.length === 0) {
        pushError(ctx, `${path}.children: must be a non-empty array`);
        return null;
      }
      const children: RexNode[] = [];
      for (let idx = 0; idx < raw.children.length; idx++) {
        if (ctx.limitReported) break;
        const parsed = validateNode(raw.children[idx], `${path}.children[${idx}]`, ctx, depth + 1);
        if (parsed) children.push(parsed);
      }
      const gap = parseNonNegativeNum(raw.gap, `${path}.gap`, ctx);
      if (type === "row") {
        return { type: "row", gap, children };
      }
      let flex: number | undefined;
      if (raw.flex !== undefined) {
        if (typeof raw.flex !== "number" || !Number.isFinite(raw.flex) || raw.flex <= 0) {
          pushError(ctx, `${path}.flex: must be a positive number`);
        } else {
          flex = raw.flex;
        }
      }
      return { type: "column", gap, flex, children };
    }

    case "card": {
      if (!Array.isArray(raw.children)) {
        pushError(ctx, `${path}.children: must be an array`);
        return null;
      }
      if (raw.title !== undefined && typeof raw.title !== "string") {
        pushError(ctx, `${path}.title: must be a string`);
      }
      if (raw.subtitle !== undefined && typeof raw.subtitle !== "string") {
        pushError(ctx, `${path}.subtitle: must be a string`);
      }
      if (raw.interpolate !== undefined && typeof raw.interpolate !== "boolean") {
        pushError(ctx, `${path}.interpolate: must be a boolean`);
      }
      const tone = parseTone(raw.tone, `${path}.tone`, ctx, "neutral");
      const gap = parseNonNegativeNum(raw.gap, `${path}.gap`, ctx);
      const children: RexNode[] = [];
      for (let idx = 0; idx < raw.children.length; idx++) {
        if (ctx.limitReported) break;
        const parsed = validateNode(raw.children[idx], `${path}.children[${idx}]`, ctx, depth + 1);
        if (parsed) children.push(parsed);
      }
      return {
        type: "card",
        title: typeof raw.title === "string" ? sanitizeSingle(raw.title, 512) : undefined,
        subtitle: typeof raw.subtitle === "string" ? sanitizeSingle(raw.subtitle, 1024) : undefined,
        tone,
        gap,
        interpolate: typeof raw.interpolate === "boolean" ? raw.interpolate : undefined,
        children,
      };
    }

    case "kpi": {
      const label = typeof raw.label === "string" ? sanitizeSingle(raw.label, 256) : "";
      if (!label.trim()) {
        pushError(ctx, `${path}.label: must be a non-empty string`);
      }
      const hasValue = raw.value !== undefined;
      const hasCalc = raw.calc !== undefined;
      if (!hasValue && !hasCalc) {
        pushError(ctx, `${path}: kpi requires 'value' or 'calc'`);
      }
      if (
        hasValue &&
        typeof raw.value !== "string" &&
        (typeof raw.value !== "number" || !Number.isFinite(raw.value))
      ) {
        pushError(ctx, `${path}.value: must be a string or finite number`);
      }
      if (hasCalc) {
        if (typeof raw.calc !== "string" || !raw.calc.trim()) {
          pushError(ctx, `${path}.calc: must be a non-empty expression string`);
        } else {
          try {
            validateCalc(raw.calc);
          } catch (err) {
            const msg = err instanceof CalcError ? err.message : String(err);
            pushError(ctx, `${path}.calc: ${msg}`);
          }
        }
      }
      if (raw.delta !== undefined && typeof raw.delta !== "string") {
        pushError(ctx, `${path}.delta: must be a string`);
      }
      if (raw.format !== undefined && (typeof raw.format !== "string" || !VALID_KPI_FORMATS.has(raw.format))) {
        pushError(ctx, `${path}.format: must be usd, number, pct, or text`);
      }
      if (raw.interpolate !== undefined && typeof raw.interpolate !== "boolean") {
        pushError(ctx, `${path}.interpolate: must be a boolean`);
      }
      const tone = parseTone(raw.tone, `${path}.tone`, ctx, "neutral");
      return {
        type: "kpi",
        label,
        value:
          typeof raw.value === "string"
            ? sanitizeSingle(raw.value, 512)
            : typeof raw.value === "number" && Number.isFinite(raw.value)
              ? raw.value
              : undefined,
        delta: typeof raw.delta === "string" ? sanitizeSingle(raw.delta, 512) : undefined,
        tone,
        calc: typeof raw.calc === "string" ? raw.calc : undefined,
        format:
          raw.format === "usd" || raw.format === "number" || raw.format === "pct" || raw.format === "text"
            ? raw.format
            : undefined,
        interpolate: typeof raw.interpolate === "boolean" ? raw.interpolate : undefined,
      };
    }

    case "text": {
      if (typeof raw.content !== "string") {
        pushError(ctx, `${path}.content: must be a string`);
      }
      if (raw.bold !== undefined && typeof raw.bold !== "boolean") {
        pushError(ctx, `${path}.bold: must be a boolean`);
      }
      if (raw.dim !== undefined && typeof raw.dim !== "boolean") {
        pushError(ctx, `${path}.dim: must be a boolean`);
      }
      if (raw.interpolate !== undefined && typeof raw.interpolate !== "boolean") {
        pushError(ctx, `${path}.interpolate: must be a boolean`);
      }
      const tone = parseTone(raw.tone, `${path}.tone`, ctx);
      return {
        type: "text",
        content: typeof raw.content === "string" ? sanitizeMulti(raw.content, MAX_TEXT_FIELD_LEN) : "",
        tone,
        bold: typeof raw.bold === "boolean" ? raw.bold : undefined,
        dim: typeof raw.dim === "boolean" ? raw.dim : undefined,
        interpolate: typeof raw.interpolate === "boolean" ? raw.interpolate : undefined,
      };
    }

    case "markdown": {
      if (typeof raw.content !== "string") {
        pushError(ctx, `${path}.content: must be a string`);
      }
      if (raw.conceal !== undefined && typeof raw.conceal !== "boolean") {
        pushError(ctx, `${path}.conceal: must be a boolean`);
      }
      if (raw.interpolate !== undefined && typeof raw.interpolate !== "boolean") {
        pushError(ctx, `${path}.interpolate: must be a boolean`);
      }
      return {
        type: "markdown",
        content: typeof raw.content === "string" ? sanitizeMulti(raw.content, MAX_TEXT_FIELD_LEN) : "",
        conceal: typeof raw.conceal === "boolean" ? raw.conceal : true,
        interpolate: typeof raw.interpolate === "boolean" ? raw.interpolate : undefined,
      };
    }

    case "diff": {
      const rawDiff = raw.diff !== undefined ? raw.diff : raw.content;
      const diffClean = typeof rawDiff === "string" ? sanitizeMulti(rawDiff, MAX_TEXT_FIELD_LEN) : "";
      if (typeof rawDiff !== "string" || !diffClean.trim()) {
        pushError(ctx, `${path}.diff: must be a non-empty unified diff string`);
      }
      if (raw.title !== undefined && typeof raw.title !== "string") {
        pushError(ctx, `${path}.title: must be a string`);
      }
      if (raw.filetype !== undefined && typeof raw.filetype !== "string") {
        pushError(ctx, `${path}.filetype: must be a string`);
      }
      if (raw.view !== undefined && raw.view !== "unified" && raw.view !== "split") {
        pushError(ctx, `${path}.view: must be 'unified' or 'split'`);
      }
      if (raw.show_line_numbers !== undefined && typeof raw.show_line_numbers !== "boolean") {
        pushError(ctx, `${path}.show_line_numbers: must be a boolean`);
      }
      if (raw.filter_file !== undefined && typeof raw.filter_file !== "string") {
        pushError(ctx, `${path}.filter_file: must be a string`);
      }
      return {
        type: "diff",
        diff: diffClean,
        title: typeof raw.title === "string" ? sanitizeSingle(raw.title, 1024) : undefined,
        filetype: typeof raw.filetype === "string" ? sanitizeSingle(raw.filetype, 64) : undefined,
        view: raw.view === "split" ? "split" : "unified",
        show_line_numbers: typeof raw.show_line_numbers === "boolean" ? raw.show_line_numbers : true,
        filter_file: typeof raw.filter_file === "string" ? sanitizeSingle(raw.filter_file, 1024) : undefined,
      };
    }

    case "diff_files": {
      if (raw.id !== undefined && !isSafeIdentifier(raw.id)) {
        pushError(ctx, `${path}.id: must be a safe non-empty identifier [A-Za-z0-9_-]+`);
      }
      if (raw.title !== undefined && typeof raw.title !== "string") {
        pushError(ctx, `${path}.title: must be a string`);
      }
      if (raw.show_line_numbers !== undefined && typeof raw.show_line_numbers !== "boolean") {
        pushError(ctx, `${path}.show_line_numbers: must be a boolean`);
      }
      if (raw.bind_form !== undefined && !isSafeIdentifier(raw.bind_form)) {
        pushError(ctx, `${path}.bind_form: must be a safe non-empty identifier [A-Za-z0-9_-]+`);
      }
      const hasRawDiff = raw.diff !== undefined;
      const rawDiffClean = typeof raw.diff === "string" ? sanitizeMulti(raw.diff, MAX_TEXT_FIELD_LEN) : "";
      if (hasRawDiff && (typeof raw.diff !== "string" || !rawDiffClean.trim())) {
        pushError(ctx, `${path}.diff: must be a non-empty unified diff string`);
      }
      let files: DiffFileSpec[] | undefined;
      if (raw.files !== undefined) {
        if (!Array.isArray(raw.files) || raw.files.length === 0) {
          pushError(ctx, `${path}.files: must be a non-empty array`);
        } else if (raw.files.length > MAX_DIFF_FILES) {
          pushError(ctx, `${path}.files: exceeds max file count (${MAX_DIFF_FILES})`);
        } else {
          files = [];
          raw.files.forEach((f, idx) => {
            const fPath = `${path}.files[${idx}]`;
            if (!isPlainObject(f)) {
              pushError(ctx, `${fPath}: entry must be an object`);
              return;
            }
            checkForbiddenKeys(f, fPath, ctx);
            const cleanFilePath = typeof f.path === "string" ? sanitizeSingle(f.path, 1024).trim() : "";
            if (!cleanFilePath) {
              pushError(ctx, `${fPath}.path: must be a non-empty string`);
            }
            if (typeof f.diff !== "string") {
              pushError(ctx, `${fPath}.diff: must be a string`);
            }
            if (f.status !== undefined && typeof f.status !== "string") {
              pushError(ctx, `${fPath}.status: must be a string`);
            }
            if (f.filetype !== undefined && typeof f.filetype !== "string") {
              pushError(ctx, `${fPath}.filetype: must be a string`);
            }
            const added =
              f.added !== undefined
                ? typeof f.added === "number" && Number.isInteger(f.added) && f.added >= 0
                  ? f.added
                  : (pushError(ctx, `${fPath}.added: must be a non-negative integer`), undefined)
                : undefined;
            const removed =
              f.removed !== undefined
                ? typeof f.removed === "number" && Number.isInteger(f.removed) && f.removed >= 0
                  ? f.removed
                  : (pushError(ctx, `${fPath}.removed: must be a non-negative integer`), undefined)
                : undefined;
            files!.push({
              path: cleanFilePath,
              diff: typeof f.diff === "string" ? sanitizeMulti(f.diff, MAX_TEXT_FIELD_LEN) : "",
              status: typeof f.status === "string" ? sanitizeSingle(f.status, 32) : undefined,
              added,
              removed,
              filetype: typeof f.filetype === "string" ? sanitizeSingle(f.filetype, 64) : undefined,
            });
          });
        }
      }
      if (!hasRawDiff && (!files || files.length === 0)) {
        pushError(ctx, `${path}: diff_files requires 'diff' or non-empty 'files'`);
      }
      const maxRows = parseMaxRows(raw.max_rows, `${path}.max_rows`, ctx, MAX_DIFF_FILES);
      return {
        type: "diff_files",
        id: typeof raw.id === "string" ? raw.id : "diff_files",
        title: typeof raw.title === "string" ? sanitizeSingle(raw.title, 512) : undefined,
        diff: hasRawDiff ? rawDiffClean : undefined,
        files,
        show_line_numbers: typeof raw.show_line_numbers === "boolean" ? raw.show_line_numbers : true,
        bind_form: typeof raw.bind_form === "string" ? raw.bind_form : undefined,
        max_rows: maxRows,
      };
    }

    case "table": {
      if (!isSafeIdentifier(raw.id)) {
        pushError(ctx, `${path}.id: must be a safe non-empty identifier [A-Za-z0-9_-]+`);
      }
      if (raw.title !== undefined && typeof raw.title !== "string") {
        pushError(ctx, `${path}.title: must be a string`);
      }
      if (!Array.isArray(raw.columns) || raw.columns.length === 0) {
        pushError(ctx, `${path}.columns: must be a non-empty array`);
        return null;
      }
      if (raw.columns.length > MAX_TABLE_COLUMNS) {
        pushError(ctx, `${path}.columns: exceeds max columns (${MAX_TABLE_COLUMNS})`);
        return null;
      }
      const columns: TableColumnSpec[] = [];
      raw.columns.forEach((col, idx) => {
        if (typeof col === "string" && col.trim()) {
          const cleanKey = sanitizeSingle(col, 128).trim();
          if (!cleanKey || FORBIDDEN_KEYS.has(cleanKey)) {
            pushError(ctx, `${path}.columns[${idx}]: invalid or disallowed column key '${col}'`);
            return;
          }
          columns.push({ key: cleanKey, label: cleanKey });
        } else if (isPlainObject(col) && typeof col.key === "string" && col.key.trim()) {
          checkForbiddenKeys(col, `${path}.columns[${idx}]`, ctx);
          const cleanKey = sanitizeSingle(col.key, 128).trim();
          if (!cleanKey || FORBIDDEN_KEYS.has(cleanKey)) {
            pushError(ctx, `${path}.columns[${idx}].key: invalid or disallowed key '${col.key}'`);
            return;
          }
          const width =
            col.width !== undefined
              ? typeof col.width === "number" && Number.isFinite(col.width) && col.width > 0
                ? Math.min(200, Math.trunc(col.width))
                : (pushError(ctx, `${path}.columns[${idx}].width: must be a positive integer`), undefined)
              : undefined;
          const align =
            col.align !== undefined
              ? col.align === "left" || col.align === "right"
                ? col.align
                : (pushError(ctx, `${path}.columns[${idx}].align: must be 'left' or 'right'`), undefined)
              : undefined;
          const hideNarrow =
            col.hide_narrow !== undefined
              ? typeof col.hide_narrow === "boolean"
                ? col.hide_narrow
                : (pushError(ctx, `${path}.columns[${idx}].hide_narrow: must be a boolean`), undefined)
              : undefined;
          const label =
            typeof col.label === "string" && sanitizeSingle(col.label, 256).trim()
              ? sanitizeSingle(col.label, 256)
              : cleanKey;
          columns.push({
            key: cleanKey,
            label,
            width,
            align,
            hide_narrow: hideNarrow,
          });
        } else {
          pushError(ctx, `${path}.columns[${idx}]: must be a non-empty string or { key, label? }`);
        }
      });

      if (!Array.isArray(raw.rows)) {
        pushError(ctx, `${path}.rows: must be an array`);
        return null;
      }
      if (raw.rows.length > MAX_TABLE_ROWS) {
        pushError(ctx, `${path}.rows: exceeds max row count (${MAX_TABLE_ROWS})`);
        return null;
      }
      const rows: Record<string, Scalar>[] = [];
      raw.rows.forEach((row, rIdx) => {
        if (Array.isArray(row)) {
          const obj: Record<string, Scalar> = {};
          columns.forEach((col, cIdx) => {
            if (FORBIDDEN_KEYS.has(col.key)) return;
            const cell = row[cIdx];
            if (typeof cell === "string") {
              obj[col.key] = sanitizeSingle(cell, MAX_LABEL_FIELD_LEN);
            } else if (isScalar(cell)) {
              obj[col.key] = cell;
            } else if (cell === undefined) {
              obj[col.key] = "";
            } else {
              obj[col.key] = sanitizeSingle(String(cell), MAX_LABEL_FIELD_LEN);
            }
          });
          rows.push(obj);
        } else if (isPlainObject(row)) {
          checkForbiddenKeys(row, `${path}.rows[${rIdx}]`, ctx);
          const obj: Record<string, Scalar> = {};
          for (const [k, v] of Object.entries(row)) {
            if (FORBIDDEN_KEYS.has(k)) continue;
            if (!isScalar(v)) {
              pushError(ctx, `${path}.rows[${rIdx}].${k}: cell must be string, number, or boolean`);
            } else {
              // Keep multiline preview/proof cells clean of escapes while preserving \n in non-displayed fields
              obj[k] = typeof v === "string" ? sanitizeMulti(v, 65536) : v;
            }
          }
          rows.push(obj);
        } else {
          pushError(ctx, `${path}.rows[${rIdx}]: row must be an object or array`);
        }
      });

      const maxRows = parseMaxRows(raw.max_rows, `${path}.max_rows`, ctx, MAX_TABLE_ROWS);
      if (raw.selectable !== undefined && typeof raw.selectable !== "boolean") {
        pushError(ctx, `${path}.selectable: must be a boolean`);
      }

      return {
        type: "table",
        id: typeof raw.id === "string" ? raw.id : "table",
        title: typeof raw.title === "string" ? sanitizeSingle(raw.title, 512) : undefined,
        columns,
        rows,
        max_rows: maxRows,
        selectable: typeof raw.selectable === "boolean" ? raw.selectable : true,
      };
    }

    case "input": {
      if (!isSafeIdentifier(raw.name)) {
        pushError(ctx, `${path}.name: must be a safe non-empty identifier [A-Za-z0-9_-]+`);
      }
      if (raw.label !== undefined && typeof raw.label !== "string") {
        pushError(ctx, `${path}.label: must be a string`);
      }
      if (raw.placeholder !== undefined && typeof raw.placeholder !== "string") {
        pushError(ctx, `${path}.placeholder: must be a string`);
      }
      if (
        raw.value !== undefined &&
        typeof raw.value !== "string" &&
        (typeof raw.value !== "number" || !Number.isFinite(raw.value))
      ) {
        pushError(ctx, `${path}.value: must be a string or finite number`);
      }
      return {
        type: "input",
        name: typeof raw.name === "string" ? raw.name : "",
        label: typeof raw.label === "string" ? sanitizeSingle(raw.label, 256) : undefined,
        placeholder: typeof raw.placeholder === "string" ? sanitizeSingle(raw.placeholder, 256) : undefined,
        value: raw.value !== undefined ? sanitizeSingle(String(raw.value), 65536) : undefined,
      };
    }

    case "toggle": {
      if (!isSafeIdentifier(raw.name)) {
        pushError(ctx, `${path}.name: must be a safe non-empty identifier [A-Za-z0-9_-]+`);
      }
      const label = typeof raw.label === "string" ? sanitizeSingle(raw.label, 256) : "";
      if (!label.trim()) {
        pushError(ctx, `${path}.label: must be a non-empty string`);
      }
      if (raw.default_value !== undefined && typeof raw.default_value !== "boolean") {
        pushError(ctx, `${path}.default_value: must be a boolean`);
      }
      return {
        type: "toggle",
        name: typeof raw.name === "string" ? raw.name : "",
        label,
        default_value: typeof raw.default_value === "boolean" ? raw.default_value : undefined,
      };
    }

    case "select": {
      if (!isSafeIdentifier(raw.name)) {
        pushError(ctx, `${path}.name: must be a safe non-empty identifier [A-Za-z0-9_-]+`);
      }
      if (raw.label !== undefined && typeof raw.label !== "string") {
        pushError(ctx, `${path}.label: must be a string`);
      }
      if (!Array.isArray(raw.options) || raw.options.length === 0) {
        pushError(ctx, `${path}.options: must be a non-empty array`);
        return null;
      }
      if (raw.options.length > MAX_SELECT_OPTIONS) {
        pushError(ctx, `${path}.options: exceeds max options (${MAX_SELECT_OPTIONS})`);
        return null;
      }
      const options: SelectOptionSpec[] = [];
      raw.options.forEach((opt, idx) => {
        if (typeof opt === "string" && opt.length > 0) {
          const clean = sanitizeSingle(opt, 512);
          options.push({ label: clean, value: clean });
        } else if (isPlainObject(opt) && typeof opt.label === "string" && isScalar(opt.value)) {
          checkForbiddenKeys(opt, `${path}.options[${idx}]`, ctx);
          options.push({
            label: sanitizeSingle(opt.label, 512),
            value: sanitizeSingle(String(opt.value), 512),
          });
        } else {
          pushError(ctx, `${path}.options[${idx}]: must be a non-empty string or { label, value }`);
        }
      });
      return {
        type: "select",
        name: typeof raw.name === "string" ? raw.name : "",
        label: typeof raw.label === "string" ? sanitizeSingle(raw.label, 256) : undefined,
        options,
      };
    }

    case "button": {
      const label = typeof raw.label === "string" ? sanitizeSingle(raw.label, 256) : "";
      if (!label.trim()) {
        pushError(ctx, `${path}.label: must be a non-empty string`);
      }
      const tone = parseTone(raw.tone, `${path}.tone`, ctx, "accent");
      const action = validateAction(raw.action, `${path}.action`, ctx);
      if (!action) return null;
      return {
        type: "button",
        label,
        tone,
        action,
      };
    }

    default:
      pushError(ctx, `${path}.type: unknown node type '${type}'`);
      return null;
  }
}

function validateNodeList(raw: unknown, path: string, ctx: ValidationCtx, depth: number): RexNode[] {
  if (!Array.isArray(raw)) {
    pushError(ctx, `${path}: must be an array`);
    return [];
  }
  const nodes: RexNode[] = [];
  for (let idx = 0; idx < raw.length; idx++) {
    if (ctx.limitReported) break;
    const parsed = validateNode(raw[idx], `${path}[${idx}]`, ctx, depth);
    if (parsed) nodes.push(parsed);
  }
  return nodes;
}

export function isTaskId(value: unknown): value is number {
  return typeof value === "number" && Number.isSafeInteger(value) && value > 0;
}

export function validateSpec(raw: unknown): SchemaValidationResult {
  const ctx: ValidationCtx = { errors: [], nodeCount: 0, limitReported: false };
  if (!isPlainObject(raw)) {
    return { ok: false, errors: ["spec root must be a JSON object"] };
  }
  checkForbiddenKeys(raw, "spec", ctx);

  const cleanTitle = typeof raw.title === "string" ? sanitizeSingle(raw.title, 512).trim() : "";
  if (!cleanTitle) {
    pushError(ctx, "spec.title: must be a non-empty string");
  }
  let canvasId: string | undefined;
  if (raw.canvas_id !== undefined) {
    if (typeof raw.canvas_id !== "string") {
      pushError(ctx, "spec.canvas_id: must be a string");
    } else {
      const cleanId = sanitizeSingle(raw.canvas_id, 128).trim();
      if (!cleanId) {
        pushError(ctx, "spec.canvas_id: must be a non-empty string");
      } else {
        canvasId = cleanId;
      }
    }
  }
  let viewName: string | undefined;
  if (raw.view !== undefined) {
    if (typeof raw.view !== "string") {
      pushError(ctx, "spec.view: must be a string");
    } else {
      const cleanView = sanitizeSingle(raw.view, 64).trim().toLowerCase();
      if (!cleanView) {
        pushError(ctx, "spec.view: must be a non-empty string");
      } else {
        viewName = cleanView;
      }
    }
  }
  let commentsTo: string | undefined;
  if (raw.comments_to !== undefined) {
    if (typeof raw.comments_to !== "string") {
      pushError(ctx, "spec.comments_to: must be a string");
    } else {
      const cleanTo = sanitizeSingle(raw.comments_to, 128).trim();
      if (!cleanTo || cleanTo.startsWith("-") || /\s/.test(cleanTo)) {
        pushError(ctx, "spec.comments_to: must be a valid recipient without whitespace or leading '-'");
      } else {
        commentsTo = cleanTo;
      }
    }
  }
  if (raw.subtitle !== undefined && typeof raw.subtitle !== "string") {
    pushError(ctx, "spec.subtitle: must be a string");
  }
  if (raw.footer !== undefined && typeof raw.footer !== "string") {
    pushError(ctx, "spec.footer: must be a string");
  }

  let theme: ThemeName | undefined;
  if (raw.theme !== undefined) {
    if (typeof raw.theme !== "string") {
      pushError(ctx, "spec.theme: must be 'pattern26' or 'slate'");
    } else {
      const normalizedTheme = raw.theme.trim().toLowerCase();
      if (!VALID_THEMES.has(normalizedTheme as ThemeName)) {
        pushError(ctx, `spec.theme: unsupported theme '${raw.theme}' (allowed: pattern26, slate)`);
      } else {
        theme = normalizedTheme as ThemeName;
      }
    }
  }

  let badge: BadgeSpec | undefined;
  if (raw.badge !== undefined) {
    if (typeof raw.badge === "string") {
      const cleaned = sanitizeSingle(raw.badge, 64).trim();
      if (cleaned) {
        badge = { text: cleaned, tone: "accent" };
      }
    } else if (isPlainObject(raw.badge) && typeof raw.badge.text === "string") {
      checkForbiddenKeys(raw.badge, "spec.badge", ctx);
      const cleaned = sanitizeSingle(raw.badge.text, 64).trim();
      if (!cleaned) {
        pushError(ctx, "spec.badge: text must be non-empty");
      } else {
        const tone = parseTone(raw.badge.tone, "spec.badge.tone", ctx, "accent") ?? "accent";
        badge = { text: cleaned, tone };
      }
    } else {
      pushError(ctx, "spec.badge: must be a string or { text, tone? }");
    }
  }

  const initialForm: Record<string, Scalar> = {};
  if (raw.initial_form !== undefined) {
    if (!isPlainObject(raw.initial_form)) {
      pushError(ctx, "spec.initial_form: must be an object of scalar values");
    } else {
      checkForbiddenKeys(raw.initial_form, "spec.initial_form", ctx);
      for (const [k, v] of Object.entries(raw.initial_form)) {
        if (!isSafeIdentifier(k)) {
          pushError(ctx, `spec.initial_form.${k}: invalid or forbidden field name`);
          continue;
        }
        if (!isScalar(v)) {
          pushError(ctx, `spec.initial_form.${k}: value must be string, number, or boolean`);
          continue;
        }
        initialForm[k] = typeof v === "string" ? sanitizeMulti(v, 65536) : v;
      }
    }
  }

  const hasTabs = raw.tabs !== undefined;
  const hasBody = raw.body !== undefined;
  if (!hasTabs && !hasBody) {
    pushError(ctx, "spec: must define either 'tabs' (non-empty array) or 'body' (array of nodes)");
  }

  let tabs: RexTabSpec[] | undefined;
  if (hasTabs) {
    if (!Array.isArray(raw.tabs) || raw.tabs.length === 0) {
      pushError(ctx, "spec.tabs: must be a non-empty array");
    } else if (raw.tabs.length > MAX_TABS) {
      pushError(ctx, `spec.tabs: exceeds max tab count (${MAX_TABS})`);
    } else {
      tabs = [];
      raw.tabs.forEach((t, idx) => {
        const tPath = `spec.tabs[${idx}]`;
        if (!isPlainObject(t)) {
          pushError(ctx, `${tPath}: tab must be an object`);
          return;
        }
        checkForbiddenKeys(t, tPath, ctx);
        const tabLabel = typeof t.label === "string" ? sanitizeSingle(t.label, 128).trim() : "";
        if (!tabLabel) {
          pushError(ctx, `${tPath}.label: must be a non-empty string`);
        }
        if (t.id !== undefined && !isSafeIdentifier(t.id)) {
          pushError(ctx, `${tPath}.id: must be a safe identifier [A-Za-z0-9_-]+`);
        }
        if (t.badge !== undefined && typeof t.badge !== "string") {
          pushError(ctx, `${tPath}.badge: must be a string`);
        }
        const body = validateNodeList(t.body, `${tPath}.body`, ctx, 1);
        if (body.length === 0) {
          pushError(ctx, `${tPath}.body: tab body must contain at least one node`);
        }
        tabs!.push({
          id: typeof t.id === "string" ? t.id : `tab-${idx + 1}`,
          label: tabLabel || `Tab ${idx + 1}`,
          badge: typeof t.badge === "string" ? sanitizeSingle(t.badge, 32) : undefined,
          body,
        });
      });
    }
  }

  let body: RexNode[] | undefined;
  if (hasBody) {
    body = validateNodeList(raw.body, "spec.body", ctx, 1);
    if (!hasTabs && body.length === 0) {
      pushError(ctx, "spec.body: must contain at least one node when tabs is omitted");
    }
  }

  if (viewName === "tasks") {
    const layout = [
      ["board", "my_hands", "approve_review", "blocked"],
      ["projects", "projects"],
      ["gate", "connectors", "promoted", "noise"],
    ];
    if (!["all", "work", "personal"].includes(String(initialForm.scope))) {
      pushError(ctx, "spec.initial_form.scope: invalid Tasks scope");
    }
    if (typeof initialForm.wins_today !== "number" || !Number.isSafeInteger(initialForm.wins_today) || initialForm.wins_today < 0) {
      pushError(ctx, "spec.initial_form.wins_today: expected a non-negative integer");
    }
    if (body || tabs?.length !== layout.length) pushError(ctx, "Tasks requires Board, Projects and Gate tabs");
    const ids = new Set<number>();
    layout.forEach(([id, ...tables], index) => {
      const tab = tabs?.[index];
      if (tab?.id !== id || tab.body.length !== tables.length) {
        pushError(ctx, `spec.tabs[${index}]: expected Tasks tab '${id}'`);
        return;
      }
      tab.body.forEach((table, i) => {
        if (table.type !== "table" || table.id !== tables[i]) {
          pushError(ctx, `Tasks: expected table '${tables[i]}'`);
          return;
        }
        if (id !== "board") return;
        for (const row of table.rows) {
          if (!isTaskId(row.id) || ids.has(row.id)) {
            pushError(ctx, "Tasks: expected unique positive integer task IDs");
          } else ids.add(row.id);
          if (typeof row.title !== "string" || !row.title.trim()) pushError(ctx, "Tasks: missing task title");
        }
      });
    });
  }

  if (ctx.errors.length > 0) {
    return { ok: false, errors: ctx.errors };
  }

  return {
    ok: true,
    spec: {
      title: cleanTitle,
      ...(canvasId ? { canvas_id: canvasId } : {}),
      ...(viewName ? { view: viewName } : {}),
      ...(commentsTo ? { comments_to: commentsTo } : {}),
      subtitle: typeof raw.subtitle === "string" ? sanitizeSingle(raw.subtitle, 1024) : undefined,
      badge,
      ...(theme ? { theme } : {}),
      footer: typeof raw.footer === "string" ? sanitizeSingle(raw.footer, 512) : undefined,
      initial_form: initialForm,
      tabs,
      body,
    },
  };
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
