// Pi's event handlers (pi/handlers.ts), driven as Pi drives them: an event, the subagent identity, a confirm UI. The
// guard, posttooluse.py and `qa-mem ingest` are stub scripts here, so each test chooses what they answer; the real
// hooks run through the same handlers in bridge.test.ts.
import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import { describe, it } from "node:test";

import { createHandlers, readSubagentIdentity, subagentEnv, type SubagentIdentity } from "../../pi/handlers.ts";
import { CANT_CHECK, ROOT, fakePluginRoot, fakeUi, makeTempEnv, piGuard, pluginLog } from "./support.ts";

const MAIN: SubagentIdentity = readSubagentIdentity({});
const EXPLORER: SubagentIdentity = { ...MAIN, isSubagent: true, agentType: "qa-explorer", agentId: "a-1" };

// QA_STUB_DECISION "deny:why" prints that decision and reason; "" prints nothing (undecided)
const PRETOOLUSE = `import json, os, sys
json.load(sys.stdin)
dec, _, why = os.environ.get("QA_STUB_DECISION", "").partition(":")
if dec:
    out = {"permissionDecision": dec}
    if why:
        out["permissionDecisionReason"] = why
    print(json.dumps({"hookSpecificOutput": out}))
`;
// each payload a line in QA_STUB_CAPTURE; QA_STUB_NOTE its additionalContext
const POSTTOOLUSE = `import json, os, sys
data = json.load(sys.stdin)
with open(os.environ["QA_STUB_CAPTURE"], "a") as f:
    f.write(json.dumps(data) + "\\n")
if os.environ.get("QA_STUB_NOTE"):
    print(json.dumps({"hookSpecificOutput": {"additionalContext": os.environ["QA_STUB_NOTE"]}}))
`;
// qa-mem ingest: its argv and payload a line in QA_STUB_CAPTURE, QA_STUB_STDERR on stderr, exit QA_STUB_EXIT
const QA_MEM = `import json, os, sys
data = json.load(sys.stdin)
with open(os.environ["QA_STUB_CAPTURE"], "a") as f:
    f.write(json.dumps({"argv": sys.argv[1:], **data}) + "\\n")
sys.stderr.write(os.environ.get("QA_STUB_STDERR", ""))
sys.exit(int(os.environ.get("QA_STUB_EXIT", "0")))
`;

/** A project in a live run (every call is QA work, so the guard always runs) and a plugin root of stub hooks. */
function stubbed(fn: (s: { dir: string; proj: string; root: string; env: NodeJS.ProcessEnv; capture: string }) => Promise<void>) {
  return async () => {
    const { dir, env, cleanup } = makeTempEnv();
    try {
      const proj = path.join(dir, "proj");
      fs.mkdirSync(path.join(proj, "qa-out"), { recursive: true });
      fs.writeFileSync(path.join(proj, "qa-out", ".active"), "{}");
      const root = fakePluginRoot(dir, { "pretooluse.py": PRETOOLUSE, "posttooluse.py": POSTTOOLUSE }, { "qa-mem": QA_MEM });
      const capture = path.join(dir, "capture.jsonl");
      await fn({ dir, proj, root, env: { ...env, QA_STUB_CAPTURE: capture }, capture });
    } finally {
      cleanup();
    }
  };
}

function captured(capture: string): Record<string, unknown>[] {
  if (!fs.existsSync(capture)) return [];
  return fs.readFileSync(capture, "utf8").split("\n").filter(Boolean).map((l) => JSON.parse(l));
}

/** The reasons of the denials Pi logged itself (layer pi, through denied.py). */
function piDenials(proj: string): unknown[] {
  return pluginLog(proj)
    .filter((r) => r.type === "denial" && r.layer === "pi")
    .map((r) => r.reason);
}

describe("the subagent identity (one writer, qa_agent's; one reader, the subagent's handlers)", () => {
  it("crosses into the subagent's process as QA_SDET_* variables and reads back as it was written", () => {
    const task = "Run the page.\nbrief=/p/qa-out/T-1/.data/brief-form.md\nout=/p/ignored.json\n";
    const explorer = subagentEnv({ role: "qa-explorer", task, effort: "high", agentId: "a-1" });
    assert.deepEqual(explorer, {
      QA_SDET_SUBAGENT_EFFORT: "high",
      QA_SDET_SUBAGENT: "1",
      QA_SDET_AGENT_TYPE: "qa-explorer",
      QA_SDET_AGENT_ID: "a-1",
      QA_SDET_BRIEF: "/p/qa-out/T-1/.data/brief-form.md", // an explorer's brief, never an out
    });
    assert.deepEqual(readSubagentIdentity({ PATH: "/bin", ...explorer }), {
      isSubagent: true,
      agentType: "qa-explorer",
      agentId: "a-1",
      brief: "/p/qa-out/T-1/.data/brief-form.md",
      out: "",
      effort: "high",
    });
    const mapper = subagentEnv({ role: "qa-mapper", task: "brief=/b\nout=/p/code-map-api.json" });
    assert.equal("QA_SDET_BRIEF" in mapper, false);
    assert.equal(mapper.QA_SDET_MAPPER_OUT, "/p/code-map-api.json");
    assert.match(mapper.QA_SDET_AGENT_ID, /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/);
    assert.notEqual(subagentEnv({ role: "qa-mapper", task: "" }).QA_SDET_AGENT_ID, mapper.QA_SDET_AGENT_ID);
    // no effort given: the parent's own is cleared, never inherited
    const read = readSubagentIdentity({ QA_SDET_SUBAGENT_EFFORT: "max", ...mapper });
    assert.deepEqual(read, { isSubagent: true, agentType: "qa-mapper", agentId: mapper.QA_SDET_AGENT_ID, brief: "", out: "/p/code-map-api.json", effort: undefined });
  });

  it("is the main session without them", () => {
    assert.deepEqual(readSubagentIdentity({ PATH: "/bin" }), { isSubagent: false, agentType: "", agentId: "", brief: "", out: "", effort: undefined });
    assert.equal(readSubagentIdentity({ QA_SDET_SUBAGENT: "0", QA_SDET_AGENT_TYPE: "qa-explorer" }).isSubagent, false);
  });

  it("is named in pi/handlers.ts alone", () => {
    const names = /QA_SDET_(SUBAGENT|SUBAGENT_EFFORT|AGENT_TYPE|AGENT_ID|BRIEF|MAPPER_OUT)\b/;
    for (const file of fs.readdirSync(path.join(ROOT, "pi")).filter((f) => f.endsWith(".ts") && f !== "handlers.ts")) {
      assert.doesNotMatch(fs.readFileSync(path.join(ROOT, "pi", file), "utf8"), names, file);
    }
  });
});

describe("tool_call: what Pi does with the guard's decision", () => {
  it(
    "refuses every undecided subagent call, a read too, with a hint; runs the main session's at once (#38)",
    stubbed(async ({ proj, root, env }) => {
      for (const tool of ["bash", "write", "edit", "read", "grep", "find", "ls"]) {
        const sub = await piGuard(env, proj, "qa-explorer", root)(tool, { command: "x", path: "x" });
        assert.equal(sub.verdict, "refuse", tool);
        assert.match(sub.reason ?? "", new RegExp(`can't check this qa-explorer ${tool} call`), tool);
        assert.equal((await piGuard(env, proj, "", root)(tool, { command: "x", path: "x" })).verdict, "allow", tool);
      }
      const nameless = createHandlers({ pluginRoot: root, identity: { ...EXPLORER, agentType: "" }, env });
      const res = await nameless.toolCall({ toolName: "bash", input: { command: "x" } }, { ...fakeUi(true).ctx, cwd: proj });
      assert.equal(
        res?.reason,
        "qa-sdet guard can't check this subagent bash call, and Pi has no permission check of its own: write it as " +
          "plain commands the guard reads (references/run-setup.md, Quoting)",
      );
    }),
  );

  it(
    "blocks a denial, asks for a hold, runs an approval, for the main session and a subagent alike",
    stubbed(async ({ proj, root, env }) => {
      const as = (decision: string, agentType = "qa-explorer") =>
        piGuard({ ...env, QA_STUB_DECISION: decision }, proj, agentType, root)("read", { path: "x" });
      assert.deepEqual(await as("deny:qa-sdet guard: no"), { verdict: "deny", reason: "qa-sdet guard: no" });
      assert.deepEqual(await as("deny"), { verdict: "deny", reason: "Blocked by qa-sdet guard" });
      assert.deepEqual(await as("deny", ""), { verdict: "deny", reason: "Blocked by qa-sdet guard" });
      assert.deepEqual(await as("ask"), { verdict: "confirm" });
      assert.deepEqual(await as("ask", ""), { verdict: "confirm" });
      assert.deepEqual(await as("allow"), { verdict: "allow" });
      assert.deepEqual(piDenials(proj), []); // a guard denial is the guard's to log, never Pi's
    }),
  );

  it(
    "logs its own three denials with their reasons: undecided, a hold with no UI, a hold the user declined",
    stubbed(async ({ proj, root, env }) => {
      const call = { toolName: "bash", input: { command: "qa-mem forget findings" }, toolCallId: "t1" };
      const undecided = createHandlers({ pluginRoot: root, identity: EXPLORER, env });
      const hint = (await undecided.toolCall(call, { ...fakeUi(true).ctx, cwd: proj }))?.reason ?? "";
      assert.match(hint, CANT_CHECK);

      const hold = createHandlers({ pluginRoot: root, identity: MAIN, env: { ...env, QA_STUB_DECISION: "ask:wipes memory" } });
      const none = fakeUi("none");
      assert.deepEqual(await hold.toolCall(call, { ...none.ctx, cwd: proj }), {
        block: true,
        reason: "wipes memory (confirmation required; no interactive UI)",
      });
      assert.deepEqual(none.asked, []);

      const no = fakeUi(false);
      assert.deepEqual(await hold.toolCall(call, { ...no.ctx, cwd: proj }), { block: true, reason: "wipes memory (declined by user)" });
      assert.deepEqual(no.asked, [{ title: "qa-sdet guard confirmation", message: "wipes memory\n\nbash: qa-mem forget findings" }]);

      const yes = fakeUi(true);
      assert.equal(await hold.toolCall(call, { ...yes.ctx, cwd: proj }), undefined);
      assert.equal(yes.asked.length, 1);

      assert.deepEqual(piDenials(proj), [hint, "wipes memory (no interactive UI)", "wipes memory (declined by user in Pi)"]);
      const holdNoReason = createHandlers({ pluginRoot: root, identity: MAIN, env: { ...env, QA_STUB_DECISION: "ask" } });
      const asked = fakeUi(true);
      await holdNoReason.toolCall({ toolName: "read", input: { path: "/p/a.md" } }, { ...asked.ctx, cwd: proj });
      await holdNoReason.toolCall({ toolName: "bash", input: { command: "x".repeat(250) } }, { ...asked.ctx, cwd: proj });
      await holdNoReason.toolCall({ toolName: "grep", input: { pattern: "y" } }, { ...asked.ctx, cwd: proj });
      assert.deepEqual(
        asked.asked.map((q) => q.message),
        [
          "qa-sdet guard asks before this call\n\nread: /p/a.md",
          `qa-sdet guard asks before this call\n\nbash: ${"x".repeat(200)}...`,
          'qa-sdet guard asks before this call\n\ngrep: {"pattern":"y"}',
        ],
      );
    }),
  );

  it(
    "leaves qa_agent and qa_ask to their own tools: the guard is not asked",
    stubbed(async ({ proj, root, env }) => {
      const act = piGuard({ ...env, QA_STUB_DECISION: "deny:no" }, proj, "qa-explorer", root);
      for (const tool of ["qa_agent", "qa_ask"]) assert.deepEqual(await act(tool, {}), { verdict: "allow" }, tool);
    }),
  );
});

describe("tool_result: what posttooluse.py receives", () => {
  const page = (url: string) => `### Ran Playwright code\nawait x;\n### Page\n- Page URL: ${url}\n- Page Title: Zebra\n`;
  const content = [
    { type: "text", text: page("https://qa.example.com/a") },
    { type: "image", data: "png" },
    { type: "text", text: `${page("https://qa.example.com/b")}### Error\nZebra not found` },
  ];
  const bytes = Buffer.byteLength(content[0].text as string) + Buffer.byteLength(content[2].text as string);

  it(
    "sends a subagent's bash result as its size, whether it printed `### Error` and the last page URL, never its text",
    stubbed(async ({ proj, root, env, capture }) => {
      const sub = createHandlers({ pluginRoot: root, identity: EXPLORER, env });
      const ctx = { cwd: proj };
      const bash = { toolName: "bash", toolCallId: "t9", input: { command: "playwright-cli -s=qa click e5" }, content };
      assert.equal(await sub.toolResult({ ...bash, isError: false }, ctx), undefined); // no note: the content stays
      assert.equal(await sub.toolResult({ ...bash, isError: true }, ctx), undefined);
      const plain = [{ type: "text", text: "- heading \"Zebra\"" }];
      await sub.toolResult({ ...bash, content: plain, isError: false }, ctx);
      const [ok, failed, quiet] = captured(capture);
      assert.deepEqual(ok, {
        hook_event_name: "PostToolUse",
        tool_name: "Bash",
        tool_input: { command: "playwright-cli -s=qa click e5" },
        tool_use_id: "t9",
        cwd: proj,
        agent_type: "qa-explorer",
        response_bytes: bytes,
        has_error_banner: true,
        page_url: "https://qa.example.com/b",
      });
      // a failure: what it printed is its error, with its size; neither banner nor page
      assert.equal(failed.hook_event_name, "PostToolUseFailure");
      assert.equal(failed.error, `${content[0].text}\n${content[2].text}`);
      assert.equal(failed.response_bytes, bytes);
      assert.equal("has_error_banner" in failed || "page_url" in failed, false);
      assert.equal(quiet.response_bytes, Buffer.byteLength(plain[0].text));
      assert.equal("has_error_banner" in quiet || "page_url" in quiet || "error" in quiet, false);
      assert.doesNotMatch(JSON.stringify([ok, quiet]), /Zebra/);
    }),
  );

  it(
    "sends the main session's bash and any write as the call alone",
    stubbed(async ({ proj, root, env, capture }) => {
      const main = createHandlers({ pluginRoot: root, identity: MAIN, env });
      const sub = createHandlers({ pluginRoot: root, identity: EXPLORER, env });
      await main.toolResult({ toolName: "bash", input: { command: "playwright-cli -s=qa snapshot" }, content, isError: false }, { cwd: proj });
      await sub.toolResult({ toolName: "write", input: { path: "qa-out/a.md", content: "x" }, content, isError: false }, { cwd: proj });
      await main.toolResult({ toolName: "edit", input: { path: "qa-out/a.md" }, content, isError: false }, { cwd: proj });
      const got = captured(capture);
      assert.deepEqual(
        got.map((p) => [p.hook_event_name, p.tool_name, p.agent_type]),
        [["PostToolUse", "Bash", ""], ["PostToolUse", "Write", "qa-explorer"], ["PostToolUse", "Edit", ""]],
      );
      for (const p of got) {
        for (const key of ["response_bytes", "has_error_banner", "page_url", "error"]) assert.equal(key in p, false, key);
      }
    }),
  );

  it(
    "appends posttooluse.py's note to the result, and starts no Python where it has nothing to do",
    stubbed(async ({ proj, root, env, capture }) => {
      const main = createHandlers({ pluginRoot: root, identity: MAIN, env: { ...env, QA_STUB_NOTE: "fix the draft" } });
      const draft = { toolName: "write", input: { path: "qa-out/T-1/bugs/BUG-1.md", content: "#" }, isError: false };
      assert.deepEqual(await main.toolResult({ ...draft, content: [{ type: "text", text: "ok" }] }, { cwd: proj }), {
        content: [{ type: "text", text: "ok" }, { type: "text", text: "\n\nfix the draft" }],
      });
      assert.equal(captured(capture).length, 1);
      const source = { toolName: "edit", input: { path: "src/a.ts" }, content: [], isError: false };
      assert.equal(await main.toolResult(source, { cwd: proj }), undefined);
      assert.equal(await main.toolResult({ ...source, toolName: "read" }, { cwd: proj }), undefined);
      assert.equal(captured(capture).length, 1); // neither started posttooluse.py
    }),
  );

  it(
    "fills a SKILL.md the main session reads in Pi; leaves a subagent's read, and a failed one, as it was",
    stubbed(async ({ proj, env }) => {
      const read = { toolName: "read", input: { path: path.join(ROOT, "skills/qa-verify/SKILL.md") }, isError: false };
      const body = [{ type: "text", text: "Read ${CLAUDE_SKILL_DIR}/x.md" }];
      const main = createHandlers({ pluginRoot: ROOT, identity: MAIN, env });
      const patched = await main.toolResult({ ...read, content: body }, { cwd: proj });
      assert.match(patched?.content[0].text ?? "", /^\[qa-sdet Pi host note\]/);
      assert.equal(await main.toolResult({ ...read, content: body, isError: true }, { cwd: proj }), undefined);
      const sub = createHandlers({ pluginRoot: ROOT, identity: EXPLORER, env });
      assert.equal(await sub.toolResult({ ...read, content: body }, { cwd: proj }), undefined);
    }),
  );

  it("sends a failed write or edit as PostToolUseFailure: posttooluse.py logs an explorer's", async () => {
    const { dir, env, cleanup } = makeTempEnv();
    try {
      const proj = path.join(dir, "proj");
      fs.mkdirSync(path.join(proj, "qa-out"), { recursive: true });
      const sub = createHandlers({ pluginRoot: ROOT, identity: EXPLORER, env });
      const write = { toolName: "write", input: { path: "qa-out/r/bugs/BUG-1.md", content: "x" } };
      const error = [{ type: "text", text: "EACCES: permission denied" }];
      assert.equal(await sub.toolResult({ ...write, content: error, isError: true }, { cwd: proj }), undefined);
      const got = pluginLog(proj).map((r) => [r.type, r.tool, r.file, r.error, r.host]);
      assert.deepEqual(got, [["tool_fail", "Write", "qa-out/r/bugs/BUG-1.md", "EACCES: permission denied", "pi"]]);
    } finally {
      cleanup();
    }
  });
});

describe("agent_before_settle: the stop hook and its bounce", () => {
  const entries = [{ type: "message" }];
  const bounced = (msg: string) => ({
    entries: [...entries, { type: "custom_message", customType: "qa-sdet-stop-bounce", content: msg, display: false }],
    continue: true,
  });

  it(
    "sends a QA subagent back once per run with what the stop check asks, then lets it stop",
    stubbed(async ({ proj, root, env, capture }) => {
      const stop = { ...env, QA_STUB_EXIT: "2", QA_STUB_STDERR: "  record stop_reason \n" };
      const identity = { ...EXPLORER, brief: "/p/brief.md", effort: "high" };
      const sub = createHandlers({ pluginRoot: root, identity, env: stop });
      sub.agentStart();
      sub.messageEnd({ role: "user", usage: { input: 5 } }); // not the agent's: not counted
      sub.messageEnd({ role: "assistant", provider: "acme", model: "m1", usage: { input: 10, output: 3 } });
      assert.deepEqual(await sub.beforeSettle({ outcome: "completed", entries }, { cwd: proj }), bounced("record stop_reason"));
      assert.equal(await sub.beforeSettle({ outcome: "completed", entries }, { cwd: proj }), undefined); // once a run
      sub.agentStart(); // a new run: it may bounce again, its usage from zero
      assert.deepEqual(await sub.beforeSettle({ outcome: "completed", entries }, { cwd: proj }), bounced("record stop_reason"));
      const runs = captured(capture);
      assert.deepEqual(
        runs.map((r) => r.stop_hook_active),
        [false, true, false],
      );
      assert.deepEqual(runs[0], {
        argv: ["ingest", path.join(proj, "qa-out")],
        hook_event_name: "SubagentStop",
        cwd: proj,
        stop_hook_active: false,
        agent_type: "qa-explorer",
        agent_id: "a-1",
        brief: "/p/brief.md",
        usage: {
          effort: "high",
          models: ["acme/m1"],
          requests: 1,
          peak_prompt: 10,
          over_100k: 0,
          input: 10,
          cache_read: 0,
          cache_write: 0,
          output: 3,
        },
      });
      assert.equal("usage" in runs[2], false);
      const mapper = createHandlers({ pluginRoot: root, identity: { ...EXPLORER, agentType: "qa-mapper", out: "/p/m.json" }, env: stop });
      await mapper.beforeSettle({ outcome: "completed", entries }, { cwd: proj });
      assert.deepEqual([captured(capture)[3].out, "brief" in captured(capture)[3]], ["/p/m.json", false]);
    }),
  );

  it(
    "never bounces on success or with nothing to say",
    stubbed(async ({ proj, root, env, capture }) => {
      for (const [code, stderr] of [["0", ""], ["0", "note"], ["2", "   "], ["1", "Traceback"]]) {
        const sub = createHandlers({ pluginRoot: root, identity: EXPLORER, env: { ...env, QA_STUB_EXIT: code, QA_STUB_STDERR: stderr } });
        assert.equal(await sub.beforeSettle({ outcome: "completed", entries }, { cwd: proj }), undefined, `${code} ${stderr}`);
      }
      assert.equal(captured(capture).length, 4);
    }),
  );

  it(
    "runs for a QA subagent that settles, never an aborted one or the main session (no Stop hook: teardown ingests)",
    stubbed(async ({ proj, root, env, capture }) => {
      const stop = { ...env, QA_STUB_EXIT: "2", QA_STUB_STDERR: "record stop_reason" };
      const sub = createHandlers({ pluginRoot: root, identity: EXPLORER, env: stop });
      const main = createHandlers({ pluginRoot: root, identity: MAIN, env: stop });
      assert.equal(await sub.beforeSettle({ outcome: "aborted", entries }, { cwd: proj }), undefined);
      assert.equal(await main.beforeSettle({ outcome: "completed", entries }, { cwd: proj }), undefined);
      assert.equal(await main.beforeSettle({ outcome: "aborted", entries }, { cwd: proj }), undefined);
      assert.equal(captured(capture).length, 0); // no Python started
      assert.deepEqual(await sub.beforeSettle({ outcome: "completed", entries }, { cwd: proj }), bounced("record stop_reason"));
    }),
  );
});
