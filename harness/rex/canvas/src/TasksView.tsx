import path from "node:path";
import { TextAttributes, type KeyEvent, type ScrollBoxRenderable } from "@opentui/core";
import { useKeyboard, useTerminalDimensions } from "@opentui/react";
import { useEffect, useRef, useState } from "react";
import {
  copyTask,
  defaultSpawn,
  dispatchTask,
  TASKS_DISABLED_MESSAGE,
  type SpawnFn,
  type TaskAction,
  type TasksRuntime,
} from "./actions.ts";
import { MAX_SPEC_BYTES, stripTerminalEscapes } from "./sanitize.ts";
import { parseAndValidateSpec, type RexCanvasSpec, type RexNode, type Scalar, type Tone } from "./schema.ts";
import type { CanvasTheme } from "./theme.ts";

type Table = Extract<RexNode, { type: "table" }>;
type Row = Record<string, Scalar>;
type Entry = { lane: string; row: Row };
const scopes = ["all", "work", "personal"];
const bold = TextAttributes.BOLD;

function cell(value: Scalar | undefined, multi = false) {
  return stripTerminalEscapes(String(value ?? ""), { singleLine: !multi }).replace(/\u2014/g, "-");
}

interface TasksProps {
  spec: RexCanvasSpec;
  theme: CanvasTheme;
  runtime?: TasksRuntime;
  spawn?: SpawnFn;
  noBus: boolean;
  error?: string;
  toast: { tone: Tone; message: string } | null;
  notify: (tone: Tone, message: string) => void;
}

function Reticle({ bottom, theme }: { bottom?: boolean; theme: CanvasTheme }) {
  return (
    <box flexDirection="row" height={1} flexShrink={0} gap={1}>
      <text fg={theme.borderMuted}>{bottom ? "└" : "┌"}</text>
      <box flexGrow={1} border={["top"]} borderColor={theme.borderMuted} />
      <text fg={theme.borderMuted}>{bottom ? "┘" : "┐"}</text>
    </box>
  );
}

function Inspect({ entry, theme: t, roomy }: { entry: Entry; theme: CanvasTheme; roomy: boolean }) {
  const { lane, row } = entry;
  const section = { border: ["top"] as ["top"], borderColor: t.borderSubtle, paddingY: roomy ? 1 : 0 };
  return (
    <box width="100%" flexShrink={0}>
      <text fg={t.textPrimary} attributes={bold}>
        INSPECT // {cell(row.title)}
      </text>
      <box {...section}>
        <text fg={t.textMuted}>
          {`SOURCE: ${cell(row.source) || "-"}   CLAIMED: ${cell(row.claimed_by) || "human"}`}
        </text>
      </box>
      {lane === "approve_review" ? (
        <>
          <box {...section}>
            <text fg={t.textPrimary} attributes={bold}>
              VERIFICATION RECEIPT
            </text>
            {cell(row.receipt, true)
              .split("\n")
              .slice(0, 100)
              .map((line, i) => (
                <text key={i} fg={line ? t.textPrimary : t.textMuted}>
                  {line.startsWith("[PASS]") ? <span fg={t.diffAddedFg}>[PASS]</span> : null}
                  {line.replace(/^\[PASS\]/, "") || "No proof supplied"}
                </text>
              ))}
          </box>
          <box {...section}>
            <text fg={t.textPrimary} attributes={bold}>
              DIFF &amp; REPLY DRAFT
            </text>
            {cell(row.diff_snippet, true)
              .split("\n")
              .slice(0, 1200)
              .map((line, i) => (
                <text
                  key={i}
                  fg={line.startsWith("+") ? t.diffAddedFg : line.startsWith("-") ? t.diffRemovedFg : t.textMuted}
                >
                  {line}
                </text>
              ))}
          </box>
          {row.reply_draft ? (
            <box border borderColor={t.borderSubtle} paddingX={1}>
              <text fg={t.textPrimary}>{`Reply: "${cell(row.reply_draft, true)}"`}</text>
            </box>
          ) : null}
        </>
      ) : lane === "blocked" ? (
        <box {...section}>
          <text fg={t.borderFocused} attributes={bold}>
            BLOCKED REASON
          </text>
          <text fg={t.textPrimary}>{cell(row.blocked_reason, true) || "No reason supplied"}</text>
          <text fg={t.textMuted}>HOST: {cell(row.blocked_host) || "-"}</text>
          <text fg={t.borderFocused}>Steer | To Hands in Tasks</text>
        </box>
      ) : (
        <box {...section}>
          <text fg={t.textPrimary} attributes={bold}>
            EXTRACTED MESSAGE
          </text>
          <text fg={t.textPrimary}>{cell(row.excerpt, true) || "No excerpt supplied"}</text>
          <text fg={t.textMuted}>
            DUE: {cell(row.due_label) || "-"} SCOPE: {cell(row.scope).toUpperCase()} PROJECT:{" "}
            {cell(row.project) || "-"}
          </text>
          <text fg={t.borderFocused}>[x] done [h] hand to agent [c] copy</text>
        </box>
      )}
    </box>
  );
}

function Details({ tables, theme: t, scope }: { tables: Table[]; theme: CanvasTheme; scope: string }) {
  return tables.map((table) => {
    const rows = table.rows.filter((row) => scope === "all" || !row.scope || row.scope === scope);
    return (
      <box key={table.id} paddingX={1} paddingBottom={1} flexShrink={0}>
        <text fg={t.borderFocused} attributes={bold}>
          {cell(table.title)}
        </text>
        {!rows.length ? <text fg={t.textMuted}>No details available</text> : null}
        {rows.map((r, i) => {
          if (table.id === "projects")
            return (
              <box key={i} border={["top"]} borderColor={t.borderSubtle}>
                <text fg={t.textPrimary} attributes={bold}>
                  {cell(r.name)} <span fg={t.textMuted}>{cell(r.scope).toUpperCase()}</span>
                </text>
                <text fg={r.status === "blocked" ? t.borderFocused : t.textMuted}>
                  {cell(r.status).toUpperCase()} {cell(r.due_label)}{" "}
                  <span fg={t.diffAddedFg}>{cell(r.progress)}</span>
                </text>
                <text fg={t.textPrimary}>{cell(r.counts)}</text>
              </box>
            );
          if (table.id === "connectors")
            return (
              <text key={i} fg={t.textPrimary}>
                <span fg={r.status === "LIVE" ? t.diffAddedFg : t.borderFocused}>● {cell(r.status)}</span>{" "}
                {cell(r.label)} {cell(r.detail)}
              </text>
            );
          if (table.id === "promoted")
            return (
              <text key={i} fg={t.textPrimary}>
                <span fg={t.textMuted}>{cell(r.route)}</span> {cell(r.title)}
              </text>
            );
          return (
            <text key={i} fg={t.textPrimary}>
              {cell(r.category)} {cell(r.count)}
            </text>
          );
        })}
      </box>
    );
  });
}

function useTaskBoard({ spec, runtime = {}, error }: TasksProps) {
  const { width, height } = useTerminalDimensions();
  const targetChanged = runtime.target !== spec.initial_form.tasks_target;
  const problem = runtime.disabled
    ? `${TASKS_DISABLED_MESSAGE}.`
    : targetChanged
      ? "Tasks source changed. Close and reopen the pane to enable actions."
      : error;
  const stacked = width < 88;
  const roomy = !stacked && height >= 30;
  const [snapshot, setSnapshot] = useState(spec);
  const [scope, setScope] = useState(String(spec.initial_form.scope));
  const [tab, setTab] = useState(0);
  const [selected, setSelected] = useState<Scalar>();
  const [removed, setRemoved] = useState<Scalar[]>([]);
  const [wins, setWins] = useState(Number(spec.initial_form.wins_today) || 0);
  const queue = useRef<ScrollBoxRenderable>(null);
  const detail = useRef<ScrollBoxRenderable>(null);
  // validateSpec checks the three tabs, ordered tables and unique board IDs.
  const tabs = snapshot.tabs!;
  const lanes = (tabs[0].body as Table[]).map((table) => ({
    ...table,
    rows: table.rows.filter((r) => !removed.includes(r.id) && (scope === "all" || r.scope === scope)),
  }));
  const entries = lanes.flatMap(({ id, rows }) => rows.map((row) => ({ lane: id, row })));
  const current =
    entries.find((e) => e.row.id === selected) ?? entries.find((e) => e.lane === "approve_review") ?? entries[0];
  const id = current?.row.id;
  const blocked = lanes[2].rows.length;

  useEffect(() => {
    if (!tab && id) queue.current?.scrollChildIntoView(`task-${id}`, { inset: stacked ? 0 : 1 });
    detail.current?.scrollTo(0);
  }, [id, tab, scope, width, height, stacked]);
  return {
    width,
    height,
    stacked,
    roomy,
    problem,
    scope,
    setScope,
    tab,
    setTab,
    setSelected,
    setRemoved,
    wins,
    setWins,
    snapshot,
    setSnapshot,
    tabs,
    lanes,
    entries,
    current,
    id,
    blocked,
    queue,
    detail,
  };
}

type Board = ReturnType<typeof useTaskBoard>;

function useTaskActions({ runtime = {}, spawn, noBus, notify }: TasksProps, board: Board) {
  const { problem, scope, setSnapshot, setWins, setRemoved, setScope, setSelected } = board;
  const busy = useRef(false);
  async function run(operation: () => Promise<void>) {
    if (busy.current) return;
    busy.current = true;
    try {
      await operation();
    } catch (err) {
      notify("danger", cell(err instanceof Error ? err.message : String(err)));
    } finally {
      busy.current = false;
    }
  }

  async function refresh(next: string) {
    if (problem) return;
    if (runtime.live) {
      const argv = [path.resolve(import.meta.dir, "../../rex-canvas"), "tasks", "--dry-run", "--scope", next];
      if (runtime.cli) argv.push("--cli", runtime.cli);
      if (runtime.db) argv.push("--db", runtime.db);
      const res = await (spawn ?? defaultSpawn)(argv, undefined, MAX_SPEC_BYTES);
      const parsed = parseAndValidateSpec(res.stdout);
      if (res.exitCode || !parsed.ok || parsed.spec.view !== "tasks") throw new Error("Could not refresh Tasks");
      setSnapshot(parsed.spec);
      setWins(Number(parsed.spec.initial_form.wins_today) || 0);
      setRemoved([]);
    }
    setScope(next);
    if (scope !== next) setSelected(undefined);
  }

  function actOnTask(k: string, current: Entry) {
    const { row, lane } = current;
    if (k === "c") {
      void run(async () => {
        const result = await copyTask(cell(row.reply_draft || row.excerpt || row.title, true), spawn);
        notify(result.tone, result.message);
      });
      return;
    }
    const action: TaskAction | undefined =
      k === "x" ? "complete" : k === "a" ? "approve" : k === "h" ? "handoff" : undefined;
    if (!action) return;
    if (lane !== (action === "approve" ? "approve_review" : "my_hands")) {
      notify("warning", action === "approve" ? "Select an approval first" : "Select a My Hands task first");
      return;
    }
    void run(async () => {
      const result = await dispatchTask(action, row.id, runtime, spawn, noBus);
      notify(result.tone, result.message);
      if (!result.changed) return;
      setRemoved((prev) => [...prev, row.id]);
      if (action !== "handoff") setWins((n) => n + 1);
      if (runtime.live) await refresh(scope);
    });
  }

  return { actOnTask, changeScope: (next: string) => void run(() => refresh(next)) };
}

function moveTaskCursor(k: string, { tab, detail, current, entries, setSelected }: Board) {
  const step = k === "j" || k === "down" ? 1 : -1;
  if (tab) detail.current?.scrollBy(step);
  else if (current)
    setSelected(entries[(entries.indexOf(current) + step + entries.length) % entries.length].row.id);
}

function navigateTaskBoard(k: string, { tab, setTab, detail }: Board) {
  if (["p", "g", "escape", "1", "2", "3"].includes(k)) {
    const next = k === "p" || k === "2" ? 1 : k === "g" || k === "3" ? 2 : 0;
    setTab(next === tab ? 0 : next);
  } else if (k === "pageup" || k === "pagedown") {
    detail.current?.scrollBy(k === "pageup" ? -1 : 1, "viewport");
  } else return false;
  return true;
}

function nextScope(scope: string, key: KeyEvent) {
  const step = key.shift || key.name === "left" ? -1 : 1;
  return scopes[(scopes.indexOf(scope) + step + scopes.length) % scopes.length];
}

function useTaskKeyboard(board: Board, actions: ReturnType<typeof useTaskActions>, live?: boolean) {
  const { scope, tab, current, problem } = board;
  const { changeScope, actOnTask } = actions;
  useKeyboard((key: KeyEvent) => {
    if (key.eventType === "release" || key.meta || key.ctrl || key.option) return;
    const k = key.name;
    if (["tab", "left", "right"].includes(k)) {
      return changeScope(nextScope(scope, key));
    }
    if (k === "r" && live) return changeScope(scope);
    if (navigateTaskBoard(k, board)) return;
    if (["j", "k", "down", "up"].includes(k)) return moveTaskCursor(k, board);
    if (!tab && current && !problem && key.eventType !== "repeat") actOnTask(k, current);
  });
}

interface BoardProps {
  board: Board;
  theme: CanvasTheme;
}

function TaskHeader({ board, theme: t, changeScope }: BoardProps & { changeScope: (scope: string) => void }) {
  const { scope, width, snapshot, wins, blocked } = board;
  const lens = (
    <box flexDirection="row" gap={2}>
      {scopes.map((s) => (
        <text key={s} fg={s === scope ? t.borderFocused : t.textMuted} onMouseDown={() => changeScope(s)}>
          {s === scope ? `[${s.toUpperCase()}]` : s.toUpperCase()}
        </text>
      ))}
    </box>
  );
  return (
    <box border borderColor={t.borderSubtle} paddingX={1} flexShrink={0}>
      <box flexDirection="row" justifyContent="space-between">
        <text fg={t.textPrimary} attributes={bold}>
          {width < 44 ? "TASKS" : cell(snapshot.title)}
        </text>
        {width >= 72 ? lens : null}
        <text fg={t.diffAddedFg}>
          {`● ${wins} WINS  `}
          <span fg={blocked ? t.borderFocused : t.textMuted}>{blocked} BLOCKED</span>
        </text>
      </box>
      {width < 72 ? lens : null}
    </box>
  );
}

function TaskLane({ board, theme: t, table }: BoardProps & { table: Table }) {
  const { height, roomy, id, setSelected } = board;
  const { id: lane, rows } = table;
  const hands = lane === "my_hands";
  const paused = lane === "blocked";
  const n = rows.length;
  return (
    <box
      paddingX={1}
      paddingTop={roomy ? 1 : 0}
      paddingBottom={height >= 34 && roomy ? 1 : 0}
      flexShrink={0}
      border={hands ? [] : ["top"]}
      borderColor={t.borderSubtle}
    >
      <box flexDirection="row" justifyContent="space-between" marginBottom={roomy ? 1 : 0}>
        <text attributes={bold} fg={paused ? t.borderFocused : t.textPrimary}>
          {hands ? `MY HANDS (${n}/5)` : !paused ? `APPROVE (${n})` : `BLOCKED (${n})`}
        </text>
        {hands ? (
          <text fg={t.borderFocused}>
            [{"■".repeat(Math.min(5, n))}
            <span fg={t.textMuted}>{"_".repeat(Math.max(0, 5 - n))}</span>]
          </text>
        ) : null}
      </box>
      {rows.map((r) => {
        const active = r.id === id;
        return (
          <box
            key={String(r.id)}
            id={`task-${r.id}`}
            flexDirection="row"
            height={1}
            backgroundColor={active ? t.bgRowSelected : t.bgRoot}
            onMouseDown={() => setSelected(r.id)}
          >
            <text flexShrink={0} fg={active || paused ? t.borderFocused : t.textMuted}>
              {hands ? "[ ] " : paused ? "! " : active ? "▸ " : "  "}
            </text>
            <text
              fg={active ? t.borderFocused : t.textPrimary}
              truncate
              wrapMode="none"
              flexGrow={1}
              flexShrink={1}
              minWidth={0}
            >
              {cell(r.title)}
            </text>
            <text fg={t.textMuted} flexShrink={0}>
              {" "}
              {cell(paused ? r.blocked_host : r.source_type)
                .slice(0, 7)
                .padEnd(6)}{" "}
            </text>
            <text fg={hands && r.urgent ? t.diffRemovedFg : t.textMuted} flexShrink={0}>
              {(hands ? cell(r.due_label) : !paused ? "READY" : "PAUSED").slice(0, 8).padEnd(6)}
            </text>
          </box>
        );
      })}
    </box>
  );
}

function TaskBoard({ board, theme: t }: BoardProps) {
  const { stacked, queue, lanes, detail, roomy, height, current, snapshot } = board;
  return (
    <box flexGrow={1} minHeight={0} flexDirection={stacked ? "column" : "row"} gap={stacked ? 0 : 2}>
      <scrollbox
        ref={queue}
        border
        borderColor={t.borderSubtle}
        width={stacked ? "100%" : "42%"}
        height={stacked ? "43%" : "100%"}
        flexShrink={0}
      >
        {lanes.map((table) => (
          <TaskLane key={table.id} board={board} theme={t} table={table} />
        ))}
      </scrollbox>
      <box flexGrow={1} minWidth={0} minHeight={0}>
        <Reticle theme={t} />
        <scrollbox
          ref={detail}
          border={["left", "right"]}
          borderColor={t.borderMuted}
          flexGrow={1}
          minHeight={0}
          contentOptions={{ paddingX: 1, paddingTop: roomy && height >= 32 ? 1 : 0 }}
        >
          {current ? (
            <Inspect entry={current} theme={t} roomy={roomy} />
          ) : (
            <text fg={t.textMuted}>{cell(snapshot.subtitle) || "No tasks in this scope."}</text>
          )}
        </scrollbox>
        <Reticle bottom theme={t} />
      </box>
    </box>
  );
}

export function TasksView(props: TasksProps) {
  const { theme: t, toast, runtime } = props;
  const board = useTaskBoard(props);
  const { width, roomy, tab, snapshot, detail, tabs, scope, problem } = board;
  const actions = useTaskActions(props, board);
  useTaskKeyboard(board, actions, runtime?.live);
  const footer = tab ? "[j/k] scroll  [esc] board  [p] projects  [g] gate  [tab] scope" : cell(snapshot.footer);
  return (
    <box width="100%" height="100%" paddingX={width >= 60 ? 1 : 0} backgroundColor={t.bgRoot} gap={roomy ? 1 : 0}>
      <TaskHeader board={board} theme={t} changeScope={actions.changeScope} />
      {tab ? (
        <scrollbox key={tab} ref={detail} flexGrow={1} border borderColor={t.borderSubtle}>
          <Details tables={tabs[tab].body as Table[]} theme={t} scope={scope} />
        </scrollbox>
      ) : (
        <TaskBoard board={board} theme={t} />
      )}
      {problem || toast ? (
        <text
          fg={problem || toast?.tone === "danger" ? t.diffRemovedFg : t.borderFocused}
          truncate
          wrapMode="none"
        >
          {cell(problem || toast?.message)}
        </text>
      ) : null}
      <box border={["top"]} borderColor={t.borderSubtle} flexShrink={0}>
        <text fg={t.textMuted}>
          {footer.split(/(\[[^\]]+\])/).map((part, i) => (
            <span key={i} fg={part.startsWith("[") ? t.borderFocused : t.textMuted}>
              {part}
            </span>
          ))}
        </text>
      </box>
    </box>
  );
}
