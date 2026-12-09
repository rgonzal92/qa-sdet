import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";
import type { ExtensionAPI } from "@earendil-works/pi-coding-agent";

import { registerQaAskTool } from "./ask.ts";
import {
  SKILL_NAMES,
  createUsageAccumulator,
  expandSkill,
  guardAction,
  guardHint,
  normalizeToolCall,
  parseSlashAlias,
  patchSkillRead,
  postToolHookInput,
  prependBinToPath,
  readPiConfig,
  resultHasErrorBanner,
  resultPageUrl,
  resultTextBytes,
  runDenied,
  runIngestPending,
  runPostToolUse,
  runPreToolUse,
  runsStopHook,
  shouldRunPostToolUse,
  shouldSetCopilotAgentInitiator,
  stopBounce,
  stripFrontmatterText,
} from "./bridge.ts";
import { registerQaAgentTool } from "./subagent.ts";

const PLUGIN_ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..");
const SKILLS_ROOT = path.join(PLUGIN_ROOT, "skills");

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

export default function qaSdetExtension(pi: ExtensionAPI): void {
  process.env.PATH = prependBinToPath(PLUGIN_ROOT, process.env.PATH);
  process.env.QA_SDET_HOST = "pi";

  const isSubagent = process.env.QA_SDET_SUBAGENT === "1";
  const agentType = process.env.QA_SDET_AGENT_TYPE || "";
  const agentId = process.env.QA_SDET_AGENT_ID || "";
  const subagentBrief = process.env.QA_SDET_BRIEF || "";
  const subagentOut = process.env.QA_SDET_MAPPER_OUT || "";

  const usageAcc = createUsageAccumulator(process.env.QA_SDET_SUBAGENT_EFFORT || undefined); // the effort qa_agent started it at
  let bouncedThisRun = false;

  pi.on("session_start", () => {
    process.env.PATH = prependBinToPath(PLUGIN_ROOT, process.env.PATH);
    process.env.QA_SDET_HOST = "pi";
  });

  if (isSubagent) {
    pi.on("before_provider_headers", (event, ctx) => {
      if (
        shouldSetCopilotAgentInitiator({
          isSubagent: true,
          provider: ctx.model?.provider,
          config: readPiConfig(),
        })
      ) {
        event.headers["X-Initiator"] = "agent";
      }
    });
  }

  pi.on("before_agent_start", (event) => {
    bouncedThisRun = false;
    usageAcc.reset();
    if (!isSubagent) {
      event.systemPromptOptions.sections["qa-sdet-pi"] = [
        "qa-sdet is running in Pi (`qa-mem` is on PATH).",
        "- Use `/qa-*` (or `/skill:qa-*` / `/qa-sdet:qa-*`) workflows; when invoking subagents from qa-sdet skills or references, call `qa_agent` (`qa-explorer` sequentially, `qa-mapper` up to 10 in parallel) instead of Claude's `Agent` tool.",
        "- For structured single/multi-select prompts (such as run approvals: `approvals` / `may_change`), call `qa_ask` instead of `AskUserQuestion`.",
      ].join("\n");
    }
  });

  pi.on("message_end", (event) => {
    const msg = event.message as {
      role?: string;
      provider?: string;
      model?: string;
      usage?: { input?: number; output?: number; cacheRead?: number; cacheWrite?: number };
    };
    if (msg?.role === "assistant" && msg.usage) {
      usageAcc.record(msg);
    }
  });

  pi.on("tool_call", async (event, ctx) => {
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
    const decision = await runPreToolUse(PLUGIN_ROOT, normalized);
    const action = guardAction(decision, event.toolName, isSubagent);
    const reason = guardHint(decision, event.toolName, agentType);
    if (action === "block") {
      if (decision.decision === "undecided") await runDenied(PLUGIN_ROOT, { ...normalized, reason }); // the guard logs its own
      return { block: true, reason };
    }
    if (action === "confirm") {
      if (!ctx.hasUI) {
        await runDenied(PLUGIN_ROOT, { ...normalized, reason: `${reason} (no interactive UI)` });
        return { block: true, reason: `${reason} (confirmation required; no interactive UI)` };
      }
      const detail = summarizeToolInput(event.toolName, input);
      const ok = await ctx.ui.confirm("qa-sdet guard confirmation", `${reason}\n\n${event.toolName}: ${detail}`);
      if (!ok) {
        await runDenied(PLUGIN_ROOT, { ...normalized, reason: `${reason} (declined by user in Pi)` });
        return { block: true, reason: `${reason} (declined by user)` };
      }
    }
    return undefined;
  });

  pi.on("tool_result", async (event, ctx) => {
    const input = (event.input ?? {}) as Record<string, unknown>;

    // Natural-language skill invocation fallback: resolve Claude placeholders when Pi reads SKILL.md directly.
    if (!isSubagent && event.toolName === "read" && !event.isError) {
      const rawPath = typeof input.path === "string" ? input.path : "";
      const patched = rawPath ? patchSkillRead(PLUGIN_ROOT, rawPath, ctx.cwd, event.content) : null;
      if (patched) return { content: patched };
    }

    const what = { toolName: event.toolName, input, isError: Boolean(event.isError) };
    if (!shouldRunPostToolUse(what, ctx.cwd, isSubagent)) return undefined; // nothing for posttooluse.py: no Python

    const normalized = postToolHookInput({
      toolName: event.toolName,
      input,
      toolCallId: event.toolCallId,
      cwd: ctx.cwd,
      agentType,
      isError: Boolean(event.isError), // a failed bash, write or edit: posttooluse.py logs a QA agent's as tool_fail
      errorText: event.isError ? extractResultText(event.content as Array<{ type: string; text?: string }>) : "",
      // a subagent's bash result: its size for the call trace (posttooluse.py's rb), never its text
      responseBytes:
        isSubagent && event.toolName === "bash"
          ? resultTextBytes(event.content as Array<{ type: string; text?: string }>)
          : undefined,
      // Claude Code's hook reads the text for `### Error`; Pi's gets only whether it is there
      hasErrorBanner:
        isSubagent && event.toolName === "bash" && !event.isError
          ? resultHasErrorBanner(event.content as Array<{ type: string; text?: string }>)
          : undefined,
      // the page the call ended on, for the locators it used: that URL alone
      pageUrl:
        isSubagent && event.toolName === "bash" && !event.isError
          ? resultPageUrl(event.content as Array<{ type: string; text?: string }>)
          : undefined,
    });
    const note = await runPostToolUse(PLUGIN_ROOT, normalized);
    if (!note) return undefined;
    return {
      content: [...event.content, { type: "text" as const, text: `\n\n${note}` }],
    };
  });

  pi.on("agent_before_settle", async (event, ctx) => {
    if (!runsStopHook(isSubagent, event.outcome)) return undefined;

    const res = await runIngestPending(PLUGIN_ROOT, {
      cwd: ctx.cwd,
      hookEventName: "SubagentStop",
      agentType,
      agentId,
      stopHookActive: bouncedThisRun,
      brief: subagentBrief || undefined,
      out: subagentOut || undefined,
      usage: usageAcc.summary(),
    });

    const bounce = stopBounce(res, bouncedThisRun, event.entries);
    if (bounce) bouncedThisRun = true;
    return bounce as typeof bounce & { entries: typeof event.entries };
  });

  if (isSubagent) return;

  // Main-session slash commands (/qa-*) and aliases (/skill:qa-*, /qa-sdet:qa-*)
  for (const skillName of SKILL_NAMES) {
    let description = `Run qa-sdet ${skillName}`;
    try {
      const { frontmatter } = stripFrontmatterText(
        fs.readFileSync(path.join(SKILLS_ROOT, skillName, "SKILL.md"), "utf8"),
      );
      if (frontmatter.description) description = frontmatter.description;
    } catch {
      /* fallback description */
    }

    pi.registerCommand(skillName, {
      description,
      handler: async (args, ctx) => {
        const expanded = expandSkill(PLUGIN_ROOT, skillName, args.trim(), ctx.cwd);
        if (ctx.isIdle()) {
          pi.sendUserMessage(expanded);
        } else {
          pi.sendUserMessage(expanded, { deliverAs: "followUp" });
        }
      },
    });
  }

  pi.on("input", (event, ctx) => {
    if (event.source === "extension") return { action: "continue" };
    const alias = parseSlashAlias(event.text);
    if (!alias) return { action: "continue" };
    const expanded = expandSkill(PLUGIN_ROOT, alias.skill, alias.args, ctx.cwd);
    return { action: "transform", text: expanded };
  });

  registerQaAgentTool(pi, PLUGIN_ROOT);
  registerQaAskTool(pi);
}
