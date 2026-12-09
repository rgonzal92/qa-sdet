# qa-sdet user guide

A plain-English guide to what qa-sdet is, what it does, and every command it has.
For the full technical detail, see the [Technical reference](#technical-reference) at the end.

---

## 1. What is qa-sdet?

qa-sdet is a QA tester that lives inside Claude Code.

You give it a Jira ticket. It reads the ticket, writes a test plan and test cases, opens your QA app in a real browser, runs the tests, looks for bugs around them, and writes one easy report with a verdict.

It also **remembers** your app: every page, every bug it found, and every test it ran. The next run starts smarter.

```
Jira ticket  →  test plan  →  test cases  →  browser run  →  REPORT.md + verdict
                                                   ↓
                                         memory of your app (grows every run)
```

---

## 2. What it can do

| You want to… | qa-sdet… |
|---|---|
| Test a ticket | Plans it, runs every case in the browser, gives a verdict (PASS / FAIL / …) |
| Get test cases only | Writes the plan and cases, no browser |
| Find bugs on a page | Runs an exploratory bug hunt, no ticket needed |
| Learn your app | Reads your source code and maps pages, fields, rules and API calls |
| Understand a feature | Traces it through the source, screen to database to tests, and explains how it works and what to test; changes nothing |
| Know what it knows | Answers questions about pages, bugs and coverage from its memory |

It **never** writes to Jira for you. It prints the exact command to file a bug or post a comment, and you run it.

It uses your app as a person does: it types each key, clicks, drags and scrolls the real controls (a control a person can't use is a bug, never worked around), and walks each page with the keyboard alone. Setting a value in one go is kept for setup and for inputs no key can set, such as a color picker.

---

## 3. Get started (about 10 minutes)

**You need:** Linux, Claude Code, Python 3.12+ with sqlite3's FTS5 (distro Pythons have it), and `playwright-cli` (`npm i -g @playwright/cli`).
**Nice to have:** `acli` (for reading Jira; step 3 below needs it, and without it you paste the ticket text), `git`, and Pillow (adds text labels to bug screenshots).

**Install:**
```sh
claude plugin marketplace add rgonzal92/qa-sdet
claude plugin install qa-sdet@qa-sdet
```

**Then, in Claude Code, run these four once each:**

1. `/qa-sdet:qa-setup` — checks your tools and sets your Jira prefix (for example `PROJ`).
2. `/qa-sdet:qa-login` — a browser opens; sign in to your QA app (SSO + MFA), then type `done`.
3. `/qa-sdet:qa-inbox` — shows your open Jira tickets. It needs `acli`; without it, skip to step 4 and paste the ticket text when asked.
4. `/qa-sdet:qa-verify 1234` — tests ticket `PROJ-1234` and writes the report.

Open `qa-out/tickets/PROJ-1234-speed-limit-form/REPORT.md` (the ticket's key and title). That's your result.

**Update later:**
```sh
claude plugin marketplace update qa-sdet && claude plugin update qa-sdet@qa-sdet
```
Then restart Claude Code.

---

## 4. Everyday recipes

| I want to… | Type this |
|---|---|
| Test a ticket | `/qa-sdet:qa-verify 1234` |
| Test several tickets | `/qa-sdet:qa-verify 1234 1250 OPS-7` |
| Check the plan before it runs | `/qa-sdet:qa-verify 1234 --review` |
| File a bug in Jira | `/qa-sdet:qa-bug qa-out/tickets/PROJ-1234-speed-limit-form/bugs/BUG-1.md` |
| Continue a run that stopped | `/qa-sdet:qa-run 1234 --resume` (or just run it again; on a new build every case runs again) |
| Retest after a developer fix | `/qa-sdet:qa-run 1234 --retest` (only the cases that did not pass, even on a new build) |
| Rerun every case | `/qa-sdet:qa-run 1234 --all` |
| Analyze a ticket before writing cases | `/qa-sdet:qa-plan 1234 --analyze-only` (ACs and their pages, what the change affects, risks, open questions; no cases) |
| Get test cases, no browser | `/qa-sdet:qa-plan 1234` |
| Run some planned cases only | `/qa-sdet:qa-run 1234 --cases TC-1,TC-2` |
| Get the report and Jira commands again | `/qa-sdet:qa-run 1234 --report-only` (duplicate check, comment and filing commands; no browser) |
| Hunt bugs on one page | `/qa-sdet:qa-explore /settings` |
| Ask what to explore next | `/qa-sdet:qa-explore` (offers the top 5) |
| Explore pages whose code changed | `/qa-sdet:qa-explore --changed` |
| Learn how a feature works, before testing it | `/qa-sdet:qa-plan --trace speed zone form` (or a ticket, route or endpoint; read-only) |
| See what it knows about a page | `/qa-sdet:qa-memory card /settings` |
| Mark a bug as filed in Jira | `/qa-sdet:qa-memory bug-status a1b2c3 FILED PROJ-999` |
| Tell it there's a new build | `/qa-sdet:qa-memory stale 1.44.0` |
| Report a problem with qa-sdet | `/qa-sdet:qa-feedback note "the report missed a bug"` |

You can also just ask in plain words: "write test cases for 1234" or "explore the closures page".

**Ticket numbers:** `1234` becomes `PROJ-1234` using your prefix. Full keys like `OPS-7` work too.

---

## 5. Slash commands

There are 11. You type these in Claude Code. A ticket goes through two workflows, each its own command on the ticket's folder `qa-out/tickets/<KEY>-<slug>/` (its key and its title in a few words): `qa-plan` (what to test, what the change affects and the cases, no browser) and `qa-run` (the browser run, a review of what it found, and the Jira handoff); `qa-verify` runs both.

**Replaced in 0.36:** `/qa-sdet:qa-analyze` is now `/qa-sdet:qa-plan --analyze-only`, `/qa-sdet:qa-trace` is `/qa-sdet:qa-plan --trace` (same `--repo`, `--save`, `--technical`), and `/qa-sdet:qa-report` is `/qa-sdet:qa-run --report-only`; existing `qa-out/` folders, analyses, plans and saved traces keep working.

### `/qa-sdet:qa-setup` — one-time setup

Checks your tools, offers to install Pillow, sets your Jira ticket prefix, and adds permission rules so auto mode stops blocking qa-sdet. It asks before every change.

```
/qa-sdet:qa-setup
```

### `/qa-sdet:qa-login` — sign in once

Opens qa-sdet's own browser. You sign in yourself (your password never passes through Claude); when you reply `done`, the sign-in moves to a headless browser that stays open between runs, so its session cookies and session storage last as long as the app's sign-in does (it closes after 8 idle hours, `sessionIdleMinutes`, or with `qa-mem session-close`). Every later run reuses it. Run it again when a run says you were signed out; `--reset` first deletes this app's saved sign-in (it asks you), for a sign-in that keeps failing or another account.

```
/qa-sdet:qa-login
/qa-sdet:qa-login --reset
```

### `/qa-sdet:qa-inbox` — your Jira tickets

Lists up to 50 of your open tickets: **NEW** ones first, then **CHANGED** ones (their status changed since you last looked), then the rest in the search's order (newest first with the default query). It shows the last QA verdict for each, and when the search returned 50 it says the list may be cut and suggests a narrower `inboxJql`. Saves the table to `qa-out/INBOX.md` (the reply gives the path). Its `Next:` line, in the reply only, names the tickets to test, `/qa-sdet:qa-run` for one planned but not run and `/qa-sdet:qa-verify` for the rest: new or changed ones with no QA result here, else up to 3 untested ones, else the new or changed ones, else up to 3 that did not pass; when every listed ticket already has a ✅ PASS here and none is new or changed, it says there is nothing to test and that they are still open in Jira. It never writes to Jira, but it does mark your filed bugs `FIXED` in memory once Jira resolves them (it runs `bug-sync`).

It also keeps `qa-out/tickets/` tidy automatically (local files only). A folder is archived by its ticket's Jira status alone, never by who it is assigned to: a ticket you planned for a teammate, or one sent back to a developer, keeps its folder while it is open. Once Jira says a ticket is done, its folder moves intact into `qa-out/archive/` (created on demand; never while a run is active in it; naming collisions get `-2` instead of overwriting). An archived folder comes back to `qa-out/tickets/` only when Jira says its ticket is open again and assigned to you (its own `assignee = currentUser()` search, whatever `inboxJql` lists), before `Last QA` verdicts are computed, with memory DB paths and `qa-out/README.md` updated automatically; an open ticket that is unassigned or someone else's stays archived. A ticket Jira did not return, or a failed status search, moves nothing, a failed assignee search restores nothing, and an `archive: skipped` line says why.

```
/qa-sdet:qa-inbox
```

### `/qa-sdet:qa-verify` — test tickets end to end

Reads the ticket, traces what the change affects, plans, writes cases, runs them in the browser, reviews what the run found beyond them, and writes `REPORT.md` with a verdict and the Jira commands. Each ticket gets its own folder, `qa-out/tickets/<KEY>-<slug>/`, reused on every rerun (its name stays when the Jira title changes); an analysis or a plan already there is reused. It replaces the single ticket command of versions before 0.22, with the same flags.

| Flag | What it does |
|---|---|
| *(none)* | First run: test everything. Later runs: on a new build it can read, every case again; on the same build, the cases still open; with nothing open, nothing runs (use `--retest` or `--all`) |
| `--review` | Stop after writing the plan so you can check or edit it; reply `go` to run |
| `--resume` | Run only the cases still open (same build); on a new build, every case runs again |
| `--retest` | Rerun every case that did not pass (failed, blocked, not run, question), plus the passes the last verdict did not trust; only those, even on a new build (after a fix) |
| `--all` | Rerun every case |
| `--faults` | Also test how the page handles a slow or broken network |
| `--may-change '<what>'` | Approve one change to the app's data up front (repeatable); qa-sdet still asks you about the plan's other needed approvals before it starts |
| `--cases TC-1,TC-2` | Run only those cases (one ticket) |
| `--repo <dir>` | Also read this source folder for the dependency trace (repeatable) |
| `--no-trace` | Skip the dependency trace (no impact map) |

```
/qa-sdet:qa-verify 1234
/qa-sdet:qa-verify 1234 1250 --review
/qa-sdet:qa-verify 1234 --retest
```

### `/qa-sdet:qa-plan` — what to test and the cases, no browser

Reads the ticket (or a `qa-out/` folder, or a feature description in quotes), memory and the code map, and writes its numbered acceptance criteria with the page each starts on, risks, related Jira bugs and the open questions (BLOCKING, HIGH, LOW). Then it traces the change through the source to where values, labels, rules or data are consumed or duplicated (callers and readers, what it calls and writes, shared rules, enums, components, permissions, config, events, reports and exports), filtering out unrelated technical coincidences and keeping out-of-scope source observations separate so only credibly affected locations enter the impact map. Last, the test cases: risk-based QA judgment selects fitting techniques (positive, negative, BVA, EP, edge-case, state-transition, decision-table, integration, targeted-regression, exploratory, and bounded fuzz/randomized probes where warranted — never a rigid checklist), consolidates related affected locations into efficient workflows, grounds defect-fix oracles in ticket requirements rather than current code, and covers every acceptance criterion and credibly affected location (or records a real exclusion reason). It builds on an analysis already in the folder and keeps every case id of a ticket tested before. A plan from a description runs like a ticket's: `/qa-sdet:qa-run <its folder>`.

| Flag | What it does |
|---|---|
| `--analyze-only` | Stop before the cases: the analysis and impact map only (a report of kind `analysis`); it never changes a folder that already has cases, it says what the plan lacks instead |
| `--no-trace` | Skip the dependency trace (no impact map) |
| `--repo <dir>` | Also read this source folder (repeat for several) |
| `--faults` | Add the API error and empty-response cases |
| `--trace` | Instead of a plan: explain how one feature works, read-only (below) |
| `--technical`, `--save` | With `--trace`: add the developer section; save the guide to `qa-out/traces/<YYYY-MM-DD>-<slug>.md` |

With `--trace` it explains one feature from the source: a feature or component name, a route (`/settings`), an endpoint (`POST /api/zones`), a ticket (`1234`) or a description in plain words. It reads the real code path through every layer behind the scenes: the screens and forms, the API and its validation, the database, permissions, feature flags and config, shared code and events, and the automated tests. The answer is a plain-English Feature Guide in seven parts, with no file names or source code: what the feature does; the pages and routes it touches, where each part sits on the page and how to reveal it (the clicks, role, setting or data it needs); how to use it, step by step; its rules and edge cases; what else it affects; test cases, when there is something to test; and the discrepancies, gaps and open questions. `--technical` adds an eighth part for developers: `file:line` references, API paths, database details, config keys and test files. Each statement says where it comes from: the ticket (intended), the code (source-verified) or an earlier QA run in memory (runtime-verified). A Feature Guide is read-only: no browser, no Jira writes, no change to your code (what it learned is kept in qa-sdet's memory for the next trace or plan), and no file unless you add `--save`. With a ticket it reads Jira through `acli` (without `acli`, it traces from your words or asks you to paste the ticket). It reads the folders in `sourcePaths`, the ones `qa-init` mapped, and the project.

```
/qa-sdet:qa-plan 1234
/qa-sdet:qa-plan 1234 --analyze-only
/qa-sdet:qa-plan "Users can export the zone list as CSV"
/qa-sdet:qa-plan --trace speed zone form
/qa-sdet:qa-plan --trace "how are incidents sorted?" --repo ~/work/traffic-api
/qa-sdet:qa-plan --trace 1234 --technical --save
```

### `/qa-sdet:qa-run` — run a plan's cases and hand off

Runs the cases a ticket's plan holds, one page after another; then looks at what the explorers found beyond their cases (a related page no case covered gets one short follow-up run when it needs no unapproved data change; anything else becomes a gap and a question in the report); then checks its bug drafts against Jira for duplicates, audits them, renders `REPORT.md` and prints the verdict, the Jira comment command and the filing commands for you to run. It never writes a plan from scratch, and stops before the browser when the ticket has none (or only an analysis). It won't start a page while the plan has a gap: an acceptance criterion with no case, an affected location with no case on its page and no reason it is excluded, or a page the consumer finder reached that the plan neither maps nor rules out. It lists each gap, the plan is fixed, and the run goes on. Takes the same `--resume`, `--retest`, `--all`, `--faults` and `--may-change` as `qa-verify`, plus `--cases TC-1,TC-2` for those cases only (one ticket per call) and `--report-only`: the duplicate check, audit, report and Jira commands again, with no browser (also for an exploration's folder, an analysis or a plan).

```
/qa-sdet:qa-run 1234
/qa-sdet:qa-run 1234 --cases TC-1,TC-3
/qa-sdet:qa-run 1234 --retest
/qa-sdet:qa-run 1234 --report-only
```

### `/qa-sdet:qa-explore` — bug hunt, no ticket needed

Explores one or more pages looking for bugs, with screenshots, repro specs and a report. Each exploration gets a fresh dated folder. When the app's source is on this machine, it first traces each page's components (`qa-mem consumers --route`): the risks it reads there become test cases the explorer runs first, and another page that shares a risky component gets a short **spot-check** of that component only. After the runs, a new bug in a shared component gets one spot-check of a page not yet checked, within the approvals you gave.

| Flag | What it does |
|---|---|
| *(page, URL or name)* | Explore those pages, e.g. `/settings` or `"closures page"` |
| *(nothing)* | Offers the 5 pages that most need exploring |
| `--changed` | Pages whose source code changed since their last visit (up to 5; add `--top N` for more) |
| `--top N` | The N most urgent pages from memory |
| `--focus '<charter>'` | Narrow the hunt, e.g. `--focus 'date fields'` |
| `--faults` | Also test slow and broken network |
| `--may-change '<what>'` | Approve one change to the app's data (repeatable); a traced exploration still asks about its plan's other needed approvals, and without approval the run changes nothing |
| `--no-trace` | Skip the source trace: explore the pages asked as they are |
| `--repo <dir>` | Also read this source folder (repeatable) |
| `--review` | Show the plan and wait for your go, even when no approval needs asking |

```
/qa-sdet:qa-explore /settings
/qa-sdet:qa-explore --top 3
/qa-sdet:qa-explore /zones --focus 'speed limit validation'
```

### `/qa-sdet:qa-init` — learn the app from its code

Reads your source folders and maps routes, element locators, validation rules and API endpoints into memory. Reruns only map files that changed.

| Flag | What it does |
|---|---|
| *(folders)* | Which source folders to map (default: `sourcePaths` from config) |
| `--full` | Map every file again, not only changed ones |

```
/qa-sdet:qa-init
/qa-sdet:qa-init ~/work/traffic-ui --full
```

### `/qa-sdet:qa-memory` — ask the memory

Runs one `qa-mem` memory command for you (see section 7). With nothing after it, shows known bugs and where the memory file is.

```
/qa-sdet:qa-memory card /settings
/qa-sdet:qa-memory gaps --top 5
/qa-sdet:qa-memory bugs OPEN
```

### `/qa-sdet:qa-bug` — file a bug in Jira

Turns a bug draft from a run, any Markdown bug report, or a bug you describe into a ready Jira bug ticket: a summary, steps, actual and expected behaviour, acceptance criteria for the fix and the rest that applies, with nothing made up. Before staging, it runs a context-aware read-only Jira duplicate search across open and recently resolved defects (following `Duplicate` links and enriching top candidates) and evaluates underlying behavior: stopping on a confirmed open duplicate, pausing for your decision on a regression or prior rejected closure, and reporting any incomplete or failed search honestly. It shows you the whole ticket word for word along with the duplicate-check outcome, revises it until you approve, and only then creates it in Jira (`qa-mem bug-submit`: Claude Code or Pi asks you once more). Nothing is uploaded: it lists the screenshots, videos and specs to attach by hand. Decline, and nothing reaches Jira.

```
/qa-sdet:qa-bug qa-out/tickets/PROJ-1234-speed-limit-form/bugs/BUG-1.md
/qa-sdet:qa-bug PROJ-1234 BUG-2 --link PROJ-1234
/qa-sdet:qa-bug "the zone list shows NaN as its total after a save"
```

| Option | What it does |
|---|---|
| `--jira-project <KEY>`, `--parent <KEY>`, `--label <label>` | The ticket's project (default: `jiraProject`), parent and labels |
| `--link <KEY>` | The ticket to link it to with `jiraBugLinkType` (default: a run's ticket) |
| `--priority <name>` | Sets Jira's priority field (left out by default: some projects' screens refuse it) |
| `--no-dup-check` | No Jira search for possible duplicates |

### `/qa-sdet:qa-feedback` — report a qa-sdet problem

Log a bug, annoyance or idea about qa-sdet itself, see recent plugin events, find out what keeps going wrong, or export a safe, anonymized summary to share.

| Use | What it does |
|---|---|
| `note "<text>"` | Log a note (`--kind bug\|nuisance\|idea`, `--severity low\|med\|high`) |
| `show` | Show recent plugin events (`--limit N`, `--type denial`, `--run <run-folder>`) |
| `analyze` | Read the whole log and list what to fix: confirmed problems, suspected issues and improvement opportunities, each with its evidence and what to do, then the runs worth a look (`--since 7d`, `--json`). It keeps your routes and run names: it is for your machine |
| `export` | Write an anonymized digest you can share, with the same findings anonymized (`--since 7d`, `--all`, `--preview`) |
| `report` | Write the digest, then drop what it reported from the log (`export --clear`): paste it into the qa-sdet session |
| `clear` | Empty the plugin log |

```
/qa-sdet:qa-feedback note --kind nuisance "too many prompts on login"
/qa-sdet:qa-feedback show --type denial
/qa-sdet:qa-feedback analyze
/qa-sdet:qa-feedback export
/qa-sdet:qa-feedback report
```

---

## 6. Reading your results

### Where things go

```
qa-out/                in your project: everything qa-sdet writes for it
  README.md            list of every ticket and plan, newest first
  tickets/PROJ-1234-speed-limit-form/   one folder per ticket: its key and title
    REPORT.md          ← open this
    JIRA.md            ready-to-post Jira comment
    bugs/BUG-1.md      bug drafts, ready for Jira
    evidence/          screenshots (case & bug, boxed in red) and bug videos
    repro/             Playwright specs that fail while the bug exists
  archive/             ticket folders whose ticket is done in Jira, archived by qa-inbox (restored when open again and assigned to you)
  2026-11-24-plan-x/   a plan from text (fresh folder each time)
  runs/2026-11-24-form/  an exploration (fresh folder each time)
  INBOX.md             your Jira tickets (from qa-inbox)
  init/                the code map's scan files (from qa-init)
  traces/              saved Feature Guides (from qa-plan --trace --save)
  bug-drafts/          bug tickets staged for your review (from qa-bug)
  plugin-log.jsonl     the plugin's own log (/qa-sdet:qa-feedback)
```

A run folder keeps only the folders its runs wrote into: no `bugs/` means no bugs were found. `qa-out/` is kept out of git automatically. Each command that writes there prints the path. Versions before 0.21 kept explorations, the code map, the inbox and the plugin log in `~/.local/share/qa-sdet-projects/`: nothing reads that folder any more, so delete it once you no longer need its old explorations (run `/qa-sdet:qa-init` again to rebuild the code map's scan files in `qa-out/init/`).

### REPORT.md, top to bottom

REPORT.md is written for anyone on the team, in the app's words: no commands, no paths, no code names. Under the title, one result line: a ticket's **QA Status** (PASSED, FAILED or BLOCKED), an exploration's **Outcome** (Passed, Failed, Partially Passed, Blocked or Inconclusive), how many tests passed and how many bugs were found (`**FAILED** · 1 of 3 tests passed · 1 bug`); `Not tested yet` for a plan, `Not planned yet` for an analysis; below it the build, environment, browser and date. Then only the sections with something to say:

1. **What to do next** — a numbered list, the most urgent first: a data change a run made without approval, each bug to fix, the questions to answer, what each blocked test needs, the tests to run and whatever else keeps a ticket from passing.
2. **Acceptance criteria** — each of the ticket's criteria once, with its text, its result and the tests behind it (before a run, the tests that will check it).
3. **Tests** — after a run, the legend (Failed: the app did something wrong. Blocked: the test could not finish, so that part is not checked.) and one row per test: the test with its acceptance criterion, its result (✅ Passed, ❌ Failed, ⛔ Blocked, Not run, ❓ Unclear; a pass from an earlier build `Passed (build 1.41)`), what it expected, what it saw and its screenshot, then each test's steps, folded (click a test to open it). Before a run, each test's steps and expected result, folded. A test's steps start with how a newcomer reaches its page (the plan's `navigation`: sign in, the menu, the row, the tab). An exploration shows **Pages explored** first.
4. **Bugs** — each bug: where it was seen, the test that found it, what was expected and what happened, its files (the draft with its steps).
5. **Questions** — each open question in a line, then what is assumed until it is answered (else why it matters); the resolved ones with their answer. With several tickets, each names every ticket it counts for (all of them when it names none).
6. **Not checked** — what this testing did not establish, one line each: out of scope, not tested, how many of the places the change touches were checked and which were not, what the dependency trace could not confirm, and the browser errors no bug explains.

With several tickets, Tests repeats per ticket, its QA Status first. Your to-do list (bugs to file, the Jira comment to post, test data to clean up, what to check first) is not in REPORT.md: `/qa-sdet:qa-run --report-only` prints it, as `qa-mem report <folder> --handoff` does.

### The verdicts

| Verdict | Means |
|---|---|
| ✅ PASS | Every case passed, no bugs |
| ⚠️ PASS WITH NOTES | Passed, but with a bug that doesn't fail it (MEDIUM or LOW, a SUSPECTED bug of any severity, or a serious one its cases didn't find), an open question, an AC no case covers, an excluded or omitted AC, an `out_of_scope` or impact exclusion naming an AC, changed requirements, or a pass kept from an earlier build |
| ❌ FAIL | A case failed, or a confirmed CRITICAL/HIGH bug of its own |
| ⛔ BLOCKED | A case couldn't be run (signed out, missing data, page down…) |
| ⏳ NOT STARTED | Planned, not run yet |

### Case results

`PASS`, `FAIL`, `BLOCKED`, `NOT_RUN` (not run yet), `QUESTION` (the ticket was unclear; it asks you). REPORT.md and the Jira comment tag `NOT_RUN` as `NOT EXECUTED` and `QUESTION` as `INCONCLUSIVE`; their sentences say passed, failed, blocked, not run or inconclusive.

---

## 7. `qa-mem` command reference

`qa-mem` is qa-sdet's own command-line tool. Skills and agents call it for you, but you can run any of it yourself.

**How to run it:**
- In Claude Code, type `! qa-mem <command>` (or use `/qa-sdet:qa-memory <command>`).
- Outside Claude Code: `python3 <plugin folder>/bin/qa-mem <command>`. The plugin folder is the `installPath` in `~/.claude/plugins/installed_plugins.json` (for a local clone, the clone itself).
- `qa-mem` with no arguments lists every command. `qa-mem <command> --help` shows one. `qa-mem --version` prints the plugin's version.

The words in `<angle brackets>` are what you fill in. `[square brackets]` are optional. A *route* is a page path like `/settings`. A *run folder* is a folder like `qa-out/tickets/PROJ-1234-speed-limit-form`. A command that takes a run folder refuses any other folder (`<command>: not a run folder (…): <folder>`, exit 2).

### 7.1 Setup and health

**`qa-mem doctor [--json]`** — Checks every tool and config setting. Each problem is printed as `FIX <what> -> <fix>` and makes it exit 1; a `note` line is advice that never does; the last line counts them (`summary: 18 ok, 1 to fix, 2 notes (640 ms)`). It only reads: it never creates the memory DB, `qa-out/` or any other file. `--json` prints the same checks as JSON (`ok`, `problems`, `warnings`, `duration_ms`, and for each check `id`, `category`, `status`, `severity`, `what`, `fix`, `ms`), with the same exit code.
```
qa-mem doctor
qa-mem doctor --json
```

**`qa-mem browsers`** — Shows which browsers are installed and usable (Chrome, Edge, Firefox, WebKit).
```
qa-mem browsers
```

**`qa-mem agents [--platform claude|pi|all] [--json]`** — Each subagent's model and effort on this platform (or the one named, or both), and the config key each came from (`built-in` when nothing sets it); a config that can't run an agent is a `FIX` line and exit 1, an env var Claude Code overrides it with is a `note`. Reads the config only: no DB, browser or Jira. Settings: Models.
```
qa-mem agents
qa-mem agents --platform all --json
```

**`qa-mem where`** — Prints where the memory database file is.
```
qa-mem where
```

**`qa-mem setup-permissions [--apply]`** — Shows the permission rules qa-sdet needs for auto mode. `--apply` adds them to `~/.claude/settings.json` (backed up first) and removes the broad `qa-mem` and `playwright-cli` rules older versions added. `--settings PATH` picks another file.
```
qa-mem setup-permissions
qa-mem setup-permissions --apply
```

### 7.2 Pages: what it knows

**`qa-mem card <route|page name> [--focus <terms>] [--ids]`** — Everything known about one page: fields, rules, locators, bugs, what's untested. `--focus` narrows it; `--ids` shows ids you can `forget`.
```
qa-mem card /settings
qa-mem card "zone editor" --focus "speed limit"
```

**`qa-mem gaps [--changed] [--top N] [--json]`** — Every page, most urgent to explore first (changed code, regressed bugs, never explored…). `--changed` shows only pages whose code changed.
```
qa-mem gaps --top 5
```

**`qa-mem blindspots [route] [--json]`** — What runs keep leaving unchecked: API calls never seen, states never opened, checks skipped again and again.
```
qa-mem blindspots /zones
```

**`qa-mem hotspots [--top N] [--json]`** — Pages with the most bug history.
```
qa-mem hotspots --top 10
```

**`qa-mem history [route] [--builds N] [--json]`** — Build over build: runs, case results, bugs new, fixed and regressed. Give a route for one page's timeline.
```
qa-mem history --builds 3
qa-mem history /settings
```

**`qa-mem search <words> [-word to exclude]`** — Searches facts, bugs, the code map and persisted trace hints. A `-word` excludes it. Each fact shows its id (`#12`), for `forget fact`.
```
qa-mem search "speed limit -draft"
```

**`qa-mem traces [route] [--json]`** — Lists persisted source-trace knowledge (auto-extracted from clean-repo `plan.json` or saved by `/qa-sdet:qa-plan --trace`) with live disk-SHA1 freshness (`fresh`, `changed`, `aging`, `stale`, `unverified`; `other branch` when its repo's checkout moved to another branch, read from `.git` without running git). Filter by route (a trace's own, or a page one of its hints or consumers names) or pass `--json` for full details.
```
qa-mem traces
qa-mem traces /form.html --json
```

**`qa-mem locators [route|page name]`** — The page's mapped element locators and which ones a run confirmed; a locator mapped twice (the app's source and its tests' page objects) counts once, under the app's name. No route: one totals line per page.
```
qa-mem locators /settings
```

### 7.3 Bugs

**`qa-mem bug-context <project> (<file> | --run <dir> --bug <BUG-n> | --ticket <KEY> --bug <BUG-n> | --query <text>) [--route <route>] [--jira-project <KEY>] [--search <text>]... [--no-dup-check]`** — `qa-bug`'s read: the bug's source, its run's data (the bug as its sightings merge it: highest severity, the pages it was seen on, its hash; and every case naming it by BUG-n or hash, the cases `dup-check` searches with too), audit warnings, memory matches, the Jira config, context-aware Jira duplicates (open and recently resolved, with enriched descriptions and 1-hop `Duplicate` links; `--jira-project` overrides `jiraProject`; repeatable `--search` adds synonym queries), and the files to attach. Writes nothing.

**`qa-mem bug-stage <project> <ticket.md> [--jira-project <KEY>] [--parent <KEY>] [--link <KEY>] [--label <label>]... [--priority <name>] [--bug-hash <hash>] [--run <dir> --bug <BUG-n> [--allow-duplicate]]`** — Scrubs a ticket's Markdown (first line `# <summary>`; a secret-named key's value in pasted JSON too), takes local file links out, converts it to Jira's format and stages it owner-only in `qa-out/bug-drafts/` with its `approval_hash`. Its `manual_attachments` are the files to attach by hand: with `--run` and `--bug`, that run's bug's evidence files, then the files the text named (never a secret store's); the approval covers them too. With `--run` and `--bug`, the memory bug it marks `FILED` is that run's bug (a `--bug-hash` naming another is refused), and a bug the duplicate check recorded as a confirmed duplicate is refused unless `--allow-duplicate` (a verdict on a `BUG-n` two bugs of the folder share counts for neither: it refuses nothing, and `bug-context` shows no verdict for it). A run's own bug draft stages under its run folder's name (`<run-folder>-BUG-n.json`). `--discard <staged.json>` removes one you declined.

**`qa-mem bug-submit <project> <staged.json> --confirm-hash <hash>`** — Creates the staged ticket in Jira when its hash is the one you approved and it hasn't changed, once; then links it to its ticket (`jiraBugLinkType`) and marks the memory DB's bug `FILED`. A submit that timed out, got no ticket key back or was stopped while `acli` ran may have created the ticket: it is refused from then on until you check Jira and stage the ticket again. The guard asks you first and denies it to agents and during a run.

**`qa-mem bugs [STATUS|ALL]`** — Lists the newest 30 known bugs of one status (default `OPEN`) or across all statuses (`ALL`). Statuses: `OPEN`, `FILED`, `FIXED`, `INVALID`, `REGRESSED`, `ALL`.
```
qa-mem bugs
qa-mem bugs REGRESSED
```

**`qa-mem bug-status <hash-prefix> <STATUS> [--jira KEY]`** — Changes a bug's status, for example after you file it in Jira. The hash is shown in the handoff's filing commands and in `qa-mem bugs`.
```
qa-mem bug-status a1b2c3 FILED --jira PROJ-999
qa-mem bug-status a1b2c3 FIXED
```

**`qa-mem bug-sync [--jql]`** — Marks your filed bugs `FIXED` once Jira resolves them as Fixed, Done, Resolved or Complete; any other close (Won't Do, Can't Reproduce, a resolution it doesn't know, or a status or resolution whose name holds a word like duplicate, invalid, cancelled or obsolete, even with the resolution Done) is listed for you to decide. A `FIXED` or `REGRESSED` bug whose Jira ticket is open again goes back to `FILED`; a `REGRESSED` bug whose ticket is still closed stays `REGRESSED` (reopen it in Jira). An error Jira returns, even with acli exiting 0, changes nothing. A bug whose key Jira's answer leaves out (moved, deleted, hidden from you, or a search cut short) is named under `Not in Jira's answer` and left as it is. `--jql` prints the Jira query; the Jira search results go in on stdin. The easy way: `/qa-sdet:qa-memory bug-sync` (or `/qa-sdet:qa-inbox`, which runs it too).
```
qa-mem bug-sync --jql
acli jira workitem search --jql '<that query>' --fields "key,status" --paginate --json | qa-mem bug-sync
```

**`qa-mem bug-match <route> <symptom> [--endpoint '<METHOD /path>']`** — Finds likely duplicates of a bug before you write a new one.
```
qa-mem bug-match /zones "saves a negative speed limit"
```

**`qa-mem hash <route> <symptom>`** — Prints the id a bug with this page and symptom gets. Same bug, same hash; when another page's bug holds that id (`/Admin/Users` beside `/admin/users`), the one memory gives this page's bug, as `bug-match` does.
```
qa-mem hash /zones "saves a negative speed limit"
```

**`qa-mem patterns [--min-pages N] [--json]`** — The same kind of bug found on 2 or more pages (`--min-pages`, 2 or more; 1 is refused).
```
qa-mem patterns
```

**`qa-mem dup-check`** — Context-aware read-only Jira duplicate search, synonym expansion, behavioral assessment persistence, and standalone Stage 1 queries (v2 `.data/jira-dups.json`, keeping legacy stdin support).
```
qa-mem dup-check <run-folder> --all [--json] [--no-report]
qa-mem dup-check <run-folder> <BUG-n> --search '<alt phrase>' [--json]
qa-mem dup-check <run-folder> <BUG-n> --assess <confirmed_duplicate|likely_duplicate|regression|related_distinct> [--match <KEY>] [--reason '<why>']
qa-mem dup-check --query '<text>' [--jira-project <KEY>] [--exclude K1,K2] [--search '<alt>'] [--no-enrich] [--json]
acli jira workitem search --jql '...' --json | qa-mem dup-check <run-folder> <BUG-n>
```
`--all` searches each CONFIRMED draft (`BUG-n`) whose Jira standing (GLOSSARY) is neither filed here nor in Jira: a bug memory links to a Jira key (a value that is no Jira key links nothing), or whose `hash` is one, is not searched, nor a `BUG-n` two bugs share. `--assess` judges a saved search: it is refused for a bug with none, and `related_distinct` for a failed, skipped, partial, cut-short or old-format (v1) one (search again, or check Jira by hand). A later search that finds a candidate the earlier one had not drops a `related_distinct` verdict (a duplicate's verdict stays), an unknown verdict or status in a hand-edited file is not trusted, and the handoff says `Check Jira before filing` for a bug whose check did not finish.

### 7.4 Builds

**`qa-mem stale <build>`** — Tells memory a new build is on QA, so older results count as "verified on an older build". Use it when your app has no readable build number.
```
qa-mem stale 1.44.0
```

**`qa-mem session-check [--record] [--build] [--keep-open]`** — Checks the QA browser is still signed in by opening a read-only headless browser to `qaBaseUrl` (or reusing the warm one runs left open, in place) and closing it afterward unless `--keep-open` is passed (for an offline check of the local sign-in stamp with no browser, use `qa-mem doctor`). A sign-in redirect that lands back by itself is no expiry, and a page that goes on to the sign-in page a moment after it loads is one (a signed-in page is read twice, 0.5 s apart); exit `1` is an expired sign-in or none yet, exit `2` the app down or unreachable (HTTP 5xx, a network error) or a browser error, which keep the warm browser. `--build` also reads and prints the build number (`unknown` when its source answers an error; it is not saved: `qa-mem stale <build>` saves one); `--record` marks the sign-in as verified, as `/qa-sdet:qa-login` does, and deletes the captures of the sign-in page.
```
qa-mem session-check --build
```

**`qa-mem login-finish [--build]`** — `/qa-sdet:qa-login`'s last step, after your `done`: checks the sign-in window, hands its session cookies, the app's session storage and its User-Agent to the headless browser runs use (left open), closes the window and deletes the sign-in page's captures. Not signed in yet: exit `1`, the window stays open. Nothing secret reaches a command line, an output, the log or a file that stays.
```
qa-mem login-finish
```

**`qa-mem session-close`** — Closes the warm QA browser and a sign-in window left open; the sign-in stays in the profile for the next run.
```
qa-mem session-close
```

**`qa-mem session-reset`** — Closes both and deletes this app's browser profile with its sign-in (it asks you first); sign in again with `/qa-sdet:qa-login`.
```
qa-mem session-reset
```

### 7.5 Questions, facts and decisions

**`qa-mem questions [open|resolved|all]`** — Questions runs asked you (unclear requirements).
```
qa-mem questions open
```

**`qa-mem answer <question id> <answer> [--tenant <name>]`** — Answers one. Answers show on page cards as DECISIONS. `--tenant` says the answer holds for that one tenant only (see Tenants below); without it, it holds for every tenant.
```
qa-mem answer 12 "Yes, 0 is a valid speed limit"
qa-mem answer 14 "No, Tenant B caps it at 90" --tenant "Tenant B"
```

**`qa-mem remember <route|*> <kind> <text> [--build-scoped] [--source <src>] [--tenant <name>]`** — Pins a fact of your own. Kinds: `rule`, `flow`, `api`, `validation`, `note`. `*` means every page. `--build-scoped` leaves it unpinned, tied to the current build: once a new build is set, cards still show it, marked stale (`*`). `--tenant` says it holds for that one tenant only.
```
qa-mem remember /zones rule "Names must be unique per region"
```

**Tenants.** In an app that keeps a separate set of data for each client it serves, and lets you switch between them (tenants), a fact or a decision may hold for one tenant only: its scope. A fact or decision with no scope holds for every tenant. A tenant's name is compared without regard to case or extra spaces (`tenant b` is `Tenant B`), and memory keeps the spelling it saw first. The explorer reads the tenant the app's switcher shows and records it in its run file (`env.tenant`); memory keeps the newest run's as the last tenant, and the report says which tenant the runs ran as. A fact the explorer saves holds for every tenant unless it marks it tenant-specific, which it does only when the fact rests on that tenant's own data or settings (its records, options, limits or labels): a field rule the app's code enforces for everyone stays unscoped. A decision gets a scope only when you say so (`answer --tenant`) or the plan's question names one (`scope`); a question asked again for every tenant after you answered it for the run's tenant stays answered.

Cards show the rows for every tenant plus the last tenant's, each scoped line labelled `[tenant: <name>]`, and leave out other tenants' rows before their limits count; a `LAST TENANT` line says how many it left out, and `qa-mem search` (facts) and `qa-mem questions all` list them with the ids `forget` takes. Until a run has read a tenant, a card shows every row, each scoped one labelled. Each tenant keeps its own 100 facts per page. The brief names the last tenant (`tenant:`) and tells the explorer how to record the live one; `qa-mem page-start` can't read the switcher, so when the tenant the explorer records differs from the brief's, `qa-mem record` prints one notice line, and the explorer treats the card's scoped lines as possibly wrong there.

The first qa-mem of this version upgrades the memory DB once and for good (an older qa-sdet can't save facts or questions in it afterwards); it first copies the DB beside it as `<app>-before-tenant-scope-<UTC time>.db` (ADR 0016).

**`qa-mem forget ...`** — Removes things from memory:
- `forget fact <id>` — one fact
- `forget question <id>` — one question
- `forget trace <id>` — one persisted trace and its hints (`qa-mem traces` shows ids)
- `forget page <route> [--force]` — one page and its facts, locators, coverage, states, signals, questions and trace hints; its bugs are kept. Refused while the page has open bugs, unless `--force`
- `forget findings` — every bug, coverage and run history (keeps the code map, facts, traces and pages; backs up the database first)
```
qa-mem forget fact 42
```
When Claude runs `forget findings` or `codemap-forget`, the guard asks you to confirm first. Typed in your own terminal, they run at once, and only `forget findings` keeps a copy. `forget page` is not asked, with or without `--force`.

### 7.6 Browser signals (errors no bug explains)

**`qa-mem signals [route] [--status ACTIVE|IGNORED|ALL]`** — Browser errors and failed requests seen across runs.
```
qa-mem signals /zones
```

**`qa-mem signals ignore <id>`** — Marks a signal as noise; reports leave it out.
```
qa-mem signals ignore 7
```

**`qa-mem signals unignore <id>`** — Shows it again.
```
qa-mem signals unignore 7
```

### 7.7 Code map (from `qa-init`)

**`qa-mem code [route] [--kind route,locator,rule,api] | code --repos`** — What the code map says about a page (with no route, tags each route `[router]` vs `[shell -> <module>]` and flags shell routes with no router entry); `--kind rule,api` only its rules and endpoints (a card names the ones it left out). `--repos` lists the mapped source folders.
```
qa-mem code /settings
qa-mem code --repos
```

**`qa-mem codemap-scan [--full] [--dry-run] [--out DIR] <source folder>...`** — Picks which source files to map and splits them into chunks, into the project's `qa-out/init/` (its `init_dir`) unless `--out` names a folder, plus a shared `scan-routes.json` (router + shell routes) for every frontend and tests mapper. `qa-init` runs it. A backend-language file is mapped when it shows a server signal (a route, request validation, a GraphQL resolver or type, an `[Authorize]` or `@PreAuthorize` rule, a service, handler, validator or resolver class), a `.graphql` file when it is a schema, a frontend file when it is a router, renders non-wrapper UI, or holds locator, rule or API signals (skipping pure stores, barrels, types, build/test configs and pure Provider wrappers), and a test file when it has a locator call and opens a browser page (skipping DOM/mocked-store unit tests even under `pages/`).
```
qa-mem codemap-scan ~/work/traffic-ui
```

**`qa-mem init-status <init dir>`** — Which mapping chunks are done and which need mapping again, `route_warnings` when frontend rows use a route absent from the router table, and under `remap` the source folders whose routes moved (run the same `codemap-scan` again to map what they need).
```
qa-mem init-status ~/work/traffic-ui/qa-out/init
```

**`qa-mem codemap-forget <source folder>`** — Removes one source folder's code map. When Claude runs it, the guard asks you first; in your own terminal it runs at once.
```
qa-mem codemap-forget ~/work/traffic-ui-qa
```

### 7.8 Ticket and run status

**`qa-mem plan-find <project-dir> (--keys K1,K2 | --run DIR)`** — Finds a ticket's existing plan and latest run (`<project-dir>` is the project directory, e.g. `.`, never a Jira project key). A `plan.json` with no `kind`, or one none of `analysis`, `plan`, `ticket` and `explore`, reads as what it holds, here and everywhere: with cases a plan (offered for reuse, listed in `qa-out/README.md`), without an analysis (`dispatch` refuses it); an older version's `map` or `locators` reads as an exploration. The plan lint says so when it is written.
```
qa-mem plan-find . --keys 1234
```

**`qa-mem plan-lint <run-folder> [--cases TC-1,TC-2] [--json]`** — The plan lint of a run folder's `plan.json` (accepts `<run-folder>` or `<run-folder>/.data/plan.json`), read only and with no memory DB, as `qa-verify`, `qa-run` and `qa-explore` read it before they ask you about run approvals: each ticket's test data, the needed approvals with what each target or parameter lacks (blank, a placeholder such as `TBD`, or a vague pick such as "One approved QA receiver" with no `fallback` parameter) and their linked precheck status, `LIVE CHECKS / PRECHECK:` results from `.data/precheck.json`, any traced `COMPONENT PRECONDITIONS & COMPATIBILITY:` from `source_analysis.components[]` (flagging unaddressed preconditions with `[not in test_data, live_checks or approvals]` and advising a read-only `live_checks` entry for each, so precheck verifies it before the run; warning only, never a dispatch refusal), `TRACE MEMORY:` ingest status (showing whether `plan.json` has been ingested into trace memory since its last edit), what `qa-mem dispatch` would refuse (including missing, failed or stale `live_checks`), the approval, live-check and rule warnings (a change no approval names, a create or edit form no step leaves or saves, a conditional step, a wait for live traffic, an unverified precondition — never silenced by an approval — live-state prerequisites or implicit existing-data steps without `live_checks`, check-like approval parameters, eligible-record fallbacks without `live_checks`, a live device effect (a command sent to a device) whose case has no `live_checks`, a second record its ticket's test data doesn't name, a `window` parameter on a non-due saved-record change or shorter than 5 minutes; with a `qa-rules.md`, a clock window it limits (for live device effects only, never non-due saved-record changes), an action it bans or allows only with approval (an export it allows without approval is no warning; a waiver counts only in its own clause), a pick beyond its default target, each named by kind and line, never by the rule's words; `RULES READ:` lists how it read each `qa-rules.md` line, by kind and line number, the window solver's lines (`window: allowed hours`, `window: blackout`, `window: weekdays only` and the like) and the timezone's among them), then the plan's other lint warnings. `--cases` reads only those cases and the approvals naming them or none; `--json` prints it as JSON.
```
qa-mem plan-lint qa-out/tickets/PROJ-1234-speed-limit-form
```

**`qa-mem report <run-folder> [--handoff] [--releases <file>]`** — Rebuilds `REPORT.md` and `JIRA.md` from the run's data files and prints the report's path. Optional `--releases <file>` supplies externally resolved release metadata JSON for `JIRA.md`'s **Build (latest releases)** section (`.data/releases.json` is also read automatically if present). With `--handoff` it also prints, never to a file, what you do next: the verdicts, the changes made in the app, What to do with the Jira comment and bug filing commands, saved duplicate hits, the history and any report validation warnings.
```
qa-mem report qa-out/tickets/PROJ-1234-speed-limit-form --handoff
```

**`qa-mem prep <project-dir> [<number|KEY>...] [--query <text>] [--repo <dir>]... [--workspace <dir>]...`** — Gathers everything a plan needs in one go (`<project-dir>` is the project folder, e.g. `.`, not the Jira project key): the Jira tickets and comments (read at once, every ticket in parallel), safety rules, the config keys still missing, a new plan's skeleton, the routes and bugs the tickets point at with the top routes' code rules, endpoints and risk, open questions, and, until a ticket has a run (or its Jira text changed since), every mapped route and known bug. Its `source` block holds what the dependency trace starts from: the source folders (each `--repo`, `sourcePaths`, the code map's and the project, with their git branch, commit and `dirty`), the code-map rows the tickets name, the pages sharing their endpoints (an endpoint too many pages call is named apart), `sibling_commits` (each ticket's repos under config `sourceRoots` or a `--workspace` folder whose commits name it, newest 3), and `suggested_locations`: affected locations earlier plans confirmed on those pages or from a file the text or those rows name, each with its freshness and whether its repo is now on another branch (`branch_mismatch`), to re-confirm in the source. With `--query` instead of tickets it plans from a description: no Jira call, no plan state.
```
qa-mem prep . 1234
qa-mem prep . 1234 --repo ~/work/traffic-api
qa-mem prep . --query 'zone end date must be after start'
```
`prep` and `trace-context` gather one ticket bundle: memory looks up your `--query` words first, then the tickets' text. Each `prep` logs how big each block it printed is, and each part of its `source` and `context` blocks, to the plugin log (`bundle_size`, once `qa-out/` exists: names and byte counts, never their text); `qa-mem plugin-log export` shows the largest.

**`qa-mem trace-context <project> [--tickets K1,K2] [--query <text>] [--repo <dir>]...`** — `/qa-sdet:qa-plan --trace`'s starting point, in one read-only call (it needs `--tickets` or `--query`): the source folders to trace (each `--repo`, `sourcePaths`, the folders the code map knows, the project; each once, with its git branch, commit and whether it has changes; a configured or mapped folder that is gone is a warning, a `--repo` that is no folder a usage error), the tickets read from Jira with read-only `acli` (`acli: false` with the reason when it is missing or signed out), memory's context for the words (routes, facts, bugs, decisions, freshness-checked `prior_traces`), the code-map rows of every area that match them (frontend, backend endpoints no page calls, tests), the top pages' cards, blind spots and code rows, `qa-rules.md` and any warnings, secrets scrubbed. It never creates or changes the memory DB (none, or an unreadable one, is said in the output), makes no `qa-out/` and runs `git status` without refreshing any index.
```
qa-mem trace-context . --query 'speed zone form' --repo ~/work/traffic-api
```

**`qa-mem consumers [<file|identifier>...] [--repo <dir>]... [--ticket <KEY>] [--workspace <dir>]... [--dirty] [--route <route>] [--down] [--save <run-folder>]`** — The consumer finder, where a plan's dependency trace starts: from the files a change touches (or an identifier: the files that export it, else every file that names it) it climbs the frontend importers (JS, TS, Vue, Svelte: static imports, literal `import('...')`, re-exports, tsconfig/jsconfig `paths`, index barrels) to the route files. A barrel passes on only the names it re-exports (a page importing just `DataTable` from it is not reached through `TimingBadge`); a namespace import takes them all. The climb stops at a file that defines a component the router names (found from the code map's route rows and router-looking files: a name or folder with "rout", a router call or `RouteObject`; a child route's path, object or `<Route>` tag including custom `*Route` wrappers, joins its parent's; lazy and inline HOC wrappers around a page are seen through) and at the app shell. A changed GraphQL resolver (C# or Java: its public methods and GraphQL names) crosses to the operations that select its root field, in `gql` literals, codegen `use<Op>Query`/`<Op>Document` exports or imported `.graphql` files (an endpoint `POST /graphql#<Op>`). On a `sectionHosts` page, a component a dispatcher picks by tree title (`case 'I/O':`, `{ 'Entry/Exit': Panel }`) gives that section's route from memory, else the host route, with `section_key`, the title as written.
It prints JSON: `repo_heads` (each `--repo` folder's HEAD, read from `.git`), each reached `routes` entry with its component, file and `chain` (seed first; `chains`, up to 8, when several files lead into it) and, for a module route the app shell shows at a shell route of its own (the code map's `module <id> at <route>` rows), `shown_at`, those shell routes, the `shells`, the `endpoints` a handler seed serves with their `callers`, and `unresolved`: a dynamic import built from a variable that may load a reached file, an alias it can't resolve that may name one, a reached file with no route above it, a route whose component no file defines, a seed outside the `--repo` folders (never read) or naming nothing, an endpoint no frontend file calls (`endpoint`), a page chooser with no router library the change reaches (`custom-router`), and with `--ticket` the backend source files (`.cs`, `.java`, `.py` and the like) its commits change, which the walk does not read, and the backend or frontend source they change outside every `--repo` folder, such as the rest of a monorepo given as a subfolder (`change-not-read`, one per ticket, naming 3 files and counting the rest; tests (by a test folder or a test file name, never a test word inside a component's name such as `SelfTest.tsx`), fixtures, generated code, styles, data, docs and backend files in a folder the scan skips, such as `vendor` or `obj`, never count, though a `bin` folder's scripts do).
With `--ticket`, the sibling repos (the git repos directly under each `--workspace` folder and config `sourceRoots`, each asked once, 6 at once, 3 s each) whose commits name the key join the `--repo` folders, the newest 3 (`siblings`: each repo with its 5 newest such commits, and how many `more`); one git can't read in its 3 s is a `history-not-read` discovery gap. `--dirty` seeds the source files changed or added and not committed, an uncommitted backend file read as a committed one (crossed, else `change-not-read`); never without it: a `--ticket` no commit names in a tree with such files is a `dirty-tree` discovery gap naming them. Same seeds, same output. Read-only: it reads only the `--repo` folders (a ticket's commits may name changed files outside them, which it never reads), the memory DB, which it never creates, and (`--ticket`, below) Jira; `--save` writes the same JSON to `<run-folder>/.data/consumers.json`, whose unresolved spots REPORT.md counts as discovery gaps; the plan lint names each of its routes the plan neither maps nor rules out, in the dispatch gate's words. A plan names a page by its shell route, the one `dispatch` opens: a route the plan names, or one of its `shown_at` routes, accounts for it, and the lint warns (nothing refuses) when the plan names a reached page by its module route ("write /traffic/zones").

The endpoint crossing: a backend handler, given as a seed or reached by the climb (a service it `require`s or imports), crosses to the frontend instead of climbing on. Its endpoints are the code map's backend rows for its file, else the express-style routes it defines (`router.put('/api/x', ...)`, on any receiver the scanner takes as a server's: `router`, `app`, `server`, `fastify`, `v1`, `api_router`, `blueprint`). Their callers are the frontend files whose calls in the code map name the same endpoint, and the frontend strings naming its path: a call's first argument (`fetch(`/api/zones/${id}`)`, with the call's method), or any other string (a link, a constant) that holds the whole path. A call through a helper that adds the path's front (`request('zones')`) is matched only through the code map. The climb goes on from those files. A backend file with no endpoint of its own climbs its importers like any file, so a changed service reaches the handlers that use it and crosses there; the services a handler calls (downward) are not followed.
```
qa-mem consumers src/state/terms.jsx labelFor --repo ~/work/traffic-ui --ticket PROJ-1234 --save qa-out/tickets/PROJ-1234-agency-label
```

`--route <route>` (alone: no seeds, `--ticket`, `--workspace` or `--dirty`), qa-explore's trace: from a page instead of a change. Its folders are each `--repo`, config `sourcePaths` and the code map's (`--repo` optional). It finds the page's route files (a shell route through its module page, a section route through its host page), walks down their imports to the modules the page uses, then up from each to every other page that imports it, and matches the page's GraphQL operations and REST calls against every other page's, across apps. A module, barrel or operation that reaches more than 8 routes and more than half the routes of the apps that reach it is a hub (a root store, a shared primitive library, the signed-in user's query): the walk stops there and lists it in `pruned_hubs` (`file`, `routes_reached`, `kind`). It prints `mode: "route"`, `route`, `entry_files`, `components` (each with its `chain` from an entry file), `shared_operations` (each with its `callers` and their `routes`), `routes` (the other pages, as `--ticket` lists them, with the `operations` they share), `pruned_hubs`, `unresolved` (a `section-host` spot for a section route: read the host's section tree; a `route-entry` spot when no file is the page's) and `repo_heads`. A `--ticket` walk never stops at a hub.

`--save` keeps a route's walk as `.data/consumers-routes.json`, apart from a ticket's walk in `.data/consumers.json` (a folder's older route walks in `consumers.json` are still read, and join the next one saved); a second route's walk saved to the same folder joins the first (`targets`: each route's walk whole, the same route again replacing its own; beside them every walk's `routes` and `unresolved`, each entry once, the `repos`, and each repo's oldest `repo_heads` value), so an exploration of several pages keeps every page's walk; a target page no walk reached reads as no saved walk.
```
qa-mem consumers --route /zones --save qa-out/runs/2026-12-06-explore-zones
```

`--down` (a separate read-only command with `--route <route>` or file/identifier seeds; never combined with `--save`, `--ticket` or `--dirty`), for building a **Component profile**: walks downward through the hub-pruned frontend component subtree (co-located components first, GraphQL operations and root fields, REST endpoints (made through an export the page uses), capability/version flags and local gate signals, deduplicating repeated alias specs) and then runs a bounded multi-hop backend/schema chase (up to 6 hops and 25 files across `--repo`, `--workspace` and config `sourceRoots`, skipping test projects, migrations and unanchored DTOs, ranking resolvers/controllers/validators first and recording `matched_term` per file) following GraphQL resolvers (attribute-marked or a code-first `Mutation`/`Query` class) -> outbound REST clients (typed `...Client` and `...Api` interfaces too) -> controllers, minimal-API endpoints and services -> a command or query built with `new` to its FluentValidation/DataAnnotations validators -> entity capability getters and versioned JSON schemas. A validator's entry carries `rules`: the fields, comparisons and messages its checks name. What the chase could not follow is a `backend.unresolved` spot, never a silent stop: an operation or endpoint no resolver or handler answers, an outbound route no other file serves, an injected class that is not found (`missing-implementation`), a URL built at run time (`dynamic-endpoint`), a cap reached. Prints `mode: "down"`, `entry_files`, `components`, `operations` (`{operation: [root_fields]}`), `endpoints`, `capability_fields` (at most 30, the ones that gate by what a target supports or runs first; `omitted_capability_fields` counts the rest), `local_gates`, `pruned_hubs`, `related_pages`, `backend` (`repos_searched`, `files`, `shared`, `unresolved`, `capped`) and `unresolved`. `backend.shared` is who else uses what the page's own server chain reads: for up to 6 repositories, services or clients a file of that chain has injected (a validator's first), the other server files that name one and serve endpoints (`serves`: an ASP.NET or Spring controller's routes, a minimal API's), or that stand in front of a handler, validator or service that does (`through`, one step); a type more than 30 files name is a `shared-hub` spot instead. `related_pages` (at most 12) crosses those endpoints back to the frontend: each other page whose own modules use the export that calls one (the declaration around the call, through a helper its file keeps to itself; one in this page's own modules when this page uses none of those exports), with its `route`, `component`, `endpoint`, `via` (the server file), `shares` and `read_by`. It is where a record this page picks by number or name is set up, shown or picked too, with no import between the pages; an endpoint only a gateway or resolver calls gets no row.
```
qa-mem consumers --down src/commands/QuickCommandDialog.tsx --repo ~/work/traffic-ui --workspace ~/work
```

With `--ticket <KEY>` the commits on HEAD in each `--repo` folder whose message names the key (a whole word, any case: `PROJ-12` is not `PROJ-123`) seed the walk too, with the source files they changed; the output's `ticket` block lists each `commit` with its `subject`, `files` and `seeds`.

Narrowing: a JS or TS file one such commit changed, whose changed lines all sit in whole top-level exports of the commit's own version (`git show <sha>:<path>`, with its `git show --unified=0` lines), seeds only those, with every export that reads one of them in the file as it is now (`changed_exports`): its importers of other names are not reached. A later change (`git diff` since the commit, against the file now) keeps that only when it sits in other whole exports. Module code, a type, an import alone, a deletion between statements, a later change to one of those exports, to module code, a type or an import, one of those exports renamed or gone since, a second commit of the ticket, or a version git can't give or too large to read seeds every export.

When no commit names it, one read-only `acli jira workitem view <KEY> --fields '*all' --json` reads the pull request count of Jira's Development field (`pull_requests`; acli can't read the pull requests themselves): a count above 0 is a `change-not-local` discovery gap (the change is not in the local source); no count (no acli, a failed read, no Development field) leaves the named seeds alone, with no gap. A `--repo` folder in git whose `git log` fails or times out is a `history-not-read` discovery gap (its commits are unknown, so Jira is not asked), and a changed frontend file the walk has no file for (deleted, too large to read, or a template such as an Angular `.html`) is `change-not-read`. Only `git ls-files`, `git log`, `git show` and `git diff` run, and `git rev-parse` for where a folder sits in its repository once a commit names the key, or for a folder whose `git log` failed.

A changed `.graphql` or `.gql` document seeds the files that hold or call its operations (relative importers, codegen exports, `gql` literals, the code map's `POST /graphql#<Op>`); a document with none (a schema, fragments alone, one imported through a path alias) is `change-not-read`.

**`qa-mem inbox <project> [--stdin]`** — `qa-inbox` in one call: the inbox search (`inboxJql`) into the inbox table and INBOX.md, automatic local reconciliation between `qa-out/tickets/` and `qa-out/archive/` by each local ticket folder's Jira status (archiving the folders of done tickets and restoring those of tickets open again and assigned to the signed-in user, read with a second `key in (...) AND assignee = currentUser()` search, before computing `Last QA`, updating memory DB paths and `qa-out/README.md`), and the filed bugs' Jira states into memory (as `bug-sync`), with read-only acli searches run at once. A folder of several tickets (its plan's) is archived only when every one is done, and restored when any is open again and assigned to the user; the status searches ask 50 keys at a time, and a key Jira refuses alone (deleted, moved, hidden) is named in an `archive:` or `bug-sync:` line while the others are read. With `--stdin` it reads the Jira search JSON from stdin instead: it can verify neither the assignee nor the unlisted tickets' status, so it restores and archives nothing (the `archive:` lines say so), printing like the one call, all on stdout.

### 7.9 Run tools (agents run these; you rarely need them)

These are the building blocks the skills and explorer agents use during a run.

| Command | What it does |
|---|---|
| `qa-mem rundir <project> (--keys KEY [--title <text>] [--rename] \| --route <route> [--prefix plan-] \| --label <text> [--prefix plan-]) [--init-explore [--title <text>] [--objective <text>] [--target <route>]...]` | Makes or finds the run folder; a ticket's is `qa-out/tickets/<KEY>-<slug>/`, its slug from `--title` (bare `qa-out/tickets/<KEY>/` without one), kept when the title changes unless `--rename`; a legacy `qa-out/<KEY>/` takes its slug once a title is given, and a legacy `qa-out/<KEY>-<slug>/` at qa-out's top moves into `tickets/` on its next call (said on stderr; while a run works in it, it is used where it is and moves on a later call); a ticket's one folder in `qa-out/archive/` moves back into `tickets/` (two are refused); `--init-explore` also writes an exploration's `plan.json` (`--objective`: its charter; `targets`: the `--route`, or with `--label` each `--target`, the title their list unless `--title`), its run approvals reviewed with nothing to approve |
| `qa-mem marker start <project> [--faults]` / `marker stop <project>` | Marks a run as active (and whether it may inject faults: its brief says so) |
| `qa-mem dispatch <run-folder> --route <route> [...]` | Prepares one explorer: its brief with the cases it gives (`cases:`, the ones `qa-mem case`, `run-cases` and the stop check take: a module page's on its shell and module routes alike, with `--open-record` the list page's too), rules and page card; refuses while another run's marker is live, a bare `/:id` route without `--open-record`, in ticket mode a plan with a gap (including missing, failed or stale `live_checks`: one whose `route`, `check` or `expect` was edited after its precheck is missing until precheck runs again; or a case citing an open `Q<n>` with no `assumption`, each listed), in explore or spot-check mode a plan whose approvals or `live_checks` for this page are undecided/unmet, and a spot-check with no case to run (none on its route, or each with a result: `--cases` or `--all` runs them again); auto-drops legacy read-only `target_scope` items (logged to `plugin-log.jsonl`); `--mode spot-check` checks one traced component only; `--mode precheck` runs a read-only pass before approvals for the route's declared `live_checks` (forcing `MAY CHANGE: nothing`, skipping the dispatch gate and `run-*.json`); cases already recorded via `qa-mem precheck-block` are held back on default dispatch; it prints `warnings` when the plan lint names something for its given cases or when `--focus` adds stop conditions not backed by `qa-rules.md` (never a refusal); an exploration's plan runs its `targets` in explore mode and any other route of it as a spot-check unless `--mode` says otherwise, and refuses a spot-check with no case on its route |
| `qa-mem browser-open [--session qa\|qa-login] [--headed] [<url>]` | Opens qa-sdet's signed-in browser |
| `qa-mem page-start <url>` | Explorer's first step: open the page (in a fresh tab of the browser the last page left open), check sign-in, read the build, look for broken output (in explore mode also map the page's states and links into this attempt's run file: a page dispatched again keeps every one, whatever its earlier attempt's file listed; a section's URL opens its host page and prints its click path, `sectionHosts`): after the open, one browser call (a `url` or `header` build source is read through the browser's own request, so the page's request list doesn't show it) |
| `qa-mem teardown <project> <run-folder> <slug> [--no-index]` | After each explorer, in one call: saves the browser signals and closes the browser of an explorer that ended without finishing (a finished explorer's browser stays open, warm with its sign-in, for the next page or run; a dead sign-in closes it), stops the run marker, writes the report (reading the folder once), prunes, and prints REPORT.md's result line and What to do next, the handoff's head (status, changes, What to do, validation warnings), any `REPEAT BLOCKED:` diagnosis line (with recent run denial/tool-failure counts when a case stays `BLOCKED` across attempts) and `next-action` |
| `qa-mem api-probe <GET\|HEAD\|OPTIONS> <url> [--header 'Name: value' ...]` | Sends one API read from the signed-in browser |
| `qa-mem probe broken\|map\|narrow\|dark\|keyboard \| probe canary <typed text> \| probe rows <css of a row>` | The explorer's read-only page checks, in the page and each shown iframe: broken output (`NaN`, leaked keys, `0 … shown`, raw timestamps, over 100%, unnamed controls, covered controls), the page's links and in-page states, the same at a phone's width (the window size put back), text that is hard to read in light and dark mode (the scheme put back), the page walked with real Tab and Shift+Tab presses (the focus order, a control that shows no change when focused, a clickable control Tab never reaches, a keyboard trap, focus leaving an open dialog, Shift+Tab not retracing the order; never Enter, Space or a click), where typed text shows and whether its markup became elements, and rows in the order shown. One browser call each, every frame read at once. One JSON line |
| `qa-mem body-check <run-folder> --slug <slug> <#> \| --all` | Reads response bodies for hidden errors or leaks |
| `qa-mem case <run-folder> --slug <slug> <TC-id> PASS\|FAIL\|BLOCKED\|QUESTION\|NOT_RUN --note '<line>' [--check <text>]... [--evidence <png>...] [--unannotated] [--evidence-error '<why>'] [--bug <id>] [--assumption Q<n>] [--blocked-by <reason>]` | Records one test case's result in the run file as the case ends (`--check`: repeatable concise recorded execution bullets — setup, screens/controls, inputs/boundaries, comparisons, save/reload/cleanup — refused on NOT_RUN and used by `JIRA.md`; `--assumption Q<n>`: records the open question id whose assumption judged a PASS or FAIL case, rendered as `(on assumption Q<n>)`; a BLOCKED case says why with `--blocked-by`, one of approval, declined, precheck, setup, compatibility, sign-in, page, bug (with `--bug`), person, rule or other, which REPORT.md words plainly; `--evidence`: repeatable screenshot paths for PASS/FAIL/BLOCKED/QUESTION, matching `TC-<n>.png` or `TC-<n>-<slug>.png`, or a FAIL's own `--bug BUG-<m>` image `BUG-<m>[-<slug>].png`, in any letter case; records per file in `evidence_annotated` whether it is an Annotated image (one that is no whole PNG is plain), alongside `--unannotated`; a plain one is marked "(not highlighted)"; `--evidence-error`: why capture failed, without flipping PASS) |
| `qa-mem precheck-record <run-folder> <TC-id> <index> pass\|fail\|error --observed '<line>' [--busy '<range>']... [--candidate '<record>']... [--tenant <name>] [--build <build>] [--tz <IANA>]` | Records one live check's read-only precheck observation in `.data/precheck.json` (used by `--mode precheck` explorers; `--busy` records observed busy windows or `always` (a 12-hour clock is read; one with no date counts as busy at that time every day), `--candidate` records eligible alternate records, `--tenant` the tenant it was read on (a result on another tenant than the check names is no result for it), `--tz` saves the agency's observed IANA timezone; ADR 0005) |
| `qa-mem precheck-block <run-folder> <TC-id> [--note '<line>']` | Coordinator-only: records a case whose live precheck failed as `BLOCKED` (`blocked_by: precheck`) in `.data/run-precheck.json` without spending an explorer run (default `--note` uses the failed check's observed text) |
| `qa-mem precheck-plans <run-folder> [--tz <IANA>] [--json]` | Coordinator-only: builds 2–4 complete resolution plans per failed or stale precheck blocker (exact changes, concrete target, earliest task-sized conflict-free window (5 min single live action, 10 min multi-step/due-task run) in the agency timezone for live device effects — or `n/a (saved-record change)` with no window for non-due saved-record changes — respecting `qa-rules.md` or `"no window possible"` plus concrete alternatives, baseline, cleanup, residual risk, unblocked cases, always ending with `"Skip: run read-only, accept BLOCKED"`) and formats the full plan table to display above `AskUserQuestion` / `qa_ask`; saves the plans it shows in `.data/precheck.json`, in place of any shown before, as the ones `precheck-apply` applies; an unreadable `.data/precheck.json` is left as it is: the plans are printed, nothing is stored, and it says to run the precheck again |
| `qa-mem precheck-apply <run-folder> <TC-id> <plan-id> [--tz <IANA>]` | Coordinator-only: applies the user's chosen resolution plan (`P1`..`P4`) directly to `plan.json` (filling concrete `target`, `parameters` — omitting `window` for non-due saved-record changes — `cleanup` and `reviewed: true`, on a new item when its approval item names other cases too, which keep it as decided, or recording `BLOCKED` via `precheck-block`, or moving the case `out_of_scope`) so dispatch needs no further question; a parameter the rule requires that no plan works out (an `approver`) stays blank, so dispatch asks for it. It applies the plan `precheck-plans` showed: drafted again, the pick's window is solved again for the clock (the output says when it moved), and anything else that differs (its action, target, parameters or cases, the approval it writes but its id, the reason or cases it moves out of scope or blocks, the words it was shown in) or a blocker that is gone is refused (exit 2) with `plan.json` left as it is and the fresh plans printed and saved. `<TC-id>` is a blocker's id as `precheck-plans` prints it (its first case's id, or its approval's id when two blockers start with one case), or a case only one blocker holds (a case of several is refused, naming their ids). Refused too, nothing written: no plans shown yet, or an unreadable `.data/precheck.json` (run the precheck again) |
| `qa-mem record <run-folder> --slug <slug> '<json fragment>'` | Adds bugs, questions, notes, coverage and the rest to the run file (refuses a bad one, file unchanged; a case in it is one its brief gives, as `qa-mem case` takes) |
| `qa-mem run-cases <run-folder> --slug <slug> --steps '<json>'` | Any run's given cases (none given, or a `--mode precheck` brief: refused): runs them from one step script (with approved MAY CHANGE lines, one case a call and no click/drag/check/uncheck/select by ref), sweeps call bodies before navigations, runs inline `{"capture": "<slug>", "target"?: ..., "label": "<text>"}` steps, and prints check values, end page, and case screenshot(s) (a failing case's only: a passing case keeps none, its `capture` images removed, an earlier call's too; capture failures print `image_error:` without failing a case). A step acts as a person: `["type", "<locator>", "<text>"]` clicks, clears with Control+a/Backspace only when filled (not with `--append`), and types key by key; `fill` is refused. Steps between navigations run as one browser call (actions wait for started requests and debounced updates; checks poll every 100 ms; no snapshots between steps). Failed steps say why with a locator hint |
| `qa-mem finish <run-folder> --slug <slug> [--close]` | Saves the browser's errors and requests, lists only what still needs a look, then closes the run (the browser stays open, warm, for the next page or run; it closes itself after `sessionIdleMinutes`, default 8 hours) |
| `qa-mem evidence <png> ([--selector <css>]... [--locator <pw-locator>]... [--ref <ref>]... \| --no-box) [--keep-raw] --label <text>` | Screenshot with target region(s) boxed in red (a white-edged band outside each box, just inside it where the band would leave the image; or `--no-box` label-only) and descriptive top strip (a label of 5 to 200 characters, in any script); handles nested scroll, iframes, shadow roots, open dropdowns, clipping, occlusion, and blank-frame checks (a one-colour image with a box is refused; with `--no-box` it is kept, `blank: true`: a page that went blank); a `--selector` matching several shown elements is refused with their count; saves unmodified copies to `.data/raw/` for `BUG-*.png` or `--keep-raw` |
| `qa-mem console-card <png> [--match <text>]` | A bug's console errors on the open page since it last loaded (redacted) as an Annotated image: each message with its source and count |
| `qa-mem audit-bugs <run-folder>` | Checks bug drafts and repro specs are complete |
| `qa-mem ingest <run.json> \| ingest <qa-out or run folder>...` | Loads one run file into memory; given folders, every changed run file and code map (the SubagentStop hook runs this) |
| `qa-mem trace-out <project> (--keys K1,K2 [--title <text>] \| --label <text>)` | `/qa-sdet:qa-plan --trace --save`: prints a fresh path `qa-out/traces/<YYYY-MM-DD>-<slug>.md` for the report (the ticket's folder name, the keys joined, or the label's words; `-2`, `-3` on a clash, never an existing file or link), making `qa-out/traces/` owner-only and `qa-out/` git-excluded; refuses a link or file in their place. The file itself is the skill's to write |
| `qa-mem trace-save <project> (--stdin \| '<json>')` | `/qa-sdet:qa-plan --trace`: persists structured, secret-scrubbed trace knowledge (`title`, `summary`, `routes`, `flow`, `files`, `hints`, `consumers`) anchored by disk SHA-1 hashes into `trace_knowledge`/`trace_hints` (coordinator only; a file is `{"repo", "src"}`, a path inside a known folder, or an absolute path, placed in the repository it names, a known folder or its git repository; skips cleanly on `dirty` repos, and with zero placed files answers `stored: false` with a `fix` that says how to name one) |

### 7.10 Plugin log

**`qa-mem plugin-log ...`** — The same as `/qa-sdet:qa-feedback`:
- `note [--kind bug|nuisance|idea] [--severity low|med|high] <text>` — log a note
- `show [--limit N] [--type TYPE] [--run RUN]` — recent events, every type with a one-line detail; `--run` one run folder's
- `analyze [--all] [--since <ISO|Nd>] [--json]` — the whole log (an export hides nothing from it; `--since` a window) read as runs, then findings in three tiers, each with its evidence and what to do: **confirmed problems** (a hook that crashed, a run file that never came, a stop check left open, memory or the report losing part of a run, a hung browser, a build that is never read, a `qa-mem` command that keeps failing, a damaged or trimmed log), **suspected issues** (many runs ending before COMPLETED, one page that keeps failing, the same call failing or denied again and again, loops, repeated stop-check bounces, a newer plugin version doing worse, slower browser fallbacks, bug drafts failing the audit) and **improvement opportunities** (waits for Claude Code's permission check, time after a ticket's cases, slow or flaky verbs, prompts over Haiku's 100K price step or missing the cache, browser output filling the prompt (whole-page snapshots, a long output, many image reads), files that keep failing their check, notes left about the plugin). A failed `qa-mem` call that is logged twice counts once. Routes and run names stay as they are: it is for this machine. `--json` prints the same as JSON
- `export [--all] [--since <ISO|Nd>] [--preview] [--stdout] [--clear]` — anonymized digest, with the findings anonymized under Diagnostic Findings; `--since` leaves the export cursor alone (older events still come out in the next plain export); `--clear` then drops the events it reported from the log. A digest says when the log was trimmed past the last export
- `clear` — empty the log
```
qa-mem plugin-log show --limit 20
qa-mem plugin-log analyze --since 7d
```

---

## 8. Config

Settings live in `~/.config/qa-sdet/config.json`. `/qa-sdet:qa-setup` creates it.

```json
{
  "app": "traffic-ui",
  "qaBaseUrl": "https://qa.example.com",
  "allowedHosts": ["qa.example.com", "api.qa.example.com"],
  "ssoHost": "login.microsoftonline.com",
  "jiraProject": "PROJ",
  "jiraKeyPrefix": "PROJ",
  "buildSource": {"type": "selector", "value": "footer .version"},
  "sourcePaths": ["/home/you/work/traffic-ui"]
}
```

| Setting | Means |
|---|---|
| `app` | Your app's name (names the memory file) |
| `qaBaseUrl` | The QA app's address |
| `allowedHosts` | The only sites qa-sdet may open or call; a listed host also covers its subdomains, so never list a domain production sits under |
| `ssoHost` | Your sign-in page's host |
| `jiraProject` / `jiraKeyPrefix` | Your Jira project and ticket prefix |
| `buildSource` | Where to read the build number (a page element, a URL, or a header) |
| `sourcePaths` | Source folders for `qa-init` |
| `sourceRoots` | *(optional)* folders holding sibling repos (`/home/you/work`): a ticket's commits there bring the repo into its plan |
| `browser` | `chrome`, `msedge`, `firefox` or `webkit` (asked on first run) |
| `inboxJql` | *(optional)* your own Jira query for the inbox |
| `jiraAcField` | *(optional)* the Jira field that holds acceptance criteria |
| `jiraBugAcField` | *(optional)* the field of a new bug that `qa-bug` fills with its acceptance criteria (they are in the description either way) |
| `jiraBugLinkType` | *(optional)* the Jira link type (e.g. `Blocks`) the filing commands use to link a new bug to its ticket; unset, no link command is printed |
| `subagents` | *(optional)* each subagent's model and effort, per platform (Models) |
| `sessionIdleMinutes` | *(optional)* how long the warm QA browser waits unused before it closes (default 480; 0: until `qa-mem session-close`) |
| `jiraBaseUrl` | *(optional)* your Jira site, e.g. `https://your-org.atlassian.net`: REPORT.md links ticket keys and `JIRA.md` links existing defect Jira keys to `<jiraBaseUrl>/browse/<KEY>` |
| `mapRoute` | *(optional)* the route of a map page: the explorer tests the controls and calls around its canvas, which page snapshots can't see |
| `releaseTemplates` | *(optional)* release name patterns `REPORT.md` adds to the tested build line (never used in `JIRA.md`, which uses only externally verified release metadata) |
| `devRoutes` | *(optional)* extra mock or dev route segments to keep out of the code map, and routes to keep anyway |
| `sectionHosts` | *(optional)* the pages of an app whose sections never change the URL: each section then gets its own memory, named by its click path |
| `explorerReferenceFiles` | *(optional)* exact `.md` files under `~/.claude/skills/` (a reference skill's pages) the explorer may read at once; unset, it reads none of them on its own |
| `timezone` | *(optional)* IANA timezone name (e.g. `America/Chicago`) used as fallback for agency time windows when precheck has not observed one |
| `pluginLog` | *(optional)* `false` turns the plugin log off |

**Safety rules for your app (optional):** create `qa-rules.md` in your project with one rule per line, like `never click Confirm`. Every run's explorer is told to follow them; they are an instruction, not a guard check. Only the first 8000 characters reach the explorer, and a `qa-rules.md` that is a symlink is ignored (`qa-mem doctor` warns about both).

---

## 9. Safety, in plain words

qa-sdet has a guard that checks QA work before it runs: every call of its explorers and mappers, every call while a run is on, and any command that uses `playwright-cli`, `qa-mem` or qa-sdet's data folder. The rest of your work in Claude Code is left alone. It will **not**:

- **Write to Jira** during QA work. It only reads. You file bugs and post comments yourself, using the commands it prints, or with `/qa-sdet:qa-bug`, which creates a bug ticket only after you approve it word for word and confirm. Outside QA work, a Jira change you ask Claude for goes to Claude Code's own permission check.
- **Leave your QA app.** The browser and `qa-mem` only open and call the hosts in `allowedHosts`, and the explorer's `curl` or `wget` must target them too. Other network commands (in your session, and the explorer's `dig`, `git clone` or `python3 -m <module>`) go to Claude Code's own permission check.
- **Read your cookies or login.** Your sign-in stays inside qa-sdet's own browser profile, and commands that name it are denied (a command that walks your whole home folder, such as `grep -r x ~`, is not blocked).
- **Delete its memory.** The memory database is protected; when Claude runs one of the big forgets, you are asked first (typed in your own terminal, they run at once).
- **Let the explorer write outside `qa-out/`.** The explorer, the agent that tests a page, writes its evidence and notes anywhere in your project's `qa-out/` folder, live run or not, but never outside it, and never over the run files, plans and reports qa-sdet keeps there. It reads no secret (`.env` files, keys, your sign-in). It is told to test like a user and not to read your code: a script or a read of your code that it tries anyway goes to Claude Code's own permission check (in Pi, it is refused).
- **Change data through the API** from the browser: an `eval` that calls `fetch` with a written-out POST, PUT, PATCH or DELETE, or uses `XMLHttpRequest` or `sendBeacon`, is denied (a method built at run time is not seen), and `qa-mem api-probe` sends reads only (GET, HEAD, OPTIONS). A `curl` write to an allowed host is not blocked by this; it carries no QA sign-in.

It also changes nothing in your app's data unless you approved that change for the run: it asks you before it starts (the plan's `approvals`), and a test that needs a record you did not approve is reported as blocked, never set up on its own. This one is a rule the explorer follows, not a guard check.

Screenshots and videos can't be scrubbed of private data: look at them before attaching to Jira.

Full detail: the Safety and Privacy sections of the [Technical reference](#technical-reference).

---

## 10. Troubleshooting

| Problem | Fix |
|---|---|
| Auto mode keeps blocking qa-sdet | Run `/qa-sdet:qa-setup`, or type `! qa-mem setup-permissions --apply`, then restart Claude Code |
| A run says you're signed out | Run `/qa-sdet:qa-login` again, then continue: `/qa-sdet:qa-run <key> --resume` for a ticket, rerun `/qa-sdet:qa-explore <pages>` for an exploration |
| "browser profile in use" | `qa-mem session-close`, then retry (it closes this app's browsers from whichever project folder opened them) |
| `qa-mem: command not found` | Use `python3 <plugin folder>/bin/qa-mem` instead. The plugin folder is the `installPath` in `~/.claude/plugins/installed_plugins.json` (a marketplace install lives under `~/.claude/plugins/cache/`, for example `~/.claude/plugins/cache/qa-sdet/qa-sdet/<version>`); for a local clone, the clone's own folder |
| Something else is broken | Run `qa-mem doctor` and follow each `FIX` line |

Still stuck? Log it: `/qa-sdet:qa-feedback note --kind bug "<what happened>"`, and check `/qa-sdet:qa-feedback show --type denial` for blocked commands.

---

# Technical reference

The full detail behind sections 1 to 10: every flag, file, rule and limit.

## Install (per machine)

**Needs:** Linux, Claude Code, Python 3.12+ as `python3` (hooks run it) with sqlite3's FTS5 (distro Pythons have it; the memory DB's search uses it), and `playwright-cli` (`npm i -g @playwright/cli`).
**Optional:** `acli` signed in (`acli jira auth login`) for Jira reads, `git` for repo-aware code scans and `.git/info/exclude`, and Pillow for a text label in a strip above evidence screenshots, beside the red box drawn on the page (without it the browser outlines the box in the screenshot itself, with no label and no `.data/raw/` copy, and the blank-page check, which refuses a one-colour image with a box, is off: it needs Pillow; `qa-mem doctor` and `/qa-sdet:qa-setup` print an install command: `pip install --user pillow`, or, when the system Python is OS-managed (pip refuses it), the package of the package manager they find: `sudo apt-get install python3-pil`, `sudo pacman -S python-pillow` or `sudo dnf install python3-pillow`).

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

### Install in Pi (including GitHub Copilot models)

qa-sdet also ships as a zero-dependency Pi package (`package.json` + `pi/`).

From GitHub:
```sh
pi install git:github.com/rgonzal92/qa-sdet
```

From a local clone:
```sh
pi install /any/folder/qa-sdet
```

To update: `pi update --extensions` (or `/reload` inside Pi after pulling a local clone).

1. Sign in to GitHub Copilot in Pi with `/login github-copilot` (or export `COPILOT_GITHUB_TOKEN`), then pick any Copilot model via `/model` (Claude, GPT, Gemini, Grok, MAI-Code, Kimi, or org/enterprise models).
2. Run `/qa-setup` (all 11 commands work as `/qa-*`, `/skill:qa-*`, and `/qa-sdet:qa-*`). Pi skips Claude Code's `~/.claude/settings.json` allow rules because `pi/handlers.ts` enforces the hooks itself: `hooks/pretooluse.py` on every call that may be QA work (a call outside it, as `guard_paths.in_scope` reads it, starts no Python; anything unclear runs the guard), `hooks/posttooluse.py` on a failure, a QA subagent's write or edit, a file in `qa-out/` or a Bash call during a live run, and `qa-mem ingest` when a QA subagent stops (no hook on a main-session turn).

> **Upgrading from 0.3.0:** a pre-0.4 memory DB is refused with its file path. Move it aside; `qa-mem` creates a new DB and `/qa-sdet:qa-init` maps the code again.

## Commands

| Command | What it does |
|---|---|
| `/qa-sdet:qa-setup` | One-time setup: tool check, Pillow, ticket prefix, allow rules |
| `/qa-sdet:qa-login` | Sign in once in qa-sdet's own browser profile; later runs reuse it |
| `/qa-sdet:qa-inbox` | Up to 50 open Jira tickets (default: assigned to you, or `inboxJql`; at 50 it says the list may be cut), `NEW`, then `CHANGED` (status changed), then the search's order, with local `Last QA` verdicts; archives the folders of tickets done in Jira from `qa-out/tickets/` to `qa-out/archive/` and restores reopened ones, whoever they are assigned to; plus `bug-sync`, which reads Jira only and marks filed bugs `FIXED` in memory; the table saved to `qa-out/INBOX.md` |
| `/qa-sdet:qa-verify 1234 1250 [--review] [--repo <dir>] [--no-trace] [--faults] [--may-change '<what>'] [--resume] [--retest] [--all] [--cases TC-1,TC-2]` | Tests tickets end to end (both workflows below), one after another, each in its own folder `qa-out/tickets/<KEY>-<slug>/` with its own verdict; run again, it continues there: `--retest` reruns only the cases that did not pass (failed, blocked, not run, question) and the passes the last verdict didn't trust, even on a new build; otherwise `--all` or a new readable build runs every case; `--resume` (or no flag) on the same build runs the cases still open and every case of a page a new build's run stopped before, and nothing when none is open |
| `/qa-sdet:qa-plan 1234`, a `qa-out/` folder, or `"text"` `[--analyze-only] [--no-trace] [--repo <dir>] [--faults]`; `--trace <feature \| component \| route \| endpoint \| ticket \| "description"> [--repo <dir>] [--save] [--technical]` | The Plan workflow, no browser (`references/ticket-stages.md`): numbered ACs with their pages, risks, known bugs and open questions; the change's dependencies traced through the source into `plan.json`'s `impact_map` (not with `--no-trace`; `qa-mem prep`'s `source` block, `references/feature-trace.md`); then test cases covering each AC and each affected location or its exclusion reason; `--analyze-only` stops before the cases (a `plan.json` of kind `analysis`; never changes a folder that has cases); builds on an analysis and keeps the case ids of a ticket tested before; a plan from text runs with `/qa-sdet:qa-run <its folder>`. `--trace`: read-only trace of one feature through the source from `qa-mem trace-context`, replied as a seven-section plain-English Feature Guide (`--technical` adds section 8 with `file:line`; `--save` writes it to `qa-out/traces/` through `qa-mem trace-out`) |
| `/qa-sdet:qa-run 1234 [--report-only] [--resume] [--retest] [--all] [--cases TC-1,TC-2] [--faults] [--may-change '<what>']` | The Execute and report workflow: runs a plan's cases, page by page (refuses a ticket with no plan or only an analysis, and a plan with a gap until it is fixed; `--cases` for one ticket), then the discovery review of the explorers' leads, `not_tested` lines and questions (one bounded follow-up run for an in-scope gap, else an `impact_map` gap and a question), then `dup-check --all --json --no-report` + behavioral assessment (`--assess`), `audit-bugs` and `report --handoff` with the verdicts and the Jira comment and filing/duplicate commands to run; `--report-only` does only that last part, no browser, on a ticket's, plan's or exploration's folder |
| `/qa-sdet:qa-explore <url \| route \| page name>... \| --changed \| --top N [--faults] [--may-change '<what>'] [--focus '<charter>'] [--no-trace] [--repo <dir>] [--review]` | Exploratory bug hunt on one or more pages (or `--changed` / `--top N` from `qa-mem gaps`) into one report; with no page, offers the top 5; `--focus` narrows to a charter; with local source, a route-rooted trace first and spot-checks of the pages sharing a risky component (`--no-trace` skips it) |
| `/qa-sdet:qa-init [folders] [--full]` | Maps routes, locators, validation rules and endpoints from source into memory |
| `/qa-sdet:qa-bug <draft \| report \| run BUG-n \| ticket BUG-n \| description> [--jira-project <KEY>] [--parent <KEY>] [--link <KEY>] [--label <label>] [--priority <name>] [--no-dup-check]` | A Jira bug ticket from a draft, a report or a description, reviewed word for word, created on your approval (`qa-mem bug-submit`) |
| `/qa-sdet:qa-memory <subcommand>` | Queries or updates memory (`card`, `gaps`, `search`, `bugs`, `bug-status`, `bug-sync`, `stale`, `hash`, `doctor`, `browsers`, `where`) |
| `/qa-sdet:qa-feedback [note \| analyze \| export \| report \| show \| clear]` | Logs a plugin bug, nuisance, or idea to the project's plugin log (`qa-out/plugin-log.jsonl`), views recent plugin events, analyzes the log into tiered findings (`qa-mem plugin-log analyze`), or exports a work-safe anonymized Markdown digest to share for self-improvement (`report`: export, then drop the reported events from the log) |

- **Tickets:** bare numbers use `jiraKeyPrefix` (`1234` → `PROJ-1234`); full keys (`OPS-7`) work too; pass several separated by spaces or commas. Plain requests ("write test cases for 1234", "explore the closures page") also trigger the matching skill.
- **`qa-mem` CLI:** skills call `qa-mem` bare because the plugin's `bin/` directory is on the Bash `PATH` while enabled. Outside Claude Code (or if `qa-mem` is not on `PATH`), run `python3 <plugin folder>/bin/qa-mem`: the plugin folder is the `installPath` in `~/.claude/plugins/installed_plugins.json` (a marketplace install sits under `~/.claude/plugins/cache/`; the exact layout below it is Claude Code's), or a local clone's own folder.
- **No run budgets:** every run goes until it reaches its stop condition; nothing caps browser commands, minutes or turns.

### What `qa-verify` does

`qa-plan` does the first three items below (`--analyze-only`: the first), `qa-run` the last four and the Jira handoff after them (references/ticket-stages.md).

1. **Analyze** each ticket: summary, comments, numbered acceptance criteria (AC), related open Jira bugs, and the change's dependencies traced through the source into an impact map (each location it can affect, with its risk).
2. **Plan** per ticket: scope, approach, risks, out of scope, and test data.
3. **Test cases** `TC-1..n`, each tied to an AC and the affected locations it covers (one with no case says why), with steps and expected results. The initial report is written now (all cases "not run"). `--review` stops here so you can inspect or edit `<run-folder>/.data/plan.json`; reply `go`, or run `/qa-sdet:qa-run` (or `/qa-sdet:qa-verify` without `--review`) to reuse your edited plan.
4. **Test** with `playwright-cli`: one explorer per page, sequentially.
5. **Track** one result per case (`PASS`, `FAIL`, `BLOCKED`, `NOT_RUN`, or `QUESTION`), recording observed behavior, screenshot evidence (or `--evidence-error`) for a FAIL and a case BLOCKED on the page, never a PASS, and any bug found.
6. **Review** what the explorers found beyond their cases: an in-scope gap gets one short follow-up run, anything else a gap and a question in the report.
7. **Report:** `REPORT.md`, re-rendered after every page, with a QA Status per ticket from its verdict: ✅ PASS · ⚠️ PASS WITH NOTES · ❌ FAIL · ⛔ BLOCKED · ⏳ NOT STARTED (rules below).

## Output

```
qa-out/                           in the project (git-excluded, owner-only): everything qa-sdet writes for it
  README.md                       index, newest first: one row per ticket folder and per plan (date, run, verdicts, bugs)
  tickets/PROJ-1234-speed-limit-form/   one folder per ticket (its key and title), reused and updated by every re-run
    REPORT.md                     open this: the stakeholder report: QA Status, ticket, affected locations, cases, defects, questions, not covered
    bugs/BUG-1.md                 Jira-ready bug drafts (the run reply prints the acli command to file each)
    evidence/BUG-1.png            bug screenshots, problem boxed in red (labelled when Pillow is installed; extra BUG-1-<slug>.png supported)
    evidence/BUG-1.webm           60 fps visible-cursor video of the bug's clean-state repro
    evidence/BUG-1-console.png    the bug's console errors drawn as an image (qa-mem console-card; needs Pillow)
    evidence/BUG-1-network.txt    the request and response bodies of the bug's API call (redacted)
    evidence/TC-1.png             case screenshot(s) for FAIL and BLOCKED on the page, never PASS (also TC-1-<slug>.png for multi-step states)
                                  (an image name counts in any letter case: tc-1.png is TC-1's, bug-1-x.png BUG-1's)
    JIRA.md                       the Jira comment for any verdict, or the plan's before a run: `qa-mem report --handoff` prints the command to post it
    repro/BUG-1.spec.ts           Playwright spec that fails while the bug exists
    scratch/                      the explorer's throwaway snapshots and screenshots (removed on teardown)
    .data/                        machine files: plan.json, precheck.json (live precheck results and the resolution plans last shown), consumers.json, consumers-routes.json, releases.json (optional external release metadata), run-<page>.json, requests-/console-<page>.log, probes-<page>.jsonl, trace-<page>.jsonl, history.jsonl, raw/ (unmodified BUG-* originals, excluded from reports & Jira; temp snapshots pruned on teardown), prior-evidence/ (a case's earlier images, moved there when `dispatch` gives the case again, put back if its earlier result is kept: linked, or copied on a disk with no hard links)
  tickets/PROJ-1250-incident-list/
  archive/PROJ-1100-old-ticket/   ticket folders whose ticket is done in Jira, archived by qa-inbox (created on demand; restored when open again and assigned to you)
  2026-11-24-plan-speed-limits/   a plan from text (qa-plan): a fresh dated folder each time
  runs/2026-11-24-form/           an exploration (qa-explore): a fresh dated folder each time
  init/                           from qa-init: scan-<area>.json and code-map-<area>.json (only when an area has files to map)
  traces/<YYYY-MM-DD>-<slug>.md   a saved Feature Guide (qa-plan --trace --save): no run folder, never indexed
  bug-drafts/<name>.md, .json     qa-bug's ticket and its staged Jira payload (owner-only, `submitted_key` once created): no run folder
  INBOX.md                        from qa-inbox
  plugin-log.jsonl                plugin self-improvement log: denials, holds, hook/CLI errors, failed calls, lint notes, stop bounces, notices, run summaries, token use, prep's bundle sizes, user notes (secrets masked)
  plugin-digest-YYYY-MM-DD.md     anonymized Markdown digest exported by `qa-mem plugin-log export` / `/qa-sdet:qa-feedback export`
  .active                         the run marker while a run is live
  .scrubbed                       when the secret scrub last went over qa-out
```

A finished run keeps only the folders it used: `bugs/`, `evidence/` and `repro/` are made for each explorer and the teardown removes any left empty, so a ticket with no bugs has no `bugs/`. A ticket's folder is `qa-out/tickets/<KEY>-<slug>/`, named by its key and its Jira title (the title in lowercase words, at most 50 characters; the bare key when there is no title), and reused: its name stays when the title changes (`qa-mem rundir --rename` moves it), a folder named by its key alone in an older version takes its slug on its next run, and one an older version made at the top of `qa-out/` moves into `tickets/` on its next run (its `REPORT.md`, the index and memory's paths follow; until then it is still read and listed there). A re-run (`--resume`, `--retest`, a new build) runs in it and keeps the earlier results in its run files, and `.data/history.jsonl` keeps one line per date and build with the verdict, case counts and bugs.

`/qa-sdet:qa-inbox` reads the Jira status of every local ticket folder's ticket in one read-only search: a done ticket's folder in `qa-out/tickets/` moves intact into `qa-out/archive/` (owner-only, created lazily when first needed) and a reopened ticket's folder moves back to `qa-out/tickets/` before `Last QA` verdicts are computed, only when the ticket is also assigned to you (a second read-only `assignee = currentUser()` search over the same keys; unassigned or someone else's: it stays archived); memory DB draft/sighting paths and `qa-out/README.md` follow every move. Nothing moves when the status search fails, for a ticket it did not return, or for any folder with a live run marker; a folder a stopped session's batch was left in (an expired marker naming it, or a `teardown --no-index` batch nothing ended) has that batch ended as it is archived, its run approvals pending again; nothing is restored when the assignee search fails or with `--stdin`; conflicts never overwrite existing folders (archive collisions get `-2`, restore conflicts skip with a notice). `qa-out/archive/` is excluded from `README.md` and `ingest`; a ticket with no folder in `tickets/` is still found there: `plan-find` names it (`archived_folder`), `qa-mem rundir` moves its one archived folder back (two are refused), and `bug-context --ticket` reads its draft in place.

Each exploration (`qa-explore`) creates a fresh dated folder in `qa-out/runs/`, which the commands print (`rundir`, `inbox`, `plugin-log export`, `codemap-scan`'s `init_dir`); ticket runs made before one folder per ticket stay in their dated folders, are still listed, and nothing retests from them (a ticket tested only there is planned anew in its own folder). The index lists tickets and plans only (an exploration folder an older version left at the top of `qa-out/` is not listed). `qa-out/` (made owner-only) and `.playwright-cli/` are added to `.git/info/exclude` automatically so run output stays out of git. Versions before 0.21 kept explorations, the code map, the inbox and the plugin log in `~/.local/share/qa-sdet-projects/`;
nothing reads it now, so delete it when its old explorations are no longer needed.

## Reading REPORT.md

`qa-mem report` renders `REPORT.md` from `.data/plan.json`, `.data/run-*.json`, the bug drafts in `bugs/`, the saved signal logs, the memory DB (read-only, opened once: each bug's Jira state) and the config; agents never edit it directly. It is the stakeholder report, in the app's words: no command, no path, no code name, no triage prompt, no empty label. Its sections come in one canonical order, unnumbered, each left out when it has nothing to say, so a clean bug fix reads as its result line, Acceptance criteria and Tests. Ids show as the plan gives them (`TC-1`, `AC-1`), a bug by its draft's number (`BUG-1`; with no draft in the folder, by its title) and a question as `Q1` (the number its text starts with, else the next free one; a test's `see Q1` follows its own run's Q1, else the plan's, when that one is renumbered); evidence is linked where it is cited, once, its link text saying what it is (`screenshot`, `bug draft`, `repro spec`).

**A bug's name** is one in every output: its draft's title, else the title its run file gives, put on one line (a run of spaces is one); with neither, it is `untitled`. REPORT.md's What to do next (`Fix BUG-1 (<name>)`) and Bugs, the Jira comment, the handoff's bug entry and the `--summary` of its filing command all say it.

**A plan text written as a list** (a case's `ac`, `expected`, `rationale` or `prerequisites`, an AC's `text`, an affected location's fields) reads as its texts joined with `; ` everywhere: REPORT.md, the Jira comment, the explorer's brief (its `Why:`, `Expected:` and Impact focus lines), the plan lint, the dispatch gate and the trace knowledge memory keeps.

**A draft is read one way** by every reader (REPORT.md, the Jira comment, the handoff, the card's PREVIOUSLY FIXED line, the Jira duplicate search, `qa-bug` on a run's draft): its first `# ` line is its title wherever it stands, and a heading counts by its first word (`## Steps to reproduce` is its Steps). The stop check and `qa-mem audit-bugs` still ask the explorer for `references/bug-draft.md`'s form, and until its title is on line 1 the check of a draft as it is written gives no NOT A BUG or PREVIOUSLY FIXED advice; `qa-bug` takes a report's or a description's title from its first line only.

The title is `# <KEY> — <summary>` (the key a link to `<jiraBaseUrl>/browse/<KEY>` when the config sets a valid `jiraBaseUrl`), else the plan's title. Under it the result line: the QA Status or Outcome (below), `n of m tests passed` (one ticket: its own tests, as its verdict and the handoff count them; a pass kept from an earlier build counted), `Tested X of Y ticket ACs` (whenever the ticket has ACs: `X` cleanly exercised, `Y` across the plan and the ticket's `source_ac_ids`) and the bugs found (`no bugs`); while nothing has run, `Not tested yet` (`Not planned yet` for an analysis) and what waits (`test plan ready, 9 cases`). Then build (with the fix version's release names), URL, browser, the tenant and role the runs ran as, and the date.

1. **What to do next** (when there is something to do): a numbered list, as results decided it: each data change a run made without approval (first), each confirmed bug to fix with the tests to retest (`Fix BUG-1 (<name>), then retest TC-2.`; a suspected one to confirm or rule out; a bug no ticket of the folder owns asks nothing), the open blocking questions, the questions an inconclusive test waits on (whatever their rank) and the inconclusive tests no question is about, to answer, what each block reason's tests need (`Approve the change TC-3 needs, then retest TC-3.`; GLOSSARY, Block reason), the tests not run, a blocked run to clear and run again, a run that did not finish to finish or re-run, an unreadable run file to fix or remove, an AC with no test, a ticket with no tests or a repeated test id, a test that did not pass and names no ticket of the plan (`Fix TC-3's ticket in the test plan: "PROJ1" names no ticket of this plan.`), ACs with no id, ticket ACs omitted from the plan and changed requirements. Before a run: the questions to answer, and the ACs and affected locations no test covers yet.
2. **Acceptance criteria** (per ticket, whenever the ticket has any): each criterion once, `✅ **AC-1** <its text>` and what decided it, in the Tests table's words: `Passed: TC-1.`, `Failed: TC-2.` (and the serious bugs its tests name; an excluded criterion whose test failed adds `(excluded: <reason>)`, and the Jira comment's line ends `— excluded: <reason>`), `Partly met: TC-3 passed; TC-4 blocked.` (a pass from an earlier build, a bug found or changed requirements said too), `Unclear: see Q3.`, `Not checked: TC-5 blocked.`, `Not tested: <reason>` (no test covers it, it has no id, or it is excluded or omitted from the plan, with why); before a run `Tested by TC-1.` with no result, and in an analysis `No test yet.` Its text is said here alone; everywhere else a criterion goes by its id.
3. **Pages explored** (an exploration): its charter, then each page with how it was run (`explored` or `spot-check`), its status and summary.
4. **Tests** (per ticket): after a run the legend (when a test failed or was blocked: `Failed: the app did something wrong. Blocked: the test could not finish, so that part is not checked.`), then `Test | Result | Expected | Actual | Screenshot`, a row per test in id order: `TC-2 <title> (AC-2)` (its ACs, else the affected locations it covers); ✅ Passed, ❌ Failed (appending `(on assumption Q<n>)` when judged against an open question's assumption), ⛔ Blocked, Not run or ❓ Unclear (a result kept from an earlier build ends `(build 1.41)`); Expected, the plan's expected result (with its source when it is no AC); Actual, what the test saw: a pass's or failure's note (a failure with its bugs, `(BUG-1)`; a pass's left blank when it only repeats Expected), a blocked test's reason as a fixed sentence and the explorer's note (`Needs your approval: create a test zone.`), `The run ended before this test.`, an unclear test's note and `See Q4.` (the question it waits on, unless the note names it already); its Screenshot (or `capture failed: <reason>`). Under the table each test with steps is a fold (`<details>`), its summary `TC-1 <title> · <priority> · <AC>`, holding *Why*, *Preconditions* and the numbered steps (its navigation first); before a run **Expected** too, which after a run is the table's. Beside other tickets, the ticket's QA Status and passed count (its own tests, as its verdict counts them) come first. A test listed under a ticket that its count leaves out, one that names no ticket of the plan, is said apart: `Not counted for PROJ-1: TC-3, which names no ticket of this plan.`
   An image two tests cite is linked in the first one's row, and `(not highlighted)` follows a screenshot that is not an Annotated image: the file decides (one that is no whole PNG is plain; the run file's word only when the file can't be opened). Every FAIL case, and every BLOCKED one stopped on the page (`--blocked-by` setup, compatibility, sign-in, page, bug or person), without an image or a capture error, whatever its id, gets the stop check's ask and the `No screenshot:` line, in either mode; a PASS takes no image. Below the table, and before a run in its place, a folded block per test with steps: `TC-1 <title> · <priority> · <AC>`, its rationale and prerequisites, one numbered list of its `navigation` (how a newcomer reaches the page) then its steps, and **Expected** (with its `expected_source`).
5. **Bugs** (when there are any): per bug `### BUG-1 <title> · <SEVERITY>` (beside other tickets, the tickets it counts for), where it was seen, the tests that found it, whether it was seen before and its Jira key and state, **Expected** and **Got** (the draft's, else its first test's), and its files no test row links (the draft, with its steps; an image, a video, a repro spec, a network capture).
6. **Questions** (whenever a question or an INCONCLUSIVE case exists): the open ones first (blocking, high, low), each `**Q1 (Blocking)**` (beside other tickets, every ticket it counts for: `**Q1 (Blocking, PROJ-2)**` for its `ticket`, `**Q1 (Blocking, PROJ-1, PROJ-2)**` for one that names no ticket of the folder) with its text and the page it was raised on, then one line: *Assumed for now* (its `assumption`), else *Why it matters* (its `resolution_impact`); then the resolved ones with their *Answer*; then each INCONCLUSIVE case no open question is about (beside other tickets, tagged with its case's ticket).
7. **Not checked** (when there is any): what the runs left out of scope, on purpose or for safety, or could not reach; changed requirements; passes not re-run on this build; an unknown build; runs that blocked or did not finish; unreadable files and other problems reading the folder; a test that did not pass and names no ticket of the plan (`so no ticket can pass until it does`); executed tests without an image, in one line (`No screenshot: TC-1 and TC-2.`); after a run, `Checked n of m places the change touches.` (the plan's `impact_map`; a test on another route, or an id the plan has no test for, covers nothing, as in the Jira comment, the dispatch gate and the brief's Impact focus), then each affected location, by page and where on it, not checked (its test blocked or not run), left out, or with no test on its page; `Could not confirm:` each discovery gap (below; one in code terms is counted, not shown; a ticket plan that read the source with no saved `consumers.json` lists the dependency search as not run); the explorers' leads not followed up. The dependency trace's own record (`relationship`, `files`, the rest of `source_analysis`) stays in `plan.json`.
   Last, **Browser errors no bug explains**, each a line under it: failed requests (4xx, 5xx, network errors) and console errors the explorer saved before closing the browser (`.data/requests-<page>.log`, `console-<page>.log`) that neither its run file nor a bug draft names, and that the explorer's own `qa-mem api-probe` did not send (`.data/probes-<page>.jsonl` lists those) (a request by its method and path, `POST /api/zones`, or `GET /api/zones/:id` for one record's: the page's own path, a passing fact or a passing note's `GET /api/zones` explains no other call; only bugs, notes, cases that didn't pass and drafts explain a request; a request loop is a GET made 5 times), each once with a count; calls of one endpoint on several records are one, by its path with ids masked, how many ids and one of them (`GET /api/zones/:id → 404 (2000 ids, e.g. /api/zones/1001)`), and console errors that differ only by a number are one; a 2xx call whose body the explorer read and `qa-mem body-check` found to be an error envelope, an HTML page or a leak is listed too (`POST /graphql → 200 [error body: errors: Forbidden]`), and a stack trace or SQL error in a body or console message is added in brackets (`[leak: SQL error]`). A signal first seen in this run is marked `[NEW]`, one seen before says in how many runs, and one you marked noise (`qa-mem signals ignore`) is left out (a leak or another error body in that call's answer is not: it is a signal of its own). Failures outside `allowedHosts` (a CDN, map tiles) are one count line. Signals never change a verdict.

**QA Status**, from the verdict below (REPORT.md's and the Jira comment's alike): ✅ PASS → `PASSED`; ❌ FAIL → `FAILED`, even beside blocked cases; ⛔ BLOCKED → `BLOCKED`; ⚠️ PASS WITH NOTES → `BLOCKED` while a requirement is unverified (a case is QUESTION, a `[BLOCKING]` question is open, an AC has no test case or no id, an AC is excluded or omitted from the plan, an `out_of_scope` line or excluded `impact_map` entry names an AC, the requirements changed since the plan, or a case that did not pass names no plan ticket: it may be any ticket's failure, so every ticket of the plan reads `BLOCKED`), else (a lesser bug, a bug found on its page but not by its cases, passes kept from an earlier build) `PASSED` with its notes; ⏳ NOT STARTED → `BLOCKED`; a folder where nothing has run: `Not tested yet` (an analysis: `Not planned yet`). An exploration: `Failed` for a failed case or a confirmed CRITICAL or HIGH bug, `Blocked` for a blocked or unreadable run, `Inconclusive` for an unfinished run, an unanswered case or an open `[BLOCKING]` question, `Partially Passed` for a lesser bug, else `Passed`. Several tickets: the worst QA Status (FAILED, then BLOCKED).

Each ticket's AC statuses, questions (id, rank and the tickets each counts for) and caveats are decided once, with its verdict (`results.folder_results`); REPORT.md, the Jira comment and the handoff each word that data themselves and never read another output's text.

**Report validation:** every render checks what depends on the agents' text and the files on disk: every linked evidence file this folder's, on disk and not empty, no bug file left out because the scrub can't read it, no template placeholder, no command in REPORT.md, no secret or code name (a source file or path, `.data/`, backticked code) in it or a Jira comment, and the plan's impact map without a gap. What fails goes in the handoff under `Report validation warnings` and in the plugin log (`report_validation`); the report is still written. The structure the renderer builds (section order, each test once, outcome and comment parity, each AC status, question id and caveat printed as decided, no boilerplate) is checked by the test suite instead (`tests/report_invariants.py`).

**The handoff** (`qa-mem report <run-folder> --handoff`, and teardown's digest of it; printed, never written to a file): the operator's part REPORT.md leaves out.
- **Top:** `# QA handoff — <KEY>: <summary>`, one status line (verdict, build, date, cases passed, bugs, and the tenant and role the runs ran as) and the verdict's reason, once; several tickets: one line per ticket (its verdict and reason). An analysis or a plan: `analysis · <date> · not planned yet · N ACs` or `plan · <date> · not run yet · N cases`, and its open questions.
- **Changes made in the app** (only when a run changed data, or sent calls that can): per page, the explorer's own list, the write calls its saved request log shows, and what you approved for the run.
- **What to do:** a numbered list, in this order: a change a run made though you approved none, bugs to file, each by its Jira standing (GLOSSARY; CONFIRMED first; none for a draft filed from this folder; a bug memory already links to a Jira key, or whose `hash` is one, says to comment on that key; a duplicate check's verdict says `Duplicate of`, `Regression of` or `Check before filing: … likely duplicate of` its key, and a verdict on a `BUG-n` two bugs share counts for neither; `Check Jira before filing` when the check did not finish; `Check before filing` with its reason when the audit doubts the draft's oracle, or its page's run changed data unapproved), open questions (blocking first; duplicates across pages merged), calls that can have changed data in a run approved to change nothing, the setup a run lacked (to approve with `--may-change`, or to make yourself), what you declined at the run's approval review (approve it on the next run to test those cases), test records the explorer couldn't delete (`Left in the app:` in its notes) and earlier runs' records it saw (`Old test data in the app:`; it never deletes those), severe browser signals no bug explains, then *Post the Jira comment* with what to check first (an unknown build, passes not re-run here, executed cases without an evidence image or error note, unexplained signals on a passing ticket's pages). The `acli jira workitem comment create` commands follow the list in one `sh` block (a block inside an item would make the whole list render loose). When empty: "Nothing needs your action." Before a run, a plan's comment is offered as optional, never as a verdict to post.
- **Bugs:** each bug once: its page, the case that found it, draft, image, video, repro and network links, the repro and review badge, saved duplicate hits, and for a CONFIRMED draft its shell-safe commands in a `sh` block right after its list (`acli jira workitem create`, a `link create` when `jiraBugLinkType` is set, `qa-mem bug-status <hash> FILED <JIRA-KEY>`, the files to attach, an empty or linked one left out, and a line for a video over 10 MB, which Jira may refuse; the bug's list item says to run the first line, then put the key it prints in place of `<JIRA-KEY>` in the other lines; or a `comment create` on the Jira key memory links it to).
- **History:** this ticket's verdict per date and build from `.data/history.jsonl`, newest first (left out while it holds only this run's line, which the status line already gives), then bug drafts in `bugs/` that no run file lists or case names (a later run file, e.g. from `--resume`, replaced the one that found them), listed as earlier bugs this run did not see and never counted in a verdict.
- `Problems reading this folder` if any JSON file was unreadable or malformed, and `Report validation warnings`.

**Verdict per ticket** (decided by the renderer, first match wins):
1. ❌ FAIL: any case FAIL, or a CONFIRMED bug of its own (tagged with its key, or named by one of its cases; a `BUG-n` two pages' bugs share is, for a case, the one on its own page) with severity CRITICAL or HIGH.
2. ⛔ BLOCKED: any case BLOCKED or not run, no cases at all, a case id another plan case repeats (its result can't be told apart), a run on one of its pages (or that reported one of its cases) that ended BLOCKED, did not finish (`INCOMPLETE`) or gave no known status (empty, missing or another word: ``the run on /form did not finish (INCOMPLETE): finish or re-run that page``; its passes are no clean result, since `finish` leaves a run `INCOMPLETE` exactly when its stop check was not clean), or a run file in the folder that can't be read (what it held, and for which ticket, is unknown: every ticket is blocked until it is fixed or removed).
3. ⚠️ PASS WITH NOTES: any QUESTION case, any case that passed on an open question's assumption (`TC-n passed on assumption Q<n>`), an open `[BLOCKING]` plan question (one whose `ticket` names this ticket, or names no plan ticket), any other bug (MEDIUM or LOW, or SUSPECTED; or one of any severity found on its page that no case of its names: `found on its page, not by its cases`, since a ticket fails for its own defects only), an AC with no test case, an excluded AC (`excluded` with `reason`, `decided_by` and `ref`), a ticket AC (`source_ac_ids`) omitted from the plan, an `out_of_scope` line or excluded affected location naming an AC (an `IMP-<n>` entry with an `exclusion_reason` whose `covering_cases` name no plan case on its route; including a `"shares the same code"` exclusion on an AC-named location, each with `<AC> not tested: <reason>`), requirements changed since the plan (`drift` in plan.json), or a case that did not pass and names no plan ticket (``TC-3 failed and names no plan ticket (PROJ1): fix its `ticket` in plan.json``, said first; its QA Status is `BLOCKED`, above).
4. ✅ PASS: everything else.

The inbox's `Last QA`, the `qa-out/README.md` index and `.data/history.jsonl` (its QA Status too) state the verdict `REPORT.md` states: each reads the one the renderer decides, from the plan and the run files alone. A ticket folder that ran but whose `plan.json` cannot be read has no verdict: it is BLOCKED in the inbox and the index, and its `REPORT.md` says **Blocked**, with restoring `plan.json` first under What to do next.

Before any run file exists, every ticket shows ⏳ NOT STARTED (an unreadable run file counts as one). A case belongs to the ticket its `ticket` field names (case and spaces ignored); a shared case, whose `ticket` names several plan keys (`"PROJ-1, PROJ-2"`, or a list), belongs to each of them: its FAIL fails each and its bugs are each one's (REPORT.md lists it once, under the first, and the others say it is shared); a `ticket` with any key the plan lacks (`PROJ1`, `PROJ-1, PROJ-11`) names no plan ticket (the plan lint warns); in a one-ticket plan, a case naming none belongs to that ticket. A case several run files report (another page's run may list it too) has its most decisive result: FAIL, then QUESTION, PASS, BLOCKED, not run, the newest run on a tie; a PASS, FAIL or QUESTION on a newer known build beats any result of an older one (the case ran again), and an older build's result a newer build's run never reached says its build (kept); run files are read in the order they were dispatched (the time in their run id), not by when they were last written; a BLOCKED or not-run result on a newer build than each of its PASSes beats them, since the case ran again (the newest run's build is the newest; a PASS from an unknown build can't be ordered, so there the most decisive result still counts; and a re-run on an unknown build that skips a case an earlier attempt on an unknown build passed (NOT_RUN for a given case, BLOCKED for any) keeps that PASS marked `prior`, so the ticket reads PASS WITH NOTES, not re-run here, instead of a plain PASS). A ticket's bugs are those tagged with its key, those named by its cases (by `BUG-n` or known-bug hash), and untagged bugs (including `"none"` or unknown tags) found on its cases' routes; an untagged bug named by another ticket's case belongs to that ticket only.

**Jira comment (`JIRA.md`):** written next to `REPORT.md` for each ticket with a verdict, and before any run for each ticket of a plan (`JIRA-<KEY>.md` per ticket in an older folder with several; an analysis gets none, nor does a plan from a description, whose `FEATURE` is no Jira issue; previously generated `jira-comment*.txt` files are left alone). Markdown made to paste into a Jira Cloud comment (posted with `acli jira workitem comment create --body-file <path>/JIRA.md` by the user). Ids as REPORT.md gives them (`TC-1`, `AC-1`, `BUG-1`, `Q1`); no paths, code names or `<…>` placeholders. After a run, it renders five sections in order from the plan, run files and optional external release metadata:

- **QA Status:** `**QA Status: PASS** ✅` or `**QA Status: FAIL** ❌`, preserving existing labels and icons for non-final states (`**QA Status: BLOCKED** ⚠️`), followed on the next line by `Tested X of Y ticket ACs` whenever the ticket has ACs.
- **Build (latest releases):** each supplied product label and exact release tag as a Markdown link to that release, from optional release metadata resolved outside the generator (`--releases <file>`, `.data/releases.json`, or `releases` in `plan.json`). An unverified release says so and links to its release index if supplied; missing release metadata says latest releases could not be verified. Never substitutes the tested build, guesses a tag or hardcodes release metadata (the actual tested build stays in `REPORT.md`).
- **Acceptance Criteria:** one concise line per criterion — result icon (`✅`, `❌`, `⚠️`, `⏭️`), AC ID and a plain-language summary of the requirement, omitting `— Met` and other duplicate verdict text; excluded, omitted, or partially-excluded ACs (including those named in `out_of_scope` or an excluded `impact_map` entry) carry `⚠️` and `— not tested: <reason>`.
- **Test Cases / Results:** each case in ID order starting with its result icon (`✅`, `❌`, `⚠️`, `⏭️`), case ID and short title (never an assumption: a comment names none, nor does any check bullet), followed by 2–4 indented bullets as needed documenting what the tester actually did (setup, screens/controls, inputs/boundary values, comparisons, save/reload/cleanup checks) from recorded execution (`checks` via `qa-mem case --check` or recorded execution text), never from unexecuted plan steps, omitting fixture names, incidental dates and outcomes.
- **Defects:** one concise line per confirmed defect observed during the run, distinguishing known issues (`Known issue:`: a bug in Jira by memory's link or its `hash`, a confirmed duplicate or regression by its duplicate check, or one seen before by its hash) from new findings (`New finding:`, with its key once filed from this folder, unless that key is the issue its duplicate check matched as a confirmed duplicate or regression: then it was added to that issue and is a known issue; a run file's own `jira_key` links nothing; a Jira key a failed case names is a known issue only when its project is one memory, the plan's tickets and known bugs, or the config know, and never one of the plan's own case or AC ids) and linking existing Jira keys to `<jiraBaseUrl>/browse/<KEY>` when configured. Omitted when there are no confirmed defects.

Before a run, a plan's `JIRA.md` says `**QA Status:** Not tested yet — test plan ready`, how many of the ticket's ACs and affected locations its cases cover (each covered location named by page, each one without a case or left out said), and `**Questions before testing**`: the blocking and high ones, each its question alone (no assumption). It holds no verdict or result; the handoff offers it as optional to post.

Text from the ticket, the plan or a page is put on one line, and its `\`, `*`, `_`, backtick, `~` and `](` get a backslash so pasting never turns untrusted text into a link, emphasis or code (intentional release and Jira links stay Markdown links). The renderer never posts to Jira and rewrites (or removes) stale `JIRA*.md` files on every render while leaving previously generated `jira-comment*.txt` files untouched; the handoff's What to do says what to check before posting it.

**Project safety rules (optional):** create `<project>/qa-rules.md` with one rule per line (e.g. "never click Confirm", "use only test device X"). Every explorer's brief carries them as `RULES:` and the explorer is told to follow them and log skipped checks under *Not tested → Safety rules*: an instruction, not a guard check. The brief takes the first 8000 characters; a `qa-rules.md` that is a symlink is ignored; `qa-mem doctor` warns about both. The plan lint also reads each line by kind, to warn before a run: `never export` is a ban, `a sync requires approval` a gate, `never send live commands to a device` a ban on live commands (`shell commands` or `disabled controls` name no kind), `exports need no approval` no ask, `opening edit mode requires approval` a gate on opening a create or edit form (free without such a line), `only the dedicated QA receiver` one target, `do not view other tenants` a viewing ban, `the shortest window` a clock limit, `allowed hours 08:00-17:00; avoid 12:00-13:00` and `weekdays only` the window a resolution plan's window keeps to (hours that cross midnight, `only between 22:00 and 05:00` or `no commands before 22:00` with `no commands after 05:00`, keep it to the night), `America/Chicago` the agency's timezone. A waiver is scoped to its own clause (a line's clauses end at `;` or a sentence's end): a clause that waives an approval with no condition left in it (no `unless`, `if`, `only` and the like) is dropped before the rest of the line is read, and allows only an action it names itself that changes no data (an export). So `never export customer data; viewing it needs no approval` is a hard ban on exports, for the plan lint and the dispatch gate alike: an AC's `decided_by: "rule"` exclusion may quote it; `never export reports; approval is not required to delete test records` bans exports and nothing else; `deleting needs approval. exporting needs no approval.` gates deletes and allows exports. A waiver with a condition left still asks, read apart from the clauses that waive nothing; a line of one clause is read whole, as before. A `never` clause is a hard ban whatever a clause beside it waives, and a `, but`, `but` or `, and` between a waiver and a ban parts them as `;` does: `exports need no approval, but never delete records` bans deletes and allows exports. `qa-mem plan-lint` prints that reading under `RULES READ:`, line by line, and each rule warning cites its line: a line it read wrong is one to reword.

**What a run may change:** nothing in the app's data until you approve it. Pure read-only viewing across pages, records, tenants, devices, logs or exports needs no approval unless `qa-rules.md` explicitly forbids viewing it. While it plans, qa-sdet records the plan's **needed approvals** in `approvals` (`data_change` and `operational`; `target_scope` is retired and legacy read-only `target_scope` items are auto-dropped on dispatch): each data change its cases make (a record to create, edit or delete, a negative submit, a change the page saves on its own such as a saved layout) and each action a safety rule gates, with the values that rule asks for (a baseline, a cleanup plan, or — for **live device effects** only — a time window); planning approves none. Opening a create or edit form or dialog and leaving it without saving needs no approval, like a read: the explorer saves nothing in it and cancels it. A `qa-rules.md` line that gates or bans opening one (`opening edit mode requires approval`) turns the question back on. A **saved-record change** that is not due during the run (creating, editing or deleting a saved scheduler task or config record) needs approval of the exact target and action, and never a time window; only a **live device effect** (a task due during the run, a quick/live command, a device upload/download, or a control-mode change) needs a window. A plan made before approvals existed gets this list the next time `qa-plan` or a run reads it.

**Run approvals:** before asking you to confirm anything, `qa-verify` and `qa-run` check every requested action against built-in invariants and `qa-rules.md`, run `qa-mem plan-lint`, and run a read-only live precheck (`--mode precheck`) for any declared `live_checks`. Built-in invariants and hard bans are refused up front with no rule-edit offer; if a non-hard-ban project rule in `qa-rules.md` conflicts with what you asked for, the coordinator quotes it in the same single bundled per-case question and offers to update `qa-rules.md` (applying a proposed diff only on your explicit confirmation) — never taking a confirmation and then refusing. For each failed or stale precheck blocker, `qa-mem precheck-plans` drafts 2–4 complete **resolution plans** (exact changes, concrete target, earliest task-sized conflict-free window (5 min single live action, 10 min multi-step/due-task run) in the agency timezone for live device effects — resolved from precheck `--tz`, config `timezone`/`qa-rules.md`, or OS local — or `n/a (saved-record change)` with no window for non-due saved-record changes, respecting `qa-rules.md` or `"no window possible"` with concrete alternatives, baseline, cleanup, residual risk, unblocked cases, always ending with `"Skip: run read-only, accept BLOCKED"`), prints the full plan table, asks you to pick one option, and applies it directly via `qa-mem precheck-apply` (filling concrete parameters and `"reviewed": true` so dispatch needs no further question; a parameter your rule requires that no plan can work out, such as an approver, is left for you). A window is written `YYYY-MM-DD HH:MM-HH:MM <zone>`, the zone an IANA zone (`America/Chicago`) or an offset (`UTC+1`); dispatch refuses one it can't read, an abbreviation such as `EST` among them. When a live device effect needs a window and you say "ASAP", "earliest" or give no time, the coordinator auto-picks start = now plus setup margin in the agency timezone and the shortest length needed for the task (5 min single action, 10 min multi-step/due task; warning explicitly if a window under 5 min is offered), pre-fills any parameters fixed by rules or by you, and completes all read-only preparation before the window opens so verification never burns the window. For any remaining pending items, the coordinator shows each ticket's items (never merged across tickets) with their precheck status and asks once per case to approve or decline (`--may-change '<what>'`, repeatable, approves a data change up front). Your decisions are written as `"reviewed": true` and asked anew at every run (qa-mem sets them back to pending when a batch ends, or at the next dispatch, or when `qa-inbox` archives the folder, when a session stopped before its batch ended), and `qa-mem dispatch` refuses a ticket run until they are.

The explorer's brief shows its own cases' approvals (and those naming no case), never another page's, so another page's approval covers no write on this one: approved data changes and operational actions as `MAY CHANGE:` (or `MAY CHANGE: nothing`), any legacy non-read-only or view-ban `target_scope` as `APPROVED SCOPE:` (a write there still counts as unapproved), and what you declined as `DECLINED APPROVALS:`. A hard ban in `qa-rules.md` outranks every approval; once an action is approved, the explorer stops only for a hard ban, a missing/mismatched approval for that exact action, a target mismatch, or a login page — never for unbacked `--focus` stop clauses or unprovable conditions (which are recorded as **evidence limits**); if a read-only helper command is denied, the explorer uses equivalent evidence it already has and records a tool gap instead of blocking.

A `qa-explore` plan holds approvals too, each naming its cases or its pages (`routes`), so one page's approval never reaches another page's brief, and `qa-mem dispatch` refuses its runs until they are decided; the plan lint names a plain `may_change` line there, which reaches every brief. A case whose change you did not approve, or declined, ends BLOCKED with a *Not tested → Needs…* line that names it, and the handoff's What to do says what to approve; the explorer never builds setup nobody approved. After the last teardown, `qa-run`, `qa-verify` and `qa-explore` ask you once about each test blocked on a change no approval covered (one question per ticket, one option per test, its page and what it needs), record each one you pick as an approved item naming that test, and re-run only those; a test you declined is not asked about again, and one you do not pick stays BLOCKED. When any case ends `BLOCKED` a second (or later) time, `qa-mem teardown` prints a `REPEAT BLOCKED:` line with recent run denial/tool-failure counts and the coordinator first separates `qa-sdet` causes (guard denial, brief/focus stop clause, window math) from app causes, logging `qa-sdet` causes with `qa-mem plugin-log note --kind bug --severity high` instead of asking for another window or asking you to work around a tool gap.

A ticket run's brief also carries, as `TEST DATA:`, the plan's test data of the tickets its cases belong to (the records, roles and tenants they use; the first 2000 characters): for each kind it names, the explorer uses only those and never substitutes another (a case that needs another ends BLOCKED, `needs_setup`); a read-only look at another kind or a sub-record (a second variant in a compare view) is fine unless `qa-rules.md` restricts it, which then needs an approved target (`APPROVED SCOPE:` or `MAY CHANGE:`). This is a rule the explorer follows: the guard cannot tell a Save click from any other, so the handoff says what each run changed (*Changes made in the app*), and an explorer that stops with write calls it did not account for is sent back once.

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

- `allowedHosts`: the hosts qa-sdet may open or call; a listed host also covers every subdomain of it (`example.com` covers `prod.example.com`), so never list a domain production sits under.
- `jiraKeyPrefix`: project key used to expand bare ticket numbers.
- `jiraBugLinkType` (optional): the Jira link type (e.g. `Blocks`; `acli jira workitem link type` lists them) a bug's filing commands use to link the new bug to its ticket. Unset, no link command is printed (`qa-mem doctor` notes it).
- `mapRoute`: the route of the app's map page; the explorer's brief carries it, and on that page the explorer tests the controls and API calls around the canvas, which snapshots can't see.
- `jiraAcField` (optional): Jira custom field id for Acceptance Criteria (e.g. `customfield_10042`), included automatically by `qa-mem prep` and ticket reads.
- `jiraBugAcField` (optional): Jira custom field id (`customfield_\d+`) of a new bug's Acceptance Criteria; `qa-mem bug-stage` fills it with the ticket's `## Acceptance Criteria` (still in the description). A project whose screen lacks the field refuses the ticket: `bug-submit` reports Jira's error and creates nothing.
- `inboxJql` (optional): custom read-only JQL query for `/qa-sdet:qa-inbox` (e.g. a shared QA queue instead of `assignee = currentUser()`).
- `browser`: `chrome` or `msedge` (installed system Chrome/Edge), or `firefox` / `webkit` (Playwright's own builds via `playwright-cli install-browser firefox`). Leave unset on first run to choose from `qa-mem browsers`.
- `releaseTemplates` (optional): release name patterns `REPORT.md` adds, in brackets, to its tested build line, e.g. `["Release-A-{version}", "Release-B-{version}"]`. Local config only; never used in `JIRA.md`.
- `buildSource.type`: `selector` (element text), `url` (version endpoint, or the app's own page), or `header` (response header). Used to mark older memory stale after deploys. A text over 300 characters (over 60 as a part of a list) is kept as a digest of all of it, so `{"type": "url", "value": "/app/"}` (the path of `qaBaseUrl`) fingerprints the page itself: the same after a restart, new when a deploy changes its bundle names; a page that differs on every request (a nonce, a token) is no build. Not `etag` on a static server: its ETag is the file's time and size, a new build on every restart (`qa-mem doctor` notes one memory has seen). Check a source with `qa-mem session-check --build` twice: one build both times. An app with no build the browser can read leaves `buildSource` out: record each new build with `qa-mem stale <build>`. An app shell whose modules are deployed on their own takes a list, the shell's source and one per module (`[{"type": "selector", "value": "footer .version"}, {"type": "url", "value": "/modules/reports/version.txt"}]`): the parts are joined into one build (`1.43.0+2.7.1`), so a deploy of any part marks all memory stale, not only that module's pages. For a framed app with no version to read, list the shell's page and each module's own (`[{"type": "url", "value": "/"}, {"type": "url", "value": "https://reports.qa.example.com/"}]`, its host on `allowedHosts`); a module left out deploys unseen.
- `devRoutes` (optional): mock and dev pages stay out of the code map, so no card, gap list or explore run offers them: a route with a whole path segment, in any case, named `mock`, `mocks`, `dev`, `sandbox`, `playground`, `demo`, `storybook` or `test` (`/dev/tools` and `/#/mock/list` are dropped; `/demos`, `/developer` and `/testing-results` are kept). `{"segments": ["internal"], "keep": ["/demo"]}` adds segments and keeps routes anyway (a kept route keeps the routes below it). `qa-mem codemap-scan` drops rows mapped before and lists their routes in `dev_routes_dropped`; a mapper's rows on such a route are dropped at ingest. A `keep` added later, or a segment taken out, makes the next `codemap-scan` a full pass (the dropped rows are gone, and only a mapper brings them back).
- `sessionIdleMinutes` (optional, default `480`): minutes the warm headless QA browser stays open unused; open, its session cookies and session storage keep the sign-in alive between runs. `0` keeps it until `qa-mem session-close`; a smaller number frees its memory (about 150–350 MB) sooner, at the cost of a cold start that may need `/qa-sdet:qa-login` when the app keeps its session in memory only.
- `sectionHosts` (optional): host routes whose sections never change the URL, e.g. `["/workspace"]` (route paths, no `#` or `?`). A section is then a page of its own under the made-up route `<host route>#/section/<group>/<title path>` (`/workspace#/section/group-a/settings/general`): the tree titles as shown, a record's group first, no record id; memory keeps them lower case with a space as `-`, so `General Settings` and `general-settings` are one key, and never reads a title as an id. A title's own slash is written `%2F` (`Entry/Exit` is `entry%2Fexit`): one title, never two; its own `?` is `%3F`, never a query. It gets its own card, locators, facts, coverage and gaps; the host page keeps its own rows. A plan names the sections a ticket touches by these routes (prep's `config` lists the key). To reach one, `qa-mem page-start` opens the host page without the `#/section/...` part, maps nothing of it, and prints `section` (`route`, `group`, `titles`); the brief tells the explorer to pick a record of the group, then click the titles in order (no such record: `BLOCKED`, `needs_setup`). `run-cases` starts each case on the host page too, so each case's steps begin with that pick and those clicks. A locator found on the host page during the section's run is the section's. Without the key, a `#/section/...` route is the app's own, its ids masked (ADR 0015).
- `explorerReferenceFiles` (optional, off when unset): the exact files the `qa-explorer` may `Read` at once, such as a reference skill's pages it checks a screen against (in Pi, which refuses a subagent's unchecked read, the only way it reads them): `"explorerReferenceFiles": ["~/.claude/skills/my-reference/SKILL.md", "~/.claude/skills/my-reference/topic.md"]`. An entry counts only as a `.md` regular file under `~/.claude/skills/`, written `~/…` or absolute, with no `..`, `$` or link on its way; a folder, a link, a missing file or any other entry is ignored. A read counts only when it names a listed file exactly so (`~/…` or its absolute path): never a sibling, the folder, a relative path or a link to it. The secret check still comes first, and `Grep`, `Glob`, `LS`, Bash reads and writes of those files are decided as before. It grants the read alone: what a run may change is still its approvals (`MAY CHANGE:`) and `qa-rules.md`, where the instruction to read the files belongs.
- `timezone` (optional): IANA timezone name (e.g. `"America/Chicago"`) used as fallback when computing agency time windows for live device effects if `--tz` / precheck has not observed an agency timezone (falls back to an IANA zone named in `qa-rules.md`, then OS local).
- `pluginLog` (optional, default `true`): set `"pluginLog": false` to disable all writes to the project's plugin log (`qa-out/plugin-log.jsonl`) (including denials, hook/CLI errors, lint notes, run summaries, and manual notes).

`qa-mem doctor` checks every tool and config field and prints `FIX <what> -> <fix>` for gaps. `/qa-sdet:qa-setup` runs it automatically; other skills run it only after config edits or tool failures and ask before applying config fixes. Its "info playwright-cli client" line says how qa-mem starts browser commands: playwright-cli's client directly with `node` (about 35 ms a call instead of 200; the same client, so the same output), or through `playwright-cli` when the client is not where the package keeps it or fails to start. `QA_SDET_PW_CLIENT=0` always uses `playwright-cli`. Its `ok   memory DB <path>` line ends with the DB file's size (`(3.2 MB)`), and its `-wal` file's while another session keeps one open (`(3.2 MB, -wal 412 KB)`): for reading only, never a `FIX`, since the space comes back on its own (after a bulk `forget`/`codemap-forget`, and the `-wal` is cut back to 16 MB after each checkpoint). Doctor only reads: a memory DB not made yet shows `(not created yet)` (qa-mem makes it on first use), an existing one is opened once and left as it was, and while the config can't be read the DB is not checked. Its slow probes (`playwright-cli`, `acli`, `pi`) run at once. It also checks `pluginLog` (`true` or `false`, not the string `"false"`, which leaves the log on), `mapRoute`, `jiraProject`, `devRoutes`, `sectionHosts`, `timezone` (valid IANA timezone name), and a `qaBaseUrl` with a user name, password or backslash (the guard refuses such a URL).
Its `note` lines never fail it: a config key qa-sdet doesn't read (with the known key it is closest to), `git` or `node` not on `PATH`, Claude Code's auto-mode allow rules missing from `~/.claude/settings.json` (`qa-mem setup-permissions --apply`; not checked in Pi; a broad `qa-mem` or `playwright-cli` rule there is a `FIX`: Work laptop / auto mode), a browser session holding the signed-in profile, an expired or unreadable run marker, and what the project's plugin log recorded in the last 7 days: hook errors, failed build reads, three or more Claude Code denials, unreadable lines.

## Fallbacks

- **Jira:** `acli`, or ticket text you paste. There is no Jira MCP path.
- **Browser:** `playwright-cli` only. Without it, runs stop and print the install command.

## Work laptop / auto mode

In auto mode a classifier reviews commands before they run and blocks many of qa-sdet's. `/qa-sdet:qa-setup` (or `qa-mem setup-permissions --apply`) adds these allow rules to `~/.claude/settings.json`, after backing it up:

```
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

- Matching calls skip the prompt and classifier, including inside explorer and mapper subagents. Auto mode drops broad `Agent` and wildcarded interpreter rules (`Bash(python3 *)`), which is why launching subagents still passes the classifier.
- There is no broad rule for `qa-mem` or `playwright-cli` (ADR 0017): the guard hook approves every plain call of them itself, after checking it (Scope, under Safety below), and that approval is qa-sdet's fast path. A call it can't read (a `$VAR`, a `$(…)`, a loop, a brace list, a wrapper in front, another program naming one) goes to the classifier, as a broad rule would have run it unchecked; so skills and agents write each call out plainly. A failed hook sends QA calls to the classifier too.
- Earlier versions added `Bash(qa-mem *)`, `Bash(playwright-cli -s=qa *)` and `Bash(playwright-cli -s=qa-login *)`. While one is in `~/.claude/settings.json`, `qa-mem doctor` prints `FIX  no broad qa-sdet allow rule in <settings> (found <rule>)  -> qa-mem setup-permissions --apply (removes it)`; `--apply` takes them out after its backup. Any other broad spelling (`Bash(*)`, `Bash(qa-mem:*)`, `Bash(playwright-cli *)`, etc.) is also flagged as a `FIX` by `doctor` and reported by `--apply` to remove by hand.
- If auto mode blocks `--apply` itself (it modifies `~/.claude/settings.json`), run `! qa-mem setup-permissions --apply` directly in the Claude Code prompt, then restart Claude Code. If settings are IT-managed, ask IT to add the rules above.
- Claude Code ignores `permissionMode` in plugin subagent frontmatter, so uninterrupted `qa-explorer` runs rely on the `PreToolUse` guard hook's approvals. Host `permissions.deny` rules override hook approvals, and when Claude Code's OS sandbox is enabled (`sandbox.enabled: true`), add `"sandbox": {"excludedCommands": ["playwright-cli", "qa-mem"]}` in `~/.claude/settings.json` so Playwright sockets, Chromium/`ffmpeg`, and SQLite writes are not blocked (`qa-mem doctor` reports both as read-only notes).
- Check `/permissions` → *Recently blocked* and the project's plugin log (`/qa-sdet:qa-feedback show --type denial`) whenever something is unexpectedly denied.

## Models

By default `qa-explorer` and `qa-mapper` run on Haiku at effort `high` in Claude Code, and on the session's model and thinking level in Pi. The explorer starts without your project's `CLAUDE.md` (`omitClaudeMd: true`, honored from Claude Code 2.1.271; an older one loads it): its brief and procedure are its whole input. The explorer and the mapper never get an MCP tool (`disallowedTools: mcp__*`, beside their own `tools:` list).

To give a subagent another model or effort, add a `subagents` block to `~/.config/qa-sdet/config.json`; no agent file is edited (a plugin update would undo that). `model` and `effort` are set on their own, and `inherit` leaves one to the platform:

```json
{
  "subagents": {
    "defaults": {"effort": "high"},
    "qa-mapper": {"model": "sonnet"},
    "claude": {"qa-explorer": {"model": "haiku", "effort": "medium"}},
    "pi": {"defaults": {"model": "inherit"}, "qa-explorer": {"model": "github-copilot/claude-haiku-4.5", "effort": "low"}}
  }
}
```

- **Keys:** a subagent's name (`qa-explorer`, `qa-mapper`, or any new `agents/<name>.md`), `defaults` for every subagent, and `claude` / `pi` holding the same keys for one platform only. A Claude-only or Pi-only setup can leave the platform blocks out.
- **Which wins, per field:** in Claude Code `subagents.claude.<name>`, `subagents.claude.defaults`, `subagents.<name>`, `subagents.defaults`, then the built-in Haiku/high (a new agent: `inherit`). In Pi a `qa_agent` call's own `model`/`thinking`, then `subagents.pi.<name>`, the old `pi.models`/`pi.thinking`, `subagents.pi.defaults`, `subagents.<name>`, `subagents.defaults`; when neither sets a model, Pi inherits the session's model and thinking level, while a configured model with no `effort` uses Pi's own settings for that model (`modelThinkingLevels` / `defaultThinkingLevel`; set `"effort": "inherit"` to pass the session's thinking level beside a configured model). A platform block wins over the shared entries, so a Claude alias shared by both can be overridden for Pi alone.
- **Claude Code** takes `haiku`, `sonnet`, `opus` or `fable` (Claude Code's own `ANTHROPIC_DEFAULT_<ALIAS>_MODEL` points an alias at another model id) and effort `low`, `medium`, `high`, `xhigh` or `max` (Claude Code 2.1.292 or later passes an effort per call). `qa-mem dispatch` and `codemap-scan` print the settings in `agent`, and the skills pass them on the Agent call; no hook checks that call (a model is a cost choice, not a safety one). `inherit` leaves the field out of the call, so Claude Code's `CLAUDE_CODE_SUBAGENT_MODEL` / `CLAUDE_CODE_SUBAGENT_EFFORT` or the session's apply. `CLAUDE_CODE_SUBAGENT_MODEL_FORCE` and `CLAUDE_CODE_EFFORT_LEVEL` override every agent in Claude Code, whose Agent tool then has no `model` or `effort` to pass: `agent` leaves that field out, and `qa-mem agents` and `doctor` show it as `env`.
- **Pi** takes a `provider/id` or a model id from `pi --list-models`, and thinking `off`, `minimal`, `low` through `max`. Pi's `qa_agent` applies them itself.
- **Nothing is swapped silently:** an effort the platform doesn't take, a Pi model id in a Claude section, a thinking level glued to a model id (`:high`), a model Pi doesn't know or whose provider isn't signed in (`/login <provider>`), a reasoning effort on a model that doesn't reason, or one above the model's cap stops the subagent before it starts, with what to change. `qa-mem agents` shows what each agent would run on and why; `qa-mem doctor` checks the block once per run.

The coordinator (planning, test cases, dispatch, the reply) runs on whatever `/model` you choose: qa-sdet doesn't pin it, because a skill's `model:` lasts only one turn and would be lost between `--review` and `go`. Sonnet at medium effort is a good default; Haiku costs less, but its test plans have not been compared with Sonnet's.

What the defaults rest on (fixture runs, 2026-11-30, Claude Code 2.1.332):
- **Explorer:** about 6 bugs and 2 to 3 of `notes.html`'s 3 planted bugs a run, for $0.25 to $0.39. Haiku 5.5 charges 5 times the price for a request whose prompt passes 100K tokens, and a long explorer passes it: 16 to 30 of its 71 to 91 requests did, about 60% of its cost. The subagent setting `autoCompactWindow: 100000` (Claude Code 2.1.296 or later) kept every request under 100K and cost $0.08 to $0.11, but found 4 of 9 planted bugs in 3 runs against 7 of 9, so it is not set.
- **Mapper:** at medium effort it wrote every frontend endpoint in the wrong field and found 25 rules against 33, so it stays at high.

Each explorer's and mapper's token use is in the plugin log when it stops (`agent_usage`, with the configured effort in Claude Code and the effort it ran at in Pi; `qa-mem plugin-log export` sums it per role): its largest prompt and its requests over 100K show whether your app's pages pass the price step.

### Pi agent and GitHub Copilot models

In Pi, `qa-explorer` and `qa-mapper` run as isolated Pi child processes via the `qa_agent` tool (`qa-explorer` sequentially in RPC mode with `read, bash, write, edit, grep, find` and the same guard-approved artifact operations as Claude Code, forwarding the guard's holds to your TUI; `qa-mapper` up to 10 in parallel in JSON mode; any other `agents/<name>.md` as the mapper runs). Pi has no permission check of its own, so any subagent call the guard leaves undecided (`read`, `grep`, `find` and `ls` too; Safety: a `curl`, a tool outside rule 7, a form the guard can't read) is refused with a hint to write it plainly; only a held command asks you, and is blocked when there is no UI to ask. With no `subagents` block they **inherit the active session's model and thinking level**, so every GitHub Copilot model (and any other Pi provider) works with zero hardcoded model IDs.

- Models are checked against Pi's live model list (dynamic Copilot account and enterprise models too): an unknown one, or one whose provider isn't signed in, fails the subagent with what to do; it never falls back to the session's model. A refusal is a `pi_subagent_config_error` notice in the plugin log.
- The older `"pi": {"models": {"explorer": ...}, "thinking": {"mapper": ...}}` still works (between `subagents.pi.<name>` and `subagents.pi.defaults`); `doctor` suggests moving it to `subagents.pi`.
- `pi.copilotAgentInitiator` (default `true`) sets `X-Initiator: agent` on `github-copilot` requests made inside spawned `qa-explorer`/`qa-mapper` subagents so subagent turns count as agent-initiated requests rather than separate user prompts. Set it to `false` to leave Pi's default header untouched.

## Memory DB

Stored at `~/.local/share/qa-sdet/<app>.db` (SQLite, WAL mode, FTS5). Core tables: `pages`, `facts`, `locators`, `coverage`, `bugs`, `runs`, `codemap`, `trace_knowledge`, `trace_hints`. Per-page caps keep the freshest 100 facts, 200 locators, 400 coverage rows, and 200 code-map rows per source folder (route rows and backend `*` rows are uncapped), the newest 100 transitions, 60 states, 100 active signals, 50 blind spots and 100 observed calls per page, plus the newest 2,000 runs; persisted trace memory keeps at most 100 traces app-wide, 30 trace hints per trace, page and kind (120 per page and kind), 30 tracked source files and 40 affected locations per trace (30-day freshness window). A pinned fact (`qa-mem remember`) and a bug are never pruned. The 100 facts are counted per tenant (ADR 0016): one tenant's never push out another's, or those for every tenant. After `forget findings` or `codemap-forget` frees a fifth of the file or more, qa-mem shrinks the file on its own (`VACUUM`); nothing else needs maintenance. Beside it, `index-cache/` keeps each folder's `qa-out/README.md` row, read again only when its `plan.json` or a run file changed, so a report rebuilds the index without reading every folder (deleting it is safe).

- **Auto-ingest:** agents never write SQL. An explorer's results reach `<run-folder>/.data/run-<page>.json` through `qa-mem case`, `record` and `finish`, never by hand (`references/run-json.md`), mappers write `qa-out/init/code-map-<area>[-<n>].json` (`references/code-map.md`), and changed files are saved to memory under a file lock when an explorer or mapper stops (`SubagentStop`), when `qa-mem teardown` ends a page (what its explorer's stop did not save), when `qa-mem dispatch` starts one (an earlier attempt's run file whose session died before its stop or teardown: the new attempt starts its own file over it), and when a `plan.json` is written or edited; the main session's own turns start nothing (no `Stop` hook), and a hook starts no Python when neither the project nor the working folder has or is in a `qa-out/` folder (`hooks/when-qa.sh`). A `PostToolUse` hook checks each file as it is written or edited, while the agent can still fix it: a bug draft or repro spec against `references/bug-draft.md`, a `plan.json` for repeated or missing case ids, unreadable `may_change` lines and run-approval gaps, a mapper's code map against its scan file (in memory: no DB, no lock, no other mapper's file). During a live run (`qa-out/.active`; `when-qa.sh --active`) the explorer's Bash calls each add one line to the run's call trace; the hooks give no nudges or call budgets (a run goes until it reaches its stop condition). With mappers in parallel, each stopping mapper is sent back only for its own code map (its prompt's `out=`).
  When an explorer stops, `SubagentStop` checks its run once (this attempt's run file: the one with its brief's run id, so an earlier attempt's file, even one put back when the page is dispatched again, counts as none; signal logs, a result for every case its brief gives (its `cases:` line: a case held back by `--cases` or a re-run waits for the dispatch that gives it), an `actual` on every PASS and FAIL, an image (or `--evidence-error`) on every FAIL and every case BLOCKED on the page, never on a PASS, and a `bug` on every FAIL, in either mode, every draft written since its own dispatch listed (a resumed explorer's too; two explorers at work in one folder at once count each other's), no critical `audit-bugs` problem) and sends it back one turn with what's missing; `finish` and teardown ask the same check. Each `qa-mem case` and `record` saves at once into an `INCOMPLETE` run file, so a run cut short keeps its results. Every write of a run file waits for its lock: the merge of an earlier attempt's results at dispatch, at the stop and in the report, and the secret scrub too.
- **Locators saved by use:** the locators a run's `run-cases`, `evidence` and own `playwright-cli` calls used are saved with no `record`: each appends to `<run-folder>/.data/auto-locators-<slug>.jsonl` with the page it was on (a direct call's page is a guess checked against the code map: the brief's, until a `goto` or the `- Page URL:` `playwright-cli` prints after a call names another; after such a move, a guess the code map can't place is dropped; `fill`, `check`, `uncheck`, `eval` and a move inside a frame that leaves the top URL as it was print no new page), and ingest folds it into the run, the code map's name kept. A card leaves out a saved locator the code map places only on other pages (an older version saved some after a click to another page), unless `run-cases` found it outside every frame. A locator matches whatever quotes, spacing or frame it was saved with; one naming a date, a `qa-sdet-` name, a record's id, a snapshot ref or the value a widget shows is never saved, and a card hides one an older version saved. A frameless locator goes when its framed twin is saved, unless `run-cases` found it outside every frame (a shell's own control, kept as `<name> (outside the frame)`). The sidecar's first 400 distinct lines count, a locator used again once; a guess the hook made before the run went somewhere it couldn't follow keeps its page.
- **Bug dedup & staleness:** bugs deduplicate by a hash of normalized route + symptom (when a bug on a page memory keeps apart from this one, `/Admin/Users` beside `/admin/users`, holds that hash, the new bug's hash also covers its exact route); repeats increment `seen_count` once per run; a page's card also lists open and fixed bugs from pages that call the same endpoint (per the code map; a GraphQL or RPC call is one endpoint per operation, `POST /graphql#SaveNote`, and a bug on a bare `POST /graphql` reaches no page past an app-wide count of callers; endpoints more than 5 other pages call are skipped), so the explorer re-checks them and reports a sighting under the same hash; a `FIXED` bug seen again on its own page turns `REGRESSED`, a sighting on another page only counts as seen (statuses: `OPEN`, `FILED`, `FIXED`, `INVALID`, `REGRESSED`). Coverage and confirmed locators from runs with an unreadable build expire after 7 days.
- **Coverage on the card:** `qa-mem card` lists the heuristics no run tried on the current build (`UNTRIED`: `happy-path` first, then the ones that found the most bugs, else failed checks, in this app (once its memory holds 3 bugs or 5 failed checks; `TRY FIRST` names the top 5 with their counts, and a ticket brief leaves that line out), then the rest in the default order, with `keyboard-a11y` always among the first 3; with `MAY CHANGE: nothing` an explore brief's card lists `duplicate` as `NOT APPLICABLE` instead, with nothing to record) and the page's code-map rule fields that no coverage target names (`UNTESTED TARGETS`; a target `Speed limit field` covers the rule `speed`). An explore run finishes both lists, so one tested field no longer hides the rest. On a new build, a check run on an earlier one still counts (`COVERED EARLIER`, in the card and in `gaps`) while no file the code map ties to the page (its rows and the backend of its calls) changed in git since it ran, for 14 days after that check; a repo git can't read, a page with no mapped file or an unknown build carries nothing, and page states are always opened again. Like `CHANGED SINCE LAST VISIT` it reads the source folder, which may be ahead of or behind what QA runs; and memory learns a new deploy's build from its first run. Each `PREVIOUSLY FIXED` bug is re-checked once per build (its line then ends `re-checked on build <b>`);
  seen again, it turns `REGRESSED`.
- **Code map (`/qa-sdet:qa-init`):** `qa-mem codemap-scan` deterministically selects source files (skipping `node_modules`, build output, vendor dirs, lockfiles, minified bundles, symlinks, large files, non-UTF-8 filenames, and secret stores); pass `--dry-run` for a read-only preview without touching the DB or `qa-out/init/` (a live scan with 0 files to map cleans the ephemeral `qa-out/init/` folder once settled; `scan-routes.json` is written for pending frontend/tests chunks and all mapped routes live in the DB via `qa-mem code`). Large areas split into even chunks of at most 40 files and about 38K tokens each (a single bigger file is a chunk of its own; up to 10 parallel mappers); app-shell menu configs (`*config.json` with `nav`/`module`/`key`) are parsed directly into route rows without a mapper. Re-runs scan only files whose content changed (keeping existing mapped rows intact for safe files still on disk even if a pre-filter tightens). Once a source folder's frontend map has landed, its route rows are compared with the last ones: a route gone or renamed lists that folder's frontend and all of tests again, a new route the frontend files named like it (its last path segment or its component), and `init-status` says so under `remap` (qa-init then runs the same scan once more); a new route no file name matches is named there, and `--full` maps its page. Code is treated as hints, never an oracle. The map is read from each source folder's working tree (HEAD), which may be ahead of the build deployed on QA. To map the deployed build, map a git worktree checked out at its tag instead (`git -C <repo> worktree add <repo>-qa <tag>`, then `/qa-sdet:qa-init <repo>-qa`), and drop the checkout's rows with `qa-mem codemap-forget <repo>`; when QA moves to a new tag, `git -C <repo>-qa checkout <new tag>` and run qa-init again.
  A worktree of a folder already mapped starts from that folder's rows, so only the files that differ are re-mapped (the scan's JSON names it under `reused`). Check the scan's file count and token estimate before the mappers start: with no `reused` (a plugin before this, or a separate clone instead of a worktree), the whole folder is mapped as new, which costs about as much as a first qa-init.
- **Trace memory (`trace_knowledge` / `trace_hints` / `trace_fts`):** Reusable findings from clean-repo `plan.json` (`source_analysis` including `components[]` profiles' `mechanics`, `preconditions`, `compatibility` and `files`, plus verified `impact_map`, each confirmed affected location with its component, relationship and `files`) auto-ingest on write, and every `/qa-sdet:qa-plan --trace` persists structured summaries via `qa-mem trace-save` (`--save` adds only the guide's file). Every stored trace is scrubbed of secrets/emails, rejects secret/config/symlink/oversized files, skips a trace when any repo its files name is `dirty` (the plan's write says so, and the next ingest once the repo is clean at the commit the plan read keeps it; one that moved to another commit drops it), and anchors up to 30 source files by disk SHA-1 hash (a confirmed location's files first, or the impact map's alone when `source_analysis` names none). A hint another stored trace holds becomes the newer trace's.
- **Trace retrieval:** Retrieval checks disk SHA-1 and each repo's branch and HEAD from `.git` without git spawns (`fresh`, `changed`, `aging`, `stale`, `unverified`) and surfaces bounded `prior_traces` in `prep`/`trace-context` (found by a trace's own routes, by a page only its hints or consumers name, and by the words of its title, summary, flow and hints; `hints_omitted` counts the hints past the 6 shown; a text cut at its cap ends in `…`), up to 40 `suggested_locations` in `prep` (each its own freshness, from the files it was confirmed from, and its trace's `branch_mismatch`), a `<= 8`-line / `<= 1,400`-char `FROM TRACE` block (`navigation`, `precondition`, `behavior`, `compatibility` hints) on `card` (omitting stale/unverified hints; never an oracle), and up to 5 `[trace:<kind>]` hits in `search`. `forget trace <id>`, `forget page <route>` and `codemap-forget <repo>` clean matching traces; `forget findings` preserves them.
- **Ticket bundle caps:** what `prep` and `trace-context` print is capped block by block, every block and its cap one row of `BLOCKS` in `lib/qa_sdet/ticket_bundle.py`: a ticket's newest 20 comments, each at most 1,500 characters; 8,000 characters of `qa-rules.md`; memory's 8 candidate routes, 15 facts (and 5 pinned app-wide ones), 15 bugs, 10 decisions, 10 open questions and 3 patterns; 12 terms, 40 code-map hits, 3 prior traces and 40 suggested locations; the rules and endpoints of the top 3 routes, 40 each; the newest 30 bugs of a status in `bugs_open` and `bugs_fixed`. A description, `routes` (every mapped route) and the whole bundle have no cap: nothing is cut by size yet, and each `prep` logs its blocks' sizes first (`bundle_size`).
- **Manual CLI commands:**
  - `qa-mem card <route|name> [--ids]`
  - `qa-mem gaps [--changed] [--top N] [--json]` (every page, the most urgent to explore first, in tiers: source changed since its last visit per `git log` of its code-map files, a regressed bug, or an un-rechecked `FIXED` bug (settled, needing no more re-checks, once a run re-checked it on a build after the one its fix was marked on, unless it ever regressed or a file the code map ties to its page changed since; the card's PREVIOUSLY FIXED line then ends `settled: re-checked on build …`, and every such line names its draft and its scrubbed steps); then never-explored pages with a form, rule or write call (older versions' read-only map runs don't count); then pages verified on an older build; then the rest. Within a tier the page's bug history (hotspot score) and its untried heuristics, untested fields, unvisited states and unexercised endpoints (`unexercised_apis` in `--json`: calls the code maps that no run's request log showed on this build; the card's `UNEXERCISED ENDPOINTS`, at most 4) order it; a source change is a hint, since HEAD may not be deployed yet; a detail route such as `/incidents/:id` shows the page it is opened from, through up to 4 hops (`/incidents/:id/history` is `open from /incidents: row click, then History tab`; `--json` gives `entry_route`, `entry_trigger` and `entry_chain`), and is marked `(needs a record id)` and left out of `Next:` and `--json` pages when no chain from a page without an id is known; `--json` `unsafe`: routes no command can quote)
  - `qa-mem code [route] [--kind rule,api] | code --repos` (no route, or `--kind route`, lists all mapped routes with `[router]` and `[shell -> <target>; no router entry]` tags; `--kind` on a route keeps only those kinds of row)
  - `qa-mem locators [route|name]` (the page's code-map locators: how many a run confirmed on this build, and every one that is not, in full; with no route, one line of totals per page)
  - `qa-mem codemap-forget <folder>`, the signals triage `qa-mem finish` prints (app signals no bug explains yet, with their request numbers for `response-body`, severe ones first (a 5xx, a failed request, a 200 with an error body, a leak signature); a run whose `changes` leaves one unlisted also gets the fetch and XHR calls of the run that change data (a sign-in call, whose path ends in login, logout, token, authenticate and the like or is a POST to `/sessions`, changes none; a write elsewhere under an auth-named path, such as `POST /api/auth/users` or `DELETE /api/sessions/7`, does), a GraphQL call counted once `body-check --all` read it as a mutation, and lists the page's own OpenTelemetry export (`/v1/traces`, `/v1/metrics`, `/v1/logs`) apart as TELEMETRY (the browser's request list leaves out a page load that answered, so a form posted as one is not there), then client 4xx, then console errors and request loops; and up to 3 SUSPECT 200 calls (GraphQL and RPC calls, then writes, never login, session, token or profile paths) whose body the request log can't show)
  - `qa-mem body-check <run-folder> --slug <slug> <#> | --all` (the response body of request `<#>` on stdin, `playwright-cli -s=qa response-body <#> | qa-mem body-check ...`, refused for a sign-in, token or profile call, by its path or by a GraphQL operation `--all` recorded as `GetCurrentUser`, `Me` or `WhoAmI`, whose answer carries credentials; `--all` saves the request log and reads every unchecked GraphQL and RPC call, and one write and one failed call per endpoint and status (a body read, or gone, settles the rest), from the open browser itself, at most 30 (an answer the browser dropped when the page navigated is reported as gone, never as clean), and names a GraphQL call by its operation, `POST /graphql#SaveNote`: names a 2xx whose JSON is an error envelope (`error`, `errors`, GraphQL `errors`, a mutation's `data.<field>.errors` or `userErrors`, a write's partial failure, `success`/`ok` false, `status` `error`) or an HTML page on an API call, and a stack trace, SQL error or framework debug page in any status; the verdict is kept in `.data/bodies-<slug>.json`, so the call shows as a signal until a bug or note names it, and a clean body clears it)
  - `qa-mem case <run-folder> --slug <slug> <TC-id> PASS|FAIL|BLOCKED|QUESTION|NOT_RUN --note '<line>' [--evidence <png>]... [--unannotated] [--evidence-error '<why>'] [--bug <id>] [--assumption Q<n>] [--blocked-by approval|declined|precheck|setup|compatibility|sign-in|page|bug|person|rule|other]`
  - `qa-mem precheck-record <run-folder> <TC-id> <index> pass|fail|error --observed '<line>' [--busy '<range>']... [--candidate '<record>']... [--tenant <name>] [--build <build>] [--tz <IANA>]`, `qa-mem precheck-block <run-folder> <TC-id> [--note '<line>']`, `qa-mem precheck-plans <run-folder> [--tz <IANA>] [--json]` and `qa-mem precheck-apply <run-folder> <TC-id> <plan-id> [--tz <IANA>]` (live precheck results in `.data/precheck.json`, coordinator-recorded `BLOCKED` cases in `.data/run-precheck.json`, and deterministic resolution-plan proposals & application with agency timezone support)
  - `qa-mem record <run-folder> --slug <slug> '<json fragment>'` and `qa-mem finish <run-folder> --slug <slug> [--close]` (the explorer's run file, which only these write; the first call starts it from the brief, `INCOMPLETE` (`target` the tested page, an `--open-record` run's list page `entry_route`): `case` records one case as it ends (a PASS or FAIL note is what was seen, a BLOCKED or QUESTION note why; a FAIL names its bug; `--evidence` accepts repeatable `evidence/<TC-id>[-<slug>].png` on executed results (a FAIL its bug's `evidence/BUG-<m>[-<slug>].png` too), recording per file in `evidence_annotated` whether it is an Annotated image, alongside `--unannotated`), `record` merges a JSON fragment (bugs, questions, notes, coverage, `not_tested`, leads, changes, `stop_reason`, summary, env, `plugin_feedback`, the page's facts, locators, states and transitions, `pages`, cases (never their `evidence_annotated`), build, status `BLOCKED` with its `block_scope`; never `run_id`, `mode` or `target`) and refuses one ingest would park; `finish` saves the console and request logs, reads the bodies `body-check --all` reads, triages the signals once and prints what needs a look (app signals no bug or note explains, suspect 200s, a missing `stop_reason` or summary, what the stop check would send back); with nothing left, or with `--close`, it closes the run, `COMPLETED` only when the stop check is clean (a `BLOCKED` run stays `BLOCKED`, its unrecorded cases `NOT_RUN`))
  - `qa-mem run-cases <run-folder> --slug <slug> --steps '<json>'` (a ticket run whose brief has a MAY CHANGE block, never a `--mode precheck` one: the given cases from one step script, `{"TC-1": [step, ...], ...}`, at most 10 cases of 25 steps (with approved MAY CHANGE lines: one case a call, and a click, drag, check, uncheck or select names its control by locator, never by ref), each started at the brief's target (a section's host page, `sectionHosts`; the first without a second load when the page is there already; a first step that finds nothing after that load says so, as a dialog the case needs is not open); before each navigation it runs `body-check --all` for at most 20 s and prints what it found and the calls it did not reach; a step is a `playwright-cli` argument list of `goto`, `click`, `dblclick`, `drag`, `type` (`["type", "<text>"]` into the focused element, or `["type", "<locator>", "<text>"]`: a click on the field, its text cleared with Control+a and Backspace when it holds any (`--append` keeps it), then each key), `press`, `keydown`, `keyup`, `select`, `check`, `uncheck`, `hover`, `mousewheel` (`<dx> <dy>` pixels), `find`, `go-back`, `go-forward`, `reload`, `tab-select` or `dialog-dismiss` with no file option (`fill` is refused: it sets a value without a key), or a check, `{"check": "<locator>", "read": "text|value|visible|count", "expect": "<value>", "timeout": <s, at most 8>}`, read until it matches (in the page every 100 ms once the element is there, a count every 300 ms; `text` is what a person sees, a select's chosen option and an input's or text area's value too, a password's as dots, and matches when it contains `expect` as a whole word or number, `13` never inside `130`; a check whose wait the call's time cap cut fails `not finished: time cap` with what it read last, no NO MATCH);
    it prints each check's value and whether it matches, the end URL, the case image `evidence/<TC-id>.png` (boxing the first mismatched element on a NO MATCH, or the page where a step failed; a passing case keeps no image; a case with its own `{"capture": "<slug>", "target"?: ..., "label": "<text>"}` steps saves `evidence/<TC-id>-<slug>.png` at each, removed again when the case passes, with every image of the case an earlier call left; a failed image, the case's too, prints `image_error:`, fails nothing and leaves no file under its name; each image is taken in the steps' own call, or after a step run alone in its own call, and checked as `qa-mem evidence` checks one; a box is found in a nested frame too; a locator the steps can't read is boxed through playwright-cli's own read of it, plain without Pillow; otherwise without Pillow the browser outlines the box, above an open dialog too, and REPORT.md counts it highlighted), and for a step that failed its error and a snapshot playwright-cli writes to `scratch/<TC-id>-fail.yml`, stopping that case; on a framed app (the brief's `FRAME:` line) a locator that names no frame is looked for in that frame and in the top document (one only playwright-cli reads, a regex name, through its own locator, in a step and in the case image alike), and saved as it ran; found in both, the step fails without acting (name the frame, or narrow it by the part of the page it sits in); about 90 s a call, then it names the cases it didn't reach; a browser gone at a case's start, in any wording `session-check` reads as gone, is exit 1 `no browser open`, not a failed step; it records nothing: the explorer judges each case and runs `qa-mem case`;
    a NO MATCH's case image is taken right after that check, while what it read is on the page (a step that fails later replaces it with the page as the case stopped); a capture, or the case image, right after a `hover`, `select`, `check`, `uncheck`, `type` or a key other than Enter waits playwright-cli's settle first, as after a click; a capture's slug is 1 to 60 letters, digits, `.`, `_` or `-`, starting with a letter, once a case (`<TC-id>.png` is the case image's), and a capture that fails leaves the case its own image;
    a call of the steps that fails as a whole (the browser tool fails, is cut by its time limit or gives no answer) stops the case as `FAILED steps <first>-<last>: the batch failed: <why>` (`step <k>` for a call of one), blaming none of them, and removes the images it planned, which were never checked)
  - `qa-mem audit-bugs <run-folder>` (bug drafts and repro specs against `references/bug-draft.md`: a spec without `expect(`, a missing file or a draft hash memory doesn't store is critical; the handoff shows `repro ✓` or `⚠ <problem>` next to each bug, and a doubted draft caps REPORT.md's confidence at Medium)
  - `qa-mem init-status <init dir>` (which mapper chunks of the newest scan are settled, and which to map again with why; `remap`: the source folders whose route rows changed once their frontend map landed, with why and `scan_again` when the same scan lists files to map again; `route_warnings`: mapped rows on non-router routes and unmatched shell routes from the DB)
  - `qa-mem bugs [STATUS|ALL]`
  - `qa-mem bug-status <hash-prefix> <STATUS> [JIRA-KEY]`
  - `qa-mem bug-sync [--jql]`
  - `qa-mem inbox <project> [--stdin]` (qa-inbox's one call: the inbox search with read-only acli into INBOX.md, automatic local `qa-out/tickets/` ↔ `qa-out/archive/` archiving by each ticket's Jira status and restoration of open tickets assigned to the user, with DB path and `README.md` updates, and the filed bugs' Jira states through `bug-sync`; exit 2 without acli or with a signed-out one)
  - `qa-mem dup-check <run-folder> --all [--json] [--no-report] | <run-folder> <BUG-n> [--search <text>]... [--json] | <run-folder> <BUG-n> --assess <verdict> [--match <KEY>] [--reason <text>] | --query <text> [--jira-project <KEY>] [--exclude K1,K2] [--search <text>]... [--no-enrich] [--json]` (multi-angle open + recently resolved Jira search with conditional untyped fallback, selective `workitem view` enrichment, 1-hop `Duplicate` link following, and v2 `.data/jira-dups.json` persistence including failed/skipped/truncated status; `--no-report` skips `REPORT.md` rendering so Stage 4 can persist `--assess` before `report --handoff`; confirmed open duplicates suppress `workitem create` in the handoff while keeping `REPORT.md` free of triage text)
  - `qa-mem session-check [--record] [--build] [--keep-open]` (opens a read-only headless browser to `qaBaseUrl` and closes it unless `--keep-open`; use `qa-mem doctor` for an offline check of the local sign-in stamp)
  - `qa-mem dispatch <run-folder> --route <route> [--mode] [--focus] [--faults] [--known-bugs] [--open-record [--target-route <route>]] [--cases <ids> \| --all]` (one explorer's setup: run marker, unique slug and `.data/brief-<slug>.md` with the route's cases, its tickets' AC, the plan questions (ticket mode: its tickets'), open and answered, its page's or cases' `impact_map` entries, any matching `source_analysis.components[]` operational profiles (`## Component profile`, capped at 1,500 chars), `qa-rules.md`, the charter, the card (an explore brief's with 40 locators, 20 rules and 15 endpoints from code; a ticket or spot-check brief's focused on its cases' titles, steps and expected results, with up to 25 locators, 10 rules and 6 endpoints from code, and without the explore-only lists or the answered plan questions it prints below); `--target-route` makes `--open-record` open that exact detail page, even one behind another; it refuses while another run's marker under 8 hours old is live (another run folder, or one started by hand), naming that run and `qa-mem marker stop` (a closed run: its `qa-mem teardown`): one explorer at a time, a crashed explorer's route may run again; a batch of pages that never reached its end (its session stopped: an expired marker, or a `teardown --no-index` over 8 hours ago with no page after it) is ended first, its approvals pending again and the dispatch refused once (a `--mode precheck` one goes on); it refuses an approved timed action the dispatch carries (a live device effect, a `window` parameter, or under `qa-rules.md` time rules any `operational` item but a saved-record change; its given cases' items and a page's own in `routes`) before its window opens, after it ends, when its window has no date and clock range it can read (`tomorrow`, `12/10/2026`, `2:00 PM`), or when the window (its length and every day it runs on too), or a run from now, breaks `qa-rules.md`'s time rules in the agency's timezone (`not now:`); a case with `precheck_override: "accept_blocked"` runs read-only: none of the approvals only it needs reaches its brief (`READ-ONLY CASES:` lists them) or the clock, and the override ends when its precheck passes, a resolution plan unblocks it, or the batch ends; in ticket mode it refuses a `plan` or `ticket` with an AC no case covers, an `impact_map` entry with no case on its route and no `exclusion_reason`, a saved-walk route neither mapped nor in `source_analysis.ruled_out`, or an undecided needed approval, exit 2 with one line per gap; a `.data/consumers.json` it can't read is a gap until `qa-mem consumers --save` writes it again; with none its routes go unchecked;
    an approved item with a blank or placeholder target is refused like an undecided one; past the gate, the JSON line gains `warnings` when the plan lint names something for its given cases or when `--focus` adds stop conditions not backed by `qa-rules.md` (never a refusal);
    a case it gives again has its earlier images, `evidence/<TC-id>.png` and `<TC-id>-<slug>.png`, moved into `.data/prior-evidence/`: the report and the stop check find a case's images by name, so an earlier attempt's never count as this one's, and a case held back keeps its own; when a case given again is not run, or comes back BLOCKED over an earlier FAIL or QUESTION, its earlier result is kept, with its build and its bug, and its earlier images are put back)
  - `qa-mem page-start <url>` (the explorer's start: open, sign-in check and build in one call; a `qa` browser an earlier page-start left open is reused, the page in a fresh tab with the other tabs closed and the routes and offline mode undone, unless it was opened another way (session-check's, headed, another browser) or a recording or video is still running, which means a fresh browser; then `probe broken` on the page that opened, and in an explore run `probe map`, whose states (unvisited) and same-host links (transitions) it adds to the run file, keeping any the file already has; JSON with the `browser` it opened, `broken` (the probe's hits) and `map` (the states found and the count of links), `probe_failed` when a probe couldn't run (the start stands), `section` (`route`, `group`, `titles`) when the URL names a section of a `sectionHosts` page, which it opens without its `#/section/...` part, and `block_scope` when blocked)
  - `qa-mem probe broken|map|narrow|dark|keyboard`
  - `qa-mem probe canary <typed text>` and `qa-mem probe rows <css of a row>` (the explorer's read-only page checks, run by the tool in the top document and in each shown iframe, at most 5, a frame's findings named by the prefix a locator takes in it: `broken` lists visible breakage, `map` the same-host links and in-page states (a menu's opener, an icon-only one by its label, never its items, which act or navigate, nor a hidden or disabled trigger; frames of hosts outside `allowedHosts` left out), `narrow` runs `broken` at 390x844 and puts the window size back, `dark` reads text contrast in light and dark mode (on the browser's own canvas where the page paints no background) and clears the emulation, `keyboard` presses Tab up to 40 times and Shift+Tab, as a person does, and nothing else (no Enter, Space or click; each control's look before it had the focus is noted without setting an attribute): JSON with `stops` (the focus order), `no_focus_ring` (a control whose look did not change with the focus), `unreachable` (a shown, enabled control a click could use that Tab never reached, listed once the walk came back to its first stop: `wrapped`), `traps` (Tab keeps the focus, or cycles without reaching the rest), `escaped_modal` (with `in_modal` and `dialog`: focus that left the open dialog) and `reverse_mismatch` (Shift+Tab not retracing the order), `canary` the elements showing the text typed and whether markup in it became elements, `rows` the rows' text in the order shown on screen (a row a filter hid left out); exit 1 when the browser can't be read)
  - `qa-mem api-probe <GET|HEAD|OPTIONS> <url> [--header 'Name: value']` (one read from the signed-in browser, no cookie or token read: JSON `{status, ok, headers, body}` with contract headers only and a scrubbed body cut at 4000 characters; `allowedHosts` only, never login/session/token/api-key or profile (`/me`, `/profile`, current user) paths or `Authorization`/`Cookie` headers; also refused: a write method, method-override headers and a `_method` parameter)
  - `qa-mem evidence <png> ([--selector <css>]... [--locator <pw-locator>]... [--ref <ref>]... \| --no-box) [--keep-raw] --label <text>` (an evidence image with its box and label in one call; on a framed live run, unprefixed `--locator` targets look in the brief's `FRAME:` prefixes first; the screenshot is written under a dot-temp name, `evidence/.<name>.png.tmp`, and gets its name only once checked and annotated, the run-cases images too, so one a killed call writes late never lands under it (the teardown removes such a temp file); each box is read again after the screenshot, and one that moved more than 2 px, left the page, or a changed URL retakes the image once, then refuses it; a failure, exit 1, saves nothing and removes an earlier image under the name (a run-cases image's too: one rule, `finish`'s); each box gets a red band with a 1 px white edge on both sides, drawn outside it and, on a side where it would leave the image, just inside the box's edge; Pillow paints every box's inside back after the bands, so no band covers another box (a box inside another keeps its own); with Pillow, a one-colour image is refused when it has a box and kept under `--no-box` with `blank: true`; the label's font is the system's (DejaVu Sans or Noto Sans on Linux, Segoe UI or Arial on Windows, Arial Unicode on macOS), else Pillow's own, and a character it can't draw is written as its code, `→`)
  - `qa-mem console-card <png> [--match <text>]` (a bug's console errors from the open page since it last loaded (`console error`: never an earlier page's), redacted, drawn as an Annotated image beside its screenshot: each message once with its source and count; `--match` is redacted as the messages are, so the message as the console showed it still matches; without Pillow it makes none and says so)
  - `qa-mem plan-find <project> (--keys K1,K2 | --run DIR)` (also finds one ticket's part of a multi-ticket run folder)
  - `qa-mem plan-lint <run-folder> [--cases TC-1,TC-2] [--json]` (Run approvals' first read: test data, needed approvals, component preconditions & compatibility, the dispatch gate's refusals and the plan lint's warnings; read only, no memory DB; denied to the explorer)
  - `qa-mem teardown <project> <run-folder> <slug> [--no-index]` (the coordinator's call after each explorer: when the explorer ended without `finish` (its run file missing or `INCOMPLETE`) it saves the browser's requests and console errors and closes the browser, leaving the run file as it is; a finished explorer's browser it leaves open, warm, for the next page's or run's page-start, and closes after a dead sign-in (next-action `recover_sso`); then `marker stop`, `report` (the folder read once and each run file's signals triaged once, for the history, the render, the audit and the index), the prune of the run's snapshots and temp files, and the next action; it prints REPORT.md's result line and What to do next, then the handoff up to and with What to do (and its report validation warnings), the report's path, the prune count, any `REPEAT BLOCKED:` diagnosis line with recent run denial/tool-failure counts when a case stays `BLOCKED` across attempts, and a last line `next-action: <json>`; `--no-index` skips `qa-out/README.md`)
  - `qa-mem prep <project> <keys...> [--query <text>] [--repo <dir>]... [--workspace <dir>]...` (JSON: `keys`, `acli` (false with `acli_error` when acli's first failed call says it is signed out; no `auth status` call), `config`, `config_missing`, `tickets` (each ticket's view, its `issuetype` as a name, and comment list read in parallel; memory's lookup reads `--query` first, then their text, newest comments and linked tickets' summaries), `plan_state` with `drift`, `plan_skeleton` (`kind`, `created`, `env`, each ticket's `source_snapshot` and `issue_type`), `rules`, `context` (with `code`: the rules and endpoints of the top 3 `candidate_routes`, the ticket's words first and up to 15 of 40 kept for linked server rows; `open_questions` on those routes or tickets; `route_risk`: the top 5 routes' bug history, untested rules, unvisited states and repeated deferrals, never console signals; `deployed_build`, `last_tenant`, `codemap_behind`), `source`, and `routes`, `bugs_open`, `bugs_fixed` only while the tickets have no run or drifted; a plan's `known_bugs` (its text, or the bugs listed on it or a ticket, one object alone a list of one) reaches every dispatch of its run without `--known-bugs`)
  - `qa-mem history [route] [--builds N] [--json]` (build over build: runs, case results, bugs new / fixed / regressed; or a page's timeline)
  - `qa-mem blindspots [route] [--json]` (what runs keep leaving unchecked: mapped endpoints no run observed on this build, writes that only ever got a 2xx, unvisited states, `not_tested` lines 2+ runs repeated, and deferrals that hit several pages; the explorer's stop check sends a `COMPLETED` explore page back once when its card listed UNVISITED STATES, UNEXERCISED ENDPOINTS or UNTESTED TARGETS and its run has neither `coverage` nor `not_tested` of its own (what `finish` records itself does not count))
  - `qa-mem hotspots [--top N] [--json]`
  - `qa-mem bug-match <route> <symptom> [--endpoint <METHOD /path>]` (likely duplicates before a new draft: reworded, on a page sharing a call or on the same endpoint, a thrown error on any page, NOT A BUG and fixed ones included; the `PostToolUse` hook also runs the lookup, read-only, when the explorer writes `bugs/BUG-*.md` from its route, title, Actual and Network line, and tells it when the draft looks like a NOT A BUG or an already fixed bug, so one that skipped the step still hears; advice only: it never blocks the write, and a missing or busy DB means silence)
  - `qa-mem patterns [--min-pages N] [--json]` (one kind of bug on 2+ pages, from the `heuristic`/`pattern` explorers record)
  - `qa-mem questions [open|resolved|all]`
  - `qa-mem answer <id> <answer> [--tenant <name>]` (answered questions show on cards as DECISIONS; `--tenant`: for that tenant only)
  - `qa-mem remember <route|*> <kind> <text> [--build-scoped] [--source <src>] [--tenant <name>]` (a pinned fact of your own; `--tenant`: for that tenant only)
  - `qa-mem forget fact <id> | question <id> | trace <id> | page <route> [--force] | findings` (`question` removes an answered or open question, such as an approval that no longer holds: an answer given in a ticket's plan shows on the cards of that ticket's runs only, and one stored with no ticket shows on every card until it is forgotten; `trace` removes one persisted trace and its hints; `card <route> --ids`, `questions all` and `traces` show ids; `findings` clears what runs found and tried: after a dated copy of the memory DB beside it, it removes bugs in every status, coverage, the signal baseline, blind spots and the run history, and keeps locators, facts, questions, pages, states, the code map, persisted traces and the signals you ignored, so an explore run still counts the kept states and endpoints as seen; a run that finds nothing to forget copies nothing)
  - `qa-mem traces [route] [--json]` and `qa-mem trace-save <project-dir> (--stdin | '<json>')` (inspect stored traces with `traced_at`, `ingested_at`, file/hint counts and `hint_counts` in `--json`, or save SHA-1-anchored trace knowledge)
  - `qa-mem stale <build>`
  - `qa-mem search "<words> [-exclude]"` (stemmed; facts with their ids, bugs and the code map; relaxed to 2 of 3+ words when nothing matches all)
  - `qa-mem card <route> [--focus <terms>] [--ids]`
  - `qa-mem where`.

## Safety (hook: `hooks/guard.py`, `PreToolUse` on every tool)

The guard prevents mistakes during QA work; it is not a sandbox. It cuts a Bash call at `;`, `&&`, `||`, `|` and newlines, reads each command's words with `shlex`, checks them against the rules below, and approves a call only when it fully checked every command in it. It removes line continuations first, as bash does (a comment still ends at its newline). A call it can't read simply (a `$` the shell fills in, `$(…)`, a backquote, a heredoc, a loop's words, a subshell, a `{ … }` group, `&`, `|&`, process substitution, another program naming a guarded tool) gets no decision: Claude Code's own permission check decides it, also when it names `playwright-cli`, `acli` or `qa-mem` (setup adds no broad allow rule that would run it unchecked, ADR 0017). It is denied when it names a browser profile or the data folder, or holds a held command (rule 4).

**Scope:** the hook runs on every tool call, but it decides only QA work (`guard_paths.in_scope`): any call of the `qa-explorer` or `qa-mapper`; any call while a run marker is live; a Bash call that names `playwright-cli`, `qa-mem` or `sqlite3`, the data folder or a browser profile folder, or a folder above the data folder short of HOME (`~/.local/share`, `~/.local`), as written or as the shell reads it; and a file tool whose path is in or above the data or a profile folder. Every other call gets no decision (the hook doesn't even load the rules for it). `playwright-cli` and `qa-mem` stay checked in every session: their plain calls run at once only through the guard (`setup-permissions` adds no broad rule for them), and their hazards are denied in any session. An error in the scope check counts as QA work.

| # | Rule | What the guard does |
|---|---|---|
| 1 | Jira stays read-only | denies `acli` except reads (`view`, `search`, `list`, `get`, `comment list`, `auth status\|login`, `--help`, `--version`; command words first) and non-read Atlassian/Jira/Confluence MCP tools |
| 2 | The browser stays on `allowedHosts` and keeps its session | `goto`/`open`/`tab-new` only to `allowedHosts`, and an `eval`'s URLs (`https://…`, `wss://…`, `//host`) too when the script reaches the network or navigates (`fetch`, `XMLHttpRequest`, `sendBeacon`, `WebSocket`, `EventSource`, `import(`, `location`, `open(`, a `src` or `href` assignment): a URL only compared or in a selector passes; denies `cookie-list\|get`, `localstorage-` and `sessionstorage-get\|list`, `request`, `request-headers`, `response-headers`, `state-save`, `tracing-start`, `run-code`, `delete-data`, `attach`, `install`, and `--config`, `--cdp`, `--endpoint`, `--extension` anywhere; an `eval` reading `document.cookie` or storage values (`getItem`, `localStorage[…]`, `localStorage.<key>`) or sending a write (`fetch` with POST/PUT/PATCH/DELETE, `XMLHttpRequest`, `sendBeacon`). An option before the verb that isn't a global one (`-s`, `--raw`, `--json`…) leaves the call to Claude Code's check (denied when it names the data folder). `route` and `network-state-set` run whatever the run's `faults` says: the brief tells the explorer whether to use them. The explorer also may not clear or set cookies or storage, `state-load`, `webmcp-call`, `install-browser` or `open` a new browser; its `upload` and `drop --path` take any non-secret file in `qa-out/` or `references/upload-fixtures/`, never a folder or a link out |
| 3 | Your sign-in and the memory DB stay safe | denies any word or redirection inside a browser profile (`open --profile` with `main` or this config's own profile aside) and `Read`/`Grep`/`Glob` on one; writes into the data folder (`>`, `>>`, `rm`, `mv`, a `cp` destination, `tee`, `truncate`, `sed -i`, any `sqlite3` naming the data folder or a path in it, relative too, but `sqlite3 -readonly <db>` with no other option than `-header`, `-json`, `-line`, `-csv` and SQL naming no file there, which goes to Claude Code's check, `playwright-cli --filename` and `video-start <file>`, the image of `qa-mem evidence` and `console-card`, the file tools) and removing it or a folder above it short of HOME |
| 4 | Memory removals and Jira bugs ask | `qa-mem forget findings`, `codemap-forget`, `setup-permissions --apply`, `session-reset` and `bug-submit` ask you, each only as one plain command: a call that holds their words as the shell reads them in any other form (a wrapper, operator, loop, redirection, group, `$`, or another program around it) is denied, since Claude Code's own check could run it unasked; `bug-submit` is denied to every agent and while a run is live |
| 5 | The `qa-explorer` writes only in `qa-out/` | its writes and removals (`Write`/`Edit`, `>`, `>>`, `rm`, `mv`, `cp`, `tee`, `mkdir`, `touch`, `truncate`, `sed -i`, `playwright-cli --filename`, `video-start <file>`, `qa-mem evidence`, `console-card`) only in the project's `qa-out/` (`/dev/null` aside), live run or not, as written and as real paths (no link out); never on a file `qa-mem` owns (`run-*.json`, `plan.json`, `precheck.json`, `brief-*.md`, `REPORT.md`, `INBOX.md`, `JIRA*.md`, `jira-comment*.txt`, the run marker `.active`, `plugin-log.jsonl`, `*.ingested`/`*.error` sentinels, the data folder's `prior-*`, `consumers*`, `jira-dups`, `releases`, `history`, `next-action` and `bodies-*` files; by name, any case) nor in `qa-out/bug-drafts/`, `qa-out/init/`, `qa-out/archive/` or `qa-out/traces/` (case-folded), and `rm -r`, `mv` or `cp -r` of no folder holding one; `mv` also takes a `.playwright-cli/` capture out, and `cp` copies no secret; no coordinator or manual `qa-mem` command (`report`, `ingest`, `dispatch`, `marker`, `rundir`, `plan-lint`, `precheck-block`, `precheck-plans`, `precheck-apply`, `trace-save`, the source reads `consumers`, `trace-context`, `prep`, the user's memory writes…); `curl`/`wget` only with a full URL on `allowedHosts`; no `nc`, `ssh`, `scp`, `telnet`, `socat`, `ftp` or `aria2c`; no secret read (`.env*` but templates like `.env.example`, keys, credentials, `.git/config`, or paths through `.ssh`/`.aws`/`.azure`/`.gnupg`/`.kube`/`.docker`/`.password-store`), nor a search above a credential folder. Not denied: an interpreter, shell or script, another agent CLI, a form the guard can't read, and a non-secret read outside its run (but a `Read` of a file config `explorerReferenceFiles` lists) go to Claude Code's own check (Pi refuses a subagent's), so its black box (it tests as a user, reads no source) is its instruction only |
| 6 | The `qa-mapper` reads source | its reads of the project, its code maps, the plugin's references and the folders config `sourcePaths` lists run at once; no secret file (`.env*`, keys, credentials, `.git/config`), credential folder (`.ssh`, `.aws`, `.azure`, `.gnupg`, `.kube`, `.docker`, `.password-store` anywhere in a path, case-folded), qa-sdet data or config, nor a `Grep`/`Glob` rooted above one; any other read goes to Claude Code's check (in Pi: refused); `Write`/`Edit` only `qa-out/init/code-map-<area>[-<n>].json` (checked lexically and really, no unexpanded `$VAR`) |
| 7 | Plain calls run at once | the plain calls listed under the table |
| 8 | Fail closed | a guard error on a call of QA work denies it; a command over 100 KB is denied |

**Rule 7, plain calls run at once:** a closed grammar: a command is approved only when its tool, every flag and every file are ones the guard names, so an unknown flag (a GNU abbreviation such as `--comp` too) or tool is simply not approved. Approved: `playwright-cli`, the plugin's `qa-mem` (but the asks), read-only `acli`, `sleep` up to 120; `true`/`:`, `pwd` (`-P`/`-L`), `echo`, `printf` (no `-v`), `date` (`-u`, `-R`, `-I…`, `--iso-8601`, `--rfc-email`, `-d`/`--date`, `+FORMAT`; also with one leading literal `TZ=<IANA>` matching `^[A-Za-z_]+(/[A-Za-z0-9_+-]+)*$` strictly before bare `date`, e.g. `TZ=America/Chicago date '+%F %T %Z'`), `command -v`/`-V NAME`, `basename`, `dirname`, `seq`; the pipe filters `head`/`tail` (`-n`, `-c`, `-q`, `-v`, `-N`), `wc` (`-l`, `-w`, `-c`, `-m`, `-L`), `cat -n`, `grep` (`-i`, `-n`, `-v`, `-c`, `-E`, `-F`, `-o`, `-q`, `-w`, `-x`, `-h`, `-H`, `-l`, `-L`, `-A`, `-B`, `-C`, `-m`, `-e`, `--include=GLOB`; `-r`/`-R` below) and `jq` (`-r`, `-c`, `-e`, `-S`, `-M`, `-s`, `-R`, `-n`; no `env`, `$ENV`, `import`, `include`, `modulemeta`, `#` or newline in its program) on a pipe or on readable files, and `cut`, `tr`, `sort`, `uniq` on a pipe only; `sed -n 'N[,M]p'` on a pipe or on readable files; `ls` (`-l`, `-a`, `-1`, `-h`, `-t`, `-r`, `-S`) of a readable folder.
Also approved: `cd [-P|-L] DIR` into a readable folder or the project root (without adding project files to the read set), only as the first command with no redirections and followed strictly by `&&` (and later segments chained only by `&&` or `|`, never `;`, newline or `||`; a bare name only with no `CDPATH`; not `cd -` or a bare `cd`), later paths read from there; `awk [-F SEP] [-v NAME=VALUE]… 'PROGRAM' [FILE…]` on a pipe or readable files, its program free of `system`, `|`, `>`, `getline`, `@`, `ENVIRON`, `ARGV`, `ARGC`, `SYMTAB`, `PROCINFO`, `FUNCTAB`, `extension` (a comparison with `>` goes to Claude Code's check), no `-f`; `grep -r`/`-R` on readable folders holding no secret (and for `-R`, which follows links, no link) and at most 5,000 entries; a glob in a path's last part for `ls`, `cat`, `head`, `tail`, `wc`, `grep` and `sed -n`, when it matches at least one path and every match is readable (matched as with `dotglob` and `nocaseglob`, `*`, `?` and a plain `[…]`; quote `--include='*.yml'`).
Readable: in the read set, the same for the explorer and the main session: `qa-out/`, the project's and the run's `.playwright-cli/` and the plugin's references, as written and as its real path; never a link, a folder (but for `ls`, `cd` and `grep -r`), a secret, `~+`, `~-` or `~user`. An input redirection reads too; outputs only into a run folder (the explorer's: below) or `/dev/null`. Not approved: a glob in a folder part, a brace list, a glob with no match, a `$` outside single quotes, any other leading assignment (beyond the one literal `TZ=<IANA>` before bare `date`) or wrapper in front, and every other tool (`rg`, `diff`, `file`, `stat`, `curl`, `test`, `egrep`, a loop…): use the `Grep`, `Read` and `Glob` tools.

Also approved for `qa-explorer`, live run or not, on the paths rule 5 lets it write in `qa-out/`: outputs (`>`, `>>`, `playwright-cli --filename`/`video-start`, `qa-mem evidence`/`console-card`); `mkdir` (`-p`); `tee` (`-a`); `rm` (`-f`, `-r`); `truncate -s N` (`-c`); `sed -i 's/A/B/'` (or `/g`: one substitution, no other flag); `cp`/`mv` (`-f`, `-n`; no `-t`, no `-r`) of readable files (above) into a file or folder there; `Write`/`Edit`; and `Read`/`Grep`/`Glob`/`LS` in its run, the `.playwright-cli/` captures and the plugin's references, plus `Read(~/.config/qa-sdet/config.json)` and `Read` of each file config `explorerReferenceFiles` lists (opt-in, Config). For `qa-mapper`: its reads (rule 6) and its `Write`/`Edit` of its code map.

**Asked of you** (`ask`, even where an allow rule covers the command): rule 4 (`qa-mem forget findings`, `qa-mem codemap-forget`, `qa-mem setup-permissions --apply`, `qa-mem session-reset` and `qa-mem bug-submit`, the plugin's one Jira write: in Pi a hold, refused without a terminal). A click on a control that deletes is not asked: the run's approvals (`MAY CHANGE:`) say what it may change.

**Expansions and unchecked shell forms:** a call with a `$` the shell fills in (unquoted or in double quotes, `$'…'` and `$[…]` too), a `$(…)`, a backquote, `&`, `|&`, a subshell `(…)`, a `{ … }` group, a heredoc, or process substitution (`<(…)`, `>(…)`) is never approved; it goes to Claude Code's own check, `playwright-cli`, `acli` and `qa-mem` calls too, and so does a program that names one in its words (`git commit -m "fix(qa-mem): …"`, `rg qa-mem`, `xargs`, `time -p`). A word the shell fills in is not checked as a URL or a file (`goto "$URL"`). Such a form is denied when it names a browser profile or the data folder, or holds a held command. In single quotes those characters are text (`fill e5 '$5'` and `goto 'https://…?a=1&b=2'` are approved). The guard reads a form only when it reads it as bash does: `$$` and a `${…}` that holds more than a name (`${x:-…}`) count as forms it can't read, and a call with a control character (a carriage return) is denied. A program called by its path is never approved at once.

**Log:** every denial and qa-sdet-related auto-mode denial (`PermissionDenied` hook; in Pi, layer `pi`), every hold (`hold` events: a held command the guard asked you about, its kind and the masked call; `analyze`, the digest and run summaries count them), hook errors (Pi's own hook crashes and timeouts too, through `hooks/log_event.py`), lint and draft-match notes (`nudge` events of kind `file_lint`, `code_map_lint` and `draft_match`), failed qa-sdet tool calls (`PostToolUseFailure` hook; not a `grep` that found nothing, nor a bare `qa-mem` call, which logs its own error; an explorer's or mapper's failed Write or Edit with its file), run summaries (with the run id, the trace's span and the time and failures of its slowest verbs; how its snapshots were taken, the bytes its browser calls printed and the images it read, counts only), each explorer's and mapper's token use, each prep's block sizes, notices (a fallback or a part of a run lost that nobody would see otherwise: a browser client or warm start that fell back, a probe or start record that failed, a browser that hung on close, a run-cases time cap, a stop check left open, a memory or report write that failed, a Pi subagent that failed or changed model), user notes and `plugin_feedback` lines go to the project's plugin log (`qa-out/plugin-log.jsonl`, once `qa-out/` exists; secrets masked in every field; an event of a live run names its run, page and run id; one written in Pi says `host` pi).
It keeps the newest 2,000 events: lib's writer trims it once it passes 2,200 lines or 2 MB, and a trim keeps up to 200 older user notes (the guard only appends, and writes nothing to a log past 8 MB); `"pluginLog": false` in config turns every write off. `qa-mem plugin-log analyze` reads it into findings on this machine;
nothing is sent anywhere. The hooks keep a line per explorer Bash call (its decision, the rule or blocking word, the verbs it ran, a hash of the command) in `<run-folder>/.data/trace-<page>.jsonl`; `qa-mem plugin-log export` (`/qa-sdet:qa-feedback export`) renders an anonymized digest, `--clear` (`report`) then removes what it reported.

**Known guard limits** (pinned in `tests/test_guard.py`, `KnownLimits`):

- It checks command text, not intent, and only QA work (Scope): outside it, an `acli` or Jira MCP write goes to Claude Code's own check.
- Obfuscation is Claude Code's check to judge (in auto mode, its classifier): a program, path, URL or held command's word the shell builds (`P=playwright-cli; $P goto …`, `goto "$URL"`, `qa-mem forget "$WHAT"`, `$'\x70…'`), inline code or piped text in your session, `find -exec`/`-delete`, `xargs`, archivers and other unusual tools against the profile or the DB get no decision.
- Page JS that builds a name, URL or method at run time (`'Del'+'ete'`, `window['local' + 'Storage']`, a call of `window['fet' + 'ch']`) passes; escapes in it are not decoded. An `eval`'s URL counts only beside a network or navigation word as written.
- An option before the `playwright-cli` verb may hide it (`--filename x.png cookie-list`), so such a call goes to Claude Code's check; and `sqlite3 -readonly` on the memory DB does too, its dot-commands (`.output`, `.shell`) included.
- In Pi, which has no permission check of its own, a main-session call the guard leaves undecided runs at once, a form it can't read included (`playwright-cli -s=qa cookie-list &`); the hazards it reads are denied or asked there all the same. A subagent's undecided call is refused, with the hint to write it as plain commands, and logged as a denial.
- The `qa-explorer`'s black box is its instruction: its interpreter, script, other agent CLI, form the guard can't read or read of the source goes to Claude Code's own check (in auto mode, its classifier: the only check on what a page could steer it to do through one); in Pi it is refused.
- The `qa-mapper` must search source folders: its `Grep` of one reads a secret-named file that is neither hidden nor ignored (`src/credentials.json`) unless it names a `glob` or `type` (it has no Bash, network or browser, and its code maps are scrubbed). In the main session, a folder walk at or above the data folder (`grep -r x ~`), a `Glob` listing names, a Playwright MCP server (do not install one for qa-sdet) and a `curl` write to an allowed host (it carries no QA sign-in) are not guarded.

## Privacy

- **Login:** your QA session lives in `~/.local/share/qa-sdet/profiles/<app>-<host>-<browser>-<hash>` (one per app, `qaBaseUrl` origin and browser; mode `700`; the older shared `profiles/main` moves there on the next run). Only the browser reads it; the guard denies commands that name the profile or write the data folder (a walk of the whole home folder is not blocked: see Known guard limits). `qa-mem browser-open` strips every `PLAYWRIGHT_MCP_*` and `PWTEST_*` env var so personal cookies never enter the QA browser. `qa-mem login-finish` moves the sign-in window's session cookies and session storage to the headless browser through a script file that is owner-only, in `$XDG_RUNTIME_DIR/qa-sdet` (memory) and deleted at once; the profile's `.meta.json` keeps only the window's User-Agent. qa-sdet never extends a session the app or its sign-in provider ends. To sign out, `qa-mem session-close`; to delete this app's sign-in, `qa-mem session-reset`. Uninstalling the plugin leaves `~/.local/share/qa-sdet/` and `~/.config/qa-sdet/` intact; delete them yourself if desired.
- **Page snapshots:** `playwright-cli` writes snapshots under `<project>/.playwright-cli/` (excluded from git); teardown removes the current run's snapshots and any older than 7 days.
- **Redaction:** ingest scrubs auth/cookie headers, known token formats (JWT, GitHub, Slack, AWS, GitLab, Atlassian, `sk-` keys, private keys, `Bearer` tokens), URL credentials (a password with no user too), token query parameters and curl's credentials (`-b`/`--cookie`, `-u`, a `--data` form's secret, a secret-named `-H` header) from Markdown/text files, plus secret-named keys and cookie objects in JSON, and a secret-named pair of a JSON body a JSON string quotes. Network captures, signal logs, console cards, evidence labels and the plugin log also lose a secret name's value (`password=…`, `token: …`); plans, briefs, memory and bug hashes keep it ("Password: 8-64 characters" is a rule there). A network capture or log with a byte that isn't UTF-8 is still scrubbed; a bug's file the scrub can't read (other text that isn't UTF-8, JSON that doesn't parse) is not linked or listed to attach, and the handoff's validation warnings name it. Repro specs lose literal tokens only so they remain runnable. A sentence that only names a password ("the password field") is left as it is, and so is a one-word value after a colon ("Password: required") — keep real passwords out of notes — and screenshots and videos cannot be scrubbed, so inspect them before attaching to Jira. `browser-open` prints a URL outside `allowedHosts` or on `ssoHost` (even when `allowedHosts` lists it) without its query (a sign-in page's URL carries a client id, a state and a nonce), and a recorded sign-in deletes the page captures that name `ssoHost`.
- **Source code:** `/qa-sdet:qa-init` runs locally; secret files are skipped and mappers write `[secret]` instead of literal values.

## Development

The plugin itself needs only `python3` (3.12+) and the standard library. Developer tools are separate: they live in a repo-local `.venv` (Python 3.15, from `.python-version`) that the plugin never uses.

**Needs:** [uv](https://docs.astral.sh/uv/), `make`, `curl`, Linux x64. Optional: `claude` on `PATH` for `make validate`, Go for the pre-commit hooks that build `gitleaks` and `actionlint`.

```sh
make setup          # .venv from uv.lock, plus checksum-verified gitleaks and actionlint in .venv/bin
make hooks          # Git pre-commit checks: ruff, JSON/YAML, merge markers, large files, secrets, workflows, docs contracts
make check          # the routine gate, its targets at once and test-pi after them: lint, typecheck, typecheck-pi, test, test-runtime, validate, security, test-pi
```

| Target | What it runs |
|---|---|
| `make format` | `ruff format` and safe `ruff check --fix` |
| `make lint` | `ruff check`, `ruff format --check`, `actionlint` on `.github/workflows/` |
| `make typecheck` | `mypy` against the Python 3.12 floor (`lib/qa_sdet/contracts.py` holds the JSON types the code imports) |
| `make test` | the unittest suite in `.venv`, property tests (Hypothesis) included; `tools/run_tests.py` runs each test file in its own process, one per core, and prints a failing file's output and one summary line |
| `make test-runtime` | the same suite on Python 3.12 with the standard library only: the runtime contract |
| `make typecheck-pi` | `tsc --noEmit` on `pi/` and `tests/pi/` against the types of the Pi installed in `~/.pi/agent/install` (`PI_MODULES=` names another); TypeScript 5.9.3 comes through `npx`; skipped when either is missing |
| `make test-pi` | the Pi extension's bridge and hook tests (Node 22+, no npm dependencies) |
| `make test-browser` | `qa-mem` against the fixture app in a real browser (needs playwright-cli and Chrome or Edge; not part of `make check` or CI; never beside a QA run); `tools/run_tests.py --per-test` runs each test in its own browser and process, on half the cores |
| `make coverage` | line and branch coverage, hook and `bin/qa-mem` subprocesses included; `tools/run_tests.py --coverage` runs each test file in its own process, one per core; writes `coverage.xml` |
| `make security` | `gitleaks` over the full history and the working tree (`.gitleaks.toml` lists the reviewed exceptions), `pip-audit` of every dependency group in `uv.lock` |
| `make validate` | `claude plugin validate` (manifests, skills, agents, hooks) and `tests/test_docs.py` (docs and code agree) |
| `python3 tools/bench_browser.py` | how long `qa-mem`'s browser work takes against the fixture app (page-start, probes, api-probe, evidence, body-check, run-cases, single commands by client mode) and the guard hook's latency, with the browser commands, processes and page snapshots each took and whether its result was right; everything in a temporary HOME, `--only`, `--repeat`, `--modes`, `--json`; copy it into another checkout to measure that one (needs playwright-cli and Chrome or Edge, never beside a QA run) |
| `python3 tools/impact_baseline.py` | one live `/qa-sdet:qa-plan` session on a fixture (`--fixture`, default the agency-label `tests/fixture-impact`; `tests/fixture-impact-defect`, `-memory` and `-rules` too) in a sandbox (stub acli serving the fixture's ticket and comments, temporary config and memory DB, `--memory-db` a seed script or DB to start from, the plugin from HEAD), scored by `tools/impact_score.py` against the fixture's answer key: affected locations found, covered by a case on their route (or a shell route a location's `shown_at` lists), one entry each, wrong routes, required cases, discovery gaps reported, and the plan's structure (wiring, ACs covered, lint warnings, duplicates, scope, findings, memory corrections, a Defect fix's oracle); spends real tokens, capped by `--budget` and `--minutes` |
| `make architecture` | import boundaries (the guard and its `guard_*.py` modules import nothing from `lib/`) and lib's copy of the guard's host rules |
| `make bump` | before a push: picks the bump from the Conventional Commits since the last `v*` tag (breaking → major, minor while 0.x; `feat` → minor; else patch), only when `lib/`, `hooks/`, `bin/`, `skills/`, `agents/`, `references/`, `.claude-plugin/`, `pi/` or `package.json` changed; updates `plugin.json`, `package.json`, `pyproject.toml` and `uv.lock`, commits `chore(release): X.Y.Z` and tags `vX.Y.Z`. Push with `git push --follow-tags` |
| `make mutation` | a bounded mutmut trial on the redactor, the host rules and the verdict (`MUTANTS=...` to choose); a few minutes |

**Layout:** `.claude/CLAUDE.md` ("Module map") lists each `lib/qa_sdet/` module with the commands it owns; `tests/test_docs.py` keeps that list in step with the files and with the order they import each other in.

Dead-code check (by hand, not a gate): `uv run --group analysis vulture lib/qa_sdet hooks bin/qa-mem --min-confidence 60`. A long property run: `HYPOTHESIS_PROFILE=extended make test`.

Without `make` or uv, the suite still runs as before, one test at a time: `python3 -m unittest discover -s tests` (property tests skip).

The fixture app with planted bugs, for a live run:
```sh
python3 tests/fixture/serve.py 8765 &
QA_SDET_CONFIG=/home/you/qa-sdet-fixture.json claude --plugin-dir . -p "/qa-sdet:qa-explore http://localhost:8765/form.html"
```
The config needs `app`, `"qaBaseUrl": "http://localhost:8765"`, `"allowedHosts": ["localhost"]`, `ssoHost` and `browser` (`browser-open` refuses to start without it). `QA_SDET_CONFIG` points qa-sdet at that separate file, so your real config stays as it is.

**CI** (`.github/workflows/`): `ci.yml` runs the same targets on every push to `main` and every pull request: lint and types, tests with coverage (3.15), the 3.12 runtime contract, plugin validation, and secrets plus dependency audit. `codeql.yml` runs CodeQL on the Python code and the workflows (push, pull request, weekly); keep the repository's CodeQL *default setup* off. Dependabot (`.github/dependabot.yml`) proposes weekly updates for `uv.lock` and the action pins; the pre-commit revs (`uv run pre-commit autoupdate`) and the gitleaks and actionlint pins in the `Makefile` are updated by hand.

**SonarQube Cloud** (optional, free for public repositories): the `test` job sends coverage and code to SonarQube Cloud only when the `SONAR_TOKEN` secret exists (never for pull requests from forks). To turn it on: sign in at sonarcloud.io with GitHub, import this repository, turn off *Automatic Analysis* in the project's settings, create a token and add it as the repository secret `SONAR_TOKEN`, and check that `sonar.organization` and `sonar.projectKey` in `sonar-project.properties` match the project. The default *Sonar way* quality gate (new code: no new bugs or vulnerabilities, A ratings, 80% coverage, at most 3% duplication, every hotspot reviewed) fits this repository.

**Troubleshooting:** `make` reporting a stale lock means `pyproject.toml` changed: run `uv lock`. uv downloads Python 3.12 for `make test-runtime` when it isn't installed: that target tests the runtime floor with the standard library only, as users run the plugin. An existing `.venv` moves to the new `.python-version` on the next `make setup`.

## Known limits

- One QA run at a time per machine: runs share the `qa` browser session, this app's profile, and per-project run marker (`qa-out/.active`).
- A sign-in provider that binds a session to the device (a browser-bound token, a device certificate) or keeps it short still asks you to sign in again: qa-sdet keeps every bit of the session it is given, and extends none. A custom sign-in on the app's own host that starts with an email field and no password is not read as a sign-in page until its password step.
- Linux-only browser and Pillow hints (`qa-mem doctor` checks Linux Chrome/Edge paths, and for an OS-managed Python its Pillow command names apt-get, pacman or dnf, and with none of them only says to use your system's package manager).
- The guard checks command text, not intent, and only QA work (see Safety, Known guard limits); odd shell forms and JS that builds URLs or storage names at run time (`'https:/' + '/evil.example'`, `window['local' + 'Storage']`) pass to Claude Code's own check or run.
- Jira writes stay manual: run replies print the `acli` create command for each confirmed bug draft; attach images, videos and repro specs yourself.
