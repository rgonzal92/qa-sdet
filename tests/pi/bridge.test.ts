import assert from "node:assert/strict";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import { spawnSync } from "node:child_process";
import { describe, it } from "node:test";
import { fileURLToPath } from "node:url";

import {
  SKILL_NAMES,
  buildSubagentArgs,
  createLfLineSplitter,
  createUsageAccumulator,
  expandSkill,
  findQaOut,
  guardAction,
  guardHint,
  handleRpcUiRequest,
  isQaWorkLikely,
  logPluginEvent,
  normalizeToolCall,
  parsePromptField,
  parseSlashAlias,
  prependBinToPath,
  postToolHookInput,
  readPiConfig,
  resultHasErrorBanner,
  resultPageUrl,
  resultTextBytes,
  readQaConfig,
  discoverSubagents,
  resolveSubagentModel,
  runDenied,
  runPostToolUse,
  runPreToolUse,
  runPython,
  shouldRunPostToolUse,
  shouldSetCopilotAgentInitiator,
  type NormalizedHookInput,
  type PiModelRef,
} from "../../pi/bridge.ts";

const ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "../..");

function makeTempEnv(): { dir: string; env: NodeJS.ProcessEnv; cleanup: () => void } {
  const dir = fs.realpathSync(fs.mkdtempSync(path.join(os.tmpdir(), "qa-sdet-pi-test-")));
  const cfgPath = path.join(dir, "config.json");
  fs.writeFileSync(
    cfgPath,
    JSON.stringify({
      app: "demo",
      qaBaseUrl: "https://qa.example.com",
      allowedHosts: ["qa.example.com"],
      ssoHost: "sso.example.com",
    }),
  );
  const env: NodeJS.ProcessEnv = {
    ...process.env,
    HOME: dir,
    QA_SDET_CONFIG: cfgPath,
    QA_SDET_DATA: path.join(dir, "data"),
    PATH: prependBinToPath(ROOT, process.env.PATH),
  };
  delete env.CLAUDE_PROJECT_DIR;
  return {
    dir,
    env,
    cleanup: () => fs.rmSync(dir, { recursive: true, force: true }),
  };
}

describe("prependBinToPath", () => {
  it("prepends plugin bin once without duplicating", () => {
    const bin = path.join(ROOT, "bin");
    const once = prependBinToPath(ROOT, "/usr/bin:/bin");
    assert.equal(once.split(path.delimiter)[0], bin);
    assert.equal(prependBinToPath(ROOT, once), once);
  });
});

describe("normalizeToolCall", () => {
  it("maps Pi built-in tool names and file paths to Claude hook schema", () => {
    const cwd = "/tmp/proj";
    assert.deepEqual(
      normalizeToolCall({ toolName: "bash", input: { command: "qa-mem where" }, cwd, toolCallId: "t1" }),
      {
        hook_event_name: "PreToolUse",
        tool_name: "Bash",
        tool_input: { command: "qa-mem where" },
        tool_use_id: "t1",
        cwd,
        agent_type: "",
      },
    );
    const wr = normalizeToolCall({
      toolName: "write",
      input: { path: "bugs/BUG-1.md", content: "# Bug" },
      cwd,
      agentType: "qa-explorer",
    });
    assert.equal(wr.tool_name, "Write");
    assert.equal(wr.tool_input.file_path, "bugs/BUG-1.md");
    assert.equal(wr.agent_type, "qa-explorer");

    assert.equal(normalizeToolCall({ toolName: "find", input: { pattern: "*.ts", path: "src" }, cwd }).tool_name, "Glob");
    assert.equal(normalizeToolCall({ toolName: "grep", input: { pattern: "foo", path: "src" }, cwd }).tool_name, "Grep");
    assert.equal(normalizeToolCall({ toolName: "edit", input: { path: "a.json" }, cwd }).tool_name, "Edit");
    assert.equal(normalizeToolCall({ toolName: "read", input: { path: "a.json" }, cwd }).tool_name, "Read");
    assert.equal(normalizeToolCall({ toolName: "ls", input: { path: "." }, cwd }).tool_name, "LS");
    assert.equal(
      normalizeToolCall({ toolName: "mcp__atlassian__createJiraIssue", input: {}, cwd }).tool_name,
      "mcp__atlassian__createJiraIssue",
    );
  });
});

describe("live Python hook integration", () => {
  it("keeps an explorer's video and evidence images in qa-out and out of the data folder", async () => {
    const { dir, env, cleanup } = makeTempEnv();
    try {
      const proj = path.join(dir, "proj");
      const run = path.join(proj, "qa-out", "T-1");
      fs.mkdirSync(path.join(run, "evidence"), { recursive: true });
      fs.writeFileSync(
        path.join(proj, "qa-out", ".active"),
        JSON.stringify({ expires: Date.now() / 1000 + 3600, run_dir: run, slug: "form", mode: "ticket" }),
      );
      const decide = async (command: string, agentType = "qa-explorer") =>
        (await runPreToolUse(ROOT, normalizeToolCall({ toolName: "bash", input: { command }, cwd: proj, agentType }), env))
          .decision;
      const other = path.join(proj, "qa-out", "T-2", "evidence");
      const data = path.join(dir, "data");
      for (const command of [
        `playwright-cli -s=qa video-start --fps 10 '${path.join(proj, "src.webm")}'`,
        `playwright-cli -s=qa video-start '${path.join(data, "app.db")}'`,
        `qa-mem evidence --label '-1 row' '${path.join(proj, "BUG-1.png")}' --selector '#save'`,
        `qa-mem console-card '${path.join(run, "REPORT.md")}'`,
      ]) {
        assert.equal(await decide(command), "deny", command);
      }
      assert.equal(await decide(`playwright-cli -s=qa video-start '${path.join(data, "v.webm")}'`, ""), "deny");
      for (const command of [
        `playwright-cli -s=qa video-start '${path.join(run, "evidence", "BUG-1.webm")}' --fps 10`,
        `qa-mem evidence '${path.join(run, "evidence", "BUG-1.png")}' --selector '#save' --label 'Save stays on'`,
        `qa-mem console-card '${path.join(run, "evidence", "BUG-1-console.png")}' --match Error`,
        `qa-mem evidence --label '-1 row' '${path.join(other, "BUG-1.png")}' --selector '#save'`, // another run's (#39)
        `qa-mem console-card '${path.join(other, "BUG-1-console.png")}'`,
      ]) {
        assert.equal(await decide(command), "allow", command);
      }
    } finally {
      cleanup();
    }
  });

  it("approves explorer artifact ops, Edit, and Read(config) with zero Pi confirmations while blocking violations", async () => {
    const { dir, env, cleanup } = makeTempEnv();
    try {
      const proj = path.join(dir, "proj");
      const run = path.join(proj, "qa-out", "runs", "T-1");
      fs.mkdirSync(path.join(run, "bugs"), { recursive: true });
      fs.mkdirSync(path.join(run, "scratch"), { recursive: true });
      fs.mkdirSync(path.join(proj, ".playwright-cli"), { recursive: true });
      fs.writeFileSync(path.join(run, "bugs", "BUG-1.md"), "# Draft\n");
      fs.writeFileSync(path.join(proj, ".playwright-cli", "page-1.png"), "png");
      fs.writeFileSync(path.join(proj, ".playwright-cli", "clip.webm"), "webm");
      fs.writeFileSync(
        path.join(proj, "qa-out", ".active"),
        JSON.stringify({ expires: Date.now() / 1000 + 3600, run_dir: run, slug: "form", mode: "explore" }),
      );
      const act = async (toolName: string, input: Record<string, unknown>) => {
        const res = await runPreToolUse(
          ROOT,
          normalizeToolCall({ toolName, input, cwd: proj, agentType: "qa-explorer" }),
          env,
        );
        return { decision: res.decision, action: guardAction(res, toolName, true) };
      };
      for (const command of [
        `mkdir -p '${path.join(run, "evidence")}'`,
        `playwright-cli -s=qa screenshot --filename='${path.join(run, "evidence", "BUG-1.png")}'`,
        `playwright-cli -s=qa video-start '${path.join(run, "evidence", "BUG-1.webm")}'`,
        "playwright-cli -s=qa video-stop",
        `cp '.playwright-cli/page-1.png' '${path.join(run, "evidence", "TC-1.png")}'`,
        `mv '.playwright-cli/clip.webm' '${path.join(run, "evidence", "BUG-2.webm")}'`,
        `playwright-cli -s=qa snapshot | tee '${path.join(run, "scratch", "page.yml")}' | grep -e '/api/notes'`,
        "pwd",
      ]) {
        assert.deepEqual(await act("bash", { command }), { decision: "allow", action: "allow" }, command);
      }
      assert.deepEqual(
        await act("edit", { path: path.join(run, "bugs", "BUG-1.md"), oldText: "Draft", newText: "Fixed" }),
        { decision: "allow", action: "allow" },
      );
      assert.deepEqual(await act("read", { path: env.QA_SDET_CONFIG }), { decision: "allow", action: "allow" });

      for (const command of [
        `echo '{}' > '${path.join(run, ".data", "run-form.json")}'`,
        `rm '${path.join(run, ".data", "plan.json")}'`,
        "playwright-cli -s=qa upload ~/.ssh/id_rsa",
        "mkdir -p ~/outside",
      ]) {
        assert.deepEqual(await act("bash", { command }), { decision: "deny", action: "block" }, command);
      }
      // a form the guard can't read: Claude Code's check there; Pi refuses a subagent's undecided call (#39)
      assert.deepEqual(await act("bash", { command: "echo $(date)" }), { decision: "undecided", action: "block" });
    } finally {
      cleanup();
    }
  });

  it("asks the user before qa-mem bug-submit creates a Jira bug, and keeps every agent from it", async () => {
    const { dir, env, cleanup } = makeTempEnv();
    try {
      const proj = path.join(dir, "proj");
      fs.mkdirSync(proj, { recursive: true });
      const command = `qa-mem bug-submit '${proj}' '${path.join(proj, "qa-out", "bug-drafts", "x.json")}' --confirm-hash 0123456789abcdef`;
      const main = await runPreToolUse(ROOT, normalizeToolCall({ toolName: "bash", input: { command }, cwd: proj }), env);
      assert.equal(guardAction(main, "bash", false), "confirm");
      for (const agentType of ["qa-explorer", "qa-mapper"]) {
        const agent = await runPreToolUse(ROOT, normalizeToolCall({ toolName: "bash", input: { command }, cwd: proj, agentType }), env);
        assert.equal(guardAction(agent, "bash", true), "block", agentType);
      }
      assert.deepEqual(parseSlashAlias("/qa-sdet:qa-bug bugs/BUG-1.md"), { skill: "qa-bug", args: "bugs/BUG-1.md" });
      assert.deepEqual(parseSlashAlias("/skill:qa-bug"), { skill: "qa-bug", args: "" });
    } finally {
      cleanup();
    }
  });

  it("asks before qa-mem session-reset deletes the sign-in, runs login-finish and session-close, keeps the explorer from all three", async () => {
    const { dir, env, cleanup } = makeTempEnv();
    try {
      const proj = path.join(dir, "proj");
      fs.mkdirSync(proj, { recursive: true });
      const decide = (command: string, agentType?: string) =>
        runPreToolUse(ROOT, normalizeToolCall({ toolName: "bash", input: { command }, cwd: proj, ...(agentType ? { agentType } : {}) }), env);
      assert.equal(guardAction(await decide("qa-mem session-reset"), "bash", false), "confirm");
      for (const command of ["qa-mem login-finish", "qa-mem session-close"]) {
        assert.equal(guardAction(await decide(command), "bash", false), "allow", command);
      }
      for (const command of ["qa-mem login-finish", "qa-mem session-close", "qa-mem session-reset"]) {
        assert.equal(guardAction(await decide(command, "qa-explorer"), "bash", true), "block", command);
      }
      assert.deepEqual(parseSlashAlias("/qa-sdet:qa-login --reset"), { skill: "qa-login", args: "--reset" });
      const expanded = expandSkill(ROOT, "qa-login", "--reset", proj);
      assert.match(expanded, /Sign in: --reset/);
      assert.match(expanded, /qa-mem login-finish/);
    } finally {
      cleanup();
    }
  });

  it("enforces allowedHosts, Jira read-only, profile protection, and ask confirmations via pretooluse.py", async () => {
    const { dir, env, cleanup } = makeTempEnv();
    try {
      const proj = path.join(dir, "proj");
      fs.mkdirSync(path.join(proj, "qa-out"), { recursive: true });

      // Blocked: host outside allowedHosts
      const badHost = await runPreToolUse(
        ROOT,
        normalizeToolCall({
          toolName: "bash",
          input: { command: "playwright-cli -s=qa goto https://evil.example.org" },
          cwd: proj,
        }),
        env,
      );
      assert.equal(badHost.decision, "deny");
      assert.match(badHost.reason ?? "", /allowedHosts|host/i);

      // Allowed: host in allowedHosts
      const okHost = await runPreToolUse(
        ROOT,
        normalizeToolCall({
          toolName: "bash",
          input: { command: "playwright-cli -s=qa goto https://qa.example.com/list" },
          cwd: proj,
        }),
        env,
      );
      assert.equal(okHost.decision, "allow");

      // Blocked: Jira write
      const jiraWrite = await runPreToolUse(
        ROOT,
        normalizeToolCall({
          toolName: "bash",
          input: { command: "acli jira workitem create --project DEMO --type Bug --summary 'x'" },
          cwd: proj,
          agentType: "qa-explorer",
        }),
        env,
      );
      assert.equal(jiraWrite.decision, "deny");
      assert.match(jiraWrite.reason ?? "", /acli|jira/i);

      // Blocked: reading browser profile via Pi read tool
      const profileRead = await runPreToolUse(
        ROOT,
        normalizeToolCall({
          toolName: "read",
          input: { path: path.join(dir, "data", "profiles", "main", "Cookies") },
          cwd: proj,
        }),
        env,
      );
      assert.equal(profileRead.decision, "deny");
      assert.match(profileRead.reason ?? "", /profile/i);

      // Allow: a Delete click is approved at once (the run's MAY CHANGE lines govern data changes)
      const delAllow = await runPreToolUse(
        ROOT,
        normalizeToolCall({
          toolName: "bash",
          input: { command: `playwright-cli -s=qa click "getByRole('button', { name: 'Delete' })"` },
          cwd: proj,
          agentType: "qa-explorer",
        }),
        env,
      );
      assert.equal(delAllow.decision, "allow");

      // Ask: qa-mem forget findings
      const forgetAsk = await runPreToolUse(
        ROOT,
        normalizeToolCall({
          toolName: "bash",
          input: { command: "qa-mem forget findings" },
          cwd: proj,
        }),
        env,
      );
      assert.equal(forgetAsk.decision, "ask");
      assert.match(forgetAsk.reason ?? "", /memory|settings/i);

      // A held command in any form but one plain command is blocked; another form the guard can't read is undecided:
      // the main session runs it at once (Pi has no permission check of its own), a subagent's is refused (#38)
      const bash = (command: string, agentType?: string) =>
        runPreToolUse(ROOT, normalizeToolCall({ toolName: "bash", input: { command }, cwd: proj, agentType }), env);
      for (const command of ["qa-mem forget findings &", "qa-mem session-reset &", "nohup qa-mem codemap-forget"]) {
        const res = await bash(command);
        assert.equal(res.decision, "deny", command);
        assert.match(res.reason ?? "", /its own plain command/, command);
        assert.equal(guardAction(res, "bash", false), "block", command);
      }
      for (const command of ["playwright-cli -s=qa cookie-list &", "F=x; qa-mem card $F"]) {
        const res = await bash(command);
        assert.equal(res.decision, "undecided", command);
        assert.equal(guardAction(res, "bash", false), "allow", command);
      }
      const unread = await bash("playwright-cli -s=qa fill e1 $X", "qa-explorer");
      assert.equal(unread.decision, "undecided");
      assert.equal(guardAction(unread, "bash", true), "block");

      // Blocked: qa-explorer writing outside run folder
      const badWrite = await runPreToolUse(
        ROOT,
        normalizeToolCall({
          toolName: "write",
          input: { path: path.join(proj, "src", "app.ts"), content: "x" },
          cwd: proj,
          agentType: "qa-explorer",
        }),
        env,
      );
      assert.equal(badWrite.decision, "deny");

      // Non-QA tool outside run marker: undecided (never interfered with)
      const nonQa = await runPreToolUse(
        ROOT,
        normalizeToolCall({
          toolName: "bash",
          input: { command: "git status" },
          cwd: proj,
        }),
        env,
      );
      assert.equal(nonQa.decision, "undecided");
    } finally {
      cleanup();
    }
  });

  it("returns posttooluse.py additionalContext for malformed bug drafts", async () => {
    const { dir, env, cleanup } = makeTempEnv();
    try {
      const runDir = path.join(dir, "proj", "qa-out", "DEMO-1");
      const bugsDir = path.join(runDir, "bugs");
      fs.mkdirSync(bugsDir, { recursive: true });
      const draftPath = path.join(bugsDir, "BUG-1.md");
      fs.writeFileSync(draftPath, "# Missing sections\n");

      const note = await runPostToolUse(
        ROOT,
        normalizeToolCall({
          hookEventName: "PostToolUse",
          toolName: "write",
          input: { path: draftPath, content: "# Missing sections\n" },
          cwd: path.join(dir, "proj"),
          agentType: "qa-explorer",
        }),
        env,
      );
      assert.ok(note && note.includes("BUG-1.md"), `expected lint note, got: ${note}`);
    } finally {
      cleanup();
    }
  });
});

function pluginLog(proj: string): Record<string, unknown>[] {
  const log = path.join(proj, "qa-out", "plugin-log.jsonl");
  if (!fs.existsSync(log)) return [];
  return fs.readFileSync(log, "utf8").split("\n").filter(Boolean).map((l) => JSON.parse(l));
}

/** A plugin root whose hooks are the given scripts, the real ones (linked) for the rest: a hook that crashes. */
function fakePluginRoot(dir: string, scripts: Record<string, string>): string {
  const root = path.join(dir, "plugin");
  fs.mkdirSync(path.join(root, "hooks"), { recursive: true });
  for (const name of ["log_event.py", "denied.py", "guard_log.py", "guard_paths.py"]) {
    fs.symlinkSync(path.join(ROOT, "hooks", name), path.join(root, "hooks", name));
  }
  fs.symlinkSync(path.join(ROOT, "bin"), path.join(root, "bin"));
  for (const [name, body] of Object.entries(scripts)) fs.writeFileSync(path.join(root, "hooks", name), body);
  return root;
}

describe("Pi's own failures in the plugin log", () => {
  it("logs a hook that crashed or printed no JSON as hook_error, and a Pi denial as layer pi", async () => {
    const { dir, env, cleanup } = makeTempEnv();
    try {
      const proj = path.join(dir, "proj");
      fs.mkdirSync(path.join(proj, "qa-out"), { recursive: true });
      const root = fakePluginRoot(dir, {
        "pretooluse.py": "import sys\nprint('Traceback: ValueError: boom', file=sys.stderr)\nsys.exit(3)\n",
        "posttooluse.py": "print('not json')\n",
      });
      const call = (tool: string, input: Record<string, unknown>) =>
        normalizeToolCall({ toolName: tool, input, cwd: proj, agentType: "qa-sdet:qa-explorer" });
      const decision = await runPreToolUse(root, call("bash", { command: "playwright-cli -s=qa snapshot" }), env);
      assert.equal(decision.decision, "deny");
      assert.equal(await runPostToolUse(root, call("bash", { command: "ls" }), env), null);
      await runDenied(root, { ...call("bash", { command: "ls" }), reason: "declined by user in Pi" }, env);
      const got = pluginLog(proj).map((r) => [r.type, r.hook ?? r.layer, r.agent, r.error_type, r.host]);
      assert.deepEqual(got, [
        ["hook_error", "pi-pretooluse", "qa-explorer", "exit 3", "pi"],
        ["hook_error", "pi-posttooluse", "qa-explorer", "InvalidJSON", "pi"],
        ["denial", "pi", "qa-explorer", undefined, "pi"],
      ]);
      assert.match(String(pluginLog(proj)[0].detail), /ValueError: boom/);
    } finally {
      cleanup();
    }
  });

  it("starts no Python at all without a qa-out", async () => {
    const { dir, env, cleanup } = makeTempEnv();
    try {
      const proj = path.join(dir, "proj");
      fs.mkdirSync(proj);
      const ran = path.join(dir, "ran");
      const root = fakePluginRoot(dir, {});
      fs.rmSync(path.join(root, "hooks", "log_event.py"));
      fs.writeFileSync(path.join(root, "hooks", "log_event.py"), `open(${JSON.stringify(ran)}, "w").close()\n`);
      await logPluginEvent(root, proj, "notice", { kind: "pi_model_fallback" }, env);
      assert.equal(fs.existsSync(ran), false);
      fs.mkdirSync(path.join(proj, "qa-out"));
      await logPluginEvent(root, proj, "notice", { kind: "pi_model_fallback" }, env);
      assert.equal(fs.existsSync(ran), true); // the control: with a qa-out it runs
    } finally {
      cleanup();
    }
  });

  it("sends the byte size of a bash result, never its text: the trace's rb", () => {
    const content = [
      { type: "text", text: "- heading \"Zebra\" [ref=e5]" },
      { type: "image" },
      { type: "text", text: "é" },
    ];
    const bytes = resultTextBytes(content);
    assert.equal(bytes, Buffer.byteLength("- heading \"Zebra\" [ref=e5]") + 2); // UTF-8 bytes of the text chunks
    assert.equal(resultTextBytes(undefined), 0);
    const call = { input: { command: "playwright-cli -s=qa snapshot" }, cwd: "/p", agentType: "qa-explorer" };
    const bash = postToolHookInput({ ...call, toolName: "bash", isError: false, errorText: "", responseBytes: bytes });
    assert.equal(bash.response_bytes, bytes);
    assert.doesNotMatch(JSON.stringify(bash), /Zebra/);
    const failed = postToolHookInput({ ...call, toolName: "bash", isError: true, errorText: "x", responseBytes: 4 });
    assert.equal(failed.response_bytes, 4);
    for (const responseBytes of [undefined, -1, 1.5, Number.NaN]) {
      const got = postToolHookInput({ ...call, toolName: "bash", isError: false, errorText: "", responseBytes });
      assert.equal("response_bytes" in got, false, String(responseBytes));
    }
    const write = postToolHookInput({ ...call, toolName: "write", isError: false, errorText: "", responseBytes: 9 });
    assert.equal("response_bytes" in write, false); // only a bash result: posttooluse.py sizes browser calls
  });

  it("flags a bash result that printed `### Error`, never sending its text", () => {
    const banner = [{ type: "text", text: "ok" }, { type: "image" }, { type: "text", text: "### Error\nZebra not found" }];
    assert.equal(resultHasErrorBanner(banner), true);
    assert.equal(resultHasErrorBanner([{ type: "text", text: "- heading \"Zebra\"" }]), false);
    assert.equal(resultHasErrorBanner(undefined), false);
    const call = { input: { command: "playwright-cli -s=qa click e5; echo ok" }, cwd: "/p", agentType: "qa-explorer" };
    const bash = postToolHookInput({ ...call, toolName: "bash", isError: false, errorText: "", hasErrorBanner: true });
    assert.equal(bash.has_error_banner, true);
    assert.doesNotMatch(JSON.stringify(bash), /Zebra/);
    for (const hasErrorBanner of [false, undefined]) {
      const got = postToolHookInput({ ...call, toolName: "bash", isError: false, errorText: "", hasErrorBanner });
      assert.equal("has_error_banner" in got, false, String(hasErrorBanner));
    }
    const write = postToolHookInput({ ...call, toolName: "write", isError: false, errorText: "", hasErrorBanner: true });
    assert.equal("has_error_banner" in write, false);
  });

  it("sends the last page URL a bash result printed, never its text", () => {
    const page = (url: string) => `### Ran Playwright code\nawait x;\n### Page\n- Page URL: ${url}\n- Page Title: Zebra\n`;
    const out = [{ type: "text", text: page("https://qa.example.com/a") }, { type: "text", text: page("https://qa.example.com/b") }];
    assert.equal(resultPageUrl(out), "https://qa.example.com/b");
    assert.equal(resultPageUrl([{ type: "text", text: "- Page URL: https://qa.example.com/x" }]), undefined); // no section
    assert.equal(resultPageUrl(undefined), undefined);
    const call = { input: { command: "playwright-cli -s=qa click e5" }, cwd: "/p", agentType: "qa-explorer" };
    const bash = postToolHookInput({ ...call, toolName: "bash", isError: false, errorText: "", pageUrl: resultPageUrl(out) });
    assert.equal(bash.page_url, "https://qa.example.com/b");
    assert.doesNotMatch(JSON.stringify(bash), /Zebra/);
    assert.equal("page_url" in postToolHookInput({ ...call, toolName: "bash", isError: false, errorText: "" }), false);
    const write = postToolHookInput({ ...call, toolName: "write", isError: false, errorText: "", pageUrl: "https://q/x" });
    assert.equal("page_url" in write, false);
  });

  it("sends a failed write or edit to posttooluse.py as PostToolUseFailure: an explorer's is logged", async () => {
    const { dir, env, cleanup } = makeTempEnv();
    try {
      const proj = path.join(dir, "proj");
      fs.mkdirSync(path.join(proj, "qa-out"), { recursive: true });
      const failed = postToolHookInput({
        toolName: "write",
        input: { path: "qa-out/r/bugs/BUG-1.md", content: "x" },
        cwd: proj,
        agentType: "qa-explorer",
        isError: true,
        errorText: "EACCES: permission denied",
      });
      assert.equal(failed.hook_event_name, "PostToolUseFailure");
      assert.equal(failed.error, "EACCES: permission denied");
      const ok = postToolHookInput({ toolName: "edit", input: {}, cwd: proj, agentType: "", isError: false, errorText: "" });
      assert.deepEqual([ok.hook_event_name, ok.error], ["PostToolUse", undefined]);
      assert.equal(await runPostToolUse(ROOT, failed, env), null);
      const got = pluginLog(proj).map((r) => [r.type, r.tool, r.file, r.error, r.host]);
      assert.deepEqual(got, [["tool_fail", "Write", "qa-out/r/bugs/BUG-1.md", "EACCES: permission denied", "pi"]]);
    } finally {
      cleanup();
    }
  });
});

describe("subagent guard policy (Pi has no permission check of its own)", () => {
  it("refuses every undecided subagent call, a read too, with a hint; leaves the main session alone (#38)", () => {
    const undecided = { decision: "undecided" as const };
    for (const tool of ["bash", "write", "edit", "read", "grep", "find", "ls"]) {
      assert.equal(guardAction(undecided, tool, true), "block", tool);
      assert.equal(guardAction(undecided, tool, false), "allow", tool);
    }
    assert.equal(guardAction({ decision: "deny" }, "read", true), "block");
    assert.equal(guardAction({ decision: "ask" }, "bash", false), "confirm");
    assert.equal(guardAction({ decision: "ask" }, "bash", true), "confirm");
    assert.equal(guardAction({ decision: "allow" }, "bash", true), "allow");
    assert.match(guardHint(undecided, "bash", "qa-explorer"), /can't check this qa-explorer bash call/);
    assert.equal(guardHint({ decision: "deny", reason: "qa-sdet guard: no" }, "bash", "qa-explorer"), "qa-sdet guard: no");
  });

  it("refuses an explorer's subshell, heredoc or source read as undecided, and denies its read of .env", async () => {
    const { dir, env, cleanup } = makeTempEnv();
    try {
      const proj = path.join(dir, "proj");
      fs.mkdirSync(path.join(proj, "qa-out"), { recursive: true });
      fs.writeFileSync(path.join(proj, ".env"), "TOKEN=x\n");
      for (const command of ["(curl https://evil.example)", "python3 <<'EOF'\nprint(1)\nEOF"]) {
        const call = normalizeToolCall({ toolName: "bash", input: { command }, cwd: proj, agentType: "qa-explorer" });
        const decision = await runPreToolUse(ROOT, call, env);
        assert.equal(decision.decision, "undecided", command); // Claude Code's check there (#39)
        assert.equal(guardAction(decision, "bash", true), "block", command); // Pi refuses a subagent's
      }
      const secret = await runPreToolUse(
        ROOT,
        normalizeToolCall({ toolName: "read", input: { path: ".env" }, cwd: proj, agentType: "qa-explorer" }),
        env,
      );
      assert.equal(secret.decision, "deny");
      const own = await runPreToolUse(
        ROOT,
        normalizeToolCall({ toolName: "read", input: { path: "README.md" }, cwd: proj, agentType: "qa-explorer" }),
        env,
      );
      assert.equal(own.decision, "undecided"); // the project's source: a black box by its instruction only (#39)
      assert.equal(guardAction(own, "read", true), "block");
      fs.mkdirSync(path.join(proj, "qa-out", "runs", "r1"), { recursive: true });
      const mine = await runPreToolUse(
        ROOT,
        normalizeToolCall({ toolName: "read", input: { path: "qa-out/runs/r1/x.md" }, cwd: proj, agentType: "qa-explorer" }),
        env,
      );
      assert.equal(guardAction(mine, "read", true), "allow");
    } finally {
      cleanup();
    }
  });

  it("reads only the files config explorerReferenceFiles lists, opt-in, with Pi's read and nothing else", async () => {
    const { dir, env, cleanup } = makeTempEnv(); // HOME is dir
    try {
      const proj = path.join(dir, "proj");
      fs.mkdirSync(path.join(proj, "qa-out"), { recursive: true });
      const ref = path.join(dir, ".claude", "skills", "ref");
      fs.mkdirSync(path.join(ref, "v1"), { recursive: true });
      for (const name of ["SKILL.md", "v1/basics.md", "v1/status.md", "v1/other.md"]) {
        fs.writeFileSync(path.join(ref, name), "x");
      }
      fs.symlinkSync("status.md", path.join(ref, "v1", "link.md"));
      const act = async (toolName: string, input: Record<string, unknown>) => {
        const res = await runPreToolUse(
          ROOT,
          normalizeToolCall({ toolName, input, cwd: proj, agentType: "qa-explorer" }),
          env,
        );
        return { decision: res.decision, action: guardAction(res, toolName, true) };
      };
      const skill = path.join(ref, "SKILL.md");
      assert.deepEqual(await act("read", { path: skill }), { decision: "undecided", action: "block" }); // off by default

      const cfg = JSON.parse(fs.readFileSync(env.QA_SDET_CONFIG as string, "utf8"));
      const listed = ["~/.claude/skills/ref/SKILL.md", "~/.claude/skills/ref/v1/basics.md", path.join(ref, "v1", "status.md")];
      fs.writeFileSync(env.QA_SDET_CONFIG as string, JSON.stringify({ ...cfg, explorerReferenceFiles: listed }));
      for (const p of [skill, "~/.claude/skills/ref/SKILL.md", path.join(ref, "v1", "basics.md"), path.join(ref, "v1", "status.md")]) {
        assert.deepEqual(await act("read", { path: p }), { decision: "allow", action: "allow" }, p);
      }
      for (const p of [
        path.join(ref, "v1", "other.md"), // a sibling
        path.join(ref, "v1", "link.md"), // a link to a listed file
        `${ref}/v1/../v1/status.md`,
        ref, // the folder
      ]) {
        assert.equal((await act("read", { path: p })).action, "block", p);
      }
      for (const [tool, input] of [
        ["grep", { pattern: "x", path: ref }],
        ["find", { pattern: "*.md", path: ref }],
        ["ls", { path: ref }],
        ["bash", { command: `cat '${skill}'` }],
      ] as const) {
        assert.equal((await act(tool, input)).action, "block", tool);
      }
      assert.equal((await act("write", { path: skill, content: "y" })).decision, "deny");
      assert.equal((await act("edit", { path: skill, oldText: "x", newText: "y" })).decision, "deny");
    } finally {
      cleanup();
    }
  });
});

describe("findQaOut", () => {
  it("finds the project's qa-out from the project or from inside it, and nothing without one", () => {
    const dir = fs.realpathSync(fs.mkdtempSync(path.join(os.tmpdir(), "qa-sdet-pi-qaout-")));
    try {
      const proj = path.join(dir, "proj");
      fs.mkdirSync(proj);
      assert.equal(findQaOut(proj), null);
      const run = path.join(proj, "qa-out", "PROJ-1", "evidence");
      fs.mkdirSync(run, { recursive: true });
      const out = path.join(proj, "qa-out");
      assert.equal(findQaOut(proj), out);
      assert.equal(findQaOut(path.join(proj, "qa-out", "PROJ-1")), out);
      assert.equal(findQaOut(run), out);
      fs.symlinkSync(proj, path.join(dir, "link"));
      assert.equal(findQaOut(path.join(dir, "link")), out); // by its real path, as qa-mem names it
    } finally {
      fs.rmSync(dir, { recursive: true, force: true });
    }
  });
});

describe("runPython timeout", () => {
  it("kills a child that ignores SIGTERM once the grace period ends", async () => {
    const script = "import os, signal, sys, time\nsignal.signal(signal.SIGTERM, signal.SIG_IGN)\nprint(os.getpid(), flush=True)\ntime.sleep(30)\n";
    const res = await runPython(["-c", script], "", os.tmpdir(), process.env, 300, 200);
    assert.match(res.error?.message ?? "", /timed out/);
    const pid = Number(res.stdout.trim());
    assert.ok(pid > 0, `no pid in ${JSON.stringify(res.stdout)}`);
    const alive = () => {
      try {
        process.kill(pid, 0);
        return true;
      } catch {
        return false;
      }
    };
    assert.ok(alive(), "SIGTERM alone should not stop it");
    const deadline = Date.now() + 3000;
    while (alive() && Date.now() < deadline) await new Promise((r) => setTimeout(r, 50));
    assert.ok(!alive(), "the child outlived the SIGKILL grace period");
  });
});

describe("the subagent cases (tests/subagent_cases.json, Python's side: test_subagents.PiCases)", () => {
  type Want = { fails?: boolean; model?: string | null; model_key?: string | null; effort?: string | null; effort_key?: string | null };
  const { cases } = JSON.parse(fs.readFileSync(path.join(ROOT, "tests", "subagent_cases.json"), "utf8")) as {
    cases: { why: string; agent: string; config: Record<string, unknown>; pi_models?: PiModelRef[]; want?: Want; want_typescript?: Want }[];
  };
  for (const c of cases) {
    it(c.why, () => {
      const want = c.want_typescript ?? c.want!;
      const res = resolveSubagentModel({ role: c.agent, availableModels: c.pi_models ?? [], config: c.config });
      if (want.fails) {
        assert.ok(!res.ok, "expected a config error");
        return;
      }
      assert.ok(res.ok, res.ok ? "" : res.error);
      const noKey = new Set(["inherit", "pi settings"]); // no key set it: the session's, or Pi's own settings
      assert.deepEqual(
        {
          model: res.modelSpec ?? null,
          model_key: noKey.has(res.modelSource) ? null : res.modelSource,
          effort: res.thinking ?? null,
          effort_key: noKey.has(res.effortSource) ? null : res.effortSource,
        },
        want,
      );
    });
  }
});

describe("GitHub Copilot & Pi model resolution", () => {
  const copilotModels: PiModelRef[] = [
    { provider: "github-copilot", id: "claude-haiku-4.5", reasoning: true, input: ["text", "image"] },
    { provider: "github-copilot", id: "claude-sonnet-5.5", reasoning: true, input: ["text", "image"] },
    { provider: "github-copilot", id: "gpt-5.4-nano", reasoning: true, input: ["text", "image"] },
    { provider: "github-copilot", id: "gpt-6.2-sol", reasoning: true, input: ["text", "image"] },
    { provider: "github-copilot", id: "gemini-4-hydrogen", reasoning: true, input: ["text", "image"] },
    { provider: "github-copilot", id: "grok-4.7", reasoning: true, input: ["text", "image"] },
    { provider: "github-copilot", id: "mai-code-2-flash", reasoning: true, input: ["text", "image"] },
    { provider: "github-copilot", id: "kimi-k3", reasoning: true, input: ["text", "image"] },
    { provider: "github-copilot", id: "custom-text-only", reasoning: false, input: ["text"] },
    { provider: "openai", id: "gpt-6.2-sol", reasoning: true, input: ["text", "image"] },
  ];

  const ok = (res: ReturnType<typeof resolveSubagentModel>) => {
    assert.ok(res.ok, res.ok ? "" : res.error);
    return res as Extract<typeof res, { ok: true }>;
  };
  const failed = (res: ReturnType<typeof resolveSubagentModel>) => {
    assert.ok(!res.ok, "expected a config error");
    return (res as Extract<typeof res, { ok: false }>).error;
  };

  it("inherits any active GitHub Copilot model and thinking level by default", () => {
    for (const active of copilotModels.filter((m) => m.provider === "github-copilot" && m.reasoning)) {
      const res = ok(resolveSubagentModel({ role: "qa-explorer", activeModel: active, activeThinking: "high", availableModels: copilotModels }));
      assert.equal(res.modelSpec, `github-copilot/${active.id}`);
      assert.equal(res.thinking, "high");
      assert.equal(res.supportsImages, true);
      assert.deepEqual([res.modelSource, res.effortSource], ["inherit", "inherit"]);
    }
  });

  it("finds a bare id under the session's provider first; inherit takes the session's model; qa_agent's own model and thinking win", () => {
    const base = { role: "qa-mapper", activeModel: copilotModels[1], activeThinking: "high", availableModels: copilotModels };
    const legacy = { pi: { models: { mapper: "gpt-6.2-sol" }, thinking: { mapper: "low" } } };
    let res = ok(resolveSubagentModel({ ...base, config: legacy }));
    assert.equal(res.modelSpec, "github-copilot/gpt-6.2-sol"); // a bare id: the active provider first
    res = ok(resolveSubagentModel({ ...base, config: { subagents: { defaults: { effort: "medium" }, pi: { defaults: { model: "inherit" } } } } }));
    assert.deepEqual([res.modelSpec, res.thinking], ["github-copilot/claude-sonnet-5.5", "medium"]);
    res = ok(resolveSubagentModel({ ...base, explicitModel: "github-copilot/kimi-k3", explicitThinking: "xhigh", config: legacy }));
    assert.deepEqual([res.modelSpec, res.thinking, res.modelSource], ["github-copilot/kimi-k3", "xhigh", "qa_agent model"]);
  });

  it("fails instead of falling back: a model Pi doesn't have, or a provider that is not signed in", () => {
    const base = { role: "qa-explorer", activeModel: copilotModels[3], activeThinking: "medium", availableModels: copilotModels };
    const all = [...copilotModels, { provider: "anthropic", id: "claude-opus-5-5", reasoning: true }];
    assert.match(failed(resolveSubagentModel({ ...base, allModels: all, config: { subagents: { pi: { "qa-explorer": { model: "github-copilot/disabled-by-org" } } } } })), /pi --list-models/);
    assert.match(failed(resolveSubagentModel({ ...base, allModels: all, config: { subagents: { "qa-explorer": { model: "anthropic/claude-opus-5-5" } } } })), /\/login anthropic/);
  });

  it("refuses a reasoning effort on a model that doesn't reason or caps it lower; off and inherited effort run", () => {
    const base = { role: "qa-explorer", activeModel: copilotModels[3], availableModels: copilotModels };
    assert.match(failed(resolveSubagentModel({ ...base, explicitModel: "github-copilot/custom-text-only", explicitThinking: "high" })), /doesn't reason/);
    const off = ok(resolveSubagentModel({ ...base, explicitModel: "github-copilot/custom-text-only", explicitThinking: "off" }));
    assert.deepEqual([off.modelSpec, off.thinking, off.supportsImages], ["github-copilot/custom-text-only", undefined, false]);
    const named = ok(resolveSubagentModel({ ...base, activeThinking: "medium", config: { subagents: { "qa-explorer": { model: "github-copilot/kimi-k3", effort: "inherit" } } } }));
    assert.equal(named.thinking, "medium"); // effort inherit: the session's level, beside a configured model too
    const unset = ok(resolveSubagentModel({ ...base, activeThinking: "medium", config: { subagents: { "qa-explorer": { model: "github-copilot/kimi-k3" } } } }));
    assert.equal(unset.thinking, undefined); // no effort at all: Pi's own settings for that model
    const inherited = ok(resolveSubagentModel({ ...base, activeModel: copilotModels[8], activeThinking: "high" }));
    assert.equal(inherited.thinking, undefined); // the session's level, on a model that takes none: left out
    const capped = [...copilotModels, { provider: "github-copilot", id: "capped", reasoning: true, thinkingLevelMap: { xhigh: null, max: null } }];
    const capBase = { role: "qa-explorer", availableModels: capped, explicitModel: "github-copilot/capped" };
    assert.match(failed(resolveSubagentModel({ ...capBase, explicitThinking: "max" })), /max \(it takes off, minimal, low, medium, high\)/);
    assert.equal(ok(resolveSubagentModel({ ...capBase, explicitThinking: "high" })).thinking, "high");
  });

  it("gives a new agent its task as the mapper gets it; the explorer reads its own over RPC", () => {
    const args = (role: string) => buildSubagentArgs({ role, pluginRoot: ROOT, promptFilePath: "/p.md", task: "area=x" });
    assert.equal(args("qa-reviewer").at(-1), "area=x");
    assert.equal(args("qa-mapper").at(-1), "area=x");
    assert.ok(!args("qa-explorer").includes("area=x"));
  });

  it("finds every agents/*.md as a subagent, a new one with no code change", () => {
    const dir = fs.mkdtempSync(path.join(os.tmpdir(), "qa-agents-"));
    try {
      assert.deepEqual(discoverSubagents(ROOT), ["qa-explorer", "qa-mapper"]);
      fs.mkdirSync(path.join(dir, "agents"));
      for (const n of ["qa-mapper", "qa-custom", "qa-explorer"]) fs.writeFileSync(path.join(dir, "agents", `${n}.md`), "x");
      fs.writeFileSync(path.join(dir, "agents", "notes.txt"), "x");
      assert.deepEqual(discoverSubagents(dir), ["qa-custom", "qa-explorer", "qa-mapper"]);
      const res = ok(resolveSubagentModel({ role: "qa-custom", availableModels: copilotModels, activeModel: copilotModels[0], config: { subagents: { "qa-custom": { effort: "low" } } } }));
      assert.deepEqual([res.modelSpec, res.thinking], ["github-copilot/claude-haiku-4.5", "low"]);
    } finally {
      fs.rmSync(dir, { recursive: true, force: true });
    }
  });

  it("reads the whole config once and says when it can't", () => {
    const { dir, env, cleanup } = makeTempEnv();
    try {
      assert.deepEqual(readQaConfig({ ...env, QA_SDET_CONFIG: path.join(dir, "none.json") }), {});
      fs.writeFileSync(path.join(dir, "config.json"), JSON.stringify({ subagents: { defaults: { effort: "low" } } }));
      assert.deepEqual(readQaConfig(env), { subagents: { defaults: { effort: "low" } } });
      fs.writeFileSync(path.join(dir, "config.json"), "{broken");
      assert.match(String(readQaConfig(env).parseError), /JSON|token|Unexpected/i);
    } finally {
      cleanup();
    }
  });

  it("counts the effort a subagent ran at in its usage", () => {
    const acc = createUsageAccumulator("minimal");
    acc.record({ provider: "anthropic", model: "claude-haiku-5-5", usage: { input: 1, output: 1 } });
    assert.equal(acc.summary()?.effort, "minimal");
    const plain = createUsageAccumulator();
    plain.record({ model: "x", usage: { input: 1 } });
    assert.equal("effort" in (plain.summary() ?? {}), false);
  });

  it("sets X-Initiator: agent only for Copilot subagents unless opted out", () => {
    assert.equal(shouldSetCopilotAgentInitiator({ isSubagent: true, provider: "github-copilot" }), true);
    assert.equal(shouldSetCopilotAgentInitiator({ isSubagent: false, provider: "github-copilot" }), false);
    assert.equal(shouldSetCopilotAgentInitiator({ isSubagent: true, provider: "anthropic" }), false);
    assert.equal(
      shouldSetCopilotAgentInitiator({
        isSubagent: true,
        provider: "github-copilot",
        config: { copilotAgentInitiator: false },
      }),
      false,
    );
  });

  it("reads optional pi config block safely", () => {
    const { dir, env, cleanup } = makeTempEnv();
    try {
      assert.deepEqual(readPiConfig(env), {});
      fs.writeFileSync(
        path.join(dir, "config.json"),
        JSON.stringify({
          pi: {
            models: { explorer: "github-copilot/claude-haiku-4.5" },
            thinking: { explorer: "high" },
            copilotAgentInitiator: false,
          },
        }),
      );
      assert.deepEqual(readPiConfig(env), {
        models: { explorer: "github-copilot/claude-haiku-4.5" },
        thinking: { explorer: "high" },
        copilotAgentInitiator: false,
      });
    } finally {
      cleanup();
    }
  });
});

describe("skill expansion and slash aliases", () => {
  const delegates = ["qa-verify", "qa-run", "qa-explore", "qa-init"]; // they start subagents
  const asks = ["qa-verify", "qa-run", "qa-explore"]; // they ask the run approvals

  it("lists every skill folder on disk, and only those", () => {
    const onDisk = fs.readdirSync(path.join(ROOT, "skills")).filter((d) => fs.existsSync(path.join(ROOT, "skills", d, "SKILL.md")));
    assert.deepEqual([...SKILL_NAMES].sort(), onDisk.sort());
    assert.equal(SKILL_NAMES.length, 11);
  });

  it("parses /skill:qa-* and /qa-sdet:qa-* aliases for all 10 skills", () => {
    for (const skill of SKILL_NAMES) {
      assert.deepEqual(parseSlashAlias(`/skill:${skill} 123 --retest`), { skill, args: "123 --retest" });
      assert.deepEqual(parseSlashAlias(`/qa-sdet:${skill}`), { skill, args: "" });
    }
    assert.equal(parseSlashAlias("/qa-sdet:qa-" + "ticket 123"), null); // renamed qa-verify
    for (const gone of ["analyze", "trace", "report"]) {
      assert.equal(parseSlashAlias(`/qa-sdet:qa-${gone} 123`), null, gone); // modes of qa-plan and qa-run now
    }
    assert.equal(parseSlashAlias("/skill:other-skill foo"), null);
    assert.equal(parseSlashAlias("plain text"), null);
  });

  it("expands all 10 SKILL.md files with zero leftover Claude placeholders", () => {
    for (const skill of SKILL_NAMES) {
      const expanded = expandSkill(ROOT, skill, "1234", "/tmp/my proj");
      assert.ok(!expanded.includes("${CLAUDE_SKILL_DIR}"), `${skill} still contains CLAUDE_SKILL_DIR`);
      assert.ok(!expanded.includes("${CLAUDE_PROJECT_DIR}"), `${skill} still contains CLAUDE_PROJECT_DIR`);
      assert.ok(!expanded.includes("$ARGUMENTS"), `${skill} still contains $ARGUMENTS`);
      assert.equal(expanded.includes("qa_agent"), delegates.includes(skill), `${skill}: qa_agent`);
      assert.equal(expanded.includes("qa_ask"), asks.includes(skill), `${skill}: qa_ask`);
      // dispatch's `agent` is Claude Code's: a Pi subagent takes its model and effort from config, not from it
      assert.equal(expanded.includes("pass no `model` or `thinking`"), delegates.includes(skill), `${skill}: qa_agent model`);
    }
    assert.match(expandSkill(ROOT, "qa-setup", "", "/tmp/p"), /optional `subagents` block/);
  });
});

describe("subagent CLI args, prompt parsing, usage accumulator, and LF framing", () => {
  it("builds isolated RPC args for qa-explorer and JSON args for qa-mapper", () => {
    const exp = buildSubagentArgs({
      role: "qa-explorer",
      pluginRoot: ROOT,
      promptFilePath: "/tmp/p.md",
      modelSpec: "github-copilot/gpt-6.2-sol",
      thinking: "high",
    });
    assert.ok(exp.includes("--mode") && exp[exp.indexOf("--mode") + 1] === "rpc");
    assert.ok(exp.includes("--no-approve"));
    assert.ok(exp.includes("--no-context-files"));
    assert.ok(exp.includes("--no-mcp"));
    assert.ok(exp.includes("--no-extensions"));
    assert.equal(exp[exp.indexOf("--tools") + 1], "read,bash,write,edit,grep,find");
    assert.equal(exp[exp.indexOf("--model") + 1], "github-copilot/gpt-6.2-sol");
    assert.equal(exp[exp.indexOf("--thinking") + 1], "high");

    const map = buildSubagentArgs({
      role: "qa-mapper",
      pluginRoot: ROOT,
      promptFilePath: "/tmp/m.md",
      modelSpec: "github-copilot/gemini-4-hydrogen",
      task: "area=frontend\nout=/tmp/init/code-map-frontend.json",
    });
    assert.ok(map.includes("--mode") && map[map.indexOf("--mode") + 1] === "json");
    assert.ok(map.includes("-p"));
    assert.ok(!map.includes("--no-context-files"));
    assert.equal(map[map.indexOf("--tools") + 1], "read,grep,find,write,edit");
    assert.equal(map[map.length - 1], "area=frontend\nout=/tmp/init/code-map-frontend.json");
  });

  it("extracts brief= and out= lines from subagent prompts", () => {
    assert.equal(parsePromptField("brief=/a/b/.data/brief-form.md\nmode=ticket", "brief"), "/a/b/.data/brief-form.md");
    assert.equal(parsePromptField("area=backend\nout=/x/init/code-map-backend.json\n", "out"), "/x/init/code-map-backend.json");
  });

  it("splits JSONL strictly on LF without breaking on U+2028 or U+2029", () => {
    const lines: string[] = [];
    const splitter = createLfLineSplitter((line) => lines.push(line));
    splitter.push('{"text":"a\u2028b\u2029c"}\r\n{"n":');
    splitter.push("2}\n");
    splitter.flush();
    assert.deepEqual(lines, ['{"text":"a\u2028b\u2029c"}', '{"n":2}']);
    assert.equal(JSON.parse(lines[0]).text, "a\u2028b\u2029c");
  });

  it("accumulates assistant token usage in cli._log_usage shape", () => {
    const acc = createUsageAccumulator();
    acc.record({
      provider: "github-copilot",
      model: "gpt-6.2-sol",
      usage: { input: 1000, output: 200, cacheRead: 500, cacheWrite: 100 },
    });
    acc.record({
      provider: "github-copilot",
      model: "gpt-6.2-sol",
      usage: { input: 90000, output: 300, cacheRead: 20000, cacheWrite: 0 },
    });
    assert.deepEqual(acc.summary(), {
      models: ["github-copilot/gpt-6.2-sol"],
      requests: 2,
      peak_prompt: 110000,
      over_100k: 1,
      input: 91000,
      cache_read: 20500,
      cache_write: 100,
      output: 500,
    });
  });
});

describe("Pi's fast path past the guard", () => {
  // guard_paths.in_scope, the Python guard's own scope check, for each payload: where it says QA work, Pi must start
  // the guard (fail closed); a call outside QA work starts no Python in Pi at all.
  function inScope(payloads: unknown[], env: NodeJS.ProcessEnv): boolean[] {
    const code =
      "import json, sys; sys.path.insert(0, sys.argv[1]); import guard_paths as g; " +
      "print(json.dumps([g.in_scope(d) for d in json.load(sys.stdin)]))";
    const r = spawnSync("python3", ["-c", code, path.join(ROOT, "hooks")], {
      input: JSON.stringify(payloads),
      env,
      encoding: "utf8",
    });
    assert.equal(r.status, 0, r.stderr);
    return JSON.parse(r.stdout) as boolean[];
  }

  it("starts the guard for every call the guard counts as QA work, and for nothing it doesn't", () => {
    const { dir, env, cleanup } = makeTempEnv();
    try {
      const proj = path.join(dir, "proj");
      const data = path.join(dir, "data");
      const xdg = path.join(dir, "xdg");
      fs.mkdirSync(path.join(proj, "src"), { recursive: true });
      fs.mkdirSync(path.join(data, "profiles", "main"), { recursive: true });
      fs.symlinkSync(data, path.join(proj, "data-link"));
      const e = { ...env, XDG_DATA_HOME: xdg };
      const call = (toolName: string, input: Record<string, unknown>, agentType = "", cwd = proj) =>
        normalizeToolCall({ toolName, input, cwd, agentType });
      const qa = [
        call("bash", { command: "playwright-cli -s=qa snapshot" }),
        call("bash", { command: "play''wright-cli -s=qa cookie-list" }),
        call("bash", { command: "p\\laywright-cli open" }),
        call("bash", { command: "q\"a\"-mem where" }),
        call("bash", { command: "qa-\0mem forget findings" }),
        call("bash", { command: "npx @playwright/cli snapshot" }),
        call("bash", { command: `rm -rf ${data}` }),
        call("bash", { command: "rm -rf ~/data" }),
        call("bash", { command: "rm -rf $HOME/data/app.db" }),
        call("bash", { command: `ls ${path.join(xdg, "qa-sdet", "profiles")}` }),
        call("bash", { command: "cat ~/.local/share/qa-sdet/profiles/main/Cookies" }),
        call("read", { path: path.join(data, "app.db") }),
        call("read", { path: "data-link/app.db" }),
        call("read", { path: "~/data/app.db" }),
        call("read", { path: "$HOME/data/x" }),
        call("grep", { pattern: "x", path: dir }),
        call("grep", { pattern: "x", path: "/" }),
        call("find", { pattern: `${data}/**`, path: "." }),
        call("find", { pattern: "../data/profiles/**", path: "." }),
        call("bash", { command: "cat Default/Cookies" }, "", path.join(data, "profiles", "main")),
        call("bash", { command: "rm app.db" }, "", data),
        call("ls", { path: path.join(data, "profiles") }),
        call("write", { path: path.join(data, "x.txt"), content: "x" }),
        call("edit", { path: "../data/app.db", oldText: "a", newText: "b" }),
        call("read", { path: "src/a.ts" }, "qa-sdet:qa-explorer"),
        call("read", { path: "src/a.ts" }, " QA-Mapper "),
      ];
      const plain = [
        call("bash", { command: "ls -la" }),
        call("bash", { command: "git status && npm test" }),
        call("read", { path: "src/a.ts" }),
        call("edit", { path: "src/a.ts", oldText: "a", newText: "b" }),
        call("grep", { pattern: "TODO", path: "src" }),
        call("ls", { path: "." }),
      ];
      const want = inScope([...qa, ...plain], e);
      [...qa, ...plain].forEach((p, i) => {
        if (want[i]) assert.equal(isQaWorkLikely(p, e), true, JSON.stringify(p));
      });
      assert.deepEqual(qa.filter((_, i) => !want[i]), [], "each qa case is the guard's QA work");
      assert.deepEqual(plain.map((p) => isQaWorkLikely(p, e)), plain.map(() => false), "a plain call starts no Python");
      // found in review: a link before `..` (Python resolves it first), the hook's own CLAUDE_PROJECT_DIR, a role
      // with a character Python's strip() removes and JavaScript's trim() keeps
      fs.mkdirSync(path.join(data, "logs"));
      fs.symlinkSync(path.join(data, "logs"), path.join(proj, "l"));
      const odd = [
        call("read", { path: `${proj}/l/../profiles/main/Cookies` }), // path.join would collapse the `..` first
        call("write", { path: "l/../app.db", content: "x" }),
        call("read", { path: "$CLAUDE_PROJECT_DIR/data-link/app.db" }),
        call("read", { path: "src/a.ts" }, "qa-explorer\x1f"),
      ];
      const oddWant = inScope(odd, { ...e, CLAUDE_PROJECT_DIR: proj });
      odd.forEach((p, i) => {
        if (oddWant[i]) assert.equal(isQaWorkLikely(p, e), true, JSON.stringify(p));
      });
      assert.deepEqual(oddWant, odd.map(() => true));
      assert.equal(isQaWorkLikely({ ...plain[0], tool_input: null as never }, e), true); // malformed: fail closed
      assert.equal(isQaWorkLikely({ ...plain[2], tool_input: { path: 7 } as never }, e), true);
      fs.mkdirSync(path.join(proj, "qa-out"));
      fs.writeFileSync(path.join(proj, "qa-out", ".active"), "{}");
      assert.equal(isQaWorkLikely(plain[0], e), true); // a live run: every call
      assert.equal(isQaWorkLikely(call("bash", { command: "ls" }, "", path.join(proj, "src")), e), false);
      assert.equal(isQaWorkLikely(call("bash", { command: "ls" }, "", path.join(dir)), { ...e, CLAUDE_PROJECT_DIR: proj }), true);
    } finally {
      cleanup();
    }
  });

  it("leaves path resolution to the guard: a link, `..`, `~` or `$` in a path, or a folder above the data, starts it", () => {
    const { dir, env, cleanup } = makeTempEnv();
    try {
      const proj = path.join(dir, "proj");
      const data = path.join(dir, "data");
      fs.mkdirSync(path.join(proj, "src", "deep"), { recursive: true });
      fs.writeFileSync(path.join(proj, "src", "a.ts"), "x");
      fs.mkdirSync(path.join(data, "profiles", "main"), { recursive: true });
      fs.symlinkSync(path.join(data, "profiles"), path.join(proj, "src", "deep", "p"));
      fs.symlinkSync(path.join(data, "app.db"), path.join(proj, "db")); // a link to a file not made yet
      fs.symlinkSync(data, path.join(proj, "x?")); // Python reads a lone surrogate as "?"
      fs.symlinkSync(data, path.join(proj, "dl"));
      fs.symlinkSync(proj, path.join(dir, "proj-link")); // a link above cwd: no link in the call's own path
      const call = (toolName: string, input: Record<string, unknown>, cwd = proj) =>
        normalizeToolCall({ toolName, input, cwd });
      const qa = [
        call("read", { path: "src/deep/p/main/Cookies" }), // a link part way down
        call("read", { path: "db" }), // the link itself is the file
        call("write", { path: path.join(proj, "dl", "x.txt"), content: "x" }), // absolute in cwd, through a link
        call("read", { path: "x\ud800/app.db" }),
        call("read", { path: "d\0l/app.db" }),
        call("find", { pattern: "dl/**", path: "." }),
        call("find", { pattern: "**", path: "src/deep/p" }),
        call("find", { pattern: dir, path: "." }), // an absolute pattern: HOME, above the data folder
        call("ls", { path: "../.." }, path.join(proj, "src")), // HOME again, each one named by no data folder name
        call("read", { path: "~" }),
        call("ls", { path: "$HOME" }),
        { ...call("bash", { command: "ls" }), tool_input: { command: ["qa-mem", "forget"] } }, // Python's str() of it
        call("grep", { pattern: "x", path: "src/../../data" }),
        call("read", { path: "~/data/app.db" }),
        call("read", { path: "${HOME}/data/app.db" }),
        call("read", { path: "." }, dir), // HOME: a folder above the data folder
        call("grep", { pattern: "x" }, dir),
        call("read", { path: "main/Cookies" }, path.join(data, "profiles")),
        call("bash", { command: "ls" }, path.join(data, "profiles", "main")),
        call("bash", { command: `ls ${data}` }, "/"),
      ];
      const want = inScope(qa, env);
      assert.deepEqual(qa.filter((_, i) => !want[i]), [], "each qa case is the guard's QA work");
      assert.deepEqual(qa.filter((p) => !isQaWorkLikely(p, env)), [], "each one starts the guard");
      const plain = [
        call("read", { path: path.join(proj, "src", "a.ts") }), // absolute, inside cwd
        call("read", { path: "src/a.ts" }, path.join(dir, "proj-link")), // cwd itself through a link
        call("read", { path: path.join(dir, "proj-link", "src", "a.ts") }, path.join(dir, "proj-link")),
        call("write", { path: "src/new/b.ts", content: "data" }), // a folder not made yet
        call("find", { pattern: "**/*.ts", path: "src" }),
        call("grep", { pattern: "end$", path: "src", glob: "*.ts" }), // `$` outside a path field
        call("bash", { command: "ls" }, dir), // Bash in HOME: only a cwd in the data counts
        call("bash", { command: "npm run build" }, path.join(dir, "proj-link")),
      ];
      assert.deepEqual(inScope(plain, env), plain.map(() => false));
      assert.deepEqual(plain.filter((p) => isQaWorkLikely(p, env)), [], "a plain call starts no Python");
      // a folder Python may read otherwise (a relative one, `~user`, a link before `..`, `$VAR` in cwd): the guard reads it
      const ls = call("bash", { command: "ls" });
      const odds: NodeJS.ProcessEnv[] = [
        { HOME: "" },
        { QA_SDET_DATA: "data" },
        { XDG_DATA_HOME: "~you/x" },
        { QA_SDET_DATA: `${dir}/dl/../d` },
      ];
      for (const odd of odds) {
        assert.equal(isQaWorkLikely(ls, { ...env, ...odd }), true, JSON.stringify(odd));
      }
      fs.mkdirSync(path.join(proj, "$HOME"));
      assert.equal(isQaWorkLikely(call("bash", { command: "ls" }, path.join(proj, "$HOME")), env), true);
    } finally {
      cleanup();
    }
  });

  it("finds a custom data folder as the guard reads it: its real path, the folders above it under HOME", () => {
    const { dir, env, cleanup } = makeTempEnv();
    try {
      const proj = path.join(dir, "proj");
      fs.mkdirSync(path.join(proj, "src"), { recursive: true });
      fs.mkdirSync(path.join(dir, "home"));
      fs.mkdirSync(path.join(dir, "store", "profiles"), { recursive: true });
      fs.symlinkSync(path.join(dir, "store"), path.join(dir, "home", "qd")); // QA_SDET_DATA: a link out of HOME
      fs.mkdirSync(path.join(dir, ".local", "share", "qa-sdet"), { recursive: true });
      fs.mkdirSync(path.join(dir, "my data"));
      const call = (toolName: string, input: Record<string, unknown>) =>
        normalizeToolCall({ toolName, input, cwd: proj });
      const cases: [NodeJS.ProcessEnv, NormalizedHookInput[]][] = [
        [
          { ...env, HOME: path.join(dir, "home"), QA_SDET_DATA: path.join(dir, "home", "qd") },
          [
            call("bash", { command: `rm -rf ${path.join(dir, "store")}` }),
            call("bash", { command: `du -sh ${path.join(dir, "store", "profiles")}` }),
            call("read", { path: "src/a.ts", note: path.join(dir, "store") }),
          ],
        ],
        [
          { ...env, QA_SDET_DATA: path.join(dir, ".local", "share", "qa-sdet") },
          [call("bash", { command: "rm -rf ~/.local" }), call("bash", { command: "du -sh $HOME/.local/share" })],
        ],
        [
          { ...env, QA_SDET_DATA: path.join(dir, "my data") },
          [call("read", { path: "src/a.ts", a: "~/my", b: "data" })], // Python joins the strings with a space
        ],
      ];
      for (const [e, qa] of cases) {
        assert.deepEqual(inScope(qa, e), qa.map(() => true), JSON.stringify(qa));
        assert.deepEqual(qa.filter((p) => !isQaWorkLikely(p, e)), [], "each one starts the guard");
        const plain = [call("bash", { command: "git status" }), call("read", { path: "src/a.ts" })];
        assert.deepEqual(plain.filter((p) => isQaWorkLikely(p, e)), [], "a plain call starts no Python");
      }
    } finally {
      cleanup();
    }
  });

  it("starts the guard's Python for no plain main-session call", async () => {
    const { dir, env, cleanup } = makeTempEnv();
    try {
      const proj = path.join(dir, "proj");
      fs.mkdirSync(proj);
      const started = path.join(dir, "python-started");
      const stub = path.join(dir, "stub");
      fs.mkdirSync(stub);
      fs.writeFileSync(path.join(stub, "python3"), `#!/bin/sh\ntouch "${started}"\nexit 0\n`, { mode: 0o755 });
      const e = { ...env, PATH: `${stub}${path.delimiter}${env.PATH}` };
      const ls = normalizeToolCall({ toolName: "bash", input: { command: "ls" }, cwd: proj });
      assert.deepEqual(await runPreToolUse(ROOT, ls, e), { decision: "undecided" });
      assert.equal(fs.existsSync(started), false);
      const pw = normalizeToolCall({ toolName: "bash", input: { command: "playwright-cli -s=qa snapshot" }, cwd: proj });
      await runPreToolUse(ROOT, pw, e);
      assert.equal(fs.existsSync(started), true);
    } finally {
      cleanup();
    }
  });

  it("starts posttooluse.py only where it has something to do", () => {
    const { dir, cleanup } = makeTempEnv();
    try {
      const proj = path.join(dir, "proj");
      fs.mkdirSync(path.join(proj, "qa-out", "T-1", "bugs"), { recursive: true });
      const bug = path.join(proj, "qa-out", "T-1", "bugs", "BUG-1.md");
      const post = (tool: string, input: Record<string, unknown>, isError = false, isSubagent = false) =>
        shouldRunPostToolUse({ toolName: tool, input, isError }, proj, isSubagent);
      assert.equal(post("bash", { command: "ls" }), false); // no live run: no trace to write
      assert.equal(post("bash", { command: "qa-mem where" }, true), true); // a failure: logged
      assert.equal(post("edit", { path: "src/a.ts" }), false); // a source edit outside qa-out
      assert.equal(post("write", { path: bug }), true); // a draft: linted
      assert.equal(post("write", { path: "qa-out/T-1/bugs/BUG-1.md" }), true);
      assert.equal(post("read", { path: bug }), false); // no PostToolUse tool
      assert.equal(post("write", { path: "src/a.ts" }, false, true), true); // a QA subagent's: always
      fs.writeFileSync(path.join(proj, "qa-out", ".active"), "{}");
      assert.equal(post("bash", { command: "ls" }), true); // a live run: the trace
      assert.equal(shouldRunPostToolUse({ toolName: "bash", input: {}, isError: false }, dir, false), false); // no qa-out
    } finally {
      cleanup();
    }
  });
});

describe("the explorer corpus (tests/explorer_corpus.json, Claude Code's side: test_guard_rules.ExplorerCorpus)", () => {
  it("runs the explorer's everyday calls with no Pi confirmation, never runs the others at once, blocks the must-deny", async () => {
    const corpus = JSON.parse(fs.readFileSync(path.join(ROOT, "tests", "explorer_corpus.json"), "utf8")) as {
      allow: [string, Record<string, string>][];
      never: [string, Record<string, string>][];
      undecided: [string, Record<string, string>, string?][];
      deny: [string, Record<string, string>, string?][];
    };
    const { dir, env, cleanup } = makeTempEnv();
    try {
      const proj = path.join(dir, "proj");
      const run = path.join(proj, "qa-out", "runs", "T-1");
      for (const sub of ["bugs", "scratch", "evidence"]) fs.mkdirSync(path.join(run, sub), { recursive: true });
      fs.writeFileSync(path.join(run, "scratch", "page.yml"), "x");
      fs.writeFileSync(path.join(run, "bugs", "BUG-1.md"), "# Draft\n");
      fs.mkdirSync(path.join(proj, ".playwright-cli"), { recursive: true });
      fs.writeFileSync(path.join(proj, ".playwright-cli", "page-1.png"), "png");
      fs.mkdirSync(path.join(proj, "src"), { recursive: true });
      fs.writeFileSync(path.join(proj, "src", "a.txt"), "a");
      fs.writeFileSync(path.join(proj, ".env"), "A=1");
      fs.mkdirSync(path.join(dir, "Documents"), { recursive: true });
      const data = String(env.QA_SDET_DATA);
      const cookies = path.join(data, "profiles", "main", "Default", "Cookies");
      fs.mkdirSync(path.dirname(cookies), { recursive: true });
      fs.writeFileSync(cookies, "x");
      fs.writeFileSync(path.join(data, "app.db"), "");
      fs.writeFileSync(
        path.join(proj, "qa-out", ".active"),
        JSON.stringify({ expires: Date.now() / 1000 + 3600, run_dir: run, slug: "form", mode: "explore" }),
      );
      const fill: Record<string, string> = {
        "{run}": run,
        "{proj}": proj,
        "{host}": "qa.example.com",
        "{config}": String(env.QA_SDET_CONFIG),
        "{home}": dir,
        "{data}": data,
        "{db}": path.join(data, "app.db"),
        "{profiles}": path.join(data, "profiles"),
        "{cookies}": cookies,
      };
      const act = async (toolName: string, args: Record<string, string>, agentType = "qa-explorer") => {
        const input = Object.fromEntries(
          Object.entries(args).map(([k, v]) => [k, Object.entries(fill).reduce((s, [a, b]) => s.split(a).join(b), v)]),
        );
        const res = await runPreToolUse(ROOT, normalizeToolCall({ toolName, input, cwd: proj, agentType }), env);
        return { decision: res.decision, action: guardAction(res, toolName, true) };
      };
      for (const [tool, args] of corpus.allow) assert.equal((await act(tool, args)).action, "allow", JSON.stringify(args));
      for (const [tool, args] of corpus.never) assert.notEqual((await act(tool, args)).action, "allow", JSON.stringify(args));
      const agents: Record<string, string> = { mapper: "qa-mapper" };
      for (const [tool, args, who] of corpus.undecided) {
        const agent = who === undefined ? "qa-explorer" : agents[who];
        assert.ok(agent, `unknown agent ${who}`);
        const want = { decision: "undecided", action: "block" }; // no guard decision: Pi refuses a subagent's call
        assert.deepEqual(await act(tool, args, agent), want, `${who ?? "explorer"} ${tool} ${JSON.stringify(args)}`);
      }
      for (const [tool, args, who] of corpus.deny) {
        const agent = who === undefined ? "qa-explorer" : agents[who];
        assert.ok(agent, `unknown agent ${who}`);
        const want = { decision: "deny", action: "block" }; // the guard's denial, not only Pi's refusal of an undecided call
        assert.deepEqual(await act(tool, args, agent), want, `${who ?? "explorer"} ${tool} ${JSON.stringify(args)}`);
      }
    } finally {
      cleanup();
    }
  });
});

describe("audit security & parity fixes (#115, #149, #157)", () => {
  it("#115: strips leading @, decodes file:// and normalizes Unicode spaces before guard and isQaWorkLikely", async () => {
    const { dir, env, cleanup } = makeTempEnv();
    try {
      const proj = path.join(dir, "proj");
      fs.mkdirSync(path.join(proj, "qa-out"), { recursive: true });
      const data = String(env.QA_SDET_DATA);
      const cookies = path.join(data, "profiles", "main", "Default", "Cookies");
      const db = path.join(data, "memory.db");
      fs.mkdirSync(path.dirname(cookies), { recursive: true });
      fs.writeFileSync(cookies, "x");
      fs.writeFileSync(db, "");
      const encodedDb = `file://${db.replace("memory", "m%65mory")}`;
      const cases: [string, string, string, string][] = [
        ["read", `@${cookies}`, "", "deny"],
        ["write", `@${db}`, "", "deny"],
        ["write", encodedDb, "", "deny"],
        ["read", `@${cookies}`, "qa-mapper", "deny"],
        ["read", `@${env.QA_SDET_CONFIG}`, "qa-mapper", "deny"],
        ["read", `@${db}`, "qa-mapper", "deny"],
        ["read", "@/etc/hostname", "qa-mapper", "undecided"],
      ];
      for (const [toolName, rawPath, agentType, wantDecision] of cases) {
        const payload = normalizeToolCall({ toolName, input: { path: rawPath }, cwd: proj, agentType });
        assert.equal(isQaWorkLikely(payload, env), true, `isQaWorkLikely(${toolName}, ${rawPath})`);
        const res = await runPreToolUse(ROOT, payload, env);
        assert.equal(res.decision, wantDecision, `${agentType || "main"} ${toolName} ${rawPath}`);
        assert.equal(guardAction(res, toolName, Boolean(agentType)), "block");
      }
    } finally {
      cleanup();
    }
  });

  it("#149: createLfLineSplitter preserves UTF-8 characters split across Buffer chunks", () => {
    const lines: string[] = [];
    const splitter = createLfLineSplitter((l) => lines.push(l));
    const full = Buffer.from('{"text":"café — 日本"}\n', "utf8");
    // split right inside the 2-byte UTF-8 sequence for 'é' (0xc3 0xa9)
    const idx = full.indexOf(0xc3);
    splitter.push(full.subarray(0, idx + 1));
    splitter.push(full.subarray(idx + 1));
    splitter.flush();
    assert.deepEqual(lines, ['{"text":"café — 日本"}']);
  });

  it("#157: inherited thinking level checks model cap; registry id with / and bare id work; explicit skips bad config", () => {
    const models: PiModelRef[] = [
      { provider: "acme", id: "capped", reasoning: true, thinkingLevelMap: { xhigh: null, max: null } },
      { provider: "openrouter", id: "anthropic/claude-x", reasoning: true },
    ];
    const capped = resolveSubagentModel({
      role: "qa-explorer",
      availableModels: models,
      activeThinking: "max",
      config: { subagents: { "qa-explorer": { model: "acme/capped", effort: "inherit" } } },
    });
    assert.equal(capped.ok, false);
    const openrouter = resolveSubagentModel({
      role: "qa-explorer",
      availableModels: models,
      config: { subagents: { "qa-explorer": { model: "anthropic/claude-x" } } },
    });
    assert.equal(openrouter.ok, true);
    if (openrouter.ok) assert.equal(openrouter.modelSpec, "openrouter/anthropic/claude-x");
    const bare = resolveSubagentModel({
      role: "qa-explorer",
      availableModels: [],
      config: { subagents: { "qa-explorer": { model: "gpt-5" } } },
    });
    assert.equal(bare.ok, true);
    if (bare.ok) assert.equal(bare.modelSpec, "gpt-5");
    const override = resolveSubagentModel({
      role: "qa-explorer",
      availableModels: models,
      explicitModel: "acme/capped",
      explicitThinking: "high",
      config: { subagents: { defaults: "not-an-object" } },
    });
    assert.equal(override.ok, true);
  });

  it("isQaWorkLikely covers MCP path tools, array paths, file-tool aliases, and case-insensitive names/hints", async () => {
    const { dir, env, cleanup } = makeTempEnv();
    try {
      const proj = path.join(dir, "proj");
      const data = path.join(dir, "data");
      const cookies = path.join(data, "profiles", "main", "Default", "Cookies");
      const db = path.join(data, "app.db");
      fs.mkdirSync(path.join(proj, "src"), { recursive: true });
      fs.writeFileSync(path.join(proj, "src", "a.ts"), "x");
      fs.mkdirSync(path.dirname(cookies), { recursive: true });
      fs.writeFileSync(cookies, "x");
      fs.writeFileSync(db, "");
      fs.symlinkSync(data, path.join(proj, "data-link"));

      const inScope = (payloads: unknown[], e: NodeJS.ProcessEnv): boolean[] => {
        const code =
          "import json, sys; sys.path.insert(0, sys.argv[1]); import guard_paths as g; " +
          "print(json.dumps([g.in_scope(d) for d in json.load(sys.stdin)]))";
        const r = spawnSync("python3", ["-c", code, path.join(ROOT, "hooks")], {
          input: JSON.stringify(payloads),
          env: e,
          encoding: "utf8",
        });
        assert.equal(r.status, 0, r.stderr);
        return JSON.parse(r.stdout) as boolean[];
      };

      const call = (toolName: string, input: Record<string, unknown>, cwd = proj) =>
        normalizeToolCall({ toolName, input, cwd });

      const qa = [
        call("mcp__filesystem__read_file", { path: cookies }),
        call("mcp__filesystem__write_file", { path: db, content: "x" }),
        call("mcp__filesystem__read_multiple_files", { paths: [cookies] }),
        call("mcp__filesystem__read_multiple_files", { paths: ["data-link/app.db"] }),
        call("mcp__filesystem__list_directory", { directory: data }),
        call("mcp__custom__copy", { source: "src/a.ts", destination: db }),
        call("READ", { file_path: cookies }),
        call("Write ", { file_path: db, content: "x" }),
        call("View", { path: cookies }),
        call("bash", { command: `cat ${cookies.toUpperCase()}` }),
        call("bash", { command: "ls /tmp/QA-SDET/PROFILES/main" }),
        call("bash", { command: `rm -rf ${data.toUpperCase()}` }),
      ];
      const want = inScope(qa, env);
      assert.deepEqual(qa.filter((_, i) => !want[i]), [], "every qa case is in_scope");
      assert.deepEqual(qa.filter((p) => !isQaWorkLikely(p, env)), [], "isQaWorkLikely is a true superset of in_scope");

      // Plain MCP filesystem call inside proj without symlinks/data stays off Python
      const plainMcp = [
        call("mcp__filesystem__read_file", { path: "src/a.ts" }),
        call("mcp__filesystem__read_multiple_files", { paths: ["src/a.ts"] }),
      ];
      assert.deepEqual(inScope(plainMcp, env), [false, false]);
      assert.deepEqual(plainMcp.map((p) => isQaWorkLikely(p, env)), [false, false]);

      // Live guard denies MCP profile read and DB write even without an active run marker
      assert.equal((await runPreToolUse(ROOT, call("mcp__filesystem__read_file", { path: cookies }), env)).decision, "deny");
      assert.equal((await runPreToolUse(ROOT, call("mcp__filesystem__write_file", { path: db }), env)).decision, "deny");
      assert.equal(
        (await runPreToolUse(ROOT, call("mcp__filesystem__read_multiple_files", { paths: [cookies] }), env)).decision,
        "deny",
      );
    } finally {
      cleanup();
    }
  });

  it("handleRpcUiRequest swallows synchronous errors thrown by ctx.ui.notify", async () => {
    const replies: Record<string, unknown>[] = [];
    const ctx = {
      hasUI: true,
      ui: {
        notify() {
          throw new Error("UI detached");
        },
        async confirm() {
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
    await handleRpcUiRequest({ type: "extension_ui_request", id: "n1", method: "notify", message: "hello" }, ctx, (p) =>
      replies.push(p),
    );
    assert.deepEqual(replies, []);
  });
});
