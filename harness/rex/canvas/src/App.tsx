import { existsSync, statSync, watch, type FSWatcher } from "node:fs";
import path from "node:path";
import { SyntaxStyle, type KeyEvent, type ScrollBoxRenderable } from "@opentui/core";
import { useKeyboard, useRenderer, useTerminalDimensions } from "@opentui/react";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import {
  executeAction,
  type ActionCallbacks,
  type TasksRuntime,
} from "./actions.ts";
import { CanvasView, useComments } from "./CanvasNodes.tsx";
import { collectSpecDiffFileCounts, normalizeDiffFiles, resolveDiffFileSelectedIdx } from "./diff.ts";
import {
  activeControls,
  clampSelection,
  tableCounts,
  cleanSingle,
  collectSpecTables,
  extractInlineDefaults,
  mergeDefaults,
  selectedRows,
  type Form,
  type NodeOf,
  type Selection,
} from "./layout.ts";
import { MAX_SPEC_BYTES, isSafeIdentifier, readBoundedUtf8File } from "./sanitize.ts";
import { parseAndValidateSpec, type RexCanvasSpec, type RexAction, type Tone } from "./schema.ts";
import { TasksView } from "./TasksView.tsx";
import { getMarkdownSyntaxStyles, getTheme, TASKS_THEME } from "./theme.ts";
import type { AppProps, CanvasState } from "./view_types.ts";

export type { AppProps, CanvasState } from "./view_types.ts";

const SCROLL_STEP_LINES = 3;

function useAppearance(spec: RexCanvasSpec | null) {
  const renderer = useRenderer();
  const { width: rawTermWidth, height: rawTermHeight } = useTerminalDimensions();
  const termWidth = Math.max(12, rawTermWidth || 80);
  const termHeight = Math.max(6, rawTermHeight || 24);
  const isNarrow = termWidth < 62;
  const isCompact = termWidth < 50;
  const isTiny = termWidth < 28 || termHeight < 12;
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
  const markdownStyle = useMemo(() => {
    const owner = renderer?.nativeScene;
    if (!owner) return null;
    try {
      return SyntaxStyle.fromStyles(getMarkdownSyntaxStyles(theme), owner);
    } catch {
      return null;
    }
  }, [renderer?.nativeScene, theme]);
  const innerViewportWidth = Math.max(8, termWidth - 4);
  return {
    renderer,
    termWidth,
    termHeight,
    isNarrow,
    isCompact,
    isTiny,
    innerViewportWidth,
    isTasks,
    theme,
    markdownStyle,
  };
}

function useToast() {
  const [toast, setToast] = useState<{ tone: Tone; message: string } | null>(null);
  const toastTimerRef = useRef<ReturnType<typeof setTimeout> | null>(null);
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
  return { toast, showToast };
}

function useSpec(initialSpec?: RexCanvasSpec) {
  const [spec, setSpec] = useState<RexCanvasSpec | null>(() => initialSpec ?? null);
  const [specErrors, setSpecErrors] = useState<string[] | null>(null);
  const [reloadCount, setReloadCount] = useState<number>(0);
  const [lastReloadMs, setLastReloadMs] = useState<number>(0);
  const [activeTabIdx, setActiveTabIdx] = useState<number>(0);
  const [focusedInput, setFocusedInput] = useState<string | null>(null);

  const [form, setForm] = useState<Form>(() => (initialSpec ? extractInlineDefaults(initialSpec) : {}));
  const prevDefaultsRef = useRef(form);
  const [selectedRowByTable, setSelectedRowByTable] = useState<Selection>(() =>
    initialSpec ? clampSelection(tableCounts(initialSpec)) : {},
  );
  const [selectedDiffFileById, setSelectedDiffFileById] = useState<Selection>(() =>
    initialSpec ? clampSelection(collectSpecDiffFileCounts(initialSpec)) : {},
  );
  const applyNewSpec = useCallback((nextSpec: RexCanvasSpec, elapsedMs: number) => {
    const nextDefaults = extractInlineDefaults(nextSpec);
    const prevDefaults = prevDefaultsRef.current;

    setSpec(nextSpec);
    setSpecErrors(null);
    setLastReloadMs(Math.max(1, Math.round(elapsedMs)));
    setReloadCount((c) => c + 1);
    setForm((current) => mergeDefaults(current, prevDefaults, nextDefaults));
    prevDefaultsRef.current = nextDefaults;
    const tables = tableCounts(nextSpec);
    const diffCounts = collectSpecDiffFileCounts(nextSpec);
    setSelectedRowByTable((prev) => clampSelection(tables, prev));
    setSelectedDiffFileById((prev) => clampSelection(diffCounts, prev));
    const last = Math.max(0, (nextSpec.tabs?.length ?? 0) - 1);
    setActiveTabIdx((idx) => Math.min(idx, last));
  }, []);
  const selectedContext = useMemo(() => selectedRows(spec, selectedRowByTable), [spec, selectedRowByTable]);
  const controls = useMemo(() => activeControls(spec, activeTabIdx), [spec, activeTabIdx]);
  return {
    spec,
    specErrors,
    setSpecErrors,
    reloadCount,
    lastReloadMs,
    setActiveTabIdx,
    focusedInput,
    setFocusedInput,
    form,
    setForm,
    selectedRowByTable,
    setSelectedRowByTable,
    selectedDiffFileById,
    setSelectedDiffFileById,
    applyNewSpec,
    selectedContext,
    ...controls,
  };
}

type SpecState = ReturnType<typeof useSpec>;
type ShowToast = ReturnType<typeof useToast>["showToast"];

function useSpecLoader({ specPath }: AppProps, { applyNewSpec, setSpecErrors }: SpecState, showToast: ShowToast) {
  const lastStatSigRef = useRef<string>("");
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
    [specPath, applyNewSpec, showToast, setSpecErrors],
  );
  return { lastStatSigRef, loadFromDisk };
}

function useSpecWatcher(
  { specPath, pollIntervalMs = 250, watch: watchEnabled = true, watchDebounceMs }: AppProps,
  { loadFromDisk, lastStatSigRef }: ReturnType<typeof useSpecLoader>,
) {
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
  }, [specPath, pollIntervalMs, watchEnabled, watchDebounceMs, loadFromDisk, lastStatSigRef]);
}

function useNavigation(state: SpecState, termHeight: number) {
  const { tabs, clampedTabIdx, setFocusedInput, setActiveTabIdx, setSelectedDiffFileById, setForm } = state;
  const scrollBoxRef = useRef<ScrollBoxRenderable | null>(null);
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
    [termHeight],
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
    [tabs.length, clampedTabIdx, resetScrollTop, setFocusedInput, setActiveTabIdx],
  );

  const selectDiffFile = useCallback(
    (node: NodeOf<"diff_files">, files: ReturnType<typeof normalizeDiffFiles>, nextIdx: number) => {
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
    [resetScrollTop, setSelectedDiffFileById, setForm],
  );
  return { scrollBoxRef, scrollLines, scrollHalfPage, resetScrollTop, switchToTab, selectDiffFile };
}

function useCanvasState(props: AppProps): CanvasState {
  const { spawnFn, onQuit } = props;
  const state = useSpec(props.initialSpec);
  const { form, selectedContext, setForm } = state;
  const appearance = useAppearance(state.spec);
  const { renderer } = appearance;
  const { toast, showToast } = useToast();
  const loader = useSpecLoader(props, state, showToast);
  useSpecWatcher(props, loader);
  const { loadFromDisk } = loader;
  const navigation = useNavigation(state, appearance.termHeight);
  const handleAction = useCallback(
    async (action: RexAction) => {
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
      const res = await executeAction(action, { form, selected: selectedContext }, callbacks);
      showToast(res.tone, res.message);
    },
    [form, selectedContext, loadFromDisk, spawnFn, showToast, setForm],
  );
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
  return { ...state, ...appearance, ...navigation, handleAction, quitApp, loadFromDisk, toast, showToast };
}

type Comments = ReturnType<typeof useComments>;

function handleInputKey(key: KeyEvent, { focusedInput, activeInputNames, setFocusedInput }: CanvasState) {
  if (["escape", "return", "enter"].includes(key.name)) return setFocusedInput(null);
  if (key.name !== "tab" || focusedInput === null) return;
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

function tabKey(name: string, { tabs, switchToTab, clampedTabIdx }: CanvasState) {
  if (!tabs.length) return false;
  const num = Number(name);
  if (Number.isInteger(num) && num >= 1 && num <= Math.min(9, tabs.length)) switchToTab(num - 1);
  else if (name === "left" || name === "[") switchToTab(clampedTabIdx - 1);
  else if (name === "right" || name === "]") switchToTab(clampedTabIdx + 1);
  else return false;
  return true;
}

function stepDiffFile(state: CanvasState, delta: number) {
  const { activeDiffFileNodes, selectedDiffFileById, form, selectDiffFile } = state;
  if (activeDiffFileNodes.length === 0) return;
  const target = activeDiffFileNodes[0]!;
  const files = normalizeDiffFiles(target);
  if (files.length <= 1) return;
  const curIdx = resolveDiffFileSelectedIdx(target, selectedDiffFileById, form, files);
  selectDiffFile(target, files, curIdx + delta);
}

function stepSelection(state: CanvasState, delta: number) {
  const { spec, activeTableIds, activeDiffFileNodes, scrollLines, setSelectedRowByTable } = state;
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
    stepDiffFile(state, delta);
    return;
  }
  scrollLines(delta);
}

function navigate(key: KeyEvent, state: CanvasState) {
  const { scrollLines, scrollHalfPage, resetScrollTop, scrollBoxRef } = state;
  if (tabKey(key.name, state)) return;
  switch (key.name) {
    case "j":
      return scrollLines(SCROLL_STEP_LINES);
    case "k":
      return scrollLines(-SCROLL_STEP_LINES);
    case "pagedown":
    case "kppagedown":
      return scrollHalfPage(1);
    case "pageup":
    case "kppageup":
      return scrollHalfPage(-1);
    case "home":
      return resetScrollTop();
    case "end": {
      const sb = scrollBoxRef.current;
      if (sb) sb.scrollTo(Math.max(0, sb.scrollHeight));
      return;
    }
  }
  if (["n", "."].includes(key.name)) stepDiffFile(state, 1);
  if (["p", ","].includes(key.name)) stepDiffFile(state, -1);
  if (key.name === "up") stepSelection(state, -1);
  if (key.name === "down") stepSelection(state, 1);
}

function handleCanvasKey(key: KeyEvent, state: CanvasState, comments: Comments) {
  const { scrollHalfPage, quitApp, loadFromDisk, spec } = state;
  const { openCommentComposer, handleFlushPinnedComments } = comments;
  if (key.meta || key.option) return;
  if (key.ctrl) {
    if (key.name === "d") {
      scrollHalfPage(1);
    } else if (key.name === "u") {
      scrollHalfPage(-1);
    }
    return;
  }

  if (key.name === "q") return quitApp();
  if (key.name === "r") return loadFromDisk(true);
  if (key.name === "c" && !key.shift && spec !== null) return openCommentComposer();
  if ((key.name === "s" && key.shift) || key.sequence === "S") return void handleFlushPinnedComments();
  navigate(key, state);
}

function useCanvasKeyboard(state: CanvasState, comments: Comments, tasks?: TasksRuntime) {
  const { isTasks, quitApp, loadFromDisk, focusedInput } = state;
  const { commentComposerRef, cancelCommentComposer, commitPinnedComment } = comments;
  useKeyboard((key: KeyEvent) => {
    if (key.eventType === "release") return;

    if (isTasks) {
      if (!key.ctrl && !key.meta && key.name === "q") quitApp();
      if (!tasks?.live && key.name === "r") loadFromDisk(true);
      return;
    }
    if (commentComposerRef.current !== null) {
      if (key.name === "escape") cancelCommentComposer();
      if (key.name === "return" || key.name === "enter") commitPinnedComment();
      return;
    }

    if (focusedInput !== null) return handleInputKey(key, state);
    handleCanvasKey(key, state, comments);
  });
}

export function RexCanvasApp(props: AppProps) {
  const state = useCanvasState(props);
  const comments = useComments(props, state);
  useCanvasKeyboard(state, comments, props.tasks);
  const { spec, isTasks, reloadCount, theme, specErrors, toast, showToast } = state;
  const { tasks, spawnFn, noBus = false } = props;
  if (spec && isTasks) {
    return (
      <TasksView
        key={reloadCount}
        spec={spec}
        runtime={tasks}
        theme={theme}
        spawn={spawnFn}
        noBus={noBus}
        error={specErrors?.[0]}
        toast={toast}
        notify={showToast}
      />
    );
  }
  return <CanvasView state={state} comments={comments} />;
}
