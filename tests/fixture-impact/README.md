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
