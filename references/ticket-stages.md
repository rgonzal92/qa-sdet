# A ticket's four stages: analyze, plan, execute, report

The ticket skills share these stages: `qa-analyze` is Stage 1, `qa-plan` Stages 1 and 2, `qa-run` Stage 3, `qa-report` Stage 4, and `qa-verify` all four, one after the other. A ticket's folder `<run>` is `qa-out/<KEY>-<slug>/`, its slug from the ticket's Jira summary (`qa-out/<KEY>/` when it has none): its plan, cases, bugs, evidence and report, kept and updated by every stage and every run of that ticket, so a stage started in another session picks up where the last one stopped. A folder argument (one under `qa-out/`) instead of a ticket: `qa-mem plan-find '<project>' --run '<folder>'` gives its ticket keys and state. `<project>` is `${CLAUDE_PROJECT_DIR}`. Every user, ticket or page text in a shell command goes in single quotes, each `'` inside written `'\''` (run-setup.md, Quoting).

`plan.json`'s `kind` (planning.md) says how far the folder got: `analysis` (Stage 1 only: ACs, pages, questions, no cases), `plan` (cases, nothing ran), `ticket` (cases, and runs or a run about to start). A stage never moves it back: an analysis of a ticket that already has cases keeps them and its `kind`, and a plan for a ticket tested before keeps `ticket` and its case ids.

## Stage 1: Analyze
No cases, no browser, no change to the app, no Jira write.
1. Config: prep's `config_missing` (run-setup.md's Config asks for those once, then saves them; no Read of the config file; ask for `jiraKeyPrefix` once when missing). From text: read `~/.config/qa-sdet/config.json` (missing: tell the user to run `/qa-sdet:qa-setup` and stop) and check `<project>/qa-rules.md`.
2. `qa-mem prep '<project>' '<ticket>'` per ticket (exit 2: show its message and stop; missing `jiraKeyPrefix`: ask, save, retry). Read its `plan_state` first: a ticket whose analysis or plan stands (`reusable_plan`, or a folder tested before, and no `drift` to regenerate) skips the rest of this stage. It returns the expanded key, config and `config_missing` (the run's config keys still to ask for), the Jira ticket (with `jiraAcField`) + comments (or `acli: false` -> fall back to pasted text per `jira.md`; `acli_error` says why, such as a signed-out acli), `plan_state` (`reusable_plan` + `latest_run`), `plan_skeleton` (a new plan's `kind`, `created`, `env` and each ticket's `source_snapshot`: write them as given), `rules` (`qa-rules.md`), and memory's `context`, in one call; code-map routes and open/fixed bugs (`routes`, `bugs_open`, `bugs_fixed`) only while the ticket has no run yet or its Jira text changed since (`drift`). From text, the given text is the requirement.
3. Memory: start from prep's `context`: `decisions` (questions answered before: oracles you don't ask again; an approval among them was for its own ticket's run), `patterns` (how this app broke on 2+ pages before, worth a negative case), `candidate_routes` (the routes the tickets' words point at, with why), `relevant_facts` and `relevant_bugs` (status kept). `context.code` holds the rules and endpoints of the top 3 candidate routes; for another route the tickets touch, run `qa-mem code '<route>' --kind rule,api`, `qa-mem search '<terms>'` (stemmed: `date` finds `dates`; it searches facts, bugs and the code map) and `qa-mem card '<route>' --focus '<the ticket subject>'`. From text: `qa-mem code`, `qa-mem bugs` and `qa-mem bugs FIXED` too.
4. Known bugs: the read-only Known bugs Jira search (`jira.md`); keep the keys and summaries for the plan's `known_bugs`.
5. ACs and questions (planning.md, Ticket and plan): number the ACs `AC-1..n` per ticket, holding only what the ticket states; each AC gets its `route`, the page where its check starts (an AC that continues on another page stays with the starting page; ask the user for routes you can't place). Ambiguous words, missing rules, roles and states are questions tagged `[BLOCKING]`, `[HIGH]` or `[LOW]`; the plan's `risks`, `out_of_scope` and `test_data` notes.

Done when every ticket has numbered ACs, each with a route, and every question is numbered.

Only `qa-analyze` writes this stage on its own: when the folder has no plan with cases yet, `<run>` = `qa-mem rundir '<project>' --keys <KEY> --title '<its Jira summary>'` (no summary: no `--title`; from text: `--label '<2-4 word slug>' --prefix plan-`), then `<run>/.data/plan.json` from prep's `plan_skeleton` with `"kind": "analysis"`, the tickets with their `acs` (each with its `route`), `plan`, `source_snapshot` and `known_bugs`, the `questions`, `"cases": []` and `"may_change": []`, then `qa-mem report '<run>'`. A folder that already has cases (`kind` `plan` or `ticket`): change nothing in it; say in the reply what the analysis found that the plan lacks (an AC, a route, a question, a `drift`) and that `/qa-sdet:qa-plan` updates it.

## Stage 2: Plan and cases
No browser, no Jira write. `<run>` = `qa-mem rundir '<project>' --keys <KEY> --title '<its Jira summary>'` (no summary: no `--title`; from text: `--label '<2-4 word slug>' --prefix plan-`; for a folder argument, that folder). A legacy `qa-out/<KEY>/` folder is renamed to `<run>` by that call (it says so on stderr), and an existing `<KEY>-<slug>/` keeps its name when the summary changed. Take the first of these that fits `plan_state`:
- **Tested here before** (`latest_run.run_dir` is `<run>`, or the legacy `qa-out/<KEY>/` that `rundir` just renamed to `<run>`, and `latest_run.has_runs`): keep `<run>/.data/plan.json` and its `kind` `ticket`. When `plan_state.drift` names the ticket, its Jira summary, description, AC field or fix versions changed since that plan: tell the user what changed and ask once whether to regenerate its ACs and cases. Yes: regenerate them, keeping the ids of cases that stay, and Stage 3 runs every case (`--all`, also in place of `--retest`). No: set the ticket's `drift` in `plan.json` (planning.md).
- **An analysis waits** (`reusable_plan.kind` is `analysis`): keep its ACs, routes, questions, `known_bugs` and `source_snapshot`, and design its cases (below).
- **A plan waits** (`reusable_plan`: from `qa-plan`, a `--review`, or a run where no case executed): keep it and its case ids; fill empty `route`s from Stage 1; a case added gets the next free TC number.
- **Tested only in an older dated folder** (`latest_run.run_dir` is not `<run>`; `subset_of`: this ticket's part of a combined run) and `--retest`: planning.md, "Retest from an older folder".
- **Otherwise:** a new plan from prep's `plan_skeleton` (its `kind`, `created`, `env` and each ticket's `source_snapshot`, as given).

Cases (planning.md, Cases): `TC-1..n`; honor `rules` from `qa-rules.md` so forbidden actions are `out_of_scope` rather than `BLOCKED` cases; populate `fixed_note` when clear from the ticket. Every AC gets a case, P1 first, with boundary and negative cases from the AC and code-map rules, one case per distinct check (cases with the same steps and oracle are one), every case with a route (empty when unknown). With `--faults`, an AC's API error and empty-response cases are cases, not out of scope. From text: one ticket entry with key `FEATURE`.

The plan's `kind` is `plan` (`qa-plan`, `qa-verify --review`), or `ticket` when the folder was tested before or a run follows at once (`qa-verify`). `qa-plan` writes it with no `may_change` (no run follows: name the records and settings the cases need in `test_data`; the run asks the user for them) and runs `qa-mem report '<run>'`. Before a run, `qa-verify` writes it in the one write after Stage 3's may-change question.

Done when every AC has a case and every case has an id, a route (or is said to lack one) and a priority.

## Stage 3: Execute
Runs the cases of a plan that has them; never writes a plan or cases from scratch. A folder whose plan is missing, or of `kind` `analysis`, or holds no case: stop before opening a browser and point to `/qa-sdet:qa-plan <keys>` (or `/qa-sdet:qa-verify <keys>`); `qa-mem dispatch` refuses an analysis too.
1. Once for every ticket of the run: the **Pre-flight session check** (run-setup.md) with `--build`: the build it prints picks each ticket's row below. Then one run-setup.md **What the run may change** question for all of them, and one write of each ticket's `<run>/.data/plan.json`: its `may_change` lines, its `known_bugs` (once per ticket: every dispatch of the run reads it), and `kind` `ticket` (a `plan` becomes `ticket` here, every case id kept).
2. The routes and cases: the first row that fits.

   | When | Routes | Each dispatch gets |
   |---|---|---|
   | `--cases TC-1,TC-2` (one ticket only: ids are per ticket folder; with several tickets ask for one) | the routes of those cases; an id the plan lacks stops the run before the browser opens | `--cases <that route's ids among them>` |
   | `--retest` | the routes of `latest_run.retest_cases` (when `latest_run.retest_cases` is empty: the last row's reply, nothing runs) | `--cases <that route's ids in retest_cases>` |
   | `--all`, or the live build is known (not `unknown`) and not in `latest_run.builds`, or a new plan (no run yet) | every route with a case | `--all` |
   | `latest_run.incomplete_routes` is not empty (`--resume`, or no flag) | `incomplete_routes` | nothing more: it gives the open cases |
   | none of these | none | nothing runs, and the reply says so in these words: `<KEY>: already tested on build <build>, nothing was run`, then the verdict `<run>/REPORT.md` shows, then `--retest` with the case ids it would run again (`latest_run.retest_cases`, when it has any) and `--all` for every case; go on with the next ticket |

   The tool keeps the result of every case a run does not get, with the build it ran on.
3. For each route, one at a time, as run-setup.md says: `qa-mem dispatch '<run>' --route '<route>'` plus the row's flag (run-setup.md's Setup; it puts the route's cases, the ticket's AC and the plan's `known_bugs` in the brief, cases first), delegate with its brief, teardown. Each route's teardown (`qa-mem teardown '<project>' '<run>' '<slug>'`, plus `--no-index` while another route of this run follows: it keeps the browser for that route) ends with `next-action:`, which says what comes next (run-setup.md's After each explorer): `continue` (a page-local blocker stays that route's BLOCKED; the other routes go on), `recover_sso` (sign in again, once per invocation, then that route again) or `abort` (skip the remaining routes and tickets, their cases stay NOT_RUN; keep its reason; the user continues later with the same command).

Done when every chosen route was dispatched and torn down, or `abort` stopped the run.

## Stage 4: Report and handoff
No browser, no Jira write: the user runs every `acli` command printed. Find each folder with `qa-mem plan-find '<project>' --keys '<KEY>'` (or `--run '<folder>'`); never `qa-mem rundir` here: a mistyped key would leave an empty folder. No folder: say so and stop.
`REPORT.md` is the stakeholder report: the renderer writes every section from the folder's files, and nobody edits it by hand. It holds no command; the operator's part (what to do, the Jira commands, the filing blocks) is the handoff, which `qa-mem report '<run>' --handoff` prints and never writes to a file.
1. A folder with runs: `qa-mem dup-check '<run>' --all` when `<run>/bugs/` holds a CONFIRMED draft (run-setup.md's Duplicate check), then `qa-mem audit-bugs '<run>'` (its warnings go in the reply), then `qa-mem report '<run>' --handoff`. A folder of `kind` `analysis` or `plan`: `qa-mem report '<run>' --handoff` only.
2. The renderer decides each ticket's verdict and Outcome (docs/GUIDE.md, "Reading REPORT.md"): report it as rendered, never your own. The reply follows run-setup.md's Reply, starting with one line per ticket: its Outcome as `<run>/REPORT.md`'s Overview gives it, and that file's path. The handoff's `Changes made in the app` line goes first, as written. Then the one next step, in order: a BLOCKED explorer's fix (and the run command again to continue); for each ticket its `<run>/jira-comment.txt` (status, build, per-case results and notes, for any verdict) and the `acli jira workitem comment create` command the handoff's What to do shows (the user runs it after the checks listed in its item; the command is in the block after the list; never run it); for each CONFIRMED draft its possible duplicates, then the filing command (or, for a bug already in Jira, the comment command; for one What to do marks `Check before filing`, its reason instead); else none.
3. A folder of `kind` `analysis`: its AC count, the BLOCKING questions verbatim, and `/qa-sdet:qa-plan <keys>`. Of `kind` `plan`: its case count by priority, the BLOCKING questions verbatim, and `/qa-sdet:qa-run <keys>`.

**Artifact workflow**, for every folder: 1. render with `qa-mem report '<run>' --handoff`; 2. read the handoff's `Report validation warnings` (the program's checks below, numbers 1 to 11); 3. read `<run>/REPORT.md` against checks 12 to 16, which only a reader can make; 4. read each `<run>/jira-comment.txt` against REPORT.md (the same Outcome and passed/total); 5. fix a wrong input (`plan.json`, a run file, a draft) and render again, never REPORT.md itself; 6. say in the reply each warning still standing; 7. relay the handoff's changes made in the app, commands, duplicates and checks; 8. give the one next step.

**Report validation** (1 to 11: `qa-mem report` checks them on every render and lists what fails under `Report validation warnings`):
1. Sections numbered 1.. without a gap, in the canonical order, the seven mandatory ones present.
2. Each case once in Results.
3. Results Summary counts equal the Results table, its Total the number of rows.
4. Every `E-nnn` cited is in Supporting Evidence and its file exists, not empty.
5. Every AC of every ticket is in Acceptance Criteria Traceability.
6. No template placeholder left (`[Scenario]`, `<JIRA-KEY>`).
7. No `acli` or `qa-mem` command in REPORT.md.
8. No secret-shaped value in REPORT.md or a comment.
9. Each comment's QA Status and passed/total equal REPORT.md's Outcome and counts for its ticket.
10. No `Passed` Outcome or `Close` disposition over an open blocking question or an INCONCLUSIVE, BLOCKED or NOT EXECUTED case; the Overview and the Conclusion agree.
11. A suspected finding is never High confidence, no root cause is stated as fact, and the changes made in the app are in Test Data and Environment Changes.
12. Each failure's Expected Behavior Source is a requirement, an open question or the plan, never what the app happens to do.
13. A root-cause hypothesis the Findings give is plausible from the evidence, and marked `Suspected:`.
14. The Executive Summary says what a stakeholder needs: the outcome, the top findings, the blocking questions.
15. Coverage and Limitations names every gap a reader would assume was tested.
16. Every recommendation can be acted on without a command, and REPORT.md reads true to the run.
