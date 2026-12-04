# The consumer finder, not memory or a second agent, cross-checks a dependency trace

Accepted 2026-12-03, not yet built: this records the decision ahead of the code.

A plan's dependency trace is written by the coordinator, reading the source. What checks it is `qa-mem`'s consumer finder:
- It is read-only and uses the standard library only.
- It starts from the ticket's commits and the files the coordinator names, and walks frontend importers up to route files. It crosses between backend and frontend only through an endpoint: one the code map has matched, or a frontend string that names its whole path (a call's first argument with its method, or any other string holding the full path).
- It prints every route it reaches, and every import it could not resolve.

Each reached route must become an affected location or be ruled out with a reason (ADR 0013). Each unresolved import is a discovery gap, and an open gap keeps the report's confidence at Medium or below. Memory (`trace_knowledge`, the code map) only suggests where to look; it is never evidence. The reason (decided by the maintainer, 2026-12-03): a trace made by grep misses consumers that never name the changed word, such as a shared component or a formatter. A second agent tracing the same ticket would roughly double the trace's token cost on a capped work laptop, and it would miss things in the same way. A walk over the source code catches what text search cannot, gives the same answer every time, and costs no tokens. Backend-internal call chains stay with the coordinator's own reading until the finder learns them.
