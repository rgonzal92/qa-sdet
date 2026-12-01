# playwright-cli in a ticket run

What a ticket run needs; the rest of `playwright-cli-tips.md` is named in the last section, to read only when you need it. Every command starts `playwright-cli -s=qa <cmd>`. Step 1's `qa-mem page-start` opened the browser: move with `goto` and a full URL (`qaBaseUrl` + path; a bare path has no host, so the guard denies it), never `open` or `qa-mem browser-open` (each restarts the browser and drops the request and console history `qa-mem finish` saves). `--raw` prints only the value.

## One call: act, wait, read
Each turn costs more than the commands in it, so one Bash call does a whole step: the action, the wait for its result and the read, joined by `;` or `&&`:
```
playwright-cli -s=qa click "<locator>"; playwright-cli -s=qa --raw eval "<the wait script>"; playwright-cli -s=qa find --regex '/error|invalid|saved/i'
```
- Start the call with `playwright-cli` or `qa-mem`: never a shell variable or `VAR=x` in front, and no `$(…)` or loop in it (each sends the whole call to a permission check of about 5 s).
- No fixed `sleep`: `click`, `fill`, `press` and `goto` return once the page has settled; what comes late is waited for with the script in "Settled, not just loaded" below.
- Act with the card's locator as written: `click "getByRole('button', { name: 'Save' })"`.

## Find, not a snapshot
`find 'Save'` or `find --regex '/error|invalid/i'` says whether it is on the page and prints each match with its ref (`f1e…` in a frame). A ref is good for the call right after the one that printed it: every action and snapshot numbers the elements again, so `find` it again. One value: `--raw eval "document.querySelector('#x').textContent"`. Structure only: `snapshot --depth=4`, piped into `grep`.

## A page inside a frame
**A page inside a frame** (an app shell): every eval in this file reads the top document (`qa-mem probe` reads each shown frame itself), so give it the frame's root as its target, the card's `FRAME:` prefix and `locator(':root')` (no `find` turn first; without a `FRAME:` line, the ref of an element inside the frame, `f1e…` from `find`), and wrap the script: `--raw eval "el => (<the script>)" "locator('#module').contentFrame().locator(':root')"`. It then runs in the frame, where `document` is the frame's.
A card locator that starts with its frame (`locator('…').contentFrame().…`) works as written; with no `FRAME:` line on the card, or when it does not match, act by the `find` ref.

## Settled, not just loaded
A spinner or overlay going away means the request ended, not that the page finished drawing, and a count that streams in can change after you read it. Before judging a list against its count, read the value until two reads 300 ms apart agree:
```
playwright-cli -s=qa --raw eval "(async () => { const read = () => document.querySelector('<css of the count>').textContent.trim(); let a = read(); for (let i = 0; i < 10; i++) { await new Promise(r => setTimeout(r, 300)); const b = read(); if (b === a) return a; a = b; } return a + ' (still changing)'; })()"
```
Compare values read at the same moment (the filter's own count and the list's total in one eval). A map is ready when its canvas is visible and the feature call has answered, not when its buttons show.

A result that comes late (a toast, a row, a dialog): `click`, `fill`, `press` and `goto` return once the page has settled, so no `sleep` after them and no `find` in a loop. Wait for the thing itself, in the same Bash call as the action, at most 10 s:
```
playwright-cli -s=qa click "<locator>"; playwright-cli -s=qa --raw eval "(async () => { for (let i = 0; i < 100; i++) { const el = document.querySelector('<css of what appears>'); if (el && el.textContent.trim()) return el.textContent.trim(); await new Promise(r => setTimeout(r, 100)); } return 'timeout: not there after 10 s'; })()"
```
It returns the text as soon as there is one. `timeout` is a result to judge by your oracle, not a reason to wait again. In a frame: the `el => (<the script>)` wrap, with the frame's ref.

## Evidence image (bug or case)
A bug: after `recording-stop` (its toolbar shows in screenshots). A case: before you cancel any dialog. One call, nothing else before it:
```
qa-mem evidence '<out>/evidence/<BUG-n or TC-n>.png' --selector '<css>' --label '<the label>'
```
- It scrolls to the element, takes the viewport screenshot, draws a red box around the element and adds the whole label, wrapped, in a red strip above the screenshot (no length limit; nothing on the page is covered); it prints `{"path", "annotated", "method"}`. The element is the one that shows the problem (the wrong value, the error text, the bad row). Bug label: actual vs expected (`Saved at 131 km/h; max is 130`). Case label: `TC-<n> <STATUS>: <value you read>`.
- `method` `highlight`: the browser drew the box itself (Pillow is missing, or a `--ref` gave no box), with a small tooltip under the element. Without Pillow there is no label: put the label text in the draft's Actual or the case's `actual`.
- An element in a frame (the app shell loads pages in an iframe; a CSS selector can't reach inside): `find '<text on the element>'` shows its ref (`status [ref=f1e15]: Saved …`), then `qa-mem evidence '<png>' --ref f1e15 --label '<text>'`. It gets the same red box and label as a selector's element.
- `no element matches`: fix the selector, or use `--ref`. `has no size` or `not on screen`: every match is hidden or empty, and nothing was saved: name the element that shows the problem (of several matches the first one shown is taken). Never `--hires` or `--full-page`.

**When `qa-mem evidence` fails** (exit 1 on a browser command): take the image plain, `playwright-cli -s=qa screenshot --filename='<out>/evidence/<BUG-n or TC-n>.png'`, set `annotated: false` and name the element in the draft's Actual or the case's `actual`.

**A console error** (an uncaught `TypeError`, an `[ERROR]` line: a screenshot can't show it): after the screenshot, its console card:
```
qa-mem console-card '<out>/evidence/BUG-<n>-console.png' --match '<its message>'
```
It draws the browser's console errors that hold that text, redacted: each once, with its source and count. It prints `{"path", "made"}`; `made` false (no Pillow): no image, say so on the draft's Console line. Exit 1: no such error, nothing saved.

## Error bodies: disguised failures and leaks (step 9, or when a call looks wrong)
The `requests` list shows only a status, so a 200 can hide a failure. Step 9's `qa-mem body-check '<out>' --slug <slug> --all` reads the bodies for you while the browser is open: every GraphQL and RPC call, every write, every failed call, at most 30 calls or 60 seconds each time you run it (`left` above 0: run it again), never a sign-in call. It saves the request log itself and adds to it (the browser lists only the last 200 requests from before a navigation; the log keeps the earlier ones), so it is one command at any time; the browser drops a call's answer when the page navigates, so run it right after a write, before the reload (an answer read too late is `no body left`: not judged, never clean). A GraphQL endpoint answers every operation at one method and path, so it names each call by its operation, `POST /graphql#SaveNote`: use that name in `notes`, a draft and `endpoint`. `qa-mem signals-triage` then names what is still unread (SUSPECT 200). One body by hand, never for login, session, token or profile calls:
```
playwright-cli -s=qa response-body <#> | qa-mem body-check '<out>' --slug <slug> <#>
```
It reads the body from stdin and prints what is wrong with it; the verdict, clean or not, goes into the run folder, so triage shows a bad body as a signal until a bug draft or `notes` names the call (`POST /graphql`). A clean answer clears the call.
- **A 2xx that is a failure:** a JSON body with `error` or `errors` (GraphQL: `{"errors": [{"message": …}]}`), `success` or `ok` false, or `status` `error`; a GraphQL mutation's own failure, `{"data": {"saveNote": {"note": null, "errors": […]}}}` or a non-empty `userErrors`; or an HTML page (a login redirect, a proxy page) on an API call.
- **A partial failure** (writes only): a batch answer with `failed: 1` or an item with `ok` false. Oracle: the page must name what failed, not show "Updated" for all of it; reload and check each row. Oracle: a call the page makes for its data or action either worked or did not; the page must not show "Saved" or "0 items" for it.
- **A leak, in any status:** a stack trace (`Traceback`, `at … (/srv/app/zones.js:42:11)`, `NullPointerException`), a SQL error (`SQLSTATE`, `ORA-00942`, `syntax error at or near`), or a framework debug page (`Whitelabel Error Page`, Django `DEBUG = True`, `Server Error in '/' Application`). Never shown to a user: a bug (severity HIGH when it names internals such as tables or server paths).
- **A 5xx on bad input:** a value the form or the server should refuse (past a limit, empty, the wrong type) must give a 4xx with a message. A 500 for it is a bug (boundary / invalid-format / empty-null), whatever the page shows.
- A 4xx whose body says so (`{"error": "…"}`) is the right answer; only its leaks count.

## Cases from one script (`MAY CHANGE: nothing`)
```
qa-mem run-cases '<out>' --slug <slug> --steps '{"TC-<n>": [["click", "getByRole(\"tab\", { name: \"Archived\" })"], {"check": "getByRole(\"row\")", "read": "count", "expect": "3"}]}'
```
- A step is playwright-cli's words; a check reads `text`, `value`, `visible` or `count` until `expect` matches (`timeout` at most 8 s): no `sleep`. Rules: the explorer's step 5.
- In the JSON a locator's `'` is `\"`; a `'` in page text is `'\''`; a `$` stays as it is (the script is in single quotes).
- A failed step: `grep` `<out>/scratch/TC-<n>-fail.yml`, fix that case and run it alone.

## Case, record, finish
The run file is the tool's: record as you go, each call run at once; `run-cases`' cases in one call joined by `;`.
```
qa-mem case '<out>' --slug <slug> TC-<n> PASS --note '<what you saw>' --evidence '<out>/evidence/TC-<n>.png'
qa-mem case '<out>' --slug <slug> TC-<n> FAIL --note '<what you saw>' --bug BUG-<n> --evidence '<out>/evidence/TC-<n>.png'
qa-mem record '<out>' --slug <slug> '{"bugs": [{"hash": "<its hash>", "route": "<route>", "title": "<its card title>", "severity": "<its card severity>", "classification": "CONFIRMED"}]}'
qa-mem record '<out>' --slug <slug> '<fragment>' && qa-mem finish '<out>' --slug <slug>
qa-mem record '<out>' --slug <slug> '<fragment>' && qa-mem finish '<out>' --slug <slug> --close
```
- BLOCKED or QUESTION: `--note` says which step stopped the case and why.
- A KNOWN BUG seen again is the `record` line above with its hash, and nothing more: no video, draft or image. A case that fails on it names the hash in `--bug`.
- The rest (a new bug once its draft is written, `not_tested`, `changes`, `summary`, `stop_reason`) is a `record` fragment, fields in `run-json.md`; a `'` in it is written `'\''`.
- After the given cases: about 10 calls or 2 minutes of extras, then `qa-mem finish` (step 9). It prints only what needs your judgement: judge it, record it, then `--close`.

## In playwright-cli-tips.md, when you need it
Never Read the whole file: Grep `<refs>/playwright-cli-tips.md` for `^## ` with line numbers, then Read a section from its line (offset) up to the next `## ` line (limit).
- "Bug video": the clean-state repro of a new bug (never for a known one).
- "Network evidence": a new bug in an API call.
- "Look for broken output": what `qa-mem probe broken` lists; page-start ran it (`broken`), run it after each submit.
- "Server-boundary probes": a limit a case's AC names, held by the server.
- "Browser conditions", "Second tab or popup", "Type key by key", "A control that moved", "A grid that draws only the rows in view": when a case needs one.
