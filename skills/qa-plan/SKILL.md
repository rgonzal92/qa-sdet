---
name: qa-plan
description: 'Test plan and test cases for Jira items, a feature description, or a ticket folder under qa-out, written as a readable report; builds on an earlier qa-analyze. Use when asked for a test plan, test cases or test coverage without running them (no browser); to run the cases, use qa-run, or qa-verify end to end.'
argument-hint: <ticket numbers, keys, qa-out folder, or "feature description"> [--faults]
---

Write a test plan + test cases for: $ARGUMENTS

Plugin root: `${CLAUDE_SKILL_DIR}/../..`. Project: `${CLAUDE_PROJECT_DIR}`. **Your first turn is one turn of parallel calls:** Read `${CLAUDE_SKILL_DIR}/../../references/ticket-stages.md`, Read `${CLAUDE_SKILL_DIR}/../../references/planning.md`, Read `${CLAUDE_SKILL_DIR}/../../references/jira.md`, and for ticket numbers or keys one `qa-mem prep '${CLAUDE_PROJECT_DIR}' '<ticket>'` per ticket (for a folder under `qa-out/`: `qa-mem plan-find '${CLAUDE_PROJECT_DIR}' --run '<folder>'` gives its keys and state). Text that is no ticket or folder is the requirement.

This skill never opens a browser, writes no `may_change` and writes nothing to Jira. Every user, ticket or page text in a shell command goes in single quotes, each `'` inside written `'\''`. `--faults`: an AC's API error and empty-response cases are cases, not out of scope.

1. **Analyze:** Stage 1 of `ticket-stages.md`, except for a ticket whose analysis waits (`reusable_plan.kind` is `analysis`) and has no `drift`: its ACs, routes, questions and `known_bugs` stand.
2. **Plan and cases:** Stage 2 of `ticket-stages.md`, one `<run>` per ticket. Write `<run>/.data/plan.json` with kind `plan`, or keep `ticket` and every case id when the folder was tested before (`latest_run.has_runs`): the next run reruns what changed. No `may_change`: name the records and settings the cases need in `test_data`; the run asks the user for them. Then `qa-mem report '<run>'`.
3. **Reply** (at most 10 lines), in this order: case count by priority and the BLOCKING questions verbatim; each `<run>/REPORT.md` path; then one next step. A plan from tickets: `/qa-sdet:qa-run <numbers>` (it runs this plan's cases; `/qa-sdet:qa-verify <numbers>` also reports). A plan from text has no ticket to pass there: `/qa-sdet:qa-explore <route>` for its main page.

Cases go to Jira only through the user: if they ask, print the acli command for them to run; never run it.
