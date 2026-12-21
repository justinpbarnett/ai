import path from "node:path";
import { CalcError, evaluateCalc, fmtUsd, interpolateTemplate } from "./actions.ts";
import { clampString, isSafeIdentifier, stripTerminalEscapes } from "./sanitize.ts";
import type { RexCanvasSpec, RexNode, Scalar, TableColumnSpec } from "./schema.ts";

export type Form = Record<string, Scalar>;
export type Selection = Record<string, number>;
export type NodeOf<T extends RexNode["type"]> = Extract<RexNode, { type: T }>;

const MAX_COLLECT_DEPTH = 32;
const MAX_COLLECT_NODES = 2000;

export function cleanSingle(raw: string): string {
  return stripTerminalEscapes(raw, { singleLine: true });
}

export function cleanMulti(raw: string): string {
  return stripTerminalEscapes(raw, { singleLine: false });
}

export function collectNodes(nodes: RexNode[] | undefined, out: RexNode[] = [], depth = 0): RexNode[] {
  if (!nodes || depth > MAX_COLLECT_DEPTH || out.length >= MAX_COLLECT_NODES) return out;
  for (const node of nodes) {
    if (out.length >= MAX_COLLECT_NODES) break;
    out.push(node);
    if (node.type === "row" || node.type === "column" || node.type === "card") {
      collectNodes(node.children, out, depth + 1);
    }
  }
  return out;
}

export function specNodes(spec: RexCanvasSpec) {
  const nodes = collectNodes(spec.body);
  for (const tab of spec.tabs ?? []) collectNodes(tab.body, nodes);
  return nodes;
}

export function collectSpecTables(spec: RexCanvasSpec) {
  return specNodes(spec).filter((node): node is NodeOf<"table"> => node.type === "table");
}

export function selectedRows(spec: RexCanvasSpec | null, selection: Selection) {
  const rows: Record<string, Form> = {};
  if (!spec) return rows;
  for (const table of collectSpecTables(spec)) {
    const idx = Math.min(selection[table.id] ?? 0, table.rows.length - 1);
    if (table.rows[idx]) rows[table.id] = table.rows[idx];
  }
  return rows;
}

export function activeControls(spec: RexCanvasSpec | null, tabIdx: number) {
  const tabs = spec?.tabs ?? [];
  const clampedTabIdx = tabs.length ? Math.min(tabIdx, tabs.length - 1) : 0;
  const activeTab = tabs[clampedTabIdx];
  const nodes = collectNodes([...(spec?.body ?? []), ...(activeTab?.body ?? [])]);
  const activeInputNames: string[] = [];
  const activeTableIds: string[] = [];
  const activeDiffFileNodes: NodeOf<"diff_files">[] = [];
  for (const node of nodes) {
    if (node.type === "input") activeInputNames.push(node.name);
    if (node.type === "table" && node.selectable !== false && node.rows.length) activeTableIds.push(node.id);
    if (node.type === "diff_files") activeDiffFileNodes.push(node);
  }
  const activeDiff = nodes.find((node): node is NodeOf<"diff"> => node.type === "diff");
  return { tabs, clampedTabIdx, activeTab, activeDiff, activeInputNames, activeTableIds, activeDiffFileNodes };
}

export function clipText(raw: string, maxLen: number): string {
  if (maxLen <= 0) return "";
  if (raw.length <= maxLen) return raw;
  return maxLen === 1 ? "…" : raw.slice(0, maxLen - 1) + "…";
}

export function formatCompactFilePath(filePath: string, maxChars: number): string {
  if (filePath.length <= maxChars) return filePath;
  const parts = filePath.split("/");
  const base = parts[parts.length - 1] ?? filePath;
  if (parts.length > 1) {
    const withTwo = parts.length >= 3 ? `…/${parts[parts.length - 2]}/${base}` : `…/${base}`;
    if (withTwo.length <= maxChars) return withTwo;
    const withOne = `…/${base}`;
    if (withOne.length <= maxChars) return withOne;
  }
  return maxChars <= 2 ? clipText(base, maxChars) : "…" + base.slice(-(maxChars - 1));
}

export function extractInlineDefaults(spec: RexCanvasSpec): Record<string, Scalar> {
  const defaults: Record<string, Scalar> = {};
  for (const [k, v] of Object.entries(spec.initial_form)) {
    if (isSafeIdentifier(k)) defaults[k] = v;
  }
  for (const node of specNodes(spec)) {
    if (node.type !== "input" && node.type !== "toggle" && node.type !== "select") continue;
    if (!isSafeIdentifier(node.name) || Object.hasOwn(defaults, node.name)) continue;
    if (node.type === "input" && node.value !== undefined) defaults[node.name] = node.value;
    if (node.type === "toggle") defaults[node.name] = node.default_value ?? false;
    if (node.type === "select" && node.options.length) defaults[node.name] = node.options[0]!.value;
  }
  return defaults;
}

export function mergeDefaults(current: Form, previous: Form, defaults: Form) {
  const merged: Form = {};
  for (const [key, value] of Object.entries(defaults)) {
    if (!isSafeIdentifier(key)) continue;
    const unchanged = Object.hasOwn(previous, key) && previous[key] === value;
    merged[key] = unchanged && Object.hasOwn(current, key) ? current[key]! : value;
  }
  return merged;
}

function formatNumber(value: number, format: NodeOf<"kpi">["format"], calculated: boolean) {
  if (!Number.isFinite(value)) return "0";
  if (format === "usd") return fmtUsd(value);
  if (format === "pct") return `${value.toFixed(1)}%`;
  if (!calculated) return String(value);
  if (format === "number") return new Intl.NumberFormat("en-US").format(value);
  const rounded = Math.abs(value - Math.round(value)) < 1e-6 ? Math.round(value) : Number(value.toFixed(2));
  return Math.abs(rounded) >= 1000 ? new Intl.NumberFormat("en-US").format(rounded) : String(rounded);
}

export function formatKpiValue(
  node: NodeOf<"kpi">,
  form: Record<string, Scalar>,
  selected: Record<string, Record<string, Scalar>>,
): { text: string; isError: boolean } {
  if (node.calc !== undefined) {
    try {
      const raw = evaluateCalc(node.calc, { form, selected });
      if (typeof raw === "string") {
        return { text: cleanSingle(raw), isError: false };
      }
      if (typeof raw === "boolean") {
        return { text: raw ? "YES" : "NO", isError: false };
      }
      return { text: formatNumber(raw, node.format, true), isError: false };
    } catch (err) {
      const msg = err instanceof CalcError ? err.message : String(err);
      return { text: cleanSingle(`ERR: ${msg}`), isError: true };
    }
  }
  if (node.value !== undefined) {
    if (typeof node.value === "number") {
      return { text: formatNumber(node.value, node.format, false), isError: false };
    }
    const val = node.interpolate === false ? node.value : interpolateTemplate(node.value, { form, selected });
    return { text: cleanSingle(val), isError: false };
  }
  return { text: "-", isError: false };
}

export function fitCell(raw: Scalar | undefined, width: number, align: "left" | "right" = "left"): string {
  const s = raw === undefined ? "" : cleanSingle(String(raw));
  if (width <= 0) return "";
  const clipped = clipText(s, width);
  return align === "right" ? clipped.padStart(width, " ") : clipped.padEnd(width, " ");
}

function fitFixedColumns(widths: number[], indices: number[], budget: number, minimum: number) {
  const desired = indices.reduce((sum, i) => sum + widths[i]!, 0);
  if (desired <= budget) return desired;
  let total = 0;
  for (const i of indices) {
    widths[i] = Math.max(minimum, Math.floor((widths[i]! / desired) * budget));
    total += widths[i]!;
  }
  for (let guard = 0; total > budget && guard < 100; guard++) {
    let widest = -1;
    let max = minimum;
    for (const i of indices) {
      if (widths[i]! > max) {
        widest = i;
        max = widths[i]!;
      }
    }
    if (widest < 0) break;
    widths[widest] -= 1;
    total--;
  }
  return total;
}

function expandColumns(widths: number[], indices: number[], total: number, extra: number) {
  let remaining = extra;
  for (const i of indices) {
    const share = Math.floor((extra * widths[i]!) / total);
    widths[i] += share;
    remaining -= share;
  }
  for (let i = 0; remaining > 0; i++, remaining--) {
    const index = indices[i % indices.length]!;
    widths[index] += 1;
  }
}

function fillColumns(widths: number[], natural: number[], indices: number[], remaining: number) {
  for (let guard = 0; remaining > 0 && guard < 200; guard++) {
    let totalDeficit = 0;
    let largest = 0;
    let best = -1;
    for (const i of indices) {
      const deficit = natural[i]! - widths[i]!;
      totalDeficit += deficit;
      if (deficit > largest) {
        largest = deficit;
        best = i;
      }
    }
    if (!totalDeficit) break;
    let added = 0;
    for (const i of indices) {
      const deficit = natural[i]! - widths[i]!;
      const grant = Math.min(deficit, Math.floor((remaining * deficit) / totalDeficit));
      widths[i] += grant;
      added += grant;
    }
    if (!added) {
      widths[best] += 1;
      added = 1;
    }
    remaining -= added;
  }
}

export function computeColumnWidths(
  cols: TableColumnSpec[],
  rows: Record<string, Scalar>[],
  selectable: boolean,
  availableWidth: number,
): number[] {
  const gaps = Math.max(0, cols.length - 1);
  const indicatorWidth = selectable ? 2 : 0;
  const rawUsable = Math.max(cols.length * 2, availableWidth - indicatorWidth - gaps);
  const minColWidth = Math.max(2, Math.min(4, Math.floor(rawUsable / Math.max(1, cols.length))));

  const natural = cols.map((col) => {
    if (col.width) return Math.max(minColWidth, col.width);
    let maxLen = cleanSingle(col.label).length;
    for (const row of rows.slice(0, 100)) {
      const len = cleanSingle(String(row[col.key] ?? "")).length;
      if (len > maxLen) maxLen = len;
    }
    return Math.max(minColWidth, maxLen);
  });

  const fixedIndices: number[] = [];
  const flexIndices: number[] = [];
  for (let i = 0; i < cols.length; i++) {
    if (cols[i]!.width !== undefined) fixedIndices.push(i);
    else flexIndices.push(i);
  }
  const widths = natural.slice();
  const reserved = flexIndices.length * minColWidth;
  const fixed = fitFixedColumns(widths, fixedIndices, Math.max(0, rawUsable - reserved), minColWidth);
  if (!flexIndices.length) return widths;
  const budget = Math.max(reserved, rawUsable - fixed);
  const total = flexIndices.reduce((sum, i) => sum + natural[i]!, 0);
  if (total <= budget) {
    expandColumns(widths, flexIndices, total, budget - total);
  } else {
    for (const i of flexIndices) widths[i] = minColWidth;
    fillColumns(widths, natural, flexIndices, budget - reserved);
  }
  return widths;
}

function isPullRequest(spec: RexCanvasSpec, nodes: RexNode[], tableIds: Set<string>, badge: string) {
  return (
    nodes.some((n) => n.type === "diff_files") ||
    tableIds.has("files") ||
    spec.tabs?.some((t) => t.id === "diff") ||
    ["OPEN", "MERGED", "VERIFIED", "DRAFT", "CLOSED", "LOCAL"].includes(badge)
  );
}

export function resolveCanvasView(spec: RexCanvasSpec | null): string {
  if (!spec) return "canvas";
  if (spec.view) return cleanSingle(spec.view);
  const allNodes = specNodes(spec);
  const tableIds = new Set(allNodes.filter((n): n is NodeOf<"table"> => n.type === "table").map((n) => n.id));
  const badge = spec.badge?.text?.toUpperCase() ?? "";
  if (isPullRequest(spec, allNodes, tableIds, badge)) return "pr";
  if (tableIds.has("findings") || badge === "AUDIT") return "audit";
  if (tableIds.has("options") || badge === "DECIDE") return "decide";
  if (tableIds.has("queue") || badge === "APPROVE") return "approve";
  if (tableIds.has("panes") || spec.title.toLowerCase().includes("fleet")) return "fleet";
  return "canvas";
}

export function resolveCanvasId(spec: RexCanvasSpec | null, specPath?: string, propCanvasId?: string): string {
  if (propCanvasId && cleanSingle(propCanvasId).trim()) {
    return clampString(cleanSingle(propCanvasId).trim(), 128);
  }
  if (spec?.canvas_id && cleanSingle(spec.canvas_id).trim()) {
    return clampString(cleanSingle(spec.canvas_id).trim(), 128);
  }
  if (specPath) {
    const base = path.basename(specPath, path.extname(specPath));
    const cleanBase = cleanSingle(base).trim();
    if (cleanBase) return clampString(cleanBase, 128);
  }
  if (spec?.title) {
    const slug = cleanSingle(spec.title)
      .toLowerCase()
      .replace(/[^a-z0-9_-]+/g, "-")
      .replace(/^-+|-+$/g, "");
    if (slug) return clampString(slug, 64);
  }
  return "default";
}

export function clampSelection(counts: Record<string, number>, prev: Selection = {}): Selection {
  const next: Selection = {};
  for (const [id, count] of Object.entries(counts)) {
    if (count > 0) next[id] = Math.min(Math.max(0, prev[id] ?? 0), count - 1);
  }
  return next;
}

export function tableCounts(spec: RexCanvasSpec) {
  const counts: Record<string, number> = {};
  for (const table of collectSpecTables(spec)) {
    if (table.rows.length) counts[table.id] = table.rows.length;
  }
  return counts;
}
