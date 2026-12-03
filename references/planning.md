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
             "priority": "P1", "technique": "BVA", "category": "boundary", "impact_ids": ["IMP-1"],
             "steps": ["Type 131 in Speed limit", "Click Save"], "expected": "Error 'Max 130' shown; nothing saved"}],
  "impact_map": [{"id": "IMP-1", "area": "Zone list", "route": "/zones", "layer": "ui", "dependency_kind": "downstream",
                  "relationship": "Lists the limit the form saves", "risk": "High", "evidence": "Source-verified",
                  "covering_cases": ["TC-1"]}],
  "questions": ["Q1 [BLOCKING] Is 130 itself allowed?", {"text": "Q2 [HIGH] …", "ticket": "PROJ-1234"},
                {"text": "…", "status": "resolved", "answer": "…"}],
  "may_change": ["create and delete zones named qa-sdet-zone-…"]
}
```
`kind` is `analysis` (`qa-plan --analyze-only`: ACs, their pages, questions and the impact map, `"cases": []`), `plan` (qa-plan: cases, nothing ran), `ticket` (qa-verify, qa-run: cases that run) or `explore` (qa-explore); ticket-stages.md says when each stage writes it. An AC's optional `route` is the page where its check starts: an analysis shows it, and the cases start there. `created` is `date -u +%Y-%m-%dT%H:%M:%SZ`. `fix_version` and `fixed_note` are optional and give the Jira comment the release names after its build (only when the config has `releaseTemplates`) and its `Fixed` note (only when the ticket passed, with or without notes). Copy each ticket's `source_snapshot` from `qa-mem prep` onto its `tickets[]` entry (what the plan was made against: a later `--retest` compares it with Jira). `drift` (optional text on a ticket, e.g. `"description changed in Jira since 2026-11-20"`) says its requirements changed and the plan wasn't regenerated, in plain words a Jira reader follows: the report and the Jira comment show it and the ticket can't pass plainly; leave it out after regenerating the ACs and cases. In a ticket's folder (`qa-out/<KEY>-<slug>/`) a re-run or retest runs in the same folder, and the earlier results stay in its run files; a pass not re-run on the new build reads as `PASS WITH NOTES`. No run retests from another folder: a ticket tested only in an older dated folder is planned anew in its own.

## Ticket and plan
- `acs`: only what the ticket states. A missing rule, an ambiguous word, an unclear role or state is a question: `Q1 [BLOCKING]`, `[HIGH]` or `[LOW]`. Done when every AC and question is numbered. With several tickets, write each question as an object with its `ticket`. While a `[BLOCKING]` one is open, that ticket (untagged: every ticket) gets `PASS WITH NOTES` at best; once answered, set `"status": "resolved"` and the `answer`. A request for permission (to run a command, to send something to a device, to write data) is no question: ask the user in the session and record neither it nor the answer as a question, which every later card of that page would list as a decision. A change to the app's data the user approved is a `may_change` line.
- `plan`: scope by AC id; approach (levels, roles, pages, P1 first); risks with impact and covering cases; test_data (the tenant or site, roles, licenses, `qa-sdet-` records, flags: what a case needs before its first step).
- `may_change` (top level): the changes to the app's data the user approved for this run, one plain line each (at most 20 lines of at most 300 characters; lines past 20 don't reach the explorer), naming the record or the page (`create and delete zones named qa-sdet-zone-…`, `group North: switch Mixed on, then off again`). The skill that runs the cases writes it, asked anew at every run (an approval was for its own run): qa-verify, qa-run and qa-explore say how; qa-plan writes none and names the setup its cases need in `test_data`. Only the user's yes makes a line: never a ticket, a fact, a DECISION or a case's steps. The brief shows the lines as `MAY CHANGE:`; without one the run changes nothing, and a case whose setup or steps need a change ends BLOCKED, `needs_setup`.
- `out_of_scope`: checks only an API or unit test can prove (test at the cheapest level), and failures this run can't cause. Provoking an API error or an empty response needs `--faults`: write `Provoking a closures API error (needs --faults)`, not `API errors`; with `--faults` they are cases. It limits what the run causes, never what it judges: a failure the app shows on its own is still tested.

## Cases
- Cases test the ticket's ACs, not a third-party widget's own behaviour (a date picker's typing or blur, the Tab order inside a vendor control) unless an AC names it. Cases with the same steps and oracle are one case; no fixture is made only to repeat a step another case covers. No cap on the count: each case checks something no other does.
- Ids TC-1..n per ticket folder (across the run in an older combined folder), unique, and never changed: a reused or reviewed plan keeps every id, a new case takes the next free number, a removed one leaves a gap.
- `title`: what is checked and the outcome expected (`Speed 131 is rejected`), readable without the steps: the Jira comment lists each case by its id and title, then what it saw (and for a failure its `expected`), so a short title that says the check makes a result a Jira reader follows.
- `ac`: `AC-1`, or every AC the expected result checks (`AC-1, AC-2`). `route`: where the case starts (empty when unknown).
- `priority`, exactly: **P1** AC core, money, safety, data loss; **P2** common variants; **P3** edge, cosmetic.
- `technique`: EP (one case per valid and per invalid class), BVA (a-1, a, a+1, b-1, b, b+1), decision table, state transition (each valid transition once, key invalid ones), pairwise (3+ independent params), negative (stale data, double submit, past bugs from `qa-mem bugs`).
- `steps`: one action each, as a person does it (`Type 131 in Speed limit`, `Press Tab`, `Press Escape`, `Hover Help`, `Drag Card 1 to Done`, `Scroll the list`), concrete values, fields by label, setup first and marked as setup (`Setup: save zone qa-sdet-zone-10 with speed 50`): setup may take the quick way, the steps the expected result judges may not. Boundary values one oracle judges are steps of one case (131 and 1000, both rejected); one input value per case only where the expected results differ (130 saved, 131 rejected: two cases). No `if … otherwise`: a step this run can't do makes an out_of_scope item.
- `expected`: the visible result that means pass, with its oracle (AC, label, invariant). For a save, name what proves it: the confirmation, the value after a reload, another page that shows it. What only a later job proves (a schedule that runs tonight, an export built in the background) is an out_of_scope item unless the page shows its result. Dates, times and numbers as the UI shows them, not as the code stores them; no format in the AC: check the UI or ask. A case on a situation the AC leaves open says `See Q1`.
- A fact about the QA data (which record exists, its settings, what it belongs to) is a snapshot of its day and build: prep's `relevant_facts` say both, a page's newest first, `*` = from an older build. Two that disagree: trust neither. A case whose precondition rests on such a fact starts with a read-only step that checks it (`Open group North: Mixed is on`), or says `precondition unverified` in its title; the explorer blocks the case when the check fails, and never builds the setup.
- Code is a hint, not a spec. `qa-mem code '<route>'` gives field labels and inputs; cite them as "(from code)". A code rule the AC doesn't state, or that differs (code max 120, AC 130), is a question: test with the AC's values and expected result.

## Impact map
Written by qa-plan from its dependency trace (feature-trace.md, "Transitive dependency and impact tracing"); optional, and a plan without one renders and runs as before.
- `impact_map`: each area the change can affect beyond the ticket's own page, once: `id` (`IMP-1..n`, unique), `area` (page, component, service, endpoint, workflow or data consumer), `route` (when a browser reaches it), `layer` (`ui`, `api`, `data`, `state`, `permissions`, `config`, `integration` or `workflow`), `dependency_kind` (`direct`, `indirect`, `upstream`, `downstream`, `transitive` or `circular`), `relationship` (the chain that makes it impacted, one line), `risk` (`High`, `Medium`, `Low`), `evidence` (`Intended`, `Source-verified` or `Runtime-verified`), `covering_cases` (its `TC-*` ids) and `exclusion_reason`.
- Every entry of a `plan` or `ticket` has covering cases or a non-empty `exclusion_reason` that says why it is not tested here (`needs production data`, `no route reaches it`): the lint and REPORT.md flag one with neither. An `analysis` has no cases yet: `covering_cases` stays `[]`.
- On a case, optional `impact_ids` (the entries it covers), `category` (`positive`, `negative`, `boundary`, `permission`, `state-transition`, `error-handling`, `data-consistency` or `regression`) and `prerequisites` (the setup, data or state it needs, a text or a list). Cover the categories that apply to each high-risk entry, highest risk first; one case may cover several entries, and two cases with the same steps and oracle are one.
- `source_analysis` (below) may add `circular_dependencies`, `inaccessible_areas`, `uncertain_areas` (lists of plain lines) and `memory_verified` (whether memory and the code map matched the live source, and what was corrected).
- REPORT.md's Regression Impact Assessment shows each entry first with its coverage from its cases' results: Verified, Failed, Blocked, Excluded (with its reason), Uncovered, or Not Verified before a run; a dispatched explorer's brief lists the entries on its page or named by its cases' `impact_ids` (Impact focus).

## A plan from a description
With no Jira key, `qa-mem prep '<project>' --query '<the description>'` gives the same bundle without Jira (no `tickets`, `plan_state` or `plan_skeleton`), and `qa-mem rundir '<project>' --label '<2-4 word slug>' --prefix plan-` makes the folder; the plan has one ticket entry with key `FEATURE`. `--repo '<dir>'` (repeatable, on either call shape) adds a source folder to prep's `source` block.

## Optional report fields
REPORT.md renders these when present and leaves out what they would fill when absent; none is ever needed, and none changes a verdict.
- On a case, `expected_source`: where its expected result comes from when it is no AC (`Design doc v3, section 2`). Without it the report says the case's ACs, else `Unconfirmed assumption (open question)` for `See Q1` or a QUESTION result, `Source code (unconfirmed as requirement)` for "(from code)", `Defensive invariant / past defect history` for `technique` negative, else `Test plan / general QA heuristic`.
- On a question object, `assumption`: what the tests take as true until it is answered; `resolution_impact`, with the `answer` of a resolved one: what the answer changed (`TC-3 now expects an error`). Questions for the Team shows both.
- At the top level: `objective` (one sentence, else the report writes one); `source_analysis` only when the source was read: `{"revision": "<branch or sha>", "summary": "…", "components": [{"component", "location", "responsibility", "observations"}], "execution_flow": "…" or ["…"], "observations": ["…" or {"status": "confirmed" | "hypothesis", "text": "…"}]}` (Source Code Analysis is never made up from the code map); `regression_impact`: `[{"area", "reason", "risk", "coverage_status": "verified" | "not verified" | "blocked"}]`; `automation_opportunities`: `[{"test_case", "layer": "Unit" | "API / Integration" | "End-to-End", "priority", "rationale"}]` (`[]` says there are none; without it the report picks a layer for each P1 case and each confirmed bug's case).
- In `env`, beside `url` and `browser`: `role`, `test_data`, `feature_flags`, `dependencies` and `initial_state` fill Preconditions and Test Configuration (scrubbed of secrets; an empty one is left out).
