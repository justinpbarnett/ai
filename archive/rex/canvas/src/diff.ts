import { interpolateTemplate, type ActionContext } from "./actions.ts";
import { cleanMulti, cleanSingle, clipText, specNodes, type NodeOf } from "./layout.ts";
import type { DiffFileSpec, RexCanvasSpec, Scalar } from "./schema.ts";

export interface ParsedDiffLine {
  kind: "meta" | "hunk" | "add" | "del" | "ctx";
  oldLn: string;
  newLn: string;
  text: string;
}

const HUNK_HEADER_RE = /^@@\s+-(\d+)(?:,(\d+))?\s+\+(\d+)(?:,(\d+))?\s+@@(.*)$/;
const META_PREFIXES = ["index ", "--- ", "+++ ", "new file mode", "deleted file mode", "Binary files "];
const NO_NEWLINE = "\\ No newline at end of file";

function newCursor() {
  return { oldLine: 0, newLine: 0, oldRem: 0, newRem: 0, inHunk: false, added: 0, removed: 0 };
}
type Cursor = ReturnType<typeof newCursor>;

function startHunk(cursor: Cursor, match: RegExpExecArray | null) {
  cursor.inHunk = true;
  cursor.oldRem = match ? Number(match[2] ?? 1) : 0;
  cursor.newRem = match ? Number(match[4] ?? 1) : 0;
  if (match) {
    cursor.oldLine = Number(match[1]);
    cursor.newLine = Number(match[3]);
  }
}

function consumeLine(counts: Pick<Cursor, "oldRem" | "newRem">, line: string) {
  if (line[0] !== "+" && counts.oldRem > 0) counts.oldRem--;
  if (line[0] !== "-" && counts.newRem > 0) counts.newRem--;
}

function classify(cursor: Cursor, line: string, match: RegExpExecArray | null): ParsedDiffLine["kind"] {
  const active = cursor.oldRem > 0 || cursor.newRem > 0;
  if (line.startsWith("diff --git") || (!active && META_PREFIXES.some((prefix) => line.startsWith(prefix)))) {
    cursor.inHunk = false;
    cursor.oldRem = cursor.newRem = 0;
    return "meta";
  }
  if (line.startsWith("@@")) {
    startHunk(cursor, match);
    return "hunk";
  }
  if (line.startsWith(NO_NEWLINE)) return "meta";
  consumeLine(cursor, line);
  if (line[0] === "+") {
    cursor.added++;
    return "add";
  }
  if (line[0] === "-") {
    cursor.removed++;
    return "del";
  }
  return "ctx";
}

export function parseUnifiedDiffLines(raw: string) {
  const cursor = newCursor();
  const lines: ParsedDiffLine[] = [];
  for (const text of cleanMulti(raw).split("\n")) {
    if (!text && lines.length && !cursor.inHunk) continue;
    const kind = classify(cursor, text, HUNK_HEADER_RE.exec(text));
    if (kind === "meta" || kind === "hunk") {
      const label = kind === "hunk" ? "@@" : "";
      lines.push({ kind, text, oldLn: label, newLn: label });
      continue;
    }
    const oldLn = cursor.inHunk && kind !== "add" ? String(cursor.oldLine++) : "";
    const newLn = cursor.inHunk && kind !== "del" ? String(cursor.newLine++) : "";
    lines.push({ kind, text, oldLn, newLn });
  }
  return { lines, added: cursor.added, removed: cursor.removed };
}

export function resolveDiffHunkLocation(filePath: string, rawDiff: string, estimatedDiffLine: number): string {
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

export interface NormalizedDiffFile {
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

function newBlock() {
  return {
    lines: [] as string[],
    gitPath: "",
    oldPath: "",
    newPath: "",
    sawContent: false,
    cursor: newCursor(),
    oldRem: 0,
    newRem: 0,
    trailingHeader: "",
  };
}
type Block = ReturnType<typeof newBlock>;

function finishBlock(block: Block, files: NormalizedDiffFile[]) {
  if (!block.lines.length) return;
  const { newPath, oldPath, gitPath, lines, cursor, trailingHeader } = block;
  // Trimming a final empty file header turns "+++ " or "--- " into a change line.
  files.push({
    path: cleanSingle(newPath || oldPath || gitPath || `file-${files.length + 1}.diff`),
    diff: lines.join("\n").trimEnd(),
    added: cursor.added + Number(trailingHeader === "+++"),
    removed: cursor.removed + Number(trailingHeader === "---"),
  });
}

function trackBoundary(block: Block, line: string, match: RegExpExecArray | null, active: boolean) {
  if (line.startsWith("diff --git ")) {
    const parts = line.slice("diff --git ".length).trim().split(/\s+/);
    block.gitPath = cleanSingle((parts[1] ?? parts[0] ?? "").replace(/^[ab]\//, ""));
  } else if (!active && line.startsWith("--- ")) {
    block.oldPath = extractDiffHeaderPath(line, "--- ");
  } else if (!active && line.startsWith("+++ ")) {
    block.newPath = extractDiffHeaderPath(line, "+++ ");
  } else if (match) {
    block.oldRem = Number(match[2] ?? 1);
    block.newRem = Number(match[4] ?? 1);
    block.sawContent = true;
  } else if (active) {
    // A malformed @@ line resets display numbering but still consumes a line in the enclosing file.
    if (line.startsWith(NO_NEWLINE)) return;
    consumeLine(block, line);
  } else if (/^(?:@@|[+-])/.test(line)) {
    block.sawContent = true;
  }
}

export function splitUnifiedDiffByFile(raw: string): NormalizedDiffFile[] {
  const normalized = cleanMulti(raw);
  if (!normalized.trim()) return [];
  const files: NormalizedDiffFile[] = [];
  let block = newBlock();
  for (const line of normalized.split("\n")) {
    const active = block.oldRem > 0 || block.newRem > 0;
    if (line.startsWith("diff --git ") || (!active && block.sawContent && line.startsWith("--- "))) {
      finishBlock(block, files);
      block = newBlock();
    }
    const match = HUNK_HEADER_RE.exec(line);
    trackBoundary(block, line, match, active);
    const kind = classify(block.cursor, line, match);
    if (line.trim()) block.trailingHeader = kind === "meta" ? line.trimEnd() : "";
    block.lines.push(line);
  }
  finishBlock(block, files);
  return files;
}

export function filteredDiff(node: NodeOf<"diff">, context: ActionContext) {
  const target = node.filter_file ? cleanSingle(interpolateTemplate(node.filter_file, context)).trim() : "";
  if (!target) return { diff: node.diff, title: node.title, target: node.title };
  const parts = splitUnifiedDiffByFile(node.diff);
  const matched =
    parts.find((f) => f.path === target) ?? parts.find((f) => f.path.endsWith(target) || target.endsWith(f.path));
  return { diff: matched?.diff ?? node.diff, title: matched?.path ?? node.title, target: matched?.path ?? target };
}

function changeCounts(file: DiffFileSpec, diff: string) {
  if (file.added !== undefined && file.removed !== undefined) {
    return { added: file.added, removed: file.removed };
  }
  const cursor = newCursor();
  for (const line of diff.split("\n")) classify(cursor, line, HUNK_HEADER_RE.exec(line));
  return { added: file.added ?? cursor.added, removed: file.removed ?? cursor.removed };
}

export function normalizeDiffFiles(node: NodeOf<"diff_files">): NormalizedDiffFile[] {
  if (node.files && node.files.length > 0) {
    return node.files.map((f: DiffFileSpec) => {
      const cleanDiff = cleanMulti(f.diff);
      return {
        path: cleanSingle(f.path),
        diff: cleanDiff,
        status: f.status ? cleanSingle(f.status) : undefined,
        ...changeCounts(f, cleanDiff),
        filetype: f.filetype ? cleanSingle(f.filetype) : undefined,
      };
    });
  }
  return splitUnifiedDiffByFile(node.diff ?? "");
}

export function resolveDiffFileSelectedIdx(
  node: NodeOf<"diff_files">,
  selectedDiffFileById: Record<string, number>,
  form: Record<string, Scalar>,
  files: NormalizedDiffFile[],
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

export function collectSpecDiffFileCounts(spec: RexCanvasSpec): Record<string, number> {
  const allNodes = specNodes(spec);
  const counts: Record<string, number> = {};
  for (const node of allNodes) {
    if (node.type === "diff_files") {
      counts[node.id ?? "diff_files"] = node.files?.length || splitUnifiedDiffByFile(node.diff ?? "").length;
    }
  }
  return counts;
}
