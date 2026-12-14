import { expect, test } from "bun:test";
import { testRender } from "@opentui/react/test-utils";
import { act } from "react";
import { RexCanvasApp } from "../src/App.tsx";
import { copyTask, dispatchTask, type SpawnFn } from "../src/actions.ts";
import { parseAndValidateSpec, validateSpec } from "../src/schema.ts";

(globalThis as Record<string, unknown>).IS_REACT_ACT_ENVIRONMENT = true;

function tasksSpec() {
  const result = Bun.spawnSync([
    import.meta.dir + "/../../rex-canvas",
    "tasks",
    "--input",
    import.meta.dir + "/tasks-board.json",
    "--dry-run",
  ]);
  if (result.exitCode !== 0) throw new Error(result.stderr.toString());
  const parsed = parseAndValidateSpec(result.stdout.toString());
  if (!parsed.ok) throw new Error(parsed.errors.join("\n"));
  return parsed.spec;
}

test("Board, inspection, scope, secondary tabs and keyboard actions", async () => {
  const calls: [string[], string?][] = [];
  const spawn: SpawnFn = async (argv, text) => {
    calls.push([argv, text]);
    return { exitCode: 0, stdout: "", stderr: "" };
  };
  const spec = tasksSpec();
  const setup = await testRender(
    <RexCanvasApp initialSpec={spec} tasks={{ cli: "/test/tasks-cli", db: "/test/todo.db" }} spawnFn={spawn} />,
    { width: 136, height: 30 }
  );
  async function frame(key?: string) {
    if (key)
      await act(async () => {
        if (key === "tab") setup.mockInput.pressTab();
        else setup.mockInput.pressKey(key);
      });
    await act(async () => {
      await setup.renderOnce();
    });
    return setup.captureCharFrame();
  }
  try {
    const board = await frame();
    for (const text of [
      "REX-CANVAS // TASKS",
      "[ALL]",
      "● 2 WINS",
      "1 BLOCKED",
      "MY HANDS (4/5)",
      "[■■■■_]",
      "APPROVE (4)",
      "▸ flyctl",
      "BLOCKED (1)",
      "INSPECT // flyctl",
      "CLAIMED: worker-pro",
      "VERIFICATION RECEIPT",
      "[PASS] ste-lint",
      "DIFF & REPLY DRAFT",
      "-  waitForReady",
      "+  ctx",
      'Reply: "Fixed',
      "[j/k] move",
      "[g] gate",
    ])
      expect(board).toContain(text);
    await frame("c");
    expect(calls[0]).toEqual([["pbcopy"], "Fixed the Linux poll race with a 2s context deadline; -race passes."]);
    const hands = await frame("k");
    expect(hands).toContain("EXTRACTED MESSAGE");
    expect(hands).toContain("Register for classes");
    expect(hands).toContain("PROJECT: Alpha Checkpoint 1");
    await frame("a");
    expect(calls.length).toBe(1);
    await frame("h");
    expect(calls[1][0]).toEqual(["/test/tasks-cli", "handoff", "--task-id", "4", "--db", "/test/todo.db"]);
    expect(await frame("p")).toContain("1 Hands | 0 Approve | 1 Agent");
    const gate = await frame("g");
    for (const text of [
      "● LIVE",
      "PROMOTED TODAY",
      "HEY -> MY HANDS",
      "AUTO-FILTERED NOISE",
      "Newsletters",
      "TTL 14d",
    ]) {
      expect(gate).toContain(text);
    }
    await frame("g");
    await frame("a");
    expect(calls[2][0].slice(1, 4)).toEqual(["approve", "--task-id", "5"]);
    const work = await frame("tab");
    expect(work).toContain("[WORK]");
    expect(work).not.toContain("Canton");
    expect(work).toContain("MY HANDS (1/5)");
    await frame("k");
    await frame("x");
    expect(calls[3][0].slice(1, 4)).toEqual(["complete", "--task-id", "2"]);
    await frame("tab");
    await frame("j");
    expect(await frame("j")).toContain("BLOCKED REASON");
  } finally {
    await act(async () => {
      await setup.dispose();
    });
  }
});

test("small Rex splits stack the inspector", async () => {
  const setup = await testRender(<RexCanvasApp initialSpec={tasksSpec()} />, { width: 58, height: 30 });
  try {
    await act(async () => {
      await setup.renderOnce();
    });
    const board = setup.captureCharFrame();
    expect(board).toContain("▸ flyctl");
    expect(board).toContain("INSPECT // flyctl");
    expect(board).toContain("[g] gate");
  } finally {
    await act(async () => {
      await setup.dispose();
    });
  }
});

test("task IDs fail closed both in watched JSON and immediately before spawning", async () => {
  const spec = tasksSpec();
  const table = spec.tabs![0].body[0];
  if (table.type !== "table") throw new Error("Missing My Hands");
  for (const id of [0, -2, 2.5, true, "3", "1; id", Number.MAX_SAFE_INTEGER + 1]) {
    table.rows[0].id = id;
    expect(validateSpec(spec).ok).toBe(false);
    await expect(
      dispatchTask("approve", id, {}, async () => {
        throw new Error("spawned");
      })
    ).rejects.toThrow("Invalid task ID");
  }
});

test("CLI absence emits a request to chief without reporting a completed mutation", async () => {
  const calls: string[][] = [];
  const spawn: SpawnFn = async (argv) => {
    calls.push(argv);
    return { exitCode: 0, stdout: '{"id":17}', stderr: "" };
  };
  const result = await dispatchTask("handoff", 8, { target: "no-cli" }, spawn);
  expect(calls[0][1]).toBe("send");
  expect(calls[0]).toContain("--to=chief");
  expect(calls[0]).toContain('--body={"action":"handoff","task_id":8}');
  expect(result.message).toContain("rex-bus #17");
  expect(result.changed).toBeUndefined();
  expect((await dispatchTask("handoff", 8, { target: "no-cli" }, spawn, true)).ok).toBe(false);
  expect(calls.length).toBe(1);
});

test("clipboard strips terminal commands and treats shell syntax as literal stdin", async () => {
  const result = await copyTask("$(id)\x1b]52;c;evil\x07\x1b[31m\u2014ok", async (argv, input) => {
    expect(argv).toEqual(["pbcopy"]);
    expect(input).toBe("$(id)-ok");
    return { exitCode: 0, stdout: "", stderr: "" };
  });
  expect(result.ok).toBe(true);
  expect(
    (
      await copyTask("draft", async () => {
        throw new Error("missing");
      })
    ).ok
  ).toBe(false);
});

test("reusing a pane with a different CLI or database disables stale actions", async () => {
  const spec = tasksSpec();
  spec.initial_form.tasks_target = "new";
  const calls: string[][] = [];
  const setup = await testRender(
    <RexCanvasApp
      initialSpec={spec}
      tasks={{ target: "old" }}
      spawnFn={async (argv) => {
        calls.push(argv);
        return { exitCode: 0, stdout: "", stderr: "" };
      }}
    />,
    { width: 120, height: 30 }
  );
  try {
    await act(async () => {
      await setup.renderOnce();
    });
    expect(setup.captureCharFrame()).toContain("Tasks source changed");
    await act(async () => {
      setup.mockInput.pressKey("a");
    });
    expect(calls).toEqual([]);
  } finally {
    await act(async () => {
      await setup.dispose();
    });
  }
});
