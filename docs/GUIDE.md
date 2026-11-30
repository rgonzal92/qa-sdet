# qa-sdet user guide

A plain-English guide to what qa-sdet is, what it does, and every command it has.
For the full technical detail, see the [README](../README.md).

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

**You need:** Linux, Claude Code, Python 3.9+, and `playwright-cli` (`npm i -g @playwright/cli`).
**Nice to have:** `acli` (for reading Jira), `git`, and Pillow (adds text labels to bug screenshots).

**Install:**
```sh
claude plugin marketplace add rgonzal92/qa-sdet
claude plugin install qa-sdet@qa-sdet
```

**Then, in Claude Code, run these four once each:**

1. `/qa-sdet:qa-setup` — checks your tools and sets your Jira prefix (for example `PROJ`).
2. `/qa-sdet:qa-login` — a browser opens; sign in to your QA app (SSO + MFA), then type `done`.
3. `/qa-sdet:qa-inbox` — shows your open Jira tickets.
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
| Continue a run that stopped | `/qa-sdet:qa-ticket 1234 --resume` (or just run it again) |
| Retest after a developer fix | `/qa-sdet:qa-ticket 1234 --retest` |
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

Lists your open tickets, newest first. Marks tickets **NEW** or **CHANGED** since you last looked, and shows the last QA verdict for each. Saves the list to `INBOX.md` in the project's home (the reply gives the path). Read-only.

```
/qa-sdet:qa-inbox
```

### `/qa-sdet:qa-ticket` — test tickets end to end

Reads the ticket, plans, writes cases, runs them in the browser, and writes `REPORT.md` with a verdict. Each ticket gets its own folder, `qa-out/<KEY>/`, reused on every rerun.

| Flag | What it does |
|---|---|
| *(none)* | First run: test everything. Later runs: continue where it left off |
| `--review` | Stop after writing the plan so you can check or edit it; reply `go` to run |
| `--resume` | Run only the cases still open |
| `--retest` | Rerun failed, blocked and not-run cases (after a fix) |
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

Writes the test plan and test cases, no browser. `qa-ticket` reuses them later. Give it ticket numbers or a feature description in quotes.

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
| `--changed` | Pages whose source code changed since their last visit |
| `--top N` | The N most urgent pages from memory |
| `--focus '<charter>'` | Narrow the hunt, e.g. `--focus 'date fields'` |
| `--continue [run]` | Pick up the unfinished pages and leads of an earlier run |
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
| ⚠️ PASS WITH NOTES | Passed, but with a question, a minor bug, or an untested criterion |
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
- Outside Claude Code: `python3 <plugin folder>/bin/qa-mem <command>`.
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

**`qa-mem bugs [STATUS]`** — Lists known bugs. Statuses: `OPEN`, `FILED`, `FIXED`, `INVALID`, `REGRESSED`.
```
qa-mem bugs
qa-mem bugs OPEN
```

**`qa-mem bug-status <hash-prefix> <STATUS> [--jira KEY]`** — Changes a bug's status, for example after you file it in Jira. The hash is shown in the report and in `qa-mem bugs`.
```
qa-mem bug-status a1b2c3 FILED --jira PROJ-999
qa-mem bug-status a1b2c3 FIXED
```

**`qa-mem bug-sync [--jql]`** — Marks your filed bugs `FIXED` once Jira resolves them as Fixed, Done, Resolved or Complete; any other close (Won't Do, Can't Reproduce, a resolution it doesn't know) is listed for you to decide. `--jql` prints the Jira query; the Jira search results go in on stdin. The easy way: `/qa-sdet:qa-memory bug-sync` (or `/qa-sdet:qa-inbox`, which runs it too).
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

**`qa-mem session-check [--record] [--build]`** — Checks the QA browser is still signed in. `--build` also reads the build number; `--record` saves it.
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

**`qa-mem remember <route|*> <kind> <text> [--build-scoped]`** — Pins a fact of your own. Kinds: `rule`, `flow`, `api`, `validation`, `note`. `*` means every page. `--build-scoped` makes it expire on the next build.
```
qa-mem remember /zones rule "Names must be unique per region"
```

**`qa-mem forget ...`** — Removes things from memory:
- `forget fact <id>` — one fact
- `forget question <id>` — one question
- `forget page <route> [--force]` — one page and its data
- `forget findings` — every bug, coverage and run history (keeps the code map, facts and pages; backs up the database first)
```
qa-mem forget fact 42
```
The bigger forgets always ask you to confirm.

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

**`qa-mem codemap-forget <source folder>`** — Removes one source folder's code map. Asks you first.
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
| `qa-mem explore-next <project> [--run DIR]` | An explore run's unfinished pages and best leads |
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
- `export [--all] [--since <ISO|Nd>] [--preview] [--stdout] [--clear]` — anonymized digest; `--clear` then drops the events it reported from the log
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
| `allowedHosts` | The only sites qa-sdet may open or call |
| `ssoHost` | Your sign-in page's host |
| `jiraProject` / `jiraKeyPrefix` | Your Jira project and ticket prefix |
| `buildSource` | Where to read the build number (a page element, a URL, or a header) |
| `sourcePaths` | Source folders for `qa-init` |
| `browser` | `chrome`, `msedge`, `firefox` or `webkit` (asked on first run) |
| `inboxJql` | *(optional)* your own Jira query for the inbox |
| `jiraAcField` | *(optional)* the Jira field that holds acceptance criteria |
| `pluginLog` | *(optional)* `false` turns the plugin log off |

**Safety rules for your app (optional):** create `qa-rules.md` in your project with one rule per line, like `never click Confirm`. Every run treats them as hard limits.

---

## 9. Safety, in plain words

qa-sdet has a guard that checks every command before it runs. It will **not**:

- **Write to Jira.** It only reads. You file bugs and post comments yourself, using the commands it prints.
- **Leave your QA app.** It only opens and calls the hosts in `allowedHosts`.
- **Read your cookies or login.** Your sign-in stays inside qa-sdet's own browser profile.
- **Delete its memory.** The memory database is protected; big forgets ask you first.
- **Click Delete or Remove without asking you.**
- **Change data through the API** unless you pass `--api-writes`, and then only on its own `qa-sdet-` records.

It also changes nothing in your app's data unless you approved that change for the run: it asks you before it starts (the plan's `may_change`), and a test that needs a record you did not approve is reported as blocked, never set up on its own. This one is a rule the tester follows, not a guard check.

Screenshots and videos can't be scrubbed of private data: look at them before attaching to Jira.

Full detail: the README's Safety and Privacy sections.

---

## 10. Troubleshooting

| Problem | Fix |
|---|---|
| Auto mode keeps blocking qa-sdet | Run `/qa-sdet:qa-setup`, or type `! qa-mem setup-permissions --apply`, then restart Claude Code |
| A run says you're signed out | Run `/qa-sdet:qa-login` again, then rerun with `--resume` |
| "browser profile in use" | Close the other qa-sdet browser window, or run `playwright-cli close-all`, then retry |
| `qa-mem: command not found` | Use `python3 <plugin folder>/bin/qa-mem` instead |
| Something else is broken | Run `qa-mem doctor` and follow each `FIX` line |

Still stuck? Log it: `/qa-sdet:qa-feedback note --kind bug "<what happened>"`, and check `/qa-sdet:qa-feedback show --type denial` for blocked commands.
