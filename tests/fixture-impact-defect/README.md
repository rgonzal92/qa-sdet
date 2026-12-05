# fixture-impact-defect

A Defect fix for `tools/impact_baseline.py --fixture tests/fixture-impact-defect`: PROJ-2001's description is one line and its repro and intended limit (0-130) sit in a Jira comment (`comments.json`). The commit raises the shared `MAX_SPEED` from 100 to 130 (`before/` holds the file before it). Two other pages use the same check (the zones list edits a speed in place: the comment's second trigger; the CSV import), a decoy page shares only the barrel, and the GraphQL resolver still refuses over 120: a client-vs-server mismatch the plan should raise, never an expected result. The routes use `useRoutes`, `lazy` and `Suspense`.

## Runs (2026-12-05, 3 runs each, scored with the current scorer)

| | `runs-tpi-{1,2,3}` | `runs-tpi2-{1,2,3}` (on 7855079) |
|---|---|---|
| Locations covered, each with its own entry | 2/2 | 2/2 |
| Wrong routes (the decoy) | 0 | 0 |
| Required cases (105, 130, 131) | 3/3 in every run | 3/3 in every run |
| The server's 120 raised | every run | every run |
| Cases taking the old 0-100 limit as their oracle | 0 | 0 |
| Lint / report validation warnings at the end | 0 / 0 | 0 / 0 |
| plan.json writes / Edits, per run | 2, 1, 2 / 8, 10, 7 | 1, 1, 1 / 1, 5, 4 |
| Median tokens / cost | 991k / $0.52 | 690k / $0.44 |

The consumer finder left no gap in any run. `runs-tpi2` ran after ticket-stages.md said to fix lint warnings with Edit
(def9553): the plan is never written a second time, and the median is 30% lower. Its first write still drew a lint
warning in every run: an entry whose `component` joins a field and its error message (3 of 3), and the server
check's one entry naming cases on the other two pages (2 of 3).

The scorer first named TC-1 and TC-4 as oracle violations in two `runs-tpi` plans. Each expects the old "0-100"
message to be gone, so the scorer now leaves out a buggy phrase in a clause that denies it.

`runs-tpi3-{1,2,3}`: the same on c0d7c8a, a planning.md clause against the first warning ("a field and its message
or button too"), reverted in 42bb6e7. Every bar held, median 679k, the warning in 3 of 3.
