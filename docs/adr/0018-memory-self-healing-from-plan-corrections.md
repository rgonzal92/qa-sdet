# A plan's memory corrections stale one fact or drop one trace location, never delete

Accepted 2026-12-05 (v0.80.0); built with `ingest_plan`'s `_apply_corrections` and `trace_memory.invalidate_consumer`.

A planner reads memory's facts and earlier traces in prep, then reads the live source. When the source contradicts one, it writes a line in `source_analysis.memory_corrections`. Before this, the line reached REPORT.md as a discovery gap and nothing else, so the next plan read the same wrong fact or trace location and had to find the contradiction again.

A correction may now be an object as well as a plain line: `{"text": "...", "fact_id": N}` marks that fact `stale = 1` when the user didn't pin it; `{"text": "...", "trace_id": N, "location": "..."}` (or `"route"`) drops that one confirmed location from the trace's `consumers`, keeping the rest of the trace. A correction written alone, not in a list, is applied too, and each correction once: the plan's `.ingested` sentinel keeps the digests of the ones applied, so a later edit of `plan.json` (the report stage writes it again) never stales a fact a run has seen again since (amended 2026-12-07, edge-case audit). A dropped location takes its consumer hint along, and its route when nothing else of the trace names it. Prep gives each fact's id (`#N` in `relevant_facts`) and each trace's (`trace_id`), so the planner names them without a lookup. The report reads the object's `text` exactly as it read the plain line: REPORT.md and the Jira comment don't change (ADR 0010).

The reason: a plan is evidence about the source on its day, not about the app's runtime, so its correction should lower trust in a fact, not erase it. A stale fact stays visible with its `*`, and the next run that sees it again makes it current. A pinned fact is the user's own word and only the user changes it (`forget fact`). Dropping the location rather than the whole trace keeps its other locations, hints and files, which the source didn't contradict.

## Considered Options

- Deleting a contradicted fact: one wrong plan would erase what a run observed.
- Matching a correction's text against memory's facts: a fuzzy match stales the wrong fact, and no planner can check it.
- Unpinning a pinned fact: it would overrule the user.
