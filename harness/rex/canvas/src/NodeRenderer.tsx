import { TextAttributes } from "@opentui/core";
import type { ReactNode } from "react";
import { interpolateTemplate } from "./actions.ts";
import type { CanvasState } from "./view_types.ts";
import { DiffFiles, DiffNode } from "./DiffBox.tsx";
import { cleanMulti, cleanSingle, clipText, formatKpiValue, type NodeOf } from "./layout.ts";
import { clampString, isSafeIdentifier } from "./sanitize.ts";
import type { RexNode } from "./schema.ts";
import { TableBox } from "./TableBox.tsx";
import { toneStyle } from "./theme.ts";

interface NodeProps<T extends RexNode["type"]> {
  node: NodeOf<T>;
  state: CanvasState;
  innerWidth: number;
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

function childWeight(child: RexNode) {
  return child.type === "column" ? (child.flex ?? 1) : 1;
}

function childSizing(child: RexNode, kpiWidth: number) {
  if (child.type === "kpi") return { flexGrow: 1, flexShrink: 0, flexBasis: kpiWidth, minWidth: kpiWidth };
  const flexible = child.type === "column" || child.type === "card" || child.type === "table";
  return {
    flexGrow: flexible ? childWeight(child) : 0,
    flexShrink: 1,
    flexBasis: flexible ? 0 : undefined,
    minWidth: child.type === "button" ? undefined : 0,
  };
}

function Row({ node, state, innerWidth }: NodeProps<"row">) {
  const { isNarrow } = state;
  const allKpis = node.children.every((c) => c.type === "kpi");
  const allButtons = node.children.every((c) => c.type === "button");
  const gap = node.gap ?? 1;
  const stackVertically = (isNarrow && !(allKpis || allButtons)) || innerWidth < 26;

  if (stackVertically || (allKpis && isNarrow && innerWidth < 34)) {
    return (
      <box flexDirection="column" flexShrink={0} gap={gap} width="100%">
        {node.children.map((child, idx) => renderNode(state, child, `r${idx}`, innerWidth))}
      </box>
    );
  }

  if (allKpis && isNarrow) {
    const kpiBasis = Math.max(12, Math.floor((innerWidth - gap) / 2));
    return (
      <box flexDirection="row" flexWrap="wrap" flexShrink={0} gap={gap} width="100%">
        {node.children.map((child, idx) => (
          <box
            key={`w${idx}`}
            flexGrow={1}
            flexShrink={1}
            flexBasis={kpiBasis}
            minWidth={kpiBasis}
            maxWidth={innerWidth}
          >
            {renderNode(state, child, `c${idx}`, kpiBasis)}
          </box>
        ))}
      </box>
    );
  }

  const totalFlex = node.children.reduce((acc, c) => acc + childWeight(c), 0);
  const availRowWidth = Math.max(8, innerWidth - gap * Math.max(0, node.children.length - 1));
  const kpiTargetWidth = allKpis
    ? Math.min(14, Math.max(10, Math.floor(availRowWidth / Math.max(1, node.children.length))))
    : 14;
  return (
    <box
      flexDirection="row"
      flexWrap={allKpis || allButtons ? "wrap" : "no-wrap"}
      flexShrink={0}
      gap={gap}
      width="100%"
    >
      {node.children.map((child, idx) => {
        const weight = childWeight(child);
        const sizing = childSizing(child, Math.min(kpiTargetWidth, innerWidth));
        const childWidth = allButtons
          ? innerWidth
          : Math.max(4, Math.floor((availRowWidth * weight) / Math.max(1, totalFlex)));
        return (
          <box key={`w${idx}`} {...sizing} maxWidth={innerWidth}>
            {renderNode(state, child, `c${idx}`, childWidth)}
          </box>
        );
      })}
    </box>
  );
}

function Column({ node, state, innerWidth }: NodeProps<"column">) {
  return (
    <box flexDirection="column" flexShrink={0} gap={node.gap ?? 1} flexGrow={node.flex ?? 1} width="100%">
      {node.children.map((child, idx) => renderNode(state, child, `col${idx}`, innerWidth))}
    </box>
  );
}

function Card({ node, state, innerWidth }: NodeProps<"card">) {
  const { theme, form, selectedContext } = state;
  const pal = toneStyle(node.tone, theme);
  const cardTitle = node.title ? ` ${clipText(cleanSingle(node.title), Math.max(4, innerWidth - 6))} ` : undefined;
  const cardSubtitle = node.subtitle
    ? cleanSingle(
        node.interpolate === false
          ? node.subtitle
          : interpolateTemplate(node.subtitle, { form, selected: selectedContext }),
      )
    : undefined;
  return (
    <box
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
      {node.children.map((child, idx) => renderNode(state, child, `card${idx}`, Math.max(4, innerWidth - 4)))}
    </box>
  );
}

function Kpi({ node, state }: NodeProps<"kpi">) {
  const { theme, form, selectedContext } = state;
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
      <text
        fg={isError ? dangerPal.fg : theme.textBright}
        attributes={TextAttributes.BOLD}
        wrapMode="none"
        truncate
      >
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

function TextNode({ node, state }: NodeProps<"text">) {
  const { theme, form, selectedContext } = state;
  const pal = node.tone ? toneStyle(node.tone, theme) : null;
  const attrs = (node.bold ? TextAttributes.BOLD : 0) | (node.dim ? TextAttributes.DIM : 0);
  const rawText =
    node.interpolate === false
      ? node.content
      : interpolateTemplate(node.content, { form, selected: selectedContext });
  const resolved = cleanMulti(rawText);
  return (
    <text
      fg={pal ? pal.fg : node.dim ? theme.textSecondary : theme.textPrimary}
      attributes={attrs}
      wrapMode="word"
    >
      {resolved}
    </text>
  );
}

function Markdown({ node, state }: NodeProps<"markdown">) {
  const { theme, form, selectedContext, markdownStyle } = state;
  const rawMd =
    node.interpolate === false
      ? node.content
      : interpolateTemplate(node.content, { form, selected: selectedContext });
  const resolved = cleanMulti(rawMd);
  if (!markdownStyle) {
    return (
      <text fg={theme.textPrimary} wrapMode="word">
        {resolved}
      </text>
    );
  }
  return (
    <markdown
      content={resolved}
      syntaxStyle={markdownStyle}
      conceal={node.conceal ?? true}
      fg={theme.textPrimary}
      width="100%"
    />
  );
}

function Input({ node, state }: NodeProps<"input">) {
  const { theme, form, focusedInput, setFocusedInput, setForm } = state;
  const isFocused = focusedInput === node.name;
  const val = cleanMulti(String(form[node.name] ?? node.value ?? ""));
  return (
    <box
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
            const cleanVal = clampString(cleanMulti(nextVal), 65536);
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

function Toggle({ node, state }: NodeProps<"toggle">) {
  const { theme, form, setFocusedInput, setForm } = state;
  const active = Boolean(form[node.name] ?? node.default_value ?? false);
  const pal = toneStyle(active ? "success" : "neutral", theme);
  return (
    <box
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

function Select({ node, state, innerWidth }: NodeProps<"select">) {
  const { theme, form, setFocusedInput, setForm } = state;
  const current = String(form[node.name] ?? node.options[0]?.value ?? "");
  return (
    <box flexDirection="column" flexShrink={0} gap={0} width="100%">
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
              key={`opt${idx}`}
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

function Button({ node, state, innerWidth }: NodeProps<"button">) {
  const { theme, setFocusedInput, handleAction } = state;
  const resolvedTone = node.tone ?? "accent";
  const pal = toneStyle(resolvedTone, theme);
  const icon = actionBadgeIcon(node.action.type);
  return (
    <box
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

function Table({ node, state, innerWidth }: NodeProps<"table">) {
  const { theme, isNarrow, setFocusedInput, selectedRowByTable, setSelectedRowByTable } = state;
  return (
    <TableBox
      {...{ theme, isNarrow, setFocusedInput, innerWidth }}
      title={node.title}
      columns={node.columns}
      rows={node.rows}
      selectedIdx={selectedRowByTable[node.id] ?? 0}
      maxRows={node.max_rows}
      selectable={node.selectable !== false}
      onSelectRow={(idx) => setSelectedRowByTable((prev) => ({ ...prev, [node.id]: idx }))}
    />
  );
}

export function renderNode(state: CanvasState, node: RexNode, key: string, innerWidth: number): ReactNode {
  const props = { state, innerWidth };
  switch (node.type) {
    case "row":
      return <Row key={key} node={node} {...props} />;
    case "column":
      return <Column key={key} node={node} {...props} />;
    case "card":
      return <Card key={key} node={node} {...props} />;
    case "kpi":
      return <Kpi key={key} node={node} {...props} />;
    case "text":
      return <TextNode key={key} node={node} {...props} />;
    case "markdown":
      return <Markdown key={key} node={node} {...props} />;
    case "input":
      return <Input key={key} node={node} {...props} />;
    case "toggle":
      return <Toggle key={key} node={node} {...props} />;
    case "select":
      return <Select key={key} node={node} {...props} />;
    case "button":
      return <Button key={key} node={node} {...props} />;
    case "diff":
      return <DiffNode key={key} node={node} {...props} />;
    case "diff_files":
      return <DiffFiles key={key} node={node} {...props} />;
    case "table":
      return <Table key={key} node={node} {...props} />;
  }
}
