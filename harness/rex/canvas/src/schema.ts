import { CalcError, validateCalc } from "./calc.ts";
import { validateOpenUrlSpec } from "./url.ts";

export type Tone = "neutral" | "accent" | "success" | "warning" | "danger" | "info";
export type ThemeName = "pattern26" | "slate";
export type Scalar = string | number | boolean;

export type BusState = "working" | "done" | "blocked" | "error" | "info" | "steer";
export type BusPolicy = "steer" | "enqueue";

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
  | { type: "card"; title?: string; subtitle?: string; tone?: Tone; gap?: number; children: RexNode[] }
  | {
      type: "kpi";
      label: string;
      value?: string | number;
      delta?: string;
      tone?: Tone;
      calc?: string;
      format?: "usd" | "number" | "pct" | "text";
    }
  | { type: "text"; content: string; tone?: Tone; bold?: boolean; dim?: boolean }
  | { type: "markdown"; content: string; conceal?: boolean }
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
const SAFE_IDENT_RE = /^[A-Za-z0-9_-]+$/;
const FORBIDDEN_KEYS = new Set([
  "eval",
  "exec",
  "command",
  "cmd",
  "shell",
  "script",
  "code",
  "handler",
  "onClick",
  "__proto__",
  "constructor",
  "prototype",
]);

function isPlainObject(val: unknown): val is Record<string, unknown> {
  return typeof val === "object" && val !== null && !Array.isArray(val);
}

function isScalar(val: unknown): val is Scalar {
  if (typeof val === "string" || typeof val === "boolean") return true;
  return typeof val === "number" && Number.isFinite(val);
}

function checkForbiddenKeys(obj: Record<string, unknown>, path: string, errors: string[]): void {
  for (const key of Object.keys(obj)) {
    if (FORBIDDEN_KEYS.has(key)) {
      errors.push(`${path}.${key}: disallowed key '${key}'`);
    }
  }
}

function parseTone(raw: unknown, path: string, errors: string[], fallback?: Tone): Tone | undefined {
  if (raw === undefined) return fallback;
  if (typeof raw !== "string") {
    errors.push(`${path}: tone must be a string`);
    return fallback;
  }
  const mapped = TONE_MAP[raw.trim().toLowerCase()];
  if (!mapped) {
    errors.push(`${path}: unsupported tone '${raw}'`);
    return fallback;
  }
  return mapped;
}

function parseNonNegativeNum(raw: unknown, path: string, errors: string[]): number | undefined {
  if (raw === undefined) return undefined;
  if (typeof raw !== "number" || !Number.isFinite(raw) || raw < 0) {
    errors.push(`${path}: must be a non-negative finite number`);
    return undefined;
  }
  return raw;
}

function validateAction(raw: unknown, path: string, errors: string[]): RexAction | null {
  if (!isPlainObject(raw)) {
    errors.push(`${path}: action must be an object`);
    return null;
  }
  checkForbiddenKeys(raw, path, errors);
  const type = raw.type;
  if (typeof type !== "string" || !type) {
    errors.push(`${path}.type: missing action type`);
    return null;
  }

  switch (type) {
    case "reload":
      return { type: "reload" };

    case "open_url": {
      if (typeof raw.url !== "string" || !raw.url.trim()) {
        errors.push(`${path}.url: must be a non-empty string`);
        return null;
      }
      const urlCheck = validateOpenUrlSpec(raw.url);
      if (!urlCheck.ok) {
        errors.push(`${path}.url: ${urlCheck.error}`);
        return null;
      }
      return { type: "open_url", url: raw.url };
    }

    case "set_form": {
      if (!isPlainObject(raw.values) || Object.keys(raw.values).length === 0) {
        errors.push(`${path}.values: must be a non-empty object of scalar values`);
        return null;
      }
      const values: Record<string, Scalar> = {};
      for (const [k, v] of Object.entries(raw.values)) {
        if (!SAFE_IDENT_RE.test(k)) {
          errors.push(`${path}.values.${k}: invalid form field name`);
          continue;
        }
        if (!isScalar(v)) {
          errors.push(`${path}.values.${k}: value must be string, number, or boolean`);
          continue;
        }
        values[k] = v;
      }
      return { type: "set_form", values };
    }

    case "rex_bus": {
      if (typeof raw.summary !== "string" || !raw.summary.trim()) {
        errors.push(`${path}.summary: must be a non-empty string`);
      }
      const to = raw.to === undefined ? "chief" : raw.to;
      if (typeof to !== "string" || !to.trim()) {
        errors.push(`${path}.to: must be a non-empty string`);
      }
      const state = raw.state === undefined ? "info" : raw.state;
      if (typeof state !== "string" || !VALID_BUS_STATES.has(state as BusState)) {
        errors.push(`${path}.state: must be one of ${Array.from(VALID_BUS_STATES).join(", ")}`);
      }
      if (raw.body !== undefined && typeof raw.body !== "string") {
        errors.push(`${path}.body: must be a string`);
      }
      if (raw.task_id !== undefined && typeof raw.task_id !== "string") {
        errors.push(`${path}.task_id: must be a string`);
      }
      if (raw.needs_decision !== undefined && typeof raw.needs_decision !== "string") {
        errors.push(`${path}.needs_decision: must be a string`);
      }
      if (raw.artifacts !== undefined) {
        if (!Array.isArray(raw.artifacts) || raw.artifacts.some((a) => typeof a !== "string")) {
          errors.push(`${path}.artifacts: must be an array of strings`);
        }
      }
      if (raw.reply_to !== undefined && (typeof raw.reply_to !== "number" || !Number.isInteger(raw.reply_to) || raw.reply_to <= 0)) {
        errors.push(`${path}.reply_to: must be a positive integer`);
      }
      if (raw.policy !== undefined && (typeof raw.policy !== "string" || !VALID_BUS_POLICIES.has(raw.policy as BusPolicy))) {
        errors.push(`${path}.policy: must be 'steer' or 'enqueue'`);
      }
      return {
        type: "rex_bus",
        to: typeof to === "string" ? to.trim() : "chief",
        state: (typeof state === "string" && VALID_BUS_STATES.has(state as BusState) ? state : "info") as BusState,
        summary: typeof raw.summary === "string" ? raw.summary : "",
        body: typeof raw.body === "string" ? raw.body : undefined,
        task_id: typeof raw.task_id === "string" ? raw.task_id : undefined,
        needs_decision: typeof raw.needs_decision === "string" ? raw.needs_decision : undefined,
        artifacts: Array.isArray(raw.artifacts) ? raw.artifacts.filter((a): a is string => typeof a === "string") : undefined,
        reply_to: typeof raw.reply_to === "number" ? raw.reply_to : undefined,
        policy: raw.policy === "steer" || raw.policy === "enqueue" ? raw.policy : undefined,
      };
    }

    default:
      errors.push(`${path}.type: unsupported action '${type}' (allowed: rex_bus, open_url, set_form, reload)`);
      return null;
  }
}

function validateNode(raw: unknown, path: string, errors: string[]): RexNode | null {
  if (!isPlainObject(raw)) {
    errors.push(`${path}: node must be an object`);
    return null;
  }
  checkForbiddenKeys(raw, path, errors);

  const type = raw.type;
  if (typeof type !== "string" || !type) {
    errors.push(`${path}.type: missing node type`);
    return null;
  }

  switch (type) {
    case "row":
    case "column": {
      if (!Array.isArray(raw.children) || raw.children.length === 0) {
        errors.push(`${path}.children: must be a non-empty array`);
        return null;
      }
      const children: RexNode[] = [];
      raw.children.forEach((child, idx) => {
        const parsed = validateNode(child, `${path}.children[${idx}]`, errors);
        if (parsed) children.push(parsed);
      });
      const gap = parseNonNegativeNum(raw.gap, `${path}.gap`, errors);
      if (type === "row") {
        return { type: "row", gap, children };
      }
      let flex: number | undefined;
      if (raw.flex !== undefined) {
        if (typeof raw.flex !== "number" || !Number.isFinite(raw.flex) || raw.flex <= 0) {
          errors.push(`${path}.flex: must be a positive number`);
        } else {
          flex = raw.flex;
        }
      }
      return { type: "column", gap, flex, children };
    }

    case "card": {
      if (!Array.isArray(raw.children)) {
        errors.push(`${path}.children: must be an array`);
        return null;
      }
      if (raw.title !== undefined && typeof raw.title !== "string") {
        errors.push(`${path}.title: must be a string`);
      }
      if (raw.subtitle !== undefined && typeof raw.subtitle !== "string") {
        errors.push(`${path}.subtitle: must be a string`);
      }
      const tone = parseTone(raw.tone, `${path}.tone`, errors, "neutral");
      const gap = parseNonNegativeNum(raw.gap, `${path}.gap`, errors);
      const children: RexNode[] = [];
      raw.children.forEach((child, idx) => {
        const parsed = validateNode(child, `${path}.children[${idx}]`, errors);
        if (parsed) children.push(parsed);
      });
      return {
        type: "card",
        title: typeof raw.title === "string" ? raw.title : undefined,
        subtitle: typeof raw.subtitle === "string" ? raw.subtitle : undefined,
        tone,
        gap,
        children,
      };
    }

    case "kpi": {
      if (typeof raw.label !== "string" || !raw.label.trim()) {
        errors.push(`${path}.label: must be a non-empty string`);
      }
      const hasValue = raw.value !== undefined;
      const hasCalc = raw.calc !== undefined;
      if (!hasValue && !hasCalc) {
        errors.push(`${path}: kpi requires 'value' or 'calc'`);
      }
      if (hasValue && typeof raw.value !== "string" && (typeof raw.value !== "number" || !Number.isFinite(raw.value))) {
        errors.push(`${path}.value: must be a string or finite number`);
      }
      if (hasCalc) {
        if (typeof raw.calc !== "string" || !raw.calc.trim()) {
          errors.push(`${path}.calc: must be a non-empty expression string`);
        } else {
          try {
            validateCalc(raw.calc);
          } catch (err) {
            const msg = err instanceof CalcError ? err.message : String(err);
            errors.push(`${path}.calc: ${msg}`);
          }
        }
      }
      if (raw.delta !== undefined && typeof raw.delta !== "string") {
        errors.push(`${path}.delta: must be a string`);
      }
      if (raw.format !== undefined && (typeof raw.format !== "string" || !VALID_KPI_FORMATS.has(raw.format))) {
        errors.push(`${path}.format: must be usd, number, pct, or text`);
      }
      const tone = parseTone(raw.tone, `${path}.tone`, errors, "neutral");
      return {
        type: "kpi",
        label: typeof raw.label === "string" ? raw.label : "",
        value: typeof raw.value === "string" || typeof raw.value === "number" ? raw.value : undefined,
        delta: typeof raw.delta === "string" ? raw.delta : undefined,
        tone,
        calc: typeof raw.calc === "string" ? raw.calc : undefined,
        format:
          raw.format === "usd" || raw.format === "number" || raw.format === "pct" || raw.format === "text"
            ? raw.format
            : undefined,
      };
    }

    case "text": {
      if (typeof raw.content !== "string") {
        errors.push(`${path}.content: must be a string`);
      }
      if (raw.bold !== undefined && typeof raw.bold !== "boolean") {
        errors.push(`${path}.bold: must be a boolean`);
      }
      if (raw.dim !== undefined && typeof raw.dim !== "boolean") {
        errors.push(`${path}.dim: must be a boolean`);
      }
      const tone = parseTone(raw.tone, `${path}.tone`, errors);
      return {
        type: "text",
        content: typeof raw.content === "string" ? raw.content : "",
        tone,
        bold: typeof raw.bold === "boolean" ? raw.bold : undefined,
        dim: typeof raw.dim === "boolean" ? raw.dim : undefined,
      };
    }

    case "markdown": {
      if (typeof raw.content !== "string") {
        errors.push(`${path}.content: must be a string`);
      }
      if (raw.conceal !== undefined && typeof raw.conceal !== "boolean") {
        errors.push(`${path}.conceal: must be a boolean`);
      }
      return {
        type: "markdown",
        content: typeof raw.content === "string" ? raw.content : "",
        conceal: typeof raw.conceal === "boolean" ? raw.conceal : true,
      };
    }

    case "diff": {
      const diffText = raw.diff !== undefined ? raw.diff : raw.content;
      if (typeof diffText !== "string" || !diffText.trim()) {
        errors.push(`${path}.diff: must be a non-empty unified diff string`);
      }
      if (raw.title !== undefined && typeof raw.title !== "string") {
        errors.push(`${path}.title: must be a string`);
      }
      if (raw.filetype !== undefined && typeof raw.filetype !== "string") {
        errors.push(`${path}.filetype: must be a string`);
      }
      if (raw.view !== undefined && raw.view !== "unified" && raw.view !== "split") {
        errors.push(`${path}.view: must be 'unified' or 'split'`);
      }
      if (raw.show_line_numbers !== undefined && typeof raw.show_line_numbers !== "boolean") {
        errors.push(`${path}.show_line_numbers: must be a boolean`);
      }
      if (raw.filter_file !== undefined && typeof raw.filter_file !== "string") {
        errors.push(`${path}.filter_file: must be a string`);
      }
      return {
        type: "diff",
        diff: typeof diffText === "string" ? diffText : "",
        title: typeof raw.title === "string" ? raw.title : undefined,
        filetype: typeof raw.filetype === "string" ? raw.filetype : undefined,
        view: raw.view === "split" ? "split" : "unified",
        show_line_numbers: typeof raw.show_line_numbers === "boolean" ? raw.show_line_numbers : true,
        filter_file: typeof raw.filter_file === "string" ? raw.filter_file : undefined,
      };
    }

    case "diff_files": {
      if (raw.id !== undefined && (typeof raw.id !== "string" || !SAFE_IDENT_RE.test(raw.id))) {
        errors.push(`${path}.id: must be a safe non-empty identifier [A-Za-z0-9_-]+`);
      }
      if (raw.title !== undefined && typeof raw.title !== "string") {
        errors.push(`${path}.title: must be a string`);
      }
      if (raw.show_line_numbers !== undefined && typeof raw.show_line_numbers !== "boolean") {
        errors.push(`${path}.show_line_numbers: must be a boolean`);
      }
      if (raw.bind_form !== undefined && (typeof raw.bind_form !== "string" || !SAFE_IDENT_RE.test(raw.bind_form))) {
        errors.push(`${path}.bind_form: must be a safe non-empty identifier [A-Za-z0-9_-]+`);
      }
      const hasRawDiff = raw.diff !== undefined;
      if (hasRawDiff && (typeof raw.diff !== "string" || !raw.diff.trim())) {
        errors.push(`${path}.diff: must be a non-empty unified diff string`);
      }
      let files: DiffFileSpec[] | undefined;
      if (raw.files !== undefined) {
        if (!Array.isArray(raw.files) || raw.files.length === 0) {
          errors.push(`${path}.files: must be a non-empty array`);
        } else {
          files = [];
          raw.files.forEach((f, idx) => {
            const fPath = `${path}.files[${idx}]`;
            if (!isPlainObject(f)) {
              errors.push(`${fPath}: entry must be an object`);
              return;
            }
            checkForbiddenKeys(f, fPath, errors);
            if (typeof f.path !== "string" || !f.path.trim()) {
              errors.push(`${fPath}.path: must be a non-empty string`);
            }
            if (typeof f.diff !== "string") {
              errors.push(`${fPath}.diff: must be a string`);
            }
            if (f.status !== undefined && typeof f.status !== "string") {
              errors.push(`${fPath}.status: must be a string`);
            }
            if (f.filetype !== undefined && typeof f.filetype !== "string") {
              errors.push(`${fPath}.filetype: must be a string`);
            }
            const added =
              f.added !== undefined
                ? typeof f.added === "number" && Number.isInteger(f.added) && f.added >= 0
                  ? f.added
                  : (errors.push(`${fPath}.added: must be a non-negative integer`), undefined)
                : undefined;
            const removed =
              f.removed !== undefined
                ? typeof f.removed === "number" && Number.isInteger(f.removed) && f.removed >= 0
                  ? f.removed
                  : (errors.push(`${fPath}.removed: must be a non-negative integer`), undefined)
                : undefined;
            files!.push({
              path: typeof f.path === "string" ? f.path : "",
              diff: typeof f.diff === "string" ? f.diff : "",
              status: typeof f.status === "string" ? f.status : undefined,
              added,
              removed,
              filetype: typeof f.filetype === "string" ? f.filetype : undefined,
            });
          });
        }
      }
      if (!hasRawDiff && (!files || files.length === 0)) {
        errors.push(`${path}: diff_files requires 'diff' or non-empty 'files'`);
      }
      return {
        type: "diff_files",
        id: typeof raw.id === "string" ? raw.id : "diff_files",
        title: typeof raw.title === "string" ? raw.title : undefined,
        diff: typeof raw.diff === "string" ? raw.diff : undefined,
        files,
        show_line_numbers: typeof raw.show_line_numbers === "boolean" ? raw.show_line_numbers : true,
        bind_form: typeof raw.bind_form === "string" ? raw.bind_form : undefined,
      };
    }

    case "table": {
      if (typeof raw.id !== "string" || !SAFE_IDENT_RE.test(raw.id)) {
        errors.push(`${path}.id: must be a safe non-empty identifier [A-Za-z0-9_-]+`);
      }
      if (raw.title !== undefined && typeof raw.title !== "string") {
        errors.push(`${path}.title: must be a string`);
      }
      if (!Array.isArray(raw.columns) || raw.columns.length === 0) {
        errors.push(`${path}.columns: must be a non-empty array`);
        return null;
      }
      const columns: TableColumnSpec[] = [];
      raw.columns.forEach((col, idx) => {
        if (typeof col === "string" && col.trim()) {
          columns.push({ key: col, label: col });
        } else if (isPlainObject(col) && typeof col.key === "string" && col.key.trim()) {
          const width =
            col.width !== undefined
              ? typeof col.width === "number" && Number.isFinite(col.width) && col.width > 0
                ? Math.trunc(col.width)
                : (errors.push(`${path}.columns[${idx}].width: must be a positive integer`), undefined)
              : undefined;
          const align =
            col.align !== undefined
              ? col.align === "left" || col.align === "right"
                ? col.align
                : (errors.push(`${path}.columns[${idx}].align: must be 'left' or 'right'`), undefined)
              : undefined;
          const hideNarrow =
            col.hide_narrow !== undefined
              ? typeof col.hide_narrow === "boolean"
                ? col.hide_narrow
                : (errors.push(`${path}.columns[${idx}].hide_narrow: must be a boolean`), undefined)
              : undefined;
          columns.push({
            key: col.key,
            label: typeof col.label === "string" && col.label ? col.label : col.key,
            width,
            align,
            hide_narrow: hideNarrow,
          });
        } else {
          errors.push(`${path}.columns[${idx}]: must be a non-empty string or { key, label? }`);
        }
      });

      if (!Array.isArray(raw.rows)) {
        errors.push(`${path}.rows: must be an array`);
        return null;
      }
      const rows: Record<string, Scalar>[] = [];
      raw.rows.forEach((row, rIdx) => {
        if (Array.isArray(row)) {
          const obj: Record<string, Scalar> = {};
          columns.forEach((col, cIdx) => {
            const cell = row[cIdx];
            obj[col.key] = isScalar(cell) ? cell : cell === undefined ? "" : String(cell);
          });
          rows.push(obj);
        } else if (isPlainObject(row)) {
          checkForbiddenKeys(row, `${path}.rows[${rIdx}]`, errors);
          const obj: Record<string, Scalar> = {};
          for (const [k, v] of Object.entries(row)) {
            if (!isScalar(v)) {
              errors.push(`${path}.rows[${rIdx}].${k}: cell must be string, number, or boolean`);
            } else {
              obj[k] = v;
            }
          }
          rows.push(obj);
        } else {
          errors.push(`${path}.rows[${rIdx}]: row must be an object or array`);
        }
      });

      let maxRows: number | undefined;
      if (raw.max_rows !== undefined) {
        if (typeof raw.max_rows !== "number" || !Number.isInteger(raw.max_rows) || raw.max_rows <= 0) {
          errors.push(`${path}.max_rows: must be a positive integer`);
        } else {
          maxRows = raw.max_rows;
        }
      }
      if (raw.selectable !== undefined && typeof raw.selectable !== "boolean") {
        errors.push(`${path}.selectable: must be a boolean`);
      }

      return {
        type: "table",
        id: typeof raw.id === "string" ? raw.id : "table",
        title: typeof raw.title === "string" ? raw.title : undefined,
        columns,
        rows,
        max_rows: maxRows,
        selectable: typeof raw.selectable === "boolean" ? raw.selectable : true,
      };
    }

    case "input": {
      if (typeof raw.name !== "string" || !SAFE_IDENT_RE.test(raw.name)) {
        errors.push(`${path}.name: must be a safe non-empty identifier [A-Za-z0-9_-]+`);
      }
      if (raw.label !== undefined && typeof raw.label !== "string") {
        errors.push(`${path}.label: must be a string`);
      }
      if (raw.placeholder !== undefined && typeof raw.placeholder !== "string") {
        errors.push(`${path}.placeholder: must be a string`);
      }
      if (raw.value !== undefined && typeof raw.value !== "string" && typeof raw.value !== "number") {
        errors.push(`${path}.value: must be a string or number`);
      }
      return {
        type: "input",
        name: typeof raw.name === "string" ? raw.name : "",
        label: typeof raw.label === "string" ? raw.label : undefined,
        placeholder: typeof raw.placeholder === "string" ? raw.placeholder : undefined,
        value: raw.value !== undefined ? String(raw.value) : undefined,
      };
    }

    case "toggle": {
      if (typeof raw.name !== "string" || !SAFE_IDENT_RE.test(raw.name)) {
        errors.push(`${path}.name: must be a safe non-empty identifier [A-Za-z0-9_-]+`);
      }
      if (typeof raw.label !== "string" || !raw.label.trim()) {
        errors.push(`${path}.label: must be a non-empty string`);
      }
      if (raw.default_value !== undefined && typeof raw.default_value !== "boolean") {
        errors.push(`${path}.default_value: must be a boolean`);
      }
      return {
        type: "toggle",
        name: typeof raw.name === "string" ? raw.name : "",
        label: typeof raw.label === "string" ? raw.label : "",
        default_value: typeof raw.default_value === "boolean" ? raw.default_value : undefined,
      };
    }

    case "select": {
      if (typeof raw.name !== "string" || !SAFE_IDENT_RE.test(raw.name)) {
        errors.push(`${path}.name: must be a safe non-empty identifier [A-Za-z0-9_-]+`);
      }
      if (raw.label !== undefined && typeof raw.label !== "string") {
        errors.push(`${path}.label: must be a string`);
      }
      if (!Array.isArray(raw.options) || raw.options.length === 0) {
        errors.push(`${path}.options: must be a non-empty array`);
        return null;
      }
      const options: SelectOptionSpec[] = [];
      raw.options.forEach((opt, idx) => {
        if (typeof opt === "string" && opt.length > 0) {
          options.push({ label: opt, value: opt });
        } else if (isPlainObject(opt) && typeof opt.label === "string" && isScalar(opt.value)) {
          options.push({ label: opt.label, value: String(opt.value) });
        } else {
          errors.push(`${path}.options[${idx}]: must be a non-empty string or { label, value }`);
        }
      });
      return {
        type: "select",
        name: typeof raw.name === "string" ? raw.name : "",
        label: typeof raw.label === "string" ? raw.label : undefined,
        options,
      };
    }

    case "button": {
      if (typeof raw.label !== "string" || !raw.label.trim()) {
        errors.push(`${path}.label: must be a non-empty string`);
      }
      const tone = parseTone(raw.tone, `${path}.tone`, errors, "accent");
      const action = validateAction(raw.action, `${path}.action`, errors);
      if (!action) return null;
      return {
        type: "button",
        label: typeof raw.label === "string" ? raw.label : "",
        tone,
        action,
      };
    }

    default:
      errors.push(`${path}.type: unknown node type '${type}'`);
      return null;
  }
}

function validateNodeList(raw: unknown, path: string, errors: string[]): RexNode[] {
  if (!Array.isArray(raw)) {
    errors.push(`${path}: must be an array`);
    return [];
  }
  const nodes: RexNode[] = [];
  raw.forEach((item, idx) => {
    const parsed = validateNode(item, `${path}[${idx}]`, errors);
    if (parsed) nodes.push(parsed);
  });
  return nodes;
}

export function validateSpec(raw: unknown): SchemaValidationResult {
  const errors: string[] = [];
  if (!isPlainObject(raw)) {
    return { ok: false, errors: ["spec root must be a JSON object"] };
  }
  checkForbiddenKeys(raw, "spec", errors);

  if (typeof raw.title !== "string" || !raw.title.trim()) {
    errors.push("spec.title: must be a non-empty string");
  }
  if (raw.subtitle !== undefined && typeof raw.subtitle !== "string") {
    errors.push("spec.subtitle: must be a string");
  }
  if (raw.footer !== undefined && typeof raw.footer !== "string") {
    errors.push("spec.footer: must be a string");
  }

  let theme: ThemeName | undefined;
  if (raw.theme !== undefined) {
    if (typeof raw.theme !== "string") {
      errors.push("spec.theme: must be 'pattern26' or 'slate'");
    } else {
      const normalizedTheme = raw.theme.trim().toLowerCase();
      if (!VALID_THEMES.has(normalizedTheme as ThemeName)) {
        errors.push(`spec.theme: unsupported theme '${raw.theme}' (allowed: pattern26, slate)`);
      } else {
        theme = normalizedTheme as ThemeName;
      }
    }
  }

  let badge: BadgeSpec | undefined;
  if (raw.badge !== undefined) {
    if (typeof raw.badge === "string") {
      if (raw.badge.trim()) {
        badge = { text: raw.badge.trim(), tone: "accent" };
      }
    } else if (isPlainObject(raw.badge) && typeof raw.badge.text === "string" && raw.badge.text.trim()) {
      const tone = parseTone(raw.badge.tone, "spec.badge.tone", errors, "accent") ?? "accent";
      badge = { text: raw.badge.text.trim(), tone };
    } else {
      errors.push("spec.badge: must be a string or { text, tone? }");
    }
  }

  const initialForm: Record<string, Scalar> = {};
  if (raw.initial_form !== undefined) {
    if (!isPlainObject(raw.initial_form)) {
      errors.push("spec.initial_form: must be an object of scalar values");
    } else {
      for (const [k, v] of Object.entries(raw.initial_form)) {
        if (!SAFE_IDENT_RE.test(k)) {
          errors.push(`spec.initial_form.${k}: invalid field name`);
          continue;
        }
        if (!isScalar(v)) {
          errors.push(`spec.initial_form.${k}: value must be string, number, or boolean`);
          continue;
        }
        initialForm[k] = v;
      }
    }
  }

  const hasTabs = raw.tabs !== undefined;
  const hasBody = raw.body !== undefined;
  if (!hasTabs && !hasBody) {
    errors.push("spec: must define either 'tabs' (non-empty array) or 'body' (array of nodes)");
  }

  let tabs: RexTabSpec[] | undefined;
  if (hasTabs) {
    if (!Array.isArray(raw.tabs) || raw.tabs.length === 0) {
      errors.push("spec.tabs: must be a non-empty array");
    } else {
      tabs = [];
      raw.tabs.forEach((t, idx) => {
        const tPath = `spec.tabs[${idx}]`;
        if (!isPlainObject(t)) {
          errors.push(`${tPath}: tab must be an object`);
          return;
        }
        checkForbiddenKeys(t, tPath, errors);
        if (typeof t.label !== "string" || !t.label.trim()) {
          errors.push(`${tPath}.label: must be a non-empty string`);
        }
        if (t.id !== undefined && (typeof t.id !== "string" || !SAFE_IDENT_RE.test(t.id))) {
          errors.push(`${tPath}.id: must be a safe identifier [A-Za-z0-9_-]+`);
        }
        if (t.badge !== undefined && typeof t.badge !== "string") {
          errors.push(`${tPath}.badge: must be a string`);
        }
        const body = validateNodeList(t.body, `${tPath}.body`, errors);
        if (body.length === 0) {
          errors.push(`${tPath}.body: tab body must contain at least one node`);
        }
        tabs!.push({
          id: typeof t.id === "string" ? t.id : `tab-${idx + 1}`,
          label: typeof t.label === "string" ? t.label : `Tab ${idx + 1}`,
          badge: typeof t.badge === "string" ? t.badge : undefined,
          body,
        });
      });
    }
  }

  let body: RexNode[] | undefined;
  if (hasBody) {
    body = validateNodeList(raw.body, "spec.body", errors);
    if (!hasTabs && body.length === 0) {
      errors.push("spec.body: must contain at least one node when tabs is omitted");
    }
  }

  if (errors.length > 0) {
    return { ok: false, errors };
  }

  return {
    ok: true,
    spec: {
      title: String(raw.title).trim(),
      subtitle: typeof raw.subtitle === "string" ? raw.subtitle : undefined,
      badge,
      ...(theme ? { theme } : {}),
      footer: typeof raw.footer === "string" ? raw.footer : undefined,
      initial_form: initialForm,
      tabs,
      body,
    },
  };
}

export function parseAndValidateSpec(jsonText: string): SchemaValidationResult {
  let parsed: unknown;
  try {
    parsed = JSON.parse(jsonText);
  } catch (err) {
    const msg = err instanceof Error ? err.message : String(err);
    return { ok: false, errors: [`Invalid JSON: ${msg}`] };
  }
  return validateSpec(parsed);
}
