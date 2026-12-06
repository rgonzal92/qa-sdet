Fixture app for qa-sdet self-checks. Serve: `python3 tests/fixture/serve.py 8765` (the static pages, the shell's
`/console/<module>` routes, a `/graphql` endpoint, an in-memory `/api/notes`, the agency pages' API, the `/auth/…`
sign-in pages and `?delay=` slow answers; `python3 -m http.server` serves only
the static pages). `make test-browser` runs `qa-mem` against it in a real browser and checks every plant below.

Planted bugs (answer key, keep out of prompts):
- `form.html`: speed accepts >130.
- `map.html`: the Closures layer's 404 is shown as "0 closures shown".
- `gql.html`: every call answers 200; `Zones` fails at the top level, `SaveNote` inside its payload while the page says
  "Saved", `BulkUpdate` reports 1 failed of 3 while the page says "Updated 2 notes".
- `grid.html`: a filter typed on page 4 keeps the page index ("No detectors" with 9 matches).
- `dashboard.html`: a filter on Signals changes the Summary's total (`Active: 8 (800%)`).
- `timefield.html`: the first minute digit typed empties the hour (`fill` hides it); Escape in the preview closes the
  edit dialog too.
- `export.html`: the weekly report's tab stays blank and the page says nothing.
- `notes.html`: an edited priority says "Saved" and is gone after a reload; a refused name closes the dialog with
  "Something went wrong" and drops the text; a name longer than 60 characters answers 502 but the note is stored.
- `leaks-frame.html` (inside `leaks.html`): a raw ISO timestamp, an internal state name, 800% and an icon button with no
  name.
- `interact.html`: the Zone suggestions are drawn on keydown from the text before the key, so they lag one key behind
  (typing `Ce` lists Canal; `fill` fires no key and shows none); Export lanes sits under a transparent layer, so a real
  click never reaches it (a script's `el.click()` does); Archive lane shows no focus ring; Refresh is a clickable span Tab
  never reaches; with `?trap` the Code field keeps the focus on Tab and Shift+Tab; the Filters dialog says
  `aria-modal` but lets the focus out to the page, and its Escape leaves the focus nowhere.

No bug planted: `agency/*.html`, the served twin of `tests/fixture-impact/app` (a plan's affected locations are scored
there, not bugs; `?agency=` picks the agency, `?role=viewer` the read-only role); `evidence.html` is the page the evidence image is checked on (it scrolls smoothly, a hidden element
shares a class with a shown one, an element is empty), and so are `shadow.html` (a button in a shadow root, an
opacity-0 checkbox under the box its label draws), `frames.html` (three shown errors, an element only in a padded
iframe, `frame-inner.html`, and its twin in a hidden one), `slide.html` (a panel that slides in, `?ms=` slower) and
`full.html` (one element as big as the viewport); `console-a.html` and `console-b.html` each log one console error, for
a console card taken after the page moved from A to B;
`late.html` is where run-cases' images are checked for timing, in flat colours (a magenta dialog, a list drawn again
300 ms after the last key with blue camera rows and green others, an orange tooltip 100 ms after the pointer);
`search.html` fetches its list 300 ms after the last key or filter
click (debounced), which the explorer's session must read after a click (playwright-cli's settle wait).

Correct on purpose (not bugs): `interact.html`'s Device name and Location log each event a key fires; its hover tip,
double-click rename, drag to Done and scrolling feed answer a real pointer; its Settings dialog is a native modal that
keeps the focus and gives it back to Open settings on Escape; `dashboard.html`'s failed Alarms panel says so and offers
Retry; `notes.html`'s delete asks for the word `delete`; an edit refused by the server keeps its dialog and its reason; the shell (`/console/…`)
keeps every module's frame mounted and shows one; a module opened outside the shell refuses to load.
