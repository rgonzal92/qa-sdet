# playwright-cli in a ticket run

Every command starts `playwright-cli -s=qa <cmd>`. Move with `goto` and a full URL, never `open` or `qa-mem browser-open`.

## A page inside a frame
**A page inside a frame**: an eval reads the top document; aim it at the frame's root by the card's `FRAME:` prefix (or a `f1e…` ref): `--raw eval "el => (<the script>)" "locator('#module').contentFrame().locator(':root')"`. A card locator that starts with its frame works as written; else act by the `find` ref.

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

## Evidence image (bug or failed case)
A bug: after `recording-stop`. A failed case: before you cancel a dialog.
```
qa-mem evidence '<out>/evidence/<BUG-n or TC-n>.png' --selector '<css>' --label '<the label>'
```
- Label: a bug's actual vs expected (`Saved at 131 km/h; max is 130`); a case's `TC-<n> FAIL: <value you read>`.
- In a frame, or `no element matches`: `--ref <its find ref>` for `--selector`. Never `--hires` or `--full-page`.
- `method` `highlight` (no Pillow) draws no label: write it in the draft's Actual or the case's `actual`.
- Exit 1: `playwright-cli -s=qa screenshot --filename='<png>'`, marked unannotated (a bug's `"annotated": false`, a case's `--unannotated`); name the element in Actual or `actual`.
- A console error: after the screenshot, `qa-mem console-card '<out>/evidence/BUG-<n>-console.png' --match '<its message>'` (`made` false: say so on the draft's Console line; exit 1: no such error).

## Error bodies: disguised failures and leaks (step 9, or when a call looks wrong)
`qa-mem body-check '<out>' --slug <slug> --all` reads the bodies of GraphQL, RPC, write and failed calls (`left` above 0: run it again); a navigation drops them, so run it right after a write (`no body left` is never clean). Triage lists a bad body until a draft or `notes` names the call (GraphQL by its operation, `POST /graphql#SaveNote`, also in `endpoint`). Bugs, even under a 200:
- a 2xx failure: `error`, `errors`, `success` or `ok` false, `status` `error`, a non-empty `userErrors`, an HTML page on an API call;
- a batch item that failed and the page doesn't say so;
- a leak, any status: a stack trace, a SQL error, a debug page (HIGH when it names tables or paths);
- a 5xx on bad input (it needs a 4xx with a message).

## Cases from one script
- A step: a `playwright-cli` argument list (no file option), or a check (`read` text, value, visible or count; `timeout` up to 8 s) waiting for its `expect` (text: contains), also before a late element. Up to 10 cases of 25 steps a call.
- `["type", "<locator>", "<text>"]` clicks, clears and types each key (`--append` keeps the text, `--submit` presses Enter); `fill` is refused. Also `drag` (two locators), `mousewheel` (after `hover`), `keydown`, `keyup`, `go-forward`.
- Quoting: a locator's `'` is `\"`, page text's `'` is `'\''`, a `$` stays.
- Judge each case by its printed values; record all in one call joined by `;`. A failed step saves `<out>/scratch/TC-<n>-fail.yml` (rerun the case or do it by hand) and, as NO MATCH does, `TC-<n>.png`. Take another FAIL's image while the wrong value shows, never pressing Confirm or Enter.
- With `MAY CHANGE:` lines: their change only, one case a call, by locator, never by ref.

## Case, record, finish
PASS: no `--evidence`. BLOCKED or QUESTION: `--note` names the step and why.

## In playwright-cli-tips.md, when you need it
Grep it for `^## `; Read one section by offset and limit. A new bug: "Bug video", "Network evidence". A lead or an AC's limit: "Look for broken output", "Server-boundary probes". Others: "A control that moved", "Human-like interaction and exceptions", "Keyboard-only accessibility", "Browser conditions", "Second tab or popup", "Type key by key", "A grid that draws only the rows in view".
