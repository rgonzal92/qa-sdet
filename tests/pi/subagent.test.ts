// Subagent process lifecycle, output tracking, UI forwarding resilience, abort cleanup, and concurrency helpers
// used by pi/subagent.ts (exported from pi/bridge.ts so tests run with zero npm dependencies).
import assert from "node:assert/strict";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import { describe, it } from "node:test";

import {
  extractAssistantText,
  mapConcurrent,
  runSubagentProcess,
  type SubagentOutcome,
  type UiContext,
} from "../../pi/bridge.ts";

const NO_UI: UiContext = {
  hasUI: false,
  ui: {
    notify() {},
    async confirm() {
      return false;
    },
    async select() {
      return undefined;
    },
    async input() {
      return undefined;
    },
  },
};

function isAlive(pid: number): boolean {
  try {
    process.kill(pid, 0);
    return true;
  } catch {
    return false;
  }
}

async function waitForExit(pid: number, timeoutMs = 3000): Promise<boolean> {
  const deadline = Date.now() + timeoutMs;
  while (isAlive(pid) && Date.now() < deadline) {
    await new Promise((r) => setTimeout(r, 40));
  }
  return !isAlive(pid);
}

describe("subagent output tracking (no retained toolResult history)", () => {
  it("extracts only non-empty assistant text blocks", () => {
    assert.equal(extractAssistantText({ role: "user", content: [{ type: "text", text: "hi" }] }), "");
    assert.equal(extractAssistantText({ role: "toolResult", content: [{ type: "text", text: "huge" }] }), "");
    assert.equal(
      extractAssistantText({
        role: "assistant",
        content: [{ type: "toolCall", name: "bash" }, { type: "text", text: "" }],
      }),
      "",
    );
    assert.equal(
      extractAssistantText({
        role: "assistant",
        content: [
          { type: "text", text: "line 1" },
          { type: "toolCall", name: "read" },
          { type: "text", text: "line 2" },
        ],
      }),
      "line 1\nline 2",
    );
  });

  it("tracks latest non-empty assistant output and usage while ignoring user/toolResult events", async () => {
    const script = [
      'const emit = (o) => console.log(JSON.stringify(o));',
      'emit({ type: "message_end", message: { role: "user", content: [{ type: "text", text: "prompt" }] } });',
      'emit({ type: "message_end", message: { role: "toolResult", content: [{ type: "text", text: "X".repeat(200000) }] } });',
      'emit({ type: "message_end", message: { role: "assistant", provider: "acme", model: "m1", content: [{ type: "text", text: "first answer" }], usage: { input: 10, output: 5, cacheRead: 2, cacheWrite: 1, cost: { total: 0.01 } } } });',
      'emit({ type: "message_end", message: { role: "assistant", provider: "acme", model: "m1", content: [{ type: "toolCall", name: "bash" }], usage: { input: 20, output: 3, cost: { total: 0.02 } } } });',
      'emit({ type: "message_end", message: { role: "toolResult", content: [{ type: "text", text: "Y".repeat(200000) }] } });',
      'emit({ type: "message_end", message: { role: "assistant", provider: "acme", model: "m1", content: [{ type: "text", text: "final answer" }], usage: { input: 30, output: 7, cost: { total: 0.03 } } } });',
      // Trailing tool-call-only assistant message without text must preserve "final answer"
      'emit({ type: "message_end", message: { role: "assistant", provider: "acme", model: "m1", content: [{ type: "toolCall", name: "read" }], usage: { input: 5, output: 1 } } });',
    ].join("\n");

    const progress: SubagentOutcome[] = [];
    const res = await runSubagentProcess({
      command: process.execPath,
      args: ["-e", script],
      cwd: os.tmpdir(),
      env: process.env,
      role: "qa-mapper",
      task: "map",
      ctx: NO_UI,
      onProgress: (p) => progress.push(p),
    });

    assert.equal(res.status, "completed");
    assert.equal(res.output, "final answer");
    assert.equal(res.model, "acme/m1");
    assert.equal(res.usage.turns, 4);
    assert.equal(res.usage.input, 65);
    assert.equal(res.usage.output, 16);
    assert.equal(res.usage.cacheRead, 2);
    assert.equal(res.usage.cacheWrite, 1);
    assert.equal(progress.length, 4);
    assert.deepEqual(
      progress.map((p) => p.output),
      ["first answer", "first answer", "final answer", "final answer"],
    );
  });
});

describe("subagent RPC UI error resilience", () => {
  it("survives a throwing ctx.ui.notify without breaking uiChain or subsequent confirmations", async () => {
    const script = [
      'const readline = require("node:readline");',
      'const rl = readline.createInterface({ input: process.stdin });',
      'let confirmed = null;',
      'rl.on("line", (line) => {',
      '  const msg = JSON.parse(line);',
      '  if (msg.type === "prompt") {',
      '    console.log(JSON.stringify({ type: "extension_ui_request", id: "u1", method: "notify", message: "ping" }));',
      '    console.log(JSON.stringify({ type: "extension_ui_request", id: "u2", method: "confirm", title: "Proceed?", message: "ok?" }));',
      '  } else if (msg.type === "extension_ui_response" && msg.id === "u2") {',
      '    confirmed = msg.confirmed;',
      '    console.log(JSON.stringify({ type: "message_end", message: { role: "assistant", content: [{ type: "text", text: "confirmed=" + String(confirmed) }], usage: { input: 1, output: 1 } } }));',
      '    console.log(JSON.stringify({ type: "agent_settled", aborted: false }));',
      '  }',
      '});',
      'rl.on("close", () => process.exit(0));',
    ].join("\n");

    let confirmCalls = 0;
    const flakeyUi: UiContext = {
      hasUI: true,
      ui: {
        notify() {
          throw new Error("notify boom");
        },
        async confirm() {
          confirmCalls += 1;
          return true;
        },
        async select() {
          return undefined;
        },
        async input() {
          return undefined;
        },
      },
    };

    const res = await runSubagentProcess({
      command: process.execPath,
      args: ["-e", script],
      cwd: os.tmpdir(),
      env: process.env,
      role: "qa-explorer",
      task: "brief=/tmp/b.md",
      ctx: flakeyUi,
    });

    assert.equal(res.status, "completed");
    assert.equal(confirmCalls, 1);
    assert.equal(res.output, "confirmed=true");
  });
});

describe("subagent abort cleanup and lingering grandchild stdio handling", () => {
  it("kills the detached process group (child and grandchild) on abort", async () => {
    const tmpDir = fs.mkdtempSync(path.join(os.tmpdir(), "qa-sdet-sub-abort-"));
    const pidFile = path.join(tmpDir, "grandchild.pid");
    try {
      const script = [
        'const { spawn } = require("node:child_process");',
        'const fs = require("node:fs");',
        `const gc = spawn(process.execPath, ["-e", "setInterval(() => {}, 10000)"], { stdio: "ignore" });`,
        `fs.writeFileSync(${JSON.stringify(pidFile)}, String(gc.pid));`,
        'console.log(JSON.stringify({ type: "message_end", message: { role: "assistant", content: [{ type: "text", text: "started" }], usage: { input: 1, output: 1 } } }));',
        'setInterval(() => {}, 10000);',
      ].join("\n");

      const ac = new AbortController();
      const started = Date.now();
      const res = await runSubagentProcess({
        command: process.execPath,
        args: ["-e", script],
        cwd: tmpDir,
        env: process.env,
        role: "qa-mapper",
        task: "map",
        ctx: NO_UI,
        signal: ac.signal,
        abortKillGraceMs: 300,
        onProgress: () => ac.abort(),
      });

      assert.equal(res.status, "aborted");
      assert.ok(Date.now() - started < 3000, "abort should complete promptly without waiting 5s");
      const gcPid = Number(fs.readFileSync(pidFile, "utf8").trim());
      assert.ok(gcPid > 0, "grandchild pid recorded");
      const dead = await waitForExit(gcPid, 3000);
      if (!dead) {
        try {
          process.kill(gcPid, "SIGKILL");
        } catch {
          /* ignore */
        }
      }
      assert.equal(dead, true, "grandchild in detached process group should be terminated on abort");
    } finally {
      fs.rmSync(tmpDir, { recursive: true, force: true });
    }
  });

  it("escalates to SIGKILL when a child ignores SIGTERM on abort", async () => {
    const script = [
      'process.on("SIGTERM", () => {});',
      'console.log(JSON.stringify({ type: "message_end", message: { role: "assistant", content: [{ type: "text", text: "ready" }], usage: { input: 1, output: 1 } } }));',
      'setInterval(() => {}, 10000);',
    ].join("\n");

    const ac = new AbortController();
    const res = await runSubagentProcess({
      command: process.execPath,
      args: ["-e", script],
      cwd: os.tmpdir(),
      env: process.env,
      role: "qa-mapper",
      task: "map",
      ctx: NO_UI,
      signal: ac.signal,
      abortKillGraceMs: 150,
      onProgress: () => ac.abort(),
    });

    assert.equal(res.status, "aborted");
  });

  it("destroys stdio after post-exit grace timer so a lingering grandchild cannot hang finish()", async () => {
    const tmpDir = fs.mkdtempSync(path.join(os.tmpdir(), "qa-sdet-sub-stdio-"));
    const pidFile = path.join(tmpDir, "grandchild.pid");
    let gcPid = 0;
    try {
      // Child spawns a grandchild inheriting stdout/stderr, writes final output, and exits immediately
      const script = [
        'const { spawn } = require("node:child_process");',
        'const fs = require("node:fs");',
        'const gc = spawn(process.execPath, ["-e", "setTimeout(() => {}, 30000)"], { stdio: ["ignore", 1, 2], detached: true });',
        'gc.unref();',
        `fs.writeFileSync(${JSON.stringify(pidFile)}, String(gc.pid));`,
        'console.log(JSON.stringify({ type: "message_end", message: { role: "assistant", content: [{ type: "text", text: "done before grandchild" }], usage: { input: 2, output: 2 } } }));',
        'process.exit(0);',
      ].join("\n");

      const t0 = Date.now();
      const res = await runSubagentProcess({
        command: process.execPath,
        args: ["-e", script],
        cwd: tmpDir,
        env: process.env,
        role: "qa-mapper",
        task: "map",
        ctx: NO_UI,
        postExitStdioGraceMs: 150,
      });
      const elapsed = Date.now() - t0;
      gcPid = Number(fs.readFileSync(pidFile, "utf8").trim());

      assert.equal(res.status, "completed");
      assert.equal(res.output, "done before grandchild");
      assert.ok(elapsed < 3000, `should finish after grace period, took ${elapsed}ms`);
    } finally {
      if (gcPid > 0) {
        try {
          process.kill(gcPid, "SIGKILL");
        } catch {
          /* already exited */
        }
      }
      fs.rmSync(tmpDir, { recursive: true, force: true });
    }
  });

  it("handles spawn failures cleanly without throwing", async () => {
    const res = await runSubagentProcess({
      command: "/nonexistent/qa-sdet-missing-binary",
      args: [],
      cwd: os.tmpdir(),
      env: process.env,
      role: "qa-mapper",
      task: "map",
      ctx: NO_UI,
    });
    assert.equal(res.status, "failed");
    assert.match(res.errorMessage ?? "", /Failed to spawn qa-mapper/);
  });
});

describe("mapConcurrent sibling abort on worker error", () => {
  it("aborts sibling workers via internal AbortController and awaits their cleanup when one worker throws", async () => {
    let siblingAborted = false;
    let siblingCleanedUp = false;
    await assert.rejects(
      () =>
        mapConcurrent([0, 1], 2, async (item, _idx, signal) => {
          if (item === 0) {
            const res = await runSubagentProcess({
              command: process.execPath,
              args: ["-e", "setInterval(() => {}, 10000)"],
              cwd: os.tmpdir(),
              env: process.env,
              role: "qa-mapper",
              task: "sleep",
              ctx: NO_UI,
              signal,
              abortKillGraceMs: 200,
            });
            siblingAborted = signal.aborted && res.status === "aborted";
            siblingCleanedUp = true;
            return res;
          }
          await new Promise((r) => setTimeout(r, 80));
          throw new Error("worker 1 failed");
        }),
      /worker 1 failed/,
    );
    assert.equal(siblingAborted, true);
    assert.equal(siblingCleanedUp, true);
  });

  it("propagates parent AbortSignal to every item without leaving sparse holes", async () => {
    const ac = new AbortController();
    const results = await mapConcurrent(
      ["a", "b", "c"],
      1,
      async (item, _idx, signal) => {
        if (item === "a") ac.abort();
        return `${item}:${signal.aborted}`;
      },
      ac.signal,
    );
    assert.deepEqual(results, ["a:true", "b:true", "c:true"]);
  });
});
