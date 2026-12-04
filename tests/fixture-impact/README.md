The agency-label fixture: a ticket whose change shows up in five places, used to measure how well `qa-plan` finds
affected locations (GitHub issue #1; #11 checks the finished workflow against it).

- `app/`: the source a plan traces (`--repo`). A frontend and backend for traffic-ui's agency pages. Keep anything
  that gives away the answers out of this folder.
- `ticket.json`: the Jira ticket PROJ-1234 as `acli jira workitem view --json` prints it, served by the run's acli stub.
- `expected-impact.json`: the answer key, written by hand. It lists the origin, the five affected locations (each
  with how a trace reaches it), a page that is not affected, a discovery gap, and the cases the plan needs on the
  origin page. Keep it out of prompts.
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

Deterministic checks on run a's plan, with the finder's saved output: `qa-mem dispatch` passes it as written and refuses
it (exit 2, the entry named) once an uncovered affected location is planted; REPORT.md lists both unresolved spots as
discovery gaps, with Confidence Low (nothing has run).

Open: the export (L5) is reached only by reading past the backend service its commit changed, a chain the finder does
not follow (ADR 0014), so one run in two drops it; this fixture's backend has no server file that mounts its routes,
which made that argument look sound. Run a's total tokens are over the 30% bound; wall time is within it.
