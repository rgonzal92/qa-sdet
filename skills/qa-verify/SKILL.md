---
name: qa-verify
description: 'Verify one or more Jira items in the QA app end to end: analysis, test plan and cases, a run per page, and a report with a verdict per ticket. Each ticket has its own folder, updated by every run: an interrupted run is resumed (--resume) and a fix retested (--retest) in place. Use when given Jira keys or ticket numbers to test, resume or retest ("test PROJ-123", "QA 1234", "retest 1234"). One stage only: qa-analyze, qa-plan, qa-run or qa-report.'
argument-hint: <ticket numbers or keys, e.g. 1234 1250 OPS-7> [--faults] [--may-change '<what>'] [--review] [--resume] [--retest] [--all]
---

Test these Jira items and report a verdict per ticket: $ARGUMENTS

Plugin root: `${CLAUDE_SKILL_DIR}/../..`. Project: `${CLAUDE_PROJECT_DIR}`. **Your first turn is one turn of parallel calls:** Read `${CLAUDE_SKILL_DIR}/../../references/ticket-stages.md`, Read `${CLAUDE_SKILL_DIR}/../../references/run-setup.md`, Read `${CLAUDE_SKILL_DIR}/../../references/planning.md`, Read `${CLAUDE_SKILL_DIR}/../../references/jira.md`, and one `qa-mem prep '${CLAUDE_PROJECT_DIR}' '<ticket>'` per ticket. An argument that is a folder under `qa-out/` instead of a ticket: `qa-mem plan-find '${CLAUDE_PROJECT_DIR}' --run '<folder>'` gives its ticket keys.

Flags: `--faults`, `--may-change '<what>'` (repeatable: a change to the app's data you approve for this run), `--review` (stop after the test cases), and for a ticket tested before: `--resume` (the cases still open), `--retest` (the cases that did not pass, and the passes the last verdict did not trust, also on a new build), `--all` (every case again). Every other argument is a ticket.

This skill runs the four stages of `ticket-stages.md` one after the other; `/qa-sdet:qa-analyze`, `/qa-sdet:qa-plan`, `/qa-sdet:qa-run` and `/qa-sdet:qa-report` run one stage each, on the same folder `qa-out/<KEY>-<slug>/`.

1. **Every ticket's plan first** (no browser yet): Stage 1 (Analyze) and Stage 2 (Plan and cases) for every ticket. An analysis or a plan that waits in the ticket's folder (`reusable_plan`) is reused, its ACs, routes, questions and case ids kept.
2. **With `--review`:** write each ticket's `<run>/.data/plan.json` (kind `plan`) and run `qa-mem report '<run>'`, then stop: reply with the case count per ticket, each REPORT.md path and one next step: reply `go` to run the cases (they may edit a `<run>/.data/plan.json` first). On `go`, per ticket Read its `plan.json` again (keep every id the user left; a case they added with a missing or repeated id gets the next free TC number, saved to the file), run `qa-mem report '<run>'`, then go on with item 3 for the cases it now holds.
3. **Then the tests:** Stage 3 (Execute): once for every ticket the Pre-flight session check with `--build`, one may-change question and one write of each `plan.json` (kind `ticket`); then the routes and cases of one ticket after the other. No `qa-mem report` before the run (the teardown writes it), except with `--review`.
4. **Then the reply, once, at the end:** Stage 4 (Report and handoff) for every ticket of the run: the duplicate check, the verdict per ticket as rendered, each `<run>/jira-comment.txt` with its comment command, and the filing commands. Never run a Jira write: print the commands.
