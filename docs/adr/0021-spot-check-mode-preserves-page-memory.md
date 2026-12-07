# Spot-check is a third run mode that preserves secondary-page memory

Accepted 2026-12-06 (`spot-check` run mode for component-only verification on secondary pages during an exploration).

When an exploration traces a target page's components to another page, checking that affected component on the secondary page must neither explore the rest of that secondary page nor make that whole page look freshly explored in memory. `spot-check` is therefore a third run mode alongside `ticket` and `explore`:
- Its brief loads the lighter `ticket-tips.md` (preserving the explorer's 37 KB first-read budget), omits the page card's open-ended sections (`CardOpts.open_ended`), caps `FROM CODE` to `TICKET_CAPS` focused on the target component, skips `probe map`, `probe keyboard` and whole-page browser conditions, and delivers only the scoped component cases and `## Impact focus` entries for that page.
- Its explorer runs only those scoped checks (plus component-local edge cases), may batch them with `qa-mem run-cases`, and stops immediately afterward; a component hidden by role, tenant or capability flags ends `BLOCKED` (`needs_setup`), not as a bug.
- When ingested, a `COMPLETED` spot-check stores bugs, facts, locators and observed endpoints on the secondary page, but deliberately does **not** update `pages.explored` or `pages.last_verified` and does **not** resolve existing `blind_spots` on that page.

The reason (decided during the 2026-12-06 `qa-explore` redesign): any `COMPLETED` run normally marks its page freshly verified and clears all unrepeated `blind_spots`, so a narrow one-component check on a secondary page would silently hide that page from `qa-mem gaps` and wipe real blockers. Making `spot-check` explicit in the brief, run marker, run file, hooks, ingest and report avoids overloading `explore --focus` (which still runs `probe map` and heuristic lists) or `ticket` mode (which implies Jira tickets, ACs and full-walk gating).

Amended 2026-12-07 (the 2026-12-06 qa-explore review, ADR 0022): `qa-mem dispatch` decides spot-check itself. An exploration's plan lists its target pages as `targets`; a route of it that is none of them runs as a spot-check unless `--mode` says otherwise, and a spot-check with no case on its route is refused. A coordinator that copied `--mode explore` onto a secondary page used to explore it whole.

## Considered Options

- Reusing `explore --focus '<component>'`: still runs `probe map`, injects the card's open-ended sections and full heuristics, omits `## Impact focus`, and stamps the secondary page as explored on completion.
- Reusing `ticket` mode with a `--no-gate` flag: muddles ticket-mode semantics (Jira tickets, ACs, verdicts) and still needs a run-file marker so `ingest` skips `explored` and `blind_spots` updates.
