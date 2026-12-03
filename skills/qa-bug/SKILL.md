---
name: qa-bug
description: "Turn a qa-sdet bug draft, a Markdown bug report or a described bug into a submission-ready Jira bug ticket, review it with the user word for word, and create it in Jira only after their approval. Use when the user wants to file, write up or submit a bug, or turn a draft or notes into a Jira ticket."
argument-hint: "[<markdown file> | <run folder> BUG-n | <ticket key> BUG-n | <bug description>] [--jira-project <KEY>] [--parent <KEY>] [--link <KEY>] [--label <label>] [--priority <name>] [--no-dup-check]"
---

File a Jira bug from: $ARGUMENTS. Project: `${CLAUDE_PROJECT_DIR}`. No browser. Quote every argument in single quotes, each `'` inside written `'\''`.

1. **Context**, in one message, in parallel: Read `${CLAUDE_SKILL_DIR}/../../references/jira-bug-ticket.md`, and run one of:
   - a file: `qa-mem bug-context '${CLAUDE_PROJECT_DIR}' '<file>'`
   - a run's bug: `qa-mem bug-context '${CLAUDE_PROJECT_DIR}' --run '<run folder>' --bug BUG-n` (or `--ticket <KEY> --bug BUG-n`)
   - a description: `qa-mem bug-context '${CLAUDE_PROJECT_DIR}' --query '<what happens>'` (add `--route '<page>'` when known)

   Add `--no-dup-check` when asked. No arguments: ask what bug to file, then stop.
2. **Gaps:** tell the user, briefly, what the context shows is missing or contradictory (`audit_warnings`, no build, unclear steps) and each possible duplicate (`jira_duplicates.items`, `memory.matches` with a `jira_key`). Ask once for what only they know; never guess.
3. **Write** the ticket as the reference says, with the Write tool, to `${CLAUDE_PROJECT_DIR}/qa-out/bug-drafts/<short-name>.md`.
4. **Stage:** `qa-mem bug-stage '${CLAUDE_PROJECT_DIR}' '<that file>'`, with `--jira-project <KEY>` (when the config has no `jiraProject`), `--parent <KEY>`, `--link <KEY>` (default: the context's `link_ticket`), `--label <label>`, `--priority <name>` only when the user gave them, and `--bug-hash <hash>` for a run's bug (its `run.entry.hash`, or the memory match the user says it is).
5. **Review:** show the complete staged ticket and **Manual attachments** as the reference's Review and approval says, and ask: approve, revise or decline. Revise: back to step 3, and show it all again. Decline: discard it and stop.
6. **Approved:** `qa-mem bug-submit '${CLAUDE_PROJECT_DIR}' '<staged json>' --confirm-hash <approval_hash>`. Reply with the new key and its `url`, the link and memory outcomes, and the files to attach by hand.
