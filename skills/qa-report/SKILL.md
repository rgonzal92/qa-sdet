---
name: qa-report
description: 'Finish a ticket''s or an exploration''s folder without a browser: the Jira duplicate check of its bug drafts, the bug audit, REPORT.md rendered again, and the Jira comment and bug filing commands for the user to run. Use when a run (qa-run, qa-explore) has finished, or when asked for the report, the verdict, the Jira comment or the filing commands again ("report 1234", "Jira comment for 1234"). To run cases, use qa-run.'
argument-hint: <ticket numbers, keys, or qa-out folder>...
---

Report on: $ARGUMENTS

Plugin root: `${CLAUDE_SKILL_DIR}/../..`. Project: `${CLAUDE_PROJECT_DIR}`. **Your first turn is one turn of parallel calls:** Read `${CLAUDE_SKILL_DIR}/../../references/ticket-stages.md`, Read `${CLAUDE_SKILL_DIR}/../../references/run-setup.md`, and one `qa-mem plan-find '${CLAUDE_PROJECT_DIR}' --keys '<ticket>'` per ticket (for a folder under `qa-out/`, an exploration's in `qa-out/runs/` too: `--run '<folder>'`).

This skill never opens a browser, never edits `REPORT.md` or `jira-comment.txt` (`qa-mem report` writes them), and never runs a Jira write: it prints the `acli` commands for the user to run.

1. **Find each folder:** plan-find's `latest_run`, else its `reusable_plan`. Neither: say no folder exists for it and stop there (never `qa-mem rundir`: it would make an empty one).
2. **Report:** Stage 4 (Report and handoff) of `ticket-stages.md`: for a folder with runs the duplicate check, `qa-mem audit-bugs '<run>'` and `qa-mem report '<run>' --handoff`; for an analysis or a plan, `qa-mem report '<run>' --handoff` only. An exploration's folder (`qa-out/runs/`) gets the same as a folder with runs: its bugs and their filing commands. Then Stage 4's artifact workflow: the handoff's `Report validation warnings` first, then REPORT.md and each comment against the report validation checks.
3. **Reply** as Stage 4 says: the Outcomes as rendered, the handoff's changes made in the app, any audit-bugs and report validation warning, each `<run>/REPORT.md`, each `<run>/jira-comment.txt` with its comment command, the possible duplicates and filing commands (all from the handoff's stdout); for an analysis or a plan, its summary and the next stage's command.
