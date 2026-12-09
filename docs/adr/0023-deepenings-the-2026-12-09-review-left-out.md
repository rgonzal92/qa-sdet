# Deepenings the 2026-12-09 review left out

Accepted 2026-12-09, in the architecture review of v0.100.0 and the grilling that followed it (26 questions in 3 rounds; #158, its slices #159–#166).

The review walked the plan gates and the run lifecycle, the results, reports and Jira code, and the hooks, entry points and Pi bridge. It proposed thirteen deeper modules. The seven it rated strongest were taken, and the grilling accepted every recommendation about them, so nothing was declined. The other six were seen and not picked. They are written down so that a later review does not present them as new; no reason is recorded, because none was given.

## Not picked

- **A Live check's identity, clock and validity behind one lifecycle interface.** Only its identity fix was taken (#159): a stored result whose route, check or expect differs from the plan's check reads as missing. The precheck mode's branches in `ops`, `audit`, `brief` and `plan_lint` stay as they are. Giving `run_folder.RunMode` answers for the precheck mode alone would be a seam with one adapter (ADR 0022 keeps one record per run mode).
- **A Jira search answer read once.** `jira.acli_run` stays the seam; its callers (`inbox`, `memory.bug_sync`, `jira_dups`) still validate and unwrap the raw answer themselves.
- **The AC id rule beside the plan's shape, and the attempt merge out of `results`.** `results.ac_key` stays where it is, and `plan_file` keeps its own spellings of the comparison.
- **The Stop hook's outcome as a return value.** `ingest_pending` still reports through `ingest.PARKED` and `ingest.LAST_SUMMARY`, and `cli` still reads a hook's input itself.
- **One owner of the call trace's line format per side.** `hooks/guard_log.py` and `hooks/posttooluse.py` both write it; `workspace`, `steps` and `ops` each read its keys.
- **One owner of the working-folder state inside the guard.** No slice touches `hooks/guard.py` or its `guard_*.py` modules (ADRs 0001–0003).

## Not walked

- The tracing and memory modules: `consumers`, `backend_trace`, `trace_memory`, `scan`, `codemap`.

## Consequences

- A rule each of these would have merged is still decided in more than one place. A change to one of them checks the other places it is decided.
