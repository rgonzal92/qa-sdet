# qa-sdet development

- Map and hard rules: `AGENTS.md` (folders, skills, references, the plugin's rules, and what else to update when behaviour changes): read it before changing a skill, agent, reference, doc or `qa-mem` command.
- Words: `GLOSSARY.md`; use its terms in code, docs and commits. Why a constraint exists: `docs/adr/`, before changing the guard, the run file, verdicts, Jira writes, `qa-out/` or runtime dependencies.
- Before you commit: `make check`; `make format` fixes layout. Every target: `docs/GUIDE.md` "Development".
- Before a push to main: `make bump`, without asking. It prints the level (major, minor or patch) and why, or `no bump`; say that line in the report. Then `git push --follow-tags`.
- The plugin runs on the user's system `python3` (3.12+) with the standard library only. Code in `lib/`, `hooks/` and `bin/` never imports a dev dependency (Pillow, the one optional extra, only when it is there: ADR 0011) and never relies on `.venv`; `make test-runtime` checks it on 3.12.
- `hooks/guard.py` and its `guard_*.py` modules are the trust root and import nothing from `lib/` (`make architecture`). Rules lib keeps a copy of (host checks, plugin-log masks) are pinned to the guard's by `LibMirrorsGuard` in `tests/test_guard.py`.
- Imports for annotations only go under a module-level `TYPE_CHECKING = False` / `if TYPE_CHECKING:` block: importing `typing` costs every `qa-mem` call about 5 ms. `lib/qa_sdet/contracts.py` holds the JSON types the code imports (`JsonObj`, `Verdict`, `Marker`); runtime validation stays in `run_folder.check_run` and the hooks.
- Arguments that travel together are a record: a class under `@core.record` with one typed, commented field per line. mypy reads it as a dataclass; importing `dataclasses` costs every call about 6 ms. Its module starts with `from __future__ import annotations`, and a function that takes one annotates it (`stamp: Stamp`), so mypy checks every field it reads. `make lint` fails a function with 8 or more parameters.
- A test that plants a secret-shaped string needs a reviewed entry in `.gitleaks.toml`.

## Running tests

- One file: `.venv/bin/python -m unittest discover -s tests -p 'test_steps.py'`. Tests import each other (`support`, `test_runfile`), so run them through `discover -s tests` or from inside `tests/`, never by path.
- One class or test: `cd tests && ../.venv/bin/python -m unittest test_steps.BatchFrames`.
- A browser test: `cd tests && QA_SDET_BROWSER=1 ../.venv/bin/python -m unittest test_browser.RunCases` (opt-in, needs playwright-cli and Chrome or Edge).
- `.venv` has Pillow, so `make check` runs the image tests; `make test-runtime` (standard library only) skips them (`skipUnless(HAVE_PIL)` in `test_evidence.py`, `test_console_card.py`), and the no-Pillow path is tested by mocking `evidence.has_pillow`.
- Doc budgets (`tests/test_docs.py`): the explorer's first read (`agents/qa-explorer.md` + `references/playwright-cli-tips.md`, `heuristics.md`, `run-json.md`) stays at most 37,000 bytes; `references/ticket-tips.md` stays under a third of `playwright-cli-tips.md`, and a section the two share is byte-identical; no `docs/GUIDE.md` line is over 1,500 characters. A new rule replaces words rather than adding them.

## Guard changes

Why the guard is shaped this way: ADRs 0001–0003 in `docs/adr/`.

- `approvable()` in `hooks/guard.py` approves a closed grammar only: a tool, flag or file is approved because it is named, never because a denylist missed it. A new approval names its flags and arity and gets a case in `tests/test_properties.py`.
- Review circuit breaker: if a security or bug review of `hooks/` needs a second round of fixes in the same class, or a fix opens a new bypass or regression, stop patching: narrow the allowlist or redesign.
- After the final edit to the guard or the browser paths: `make check`, `HYPOTHESIS_PROFILE=extended make test`, and `make test-browser` when a browser is available.

## Module map

`lib/qa_sdet/`, one module per line with the `qa-mem` commands or data it owns. A module's top-level imports come from the lines above it; a module it needs from below is imported inside the function that uses it.

Shared
- `core`: config, the DB connection and schema, helpers every module uses, among them routes: a section's made-up route on a `sectionHosts` page (`section_of`, ADR 0015); the one-way tenant-scope upgrade and the DB copy before it (`backup_db`), a tenant's name as memory spells it (`tenant`, `last_tenant`, ADR 0016)
- `source_files`: which source files may be read and how, no DB: the secret home paths (`SECRET_HOME_PATHS`, pinned by `LibMirrorsGuard`), names (`SECRET_FILE_RE`) and folders, the folders a scan skips, the file-name rules (generated, test, noise, config, backend), the walk and decode every source reader shares (`rel_files`, `decode_source`), the app shell's menu (`shell_menu`)
- `scrub`: redaction of secrets from text, JSON and files
- `md`: text made safe for Markdown, and for a Jira comment's paste (`jira_text`); the code names text for people must not hold (`code_names`)
- `contracts`: `JsonObj`, `Verdict` and the run marker's `Marker` (type checker only)
- `subagents`: each subagent's model and effort from config `subagents`, per platform (Claude Code, Pi): `agents`, the payload dispatch and codemap-scan print
- `workspace`: ticket keys and folder names, a ticket's one folder (`unique_ticket_folder`, read-only: ops adds its write-time checks), the project, the `qa-out` lock (`qa_out_lock`), the run marker read as the guard reads it (`live_marker`, `marker_expiry`, pinned by `LibMirrorsGuard`) and its call trace, a brief's fields (`brief_head`) and MAY CHANGE lines, the plan's `may_change`
- `run_folder`: every path under a run folder and the one check that a folder is one (`require_dir`) (`.data` and the page slug in a file name are spelled only here, and in the guard), which run file is this attempt's (`attempt`: the run id decides, mtime only for a file with none), when its brief was written (`dispatched`: the close's one clock), the run the marker names (`named_run`, `live_run`, `live_in`: a `LiveRun`, its run id the brief's), a closed run's statuses (`CLOSED`), the one read (`read`) and the write under the run file's lock (`locked`, `save`; `write_lock`, given to scrub), the run file's shape (`KEYS`, `skeleton`, `check_run`)
- `bug_draft`: a bug draft, every reader's one read of it: its text read leniently (`parse`, `read`: the first `# ` line is the title, a heading counts by its first word), its lint strict to references/bug-draft.md (`lint`, the stop check's and the hook's; `first_title`, the title on line 1 only, for what must not guess), its path (`file`, and `resolve`: the one memory stores), a bug's one name (`name`: the draft's title, else the run file's; '' for neither) and its evidence files (`evidence`)
- `jira`: read-only acli, run through its one seam (`acli_path`, `acli_run`): a ticket's view and comments, a search's items, ADF as text, a ticket's fingerprint, canonical lifecycle classification and search diagnostics
- `plugin_log`: the per-project event log: its writer, `plugin-log` note, show and clear
- `diagnostics`: `plugin-log analyze`, the log read as runs and tiered findings (confirmed, suspected, opportunity)
- `digest`: `plugin-log export`, the anonymizer

Memory DB
- `bug_memory`: the bugs memory keeps and their sightings: every write and status move (a run's sighting, REGRESSED and back, a one-run bug dropped, `bug-status`, bug-sync's FIXED), the reads several modules share (`bugs`, the sync JQL, the Jira-linked hashes `linked_hashes`, each bug's state `states`), DB path relocation (`move_paths`)
- `codemap`: the stored code map, `code`, `codemap-forget`
- `locators`: everything about a locator: its text rules (canonical spelling, frame, whether it lasts), the run's auto-locator side file, saving a page's locators in memory, the freshness rule and every read of them, `locators`, and what a page card shows of them (`card_locators`: LOCATORS, FRAME, the SAME SCREEN locators)
- `scan`: the source classifier, `codemap-scan`
- `consumers`: the consumer finder, `consumers` (seed files, identifiers and, with `--ticket`, the files of the commits naming it (else a Jira Development PR count as a gap; backend source it can't read, or source outside the --repo folders, is a gap too) up through frontend importers to route files, a backend handler (a seed, or reached from a changed service) across its endpoints to their frontend callers, read-only; `--save` keeps it in the run folder, the saved walk `impact_map` reads)
- `trace_memory`: file-SHA1-anchored trace knowledge (`trace_knowledge`, `trace_hints`, `trace_fts`), `trace-save`, `traces`, `forget trace`, one contradicted location dropped (`invalidate_consumer`), freshness verification (each repo's branch and HEAD read from `.git` without git: `live_repo_meta`), bounded retrieval for `prep`, `trace-context`, `card` and `search`, a plan's confirmed affected locations with their files and prep's `suggested_locations` (by route or file, each its own freshness)
- `coverage`: what a page's checks covered, the queries the card and `gaps`/`blindspots` share (each over `routes`, None for every page, one SQL either way): coverage on a build and the checks carried over to it (`page_coverage`, `carried_since`), FIXED bugs' re-checks and the settled ones, unvisited states, unexercised endpoints, untested code rules, a page's last visit and the source files git says changed since (`source_changes`, `Sources`)
- `cards`: `card`, and the page-knowledge helpers the other readers share (the tenant filter and `[tenant: X]` label, ADR 0016)
- `memory`: `search`, `patterns`, `bug-match`, `bug-sync` (Jira's word read), `stale`, questions, facts, the signal baseline, the words a lookup uses (`terms`, camelCase split; trace's too) and what memory knows that a ticket points at (`ticket_context`: candidate routes, facts with their ids, pinned app-wide facts, decisions, open questions)
- `gaps`: `gaps`, `blindspots`, `hotspots`, `history`, and prep's `route_risk` (the same reads, per candidate route, compact)
- `ingest`: `ingest` (a run file, or the hooks' folders: a marked fact's tenant scope, the last tenant; a plan's structured memory corrections, ADR 0018), `init-status`

Browser
- `session`: `browser-open`, `session-check`, the warm start in the open browser, the build read, how every playwright-cli command starts (`pw_run`: the client directly, else playwright-cli), qa-mem's own browser calls (`pw`, and `pw_raw` for a module that reads the whole result): every other module's browser command goes through them (doctor only asks playwright-cli its version), and its one page-script call (`page_script`: the script's data in, the answer decoded or a named failure out, closed by `DISCONNECTED_RE`, the one closed-browser rule), the one run-code every page read goes through (`PAGE_RC`), the shown frames and the page harvester
- `doctor`: `doctor`, `browsers`, `setup-permissions`
- `evidence`: `evidence`, and every evidence image's one pipeline: the in-page lookup and screenshot (`_shoot`, which EVIDENCE_RC runs and run-cases' batch embeds), its checks and the red box and label drawn on it (`finish`), the page alone (`screenshot`), an image in its own call (`capture`)

Run folder
- `probe`: `api-probe`, `probe` (the page checks: broken, map, narrow, dark, canary, rows, keyboard)
- `impact_map`: whether each affected location is covered (`read`: the plan, its cases after a run, the saved walk): its covering cases on its route and status, the plan's uncovered entries, unaccounted finder routes, ruled-out routes and discovery gaps, the saved walk's state, the plan lint's impact warnings and the dispatch gate's refusals
- `results`: plan and run files merged into cases, bugs, questions, `unread_plan_key`, and a run folder's results worked out once (`folder_results`): each ticket's verdict, outcome and disposition (`TicketVerdict`), its AC statuses (`AcResult`), its questions with their ids, ranks and tickets (`Question`), why it is blocked and its drift (`Reason`), its caveats, its affected locations and discovery gaps (from impact_map); the folder's reasons, from which `confidence` works out the Confidence REPORT.md prints; `judged=False` for the verdicts alone; which passes a --retest trusts (`pass_trust`) and what an earlier run file leaves stale (`stale_results`)
- `plan_lint`: the plan lint and the dispatch gate (ADR 0013) in one place: what the plan hook says when plan.json is written (`write_warnings`), what `dispatch` refuses (`gate`, `refusals`) and which plans it gates (`is_gated`), each refusal a warning the lint gave at write; `unknown_acs`, which the report repeats
- `signals`: the browser's signals triaged once (`triage_signals`, a `Triage` with its `observed` calls, the ones ingest keeps), a signal's key as the baseline keeps it (`signal_key`), and saved (`save_signals`: finish's, and teardown's for a run never closed), the run's signal triage (`finish` prints it), `body-check`
- `audit`: what a run owes (`owed`: what this attempt's run still owes before it ends: cases to judge, missing fields, unlisted changes, unsaved signals, the drafts to list; one clock, the brief's time, and one triage of the request log, passed on as `Known` while the files stay the same; `judgement`: what `finish` asks the explorer to judge), asked by `finish`, the stop hook (`at_stop`: carry_prior, ingest, owed, the explorer asked once) and teardown (`at_teardown`: the run's scrub (`scrub_run`, the report's too) before owed, an unfinished run's rescue); `audit-bugs`
- `runfile`: `case`, `record`, `finish`: what each adds to the explorer's run file (`finish` asks audit's `owed` what the run still owes, and `judgement` what to judge; record's tenant-switch notice)
- `steps`: `run-cases` (a ticket run's given cases from one step script; it checks each step's verb, host and options itself; a count check runs Playwright's own locator through `run-code`; its images are evidence's, taken in the batch's own call and handed to `evidence.finish`)
- `jira_dups`: context-aware Jira defect search, bounded candidate enrichment, 1-hop duplicate-link following, and the v2 `jira-dups.json` cache & assessments, the `dup-check` commands (`dup_check_all`, `dup_check_bug`, `dup_assess`, `dup_query`, the stdin pipe's `save_dups`) and bug-context's search (`for_bug_context`)
- `report_blocks`: the pieces REPORT.md, the Jira comment and the handoff share, judging nothing (the `Folder` and `TicketResult` records, bug labels, Jira state, ids, an AC status and an affected location in words, the overview; the words both outputs say, plain, each escaping them once where it writes them: `sentence`, `ac_result`, `releases`, `build_said`, `passed_said`, `verified_said`, `kept_said`, `case_question`) and the handoff's own: its bug entry with its filing commands, the checks before posting (from the caveats), history
- `report_sections`: REPORT.md, the stakeholder report: the `Report` record, ids as the plan gives them (`TC-1`, `BUG-1`, `Q1`), the evidence registry, the folder's outcome (`folder_outcome`, `explore_outcome`), its Confidence and reasons worded, the status line, the builders of its 7 sections in the app's words (`SECTIONS`), each formatting results' decisions
- `report_jira`: the Jira comment, laid out from a ticket's `TicketResult` and the `Folder` (it imports nothing from report_sections), its text escaped once at its edges: after a run (`comment`) and before one (`plan_comment`, no verdict)
- `report`: `report` and `report --handoff` (the folder read once, its signals and audit handed to `folder_results` as `Checks`, REPORT.md's sections that have something to say, a ticket's own once per ticket, `validate_report_artifacts` (agent text and evidence files; the structure is `tests/report_invariants.py`'s), the handoff, the run index)
- `runstate`: `plan-find`, each ticket's newest local verdict (`qa_verdicts_by_key`, the inbox's Last QA), a drifted ticket's passes moved to retest (`drifted_retest`), the next action after each explorer (teardown prints it)
- `inbox`: `inbox` (the search, automatic `qa-out/tickets/` ↔ `qa-out/archive/` archiving/restoration and bug-sync, or `--stdin`), `prep`
- `trace`: `trace-context` (the read-only bundle of `/qa-sdet:qa-plan --trace`: source folders and their git state, Jira, memory, the code map), `source_bundle` (prep's `source` block), `trace-out` (a saved trace's path in `qa-out/traces/`)
- `brief`: the explorer's brief: what one explorer's job (`Order`, `Job`) says, line by line (`lines`), a section's click path and the last tenant among them; `dispatch` writes it
- `ops`: `rundir` (a ticket's `tickets/<KEY>-<slug>` folder, an older one moved in), `marker`, `dispatch` (refusing an unreconciled plan), `page-start` (the explorer's start with the page's first probes, recorded in the run file; a section opened on its host page, its click path printed), `teardown` (the run's end through audit's `at_teardown`, its triage handed to the report and memory, and its prune), the run summary; above every run-folder module it calls
- `bug_ticket`: `bug-context`, `bug-stage`, `bug-submit` (qa-bug: a Jira bug ticket from a draft, a report or a description, as ADF, staged in `qa-out/bug-drafts/`; the plugin's one Jira write, the user's)

Entry points
- `usage`: the command table (`COMMANDS`), option parsing, usage errors
- `cli_run`: one handler per command that needs no memory DB (run folders, browser, reports, plugin log)
- `cli_memory`: one handler per command that opens the memory DB
- `cli`: `qa-mem` entry: checks the arguments, routes to a handler; `ingest`, the hooks' command: it reads the hook's input, hands the stop to audit's `at_stop`, and its exit code is their feedback
- `hooks/`, the PreToolUse guard, entered through `pretooluse`; each module imports only the ones before it: `guard_paths` (hosts, protected folders, run marker, hook input, whether a call is QA work), `guard_log` (plugin log, call trace), `guard` (every rule: a Bash command read with `shlex`, the file and MCP tools, what is approved at once, the verdict)
- `hooks/`, the others: `posttooluse` (a draft's, spec's or plan's lint after Write and Edit, a plan.json saved to memory; the mapper's code map checked against its scan; a QA agent's failed call; a live run's call trace), `denied` (logs Claude Code's and Pi's own denials), `log_event` (Pi's bridge logs its own hook and subagent failures through it)
