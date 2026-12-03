// The Pi extension's orchestration decisions (pi/index.ts, pi/subagent.ts), tested through the helpers they call in
// pi/bridge.ts: index.ts and subagent.ts import Pi's own packages, which CI does not install (zero npm dependencies).
import assert from "node:assert/strict";
import path from "node:path";
import { describe, it } from "node:test";
import { fileURLToPath } from "node:url";

import {
  handleRpcUiRequest,
  patchSkillRead,
  runsStopHook,
  stopBounce,
  subagentFailureNotice,
  type UiContext,
} from "../../pi/bridge.ts";

const ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "../..");

describe("a SKILL.md read in Pi", () => {
  const content = [
    { type: "text", text: "Read ${CLAUDE_SKILL_DIR}/x.md in ${CLAUDE_PROJECT_DIR}, then run /qa-sdet:qa-plan" },
    { type: "image", data: "png" },
  ];

  it("gets Claude's placeholders filled and the Pi host note in front", () => {
    const out = patchSkillRead(ROOT, path.join(ROOT, "skills/qa-verify/SKILL.md"), "/tmp/my proj", content);
    assert.ok(out, "a qa skill's SKILL.md is patched");
    const text = (out[0] as { text: string }).text;
    assert.ok(text.startsWith("[qa-sdet Pi host note]"), text);
    assert.ok(text.includes(`${path.join(ROOT, "skills", "qa-verify")}/x.md in /tmp/my proj`), text);
    assert.ok(text.includes("run /qa-plan") && !text.includes("/qa-sdet:qa-"), text);
    assert.equal(out[1], content[1]); // not text: left as it is
    assert.ok(patchSkillRead(ROOT, "skills/qa-init/SKILL.md", ROOT, content), "a path relative to the cwd");
  });

  it("leaves every other file alone", () => {
    for (const other of ["references/run-setup.md", "skills/qa-verify/other.md", "skills/not-a-skill/SKILL.md", "SKILL.md"]) {
      assert.equal(patchSkillRead(ROOT, path.join(ROOT, other), ROOT, content), null, other);
    }
  });
});

describe("an explorer's UI request forwarded over RPC", () => {
  function fakeCtx(hasUI: boolean, answers: { confirm?: boolean; select?: string; input?: string; fail?: boolean } = {}) {
    const notes: string[] = [];
    const ctx: UiContext = {
      hasUI,
      ui: {
        notify: (msg: string) => void notes.push(msg),
        confirm: async () => {
          if (answers.fail) throw new Error("ui gone");
          return answers.confirm ?? false;
        },
        select: async () => answers.select,
        input: async () => answers.input,
      },
    };
    return { ctx, notes };
  }
  async function answer(ctx: UiContext, req: Record<string, unknown>) {
    const sent: Record<string, unknown>[] = [];
    await handleRpcUiRequest({ type: "extension_ui_request", id: "r1", ...req } as never, ctx, (p) => sent.push(p));
    return sent;
  }

  it("answers confirm, select and input with what the user chose", async () => {
    const { ctx } = fakeCtx(true, { confirm: true, select: "B", input: "typed" });
    assert.deepEqual(await answer(ctx, { method: "confirm", message: "Delete?" }), [
      { type: "extension_ui_response", id: "r1", confirmed: true },
    ]);
    assert.deepEqual(await answer(ctx, { method: "select", options: ["A", "B"] }), [
      { type: "extension_ui_response", id: "r1", value: "B" },
    ]);
    assert.deepEqual(await answer(ctx, { method: "input" }), [{ type: "extension_ui_response", id: "r1", value: "typed" }]);
  });

  it("answers cancelled when there is no UI, the user dismisses it, or the UI fails", async () => {
    const cancelled = [{ type: "extension_ui_response", id: "r1", cancelled: true }];
    assert.deepEqual(await answer(fakeCtx(false).ctx, { method: "confirm" }), cancelled);
    assert.deepEqual(await answer(fakeCtx(true).ctx, { method: "select", options: ["A"] }), cancelled);
    assert.deepEqual(await answer(fakeCtx(true).ctx, { method: "input" }), cancelled);
    assert.deepEqual(await answer(fakeCtx(true, { fail: true }).ctx, { method: "confirm" }), cancelled);
  });

  it("shows a notification and sends nothing back for one-way requests", async () => {
    const { ctx, notes } = fakeCtx(true);
    assert.deepEqual(await answer(ctx, { method: "notify", message: "hello" }), []);
    assert.deepEqual(notes, ["hello"]);
    assert.deepEqual(await answer(ctx, { method: "setStatus" }), []);
  });
});

describe("the stop check's bounce", () => {
  const entries = [{ type: "message" }];

  it("sends the agent back once, with what the stop check asks, when it exits 2", () => {
    const out = stopBounce({ code: 2, stderr: "  record stop_reason \n" }, false, entries);
    assert.deepEqual(out, {
      entries: [
        ...entries,
        { type: "custom_message", customType: "qa-sdet-stop-bounce", content: "record stop_reason", display: false },
      ],
      continue: true,
    });
  });

  it("never bounces twice in one run, on success, or with nothing to say", () => {
    assert.equal(stopBounce({ code: 2, stderr: "again" }, true, entries), undefined);
    assert.equal(stopBounce({ code: 0, stderr: "" }, false, entries), undefined);
    assert.equal(stopBounce({ code: 2, stderr: "   " }, false, entries), undefined);
  });
});

describe("a subagent that did not complete", () => {
  it("is a pi_subagent_failed notice with its status, model, turns and why; a completed one is none", () => {
    const base = { role: "qa-explorer" as const, model: "github-copilot/claude-haiku-4.5", turns: 7, stderr: "" };
    assert.deepEqual(subagentFailureNotice({ ...base, status: "failed", errorMessage: "qa-explorer exited with code 1" }), {
      kind: "pi_subagent_failed",
      agent: "qa-explorer",
      status: "failed",
      model: "github-copilot/claude-haiku-4.5",
      turns: 7,
      detail: "qa-explorer exited with code 1",
    });
    const quiet = subagentFailureNotice({ ...base, status: "aborted", stderr: `${"x".repeat(300)}` });
    assert.equal(quiet?.detail, "x".repeat(200)); // no message of its own: the start of what it printed
    assert.equal(subagentFailureNotice({ ...base, status: "completed", errorMessage: "" }), null);
  });
});

describe("the stop hook in Pi", () => {
  it("runs for a QA subagent that settles, never for the main session (no Stop hook: teardown ingests)", () => {
    assert.equal(runsStopHook(true, "completed"), true);
    assert.equal(runsStopHook(true, "aborted"), false);
    assert.equal(runsStopHook(false, "completed"), false);
    assert.equal(runsStopHook(false, "aborted"), false);
  });
});
