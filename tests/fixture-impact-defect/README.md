# fixture-impact-defect

A Defect fix for `tools/impact_baseline.py --fixture tests/fixture-impact-defect`: PROJ-2001's description is one line and its repro and intended limit (0-130) sit in a Jira comment (`comments.json`). The commit raises the shared `MAX_SPEED` from 100 to 130 (`before/` holds the file before it). Two other pages use the same check (the zones list edits a speed in place: the comment's second trigger; the CSV import), a decoy page shares only the barrel, and the GraphQL resolver still refuses over 120: a client-vs-server mismatch the plan should raise, never an expected result. The routes use `useRoutes`, `lazy` and `Suspense`.

## Runs (2026-12-05, 3 runs, `runs-tpi-{1,2,3}.json`)

2/2 locations covered with own entries, 0 wrong routes (the decoy never entered), 3/3 required cases (105, 130,
131) in every run, the server's 120 raised in every run, 0 lint and 0 report validation warnings, no
`route-component` gap. `oracle_violations` named TC-1/TC-4 (run 2) and TC-1 (run 3): read by hand, each expects the
old "0-100" message to be gone, so no case takes the buggy limit as its oracle. Median tokens 991k, cost about $0.52.
