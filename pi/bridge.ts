import { spawn } from "node:child_process";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import { StringDecoder } from "node:string_decoder";
import { fileURLToPath } from "node:url";

export const SKILL_NAMES = [
  "qa-setup",
  "qa-login",
  "qa-inbox",
  "qa-plan",
  "qa-run",
  "qa-verify",
  "qa-explore",
  "qa-init",
  "qa-memory",
  "qa-bug",
  "qa-feedback",
] as const;

export type SkillName = (typeof SKILL_NAMES)[number];
export type SubagentRole = string; // an agents/<name>.md stem: qa-explorer, qa-mapper, or a new one
export type ThinkingLevelName = "off" | "minimal" | "low" | "medium" | "high" | "xhigh" | "max";

export const VALID_THINKING_LEVELS = new Set<ThinkingLevelName>([
  "off",
  "minimal",
  "low",
  "medium",
  "high",
  "xhigh",
  "max",
]);

export interface PiModelRef {
  provider: string;
  id: string;
  reasoning?: boolean;
  input?: string[];
  thinkingLevelMap?: Record<string, unknown>; // a level mapped to null: the model doesn't take it
}

export interface PiConfig {
  models?: {
    explorer?: string;
    mapper?: string;
  };
  thinking?: {
    explorer?: string;
    mapper?: string;
  };
  copilotAgentInitiator?: boolean;
}

export interface NormalizedHookInput {
  hook_event_name: string;
  tool_name: string;
  tool_input: Record<string, unknown>;
  tool_use_id?: string;
  cwd: string;
  agent_type: string;
  error?: string;
  tool_response?: string;
  response_bytes?: number; // a bash result's size in UTF-8 bytes (posttooluse.py's rb), never its text
  has_error_banner?: boolean; // a bash result that worked printed `### Error` (a browser error), never its text
  page_url?: string; // the last page URL playwright-cli printed in a bash result (`- Page URL:`): that URL alone
}

export interface PreToolDecision {
  decision: "allow" | "ask" | "deny" | "undecided";
  reason?: string;
}

export interface AgentUsageSummary {
  effort?: string; // the thinking level the subagent ran at, when one was passed
  models: string[];
  requests: number;
  peak_prompt: number;
  over_100k: number;
  input: number;
  cache_read: number;
  cache_write: number;
  output: number;
}

export type ResolvedSubagentModel =
  | {
      ok: true;
      modelSpec?: string;
      provider?: string;
      modelId?: string;
      thinking?: ThinkingLevelName;
      supportsImages: boolean;
      modelSource: string; // the config key that set it, "qa_agent model", or "inherit"
      effortSource: string;
    }
  | { ok: false; error: string }; // the config can't run the agent: it is not started (no silent fallback)

const LONG_PROMPT_TOKENS = 100_000;

const UNICODE_SPACE_RE = /[\u00a0\u1680\u2000-\u200a\u202f\u205f\u3000]/g;

function expandTilde(p: string, homeDir: string): string {
  if (p === "~") return homeDir;
  if (p.startsWith("~/")) return path.join(homeDir, p.slice(2));
  return p;
}

/** Mirror Pi's file-tool path normalization before the guard reads the call (#115): map Unicode spaces to ASCII space,
 * strip one leading `@`, and decode `file://` URLs via `fileURLToPath` (leaving malformed `file://` untouched so
 * `isQaWorkLikely` and the guard fail closed). Non-strings pass through untouched for guard type checks. */
export function normalizePiPath(raw: unknown): unknown {
  if (typeof raw !== "string") return raw;
  let p = raw.replace(UNICODE_SPACE_RE, " ");
  if (p.startsWith("@")) p = p.slice(1);
  if (/^file:\/\//i.test(p)) {
    try {
      p = fileURLToPath(p);
    } catch {
      return raw;
    }
  }
  return p;
}

export function prependBinToPath(pluginRoot: string, currentPath = ""): string {
  const binDir = path.join(pluginRoot, "bin");
  const parts = currentPath ? currentPath.split(path.delimiter).filter(Boolean) : [];
  if (parts.includes(binDir)) return currentPath;
  return [binDir, ...parts].join(path.delimiter);
}

export function normalizeToolCall(params: {
  toolName: string;
  input: Record<string, unknown>;
  toolCallId?: string;
  cwd: string;
  agentType?: string;
  hookEventName?: string;
  error?: string;
  toolResponse?: string;
}): NormalizedHookInput {
  const raw = params.input ?? {};
  const name = params.toolName;
  let tool_name = name;
  let tool_input: Record<string, unknown> = { ...raw };

  switch (name) {
    case "bash":
      tool_name = "Bash";
      tool_input = { command: typeof raw.command === "string" ? raw.command : "" };
      break;
    case "read": {
      const p = normalizePiPath(raw.path ?? raw.file_path ?? "");
      tool_name = "Read";
      tool_input = { ...raw, file_path: p, path: p };
      break;
    }
    case "write": {
      const p = normalizePiPath(raw.path ?? raw.file_path ?? "");
      tool_name = "Write";
      tool_input = { ...raw, file_path: p, path: p };
      break;
    }
    case "edit": {
      const p = normalizePiPath(raw.path ?? raw.file_path ?? "");
      tool_name = "Edit";
      tool_input = { ...raw, file_path: p, path: p };
      break;
    }
    case "grep":
      tool_name = "Grep";
      tool_input = { ...raw, path: normalizePiPath(raw.path ?? ".") };
      break;
    case "find":
      tool_name = "Glob";
      tool_input = { ...raw, path: normalizePiPath(raw.path ?? "."), pattern: raw.pattern ?? "*" };
      break;
    case "ls":
      tool_name = "LS";
      tool_input = { ...raw, path: normalizePiPath(raw.path ?? ".") };
      break;
    default:
      if ("path" in tool_input) tool_input.path = normalizePiPath(tool_input.path);
      if ("file_path" in tool_input) tool_input.file_path = normalizePiPath(tool_input.file_path);
      break;
  }

  const out: NormalizedHookInput = {
    hook_event_name: params.hookEventName ?? "PreToolUse",
    tool_name,
    tool_input,
    cwd: params.cwd,
    agent_type: params.agentType ?? "",
  };
  if (params.toolCallId) out.tool_use_id = params.toolCallId;
  if (params.error !== undefined) out.error = params.error;
  if (params.toolResponse !== undefined) out.tool_response = params.toolResponse;
  return out;
}

/** The project's qa-out as qa-mem names it (lib/qa_sdet/core.py qa_out_of): the nearest folder named qa-out at or
 * above cwd's real path, else <cwd>/qa-out; null when that folder doesn't exist. */
export function findQaOut(cwd: string): string | null {
  let real: string;
  try {
    real = fs.realpathSync(cwd);
  } catch {
    real = path.resolve(cwd);
  }
  for (let dir = real; ; dir = path.dirname(dir)) {
    if (path.basename(dir) === "qa-out") return dir;
    if (path.dirname(dir) === dir) break;
  }
  const own = path.join(real, "qa-out");
  try {
    return fs.statSync(own).isDirectory() ? own : null;
  } catch {
    return null;
  }
}

/** p's real path as Python's os.path.realpath gives it: links resolved in the part that exists, the rest kept. */
function realish(p: string): string {
  let head = path.resolve(p);
  const tail: string[] = [];
  for (;;) {
    try {
      return path.join(fs.realpathSync(head), ...tail);
    } catch {
      if (path.dirname(head) === head) return path.resolve(p);
      tail.unshift(path.basename(head));
      head = path.dirname(head);
    }
  }
}

const PATH_KEYS = ["file_path", "notebook_path", "path"] as const;
const EXTRA_PATH_KEYS = ["directory", "dir", "file", "source", "destination", "target", "paths"] as const;
const FILE_TOOL_ALIASES = new Set([
  "read",
  "view",
  "notebookread",
  "write",
  "edit",
  "multiedit",
  "notebookedit",
  "grep",
  "glob",
  "ls",
]);
const QA_TOOL_HINT_RE = /playwright-cli|@playwright\/cli|(?<![\w.-])qa-mem(?![\w-])|sqlite3|qa-sdet\/profiles/i;
const LONE_SURROGATE_RE = /[\ud800-\udbff](?![\udc00-\udfff])|(?<![\ud800-\udbff])[\udc00-\udfff]/g;
const clean = (s: string) => s.replace(/\0/g, "").replace(LONE_SURROGATE_RE, "?"); // guard_paths.clean
const under = (p: string, r: string) => p === r || p.startsWith(r.replace(/\/+$/, "") + "/");
const underCi = (p: string, r: string) => under(p.toLowerCase(), r.toLowerCase());

/** Whether a call may be QA work: a cheap superset of hooks/guard_paths.py in_scope, which alone resolves paths. Any
 * doubt is QA work: a QA subagent, a run marker, malformed input, a cwd in (or, for a file/path tool, above) the data or a
 * profile folder, a QA tool or such a folder in a string (its path below HOME if in it, as `~/`, `$HOME/` spell it;
 * the data folder's first folder there), and a path field with `..`, `~` or `$`, outside cwd, or through a link (lstat
 * of each part that exists). Outside it Pi starts no Python for the guard (pretooluse.py would decide nothing). */
export function isQaWorkLikely(payload: NormalizedHookInput, baseEnv: NodeJS.ProcessEnv = process.env): boolean {
  try {
    const env: NodeJS.ProcessEnv = { ...baseEnv, CLAUDE_PROJECT_DIR: baseEnv.CLAUDE_PROJECT_DIR || payload.cwd }; // as buildHookEnv gives it
    const role = String(payload.agent_type ?? "").toLowerCase();
    if (["qa-explorer", "qa-mapper"].some((r) => role.includes(r))) return true; // Python's strip() removes more
    for (const base of [payload.cwd, env.CLAUDE_PROJECT_DIR]) {
      const qaOut = base ? findQaOut(base) : null;
      if (qaOut && fs.existsSync(path.join(qaOut, ".active"))) return true;
    }
    const tin = payload.tool_input as unknown as Record<string, unknown>;
    if (!tin || typeof tin !== "object" || Array.isArray(tin)) return true;
    const canonTool = clean(String(payload.tool_name ?? "")).trim().toLowerCase();
    const fileTool = FILE_TOOL_ALIASES.has(canonTool);
    const rawPathKeys = PATH_KEYS.map((k) => tin[k]);
    const extraStrings: string[] = [];
    for (const k of EXTRA_PATH_KEYS) {
      const v = tin[k];
      if (typeof v === "string" && v) extraStrings.push(v);
      else if (Array.isArray(v)) {
        for (const item of v) if (typeof item === "string" && item) extraStrings.push(item);
      }
    }
    const hasNonStringPathKey = rawPathKeys.some((v) => v && typeof v !== "string");
    const pathStrings = [
      ...rawPathKeys.filter((v): v is string => typeof v === "string" && Boolean(v)),
      ...extraStrings,
    ];
    const hasExplicitPaths = hasNonStringPathKey || pathStrings.length > 0;
    const pathChecked = fileTool || hasExplicitPaths;
    if (payload.tool_name !== "Bash" && !pathChecked) return false;
    const [cwd, home] = [String(payload.cwd ?? ""), env.HOME ?? ""];
    const data = expandTilde(env.QA_SDET_DATA || "~/.local/share/qa-sdet", home);
    const xdg = env.XDG_DATA_HOME ? path.join(expandTilde(env.XDG_DATA_HOME, home), "qa-sdet", "profiles") : data;
    const given = [data, path.join(data, "profiles"), xdg];
    const odd = (p: string) => !path.isAbsolute(p) || p !== clean(p) || /\/\.\.(\/|$)|\$/.test(p); // read otherwise
    if ([cwd, home, env.CLAUDE_PROJECT_DIR ?? "", ...given].some(odd)) return true;
    const roots = given.map(realish);
    const cwdReal = fs.realpathSync(cwd);
    if (roots.some((r) => underCi(cwdReal, r) || (pathChecked && underCi(r, cwdReal)))) return true;
    const homeReal = realish(home);
    const names = roots.map((r) => (r.startsWith(`${homeReal}/`) ? r.slice(homeReal.length) : r)); // in every spelling
    if (names[0] !== roots[0]) names.push(`/${names[0].split("/")[1]}`); // the folders above the data folder in HOME
    const namesLower = names.map((n) => n.toLowerCase());
    const values = [
      ...Object.values(tin).filter((v): v is string => typeof v === "string"),
      ...extraStrings,
    ];
    const texts = [...values, values.join(" ")] // Python joins a file tool's strings with a space
      .map(clean)
      .flatMap((t) => [t, t.replace(/\\\n/g, "").replace(/[\\'"]/g, "")]); // as bash reads it
    if (texts.some((t) => QA_TOOL_HINT_RE.test(t) || namesLower.some((n) => t.toLowerCase().includes(n)))) return true;
    const glob = canonTool === "glob" && tin.pattern ? [tin.pattern] : [];
    if (payload.tool_name === "Bash") return Boolean(tin.command && typeof tin.command !== "string"); // Python str()s it
    if (hasNonStringPathKey || glob.some((v) => v && typeof v !== "string")) return true; // Python str()s it
    const qs = pathStrings.map(clean);
    if (!qs.length && fileTool) qs.push(".");
    const globs = (glob as string[]).map(clean).flatMap((g) => (g.startsWith("/") ? [g] : qs.map((d) => `${d}/${g}`)));
    for (const q of [...qs, ...globs]) {
      const base = [cwd, cwdReal].find((b) => under(q, b));
      if (/\.\.|~|\$|^@|^file:/i.test(q) || UNICODE_SPACE_RE.test(q) || (path.isAbsolute(q) && !base)) return true;
      let p = cwdReal;
      for (const part of (base ? q.slice(base.length) : q).split("/").filter((x) => x && x !== ".")) {
        p = path.join(p, part);
        try {
          if (fs.lstatSync(p).isSymbolicLink()) return true;
        } catch (e) {
          if (["ENOENT", "ENOTDIR"].includes((e as NodeJS.ErrnoException).code ?? "")) break;
          return true;
        }
      }
    }
    return false;
  } catch {
    return true;
  }
}

/** Whether posttooluse.py has anything to do with a tool result (pi/index.ts tool_result): a failure of bash, write or
 * edit (logged), a QA subagent's write or edit (lint, code map), a write or edit of a file in qa-out (lint, plan), a
 * bash call during a live run (the call trace); never outside a project with qa-out, unless a QA subagent's. */
export function shouldRunPostToolUse(
  event: { toolName: string; input: Record<string, unknown>; isError: boolean },
  cwd: string,
  isSubagent: boolean,
  env: NodeJS.ProcessEnv = process.env,
): boolean {
  if (!["bash", "write", "edit"].includes(event.toolName)) return false;
  const qaOut = findQaOut(cwd) ?? (env.CLAUDE_PROJECT_DIR ? findQaOut(env.CLAUDE_PROJECT_DIR) : null);
  if (!isSubagent && !qaOut) return false;
  if (event.isError) return true;
  if (event.toolName === "bash") return Boolean(qaOut && fs.existsSync(path.join(qaOut, ".active")));
  if (isSubagent) return true;
  const p = normalizePiPath(event.input.path ?? event.input.file_path);
  if (typeof p !== "string" || !p) return false;
  const abs = path.resolve(cwd, expandTilde(p, env.HOME || os.homedir()));
  return [abs, realish(abs)].some((x) => x.split(path.sep).includes("qa-out"));
}

export function runPython(
  args: string[],
  stdinText: string,
  cwd: string,
  env: NodeJS.ProcessEnv,
  timeoutMs: number,
  killGraceMs = 2000,
): Promise<{ code: number | null; stdout: string; stderr: string; error?: Error }> {
  return new Promise((resolve) => {
    let settled = false;
    let exited = false;
    let stdout = "";
    let stderr = "";
    let killTimer: ReturnType<typeof setTimeout> | undefined;
    let forceKillTimer: ReturnType<typeof setTimeout> | undefined;

    const finish = (result: { code: number | null; stdout: string; stderr: string; error?: Error }) => {
      if (settled) return;
      settled = true;
      if (killTimer) clearTimeout(killTimer);
      resolve(result);
    };
    // The SIGKILL fallback outlives finish(): only the child's own end cancels it.
    const ended = () => {
      exited = true;
      if (forceKillTimer) clearTimeout(forceKillTimer);
    };

    let proc;
    try {
      proc = spawn("python3", args, {
        cwd,
        env,
        shell: false,
        stdio: ["pipe", "pipe", "pipe"],
      });
    } catch (error) {
      finish({ code: null, stdout, stderr, error: error instanceof Error ? error : new Error(String(error)) });
      return;
    }

    killTimer = setTimeout(() => {
      proc.kill("SIGTERM");
      forceKillTimer = setTimeout(() => {
        if (!exited) proc.kill("SIGKILL");
      }, killGraceMs);
      forceKillTimer.unref?.();
      finish({ code: null, stdout, stderr, error: new Error(`python3 timed out after ${timeoutMs}ms`) });
    }, timeoutMs);

    proc.stdout?.on("data", (chunk) => {
      stdout += chunk.toString("utf8");
    });
    proc.stderr?.on("data", (chunk) => {
      stderr += chunk.toString("utf8");
    });
    proc.on("exit", ended);
    proc.on("error", (error) => {
      ended();
      finish({ code: null, stdout, stderr, error });
    });
    proc.on("close", (code) => {
      ended();
      finish({ code, stdout, stderr });
    });

    proc.stdin?.on("error", () => {
      /* python may exit before draining stdin */
    });
    proc.stdin?.end(stdinText, "utf8");
  });
}

function buildHookEnv(pluginRoot: string, cwd: string, baseEnv: NodeJS.ProcessEnv = process.env): NodeJS.ProcessEnv {
  return {
    ...baseEnv,
    PATH: prependBinToPath(pluginRoot, baseEnv.PATH),
    CLAUDE_PROJECT_DIR: baseEnv.CLAUDE_PROJECT_DIR || cwd,
    QA_SDET_HOST: "pi",
  };
}

/** One event in the project's plugin log through hooks/log_event.py: lib's writer scrubs it, honors `"pluginLog":
 * false` and never makes qa-out. Only on the rare paths that failed; without a qa-out no Python starts at all. */
export async function logPluginEvent(
  pluginRoot: string,
  cwd: string,
  eventType: "hook_error" | "notice",
  fields: Record<string, unknown>,
  env: NodeJS.ProcessEnv = process.env,
): Promise<void> {
  if (!findQaOut(cwd)) return;
  const script = path.join(pluginRoot, "hooks", "log_event.py");
  await runPython([script], JSON.stringify({ cwd, type: eventType, fields }), cwd, buildHookEnv(pluginRoot, cwd, env), 5_000);
}

type PythonResult = { code: number | null; stdout: string; stderr: string; error?: Error };

/** A `hook_error` for a Python hook that crashed, timed out or printed no JSON (`invalid`: what it printed instead). */
async function logHookError(
  pluginRoot: string,
  hook: string,
  payload: NormalizedHookInput,
  res: PythonResult,
  env: NodeJS.ProcessEnv,
  invalid?: string,
): Promise<void> {
  const why =
    invalid !== undefined
      ? { error_type: "InvalidJSON", detail: invalid.slice(0, 200) }
      : res.error
        ? { error_type: /timed out/.test(res.error.message) ? "Timeout" : "SpawnError", detail: res.error.message }
        : { error_type: `exit ${res.code}`, detail: res.stderr.trim().slice(-300) };
  const agent = payload.agent_type.trim().toLowerCase().split(":").pop()?.trim() || "main";
  await logPluginEvent(pluginRoot, payload.cwd, "hook_error", { hook, agent, ...why }, env);
}

export async function runPreToolUse(
  pluginRoot: string,
  payload: NormalizedHookInput,
  env: NodeJS.ProcessEnv = process.env,
): Promise<PreToolDecision> {
  if (!isQaWorkLikely(payload, env)) return { decision: "undecided" }; // no QA work: pretooluse.py decides nothing
  const script = path.join(pluginRoot, "hooks", "pretooluse.py");
  const res = await runPython(
    [script],
    JSON.stringify(payload),
    payload.cwd,
    buildHookEnv(pluginRoot, payload.cwd, env),
    10_000,
  );
  if (res.error || res.code !== 0) {
    if (isQaWorkLikely(payload, env)) {
      await logHookError(pluginRoot, "pi-pretooluse", payload, res, env);
      const detail = res.error?.message || res.stderr.trim() || `exit ${res.code}`;
      return { decision: "deny", reason: `qa-sdet guard failed (${detail}); blocked for safety` };
    }
    return { decision: "undecided" };
  }
  const text = res.stdout.trim();
  if (!text) return { decision: "undecided" };
  try {
    const parsed = JSON.parse(text) as {
      hookSpecificOutput?: { permissionDecision?: string; permissionDecisionReason?: string };
    };
    const out = parsed.hookSpecificOutput;
    const dec = out?.permissionDecision;
    if (dec === "allow" || dec === "ask" || dec === "deny") {
      return { decision: dec, reason: out?.permissionDecisionReason };
    }
    return { decision: "undecided" };
  } catch {
    if (isQaWorkLikely(payload, env)) {
      await logHookError(pluginRoot, "pi-pretooluse", payload, res, env, text);
      return { decision: "deny", reason: "qa-sdet guard returned invalid JSON; blocked for safety" };
    }
    return { decision: "undecided" };
  }
}

/** What Pi does with the guard's decision. Claude Code's own permission check decides what the guard leaves undecided
 * (a subshell, a heredoc, a curl); Pi has none, so an undecided subagent call (a read too) is refused (#38, ADR 0017),
 * and the main session's runs at once. A hold stays a confirmation. */
export function guardAction(decision: PreToolDecision, toolName: string, isSubagent: boolean): "block" | "confirm" | "allow" {
  if (decision.decision === "deny") return "block";
  if (decision.decision === "ask") return "confirm";
  if (decision.decision === "undecided" && isSubagent) return "block";
  return "allow";
}

/** Why Pi blocks or confirms a call: the guard's reason, or for a call it left undecided, that it can't check it. */
export function guardHint(decision: PreToolDecision, toolName: string, agentType: string): string {
  if (decision.reason) return decision.reason;
  if (decision.decision === "ask") return "qa-sdet guard asks before this call";
  if (decision.decision !== "undecided") return "Blocked by qa-sdet guard";
  return (
    `qa-sdet guard can't check this ${agentType || "subagent"} ${toolName} call, and Pi has no permission check of ` +
    "its own: write it as plain commands the guard reads (references/run-setup.md, Quoting)"
  );
}

export async function runPostToolUse(
  pluginRoot: string,
  payload: NormalizedHookInput,
  env: NodeJS.ProcessEnv = process.env,
): Promise<string | null> {
  const script = path.join(pluginRoot, "hooks", "posttooluse.py");
  const res = await runPython(
    [script],
    JSON.stringify(payload),
    payload.cwd,
    buildHookEnv(pluginRoot, payload.cwd, env),
    30_000,
  );
  if (res.error || res.code !== 0) {
    await logHookError(pluginRoot, "pi-posttooluse", payload, res, env);
    return null;
  }
  const text = res.stdout.trim();
  if (!text) return null;
  try {
    const parsed = JSON.parse(text) as { hookSpecificOutput?: { additionalContext?: string } };
    const ctx = parsed.hookSpecificOutput?.additionalContext;
    return typeof ctx === "string" && ctx.trim() ? ctx : null;
  } catch {
    await logHookError(pluginRoot, "pi-posttooluse", payload, res, env, text);
    return null;
  }
}

/** The UTF-8 bytes of a tool result's text chunks: how much it put in the prompt, a number only. */
/** Whether a bash result printed playwright-cli's `### Error` banner: such a call can exit 0 (a chain's last command
 * worked), and posttooluse.py must not save the locators it named. */
export function resultHasErrorBanner(content: ReadonlyArray<{ type: string; text?: string }> | undefined): boolean {
  return Boolean(content?.some((c) => c?.type === "text" && typeof c.text === "string" && c.text.includes("### Error")));
}

/** The last page URL playwright-cli printed in a bash result (its `### Page` section after an action), or undefined:
 * posttooluse.py files each locator under the page the call ended on, and gets only that URL, never the text. */
export function resultPageUrl(content: ReadonlyArray<{ type: string; text?: string }> | undefined): string | undefined {
  let url: string | undefined;
  for (const c of content ?? []) {
    if (c?.type !== "text" || typeof c.text !== "string") continue;
    for (const m of c.text.matchAll(/^### Page[ \t]*\r?\n- Page URL: (\S+)/gm)) url = m[1];
  }
  return url;
}

export function resultTextBytes(content: ReadonlyArray<{ type: string; text?: string }> | undefined): number {
  let n = 0;
  for (const c of content ?? []) if (c?.type === "text" && typeof c.text === "string") n += Buffer.byteLength(c.text);
  return n;
}

/** The PostToolUse hook's input for a Pi tool result: a failed one is PostToolUseFailure with what it printed as its
 * error (posttooluse.py logs a QA agent's failed bash, write or edit as tool_fail). A bash result carries its size
 * (`responseBytes`, resultTextBytes) as response_bytes: the call trace's rb for a browser call, never the text. */
export function postToolHookInput(params: {
  toolName: string;
  input: Record<string, unknown>;
  toolCallId?: string;
  cwd: string;
  agentType: string;
  isError: boolean;
  errorText: string;
  responseBytes?: number;
  hasErrorBanner?: boolean;
  pageUrl?: string;
}): NormalizedHookInput {
  const { isError, errorText, responseBytes, hasErrorBanner, pageUrl, ...call } = params;
  const out = normalizeToolCall({
    ...call,
    hookEventName: isError ? "PostToolUseFailure" : "PostToolUse",
    error: isError ? errorText : undefined,
  });
  if (call.toolName === "bash" && Number.isSafeInteger(responseBytes) && (responseBytes as number) >= 0) {
    out.response_bytes = responseBytes;
  }
  if (call.toolName === "bash" && hasErrorBanner === true) out.has_error_banner = true;
  if (call.toolName === "bash" && typeof pageUrl === "string" && pageUrl) out.page_url = pageUrl;
  return out;
}

export async function runDenied(
  pluginRoot: string,
  payload: NormalizedHookInput & { reason: string },
  env: NodeJS.ProcessEnv = process.env,
): Promise<void> {
  const script = path.join(pluginRoot, "hooks", "denied.py");
  const denial = { ...payload, layer: "pi" }; // Pi's own confirmation refused it, not Claude Code's check
  await runPython([script], JSON.stringify(denial), payload.cwd, buildHookEnv(pluginRoot, payload.cwd, env), 10_000);
}

/** Claude Code's SubagentStop: a QA subagent that settles runs it; the main session has no Stop hook (its runs are saved
 * by teardown, a plan.json as it is written), so a main-session turn starts no Python. */
export function runsStopHook(isSubagent: boolean, outcome: string): boolean {
  return isSubagent && outcome !== "aborted";
}

export async function runIngestPending(
  pluginRoot: string,
  params: {
    cwd: string;
    hookEventName: "SubagentStop";
    agentType?: string;
    agentId?: string;
    stopHookActive?: boolean;
    brief?: string;
    out?: string;
    usage?: AgentUsageSummary;
  },
  env: NodeJS.ProcessEnv = process.env,
): Promise<{ code: number; stdout: string; stderr: string }> {
  const qaMem = path.join(pluginRoot, "bin", "qa-mem");
  const qaOut =
    findQaOut(params.cwd) ??
    (env.CLAUDE_PROJECT_DIR ? findQaOut(env.CLAUDE_PROJECT_DIR) : null) ??
    path.join(env.CLAUDE_PROJECT_DIR || params.cwd, "qa-out");
  const hookPayload: Record<string, unknown> = {
    hook_event_name: params.hookEventName,
    cwd: params.cwd,
    stop_hook_active: Boolean(params.stopHookActive),
  };
  if (params.agentType) hookPayload.agent_type = params.agentType;
  if (params.agentId) hookPayload.agent_id = params.agentId;
  if (params.brief) hookPayload.brief = params.brief;
  if (params.out) hookPayload.out = params.out;
  if (params.usage) hookPayload.usage = params.usage;

  const res = await runPython(
    [qaMem, "ingest", qaOut],
    JSON.stringify(hookPayload),
    params.cwd,
    buildHookEnv(pluginRoot, params.cwd, env),
    30_000,
  );
  // exit 2 is the stop check's feedback to the agent; any other exit but 0 is the hook's own crash (found by the code
  // audit: a traceback, exit 1, was neither shown nor logged)
  if (res.error || (res.code !== 0 && res.code !== 2)) {
    const who = normalizeToolCall({ toolName: "", input: {}, cwd: params.cwd, agentType: params.agentType });
    await logHookError(pluginRoot, "pi-ingest", who, res, env);
  }
  return { code: res.code ?? 1, stdout: res.stdout, stderr: res.stderr };
}

/** The `pi_subagent_failed` notice of a subagent that did not complete (failed, or aborted), else null: its status,
 * model, turns, and why (its own message, else the start of what it printed). */
export function subagentFailureNotice(params: {
  role: SubagentRole;
  status: string;
  model?: string;
  turns: number;
  errorMessage?: string;
  stderr: string;
}): Record<string, unknown> | null {
  if (params.status === "completed") return null;
  return {
    kind: "pi_subagent_failed",
    agent: params.role,
    status: params.status,
    model: params.model || "",
    turns: params.turns,
    detail: params.errorMessage || params.stderr.slice(0, 200),
  };
}

export function readPiConfig(env: NodeJS.ProcessEnv = process.env): PiConfig {
  const homeDir = env.HOME || os.homedir();
  const cfgPath = expandTilde(env.QA_SDET_CONFIG || "~/.config/qa-sdet/config.json", homeDir);
  try {
    const parsed = JSON.parse(fs.readFileSync(cfgPath, "utf8")) as Record<string, unknown>;
    const raw = parsed?.pi;
    if (!raw || typeof raw !== "object" || Array.isArray(raw)) return {};
    const obj = raw as Record<string, unknown>;
    const out: PiConfig = {};
    if (obj.models && typeof obj.models === "object" && !Array.isArray(obj.models)) {
      const m = obj.models as Record<string, unknown>;
      const models: { explorer?: string; mapper?: string } = {};
      if (typeof m.explorer === "string" && m.explorer.trim()) models.explorer = m.explorer.trim();
      if (typeof m.mapper === "string" && m.mapper.trim()) models.mapper = m.mapper.trim();
      if (models.explorer || models.mapper) out.models = models;
    }
    if (obj.thinking && typeof obj.thinking === "object" && !Array.isArray(obj.thinking)) {
      const t = obj.thinking as Record<string, unknown>;
      const thinking: { explorer?: string; mapper?: string } = {};
      if (typeof t.explorer === "string" && t.explorer.trim()) thinking.explorer = t.explorer.trim();
      if (typeof t.mapper === "string" && t.mapper.trim()) thinking.mapper = t.mapper.trim();
      if (thinking.explorer || thinking.mapper) out.thinking = thinking;
    }
    if (typeof obj.copilotAgentInitiator === "boolean") {
      out.copilotAgentInitiator = obj.copilotAgentInitiator;
    }
    return out;
  } catch {
    return {};
  }
}

export function readQaConfig(env: NodeJS.ProcessEnv = process.env): Record<string, unknown> & { parseError?: string } {
  const homeDir = env.HOME || os.homedir();
  const cfgPath = expandTilde(env.QA_SDET_CONFIG || "~/.config/qa-sdet/config.json", homeDir);
  let text: string;
  try {
    text = fs.readFileSync(cfgPath, "utf8");
  } catch {
    return {}; // no config: every agent on its defaults
  }
  try {
    const parsed = JSON.parse(text) as unknown;
    if (parsed && typeof parsed === "object" && !Array.isArray(parsed)) return parsed as Record<string, unknown>;
    return { parseError: `${cfgPath} is not one JSON object` };
  } catch (e) {
    return { parseError: `${cfgPath}: ${(e as Error).message}` };
  }
}

export function discoverSubagents(pluginRoot: string): string[] {
  try {
    const found = fs
      .readdirSync(path.join(pluginRoot, "agents"))
      .filter((f) => f.endsWith(".md"))
      .map((f) => f.slice(0, -3))
      .sort();
    if (found.length) return found;
  } catch {
    // no agents folder: the two the plugin ships
  }
  return ["qa-explorer", "qa-mapper"];
}

const LEGACY_PI_ROLE: Record<string, string> = { "qa-explorer": "explorer", "qa-mapper": "mapper" };
const CLAUDE_MODEL_ALIASES = new Set(["haiku", "sonnet", "opus", "fable"]);
const THINKING_SUFFIX_RE = /:(off|minimal|low|medium|high|xhigh|max)$/i;
const isObj = (v: unknown): v is Record<string, unknown> => Boolean(v) && typeof v === "object" && !Array.isArray(v);

// lib/qa_sdet/subagents.py's Pi order, per field: subagents.pi.<role>, pi.models/pi.thinking.<role> (old keys),
// subagents.pi.defaults, subagents.<role>, subagents.defaults. tests/subagent_cases.json pins both sides.
function subagentLayers(role: string, config: Record<string, unknown>): { layers: [string, unknown][]; error?: string } {
  const block = config.subagents ?? {};
  if (!isObj(block)) return { layers: [], error: "subagents must be an object" };
  const mine = block.pi ?? {};
  if (!isObj(mine)) return { layers: [], error: "subagents.pi must be an object" };
  const legacy: [string, unknown][] = [];
  const old = config.pi;
  const short = LEGACY_PI_ROLE[role];
  if (short && isObj(old)) {
    for (const [key, field] of [["models", "model"], ["thinking", "effort"]] as const) {
      const table = old[key];
      if (isObj(table) && short in table) legacy.push([`pi.${key}.${short}`, { [field]: table[short] }]);
    }
  }
  return {
    layers: [
      [`subagents.pi.${role}`, mine[role]],
      ...legacy,
      ["subagents.pi.defaults", mine.defaults],
      [`subagents.${role}`, block[role]],
      ["subagents.defaults", block.defaults],
    ],
  };
}

function subagentField(layers: [string, unknown][], field: "model" | "effort"): { value?: string; source?: string; error?: string } {
  for (const [key, entry] of layers) {
    if (entry === undefined || entry === null) continue;
    if (!isObj(entry)) return { error: `${key} must be an object with model and/or effort` };
    if (!(field in entry)) continue;
    const at = key.startsWith("pi.") ? key : `${key}.${field}`;
    const raw = entry[field];
    if (typeof raw !== "string" || !raw.trim()) return { error: `${at} must be a non-empty string` };
    return { value: field === "effort" || raw.trim().toLowerCase() === "inherit" ? raw.trim().toLowerCase() : raw.trim(), source: at };
  }
  return {};
}

function findModelInPool(
  spec: string,
  pool: PiModelRef[],
  preferredProvider?: string,
): PiModelRef | undefined {
  const trimmed = spec.trim();
  if (!trimmed) return undefined;
  const slash = trimmed.indexOf("/");
  if (slash > 0) {
    const prov = trimmed.slice(0, slash).toLowerCase();
    const id = trimmed.slice(slash + 1);
    const exact = pool.find((m) => m.provider.toLowerCase() === prov && m.id === id);
    if (exact) return exact;
  }
  if (preferredProvider) {
    const pref = pool.find(
      (m) => m.provider.toLowerCase() === preferredProvider.toLowerCase() && m.id === trimmed,
    );
    if (pref) return pref;
  }
  return pool.find((m) => m.id === trimmed);
}

export function resolveSubagentModel(params: {
  role: SubagentRole;
  explicitModel?: string;
  explicitThinking?: string;
  activeModel?: PiModelRef;
  activeThinking?: string;
  availableModels: PiModelRef[];
  allModels?: PiModelRef[]; // every model the registry knows, signed in or not: tells a typo from a signed-out provider
  config?: Record<string, unknown>;
}): ResolvedSubagentModel {
  const { role } = params;
  const config = params.config ?? {};
  const explicitModel = params.explicitModel?.trim();
  const explicitThinking = params.explicitThinking?.trim();
  let model: { value?: string; source?: string; error?: string };
  let effort: { value?: string; source?: string; error?: string };
  if (explicitModel && explicitThinking) {
    model = { value: explicitModel, source: "qa_agent model" };
    effort = { value: explicitThinking.toLowerCase(), source: "qa_agent thinking" };
  } else {
    if (typeof config.parseError === "string") return { ok: false, error: `qa-sdet config: ${config.parseError}` };
    const { layers, error } = subagentLayers(role, config);
    if (error) return { ok: false, error: `${role}: ${error}` };
    model = explicitModel ? { value: explicitModel, source: "qa_agent model" } : subagentField(layers, "model");
    effort = explicitThinking
      ? { value: explicitThinking.toLowerCase(), source: "qa_agent thinking" }
      : subagentField(layers, "effort");
    for (const f of [model, effort]) if (f.error) return { ok: false, error: `${role}: ${f.error}` };
  }

  let chosen: PiModelRef | undefined;
  let modelSpec: string | undefined;
  let inherited = false;
  const spec = model.value;
  if (!spec || spec.toLowerCase() === "inherit") {
    chosen = params.activeModel;
    modelSpec = chosen ? `${chosen.provider}/${chosen.id}` : undefined;
    inherited = true;
  } else if (THINKING_SUFFIX_RE.test(spec)) {
    return { ok: false, error: `${role}: ${model.source}: put the thinking level in effort, not in the model id (${spec})` };
  } else {
    chosen = findModelInPool(spec, params.availableModels, params.activeModel?.provider);
    if (chosen) {
      modelSpec = `${chosen.provider}/${chosen.id}`;
    } else if (params.availableModels.length === 0 && !CLAUDE_MODEL_ALIASES.has(spec.toLowerCase())) {
      modelSpec = spec; // no registry to check against: passed as written (Claude aliases still refused), Pi checks it
    } else {
      const known = findModelInPool(spec, params.allModels ?? []);
      return {
        ok: false,
        error: known
          ? `${role}: ${model.source} ${spec} is known but ${known.provider} is not signed in: run /login ${known.provider}, or pick another model`
          : `${role}: ${model.source} ${spec} is not a model Pi has (pi --list-models lists them); it is not swapped for another`,
      };
    }
  }

  let thinking: ThinkingLevelName | undefined;
  const level = effort.value;
  if (level && level !== "inherit") {
    if (!VALID_THINKING_LEVELS.has(level as ThinkingLevelName)) {
      return { ok: false, error: `${role}: ${effort.source}: unknown effort ${level} (off, minimal, low, medium, high, xhigh, max or inherit)` };
    }
    if (chosen?.reasoning === false && level !== "off") {
      return { ok: false, error: `${role}: ${modelSpec} doesn't reason: set effort off, leave effort out, or pick a reasoning model` };
    }
    const levels = chosen?.thinkingLevelMap;
    if (levels && levels[level] === null) {
      const takes = [...VALID_THINKING_LEVELS].filter((l) => l === "off" || levels[l] !== null);
      return { ok: false, error: `${role}: ${modelSpec} doesn't take thinking level ${level} (it takes ${takes.join(", ")})` };
    }
    thinking = level === "off" && chosen?.reasoning === false ? undefined : (level as ThinkingLevelName);
  } else if ((inherited || level === "inherit") && chosen?.reasoning !== false) {
    const active = params.activeThinking?.trim().toLowerCase() as ThinkingLevelName | undefined;
    if (active && VALID_THINKING_LEVELS.has(active)) {
      const levels = chosen?.thinkingLevelMap;
      if (levels && levels[active] === null) {
        const takes = [...VALID_THINKING_LEVELS].filter((l) => l === "off" || levels[l] !== null);
        return { ok: false, error: `${role}: ${modelSpec} doesn't take thinking level ${active} (it takes ${takes.join(", ")})` };
      }
      thinking = active; // the session's level
    }
  } // a model given with no effort: Pi's own settings (modelThinkingLevels, defaultThinkingLevel) apply

  return {
    ok: true,
    modelSpec,
    provider: chosen?.provider,
    modelId: chosen?.id,
    thinking,
    supportsImages: chosen?.input ? chosen.input.includes("image") : true,
    modelSource: model.source ?? "inherit",
    effortSource: effort.source ?? (inherited ? "inherit" : "pi settings"),
  };
}

export function shouldSetCopilotAgentInitiator(params: {
  isSubagent: boolean;
  provider?: string;
  config?: PiConfig;
}): boolean {
  return (
    params.isSubagent &&
    params.provider === "github-copilot" &&
    params.config?.copilotAgentInitiator !== false
  );
}

const SKILL_SET = new Set<string>(SKILL_NAMES);

export function parseSlashAlias(text: string): { skill: SkillName; args: string } | null {
  const trimmed = text.trim();
  const match = /^\/(?:skill:|qa-sdet:)(qa-[a-z]+)(?:\s+([\s\S]*))?$/.exec(trimmed);
  if (!match) return null;
  const name = match[1];
  if (!SKILL_SET.has(name)) return null;
  return { skill: name as SkillName, args: (match[2] ?? "").trim() };
}

export function stripFrontmatterText(content: string): { frontmatter: Record<string, string>; body: string } {
  const match = /^---\r?\n([\s\S]*?)\r?\n---\r?\n?([\s\S]*)$/.exec(content);
  if (!match) return { frontmatter: {}, body: content };
  const frontmatter: Record<string, string> = {};
  for (const line of match[1].split(/\r?\n/)) {
    const idx = line.indexOf(":");
    if (idx > 0) {
      const key = line.slice(0, idx).trim();
      let val = line.slice(idx + 1).trim();
      if ((val.startsWith("'") && val.endsWith("'")) || (val.startsWith('"') && val.endsWith('"'))) {
        val = val.slice(1, -1);
      }
      if (key) frontmatter[key] = val;
    }
  }
  return { frontmatter, body: match[2].trim() };
}

export function piHostNoteForSkill(skillName: string): string {
  const lines = [
    "[qa-sdet Pi host note]",
    "- `qa-mem` is on PATH. Use Pi's built-in tools (`bash`, `read`, `write`, `edit`, `grep`, `find`).",
  ];
  if (skillName === "qa-verify" || skillName === "qa-run" || skillName === "qa-explore" || skillName === "qa-init") {
    lines.push(
      "- Delegate `qa-explorer` / `qa-mapper` using the `qa_agent` tool (not `Agent`). Run `qa-explorer` sequentially (`{ agent: \"qa-explorer\", task }`); run `qa-mapper` in parallel via `{ tasks: [...] }` (up to 10). `qa_agent` applies the configured model and effort itself (`subagents` in ~/.config/qa-sdet/config.json): pass no `model` or `thinking` (the `agent` that dispatch or codemap-scan prints is Claude Code's) unless the user asks for a one-off.",
    );
  }
  if (skillName === "qa-verify" || skillName === "qa-run" || skillName === "qa-explore") {
    lines.push("- Use `qa_ask` (with `multiSelect: true`) in place of `AskUserQuestion` for run approvals (`approvals` / `may_change`): one list per ticket.");
  }
  if (skillName === "qa-setup") {
    lines.push(
      "- Step 4 (Claude Code auto-mode `setup-permissions` for `~/.claude/settings.json`): skip in Pi because the `qa-sdet` Pi extension enforces `hooks/pretooluse.py` directly on every tool call. Instead, check model provider readiness (`pi auth check --provider github-copilot`, or instruct the user to run `/login github-copilot`) and mention the optional `subagents` block in `~/.config/qa-sdet/config.json` (each agent's model and effort, `subagents.pi` for Pi's; `qa-mem agents --platform pi` shows them).",
    );
  }
  return lines.join("\n");
}

export function rewriteSkillText(params: {
  skillName: string;
  skillDir: string;
  cwd: string;
  body: string;
  args?: string;
  includeHostHeader?: boolean;
}): string {
  // a function as the replacement: a string one reads `$$`, `$&` and `$'` in a folder's name or in what the user typed
  // as patterns (found by the code audit: `$$hashKey` lost a dollar, `$'` pasted the rest of the skill in)
  let out = params.body
    .replaceAll("${CLAUDE_SKILL_DIR}", () => params.skillDir)
    .replaceAll("${CLAUDE_PROJECT_DIR}", () => params.cwd)
    .replaceAll("$ARGUMENTS", () => params.args ?? "")
    .replaceAll("/qa-sdet:qa-", "/qa-");
  if (params.includeHostHeader !== false) {
    out = `${piHostNoteForSkill(params.skillName)}\n\n${out}`;
  }
  return out;
}

/** A `read` of skills/qa-<name>/SKILL.md in Pi (a skill asked for in plain words): its text blocks with Claude's
 * placeholders filled and the Pi host note in front; null for any other file. */
export function patchSkillRead<T extends { type: string; text?: string }>(
  pluginRoot: string,
  filePath: string,
  cwd: string,
  content: T[],
): T[] | null {
  const parts = path.relative(path.join(pluginRoot, "skills"), path.resolve(cwd, filePath)).split(path.sep);
  if (parts.length !== 2 || parts[1] !== "SKILL.md" || !SKILL_SET.has(parts[0])) return null;
  const skillDir = path.join(pluginRoot, "skills", parts[0]);
  return content.map((block) =>
    block.type === "text" && typeof block.text === "string"
      ? { ...block, text: rewriteSkillText({ skillName: parts[0], skillDir, cwd, body: block.text }) }
      : block,
  );
}

/** What agent_before_settle returns after `qa-mem ingest`: the stop check's message (exit 2) sends the agent back for
 * one more turn, once per run; otherwise nothing. */
export function stopBounce<E>(
  res: { code: number; stderr: string },
  bouncedThisRun: boolean,
  entries: E[],
): { entries: (E | Record<string, unknown>)[]; continue: true } | undefined {
  const msg = res.stderr.trim();
  if (res.code !== 2 || bouncedThisRun || !msg) return undefined;
  const bounce = { type: "custom_message", customType: "qa-sdet-stop-bounce", content: msg, display: false };
  return { entries: [...entries, bounce], continue: true };
}

export interface RpcUiRequest {
  type: "extension_ui_request";
  id: string;
  method: string;
  title?: string;
  message?: string;
  options?: string[];
  placeholder?: string;
  notifyType?: "info" | "warning" | "error";
}

/** The part of Pi's ExtensionContext the RPC UI forwarding uses. */
export interface UiContext {
  hasUI: boolean;
  ui: {
    notify(message: string, type?: "info" | "warning" | "error"): void;
    confirm(title: string, message: string): Promise<boolean>;
    select(title: string, options: string[]): Promise<string | undefined>;
    input(title: string, placeholder?: string): Promise<string | undefined>;
  };
}

/** A qa-explorer child's UI request (a guard confirmation, a choice), answered in the parent's UI; cancelled when
 * there is none or it fails. One-way requests (notify, status) get no answer. */
export async function handleRpcUiRequest(
  req: RpcUiRequest,
  ctx: UiContext,
  writeResponse: (payload: Record<string, unknown>) => void,
): Promise<void> {
  if (req.method === "notify") {
    if (ctx.hasUI && req.message) {
      try {
        ctx.ui.notify(req.message, req.notifyType ?? "info");
      } catch {
        /* ignore UI notification errors */
      }
    }
    return;
  }
  if (req.method === "setStatus" || req.method === "setWidget" || req.method === "setTitle" || req.method === "set_editor_text") {
    return;
  }
  const cancelled = { type: "extension_ui_response", id: req.id, cancelled: true };
  if (!ctx.hasUI) {
    writeResponse(cancelled);
    return;
  }
  try {
    if (req.method === "confirm") {
      const confirmed = await ctx.ui.confirm(req.title ?? "qa-explorer confirmation", req.message ?? "");
      writeResponse({ type: "extension_ui_response", id: req.id, confirmed });
      return;
    }
    if (req.method === "select" || req.method === "input") {
      const value =
        req.method === "select"
          ? await ctx.ui.select(req.title ?? "qa-explorer choice", req.options ?? [])
          : await ctx.ui.input(req.title ?? "qa-explorer input", req.placeholder);
      writeResponse(value === undefined ? cancelled : { type: "extension_ui_response", id: req.id, value });
      return;
    }
  } catch {
    /* fall through to cancelled */
  }
  writeResponse(cancelled);
}

export function expandSkill(pluginRoot: string, skillName: SkillName, args: string, cwd: string): string {
  const skillDir = path.join(pluginRoot, "skills", skillName);
  const filePath = path.join(skillDir, "SKILL.md");
  const { body } = stripFrontmatterText(fs.readFileSync(filePath, "utf8"));
  return rewriteSkillText({
    skillName,
    skillDir,
    cwd,
    body,
    args,
    includeHostHeader: true,
  });
}

export function buildSubagentArgs(params: {
  role: SubagentRole;
  pluginRoot: string;
  promptFilePath: string;
  modelSpec?: string;
  thinking?: ThinkingLevelName;
  task?: string;
}): string[] {
  const extensionEntry = path.join(params.pluginRoot, "pi", "index.ts");
  const args: string[] =
    params.role === "qa-explorer"
      ? ["--mode", "rpc", "--no-session", "--no-context-files"]
      : ["--mode", "json", "-p", "--no-session"];

  args.push(
    "--no-approve",
    "--no-extensions",
    "-e",
    extensionEntry,
    "--no-mcp",
    "--no-skills",
    "--no-prompt-templates",
    "--no-themes",
    "--tools",
    params.role === "qa-explorer" ? "read,bash,write,edit,grep,find" : "read,grep,find,write,edit",
  );
  if (params.modelSpec) args.push("--model", params.modelSpec);
  if (params.thinking) args.push("--thinking", params.thinking);
  args.push("--append-system-prompt", params.promptFilePath);
  if (params.role !== "qa-explorer" && params.task !== undefined) { // the explorer reads its task over RPC
    args.push(params.task);
  }
  return args;
}

export function parsePromptField(task: string, key: string): string | undefined {
  const re = new RegExp(`^${key}=(.+)$`, "m");
  const match = re.exec(task);
  return match ? match[1].trim() : undefined;
}

export function createLfLineSplitter(onLine: (line: string) => void): {
  push: (chunk: string | Buffer) => void;
  flush: () => void;
} {
  const decoder = new StringDecoder("utf8");
  let buffer = "";
  return {
    push(chunk: string | Buffer) {
      const text = typeof chunk === "string" ? chunk : decoder.write(chunk);
      buffer += text;
      let idx = buffer.indexOf("\n");
      while (idx !== -1) {
        let line = buffer.slice(0, idx);
        if (line.endsWith("\r")) line = line.slice(0, -1);
        buffer = buffer.slice(idx + 1);
        onLine(line);
        idx = buffer.indexOf("\n");
      }
    },
    flush() {
      buffer += decoder.end();
      if (buffer.length > 0) {
        const line = buffer.endsWith("\r") ? buffer.slice(0, -1) : buffer;
        buffer = "";
        onLine(line);
      }
    },
  };
}

/** A message's token counts, each a whole number of at least 0 (a provider may leave one out or send junk). */
export function usageTokens(usage?: { input?: number; output?: number; cacheRead?: number; cacheWrite?: number }): {
  input: number;
  output: number;
  cacheRead: number;
  cacheWrite: number;
} {
  const n = (v?: number) => (Number.isFinite(v) ? Math.max(0, Math.trunc(v ?? 0)) : 0);
  return { input: n(usage?.input), output: n(usage?.output), cacheRead: n(usage?.cacheRead), cacheWrite: n(usage?.cacheWrite) };
}

export function createUsageAccumulator(effort?: string): {
  record: (msg: {
    provider?: string;
    model?: string;
    usage?: { input?: number; output?: number; cacheRead?: number; cacheWrite?: number };
  }) => void;
  reset: () => void;
  summary: () => AgentUsageSummary | undefined;
} {
  let models = new Set<string>();
  let requests = 0;
  let peakPrompt = 0;
  let over100k = 0;
  let input = 0;
  let cacheRead = 0;
  let cacheWrite = 0;
  let output = 0;

  return {
    record(msg) {
      if (!msg.usage) return;
      const { input: inp, output: out, cacheRead: cr, cacheWrite: cw } = usageTokens(msg.usage);
      const prompt = inp + cr + cw;
      requests += 1;
      input += inp;
      output += out;
      cacheRead += cr;
      cacheWrite += cw;
      if (prompt > peakPrompt) peakPrompt = prompt;
      if (prompt > LONG_PROMPT_TOKENS) over100k += 1;
      if (msg.model) {
        models.add(msg.provider && !msg.model.includes("/") ? `${msg.provider}/${msg.model}` : msg.model);
      }
    },
    reset() {
      models = new Set<string>();
      requests = 0;
      peakPrompt = 0;
      over100k = 0;
      input = 0;
      cacheRead = 0;
      cacheWrite = 0;
      output = 0;
    },
    summary() {
      if (requests === 0) return undefined;
      return {
        ...(effort ? { effort } : {}),
        models: Array.from(models).sort(),
        requests,
        peak_prompt: peakPrompt,
        over_100k: over100k,
        input,
        cache_read: cacheRead,
        cache_write: cacheWrite,
        output,
      };
    },
  };
}

export interface SubagentUsage {
  turns: number;
  input: number;
  output: number;
  cacheRead: number;
  cacheWrite: number;
  cost: number;
}

export interface SubagentOutcome {
  agent: SubagentRole;
  status: "completed" | "failed" | "aborted";
  model?: string;
  thinking?: string; // the thinking level it was started at (none: the model's or Pi's default)
  output: string;
  stderr: string;
  errorMessage?: string;
  usage: SubagentUsage;
}

export interface AssistantMessageLike {
  role?: string;
  content?: unknown;
  provider?: string;
  model?: string;
  stopReason?: string;
  errorMessage?: string;
  usage?: {
    input?: number;
    output?: number;
    cacheRead?: number;
    cacheWrite?: number;
    cost?: { total?: number };
  };
}

/** Extract non-empty text blocks from one assistant message without retaining message history or toolResults. */
export function extractAssistantText(msg: AssistantMessageLike): string {
  if (msg.role !== "assistant" || !Array.isArray(msg.content)) return "";
  const texts = msg.content
    .filter((p): p is { type: "text"; text: string } => Boolean(p) && typeof p === "object" && (p as { type?: unknown }).type === "text" && typeof (p as { text?: unknown }).text === "string")
    .map((p) => p.text)
    .filter(Boolean);
  return texts.join("\n");
}

function recordAssistantMessage(
  msg: AssistantMessageLike,
  usage: SubagentUsage,
): { model?: string; stopReason?: string; errorMessage?: string } {
  if (msg.role !== "assistant") return {};
  const tokens = usageTokens(msg.usage);
  usage.turns += 1;
  usage.input += tokens.input;
  usage.output += tokens.output;
  usage.cacheRead += tokens.cacheRead;
  usage.cacheWrite += tokens.cacheWrite;
  usage.cost += msg.usage?.cost?.total ?? 0;
  return {
    model: msg.model ? (msg.provider ? `${msg.provider}/${msg.model}` : msg.model) : undefined,
    stopReason: msg.stopReason,
    errorMessage: msg.errorMessage,
  };
}

/** Spawn and monitor one isolated Pi subagent child process: tracks only the latest assistant text (no retained
 * toolResult history), forwards RPC UI requests safely, kills the detached process group on abort, and destroys stdio
 * after a short post-exit grace timer so lingering grandchildren cannot hang completion. */
export async function runSubagentProcess(params: {
  command: string;
  args: string[];
  cwd: string;
  env: NodeJS.ProcessEnv;
  role: SubagentRole;
  task: string;
  initialModel?: string;
  thinking?: string;
  ctx: UiContext;
  signal?: AbortSignal;
  onProgress?: (outcome: SubagentOutcome) => void;
  abortKillGraceMs?: number;
  postExitStdioGraceMs?: number;
}): Promise<SubagentOutcome> {
  const { role, task, ctx, signal, onProgress } = params;
  const abortKillGraceMs = params.abortKillGraceMs ?? 5000;
  const postExitStdioGraceMs = params.postExitStdioGraceMs ?? 250;
  const usage: SubagentUsage = { turns: 0, input: 0, output: 0, cacheRead: 0, cacheWrite: 0, cost: 0 };

  if (signal?.aborted) {
    return {
      agent: role,
      status: "aborted",
      model: params.initialModel,
      thinking: params.thinking,
      output: "",
      stderr: "",
      errorMessage: "Aborted before start",
      usage,
    };
  }

  let lastOutput = "";
  let stderr = "";
  let actualModel = params.initialModel;
  let stopReason: string | undefined;
  let errorMessage: string | undefined;
  let wasAborted = false;

  const snapshot = (status: SubagentOutcome["status"] = "completed"): SubagentOutcome => ({
    agent: role,
    status,
    model: actualModel,
    thinking: params.thinking,
    output: lastOutput,
    stderr,
    errorMessage,
    usage: { ...usage },
  });

  const outcome = await new Promise<{ code: number | null; sig: NodeJS.Signals | null; spawnErr?: Error }>((resolve) => {
    let settled = false;
    let exited = false;
    let exitCode: number | null = null;
    let exitSig: NodeJS.Signals | null = null;
    let killTimer: ReturnType<typeof setTimeout> | undefined;
    let stdioTimer: ReturnType<typeof setTimeout> | undefined;
    let uiChain = Promise.resolve();
    const detached = process.platform !== "win32";

    let proc: ReturnType<typeof spawn>;
    try {
      proc = spawn(params.command, params.args, {
        cwd: params.cwd,
        env: params.env,
        shell: false,
        detached,
        stdio: [role === "qa-explorer" ? "pipe" : "ignore", "pipe", "pipe"],
      });
    } catch (err) {
      resolve({ code: null, sig: null, spawnErr: err instanceof Error ? err : new Error(String(err)) });
      return;
    }

    const killChild = (sig: NodeJS.Signals) => {
      if (detached && proc.pid) {
        try {
          process.kill(-proc.pid, sig);
          return;
        } catch {
          /* process group already gone or not permitted; fall back to proc.kill */
        }
      }
      try {
        proc.kill(sig);
      } catch {
        /* already exited */
      }
    };

    const finish = (res: { code: number | null; sig: NodeJS.Signals | null; spawnErr?: Error }) => {
      if (settled) return;
      settled = true;
      if (killTimer) {
        clearTimeout(killTimer);
        killTimer = undefined;
      }
      if (stdioTimer) {
        clearTimeout(stdioTimer);
        stdioTimer = undefined;
      }
      signal?.removeEventListener("abort", onAbort);
      resolve(res);
    };

    const writeJsonLine = (obj: Record<string, unknown>) => {
      if (!proc.stdin || proc.stdin.destroyed || !proc.stdin.writable) return;
      try {
        proc.stdin.write(`${JSON.stringify(obj)}\n`);
      } catch {
        /* ignore broken pipe during shutdown */
      }
    };

    const endRpcChild = () => {
      if (proc.stdin && !proc.stdin.destroyed) {
        try {
          proc.stdin.end();
        } catch {
          /* ignore */
        }
      }
    };

    const onAbort = () => {
      if (exited || settled) return;
      wasAborted = true;
      if (role === "qa-explorer") {
        writeJsonLine({ type: "abort" });
        endRpcChild();
      }
      killChild("SIGTERM");
      if (!killTimer) {
        killTimer = setTimeout(() => {
          if (!exited) killChild("SIGKILL");
        }, abortKillGraceMs);
        killTimer.unref?.();
      }
    };

    const handleLine = (line: string) => {
      if (!line.trim()) return;
      let rec: Record<string, unknown>;
      try {
        rec = JSON.parse(line) as Record<string, unknown>;
      } catch {
        return;
      }
      if (role === "qa-explorer" && rec.type === "extension_ui_request") {
        const req = rec as unknown as RpcUiRequest;
        uiChain = uiChain
          .then(() => handleRpcUiRequest(req, ctx, writeJsonLine))
          .catch(() => {});
        return;
      }
      if (role === "qa-explorer" && rec.type === "response" && rec.id === "prompt-1") {
        if (rec.success === false) {
          errorMessage = typeof rec.error === "string" ? rec.error : "RPC prompt rejected";
          endRpcChild();
        } else if ((rec.data as { disposition?: string } | undefined)?.disposition === "handled") {
          endRpcChild();
        }
        return;
      }
      if (role === "qa-explorer" && rec.type === "agent_settled") {
        if (rec.aborted === true) wasAborted = true;
        void uiChain.finally(() => endRpcChild());
        return;
      }
      if (rec.type === "message_end" && rec.message && typeof rec.message === "object") {
        const msg = rec.message as AssistantMessageLike;
        if (msg.role === "assistant") {
          const text = extractAssistantText(msg);
          if (text) lastOutput = text;
          const meta = recordAssistantMessage(msg, usage);
          if (meta.model) actualModel = meta.model;
          if (meta.stopReason) stopReason = meta.stopReason;
          if (meta.errorMessage) errorMessage = meta.errorMessage;
          onProgress?.(snapshot("completed"));
        }
      }
    };

    const splitter = createLfLineSplitter(handleLine);
    proc.stdout?.on("data", (chunk) => splitter.push(chunk));
    proc.stderr?.on("data", (chunk) => {
      stderr += chunk.toString("utf8");
    });
    proc.stdin?.on("error", () => {
      /* ignore EPIPE during teardown */
    });
    proc.on("exit", (code, sig) => {
      exited = true;
      exitCode = code;
      exitSig = sig;
      if (killTimer) {
        clearTimeout(killTimer);
        killTimer = undefined;
      }
      if (!settled && !stdioTimer) {
        stdioTimer = setTimeout(() => {
          if (settled) return;
          proc.stdout?.destroy();
          proc.stderr?.destroy();
          proc.stdin?.destroy();
          splitter.flush();
          finish({ code: exitCode, sig: exitSig });
        }, postExitStdioGraceMs);
        stdioTimer.unref?.();
      }
    });
    proc.on("error", (spawnErr) => {
      exited = true;
      finish({ code: null, sig: null, spawnErr });
    });
    proc.on("close", (code, sig) => {
      if (!settled) {
        splitter.flush();
        finish({ code, sig });
      }
    });

    if (signal) {
      if (signal.aborted) onAbort();
      else signal.addEventListener("abort", onAbort, { once: true });
    }

    if (role === "qa-explorer" && !wasAborted) {
      writeJsonLine({ id: "prompt-1", type: "prompt", message: task });
    }
  });

  let status: SubagentOutcome["status"] = "completed";
  if (wasAborted || stopReason === "aborted") {
    status = "aborted";
    errorMessage ||= "Subagent aborted";
  } else if (outcome.spawnErr) {
    status = "failed";
    errorMessage = `Failed to spawn ${role}: ${outcome.spawnErr.message}`;
  } else if (outcome.sig) {
    status = "failed";
    errorMessage ||= `${role} terminated by ${outcome.sig}`;
  } else if (outcome.code !== 0) {
    status = "failed";
    errorMessage ||= `${role} exited with code ${outcome.code}`;
  } else if (stopReason === "error") {
    status = "failed";
  }

  return snapshot(status);
}

/** Run `fn` across `items` with bounded concurrency; if any worker throws, abort sibling workers via an internal
 * AbortController and wait for them to finish cleanup before rethrowing. */
export async function mapConcurrent<T, R>(
  items: T[],
  limit: number,
  fn: (item: T, idx: number, signal: AbortSignal) => Promise<R>,
  parentSignal?: AbortSignal,
): Promise<R[]> {
  if (items.length === 0) return [];
  const controller = new AbortController();
  const onParentAbort = () => controller.abort();
  if (parentSignal) {
    if (parentSignal.aborted) controller.abort();
    else parentSignal.addEventListener("abort", onParentAbort, { once: true });
  }
  const out: R[] = new Array(items.length);
  let next = 0;
  let hasError = false;
  let firstError: unknown;
  const workers = Array.from({ length: Math.max(1, Math.min(limit, items.length)) }, async () => {
    while (!hasError) {
      const idx = next++;
      if (idx >= items.length) return;
      try {
        out[idx] = await fn(items[idx], idx, controller.signal);
      } catch (err) {
        if (!hasError) {
          hasError = true;
          firstError = err;
        }
        controller.abort();
        return;
      }
    }
  });
  try {
    await Promise.all(workers);
  } finally {
    parentSignal?.removeEventListener("abort", onParentAbort);
  }
  if (hasError) throw firstError;
  return out;
}
