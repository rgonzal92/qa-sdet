// What the Pi tests share: a temp HOME and config, the plugin log, a plugin root with stub hooks, and Pi's tool_call
// handler (pi/handlers.ts) on one call. Not a test file: `node --test tests/pi/*.test.ts` loads it through them.
import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import { fileURLToPath } from "node:url";

import { prependBinToPath, type UiContext } from "../../pi/bridge.ts";
import { createHandlers, readSubagentIdentity, subagentEnv } from "../../pi/handlers.ts";

export const ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "../..");

export function makeTempEnv(): { dir: string; env: NodeJS.ProcessEnv; cleanup: () => void } {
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

export function pluginLog(proj: string): Record<string, unknown>[] {
  const log = path.join(proj, "qa-out", "plugin-log.jsonl");
  if (!fs.existsSync(log)) return [];
  return fs.readFileSync(log, "utf8").split("\n").filter(Boolean).map((l) => JSON.parse(l));
}

/** A plugin root whose hooks are the given scripts, the real ones (linked) for the rest: a hook that crashes. `bin`
 * gives its bin/ folder those scripts instead of the real one. */
export function fakePluginRoot(dir: string, scripts: Record<string, string>, bin?: Record<string, string>): string {
  const root = path.join(dir, "plugin");
  fs.mkdirSync(path.join(root, "hooks"), { recursive: true });
  for (const name of ["log_event.py", "denied.py", "guard_log.py", "guard_paths.py"]) {
    fs.symlinkSync(path.join(ROOT, "hooks", name), path.join(root, "hooks", name));
  }
  if (bin) {
    fs.mkdirSync(path.join(root, "bin"));
    for (const [name, body] of Object.entries(bin)) fs.writeFileSync(path.join(root, "bin", name), body);
  } else {
    fs.symlinkSync(path.join(ROOT, "bin"), path.join(root, "bin"));
  }
  for (const [name, body] of Object.entries(scripts)) fs.writeFileSync(path.join(root, "hooks", name), body);
  return root;
}

/** A confirm UI that answers `answer` (none at all for "none") and keeps each question it was asked. */
export function fakeUi(answer: boolean | "none"): { ctx: UiContext; asked: { title: string; message: string }[] } {
  const asked: { title: string; message: string }[] = [];
  const ctx: UiContext = {
    hasUI: answer !== "none",
    ui: {
      notify() {},
      async confirm(title: string, message: string) {
        asked.push({ title, message });
        return answer === true;
      },
      async select() {
        return undefined;
      },
      async input() {
        return undefined;
      },
    },
  };
  return { ctx, asked };
}

/** Pi's answer to a call: run at once, run once the user confirms, the guard's denial, or Pi's own refusal of a
 * subagent call the guard left undecided (it can't check it). */
export type Verdict = "allow" | "confirm" | "deny" | "refuse";

export const CANT_CHECK = /^qa-sdet guard can't check this /;

/** Pi's tool_call handler, as a subagent of `agentType` (the main session for ""), its identity read from the env
 * qa_agent writes: each call's Verdict, and the reason Pi gives for a block. */
export function piGuard(
  env: NodeJS.ProcessEnv,
  cwd: string,
  agentType = "",
  root = ROOT,
): (toolName: string, input: Record<string, unknown>) => Promise<{ verdict: Verdict; reason?: string }> {
  const identity = readSubagentIdentity(agentType ? subagentEnv({ role: agentType, task: "" }) : {});
  const handlers = createHandlers({ pluginRoot: root, identity, env });
  return async (toolName, input) => {
    const { ctx, asked } = fakeUi(true);
    const res = await handlers.toolCall({ toolName, input, toolCallId: "t1" }, { ...ctx, cwd });
    if (!res) return { verdict: asked.length ? "confirm" : "allow" };
    return { verdict: CANT_CHECK.test(res.reason) ? "refuse" : "deny", reason: res.reason };
  };
}
