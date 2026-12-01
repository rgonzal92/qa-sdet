---
name: qa-ticket
description: Test one or more Jira items in the QA app: test plan, test cases, a run per page, and a report with a verdict per ticket. Each ticket has its own folder, updated by every run: an interrupted run is resumed (--resume) and a fix retested (--retest) in place. Use when given Jira keys or ticket numbers to test, resume or retest ("test PROJ-123", "QA 1234", "retest 1234"). For a plan or cases without running them, use qa-plan.
argument-hint: <ticket numbers or keys, e.g. 1234 1250 OPS-7> [--faults] [--api-writes] [--may-change '<what>'] [--review] [--resume] [--retest] [--all] [--verify]
---

Test these Jira items and report a verdict per ticket: $ARGUMENTS

Plugin root: `${CLAUDE_SKILL_DIR}/../..`. Project: `${CLAUDE_PROJECT_DIR}`. **Your first turn is one turn of parallel calls:** Read `${CLAUDE_SKILL_DIR}/../../references/run-setup.md`, Read `${CLAUDE_SKILL_DIR}/../../references/planning.md`, Read `${CLAUDE_SKILL_DIR}/../../references/jira.md`, and one `qa-mem prep '${CLAUDE_PROJECT_DIR}' '<ticket>'` per ticket.

Flags: `--faults`, `--api-writes` (lets the explorer send POST, PUT, PATCH and DELETE with `qa-mem api-probe`, only on `qa-sdet-` records it created under a `may_change` line; reads always work), `--may-change '<what>'` (repeatable: a change to the app's data you approve for this run), `--review` (stop after the test cases), and for a ticket tested before: `--resume` (the cases still open), `--retest` (the cases that did not pass, and the passes the last verdict did not trust, also on a new build), `--all` (every case again). Every other argument is a ticket.

**Every ticket's plan first, then the tests.** A ticket's folder `<run>` is `qa-out/<KEY>/`: its plan, cases, bugs, evidence and report, kept and updated by every run of that ticket. Do steps 1 and 2 for every ticket (no browser yet); then once for all of them: the **Pre-flight session check** with `--build` (run-setup; not with `--review`: the build it prints picks each ticket's row in step 2), one run-setup **What the run may change** question, and one write of each ticket's `<run>/.data/plan.json`; then step 3 for one ticket after the other, and step 4 once, at the end. An argument that is a folder under `qa-out/` instead of a ticket: `qa-mem plan-find '${CLAUDE_PROJECT_DIR}' --run '<folder>'` gives its ticket keys.

## 1. Analyze
1. Config: prep's `config_missing` (run-setup's Config asks for those once, then saves them; no Read of the config file; ask for `jiraKeyPrefix` once when missing).
2. The first turn's `qa-mem prep` (exit 2: show its message and stop; missing `jiraKeyPrefix`: ask, save, retry). Read its `plan_state` first: a ticket whose plan stands (step 2's Tested here before without drift to regenerate, or A plan waits) skips 3. It returns the expanded key, config and `config_missing` (the run's config keys still to ask for), the Jira ticket (with `jiraAcField`) + comments (or `acli: false` -> fall back to pasted text per `jira.md`; `acli_error` says why, such as a signed-out acli), `plan_state` (`reusable_plan` + `latest_run`), `plan_skeleton` (a new plan's `kind`, `created`, `env` and each ticket's `source_snapshot`: write them as given), `rules` (`qa-rules.md`), and memory's `context`, in one call; code-map routes and open/fixed bugs (`routes`, `bugs_open`, `bugs_fixed`) only while the ticket has no run yet or its Jira text changed since (`drift`).
3. Start from prep's `context`: `candidate_routes` (the routes the tickets' words point at, with why), `impacted_routes` (pages those may reach: sibling writers, readers of what they write, shared components; a regression case or a lead for each that matters), `relevant_facts` and `relevant_bugs` (status kept). `context.code` holds the rules and endpoints of the top 3 candidate routes; for another route the tickets touch, run `qa-mem code '<route>' --kind rule,api`, and `qa-mem search '<terms>'` (stemmed: `date` finds `dates`; it searches facts, bugs and the code map), and the read-only Known bugs Jira search (`jira.md`).
4. The Pre-flight session check runs once, after every ticket's steps 1 and 2 (above).

Done when the ticket has numbered AC and every AC has a route: the page where its check starts (an AC that continues on another page stays with the starting page). Ask the user for routes you can't place.

## 2. Plan and cases
`<run>` = `qa-mem rundir '${CLAUDE_PROJECT_DIR}' --keys <KEY>`. Take the first of these that fits `plan_state`:
- **Tested here before** (`latest_run.run_dir` is `<run>` and `latest_run.has_runs`): keep `<run>/.data/plan.json`. When `plan_state.drift` names the ticket, its Jira summary, description, AC field or fix versions changed since that plan: tell the user what changed and ask once whether to regenerate its ACs and cases. Yes: regenerate them, keeping the ids of cases that stay, and treat this run as `--all` (also in place of `--retest`). No: set the ticket's `drift` in `plan.json` (planning.md). Then the first row that fits says what step 3 runs:

  | When | Routes | Each dispatch gets |
  |---|---|---|
  | `--retest` | the routes of `latest_run.retest_cases` (when `latest_run.retest_cases` is empty: the last row's reply, nothing runs) | `--cases <that route's ids in retest_cases>` |
  | `--all`, or the live build is known (not `unknown`) and not in `latest_run.builds` | every route with a case | `--all` |
  | `latest_run.incomplete_routes` is not empty (`--resume`, or no flag) | `incomplete_routes` | nothing more: it gives the open cases |
  | none of these | none | nothing runs, and the reply says so in these words: `<KEY>: already tested on build <build>, nothing was run`, then the verdict `<run>/REPORT.md` shows, then `--retest` with the case ids it would run again (`latest_run.retest_cases`, when it has any) and `--all` for every case; go on with the next ticket |

  The tool keeps the result of every case a run does not get, with the build it ran on.
- **A plan waits** (`reusable_plan`: from `qa-plan`, a `--review`, or a run where no case executed): make it `<run>/.data/plan.json` (kind `ticket`, new `created` and env; fill empty `route`s from step 1).
- **Tested only in an older dated folder** (`latest_run.run_dir` is not `<run>`; `subset_of`: this ticket's part of a combined run) and `--retest`: planning.md, "Retest from an older folder".
- **Otherwise:** write the ticket's plan from prep's `plan_skeleton` (its `kind`, `created`, `env` and each ticket's `source_snapshot`, as given) and planning.md (read in the first turn), with cases `TC-1..n` (honor `rules` from `qa-rules.md` so forbidden actions are `out_of_scope` rather than `BLOCKED` cases; populate `fixed_note` when clear from the ticket). Every AC gets a case, P1 first, with boundary and negative cases from the AC and code-map rules. With `--faults`, an AC's API error and empty-response cases are cases, not out of scope.

The plan goes into `<run>/.data/plan.json` in the one write after the may-change question, with its `may_change` lines and `known_bugs` (the Known bugs search's keys and summaries, once per ticket: every dispatch of the run reads it). No `qa-mem report` before the run (the teardown writes it), except with `--review`.
With `--review`: do steps 1 and 2 for every ticket, write each `plan.json` and run `qa-mem report '<run>'`, then stop: reply with the case count per ticket, each REPORT.md path and one next step: reply `go` to run the cases (they may edit a `<run>/.data/plan.json` first). On `go`, run pre-flight `qa-mem session-check --build`, and per ticket Read its `plan.json` again (keep every id the user left; a case they added with a missing or repeated id gets the next free TC number, saved to the file), run `qa-mem report '<run>'`, and test the cases it now holds.

## 3. Test
The may-change question was asked once for every ticket before step 3 (a `--review`: on `go`), and each `plan.json` holds its answer. For each route step 2 named (a new plan: every route with a case), one at a time, as run-setup says: `qa-mem dispatch '<run>' --route '<route>'` plus the row's flag (run-setup's Setup; it puts the route's cases, the ticket's AC and the plan's `known_bugs` in the brief, cases first), delegate with its brief, teardown.
Each route's teardown (`qa-mem teardown '${CLAUDE_PROJECT_DIR}' '<run>' '<slug>'`) ends with `next-action:`, which says what comes next (run-setup's After each explorer): `continue` (a page-local blocker stays that route's BLOCKED; the other routes go on), `recover_sso` (sign in again, once per invocation, then that route again) or `abort` (skip the remaining routes and tickets, their cases stay NOT_RUN; keep its reason; the user continues later with the same command).

With `--verify`: after a ticket's last teardown, run-setup's Second opinion (a `qa-sdet:qa-reviewer` read-only check of the serious drafts; its reply saved as `<run>/.data/review.json`).

## 4. Reply
The renderer decides each ticket's verdict (docs/GUIDE.md, "Reading REPORT.md"): report it as rendered, never your own. Reply as run-setup's Reply says, but start with one line per ticket: its verdict as the top of its `<run>/REPORT.md` renders it, and that file's path. The one next step, in order: a BLOCKED explorer's fix (and the same command again to continue); for each ticket its `<run>/jira-comment.txt` (the result per acceptance criterion and its bugs, for any verdict) and the `acli jira workitem comment create` command REPORT.md's What to do shows (the user runs it after the checks listed in its item; the command is in the block after the list; never run it); for each CONFIRMED draft the filing command (or, for a bug already in Jira, the comment command; for one What to do marks `Check before filing`, its reason instead); else none.
