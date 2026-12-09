import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";
import type { ExtensionAPI } from "@earendil-works/pi-coding-agent";

import { registerQaAskTool } from "./ask.ts";
import {
  SKILL_NAMES,
  expandSkill,
  parseSlashAlias,
  prependBinToPath,
  readPiConfig,
  shouldSetCopilotAgentInitiator,
  stripFrontmatterText,
} from "./bridge.ts";
import { createHandlers, readSubagentIdentity } from "./handlers.ts";
import { registerQaAgentTool } from "./subagent.ts";

const PLUGIN_ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..");
const SKILLS_ROOT = path.join(PLUGIN_ROOT, "skills");

export default function qaSdetExtension(pi: ExtensionAPI): void {
  process.env.PATH = prependBinToPath(PLUGIN_ROOT, process.env.PATH);
  process.env.QA_SDET_HOST = "pi";

  const identity = readSubagentIdentity(); // the QA_SDET_* variables qa_agent started it with, if it did
  const { isSubagent } = identity;
  const handlers = createHandlers({ pluginRoot: PLUGIN_ROOT, identity });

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
    handlers.agentStart();
    if (!isSubagent) {
      event.systemPromptOptions.sections["qa-sdet-pi"] = [
        "qa-sdet is running in Pi (`qa-mem` is on PATH).",
        "- Use `/qa-*` (or `/skill:qa-*` / `/qa-sdet:qa-*`) workflows; when invoking subagents from qa-sdet skills or references, call `qa_agent` (`qa-explorer` sequentially, `qa-mapper` up to 10 in parallel) instead of Claude's `Agent` tool.",
        "- For structured single/multi-select prompts (such as run approvals: `approvals` / `may_change`), call `qa_ask` instead of `AskUserQuestion`.",
      ].join("\n");
    }
  });

  pi.on("message_end", (event) => handlers.messageEnd(event.message));

  pi.on("tool_call", (event, ctx) => handlers.toolCall(event, ctx));

  pi.on("tool_result", (event, ctx) => handlers.toolResult(event, ctx));

  pi.on("agent_before_settle", async (event, ctx) => {
    const bounce = await handlers.beforeSettle(event, ctx);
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
