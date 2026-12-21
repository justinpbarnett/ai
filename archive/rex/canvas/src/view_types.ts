import type { ScrollBoxRenderable, SyntaxStyle } from "@opentui/core";
import type { Dispatch, RefObject, SetStateAction } from "react";
import type { PinnedCommentBatchPayload, SpawnFn, TasksRuntime } from "./actions.ts";
import type { normalizeDiffFiles } from "./diff.ts";
import type { Form, NodeOf, Selection } from "./layout.ts";
import type { RexAction, RexCanvasSpec, RexTabSpec, Scalar, Tone } from "./schema.ts";
import type { CanvasTheme } from "./theme.ts";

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

export interface CanvasState {
  spec: RexCanvasSpec | null;
  specErrors: string[] | null;
  setSpecErrors: Dispatch<SetStateAction<string[] | null>>;
  reloadCount: number;
  lastReloadMs: number;
  setActiveTabIdx: Dispatch<SetStateAction<number>>;
  focusedInput: string | null;
  setFocusedInput: Dispatch<SetStateAction<string | null>>;
  form: Form;
  setForm: Dispatch<SetStateAction<Form>>;
  selectedRowByTable: Selection;
  setSelectedRowByTable: Dispatch<SetStateAction<Selection>>;
  selectedDiffFileById: Selection;
  setSelectedDiffFileById: Dispatch<SetStateAction<Selection>>;
  applyNewSpec: (nextSpec: RexCanvasSpec, elapsedMs: number) => void;
  selectedContext: Record<string, Record<string, Scalar>>;
  tabs: RexTabSpec[];
  clampedTabIdx: number;
  activeTab: RexTabSpec | undefined;
  activeDiff: NodeOf<"diff"> | undefined;
  activeInputNames: string[];
  activeTableIds: string[];
  activeDiffFileNodes: NodeOf<"diff_files">[];
  renderer: unknown;
  termWidth: number;
  termHeight: number;
  isNarrow: boolean;
  isCompact: boolean;
  isTiny: boolean;
  innerViewportWidth: number;
  isTasks: boolean;
  theme: CanvasTheme;
  markdownStyle: SyntaxStyle | null;
  scrollBoxRef: RefObject<ScrollBoxRenderable | null>;
  scrollLines: (deltaLines: number) => void;
  scrollHalfPage: (direction: -1 | 1) => void;
  resetScrollTop: () => void;
  switchToTab: (nextIdx: number) => void;
  selectDiffFile: (node: NodeOf<"diff_files">, files: ReturnType<typeof normalizeDiffFiles>, nextIdx: number) => void;
  handleAction: (action: RexAction) => Promise<void>;
  quitApp: () => void;
  loadFromDisk: (forceToast?: boolean) => void;
  toast: { tone: Tone; message: string } | null;
  showToast: (tone: Tone, message: string) => void;
}
