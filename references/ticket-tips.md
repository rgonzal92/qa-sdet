# playwright-cli in a ticket run

What a ticket run needs. Every command starts `playwright-cli -s=qa <cmd>`. `qa-mem page-start` opened the browser: move with `goto` and a full URL (`qaBaseUrl` + path), never `open` or `qa-mem browser-open` (they restart the browser and lose its history).

## One call: act, wait, read
One Bash call does a whole step (act, wait, read), joined by `;` or `&&`:
```
playwright-cli -s=qa click "<locator>"; playwright-cli -s=qa --raw eval "<the wait script>"; playwright-cli -s=qa find --regex '/error|invalid|saved/i'
```
- Start the call with `playwright-cli` or `qa-mem`: no `VAR=x` in front, no `$(…)` or loop (each costs a permission check of about 5 s).
- No `sleep`: actions return once the page settles; for what comes late see "Settled, not just loaded".
- Act with the card's locator as written: `click "getByRole('button', { name: 'Save' })"`.

## Find, not a snapshot
`find 'Save'` or `find --regex '/error|invalid/i'` prints each match with its ref (`f1e…` in a frame), good only for the next call: every action renumbers, so `find` again. One value: `--raw eval "document.querySelector('#x').textContent"`. Structure: `snapshot --depth=4 | grep …`.

## A page inside a frame
**A page inside a frame** (an app shell): an eval here reads the top document (`qa-mem probe` reads each shown frame itself), so target the frame's root, the card's `FRAME:` prefix and `locator(':root')` (without a `FRAME:` line, an element's `f1e…` ref from `find`), and wrap the script: `--raw eval "el => (<the script>)" "locator('#module').contentFrame().locator(':root')"`; `document` is then the frame's.
A card locator that starts with its frame (`locator('…').contentFrame().…`) works as written; else act by the `find` ref.

## Settled, not just loaded
A spinner going away means the request ended, not that the page finished drawing; a streamed count can still change. Before judging a list against its count, read it until two reads 300 ms apart agree:
```
playwright-cli -s=qa --raw eval "(async () => { const read = () => document.querySelector('<css of the count>').textContent.trim(); let a = read(); for (let i = 0; i < 10; i++) { await new Promise(r => setTimeout(r, 300)); const b = read(); if (b === a) return a; a = b; } return a + ' (still changing)'; })()"
```
Compare values read in one eval (the filter's count and the list's total). A map is ready when its canvas shows and its feature call has answered.

A result that comes late (a toast, a row, a dialog): wait for the thing itself in the action's Bash call, at most 10 s (no `sleep`, no `find` in a loop):
```
playwright-cli -s=qa click "<locator>"; playwright-cli -s=qa --raw eval "(async () => { for (let i = 0; i < 100; i++) { const el = document.querySelector('<css of what appears>'); if (el && el.textContent.trim()) return el.textContent.trim(); await new Promise(r => setTimeout(r, 100)); } return 'timeout: not there after 10 s'; })()"
```
`timeout` is a result to judge, not a reason to wait again. In a frame: the `el => (<the script>)` wrap.

## Evidence image (bug or case)
A bug: after `recording-stop` (its toolbar shows in screenshots). A case: before you cancel a dialog. Its own call:
```
qa-mem evidence '<out>/evidence/<BUG-n or TC-n>.png' --selector '<css>' --label '<the label>'
```
- It boxes the element in red on a viewport screenshot, with the whole label in a red strip above; it prints `{"path", "annotated", "method"}`. The element shows the problem (the wrong value, the error text, the bad row). Bug label: actual vs expected (`Saved at 131 km/h; max is 130`). Case label: `TC-<n> <STATUS>: <value you read>`.
- `method` `highlight` (no Pillow, or a `--ref` with no box): no label, so put its text in the draft's Actual or the case's `actual`.
- An element in a frame (no CSS selector reaches it): `find '<its text>'` shows its ref (`[ref=f1e15]`), then `qa-mem evidence '<png>' --ref f1e15 --label '<text>'`.
- `no element matches`: fix the selector or use `--ref`. `has no size` or `not on screen`: every match is hidden or empty (nothing saved). Never `--hires` or `--full-page`.

**`qa-mem evidence` exits 1:** `playwright-cli -s=qa screenshot --filename='<out>/evidence/<BUG-n or TC-n>.png'`, `annotated: false`, and name the element in the Actual or `actual`.

**A console error** (a screenshot can't show it): after the screenshot, its console card:
```
qa-mem console-card '<out>/evidence/BUG-<n>-console.png' --match '<its message>'
```
It draws the matching console errors, redacted, with source and count. `made` false (no Pillow): say so on the draft's Console line. Exit 1: no such error.

## Error bodies: disguised failures and leaks (step 9, or when a call looks wrong)
`requests` shows only a status, so a 200 can hide a failure. Step 9's `qa-mem body-check '<out>' --slug <slug> --all` reads the bodies while the browser is open: every GraphQL and RPC call, write and failed call, at most 30 calls or 60 s a run (`left` above 0: run it again), never a sign-in call; it saves the request log itself. A navigation drops the answers, so run it right after a write, before the reload (too late: `no body left`, never clean). A GraphQL call is named by its operation, `POST /graphql#SaveNote`: use that name in `notes`, a draft and `endpoint`. `qa-mem signals-triage` then names what is still unread (SUSPECT 200). One body by hand, never for login, session, token or profile calls:
```
playwright-cli -s=qa response-body <#> | qa-mem body-check '<out>' --slug <slug> <#>
```
It prints what is wrong with the body and saves the verdict: triage shows a bad body until a draft or `notes` names the call; a clean one clears it.
- **A 2xx that is a failure:** a JSON body with `error` or `errors`, `success` or `ok` false, or `status` `error`; a GraphQL mutation's own failure, `{"data": {"saveNote": {"note": null, "errors": […]}}}` or a non-empty `userErrors`; or an HTML page (a login redirect, a proxy page) on an API call.
- **A partial failure** (writes only): a batch answer with `failed: 1` or an item with `ok` false. Oracle: the page names what failed (reload and check each row), never "Updated", "Saved" or "0 items" for a call that failed.
- **A leak, in any status:** a stack trace (`Traceback`, `NullPointerException`), a SQL error (`SQLSTATE`, `ORA-00942`) or a framework debug page (`Whitelabel Error Page`, Django `DEBUG = True`): a bug (HIGH when it names tables or server paths).
- **A 5xx on bad input:** a value the server should refuse (past a limit, empty, the wrong type) must get a 4xx with a message; a 500 is a bug (boundary / invalid-format / empty-null).
- A 4xx that says so is the right answer; only its leaks count.

## Cases from one script
```
qa-mem run-cases '<out>' --slug <slug> --steps '{"TC-<n>": [["click", "getByRole(\"tab\", { name: \"Archived\" })"], {"check": "getByRole(\"row\")", "read": "count", "expect": "3"}]}'
```
- A step is playwright-cli's words; a check reads `text`, `value`, `visible` or `count` until `expect` matches (at most 8 s). Rules: the explorer's step 5.
- MAY CHANGE lines: one case a call, no click by ref.
- In the JSON a locator's `'` is `\"`; a `'` in page text is `'\''`; a `$` stays as it is (the script is in single quotes).
- A failed step: `grep` `<out>/scratch/TC-<n>-fail.yml`, fix that case and run it alone.

## Case, record, finish
Record as you go; `run-cases`' cases in one call joined by `;`.
```
qa-mem case '<out>' --slug <slug> TC-<n> PASS --note '<what you saw>' --evidence '<out>/evidence/TC-<n>.png'
qa-mem case '<out>' --slug <slug> TC-<n> FAIL --note '<what you saw>' --bug BUG-<n> --evidence '<out>/evidence/TC-<n>.png'
qa-mem record '<out>' --slug <slug> '{"bugs": [{"hash": "<its hash>", "route": "<route>", "title": "<its card title>", "severity": "<its card severity>", "classification": "CONFIRMED"}]}'
qa-mem record '<out>' --slug <slug> '<fragment>' && qa-mem finish '<out>' --slug <slug>
```
- BLOCKED or QUESTION: `--note` names the step that stopped it and why.
- A KNOWN BUG seen again: the `record` line above with its hash, nothing more (no video, draft or image); a case failing on it names the hash in `--bug`.
- The rest (a new bug once drafted, `not_tested`, `changes`, `summary`, `stop_reason`) is a `record` fragment (`run-json.md`); a `'` in it is `'\''`.
- After the given cases: about 10 calls or 2 minutes of extras, then `qa-mem finish` (step 9): judge and record what it prints, then run it again with `--close`.

## In playwright-cli-tips.md, when you need it
Never Read it whole: Grep `<refs>/playwright-cli-tips.md` for `^## ` with line numbers, then Read one section (offset to the next `## `, limit).
- "Bug video": the clean-state repro of a new bug.
- "Network evidence": a new bug in an API call.
- "Look for broken output": what `qa-mem probe broken` lists (page-start ran it; run it after each submit).
- "Server-boundary probes": a limit an AC names, held by the server.
- "Browser conditions", "Second tab or popup", "Type key by key", "A control that moved", "A grid that draws only the rows in view": when a case needs one.
