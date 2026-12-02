import crypto from "node:crypto";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import { fileURLToPath } from "node:url";
import type { ExtensionAPI } from "@earendil-works/pi-coding-agent";

import { registerQaAskTool } from "./ask.ts";
import {
  SKILL_NAMES,
  createUsageAccumulator,
  expandSkill,
  guardAction,
  normalizeToolCall,
  parseSlashAlias,
  prependBinToPath,
  readPiConfig,
  rewriteSkillText,
  runDenied,
  runIngestPending,
  runPostToolUse,
  runPreToolUse,
  shouldSetCopilotAgentInitiator,
  stripFrontmatterText,
  type SkillName,
} from "./bridge.ts";
import { registerQaAgentTool } from "./subagent.ts";

const PLUGIN_ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..");
const SKILLS_ROOT = path.join(PLUGIN_ROOT, "skills");
const POST_HOOK_TOOLS = new Set(["bash", "write", "edit"]);

function projectHasQaState(cwd: string): boolean {
  if (fs.existsSync(path.join(cwd, "qa-out"))) return true;
  try {
    const rawProjects = process.env.QA_SDET_PROJECTS || "";
    const homeDir = process.env.HOME || os.homedir();
    const expanded = rawProjects.startsWith("~/") ? path.join(homeDir, rawProjects.slice(2)) : rawProjects;
    const projectsRoot = path.isAbsolute(expanded)
      ? expanded
      : path.join(homeDir, ".local", "share", "qa-sdet-projects");
    const realCwd = fs.existsSync(cwd) ? fs.realpathSync(cwd) : path.resolve(cwd);
    const base = path.basename(realCwd).replace(/[^A-Za-z0-9._-]/g, "").slice(0, 40) || "root";
    const hash = crypto.createHash("sha256").update(Buffer.from(realCwd, "utf8")).digest("hex").slice(0, 8);
    return fs.existsSync(path.join(projectsRoot, `${base}-${hash}`));
  } catch {
    return false;
  }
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

function matchSkillReadPath(filePath: string, cwd: string): SkillName | null {
  try {
    const resolved = path.resolve(cwd, filePath);
    const rel = path.relative(SKILLS_ROOT, resolved);
    const parts = rel.split(path.sep);
    if (parts.length === 2 && parts[1] === "SKILL.md" && (SKILL_NAMES as readonly string[]).includes(parts[0])) {
      return parts[0] as SkillName;
    }
  } catch {
    /* ignore */
  }
  return null;
}

export default function qaSdetExtension(pi: ExtensionAPI): void {
  process.env.PATH = prependBinToPath(PLUGIN_ROOT, process.env.PATH);
  process.env.QA_SDET_HOST = "pi";

  const isSubagent = process.env.QA_SDET_SUBAGENT === "1";
  const agentType = process.env.QA_SDET_AGENT_TYPE || "";
  const agentId = process.env.QA_SDET_AGENT_ID || "";
  const subagentBrief = process.env.QA_SDET_BRIEF || "";
  const subagentOut = process.env.QA_SDET_MAPPER_OUT || "";

  const usageAcc = createUsageAccumulator();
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
        "- For structured single/multi-select prompts (such as `may_change` approvals), call `qa_ask` instead of `AskUserQuestion`.",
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
    if (action === "block") {
      return { block: true, reason: decision.reason || "Blocked by qa-sdet guard" };
    }
    if (action === "confirm") {
      const reason =
        decision.reason || `qa-sdet guard could not check this ${agentType || "subagent"} ${event.toolName} call`;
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
      const skillName = rawPath ? matchSkillReadPath(rawPath, ctx.cwd) : null;
      if (skillName) {
        const skillDir = path.join(SKILLS_ROOT, skillName);
        const patched = event.content.map((block) =>
          block.type === "text" && typeof block.text === "string"
            ? {
                ...block,
                text: rewriteSkillText({
                  skillName,
                  skillDir,
                  cwd: ctx.cwd,
                  body: block.text,
                  includeHostHeader: true,
                }),
              }
            : block,
        );
        return { content: patched };
      }
    }

    if (!POST_HOOK_TOOLS.has(event.toolName)) return undefined;
    if (!isSubagent && !projectHasQaState(ctx.cwd)) return undefined;

    const failedBash = event.toolName === "bash" && event.isError;
    const normalized = normalizeToolCall({
      hookEventName: failedBash ? "PostToolUseFailure" : "PostToolUse",
      toolName: event.toolName,
      input,
      toolCallId: event.toolCallId,
      cwd: ctx.cwd,
      agentType,
      error: failedBash ? extractResultText(event.content as Array<{ type: string; text?: string }>) : undefined,
    });
    const note = await runPostToolUse(PLUGIN_ROOT, normalized);
    if (!note) return undefined;
    return {
      content: [...event.content, { type: "text" as const, text: `\n\n${note}` }],
    };
  });

  pi.on("agent_before_settle", async (event, ctx) => {
    if (event.outcome === "aborted") return undefined;
    if (!isSubagent && !projectHasQaState(ctx.cwd)) return undefined;

    const res = await runIngestPending(PLUGIN_ROOT, {
      cwd: ctx.cwd,
      hookEventName: isSubagent ? "SubagentStop" : "Stop",
      agentType: isSubagent ? agentType : undefined,
      agentId: isSubagent ? agentId : undefined,
      stopHookActive: bouncedThisRun,
      brief: subagentBrief || undefined,
      out: subagentOut || undefined,
      usage: isSubagent ? usageAcc.summary() : undefined,
    });

    if (res.code === 2 && !bouncedThisRun && res.stderr.trim()) {
      bouncedThisRun = true;
      return {
        entries: [
          ...event.entries,
          {
            type: "custom_message",
            customType: "qa-sdet-stop-bounce",
            content: res.stderr.trim(),
            display: false,
          },
        ],
        continue: true,
      };
    }
    return undefined;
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
