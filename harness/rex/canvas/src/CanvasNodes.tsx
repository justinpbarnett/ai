import { TextAttributes } from "@opentui/core";
import { useCallback, useRef, useState } from "react";
import { flushPinnedComments, type PinnedComment, type PinnedCommentBatchPayload } from "./actions.ts";
import type { AppProps, CanvasState } from "./view_types.ts";
import { filteredDiff, normalizeDiffFiles, resolveDiffFileSelectedIdx, resolveDiffHunkLocation } from "./diff.ts";
import { cleanSingle, clipText, resolveCanvasId, resolveCanvasView, type Form } from "./layout.ts";
import { renderNode } from "./NodeRenderer.tsx";
import { toneStyle } from "./theme.ts";
import { clampString } from "./sanitize.ts";

function rowLocation(tableId: string, row: Form = {}, rowIdx: number) {
  if (tableId === "findings") {
    const target = cleanSingle(String(row.id ?? row.title ?? "finding"));
    const rawLoc = row.loc || (row.file && row.line ? `${row.file}:${row.line}` : row.file) || target;
    return { target, location: cleanSingle(String(rawLoc)) };
  }
  if (tableId === "options") return labeledLocation(row.id ?? row.label ?? "option", row.label);
  if (tableId === "files") return labeledLocation(row.path ?? row.file ?? "file", row.delta);
  return genericLocation(tableId, row, rowIdx);
}

function labeledLocation(value: Form[string], label?: Form[string]) {
  const target = cleanSingle(String(value));
  return { target, location: cleanSingle(label ? `${target} (${label})` : target) };
}

function genericLocation(tableId: string, row: Form, rowIdx: number) {
  const target = row.id ?? row.path ?? row.file ?? row.window ?? row.label ?? row.title ?? tableId;
  const loc = row.loc ?? row.path ?? row.block_id ?? `${tableId}#${rowIdx}`;
  return { target: cleanSingle(String(target)), location: cleanSingle(String(loc)) };
}

function diffFileLocation(state: CanvasState, scrollTop: number) {
  const { activeDiffFileNodes, selectedDiffFileById, form } = state;
  const node = activeDiffFileNodes[0];
  if (!node) return;
  const files = normalizeDiffFiles(node);
  if (!files.length) return;
  const idx = resolveDiffFileSelectedIdx(node, selectedDiffFileById, form, files);
  const file = files[idx] ?? files[0]!;
  const tableLines = Math.min(node.max_rows ?? 14, files.length) + 4;
  const target = cleanSingle(file.path);
  return { target, location: resolveDiffHunkLocation(target, file.diff, Math.max(0, scrollTop - tableLines)) };
}

function resolveFocusedCommentTarget(state: CanvasState) {
  const { activeTableIds, form, selectedContext, selectedRowByTable, activeDiff } = state;
  const selected = (id: string) => rowLocation(id, selectedContext[id], (selectedRowByTable[id] ?? 0) + 1);
  const scrollTop = state.scrollBoxRef.current?.scrollTop ?? 0;
  const file = diffFileLocation(state, scrollTop);
  if (file) return file;
  if (activeTableIds.length) return selected(activeTableIds[0]!);
  if (activeDiff) {
    const { diff, target } = filteredDiff(activeDiff, { form, selected: selectedContext });
    const name = cleanSingle(target ?? "diff") || "diff";
    return { target: name, location: resolveDiffHunkLocation(name, diff, scrollTop) };
  }
  for (const id of ["findings", "files", "options"]) {
    if (selectedContext[id]) return selected(id);
  }
  const first = Object.keys(selectedContext)[0];
  if (first) return selected(first);
  return canvasLocation(state);
}

function canvasLocation({ activeTab, spec }: CanvasState) {
  return {
    target: cleanSingle(activeTab?.id ?? spec?.canvas_id ?? "canvas"),
    location: cleanSingle(activeTab?.label ?? spec?.title ?? "canvas"),
  };
}

function usePinnedComments(
  { canvasId, commentsOutPath, noBus = false, onFlushComments, spawnFn, specPath }: AppProps,
  { spec, showToast }: CanvasState,
) {
  const [pinnedComments, setPinnedComments] = useState<PinnedComment[]>([]);
  const flushingCommentsRef = useRef<boolean>(false);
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
      showToast(
        "info",
        `Sending ${batch.length} comment${batch.length === 1 ? "" : "s"} to ${cleanSingle(to)}...`,
      );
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
  return { pinnedComments, setPinnedComments, handleFlushPinnedComments };
}

export function useComments(props: AppProps, state: CanvasState) {
  const { setFocusedInput, showToast } = state;
  const { pinnedComments, setPinnedComments, handleFlushPinnedComments } = usePinnedComments(props, state);
  const [commentComposer, setCommentComposer] = useState<{ target: string; location: string } | null>(null);
  const [commentDraft, setCommentDraft] = useState<string>("");
  const commentComposerRef = useRef<{ target: string; location: string } | null>(null);
  const commentDraftRef = useRef<string>("");
  function openCommentComposer() {
    const resolved = resolveFocusedCommentTarget(state);
    setFocusedInput(null);
    commentComposerRef.current = resolved;
    commentDraftRef.current = "";
    setCommentDraft("");
    setCommentComposer(resolved);
  }

  function closeComposer() {
    commentComposerRef.current = null;
    commentDraftRef.current = "";
    setCommentComposer(null);
    setCommentDraft("");
  }

  function cancelCommentComposer() {
    closeComposer();
    showToast("info", "Comment cancelled");
  }

  function commitPinnedComment() {
    const targetCtx = commentComposerRef.current;
    if (!targetCtx) return;
    const rawText = commentDraftRef.current;
    closeComposer();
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
    showToast("success", `Pinned on ${nextComment.target} [${nextCount} comment${nextCount === 1 ? "" : "s"}]`);
  }

  function updateDraft(nextVal: string) {
    const cleanVal = clampString(cleanSingle(nextVal), 2048);
    commentDraftRef.current = cleanVal;
    setCommentDraft(cleanVal);
  }

  return {
    commentComposer,
    commentDraft,
    commentComposerRef,
    openCommentComposer,
    cancelCommentComposer,
    commitPinnedComment,
    updateDraft,
    handleFlushPinnedComments,
    pinnedCount: pinnedComments.length,
  };
}

type Comments = ReturnType<typeof useComments>;
interface ViewProps {
  state: CanvasState;
  comments: Comments;
}

function headerStatus({ termWidth, specErrors, reloadCount, lastReloadMs }: CanvasState) {
  if (termWidth < 26) return specErrors ? "!" : "●";
  if (specErrors) return "● err";
  return reloadCount > 0 ? `● ${lastReloadMs}ms` : "● live";
}

function headerLabels({ spec, theme, termWidth, isTiny, isCompact }: CanvasState, pinnedCount: number) {
  const title = cleanSingle(spec?.title ?? "rex-canvas");
  const subtitle = spec?.subtitle ? cleanSingle(spec.subtitle) : undefined;
  const badge = spec?.badge;
  const badgePal = toneStyle(badge?.tone ?? "accent", theme);
  const dangerPal = toneStyle("danger", theme);
  const badgeText = badge ? clipText(cleanSingle(badge.text), isTiny ? 6 : isCompact ? 10 : 16) : "";
  const showHeaderBadge = Boolean(badge && termWidth >= 24);
  const pinnedBadgeText =
    pinnedCount > 0
      ? termWidth < 36
        ? `[${pinnedCount}c]`
        : `[${pinnedCount} comment${pinnedCount === 1 ? "" : "s"}]`
      : "";
  return { title, subtitle, badgePal, dangerPal, badgeText, showHeaderBadge, pinnedBadgeText };
}

function HeaderBar({ state, comments }: ViewProps) {
  const { theme, termWidth, termHeight, specErrors } = state;
  const { title, subtitle, badgePal, dangerPal, badgeText, showHeaderBadge, pinnedBadgeText } = headerLabels(
    state,
    comments.pinnedCount,
  );
  return (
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
          <text
            fg={toneStyle("accent", theme).fg}
            attributes={TextAttributes.BOLD}
            selectable={false}
            flexShrink={0}
          >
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
              <text
                fg={theme.tones.accent.badgeFg}
                attributes={TextAttributes.BOLD}
                selectable={false}
                wrapMode="none"
              >
                {pinnedBadgeText}
              </text>
            </box>
          ) : null}
        </box>
        <text fg={specErrors ? dangerPal.fg : theme.textMuted} selectable={false} flexShrink={0}>
          {headerStatus(state)}
        </text>
      </box>
      {subtitle && termHeight >= 10 ? (
        <text fg={theme.textSecondary} wrapMode="none" truncate width="100%">
          {subtitle}
        </text>
      ) : null}
    </box>
  );
}

function TabStrip({ state }: ViewProps) {
  const { tabs, clampedTabIdx, theme, isNarrow, innerViewportWidth, switchToTab } = state;
  if (!tabs.length) return null;
  return (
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
  );
}

function SpecErrorCard({ state }: ViewProps) {
  const { specErrors, theme, termWidth } = state;
  if (!specErrors) return null;
  const dangerPal = toneStyle("danger", theme);
  return (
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
  );
}

function CommentComposer({ state, comments }: ViewProps) {
  const { theme, innerViewportWidth } = state;
  const { commentComposer, commentDraft, updateDraft, commitPinnedComment } = comments;
  if (!commentComposer) return null;
  return (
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
          Math.max(12, innerViewportWidth - 6),
        )}
        focused={true}
        width="100%"
        backgroundColor={theme.bgInputFocused}
        focusedBackgroundColor={theme.bgInputFocused}
        textColor={theme.textBright}
        focusedTextColor={theme.textBright}
        placeholderColor={theme.textMuted}
        onInput={updateDraft}
        onSubmit={commitPinnedComment}
      />
    </box>
  );
}

function ToastBar({ state }: ViewProps) {
  const { theme, toast } = state;
  if (!toast) return null;
  const toastPal = toneStyle(toast.tone, theme);
  return (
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
  );
}

function contextLabel({ isNarrow, activeDiffFileNodes, activeTableIds }: CanvasState) {
  if (activeDiffFileNodes.length) return "p/n file";
  if (activeTableIds.length) return isNarrow ? "↑↓" : "↑↓ row";
  return null;
}

function buildDefaultFooter(state: CanvasState, pinnedCount: number) {
  const { spec, isNarrow, tabs } = state;
  const tabCount = Math.min(9, tabs.length);
  const showCommentHint = pinnedCount > 0 || ["pr", "audit", "decide"].includes(spec?.view ?? "");
  const contextHint = contextLabel(state);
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
}

function FooterBar({ state, comments }: ViewProps) {
  const { focusedInput, theme, isCompact, isNarrow, spec } = state;
  const { commentComposer, pinnedCount } = comments;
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
          : buildDefaultFooter(state, pinnedCount);
  return (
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
  );
}

export function CanvasView(props: ViewProps) {
  const { state } = props;
  const { theme, setFocusedInput, scrollBoxRef, spec, activeTab, innerViewportWidth } = state;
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
      <HeaderBar {...props} />
      <TabStrip {...props} />
      <SpecErrorCard {...props} />
      <scrollbox ref={scrollBoxRef} scrollY flexGrow={1} width="100%" backgroundColor={theme.bgRoot}>
        <box flexDirection="column" gap={1} paddingTop={1} paddingBottom={1} width="100%">
          {spec?.body?.map((node, idx) => renderNode(state, node, `body.${idx}`, innerViewportWidth))}
          {activeTab?.body.map((node, idx) =>
            renderNode(state, node, `tab.${activeTab.id}.${idx}`, innerViewportWidth),
          )}
        </box>
      </scrollbox>
      <CommentComposer {...props} />
      <ToastBar {...props} />
      <FooterBar {...props} />
    </box>
  );
}
