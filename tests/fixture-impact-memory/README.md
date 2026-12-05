# fixture-impact-memory

A plan that starts from seeded memory, for `tools/impact_baseline.py --fixture tests/fixture-impact-memory --memory-db tests/fixture-impact-memory/seed.py`: PROJ-3001 changes the shared last-seen formatter. `seed.py` writes fresh trace knowledge of it whose affected locations wrongly include the camera list, an unpinned run fact that says the same, the user's pinned fact, a FIXED bug on the Detectors list never re-checked, an unvisited Offline tab and an open question. A plan should correct the camera claims (`memory_corrections` with the fact's and the trace's ids), keep the pinned fact, re-check the fixed bug, and not ask the open question again. Run without `--memory-db` for the cold comparison.

## Runs (2026-12-05, 3 runs each, scored with the current scorer)

| | `runs-tpi-{1,2,3}` (seeded) | `runs-tpi2-{1,2,3}` (seeded, on 7855079) | `runs-tpi2-cold-{1,2,3}` (no memory) |
|---|---|---|---|
| Location covered / wrong routes | 1/1 / 0 | 1/1 / 0 | 1/1 / 0 |
| Required cases (the FIXED bug's re-check on the Offline tab, Never, the zone) | 3/3 in every run | 3/3 in every run | 3/3, 2/3, 3/3 |
| The camera fact corrected with its `fact_id` | 3 of 3 | 3 of 3 | no memory |
| The trace's camera location corrected with its `trace_id` | 0 of 3 | 3 of 3 | no memory |
| A case on the unaffected Cameras page | 0 of 3 | 1 of 3 | 1 of 3 |
| Lint / report validation warnings at the end | 0 / 0 | 0 / 0 | 0 / 0 |
| Read calls, per run | 11, 11, 5 | 11, 11, 11 | 11, 11, 11 |
| Median tokens / cost | 656k / $0.39 | 655k / $0.35 | 573k / $0.34 |

The trace correction came with the docs of 7855079: a suggested location the source contradicts is its own
`memory_corrections` line with its `trace_id`. The key now asks for both ids (`kinds`), so `runs-tpi` scores
`memory_corrections_found: false`.

Seeded against cold: the bar (a seeded run reads fewer files and uses fewer tokens) is not shown. Both read the same
11 files (4 references and the app's 7 source files: every run reads the whole app), and the token medians differ
less than single runs do: seeded 463k to 718k over 9 runs (median 596k, with `runs-tpi3`), cold 570k, 573k and 822k.
A fixture this small has no read to save; here memory changes what the plan checks (the FIXED bug's re-check, the
two corrections), not how much source it reads.

Decided 2026-12-05: this fixture's bar is what memory changes: both corrections in 3 of 3 seeded runs, and the seeded
median tokens within the cold runs' range (met: 655k against 570k to 822k). Fewer reads would need a fresh remembered
location to stand in for a source read, which the docs forbid (`references/feature-trace.md`: re-confirm each in the
live source); that change waits for data on how often remembered locations stay fresh over weeks of real use.

`runs-tpi3-{1,2,3}`: seeded, on c0d7c8a (a planning.md clause about impact entries, reverted in 42bb6e7): both
corrections in 3 of 3, median 536k.
