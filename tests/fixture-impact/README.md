The agency-label fixture: a ticket whose change shows up in five places, used to measure how well `qa-plan` finds
affected locations (GitHub issue #1; #11 checks the finished workflow against it).

- `app/`: the source a plan traces (`--repo`). A frontend and backend for traffic-ui's agency pages. Keep anything
  that gives away the answers out of this folder.
- `ticket.json`: the Jira ticket PROJ-1234 as `acli jira workitem view --json` prints it, served by the run's acli stub.
- `expected-impact.json`: the answer key, written by hand. It lists the origin, the five affected locations (each
  with how a dependency trace reaches it), three pages that are not affected, three list routes where a regression
  case is acceptable, a discovery gap, and the required cases (counted on any page that shows the label). Keep it out of prompts.
- `baseline.json`, `baseline-plan.json`: the score of a live plan run on main before the impact-planning work, and its
  plan. `tools/impact_baseline.py` runs one (real tokens, capped); `tools/impact_score.py` scores any plan.json.

The served twin is `tests/fixture/agency/` (plain JS, same behaviour) with its API in `tests/fixture/serve.py`:
`?agency=` picks the agency, `?role=viewer` the read-only role.

## After the impact-planning work (v0.60.0, Sonnet, 2026-12-03)

`after-v0.60.0-{a,b}.json` and their plans: two runs of the finished workflow, against `baseline.json` (0b426f9).

| | baseline | run a | run b |
|---|---|---|---|
| Found / covered on own route | 5 / 3 | 5 / 5 | 4 / 4 (export excluded: "no router mounts exports.js") |
| One entry per location | 3 | 3 (badge and dropdown merged) | 3 |
| Wrong routes | 0 | 0 (3 ruled out with reasons) | 0 (3 ruled out with reasons) |
| Required cases | 4 / 4 | 3 / 4 (no default case) | 4 / 4 |
| Run-time import reported as a gap | no | yes | yes |
| Cost, wall time, turns | $0.48, 97 s, 44 | $0.60, 110 s, 45 | $0.57, 110 s, 34 |
| All tokens / output tokens | 694k / 15.0k | 1,055k (+52%) / 17.1k (+13%) | 891k (+28%) / 18.9k (+26%) |

Deterministic checks on run a's plan, with the saved walk: `qa-mem dispatch` passes it as written and refuses
it (exit 2, the entry named) once an uncovered affected location is planted; REPORT.md lists both unresolved spots as
discovery gaps, with Confidence Low (nothing has run).

Open then: the export (L5) was reached only by reading past the backend service its commit changed, and one run in
two dropped it; run a's total tokens were over the 30% bound.

## v0.61.0: the consumer finder crosses through the handlers a changed service reaches

`after-v0.61.0-{a,b}.json` and their plans. The consumer finder now climbs from `exportService.js` to `routes/exports.js` and
crosses its endpoint to `/agency/reports.html`.

| | baseline | run a | run b |
|---|---|---|---|
| Found / covered on own route | 5 / 3 | 5 / 5 | 5 / 5 |
| Wrong routes | 0 | 0 (the 3 lists mapped as regression checks) | 0 (the 3 lists ruled out with reasons) |
| Required cases | 4 / 4 | 4 / 4 (isolation and default checked on /agency/signals.html; the scorer wants them on settings, so it says 2 / 4) | 4 / 4 |
| Run-time import reported as a gap | no | yes | yes |
| Cost, wall time, turns | $0.48, 97 s, 44 | $0.58, 119 s (+23%), 48 | $0.49, 94 s (-3%), 44 |
| All tokens / output tokens | 694k / 15.0k | 988k (+42%) / 19.0k (+26%) | 717k (+3%) / 15.1k (+0%) |

Still open: one entry per page, not per component (the intersection badge and its dropdown share one entry in every
run); run a's total tokens are over the 30% bound while run b's are flat, a spread like the baseline's own runs
($0.48-$0.96 while the fixture was built), so the token bound needs more runs to judge.

## v0.62.0 against the baseline, by medians

`runs-v0.62.0-{1..4}.json` (one entry per component, the lint naming a merged one) and `runs-baseline-{1,2}.json`
(0b426f9 re-run), each with its plan; scored with the scorer that counts a required case on any page showing the label.

| | baseline (0b426f9, 3 runs) | v0.62.0 (4 runs) |
|---|---|---|
| Covered on own route | 3, 4, 2 of 5 | 5 of 5 in every run |
| One entry per location | 3 of 5 in every run | 5 of 5 in every run |
| Wrong routes | 0 | 0 |
| Required cases | 4 of 4 | 4 of 4 |
| Run-time import reported as a gap | 0 of 3 | 3 of 4 |
| Median cost | $0.48 | $0.66 (+37%) |
| Median wall time | 92 s | 136 s (+47%) |
| Median tokens, all / output | 694k / 13.8k | 1,165k (+68%) / 21.5k (+56%) |

The 30% bound is not met: complete, per-location coverage costs about $0.18 and 45 s more per plan on this fixture.

Decided 2026-12-03: the extra cost is accepted for complete coverage. The 30% bound is replaced by a regression guard:
a later run's median tokens stay at most 20% above v0.62.0's (1,165k on this fixture). Cost is investigated only if
real-app plans come out expensive.

## v0.69.0: reports for people (#12)

`runs-v0.69.0-1.json` and its plan: one live `qa-plan` after the report rework (#13-#17), Sonnet, 2026-12-04.

| | v0.62.0 (median of 4) | v0.69.0 run 1 |
|---|---|---|
| Found / covered on own route / own entry | 5 / 5 / 5 | 5 / 5 / 5 |
| Wrong routes | 0 | 0 |
| Required cases | 4 of 4 | 4 of 4 |
| Run-time import reported as a gap | 3 of 4 | yes |
| Ticket `overview` written, plain | (no field) | yes |
| Plain-words lint warnings (`overview`, `area`, `component`, `expected`, gap lines) | (no lint) | 0 |
| Cost, wall time, turns | $0.66, 136 s | $0.62, 136 s, 49 |
| All tokens / output tokens | 1,165k / 21.5k | 1,005k / 20.7k (within the 20% guard) |

The planner now names the dialog's field by its on-screen label ("Run list"), not the component, so L3's `match` words
gained `run list`; re-scoring every earlier plan with it changes none of their numbers.

REPORT.md before → after the rework, in lines: this fixture's v0.62.0 plan 311 → 180 (this run's plan: 195, with 10
entries), the PROJ-1 sample (one failed case, one bug) 174 → 65, the PROJ-2 sample (inconclusive) 157 → 56. The
plan-stage jira-comment.txt (new) is 8 lines.

## v0.79.2: a fresh baseline before the test-planning-intelligence work

`runs-v0.79.2-{1,2,3}.json` and their plans: three live `qa-plan` runs on 9d58f18, Sonnet, 2026-12-05, before any
planning code changed.

| | v0.62.0 (median of 4) | run 1 | run 2 | run 3 | v0.79.2 median |
|---|---|---|---|---|---|
| Covered on own route / own entry | 5 / 5 | 5 / 5 | 5 / 4 | 5 / 5 | 5 / 5 |
| Wrong routes | 0 | 0 | 0 | 0 | 0 |
| Required cases | 4 of 4 | 4 of 4 | 4 of 4 | 4 of 4 | 4 of 4 |
| Run-time import reported as a gap | 3 of 4 | no | yes | yes | 2 of 3 |
| Cost, wall time, turns | $0.66, 136 s | $0.65, 120 s, 44 | $0.71, 153 s, 47 | $0.92, 215 s, 62 | $0.71, 153 s, 47 |
| All tokens / output tokens | 1,165k / 21.5k | 1,111k / 18.9k | 1,211k / 26.5k | 1,600k / 37.5k | 1,211k (+4%) / 26.5k |

The median is within the 20% guard (1,398k); run 3 alone is over it, so the guard is judged on medians of 3 or more.

## test-planning-intelligence against v0.79.2 (2026-12-05, 3 runs, `runs-tpi-{1,2,3}.json`)

| | v0.79.2 median | run 1 | run 2 | run 3 | median |
|---|---|---|---|---|---|
| Covered / own entries | 5/5 / 5 | 5/5 / 5 | 5/5 / 5 | 5/5 / 4 | 5/5 / 5 |
| Wrong routes / required cases | 0 / 4 of 4 | 0 / 4 | 0 / 4 | 0 / 4 | 0 / 4 of 4 |
| Lint warnings / report validation warnings | | 0 / not read | 0 / 0 | 0 / 0 | 0 / 0 |
| All tokens / output tokens | 1,211k / 26.5k | 1,623k / 29.9k | 1,472k / 34.0k | 1,363k / 31.2k | 1,472k (+22%) / 31.2k |
| Cost / Read calls | | $0.84 / 24 | $0.85 / 28 | $0.80 / 24 | $0.84 / 24 |

Every quality bar holds; the token guard (median at most 1.2 x 1,165k = 1,398k) does not: 1,472k.

## Lint warnings fixed with Edit (2026-12-05, 3 runs, `runs-tpi-edit-{1,2,3}.json`)

The saved sessions of the six runs above showed where the tokens went: after the first plan.json write the plan
lint warned, the session tried to patch the file with a script the sandbox refuses (2 to 4 calls, each re-reading
85k to 105k tokens), then wrote the whole plan again: 450k to 590k tokens in all 3 runs above and in 2 of the 3
v0.79.2 runs. ticket-stages.md now says to fix the lint's warnings with Edit, never a script or a second Write.

| | v0.79.2 median | run 1 | run 2 | run 3 | median |
|---|---|---|---|---|---|
| Covered / own entries | 5/5 / 5 | 5/5 / 4 | 5/5 / 5 | 5/5 / 5 | 5/5 / 5 |
| Wrong routes / required cases | 0 / 4 of 4 | 0 / 4 | 0 / 4 | 0 / 4 | 0 / 4 of 4 |
| Lint warnings / report validation warnings | | 0 / 0 | 0 / 0 | 0 / 0 | 0 / 0 |
| plan.json writes / model calls | | 1 / 13 | 1 / 18 | 1 / 12 | 1 / 13 |
| All tokens / output tokens | 1,211k / 26.5k | 989k / 21.2k | 1,371k / 23.6k | 858k / 15.6k | 989k (-18%) / 21.2k |
| Cost | | $0.66 | $0.71 | $0.53 | $0.66 |

Every bar holds, the token guard (1,398k) too. No run wrote a script or the plan a second time; run 2 is higher
for a longer read of the source before its first write.

## After the review fixes (2026-12-05, 3 runs on 7855079, `runs-tpi2-{1,2,3}.json`)

planning.md since the runs above: a case's `impact_ids` name entries on its own route only.

| | v0.79.2 median | run 1 | run 2 | run 3 | median |
|---|---|---|---|---|---|
| Covered / own entries | 5/5 / 5 | 5/5 / 3 | 5/5 / 5 | 5/5 / 5 | 5/5 / 5 |
| Wrong routes / required cases | 0 / 4 of 4 | 0 / 4 | 0 / 4 | 0 / 4 | 0 / 4 of 4 |
| Lint warnings / report validation warnings | | 0 / 0 | 0 / 0 | 0 / 0 | 0 / 0 |
| Run-time import reported as a gap | 2 of 3 | yes | yes | no | 2 of 3 |
| plan.json writes / Edits | | 1 / 3 | 1 / 5 | 1 / 5 | 1 / 5 |
| All tokens / output tokens | 1,211k / 26.5k | 949k / 17.3k | 1,236k / 20.8k | 1,003k / 18.6k | 1,003k (-17%) / 18.6k |
| Cost | | $0.57 | $0.66 | $0.59 | $0.59 |

Every bar holds, the token guard (1,398k) too. No first write named a case off its entry's route (3 of 3 in both
sets of runs above). Every first write still had an entry whose `component` joins two or three (a dropdown, its
Save button and its example line), repaired with Edit.

The key's gap words now include the plain wording plans use ("loaded by name at run time"). Rescored, that row
reads 1 of 3 for each of the two sets above.

`runs-tpi3-{1,2,3}.json`: the same on c0d7c8a, a planning.md clause against that last warning ("a field and its
message or button too"). The warning stayed (3 of 3) and its repair split the entries instead of renaming them: 11
to 12 entries, own entries 4, 5 and 4, Edits 4, 13 and 10, tokens 1,065k, 1,149k and 1,370k (median 1,149k).
Reverted in 42bb6e7.
