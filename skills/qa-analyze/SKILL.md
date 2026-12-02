---
name: qa-analyze
description: 'Analyze Jira items or a feature description before any test case: numbered acceptance criteria with the page each starts on, risks, known bugs, and the open questions tagged BLOCKING, HIGH or LOW, saved in the ticket folder for qa-plan to build on. Use when asked to analyze, groom or refine a ticket, list its ACs, risks or open questions, or check it is testable (no cases, no browser). For cases use qa-plan; to test end to end, qa-verify.'
argument-hint: <ticket numbers or keys, e.g. 1234 1250 OPS-7 | "feature description">
---

Analyze, without writing test cases: $ARGUMENTS

Plugin root: `${CLAUDE_SKILL_DIR}/../..`. Project: `${CLAUDE_PROJECT_DIR}`. **Your first turn is one turn of parallel calls:** Read `${CLAUDE_SKILL_DIR}/../../references/ticket-stages.md`, Read `${CLAUDE_SKILL_DIR}/../../references/planning.md`, Read `${CLAUDE_SKILL_DIR}/../../references/jira.md`, and for ticket numbers or keys one `qa-mem prep '${CLAUDE_PROJECT_DIR}' '<ticket>'` per ticket. Text that is no ticket is the requirement.

This skill never opens a browser, writes no test case (`TC-*`), changes nothing in the app and writes nothing to Jira. Every user, ticket or page text in a shell command goes in single quotes, each `'` inside written `'\''`.

1. **Analyze:** Stage 1 of `ticket-stages.md` for every ticket (or the text): config, prep, memory and code map, the Known bugs search, numbered ACs each with its route, risks, and tagged questions.
2. **Save:** for a ticket whose folder holds no plan with cases, Stage 1's write: `<run>/.data/plan.json` with `"kind": "analysis"` and `"cases": []`, then `qa-mem report '<run>'`. A folder that already has cases (kind `plan` or `ticket`) keeps its plan as it is: never remove a case, never set its kind back; say what the analysis found that its plan lacks.
3. **Reply** (at most 10 lines), in this order: per ticket its AC count and the routes they start on; the BLOCKING questions verbatim; each `<run>/REPORT.md` path; then one next step: `/qa-sdet:qa-plan <numbers>` (from text: `/qa-sdet:qa-plan '<run>'`), or `/qa-sdet:qa-verify <numbers>` to test it end to end.
