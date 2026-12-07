---
name: qa-memory
description: Query the QA app memory (pages, facts, locators, coverage, traces, known bugs) or mark a bug filed or fixed. Use when asked what qa-sdet knows about a page, which pages need exploring, whether a bug is known, to inspect traces, mark a bug filed/fixed, or set the current build after a deploy. Source mapping is qa-init.
argument-hint: doctor | agents | browsers | card <route|name> [--focus '<terms>'] | gaps [--changed] [--top N] [--json] | blindspots [route] [--json] | locators <route|name> | search <terms> | traces [route] [--json] | bugs [STATUS|ALL] | hash <route> <symptom> | bug-status <hash> <STATUS> [JIRA-KEY] | bug-sync [--jql] | stale <build> | history [route] [--builds N] [--json] | hotspots [--top N] [--json] | bug-match <route> <symptom> [--endpoint '<METHOD /path>'] | patterns [--min-pages N] [--json] | signals [route] [--status ACTIVE|IGNORED|ALL] | signals ignore <id> | signals unignore <id> | questions [open|resolved|all] | answer <id> <answer> [--tenant <name>] | remember <route|*> <kind> <text> [--build-scoped] [--tenant <name>] | forget fact <id> | forget question <id> | forget trace <id> | forget page <route> [--force] | forget findings | where
---

Run `qa-mem <command> '<arg>' ...` for: $ARGUMENTS, and show the output as-is. No arguments: run `bugs` and `where`.

- Single-quote every argument, writing each `'` as `'\''` (ticket terms can hold `'`).
- Check flags with `qa-mem <command> --help` (`--focus`, `--changed`, `--top`, `--json`, `--builds`, `--endpoint`, `--min-pages`, `--status`); `qa-mem` lists all commands. Details: ${CLAUDE_SKILL_DIR}/../../docs/GUIDE.md, section 7.
- Writes, only when the user asks: `bug-status <hash> FILED|FIXED|INVALID|OPEN [JIRA-KEY]` (with the key, `bug-sync` marks it FIXED once Jira resolves it, and FILED again once Jira reopens it), `bug-sync`, `stale <build>`, `answer`, `remember` (`--build-scoped`: not pinned; `--tenant`: one tenant's), `forget fact|question|trace|page` (`--force`: page with open bugs), `signals ignore|unignore <id>`. The rest only read.
- `bug-sync`: run `qa-mem bug-sync --jql` (`no FILED bugs with a Jira key to sync`: done). If it prints JQL, run `acli jira workitem search --jql '<JQL>' --fields "key,status" --paginate --json | qa-mem bug-sync`. Jira stays read-only; non-fix closes print `bug-status` commands for the user.
- `forget findings` deletes all bugs, coverage and run history (after a backup): ask the user first.
