import { spawn } from "node:child_process";
import crypto from "node:crypto";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import type { AgentToolResult, ExtensionAPI, ExtensionContext, JsonAgentSessionEvent } from "@earendil-works/pi-coding-agent";
import { DEFAULT_MAX_BYTES, DEFAULT_MAX_LINES, parseFrontmatter, truncateHead } from "@earendil-works/pi-coding-agent";
import { StringEnum, type Message } from "@earendil-works/pi-ai";
import { Type } from "typebox";

import {
  buildSubagentArgs,
  createLfLineSplitter,
  parsePromptField,
  prependBinToPath,
  readPiConfig,
  resolveSubagentModel,
  type PiModelRef,
  type SubagentRole,
} from "./bridge.ts";

const MAX_MAPPER_CONCURRENCY = 10;
const PER_TASK_OUTPUT_CAP = 50 * 1024;

interface SubagentUsage {
  turns: number;
  input: number;
  output: number;
  cacheRead: number;
  cacheWrite: number;
  cost: number;
}

interface SubagentOutcome {
  agent: SubagentRole;
  status: "completed" | "failed" | "aborted";
  model?: string;
  output: string;
  stderr: string;
  errorMessage?: string;
  usage: SubagentUsage;
}

interface SubagentToolDetails {
  results: SubagentOutcome[];
  isError: boolean;
}

interface RpcUiRequest {
  type: "extension_ui_request";
  id: string;
  method: string;
  title?: string;
  message?: string;
  options?: string[];
  placeholder?: string;
  notifyType?: "info" | "warning" | "error";
}

function getPiInvocation(args: string[]): { command: string; args: string[] } {
  const currentScript = process.argv[1];
  const isBunVirtualScript =
    currentScript !== undefined &&
    (currentScript.startsWith("/$bunfs/root/") || /^[A-Za-z]:[\\/]~BUN[\\/]root[\\/]/.test(currentScript));
  if (currentScript && !isBunVirtualScript && fs.existsSync(currentScript)) {
    return { command: process.execPath, args: [currentScript, ...args] };
  }
  const execName = path.basename(process.execPath).toLowerCase();
  if (!/^(node|bun)(\.exe)?$/.test(execName)) {
    return { command: process.execPath, args };
  }
  return { command: "pi", args };
}

function loadAgentPrompt(pluginRoot: string, role: SubagentRole, supportsImages: boolean): string {
  const filePath = path.join(pluginRoot, "agents", `${role}.md`);
  const raw = fs.readFileSync(filePath, "utf8");
  const { body } = parseFrontmatter<Record<string, unknown>>(raw);
  const piAddendum = [
    "",
    "## Pi runtime tool mapping",
    "- Your built-in tool names are lowercase: `bash` (Bash), `read` (Read), `write` (Write), `edit` (Edit), `grep` (Grep), `find` (Glob).",
    "- `qa-mem` is on PATH. Follow all safety and quoting rules above exactly; the guard hook runs on every call.",
  ];
  if (!supportsImages && role === "qa-explorer") {
    piAddendum.push(
      "- Active model is text-only: still capture evidence images with `qa-mem evidence` / `playwright-cli screenshot`, but do not pass PNG paths to `read`.",
    );
  }
  return `${body.trim()}\n${piAddendum.join("\n")}\n`;
}

async function writeTempPrompt(role: SubagentRole, content: string): Promise<{ dir: string; filePath: string }> {
  const dir = await fs.promises.mkdtemp(path.join(os.tmpdir(), "qa-sdet-pi-prompt-"));
  const filePath = path.join(dir, `${role}.md`);
  await fs.promises.writeFile(filePath, content, { encoding: "utf8", mode: 0o600 });
  return { dir, filePath };
}

function removeTempDir(dir: string | null): void {
  if (!dir) return;
  try {
    fs.rmSync(dir, { recursive: true, force: true });
  } catch {
    /* ignore cleanup failure */
  }
}

function lastAssistantText(messages: Message[]): string {
  for (let i = messages.length - 1; i >= 0; i--) {
    const msg = messages[i];
    if (msg.role !== "assistant") continue;
    const texts = msg.content
      .filter((p): p is { type: "text"; text: string } => p.type === "text")
      .map((p) => p.text)
      .filter(Boolean);
    if (texts.length > 0) return texts.join("\n");
  }
  return "";
}

function truncateText(text: string, maxBytes = DEFAULT_MAX_BYTES): string {
  if (Buffer.byteLength(text, "utf8") <= maxBytes) return text;
  const res = truncateHead(text, { maxBytes, maxLines: DEFAULT_MAX_LINES });
  return `${res.content}\n\n[Output truncated: ${res.totalBytes - res.outputBytes} bytes omitted]`;
}

function childEnv(pluginRoot: string, cwd: string, role: SubagentRole, task: string): NodeJS.ProcessEnv {
  const env: NodeJS.ProcessEnv = {
    ...process.env,
    PATH: prependBinToPath(pluginRoot, process.env.PATH),
    CLAUDE_PROJECT_DIR: cwd,
    QA_SDET_HOST: "pi",
    QA_SDET_SUBAGENT: "1",
    QA_SDET_AGENT_TYPE: role,
    QA_SDET_AGENT_ID: crypto.randomUUID(),
  };
  if (role === "qa-explorer") {
    const brief = parsePromptField(task, "brief");
    if (brief) env.QA_SDET_BRIEF = brief;
  } else {
    const out = parsePromptField(task, "out");
    if (out) env.QA_SDET_MAPPER_OUT = out;
  }
  return env;
}

function toModelRefs(ctx: ExtensionContext): { active?: PiModelRef; available: PiModelRef[] } {
  const active = ctx.model
    ? {
        provider: ctx.model.provider,
        id: ctx.model.id,
        reasoning: ctx.model.reasoning,
        input: Array.isArray(ctx.model.input) ? [...ctx.model.input] : undefined,
      }
    : undefined;
  let available: PiModelRef[] = [];
  try {
    available = ctx.modelRegistry.getAvailable().map((m) => ({
      provider: m.provider,
      id: m.id,
      reasoning: m.reasoning,
      input: Array.isArray(m.input) ? [...m.input] : undefined,
    }));
  } catch {
    available = active ? [active] : [];
  }
  return { active, available };
}

function recordAssistantMessage(msg: Message, usage: SubagentUsage): { model?: string; stopReason?: string; errorMessage?: string } {
  if (msg.role !== "assistant") return {};
  usage.turns += 1;
  usage.input += msg.usage?.input ?? 0;
  usage.output += msg.usage?.output ?? 0;
  usage.cacheRead += msg.usage?.cacheRead ?? 0;
  usage.cacheWrite += msg.usage?.cacheWrite ?? 0;
  usage.cost += msg.usage?.cost?.total ?? 0;
  return {
    model: msg.model ? (msg.provider ? `${msg.provider}/${msg.model}` : msg.model) : undefined,
    stopReason: msg.stopReason,
    errorMessage: msg.errorMessage,
  };
}

async function handleRpcUiRequest(
  req: RpcUiRequest,
  ctx: ExtensionContext,
  writeResponse: (payload: Record<string, unknown>) => void,
): Promise<void> {
  if (req.method === "notify") {
    if (ctx.hasUI && req.message) ctx.ui.notify(req.message, req.notifyType ?? "info");
    return;
  }
  if (req.method === "setStatus" || req.method === "setWidget" || req.method === "setTitle" || req.method === "set_editor_text") {
    return;
  }
  if (!ctx.hasUI) {
    writeResponse({ type: "extension_ui_response", id: req.id, cancelled: true });
    return;
  }
  try {
    if (req.method === "confirm") {
      const confirmed = await ctx.ui.confirm(req.title ?? "qa-explorer confirmation", req.message ?? "");
      writeResponse({ type: "extension_ui_response", id: req.id, confirmed });
      return;
    }
    if (req.method === "select") {
      const value = await ctx.ui.select(req.title ?? "qa-explorer choice", req.options ?? []);
      writeResponse(
        value === undefined
          ? { type: "extension_ui_response", id: req.id, cancelled: true }
          : { type: "extension_ui_response", id: req.id, value },
      );
      return;
    }
    if (req.method === "input") {
      const value = await ctx.ui.input(req.title ?? "qa-explorer input", req.placeholder);
      writeResponse(
        value === undefined
          ? { type: "extension_ui_response", id: req.id, cancelled: true }
          : { type: "extension_ui_response", id: req.id, value },
      );
      return;
    }
  } catch {
    /* fall through to cancelled */
  }
  writeResponse({ type: "extension_ui_response", id: req.id, cancelled: true });
}

async function runSingleSubagent(params: {
  pluginRoot: string;
  role: SubagentRole;
  task: string;
  explicitModel?: string;
  explicitThinking?: string;
  ctx: ExtensionContext;
  signal?: AbortSignal;
  onProgress?: (outcome: SubagentOutcome) => void;
}): Promise<SubagentOutcome> {
  const { pluginRoot, role, task, ctx, signal, onProgress } = params;
  const usage: SubagentUsage = { turns: 0, input: 0, output: 0, cacheRead: 0, cacheWrite: 0, cost: 0 };

  if (signal?.aborted) {
    return { agent: role, status: "aborted", output: "", stderr: "", errorMessage: "Aborted before start", usage };
  }

  const { active, available } = toModelRefs(ctx);
  const resolved = resolveSubagentModel({
    role,
    explicitModel: params.explicitModel,
    explicitThinking: params.explicitThinking,
    activeModel: active,
    activeThinking: ctx.thinkingLevel,
    availableModels: available,
    config: readPiConfig(),
  });
  if (resolved.warning && ctx.hasUI) {
    ctx.ui.notify(resolved.warning, "warning");
  }

  let tmpDir: string | null = null;
  try {
    const promptBody = loadAgentPrompt(pluginRoot, role, resolved.supportsImages);
    const tmp = await writeTempPrompt(role, promptBody);
    tmpDir = tmp.dir;

    const cliArgs = buildSubagentArgs({
      role,
      pluginRoot,
      promptFilePath: tmp.filePath,
      modelSpec: resolved.modelSpec,
      thinking: resolved.thinking,
      task: role === "qa-mapper" ? task : undefined,
    });
    const invocation = getPiInvocation(cliArgs);
    const env = childEnv(pluginRoot, ctx.cwd, role, task);

    const messages: Message[] = [];
    let stderr = "";
    let actualModel = resolved.modelSpec;
    let stopReason: string | undefined;
    let errorMessage: string | undefined;
    let wasAborted = false;

    const snapshot = (status: SubagentOutcome["status"] = "completed"): SubagentOutcome => ({
      agent: role,
      status,
      model: actualModel,
      output: lastAssistantText(messages),
      stderr,
      errorMessage,
      usage: { ...usage },
    });

    const outcome = await new Promise<{ code: number | null; sig: NodeJS.Signals | null; spawnErr?: Error }>(
      (resolve) => {
        let settled = false;
        let exited = false;
        let killTimer: ReturnType<typeof setTimeout> | undefined;
        let uiChain = Promise.resolve();

        const proc = spawn(invocation.command, invocation.args, {
          cwd: ctx.cwd,
          env,
          shell: false,
          stdio: [role === "qa-explorer" ? "pipe" : "ignore", "pipe", "pipe"],
        });

        const finish = (res: { code: number | null; sig: NodeJS.Signals | null; spawnErr?: Error }) => {
          if (settled) return;
          settled = true;
          if (killTimer) clearTimeout(killTimer);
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
          proc.kill("SIGTERM");
          killTimer = setTimeout(() => {
            if (!exited) proc.kill("SIGKILL");
          }, 5000);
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
            uiChain = uiChain.then(() => handleRpcUiRequest(req, ctx, writeJsonLine));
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
            uiChain.finally(() => endRpcChild());
            return;
          }
          const ev = rec as unknown as JsonAgentSessionEvent;
          if (ev.type === "message_end") {
            const m = ev.message;
            if (m.role === "user" || m.role === "assistant" || m.role === "toolResult") {
              const msg = m as Message;
              messages.push(msg);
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
        proc.on("exit", () => {
          exited = true;
        });
        proc.on("error", (spawnErr) => finish({ code: null, sig: null, spawnErr }));
        proc.on("close", (code, sig) => {
          splitter.flush();
          finish({ code, sig });
        });

        if (signal) {
          if (signal.aborted) onAbort();
          else signal.addEventListener("abort", onAbort, { once: true });
        }

        if (role === "qa-explorer" && !wasAborted) {
          writeJsonLine({ id: "prompt-1", type: "prompt", message: task });
        }
      },
    );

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
  } finally {
    removeTempDir(tmpDir);
  }
}

async function mapConcurrent<T, R>(items: T[], limit: number, fn: (item: T, idx: number) => Promise<R>): Promise<R[]> {
  const out: R[] = new Array(items.length);
  let next = 0;
  const workers = Array.from({ length: Math.max(1, Math.min(limit, items.length)) }, async () => {
    while (true) {
      const idx = next++;
      if (idx >= items.length) return;
      out[idx] = await fn(items[idx], idx);
    }
  });
  await Promise.all(workers);
  return out;
}

function formatOutcome(o: SubagentOutcome): string {
  if (o.status === "completed") return o.output.trim() || "(completed with no text output)";
  const parts = [`[${o.agent} ${o.status}]`];
  if (o.errorMessage) parts.push(`Error: ${o.errorMessage}`);
  if (o.stderr.trim()) parts.push(`stderr: ${o.stderr.trim()}`);
  if (o.output.trim()) parts.push(o.output.trim());
  return parts.join("\n");
}

const TaskItemSchema = Type.Object({
  agent: StringEnum(["qa-explorer", "qa-mapper"] as const, {
    description: "Subagent to run: qa-explorer or qa-mapper",
  }),
  task: Type.String({ description: "Prompt to pass to the subagent" }),
  model: Type.Optional(Type.String({ description: "Optional provider/model override (default: config or active model)" })),
  thinking: Type.Optional(StringEnum(["off", "minimal", "low", "medium", "high", "xhigh", "max"] as const)),
});

const QaAgentParams = Type.Object({
  agent: Type.Optional(StringEnum(["qa-explorer", "qa-mapper"] as const, { description: "Subagent for single mode" })),
  task: Type.Optional(Type.String({ description: "Task prompt for single mode" })),
  tasks: Type.Optional(
    Type.Array(TaskItemSchema, {
      description: "Multiple subagent tasks (qa-mapper runs up to 10 in parallel; qa-explorer always runs sequentially)",
    }),
  ),
  model: Type.Optional(Type.String({ description: "Optional provider/model override for single mode" })),
  thinking: Type.Optional(StringEnum(["off", "minimal", "low", "medium", "high", "xhigh", "max"] as const)),
});

export function registerQaAgentTool(pi: ExtensionAPI, pluginRoot: string): void {
  pi.on("tool_result", (event) => {
    if (event.toolName !== "qa_agent") return;
    const details = event.details as SubagentToolDetails | undefined;
    if (details?.isError) return { isError: true };
  });

  pi.registerTool({
    name: "qa_agent",
    label: "QA Subagent",
    description:
      "Run qa-sdet's isolated subagents (`qa-explorer` sequentially with interactive guard confirmation forwarding, or `qa-mapper` single/parallel up to 10). Inherits the active model (including any GitHub Copilot model) unless overridden in ~/.config/qa-sdet/config.json or `model`.",
    parameters: QaAgentParams,

    async execute(_toolCallId, params, signal, onUpdate, ctx): Promise<AgentToolResult<SubagentToolDetails>> {
      const hasSingle = Boolean(params.agent && params.task);
      const hasTasks = (params.tasks?.length ?? 0) > 0;

      if (hasSingle === hasTasks) {
        return {
          content: [{ type: "text", text: "Provide either { agent, task } or { tasks: [...] }." }],
          details: { results: [], isError: true },
        };
      }

      const emit = (results: SubagentOutcome[], runningNote?: string) => {
        const text =
          runningNote ||
          results.map((r, i) => (results.length > 1 ? `--- ${r.agent} #${i + 1} (${r.status}) ---\n${formatOutcome(r)}` : formatOutcome(r))).join("\n\n");
        onUpdate?.({
          content: [{ type: "text", text }],
          details: { results, isError: results.some((r) => r.status !== "completed") },
        });
      };

      if (hasSingle && params.agent && params.task) {
        const role = params.agent as SubagentRole;
        const result = await runSingleSubagent({
          pluginRoot,
          role,
          task: params.task,
          explicitModel: params.model,
          explicitThinking: params.thinking,
          ctx,
          signal,
          onProgress: (partial) =>
            emit([partial], `${role} running (${partial.usage.turns} turn${partial.usage.turns === 1 ? "" : "s"}, ${partial.model ?? "default"})...`),
        });
        return {
          content: [{ type: "text", text: truncateText(formatOutcome(result)) }],
          details: { results: [result], isError: result.status !== "completed" },
        };
      }

      const items = params.tasks ?? [];
      const hasExplorer = items.some((t) => t.agent === "qa-explorer");
      const concurrency = hasExplorer ? 1 : MAX_MAPPER_CONCURRENCY;
      const live: SubagentOutcome[] = items.map((t) => ({
        agent: t.agent as SubagentRole,
        status: "completed",
        output: "(pending)",
        stderr: "",
        usage: { turns: 0, input: 0, output: 0, cacheRead: 0, cacheWrite: 0, cost: 0 },
      }));

      const results = await mapConcurrent(items, concurrency, async (item, idx) => {
        const res = await runSingleSubagent({
          pluginRoot,
          role: item.agent as SubagentRole,
          task: item.task,
          explicitModel: item.model,
          explicitThinking: item.thinking,
          ctx,
          signal,
          onProgress: (partial) => {
            live[idx] = partial;
            const summary = live.map((r, i) => `#${i + 1} ${r.agent}: ${r.usage.turns}t`).join(" | ");
            emit([...live], `Running ${items.length} subagents (${summary})...`);
          },
        });
        live[idx] = res;
        return res;
      });

      const body = results
        .map((r, i) => `=== ${r.agent} #${i + 1} (${r.status}${r.model ? `, ${r.model}` : ""}) ===\n${truncateText(formatOutcome(r), PER_TASK_OUTPUT_CAP)}`)
        .join("\n\n");
      return {
        content: [{ type: "text", text: body }],
        details: { results, isError: results.some((r) => r.status !== "completed") },
      };
    },
  });
}
