# A Jira bug ticket from a draft, a report or a description

Read by `/qa-sdet:qa-bug`. The ticket is for the developer who fixes the bug and the tester who verifies the fix: what happens, how to see it, what should happen instead. The user approves every word before anything reaches Jira.

## Accuracy

- Keep the source's facts and meaning. Never make up steps, builds, environments, logs, error text or requirements.
- Keep what was seen apart from what is suspected. A cause nobody confirmed is `Suspected:`, in Additional Findings.
- Evaluate `jira_duplicates` and memory `matches` against `references/jira.md`'s 4-way behavioral rubric **before** staging: stop before `bug-stage` on a confirmed open duplicate (unless the user explicitly overrides), pause for the user's choice on a regression of a resolved bug or a prior rejected closure, show a side-by-side comparison for an ambiguous likely duplicate, and never treat a `failed`, `partial`, `truncated` or `skipped` search as proof that no duplicate exists. Say every gap and contradiction (`audit_warnings`, a missing build, steps that don't reach the bug) before the review; ask once, don't guess.
- Leave out a section with nothing true to put in it. Say each detail once: not again across Summary, Steps, Actual and Expected.

## The ticket

The Markdown file starts with `# <summary>`: the defect and where it is, at most 255 characters (`Speed field accepts 131 on the zone form`). Then, in this order, each section that applies:

- `## Summary`: two or three sentences: what goes wrong, where, for whom.
- `## Preconditions`: role, data, flags, state needed first.
- `## Steps to Reproduce`: a numbered list, one action a step, the values typed.
- `## Actual Behavior` and `## Expected Behavior`: what is seen; what should be seen, and where that comes from (an AC, the ticket, a documented rule).
- `## Impact`: who it hurts and how much.
- `## Environment`: URL host, build, browser.
- `## Acceptance Criteria`: a bullet list of observable behaviour that proves the fix, with the edge cases and regressions worth checking. Never how to implement it.
- `## Additional Findings`: error messages, workarounds, a suspected cause.
- `## Priority and Severity`: a recommendation and the evidence for it.
- `## References`: Jira keys, requirement and doc links (`https://` only).

Plain Markdown only: headings, paragraphs, `**bold**`, `*italic*`, `` `code` ``, web links, bullet and numbered lists, fenced code, `---` and pipe tables. `qa-mem bug-stage` converts it to Jira's format.

## Attachments

Nothing is uploaded. A local path or a relative link never goes in the ticket: Jira can't open it, and `bug-stage` takes it out, leaving the file's name. List the files to attach by hand (`bug-stage`'s `manual_attachments`: a run's bug's evidence with `--run` and `--bug`) under **Manual attachments**, apart from the ticket: each path, what it shows, and a reminder to look at every image and video for secrets or customer data before attaching it. Never say a file is attached.

## Review and approval

1. Show the complete proposed ticket, word for word as `bug-stage` returns it (`summary`, the Jira project and fields, `description_md`), then **Duplicate check** verbatim (its status, evaluated candidates/verdict, or incomplete/failed/skipped warning — never omitting a degraded check), then any gaps and contradictions, then **Manual attachments**. Never a shortened preview.
2. Ask: **approve** this exact ticket, **revise** it, or **decline**.
3. Revise: change the Markdown file, run `bug-stage` again (a new `approval_hash`), and show the complete revised ticket again before asking again.
4. Decline: `qa-mem bug-stage '<project>' --discard '<staged.json>'` (unless the user wants it kept) and say nothing was sent to Jira.
5. Approval is the user saying yes to the ticket last shown. Silence, a question or a comment is not approval. Approval binds to that ticket's `approval_hash`: any change needs a new review.
6. Approved: `qa-mem bug-submit '<project>' '<staged.json>' --confirm-hash <approval_hash>`, as one plain command with nothing around it (the guard refuses any other form). The hash covers the ticket, the story it links and the memory bug it marks. Claude Code and Pi ask the user once more before it runs. Report the key and its link (`url`), the story link and memory outcomes, and the manual attachments still to add. A failure is reported as `bug-submit` gives it, and nothing is retried without the user; when it says the ticket may have been created (a timeout, an answer without a key, an earlier submit stopped while `acli` ran), the user checks Jira before anything else.
