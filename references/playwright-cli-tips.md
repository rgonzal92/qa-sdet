# playwright-cli: cheap and fast

Every command starts `playwright-cli -s=qa <cmd>` (the allow rules match that shape). Step 1's `qa-mem page-start` opened the browser: move with `goto` (never `open` or `qa-mem browser-open`: each restarts the browser and drops the request and console history step 9 saves); leave it open at the end: the next page's page-start reuses it. `goto` takes a full URL (`qaBaseUrl` + path): the guard checks the host, and a bare path like `/form` has none, so it is denied. Commands print the page status and a snapshot file path; `find` searches it; read snapshot files with `grep` or `head`. `--raw` prints only the value.

| Need | Use | Avoid |
|---|---|---|
| Is X on the page? | `find 'Save' --max-results=5`, `find --regex '/error|invalid/i' --max-results=5` | a full `snapshot` |
| Act | a card locator directly: `click "getByRole('button', { name: 'Save' })"` | a snapshot just for a ref |
| Structure, refs | `snapshot --depth=4`, then `snapshot <ref>`; a locator to keep: `generate-locator <ref>` | whole-page snapshots every step |
| Silent failure | `console error`, `requests`, then `response-body <n>` / `request-body <n>` | `request <n>`, `response-headers <n>` (denied: cookies); `--clear` (it also empties the `--all` list your step 9 saves) |
| Read a value | `--raw eval "document.querySelector('#x').textContent"`; one header: `--raw eval "fetch(url).then(r => r.headers.get('content-type'))"` | snapshot + reading |
| Many input values | one `--raw eval` loop (below) | a fill and a read per value; `run-code` (denied) |
| Several steps | one Bash call: `playwright-cli -s=qa fill "<locator>" 131 && playwright-cli -s=qa click "<locator>"`; a throwaway file in `<out>/scratch/` | one call per command; a variable, `$(…)` or a loop in the call (it then waits about 5 s for a permission check) |

Write each word out: a `{a,b}` or `{1..3}` brace list is never approved at once (`cat page-1.yml page-2.yml`, not `cat page-{1,2}.yml`).

Many values in one eval (it submits the form, so it is a change: only under a `MAY CHANGE:` line that names it); repeat a suspicious one with real `fill` / `click` before calling it a bug (the recording needs them; its code goes into the repro spec):
```
playwright-cli -s=qa --raw eval "(async () => { const el = document.querySelector('[name=speed]'), out = {};
  const proto = {INPUT: HTMLInputElement, TEXTAREA: HTMLTextAreaElement, SELECT: HTMLSelectElement}[el.tagName].prototype;
  const set = Object.getOwnPropertyDescriptor(proto, 'value').set;  // the native setter of this tag: React inputs too
  const live = '[role=status], [role=alert], [aria-live]';  // where a page announces a result: a toast, an error
  const status = () => [...document.querySelectorAll(live)].filter(e => !e.parentElement?.closest(live)).map(e => e.textContent.trim()).filter(Boolean).join(' | ');
  if (!el.form) return JSON.stringify({error: 'this field sits in no <form>, so the script cannot submit it: set each value with fill and click the save control'});
  for (const v of ['129', '131']) { const before = status(); set.call(el, v); el.dispatchEvent(new Event('input', {bubbles: true}));
    if (!el.form.checkValidity()) { const bad = el.form.querySelector(':invalid'); out[v] = 'blocked by the browser: ' + bad.name + ' ' + bad.validationMessage; continue; }  // never submitted
    el.form.requestSubmit();
    for (let i = 0; i < 20 && status() === before; i++) await new Promise(r => setTimeout(r, 100));  // up to 2 s for the answer
    out[v] = status() + (status() === before ? ' (unchanged: the earlier value\'s text, or none)' : ''); }
  return JSON.stringify(out); })()"
```
**A page inside a frame** (an app shell): an eval here reads the top document (`qa-mem probe` reads each shown frame itself), so target the frame's root, the card's `FRAME:` prefix and `locator(':root')` (without a `FRAME:` line, an element's `f1e…` ref from `find`), and wrap the script: `--raw eval "el => (<the script>)" "locator('#module').contentFrame().locator(':root')"`; `document` is then the frame's.

A value the browser blocks (`min`, `max`, `maxlength`, `required`) is reported as blocked, not as the previous value's result; one that never changes the status text shows as unchanged: repeat it with real `fill` / `click`. A field in no `<form>` (a dialog built without one) answers with `error`: use real `fill` and `click` for each value. Many apps add the toast's container only while a toast shows, so an empty text before the submit is normal.

## Bug video (the clean-state repro)
```
playwright-cli -s=qa recording-start && playwright-cli -s=qa video-start '<out>/evidence/BUG-<n>.webm' --fps 10 && playwright-cli -s=qa video-show-actions --duration 200 --highlight-style 'outline: 3px solid red' --position top-right && playwright-cli -s=qa reload
playwright-cli -s=qa video-hide-actions; playwright-cli -s=qa video-stop && playwright-cli -s=qa recording-stop
```
- One call starts the recording, the video at 10 frames a second and the action labels (200 ms each), and reloads. `video-show-actions` names each action in the video and boxes its element, so the developer sees what was clicked and typed; if it fails (an older playwright-cli), run the call again without it.
- Between `reload` (or a `goto` to the start page) and `video-stop`: the repro steps with real `fill` / `click`. n = the number this bug will get (the highest in `<out>/bugs/` + 1).
- The bug didn't show again (SUSPECTED): keep the video and say in the draft that it shows the attempt that didn't hit.
- No `--cursor` option: `--cursor none` fails on 0.1.24 (`too many arguments`; `--no-cursor` fails too), so the pointer animation stays and slows each action by about 800 ms: keep the repro to a few steps. No videos for cases.

## Network evidence (a bug in an API call)
A call that failed, or that the server wrongly accepted: save what was sent and returned, while the browser is open, before step 9 (never for login, session, token or profile calls):
```
playwright-cli -s=qa requests --filter '<path regexp>' > '<out>/evidence/BUG-<n>-network.txt'; playwright-cli -s=qa request-body <#> >> '<out>/evidence/BUG-<n>-network.txt'; playwright-cli -s=qa response-body <#> >> '<out>/evidence/BUG-<n>-network.txt'
```
`<#>` is the call's number in `requests`. The file is scrubbed before the report links it and the filing command attaches it.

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

## Map the page's states and links (one call, read-only)
`qa-mem probe map` runs in the page and in each shown frame (frames of hosts outside `allowedHosts` left out); in explore mode page-start ran it and recorded what it found (`map`). Run it again when a state shows new content. It lists the page's same-host links and the triggers of in-page states (tabs, dialogs, menus, expanders), for the `states` and `transitions` you record. A shown, enabled button with no ARIA state is listed too (kind `button-by-word`; the buttons that share one test id are one state, with their count) when its text or test id holds an opener's word (create, add, new, edit, settings, views, filter, more) and no word of a button that acts at once (delete, remove, save, send, export, upload, download, import, sync, deploy, publish, share, apply, reset, clear, submit, activate): many apps open a dialog from a plain button. The name is a guess, so read what such a button did before you go on. Open the ones the card lists under UNVISITED STATES (explore mode); never follow a logout or delete link or open a delete, remove or sign-out state (the tool leaves them out). A link's query string is dropped: `/list?page=2` and `/list?sort=name` are the page `/list` (a query view that shows other content is an in-page state, not a page). A hash that is a route is kept (`/#/zones` and `/#/zones/12` are two pages); a plain anchor (`#top`) is the page itself.

## Look for broken output (one call, read-only)
page-start ran it as the page opened (`broken`); after each submit or big state change run `qa-mem probe broken` (explore and ticket mode alike): it runs in the page and in each shown frame (a frame's hits start `in frame <its prefix>`). It lists visible breakage the page doesn't report: `NaN`, `undefined`, `[object Object]` or `Invalid Date` in visible text (a fixed toast, modal or banner included: visibility comes from the element's box and style, not `offsetParent`, which is `null` for every `position: fixed` element), leaked template or i18n text (`{{code}}`, `${price}`, `{0}`, `errors.settings.save_failed`), a count that says `0 … shown` (check the request behind it), a value shown as the machine keeps it (a raw timestamp `2026-11-15T14:30:00Z`, an internal name `IN_PROGRESS`; the first two of each), a percentage over 100 (a part larger than its total: look for a filter or another page changing the total), broken images, a page wider than the window, a region still busy, controls with no accessible name, duplicate `id`s, and a visible button or field another element covers (a sticky bar or an overlay: `elementFromPoint` at its centre hits something else). Code blocks and text areas are skipped. Each hit is a lead, never a bug by itself: check it like any other result (oracle, 2/2 repro).

## Browser conditions: narrow window, dark mode, unsaved edits, uploads
Every hit is a lead: give it an oracle and repro it twice.

**Narrow window** (once per page, after the given cases). The broken-output probe at a phone's width (390x844); the tool puts the window size back, even when the probe fails:
```
qa-mem probe narrow
```
A page wider than the window, or a button or field another element covers, at phone width is a QUESTION (does this app support a window that narrow?) unless an AC, the card or `RULES:` says it does: then it is a bug (`ui-state`).

**Dark mode** (only when the brief's `FOCUS:` names dark mode, theme, colour scheme or contrast). `qa-mem probe dark` reads the text it can barely read in light, then dark, and clears the emulation (`ignores_dark_mode` true: the background is the same in both):
```
qa-mem probe dark
```
The page background is the same in both: the app ignores dark mode, which is not a bug (never ask for it). The background changed and text appears in the dark run that the light run didn't list (light text on a light panel, dark text on dark): a hybrid rendering bug (`ui-state`), with a screenshot in each scheme as evidence.

**Unsaved edits** (a page with an edit or create form; skip it on a form that saves as you type: that is a change). `fill` one field with a `qa-sdet-` value, then `click` a link that leaves the page (a menu entry or Cancel; never a delete link). The page then shows one of three things:
- A dialog: the output has `### Modal state` and `"confirm" dialog` (or `beforeunload`). Run `playwright-cli -s=qa dialog-dismiss` (it stays on the page) and read the field: it must still hold the value. Never `dialog-accept` here: it leaves the page and loses the edit, and a confirm you didn't expect may be a destructive one.
- A modal inside the page (`Discard changes?`): press its Cancel or Stay button, never Discard.
- No guard: the page is left and the edit is lost. Policy-dependent: a QUESTION unless an AC says unsaved changes are protected.

**Uploads** (a page with `<input type="file">`; uploads are the page's own feature, so skip it on a page where one could reach other users: `RULES:`). Click the input (or the button that opens it): the output shows `[File chooser]: can be handled by upload`. Then give it a fixture from the plugin's `<refs>/upload-fixtures/` (tiny, synthetic, no secrets), one per check, and read the page's answer:
```
playwright-cli -s=qa upload '<refs>/upload-fixtures/qa-sdet-empty.txt'
playwright-cli -s=qa upload '<refs>/upload-fixtures/qa-sdet-fake.pdf'
playwright-cli -s=qa upload '<refs>/upload-fixtures/qa-sdet-1x1.png'
```
- `qa-sdet-empty.txt` (0 bytes): refused with a clear message, unless an AC accepts empty files.
- `qa-sdet-fake.pdf` (plain text named `.pdf`): a page that promises PDFs must not take it on its name; the server answers a 4xx, not a saved "document" (check `requests`).
- `qa-sdet-1x1.png` (a valid 1x1 image): accepted or refused for a stated limit (minimum size, dimensions); the preview must not break.
Each upload that is saved creates a record, so an upload is a change (only under a `MAY CHANGE:` line that names it): name the record `qa-sdet-…` where the page lets you, and delete it in step 9 like any record you made. Never upload anything but these three files.

## Second tab or popup
A click that opens another tab (a report, a preview, a detached view): the tab opening is not the result. List the tabs, switch to the new one and read it; then close it and go back to tab 0, since every later command acts on the selected tab:
```
playwright-cli -s=qa tab-list; playwright-cli -s=qa tab-select 1; playwright-cli -s=qa --raw eval "document.title + ' | ' + location.href + ' | ' + document.body.innerText.slice(0, 200)"
playwright-cli -s=qa tab-close 1; playwright-cli -s=qa tab-select 0
```
Oracle: the new tab shows what was asked for, or it closed and the first tab says why. A tab still `about:blank` with nothing in it after the call behind it ended (`requests` in tab 0), and no message in the first tab, is a bug. Take the evidence image in the tab that shows the problem.

## Type key by key
`fill` sets a whole value at once and the batch eval sets it without a keystroke: both skip what typing does to a field made of parts (a time or date with its own hour and minute boxes, a masked number). Type it as a user does, then read what the field shows:
```
playwright-cli -s=qa click "<locator of the first part>"; playwright-cli -s=qa press Control+a; playwright-cli -s=qa press Backspace; playwright-cli -s=qa type '09'; playwright-cli -s=qa press Tab; playwright-cli -s=qa type '30'; playwright-cli -s=qa --raw eval "[...document.querySelectorAll('<css of the parts>')].map(e => e.value).join(':')"
```
Oracle: the field shows the time typed (`09:30`). A part that empties or resets while you type the next is a bug (`keyboard-a11y`), even when `fill` gives the right value.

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

## A control that moved
A toolbar control the card names that `find` doesn't show: before calling it missing, open the toolbar's overflow menu (`More`, `…`) and look there; toolbars move controls in and out with the window's width and with counts. Keep the card's locator (role and name); a snapshot ref is never saved. Dialogs stack: act in the top one by naming it, `getByRole('dialog', { name: 'Delete note' }).getByRole('button', { name: 'Delete' })` (a bare `Delete` matches every row's button too), and close them one at a time: Escape must close only the top layer and leave the form under it as it was. A menu or popover Escape leaves open: click its own trigger again, and if it stays, an element that does nothing (the page's heading); never a place on screen (`mousedown`).

## A grid that draws only the rows in view
A grid for long lists keeps a row's element and moves it as you scroll: the rows in the page's markup are in the order the grid made them, not the order shown, and only the ones in view exist. Before judging a sort or an order, read the rows by their place on screen (in the page and each shown frame):
```
qa-mem probe rows '<css of a row>'
playwright-cli -s=qa --raw eval "JSON.stringify([...document.querySelectorAll('<css of a row>')].map(r => [r.getBoundingClientRect().top, r.textContent.trim().slice(0, 60)]).sort((a, b) => a[0] - b[0]).map(x => x[1]))"
```
The second line is the same read by hand (the tool reads the shown frames too).
- An order that is wrong only in the markup is no bug. To judge more rows than the view holds, scroll the grid and read again; the count the grid states (`1-20 of 65`) says how many there are.
- A cell is found by its column, never by its place in the row: columns move, hide and are drawn out of order too. Use the attribute the grid gives a cell for its column (`[col-id="speed"]`, `[data-field="speed"]`), and save its locator that way, never with `nth`.

## Server-boundary probes (no secrets read)
A limit the page enforces is not proof the server does: `max`, `required`, a `<select>` list and a disabled button stop a value before it is sent. Test the server in this order; `curl` carries no sign-in, and the guard denies an `eval` that calls `fetch` with a written-out POST, PUT, PATCH or DELETE, or uses `XMLHttpRequest` or `sendBeacon`. A form submitted from an `eval` is a change like any other: only under a `MAY CHANGE:` line.

**1. Bypass the page's own checks, then submit through the UI** (no flag; the submit is a change: only under a `MAY CHANGE:` line that names it, else a `not_tested` line, `needs_setup`). The app's own signed-in client sends the request, whatever its auth scheme. One eval relaxes the form, sets one value (a number past `max`, a decimal, `   `, text past `maxlength`, a value outside a `<select>`'s list) and submits it; use `qa-sdet-` text for a text field. The record it creates, if the server accepts it, is deleted in step 9:
```
playwright-cli -s=qa --raw eval "(() => { const f = document.querySelector('form'), el = f.querySelector('[name=speed]'), v = '131';
  f.noValidate = true;
  for (const e of f.elements) for (const a of ['max', 'min', 'maxlength', 'minlength', 'required', 'pattern', 'step', 'readonly']) e.removeAttribute(a);
  if (el.tagName === 'SELECT' && ![...el.options].some(o => o.value === v)) el.add(new Option(v, v));  // an option the list doesn't offer
  const proto = {INPUT: HTMLInputElement, TEXTAREA: HTMLTextAreaElement, SELECT: HTMLSelectElement}[el.tagName].prototype;
  Object.getOwnPropertyDescriptor(proto, 'value').set.call(el, v);  // the native setter: React inputs too
  el.dispatchEvent(new Event('input', {bubbles: true})); el.dispatchEvent(new Event('change', {bubbles: true}));
  f.requestSubmit();
  return 'sent ' + el.name + '=' + v; })()"
playwright-cli -s=qa requests --filter '/api/' | tail -40
playwright-cli -s=qa response-body <#> | head -c 4000
```
- The value the UI refuses must be refused by the server too: a 4xx with an error and no record. A 2xx, a saved record (reload and read it), or a 500 is a bug (boundary / invalid-format / empty-null). Say in the draft that the page's check was bypassed, with the request body and status (`BUG-<n>-network.txt`).
- If the page puts the attribute back on re-render, this one call is still enough: it sets and submits in the same call. A form with no `<form>` element (a button that calls the API): relax the inputs, then `click` the real button.

**2. Read with `qa-mem api-probe`** (every run). One request from the signed-in browser: it prints `{status, ok, headers, body}`, with contract headers only and a scrubbed body cut at 4000 characters, and counts as one browser command:
```
qa-mem api-probe GET '<qaBaseUrl>/api/zones/<id>'
qa-mem api-probe OPTIONS '<qaBaseUrl>/api/zones'
qa-mem api-probe GET '<qaBaseUrl>/api/admin/stats'
```
- Check what the UI hides: the status, `content-type` (JSON, not an HTML error page), `cache-control` and `etag` on data, `location` after a create, and `allow`. An endpoint the card lists for another page or for no page (`page *`) that answers 200 with data to this role while the AC says it is restricted is a `permissions` bug; with no AC it is a QUESTION.
- It refuses login, session and token paths, the user's own profile paths (`/me`, `/profile`), credential headers, method-override headers (`X-HTTP-Method-Override` and the like), a `_method` parameter, and a URL outside `allowedHosts`. A 401 or 403 on an app that attaches its token in JavaScript only means the probe has no token: add a `not_tested` line, category `needs_setup`, and use the UI route (1) instead. Never a bug. A URL on the host of a module the page shows in a frame is sent from inside that frame. A failure that says `sent from <host> to another host` is the browser's cross-origin rule, not the app: open a page that shows a frame of that host and probe again, or write the same `not_tested` line. Never a bug.

**3. Writes with `qa-mem api-probe`, only when the brief says `api_writes: yes`** (otherwise the tool refuses them). One mass-assignment probe per write endpoint, on a record you created this run: add one field the form never sends (the read-only fields a GET of the record shows: `approved`, `status`, `role`, `createdBy`, `id`), then read the record back. The tool allows a POST only with a `qa-sdet-` value in the body and only to a collection (`/zones`, also under a parent id: `/projects/7/zones`): a POST whose last path segment is a record id (digits, a UUID or a long hex id), or an action word right after one (`/zones/42/archive`), is refused. A PUT, PATCH or DELETE goes only to a record that shows `qa-sdet-` (it reads the record first, so each costs 2 browser commands). A bulk or list URL is refused:
```
qa-mem api-probe POST '<qaBaseUrl>/api/zones' --json '{"name": "qa-sdet-zone-1", "speedLimit": 50, "approved": true}'
qa-mem api-probe GET '<qaBaseUrl>/api/zones/<id>'
qa-mem api-probe DELETE '<qaBaseUrl>/api/zones/<id>'
```
- A stored extra field (`approved` true although the form can't set it) is a bug (permissions); a malformed body or a wrong `--content-type text/plain` that gives 500 instead of 400 or 415 is another. Delete what you created in step 9 the same way (`DELETE`), or list it as `Left in the app:`.

**HTML-encoding canary** (harmless markup, entered through the UI like any value; the save is a change like any other): type `qa-sdet-canary <b>b</b> & &amp; "q"` in a text field, save, then read it back where it is shown (the list, the detail page, a toast):
```
qa-mem probe canary 'qa-sdet-canary'
playwright-cli -s=qa --raw eval "JSON.stringify([...document.querySelectorAll('body *')].filter(e => e.textContent.includes('qa-sdet-canary') && ![...e.children].some(c => c.textContent.includes('qa-sdet-canary'))).slice(0, 5).map(e => ({tag: e.tagName, text: e.textContent.slice(0, 80), injected: e.querySelectorAll('b').length})))"
```
The second line is the same read by hand (the tool reads the shown frames too).
It must show the text as typed (`<b>b</b> & &amp; "q"`) and `injected` 0. A `<b>` element built from it (`injected` above 0, bold text) is unescaped output; `&amp;amp;` or `&lt;b&gt;` shown as text is double-encoding. Never a `<script>` tag or an event handler.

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
