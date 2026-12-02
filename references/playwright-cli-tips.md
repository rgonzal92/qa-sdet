# playwright-cli: cheap and fast

Every command starts `playwright-cli -s=qa <cmd>`. `qa-mem page-start` opened the browser: move with `goto` and a full URL (`qaBaseUrl` + path: the guard checks its host), never `open` or `qa-mem browser-open` (they restart the browser and drop the history step 9 saves); leave it open at the end. `--raw` prints only the value.

| Need | Use | Avoid |
|---|---|---|
| Is X on the page? | `find 'Save' --max-results=5`, `find --regex '/error|invalid/i' --max-results=5`; several controls in one: `find --regex '/Save|Cancel|Status/i' --max-results=10` | a full `snapshot`; a `find` per control (each reads the whole page) |
| Act | a card locator directly: `click "getByRole('button', { name: 'Save' })"` | a snapshot just for a ref |
| Structure | `snapshot --depth=4`, `snapshot <ref>`; to keep: `generate-locator <ref>` | whole-page snapshots |
| Silent failure | `console error`, `requests`, then `response-body <n>` / `request-body <n>` | `request <n>`, `response-headers <n>` (denied); `--clear` (empties step 9's list) |
| Read a value | `--raw eval "document.querySelector('#x').textContent"` | snapshot + reading |
| Enter a value | `click` the field, `press Control+a` and `press Backspace` when it holds text, `type '131'` ("Type key by key") | `fill` (no key pressed), an `eval` that sets `.value`; `run-code` (denied) |
| Several steps | one Bash call: `playwright-cli -s=qa click "<locator>" && playwright-cli -s=qa type 131 && playwright-cli -s=qa click "<locator>"` | a variable, `$(…)`, a loop or `{a,b}` (a 5 s permission check) |

**A page inside a frame**: an eval reads the top document, so wrap the script and aim it at the frame's root by the card's `FRAME:` prefix (or a `f1e…` ref): `--raw eval "el => (<the script>)" "locator('#module').contentFrame().locator(':root')"`.
A card locator starting with its frame works as written; else act by the `find` ref.

## Human-like interaction and exceptions
Use the page as a person does: the app's own handlers run, and a control a person can't use stays a bug.
- **Text:** `click` the field, `press Control+a` and `press Backspace` only when it holds text, then `type '<text>'`: every key, at full speed (no delay, no `sleep`). A step script's `["type", "<locator>", "<text>"]` does the same (`--append` keeps the text).
- **Pointer:** act on the element: `click`, `dblclick`, `hover`, `drag <from> <to>`, `check`, `select`; Playwright first checks it is shown, enabled and not covered. To scroll a list, `hover` it, then `mousewheel 0 300`. A control a click can't reach (covered, disabled, off screen) is a finding, never a reason to go round it.
- **Keys:** `press Enter`, `Escape`, `Tab`, arrow keys; hold one with `keydown Shift` … `keyup Shift`, or `click "<locator>" --modifiers Shift`.
- **Wait** for the page, not the clock ("Settled, not just loaded").
- **Never** `{ force: true }`, an `eval` that clicks, submits, sets `.value` or dispatches events, or `mousedown` at a place on screen (a hook names one you use).

Setup is not the check: a step that only gets you to the behaviour under test may take the quick way. Justified exceptions, each named in `notes`: a native `<input type="color">`, `date`, `time`, `month`, `week` or `range` no key sets the same way everywhere (`fill` it); a prerequisite the case doesn't check; a server-boundary value the page's script clamps ("Server-boundary probes"); read-only `eval` reads and waits.

## Bug video (the clean-state repro)
```
playwright-cli -s=qa recording-start && playwright-cli -s=qa video-start '<out>/evidence/BUG-<n>.webm' --fps 10 && playwright-cli -s=qa video-show-actions --duration 200 --highlight-style 'outline: 3px solid red' --position top-right && playwright-cli -s=qa reload
playwright-cli -s=qa video-hide-actions; playwright-cli -s=qa video-stop && playwright-cli -s=qa recording-stop
```
- The first call starts the recording and a 10 fps video with each action named and boxed, and reloads (labels fail on an older playwright-cli: drop `video-show-actions`). Then the repro steps as a person (`click`, `type`, `press`), then the second line.
- Not shown again (SUSPECTED): keep the video; the draft says so.
- No cursor option exists, so the pointer adds about 800 ms an action: keep the repro short. No videos for cases.

## Network evidence (a bug in an API call)
A call that failed, or that the server wrongly accepted: save what was sent and returned before step 9 (never for login, session, token or profile calls):
```
playwright-cli -s=qa requests --filter '<path regexp>' > '<out>/evidence/BUG-<n>-network.txt'; playwright-cli -s=qa request-body <#> >> '<out>/evidence/BUG-<n>-network.txt'; playwright-cli -s=qa response-body <#> >> '<out>/evidence/BUG-<n>-network.txt'
```
`<#>` is the call's number in `requests`. The file is scrubbed before the report links it.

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

## Map the page's states and links (one call, read-only)
`qa-mem probe map` runs in the page and each shown frame (in explore mode page-start ran it: `map`); run it again when a state shows new content. It lists same-host links and state triggers (tabs, dialogs, menus, and buttons named like an opener, `button-by-word`: check what one did), for `states` and `transitions`. Open the card's UNVISITED STATES; never a logout or delete link, nor a delete, remove or sign-out state (the tool leaves them out). A link's query string is dropped (`/list?page=2` is `/list`); a hash route is kept (`/#/zones` and `/#/zones/12` are two pages).

## Look for broken output (one call, read-only)
page-start ran it (`broken`); run `qa-mem probe broken` after each submit or big state change, in both modes. It reads the page and each shown frame (a hit starts `in frame <its prefix>`) and lists `NaN`, `undefined`, `[object Object]` or `Invalid Date` in visible text, leaked template or i18n text (`{{code}}`, `${price}`, `errors.save_failed`), a `0 … shown` count (check its request), raw values (`IN_PROGRESS`, ISO timestamps), a percentage over 100, broken images, a page wider than the window, unnamed controls, duplicate `id`s, and covered controls. Each hit is a lead: check it like any result (oracle, 2/2 repro).

## Browser conditions: narrow window, dark mode, unsaved edits, uploads
Every hit is a lead: give it an oracle and repro it twice.

**Narrow window** (once per page, after the given cases): the broken-output probe at 390x844; the tool puts the size back:
```
qa-mem probe narrow
```
A layout hit there (too wide, a covered control) is a QUESTION (is that width supported?) unless an AC, the card or `RULES:` says it is: then a bug (`ui-state`).

**Dark mode** (only when `FOCUS:` names dark mode, theme, colour scheme or contrast):
```
qa-mem probe dark
```
`ignores_dark_mode` true is no bug and no question. Text it lists only in dark (light on light, dark on dark): a rendering bug (`ui-state`), a screenshot in each scheme.

**Unsaved edits** (an edit or create form; skip one that saves as you type): type a `qa-sdet-` value into one field, then `click` a link that leaves the page (a menu entry or Cancel; never a delete link). Then:
- A dialog (`### Modal state`): `playwright-cli -s=qa dialog-dismiss`, then the field must still hold the value. Never `dialog-accept`: it loses the edit, and an unexpected confirm may be destructive.
- A modal in the page (`Discard changes?`): its Cancel or Stay, never Discard.
- No guard, the edit lost: a QUESTION unless an AC says unsaved changes are protected.

**Uploads** (`<input type="file">`; skip it where an upload could reach other users: `RULES:`). Click the input (`[File chooser]` shows), then give it one fixture from `<refs>/upload-fixtures/` per check and read the answer:
```
playwright-cli -s=qa upload '<refs>/upload-fixtures/qa-sdet-empty.txt'
playwright-cli -s=qa upload '<refs>/upload-fixtures/qa-sdet-fake.pdf'
playwright-cli -s=qa upload '<refs>/upload-fixtures/qa-sdet-1x1.png'
```
- `qa-sdet-empty.txt` (0 bytes): refused with a clear message, unless an AC accepts empty files.
- `qa-sdet-fake.pdf` (text named `.pdf`): refused where the page promises PDFs (a 4xx, nothing saved).
- `qa-sdet-1x1.png` (a valid 1x1 image): accepted, or refused for a stated limit; the preview holds.
A saved upload is a record, so a change (only under a `MAY CHANGE:` line naming it): name it `qa-sdet-…` where you can, delete it in step 9. Never upload anything but these three files.

## Second tab or popup
A click that opens another tab: the tab opening is not the result. Switch to it and read it, then close it and go back to tab 0 (later commands act on the selected tab):
```
playwright-cli -s=qa tab-list; playwright-cli -s=qa tab-select 1; playwright-cli -s=qa --raw eval "document.title + ' | ' + location.href + ' | ' + document.body.innerText.slice(0, 200)"
playwright-cli -s=qa tab-close 1; playwright-cli -s=qa tab-select 0
```
Oracle: the new tab shows what was asked for, or it closed and the first tab says why. A tab still `about:blank` after its call ended (`requests` in tab 0), with no message, is a bug. Take the evidence image in the tab that shows it.

## Type key by key
`fill` sets a whole value without a keystroke, skipping what typing does: a field of parts (hour and minute boxes), a mask, an autocomplete, a counter. Every value is typed: click, clear only what the field holds, type, then read what it shows:
```
playwright-cli -s=qa click "<locator of the first part>"; playwright-cli -s=qa press Control+a; playwright-cli -s=qa press Backspace; playwright-cli -s=qa type '09'; playwright-cli -s=qa press Tab; playwright-cli -s=qa type '30'; playwright-cli -s=qa --raw eval "[...document.querySelectorAll('<css of the parts>')].map(e => e.value).join(':')"
```
Oracle: the field shows the time typed (`09:30`). A part that empties or resets as you type the next is a bug (`keyboard-a11y`), even when `fill` works; so are suggestions a key behind what you typed.

## Keyboard-only accessibility
`qa-mem probe keyboard` walks the page with real Tab and Shift+Tab presses (never Enter, Space or a click: nothing is pressed or saved). Run it on the page, and again with each dialog or drawer open:
```
qa-mem probe keyboard
```
Its JSON: `stops` (the focus order), `no_focus_ring` (a control that looks the same with the focus), `unreachable` (a shown control a click could use that Tab never reaches; listed when `wrapped` is true), `traps` (focus that can't move on), `escaped_modal` (focus leaving the open `dialog`), `reverse_mismatch` (Shift+Tab not retracing the order). Each is a lead (`keyboard-a11y`): repeat it by hand. Then with keys only:
- `press Enter` and `press Space` on a focused button, link or box do what a click does; arrow keys move in a menu, tab list, radio group or grid.
- `press Escape` closes the top dialog or menu only, and the focus returns to what opened it:
```
playwright-cli -s=qa press Escape && playwright-cli -s=qa --raw eval "document.activeElement.outerHTML.slice(0, 120)"
```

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

## A control that moved
A toolbar control the card names that `find` doesn't show: open the toolbar's overflow menu (`More`, `…`) before calling it missing; keep the card's locator. Dialogs stack: act in the top one by name, `getByRole('dialog', { name: 'Delete note' }).getByRole('button', { name: 'Delete' })` (a bare `Delete` matches every row's button), and close them one at a time: Escape must close only the top layer. A menu Escape leaves open: click its trigger again, else an inert element (the heading); never a place on screen (`mousedown`).

## A grid that draws only the rows in view
A grid for long lists reuses row elements as you scroll: the markup holds only the rows in view, in the order made, not shown. Before judging a sort, read rows by their place on screen (the page and each shown frame):
```
qa-mem probe rows '<css of a row>'
playwright-cli -s=qa --raw eval "JSON.stringify([...document.querySelectorAll('<css of a row>')].map(r => [r.getBoundingClientRect().top, r.textContent.trim().slice(0, 60)]).sort((a, b) => a[0] - b[0]).map(x => x[1]))"
```
The second line is the same read by hand.
- An order wrong only in the markup is no bug; scroll for more rows (the grid's count, `1-20 of 65`, says how many).
- Find a cell by its column attribute (`[col-id="speed"]`, `[data-field="speed"]`), never its place in the row (columns move and hide), and save its locator that way, never with `nth`.

## Server-boundary probes (no secrets read)
A limit the page enforces (`max`, `required`, a `<select>` list, a disabled button) stops a value before it is sent: test that the server holds it too. `curl` carries no sign-in, and the guard denies an `eval` that calls `fetch` with a written-out POST, PUT, PATCH or DELETE, or uses `XMLHttpRequest` or `sendBeacon`.

**1. Lift the page's checks, then send through the UI** (a change: only under a `MAY CHANGE:` line that names it, else a `not_tested` line, `needs_setup`). The app's own signed-in client sends it. One eval lifts the form's limits (and adds an option the list doesn't offer); then type the value (past `max`, a decimal, `   `, past `maxlength`; `qa-sdet-` text in a text field; a `<select>`: `select` the added option) and click the real Save; a record it creates is deleted in step 9:
```
playwright-cli -s=qa --raw eval "(() => { const f = document.querySelector('form'), el = f.querySelector('[name=speed]'), v = '131';
  f.noValidate = true;
  for (const e of f.elements) for (const a of ['max', 'min', 'maxlength', 'minlength', 'required', 'pattern', 'step', 'readonly', 'disabled']) e.removeAttribute(a);
  if (el.tagName === 'SELECT' && ![...el.options].some(o => o.value === v)) el.add(new Option(v, v));  // an option the list doesn't offer
  return 'lifted ' + f.elements.length + ' fields'; })()"
playwright-cli -s=qa click "<locator of the field>" && playwright-cli -s=qa press Control+a && playwright-cli -s=qa press Backspace && playwright-cli -s=qa type '131' && playwright-cli -s=qa click "<locator of Save>"
playwright-cli -s=qa requests --filter '/api/' | tail -40
playwright-cli -s=qa response-body <#> | head -c 4000
```
- The server must refuse it: a 4xx, no record. A 2xx, a saved record (reload and read) or a 500 is a bug (boundary / invalid-format / empty-null); the draft says the page's check was lifted (`BUG-<n>-network.txt`). No `<form>`: lift each input's limits the same way.
- Only when the page's own script clamps the keys or keeps Save disabled (a justified exception, named in `notes` and the draft), set the value past it and submit by script:
```
playwright-cli -s=qa --raw eval "(() => { const el = document.querySelector('[name=speed]'), v = '131';
  const proto = {INPUT: HTMLInputElement, TEXTAREA: HTMLTextAreaElement, SELECT: HTMLSelectElement}[el.tagName].prototype;
  Object.getOwnPropertyDescriptor(proto, 'value').set.call(el, v);  // the native setter: React inputs too
  el.dispatchEvent(new Event('input', {bubbles: true})); el.dispatchEvent(new Event('change', {bubbles: true}));
  el.form.requestSubmit(); return 'sent ' + el.name + '=' + v; })()"
```

**2. Read with `qa-mem api-probe`** (every run). One request from the signed-in browser: `{status, ok, headers, body}`, scrubbed:
```
qa-mem api-probe GET '<qaBaseUrl>/api/zones/<id>'
qa-mem api-probe OPTIONS '<qaBaseUrl>/api/zones'
qa-mem api-probe GET '<qaBaseUrl>/api/admin/stats'
```
- Check what the UI hides: status, `content-type` (JSON, not HTML), `cache-control`, `etag`, `location`, `allow`. An endpoint answering 200 with data to this role while the AC restricts it is a `permissions` bug; with no AC, a QUESTION.
- It refuses sign-in and profile paths and credential headers. A 401 or 403 when the app attaches its token in JavaScript, or `sent from <host> to another host` (cross-origin: probe from a page framing that host), is no bug: a `not_tested` line, `needs_setup`; use 1 instead.

**HTML-encoding canary** (entered through the UI; the save is a change): type `qa-sdet-canary <b>b</b> & &amp; "q"` in a text field, save, then read it back where it shows:
```
qa-mem probe canary 'qa-sdet-canary'
```
It must show as typed, `injected` 0. `injected` above 0 is unescaped output; `&amp;amp;` or `&lt;b&gt;` as text is double-encoding. Never a `<script>` tag or an event handler.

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
