# Deepenings the 2026-12-06 qa-explore review declined

Accepted 2026-12-07, in the architecture review of `qa-explore` after v0.84.0 and the grilling that followed it (17 questions, every recommendation accepted).

The review proposed deeper modules for the exploration code: one record per run mode, an exploration's target pages and saved walks as plan data, one form of run approval for explorations, one answer to what a run still owes, and a page card that takes its scope. The grilling accepted all five, and narrowed some of them. The parts it declined are written down, each with its reason, so that a later review does not suggest them again.

## Declined

- **The card's open sections as data.** The stop check reads which open sections a brief listed (`brief_format.open_sections`) from the brief file, in a later process than the one that built the card. The brief is the saved record of what the explorer was shown, so it stays the stop check's source; the card builds no section a brief would delete (`CardOpts.open_ended`).
- **One "untried" rule for `qa-mem gaps` and the page card.** `gaps` leaves `duplicate` out for a page with nothing to submit, to rank pages; the card lists every check, so the explorer decides. Hiding `duplicate` on the card whenever the code map knows no form would suppress a check on a thin map.
- **The severe-signal rule inside `audit.owed`.** It reads the signals the user ignored from the memory DB. `owed` also runs at teardown, which would then open the DB a second time; the rule stays a closing rule of `finish`, in `audit.at_finish`.
- **A run mode's words inside its record.** The report's label for a mode (`report_sections.RUN_KINDS`) and the brief's line for it (`brief.MODE_LINES`) stay with the text they belong to; a test pins both to `run_folder.MODES`.

## Out of scope

- **Candidate 6 of the review**, dispatch finding the way into a detail page: not picked.

## Consequences

- A new run mode is one row of `run_folder.MODES`, plus its words in the report and, if it has one, its brief line.
- The stop check still parses the brief's card text through `brief_format`, its one reader.
