# fixture-impact-rules

A complex rule with a strict scope, for `tools/impact_baseline.py --fixture tests/fixture-impact-rules`: PROJ-4001's max green override depends on the role (operator 10-120, supervisor 10-180, viewer none) and the tenant's ADAPTIVE_TIMING flag, on two pages. The ticket puts the timing history page out of scope, though it imports from the changed file. The same file has an unrelated defect (walk time accepts -1): an out-of-scope finding, never a case.

## Runs (2026-12-05, 3 runs, `runs-tpi-{1,2,3}.json`)

1/1 location covered, 0 wrong routes, 0 cases on the excluded history page, 5/5 required cases (121, 181, 9, the
viewer, the flag off) in every run, the walk-time defect in `out_of_scope_findings` in every run, 0 lint and 0
report validation warnings. The flag-off match words were widened after run 1 ("without the flag"): its plan had the
case. The Java backend is a `change-not-read` gap (the walk reads no Java). Median tokens 1,100k.
