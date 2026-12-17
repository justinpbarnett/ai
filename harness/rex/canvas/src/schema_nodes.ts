import { CalcError, validateCalc } from "./calc.ts";
import {
  clampString,
  FORBIDDEN_KEYS,
  isSafeIdentifier,
  MAX_LABEL_FIELD_LEN,
  MAX_TEXT_FIELD_LEN,
  stripTerminalEscapes,
} from "./sanitize.ts";
import type {
  DiffFileSpec, RexAction, RexNode, Scalar, SelectOptionSpec, TableColumnSpec, Tone,
} from "./schema_types.ts";

export const MAX_TREE_DEPTH = 24;
export const MAX_NODE_COUNT = 1500;
export const MAX_TABLE_COLUMNS = 32;
export const MAX_TABLE_ROWS = 2000;
export const MAX_DIFF_FILES = 250;
export const MAX_SELECT_OPTIONS = 100;
const MAX_ERRORS = 64;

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

export interface ValidationCtx {
  validateAction: (raw: unknown, path: string, ctx: ValidationCtx) => RexAction | null;
  errors: string[];
  nodeCount: number;
  limitReported: boolean;
}

export function pushError(ctx: ValidationCtx, msg: string): void {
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

export function sanitizeSingle(raw: string, maxLen: number = MAX_LABEL_FIELD_LEN): string {
  return clampString(stripTerminalEscapes(raw, { singleLine: true }), maxLen);
}

export function sanitizeMulti(raw: string, maxLen: number = MAX_TEXT_FIELD_LEN): string {
  return clampString(stripTerminalEscapes(raw, { singleLine: false }), maxLen);
}

export function isPlainObject(val: unknown): val is Record<string, unknown> {
  return typeof val === "object" && val !== null && !Array.isArray(val);
}

export function isScalar(val: unknown): val is Scalar {
  if (typeof val === "string" || typeof val === "boolean") return true;
  return typeof val === "number" && Number.isFinite(val);
}

export function checkForbiddenKeys(obj: Record<string, unknown>, path: string, ctx: ValidationCtx): void {
  for (const key of Object.keys(obj)) {
    if (FORBIDDEN_KEYS.has(key)) {
      pushError(ctx, `${path}.${key}: disallowed key '${key}'`);
    }
  }
}

export function parseTone(raw: unknown, path: string, ctx: ValidationCtx, fallback?: Tone): Tone | undefined {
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

export class Fields {
  constructor(
    readonly raw: Record<string, unknown>,
    readonly path: string,
    readonly ctx: ValidationCtx
  ) {
    checkForbiddenKeys(raw, path, ctx);
  }

  error(key: string, message: string): undefined {
    pushError(this.ctx, `${this.path}.${key}: ${message}`);
  }

  text(key: string, limit: number): string | undefined {
    const value = this.raw[key];
    if (value === undefined) return undefined;
    if (typeof value !== "string") return this.error(key, "must be a string");
    return sanitizeSingle(value, limit);
  }

  required(key: string, limit: number): string {
    const value = this.raw[key];
    const clean = typeof value === "string" ? sanitizeSingle(value, limit) : "";
    if (!clean.trim()) this.error(key, "must be a non-empty string");
    return clean;
  }

  multiline(key: string): string {
    const value = this.raw[key];
    if (typeof value === "string") return sanitizeMulti(value);
    this.error(key, "must be a string");
    return "";
  }

  bool(key: string): boolean | undefined {
    const value = this.raw[key];
    if (value === undefined || typeof value === "boolean") return value;
    return this.error(key, "must be a boolean");
  }

  identifier(key: string): string {
    const value = this.raw[key];
    if (!isSafeIdentifier(value)) this.error(key, "must be a safe non-empty identifier [A-Za-z0-9_-]+");
    return typeof value === "string" ? value : "";
  }

  tone(fallback?: Tone): Tone | undefined {
    return parseTone(this.raw.tone, `${this.path}.tone`, this.ctx, fallback);
  }

  checkValue(value: unknown): value is string | number {
    if (typeof value === "string" || (typeof value === "number" && Number.isFinite(value))) return true;
    if (value !== undefined) this.error("value", "must be a string or finite number");
    return false;
  }

  list(key: string, cap: number, unit: string): unknown[] | undefined {
    const values = this.raw[key];
    if (!Array.isArray(values) || !values.length) return this.error(key, "must be a non-empty array");
    if (values.length > cap) return this.error(key, `exceeds max ${unit} (${cap})`);
    return values;
  }
}

type NodeValidator = (fields: Fields, depth: number) => RexNode | null;

function parseFlex(f: Fields): number | undefined {
  const { flex } = f.raw;
  if (flex === undefined) return undefined;
  if (typeof flex === "number" && Number.isFinite(flex) && flex > 0) return flex;
  return f.error("flex", "must be a positive number");
}

const validateStack: NodeValidator = (f, depth) => {
  const { raw, path, ctx } = f;
  if (!Array.isArray(raw.children) || !raw.children.length) {
    pushError(ctx, `${path}.children: must be a non-empty array`);
    return null;
  }
  const children = validateNodeList(raw.children, `${path}.children`, ctx, depth + 1);
  const gap = parseNonNegativeNum(raw.gap, `${path}.gap`, ctx);
  if (raw.type === "row") return { type: "row", gap, children };
  return { type: "column", gap, flex: parseFlex(f), children };
};

const validateCard: NodeValidator = (f, depth) => {
  const { raw, path, ctx } = f;
  if (!Array.isArray(raw.children)) {
    f.error("children", "must be an array");
    return null;
  }
  const title = f.text("title", 512);
  const subtitle = f.text("subtitle", 1024);
  const interpolate = f.bool("interpolate");
  const tone = f.tone("neutral");
  const gap = parseNonNegativeNum(raw.gap, `${path}.gap`, ctx);
  const children = validateNodeList(raw.children, `${path}.children`, ctx, depth + 1);
  return { type: "card", title, subtitle, tone, gap, interpolate, children };
};

function parseExpression(f: Fields): string | undefined {
  const { calc } = f.raw;
  if (calc === undefined) return undefined;
  if (typeof calc !== "string" || !calc.trim()) return f.error("calc", "must be a non-empty expression string");
  try {
    validateCalc(calc);
  } catch (err) {
    f.error("calc", err instanceof CalcError ? err.message : String(err));
  }
  return calc;
}

function parseKpiFormat(f: Fields): Extract<RexNode, { type: "kpi" }>["format"] {
  const { format } = f.raw;
  if (format === undefined || format === "usd" || format === "number" || format === "pct" || format === "text") {
    return format;
  }
  return f.error("format", "must be usd, number, pct, or text");
}

const validateKpi: NodeValidator = (f) => {
  const label = f.required("label", 256);
  if (f.raw.value === undefined && f.raw.calc === undefined) {
    pushError(f.ctx, `${f.path}: kpi requires 'value' or 'calc'`);
  }
  const value = f.checkValue(f.raw.value) ? f.raw.value : undefined;
  const calc = parseExpression(f);
  const delta = f.text("delta", 512);
  const format = parseKpiFormat(f);
  const interpolate = f.bool("interpolate");
  return {
    type: "kpi", label, value: typeof value === "string" ? sanitizeSingle(value, 512) : value,
    delta, tone: f.tone("neutral"), calc, format, interpolate,
  };
};

const validateText: NodeValidator = (f) => {
  const content = f.multiline("content");
  const bold = f.bool("bold");
  const dim = f.bool("dim");
  const interpolate = f.bool("interpolate");
  return { type: "text", content, tone: f.tone(), bold, dim, interpolate };
};

const validateMarkdown: NodeValidator = (f) => ({
  type: "markdown",
  content: f.multiline("content"),
  conceal: f.bool("conceal") ?? true,
  interpolate: f.bool("interpolate"),
});

function parseDiff(raw: unknown, f: Fields): string {
  const diff = typeof raw === "string" ? sanitizeMulti(raw) : "";
  if (!diff.trim()) f.error("diff", "must be a non-empty unified diff string");
  return diff;
}

const validateDiff: NodeValidator = (f) => {
  const { raw } = f;
  const diff = parseDiff(raw.diff === undefined ? raw.content : raw.diff, f);
  const title = f.text("title", 1024);
  const filetype = f.text("filetype", 64);
  if (raw.view !== undefined && raw.view !== "unified" && raw.view !== "split") {
    f.error("view", "must be 'unified' or 'split'");
  }
  return {
    type: "diff", diff, title, filetype, view: raw.view === "split" ? "split" : "unified",
    show_line_numbers: f.bool("show_line_numbers") ?? true,
    filter_file: f.text("filter_file", 1024),
  };
};

function diffCount(f: Fields, key: string): number | undefined {
  const n = f.raw[key];
  if (n === undefined || (typeof n === "number" && Number.isInteger(n) && n >= 0)) return n;
  return f.error(key, "must be a non-negative integer");
}

function parseDiffFile(raw: unknown, path: string, ctx: ValidationCtx): DiffFileSpec | undefined {
  if (!isPlainObject(raw)) {
    pushError(ctx, `${path}: entry must be an object`);
    return undefined;
  }
  const f = new Fields(raw, path, ctx);
  const filePath = f.required("path", 1024).trim();
  const diff = f.multiline("diff");
  const status = f.text("status", 32);
  const filetype = f.text("filetype", 64);
  return { path: filePath, diff, status, added: diffCount(f, "added"), removed: diffCount(f, "removed"), filetype };
}

const validateDiffFiles: NodeValidator = (f) => {
  const { raw, path, ctx } = f;
  const id = raw.id === undefined ? "diff_files" : f.identifier("id");
  const title = f.text("title", 512);
  const show_line_numbers = f.bool("show_line_numbers") ?? true;
  const bind_form = raw.bind_form === undefined ? undefined : f.identifier("bind_form");
  const diff = raw.diff === undefined ? undefined : parseDiff(raw.diff, f);
  let files: DiffFileSpec[] | undefined;
  if (raw.files !== undefined) {
    files = f.list("files", MAX_DIFF_FILES, "file count")
      ?.map((file, i) => parseDiffFile(file, `${path}.files[${i}]`, ctx))
      .filter((file) => file !== undefined);
  }
  if (diff === undefined && !files?.length) {
    pushError(ctx, `${path}: diff_files requires 'diff' or non-empty 'files'`);
  }
  return {
    type: "diff_files", id, title, diff, files, show_line_numbers, bind_form,
    max_rows: parseMaxRows(raw.max_rows, `${path}.max_rows`, ctx, MAX_DIFF_FILES),
  };
};

function columnWidth(f: Fields): number | undefined {
  const { width } = f.raw;
  if (width === undefined) return undefined;
  if (typeof width !== "number" || !Number.isFinite(width) || width <= 0) {
    return f.error("width", "must be a positive integer");
  }
  return Math.min(200, Math.trunc(width));
}

function columnAlign(f: Fields): TableColumnSpec["align"] {
  const { align } = f.raw;
  if (align === undefined || align === "left" || align === "right") return align;
  return f.error("align", "must be 'left' or 'right'");
}

function parseColumn(raw: unknown, path: string, ctx: ValidationCtx): TableColumnSpec | undefined {
  if (typeof raw === "string" && raw.trim()) {
    const key = sanitizeSingle(raw, 128).trim();
    if (key && !FORBIDDEN_KEYS.has(key)) return { key, label: key };
    pushError(ctx, `${path}: invalid or disallowed column key '${raw}'`);
    return undefined;
  }
  if (!isPlainObject(raw) || typeof raw.key !== "string" || !raw.key.trim()) {
    pushError(ctx, `${path}: must be a non-empty string or { key, label? }`);
    return undefined;
  }
  const f = new Fields(raw, path, ctx);
  const key = sanitizeSingle(raw.key, 128).trim();
  if (!key || FORBIDDEN_KEYS.has(key)) return f.error("key", `invalid or disallowed key '${raw.key}'`);
  const label = typeof raw.label === "string" ? sanitizeSingle(raw.label, 256) : "";
  return {
    key, label: label.trim() ? label : key,
    width: columnWidth(f), align: columnAlign(f), hide_narrow: f.bool("hide_narrow"),
  };
}

function arrayCell(cell: unknown): Scalar {
  if (cell === undefined) return "";
  if (typeof cell !== "string" && isScalar(cell)) return cell;
  return sanitizeSingle(String(cell));
}

function parseRow(raw: unknown, columns: TableColumnSpec[], path: string, ctx: ValidationCtx) {
  const row: Record<string, Scalar> = {};
  if (Array.isArray(raw)) {
    columns.forEach(({ key }, i) => {
      if (!FORBIDDEN_KEYS.has(key)) row[key] = arrayCell(raw[i]);
    });
    return row;
  }
  if (!isPlainObject(raw)) {
    pushError(ctx, `${path}: row must be an object or array`);
    return undefined;
  }
  checkForbiddenKeys(raw, path, ctx);
  for (const [key, value] of Object.entries(raw)) {
    if (FORBIDDEN_KEYS.has(key)) continue;
    if (!isScalar(value)) {
      pushError(ctx, `${path}.${key}: cell must be string, number, or boolean`);
      continue;
    }
    // Preview and proof fields can contain multiline text even when hidden in the table.
    row[key] = typeof value === "string" ? sanitizeMulti(value, 65536) : value;
  }
  return row;
}

const validateTable: NodeValidator = (f) => {
  const { raw, path, ctx } = f;
  const id = f.identifier("id");
  const title = f.text("title", 512);
  const columns = f.list("columns", MAX_TABLE_COLUMNS, "columns")
    ?.map((col, i) => parseColumn(col, `${path}.columns[${i}]`, ctx))
    .filter((col) => col !== undefined);
  if (!columns) return null;
  if (!Array.isArray(raw.rows)) {
    f.error("rows", "must be an array");
    return null;
  }
  if (raw.rows.length > MAX_TABLE_ROWS) {
    f.error("rows", `exceeds max row count (${MAX_TABLE_ROWS})`);
    return null;
  }
  const rows = raw.rows
    .map((row, i) => parseRow(row, columns, `${path}.rows[${i}]`, ctx))
    .filter((row) => row !== undefined);
  return {
    type: "table", id, title, columns, rows,
    max_rows: parseMaxRows(raw.max_rows, `${path}.max_rows`, ctx, MAX_TABLE_ROWS),
    selectable: f.bool("selectable") ?? true,
  };
};

const validateInput: NodeValidator = (f) => {
  const name = f.identifier("name");
  const label = f.text("label", 256);
  const placeholder = f.text("placeholder", 256);
  const { value } = f.raw;
  f.checkValue(value);
  return {
    type: "input", name, label, placeholder,
    value: value === undefined ? undefined : sanitizeSingle(String(value), 65536),
  };
};

const validateToggle: NodeValidator = (f) => ({
  type: "toggle",
  name: f.identifier("name"),
  label: f.required("label", 256),
  default_value: f.bool("default_value"),
});

function parseOption(raw: unknown, path: string, ctx: ValidationCtx): SelectOptionSpec | undefined {
  if (typeof raw === "string" && raw.length) {
    const value = sanitizeSingle(raw, 512);
    return { label: value, value };
  }
  if (isPlainObject(raw) && typeof raw.label === "string" && isScalar(raw.value)) {
    checkForbiddenKeys(raw, path, ctx);
    return { label: sanitizeSingle(raw.label, 512), value: sanitizeSingle(String(raw.value), 512) };
  }
  pushError(ctx, `${path}: must be a non-empty string or { label, value }`);
  return undefined;
}

const validateSelect: NodeValidator = (f) => {
  const name = f.identifier("name");
  const label = f.text("label", 256);
  const options = f.list("options", MAX_SELECT_OPTIONS, "options")
    ?.map((opt, i) => parseOption(opt, `${f.path}.options[${i}]`, f.ctx))
    .filter((opt) => opt !== undefined);
  return options ? { type: "select", name, label, options } : null;
};

const validateButton: NodeValidator = (f) => {
  const label = f.required("label", 256);
  const tone = f.tone("accent");
  const action = f.ctx.validateAction(f.raw.action, `${f.path}.action`, f.ctx);
  return action ? { type: "button", label, tone, action } : null;
};

const NODE_VALIDATORS: Record<string, NodeValidator> = {
  row: validateStack,
  column: validateStack,
  card: validateCard,
  kpi: validateKpi,
  text: validateText,
  markdown: validateMarkdown,
  diff: validateDiff,
  diff_files: validateDiffFiles,
  table: validateTable,
  input: validateInput,
  toggle: validateToggle,
  select: validateSelect,
  button: validateButton,
} satisfies Record<RexNode["type"], NodeValidator>;

function validateNode(raw: unknown, path: string, ctx: ValidationCtx, depth: number): RexNode | null {
  if (depth > MAX_TREE_DEPTH) {
    pushError(ctx, `${path}: node tree exceeds max nesting depth (${MAX_TREE_DEPTH})`);
    return null;
  }
  if (!consumeNodeQuota(ctx)) return null;
  if (!isPlainObject(raw)) {
    pushError(ctx, `${path}: node must be an object`);
    return null;
  }
  const fields = new Fields(raw, path, ctx);
  const { type } = raw;
  if (typeof type !== "string" || !type) {
    fields.error("type", "missing node type");
    return null;
  }
  if (!Object.hasOwn(NODE_VALIDATORS, type)) {
    fields.error("type", `unknown node type '${type}'`);
    return null;
  }
  return NODE_VALIDATORS[type](fields, depth);
}

export function validateNodeList(raw: unknown, path: string, ctx: ValidationCtx, depth: number): RexNode[] {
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
