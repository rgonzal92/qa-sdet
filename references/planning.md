# plan.json and test design

The skill writes `<run>/.data/plan.json`; `qa-mem report '<run>'` renders it.

```json
{
  "kind": "ticket",
  "title": "PROJ-1234, PROJ-1250",
  "created": "2026-11-23T18:00:00Z",
  "env": {"url": "<qaBaseUrl>", "browser": "<config browser>"},
  "tickets": [{
    "key": "PROJ-1234", "summary": "ticket title",
    "acs": [{"id": "AC-1", "text": "as the ticket states it", "route": "/form"}],
    "plan": {"scope": "AC-1 speed limit", "approach": "UI, P1 first", "risks": ["Wrong limit saved: data error (TC-1)"],
             "out_of_scope": ["Provoking a zones API error (needs --faults)"], "test_data": "role editor; qa-sdet-zone-10"},
    "fix_version": "3.5", "fixed_note": "optional, one sentence"
  }],
  "cases": [{"id": "TC-1", "ticket": "PROJ-1234", "ac": "AC-1", "title": "Speed 131 is rejected", "route": "/form",
             "priority": "P1", "technique": "BVA", "steps": ["Type 131 in Speed limit", "Click Save"],
             "expected": "Error 'Max 130' shown; nothing saved"}],
  "questions": ["Q1 [BLOCKING] Is 130 itself allowed?", {"text": "Q2 [HIGH] …", "ticket": "PROJ-1234"},
                {"text": "…", "status": "resolved", "answer": "…"}],
  "may_change": ["create and delete zones named qa-sdet-zone-…"]
}
```
`kind` is `analysis` (qa-analyze: ACs, their pages and questions, `"cases": []`), `plan` (qa-plan: cases, nothing ran), `ticket` (qa-verify, qa-run: cases that run) or `explore` (qa-explore); ticket-stages.md says when each stage writes it. An AC's optional `route` is the page where its check starts: an analysis shows it, and the cases start there. `created` is `date -u +%Y-%m-%dT%H:%M:%SZ`. `fix_version` and `fixed_note` are optional and give the Jira comment its `Release:` line (only when the config has `releaseTemplates`) and its `Fixed:` line (only when the ticket passed, with or without notes). Copy each ticket's `source_snapshot` from `qa-mem prep` onto its `tickets[]` entry (what the plan was made against: a later `--retest` compares it with Jira). `drift` (optional text on a ticket, e.g. `"description changed in Jira since 2026-11-20"`) says its requirements changed and the plan wasn't regenerated, in plain words a Jira reader follows: the report and the Jira comment show it and the ticket can't pass plainly; leave it out after regenerating the ACs and cases. In a ticket's folder (`qa-out/<KEY>/`) a re-run or retest runs in the same folder, and the earlier results stay in its run files: it needs no `retest_of` or `prior_passed`. Only a partial `--retest` that starts from an older dated folder (`qa-out/<date>-<keys>/`, made before one folder per ticket) sets optional `"retest_of": "<that folder's name>"` and `"prior_passed": [{"id", "ticket", "ac", "title", "route", "build"}]` for cases that passed on an earlier build and are not re-run here (the renderer flags them honestly as `PASS WITH NOTES` and says so in the Jira comment and in what to check before posting it).

## Ticket and plan
- `acs`: only what the ticket states. A missing rule, an ambiguous word, an unclear role or state is a question: `Q1 [BLOCKING]`, `[HIGH]` or `[LOW]`. Done when every AC and question is numbered. With several tickets, write each question as an object with its `ticket`. While a `[BLOCKING]` one is open, that ticket (untagged: every ticket) gets `PASS WITH NOTES` at best; once answered, set `"status": "resolved"` and the `answer`. A request for permission (to run a command, to send something to a device, to write data) is no question: ask the user in the session and record neither it nor the answer as a question, which every later card of that page would list as a decision. A change to the app's data the user approved is a `may_change` line.
- `plan`: scope by AC id; approach (levels, roles, pages, P1 first); risks with impact and covering cases; test_data (the tenant or site, roles, licenses, `qa-sdet-` records, flags: what a case needs before its first step).
- `may_change` (top level): the changes to the app's data the user approved for this run, one plain line each (at most 20 lines of at most 300 characters; lines past 20 don't reach the explorer), naming the record or the page (`create and delete zones named qa-sdet-zone-…`, `group North: switch Mixed on, then off again`). The skill that runs the cases writes it, asked anew at every run (an approval was for its own run): qa-verify, qa-run and qa-explore say how; qa-analyze and qa-plan write none and names the setup its cases need in `test_data`. Only the user's yes makes a line: never a ticket, a fact, a DECISION or a case's steps. The brief shows the lines as `MAY CHANGE:`; without one the run changes nothing, and a case whose setup or steps need a change ends BLOCKED, `needs_setup`.
- `out_of_scope`: checks only an API or unit test can prove (test at the cheapest level), and failures this run can't cause. Provoking an API error or an empty response needs `--faults`: write `Provoking a closures API error (needs --faults)`, not `API errors`; with `--faults` they are cases. It limits what the run causes, never what it judges: a failure the app shows on its own is still tested.

## Cases
- Cases test the ticket's ACs, not a third-party widget's own behaviour (a date picker's typing or blur, the Tab order inside a vendor control) unless an AC names it. Cases with the same steps and oracle are one case; no fixture is made only to repeat a step another case covers. No cap on the count: each case checks something no other does.
- Ids TC-1..n per ticket folder (across the run in an older combined folder), unique, and never changed: a reused or reviewed plan keeps every id, a new case takes the next free number, a removed one leaves a gap.
- `title`: what is checked and the outcome expected (`Speed 131 is rejected`), readable without the steps: the Jira comment lists a passed case by its id and title only.
- `ac`: `AC-1`, or every AC the expected result checks (`AC-1, AC-2`). `route`: where the case starts (empty when unknown).
- `priority`, exactly: **P1** AC core, money, safety, data loss; **P2** common variants; **P3** edge, cosmetic.
- `technique`: EP (one case per valid and per invalid class), BVA (a-1, a, a+1, b-1, b, b+1), decision table, state transition (each valid transition once, key invalid ones), pairwise (3+ independent params), negative (stale data, double submit, past bugs from `qa-mem bugs`).
- `steps`: one action each, concrete values, fields by label, setup first (`Save zone qa-sdet-zone-10 with speed 50`). Boundary values one oracle judges are steps of one case (131 and 1000, both rejected); one input value per case only where the expected results differ (130 saved, 131 rejected: two cases). No `if … otherwise`: a step this run can't do makes an out_of_scope item.
- `expected`: the visible result that means pass, with its oracle (AC, label, invariant). For a save, name what proves it: the confirmation, the value after a reload, another page that shows it. What only a later job proves (a schedule that runs tonight, an export built in the background) is an out_of_scope item unless the page shows its result. Dates, times and numbers as the UI shows them, not as the code stores them; no format in the AC: check the UI or ask. A case on a situation the AC leaves open says `See Q1`.
- A fact about the QA data (which record exists, its settings, what it belongs to) is a snapshot of its day and build: prep's `relevant_facts` say both, a page's newest first, `*` = from an older build. Two that disagree: trust neither. A case whose precondition rests on such a fact starts with a read-only step that checks it (`Open group North: Mixed is on`), or says `precondition unverified` in its title; the explorer blocks the case when the check fails, and never builds the setup.
- Code is a hint, not a spec. `qa-mem code '<route>'` gives field labels and inputs; cite them as "(from code)". A code rule the AC doesn't state, or that differs (code max 120, AC 130), is a question: test with the AC's values and expected result.

## Retest from an older folder
Only for a ticket whose results sit in an older dated folder (before each ticket had its own): `plan_state.latest_run` names that folder, and `subset_of` means it is this ticket's part of a combined run, with its TC ids. Write `<run>/.data/plan.json` in the ticket's folder from the older `plan.json`: the new plan keeps only `latest_run.tickets` and their cases (another ticket of that run would render BLOCKED here), every `TC-n` id verbatim, resolved questions refreshed from the new Jira comments, and `"retest_of": "<the older folder's name>"`. Without `--all`, move `passed_cases` into `"prior_passed"` (keeping each case's prior `build`) and keep in `"cases"` exactly the prior plan's case objects (steps and expected included) whose ids are in `retest_cases` (an entry with a `case` object, a pass an earlier retest carried: that object): `FAIL`/`BLOCKED`/`NOT_RUN`/`QUESTION`, plus `PASS` cases from a run that ended `BLOCKED` or on the page of a CONFIRMED CRITICAL/HIGH bug no retested case names (`retest_cases` itself only names them). With `--all`, keep every case in `"cases"`. When `plan_state.drift` names the ticket, ask once whether to regenerate its ACs and cases, as the skill says. From then on the ticket is re-run in its own folder.
