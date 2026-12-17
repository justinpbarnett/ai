import { TextAttributes } from "@opentui/core";
import type { Scalar, TableColumnSpec } from "./schema.ts";
import { cleanSingle, clipText, computeColumnWidths, fitCell } from "./layout.ts";
import { toneStyle, type CanvasTheme } from "./theme.ts";

interface TableBoxConfig {
  theme: CanvasTheme;
  isNarrow: boolean;
  setFocusedInput: (name: string | null) => void;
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

function tableLayout({
  columns,
  rows,
  isNarrow,
  innerWidth,
  selectable,
  selectedIdx,
  maxRows,
  title,
}: TableBoxConfig) {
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
    maxLineChars,
  );
  const tableTitle = title ? ` ${clipText(cleanSingle(title), Math.max(4, innerWidth - 6))} ` : undefined;
  return {
    activeCols,
    widths,
    clampedIdx,
    effectiveMaxRows,
    rowOffset,
    visibleRows,
    maxLineChars,
    headerLine,
    tableTitle,
  };
}

function TableRow({
  config,
  layout,
  rIdx,
}: {
  config: TableBoxConfig;
  layout: ReturnType<typeof tableLayout>;
  rIdx: number;
}) {
  const { selectable, formatCell, theme, setFocusedInput, onSelectRow } = config;
  const { activeCols, widths, clampedIdx, rowOffset, visibleRows, maxLineChars } = layout;
  const row = visibleRows[rIdx]!;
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
    maxLineChars,
  );
  const rowBg = isSelected ? theme.bgRowSelected : rIdx % 2 === 1 ? theme.bgRowAlt : theme.bgPanel;
  return (
    <box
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
}

export function TableBox(config: TableBoxConfig) {
  const { theme, selectable, rows } = config;
  const layout = tableLayout(config);
  const { tableTitle, headerLine, visibleRows, rowOffset, effectiveMaxRows } = layout;
  return (
    <box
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
        <text
          fg={theme.textSecondary}
          attributes={TextAttributes.BOLD}
          selectable={false}
          wrapMode="none"
          truncate
        >
          {selectable ? "  " : ""}
          {headerLine}
        </text>
      </box>
      {visibleRows.length === 0 ? (
        <text fg={theme.textMuted} selectable={false}>
          (empty)
        </text>
      ) : (
        visibleRows.map((_, rIdx) => (
          <TableRow key={rowOffset + rIdx} rIdx={rIdx} layout={layout} config={config} />
        ))
      )}
      {rows.length > effectiveMaxRows ? (
        <text fg={theme.textMuted} selectable={false} wrapMode="none" truncate>
          {`  ${rowOffset + 1}-${rowOffset + visibleRows.length} of ${rows.length} · ↑↓`}
        </text>
      ) : null}
    </box>
  );
}
