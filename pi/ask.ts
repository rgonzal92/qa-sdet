import type { ExtensionAPI, ExtensionContext } from "@earendil-works/pi-coding-agent";
import { Key, matchesKey, truncateToWidth } from "@earendil-works/pi-tui";
import { Type } from "typebox";

const OptionSchema = Type.Object({
  label: Type.String({ description: "Short option label shown to the user" }),
  description: Type.Optional(Type.String({ description: "Optional explanation for this option" })),
});

const QaAskParams = Type.Object({
  question: Type.String({ description: "Question or approval prompt for the user" }),
  options: Type.Array(OptionSchema, { description: "Choices to present" }),
  multiSelect: Type.Optional(
    Type.Boolean({ description: "Allow selecting zero or more options (e.g. may_change approvals). Default: false." }),
  ),
});

interface QaAskOption {
  label: string;
  description?: string;
}

async function runMultiSelectTui(
  ctx: ExtensionContext,
  question: string,
  options: QaAskOption[],
): Promise<string[] | null> {
  return ctx.ui.custom<string[] | null>((tui, theme, _kb, done) => {
    let cursor = 0;
    const selected = new Set<number>();

    function render(width: number): string[] {
      const lines: string[] = [];
      const add = (s: string) => lines.push(truncateToWidth(s, width));
      add(theme.fg("accent", "─".repeat(Math.max(10, Math.min(width, 80)))));
      add(theme.fg("text", ` ${question}`));
      add(theme.fg("dim", " Space: toggle · a: all/none · Enter: confirm · Esc: cancel (none)"));
      add("");
      for (let i = 0; i < options.length; i++) {
        const opt = options[i];
        const mark = selected.has(i) ? "[x]" : "[ ]";
        const prefix = i === cursor ? theme.fg("accent", "> ") : "  ";
        const labelText = i === cursor ? theme.fg("accent", `${mark} ${opt.label}`) : theme.fg("text", `${mark} ${opt.label}`);
        add(`${prefix}${labelText}`);
        if (opt.description) {
          add(`      ${theme.fg("muted", opt.description)}`);
        }
      }
      add("");
      add(theme.fg("dim", ` Selected: ${selected.size} of ${options.length}`));
      add(theme.fg("accent", "─".repeat(Math.max(10, Math.min(width, 80)))));
      return lines;
    }

    function handleInput(data: string): void {
      if (matchesKey(data, Key.up) || data === "k") {
        cursor = (cursor - 1 + options.length) % options.length;
        tui.requestRender();
        return;
      }
      if (matchesKey(data, Key.down) || data === "j") {
        cursor = (cursor + 1) % options.length;
        tui.requestRender();
        return;
      }
      if (data === " ") {
        if (selected.has(cursor)) selected.delete(cursor);
        else selected.add(cursor);
        tui.requestRender();
        return;
      }
      if (data === "a" || data === "A") {
        if (selected.size === options.length) selected.clear();
        else for (let i = 0; i < options.length; i++) selected.add(i);
        tui.requestRender();
        return;
      }
      if (matchesKey(data, Key.enter)) {
        const picked = options.filter((_, idx) => selected.has(idx)).map((o) => o.label);
        done(picked);
        return;
      }
      if (matchesKey(data, Key.escape)) {
        done(null);
      }
    }

    return {
      render,
      invalidate() {},
      handleInput,
    };
  });
}

export function registerQaAskTool(pi: ExtensionAPI): void {
  pi.registerTool({
    name: "qa_ask",
    label: "QA Ask",
    description:
      "Ask the user a single-select or multi-select question (replaces AskUserQuestion for qa-sdet workflows such as may_change approvals).",
    parameters: QaAskParams,
    executionMode: "sequential",

    async execute(_toolCallId, params, _signal, _onUpdate, ctx) {
      const options = params.options ?? [];
      if (options.length === 0) {
        return {
          content: [{ type: "text", text: "No options provided." }],
          details: { question: params.question, selected: [] as string[], cancelled: true },
        };
      }

      if (!ctx.hasUI) {
        return {
          content: [
            {
              type: "text",
              text: "Interactive UI is unavailable (non-interactive mode). Ask the user in plain text or treat unapproved changes as [].",
            },
          ],
          details: { question: params.question, selected: [] as string[], cancelled: true },
        };
      }

      if (params.multiSelect) {
        let picked: string[] | null;
        if (ctx.mode === "tui") {
          picked = await runMultiSelectTui(ctx, params.question, options);
        } else {
          const accepted: string[] = [];
          for (const opt of options) {
            const msg = opt.description ? `${opt.label}\n${opt.description}` : opt.label;
            if (await ctx.ui.confirm(params.question, msg)) accepted.push(opt.label);
          }
          picked = accepted;
        }
        if (picked === null) {
          return {
            content: [{ type: "text", text: "User cancelled selection (selected: none)." }],
            details: { question: params.question, selected: [] as string[], cancelled: true },
          };
        }
        const text =
          picked.length > 0
            ? `User selected (${picked.length}):\n${picked.map((x) => `- ${x}`).join("\n")}`
            : "User selected none ([]).";
        return {
          content: [{ type: "text", text }],
          details: { question: params.question, selected: picked, cancelled: false },
        };
      }

      const OTHER = "Other (type custom answer)...";
      const display = options.map((o) => (o.description ? `${o.label} — ${o.description}` : o.label));
      const choice = await ctx.ui.select(params.question, [...display, OTHER]);
      if (choice === undefined) {
        return {
          content: [{ type: "text", text: "User cancelled selection." }],
          details: { question: params.question, selected: [] as string[], cancelled: true },
        };
      }
      if (choice === OTHER) {
        const typed = await ctx.ui.input(params.question, "Type your answer...");
        if (!typed || !typed.trim()) {
          return {
            content: [{ type: "text", text: "User cancelled custom answer." }],
            details: { question: params.question, selected: [] as string[], cancelled: true },
          };
        }
        return {
          content: [{ type: "text", text: `User answered: ${typed.trim()}` }],
          details: { question: params.question, selected: [typed.trim()], cancelled: false },
        };
      }
      const idx = display.indexOf(choice);
      const label = idx >= 0 ? options[idx].label : choice;
      return {
        content: [{ type: "text", text: `User selected: ${label}` }],
        details: { question: params.question, selected: [label], cancelled: false },
      };
    },
  });
}
