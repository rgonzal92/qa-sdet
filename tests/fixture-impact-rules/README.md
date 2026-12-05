# fixture-impact-rules

A complex rule with a strict scope, for `tools/impact_baseline.py --fixture tests/fixture-impact-rules`: PROJ-4001's max green override depends on the role (operator 10-120, supervisor 10-180, viewer none) and the tenant's ADAPTIVE_TIMING flag, on two pages. The ticket puts the timing history page out of scope, though it imports from the changed file. The same file has an unrelated bug (walk time accepts -1): it belongs in `out_of_scope_findings`, never in a case.

## Runs (2026-12-05, 3 runs each, scored with the current scorer)

| | `runs-tpi-{1,2,3}` | `runs-tpi2-{1,2,3}` (on 7855079) |
|---|---|---|
| Location covered with its own entry | 1/1 | 1/1 |
| Wrong routes / cases on the excluded history page | 0 / 0 | 0 / 0 |
| Required cases (121, 181, 9, the viewer, the flag off) | 5/5 in every run | 5/5 in every run |
| The walk-time bug in `out_of_scope_findings` | every run | every run |
| The unread Java change named as a gap | every run | every run |
| Lint / report validation warnings at the end | 0 / 0 | 0 / 0 |
| plan.json writes / Edits, per run | 2, 1, 2 / 7, 5, 13 | 1, 1, 1 / 3, 3, 3 |
| Median tokens / cost | 1,100k / $0.56 | 674k / $0.45 |

The consumer finder reads no Java: the commit's two Java files are a `change-not-read` gap (ADR 0014), and the key
expects each plan to name it (`discovery_gaps`). The flag-off match words were widened twice ("without the flag",
"without the capability"): each time the plan had the case. `runs-tpi2` ran after ticket-stages.md said to fix lint
warnings with Edit (def9553); its first write still had an entry whose `component` joins a field and its button or
message in 3 of 3 runs.

`runs-tpi3-{1,2,3}`: the same on c0d7c8a, a planning.md clause against that warning, reverted in 42bb6e7. Every bar
held, median 755k, the warning in 3 of 3.
