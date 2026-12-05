# qa-sdet

A Claude Code plugin and Pi package for SDET work: it reads your Jira tickets, writes a test plan and test cases, runs them in the QA app with `playwright-cli`, hunts bugs around them, and renders one readable report per ticket or exploration with a verdict per ticket. A local SQLite memory of the app updates itself after every run.

New here? Read the [user guide](docs/GUIDE.md): what qa-sdet does, how to use it, and every command in plain words. Its Technical reference holds the full detail: every flag, the report and verdict rules, config, the guard, privacy, development and known limits. Agents working in this repo start at [AGENTS.md](AGENTS.md).

## Install

**Needs:** Linux, Claude Code or Pi (`@earendil-works/pi-coding-agent`), Python 3.12+ as `python3` with sqlite3's FTS5 (distro Pythons have it), and `playwright-cli` (`npm i -g @playwright/cli`). **Optional:** `acli` signed in for Jira reads (step 3 below needs it; without it you paste the ticket text), `git`, and Pillow for labelled screenshots.

```sh
# Claude Code
claude plugin marketplace add rgonzal92/qa-sdet && claude plugin install qa-sdet@qa-sdet
# Pi (works with all GitHub Copilot and Pi models; run /login github-copilot and use /qa-* commands)
pi install git:github.com/rgonzal92/qa-sdet
```

To update: `claude plugin marketplace update qa-sdet && claude plugin update qa-sdet@qa-sdet` (Claude Code) or `pi update --extensions` (Pi). Local clones and upgrade notes: the guide's "Install (per machine)".

## Quick start

1. `/qa-sdet:qa-setup` — checks tools, offers the Pillow install, sets your Jira ticket prefix (e.g. `PROJ`), and adds auto-mode allow rules.
2. `/qa-sdet:qa-login` — sign in to the QA app once (SSO + MFA in a browser window).
3. `/qa-sdet:qa-inbox` — lists your open Jira tickets, marking NEW ones since last check. It needs `acli`; without it, skip to step 4 and paste the ticket text when asked.
4. `/qa-sdet:qa-verify 1234 1250` — analyzes, plans, generates cases, runs them, and writes `REPORT.md`.

## Commands

| Command | What it does |
|---|---|
| `/qa-sdet:qa-verify 1234 [--review] [--resume] [--retest] [--all]` | Tests tickets end to end, each in its own folder `qa-out/tickets/<KEY>-<slug>/`, reused by every re-run |
| `qa-plan`, `qa-run` `1234` | One workflow at a time on that folder: the plan with its dependency trace (no browser; `--analyze-only`), or the run with the Jira handoff (`--cases TC-1,TC-2`; `--report-only`) |
| `/qa-sdet:qa-explore <page>... \| --changed \| --top N` | Exploratory bug hunt on one or more pages; with no page, offers the top 5 |
| `/qa-sdet:qa-init [folders] [--full]` | Maps routes, locators, rules and endpoints from source into memory |
| `/qa-sdet:qa-plan --trace <feature\|route\|ticket> [--repo <dir>] [--save] [--technical]` | Read-only, plain-English guide to a feature from its code: pages and routes, where each part is and how to reveal it, steps, rules, test cases; `--technical` adds the code references |
| `/qa-sdet:qa-bug <draft \| report \| description>` | Writes a Jira bug ticket, shows it to you word for word, and creates it only when you approve |
| `/qa-sdet:qa-memory <subcommand>` | Queries or updates memory (`card`, `gaps`, `bugs`, `bug-status`, `stale`, …) |
| `/qa-sdet:qa-feedback [note \| show \| analyze \| export \| report]` | Logs a plugin problem, lists what keeps going wrong, or exports an anonymized digest of the plugin log |

Bare ticket numbers use your prefix (`1234` → `PROJ-1234`). Plain requests ("explore the closures page") trigger the matching skill. Every flag: the guide, section 5 and its Technical reference, "Commands".

## Where output goes

```
qa-out/                        in your project, kept out of git: everything a run writes
  README.md                    index of every ticket and plan, newest first
  tickets/PROJ-1234-speed-limit-form/REPORT.md   open this: outcome, acceptance criteria, affected locations, cases, defects, questions
  tickets/PROJ-1234-speed-limit-form/bugs/ evidence/ repro/   bug drafts, screenshots and videos, Playwright repro specs
  archive/ runs/ init/ traces/ bug-drafts/ INBOX.md plugin-log.jsonl   archived tickets, explorations, code map, saved Feature Guides, staged bug tickets, inbox, plugin log
~/.local/share/qa-sdet/<app>.db                     the app's memory
~/.config/qa-sdet/config.json                       your settings
```

## Safety

qa-sdet reads Jira and never writes to it: it prints the `acli` command for you to run. A guard hook checks QA work (its explorers' and mappers' calls, any call during a run, and commands that use `playwright-cli`, `qa-mem` or its data folder): it keeps the browser on `allowedHosts`, denies commands that name your sign-in or write the memory DB (a command that walks your whole home folder, such as `grep -r x ~`, is not blocked), and asks before memory resets or settings changes. Separately, the explorer is told to change nothing in the app's data unless you approved that change for the run (the plan's `may_change`): that is an instruction, not a guard check, so the handoff (Changes made in the app) lists what each run changed. Screenshots and videos can't be scrubbed: look at them before attaching to Jira. Full rules: the guide's "Safety" and "Privacy".

## Development

`make setup`, then `make check` before every commit. Every target: the guide's "Development".
