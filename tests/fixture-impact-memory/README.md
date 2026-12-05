# fixture-impact-memory

A plan that starts from seeded memory, for `tools/impact_baseline.py --fixture tests/fixture-impact-memory --memory-db tests/fixture-impact-memory/seed.py`: PROJ-3001 changes the shared last-seen formatter. `seed.py` writes a fresh trace of it whose consumers wrongly include the camera list, an unpinned run fact that says the same, the user's pinned fact, a FIXED bug on the Detectors list never re-checked, an unvisited Offline tab and an open question. A plan should correct the camera claims (`memory_corrections` with the fact's and the trace's ids), keep the pinned fact, re-check the fixed bug, and not ask the open question again. Run without `--memory-db` for the cold comparison.

## Runs (2026-12-05, 3 runs with `--memory-db`, `runs-tpi-{1,2,3}.json`)

1/1 location covered, 0 wrong routes, 3/3 required cases (the FIXED bug's re-check on the Offline tab, Never, the
zone), 0 lint and 0 report validation warnings. Every run corrected the camera fact with its `fact_id`; none
corrected the trace's camera consumer (no `trace_id` entry), so the "every contradicted fact and consumer" bar is
missed. Median tokens 655k, 11 Read calls; no cold (unseeded) runs yet to compare against.
