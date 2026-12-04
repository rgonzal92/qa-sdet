# Dispatch refuses a plan with an uncovered acceptance criterion or affected location

Accepted 2026-12-03; built in v0.60.0 (`qa-mem dispatch` refuses with each gap named).

`qa-mem dispatch` checks a ticket's plan before it starts an explorer. It refuses when any of these is true:
- an acceptance criterion has no case;
- an affected location in the impact map has no case run on its route and no exclusion reason;
- a route the consumer finder reached is neither an affected location nor ruled out with a reason.

The refusal lists each gap, and the coordinator fixes `plan.json`. An analysis has no cases and is never gated. A plan made before the finder existed is gated on its acceptance criteria and impact entries only; the missing finder output is reported as a discovery gap. The reason (decided by the maintainer, 2026-12-03): before this, the same gaps were notes in the report after the run, so a plan could test one page of five and still read as covered. A warning that arrives after the run has been paid for changes nothing, and asking the user each time would turn the check into a click-through. The cost is a refused dispatch whenever the plan is incomplete, which is the point.
