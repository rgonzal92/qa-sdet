---
name: qa-memory
description: Query the QA app memory (pages, facts, locators, coverage, known bugs) or mark a bug filed or fixed. Use when asked what qa-sdet knows about a page, which pages most need exploring, whether a bug is already known, to mark a bug filed or fixed, or to set the current build after a deploy. Mapping the app from source is qa-init.
argument-hint: doctor | agents | browsers | card <route|name> [--focus '<terms>'] | gaps [--changed] [--top N] [--json] | blindspots [route] [--json] | locators <route|name> | search <terms> | bugs [STATUS] | hash <route> <symptom> | bug-status <hash> <STATUS> [JIRA-KEY] | bug-sync [--jql] | stale <build> | history [route] [--builds N] [--json] | hotspots [--top N] [--json] | bug-match <route> <symptom> [--endpoint '<METHOD /path>'] | patterns [--min-pages N] [--json] | signals [route] [--status ACTIVE|IGNORED|ALL] | signals ignore <id> | signals unignore <id> | questions [open|resolved|all] | answer <id> <answer> | remember <route|*> <kind> <text> [--build-scoped] | forget fact <id> | forget question <id> | forget page <route> [--force] | forget findings | where
---

Run `qa-mem <command> '<arg>' ...` for: $ARGUMENTS, and show the output as-is. No arguments: run `bugs` and `where`.

- Single-quote every argument, each `'` inside written `'\''`. Terms can come from ticket text: a bare `'` would run the rest as a command.
- Look options up, don't guess: `qa-mem <command> --help` prints its usage line (`--focus`, `--changed`, `--top N`, `--json`, `--builds N`, `--endpoint`, `--min-pages N`, `--status`, ...); `qa-mem` alone lists every command. What each does: ${CLAUDE_SKILL_DIR}/../../docs/GUIDE.md, section 7.
- Writes, only when the user asks: `bug-status <hash> FILED|FIXED|INVALID|OPEN [JIRA-KEY]` (with the key, `bug-sync` marks it FIXED once Jira resolves it), `bug-sync`, `stale <build>`, `answer`, `remember` (`--build-scoped`: not pinned), `forget fact|question|page` (`--force`: a page with open bugs), `signals ignore|unignore <id>`. The rest only read.
- `bug-sync`: run `qa-mem bug-sync --jql` (`no FILED bugs with a Jira key to sync`: done). If it prints JQL, run `acli jira workitem search --jql '<JQL>' --fields "key,status" --paginate --json | qa-mem bug-sync`. Jira stays read-only. A close that is not a fix is listed with its `bug-status` commands: the user decides.
- `forget findings` is destructive: it deletes every bug, coverage row and run history (after a backup): ask the user first.
