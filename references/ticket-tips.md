# playwright-cli in a ticket run

Every command starts `playwright-cli -s=qa <cmd>`. page-start opened the browser: move with `goto` and a full URL, never `open` or `qa-mem browser-open`.

## One call: act, wait, read
```
playwright-cli -s=qa click "<locator>"; playwright-cli -s=qa --raw eval "<the wait script>"; playwright-cli -s=qa find --regex '/error|invalid|saved/i'
```
The card's locator as written; no `sleep`. A `find` ref (`f1e…`) is good for the next call only. Type as a person: `click` the field, `press Control+a` and `press Backspace` if it holds text, `type '<text>'`; never `fill` or an `eval` that clicks or submits.

## A page inside a frame
**A page inside a frame**: an eval reads the top document, so wrap the script and aim it at the frame's root by the card's `FRAME:` prefix (or a `f1e…` ref): `--raw eval "el => (<the script>)" "locator('#module').contentFrame().locator(':root')"`.
A card locator starting with its frame works as written; else act by the `find` ref.

## Settled, not just loaded
A streamed count can still change after the spinner goes. Before judging a list against its count, read it until two reads 300 ms apart agree:
```
playwright-cli -s=qa --raw eval "(async () => { const read = () => document.querySelector('<css of the count>').textContent.trim(); let a = read(); for (let i = 0; i < 10; i++) { await new Promise(r => setTimeout(r, 300)); const b = read(); if (b === a) return a; a = b; } return a + ' (still changing)'; })()"
```
Compare values read in one eval.

A result that comes late (a toast, a row, a dialog): wait for it in the action's call, at most 10 s (no `sleep`, no `find` loop):
```
playwright-cli -s=qa click "<locator>"; playwright-cli -s=qa --raw eval "(async () => { for (let i = 0; i < 100; i++) { const el = document.querySelector('<css of what appears>'); if (el && el.textContent.trim()) return el.textContent.trim(); await new Promise(r => setTimeout(r, 100)); } return 'timeout: not there after 10 s'; })()"
```
`timeout` is a result to judge, not a reason to wait again. In a frame: the `el => (<the script>)` wrap.

## Evidence image (bug or failed case)
A bug: after `recording-stop` (its toolbar shows in screenshots). A failed case: before you cancel a dialog. Its own call:
```
qa-mem evidence '<out>/evidence/<BUG-n or TC-n>.png' --selector '<css>' --label '<the label>'
```
- It boxes the element in red, the label above. Bug label: actual vs expected (`Saved at 131 km/h; max is 130`); case label: `TC-<n> FAIL: <value you read>`.
- `method` `highlight` (no Pillow): no label, so put its text in the draft's Actual or the case's `actual`.
- In a frame: `find '<its text>'` shows its ref (`[ref=f1e15]`), then `qa-mem evidence '<png>' --ref f1e15 --label '<text>'`.
- `no element matches`: fix the selector or use `--ref`. Never `--hires` or `--full-page`.

**It exits 1:** `playwright-cli -s=qa screenshot --filename='<out>/evidence/<BUG-n or TC-n>.png'`, say it is not highlighted (a bug: `"annotated": false` in its `qa-mem record` entry; a case: `qa-mem case ... --evidence '<png>' --unannotated`), and name the element in the Actual or `actual`.

**A console error** (a screenshot can't show it): its console card, after the screenshot:
```
qa-mem console-card '<out>/evidence/BUG-<n>-console.png' --match '<its message>'
```
`made` false (no Pillow): say so on the draft's Console line. Exit 1: no such error.

## Error bodies: disguised failures and leaks (step 9, or when a call looks wrong)
A 200 can hide a failure. Step 9's `qa-mem body-check '<out>' --slug <slug> --all` reads the bodies of GraphQL and RPC calls, writes and failed calls (`left` above 0: run it again). A navigation drops them: run it right after a write, before the reload (`no body left` is never clean). Name a GraphQL call by its operation, `POST /graphql#SaveNote`, in `notes`, a draft and `endpoint`. One body by hand, never for login, session, token or profile calls:
```
playwright-cli -s=qa response-body <#> | qa-mem body-check '<out>' --slug <slug> <#>
```
Triage shows a bad body until a draft or `notes` names the call. A bug, not a note:
- **A 2xx failure:** `error`, `errors`, `success` or `ok` false, `status` `error`, a mutation's non-empty `userErrors`; an HTML page on an API call.
- **A partial failure:** a batch with `failed: 1` or an item `ok` false, unless the page names what failed.
- **A leak, any status:** a stack trace (`Traceback`), a SQL error (`SQLSTATE`), a debug page: HIGH when it names tables or paths.
- **A 5xx on bad input:** it must get a 4xx with a message (a 4xx that says so is right).

## Cases from one script
```
qa-mem run-cases '<out>' --slug <slug> --steps '{"TC-<n>": [["click", "getByRole(\"tab\", { name: \"Archived\" })"], {"check": "getByRole(\"row\")", "read": "count", "expect": "3"}]}'
```
- A step: a `playwright-cli` argument list (no file option) or a check (`read` text|value|visible|count, `timeout` at most 8 s) that waits for its `expect` (text: contains); put one before a late element. At most 10 cases of 25 steps a call.
- A field: `["type", "<locator>", "<text>"]` clicks it, clears what it holds and types each key (`--append` keeps the text, `--submit` presses Enter); `fill` is refused. Also `drag` (two locators), `mousewheel` (after a `hover`), `keydown`, `keyup`, `go-forward`.
- Quoting: a locator's `'` is `\"`, page text's `'` is `'\''`, a `$` stays.
- Judge each case from its printed values; record all in one call joined by `;`. A failed step saves `<out>/scratch/TC-<n>-fail.yml`: fix and rerun that case, or do it by hand. A failed step or NO MATCH saves `TC-<n>.png`.
- MAY CHANGE lines: their change only, one case a call, clicks by locator, never by ref.

## Case, record, finish
```
qa-mem case '<out>' --slug <slug> TC-<n> FAIL --note '<what you saw>' --bug BUG-<n> --evidence '<out>/evidence/TC-<n>.png'
```
PASS: no `--evidence`. BLOCKED or QUESTION: `--note` names the step and why. The rest: `record` (`run-json.md`).

## In playwright-cli-tips.md, when you need it
Grep `<refs>/playwright-cli-tips.md` for `^## ` with line numbers; Read one section (offset, limit).
- "Bug video", "Network evidence": a new bug.
- "Look for broken output", "Server-boundary probes": a lead, an AC's limit.
- "A control that moved": before calling a control missing.
- "Human-like interaction and exceptions": a value no key sets, setup.
- "Keyboard-only accessibility": an AC on keys or focus.
- "Browser conditions", "Second tab or popup", "Type key by key", "A grid that draws only the rows in view".
