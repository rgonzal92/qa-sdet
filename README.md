# qa-sdet

A Claude Code plugin for SDET work: it reads your Jira tickets, writes a test plan and test cases, runs them in the QA app with `playwright-cli`, hunts bugs around them, and renders one readable report per run with a verdict per ticket. A local SQLite memory of the app updates itself after every run.

New here? Read the [user guide](docs/GUIDE.md): what qa-sdet does, how to use it, and every command in plain words.

## Install (per machine)

**Needs:** Linux, Claude Code, Python 3.9+ as `python3` (hooks run it), and `playwright-cli` (`npm i -g @playwright/cli`).
**Optional:** `acli` signed in (`acli jira auth login`) for Jira reads, `git` for repo-aware code scans and `.git/info/exclude`, and Pillow for a text label beside the red box on evidence screenshots (without it, and inside iframes, `playwright-cli highlight` draws the box with no label; `qa-mem doctor` and `/qa-sdet:qa-setup` print the install command that works on your system: `pip install --user`, or `apt-get` where system Python blocks `pip`).

From GitHub (nothing to clone):
```sh
claude plugin marketplace add rgonzal92/qa-sdet
claude plugin install qa-sdet@qa-sdet
```

From a local clone (optional, any folder):
```sh
git clone https://github.com/rgonzal92/qa-sdet.git /any/folder/qa-sdet
claude plugin marketplace add /any/folder/qa-sdet     # absolute path
claude plugin install qa-sdet@qa-sdet
```

Inside Claude Code's `/plugin` command, `~` is not expanded: pass the full path (`/home/you/...`), or it is parsed as a bad `owner/repo`.

To update:
```sh
claude plugin marketplace update qa-sdet && claude plugin update qa-sdet@qa-sdet
```
Then restart Claude Code.

> **Upgrading from 0.3.0:** a pre-0.4 memory DB is refused with its file path. Move it aside; `qa-mem` creates a new DB and `/qa-sdet:qa-init` maps the code again.

## Quick start

1. `/qa-sdet:qa-setup` — checks tools, offers the Pillow install, sets your Jira ticket prefix (e.g. `PROJ`), and adds auto-mode allow rules.
2. `/qa-sdet:qa-login` — sign in to the QA app once (SSO + MFA in a browser window).
3. `/qa-sdet:qa-inbox` — lists your open Jira tickets, marking NEW ones since last check.
4. `/qa-sdet:qa-ticket 1234 1250` — plans, generates cases, runs them, and writes `REPORT.md`.

## Commands

| Command | What it does |
|---|---|
| `/qa-sdet:qa-setup` | One-time setup: tool check, Pillow, ticket prefix, allow rules, old cookie file cleanup |
| `/qa-sdet:qa-login` | Sign in once in qa-sdet's own browser profile; later runs reuse it |
| `/qa-sdet:qa-inbox` | Open Jira tickets (default: assigned to you, or `inboxJql`), `NEW` / `CHANGED` first with local `Last QA` verdicts, plus read-only `bug-sync` for filed bugs; saved to `qa-out/INBOX.md` |
| `/qa-sdet:qa-ticket 1234 1250 [--faults] [--api-writes] [--may-change '<what>'] [--review] [--resume] [--retest] [--all]` | Tests tickets end to end, one after another, each in its own folder `qa-out/<KEY>/` with its own verdict; run again, it continues there: `--resume` (or no flag) runs the cases still open and every case of a page a new build's run stopped before, `--retest` the failed/blocked/not-run cases and the passes the last verdict didn't trust, `--all` (or a new build) every case; `--api-writes` as for `qa-explore` |
| `/qa-sdet:qa-plan 1234` or `"text"` | Test plan + test cases only, no browser; `qa-ticket` reuses them |
| `/qa-sdet:qa-explore <url \| route \| page name>... \| --changed \| --top N \| --discover [<url>] [--locators] [--faults] [--api-writes] [--may-change '<what>'] [--focus '<charter>'] [--verify]` | Exploratory bug hunt on one or more pages (or `--changed` / `--top N` from `qa-mem gaps`) into one report; with no page, offers the top 5; `--focus` narrows to a charter; `--locators` tests nothing: the explorer opens each page's tabs, menus and dialogs and closes them unsaved while `qa-mem locators-check` confirms the code map's locators in each; `--discover [<url>] [--depth D]` maps pages, in-page states and links read-only (no source code needed); `--continue [run]` picks up an explore run's unfinished routes and leads, `--adaptive` follows up to 2 of them in the same run when `explore-next` says it is worth it (`expand_recommended`); `--api-writes` lets the explorer send POST, PUT, PATCH and DELETE with `qa-mem api-probe`, only on its own `qa-sdet-` records (the mass-assignment probe; reads always work) |
| `/qa-sdet:qa-init [folders] [--full] [--crawl]` | Maps routes, locators, validation rules and endpoints from source into memory; `--crawl` verifies locators live |
| `/qa-sdet:qa-memory <subcommand>` | Queries or updates memory (`card`, `gaps`, `search`, `bugs`, `bug-status`, `bug-sync`, `stale`, `hash`, `doctor`, `browsers`, `where`) |
| `/qa-sdet:qa-feedback [note \| export \| show \| clear]` | Logs a plugin bug, nuisance, or idea to `qa-out/plugin-log.jsonl`, views recent plugin events, or exports a work-safe anonymized Markdown digest to share for self-improvement |

- **Tickets:** bare numbers use `jiraKeyPrefix` (`1234` → `PROJ-1234`); full keys (`OPS-7`) work too; pass several separated by spaces or commas. Plain requests ("write test cases for 1234", "explore the closures page") also trigger the matching skill.
- **`qa-mem` CLI:** skills call `qa-mem` bare because the plugin's `bin/` directory is on the Bash `PATH` while enabled. Outside Claude Code (or if `qa-mem` is not on `PATH`), run `python3 <plugin folder>/bin/qa-mem`.
- **No run limits:** every run goes until the agent reaches its verdict; nothing caps browser commands, minutes or turns.

### What `qa-ticket` does

1. **Analyze** each ticket: summary, comments, numbered acceptance criteria (AC), and related open Jira bugs.
2. **Plan** per ticket: scope, approach, risks, out of scope, and test data.
3. **Test cases** `TC-1..n`, each tied to an AC, with steps and expected results. The initial report is written now (all cases "not run"). `--review` stops here so you can inspect or edit `<run>/.data/plan.json`; reply `go`, or re-run `/qa-sdet:qa-ticket` without `--review` to reuse your edited plan.
4. **Test** with `playwright-cli`: one explorer per page, sequentially.
5. **Track** one status per case (`PASS`, `FAIL`, `BLOCKED`, `NOT_RUN`, or `QUESTION`), recording observed behavior, evidence image, and any bug found.
6. **Report:** `REPORT.md`, re-rendered after every page, with a verdict per ticket: ✅ PASS · ⚠️ PASS WITH NOTES · ❌ FAIL · ⛔ BLOCKED · ⏳ NOT STARTED (rules below).

## Output

```
qa-out/
  README.md                       index, newest first: one row per ticket folder and per exploration run (date, run, verdicts, bugs)
  INBOX.md                        from qa-inbox
  plugin-log.jsonl                plugin self-improvement log: denials, hook/CLI errors, nudges, notices, run summaries, user notes (secrets masked)
  plugin-digest-YYYY-MM-DD.md     anonymized Markdown digest exported by `qa-mem plugin-log export` / `/qa-sdet:qa-feedback export`
  init/                           from qa-init: scan-<area>.json and code-map-<area>.json
  PROJ-1234/                      one folder per ticket, reused and updated by every re-run
    REPORT.md                     open this: verdict, what to do, results by AC, bugs, not tested, history
    bugs/BUG-1.md                 Jira-ready bug drafts (the run reply prints the acli command to file each)
    evidence/BUG-1.png            bug screenshots, problem boxed in red (labelled when Pillow is installed)
    evidence/BUG-1.webm           video of the bug's clean-state repro
    evidence/TC-1.png             one screenshot per checked case
    jira-comment.txt              the Jira comment for any verdict: REPORT.md prints the command to post it
    repro/BUG-1.spec.ts           Playwright spec that fails while the bug exists
    scratch/                      the explorer's throwaway snapshots and screenshots (emptied on teardown)
    .data/                        machine files: plan.json, run-<page>.json, requests-/console-<page>.log, probes-<page>.jsonl, trace-<page>.jsonl, history.jsonl (temp snapshots pruned on teardown)
  PROJ-1250/
  2026-11-24-form/                an exploration run (qa-explore): a fresh dated folder each time
```

A ticket's folder is named by its key and reused: a re-run (`--resume`, `--retest`, a new build) runs in it and keeps the earlier results in its run files, and `.data/history.jsonl` keeps one line per date and build with the verdict, case counts and bugs. Each exploration run (`qa-explore`, `qa-init --crawl`) creates a fresh dated folder; ticket runs made before one folder per ticket stay in their dated folders, are still listed, and a ticket's first run in its own folder can retest from one. `qa-out/` and `.playwright-cli/` are added to `.git/info/exclude` automatically so run output stays out of git.

## Reading REPORT.md

`qa-mem report` renders `REPORT.md` from `.data/plan.json` and `.data/run-*.json`; agents never edit it directly. Top to bottom:

- **Top:** `# <KEY>: <summary>`, one status line (verdict, build, date, cases passed, bugs, `retest of`, and the tenant and role the runs ran as) and the verdict's reason, once. A dated folder from before one folder per ticket starts with one line per ticket (its verdict and reason) and gives each ticket its own `##` section.
- **What to do:** a numbered list, in this order: bugs to file (CONFIRMED first; a bug memory already links to a Jira key says to comment on that key), open questions (blocking first; duplicates across pages merged), test records the explorer couldn't delete (`Left in the app:` in its notes), severe browser signals no bug explains, then *Post the Jira comment* with what to check first (an unknown build, passes not re-run here, cases without an evidence image, the image to add per page, unexplained signals on a passing ticket's pages) and its `acli jira workitem comment create` command. When empty: "Nothing needs your action."
- **Results:** a heading per acceptance criterion with its status, then each case once, under its first AC (another AC it names points there; a case with none goes under *Other cases*): its result, its bug, what it saw in full and its evidence image link. Page, steps and expected result fold (open when the case did not pass; unannotated screenshots are flagged `(not highlighted)`). A pass kept from an earlier build reads `PASS on build <n>, not re-run here` and yields `PASS WITH NOTES`. The test plan folds first.
- **Bugs:** each bug once: its page, the case that found it, draft, image, video, repro and network links, the repro and review badge, saved duplicate hits, and for a CONFIRMED draft its shell-safe commands in a `sh` block (`acli jira workitem create`, a `link create` when `jiraBugLinkType` is set, `qa-mem bug-status <hash> FILED <JIRA-KEY>`, the files to attach; or a `comment create` on the Jira key memory links it to).
- **Not tested, Signals no bug explains, Exploration notes:** not-tested items folded by category (`safety`, `out_of_scope`, `not_reached`, `needs_setup`, `heuristic`, `other`); browser signals: failed requests (4xx, 5xx, network errors) and console errors the explorer saved before closing the browser (`.data/requests-<page>.log`, `console-<page>.log`) that neither its run JSON nor a bug draft names, and that the explorer's own `qa-mem api-probe` did not send (`.data/probes-<page>.jsonl` lists those) (a request by its method and path, `POST /api/zones`, or `GET /api/zones/:id` for one record's: the page's own path, a passing fact or a passing note's `GET /api/zones` explains no other call; only bugs, notes, cases that didn't pass and drafts explain a request; a request loop is a GET made 5 times), each once with a count; a 2xx call whose body the explorer read and `qa-mem body-check` found to be an error envelope, an HTML page or a leak is listed too (`POST /graphql → 200 [error body: errors: Forbidden]`), and a stack trace or SQL error in a body or console message is added in brackets (`[leak: SQL error]`). A signal first seen in this run is marked `[NEW]`, one seen before says in how many runs, and one you marked noise (`qa-mem signal-ignore`) is left out. Failures on hosts outside `allowedHosts` (a CDN, map tiles) are folded into one count line, and the same call made 5+ times is listed as a possible request loop. Signals never change a verdict. Exploration notes: per-page notes with heuristic coverage icons (✅ checked, ❌ problem found, ⛔ could not be checked) and suggested leads.
- **History:** this ticket's verdict per date and build from `.data/history.jsonl`, newest first, then bug drafts in `bugs/` that no run file lists or case names (a later run file, e.g. from `--resume`, replaced the one that found them), listed as earlier bugs this run did not see and never counted in a verdict.
- `Problems reading this folder` appears if any JSON file was unreadable or malformed. **Plan-only reports** (no run yet) show the questions, then the cases by AC.

**Verdict per ticket** (decided by the renderer, first match wins):
1. ❌ FAIL: any case FAIL, or a CONFIRMED bug of its own (tagged with its key, or named by one of its cases) with severity CRITICAL or HIGH.
2. ⛔ BLOCKED: any case BLOCKED or not run, no cases at all, a case id another plan case repeats (its result can't be told apart), a run on one of its pages that ended BLOCKED, or a run file in the folder that can't be read (what it held, and for which ticket, is unknown: every ticket is blocked until it is fixed or removed).
3. ⚠️ PASS WITH NOTES: any QUESTION case, an open `[BLOCKING]` plan question (one whose `ticket` names this ticket, or names no plan ticket), any other bug (MEDIUM or LOW, or SUSPECTED; or one of any severity found on its page that no case of its names: `found on its page, not by its cases`, since a ticket fails for its own defects only), or an AC with no test case.
4. ✅ PASS: everything else.

Before any run file exists, every ticket shows ⏳ NOT STARTED (an unreadable run file counts as one). A case belongs to the ticket its `ticket` field names (case and spaces ignored); in a one-ticket plan, a case naming none belongs to that ticket. A ticket's bugs are those tagged with its key, those named by its cases (by `BUG-n` or known-bug hash), and untagged bugs (including `"none"` or unknown tags) found on its cases' routes; an untagged bug named by another ticket's case belongs to that ticket only.

**Jira comment (`jira-comment.txt`):** written next to `REPORT.md` for each ticket with a verdict (`jira-comment-<KEY>.txt` per ticket in an older folder with several). Plain text with no case or draft ids, paths or `<…>` placeholders: `QA result: PASSED` (or `PASSED WITH NOTES`, `FAILED`, `BLOCKED`) `on build <build> (<date>)`, or `on an unknown build`; a `Release:` line when `releaseTemplates` in config and the ticket's `fix_version` give one (`{version}` expands, e.g. `3.5` → `3.5.0`); a `Fixed:` line from `fixed_note` in `plan.json` when it passed; then each acceptance criterion with its result and what its cases saw (each case with its own result when an AC's cases ended differently), the ticket's bugs by title and severity (with the Jira key memory links, or `not filed yet`; a bug with no draft in the folder also as `known bug <hash>`, the name REPORT.md gives it) and its open blocking questions. The renderer never posts to Jira and rewrites (or removes) the file on every render; REPORT.md's What to do says what to check before posting it.

**Project safety rules (optional):** create `<project>/qa-rules.md` with one rule per line (e.g. "never click Confirm", "use only test device X"). Every explorer treats them as hard limits and logs skipped checks under *Not tested → Safety rules*.

**What a run may change:** nothing in the app's data until you approve it. Before a run starts its first explorer, `qa-ticket` and `qa-explore` ask you once for the changes its cases need (a record to create, an existing record to edit), or take them as `--may-change '<what>'` (repeatable). The approved lines are the plan's `may_change` (asked anew at every run), and the explorer's brief shows them as `MAY CHANGE:`, or `MAY CHANGE: nothing`. A case whose change you did not approve ends BLOCKED with a *Not tested → Needs…* line that names it; the explorer never builds its own setup. `--api-writes` is refused while the plan has no such line. This is a rule the explorer follows: the guard cannot tell a Save click from any other.

## Config: `~/.config/qa-sdet/config.json`

The first run (or `/qa-sdet:qa-setup`) prompts for these if the file is missing:

```json
{
  "app": "traffic-ui",
  "qaBaseUrl": "https://qa.example.com",
  "allowedHosts": ["qa.example.com", "api.qa.example.com"],
  "ssoHost": "login.microsoftonline.com",
  "jiraProject": "PROJ",
  "jiraKeyPrefix": "PROJ",
  "mapRoute": "/map",
  "buildSource": {"type": "selector", "value": "footer .version"},
  "sourcePaths": ["/home/you/work/traffic-ui", "/home/you/work/traffic-api"]
}
```

- `jiraKeyPrefix`: project key used to expand bare ticket numbers.
- `jiraAcField` (optional): Jira custom field id for Acceptance Criteria (e.g. `customfield_10042`), included automatically by `qa-mem prep` and ticket reads.
- `inboxJql` (optional): custom read-only JQL query for `/qa-sdet:qa-inbox` (e.g. a shared QA queue instead of `assignee = currentUser()`).
- `browser`: `chrome` or `msedge` (installed system Chrome/Edge), or `firefox` / `webkit` (Playwright's own builds via `playwright-cli install-browser firefox`). Leave unset on first run to choose from `qa-mem browsers`.
- `releaseTemplates` (optional): release name patterns for the Jira comment's `Release:` line, e.g. `["Release-A-{version}", "Release-B-{version}"]`. Local config only.
- `buildSource.type`: `selector` (element text), `url` (version endpoint), or `header` (response header). Used to mark older memory stale after deploys. An app with no build the browser can read leaves `buildSource` out: record each new build with `qa-mem stale <build>`. An app shell whose modules are deployed on their own takes a list, the shell's source and one per module (`[{"type": "selector", "value": "footer .version"}, {"type": "url", "value": "/modules/reports/version.txt"}]`): the parts are joined into one build (`1.43.0+2.7.1`), so a deploy of any part marks all memory stale, not only that module's pages.
- `pluginLog` (optional, default `true`): set `"pluginLog": false` to disable all writes to `<project>/qa-out/plugin-log.jsonl` (including denials, hook/CLI errors, nudges, run summaries, and manual notes).

`qa-mem doctor` checks every tool and config field and prints `FIX <what> -> <fix>` for gaps. `/qa-sdet:qa-setup` runs it automatically; other skills run it only after config edits or tool failures and ask before applying config fixes.

## Fallbacks

- **Jira:** `acli`, or ticket text you paste. There is no Jira MCP path.
- **Browser:** `playwright-cli` only. Without it, runs stop and print the install command.

## Work laptop / auto mode

In auto mode a classifier reviews commands before they run and blocks many of qa-sdet's. `/qa-sdet:qa-setup` (or `qa-mem setup-permissions --apply`) adds these allow rules to `~/.claude/settings.json`, after backing it up:

```
Bash(qa-mem *)
Bash(playwright-cli -s=qa *)
Bash(playwright-cli -s=qa-login *)
Bash(playwright-cli --version)
Bash(command -v playwright-cli*)
Bash(acli jira auth status*)
Bash(acli jira workitem view *)
Bash(acli jira workitem search *)
Bash(acli jira workitem comment list *)
Bash(playwright-cli kill-all*)
Bash(playwright-cli close-all*)
Skill(qa-sdet:*)
Read(~/.config/qa-sdet/config.json)
```

- Matching calls skip the prompt and classifier, including inside explorer and mapper subagents. Auto mode drops broad `Agent` and wildcarded interpreter rules (`Bash(python3 *)`), which is why skills run `qa-mem` bare (via the plugin's `bin/` on `PATH`) and why launching subagents still passes the classifier.
- The guard hook still runs on every call, auto-approving only calls it fully verified (see Safety below).
- If auto mode blocks `--apply` itself (it modifies `~/.claude/settings.json`), run `! qa-mem setup-permissions --apply` directly in the Claude Code prompt, then restart Claude Code. If settings are IT-managed, ask IT to add the rules above.
- Check `/permissions` → *Recently blocked* and `<project>/qa-out/plugin-log.jsonl` (or `/qa-sdet:qa-feedback show --type denial`) whenever something is unexpectedly denied.

## Models

The agents run on Haiku: `qa-explorer` and `qa-mapper` with `effort: high`. The `qa-init --crawl` verify pass and `qa-explore --discover` run no agent: `qa-mem crawl` and `qa-mem discover` drive the browser from Python, with no model tokens. `qa-reviewer` runs on Sonnet only when you pass `--verify` to `qa-ticket` or `qa-explore`: it reads the serious bug drafts (CONFIRMED CRITICAL/HIGH, SUSPECTED, or with `audit-bugs` problems) and REPORT.md marks each `reviewed ✓` or `⚠ check before filing: …`; it never changes a verdict. In side-by-side fixture runs, Haiku caught the same planted bugs as Sonnet at roughly 1/12 of the explorer cost. To switch, change `model:` in the agent's file under `agents/`.

## Memory DB

Stored at `~/.local/share/qa-sdet/<app>.db` (SQLite, WAL mode, FTS5). Core tables: `pages`, `facts`, `locators`, `coverage`, `bugs`, `runs`, `codemap`. Per-page caps keep the freshest 100 facts, 200 locators, 400 coverage rows, and 200 code-map rows per source folder (route rows and backend `*` rows are uncapped), plus the newest 2,000 runs; bugs are never pruned.

- **Auto-ingest:** agents never write SQL. Explorers write `qa-out/<run>/.data/run-<page>.json` (`references/run-json.md`), mappers write `qa-out/init/code-map-<area>[-<n>].json` (`references/code-map.md`), and the `Stop`/`SubagentStop` hooks ingest changed files under a file lock (skipping Python entirely when no `qa-out/` directory exists). A `PostToolUse` hook checks each file as it is written, while the agent can still fix it: a bug draft or repro spec against `references/bug-draft.md`, a run JSON against the shape ingest needs, a `plan.json` for repeated or missing case ids, a code map at once for its mapper; it also tells an explorer whose same `playwright-cli` command failed 3 times in a row to change approach. When an explorer stops, `SubagentStop` checks its run once (run file, signal logs, a status for every case in its brief, an `actual` on every PASS and FAIL and a `bug` on every FAIL, every draft listed, no critical `audit-bugs` problem) and sends it back one turn with what's missing. The explorer writes an `INCOMPLETE` run file after its cases and each confirmed bug, so a run cut short keeps its results.
- **Bug dedup & staleness:** bugs deduplicate by a hash of normalized route + symptom; repeats increment `seen_count` once per run; a page's card also lists open and fixed bugs from pages that call the same endpoint (per the code map; endpoints more than 5 other pages call are skipped), so the explorer re-checks them and reports a sighting under the same hash; a `FIXED` bug seen again turns `REGRESSED` (statuses: `OPEN`, `FILED`, `FIXED`, `INVALID`, `REGRESSED`). Coverage and confirmed locators from runs with an unreadable build expire after 7 days.
- **Coverage on the card:** `qa-mem card` lists the heuristics no run tried on the current build (`UNTRIED`) and the page's code-map rule fields that no coverage target names (`UNTESTED TARGETS`; a target `Speed limit field` covers the rule `speed`). An explore run finishes both lists, so one tested field no longer hides the rest. Each `PREVIOUSLY FIXED` bug is re-checked once per build (its line then ends `re-checked on build <b>`); seen again, it turns `REGRESSED`.
- **Code map (`/qa-sdet:qa-init`):** `qa-mem codemap-scan` deterministically selects source files (skipping `node_modules`, build output, vendor dirs, lockfiles, minified bundles, symlinks, large files, non-UTF-8 filenames, and secret stores). Large areas split into ~40-file / 60k-token chunks (up to 6 parallel mappers); app-shell menu configs (`*config.json` with `nav`/`module`/`key`) are parsed directly into route rows without a mapper. Re-runs scan only files whose content changed (or all of frontend + tests when a router changes; a page renamed inside its own single-route file or a new file-routed page reusing unchanged components needs `--full`). Code is treated as hints, never an oracle. The map is read from each source folder's working tree (HEAD), which may be ahead of the build deployed on QA. To map the deployed build, map a git worktree checked out at its tag instead (`git -C <repo> worktree add <repo>-qa <tag>`, then `/qa-sdet:qa-init <repo>-qa`), and drop the checkout's rows with `qa-mem codemap-forget <repo>`; when QA moves to a new tag, `git -C <repo>-qa checkout <new tag>` and run qa-init again. A worktree of a folder already mapped starts from that folder's rows, so only the files that differ are re-mapped (the scan's JSON names it under `reused`). Check the scan's file count and token estimate before the mappers start: with no `reused` (a plugin before this, or a separate clone instead of a worktree), the whole folder is mapped as new, which costs about as much as a first qa-init.
- **Manual CLI commands:** `qa-mem card <route|name>`, `qa-mem gaps [--changed] [--top N] [--json]` (every page, the most urgent to explore first, in tiers: source changed since its last visit per `git log` of its code-map files, a regressed bug, or an un-rechecked `FIXED` bug; then never-explored pages with a form, rule or write call (the read-only map of `qa-mem crawl` / `discover` doesn't count as exploring); then pages verified on an older build; then the rest. Within a tier the page's bug history (hotspot score) and its untried heuristics, untested fields, unvisited states and unexercised endpoints (`unexercised_apis` in `--json`: calls the code maps that no run's request log showed on this build; the card's `UNEXERCISED ENDPOINTS`, at most 4) order it; a source change is a hint, since HEAD may not be deployed yet; a detail route such as `/incidents/:id` shows the page it is opened from, through up to 4 hops (`/incidents/:id/history` is `open from /incidents: row click, then History tab`; `--json` gives `entry_route`, `entry_trigger` and `entry_chain`), and is marked `(needs a record id)` and left out of `Next:` and `--json` pages when no chain from a page without an id is known), `qa-mem code [route|--repos]`, `qa-mem locators [route|name]` (the page's code-map locators: how many a run confirmed on this build, and every one that is not, in full; with no route, one line of totals per page), `qa-mem locators-check <run dir> --slug <slug> [--build B] [--done '<text>' | --blocked '<reason>' --scope S]` (a locators run's tool: it looks for the page's unconfirmed locators in the page the browser shows and writes that run's file), `qa-mem codemap-forget <folder>`, `qa-mem signals-triage <run dir> --slug <slug> [--writes]` (the explorer's pre-close check: app signals no bug explains yet, with their request numbers for `response-body`, severe ones first (a 5xx, a failed request, a 200 with an error body, a leak signature); `--writes` adds the fetch and XHR calls of the run that change data, a GraphQL call counted once `body-check --all` read it as a mutation, and lists the page's own OpenTelemetry export (`/v1/traces`, `/v1/metrics`, `/v1/logs`) apart as TELEMETRY (the browser's request list leaves out a page load that answered, so a form posted as one is not there), then client 4xx, then console errors and request loops; and up to 3 SUSPECT 200 calls (GraphQL and RPC calls, then writes, never login, session, token or profile paths) whose body the request log can't show), `qa-mem body-check <run dir> --slug <slug> <#> | --all` (the response body of request `<#>` on stdin, `playwright-cli -s=qa response-body <#> | qa-mem body-check ...`; `--all` saves the request log and reads every unchecked GraphQL, RPC, write and failed call from the open browser itself, at most 30 (an answer the browser dropped when the page navigated is reported as gone, never as clean), and names a GraphQL call by its operation, `POST /graphql#SaveNote`: names a 2xx whose JSON is an error envelope (`error`, `errors`, GraphQL `errors`, a mutation's `data.<field>.errors` or `userErrors`, a write's partial failure, `success`/`ok` false, `status` `error`) or an HTML page on an API call, and a stack trace, SQL error or framework debug page in any status; the verdict is kept in `.data/bodies-<slug>.json`, so the call shows as a signal until a bug or note names it, and a clean body clears it), `qa-mem audit-bugs <run dir>` (bug drafts and repro specs against `references/bug-draft.md`: a spec without `expect(`, a missing file or a draft hash memory doesn't store is critical; REPORT.md shows `repro ✓` or `⚠ <problem>` next to each bug), `qa-mem init-status <init dir>` (which mapper chunks of the newest scan are settled, and which to map again with why), `qa-mem bugs [STATUS]`, `qa-mem bug-status <hash-prefix> <STATUS> [JIRA-KEY]`, `qa-mem bug-sync [--jql]`, `qa-mem session-check [--record] [--build]`, `qa-mem dispatch <run> --route <route> [--mode] [--focus] [--faults] [--api-writes] [--known-bugs] [--open-record [--target-route <detail route>]] [--hypothesis '<why this page>']` (one explorer's setup: run marker, unique slug and `.data/brief-<slug>.md` with the route's cases, its tickets' AC and (ticket mode) their plan questions, open and answered, `qa-rules.md`, the charter, the card (a ticket brief leaves out its `UNVISITED STATES` and `UNEXERCISED ENDPOINTS`) and, with `--hypothesis`, one `HYPOTHESIS:` line (scrubbed, at most 400 characters, labelled test data) saying why the page was picked; `--target-route` makes `--open-record` open that exact detail page, even one behind another), `qa-mem page-start <url>` (the explorer's start: open, sign-in check and build in one call; JSON with the `browser` it opened, and `block_scope` when blocked), `qa-mem crawl <run dir> [<route>...]` and `qa-mem discover <run dir> [<url>] [--depth D] [--max-pages N]` (the read-only map passes of `qa-init --crawl` and `qa-explore --discover`, run by your session in the background, no agent: every mapped locator of each static route checked in the page and its iframes, or same-host links walked breadth-first; the run file is saved after every page), `qa-mem api-probe <GET|HEAD|OPTIONS|POST|PUT|PATCH|DELETE> <url> [--json '<body>'] [--content-type T] [--header 'Name: value']` (one request from the signed-in browser, no cookie or token read: JSON `{status, ok, headers, body}` with contract headers only and a scrubbed body cut at 4000 characters; `allowedHosts` only, never login/session/token paths or `Authorization`/`Cookie` headers; writes need a run started with `--api-writes` and touch only `qa-sdet-` records), `qa-mem evidence <png> (--selector <css> | --ref <ref>) --label <text>` (an evidence image with its box and label in one call), `qa-mem annotate <png> [--box x,y,w,h ...] --label <text>` (a label alone is a caption in the quietest corner), `qa-mem plan-find <project> (--keys K1,K2 | --run DIR)` (also finds one ticket's part of a multi-ticket run), `qa-mem explore-next <project> [--run DIR]` (an explore run's unfinished routes, leads and pages its bugs may reach; `frontier` ranks them with a `hypothesis` each: every page calling a CONFIRMED bug's exact endpoint however many call it, the readers of what a write bug saved, pages sharing a call or component with a bug that names no endpoint, then leads, each detail route with the `entry_route` and `entry_chain` that opens it; `run_patterns` are the bug patterns the run has found so far; `expand_recommended` / `expand_reason` say whether pages beyond the unfinished routes are worth running: a HIGH lead, a CONFIRMED bug that may reach other pages or a new 5xx, else false, and `--adaptive` / `--continue` stop at the pages asked for), `qa-mem next-action <run dir> <slug>` (after each explorer: continue, recover the sign-in, or stop), `qa-mem trace <project> [--keys K1,K2] [--fix-version VER]` (each ticket's latest verdict, AC coverage, build, bugs and retest across runs: a release sign-off table), `qa-mem prep <project> <keys...>`, `qa-mem history [route] [--builds N] [--json]` (build over build: runs, case results, bugs new / fixed / regressed; or a page's timeline), `qa-mem blindspots [route] [--json]` (what runs keep leaving unchecked: mapped endpoints no run observed on this build, writes that only ever got a 2xx, unvisited states, `not_tested` lines 2+ runs repeated, and deferrals that hit several pages; the explorer's stop check sends a `COMPLETED` explore page back once when its card listed UNVISITED STATES, UNEXERCISED ENDPOINTS or UNTESTED TARGETS and its run has neither `coverage` nor `not_tested`), `qa-mem hotspots [--top N] [--json]`, `qa-mem impact <route|name|METHOD /path> [--json]` (what a change reaches, from the code map: an app-shell route's module, pages writing the same resource, readers of what it writes, pages rendering the same component file, and rules of one field that differ between sibling writers; cards show them as RELATED PAGES and CROSS-PAGE RULES DIFFER, `prep` as `context.impacted_routes`; hints, never proof), `qa-mem bug-match <route> <symptom> [--endpoint <METHOD /path>]` (likely duplicates before a new draft: reworded, on a sibling page or the same endpoint, a thrown error on any page, NOT A BUG and fixed ones included; the `PostToolUse` hook also runs the lookup, read-only, when the explorer writes `bugs/BUG-*.md` from its route, title, Actual and Network line, and tells it when the draft looks like a NOT A BUG or an already fixed bug, so one that skipped the step still hears; advice only: it never blocks the write, and a missing or busy DB means silence), `qa-mem patterns [--min-pages N] [--json]` (one kind of bug on 2+ pages, from the `heuristic`/`pattern` explorers record), `qa-mem questions [open|resolved|all]`, `qa-mem answer <id> <answer>` (answered questions show on cards as DECISIONS), `qa-mem remember <route|*> <kind> <text> [--build-scoped]` (a pinned fact of your own), `qa-mem forget fact <id> | question <id> | page <route> [--force] | findings` (`question` removes an answered or open question, such as an approval that no longer holds: an answer given in a ticket's plan shows on the cards of that ticket's runs only, and one stored with no ticket shows on every card until it is forgotten; `card <route> --ids` and `questions all` show ids; `findings` clears what runs found and tried: after a dated copy of the memory DB beside it, it removes bugs in every status, coverage, the signal baseline, blind spots and the run history, and keeps locators, facts, questions, pages, states, the code map and the signals you ignored, so an explore run still counts the kept states and endpoints as seen; a run that finds nothing to forget copies nothing), `qa-mem stale <build>`, `qa-mem search "<words> [-exclude]"` (stemmed; facts, bugs and the code map; relaxed to 2 of 3+ words when nothing matches all), `qa-mem card <route> [--focus <terms>]`, `qa-mem where`.

## Safety (hook: `hooks/guard.py`, `PreToolUse` on every tool)

The guard prevents mistakes; it is not a sandbox. It inspects command text in a single pass without emulating a shell and blocks calls crossing these hard lines:

1. **Jira writes:** any `acli` command except reads (`view`, `search`, `list`, `get`, `auth login|status`, `--help`, `--version`), `acli` with flags before command words (`acli --profile p jira …` — put flags after), `acli` invoked from inline code, and any non-read Atlassian/Jira/Confluence MCP tool.
2. **Other hosts and browsers:** `playwright-cli` navigation (`goto`, `open`, `tab-new`), `qa-mem browser-open`, `page-start` and `api-probe`, and `eval` URLs outside `allowedHosts` (add `localhost` only if testing locally); alternate browsers/configs (`--config`, `--extension`, `--cdp`, `--endpoint`, `attach`, `install` (writes a workspace config or skills), `PLAYWRIGHT_MCP_*`/`PWTEST_*` vars); `show --host` on non-local addresses; `--profile`/`--user-data-dir` except `open` with the main profile.
3. **Session secrets:** `cookie-*`, `localstorage-*`/`sessionstorage-*` reads, full request/response headers, `tracing-start`, `state-save`, `run-code`, `delete-data`, and `eval` reading cookie/storage/IndexedDB values (key names, `.length`, and searching the word "cookie" in page text are allowed); any access to `~/.local/share/qa-sdet/profiles/` outside `qa-mem browser-open` (including `Grep` content searches or recursive `**` `Glob` patterns rooted at `~` or `~/.local`); `playwright-cli upload`/`drop` of secret files or globs (the explorer's own upload checks use three tiny synthetic files in the plugin's `references/upload-fixtures/`: an empty `.txt`, a text file named `.pdf` and a 1x1 PNG). The explorer (not your own session) may not run `cookie-clear`, `cookie-delete`, `state-load` (they would sign the QA browser out or swap its session) or `webmcp-call` (a tool the page registered). `qa-mem evidence` itself runs one fixed script through `run-code`, to read the place of an element inside a frame; agents stay refused.
4. **`qa-explorer` restrictions** (the `qa-reviewer` may only `Read` the project's `qa-out/` and the plugin's references): any tool but `Bash`, `Read`, `Write`, `Grep`, `Glob` (no MCP server of your session); `Write` outside its run files (`<project>/qa-out/<run>/bugs|repro|evidence/<file>` and `.data/` `run-*.json`, `requests-`/`console-*.log`, `map-<n>.png`), so never source files, `REPORT.md`, `plan.json` or the run marker; writing, moving or removing the run marker (`qa-out/.active`, and `qa-out/.active.progress` beside it) by any command, including `qa-mem marker` and `qa-mem dispatch` (it sets the explorer's own fault injection and API writes); making a link (`ln`, `link`, `cp -s`/`-l`) whose name or target is in or above a `qa-out` folder or is a config file (a link would make the marker look like a run file); redirections, `playwright-cli` files (`--filename`, video) and `qa-mem evidence` images outside its run files; the user's manual memory writes (`qa-mem bug-status`, `bug-sync`, `stale`, `answer`, `remember`, `forget`, `signal-ignore`, `signal-unignore`, `codemap-forget`, `plugin-log`); `qa-mem crawl` and `discover` (whole browser passes the guard can't see: the coordinator's); modifying qa-sdet config or `.playwright/cli.config.json`; starting a new browser with `playwright-cli open` (no QA sign-in, and it drops the request and console history the run saves; `goto` navigates); network tools other than HTTP clients (`curl`, `wget`, …) targeting `allowedHosts` without proxies, resolve overrides, curl `--variable`, or option/URL files (including glued short flags `-x`, `-K`, `-i`, `-e`, `--url=`, and `CURL_HOME`/`WGETRC`/`XDG_CONFIG_HOME` pointing at another rc file); downloads over the config; running script files via a shell, an interpreter or by path (`bash x.sh`, `python3 x.py`, `source x`, `./x.sh`; only the plugin's own `bin/qa-mem` and programs in `/usr`, `/bin`, `/sbin`, `/opt`, `/snap` are excepted); inline code given to an interpreter (`python3 -c`, `node -e`, `perl -e`, a pipe or heredoc into `python3`: it could rewrite the run marker or reach another host; `--version` and `python3 -m <module>` stay allowed, and so does `awk`); installing or running packages (`npm`, `npx`, `pip`, `uvx`, …), which download code from other hosts and run it.
5. **Memory DB protection:** deleting, moving, overwriting, or unpacking into `~/.local/share/qa-sdet/` (or removing parent directories), including via `exec`/`builtin`, chained redirections, `find -L`, or `cp`/`mv` backup options; `sqlite3` on the DB unless `-readonly`.
6. **Run marker:** `qa-out/.active` (written by `qa-mem marker start`; ignored after 8 h or if malformed). It limits nothing: a run goes until the agent reaches its verdict. A `PostToolUse` hook counts the explorer's Bash and Write calls in `qa-out/.active.progress` (beside the marker, so the explorer can't change it) to spot a spin: 8 browser calls in a row that open no new page state, send no new interaction (one not repeated within the last 12 calls) and write no file get one nudge to change approach, and a call that failed 3 times since the agent last got anywhere (a successful `snapshot` in between doesn't count as getting anywhere) hears to change approach, whether the failures were in a row or alternated with looks. Fault injection (`route`, `network-state-set`) always requires a marker with `--faults`. A POST, PUT, PATCH or DELETE through `qa-mem api-probe` always requires a marker with `--api-writes` (set by the `qa-explore` / `qa-ticket` flag of that name, through `qa-mem dispatch`), and the `Authorization`, `Cookie` and `Proxy-Authorization` headers are refused. For every role, `playwright-cli eval` may not send a write itself (`fetch` with a POST, PUT, PATCH or DELETE method, `XMLHttpRequest`, `sendBeacon`): `api-probe` is the only write path. That check is pattern-based (a method built at run time passes); UI form submits are unaffected.
7. **`qa-mapper` restrictions:** read-only tools plus `Write` strictly to `<project>/qa-out/init/code-map-<area>[-<n>].json`; blocks reading secret files, credential folders (`~/.ssh`, `~/.aws`, …), and qa-sdet data/config.
8. **Auto-approval & plugin log:** calls fully checked in one pass — `playwright-cli` (writing only inside `qa-out/`), strictly read-only `acli` (`jira auth status`, `workitem view|search|comment list`, excluding `--web`), the plugin's `qa-mem` (excluding `setup-permissions --apply` and the commands that remove what memory holds: `forget findings`, `forget page … --force`, `codemap-forget`), `head`/`tail`/`grep` used as stdin filters or reading only inside `qa-out/` or `.playwright-cli/`, and `sleep` up to 30 s, joined by `;`, `&&`, `||`, `|` with redirections only to `qa-out/` or `/dev/null` — are auto-approved to skip prompts. An explorer's call with an unquoted brace list (`{a,b}`, `{1..3}`) that names a guarded tool or folder is refused (`cookie-{list,list}` is a refused command to the shell and none to the guard). Any other call with one is never approved: the shell makes several words of the one the guard read, and one of them can be a file outside those folders. For the explorer only, and never with a file redirect, so are the read-only forms of `sed` (`-n 'N,Mp'`, one `s/…/…/`), `cut`, `sort`, `uniq`, `wc`, `cat`, `tr`, `awk` (no file or command access), `echo` (plain words), `date` and `ls` (inside those folders), and a `cd` into the folder the call started in: one such word used to send the whole call to Claude Code's own, slower, permission check. A call the guard approves is not reviewed by that check; `qa-rules.md` is what limits what the explorer does in the app. Three kinds of call are answered with `ask`, so the user confirms each one even where an allow rule covers the command (found live: left with no decision, they ran unprompted under the rules `setup-permissions` writes): the `qa-mem` commands excluded above; a `click` or `dblclick` on a control named Delete or Remove, by a locator that says so (the word alone or inside an id: `deleteButton`, `btn_delete`) or by a ref whose line in the newest saved snapshot (`.playwright-cli/page-*.yml`) holds the word, as its name or as its text (a ref no saved snapshot holds, as `find` saves none, is approved as any other); and a `mousedown`, which clicks whatever is under the pointer: a click by screen coordinates names no control the guard could read. The explorer of a locators run, which saves nothing, is refused the Delete or Remove click. Every guard denial and qa-sdet-related auto-mode denial (`PermissionDenied` hook), along with hook errors, agent nudges, failed qa-sdet tool calls (not a `grep` that found nothing), stop-hook bounces, `qa-mem` CLI errors, notices (a `buildSource` that could not be read, with the first line of its error; a bug memory dropped because no run lists it any more), 1-line run summaries (with the explorer's Bash call totals: approved, unapproved and denied calls and their seconds, model seconds, the top denial rules and blocking words, seconds after the cases were done), manual user notes, and what an explorer's run file says about the plugin itself (`plugin_feedback`, at most 3 lines a run; kept apart as agent notes, since a page may have steered them), is logged to `<project>/qa-out/plugin-log.jsonl` with secrets masked (newest 2,000 events; set `"pluginLog": false` in config to disable). The hooks, never the explorer, also keep a line per explorer Bash call (when it was asked and when it ended, the guard's decision, the rule or blocking word, the verbs it ran (`"v":"click find"`, `qa-mem:evidence`) and a hash of the command, never its text or an argument) in `<run>/.data/trace-<page>.jsonl`. `qa-mem plugin-log export` (or `/qa-sdet:qa-feedback export`) renders a work-safe anonymized Markdown digest (`qa-out/plugin-digest-YYYY-MM-DD.md`) defaulting to events since the last export.

**Run guarded commands directly:** when a call names `playwright-cli`, `acli`, `qa-mem`, or the data/profile folder and obscures what runs (program/verb from `$VAR` or `$(...)`, `eval "$X"`, piped/sourced scripts, inline Python/Node/awk code, `xargs`, command strings passed to launchers like `ssh`/`watch`/`trap`, computed paths near the data folder, or nesting deeper than 4), the guard denies it rather than guessing.

**Fail-closed fallback:** if the guard throws an unexpected error, or a command over 100 KB names a guarded tool/path, it denies calls mentioning a guarded tool/path (and any `qa-mapper` call) and passes unrelated commands through.

**Known guard limits:** checks command text, not runtime intent. It does not inspect scripts on disk (`bash build.sh` in the main session runs whatever is in that file), obfuscated shell text passes (`$'\x70…'`, split variable names, brace paths), `qa-mapper` may content-search a folder containing `.env` files, and a Playwright MCP server is not guarded (do not install one for qa-sdet). Folder walkers started at HOME itself (`grep -r x ~`, `find ~ -exec …`, `tar c ~`) are not blocked, so `cd ~ && git status` keeps working; `git -c alias.x='!cmd'` runs `cmd` unchecked; the `qa-explorer` can still reach other hosts from inline Python/Node code, `dig` or `git clone`.

## Privacy

- **Login:** your QA session lives in `~/.local/share/qa-sdet/profiles/main` (mode `700`). Only the browser reads it; the guard blocks all other access. `qa-mem browser-open` strips every `PLAYWRIGHT_MCP_*` and `PWTEST_*` env var so personal cookies never enter the QA browser. To sign out or reset the profile, run `playwright-cli -s=qa close` and `playwright-cli -s=qa-login close`, then delete `~/.local/share/qa-sdet/profiles/` in your own terminal. Uninstalling the plugin leaves `~/.local/share/qa-sdet/` and `~/.config/qa-sdet/` intact; delete them yourself if desired.
- **Page snapshots:** `playwright-cli` writes snapshots under `<project>/.playwright-cli/` (excluded from git); teardown removes the current run's snapshots and any older than 7 days.
- **Redaction:** ingest scrubs auth/cookie headers, known token formats (JWT, GitHub, Slack, AWS, GitLab, Atlassian, `sk-` keys, private keys, `Bearer` tokens), URL credentials, and token query parameters from Markdown/text files, plus secret-named keys and cookie objects in JSON. Repro specs lose literal tokens only so they remain runnable. Plain-prose passwords are not recognized — keep real passwords out of notes — and screenshots and videos cannot be scrubbed, so inspect them before attaching to Jira. `browser-open` prints a URL outside `allowedHosts` or on `ssoHost` (even when `allowedHosts` lists it) without its query (a sign-in page's URL carries a client id, a state and a nonce), and a recorded sign-in deletes the page captures that name `ssoHost`.
- **Source code:** `/qa-sdet:qa-init` runs locally; secret files are skipped and mappers write `[secret]` instead of literal values.

## Development

The plugin itself needs only `python3` (3.9+) and the standard library. Developer tools are separate: they live in a repo-local `.venv` (Python 3.14, from `.python-version`) that the plugin never uses.

**Needs:** [uv](https://docs.astral.sh/uv/), `make`, `curl`, Linux x64. Optional: `claude` on `PATH` for `make validate`, Go for the pre-commit hooks that build `gitleaks` and `actionlint`.

```sh
make setup          # .venv from uv.lock, plus checksum-verified gitleaks and actionlint in .venv/bin
make hooks          # Git pre-commit checks: ruff, JSON/YAML, merge markers, large files, secrets, workflows, docs contracts
make check          # the routine gate: lint, typecheck, test, test-runtime, validate, security
```

| Target | What it runs |
|---|---|
| `make format` | `ruff format` and safe `ruff check --fix` |
| `make lint` | `ruff check`, `ruff format --check`, `actionlint` on `.github/workflows/` |
| `make typecheck` | `mypy` against the Python 3.9 floor (`lib/qa_sdet/contracts.py` holds the typed JSON shapes) |
| `make test` | the unittest suite in `.venv`, property tests (Hypothesis) included |
| `make test-runtime` | the same suite on Python 3.9 with the standard library only: the runtime contract |
| `make test-browser` | `qa-mem` against the fixture app in a real browser (needs playwright-cli and Chrome or Edge; not part of `make check` or CI; never beside a QA run) |
| `make coverage` | line and branch coverage, hook and `bin/qa-mem` subprocesses included; writes `coverage.xml` |
| `make security` | `gitleaks` over the full history and the working tree (`.gitleaks.toml` lists the reviewed exceptions), `pip-audit` of the dev dependencies |
| `make validate` | `claude plugin validate` (manifests, skills, agents, hooks) and `tests/test_docs.py` (docs and code agree) |
| `make architecture` | import boundaries (the guard and its `guard_*.py` modules import nothing from `lib/`) and lib's copy of the guard's host rules |
| `make mutation` | a bounded mutmut trial on the redactor, the host rules and the verdict (`MUTANTS=...` to choose); a few minutes |

**Layout:** `.claude/CLAUDE.md` ("Module map") lists each `lib/qa_sdet/` module with the commands it owns; `tests/test_docs.py` keeps that list in step with the files and with the order they import each other in.

Dead-code check (by hand, not a gate): `uv run --group analysis vulture lib/qa_sdet hooks bin/qa-mem --min-confidence 60`. A long property run: `HYPOTHESIS_PROFILE=extended make test`.

Without `make` or uv, the suite still runs as before: `python3 -m unittest discover -s tests` (property tests skip).

The fixture app with planted bugs, for a live run:
```sh
python3 tests/fixture/serve.py 8765 &   # needs a config with "qaBaseUrl": "http://localhost:8765" and "localhost" in allowedHosts
claude --plugin-dir . -p "/qa-sdet:qa-explore http://localhost:8765/form.html"
```

**CI** (`.github/workflows/`): `ci.yml` runs the same targets on every push to `main` and every pull request: lint and types, tests with coverage (3.14), the 3.9 runtime contract, plugin validation, and secrets plus dependency audit. `codeql.yml` runs CodeQL on the Python code and the workflows (push, pull request, weekly); keep the repository's CodeQL *default setup* off. Dependabot (`.github/dependabot.yml`) proposes weekly updates for `uv.lock` and the action pins; the pre-commit revs (`uv run pre-commit autoupdate`) and the gitleaks and actionlint pins in the `Makefile` are updated by hand.

**SonarQube Cloud** (optional, free for public repositories): the `test` job sends coverage and code to SonarQube Cloud only when the `SONAR_TOKEN` secret exists (never for pull requests from forks). To turn it on: sign in at sonarcloud.io with GitHub, import this repository, turn off *Automatic Analysis* in the project's settings, create a token and add it as the repository secret `SONAR_TOKEN`, and check that `sonar.organization` and `sonar.projectKey` in `sonar-project.properties` match the project. The default *Sonar way* quality gate (new code: no new bugs or vulnerabilities, A ratings, 80% coverage, at most 3% duplication, every hotspot reviewed) fits this repository.

**Troubleshooting:** `make` reporting a stale lock means `pyproject.toml` changed: run `uv lock`. Python 3.9 for `make test-runtime` is downloaded by uv when it isn't installed. Python 3.9 has been end-of-life since October 2025 and current dev tools no longer run on it, which is why it is tested with the standard library only.

## Known limits

- One QA run at a time per machine: runs share the `qa` browser session, the `main` profile, and per-project `qa-out/.active` marker.
- Linux-only browser and Pillow hints (`qa-mem doctor` checks Linux Chrome/Edge paths and suggests `apt-get` on PEP 668 systems).
- The guard checks command text, not intent (see Safety); JS that constructs URLs or storage names dynamically (`'https:/' + '/evil.example'`, `window['local' + 'Storage']`) passes.
- Jira writes stay manual: run replies print the `acli` create command for each confirmed bug draft; attach images, videos and repro specs yourself.
