# playwright-cli in a ticket run

Every command starts `playwright-cli -s=qa <cmd>`. Move with `goto` and a full URL, never `open` or `qa-mem browser-open`.

## A page inside a frame
**A page inside a frame**: an eval reads the top document; aim it at the frame's root by the card's `FRAME:` prefix (or a `f1e…` ref): `--raw eval "el => (<the script>)" "locator('#module').contentFrame().locator(':root')"`. A card locator that starts with its frame works as written (repeat verbatim; never put in `$F`); else act by the `find` ref.

## Settled, not just loaded
Read a count until two reads 300 ms apart agree:
```
playwright-cli -s=qa --raw eval "(async () => { const read = () => document.querySelector('<css of the count>').textContent.trim(); let a = read(); for (let i = 0; i < 10; i++) { await new Promise(r => setTimeout(r, 300)); const b = read(); if (b === a) return a; a = b; } return a + ' (still changing)'; })()"
```
Wait for a late result (a toast, a row) in the action's call, up to 10 s:
```
playwright-cli -s=qa click "<locator>"; playwright-cli -s=qa --raw eval "(async () => { for (let i = 0; i < 100; i++) { const el = document.querySelector('<css of what appears>'); if (el && el.textContent.trim()) return el.textContent.trim(); await new Promise(r => setTimeout(r, 100)); } return 'timeout: not there after 10 s'; })()"
```
`timeout` is a result: don't wait again. Compare values read in one eval. In a frame: the `el => (<the script>)` wrap.

## Evidence image (bug or case)
Bug: after `recording-stop`. Case: while the checked state shows (before closing dialogs/menus).
```
qa-mem evidence '<out>/evidence/<BUG-n or TC-n>.png' --selector '<css>' --label '<the label>'
```
- Targets: repeatable `--selector`/`--locator` (incl. `.contentFrame()`)/`--ref`, or `--no-box` (label-only). Never `--hires`/`--full-page`.
- Label: specific (`Saved at 131 km/h; max is 130`; `TC-<n> PASS: 130 saved`); generic ones (`Test result`, `ok`) fail. `BUG-*.png`/`--keep-raw` keeps a raw copy in `.data/raw/`.
- Denied/exit 1: retry `qa-mem evidence` standalone (no `$VAR`) or fix target first; only then fall back to `playwright-cli -s=qa screenshot --filename='<png>'` (`"annotated": false`/`--unannotated`; `qa-mem case` also flags plain PNGs). If capture fails, pass `--evidence-error '<why>'`. `highlight` draws no label: note in `actual`.
- Console error: `qa-mem console-card '<out>/evidence/BUG-<n>-console.png' --match '<its message>'` (`made` false: note on Console; exit 1: none).

## Error bodies: disguised failures and leaks (step 9, or when a call looks wrong)
`qa-mem body-check '<out>' --slug <slug> --all` reads the bodies of GraphQL, RPC, write and failed calls (`left` above 0: run it again); a navigation drops them, so run it right after a write (`no body left` is never clean). Triage lists a bad body until a draft or `notes` names the call (GraphQL by its operation, `POST /graphql#SaveNote`, also in `endpoint`). Bugs, even under a 200:
- a 2xx failure: `error`, `errors`, `success` or `ok` false, `status` `error`, a non-empty `userErrors`, an HTML page on an API call;
- a batch item that failed and the page doesn't say so;
- a leak, any status: a stack trace, a SQL error, a debug page (HIGH when it names tables or paths);
- a 5xx on bad input (it needs a 4xx with a message).

## Cases from one script
- Step: `playwright-cli` args (no file opt), check (`read` text/value/visible/count; `timeout` ≤ 8 s, `expect`), or capture `{"capture": "<slug>", "target"?: "<locator>"|[...], "label": "<text>"}` (saves `TC-<n>-<slug>.png` inline before modals/menus close). ≤ 10 cases × 25 steps.
- `["type", "<locator>", "<text>"]` clicks, clears, types keys (`--append`, `--submit`); `fill` refused. Also `drag`, `mousewheel`, `keydown`, `keyup`, `go-forward`.
- Quoting: locator `'`→`\"`, text `'`→`'\''`, `$` stays.
- Judge by printed values; record joined by `;`. Failed steps save `scratch/TC-<n>-fail.yml` and `TC-<n>.png`; NO MATCH and passing cases without `capture` auto-save `TC-<n>.png` (`image_error:` doesn't fail the case).
- `MAY CHANGE:`: one case/call, locator only, never ref.

## Case, record, finish
PASS/FAIL: repeatable `--evidence '<out>/evidence/TC-<n>*.png'` (or `--evidence-error '<why>'`); `finish` checks coverage without flipping PASS. BLOCKED/QUESTION: `--note` says why (`--evidence` optional).

## In playwright-cli-tips.md, when you need it
Grep it for `^## `; Read one section by offset and limit. A new bug: "Bug video", "Network evidence". A lead or an AC's limit: "Look for broken output", "Server-boundary probes". Others: "A control that moved", "Human-like interaction and exceptions", "Keyboard-only accessibility", "Browser conditions", "Second tab or popup", "Type key by key", "A grid that draws only the rows in view".
