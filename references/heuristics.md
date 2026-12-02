# Exploration heuristics

IDs match `HEURISTICS` in `lib/qa_sdet/core.py`. Record each one you try in `coverage` (`qa-mem record`). A try that saves, submits or uploads is a change: run it only under a `MAY CHANGE:` line that names it; without one it is a `not_tested` line, category `needs_setup`.

| ID | Try | Typical oracle |
|---|---|---|
| happy-path | The ordinary journey once, for a baseline | Does what its labels and AC say |
| boundary | min, max, just in or out, 0, negative, huge; then past the page's own limit, by lifting its checks and typing it through the UI (tips: Server-boundary probes); markup characters (`<b>`, `&`, quotes) read back | Field limits, AC; the server refuses what the UI refuses; text shown as typed, not rendered or double-encoded |
| empty-null | Blank required fields, only spaces, cleared selects | Clear error, nothing saved |
| invalid-format | Wrong types, bad dates, letters in numbers, bad emails or IDs | Rejected with a useful message |
| unicode-whitespace | Accents, emoji, RTL, leading or trailing spaces, very long text | Stored and shown intact; layout holds |
| duplicate | Same record twice, double-click submit (on your own `qa-sdet-` records) | One row, one request |
| sequence-repeat | Repeat, reorder or skip steps, rapid edits | State stays consistent |
| back-refresh | Back, forward, refresh mid-flow, deep link, new tab; page A, then B, then A again without a reload | No lost data, no resubmit; A is as you left it, and a filter or edit on A changed no total on B |
| sort-filter-paginate | Sort every column, combine filters, last page, page size; a filter typed while on a later page | Order and filter right across pages; count matches; the filter lands on page 1, never an empty later page. A grid for long lists draws only the rows in view: its total is the range it prints (`41-60 of 65`), not the rows in the DOM, and a row is missing only after a search or a scroll to it |
| error-handling | Trigger server errors (mocked ones need `--faults`); a save the server refuses (a taken or reserved name) | The UI shows failure, not success; a refused save keeps its dialog open with the server's reason, what you typed and a working Cancel, and the record is unchanged after a reload |
| loading-empty-states | No data, slow data, one row, many rows; one section of several failing; a record that doesn't exist | Sensible empty and loading UI; a failed section says so and offers a retry while the others stay; no spinner without an end; empty only after a call that worked |
| keyboard-a11y | `qa-mem probe keyboard` on the page and with each dialog or drawer open (focus order, focus ring, controls Tab never reaches, traps, focus leaving a dialog); then Tab, Shift+Tab, Enter, Space, Escape and arrow keys by hand; labels; every field typed key by key (tips: Type key by key, Keyboard-only accessibility) | Fully usable by keyboard; the focus always shows and moves in reading order; named controls; the field shows what was typed; Escape closes the top layer only and the focus returns to its opener |
| console-errors | Every console error of the run: `qa-mem finish` saves and triages them and records this heuristic (no `console error` after each step) | No uncaught errors |
| network-failures | Every 4xx/5xx and repeated call of the run: `qa-mem finish` saves and triages them and records this heuristic (no `requests` after each step) | A 4xx answering input you sent on purpose is fine; a failed call the page needs must show as an error |
| permissions | Hidden or disabled actions (first: is it this role, a license or this kind of record? a `precondition` fact, not a bug), direct URLs to restricted pages; a restricted endpoint read with `qa-mem api-probe GET` | The server enforces, not only the UI |

Domain ideas (record under the nearest ID): a number that can't be (a part above its total, a percentage over 100); time zones, DST and near-midnight timestamps, and times shown as the machine keeps them; lat/long bounds, IDs that don't exist, duplicate device IDs; status changes (active, cleared, reopened) and overlapping schedules; on a map page, features match the table and API data, and filters change the requests.

## Card lists (explore mode)
- UNTRIED: in the order listed (TRY FIRST found the most bugs in this app); skip COVERED, COVERED EARLIER (an earlier build's check whose source no commit has touched since) and NOT APPLICABLE. CHANGED SINCE LAST VISIT (source changed since the last run, its rules and endpoints): check those first. A card's `+N more rules and endpoints` line hides rules: run the `qa-mem code` call it names.
- UNVISITED STATES: tabs, dialogs and views nobody opened on this build: open and check each, read-only first; map new ones with `qa-mem probe map` and record them in `states` and `transitions`. Never one that deletes, removes or signs out.
- UNEXERCISED ENDPOINTS: calls the code maps that no run's `requests` showed on this build: trigger each from the page (a read by opening what calls it; a write through its form is a change) and check its answer, or a `not_tested` line saying why.

## Done
The page is done when every given case has a status other than NOT_RUN, the fixed bugs are re-checked, and every UNTRIED heuristic and every UNTESTED TARGETS label has a `coverage` entry with a heuristic that tries to break it (boundary, empty-null, invalid-format, unicode-whitespace, duplicate, sequence-repeat, error-handling or permissions; a happy-path pass doesn't count) and `target` = the label as written, or a `not_tested` line saying why it doesn't apply or which change it needs (`needs_setup`). A `[server]` rule: bypass the page's own limit and submit through its form, or read the endpoint with `qa-mem api-probe` (tips: Server-boundary probes); never `curl`, it carries no sign-in. With a `FOCUS:`, that holds only for what the charter names or implies; each other one gets a `not_tested` line, category `heuristic`, text `outside the charter`.

Stop early (`diminishing_returns`) when the page is read-only (no form, no write call: each form heuristic that can't apply is one `not_tested` line, category `heuristic`, `read-only page`), or when every CHANGED SINCE LAST VISIT, PREVIOUSLY FIXED, UNTESTED TARGETS and UNVISITED STATES line is done or in `not_tested` and your last 2 heuristics found nothing.
