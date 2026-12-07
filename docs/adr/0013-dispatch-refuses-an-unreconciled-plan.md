# Dispatch refuses a plan with an uncovered acceptance criterion or affected location

Accepted 2026-12-03; built in v0.60.0 (`qa-mem dispatch` refuses with each gap named).

`qa-mem dispatch` checks a ticket's plan before it starts an explorer. It refuses when any of these is true:
- an acceptance criterion has no case;
- an affected location in the impact map has no case run on its route and no exclusion reason;
- a route the consumer finder reached is neither an affected location nor ruled out with a reason;
- `approvals` is missing, `approvals.reviewed` is not `true`, or an approval item covering a given case of this dispatch is still `pending` (or `approved` while missing its `target` or declared required `parameters`).

The refusal lists each gap, and the coordinator fixes `plan.json`. An analysis has no cases and is never gated. A plan made before the finder existed is gated on its acceptance criteria and impact entries only; the missing finder output is reported as a discovery gap. The reason (decided by the maintainer, 2026-12-03): before this, the same gaps were notes in the report after the run, so a plan could test one page of five and still read as covered. A warning that arrives after the run has been paid for changes nothing, and asking the user each time would turn the check into a click-through. The cost is a refused dispatch whenever the plan is incomplete, which is the point.

Amended 2026-12-05 (structured run approvals): added the fourth refusal so a coordinator cannot silently skip preflight approval review on a ticket run (including legacy plans on their next run). Explicitly `declined` items never block dispatch—they are omitted from `MAY CHANGE:` / `APPROVED SCOPE:` and passed as `DECLINED APPROVALS:` so the user can decline a risky case and still run the rest. Explore runs remained ungated until the next amendment.

Amended 2026-12-06 (explore and spot-check approvals, ADR 0007): an `explore` or `spot-check` dispatch is gated on the plan's run approvals alone, once the plan has an `approvals` block: the fourth refusal, for the items that reach that page (by its given cases, else by `routes`, else every item naming neither). Such runs stay ungated on acceptance criteria and on the saved walk's reconciliation; an explore plan without `approvals` is ungated. Amended 2026-12-07 (the 2026-12-06 qa-explore review): `qa-mem rundir --init-explore` writes the block, reviewed with no items, so a new exploration is gated from its start (nothing to refuse until the run adds an item for a page, which refuses that page's dispatch until the user decides it); only an older explore plan has none.

Amended 2026-12-07 (edge-case audit F4, ADR 0007): the fourth refusal now also holds across runs without the coordinator's reset: `qa-mem` resets the plan's decisions at the end of each batch (`approvals.reset_run_approvals`), so the next run's first dispatch is refused until the user decides again.
