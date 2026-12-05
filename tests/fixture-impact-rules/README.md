# fixture-impact-rules

A complex rule with a strict scope, for `tools/impact_baseline.py --fixture tests/fixture-impact-rules`: PROJ-4001's max green override depends on the role (operator 10-120, supervisor 10-180, viewer none) and the tenant's ADAPTIVE_TIMING flag, on two pages. The ticket puts the timing history page out of scope, though it imports from the changed file. The same file has an unrelated defect (walk time accepts -1): an out-of-scope finding, never a case.
