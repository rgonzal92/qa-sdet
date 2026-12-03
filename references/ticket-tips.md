# playwright-cli in a ticket run

Every command starts `playwright-cli -s=qa <cmd>`. Move with `goto` and a full URL, never `open` or `qa-mem browser-open`.

## A page inside a frame
**A page inside a frame**: an eval reads the top document; aim it at the frame's root by the card's `FRAME:` prefix (or a `f1e…` ref): `--raw eval "el => (<the script>)" "locator('#module').contentFrame().locator(':root')"`. A card locator that starts with its frame works as written (repeat verbatim; never put in `$F`); else act by the `find` ref.

## Settled, not just loaded
A count: read until two reads 300 ms apart agree:
```
playwright-cli -s=qa --raw eval "(async () => { const read = () => document.querySelector('<css of the count>').textContent.trim(); let a = read(); for (let i = 0; i < 10; i++) { await new Promise(r => setTimeout(r, 300)); const b = read(); if (b === a) return a; a = b; } return a + ' (still changing)'; })()"
```
A late result (toast, row), in the action's call, up to 10 s:
```
playwright-cli -s=qa click "<locator>"; playwright-cli -s=qa --raw eval "(async () => { for (let i = 0; i < 100; i++) { const el = document.querySelector('<css of what appears>'); if (el && el.textContent.trim()) return el.textContent.trim(); await new Promise(r => setTimeout(r, 100)); } return 'timeout: not there after 10 s'; })()"
```
`timeout` is a result: don't wait again. Compare values read in one eval. In a frame: `el => (<the script>)`.

## Evidence image (bug or case)
Bug: after `recording-stop`. Case: while the checked state shows (before closing dialogs/menus).
```
qa-mem evidence '<out>/evidence/<BUG-n or TC-n>.png' --selector '<css>' --label '<the label>'
```
- Targets: repeatable `--selector`/`--locator` (`.contentFrame()` too)/`--ref`, or `--no-box`. Never `--hires`/`--full-page`.
- Label: specific (`Saved at 131 km/h; max is 130`; `TC-<n> PASS: 130 saved`); generic ones (`Test result`, `ok`) fail. `BUG-*.png` and `--keep-raw` keep a raw copy.
- Denied or exit 1: fix the target, retry standalone; only then `playwright-cli -s=qa screenshot --filename='<png>'` (plain: `--unannotated`). No image: `--evidence-error '<why>'`. `highlight` draws no label: say so in `actual`.
- Console error: `qa-mem console-card '<out>/evidence/BUG-<n>-console.png' --match '<its message>'` (`made` false or exit 1: say so on Console).

## Error bodies: disguised failures and leaks (step 9, or when a call looks wrong)
`qa-mem body-check '<out>' --slug <slug> --all` reads the bodies of GraphQL, RPC, write and failed calls (`left` above 0: run it again); a navigation drops them, so run it right after a write (`no body left` is never clean). Triage lists a bad body until a draft or `notes` names the call (GraphQL by its operation, `POST /graphql#SaveNote`, also in `endpoint`). Bugs, even under a 200:
- a 2xx failure: `error`, `errors`, `success` or `ok` false, `status` `error`, a non-empty `userErrors`, an HTML page on an API call;
- a batch item that failed and the page doesn't say so;
- a leak, any status: a stack trace, a SQL error, a debug page (HIGH when it names tables or paths);
- a 5xx on bad input (it needs a 4xx with a message).

## Cases from one script
- Step: `playwright-cli` args (no file option); check (`read` text/value/visible/count, `expect`, `timeout` ≤ 8 s); capture `{"capture": "<slug>", "target"?: "<locator>"|[...], "label": "<text>"}` saves `TC-<n>-<slug>.png` before a dialog closes. ≤ 10 cases × 25 steps.
- `["type", "<locator>", "<text>"]` clicks, clears, types keys (`--append`, `--submit`); `fill` refused. Also `drag`, `mousewheel`, `keydown`, `keyup`, `go-forward`.
- Quoting: locator `'`→`\"`, text `'`→`'\''`, `$` stays.
- Judge by printed values; record joined by `;`. A failed step saves `scratch/TC-<n>-fail.yml`; a failed case, or one without `capture`, saves `TC-<n>.png` (`image_error:` fails nothing).
- Each case reloads `target` (not the first after `page-start`): its steps open any dialog.
- `MAY CHANGE:`: one case a call, by locator, never ref.

## Case, record, finish
Given-case ids only. PASS/FAIL: an `--evidence '<out>/evidence/TC-<n>*.png'` per image (FAIL `--bug BUG-<m>`: its `BUG-<m>.png`), or `--evidence-error '<why>'`. BLOCKED/QUESTION: `--note` says why.

## In playwright-cli-tips.md, when you need it
Grep it for `^## `; Read one section by offset and limit: "Bug video", "Network evidence", "Server-boundary probes", "Look for broken output", "Human-like interaction and exceptions", "Type key by key", "Keyboard-only accessibility", "Browser conditions".
