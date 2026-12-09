// Pi's event handlers (tool_call, tool_result, agent_before_settle) and the subagent identity they act for, with no
// import from Pi's packages: CI loads this file with no npm dependency installed. pi/index.ts registers them.
import crypto from "node:crypto";

import {
  createUsageAccumulator,
  normalizeToolCall,
  parsePromptField,
  patchSkillRead,
  resultHasErrorBanner,
  resultPageUrl,
  resultTextBytes,
  runDenied,
  runIngestPending,
  runPostToolUse,
  runPreToolUse,
  shouldRunPostToolUse,
  type NormalizedHookInput,
  type PreToolDecision,
  type SubagentRole,
  type UiContext,
} from "./bridge.ts";

/** Who this Pi process runs as: the main session, or a QA subagent qa_agent started (pi/subagent.ts). */
export interface SubagentIdentity {
  isSubagent: boolean;
  agentType: string; // the agent's role (qa-explorer, qa-mapper), "" in the main session
  agentId: string;
  brief: string; // an explorer's brief path from its task's `brief=` line, else ""
  out: string; // any other agent's output path from its task's `out=` line, else ""
  effort?: string; // the thinking level qa_agent started it at
}

/** The six QA_SDET_* variables that carry a subagent's identity into its process: their one writer. */
export function subagentEnv(params: {
  role: SubagentRole;
  task: string;
  effort?: string;
  agentId?: string;
}): Record<string, string> {
  const env: Record<string, string> = {
    QA_SDET_SUBAGENT_EFFORT: params.effort ?? "", // its agent_usage event says the effort it ran at
    QA_SDET_SUBAGENT: "1",
    QA_SDET_AGENT_TYPE: params.role,
    QA_SDET_AGENT_ID: params.agentId ?? crypto.randomUUID(),
  };
  if (params.role === "qa-explorer") {
    const brief = parsePromptField(params.task, "brief");
    if (brief) env.QA_SDET_BRIEF = brief;
  } else {
    const out = parsePromptField(params.task, "out");
    if (out) env.QA_SDET_MAPPER_OUT = out;
  }
  return env;
}

/** The identity subagentEnv wrote, read back in the subagent's process: their one reader. */
export function readSubagentIdentity(env: NodeJS.ProcessEnv = process.env): SubagentIdentity {
  return {
    isSubagent: env.QA_SDET_SUBAGENT === "1",
    agentType: env.QA_SDET_AGENT_TYPE || "",
    agentId: env.QA_SDET_AGENT_ID || "",
    brief: env.QA_SDET_BRIEF || "",
    out: env.QA_SDET_MAPPER_OUT || "",
    effort: env.QA_SDET_SUBAGENT_EFFORT || undefined,
  };
}

/** The part of Pi's ExtensionContext the handlers read: the cwd, and for tool_call the confirm UI. */
export type HandlerContext = UiContext & { cwd: string };

type Content = { type: string; text?: string };

export interface ToolCallLike {
  toolName: string;
  toolCallId?: string;
  input?: unknown;
}

export interface ToolResultLike<C extends Content> {
  toolName: string;
  toolCallId?: string;
  input?: unknown;
  content: C[];
  isError?: boolean;
}

export interface SettleLike<E> {
  outcome: string;
  entries: E[];
}

export interface PiHandlers {
  /** before_agent_start: a new run, so the stop check may bounce once again and usage counts from zero. */
  agentStart(): void;
  /** message_end: an assistant message's token usage, for the stop hook's agent_usage. */
  messageEnd(message: unknown): void;
  /** tool_call: the guard's decision, as Pi carries it out. */
  toolCall(event: ToolCallLike, ctx: HandlerContext): Promise<{ block: true; reason: string } | undefined>;
  /** tool_result: a SKILL.md read patched, or posttooluse.py's note appended. */
  toolResult<C extends Content>(
    event: ToolResultLike<C>,
    ctx: { cwd: string },
  ): Promise<{ content: (C | { type: "text"; text: string })[] } | undefined>;
  /** agent_before_settle: a QA subagent's stop hook (`qa-mem ingest`), and its bounce. */
  beforeSettle<E>(
    event: SettleLike<E>,
    ctx: { cwd: string },
  ): Promise<{ entries: (E | Record<string, unknown>)[]; continue: true } | undefined>;
}

/** What Pi does with the guard's decision. Claude Code's own permission check decides what the guard leaves undecided
 * (a subshell, a heredoc, a curl); Pi has none, so an undecided subagent call (a read too) is refused (#38, ADR 0017),
 * and the main session's runs at once. A hold stays a confirmation. */
function guardAction(decision: PreToolDecision, isSubagent: boolean): "block" | "confirm" | "allow" {
  if (decision.decision === "deny") return "block";
  if (decision.decision === "ask") return "confirm";
  if (decision.decision === "undecided" && isSubagent) return "block";
  return "allow";
}

/** Why Pi blocks or confirms a call: the guard's reason, or for a call it left undecided, that it can't check it. */
function guardHint(decision: PreToolDecision, toolName: string, agentType: string): string {
  if (decision.reason) return decision.reason;
  if (decision.decision === "ask") return "qa-sdet guard asks before this call";
  if (decision.decision !== "undecided") return "Blocked by qa-sdet guard";
  return (
    `qa-sdet guard can't check this ${agentType || "subagent"} ${toolName} call, and Pi has no permission check of ` +
    "its own: write it as plain commands the guard reads (references/run-setup.md, Quoting)"
  );
}

function summarizeToolInput(toolName: string, input: Record<string, unknown>): string {
  if (toolName === "bash" && typeof input.command === "string") {
    return input.command.length > 200 ? `${input.command.slice(0, 200)}...` : input.command;
  }
  const p = input.path ?? input.file_path;
  if (typeof p === "string") return p;
  return JSON.stringify(input).slice(0, 200);
}

function extractResultText(content: Array<{ type: string; text?: string }>): string {
  return content
    .filter((c) => c.type === "text" && typeof c.text === "string")
    .map((c) => c.text)
    .join("\n");
}

/** The PostToolUse hook's input for a Pi tool result: a failed one is PostToolUseFailure with what it printed as its
 * error (posttooluse.py logs a QA agent's failed bash, write or edit as tool_fail). A bash result carries its size
 * (`responseBytes`, resultTextBytes) as response_bytes: the call trace's rb for a browser call, never the text. */
function postToolHookInput(params: {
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

/** Claude Code's SubagentStop: a QA subagent that settles runs it; the main session has no Stop hook (its runs are saved
 * by teardown, a plan.json as it is written), so a main-session turn starts no Python. */
function runsStopHook(isSubagent: boolean, outcome: string): boolean {
  return isSubagent && outcome !== "aborted";
}

/** What agent_before_settle returns after `qa-mem ingest`: the stop check's message (exit 2) sends the agent back for
 * one more turn, once per run; otherwise nothing. */
function stopBounce<E>(
  res: { code: number; stderr: string },
  bouncedThisRun: boolean,
  entries: E[],
): { entries: (E | Record<string, unknown>)[]; continue: true } | undefined {
  const msg = res.stderr.trim();
  if (res.code !== 2 || bouncedThisRun || !msg) return undefined;
  const bounce = { type: "custom_message", customType: "qa-sdet-stop-bounce", content: msg, display: false };
  return { entries: [...entries, bounce], continue: true };
}

/** The handlers of one Pi process, acting for `identity`; `env` is what the hooks they start inherit. */
export function createHandlers(params: {
  pluginRoot: string;
  identity: SubagentIdentity;
  env?: NodeJS.ProcessEnv;
}): PiHandlers {
  const { pluginRoot, identity } = params;
  const env = params.env ?? process.env;
  const { isSubagent, agentType } = identity;
  const usageAcc = createUsageAccumulator(identity.effort);
  let bouncedThisRun = false;

  return {
    agentStart() {
      bouncedThisRun = false;
      usageAcc.reset();
    },

    messageEnd(message) {
      const msg = message as {
        role?: string;
        provider?: string;
        model?: string;
        usage?: { input?: number; output?: number; cacheRead?: number; cacheWrite?: number };
      };
      if (msg?.role === "assistant" && msg.usage) {
        usageAcc.record(msg);
      }
    },

    async toolCall(event, ctx) {
      if (event.toolName === "qa_agent" || event.toolName === "qa_ask") return undefined;
      const input = (event.input ?? {}) as Record<string, unknown>;
      const normalized = normalizeToolCall({
        hookEventName: "PreToolUse",
        toolName: event.toolName,
        input,
        toolCallId: event.toolCallId,
        cwd: ctx.cwd,
        agentType,
      });
      const decision = await runPreToolUse(pluginRoot, normalized, env);
      const action = guardAction(decision, isSubagent);
      const reason = guardHint(decision, event.toolName, agentType);
      if (action === "block") {
        if (decision.decision === "undecided") await runDenied(pluginRoot, { ...normalized, reason }, env); // the guard logs its own
        return { block: true, reason };
      }
      if (action === "confirm") {
        if (!ctx.hasUI) {
          await runDenied(pluginRoot, { ...normalized, reason: `${reason} (no interactive UI)` }, env);
          return { block: true, reason: `${reason} (confirmation required; no interactive UI)` };
        }
        const detail = summarizeToolInput(event.toolName, input);
        const ok = await ctx.ui.confirm("qa-sdet guard confirmation", `${reason}\n\n${event.toolName}: ${detail}`);
        if (!ok) {
          await runDenied(pluginRoot, { ...normalized, reason: `${reason} (declined by user in Pi)` }, env);
          return { block: true, reason: `${reason} (declined by user)` };
        }
      }
      return undefined;
    },

    async toolResult(event, ctx) {
      const input = (event.input ?? {}) as Record<string, unknown>;

      // Natural-language skill invocation fallback: resolve Claude placeholders when Pi reads SKILL.md directly.
      if (!isSubagent && event.toolName === "read" && !event.isError) {
        const rawPath = typeof input.path === "string" ? input.path : "";
        const patched = rawPath ? patchSkillRead(pluginRoot, rawPath, ctx.cwd, event.content) : null;
        if (patched) return { content: patched };
      }

      const what = { toolName: event.toolName, input, isError: Boolean(event.isError) };
      if (!shouldRunPostToolUse(what, ctx.cwd, isSubagent, env)) return undefined; // nothing for posttooluse.py: no Python

      const normalized = postToolHookInput({
        toolName: event.toolName,
        input,
        toolCallId: event.toolCallId,
        cwd: ctx.cwd,
        agentType,
        isError: Boolean(event.isError), // a failed bash, write or edit: posttooluse.py logs a QA agent's as tool_fail
        errorText: event.isError ? extractResultText(event.content) : "",
        // a subagent's bash result: its size for the call trace (posttooluse.py's rb), never its text
        responseBytes: isSubagent && event.toolName === "bash" ? resultTextBytes(event.content) : undefined,
        // Claude Code's hook reads the text for `### Error`; Pi's gets only whether it is there
        hasErrorBanner:
          isSubagent && event.toolName === "bash" && !event.isError ? resultHasErrorBanner(event.content) : undefined,
        // the page the call ended on, for the locators it used: that URL alone
        pageUrl: isSubagent && event.toolName === "bash" && !event.isError ? resultPageUrl(event.content) : undefined,
      });
      const note = await runPostToolUse(pluginRoot, normalized, env);
      if (!note) return undefined;
      return {
        content: [...event.content, { type: "text" as const, text: `\n\n${note}` }],
      };
    },

    async beforeSettle(event, ctx) {
      if (!runsStopHook(isSubagent, event.outcome)) return undefined;

      const res = await runIngestPending(
        pluginRoot,
        {
          cwd: ctx.cwd,
          hookEventName: "SubagentStop",
          agentType,
          agentId: identity.agentId,
          stopHookActive: bouncedThisRun,
          brief: identity.brief || undefined,
          out: identity.out || undefined,
          usage: usageAcc.summary(),
        },
        env,
      );

      const bounce = stopBounce(res, bouncedThisRun, event.entries);
      if (bounce) bouncedThisRun = true;
      return bounce;
    },
  };
}
