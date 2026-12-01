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
| Know what it knows | Answers questions about pages, bugs and coverage from its memory |

It **never** writes to Jira for you. It prints the exact command to file a bug or post a comment, and you run it.

---

## 3. Get started (about 10 minutes)

**You need:** Linux, Claude Code, Python 3.9+ with sqlite3's FTS5 (distro Pythons have it), and `playwright-cli` (`npm i -g @playwright/cli`).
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
4. `/qa-sdet:qa-ticket 1234` — tests ticket `PROJ-1234` and writes the report.

Open `qa-out/PROJ-1234/REPORT.md`. That's your result.

**Update later:**
```sh
claude plugin marketplace update qa-sdet && claude plugin update qa-sdet@qa-sdet
```
Then restart Claude Code.

---

## 4. Everyday recipes

| I want to… | Type this |
|---|---|
| Test a ticket | `/qa-sdet:qa-ticket 1234` |
| Test several tickets | `/qa-sdet:qa-ticket 1234 1250 OPS-7` |
| Check the plan before it runs | `/qa-sdet:qa-ticket 1234 --review` |
| Continue a run that stopped | `/qa-sdet:qa-ticket 1234 --resume` (or just run it again; on a new build every case runs again) |
| Retest after a developer fix | `/qa-sdet:qa-ticket 1234 --retest` (only the cases that did not pass, even on a new build) |
| Rerun every case | `/qa-sdet:qa-ticket 1234 --all` |
| Get test cases, no browser | `/qa-sdet:qa-plan 1234` |
| Hunt bugs on one page | `/qa-sdet:qa-explore /settings` |
| Ask what to explore next | `/qa-sdet:qa-explore` (offers the top 5) |
| Explore pages whose code changed | `/qa-sdet:qa-explore --changed` |
| See what it knows about a page | `/qa-sdet:qa-memory card /settings` |
| Mark a bug as filed in Jira | `/qa-sdet:qa-memory bug-status a1b2c3 FILED PROJ-999` |
| Tell it there's a new build | `/qa-sdet:qa-memory stale 1.44.0` |
| Report a problem with qa-sdet | `/qa-sdet:qa-feedback note "the report missed a bug"` |

You can also just ask in plain words: "write test cases for 1234" or "explore the closures page".

**Ticket numbers:** `1234` becomes `PROJ-1234` using your prefix. Full keys like `OPS-7` work too.

---

## 5. Slash commands

There are 9. You type these in Claude Code.

### `/qa-sdet:qa-setup` — one-time setup

Checks your tools, offers to install Pillow, sets your Jira ticket prefix, and adds permission rules so auto mode stops blocking qa-sdet. It asks before every change.

```
/qa-sdet:qa-setup
```

### `/qa-sdet:qa-login` — sign in once

Opens qa-sdet's own browser. You sign in yourself (your password never passes through Claude). Every later run reuses this login. Run it again when a run says you were signed out.

```
/qa-sdet:qa-login
```

### `/qa-sdet:qa-inbox` — your Jira tickets

Lists up to 50 of your open tickets: **NEW** ones first, then **CHANGED** ones (their status changed since you last looked), then the rest in the search's order (newest first with the default query). It shows the last QA verdict for each, and when the search returned 50 it says the list may be cut and suggests a narrower `inboxJql`. Saves the list to `INBOX.md` in the project's home (the reply gives the path). Its `Next:` line names the tickets to test: new or changed ones with no QA result here, else up to 3 untested ones, else the new or changed ones, else up to 3 that did not pass; when every listed ticket already has a ✅ PASS here and none is new or changed, it says there is nothing to test and that they are still open in Jira. It never writes to Jira, but it does mark your filed bugs `FIXED` in memory once Jira resolves them (it runs `bug-sync`).

```
/qa-sdet:qa-inbox
```

### `/qa-sdet:qa-ticket` — test tickets end to end

Reads the ticket, plans, writes cases, runs them in the browser, and writes `REPORT.md` with a verdict. Each ticket gets its own folder, `qa-out/<KEY>/`, reused on every rerun.

| Flag | What it does |
|---|---|
| *(none)* | First run: test everything. Later runs: on a new build it can read, every case again; on the same build, the cases still open; with nothing open, nothing runs (use `--retest` or `--all`) |
| `--review` | Stop after writing the plan so you can check or edit it; reply `go` to run |
| `--resume` | Run only the cases still open (same build); on a new build, every case runs again |
| `--retest` | Rerun every case that did not pass (failed, blocked, not run, question), plus the passes the last verdict did not trust; only those, even on a new build (after a fix) |
| `--all` | Rerun every case |
| `--faults` | Also test how the page handles a slow or broken network |
| `--may-change '<what>'` | Approve one change to the app's data up front (repeatable); without it qa-sdet asks you before it starts |
| `--api-writes` | Let it send direct API writes, only on its own `qa-sdet-` test records (needs an approved change) |
| `--verify` | A second agent double-checks serious bugs before you file them |

```
/qa-sdet:qa-ticket 1234
/qa-sdet:qa-ticket 1234 1250 --review
/qa-sdet:qa-ticket 1234 --retest --verify
```

### `/qa-sdet:qa-plan` — plan and cases only

Writes the test plan and test cases, no browser. Give it ticket numbers or a feature description in quotes. `qa-ticket` reuses a plan made from ticket numbers; a plan from a description has no ticket, so explore its page instead with `/qa-sdet:qa-explore <route>`.

```
/qa-sdet:qa-plan 1234
/qa-sdet:qa-plan "Users can export the zone list as CSV"
```

### `/qa-sdet:qa-explore` — bug hunt, no ticket needed

Explores one or more pages looking for bugs, with screenshots, repro specs and a report. Each run gets a fresh dated folder.

| Flag | What it does |
|---|---|
| *(page, URL or name)* | Explore those pages, e.g. `/settings` or `"closures page"` |
| *(nothing)* | Offers the 5 pages that most need exploring |
| `--changed` | Pages whose source code changed since their last visit (up to 5; add `--top N` for more) |
| `--top N` | The N most urgent pages from memory |
| `--focus '<charter>'` | Narrow the hunt, e.g. `--focus 'date fields'` |
| `--continue [run]` | Pick up the unfinished pages and leads of an earlier run (up to 5 pages; only its unfinished pages when the leads look unpromising). `[run]` is the run folder's name or path |
| `--adaptive` | Follow up to 2 more pages when the findings say it's worth it |
| `--discover [<url>]` | Map pages and links read-only, no source code needed (`--depth D` sets how far) |
| `--locators` | Test nothing; confirm the mapped element locators still exist on each page |
| `--faults` | Also test slow and broken network |
| `--may-change '<what>'` | Approve one change to the app's data (repeatable); without it the run changes nothing |
| `--api-writes` | Allow direct API writes on its own `qa-sdet-` records (needs an approved change) |
| `--verify` | Double-check serious bugs with a second agent |

```
/qa-sdet:qa-explore /settings
/qa-sdet:qa-explore --top 3
/qa-sdet:qa-explore /zones --focus 'speed limit validation'
/qa-sdet:qa-explore --discover
```

### `/qa-sdet:qa-init` — learn the app from its code

Reads your source folders and maps routes, element locators, validation rules and API endpoints into memory. Reruns only map files that changed.

| Flag | What it does |
|---|---|
| *(folders)* | Which source folders to map (default: `sourcePaths` from config) |
| `--full` | Map every file again, not only changed ones |
| `--crawl` | Also check the mapped locators live in the QA app |

```
/qa-sdet:qa-init
/qa-sdet:qa-init ~/work/traffic-ui --crawl
```

### `/qa-sdet:qa-memory` — ask the memory

Runs one `qa-mem` memory command for you (see section 7). With nothing after it, shows known bugs and where the memory file is.

```
/qa-sdet:qa-memory card /settings
/qa-sdet:qa-memory gaps --top 5
/qa-sdet:qa-memory bugs OPEN
```

### `/qa-sdet:qa-feedback` — report a qa-sdet problem

Log a bug, annoyance or idea about qa-sdet itself, see recent plugin events, or export a safe, anonymized summary to share.

| Use | What it does |
|---|---|
| `note "<text>"` | Log a note (`--kind bug\|nuisance\|idea`, `--severity low\|med\|high`) |
| `show` | Show recent plugin events (`--limit N`, `--type denial`) |
| `export` | Write an anonymized digest you can share (`--since 7d`, `--all`, `--preview`) |
| `report` | Write the digest, then drop what it reported from the log (`export --clear`): paste it into the qa-sdet session |
| `clear` | Empty the plugin log |

```
/qa-sdet:qa-feedback note --kind nuisance "too many prompts on login"
/qa-sdet:qa-feedback show --type denial
/qa-sdet:qa-feedback export
/qa-sdet:qa-feedback report
```

---

## 6. Reading your results

### Where things go

```
qa-out/                in your project: tickets and plans only
  README.md            list of every ticket and plan, newest first
  PROJ-1234/           one folder per ticket
    REPORT.md          ← open this
    jira-comment.txt   ready-to-post Jira comment
    bugs/BUG-1.md      bug drafts, ready for Jira
    evidence/          screenshots (bug boxed in red) and videos
    repro/             Playwright specs that fail while the bug exists
  2026-11-24-plan-x/   a plan from text (fresh folder each time)

~/.local/share/qa-sdet-projects/<project>-<hash>/   the project's home, outside your project
  runs/2026-11-24-form/  an exploration run (fresh folder each time)
  INBOX.md             your Jira tickets (from qa-inbox)
  init/                the code map's scan files (from qa-init)
  plugin-log.jsonl     the plugin's own log (/qa-sdet:qa-feedback)
```

A run keeps only the folders it wrote into: no `bugs/` means no bugs were found. `qa-out/` is kept out of git automatically. The project's home is outside your project; set `QA_SDET_PROJECTS` to put the homes somewhere else. Each command that writes there prints the path.

### REPORT.md, top to bottom

1. **Title and verdict** — the ticket, its verdict, build, date, and why.
2. **What to do** — your to-do list: bugs to file, open questions, then the Jira comment to post (its command in the block under the list). "Nothing needs your action" means you're done.
3. **Results** — each acceptance criterion and its test cases, with what was seen and a screenshot.
4. **Bugs** — each bug with its screenshot, video, repro spec, and its filing commands in a block under it.
5. **Not tested / Signals / Notes** — what it skipped and why, browser errors no bug explains, and ideas for more testing.
6. **History** — this ticket's verdict on earlier builds.

### The verdicts

| Verdict | Means |
|---|---|
| ✅ PASS | Every case passed, no bugs |
| ⚠️ PASS WITH NOTES | Passed, but with a bug that doesn't fail it (MEDIUM or LOW, a SUSPECTED bug of any severity, or a serious one its cases didn't find), an open question, an untested criterion, changed requirements, or a pass kept from an earlier build |
| ❌ FAIL | A case failed, or a confirmed CRITICAL/HIGH bug of its own |
| ⛔ BLOCKED | A case couldn't be run (signed out, missing data, page down…) |
| ⏳ NOT STARTED | Planned, not run yet |

### Case results

`PASS`, `FAIL`, `BLOCKED`, `NOT_RUN` (not run yet), `QUESTION` (the ticket was unclear; it asks you).

---

## 7. `qa-mem` command reference

`qa-mem` is qa-sdet's own command-line tool. Skills and agents call it for you, but you can run any of it yourself.

**How to run it:**
- In Claude Code, type `! qa-mem <command>` (or use `/qa-sdet:qa-memory <command>`).
- Outside Claude Code: `python3 <plugin folder>/bin/qa-mem <command>`. The plugin folder is the `installPath` in `~/.claude/plugins/installed_plugins.json` (for a local clone, the clone itself).
- `qa-mem` with no arguments lists every command. `qa-mem <command> --help` shows one.

The words in `<angle brackets>` are what you fill in. `[square brackets]` are optional. A *route* is a page path like `/settings`. A *run dir* is a folder like `qa-out/PROJ-1234`.

### 7.1 Setup and health

**`qa-mem doctor`** — Checks every tool and config setting. Each problem is printed as `FIX <what> -> <fix>`.
```
qa-mem doctor
```

**`qa-mem browsers`** — Shows which browsers are installed and usable (Chrome, Edge, Firefox, WebKit).
```
qa-mem browsers
```

**`qa-mem where`** — Prints where the memory database file is.
```
qa-mem where
```

**`qa-mem setup-permissions [--apply]`** — Shows the permission rules qa-sdet needs for auto mode. `--apply` adds them to `~/.claude/settings.json` (backed up first). `--settings PATH` picks another file.
```
qa-mem setup-permissions
qa-mem setup-permissions --apply
```

**`qa-mem keys <number|KEY>...`** — Turns ticket numbers into full keys using your prefix.
```
qa-mem keys 1234 OPS-7      →  ["PROJ-1234", "OPS-7"]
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

**`qa-mem impact <route|page name|METHOD /path> [--json]`** — What a change reaches: other pages using the same API, component or data. Hints, not proof.
```
qa-mem impact /zones
qa-mem impact "POST /api/zones"
```

**`qa-mem search <words> [-word to exclude]`** — Searches facts, bugs and the code map. A `-word` excludes it.
```
qa-mem search "speed limit -draft"
```

**`qa-mem locators [route|page name]`** — The page's mapped element locators and which ones a run confirmed. No route: one totals line per page.
```
qa-mem locators /settings
```

### 7.3 Bugs

**`qa-mem bugs [STATUS]`** — Lists the newest 30 known bugs of one status (default `OPEN`). Statuses: `OPEN`, `FILED`, `FIXED`, `INVALID`, `REGRESSED`.
```
qa-mem bugs
qa-mem bugs REGRESSED
```

**`qa-mem bug-status <hash-prefix> <STATUS> [--jira KEY]`** — Changes a bug's status, for example after you file it in Jira. The hash is shown in the report and in `qa-mem bugs`.
```
qa-mem bug-status a1b2c3 FILED --jira PROJ-999
qa-mem bug-status a1b2c3 FIXED
```

**`qa-mem bug-sync [--jql]`** — Marks your filed bugs `FIXED` once Jira resolves them as Fixed, Done, Resolved or Complete; any other close (Won't Do, Can't Reproduce, a resolution it doesn't know, or a status or resolution whose name holds a word like duplicate, invalid, cancelled or obsolete, even with the resolution Done) is listed for you to decide. `--jql` prints the Jira query; the Jira search results go in on stdin. The easy way: `/qa-sdet:qa-memory bug-sync` (or `/qa-sdet:qa-inbox`, which runs it too).
```
qa-mem bug-sync --jql
acli jira workitem search --jql '<that query>' --fields "key,status" --paginate --json | qa-mem bug-sync
```

**`qa-mem bug-match <route> <symptom> [--endpoint '<METHOD /path>']`** — Finds likely duplicates of a bug before you write a new one.
```
qa-mem bug-match /zones "saves a negative speed limit"
```

**`qa-mem hash <route> <symptom>`** — Prints the id a bug with this page and symptom gets. Same bug, same hash.
```
qa-mem hash /zones "saves a negative speed limit"
```

**`qa-mem patterns [--min-pages N] [--json]`** — The same kind of bug found on 2 or more pages.
```
qa-mem patterns
```

**`qa-mem dup-check <run dir> <BUG-n>`** — Saves possible Jira duplicates for a bug draft, read from an `acli` search on stdin; the report shows them above the filing command. Skills run this.
```
acli jira workitem search --jql '...' --json | qa-mem dup-check qa-out/PROJ-1234 BUG-1
```

### 7.4 Builds

**`qa-mem stale <build>`** — Tells memory a new build is on QA, so older results count as "verified on an older build". Use it when your app has no readable build number.
```
qa-mem stale 1.44.0
```

**`qa-mem session-check [--record] [--build]`** — Checks the QA browser is still signed in. `--build` also reads and prints the build number (it is not saved: `qa-mem stale <build>` saves one); `--record` marks the sign-in as verified, as `/qa-sdet:qa-login` does, and deletes the captures of the sign-in page.
```
qa-mem session-check --build
```

### 7.5 Questions, facts and decisions

**`qa-mem questions [open|resolved|all]`** — Questions runs asked you (unclear requirements).
```
qa-mem questions open
```

**`qa-mem answer <question id> <answer>`** — Answers one. Answers show on page cards as DECISIONS.
```
qa-mem answer 12 "Yes, 0 is a valid speed limit"
```

**`qa-mem remember <route|*> <kind> <text> [--build-scoped]`** — Pins a fact of your own. Kinds: `rule`, `flow`, `api`, `validation`, `note`. `*` means every page. `--build-scoped` ties it to the current build: once a new build is set, cards still show it, marked stale (`*`).
```
qa-mem remember /zones rule "Names must be unique per region"
```

**`qa-mem forget ...`** — Removes things from memory:
- `forget fact <id>` — one fact
- `forget question <id>` — one question
- `forget page <route> [--force]` — one page and its facts, locators, coverage, states, signals and questions; its bugs are kept. Refused while the page has open bugs, unless `--force`
- `forget findings` — every bug, coverage and run history (keeps the code map, facts and pages; backs up the database first)
```
qa-mem forget fact 42
```
When Claude runs `forget findings`, `forget page … --force` or `codemap-forget`, the guard asks you to confirm first. Typed in your own terminal, they run at once, and only `forget findings` keeps a copy. A plain `forget page` (no open bugs) is not asked.

### 7.6 Browser signals (errors no bug explains)

**`qa-mem signals [route] [--status ACTIVE|IGNORED|ALL]`** — Browser errors and failed requests seen across runs.
```
qa-mem signals /zones
```

**`qa-mem signal-ignore <id>`** — Marks a signal as noise; reports leave it out.
```
qa-mem signal-ignore 7
```

**`qa-mem signal-unignore <id>`** — Shows it again.
```
qa-mem signal-unignore 7
```

### 7.7 Code map (from `qa-init`)

**`qa-mem code [route] | code --repos`** — What the code map says about a page. `--repos` lists the mapped source folders.
```
qa-mem code /settings
qa-mem code --repos
```

**`qa-mem codemap-scan [--full] [--out DIR] <source folder>...`** — Picks which source files to map and splits them into chunks, into the project's home `init/` (its `init_dir`) unless `--out` names a folder. `qa-init` runs it.
```
qa-mem codemap-scan ~/work/traffic-ui
```

**`qa-mem init-status <init dir>`** — Which mapping chunks are done and which need mapping again.
```
qa-mem init-status ~/.local/share/qa-sdet-projects/traffic-ui-1a2b3c4d/init
```

**`qa-mem codemap-forget <source folder>`** — Removes one source folder's code map. When Claude runs it, the guard asks you first; in your own terminal it runs at once.
```
qa-mem codemap-forget ~/work/traffic-ui-qa
```

**`qa-mem crawl <run dir> [<route>...]`** — Checks each mapped locator live in the QA app, read-only, no AI. `qa-init --crawl` runs it.

**`qa-mem discover <run dir> [<url>] [--depth D] [--max-pages N]`** — Walks the app's links and maps pages, read-only, no AI. `qa-explore --discover` runs it. Defaults: depth 2, 25 pages.

### 7.8 Ticket and run status

**`qa-mem trace <project> [--keys K1,K2] [--fix-version VER]`** — A release sign-off table: each ticket's latest verdict, coverage, build and bugs.
```
qa-mem trace . --fix-version 3.5
```

**`qa-mem plan-find <project> (--keys K1,K2 | --run DIR)`** — Finds a ticket's existing plan and latest run.
```
qa-mem plan-find . --keys 1234
```

**`qa-mem report <run dir>`** — Rebuilds `REPORT.md` and the Jira comment from the run's data files.
```
qa-mem report qa-out/PROJ-1234
```

**`qa-mem prep <project> <number|KEY>...`** — Gathers everything a plan needs in one go: the Jira ticket and comments, safety rules, mapped routes and known bugs.
```
qa-mem prep . 1234
```

**`qa-mem inbox <project>`** — Turns a Jira search (on stdin) into the inbox table with NEW / CHANGED marks. `qa-inbox` runs it.

### 7.9 Run tools (agents run these; you rarely need them)

These are the building blocks the skills and explorer agents use during a run.

| Command | What it does |
|---|---|
| `qa-mem rundir <project> (--keys KEY \| --route <route> \| --label <text>)` | Makes or finds the run folder |
| `qa-mem marker start <project> [--faults] [--api-writes]` / `marker stop <project>` | Marks a run as active (and whether fault tests or API writes are allowed) |
| `qa-mem dispatch <run dir> --route <route> [...]` | Prepares one explorer: its brief with cases, rules and page card |
| `qa-mem browser-open [--session qa\|qa-login] [--headed] [<url>]` | Opens qa-sdet's signed-in browser |
| `qa-mem page-start <url>` | Explorer's first step: open the page, check sign-in, read the build |
| `qa-mem next-action <run dir> <slug>` | After each explorer: continue, fix the sign-in, or stop |
| `qa-mem explore-next <project> [--run DIR]` | An explore run's unfinished pages and best leads (`DIR`: a run folder's path or name) |
| `qa-mem api-probe <METHOD> <url> [--json '<body>'] [...]` | Sends one API request from the signed-in browser (writes only with `--api-writes`) |
| `qa-mem signals-triage <run dir> --slug <slug> [--writes]` | Before closing: lists browser errors no bug explains yet |
| `qa-mem body-check <run dir> --slug <slug> <#> \| --all` | Reads response bodies for hidden errors or leaks |
| `qa-mem case <run dir> --slug <slug> <TC-id> PASS\|FAIL\|BLOCKED\|QUESTION\|NOT_RUN --note '<line>' [--evidence <png>] [--bug <id>]` | Records one test case's result in the run file as the case ends |
| `qa-mem record <run dir> --slug <slug> '<json fragment>'` | Adds bugs, questions, notes, coverage and the rest to the run file (refuses a bad one, file unchanged) |
| `qa-mem run-cases <run dir> --slug <slug> --steps '<json>'` | A ticket run that may change nothing: runs the given cases from one step script and prints each check's value, the end page and the case image; the explorer judges and records |
| `qa-mem finish <run dir> --slug <slug> [--close]` | Saves the browser's errors and requests, lists only what still needs a look, then closes the run and the browser |
| `qa-mem evidence <png> (--selector <css> \| --ref <ref>) --label <text>` | Screenshot with the problem boxed in red and labelled |
| `qa-mem annotate <png> [--box x,y,w,h ...] --label <text>` | Adds a box and label to an existing screenshot |
| `qa-mem console-card <png> [--match <text>]` | A bug's console errors (redacted) as an image: each message with its source and count |
| `qa-mem audit-bugs <run dir>` | Checks bug drafts and repro specs are complete |
| `qa-mem locators-check <run dir> --slug <slug> [...]` | A locators run: confirms mapped locators on the open page |
| `qa-mem ingest <run.json>` | Loads one run file into memory |
| `qa-mem ingest-pending <dir>...` | Loads every changed run file (the hooks run this) |
| `qa-mem prune <project> [<run dir>]` | Deletes old page snapshots and temp files |

### 7.10 Plugin log

**`qa-mem plugin-log ...`** — The same as `/qa-sdet:qa-feedback`:
- `note [--kind bug|nuisance|idea] [--severity low|med|high] <text>` — log a note
- `show [--limit N] [--type TYPE]` — recent events
- `export [--all] [--since <ISO|Nd>] [--preview] [--stdout] [--clear]` — anonymized digest; `--since` leaves the export cursor alone (older events still come out in the next plain export); `--clear` then drops the events it reported from the log
- `clear` — empty the log
```
qa-mem plugin-log show --limit 20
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
| `browser` | `chrome`, `msedge`, `firefox` or `webkit` (asked on first run) |
| `inboxJql` | *(optional)* your own Jira query for the inbox |
| `jiraAcField` | *(optional)* the Jira field that holds acceptance criteria |
| `jiraBugLinkType` | *(optional)* the Jira link type (e.g. `Blocks`) the filing commands use to link a new bug to its story; unset, no link command is printed |
| `mapRoute` | *(optional)* the route of a map page: the explorer tests the controls and calls around its canvas, which page snapshots can't see |
| `releaseTemplates` | *(optional)* release name patterns for the Jira comment's `Release:` line |
| `devRoutes` | *(optional)* extra mock or dev route segments to keep out of the code map, and routes to keep anyway |
| `pluginLog` | *(optional)* `false` turns the plugin log off |

**Safety rules for your app (optional):** create `qa-rules.md` in your project with one rule per line, like `never click Confirm`. Every run's tester is told to follow them; they are an instruction, not a guard check. Only the first 4000 characters reach the tester, and a `qa-rules.md` that is a symlink is ignored (`qa-mem doctor` warns about both).

---

## 9. Safety, in plain words

qa-sdet has a guard that checks QA work before it runs: every call of its testers, every call while a run is on, and any command that uses `playwright-cli`, `qa-mem` or qa-sdet's data folder. The rest of your work in Claude Code is left alone. It will **not**:

- **Write to Jira** during QA work. It only reads. You file bugs and post comments yourself, using the commands it prints. Outside QA work, a Jira change you ask Claude for goes to Claude Code's own permission check.
- **Leave your QA app.** The browser and `qa-mem` only open and call the hosts in `allowedHosts`, and the explorer's `curl` or `wget` must target them too. Other network commands (in your session, and the explorer's `dig`, `git clone` or `python3 -m <module>`) go to Claude Code's own permission check.
- **Read your cookies or login.** Your sign-in stays inside qa-sdet's own browser profile, and commands that name it are denied (a command that walks your whole home folder, such as `grep -r x ~`, is not blocked).
- **Delete its memory.** The memory database is protected; when Claude runs one of the big forgets, you are asked first (typed in your own terminal, they run at once).
- **Click Delete or Remove without asking you**, when the click names the control: by a locator or saved snapshot ref that says Delete or Remove, or an `eval` that clicks or submits and names delete or remove. An icon-only or non-English button, `press Enter`, or `check` on such a control is not caught.
- **Change data through the API** from the browser: an `eval` that calls `fetch` with a written-out POST, PUT, PATCH or DELETE, or uses `XMLHttpRequest` or `sendBeacon`, is denied (a method built at run time is not seen), and `qa-mem api-probe` sends one only when you pass `--api-writes`. Even then `qa-mem api-probe` (not the guard) allows only its own `qa-sdet-` records: a POST must hold a `qa-sdet-` value and may not target a record id or an action on one, and a PUT, PATCH or DELETE must target a single `qa-sdet-` record. A `curl` write to an allowed host is not blocked by this; it carries no QA sign-in.

It also changes nothing in your app's data unless you approved that change for the run: it asks you before it starts (the plan's `may_change`), and a test that needs a record you did not approve is reported as blocked, never set up on its own. This one is a rule the tester follows, not a guard check.

Screenshots and videos can't be scrubbed of private data: look at them before attaching to Jira.

Full detail: the Safety and Privacy sections of the [Technical reference](#technical-reference).

---

## 10. Troubleshooting

| Problem | Fix |
|---|---|
| Auto mode keeps blocking qa-sdet | Run `/qa-sdet:qa-setup`, or type `! qa-mem setup-permissions --apply`, then restart Claude Code |
| A run says you're signed out | Run `/qa-sdet:qa-login` again, then continue: `/qa-sdet:qa-ticket <key> --resume` for a ticket, `/qa-sdet:qa-explore --continue` for an exploration |
| "browser profile in use" | Close the other qa-sdet browser window, or run `playwright-cli close-all` in the project folder whose run holds the browser, then retry |
| `qa-mem: command not found` | Use `python3 <plugin folder>/bin/qa-mem` instead. The plugin folder is the `installPath` in `~/.claude/plugins/installed_plugins.json` (a marketplace install lives under `~/.claude/plugins/cache/`, for example `~/.claude/plugins/cache/qa-sdet/qa-sdet/<version>`); for a local clone, the clone's own folder |
| Something else is broken | Run `qa-mem doctor` and follow each `FIX` line |

Still stuck? Log it: `/qa-sdet:qa-feedback note --kind bug "<what happened>"`, and check `/qa-sdet:qa-feedback show --type denial` for blocked commands.

---

# Technical reference

The full detail behind sections 1 to 10: every flag, file, rule and limit.

## Install (per machine)

**Needs:** Linux, Claude Code, Python 3.9+ as `python3` (hooks run it) with sqlite3's FTS5 (distro Pythons have it; the memory DB's search uses it), and `playwright-cli` (`npm i -g @playwright/cli`).
**Optional:** `acli` signed in (`acli jira auth login`) for Jira reads, `git` for repo-aware code scans and `.git/info/exclude`, and Pillow for a text label in a strip above evidence screenshots, beside the red box drawn on the page (without it, and inside iframes, `playwright-cli highlight` draws the box with no label; `qa-mem doctor` and `/qa-sdet:qa-setup` print an install command: `pip install --user pillow`, or, when the system Python is OS-managed (pip refuses it), the package of the package manager they find: `sudo apt-get install python3-pil`, `sudo pacman -S python-pillow` or `sudo dnf install python3-pillow`).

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

## Commands

| Command | What it does |
|---|---|
| `/qa-sdet:qa-setup` | One-time setup: tool check, Pillow, ticket prefix, allow rules, old cookie file cleanup |
| `/qa-sdet:qa-login` | Sign in once in qa-sdet's own browser profile; later runs reuse it |
| `/qa-sdet:qa-inbox` | Up to 50 open Jira tickets (default: assigned to you, or `inboxJql`; at 50 it says the list may be cut), `NEW`, then `CHANGED` (status changed), then the search's order, with local `Last QA` verdicts; plus `bug-sync`, which reads Jira only and marks filed bugs `FIXED` in memory; saved to `INBOX.md` in the project's home |
| `/qa-sdet:qa-ticket 1234 1250 [--faults] [--api-writes] [--may-change '<what>'] [--review] [--resume] [--retest] [--all] [--verify]` | Tests tickets end to end, one after another, each in its own folder `qa-out/<KEY>/` with its own verdict; run again, it continues there: `--retest` reruns only the cases that did not pass (failed, blocked, not run, question) and the passes the last verdict didn't trust, even on a new build; otherwise `--all` or a new readable build runs every case; `--resume` (or no flag) on the same build runs the cases still open and every case of a page a new build's run stopped before, and nothing when none is open; `--api-writes` as for `qa-explore` |
| `/qa-sdet:qa-plan 1234` or `"text"` | Test plan + test cases only, no browser; `qa-ticket` reuses a plan made from ticket numbers (a plan from text has no ticket: explore its page with `/qa-sdet:qa-explore <route>`) |
| `/qa-sdet:qa-explore <url \| route \| page name>... \| --changed \| --top N \| --discover [<url>] [--locators] [--faults] [--api-writes] [--may-change '<what>'] [--focus '<charter>'] [--verify]` | Exploratory bug hunt on one or more pages (or `--changed` / `--top N` from `qa-mem gaps`) into one report; with no page, offers the top 5; `--focus` narrows to a charter; `--locators` tests nothing: the explorer opens each page's tabs, menus and dialogs and closes them unsaved while `qa-mem locators-check` confirms the code map's locators in each; `--discover [<url>] [--depth D]` maps pages, in-page states and links read-only (no source code needed); `--continue [run]` picks up an explore run's unfinished routes and leads (up to 5 pages; `[run]` a run folder's name or path), `--adaptive` follows up to 2 of them in the same run when `explore-next` says it is worth it (`expand_recommended`); `--api-writes` lets the explorer send POST, PUT, PATCH and DELETE with `qa-mem api-probe`, only on its own `qa-sdet-` records (the mass-assignment probe; reads always work) |
| `/qa-sdet:qa-init [folders] [--full] [--crawl]` | Maps routes, locators, validation rules and endpoints from source into memory; `--crawl` verifies locators live |
| `/qa-sdet:qa-memory <subcommand>` | Queries or updates memory (`card`, `gaps`, `search`, `bugs`, `bug-status`, `bug-sync`, `stale`, `hash`, `doctor`, `browsers`, `where`) |
| `/qa-sdet:qa-feedback [note \| export \| report \| show \| clear]` | Logs a plugin bug, nuisance, or idea to the project's plugin log (`plugin-log.jsonl` in its home), views recent plugin events, or exports a work-safe anonymized Markdown digest to share for self-improvement (`report`: export, then drop the reported events from the log) |

- **Tickets:** bare numbers use `jiraKeyPrefix` (`1234` → `PROJ-1234`); full keys (`OPS-7`) work too; pass several separated by spaces or commas. Plain requests ("write test cases for 1234", "explore the closures page") also trigger the matching skill.
- **`qa-mem` CLI:** skills call `qa-mem` bare because the plugin's `bin/` directory is on the Bash `PATH` while enabled. Outside Claude Code (or if `qa-mem` is not on `PATH`), run `python3 <plugin folder>/bin/qa-mem`: the plugin folder is the `installPath` in `~/.claude/plugins/installed_plugins.json` (a marketplace install sits under `~/.claude/plugins/cache/`; the exact layout below it is Claude Code's), or a local clone's own folder.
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
qa-out/                           in the project: tickets and plans only
  README.md                       index, newest first: one row per ticket folder and per plan (date, run, verdicts, bugs)
  PROJ-1234/                      one folder per ticket, reused and updated by every re-run
    REPORT.md                     open this: verdict, what to do, results by AC, bugs, not tested, history
    bugs/BUG-1.md                 Jira-ready bug drafts (the run reply prints the acli command to file each)
    evidence/BUG-1.png            bug screenshots, problem boxed in red (labelled when Pillow is installed)
    evidence/BUG-1.webm           video of the bug's clean-state repro
    evidence/BUG-1-console.png    the bug's console errors drawn as an image (qa-mem console-card; needs Pillow)
    evidence/BUG-1-network.txt    the request and response bodies of the bug's API call (redacted)
    evidence/TC-1.png             one screenshot per checked case
    jira-comment.txt              the Jira comment for any verdict: REPORT.md prints the command to post it
    repro/BUG-1.spec.ts           Playwright spec that fails while the bug exists
    scratch/                      the explorer's throwaway snapshots and screenshots (removed on teardown)
    .data/                        machine files: plan.json, run-<page>.json, requests-/console-<page>.log, probes-<page>.jsonl, trace-<page>.jsonl, history.jsonl (temp snapshots pruned on teardown)
  PROJ-1250/
  2026-11-24-plan-speed-limits/   a plan from text (qa-plan): a fresh dated folder each time

~/.local/share/qa-sdet-projects/<project>-<hash>/   the project's home (QA_SDET_PROJECTS moves it), owner-only
  runs/2026-11-24-form/           an exploration run (qa-explore, qa-init --crawl, --discover): a fresh dated folder each time
  init/                           from qa-init: scan-<area>.json and code-map-<area>.json (only when an area has files to map)
  INBOX.md                        from qa-inbox
  plugin-log.jsonl                plugin self-improvement log: denials, hook/CLI errors, nudges, notices, run summaries, user notes (secrets masked)
  plugin-digest-YYYY-MM-DD.md     anonymized Markdown digest exported by `qa-mem plugin-log export` / `/qa-sdet:qa-feedback export`
  .active                         the run marker while a run is live
```

A finished run keeps only the folders it used: `bugs/`, `evidence/` and `repro/` are made for each explorer and the teardown removes any left empty, so a ticket with no bugs has no `bugs/`. A ticket's folder is named by its key and reused: a re-run (`--resume`, `--retest`, a new build) runs in it and keeps the earlier results in its run files, and `.data/history.jsonl` keeps one line per date and build with the verdict, case counts and bugs. Each exploration run (`qa-explore`, `qa-init --crawl`) creates a fresh dated folder in the project's home, which the commands print (`rundir`, `inbox`, `plugin-log export`, `codemap-scan`'s `init_dir`); ticket runs made before one folder per ticket stay in their dated folders, are still listed, and a ticket's first run in its own folder can retest from one. Files an older version left in `qa-out/` (an exploration folder, the plugin log) stay where they are; the index no longer lists exploration folders. `qa-out/` and `.playwright-cli/` are added to `.git/info/exclude` automatically so run output stays out of git.

## Reading REPORT.md

`qa-mem report` renders `REPORT.md` from `.data/plan.json` and `.data/run-*.json`; agents never edit it directly. Top to bottom:

- **Top:** `# <KEY>: <summary>`, one status line (verdict, build, date, cases passed, bugs, `retest of`, and the tenant and role the runs ran as) and the verdict's reason, once. A dated folder from before one folder per ticket starts with one line per ticket (its verdict and reason) and gives each ticket its own `##` section.
- **Changes made in the app** (only when a run changed data, or sent calls that can): under the status line, per page, the explorer's own list (`changes` in its run file), the write calls its saved request log shows (a refused one left out, and one its notes name read-only, `Read-only: POST /api/search`, though never a GraphQL mutation or the explorer's own `api-probe` write; a GraphQL call nobody read is counted), and what you approved for the run (a change an earlier attempt made, kept on a re-run, is judged by what you approved for that attempt). The log is the explorer's own file and misses a form posted as a page load: the line is what is known, not proof that nothing else changed.
- **What to do:** a numbered list, in this order: a change a run made though you approved none, bugs to file (CONFIRMED first; a bug memory already links to a Jira key says to comment on that key; `Check before filing` with its reason when the audit doubts the draft's oracle, its page's run changed data unapproved, or the reviewer said to check), open questions (blocking first; duplicates across pages merged), calls that can have changed data in a run approved to change nothing, the setup a run lacked (to approve with `--may-change`, or to make yourself), test records the explorer couldn't delete (`Left in the app:` in its notes) and earlier runs' records it saw (`Old test data in the app:`; it never deletes those), severe browser signals no bug explains, then *Post the Jira comment* with what to check first (an unknown build, passes not re-run here, cases without an evidence image, the image to add per page, unexplained signals on a passing ticket's pages). The `acli jira workitem comment create` commands follow the list in one `sh` block (a block inside an item would make the whole list render loose). When empty: "Nothing needs your action."
- **Results:** a heading per acceptance criterion with its status, then each case once, under its first AC (another AC it names points there; a case with none goes under *Other cases*): its result, its bug, what it saw in full and its evidence image link. Page, steps and expected result fold (open when the case did not pass; unannotated screenshots are flagged `(not highlighted)`). A pass kept from an earlier build reads `PASS on build <n>, not re-run here` and yields `PASS WITH NOTES`. The test plan folds first.
- **Bugs:** each bug once: its page, the case that found it, draft, image, video, repro and network links, the repro and review badge, saved duplicate hits, and for a CONFIRMED draft its shell-safe commands in a `sh` block right after its list (`acli jira workitem create`, a `link create` when `jiraBugLinkType` is set, `qa-mem bug-status <hash> FILED <JIRA-KEY>`, the files to attach, an empty one left out; the bug's list item says to run the first line, then put the key it prints in place of `<JIRA-KEY>` in the other lines; or a `comment create` on the Jira key memory links it to).
- **Not tested, Signals no bug explains, Exploration notes:** not-tested items folded by category (`safety`, `out_of_scope`, `not_reached`, `needs_setup`, `heuristic`, `other`); browser signals: failed requests (4xx, 5xx, network errors) and console errors the explorer saved before closing the browser (`.data/requests-<page>.log`, `console-<page>.log`) that neither its run JSON nor a bug draft names, and that the explorer's own `qa-mem api-probe` did not send (`.data/probes-<page>.jsonl` lists those) (a request by its method and path, `POST /api/zones`, or `GET /api/zones/:id` for one record's: the page's own path, a passing fact or a passing note's `GET /api/zones` explains no other call; only bugs, notes, cases that didn't pass and drafts explain a request; a request loop is a GET made 5 times), each once with a count; a 2xx call whose body the explorer read and `qa-mem body-check` found to be an error envelope, an HTML page or a leak is listed too (`POST /graphql → 200 [error body: errors: Forbidden]`), and a stack trace or SQL error in a body or console message is added in brackets (`[leak: SQL error]`). A signal first seen in this run is marked `[NEW]`, one seen before says in how many runs, and one you marked noise (`qa-mem signal-ignore`) is left out. Failures on hosts outside `allowedHosts` (a CDN, map tiles) are folded into one count line, and the same call made 5+ times is listed as a possible request loop. Signals never change a verdict. Exploration notes: per-page notes with heuristic coverage icons (✅ checked, ❌ problem found, ⛔ could not be checked) and suggested leads.
- **History:** this ticket's verdict per date and build from `.data/history.jsonl`, newest first (left out while it holds only this run's line, which the status line already gives), then bug drafts in `bugs/` that no run file lists or case names (a later run file, e.g. from `--resume`, replaced the one that found them), listed as earlier bugs this run did not see and never counted in a verdict.
- `Problems reading this folder` appears if any JSON file was unreadable or malformed. **Plan-only reports** (no run yet) show the questions, then the cases by AC.

**Verdict per ticket** (decided by the renderer, first match wins):
1. ❌ FAIL: any case FAIL, or a CONFIRMED bug of its own (tagged with its key, or named by one of its cases) with severity CRITICAL or HIGH.
2. ⛔ BLOCKED: any case BLOCKED or not run, no cases at all, a case id another plan case repeats (its result can't be told apart), a run on one of its pages that ended BLOCKED, or a run file in the folder that can't be read (what it held, and for which ticket, is unknown: every ticket is blocked until it is fixed or removed).
3. ⚠️ PASS WITH NOTES: any QUESTION case, an open `[BLOCKING]` plan question (one whose `ticket` names this ticket, or names no plan ticket), any other bug (MEDIUM or LOW, or SUSPECTED; or one of any severity found on its page that no case of its names: `found on its page, not by its cases`, since a ticket fails for its own defects only), an AC with no test case, requirements changed since the plan (`drift` in plan.json), or a case that did not pass and names no plan ticket.
4. ✅ PASS: everything else.

Before any run file exists, every ticket shows ⏳ NOT STARTED (an unreadable run file counts as one). A case belongs to the ticket its `ticket` field names (case and spaces ignored); in a one-ticket plan, a case naming none belongs to that ticket. A case several run files report (another page's run may list it too) has its most decisive result: FAIL, then QUESTION, PASS, BLOCKED, not run, the newest run on a tie; but a BLOCKED or not-run result on a newer build than each of its PASSes beats them, since the case ran again (the newest run's build is the newest; a PASS from an unknown build can't be ordered, so there the most decisive result still counts; and a re-run on an unknown build that skips a case an earlier attempt on an unknown build passed (NOT_RUN for a given case, BLOCKED for any) keeps that PASS marked `prior`, so the ticket reads PASS WITH NOTES, not re-run here, instead of a plain PASS). A ticket's bugs are those tagged with its key, those named by its cases (by `BUG-n` or known-bug hash), and untagged bugs (including `"none"` or unknown tags) found on its cases' routes; an untagged bug named by another ticket's case belongs to that ticket only.

**Jira comment (`jira-comment.txt`):** written next to `REPORT.md` for each ticket with a verdict (`jira-comment-<KEY>.txt` per ticket in an older folder with several). Plain text with no draft ids, paths or `<…>` placeholders: `QA result: PASSED` (or `PASSED WITH NOTES`, `FAILED`, `BLOCKED`) `on build <build> (<date>)`, or `on an unknown build`; under `BLOCKED`, a `Reason:` line with every reason REPORT.md's verdict line gives (none counted as `+1 more`) and no file named (`the results of one test run could not be read`); under any verdict, a `Requirements changed:` line when the ticket's `drift` in `plan.json` says its requirements changed since the plan was made: its text, as REPORT.md's PASS WITH NOTES reason quotes it (`the ticket changed in Jira after its test plan was made` when it is not text); a `Not counted, its ticket is not in this plan:` line when a case that did not pass names no plan ticket (`TC-3 Both failed`; REPORT.md's PASS WITH NOTES reason says the same); a `Release:` line when `releaseTemplates` in config and the ticket's `fix_version` give one (`{version}` expands, e.g. `3.5` → `3.5.0`); a `Fixed:` line from `fixed_note` in `plan.json` when it passed; then each acceptance criterion with the cases that tested it, one `- TC-n <title>` line each (a case that covers several ACs is listed under each), the cases that cover no AC under `Other checks:`, the ticket's bugs by title and severity (`HIGH`; a bug not CONFIRMED names its classification too, `HIGH, SUSPECTED`, as REPORT.md does) (with the Jira key memory links, or `not filed yet`; a bug with no draft in the folder also as `known bug <hash>`, the name REPORT.md gives it) and its open blocking questions. A line with no result passed. An AC says its result in brackets after its id (`AC-2 (FAILED) …`): always under `FAILED` or `BLOCKED`, and under a pass only when it is no plain pass (`open question`, `not run`, `not covered by a case`, `passed on build 1.42, not re-run on 1.43`). A case says its result when it did not pass, then what it saw (`- TC-2 Reject 131: FAILED. 131 saved`); a pass kept from an earlier build says so unless its AC line does. What a passed case saw is in REPORT.md only. The renderer never posts to Jira and rewrites (or removes) the file on every render; REPORT.md's What to do says what to check before posting it.

**Project safety rules (optional):** create `<project>/qa-rules.md` with one rule per line (e.g. "never click Confirm", "use only test device X"). Every explorer's brief carries them as `RULES:` and the explorer is told to follow them and log skipped checks under *Not tested → Safety rules*: an instruction, not a guard check. The brief takes the first 4000 characters; a `qa-rules.md` that is a symlink is ignored; `qa-mem doctor` warns about both.

**What a run may change:** nothing in the app's data until you approve it. Before a run starts its first explorer, `qa-ticket` and `qa-explore` ask you once for the changes its cases need (a record to create, an existing record to edit), or take them as `--may-change '<what>'` (repeatable). The approved lines are the plan's `may_change` (asked anew at every run), and the explorer's brief shows them as `MAY CHANGE:`, or `MAY CHANGE: nothing`. A case whose change you did not approve ends BLOCKED with a *Not tested → Needs…* line that names it, and What to do says what to approve; the explorer never builds its own setup. `--api-writes` is refused while the plan has no such line. This is a rule the explorer follows: the guard cannot tell a Save click from any other, so REPORT.md says under its status line what each run changed (*Changes made in the app*), and an explorer that stops with write calls it did not account for is sent back once.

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
- `jiraBugLinkType` (optional): the Jira link type (e.g. `Blocks`; `acli jira workitem link type` lists them) a bug's filing commands use to link the new bug to its story. Unset, no link command is printed (`qa-mem doctor` notes it).
- `mapRoute`: the route of the app's map page; the explorer's brief carries it, and on that page the explorer tests the controls and API calls around the canvas, which snapshots can't see.
- `jiraAcField` (optional): Jira custom field id for Acceptance Criteria (e.g. `customfield_10042`), included automatically by `qa-mem prep` and ticket reads.
- `inboxJql` (optional): custom read-only JQL query for `/qa-sdet:qa-inbox` (e.g. a shared QA queue instead of `assignee = currentUser()`).
- `browser`: `chrome` or `msedge` (installed system Chrome/Edge), or `firefox` / `webkit` (Playwright's own builds via `playwright-cli install-browser firefox`). Leave unset on first run to choose from `qa-mem browsers`.
- `releaseTemplates` (optional): release name patterns for the Jira comment's `Release:` line, e.g. `["Release-A-{version}", "Release-B-{version}"]`. Local config only.
- `buildSource.type`: `selector` (element text), `url` (version endpoint), or `header` (response header). Used to mark older memory stale after deploys. An app with no build the browser can read leaves `buildSource` out: record each new build with `qa-mem stale <build>`. An app shell whose modules are deployed on their own takes a list, the shell's source and one per module (`[{"type": "selector", "value": "footer .version"}, {"type": "url", "value": "/modules/reports/version.txt"}]`): the parts are joined into one build (`1.43.0+2.7.1`), so a deploy of any part marks all memory stale, not only that module's pages.
- `devRoutes` (optional): mock and dev pages stay out of the code map, so no card, gap list or explore run offers them: a route with a whole path segment, in any case, named `mock`, `mocks`, `dev`, `sandbox`, `playground`, `demo`, `storybook` or `test` (`/dev/tools` and `/#/mock/list` are dropped; `/demos`, `/developer` and `/testing-results` are kept). `{"segments": ["internal"], "keep": ["/demo"]}` adds segments and keeps routes anyway (a kept route keeps the routes below it). `qa-mem codemap-scan` drops rows mapped before and lists their routes in `dev_routes_dropped`; a mapper's rows on such a route are dropped at ingest. A `keep` added later, or a segment taken out, makes the next `codemap-scan` a full pass (the dropped rows are gone, and only a mapper brings them back).
- `pluginLog` (optional, default `true`): set `"pluginLog": false` to disable all writes to the project's plugin log (`plugin-log.jsonl` in its home) (including denials, hook/CLI errors, nudges, run summaries, and manual notes).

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
- The guard hook still checks every call of QA work (Scope, under Safety below), auto-approving only calls it fully verified.
- If auto mode blocks `--apply` itself (it modifies `~/.claude/settings.json`), run `! qa-mem setup-permissions --apply` directly in the Claude Code prompt, then restart Claude Code. If settings are IT-managed, ask IT to add the rules above.
- Check `/permissions` → *Recently blocked* and the project's plugin log (`/qa-sdet:qa-feedback show --type denial`) whenever something is unexpectedly denied.

## Models

Every agent runs on Haiku (`claude-haiku-5-5`), with no Sonnet, Opus or Fable: `qa-explorer` and `qa-mapper` with `effort: high`, and `qa-reviewer` with `effort: medium`. A `locators` run passes `effort: "low"` on its Agent call. The `qa-init --crawl` verify pass and `qa-explore --discover` run no agent: `qa-mem crawl` and `qa-mem discover` drive the browser from Python, with no model tokens. `qa-reviewer` runs only when you pass `--verify` to `qa-ticket` or `qa-explore`: it reads the serious bug drafts (CONFIRMED CRITICAL/HIGH, SUSPECTED, or with `audit-bugs` problems), and REPORT.md marks each one `reviewed ✓` or `⚠ check before filing: …`. It never changes a verdict. To switch a model, change `model:` in the agent's file under `agents/`. `CLAUDE_CODE_EFFORT_LEVEL`, when set, overrides every agent's effort.

The main session (planning, test cases, dispatch, the reply) runs on whatever `/model` you choose: qa-sdet doesn't pin it, because a skill's `model:` lasts only one turn and would be lost between `--review` and `go`. Sonnet at medium effort is a good default; Haiku costs less, but its test plans have not been compared with Sonnet's.

What the choices rest on (fixture runs, 2026-11-30, Claude Code 2.1.332):
- **Explorer:** about 6 bugs and 2 to 3 of `notes.html`'s 3 planted bugs a run, for $0.25 to $0.39. Haiku 5.5 charges 5 times the price for a request whose prompt passes 100K tokens, and a long explorer passes it: 16 to 30 of its 71 to 91 requests did, about 60% of its cost. The subagent setting `autoCompactWindow: 100000` (Claude Code 2.1.296 or later) kept every request under 100K and cost $0.08 to $0.11, but found 4 of 9 planted bugs in 3 runs against 7 of 9, so it is not set.
- **Locators runs:** low and high effort confirmed the same 11 of 15 locators, left the same 4 closed and sent no write; low cost 22% less. The per-call effort needs Claude Code 2.1.292 or later; an older one runs the agent's own `high`.
- **Mapper:** at medium effort it wrote every frontend endpoint in the wrong field and found 25 rules against 33, so it stays at high.
- **Reviewer:** on 10 labeled drafts (5 correct, 5 with one flaw each), two runs per model, Haiku got 30/30 and 29/30 of its judgments right and Sonnet 30/30 and 26/30; neither approved a flawed draft, and Haiku costs about $0.013 a review against $0.10.

Each explorer's and mapper's token use is in the plugin log when it stops (`agent_usage`; `qa-mem plugin-log export` sums it per role): its largest prompt and its requests over 100K show whether your app's pages pass the price step.

## Memory DB

Stored at `~/.local/share/qa-sdet/<app>.db` (SQLite, WAL mode, FTS5). Core tables: `pages`, `facts`, `locators`, `coverage`, `bugs`, `runs`, `codemap`. Per-page caps keep the freshest 100 facts, 200 locators, 400 coverage rows, and 200 code-map rows per source folder (route rows and backend `*` rows are uncapped), plus the newest 2,000 runs; bugs are never pruned.

- **Auto-ingest:** agents never write SQL. An explorer's results reach `<run>/.data/run-<page>.json` through `qa-mem case`, `record` and `finish`, never by hand (`references/run-json.md`), mappers write `<home>/init/code-map-<area>[-<n>].json` (`references/code-map.md`), and the `Stop`/`SubagentStop` hooks ingest changed files under a file lock (skipping Python entirely when the project has neither a `qa-out/` directory nor a home: `hooks/when-qa.sh`). A `PostToolUse` hook checks each file as it is written, while the agent can still fix it: a bug draft or repro spec against `references/bug-draft.md`, a run JSON against the shape ingest needs, a `plan.json` for repeated or missing case ids, a code map at once for its mapper; it also tells an explorer whose same `playwright-cli` command failed 3 times in a row to change approach. When an explorer stops, `SubagentStop` checks its run once (run file, signal logs, a status for every case in its brief, an `actual` on every PASS and FAIL and a `bug` on every FAIL, every draft listed, no critical `audit-bugs` problem) and sends it back one turn with what's missing. Each `qa-mem case` and `record` saves at once into an `INCOMPLETE` run file, so a run cut short keeps its results.
- **Bug dedup & staleness:** bugs deduplicate by a hash of normalized route + symptom; repeats increment `seen_count` once per run; a page's card also lists open and fixed bugs from pages that call the same endpoint (per the code map; endpoints more than 5 other pages call are skipped), so the explorer re-checks them and reports a sighting under the same hash; a `FIXED` bug seen again turns `REGRESSED` (statuses: `OPEN`, `FILED`, `FIXED`, `INVALID`, `REGRESSED`). Coverage and confirmed locators from runs with an unreadable build expire after 7 days.
- **Coverage on the card:** `qa-mem card` lists the heuristics no run tried on the current build (`UNTRIED`) and the page's code-map rule fields that no coverage target names (`UNTESTED TARGETS`; a target `Speed limit field` covers the rule `speed`). An explore run finishes both lists, so one tested field no longer hides the rest. Each `PREVIOUSLY FIXED` bug is re-checked once per build (its line then ends `re-checked on build <b>`); seen again, it turns `REGRESSED`.
- **Code map (`/qa-sdet:qa-init`):** `qa-mem codemap-scan` deterministically selects source files (skipping `node_modules`, build output, vendor dirs, lockfiles, minified bundles, symlinks, large files, non-UTF-8 filenames, and secret stores). Large areas split into ~40-file / 60k-token chunks (up to 6 parallel mappers); app-shell menu configs (`*config.json` with `nav`/`module`/`key`) are parsed directly into route rows without a mapper. Re-runs scan only files whose content changed (or all of frontend + tests when a router changes; a page renamed inside its own single-route file or a new file-routed page reusing unchanged components needs `--full`). Code is treated as hints, never an oracle. The map is read from each source folder's working tree (HEAD), which may be ahead of the build deployed on QA. To map the deployed build, map a git worktree checked out at its tag instead (`git -C <repo> worktree add <repo>-qa <tag>`, then `/qa-sdet:qa-init <repo>-qa`), and drop the checkout's rows with `qa-mem codemap-forget <repo>`; when QA moves to a new tag, `git -C <repo>-qa checkout <new tag>` and run qa-init again. A worktree of a folder already mapped starts from that folder's rows, so only the files that differ are re-mapped (the scan's JSON names it under `reused`). Check the scan's file count and token estimate before the mappers start: with no `reused` (a plugin before this, or a separate clone instead of a worktree), the whole folder is mapped as new, which costs about as much as a first qa-init.
- **Manual CLI commands:** `qa-mem card <route|name>`, `qa-mem gaps [--changed] [--top N] [--json]` (every page, the most urgent to explore first, in tiers: source changed since its last visit per `git log` of its code-map files, a regressed bug, or an un-rechecked `FIXED` bug; then never-explored pages with a form, rule or write call (the read-only map of `qa-mem crawl` / `discover` doesn't count as exploring); then pages verified on an older build; then the rest. Within a tier the page's bug history (hotspot score) and its untried heuristics, untested fields, unvisited states and unexercised endpoints (`unexercised_apis` in `--json`: calls the code maps that no run's request log showed on this build; the card's `UNEXERCISED ENDPOINTS`, at most 4) order it; a source change is a hint, since HEAD may not be deployed yet; a detail route such as `/incidents/:id` shows the page it is opened from, through up to 4 hops (`/incidents/:id/history` is `open from /incidents: row click, then History tab`; `--json` gives `entry_route`, `entry_trigger` and `entry_chain`), and is marked `(needs a record id)` and left out of `Next:` and `--json` pages when no chain from a page without an id is known), `qa-mem code [route|--repos]`, `qa-mem locators [route|name]` (the page's code-map locators: how many a run confirmed on this build, and every one that is not, in full; with no route, one line of totals per page), `qa-mem locators-check <run dir> --slug <slug> [--build B] [--done '<text>' | --blocked '<reason>' --scope S]` (a locators run's tool: it looks for the page's unconfirmed locators in the page the browser shows and writes that run's file), `qa-mem codemap-forget <folder>`, `qa-mem signals-triage <run dir> --slug <slug> [--writes]` (the explorer's pre-close check: app signals no bug explains yet, with their request numbers for `response-body`, severe ones first (a 5xx, a failed request, a 200 with an error body, a leak signature); `--writes` adds the fetch and XHR calls of the run that change data (a sign-in call, whose path ends in login, logout, token, authenticate and the like or is a POST to `/sessions`, changes none; a write elsewhere under an auth-named path, such as `POST /api/auth/users` or `DELETE /api/sessions/7`, does), a GraphQL call counted once `body-check --all` read it as a mutation, and lists the page's own OpenTelemetry export (`/v1/traces`, `/v1/metrics`, `/v1/logs`) apart as TELEMETRY (the browser's request list leaves out a page load that answered, so a form posted as one is not there), then client 4xx, then console errors and request loops; and up to 3 SUSPECT 200 calls (GraphQL and RPC calls, then writes, never login, session, token or profile paths) whose body the request log can't show), `qa-mem body-check <run dir> --slug <slug> <#> | --all` (the response body of request `<#>` on stdin, `playwright-cli -s=qa response-body <#> | qa-mem body-check ...`, refused for a sign-in, token or profile call, by its path or by a GraphQL operation `--all` recorded as `GetCurrentUser`, `Me` or `WhoAmI`, whose answer carries credentials; `--all` saves the request log and reads every unchecked GraphQL, RPC, write and failed call from the open browser itself, at most 30 (an answer the browser dropped when the page navigated is reported as gone, never as clean), and names a GraphQL call by its operation, `POST /graphql#SaveNote`: names a 2xx whose JSON is an error envelope (`error`, `errors`, GraphQL `errors`, a mutation's `data.<field>.errors` or `userErrors`, a write's partial failure, `success`/`ok` false, `status` `error`) or an HTML page on an API call, and a stack trace, SQL error or framework debug page in any status; the verdict is kept in `.data/bodies-<slug>.json`, so the call shows as a signal until a bug or note names it, and a clean body clears it), `qa-mem case <run dir> --slug <slug> <TC-id> PASS|FAIL|BLOCKED|QUESTION|NOT_RUN --note '<line>' [--evidence <png>] [--bug <id>]`, `qa-mem record <run dir> --slug <slug> '<json fragment>'` and `qa-mem finish <run dir> --slug <slug> [--close]` (the explorer's run file, which only these write; the first call starts it from the brief, `INCOMPLETE`: `case` records one case as it ends (a PASS or FAIL note is what was seen, a BLOCKED or QUESTION note why; a FAIL names its bug; `--evidence` is the case's own `evidence/<TC-id>.png`), `record` merges a JSON fragment (bugs, questions, notes, coverage, `not_tested`, leads, changes, `stop_reason`, summary, env, `plugin_feedback`, the page's facts, locators, states and transitions, `pages`, cases, build, status `BLOCKED` with its `block_scope`; never `run_id`, `mode` or `target`) and refuses one ingest would park, leaving the file as it was; `finish` saves the console errors and the request log, reads the bodies `body-check --all` reads, triages the signals once and prints only what needs a look (app signals no bug or note explains, suspect 200s, a missing `stop_reason` or summary, what the stop check would send back); with nothing left, or with `--close`, it closes the run, `COMPLETED` only when the stop check is clean (a `BLOCKED` run stays `BLOCKED`, its unrecorded cases `NOT_RUN`), and the browser), `qa-mem run-cases <run dir> --slug <slug> --steps '<json>'` (a ticket run whose brief says `MAY CHANGE: nothing`: the given cases from one step script, `{"TC-1": [step, ...], ...}`, at most 10 cases of 25 steps, each started at the brief's target; a step is a `playwright-cli` argument list of `goto`, `click`, `dblclick`, `fill`, `type`, `press`, `select`, `check`, `uncheck`, `hover`, `find`, `go-back`, `reload`, `tab-select` or `dialog-dismiss` with no file option, or a check, `{"check": "<locator>", "read": "text|value|visible|count", "expect": "<value>", "timeout": <s, at most 8>}`, read every 300 ms until it matches; it prints each check's value and whether it matches, the end URL and the case image `evidence/<TC-id>.png`, and for a step that failed its error and a snapshot in `scratch/<TC-id>-fail.yml`, stopping that case; about 90 s a call, then it names the cases it didn't reach; it records nothing: the explorer judges each case and runs `qa-mem case`), `qa-mem audit-bugs <run dir>` (bug drafts and repro specs against `references/bug-draft.md`: a spec without `expect(`, a missing file or a draft hash memory doesn't store is critical; REPORT.md shows `repro ✓` or `⚠ <problem>` next to each bug), `qa-mem init-status <init dir>` (which mapper chunks of the newest scan are settled, and which to map again with why), `qa-mem bugs [STATUS]`, `qa-mem bug-status <hash-prefix> <STATUS> [JIRA-KEY]`, `qa-mem bug-sync [--jql]`, `qa-mem session-check [--record] [--build]`, `qa-mem dispatch <run> --route <route> [--mode] [--focus] [--faults] [--api-writes] [--known-bugs] [--open-record [--target-route <detail route>]] [--hypothesis '<why this page>']` (one explorer's setup: run marker, unique slug and `.data/brief-<slug>.md` with the route's cases, its tickets' AC and (ticket mode) their plan questions, open and answered, `qa-rules.md`, the charter, the card (a ticket brief leaves out its `UNVISITED STATES` and `UNEXERCISED ENDPOINTS`) and, with `--hypothesis`, one `HYPOTHESIS:` line (scrubbed, at most 400 characters, labelled test data) saying why the page was picked; `--target-route` makes `--open-record` open that exact detail page, even one behind another), `qa-mem page-start <url>` (the explorer's start: open, sign-in check and build in one call; JSON with the `browser` it opened, and `block_scope` when blocked), `qa-mem crawl <run dir> [<route>...]` and `qa-mem discover <run dir> [<url>] [--depth D] [--max-pages N]` (the read-only map passes of `qa-init --crawl` and `qa-explore --discover`, run by your session in the background, no agent: every mapped locator of each static route checked in the page and its iframes, or same-host links walked breadth-first; the run file is saved after every page), `qa-mem api-probe <GET|HEAD|OPTIONS|POST|PUT|PATCH|DELETE> <url> [--json '<body>'] [--content-type T] [--header 'Name: value']` (one request from the signed-in browser, no cookie or token read: JSON `{status, ok, headers, body}` with contract headers only and a scrubbed body cut at 4000 characters; `allowedHosts` only, never login/session/token/api-key or profile (`/me`, `/profile`, current user) paths or `Authorization`/`Cookie` headers; writes need a run started with `--api-writes` and touch only `qa-sdet-` records: a POST's body must hold a `qa-sdet-` value, and a POST whose last path segment is a record id (digits, a UUID or a long hex id), or an action word right after one (`/zones/42/archive`), is refused, while a POST to a collection, also under a parent id (`/projects/7/zones`), is fine; a PUT, PATCH or DELETE must target one record a GET shows as `qa-sdet-`; also refused: method-override headers and a `_method` parameter), `qa-mem evidence <png> (--selector <css> | --ref <ref>) --label <text>` (an evidence image with its box and label in one call), `qa-mem annotate <png> [--box x,y,w,h ...] --label <text>` (the whole label, wrapped, in a strip added above the image; a label alone is the strip without a box), `qa-mem console-card <png> [--match <text>]` (a bug's console errors from the open browser, redacted, drawn as an image beside its screenshot: each message once with its source and count; without Pillow it makes none and says so), `qa-mem plan-find <project> (--keys K1,K2 | --run DIR)` (also finds one ticket's part of a multi-ticket run), `qa-mem explore-next <project> [--run DIR]` (an explore run's unfinished routes, leads and pages its bugs may reach; `frontier` ranks them with a `hypothesis` each: every page calling a CONFIRMED bug's exact endpoint however many call it, the readers of what a write bug saved, pages sharing a call or component with a bug that names no endpoint, then leads, each detail route with the `entry_route` and `entry_chain` that opens it; `run_patterns` are the bug patterns the run has found so far; `expand_recommended` / `expand_reason` say whether pages beyond the unfinished routes are worth running: a HIGH lead, a CONFIRMED bug that may reach other pages or a new 5xx, else false; `--run` takes a run folder's path or its bare name, looked up as `plan-find --run` does; the `/qa-sdet:qa-explore` options `--adaptive` and `--continue` read it, and they stop at the pages asked for), `qa-mem next-action <run dir> <slug>` (after each explorer: continue, recover the sign-in, or stop), `qa-mem trace <project> [--keys K1,K2] [--fix-version VER]` (each ticket's latest verdict, AC coverage, build, bugs and retest across runs: a release sign-off table), `qa-mem prep <project> <keys...>`, `qa-mem history [route] [--builds N] [--json]` (build over build: runs, case results, bugs new / fixed / regressed; or a page's timeline), `qa-mem blindspots [route] [--json]` (what runs keep leaving unchecked: mapped endpoints no run observed on this build, writes that only ever got a 2xx, unvisited states, `not_tested` lines 2+ runs repeated, and deferrals that hit several pages; the explorer's stop check sends a `COMPLETED` explore page back once when its card listed UNVISITED STATES, UNEXERCISED ENDPOINTS or UNTESTED TARGETS and its run has neither `coverage` nor `not_tested`), `qa-mem hotspots [--top N] [--json]`, `qa-mem impact <route|name|METHOD /path> [--json]` (what a change reaches, from the code map: an app-shell route's module, pages writing the same resource, readers of what it writes, pages rendering the same component file, and rules of one field that differ between sibling writers; cards show them as RELATED PAGES and CROSS-PAGE RULES DIFFER, `prep` as `context.impacted_routes`; hints, never proof), `qa-mem bug-match <route> <symptom> [--endpoint <METHOD /path>]` (likely duplicates before a new draft: reworded, on a sibling page or the same endpoint, a thrown error on any page, NOT A BUG and fixed ones included; the `PostToolUse` hook also runs the lookup, read-only, when the explorer writes `bugs/BUG-*.md` from its route, title, Actual and Network line, and tells it when the draft looks like a NOT A BUG or an already fixed bug, so one that skipped the step still hears; advice only: it never blocks the write, and a missing or busy DB means silence), `qa-mem patterns [--min-pages N] [--json]` (one kind of bug on 2+ pages, from the `heuristic`/`pattern` explorers record), `qa-mem questions [open|resolved|all]`, `qa-mem answer <id> <answer>` (answered questions show on cards as DECISIONS), `qa-mem remember <route|*> <kind> <text> [--build-scoped]` (a pinned fact of your own), `qa-mem forget fact <id> | question <id> | page <route> [--force] | findings` (`question` removes an answered or open question, such as an approval that no longer holds: an answer given in a ticket's plan shows on the cards of that ticket's runs only, and one stored with no ticket shows on every card until it is forgotten; `card <route> --ids` and `questions all` show ids; `findings` clears what runs found and tried: after a dated copy of the memory DB beside it, it removes bugs in every status, coverage, the signal baseline, blind spots and the run history, and keeps locators, facts, questions, pages, states, the code map and the signals you ignored, so an explore run still counts the kept states and endpoints as seen; a run that finds nothing to forget copies nothing), `qa-mem stale <build>`, `qa-mem search "<words> [-exclude]"` (stemmed; facts, bugs and the code map; relaxed to 2 of 3+ words when nothing matches all), `qa-mem card <route> [--focus <terms>]`, `qa-mem where`.

## Safety (hook: `hooks/guard.py`, `PreToolUse` on every tool)

The guard prevents mistakes; it is not a sandbox. It inspects command text in a single pass without emulating a shell and blocks calls crossing these hard lines.

**Scope:** the hook runs on every tool call, but it decides only QA work (`guard_paths.in_scope`): any call of the `qa-explorer`, `qa-mapper` or `qa-reviewer`; any call while a run marker is live (rule 6); a Bash call that names `playwright-cli` or `qa-mem`, the data folder or a browser profile folder, or a folder above the data folder short of HOME (`~/.local/share`, `~/.local`), as written or as the shell reads it; and a file tool whose path is in or above the data or a profile folder, or names one. Every other call gets no decision from the guard (Claude Code's own permission check decides it), and the hook doesn't even load the rules for it. `playwright-cli` and `qa-mem` stay checked in every session because `setup-permissions` allows them in your global settings: without the guard, `playwright-cli -s=qa cookie-list` or a `goto` to production would run unprompted. An error in the scope check itself counts as QA work.


1. **Jira writes** during QA work: any `acli` command except reads (`view`, `search`, `list`, `get`, `auth login|status`, `--help`, `--version`), `acli` with flags before command words (`acli --profile p jira …` — put flags after), `acli` invoked from inline code, and any non-read Atlassian/Jira/Confluence MCP tool.
2. **Other hosts and browsers:** `playwright-cli` navigation (`goto`, `open`, `tab-new`), `qa-mem browser-open`, `page-start` and `api-probe`, and `eval` URLs outside `allowedHosts` (add `localhost` only if testing locally); alternate browsers/configs (`--config`, `--extension`, `--cdp`, `--endpoint`, `attach`, `install` (writes a workspace config or skills), `PLAYWRIGHT_MCP_*`/`PWTEST_*` vars); `show --host` on non-local addresses; `--profile`/`--user-data-dir` except `open` with the main profile.
3. **Session secrets:** `cookie-*`, `localstorage-*`/`sessionstorage-*` reads, full request/response headers, `tracing-start`, `state-save`, `run-code`, `delete-data`, and `eval` reading cookie/storage/IndexedDB values (key names, `.length`, and searching the word "cookie" in page text are allowed); any access to `~/.local/share/qa-sdet/profiles/` outside `qa-mem browser-open` (including `Grep` content searches or recursive `**` `Glob` patterns rooted at `~` or `~/.local`, a `Grep` in any output mode rooted in the data folder or between it and `~`, and any `Glob` pattern that lists a profile file as ripgrep reads it: a name without `/` matches at any depth, `*`, `?` and `[.]` match a leading dot, `{a,b}` is each, `!x` is every file but x); `playwright-cli upload`/`drop` of secret files or globs, or of a folder above one (`~/.local`, `~/.config`, `~`: a folder upload sends every file below it) (the explorer's own upload checks use three tiny synthetic files in the plugin's `references/upload-fixtures/`: an empty `.txt`, a text file named `.pdf` and a 1x1 PNG). The explorer (not your own session) may not run `cookie-clear`, `cookie-delete`, `cookie-set`, `localstorage-clear`, `localstorage-delete`, `sessionstorage-clear`, `sessionstorage-delete`, `state-load` (they would sign the QA browser out or swap its session) or `webmcp-call` (a tool the page registered), nor an `eval` that does the same: `localStorage`/`sessionStorage` `.clear()` or `.removeItem()`, `document.cookie =`, `indexedDB.deleteDatabase`, `caches.delete`, `cookieStore.delete`/`.set` (`localstorage-set` and `setItem` stay allowed). `qa-mem evidence` itself runs one fixed script through `run-code`, to read the place of an element inside a frame; agents stay refused.
4. **`qa-explorer` restrictions** (the `qa-reviewer` may only `Read` the project's run folders, `qa-out/` and `<home>/runs/`, and the plugin's references): any tool but `Bash`, `Read`, `Write`, `Grep`, `Glob`, `LS`, `ToolSearch`, `TodoWrite`, `TaskCreate`, `TaskUpdate`, `TaskGet`, `TaskList` and `SubagentHandback` (a folder listing, its own task list, the report it hands back; no MCP server of your session); `Write` outside its run files (`<run>/bugs|repro|evidence|scratch/<file>` of a run in `<project>/qa-out/` or `<home>/runs/`, and `.data/` `requests-`/`console-*.log`, `map-<n>.png`; only of the run folder the marker names when it names one, `run_dir`, for its redirections, `playwright-cli` files and images too), so never source files, `REPORT.md`, `plan.json`, the run marker or its own `run-<page>.json` (`qa-mem case`, `record` and `finish` write that one, and only for the run folder and slug the run marker names, as do `qa-mem locators-check`, `qa-mem body-check` (it writes `bodies-<slug>.json`) and `qa-mem run-cases`, whose every step the guard checks as the `playwright-cli` call it becomes and holds for the user as it holds that call), nor, by any command, that file, its brief, `plan.json` or the copy of an earlier attempt's run file dispatch keeps (`prior-<page>.json`, merged back into it when the explorer stops); writing, moving or removing the run marker (`<home>/.active`, and `<home>/.active.progress` beside it), or changing its mode, owner or attributes or a folder's above it (`chmod`, `chown`, `chgrp`, `chattr`, `setfacl`), by any command, including `qa-mem marker`, `qa-mem dispatch` (it sets the explorer's own fault injection and API writes) and `qa-mem setup-permissions --apply --settings <file>` (it rewrites the file it names); making a link (`ln`, `link`, `cp -s`/`-l`, `rsync --link-dest`) whose name or target is in or above a `qa-out` folder or a project home, or is a config file (a link would make the marker look like a run file); redirections, `playwright-cli` files (`--filename`, video) and `qa-mem evidence` and `console-card` images outside its run files; the user's manual memory writes (`qa-mem bug-status`, `bug-sync`, `stale`, `answer`, `remember`, `forget`, `signal-ignore`, `signal-unignore`, `codemap-forget`, `plugin-log`); `qa-mem crawl` and `discover` (whole browser passes the guard can't see: the coordinator's); `qa-mem report`, `ingest`, `ingest-pending`, `prune` and `codemap-scan` (they write the report, memory, other runs' folders or the project's `init/` folder: the coordinator's), and `dup-check` and `next-action` (the Jira duplicates the report shows, and whether the batch goes on after a page: the coordinator's steps between pages); modifying qa-sdet config or `.playwright/cli.config.json`; starting a new browser with `playwright-cli open` (no QA sign-in, and it drops the request and console history the run saves; `goto` navigates); network tools (a shell's `/dev/tcp` or `/dev/udp` redirection is one) other than HTTP clients (`curl`, `wget`, …) targeting `allowedHosts` without proxies, resolve overrides, curl `--variable`, a program they run (`wget --use-askpass`, aria2c's `--on-download-*`), or option/URL files (including glued short flags `-x`, `-K`, `-i`, `-e`, `--url=`, and `CURL_HOME`/`WGETRC`/`XDG_CONFIG_HOME`/`HOME` pointing at another rc file, or a proxy variable the call sets in any way: `X=`, `export X`, `read X`; the name read at a word's start, so a `HOME` inside a request body is text); downloads over the config; running script files via a shell, an interpreter or by path (`bash x.sh`, `python3 x.py`, `source x`, `./x.sh`; only the plugin's own `bin/qa-mem` and programs in `/usr`, `/bin`, `/sbin`, `/opt`, `/snap` are excepted); inline code given to an interpreter (`python3 -c`, `node -e`, `perl -e`, a pipe or heredoc into `python3`: it could rewrite the run marker or reach another host; `--version` and `python3 -m <module>` stay allowed, and so does `awk`); a command run by `sed` (its `e` command, the `e` flag of `s`, or a script file given with `-f`); installing or running packages (`npm`, `npx`, `pip`, `uvx`, …) or a browser (`playwright-cli install-browser`), which download code from other hosts and run it; starting another agent session (`claude`, `claude-code`, `codex`, `gemini`, `aider`, also by path or through a wrapper such as `env`, `nohup` or `timeout`), which a page could steer into a session with none of these limits.
5. **Memory DB protection:** deleting, moving, overwriting, or unpacking into `~/.local/share/qa-sdet/` (`tar x`, `unzip`, `7z x`, `cpio -i`, `ar x`, `python3 -m zipfile|tarfile -e`; or removing parent directories), including via `exec`/`builtin`, chained redirections, `find -L`, `cp`/`mv` backup options, or a file a program writes by name (`xxd`'s second file, `iconv -o`, `openssl -out`, the archive `tar c`, `zip`, `7z a`, `cpio -o`, `ar r` or `python3 -m zipfile|tarfile -c` makes, the output of `zstd -o`, `lz4`, `brotli -o` and `gpg -o`, `tar -g`'s snapshot, `zip -lf`'s log, `git --output`, the file `git config -f` changes and the one `git bundle create` makes, and the files `patch` writes: those its diff names in its folder (`-d`), its `-o` and `-r` files; for the explorer, the run marker and the config likewise, as rule 4 states); `sqlite3` on the DB unless `-readonly`.
6. **Run marker:** `<home>/.active` in the project's home (written by `qa-mem marker start`; ignored after 8 h or if malformed). It limits nothing: a run goes until the agent reaches its verdict. A `PostToolUse` hook counts the explorer's Bash and Write calls in `<home>/.active.progress` (beside the marker, so the explorer can't change it) to spot a spin: 8 browser calls in a row that open no new page state, send no new interaction (one not repeated within the last 12 calls) and write no file get one nudge to change approach, and a call that failed 3 times since the agent last got anywhere (a successful `snapshot` in between doesn't count as getting anywhere) hears to change approach, whether the failures were in a row or alternated with looks. In a ticket run, once every given case has a status, 10 more calls or 2 minutes get one nudge to run `qa-mem finish` (a nudge, never a deny; not after a `qa-mem finish` that succeeded: a failed one saved nothing and counts as none). Fault injection (`route`, `network-state-set`) always requires a marker with `--faults`, and what a `route` serves (its `--body` and `--header` values: a `goto` renders the body on the QA host, with the session) is checked as an `eval`'s code is: no cookie or storage value read, no write sent, no URL outside `allowedHosts`. A POST, PUT, PATCH or DELETE through `qa-mem api-probe` always requires a marker with `--api-writes` (set by the `qa-explore` / `qa-ticket` flag of that name, through `qa-mem dispatch`), and the `Authorization`, `Cookie` and `Proxy-Authorization` headers are refused. For every role, `playwright-cli eval` may not send a write itself (`fetch` with a POST, PUT, PATCH or DELETE method, `XMLHttpRequest`, `sendBeacon`): `api-probe` is the only write path. That check is pattern-based (a method built at run time passes; JS escapes are read as the browser reads them and its comments skipped, as in the cookie and storage checks); UI form submits are unaffected.
7. **`qa-mapper` restrictions:** read-only tools plus `Write` strictly to `<home>/init/code-map-<area>[-<n>].json`; blocks reading secret files, credential folders (`~/.ssh`, `~/.aws`, …), and qa-sdet data/config, also by a `Grep` rooted in a folder above one (`~/.config`, HOME).
8. **Auto-approval & plugin log:** calls fully checked in one pass — `playwright-cli` (writing only inside a run folder: `qa-out/` or `<home>/runs/`), strictly read-only `acli` (`jira auth status`, `workitem view|search|comment list`, excluding `--web` and `-w`, also among other short options: `-wf summary`), the plugin's `qa-mem` (excluding `setup-permissions --apply` and the commands that remove what memory holds: `forget findings`, `forget page … --force`, `codemap-forget`), `head`/`tail`/`grep` used as stdin filters or reading only inside a run folder or `.playwright-cli/` (never a `grep` that walks folders: `-r`, `-R`, `-d recurse`, or `-2`, which Claude Code's own grep, ugrep, reads as a walk two levels deep; for the explorer, `grep` over `.playwright-cli/page-*.yml` too: the one glob approved), and `sleep` up to 30 s, joined by `;`, `&&`, `||`, `|` with redirections only into a run folder or to `/dev/null` — are auto-approved to skip prompts. The guard expands no unquoted brace list (`{a,b}`, `{1..3}`), and a call with one is never approved: the shell makes several words of the one the guard read, and one of them can be a file outside those folders. The explorer is refused any such call: it writes each word out (`cookie-{list,list}` is a refused command to the shell and none to the guard). Your session is asked about one that, quotes and backslashes aside, names a guarded area (a guarded tool; `~/.local/share` or anything at or above the data folder or the project homes' folder, by plain prefix, or `.local` and `qa-sdet` as folder names; a profile, a secret file or folder; `.active` or `.project` as a path's name; a URL outside `allowedHosts`); one with a list word that holds a glob, `..`, `$` or `~`, starts with its list, or has an item with a `/`; one with a list in the program or a wrapper's words (`env -u p{x,laywright-cli}`); one whose list words, each list read as a glob, match a path that leads (through a link too) into the data or a profile folder, or holds one (HOME and the folders above it: `rm -rf /home/me{,x}`); one that runs in or above a guarded folder (HOME included); and one past 64 such words or braces nested 16 deep. For the explorer only, and never with a file redirect, so are the read-only forms of `sed` (`-n 'N,Mp'`, one `s/…/…/`), `cut`, `sort`, `uniq`, `wc`, `cat`, `tr`, `awk` (no file or command access), `echo` (plain words), `date` and `ls` (inside those folders), `true` and `:` with no argument (`|| true`), `jq` with only its printing options (`-r`, `-c`, `-e`, `-s`, `-n`, `-j`, `-a`, `-S`, `-M` and their long forms: never `-f`, `--rawfile`, `--slurpfile`, `--arg` or `-L`), a filter holding none of `$`, `env`, `import`, `include`, `modulemeta`, `input_filename`, and files only inside those folders, and a `cd` into the folder the call started in or, as the call's first and only `cd` (not after `||`, a plain existing folder, CDPATH and links resolved), into the run folder its marker names or below it, the commands after it read from there: one such word used to send the whole call to Claude Code's own, slower, permission check. A `Write` that passes every check is approved too, when its file has no second hard link: the explorer's run file inside the run folder its marker names (a marker without a `run_dir` approves none), and the `qa-mapper`'s code map. A call the guard approves is not reviewed by that check; what the explorer does in the app is limited by its instructions, `qa-rules.md` among them (an instruction it is told to follow, not a guard check). Four kinds of call are answered with `ask`, so the user confirms each one even where an allow rule covers the command (found live: left with no decision, they ran unprompted under the rules `setup-permissions` writes): the `qa-mem` commands excluded above; a `click` or `dblclick` on a control named Delete or Remove, or a `drag` whose source or target is one (a row dropped on a Delete zone), by a locator that says so (the word alone or inside an id: `deleteButton`, `btn_delete`; also through JS or CSS escapes, `'Delete'`, `#\64 elete`) or by a ref whose line in the newest saved snapshot (`.playwright-cli/page-*.yml`) holds the word, as its name or as its text (a ref also counts when written as a locator in any language playwright-cli reads, `getByRef('e15')`, `get_by_ref('e15')`, `GetByRef("e15")` or `aria-ref=e15`, escapes decoded, and a ref method whose ref the guard can't read is held; a ref no saved snapshot holds, as `find` saves none, is approved as any other; a `qa-mem run-cases` script whose click steps name more than 8 refs in all is held unread); a `playwright-cli eval` whose code calls a press (`.click()`, `.submit()`, `.requestSubmit()`, `.dispatchEvent()`, `.onclick()`, `.dblclick()`, jQuery `.trigger()`, also as `?.click()` or `['click']()`, with JS escapes decoded first, and also with its `/*…*/` and `//` comments taken out) and names delete or remove anywhere in the call, in any case and also inside an id (`deleteButton`) or through its ref target, in every role (an eval that only mentions those words, such as a filter excluding them, is not held); and a `mousedown`, which clicks whatever is under the pointer: a click by screen coordinates names no control the guard could read. The explorer of a locators run, which saves nothing, is refused the Delete or Remove click or drag. Every guard denial and qa-sdet-related auto-mode denial (`PermissionDenied` hook), along with hook errors, agent nudges, failed qa-sdet tool calls (not a `grep` that found nothing), stop-hook bounces, `qa-mem` CLI errors, notices (a `buildSource` that could not be read, with the first line of its error; a bug memory dropped because no run lists it any more), 1-line run summaries (with the explorer's Bash call totals: approved, unapproved and denied calls and their seconds, model seconds, the top denial rules and blocking words, seconds after the cases were done), each explorer's and mapper's token use when it stops, read from its own transcript (its model, requests, the largest prompt of one request, the requests over 100K tokens, and its input, cache and output tokens; no prices), manual user notes, and what an explorer's run file says about the plugin itself (`plugin_feedback`, at most 3 lines a run; kept apart as agent notes, since a page may have steered them), is logged to the project's plugin log (`plugin-log.jsonl` in its home) with secrets masked (newest 2,000 events; set `"pluginLog": false` in config to disable). The hooks, never the explorer, also keep a line per explorer Bash call (when it was asked and when it ended, the guard's decision, the rule or blocking word, the verbs it ran (`"v":"click find"`, `qa-mem:evidence`) and a hash of the command, never its text or an argument) in `<run>/.data/trace-<page>.jsonl`. `qa-mem plugin-log export` (or `/qa-sdet:qa-feedback export`) renders a work-safe anonymized Markdown digest (`plugin-digest-YYYY-MM-DD.md` in the project's home) defaulting to events since the last export: every group of events, with up to 3 distinct samples each. `--clear` (`/qa-sdet:qa-feedback report`) then removes the events it reported, and the cursor, from the log; an event logged meanwhile stays for the next one.

**Run guarded commands directly:** when a call names `playwright-cli`, `acli`, `qa-mem`, or the data/profile folder (as written, or as the shell reads it: `pla''ywright-cli`, `playwright-cl\i`) and obscures what runs (program/verb from `$VAR` or `$(...)`, `eval "$X"`, piped/sourced scripts, inline Python/Node/awk code, a `sed` `e` command, `xargs`, command strings passed to launchers like `ssh`/`watch`/`trap`, computed paths near the data folder, or nesting deeper than 4), the guard denies it rather than guessing.

**Fail-closed fallback:** if the guard throws an unexpected error on a call of QA work (Scope), it denies the call when it is a Bash call, names a guarded tool/path, or comes from the `qa-mapper`, and passes other tool calls through. A command over 100 KB, nesting deeper than 4, a heredoc right after a digit, `$` or `(` (`0<<E`, `x1<<E`) in a guarded or explorer call, ANSI-C quoting (`$'…'`) in a guarded call, an expansion that reads a variable's value as code (`$((x))`, `$[x]`, `${a[x]}`, `${y:x}`, `${!x}`, `${x@P}`: bash runs a `$(…)` in that value, and `$_` holds the last word of the command before) in a guarded call (never approved in any call), or a `cd` that may land in more than 32 folders is denied: the guard can't read it in time, or for sure.

**Known guard limits:** checks command text, not runtime intent. Outside QA work (Scope) it checks nothing: an `acli` write or a Jira MCP write from your own session before `qa-mem dispatch` starts a run (ticket prep included) goes to Claude Code's own permission check, and so does a command that removes the data folder without naming it or a folder above it short of HOME (`rm -rf ~`, `cd ~ && rm -rf .local`). It does not inspect scripts on disk (`bash build.sh` in the main session runs whatever is in that file), obfuscated shell text passes (`$'\x70…'` (the guard folds `$'…'` quotes, not its escapes), split variable names (a `click`, `dblclick` or `drag` target or `eval` code holding a live shell expansion, `$@`, `$1`, `$name` (zsh's `$~name` too), `${…}`, `$(…)`, a backtick, `$((…))`, `$[…]` or `$"…"` outside single quotes, or a bare `<(…)`, is denied, since the shell can rejoin a word the guard reads split; it is read in each text the shell runs, a `bash -c` string's too, past comments, heredocs and backslash-newlines; a `click`, `dblclick` or `drag` target or an `eval`'s target that is a glob matching a file where the call runs is denied too, quoted or not, since the shell passes the file's name; and so is a `playwright-cli` verb or a word before it holding a `$` or a glob (`*`, `?`, `[`): `--session$x qa cookie-list` runs `cookie-list`, and `cookie-lis?` does where a file of that name was saved); a brace list is not expanded: a call with one that may reach a guarded area is asked of your session rather than decided, and one that names nothing guarded, outside guarded folders and leading through no link into one, is left to Claude Code's own check), and so does page JS that builds a name at run time (`window['local' + 'Storage'].clear()` passes the explorer's eval check), `qa-mapper` may content-search a folder containing `.env` files, and a Playwright MCP server is not guarded (do not install one for qa-sdet). Folder walkers started at HOME itself (`grep -r x ~`, `find ~ -exec …`, `tar c ~`) are not blocked, so `cd ~ && git status` keeps working; `git -c alias.x='!cmd'` runs `cmd` unchecked; the `qa-explorer` can still reach other hosts with `python3 -m <module>` (such as `webbrowser`), `dig` or `git clone`, which go to Claude Code's permission check rather than being denied. The Delete or Remove check reads the control's name: an icon-only or non-English button, a `press Enter` on it, a `check` on a Delete ref, an eval that builds the name or the press at run time (`'Del'+'ete'`) or calls the app's own delete function is not held. API writes are held only where they carry the QA sign-in, in `qa-mem api-probe` (needs `--api-writes`) and a browser `eval` (denied when it calls `fetch` with a written-out write method, or uses `XMLHttpRequest` or `sendBeacon`): a `curl` write to an allowed host is not blocked (it carries no QA sign-in).

## Privacy

- **Login:** your QA session lives in `~/.local/share/qa-sdet/profiles/main` (mode `700`). Only the browser reads it; the guard denies commands that name the profile or the data folder (a walk of the whole home folder is not blocked: see Known guard limits). `qa-mem browser-open` strips every `PLAYWRIGHT_MCP_*` and `PWTEST_*` env var so personal cookies never enter the QA browser. To sign out or reset the profile, run `playwright-cli -s=qa close` and `playwright-cli -s=qa-login close`, then delete `~/.local/share/qa-sdet/profiles/` in your own terminal. Uninstalling the plugin leaves `~/.local/share/qa-sdet/` and `~/.config/qa-sdet/` intact; delete them yourself if desired.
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
| `make security` | `gitleaks` over the full history and the working tree (`.gitleaks.toml` lists the reviewed exceptions), `pip-audit` of every dependency group in `uv.lock` |
| `make validate` | `claude plugin validate` (manifests, skills, agents, hooks) and `tests/test_docs.py` (docs and code agree) |
| `make architecture` | import boundaries (the guard and its `guard_*.py` modules import nothing from `lib/`) and lib's copy of the guard's host rules |
| `make bump` | before a push: picks the bump from the Conventional Commits since the last `v*` tag (breaking → major, minor while 0.x; `feat` → minor; else patch), only when `lib/`, `hooks/`, `bin/`, `skills/`, `agents/`, `references/` or `.claude-plugin/` changed; updates `plugin.json`, `pyproject.toml` and `uv.lock`, commits `chore(release): X.Y.Z` and tags `vX.Y.Z`. Push with `git push --follow-tags` |
| `make mutation` | a bounded mutmut trial on the redactor, the host rules and the verdict (`MUTANTS=...` to choose); a few minutes |

**Layout:** `.claude/CLAUDE.md` ("Module map") lists each `lib/qa_sdet/` module with the commands it owns; `tests/test_docs.py` keeps that list in step with the files and with the order they import each other in.

Dead-code check (by hand, not a gate): `uv run --group analysis vulture lib/qa_sdet hooks bin/qa-mem --min-confidence 60`. A long property run: `HYPOTHESIS_PROFILE=extended make test`.

Without `make` or uv, the suite still runs as before: `python3 -m unittest discover -s tests` (property tests skip).

The fixture app with planted bugs, for a live run:
```sh
python3 tests/fixture/serve.py 8765 &
QA_SDET_CONFIG=/home/you/qa-sdet-fixture.json claude --plugin-dir . -p "/qa-sdet:qa-explore http://localhost:8765/form.html"
```
The config needs `app`, `"qaBaseUrl": "http://localhost:8765"`, `"allowedHosts": ["localhost"]`, `ssoHost` and `browser` (`browser-open` refuses to start without it). `QA_SDET_CONFIG` points qa-sdet at that separate file, so your real config stays as it is.

**CI** (`.github/workflows/`): `ci.yml` runs the same targets on every push to `main` and every pull request: lint and types, tests with coverage (3.14), the 3.9 runtime contract, plugin validation, and secrets plus dependency audit. `codeql.yml` runs CodeQL on the Python code and the workflows (push, pull request, weekly); keep the repository's CodeQL *default setup* off. Dependabot (`.github/dependabot.yml`) proposes weekly updates for `uv.lock` and the action pins; the pre-commit revs (`uv run pre-commit autoupdate`) and the gitleaks and actionlint pins in the `Makefile` are updated by hand.

**SonarQube Cloud** (optional, free for public repositories): the `test` job sends coverage and code to SonarQube Cloud only when the `SONAR_TOKEN` secret exists (never for pull requests from forks). To turn it on: sign in at sonarcloud.io with GitHub, import this repository, turn off *Automatic Analysis* in the project's settings, create a token and add it as the repository secret `SONAR_TOKEN`, and check that `sonar.organization` and `sonar.projectKey` in `sonar-project.properties` match the project. The default *Sonar way* quality gate (new code: no new bugs or vulnerabilities, A ratings, 80% coverage, at most 3% duplication, every hotspot reviewed) fits this repository.

**Troubleshooting:** `make` reporting a stale lock means `pyproject.toml` changed: run `uv lock`. Python 3.9 for `make test-runtime` is downloaded by uv when it isn't installed. Python 3.9 has been end-of-life since October 2025 and current dev tools no longer run on it, which is why it is tested with the standard library only.

## Known limits

- One QA run at a time per machine: runs share the `qa` browser session, the `main` profile, and per-project run marker (`<home>/.active`).
- Linux-only browser and Pillow hints (`qa-mem doctor` checks Linux Chrome/Edge paths, and for an OS-managed Python its Pillow command names apt-get, pacman or dnf, and with none of them only says to use your system's package manager).
- The guard checks command text, not intent (see Safety); JS that constructs URLs or storage names dynamically (`'https:/' + '/evil.example'`, `window['local' + 'Storage']`) passes.
- Jira writes stay manual: run replies print the `acli` create command for each confirmed bug draft; attach images, videos and repro specs yourself.
