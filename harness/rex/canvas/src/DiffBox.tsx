import { useMemo } from "react";
import { TextAttributes } from "@opentui/core";
import {
  filteredDiff,
  normalizeDiffFiles,
  parseUnifiedDiffLines,
  resolveDiffFileSelectedIdx,
  type ParsedDiffLine,
} from "./diff.ts";
import { cleanSingle, clipText, fitCell, formatCompactFilePath, type NodeOf } from "./layout.ts";
import type { Scalar, TableColumnSpec } from "./schema.ts";
import type { CanvasTheme } from "./theme.ts";
import type { CanvasState } from "./view_types.ts";
import { TableBox } from "./TableBox.tsx";

const MAX_DIFF_RENDER_LINES = 1200;

interface DiffProps {
  theme: CanvasTheme;
  isTiny: boolean;
  isNarrow: boolean;
  innerWidth: number;
  rawDiff: string;
  title?: string;
  showLineNumbers: boolean;
  compactMeta?: boolean;
}

function DiffLine({ ln, config }: { ln: ParsedDiffLine; config: DiffProps }) {
  const { theme, showLineNumbers, isTiny, isNarrow } = config;
  const [fg, bg] = {
    add: [theme.diffAddedFg, theme.diffAddedBg],
    del: [theme.diffRemovedFg, theme.diffRemovedBg],
    hunk: [theme.diffHunkFg, theme.diffHunkBg],
    meta: [theme.diffMetaFg, theme.diffMetaBg],
    ctx: [theme.diffContextFg, theme.bgPanel],
  }[ln.kind];
  const showNums = showLineNumbers && !isTiny && ln.kind !== "meta" && !(isNarrow && ln.kind === "hunk");
  const prefix = showNums
    ? isNarrow
      ? `${(ln.newLn || ln.oldLn).padStart(3, " ")}│`
      : `${ln.oldLn.padStart(3, " ")} ${ln.newLn.padStart(3, " ")} │ `
    : "";
  return (
    <box backgroundColor={bg} width="100%">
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
}

function DiffBox(config: DiffProps) {
  const { rawDiff, compactMeta, innerWidth, title, theme } = config;
  const parsed = useMemo(() => parseUnifiedDiffLines(rawDiff), [rawDiff]);
  const hasNonMeta = parsed.lines.some((ln) => ln.kind !== "meta");
  const filteredLines =
    compactMeta && hasNonMeta
      ? parsed.lines.filter(
          (ln) =>
            ln.kind !== "meta" ||
            ln.text.startsWith("new file mode") ||
            ln.text.startsWith("deleted file mode") ||
            ln.text.startsWith("Binary files"),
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
          {visibleLines.map((ln, idx) => (
            <DiffLine key={idx} ln={ln} config={config} />
          ))}
          {truncatedCount > 0 ? (
            <text fg={theme.textMuted} wrapMode="word">
              {`… (${truncatedCount} more diff lines truncated)`}
            </text>
          ) : null}
        </>
      )}
    </box>
  );
}

export function DiffNode({
  node,
  state,
  innerWidth,
}: {
  node: NodeOf<"diff">;
  state: CanvasState;
  innerWidth: number;
}) {
  const { theme, isTiny, isNarrow, form, selectedContext } = state;
  const { diff, title } = filteredDiff(node, { form, selected: selectedContext });
  return (
    <DiffBox
      {...{ theme, isTiny, isNarrow, innerWidth, title }}
      rawDiff={diff}
      showLineNumbers={node.show_line_numbers !== false}
    />
  );
}

function fileRows(files: ReturnType<typeof normalizeDiffFiles>) {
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
  return { columns, rows };
}

export function DiffFiles({
  node,
  state,
  innerWidth,
}: {
  node: NodeOf<"diff_files">;
  state: CanvasState;
  innerWidth: number;
}) {
  const { theme, isTiny, isNarrow, form, selectedDiffFileById, selectDiffFile, setFocusedInput } = state;
  const files = useMemo(() => normalizeDiffFiles(node), [node]);
  if (files.length === 0) {
    return <text fg={theme.textMuted}>(empty diff)</text>;
  }
  const selectedIdx = resolveDiffFileSelectedIdx(node, selectedDiffFileById, form, files);
  const activeFile = files[selectedIdx] ?? files[0]!;
  const { columns, rows } = fileRows(files);
  const baseTitle = node.title ? cleanSingle(node.title) : "Changed Files";
  const tableTitle = `${baseTitle} (${selectedIdx + 1}/${files.length})`;

  return (
    <box flexDirection="column" flexShrink={0} gap={1} width="100%">
      <TableBox
        {...{ theme, isNarrow, setFocusedInput, columns, rows, selectedIdx, innerWidth }}
        title={tableTitle}
        maxRows={node.max_rows ?? 14}
        selectable
        onSelectRow={(absIdx) => selectDiffFile(node, files, absIdx)}
        formatCell={(col, raw, colWidth) => {
          if (col.key === "file" && isNarrow && typeof raw === "string" && raw.length > colWidth) {
            return fitCell(formatCompactFilePath(raw, colWidth), colWidth, col.align);
          }
          return fitCell(raw, colWidth, col.align);
        }}
      />
      <DiffBox
        {...{ theme, isTiny, isNarrow, innerWidth }}
        compactMeta
        rawDiff={activeFile.diff}
        title={formatCompactFilePath(activeFile.path, Math.max(6, innerWidth - 16))}
        showLineNumbers={node.show_line_numbers !== false}
      />
    </box>
  );
}
