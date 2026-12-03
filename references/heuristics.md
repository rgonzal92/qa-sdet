# Exploration heuristics

Record each one you try in `coverage` (`qa-mem record`).

| ID | Try | Typical oracle |
|---|---|---|
| happy-path | The ordinary journey once | Does what its labels and AC say |
| boundary | min, max, just in or out, 0, negative, huge; past the page's limit (tips: Server-boundary probes); `<b>`, `&`, quotes read back | The server refuses what the UI refuses; text shown as typed |
| empty-null | Blank required fields, only spaces, cleared selects | Clear error, nothing saved |
| invalid-format | Wrong types, bad dates, letters in numbers, bad emails or IDs | Rejected with a useful message |
| unicode-whitespace | Accents, emoji, RTL, edge spaces, very long text | Stored and shown intact; layout holds |
| duplicate | Same record twice, double-click submit (your `qa-sdet-` records) | One row, one request |
| sequence-repeat | Repeat, reorder or skip steps, rapid edits | State stays consistent |
| back-refresh | Back, forward, refresh mid-flow, deep link, new tab; page A, B, then A | No lost data or resubmit; A as you left it; B's totals unchanged by A |
| sort-filter-paginate | Sort each column, combine filters, last page, page size; filter on a later page | Right across pages; count matches; a new filter lands on page 1 |
| error-handling | Server errors (mocked: `--faults`); a save the server refuses (a taken name) | Failure shown, not success; a refused save keeps its dialog, the reason, your input and a working Cancel; the record unchanged after reload |
| loading-empty-states | No data, slow data, one row, many; one section failing; a record that doesn't exist | Sensible empty and loading UI; a failed section says so and offers a retry; no endless spinner; empty only after a call that worked |
| keyboard-a11y | `qa-mem probe keyboard`, then keys by hand; fields typed key by key (tips: Keyboard-only accessibility, Type key by key) | Usable by keyboard alone; visible focus in reading order; named controls |
| console-errors | Every console error: `qa-mem finish` triages them and records this | No uncaught errors |
| network-failures | Every 4xx/5xx and repeated call: `qa-mem finish` triages them and records this | A 4xx to input you sent on purpose is fine; a failed call the page needs shows as an error |
| permissions | Hidden or disabled actions (this role, license or record kind? then a `precondition` fact); direct URLs to restricted pages; `qa-mem api-probe GET` on a restricted endpoint | The server enforces, not only the UI |

Domain ideas (record under the nearest ID): impossible numbers (a part above its total, over 100%); time zones, DST, near midnight, times shown as stored; lat/long bounds, unknown or duplicate device IDs; status changes and overlapping schedules; a map's features match the table and API, and its filters change the requests.

## Card lists (explore mode)
- UNTRIED: in the order listed (TRY FIRST found the most bugs here); skip COVERED, COVERED EARLIER and NOT APPLICABLE. CHANGED SINCE LAST VISIT: check those first. `+N more rules and endpoints`: run the `qa-mem code` call it names.
- UNVISITED STATES: tabs, dialogs and views nobody opened on this build: open and check each, read-only first; map new ones with `qa-mem probe map` into `states` and `transitions`.
- UNEXERCISED ENDPOINTS: calls no run saw on this build: trigger each from the page (a write is a change) and check its answer, or a `not_tested` line says why.

## Done
Every given case has a status but NOT_RUN, the fixed bugs are re-checked, and every UNTRIED heuristic and UNTESTED TARGETS label has a `coverage` entry or a `not_tested` line (why it doesn't apply, or the change it needs: `needs_setup`). The entry's heuristic tries to break it (boundary, empty-null, invalid-format, unicode-whitespace, duplicate, sequence-repeat, error-handling or permissions; never happy-path) and its `target` is the label as written. A `[server]` rule: lift the page's limit and submit through its form, or `qa-mem api-probe` the endpoint. With a `FOCUS:`, this holds only for what the charter names or implies; each other one gets a `not_tested` line, category `heuristic`, text `outside the charter`.

Stop early (`diminishing_returns`) on a read-only page (no form, no write call: one `not_tested` line per form heuristic, category `heuristic`, `read-only page`), or when every CHANGED SINCE LAST VISIT, PREVIOUSLY FIXED, UNTESTED TARGETS and UNVISITED STATES line is done or in `not_tested` and your last 2 heuristics found nothing.
