---
name: qa-bug
description: "Turn a qa-sdet bug draft, a Markdown bug report or a described bug into a submission-ready Jira bug ticket, review it with the user word for word, and create it in Jira only after their approval. Use when the user wants to file, write up or submit a bug, or turn a draft or notes into a Jira ticket."
argument-hint: "[<markdown file> | <run-folder> BUG-n | <ticket key> BUG-n | <bug description>] [--jira-project <KEY>] [--parent <KEY>] [--link <KEY>] [--label <label>] [--priority <name>] [--no-dup-check]"
---

File a Jira bug from: $ARGUMENTS. Project: `${CLAUDE_PROJECT_DIR}`. No browser. Quote every argument in single quotes, each `'` inside written `'\''`.

1. **Context**, in one message, in parallel: Read `${CLAUDE_SKILL_DIR}/../../references/jira-bug-ticket.md`, Read `${CLAUDE_SKILL_DIR}/../../references/jira.md`, and run one of:
   - a file: `qa-mem bug-context '${CLAUDE_PROJECT_DIR}' '<file>'`
   - a run's bug: `qa-mem bug-context '${CLAUDE_PROJECT_DIR}' --run '<run-folder>' --bug BUG-n` (or `--ticket <KEY> --bug BUG-n`)
   - a description: `qa-mem bug-context '${CLAUDE_PROJECT_DIR}' --query '<what happens>'` (add `--route '<page>'` when known)

   Pass `--jira-project <KEY>` when the user gave one, and `--no-dup-check` when asked. No arguments: ask what bug to file, then stop.
2. **Duplicate evaluation and gaps:** evaluate `jira_duplicates` (and `memory.matches` with a `jira_key`) using `references/jira.md`'s 4-way behavioral rubric **before** writing or staging a ticket (at most one follow-up `--search '<alt phrase>'` round on `bug-context` if domain synonyms may exist and initial hits were weak):
   - Confirmed open duplicate: stop before `bug-stage` (unless the user explicitly overrides), name `<KEY>`, and offer a comment if new evidence applies.
   - Regression of a resolved/fixed bug or prior rejected closure (`Won't Do` / `Cannot Reproduce` / `Duplicate`): pause and ask whether to reopen/comment on `<KEY>` or file a new linked ticket.
   - Likely duplicate (ambiguous): show a concise side-by-side behavioral comparison and ask the user whether to proceed.
   - Incomplete/failed/skipped/truncated search (`status != "complete"` or `truncated: true`): state clearly that Jira duplicate checking was not complete and advise verifying in Jira (never treat it as "no duplicate exists").
   - Also list missing or contradictory facts (`audit_warnings`, no build, unclear steps) and ask once for what only the user knows; never guess.
3. **Write** the ticket as the reference says, with the Write tool, to `${CLAUDE_PROJECT_DIR}/qa-out/bug-drafts/<short-name>.md`.
4. **Stage:** `qa-mem bug-stage '${CLAUDE_PROJECT_DIR}' '<that file>'`, with `--jira-project <KEY>` (when the config has no `jiraProject`), `--parent <KEY>`, `--link <KEY>` (default: the context's `link_ticket`), `--label <label>`, `--priority <name>` only when the user gave them, and for a run's bug `--run '<the context's run.run_dir>' --bug BUG-n` (its evidence files become the manual attachments, and its hash the memory bug), `--bug-hash <hash>` only for a memory match the user says it is, and `--allow-duplicate` only when the user overrides a confirmed duplicate.
5. **Review:** show the complete staged ticket word for word, the **Duplicate check** outcome verbatim (status, evaluated candidates/verdict, or incomplete-search warning), any gaps/contradictions, and **Manual attachments** as `references/jira-bug-ticket.md`'s Review and approval says, and ask: approve, revise or decline. Revise: back to step 3, and show it all again. Decline: discard it and stop.
6. **Approved:** `qa-mem bug-submit '${CLAUDE_PROJECT_DIR}' '<staged json>' --confirm-hash <approval_hash>`. Reply with the new key and its `url`, the link and memory outcomes, and the files to attach by hand.
