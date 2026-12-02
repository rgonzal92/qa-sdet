import { spawn } from "node:child_process";
import crypto from "node:crypto";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";

export const SKILL_NAMES = [
  "qa-setup",
  "qa-login",
  "qa-inbox",
  "qa-plan",
  "qa-ticket",
  "qa-explore",
  "qa-init",
  "qa-memory",
  "qa-feedback",
] as const;

export type SkillName = (typeof SKILL_NAMES)[number];
export type SubagentRole = "qa-explorer" | "qa-mapper";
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
}

export interface PreToolDecision {
  decision: "allow" | "ask" | "deny" | "undecided";
  reason?: string;
}

export interface AgentUsageSummary {
  models: string[];
  requests: number;
  peak_prompt: number;
  over_100k: number;
  input: number;
  cache_read: number;
  cache_write: number;
  output: number;
}

export interface ResolvedSubagentModel {
  modelSpec?: string;
  provider?: string;
  modelId?: string;
  thinking?: ThinkingLevelName;
  supportsImages: boolean;
  warning?: string;
}

const LONG_PROMPT_TOKENS = 100_000;
const QA_TOOL_HINT_RE = /playwright-cli|@playwright\/cli|(?<![\w.-])qa-mem(?![\w-])|qa-sdet\/profiles|\bacli\b/;

function expandTilde(p: string, homeDir: string): string {
  if (p === "~") return homeDir;
  if (p.startsWith("~/")) return path.join(homeDir, p.slice(2));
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
      const p = raw.path ?? raw.file_path ?? "";
      tool_name = "Read";
      tool_input = { ...raw, file_path: p, path: p };
      break;
    }
    case "write": {
      const p = raw.path ?? raw.file_path ?? "";
      tool_name = "Write";
      tool_input = { ...raw, file_path: p, path: p };
      break;
    }
    case "edit": {
      const p = raw.path ?? raw.file_path ?? "";
      tool_name = "Edit";
      tool_input = { ...raw, file_path: p, path: p };
      break;
    }
    case "grep":
      tool_name = "Grep";
      tool_input = { ...raw, path: raw.path ?? "." };
      break;
    case "find":
      tool_name = "Glob";
      tool_input = { ...raw, path: raw.path ?? ".", pattern: raw.pattern ?? "*" };
      break;
    case "ls":
      tool_name = "LS";
      tool_input = { ...raw, path: raw.path ?? "." };
      break;
    default:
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

function activeMarkerExists(cwd: string, env: NodeJS.ProcessEnv): boolean {
  try {
    const homeDir = env.HOME || os.homedir();
    const rawProjects = env.QA_SDET_PROJECTS ? expandTilde(env.QA_SDET_PROJECTS, homeDir) : "";
    const projectsRoot = path.isAbsolute(rawProjects)
      ? rawProjects
      : path.join(homeDir, ".local", "share", "qa-sdet-projects");
    const realCwd = fs.existsSync(cwd) ? fs.realpathSync(cwd) : path.resolve(cwd);
    const base = path.basename(realCwd).replace(/[^A-Za-z0-9._-]/g, "").slice(0, 40) || "root";
    const hash = crypto.createHash("sha256").update(Buffer.from(realCwd, "utf8")).digest("hex").slice(0, 8);
    return fs.existsSync(path.join(projectsRoot, `${base}-${hash}`, ".active"));
  } catch {
    return false;
  }
}

export function isQaWorkLikely(payload: NormalizedHookInput, env: NodeJS.ProcessEnv = process.env): boolean {
  const role = payload.agent_type.trim().toLowerCase().split(":").pop() ?? "";
  if (role === "qa-explorer" || role === "qa-mapper") return true;
  if (activeMarkerExists(payload.cwd, env)) return true;
  const serialized = JSON.stringify(payload.tool_input ?? {});
  if (QA_TOOL_HINT_RE.test(serialized)) return true;
  const homeDir = env.HOME || os.homedir();
  const dataDir = expandTilde(env.QA_SDET_DATA || "~/.local/share/qa-sdet", homeDir);
  return serialized.includes(dataDir) || serialized.includes(".local/share/qa-sdet");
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

export async function runPreToolUse(
  pluginRoot: string,
  payload: NormalizedHookInput,
  env: NodeJS.ProcessEnv = process.env,
): Promise<PreToolDecision> {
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
      return { decision: "deny", reason: "qa-sdet guard returned invalid JSON; blocked for safety" };
    }
    return { decision: "undecided" };
  }
}

const SUBAGENT_GATED_TOOLS = new Set(["bash", "write", "edit"]);

/** What Pi does with the guard's decision. Claude Code's own permission check decides what the guard leaves undecided
 * (a subshell, a heredoc, a curl); Pi has none, so a subagent's undecided bash/write/edit asks the user instead. */
export function guardAction(decision: PreToolDecision, toolName: string, isSubagent: boolean): "block" | "confirm" | "allow" {
  if (decision.decision === "deny") return "block";
  if (decision.decision === "ask") return "confirm";
  if (decision.decision === "undecided" && isSubagent && SUBAGENT_GATED_TOOLS.has(toolName)) return "confirm";
  return "allow";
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
  if (res.error || res.code !== 0) return null;
  const text = res.stdout.trim();
  if (!text) return null;
  try {
    const parsed = JSON.parse(text) as { hookSpecificOutput?: { additionalContext?: string } };
    const ctx = parsed.hookSpecificOutput?.additionalContext;
    return typeof ctx === "string" && ctx.trim() ? ctx : null;
  } catch {
    return null;
  }
}

export async function runDenied(
  pluginRoot: string,
  payload: NormalizedHookInput & { reason: string },
  env: NodeJS.ProcessEnv = process.env,
): Promise<void> {
  const script = path.join(pluginRoot, "hooks", "denied.py");
  await runPython([script], JSON.stringify(payload), payload.cwd, buildHookEnv(pluginRoot, payload.cwd, env), 10_000);
}

export async function runIngestPending(
  pluginRoot: string,
  params: {
    cwd: string;
    hookEventName: "Stop" | "SubagentStop";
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
  const qaOut = path.join(params.cwd, "qa-out");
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
    [qaMem, "ingest-pending", "qa-out", qaOut],
    JSON.stringify(hookPayload),
    params.cwd,
    buildHookEnv(pluginRoot, params.cwd, env),
    30_000,
  );
  return { code: res.code ?? 1, stdout: res.stdout, stderr: res.stderr };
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

function normalizeThinking(value?: string): ThinkingLevelName | undefined {
  if (!value) return undefined;
  const low = value.trim().toLowerCase() as ThinkingLevelName;
  return VALID_THINKING_LEVELS.has(low) ? low : undefined;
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
    return pool.find((m) => m.provider.toLowerCase() === prov && m.id === id);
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
  config?: PiConfig;
}): ResolvedSubagentModel {
  const shortRole = params.role === "qa-explorer" ? "explorer" : "mapper";
  const cfgModel = params.config?.models?.[shortRole];
  const requested =
    params.explicitModel?.trim() || (cfgModel && cfgModel.toLowerCase() !== "inherit" ? cfgModel : undefined);

  let chosen: PiModelRef | undefined;
  let modelSpec: string | undefined;
  let warning: string | undefined;
  let inherited = false;

  if (requested && requested.toLowerCase() !== "inherit") {
    const matched = findModelInPool(requested, params.availableModels, params.activeModel?.provider);
    if (matched) {
      chosen = matched;
      modelSpec = `${matched.provider}/${matched.id}`;
    } else if (params.availableModels.length === 0 && requested.includes("/")) {
      modelSpec = requested;
    } else {
      warning = `Configured model "${requested}" for ${params.role} is not available; falling back to active session model.`;
      chosen = params.activeModel;
      modelSpec = chosen ? `${chosen.provider}/${chosen.id}` : undefined;
      inherited = true;
    }
  } else {
    chosen = params.activeModel;
    modelSpec = chosen ? `${chosen.provider}/${chosen.id}` : undefined;
    inherited = true;
  }

  const desiredThinking = normalizeThinking(
    params.explicitThinking || params.config?.thinking?.[shortRole] || (inherited ? params.activeThinking : undefined),
  );
  const thinking = chosen?.reasoning === false ? undefined : desiredThinking;
  const supportsImages = chosen?.input ? chosen.input.includes("image") : true;

  return {
    modelSpec,
    provider: chosen?.provider,
    modelId: chosen?.id,
    thinking,
    supportsImages,
    warning,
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
  if (skillName === "qa-ticket" || skillName === "qa-explore" || skillName === "qa-init") {
    lines.push(
      "- Delegate `qa-explorer` / `qa-mapper` using the `qa_agent` tool (not `Agent`). Run `qa-explorer` sequentially (`{ agent: \"qa-explorer\", task }`); run `qa-mapper` in parallel via `{ tasks: [...] }` (up to 10).",
    );
  }
  if (skillName === "qa-ticket" || skillName === "qa-explore") {
    lines.push("- Use `qa_ask` (with `multiSelect: true`) in place of `AskUserQuestion` for `may_change` approvals.");
  }
  if (skillName === "qa-setup") {
    lines.push(
      "- Step 4 (Claude Code auto-mode `setup-permissions` for `~/.claude/settings.json`): skip in Pi because the `qa-sdet` Pi extension enforces `hooks/pretooluse.py` directly on every tool call. Instead, check model provider readiness (`pi auth check --provider github-copilot`, or instruct the user to run `/login github-copilot`) and mention optional `pi.models` / `pi.thinking` overrides in `~/.config/qa-sdet/config.json`.",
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
  let out = params.body
    .replaceAll("${CLAUDE_SKILL_DIR}", params.skillDir)
    .replaceAll("${CLAUDE_PROJECT_DIR}", params.cwd)
    .replaceAll("$ARGUMENTS", params.args ?? "")
    .replaceAll("/qa-sdet:qa-", "/qa-");
  if (params.includeHostHeader !== false) {
    out = `${piHostNoteForSkill(params.skillName)}\n\n${out}`;
  }
  return out;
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
    params.role === "qa-explorer" ? "read,bash,write,grep,find" : "read,grep,find,write,edit",
  );
  if (params.modelSpec) args.push("--model", params.modelSpec);
  if (params.thinking) args.push("--thinking", params.thinking);
  args.push("--append-system-prompt", params.promptFilePath);
  if (params.role === "qa-mapper" && params.task !== undefined) {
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
  let buffer = "";
  return {
    push(chunk: string | Buffer) {
      const text = typeof chunk === "string" ? chunk : chunk.toString("utf8");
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
      if (buffer.length > 0) {
        const line = buffer.endsWith("\r") ? buffer.slice(0, -1) : buffer;
        buffer = "";
        onLine(line);
      }
    },
  };
}

export function createUsageAccumulator(): {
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
      const inp = Number.isFinite(msg.usage.input) ? Math.max(0, Math.trunc(msg.usage.input ?? 0)) : 0;
      const out = Number.isFinite(msg.usage.output) ? Math.max(0, Math.trunc(msg.usage.output ?? 0)) : 0;
      const cr = Number.isFinite(msg.usage.cacheRead) ? Math.max(0, Math.trunc(msg.usage.cacheRead ?? 0)) : 0;
      const cw = Number.isFinite(msg.usage.cacheWrite) ? Math.max(0, Math.trunc(msg.usage.cacheWrite ?? 0)) : 0;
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
