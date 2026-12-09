# fixture-impact-setup

A precondition set on another page, for `tools/impact_baseline.py --fixture tests/fixture-impact-setup`: PROJ-5001 lets an operator clear a program on a device's Programs page (cycle length 0, shown as Not set). Two other pages pick a program by its number and name neither the Programs page nor each other in the frontend: the Commands dialog sends Run program with a number, and the daily schedule lists the program each entry switches to. The link is on the server alone: the command validator refuses a program with no cycle length, and the schedule service joins each entry with its program's cycle length.

The consumer finder reaches only the Programs page from the ticket's commit (the other change is C#, a `change-not-read` gap), so the two affected locations come from the planner's own reading (feature-trace.md, "Preconditions set on another page": who else picks the record, what must be filled in) or from `qa-mem consumers --down` on the changed page, whose `related_pages` names both: the pages that call a server file using the program repository the changed page writes. The device log is not affected.

## Runs (2026-12-09, sonnet, 1 run each: too few to compare)

| | on 0d00fd80 | the first guidance, uncommitted | with `related_pages`, uncommitted |
|---|---|---|---|
| Locations covered with their own entry | 2/2 | 2/2 | 2/2 |
| Required cases (Not set, 256, running a cleared program) | 3/3 | 3/3 | 3/3 |
| The unread C# change named as a gap | yes | yes | yes |
| Lint / report validation warnings at the end | 0 / 0 | 0 / 0 | 0 / 0 |
| `source_analysis.preconditions` | none | on the dialog's route | on the Programs page's route |
| A component profile for Run program | none | yes | yes |
| Cases with a `live_checks` entry (of 7) | 1 (the schedule's) | 3, the dialog's on its own route | 4, the dialog's two on the Programs page's route |
| Cost / time | $0.49 / 90 s | $0.54 / 109 s | $0.51 / 90 s |

The score does not tell the three apart: the app has 14 source files, few enough to read whole, and every run found both pages. What differed is what the plan writes down for the run: the precondition and the page it belongs to, the component profile, and the state read on the setting page before approvals are asked. The run files were not kept. The first two runs came before the schedule had its own endpoint.

Two `/qa-sdet:qa-plan --trace` sessions asked how Run program works and what must be set up first (40 s each, $0.21 and $0.22). Both named the Programs page as the setup page from the source alone. The first kept nothing: `qa-mem trace-save` could not place the files as it named them (fixed since: an absolute path, a repo's folder name and a `path` key are placed, and the refusal says how to name a file). The second kept the trace with a `precondition` hint on the dialog's page and a `consumer` hint on the Programs page; `qa-mem trace-context --query '/devices/:id/programs'` and `qa-mem traces '/devices/:id/schedule'` both returned it. It also tried one shell loop to read the files, which the session refused: a permission prompt in real use, and now a line of feature-trace.md.
