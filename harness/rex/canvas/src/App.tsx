import { existsSync, statSync, watch, type FSWatcher } from "node:fs";
import path from "node:path";
import { SyntaxStyle, TextAttributes, type KeyEvent, type ScrollBoxRenderable } from "@opentui/core";
import { useKeyboard, useRenderer, useTerminalDimensions } from "@opentui/react";
import React, { useCallback, useEffect, useMemo, useRef, useState } from "react";
import {
  CalcError,
  evaluateCalc,
  executeAction,
  flushPinnedComments,
  fmtUsd,
  interpolateTemplate,
  type ActionCallbacks,
  type ActionFeedback,
  type PinnedComment,
  type PinnedCommentBatchPayload,
  type SpawnFn,
  type TasksRuntime,
} from "./actions.ts";
import {
  MAX_SPEC_BYTES,
  clampString,
  isSafeIdentifier,
  readBoundedUtf8File,
  stripTerminalEscapes,
} from "./sanitize.ts";
import {
  parseAndValidateSpec,
  type DiffFileSpec,
  type RexCanvasSpec,
  type RexNode,
  type Scalar,
  type TableColumnSpec,
  type Tone,
} from "./schema.ts";
import { TasksView } from "./TasksView.tsx";
import { getMarkdownSyntaxStyles, getTheme, TASKS_THEME, toneStyle } from "./theme.ts";

const MAX_DIFF_RENDER_LINES = 1200;
const SCROLL_STEP_LINES = 3;
const MAX_COLLECT_DEPTH = 32;
const MAX_COLLECT_NODES = 2000;

function cleanSingle(raw: string): string {
  return stripTerminalEscapes(raw, { singleLine: true });
}

function cleanMulti(raw: string): string {
  return stripTerminalEscapes(raw, { singleLine: false });
}

export interface AppProps {
  specPath?: string;
  initialSpec?: RexCanvasSpec;
  onQuit?: () => void;
  spawnFn?: SpawnFn;
  tasks?: TasksRuntime;
  pollIntervalMs?: number;
  watch?: boolean;
  watchDebounceMs?: number;
  canvasId?: string;
  noBus?: boolean;
  commentsOutPath?: string;
  onFlushComments?: (payload: PinnedCommentBatchPayload) => void | Promise<void>;
}

interface TableCollection {
  id: string;
  rows: Record<string, Scalar>[];
}

function collectNodes(
  nodes: RexNode[] | undefined,
  out: RexNode[] = [],
  depth = 0
): RexNode[] {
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

function collectSpecTables(spec: RexCanvasSpec): TableCollection[] {
  const allNodes: RexNode[] = [];
  collectNodes(spec.body, allNodes);
  for (const tab of spec.tabs ?? []) {
    collectNodes(tab.body, allNodes);
  }
  const tables: TableCollection[] = [];
  for (const node of allNodes) {
    if (node.type === "table") {
      tables.push({ id: node.id, rows: node.rows });
    }
  }
  return tables;
}

function collectActiveInputNames(nodes: RexNode[]): string[] {
  return collectNodes(nodes)
    .filter((n): n is Extract<RexNode, { type: "input" }> => n.type === "input")
    .map((n) => n.name);
}

function collectActiveSelectableTableIds(nodes: RexNode[]): string[] {
  return collectNodes(nodes)
    .filter((n): n is Extract<RexNode, { type: "table" }> => n.type === "table" && n.selectable !== false && n.rows.length > 0)
    .map((n) => n.id);
}

function collectActiveDiffFilesNodes(nodes: RexNode[]): Array<Extract<RexNode, { type: "diff_files" }>> {
  return collectNodes(nodes).filter((n): n is Extract<RexNode, { type: "diff_files" }> => n.type === "diff_files");
}

function clipText(raw: string, maxLen: number): string {
  if (maxLen <= 0) return "";
  if (raw.length <= maxLen) return raw;
  return maxLen === 1 ? "…" : raw.slice(0, maxLen - 1) + "…";
}

function formatCompactFilePath(filePath: string, maxChars: number): string {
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

function extractInlineDefaults(spec: RexCanvasSpec): Record<string, Scalar> {
  const defaults: Record<string, Scalar> = {};
  for (const [k, v] of Object.entries(spec.initial_form)) {
    if (isSafeIdentifier(k)) defaults[k] = v;
  }
  const allNodes: RexNode[] = [];
  collectNodes(spec.body, allNodes);
  for (const tab of spec.tabs ?? []) {
    collectNodes(tab.body, allNodes);
  }
  for (const node of allNodes) {
    if (node.type === "input" && isSafeIdentifier(node.name) && node.value !== undefined && !Object.hasOwn(defaults, node.name)) {
      defaults[node.name] = node.value;
    } else if (node.type === "toggle" && isSafeIdentifier(node.name) && !Object.hasOwn(defaults, node.name)) {
      defaults[node.name] = node.default_value ?? false;
    } else if (
      node.type === "select" &&
      isSafeIdentifier(node.name) &&
      !Object.hasOwn(defaults, node.name) &&
      node.options.length > 0
    ) {
      defaults[node.name] = node.options[0]!.value;
    }
  }
  return defaults;
}

function formatKpiValue(
  node: Extract<RexNode, { type: "kpi" }>,
  form: Record<string, Scalar>,
  selected: Record<string, Record<string, Scalar>>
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
      if (!Number.isFinite(raw)) {
        return { text: "0", isError: false };
      }
      if (node.format === "usd") {
        return { text: fmtUsd(raw), isError: false };
      }
      if (node.format === "pct") {
        return { text: `${raw.toFixed(1)}%`, isError: false };
      }
      if (node.format === "number") {
        return { text: new Intl.NumberFormat("en-US").format(raw), isError: false };
      }
      const rounded = Math.abs(raw - Math.round(raw)) < 1e-6 ? Math.round(raw) : Number(raw.toFixed(2));
      return {
        text: Math.abs(rounded) >= 1000 ? new Intl.NumberFormat("en-US").format(rounded) : String(rounded),
        isError: false,
      };
    } catch (err) {
      const msg = err instanceof CalcError ? err.message : String(err);
      return { text: cleanSingle(`ERR: ${msg}`), isError: true };
    }
  }
  if (node.value !== undefined) {
    if (typeof node.value === "number") {
      if (!Number.isFinite(node.value)) return { text: "0", isError: false };
      if (node.format === "usd") return { text: fmtUsd(node.value), isError: false };
      if (node.format === "pct") return { text: `${node.value.toFixed(1)}%`, isError: false };
      return { text: String(node.value), isError: false };
    }
    const val = node.interpolate === false ? node.value : interpolateTemplate(node.value, { form, selected });
    return { text: cleanSingle(val), isError: false };
  }
  return { text: "-", isError: false };
}

function fitCell(raw: Scalar | undefined, width: number, align: "left" | "right" = "left"): string {
  const s = raw === undefined ? "" : cleanSingle(String(raw));
  if (width <= 0) return "";
  const clipped = s.length > width ? (width === 1 ? "…" : s.slice(0, width - 1) + "…") : s;
  return align === "right" ? clipped.padStart(width, " ") : clipped.padEnd(width, " ");
}

function computeColumnWidths(
  cols: TableColumnSpec[],
  rows: Record<string, Scalar>[],
  selectable: boolean,
  availableWidth: number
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

  if (flexIndices.length === 0) {
    let totalDesired = 0;
    for (const w of natural) totalDesired += w;
    if (totalDesired <= rawUsable) {
      return natural;
    }
    const widths = natural.map((d) => Math.max(minColWidth, Math.floor((d / totalDesired) * rawUsable)));
    let sum = 0;
    for (const w of widths) sum += w;
    let guard = 0;
    while (sum > rawUsable && guard < 100) {
      let widestIdx = -1;
      let widestVal = minColWidth;
      for (let i = 0; i < widths.length; i++) {
        if (widths[i]! > widestVal) {
          widestVal = widths[i]!;
          widestIdx = i;
        }
      }
      if (widestIdx < 0) break;
      widths[widestIdx] = widths[widestIdx]! - 1;
      sum--;
      guard++;
    }
    return widths;
  }

  const widths = new Array<number>(cols.length).fill(minColWidth);
  const flexReserved = flexIndices.length * minColWidth;
  const maxFixedBudget = Math.max(0, rawUsable - flexReserved);

  let fixedTotal = 0;
  for (const idx of fixedIndices) {
    widths[idx] = natural[idx]!;
    fixedTotal += widths[idx]!;
  }
  if (fixedTotal > maxFixedBudget && fixedIndices.length > 0) {
    let shrunkSum = 0;
    for (const idx of fixedIndices) {
      const scaled = Math.max(minColWidth, Math.floor((natural[idx]! / fixedTotal) * maxFixedBudget));
      widths[idx] = scaled;
      shrunkSum += scaled;
    }
    let guard = 0;
    while (shrunkSum > maxFixedBudget && guard < 100) {
      let widestIdx = -1;
      let widestVal = minColWidth;
      for (const idx of fixedIndices) {
        if (widths[idx]! > widestVal) {
          widestVal = widths[idx]!;
          widestIdx = idx;
        }
      }
      if (widestIdx < 0) break;
      widths[widestIdx] = widths[widestIdx]! - 1;
      shrunkSum--;
      guard++;
    }
    fixedTotal = shrunkSum;
  }

  const flexBudget = Math.max(flexReserved, rawUsable - fixedTotal);
  let naturalFlexTotal = 0;
  for (const idx of flexIndices) naturalFlexTotal += natural[idx]!;

  if (naturalFlexTotal <= flexBudget) {
    for (const idx of flexIndices) widths[idx] = natural[idx]!;
    const extra = flexBudget - naturalFlexTotal;
    if (extra > 0) {
      let distributed = 0;
      for (const idx of flexIndices) {
        const share = Math.floor((extra * natural[idx]!) / Math.max(1, naturalFlexTotal));
        widths[idx] = widths[idx]! + share;
        distributed += share;
      }
      let rem = extra - distributed;
      let cursor = 0;
      while (rem > 0) {
        const idx = flexIndices[cursor % flexIndices.length]!;
        widths[idx] = widths[idx]! + 1;
        rem--;
        cursor++;
      }
    }
    return widths;
  }

  let remaining = flexBudget - flexReserved;
  let guard = 0;
  while (remaining > 0 && guard < 200) {
    let totalDeficit = 0;
    for (const idx of flexIndices) {
      const def = natural[idx]! - widths[idx]!;
      if (def > 0) totalDeficit += def;
    }
    if (totalDeficit === 0) break;

    let addedThisRound = 0;
    for (const idx of flexIndices) {
      const def = natural[idx]! - widths[idx]!;
      if (def <= 0) continue;
      const grant = Math.min(def, Math.floor((remaining * def) / totalDeficit));
      if (grant > 0) {
        widths[idx] = widths[idx]! + grant;
        addedThisRound += grant;
      }
    }
    remaining -= addedThisRound;
    if (addedThisRound === 0) {
      let bestIdx = -1;
      let bestDef = 0;
      for (const idx of flexIndices) {
        const def = natural[idx]! - widths[idx]!;
        if (def > bestDef) {
          bestDef = def;
          bestIdx = idx;
        }
      }
      if (bestIdx < 0) break;
      widths[bestIdx] = widths[bestIdx]! + 1;
      remaining--;
    }
    guard++;
  }
  return widths;
}

interface ParsedDiffLine {
  kind: "meta" | "hunk" | "add" | "del" | "ctx";
  oldLn: string;
  newLn: string;
  text: string;
}

const HUNK_HEADER_RE = /^@@\s+-(\d+)(?:,(\d+))?\s+\+(\d+)(?:,(\d+))?\s+@@(.*)$/;

function parseUnifiedDiffLines(raw: string): { lines: ParsedDiffLine[]; added: number; removed: number } {
  const out: ParsedDiffLine[] = [];
  let oldLine = 0;
  let newLine = 0;
  let oldRem = 0;
  let newRem = 0;
  let inHunk = false;
  let added = 0;
  let removed = 0;

  for (const rawLine of cleanMulti(raw).split("\n")) {
    const line = rawLine;
    const activeHunkCounts = inHunk && (oldRem > 0 || newRem > 0);

    if (line.startsWith("diff --git")) {
      inHunk = false;
      oldRem = 0;
      newRem = 0;
      out.push({ kind: "meta", oldLn: "", newLn: "", text: line });
      continue;
    }

    if (
      !activeHunkCounts &&
      (line.startsWith("index ") ||
        line.startsWith("--- ") ||
        line.startsWith("+++ ") ||
        line.startsWith("new file mode") ||
        line.startsWith("deleted file mode") ||
        line.startsWith("Binary files "))
    ) {
      inHunk = false;
      out.push({ kind: "meta", oldLn: "", newLn: "", text: line });
      continue;
    }

    const hunkMatch = HUNK_HEADER_RE.exec(line);
    if (hunkMatch) {
      inHunk = true;
      oldLine = Number(hunkMatch[1]);
      oldRem = hunkMatch[2] !== undefined ? Number(hunkMatch[2]) : 1;
      newLine = Number(hunkMatch[3]);
      newRem = hunkMatch[4] !== undefined ? Number(hunkMatch[4]) : 1;
      out.push({ kind: "hunk", oldLn: "@@", newLn: "@@", text: line });
      continue;
    }

    if (line.startsWith("@@")) {
      inHunk = true;
      oldRem = 0;
      newRem = 0;
      out.push({ kind: "hunk", oldLn: "@@", newLn: "@@", text: line });
      continue;
    }

    if (line.startsWith("\\ No newline at end of file")) {
      out.push({ kind: "meta", oldLn: "", newLn: "", text: line });
      continue;
    }

    if (line.startsWith("+")) {
      added++;
      if (newRem > 0) newRem--;
      out.push({
        kind: "add",
        oldLn: "",
        newLn: inHunk ? String(newLine++) : "",
        text: line,
      });
      continue;
    }

    if (line.startsWith("-")) {
      removed++;
      if (oldRem > 0) oldRem--;
      out.push({
        kind: "del",
        oldLn: inHunk ? String(oldLine++) : "",
        newLn: "",
        text: line,
      });
      continue;
    }

    if (line === "" && out.length > 0 && !inHunk) continue;
    if (oldRem > 0) oldRem--;
    if (newRem > 0) newRem--;
    out.push({
      kind: "ctx",
      oldLn: inHunk ? String(oldLine++) : "",
      newLn: inHunk ? String(newLine++) : "",
      text: line,
    });
  }

  return { lines: out, added, removed };
}

function resolveDiffHunkLocation(filePath: string, rawDiff: string, estimatedDiffLine: number): string {
  const parsed = parseUnifiedDiffLines(rawDiff);
  const hunks: Array<{ lineIdx: number; header: string; newStart: string }> = [];
  for (let i = 0; i < parsed.lines.length; i++) {
    const ln = parsed.lines[i]!;
    if (ln.kind === "hunk") {
      const m = HUNK_HEADER_RE.exec(ln.text);
      hunks.push({ lineIdx: i, header: ln.text, newStart: m?.[3] ?? "" });
    }
  }
  if (hunks.length === 0) return filePath;
  let chosen = hunks[0]!;
  for (const hunk of hunks) {
    if (hunk.lineIdx <= Math.max(0, estimatedDiffLine)) {
      chosen = hunk;
    } else {
      break;
    }
  }
  const cleanHeader = clipText(cleanSingle(chosen.header), 48);
  return chosen.newStart ? `${filePath}:${chosen.newStart} (${cleanHeader})` : `${filePath} (${cleanHeader})`;
}

function resolveCanvasView(spec: RexCanvasSpec | null): string {
  if (!spec) return "canvas";
  if (spec.view) return cleanSingle(spec.view);
  const allNodes: RexNode[] = [];
  collectNodes(spec.body, allNodes);
  for (const tab of spec.tabs ?? []) {
    collectNodes(tab.body, allNodes);
  }
  const tableIds = new Set(
    allNodes.filter((n): n is Extract<RexNode, { type: "table" }> => n.type === "table").map((n) => n.id)
  );
  const hasDiffFiles = allNodes.some((n) => n.type === "diff_files");
  const tabIds = new Set((spec.tabs ?? []).map((t) => t.id));
  const badge = spec.badge?.text?.toUpperCase() ?? "";

  if (hasDiffFiles || tableIds.has("files") || tabIds.has("diff") || ["OPEN", "MERGED", "VERIFIED", "DRAFT", "CLOSED", "LOCAL"].includes(badge)) {
    return "pr";
  }
  if (tableIds.has("findings") || badge === "AUDIT") return "audit";
  if (tableIds.has("options") || badge === "DECIDE") return "decide";
  if (tableIds.has("queue") || badge === "APPROVE") return "approve";
  if (tableIds.has("panes") || spec.title.toLowerCase().includes("fleet")) return "fleet";
  return "canvas";
}

function resolveCanvasId(spec: RexCanvasSpec | null, specPath?: string, propCanvasId?: string): string {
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

interface NormalizedDiffFile {
  path: string;
  diff: string;
  status?: string;
  added: number;
  removed: number;
  filetype?: string;
}

function extractDiffHeaderPath(line: string, prefix: string): string {
  const rest = cleanSingle(line.slice(prefix.length)).trim().split("\t")[0] ?? "";
  if (!rest || rest === "/dev/null") return "";
  if (rest.startsWith("a/") || rest.startsWith("b/")) return rest.slice(2);
  return rest;
}

function splitUnifiedDiffByFile(raw: string): NormalizedDiffFile[] {
  const normalized = cleanMulti(raw);
  if (!normalized.trim()) return [];

  const blocks: Array<{ lines: string[]; gitPath: string; oldPath: string; newPath: string; sawContent: boolean }> = [];
  let current: { lines: string[]; gitPath: string; oldPath: string; newPath: string; sawContent: boolean } | null = null;
  let oldRem = 0;
  let newRem = 0;

  const flush = () => {
    if (current && current.lines.length > 0) {
      blocks.push(current);
    }
    current = null;
    oldRem = 0;
    newRem = 0;
  };

  for (const line of normalized.split("\n")) {
    if (line.startsWith("diff --git ")) {
      flush();
      const parts = line.slice("diff --git ".length).trim().split(/\s+/);
      const bPart = parts[1] ?? parts[0] ?? "";
      const rawGitPath = bPart.startsWith("b/") || bPart.startsWith("a/") ? bPart.slice(2) : bPart;
      const gitPath = cleanSingle(rawGitPath);
      current = { lines: [line], gitPath, oldPath: "", newPath: "", sawContent: false };
      continue;
    }

    const inActiveHunk = oldRem > 0 || newRem > 0;

    if (!inActiveHunk && line.startsWith("--- ")) {
      if (current && current.sawContent) {
        flush();
      }
      if (!current) {
        current = { lines: [], gitPath: "", oldPath: "", newPath: "", sawContent: false };
      }
      current.oldPath = extractDiffHeaderPath(line, "--- ");
      current.lines.push(line);
      continue;
    }

    if (!current) {
      current = { lines: [], gitPath: "", oldPath: "", newPath: "", sawContent: false };
    }

    if (!inActiveHunk && line.startsWith("+++ ")) {
      current.newPath = extractDiffHeaderPath(line, "+++ ");
      current.lines.push(line);
      continue;
    }

    const hunkMatch = HUNK_HEADER_RE.exec(line);
    if (hunkMatch) {
      oldRem = hunkMatch[2] !== undefined ? Number(hunkMatch[2]) : 1;
      newRem = hunkMatch[4] !== undefined ? Number(hunkMatch[4]) : 1;
      current.sawContent = true;
      current.lines.push(line);
      continue;
    }

    if (line.startsWith("\\ No newline at end of file")) {
      current.lines.push(line);
      continue;
    }

    if (inActiveHunk) {
      if (line.startsWith("-")) {
        if (oldRem > 0) oldRem--;
      } else if (line.startsWith("+")) {
        if (newRem > 0) newRem--;
      } else {
        if (oldRem > 0) oldRem--;
        if (newRem > 0) newRem--;
      }
    } else if (line.startsWith("@@") || line.startsWith("+") || line.startsWith("-")) {
      current.sawContent = true;
    }
    current.lines.push(line);
  }
  flush();

  if (blocks.length === 0) {
    const parsed = parseUnifiedDiffLines(normalized);
    return [{ path: "patch.diff", diff: normalized, added: parsed.added, removed: parsed.removed }];
  }

  return blocks.map((blk, idx) => {
    const chunk = blk.lines.join("\n").trimEnd();
    const parsed = parseUnifiedDiffLines(chunk);
    const filePath = cleanSingle(blk.newPath || blk.oldPath || blk.gitPath || `file-${idx + 1}.diff`);
    return {
      path: filePath,
      diff: chunk,
      added: parsed.added,
      removed: parsed.removed,
    };
  });
}

function normalizeDiffFiles(node: Extract<RexNode, { type: "diff_files" }>): NormalizedDiffFile[] {
  if (node.files && node.files.length > 0) {
    return node.files.map((f: DiffFileSpec) => {
      const cleanDiff = cleanMulti(f.diff);
      const parsed = parseUnifiedDiffLines(cleanDiff);
      return {
        path: cleanSingle(f.path),
        diff: cleanDiff,
        status: f.status ? cleanSingle(f.status) : undefined,
        added: f.added ?? parsed.added,
        removed: f.removed ?? parsed.removed,
        filetype: f.filetype ? cleanSingle(f.filetype) : undefined,
      };
    });
  }
  return splitUnifiedDiffByFile(node.diff ?? "");
}

function resolveDiffFileSelectedIdx(
  node: Extract<RexNode, { type: "diff_files" }>,
  selectedDiffFileById: Record<string, number>,
  form: Record<string, Scalar>,
  files: NormalizedDiffFile[]
): number {
  const diffId = node.id ?? "diff_files";
  let selectedIdx = Math.min(Math.max(0, selectedDiffFileById[diffId] ?? 0), Math.max(0, files.length - 1));
  if (node.bind_form) {
    const boundVal = cleanSingle(String(form[node.bind_form] ?? "")).trim();
    const boundIdx = files.findIndex((f) => f.path === boundVal);
    if (boundIdx >= 0) selectedIdx = boundIdx;
  }
  return selectedIdx;
}

interface TableBoxConfig {
  key: string;
  title?: string;
  columns: TableColumnSpec[];
  rows: Record<string, Scalar>[];
  selectedIdx: number;
  maxRows?: number;
  selectable: boolean;
  innerWidth: number;
  onSelectRow: (absIdx: number) => void;
  formatCell?: (col: TableColumnSpec, raw: Scalar | undefined, colWidth: number) => string;
}

function collectSpecDiffFileCounts(spec: RexCanvasSpec): Record<string, number> {
  const allNodes: RexNode[] = [];
  collectNodes(spec.body, allNodes);
  for (const tab of spec.tabs ?? []) {
    collectNodes(tab.body, allNodes);
  }
  const counts: Record<string, number> = {};
  for (const node of allNodes) {
    if (node.type === "diff_files") {
      counts[node.id ?? "diff_files"] = normalizeDiffFiles(node).length;
    }
  }
  return counts;
}

function actionBadgeIcon(actionType: string): string {
  switch (actionType) {
    case "rex_bus":
      return "⚡";
    case "open_url":
      return "↗";
    case "set_form":
      return "◈";
    case "reload":
      return "↺";
    default:
      return "•";
  }
}

export function RexCanvasApp({
  specPath,
  initialSpec,
  onQuit,
  spawnFn,
  tasks,
  pollIntervalMs = 250,
  watch: watchEnabled = true,
  watchDebounceMs,
  canvasId,
  noBus = false,
  commentsOutPath,
  onFlushComments,
}: AppProps) {
  const renderer = useRenderer();
  const { width: rawTermWidth, height: rawTermHeight } = useTerminalDimensions();
  const termWidth = Math.max(12, rawTermWidth || 80);
  const termHeight = Math.max(6, rawTermHeight || 24);
  const isNarrow = termWidth < 62;
  const isCompact = termWidth < 50;
  const isTiny = termWidth < 28 || termHeight < 12;

  const [spec, setSpec] = useState<RexCanvasSpec | null>(() => initialSpec ?? null);
  const [specErrors, setSpecErrors] = useState<string[] | null>(null);
  const [reloadCount, setReloadCount] = useState<number>(0);
  const [lastReloadMs, setLastReloadMs] = useState<number>(0);
  const [activeTabIdx, setActiveTabIdx] = useState<number>(0);
  const [focusedInput, setFocusedInput] = useState<string | null>(null);

  const [form, setForm] = useState<Record<string, Scalar>>(() =>
    initialSpec ? extractInlineDefaults(initialSpec) : {}
  );
  const prevDefaultsRef = useRef<Record<string, Scalar>>(
    initialSpec ? extractInlineDefaults(initialSpec) : {}
  );

  const [selectedRowByTable, setSelectedRowByTable] = useState<Record<string, number>>(() => {
    if (!initialSpec) return {};
    const init: Record<string, number> = {};
    for (const tbl of collectSpecTables(initialSpec)) {
      if (tbl.rows.length > 0) init[tbl.id] = 0;
    }
    return init;
  });

  const [selectedDiffFileById, setSelectedDiffFileById] = useState<Record<string, number>>(() => {
    if (!initialSpec) return {};
    const init: Record<string, number> = {};
    for (const [id, count] of Object.entries(collectSpecDiffFileCounts(initialSpec))) {
      if (count > 0) init[id] = 0;
    }
    return init;
  });

  const [toast, setToast] = useState<{ tone: Tone; message: string } | null>(null);
  const toastTimerRef = useRef<ReturnType<typeof setTimeout> | null>(null);
  const lastStatSigRef = useRef<string>("");
  const scrollBoxRef = useRef<ScrollBoxRenderable | null>(null);
  const [pinnedComments, setPinnedComments] = useState<PinnedComment[]>([]);
  const [commentComposer, setCommentComposer] = useState<{ target: string; location: string } | null>(null);
  const [commentDraft, setCommentDraft] = useState<string>("");
  const commentComposerRef = useRef<{ target: string; location: string } | null>(null);
  const commentDraftRef = useRef<string>("");
  const flushingCommentsRef = useRef<boolean>(false);
  const isTasks = spec?.view === "tasks";
  const theme = isTasks && spec?.theme !== "pattern26" ? TASKS_THEME : getTheme(spec?.theme);

  useEffect(() => {
    if (renderer && typeof renderer.setBackgroundColor === "function") {
      try {
        renderer.setBackgroundColor(theme.bgRoot);
      } catch {
        // Ignore when renderer does not support runtime background updates
      }
    }
  }, [renderer, theme.bgRoot]);

  const showToast = useCallback((tone: Tone, message: string) => {
    setToast({ tone, message: cleanSingle(message) });
    if (toastTimerRef.current) clearTimeout(toastTimerRef.current);
    toastTimerRef.current = setTimeout(() => {
      setToast(null);
    }, 5000);
  }, []);

  useEffect(() => {
    return () => {
      if (toastTimerRef.current) clearTimeout(toastTimerRef.current);
    };
  }, []);

  const markdownStyle = useMemo(() => {
    const owner = renderer?.nativeScene;
    if (!owner) return null;
    try {
      return SyntaxStyle.fromStyles(getMarkdownSyntaxStyles(theme), owner);
    } catch {
      return null;
    }
  }, [renderer?.nativeScene, theme]);

  const applyNewSpec = useCallback((nextSpec: RexCanvasSpec, elapsedMs: number) => {
    const nextDefaults = extractInlineDefaults(nextSpec);
    const prevDefaults = prevDefaultsRef.current;

    setSpec(nextSpec);
    setSpecErrors(null);
    setLastReloadMs(Math.max(1, Math.round(elapsedMs)));
    setReloadCount((c) => c + 1);

    setForm((current) => {
      const merged: Record<string, Scalar> = {};
      for (const [k, defVal] of Object.entries(nextDefaults)) {
        if (!isSafeIdentifier(k)) continue;
        const hadPrev = Object.hasOwn(prevDefaults, k);
        const hadCurrent = Object.hasOwn(current, k);
        if (!hadPrev || !hadCurrent || prevDefaults[k] !== defVal) {
          merged[k] = defVal;
        } else {
          merged[k] = current[k]!;
        }
      }
      // Keep user-edited keys that still exist in current
      for (const [k, v] of Object.entries(current)) {
        if (isSafeIdentifier(k) && !Object.hasOwn(merged, k) && Object.hasOwn(nextDefaults, k)) {
          merged[k] = v;
        }
      }
      return merged;
    });
    prevDefaultsRef.current = nextDefaults;

    const tables = collectSpecTables(nextSpec);
    setSelectedRowByTable((prev) => {
      const next: Record<string, number> = {};
      for (const tbl of tables) {
        if (tbl.rows.length === 0) continue;
        const oldIdx = prev[tbl.id] ?? 0;
        next[tbl.id] = Math.min(Math.max(0, oldIdx), tbl.rows.length - 1);
      }
      return next;
    });

    const diffCounts = collectSpecDiffFileCounts(nextSpec);
    setSelectedDiffFileById((prev) => {
      const next: Record<string, number> = {};
      for (const [id, count] of Object.entries(diffCounts)) {
        if (count <= 0) continue;
        const oldIdx = prev[id] ?? 0;
        next[id] = Math.min(Math.max(0, oldIdx), count - 1);
      }
      return next;
    });

    if (nextSpec.tabs && nextSpec.tabs.length > 0) {
      setActiveTabIdx((idx) => Math.min(idx, nextSpec.tabs!.length - 1));
    } else {
      setActiveTabIdx(0);
    }
  }, []);

  const loadFromDisk = useCallback(
    (forceToast = false) => {
      if (!specPath) return;
      const t0 = performance.now();
      try {
        if (!existsSync(specPath)) {
          setSpecErrors([`Spec file not found: ${cleanSingle(specPath)}`]);
          return;
        }
        const file = readBoundedUtf8File(specPath, MAX_SPEC_BYTES);
        lastStatSigRef.current = `${file.ino}:${file.mtimeMs}:${file.size}`;
        const result = parseAndValidateSpec(file.text);
        const elapsed = performance.now() - t0;
        if (!result.ok) {
          setSpecErrors(result.errors);
          return;
        }
        applyNewSpec(result.spec, elapsed);
        if (forceToast) {
          showToast("info", `Reloaded spec (${Math.max(1, Math.round(elapsed))}ms)`);
        }
      } catch (err) {
        const msg = cleanSingle(err instanceof Error ? err.message : String(err));
        setSpecErrors([`Failed reading spec: ${msg}`]);
      }
    },
    [specPath, applyNewSpec, showToast]
  );

  useEffect(() => {
    if (!specPath) return;
    loadFromDisk(false);
    if (!watchEnabled) return;

    const effectiveDebounceMs = watchDebounceMs ?? (pollIntervalMs < 150 ? Math.min(5, pollIntervalMs) : 150);
    let debounceTimer: ReturnType<typeof setTimeout> | null = null;
    const scheduleReload = () => {
      if (debounceTimer) clearTimeout(debounceTimer);
      debounceTimer = setTimeout(() => {
        debounceTimer = null;
        loadFromDisk(false);
      }, effectiveDebounceMs);
    };

    const dir = path.dirname(specPath);
    const base = path.basename(specPath);
    let watcher: FSWatcher | null = null;
    try {
      if (existsSync(dir)) {
        watcher = watch(dir, (_eventType, filename) => {
          if (!filename || String(filename) === base) {
            scheduleReload();
          }
        });
      }
    } catch {
      // Fallback polling timer handles environments where fs.watch is unavailable
    }

    const timer = setInterval(() => {
      try {
        if (!existsSync(specPath)) return;
        const st = statSync(specPath);
        const sig = `${st.ino}:${st.mtimeMs}:${st.size}`;
        if (sig !== lastStatSigRef.current && !debounceTimer) {
          loadFromDisk(false);
        }
      } catch {
        // Ignore transient stat race during atomic rename
      }
    }, pollIntervalMs);

    return () => {
      if (debounceTimer) clearTimeout(debounceTimer);
      clearInterval(timer);
      watcher?.close();
    };
  }, [specPath, pollIntervalMs, watchEnabled, watchDebounceMs, loadFromDisk]);

  const selectedContext = useMemo(() => {
    const map: Record<string, Record<string, Scalar>> = {};
    if (!spec) return map;
    for (const tbl of collectSpecTables(spec)) {
      if (tbl.rows.length === 0) continue;
      const idx = Math.min(selectedRowByTable[tbl.id] ?? 0, tbl.rows.length - 1);
      const row = tbl.rows[idx];
      if (row) map[tbl.id] = row;
    }
    return map;
  }, [spec, selectedRowByTable]);

  const tabs = spec?.tabs ?? [];
  const clampedTabIdx = tabs.length > 0 ? Math.min(activeTabIdx, tabs.length - 1) : 0;
  const activeTab = tabs.length > 0 ? tabs[clampedTabIdx] : undefined;

  const activeNodes = useMemo(() => {
    if (!spec) return [];
    const nodes: RexNode[] = [];
    if (spec.body) nodes.push(...spec.body);
    if (activeTab) nodes.push(...activeTab.body);
    return nodes;
  }, [spec, activeTab]);

  const activeInputNames = useMemo(() => collectActiveInputNames(activeNodes), [activeNodes]);
  const activeTableIds = useMemo(() => collectActiveSelectableTableIds(activeNodes), [activeNodes]);
  const activeDiffFileNodes = useMemo(() => collectActiveDiffFilesNodes(activeNodes), [activeNodes]);

  const scrollLines = useCallback((deltaLines: number) => {
    scrollBoxRef.current?.scrollBy(deltaLines, "absolute");
  }, []);

  const scrollHalfPage = useCallback(
    (direction: -1 | 1) => {
      const sb = scrollBoxRef.current;
      if (!sb) return;
      const vpHeight = sb.viewport?.height ?? termHeight;
      const half = Math.max(1, Math.floor(vpHeight / 2));
      sb.scrollBy(direction * half, "absolute");
    },
    [termHeight]
  );

  const resetScrollTop = useCallback(() => {
    scrollBoxRef.current?.scrollTo(0);
  }, []);

  const switchToTab = useCallback(
    (nextIdx: number) => {
      if (tabs.length === 0) return;
      const normalized = ((nextIdx % tabs.length) + tabs.length) % tabs.length;
      setFocusedInput(null);
      if (normalized !== clampedTabIdx) {
        setActiveTabIdx(normalized);
        resetScrollTop();
      }
    },
    [tabs.length, clampedTabIdx, resetScrollTop]
  );

  const selectDiffFile = useCallback(
    (node: Extract<RexNode, { type: "diff_files" }>, nextIdx: number) => {
      const files = normalizeDiffFiles(node);
      if (files.length === 0) return;
      const clamped = ((nextIdx % files.length) + files.length) % files.length;
      const diffId = node.id ?? "diff_files";
      setSelectedDiffFileById((prev) => ({ ...prev, [diffId]: clamped }));
      if (node.bind_form && isSafeIdentifier(node.bind_form)) {
        const nextPath = files[clamped]?.path;
        if (nextPath) {
          setForm((prev) => ({ ...prev, [node.bind_form!]: cleanSingle(nextPath) }));
        }
      }
      resetScrollTop();
    },
    [resetScrollTop]
  );

  const handleAction = useCallback(
    async (action: Extract<RexNode, { type: "button" }>["action"]) => {
      const callbacks: ActionCallbacks = {
        setFormValues: (values) => {
          setForm((prev) => {
            const next = { ...prev };
            for (const [k, v] of Object.entries(values)) {
              if (isSafeIdentifier(k)) next[k] = v;
            }
            return next;
          });
        },
        reloadSpec: () => {
          loadFromDisk(true);
        },
        spawn: spawnFn,
      };
      if (action.type === "rex_bus") {
        showToast("info", `Sending to ${cleanSingle(action.to)}...`);
      }
      const res: ActionFeedback = await executeAction(
        action,
        { form, selected: selectedContext },
        callbacks
      );
      showToast(res.tone, res.message);
    },
    [form, selectedContext, loadFromDisk, spawnFn, showToast]
  );

  const resolveFocusedCommentTarget = useCallback((): { target: string; location: string } => {
    const scrollTop = scrollBoxRef.current?.scrollTop ?? 0;

    if (activeDiffFileNodes.length > 0) {
      const diffNode = activeDiffFileNodes[0]!;
      const files = normalizeDiffFiles(diffNode);
      if (files.length > 0) {
        const idx = resolveDiffFileSelectedIdx(diffNode, selectedDiffFileById, form, files);
        const file = files[idx] ?? files[0]!;
        const tableLines = Math.min(diffNode.max_rows ?? 14, files.length) + 4;
        const estDiffLine = Math.max(0, scrollTop - tableLines);
        return {
          target: cleanSingle(file.path),
          location: resolveDiffHunkLocation(cleanSingle(file.path), file.diff, estDiffLine),
        };
      }
    }

    const rowLocation = (tableId: string, row: Record<string, Scalar> | undefined): { target: string; location: string } => {
      if (tableId === "findings") {
        const t = cleanSingle(String(row?.id ?? row?.title ?? "finding"));
        const rawLoc = row?.loc || (row?.file && row?.line ? `${row.file}:${row.line}` : row?.file) || t;
        return { target: t, location: cleanSingle(String(rawLoc)) };
      }
      if (tableId === "options") {
        const t = cleanSingle(String(row?.id ?? row?.label ?? "option"));
        const loc = row?.label ? `${t} (${String(row.label)})` : t;
        return { target: t, location: cleanSingle(loc) };
      }
      if (tableId === "files") {
        const t = cleanSingle(String(row?.path ?? row?.file ?? "file"));
        const loc = row?.delta ? `${t} (${String(row.delta)})` : t;
        return { target: t, location: cleanSingle(loc) };
      }
      const t = cleanSingle(String(row?.id ?? row?.path ?? row?.file ?? row?.window ?? row?.label ?? row?.title ?? tableId));
      const rowIdx = (selectedRowByTable[tableId] ?? 0) + 1;
      const loc = row?.loc ?? row?.path ?? row?.block_id ?? `${tableId}#${rowIdx}`;
      return { target: t, location: cleanSingle(String(loc)) };
    };

    if (activeTableIds.length > 0) {
      const tableId = activeTableIds[0]!;
      return rowLocation(tableId, selectedContext[tableId]);
    }

    const activeDiffNode = collectNodes(activeNodes).find(
      (n): n is Extract<RexNode, { type: "diff" }> => n.type === "diff"
    );
    if (activeDiffNode) {
      let diffText = activeDiffNode.diff;
      let targetName = activeDiffNode.title ?? "diff";
      if (activeDiffNode.filter_file) {
        const filterTarget = cleanSingle(
          interpolateTemplate(activeDiffNode.filter_file, { form, selected: selectedContext })
        ).trim();
        if (filterTarget) {
          const parts = splitUnifiedDiffByFile(activeDiffNode.diff);
          const matched =
            parts.find((f) => f.path === filterTarget) ??
            parts.find((f) => f.path.endsWith(filterTarget) || filterTarget.endsWith(f.path));
          if (matched) {
            diffText = matched.diff;
            targetName = matched.path;
          } else {
            targetName = filterTarget;
          }
        }
      }
      const cleanName = cleanSingle(targetName) || "diff";
      return {
        target: cleanName,
        location: resolveDiffHunkLocation(cleanName, diffText, scrollTop),
      };
    }

    if (selectedContext.findings) return rowLocation("findings", selectedContext.findings);
    if (selectedContext.files) return rowLocation("files", selectedContext.files);
    if (selectedContext.options) return rowLocation("options", selectedContext.options);
    const firstCtxKey = Object.keys(selectedContext)[0];
    if (firstCtxKey) return rowLocation(firstCtxKey, selectedContext[firstCtxKey]);

    return {
      target: cleanSingle(activeTab?.id ?? spec?.canvas_id ?? "canvas"),
      location: cleanSingle(activeTab?.label ?? spec?.title ?? "canvas"),
    };
  }, [
    activeDiffFileNodes,
    activeNodes,
    activeTab,
    activeTableIds,
    form,
    selectedContext,
    selectedDiffFileById,
    selectedRowByTable,
    spec,
  ]);

  const openCommentComposer = useCallback(() => {
    const resolved = resolveFocusedCommentTarget();
    setFocusedInput(null);
    commentComposerRef.current = resolved;
    commentDraftRef.current = "";
    setCommentDraft("");
    setCommentComposer(resolved);
  }, [resolveFocusedCommentTarget]);

  const cancelCommentComposer = useCallback(() => {
    commentComposerRef.current = null;
    commentDraftRef.current = "";
    setCommentComposer(null);
    setCommentDraft("");
    showToast("info", "Comment cancelled");
  }, [showToast]);

  const commitPinnedComment = useCallback(() => {
    const targetCtx = commentComposerRef.current;
    if (!targetCtx) return;
    const rawText = commentDraftRef.current;
    commentComposerRef.current = null;
    commentDraftRef.current = "";
    setCommentComposer(null);
    setCommentDraft("");

    const cleanText = clampString(cleanSingle(rawText), 2048).trim();
    if (!cleanText) {
      showToast("info", "Empty comment discarded");
      return;
    }

    const nextComment: PinnedComment = {
      target: cleanSingle(targetCtx.target) || "item",
      location: cleanSingle(targetCtx.location) || "canvas",
      text: cleanText,
    };
    const nextCount = pinnedComments.length + 1;
    setPinnedComments((prev) => [...prev, nextComment]);
    showToast(
      "success",
      `Pinned on ${nextComment.target} [${nextCount} comment${nextCount === 1 ? "" : "s"}]`
    );
  }, [pinnedComments.length, showToast]);

  const handleFlushPinnedComments = useCallback(async () => {
    if (flushingCommentsRef.current) return;
    if (pinnedComments.length === 0) {
      showToast("info", "No pinned comments to send (press c to comment)");
      return;
    }
    const batch = [...pinnedComments];
    flushingCommentsRef.current = true;
    const to = spec?.comments_to ?? "chief";
    if (!noBus) {
      showToast("info", `Sending ${batch.length} comment${batch.length === 1 ? "" : "s"} to ${cleanSingle(to)}...`);
    }
    try {
      const payload: PinnedCommentBatchPayload = {
        canvas_id: resolveCanvasId(spec, specPath, canvasId),
        view: resolveCanvasView(spec),
        comments: batch,
      };
      const res = await flushPinnedComments(payload, {
        to,
        noBus,
        commentsOutPath,
        spawn: spawnFn,
        onFlushComments,
      });
      if (res.ok) {
        setPinnedComments((prev) => prev.slice(batch.length));
      }
      showToast(res.tone, res.message);
    } finally {
      flushingCommentsRef.current = false;
    }
  }, [canvasId, commentsOutPath, noBus, onFlushComments, pinnedComments, showToast, spawnFn, spec, specPath]);

  const quitApp = useCallback(() => {
    if (onQuit) {
      onQuit();
      return;
    }
    try {
      renderer.destroy();
    } catch {
      // Ignore already-destroyed renderer
    }
    process.exit(0);
  }, [onQuit, renderer]);

  useKeyboard((key: KeyEvent) => {
    if (key.eventType === "release") return;

    if (isTasks) {
      if (!key.ctrl && !key.meta && key.name === "q") quitApp();
      if (!tasks?.live && key.name === "r") loadFromDisk(true);
      return;
    }
    if (commentComposerRef.current !== null) {
      if (key.name === "escape") {
        cancelCommentComposer();
        return;
      }
      if (key.name === "return" || key.name === "enter") {
        commitPinnedComment();
        return;
      }
      return;
    }

    if (focusedInput !== null) {
      if (key.name === "escape" || key.name === "return" || key.name === "enter") {
        setFocusedInput(null);
        return;
      }
      if (key.name === "tab") {
        const idx = activeInputNames.indexOf(focusedInput);
        if (idx >= 0 && activeInputNames.length > 1) {
          const nextIdx = key.shift
            ? (idx - 1 + activeInputNames.length) % activeInputNames.length
            : (idx + 1) % activeInputNames.length;
          setFocusedInput(activeInputNames[nextIdx] ?? null);
        } else {
          setFocusedInput(null);
        }
      }
      return;
    }

    if (key.meta || key.option) return;
    if (key.ctrl) {
      if (key.name === "d") {
        scrollHalfPage(1);
      } else if (key.name === "u") {
        scrollHalfPage(-1);
      }
      return;
    }

    if (key.name === "q") {
      quitApp();
      return;
    }
    if (key.name === "r") {
      loadFromDisk(true);
      return;
    }
    if (key.name === "c" && !key.shift && spec !== null) {
      openCommentComposer();
      return;
    }
    if ((key.name === "s" && key.shift) || key.sequence === "S") {
      void handleFlushPinnedComments();
      return;
    }

    if (tabs.length > 0) {
      const num = Number(key.name);
      if (Number.isInteger(num) && num >= 1 && num <= Math.min(9, tabs.length)) {
        switchToTab(num - 1);
        return;
      }
      if (key.name === "left" || key.name === "[") {
        switchToTab(clampedTabIdx - 1);
        return;
      }
      if (key.name === "right" || key.name === "]") {
        switchToTab(clampedTabIdx + 1);
        return;
      }
    }

    if (key.name === "j") {
      scrollLines(SCROLL_STEP_LINES);
      return;
    }
    if (key.name === "k") {
      scrollLines(-SCROLL_STEP_LINES);
      return;
    }
    if (key.name === "pagedown" || key.name === "kppagedown") {
      scrollHalfPage(1);
      return;
    }
    if (key.name === "pageup" || key.name === "kppageup") {
      scrollHalfPage(-1);
      return;
    }
    if (key.name === "home") {
      resetScrollTop();
      return;
    }
    if (key.name === "end") {
      const sb = scrollBoxRef.current;
      if (sb) sb.scrollTo(Math.max(0, sb.scrollHeight));
      return;
    }

    const stepDiffFile = (delta: number) => {
      if (activeDiffFileNodes.length === 0) return;
      const target = activeDiffFileNodes[0]!;
      const files = normalizeDiffFiles(target);
      if (files.length <= 1) return;
      const curIdx = resolveDiffFileSelectedIdx(target, selectedDiffFileById, form, files);
      selectDiffFile(target, curIdx + delta);
    };

    if (key.name === "n" || key.name === "." || key.name === "p" || key.name === ",") {
      if (activeDiffFileNodes.length > 0) {
        stepDiffFile(key.name === "p" || key.name === "," ? -1 : 1);
      }
      return;
    }

    if (key.name === "up" || key.name === "down") {
      const delta = key.name === "up" ? -1 : 1;
      if (activeTableIds.length > 0) {
        const tableId = activeTableIds[0]!;
        const tbl = spec ? collectSpecTables(spec).find((t) => t.id === tableId) : undefined;
        if (tbl && tbl.rows.length > 0) {
          setSelectedRowByTable((prev) => {
            const cur = prev[tableId] ?? 0;
            const next = (cur + delta + tbl.rows.length) % tbl.rows.length;
            return { ...prev, [tableId]: next };
          });
        }
        return;
      }
      if (activeDiffFileNodes.length > 0) {
        stepDiffFile(delta);
        return;
      }
      scrollLines(delta);
    }
  });

  const renderDiffBox = (
    key: string,
    rawDiff: string,
    title: string | undefined,
    showLineNumbers: boolean,
    innerWidth: number,
    compactMeta: boolean
  ): React.ReactNode => {
    const parsed = parseUnifiedDiffLines(rawDiff);
    const hasNonMeta = parsed.lines.some((ln) => ln.kind !== "meta");
    const filteredLines =
      compactMeta && hasNonMeta
        ? parsed.lines.filter(
            (ln) =>
              ln.kind !== "meta" ||
              ln.text.startsWith("new file mode") ||
              ln.text.startsWith("deleted file mode") ||
              ln.text.startsWith("Binary files")
          )
        : parsed.lines;
    const truncatedCount = Math.max(0, filteredLines.length - MAX_DIFF_RENDER_LINES);
    const visibleLines = truncatedCount > 0 ? filteredLines.slice(0, MAX_DIFF_RENDER_LINES) : filteredLines;
    const maxTitleLen = Math.max(4, innerWidth - 6);
    const cleanTitle = title ? cleanSingle(title) : undefined;
    const rawTitle = cleanTitle
      ? `${cleanTitle} (+${parsed.added}/-${parsed.removed})`
      : `Diff (+${parsed.added}/-${parsed.removed})`;
    const titleLabel = ` ${clipText(rawTitle, maxTitleLen)} `;
    return (
      <box
        key={key}
        border
        borderStyle={theme.borderStyle}
        borderColor={theme.borderSubtle}
        backgroundColor={theme.bgPanel}
        title={titleLabel}
        titleColor={theme.diffTitleFg}
        paddingX={1}
        flexDirection="column"
        flexShrink={0}
        width="100%"
      >
        {visibleLines.length === 0 ? (
          <text fg={theme.textMuted} wrapMode="word">
            (no textual diff lines)
          </text>
        ) : (
          <>
            {visibleLines.map((ln, idx) => {
              const fg =
                ln.kind === "add"
                  ? theme.diffAddedFg
                  : ln.kind === "del"
                    ? theme.diffRemovedFg
                    : ln.kind === "hunk"
                      ? theme.diffHunkFg
                      : ln.kind === "meta"
                        ? theme.diffMetaFg
                        : theme.diffContextFg;
              const bg =
                ln.kind === "add"
                  ? theme.diffAddedBg
                  : ln.kind === "del"
                    ? theme.diffRemovedBg
                    : ln.kind === "hunk"
                      ? theme.diffHunkBg
                      : ln.kind === "meta"
                        ? theme.diffMetaBg
                        : theme.bgPanel;
              const showNums =
                showLineNumbers && !isTiny && ln.kind !== "meta" && !(isNarrow && ln.kind === "hunk");
              const prefix = showNums
                ? isNarrow
                  ? `${(ln.newLn || ln.oldLn).padStart(3, " ")}│`
                  : `${ln.oldLn.padStart(3, " ")} ${ln.newLn.padStart(3, " ")} │ `
                : "";
              return (
                <box key={`${key}.d${idx}`} backgroundColor={bg} width="100%">
                  <text
                    fg={fg}
                    attributes={ln.kind === "hunk" || ln.kind === "meta" ? TextAttributes.BOLD : 0}
                    wrapMode="char"
                  >
                    {prefix}
                    {ln.text}
                  </text>
                </box>
              );
            })}
            {truncatedCount > 0 ? (
              <text fg={theme.textMuted} wrapMode="word">
                {`… (${truncatedCount} more diff lines truncated)`}
              </text>
            ) : null}
          </>
        )}
      </box>
    );
  };

  const renderTableBox = ({
    key,
    title,
    columns,
    rows,
    selectedIdx,
    maxRows,
    selectable,
    innerWidth,
    onSelectRow,
    formatCell,
  }: TableBoxConfig): React.ReactNode => {
    const visibleCols = isNarrow ? columns.filter((c) => !c.hide_narrow) : columns;
    const activeCols = visibleCols.length > 0 ? visibleCols : columns;
    const tableInnerWidth = Math.max(6, innerWidth - 4);
    const widths = computeColumnWidths(activeCols, rows, selectable, tableInnerWidth);
    const clampedIdx = Math.min(Math.max(0, selectedIdx), Math.max(0, rows.length - 1));
    const effectiveMaxRows = maxRows ?? rows.length;
    const rowOffset = rows.length > effectiveMaxRows ? Math.max(0, clampedIdx - effectiveMaxRows + 1) : 0;
    const visibleRows = rows.slice(rowOffset, rowOffset + effectiveMaxRows);
    const maxLineChars = Math.max(4, tableInnerWidth - (selectable ? 2 : 0));
    const headerLine = clipText(
      activeCols.map((col, idx) => fitCell(col.label, widths[idx]!, col.align)).join(" "),
      maxLineChars
    );
    const tableTitle = title ? ` ${clipText(cleanSingle(title), Math.max(4, innerWidth - 6))} ` : undefined;

    return (
      <box
        key={key}
        border
        borderStyle={theme.borderStyle}
        borderColor={theme.borderSubtle}
        backgroundColor={theme.bgPanel}
        title={tableTitle}
        titleColor={theme.textBright}
        paddingX={1}
        flexDirection="column"
        flexShrink={0}
        width="100%"
      >
        <box backgroundColor={theme.bgElevated} width="100%">
          <text fg={theme.textSecondary} attributes={TextAttributes.BOLD} selectable={false} wrapMode="none" truncate>
            {selectable ? "  " : ""}
            {headerLine}
          </text>
        </box>
        {visibleRows.length === 0 ? (
          <text fg={theme.textMuted} selectable={false}>(empty)</text>
        ) : (
          visibleRows.map((row, rIdx) => {
            const absIdx = rowOffset + rIdx;
            const isSelected = selectable && absIdx === clampedIdx;
            const rowText = clipText(
              activeCols
                .map((col, cIdx) => {
                  const colW = widths[cIdx]!;
                  const rawCell = row[col.key];
                  return formatCell ? formatCell(col, rawCell, colW) : fitCell(rawCell, colW, col.align);
                })
                .join(" "),
              maxLineChars
            );
            const rowBg = isSelected
              ? theme.bgRowSelected
              : rIdx % 2 === 1
                ? theme.bgRowAlt
                : theme.bgPanel;
            return (
              <box
                key={`${key}.row${absIdx}`}
                backgroundColor={rowBg}
                width="100%"
                onMouseDown={(e) => {
                  e.stopPropagation();
                  setFocusedInput(null);
                  if (selectable) {
                    onSelectRow(absIdx);
                  }
                }}
              >
                <text
                  fg={isSelected ? toneStyle("accent", theme).fg : theme.textPrimary}
                  attributes={isSelected ? TextAttributes.BOLD : 0}
                  selectable={false}
                  wrapMode="none"
                  truncate
                >
                  {selectable ? (isSelected ? "▸ " : "  ") : ""}
                  {rowText}
                </text>
              </box>
            );
          })
        )}
        {rows.length > effectiveMaxRows ? (
          <text fg={theme.textMuted} selectable={false} wrapMode="none" truncate>
            {`  ${rowOffset + 1}-${rowOffset + visibleRows.length} of ${rows.length} · ↑↓`}
          </text>
        ) : null}
      </box>
    );
  };

  const renderNode = (node: RexNode, key: string, innerWidth: number): React.ReactNode => {
    switch (node.type) {
      case "row": {
        const allKpis = node.children.every((c) => c.type === "kpi");
        const allButtons = node.children.every((c) => c.type === "button");
        const gap = node.gap ?? 1;
        const stackVertically = (isNarrow && !(allKpis || allButtons)) || innerWidth < 26;

        if (stackVertically || (allKpis && isNarrow && innerWidth < 34)) {
          return (
            <box key={key} flexDirection="column" flexShrink={0} gap={gap} width="100%">
              {node.children.map((child, idx) => renderNode(child, `${key}.r${idx}`, innerWidth))}
            </box>
          );
        }

        if (allKpis && isNarrow) {
          const kpiBasis = Math.max(12, Math.floor((innerWidth - gap) / 2));
          return (
            <box
              key={key}
              flexDirection="row"
              flexWrap="wrap"
              flexShrink={0}
              gap={gap}
              width="100%"
            >
              {node.children.map((child, idx) => (
                <box
                  key={`${key}.w${idx}`}
                  flexGrow={1}
                  flexShrink={1}
                  flexBasis={kpiBasis}
                  minWidth={kpiBasis}
                  maxWidth={innerWidth}
                >
                  {renderNode(child, `${key}.c${idx}`, kpiBasis)}
                </box>
              ))}
            </box>
          );
        }

        const totalFlex = node.children.reduce(
          (acc, c) => acc + (c.type === "column" ? (c.flex ?? 1) : 1),
          0
        );
        const availRowWidth = Math.max(8, innerWidth - gap * Math.max(0, node.children.length - 1));
        const kpiTargetWidth = allKpis
          ? Math.min(14, Math.max(10, Math.floor(availRowWidth / Math.max(1, node.children.length))))
          : 14;
        return (
          <box
            key={key}
            flexDirection="row"
            flexWrap={allKpis || allButtons ? "wrap" : "no-wrap"}
            flexShrink={0}
            gap={gap}
            width="100%"
          >
            {node.children.map((child, idx) => {
              const weight = child.type === "column" ? (child.flex ?? 1) : 1;
              const grow = child.type === "column" ? (child.flex ?? 1) : child.type === "kpi" || child.type === "card" || child.type === "table" ? 1 : 0;
              const basis =
                child.type === "kpi"
                  ? Math.min(kpiTargetWidth, innerWidth)
                  : child.type === "column" || child.type === "card" || child.type === "table"
                    ? 0
                    : undefined;
              const minW =
                child.type === "kpi"
                  ? Math.min(kpiTargetWidth, innerWidth)
                  : child.type === "button"
                    ? undefined
                    : 0;
              const shrink = child.type === "button" ? 1 : child.type === "kpi" ? 0 : 1;
              const childWidth = allButtons
                ? innerWidth
                : Math.max(4, Math.floor((availRowWidth * weight) / Math.max(1, totalFlex)));
              return (
                <box
                  key={`${key}.w${idx}`}
                  flexGrow={grow}
                  flexShrink={shrink}
                  flexBasis={basis}
                  minWidth={minW}
                  maxWidth={innerWidth}
                >
                  {renderNode(child, `${key}.c${idx}`, childWidth)}
                </box>
              );
            })}
          </box>
        );
      }

      case "column":
        return (
          <box
            key={key}
            flexDirection="column"
            flexShrink={0}
            gap={node.gap ?? 1}
            flexGrow={node.flex ?? 1}
            width="100%"
          >
            {node.children.map((child, idx) => renderNode(child, `${key}.col${idx}`, innerWidth))}
          </box>
        );

      case "card": {
        const pal = toneStyle(node.tone, theme);
        const cardTitle = node.title
          ? ` ${clipText(cleanSingle(node.title), Math.max(4, innerWidth - 6))} `
          : undefined;
        const cardSubtitle = node.subtitle
          ? cleanSingle(
              node.interpolate === false
                ? node.subtitle
                : interpolateTemplate(node.subtitle, { form, selected: selectedContext })
            )
          : undefined;
        return (
          <box
            key={key}
            border
            borderStyle={theme.borderStyle}
            borderColor={pal.border}
            backgroundColor={theme.bgPanel}
            title={cardTitle}
            titleColor={pal.fg}
            paddingX={1}
            paddingY={0}
            flexDirection="column"
            flexShrink={0}
            gap={node.gap ?? 0}
            width="100%"
          >
            {cardSubtitle ? (
              <text fg={theme.textSecondary} wrapMode="word">
                {cardSubtitle}
              </text>
            ) : null}
            {node.children.map((child, idx) =>
              renderNode(child, `${key}.card${idx}`, Math.max(4, innerWidth - 4))
            )}
          </box>
        );
      }

      case "kpi": {
        const pal = toneStyle(node.tone, theme);
        const dangerPal = toneStyle("danger", theme);
        const { text: valText, isError } = formatKpiValue(node, form, selectedContext);
        const rawDelta = node.delta
          ? node.interpolate === false
            ? node.delta
            : interpolateTemplate(node.delta, { form, selected: selectedContext })
          : undefined;
        const resolvedDelta = rawDelta ? cleanSingle(rawDelta) : undefined;
        return (
          <box
            key={key}
            border
            borderStyle={theme.borderStyle}
            borderColor={isError ? dangerPal.border : pal.border}
            backgroundColor={isError ? dangerPal.bg : pal.bg}
            paddingX={1}
            paddingY={0}
            flexDirection="column"
            flexShrink={0}
            width="100%"
          >
            <text fg={theme.textSecondary} wrapMode="none" truncate>
              {cleanSingle(node.label)}
            </text>
            <text fg={isError ? dangerPal.fg : theme.textBright} attributes={TextAttributes.BOLD} wrapMode="none" truncate>
              {valText}
            </text>
            {resolvedDelta ? (
              <text fg={pal.fg} wrapMode="none" truncate>
                {resolvedDelta}
              </text>
            ) : null}
          </box>
        );
      }

      case "text": {
        const pal = node.tone ? toneStyle(node.tone, theme) : null;
        const attrs =
          (node.bold ? TextAttributes.BOLD : 0) | (node.dim ? TextAttributes.DIM : 0);
        const rawText =
          node.interpolate === false ? node.content : interpolateTemplate(node.content, { form, selected: selectedContext });
        const resolved = cleanMulti(rawText);
        return (
          <text
            key={key}
            fg={pal ? pal.fg : node.dim ? theme.textSecondary : theme.textPrimary}
            attributes={attrs}
            wrapMode="word"
          >
            {resolved}
          </text>
        );
      }

      case "markdown": {
        const rawMd =
          node.interpolate === false ? node.content : interpolateTemplate(node.content, { form, selected: selectedContext });
        const resolved = cleanMulti(rawMd);
        if (!markdownStyle) {
          return (
            <text key={key} fg={theme.textPrimary} wrapMode="word">
              {resolved}
            </text>
          );
        }
        return (
          <markdown
            key={key}
            content={resolved}
            syntaxStyle={markdownStyle}
            conceal={node.conceal ?? true}
            fg={theme.textPrimary}
            width="100%"
          />
        );
      }

      case "diff": {
        let diffText = node.diff;
        let diffTitle = node.title;
        if (node.filter_file) {
          const target = cleanSingle(interpolateTemplate(node.filter_file, { form, selected: selectedContext })).trim();
          if (target) {
            const parts = splitUnifiedDiffByFile(node.diff);
            const matched =
              parts.find((f) => f.path === target) ??
              parts.find((f) => f.path.endsWith(target) || target.endsWith(f.path));
            if (matched) {
              diffText = matched.diff;
              diffTitle = matched.path;
            }
          }
        }
        return renderDiffBox(key, diffText, diffTitle, node.show_line_numbers !== false, innerWidth, false);
      }

      case "diff_files": {
        const files = normalizeDiffFiles(node);
        if (files.length === 0) {
          return (
            <text key={key} fg={theme.textMuted}>
              (empty diff)
            </text>
          );
        }
        const selectedIdx = resolveDiffFileSelectedIdx(node, selectedDiffFileById, form, files);
        const activeFile = files[selectedIdx] ?? files[0]!;

        let addColWidth = 4;
        let delColWidth = 4;
        const rows: Record<string, Scalar>[] = files.map((file) => {
          const addStr = `+${file.added}`;
          const delStr = `-${file.removed}`;
          if (addStr.length > addColWidth) addColWidth = addStr.length;
          if (delStr.length > delColWidth) delColWidth = delStr.length;
          return {
            file: file.path,
            added: addStr,
            removed: delStr,
          };
        });
        const columns: TableColumnSpec[] = [
          { key: "file", label: "File" },
          { key: "added", label: "+add", width: Math.min(12, addColWidth), align: "right" },
          { key: "removed", label: "-del", width: Math.min(12, delColWidth), align: "right" },
        ];
        const baseTitle = node.title ? cleanSingle(node.title) : "Changed Files";
        const tableTitle = `${baseTitle} (${selectedIdx + 1}/${files.length})`;

        return (
          <box key={key} flexDirection="column" flexShrink={0} gap={1} width="100%">
            {renderTableBox({
              key: `${key}.files`,
              title: tableTitle,
              columns,
              rows,
              selectedIdx,
              maxRows: node.max_rows ?? 14,
              selectable: true,
              innerWidth,
              onSelectRow: (absIdx) => {
                selectDiffFile(node, absIdx);
              },
              formatCell: (col, raw, colWidth) => {
                if (col.key === "file" && isNarrow && typeof raw === "string" && raw.length > colWidth) {
                  return fitCell(formatCompactFilePath(raw, colWidth), colWidth, col.align);
                }
                return fitCell(raw, colWidth, col.align);
              },
            })}
            {renderDiffBox(
              `${key}.active`,
              activeFile.diff,
              formatCompactFilePath(activeFile.path, Math.max(6, innerWidth - 16)),
              node.show_line_numbers !== false,
              innerWidth,
              true
            )}
          </box>
        );
      }

      case "table": {
        return renderTableBox({
          key,
          title: node.title,
          columns: node.columns,
          rows: node.rows,
          selectedIdx: selectedRowByTable[node.id] ?? 0,
          maxRows: node.max_rows,
          selectable: node.selectable !== false,
          innerWidth,
          onSelectRow: (absIdx) => {
            setSelectedRowByTable((prev) => ({ ...prev, [node.id]: absIdx }));
          },
        });
      }

      case "input": {
        const isFocused = focusedInput === node.name;
        const val = cleanMulti(String(form[node.name] ?? node.value ?? ""));
        return (
          <box
            key={key}
            flexDirection="column"
            flexShrink={0}
            width="100%"
            onMouseDown={(e) => {
              e.stopPropagation();
              setFocusedInput(node.name);
            }}
          >
            {node.label ? (
              <text fg={isFocused ? theme.borderFocused : theme.textSecondary} selectable={false}>
                {cleanSingle(node.label)}
              </text>
            ) : null}
            <box
              border
              borderStyle={isFocused ? theme.activeBorderStyle : theme.borderStyle}
              borderColor={isFocused ? theme.borderFocused : theme.borderInput}
              backgroundColor={isFocused ? theme.bgInputFocused : theme.bgInput}
              paddingX={1}
              height={3}
              flexShrink={0}
              width="100%"
            >
              <input
                value={val}
                placeholder={node.placeholder ? cleanSingle(node.placeholder) : ""}
                focused={isFocused}
                width="100%"
                backgroundColor={isFocused ? theme.bgInputFocused : theme.bgInput}
                focusedBackgroundColor={theme.bgInputFocused}
                textColor={theme.textBright}
                focusedTextColor={theme.textBright}
                placeholderColor={theme.textMuted}
                onInput={(nextVal: string) => {
                  if (!isSafeIdentifier(node.name)) return;
                  const cleanVal = clampString(stripTerminalEscapes(nextVal, { singleLine: false }), 65536);
                  setForm((prev) => ({ ...prev, [node.name]: cleanVal }));
                }}
                onSubmit={() => {
                  setFocusedInput(null);
                }}
              />
            </box>
          </box>
        );
      }

      case "toggle": {
        const active = Boolean(form[node.name] ?? node.default_value ?? false);
        const pal = toneStyle(active ? "success" : "neutral", theme);
        return (
          <box
            key={key}
            flexDirection="row"
            flexShrink={0}
            gap={1}
            alignItems="center"
            width="100%"
            onMouseDown={(e) => {
              e.stopPropagation();
              setFocusedInput(null);
              if (isSafeIdentifier(node.name)) {
                setForm((prev) => ({ ...prev, [node.name]: !active }));
              }
            }}
          >
            <box
              border
              borderStyle={theme.borderStyle}
              borderColor={pal.border}
              backgroundColor={pal.pillBg}
              paddingX={1}
              flexShrink={0}
            >
              <text fg={pal.fg} attributes={TextAttributes.BOLD} selectable={false}>
                {active ? "● ON " : "○ OFF"}
              </text>
            </box>
            <text fg={theme.textPrimary} selectable={false} flexShrink={1} wrapMode="word">
              {cleanSingle(node.label)}
            </text>
          </box>
        );
      }

      case "select": {
        const current = String(form[node.name] ?? node.options[0]?.value ?? "");
        return (
          <box key={key} flexDirection="column" flexShrink={0} gap={0} width="100%">
            {node.label ? (
              <text fg={theme.textSecondary} selectable={false}>
                {cleanSingle(node.label)}
              </text>
            ) : null}
            <box flexDirection="row" flexWrap="wrap" flexShrink={0} gap={1} width="100%">
              {node.options.map((opt, idx) => {
                const selected = current === opt.value;
                const pal = toneStyle(selected ? "accent" : "neutral", theme);
                return (
                  <box
                    key={`${key}.opt${idx}`}
                    border
                    borderStyle={selected ? theme.activeBorderStyle : theme.borderStyle}
                    borderColor={pal.border}
                    backgroundColor={pal.pillBg}
                    paddingX={1}
                    flexShrink={0}
                    maxWidth={innerWidth}
                    onMouseDown={(e) => {
                      e.stopPropagation();
                      setFocusedInput(null);
                      if (isSafeIdentifier(node.name)) {
                        setForm((prev) => ({ ...prev, [node.name]: opt.value }));
                      }
                    }}
                  >
                    <text
                      fg={selected ? pal.fg : theme.textSecondary}
                      attributes={selected ? TextAttributes.BOLD : 0}
                      selectable={false}
                      wrapMode="none"
                      truncate
                    >
                      {selected ? "● " : ""}
                      {cleanSingle(opt.label)}
                    </text>
                  </box>
                );
              })}
            </box>
          </box>
        );
      }

      case "button": {
        const resolvedTone = node.tone ?? "accent";
        const pal = toneStyle(resolvedTone, theme);
        const icon = actionBadgeIcon(node.action.type);
        return (
          <box
            key={key}
            border
            borderStyle={resolvedTone === "accent" ? theme.activeBorderStyle : theme.borderStyle}
            borderColor={pal.border}
            backgroundColor={pal.pillBg}
            paddingX={1}
            flexShrink={0}
            maxWidth={innerWidth}
            onMouseDown={(e) => {
              e.stopPropagation();
              setFocusedInput(null);
              void handleAction(node.action);
            }}
          >
            <text fg={pal.fg} attributes={TextAttributes.BOLD} selectable={false} wrapMode="none" truncate>
              {icon} {cleanSingle(node.label)}
            </text>
          </box>
        );
      }
    }
  };

  if (spec && isTasks) {
    return <TasksView key={reloadCount} spec={spec} runtime={tasks} theme={theme}
      spawn={spawnFn} noBus={noBus} error={specErrors?.[0]} toast={toast} notify={showToast} />;
  }

  const title = cleanSingle(spec?.title ?? "rex-canvas");
  const subtitle = spec?.subtitle ? cleanSingle(spec.subtitle) : undefined;
  const badge = spec?.badge;
  const badgePal = toneStyle(badge?.tone ?? "accent", theme);
  const dangerPal = toneStyle("danger", theme);
  const toastPal = toast ? toneStyle(toast.tone, theme) : null;
  const innerViewportWidth = Math.max(8, termWidth - 4);
  const badgeText = badge ? clipText(cleanSingle(badge.text), isTiny ? 6 : isCompact ? 10 : 16) : "";
  const showHeaderBadge = Boolean(badge && termWidth >= 24);
  const tabCount = Math.min(9, tabs.length);
  const pinnedCount = pinnedComments.length;
  const pinnedBadgeText =
    pinnedCount > 0
      ? termWidth < 36
        ? `[${pinnedCount}c]`
        : `[${pinnedCount} comment${pinnedCount === 1 ? "" : "s"}]`
      : "";
  const showCommentHint = pinnedCount > 0 || spec?.view === "pr" || spec?.view === "audit" || spec?.view === "decide";
  const buildDefaultFooter = (): string => {
    const contextHint =
      activeDiffFileNodes.length > 0
        ? "p/n file"
        : activeTableIds.length > 0
          ? isNarrow
            ? "↑↓"
            : "↑↓ row"
          : null;
    const parts = ["j/k scroll"];
    if (contextHint) parts.push(contextHint);
    if (showCommentHint) {
      if (!isNarrow || pinnedCount === 0) parts.push("c comment");
      if (pinnedCount > 0) parts.push("S send");
    }
    if (isNarrow) {
      parts.push(tabCount > 1 ? `1-${tabCount}` : "r", "q");
    } else {
      if (tabCount > 1) parts.push(`1-${tabCount} tabs`);
      if (!contextHint || tabCount <= 1) parts.push("r reload");
      parts.push("q quit");
    }
    return parts.join(" · ");
  };
  const footerText =
    commentComposer !== null
      ? isNarrow
        ? "Enter save · Esc cancel"
        : `comment on ${clipText(cleanSingle(commentComposer.target), 24)} · Enter save · Esc cancel`
      : focusedInput !== null
        ? isNarrow
          ? `${focusedInput} · Esc/Enter done`
          : `typing in ${focusedInput} · Esc/Enter done · Tab next`
        : spec?.footer
          ? cleanSingle(spec.footer)
          : buildDefaultFooter();

  return (
    <box
      flexDirection="column"
      width="100%"
      height="100%"
      backgroundColor={theme.bgRoot}
      paddingX={1}
      paddingY={0}
      onMouseDown={() => setFocusedInput(null)}
    >
      {/* Header Bar */}
      <box
        flexDirection="column"
        flexShrink={0}
        border={["bottom"]}
        borderColor={theme.borderSubtle}
        backgroundColor={theme.bgRoot}
        paddingBottom={0}
        width="100%"
      >
        <box flexDirection="row" justifyContent="space-between" alignItems="center" gap={1} width="100%">
          <box flexDirection="row" gap={1} alignItems="center" flexGrow={1} flexShrink={1} minWidth={0}>
            <text fg={toneStyle("accent", theme).fg} attributes={TextAttributes.BOLD} selectable={false} flexShrink={0}>
              {theme.brandMark}
            </text>
            <text fg={theme.textBright} attributes={TextAttributes.BOLD} wrapMode="none" truncate flexShrink={1}>
              {title}
            </text>
            {showHeaderBadge ? (
              <box backgroundColor={badgePal.badgeBg} paddingX={1} flexShrink={0}>
                <text fg={badgePal.badgeFg} attributes={TextAttributes.BOLD} selectable={false} wrapMode="none">
                  {badgeText}
                </text>
              </box>
            ) : null}
            {pinnedBadgeText && termWidth >= 24 ? (
              <box backgroundColor={theme.tones.accent.badgeBg} paddingX={1} flexShrink={0}>
                <text fg={theme.tones.accent.badgeFg} attributes={TextAttributes.BOLD} selectable={false} wrapMode="none">
                  {pinnedBadgeText}
                </text>
              </box>
            ) : null}
          </box>
          <text fg={specErrors ? dangerPal.fg : theme.textMuted} selectable={false} flexShrink={0}>
            {termWidth < 26
              ? specErrors
                ? "!"
                : "●"
              : specErrors
                ? "● err"
                : reloadCount > 0
                  ? `● ${lastReloadMs}ms`
                  : "● live"}
          </text>
        </box>
        {subtitle && termHeight >= 10 ? (
          <text fg={theme.textSecondary} wrapMode="none" truncate width="100%">
            {subtitle}
          </text>
        ) : null}
      </box>

      {/* Tab Strip */}
      {tabs.length > 0 ? (
        <box flexDirection="row" flexWrap="wrap" flexShrink={0} gap={1} paddingTop={1} paddingBottom={0} width="100%">
          {tabs.map((tab, idx) => {
            const active = idx === clampedTabIdx;
            const pal = toneStyle(active ? "accent" : "neutral", theme);
            const cleanTabBadge = tab.badge ? cleanSingle(tab.badge) : "";
            const badgeSuffix = cleanTabBadge ? (isNarrow ? `(${cleanTabBadge})` : ` (${cleanTabBadge})`) : "";
            return (
              <box
                key={tab.id}
                border
                borderStyle={active ? theme.activeBorderStyle : theme.borderStyle}
                borderColor={active ? pal.border : theme.borderSubtle}
                backgroundColor={active ? pal.pillBg : theme.bgElevated}
                paddingX={1}
                flexShrink={0}
                maxWidth={innerViewportWidth}
                onMouseDown={(e) => {
                  e.stopPropagation();
                  switchToTab(idx);
                }}
              >
                <text
                  fg={active ? pal.fg : theme.textSecondary}
                  attributes={active ? TextAttributes.BOLD : 0}
                  selectable={false}
                  wrapMode="none"
                  truncate
                >
                  {idx < 9 ? `${idx + 1}:` : ""}
                  {cleanSingle(tab.label)}
                  {badgeSuffix}
                </text>
              </box>
            );
          })}
        </box>
      ) : null}

      {/* Inline Spec Validation Error Card */}
      {specErrors ? (
        <box
          border
          borderStyle={theme.activeBorderStyle}
          borderColor={dangerPal.border}
          backgroundColor={dangerPal.bg}
          title={termWidth < 34 ? " Spec Error " : " Spec Validation Error (watching for fix) "}
          titleColor={dangerPal.fg}
          paddingX={1}
          marginTop={1}
          flexDirection="column"
          flexShrink={0}
          width="100%"
        >
          {specErrors.slice(0, 8).map((err, idx) => (
            <text key={`err.${idx}`} fg={dangerPal.fg} wrapMode="word">
              • {cleanSingle(err)}
            </text>
          ))}
        </box>
      ) : null}

      {/* Main Scrollable Viewport */}
      <scrollbox
        ref={scrollBoxRef}
        scrollY
        flexGrow={1}
        width="100%"
        backgroundColor={theme.bgRoot}
      >
        <box flexDirection="column" gap={1} paddingTop={1} paddingBottom={1} width="100%">
          {spec?.body?.map((node, idx) => renderNode(node, `body.${idx}`, innerViewportWidth))}
          {activeTab?.body.map((node, idx) =>
            renderNode(node, `tab.${activeTab.id}.${idx}`, innerViewportWidth)
          )}
        </box>
      </scrollbox>

      {/* Inline Pattern 26 Comment Composer */}
      {commentComposer ? (
        <box
          border
          borderStyle={theme.activeBorderStyle}
          borderColor={theme.borderFocused}
          backgroundColor={theme.bgInputFocused}
          title={` Comment: ${clipText(cleanSingle(commentComposer.target), Math.max(8, innerViewportWidth - 16))} `}
          titleColor={theme.borderFocused}
          paddingX={1}
          height={3}
          flexShrink={0}
          width="100%"
        >
          <input
            value={commentDraft}
            placeholder={clipText(
              `Note on ${cleanSingle(commentComposer.location)} (Enter save, Esc cancel)`,
              Math.max(12, innerViewportWidth - 6)
            )}
            focused={true}
            width="100%"
            backgroundColor={theme.bgInputFocused}
            focusedBackgroundColor={theme.bgInputFocused}
            textColor={theme.textBright}
            focusedTextColor={theme.textBright}
            placeholderColor={theme.textMuted}
            onInput={(nextVal: string) => {
              const cleanVal = clampString(stripTerminalEscapes(nextVal, { singleLine: true }), 2048);
              commentDraftRef.current = cleanVal;
              setCommentDraft(cleanVal);
            }}
            onSubmit={() => {
              commitPinnedComment();
            }}
          />
        </box>
      ) : null}

      {/* Toast Bar */}
      {toast && toastPal ? (
        <box
          border
          borderStyle={theme.borderStyle}
          borderColor={toastPal.border}
          backgroundColor={toastPal.bg}
          paddingX={1}
          flexShrink={0}
          width="100%"
        >
          <text fg={toastPal.fg} attributes={TextAttributes.BOLD} selectable={false} wrapMode="none" truncate>
            {toast.tone === "success" ? "✓ " : toast.tone === "danger" ? "⚠ " : "● "}
            {cleanSingle(toast.message)}
          </text>
        </box>
      ) : null}

      {/* Footer Hint Bar */}
      <box
        flexDirection="row"
        justifyContent="space-between"
        gap={1}
        flexShrink={0}
        border={["top"]}
        borderColor={theme.borderSubtle}
        backgroundColor={theme.bgRoot}
        width="100%"
      >
        <text fg={theme.textMuted} selectable={false} flexShrink={1} wrapMode="none" truncate>
          {footerText}
        </text>
        {!isCompact ? (
          <text fg={theme.textMuted} selectable={false} flexShrink={0}>
            {isNarrow ? "rex-canvas" : theme.footerTag}
          </text>
        ) : null}
      </box>
    </box>
  );
}
