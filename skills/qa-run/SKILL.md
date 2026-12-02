---
name: qa-run
description: 'Run the test cases a ticket''s plan already holds in the QA app: a run per page, results kept in the ticket folder. Resumes an interrupted run (--resume), retests what did not pass (--retest), reruns every case (--all) or the cases named (--cases TC-1,TC-2). Use when a plan exists (qa-plan, a review) and the user wants its cases run ("run the cases of 1234", "run TC-3 again"). No plan yet: qa-plan; analysis, run and report in one: qa-verify.'
argument-hint: <ticket numbers, keys, or qa-out folder> [--resume] [--retest] [--all] [--cases TC-1,TC-2] [--faults] [--may-change '<what>']
---

Run the planned test cases of: $ARGUMENTS

Plugin root: `${CLAUDE_SKILL_DIR}/../..`. Project: `${CLAUDE_PROJECT_DIR}`. **Your first turn is one turn of parallel calls:** Read `${CLAUDE_SKILL_DIR}/../../references/ticket-stages.md`, Read `${CLAUDE_SKILL_DIR}/../../references/run-setup.md`, Read `${CLAUDE_SKILL_DIR}/../../references/planning.md`, and one `qa-mem plan-find '${CLAUDE_PROJECT_DIR}' --keys '<ticket>'` per ticket (for a folder under `qa-out/`: `--run '<folder>'`). With `--retest`, also `qa-mem prep '${CLAUDE_PROJECT_DIR}' '<ticket>'` per ticket: its `drift` says whether the ticket changed in Jira since its plan.

Flags: `--resume` (the cases still open), `--retest` (the cases that did not pass, and the passes the last verdict did not trust, also on a new build), `--all` (every case again), `--cases TC-1,TC-2` (those cases only; one ticket per call: case ids are per ticket folder), `--faults`, `--may-change '<what>'` (repeatable: a change to the app's data you approve for this run). Every other argument is a ticket or a folder.

This skill runs a plan; it never writes a plan or cases from scratch, never runs a Jira write, and leaves the duplicate check and the Jira handoff to `/qa-sdet:qa-report`.

1. **Before any browser:** `--cases` with two or more tickets: ask for one ticket and stop. A ticket with no plan, a plan of kind `analysis`, or a plan with no case (`reusable_plan.total_cases` 0 and no tested folder in `latest_run`): stop and point to `/qa-sdet:qa-plan <keys>` (or `/qa-sdet:qa-verify <keys>`); a ticket tested only in an older dated folder runs with `--retest` only (ticket-stages.md, Stage 2). A ticket whose plan `drift` names: tell the user what changed and that `/qa-sdet:qa-plan <keys>` regenerates its cases; run the plan as it is only on their yes.
2. **Run:** Stage 3 (Execute) of `ticket-stages.md`: the Pre-flight session check with `--build` and one may-change question for every ticket, each `plan.json` written once (kind `ticket`, every case id kept), then each ticket's routes and cases, the first row of its table that fits.
3. **Reply** (at most 12 lines): per ticket its Outcome as `<run>/REPORT.md`'s Overview gives it (never your own), its case counts and the bugs found as `[SEV] title`, and that file's path; the `Changes made in the app` line the last teardown printed (its handoff) first, as written. Then one next step: a BLOCKED explorer's fix and `/qa-sdet:qa-run <keys> --resume`; else `/qa-sdet:qa-report <keys>` (duplicate check, Jira comment and filing commands).
