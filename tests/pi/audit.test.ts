// Failing tests from the code audit of the Pi bridge's parity with the Claude Code hooks (pi/bridge.ts against
// hooks/hooks.json and the Python hooks). Each one fails on the commit under audit and passes once the bridge behaves
// as Claude Code does.
import assert from "node:assert/strict";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import { describe, it } from "node:test";
import { fileURLToPath } from "node:url";

import { expandSkill, prependBinToPath, runIngestPending } from "../../pi/bridge.ts";

const ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "../..");

function makeTempEnv(): { dir: string; env: NodeJS.ProcessEnv; cleanup: () => void } {
  const dir = fs.realpathSync(fs.mkdtempSync(path.join(os.tmpdir(), "qa-sdet-pi-audit-")));
  const cfgPath = path.join(dir, "config.json");
  fs.writeFileSync(cfgPath, JSON.stringify({ app: "demo", qaBaseUrl: "https://qa.example.com", allowedHosts: ["qa.example.com"] }));
  const env: NodeJS.ProcessEnv = {
    ...process.env,
    HOME: dir,
    QA_SDET_CONFIG: cfgPath,
    QA_SDET_DATA: path.join(dir, "data"),
    PATH: prependBinToPath(ROOT, process.env.PATH),
  };
  delete env.CLAUDE_PROJECT_DIR;
  delete env.XDG_DATA_HOME;
  return { dir, env, cleanup: () => fs.rmSync(dir, { recursive: true, force: true }) };
}

function pluginLog(proj: string): Record<string, unknown>[] {
  const log = path.join(proj, "qa-out", "plugin-log.jsonl");
  if (!fs.existsSync(log)) return [];
  return fs.readFileSync(log, "utf8").split("\n").filter(Boolean).map((l) => JSON.parse(l));
}

describe("the code audit: Pi parity", () => {
  // Found by the code audit: rewriteSkillText fills $ARGUMENTS (and the project folder) with String.replaceAll and a
  // string replacement, so `$$`, `$&`, `$'` and `` $` `` in what the user typed are read as replacement patterns:
  // `$$` loses a dollar and `$'` pastes the rest of the skill into the arguments. Claude Code passes them as typed.
  it("passes a /qa-* command's arguments to the skill as typed, `$` patterns included", () => {
    for (const args of ["rows are keyed by $$hashKey", "--may-change $'the user\\'s note'", "the R$& price"]) {
      const expanded = expandSkill(ROOT, "qa-plan", args, "/home/you/proj");
      assert.ok(expanded.includes(`Plan: ${args}\n`), `args mangled: ${expanded.split("\n").find((l) => l.startsWith("Plan: "))?.slice(0, 160)}`);
    }
    const bug = "the invoice total shows $$ twice";
    assert.ok(expandSkill(ROOT, "qa-bug", bug, "/home/you/proj").includes(`File a Jira bug from: ${bug}.`), "a bug described");
    const expanded = expandSkill(ROOT, "qa-plan", "PROJ-1", "/home/you/my$$proj");
    assert.ok(expanded.includes("Project: `/home/you/my$$proj`"), "the project folder mangled");
  });

  // Found by the code audit: when the SubagentStop hook (`qa-mem ingest`) crashes, Claude Code shows its error; Pi's
  // runIngestPending logs only a spawn failure or a timeout, so a crash (a traceback, exit 1) is neither shown nor
  // written to the plugin log, which hooks/log_event.py and docs/GUIDE.md ("Pi's own hook crashes and timeouts too")
  // say it is, as runPreToolUse and runPostToolUse do for their hooks.
  it("logs a stop hook that crashed as a hook_error, as it does a guard or PostToolUse crash", async () => {
    const { dir, env, cleanup } = makeTempEnv();
    try {
      const proj = path.join(dir, "proj");
      fs.mkdirSync(path.join(proj, "qa-out"), { recursive: true });
      const root = path.join(dir, "plugin");
      fs.mkdirSync(path.join(root, "hooks"), { recursive: true });
      fs.mkdirSync(path.join(root, "bin"), { recursive: true });
      for (const name of ["log_event.py", "guard_paths.py", "guard_log.py"]) {
        fs.symlinkSync(path.join(ROOT, "hooks", name), path.join(root, "hooks", name));
      }
      fs.symlinkSync(path.join(ROOT, "lib"), path.join(root, "lib"));
      fs.writeFileSync(path.join(root, "bin", "qa-mem"), "raise RuntimeError('ingest blew up')\n");
      const res = await runIngestPending(root, { cwd: proj, hookEventName: "SubagentStop", agentType: "qa-explorer" }, env);
      assert.equal(res.code, 1, res.stderr); // the crash itself
      const got = pluginLog(proj).filter((r) => r.type === "hook_error");
      assert.deepEqual(
        got.map((r) => [r.hook, r.agent, r.error_type]),
        [["pi-ingest", "qa-explorer", "exit 1"]],
        "the crash is in the plugin log",
      );
    } finally {
      cleanup();
    }
  });
});
