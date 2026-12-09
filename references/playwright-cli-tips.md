# playwright-cli: cheap and fast

Every command starts `playwright-cli -s=qa <cmd>`. page-start opened the browser: move with `goto` and a full URL (`qaBaseUrl` + path), never `open` or `qa-mem browser-open` (they restart it and lose the history step 9 saves); leave it open. `--raw` prints only the value.

**A page inside a frame**: an eval reads the top document; aim it at the frame's root by the card's `FRAME:` prefix (or a `f1e…` ref): `--raw eval "el => (<the script>)" "locator('#module').contentFrame().locator(':root')"`. A locator naming its frame works as written (never put in `$F`); `run-cases` frames a bare one; else act by the `find` ref.

## Human-like interaction and exceptions
- **Text:** typed key by key (`press Control+a` and `press Backspace` clear it); in a step script `["type", "<locator>", "<text>"]` (`--append` keeps the text).
- **Pointer:** `click`, `dblclick`, `hover`, `drag <from> <to>`, `check`, `select`. To scroll a list: `hover` it, then `mousewheel 0 300`. A control a click can't reach (covered, disabled, off screen) is a finding: never go round it.
- **Keys:** `press Enter`, `Escape`, `Tab`, arrows; hold one with `keydown Shift` … `keyup Shift`, or `click "<locator>" --modifiers Shift`.
- **Never** `{ force: true }`, an `eval` that clicks, submits, sets `.value` or dispatches events, or `mousedown` at a point.

Setup is not the check: a step that only reaches the behaviour under test may take the quick way. Exceptions, each named in `notes`: a native `<input type="color">`, `date`, `time`, `month`, `week` or `range` (`fill` it); a prerequisite the case doesn't check; a value the page's script clamps ("Server-boundary probes"); read-only evals.

## Bug video (the clean-state repro)
```
playwright-cli -s=qa reload && playwright-cli -s=qa recording-start && playwright-cli -s=qa video-start '<out>/evidence/BUG-<n>.webm' --size 1280x800 --fps 60 && playwright-cli -s=qa video-show-actions --duration 800 --position top-right --highlight-style 'outline: 3px solid red' --point-style 'width: 18px; height: 18px; border-radius: 50%; background: rgba(224,0,0,0.45); border: 2px solid #e00000'
playwright-cli -s=qa video-hide-actions; playwright-cli -s=qa video-stop && playwright-cli -s=qa recording-stop
```
Reload/open preconditions first. Run line 1, chain repro steps in one Bash call (`&&`) ending `&& sleep 1.5` (smooth 60 fps cursor, click pulse, 1.5 s defect hold), then line 2; take `qa-mem evidence` after `recording-stop`. Older playwright-cli: drop `video-show-actions`, add `--cursor` on `video-start`. SUSPECTED: keep video, note in draft. Bugs only; never passing cases.

## Network evidence (a bug in an API call)
A call that failed, or that the server wrongly accepted (`<#>`: its number in `requests`), before step 9:
```
playwright-cli -s=qa requests --filter '<path regexp>' > '<out>/evidence/BUG-<n>-network.txt'; playwright-cli -s=qa request-body <#> >> '<out>/evidence/BUG-<n>-network.txt'; playwright-cli -s=qa response-body <#> >> '<out>/evidence/BUG-<n>-network.txt'
```

## Error bodies: disguised failures and leaks (step 9, or when a call looks wrong)
`qa-mem body-check '<out>' --slug <slug> --all` reads the bodies of GraphQL and RPC calls, and of one write and one failed call per endpoint and status (`left` above 0: run it again); a navigation drops them, so run it right after a write (`no body left` is never clean). Triage lists a bad body until a draft or `notes` names the call (GraphQL by its operation, `POST /graphql#SaveNote`, also in `endpoint`). Bugs, even under a 200:
- a 2xx failure: `error`, `errors`, `success` or `ok` false, `status` `error`, a non-empty `userErrors`, an HTML page on an API call;
- a batch item that failed and the page doesn't say so;
- a leak, any status: a stack trace, a SQL error, a debug page (HIGH when it names tables or paths);
- a 5xx on bad input (it needs a 4xx with a message).

## Map the page's states and links (one call, read-only)
`qa-mem probe map` (explore mode: page-start's `map`) lists same-host links and state triggers (a menu's opener, not its items), for `states` and `transitions`; a `button-by-word` is only named like an opener: check what it did. Run it again when a state shows new content.

## Look for broken output (one call, read-only)
`qa-mem probe broken` (page-start's `broken`) lists visible breakage (`NaN`, raw values, overflow, unnamed controls, …). A `0 … shown` count: check its request. Each hit is a lead: give it an oracle and repro it twice.

## Browser conditions: narrow window, dark mode, unsaved edits, uploads
Each hit is a lead: give it an oracle and repro it twice.
- **Narrow window** (once per page, after the cases): `qa-mem probe narrow`. A layout hit is a QUESTION (is that width supported?), or a bug (`ui-state`) when an AC, the card or `RULES:` supports it.
- **Dark mode** (only when `FOCUS:` names dark mode, theme, colour scheme or contrast): `qa-mem probe dark`. Text unreadable only in dark is a bug (`ui-state`), with a screenshot in each scheme; `ignores_dark_mode` is fine.
- **Unsaved edits** (a form that doesn't save as you type): type a `qa-sdet-` value, then `click` a link that leaves (a menu entry or Cancel, never a delete link). A browser dialog (`### Modal state`): `playwright-cli -s=qa dialog-dismiss`, and the value must still be there; never `dialog-accept`. A modal in the page: Cancel or Stay, never Discard. No guard: a QUESTION unless an AC protects unsaved edits.
- **Uploads** (unless `RULES:` says uploads reach other users): click the `<input type="file">` (`[File chooser]` shows), give one fixture per check, read the answer. A saved upload is a change: name it `qa-sdet-…` if you can, delete it in step 9. Upload no other file.
```
playwright-cli -s=qa upload '<refs>/upload-fixtures/qa-sdet-empty.txt'
playwright-cli -s=qa upload '<refs>/upload-fixtures/qa-sdet-fake.pdf'
playwright-cli -s=qa upload '<refs>/upload-fixtures/qa-sdet-1x1.png'
```
Expected: the empty file refused with a clear message (unless an AC accepts it); the fake PDF refused where PDFs are promised (a 4xx, nothing saved); the PNG accepted (the preview holds) or refused for a stated limit.

## Second tab or popup
The tab opening is not the result: read it, close it, go back to tab 0 (commands act on the selected tab):
```
playwright-cli -s=qa tab-list; playwright-cli -s=qa tab-select 1; playwright-cli -s=qa --raw eval "document.title + ' | ' + location.href + ' | ' + document.body.innerText.slice(0, 200)"
playwright-cli -s=qa tab-close 1; playwright-cli -s=qa tab-select 0
```
It must show what was asked for, or close with a reason in the first tab. Still `about:blank` after its call ended (`requests` in tab 0), with no message: a bug (evidence image in that tab).

## Type key by key
`fill` skips what typing does in a field of parts (hours, minutes), a mask, an autocomplete or a counter:
```
playwright-cli -s=qa click "<locator of the first part>"; playwright-cli -s=qa press Control+a; playwright-cli -s=qa press Backspace; playwright-cli -s=qa type '09'; playwright-cli -s=qa press Tab; playwright-cli -s=qa type '30'; playwright-cli -s=qa --raw eval "[...document.querySelectorAll('<css of the parts>')].map(e => e.value).join(':')"
```
It must show `09:30`. A part that resets as you type the next, or suggestions a key behind, is a bug (`keyboard-a11y`), even when `fill` works.

## Keyboard-only accessibility
`qa-mem probe keyboard` presses only Tab and Shift+Tab (nothing is saved): run it on the page and with each dialog or drawer open. Each item it lists is a lead (`keyboard-a11y`) to repeat by hand. Then, keys only: `press Enter` and `press Space` on a focused control do what a click does; arrows move in menus, tab lists, radio groups and grids; `press Escape` closes only the top layer, and focus returns to its opener:
```
playwright-cli -s=qa press Escape && playwright-cli -s=qa --raw eval "document.activeElement.outerHTML.slice(0, 120)"
```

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

## Pre-checks and transient states
Before acting on a case with `Component profile` `Compatibility:` or `Preconditions:` (read-only, never login, session, token or profile calls):
- Check software version and capability booleans via the detail/info view or the page's already-fetched detail response (stored and device-reported software versions can differ):
```
playwright-cli -s=qa requests --filter '/graphql' | tail -20
playwright-cli -s=qa response-body <#> | jq '.data'
```
- **UI gate modes:** missing permission hides the control (deep-links may still show it); missing capability/version disables a tab with no tooltip or silently drops ineligible records from pickers; edit mode can also disable sibling tabs (leave edit mode before calling a tab capability-disabled); server dry-run validation returns inline field/form errors after selection.
- **Transient & cached state:** capture vanishing toasts or live status updates in the action's single call ("Settled, not just loaded"). After switching records in a secondary editor, reload if cached version/schema state from the prior record persists.
- **A live action's start and end:** note the state the target shows before the action. When it ends in another state than the case expects, record what was set and what it showed as a `precondition` fact (run-json.md, `facts`): the next plan reads it as what the action needs.

## A control that moved
Not found: open the toolbar's overflow menu (`More`, `…`) before calling it missing; keep the card's locator. Stacked dialogs: act in the top one by name (`getByRole('dialog', { name: 'Delete note' }).getByRole('button', { name: 'Delete' })`); Escape closes only the top one. A menu Escape leaves open: click its trigger again, or an inert element.

## A grid that draws only the rows in view
Such a grid reuses row elements as you scroll, out of order: an order wrong only in the markup is no bug. Before judging a sort, read rows by their place on screen (the second line does it by hand):
```
qa-mem probe rows '<css of a row>'
playwright-cli -s=qa --raw eval "JSON.stringify([...document.querySelectorAll('<css of a row>')].filter(r => r.getClientRects().length).map(r => [r.getBoundingClientRect().top, r.textContent.trim().slice(0, 60)]).sort((a, b) => a[0] - b[0]).map(x => x[1]))"
```
Its total is the range it prints (`41-60 of 65`): a row is missing only after a search or a scroll to it. Find a cell by its column attribute (`[col-id="speed"]`), never its place or `nth`.

## Server-boundary probes (no secrets read)
The server must hold each limit the page enforces (`max`, `required`, a `<select>` list, a disabled button). Never `curl` (no sign-in); the guard denies an `eval` that writes via `fetch`, `XMLHttpRequest` or `sendBeacon`.

**1. Lift the page's checks, then send through the UI** (a change): lift them, type the value (past `max`, a decimal, `   `, past `maxlength`; a `<select>`: `select` the added value), click the real Save:
```
playwright-cli -s=qa --raw eval "(() => { const f = document.querySelector('form'), el = f.querySelector('[name=speed]'), v = '131';
  f.noValidate = true;
  for (const e of f.elements) for (const a of ['max', 'min', 'maxlength', 'minlength', 'required', 'pattern', 'step', 'readonly', 'disabled']) e.removeAttribute(a);
  if (el.tagName === 'SELECT' && ![...el.options].some(o => o.value === v)) el.add(new Option(v, v));
  return 'lifted ' + f.elements.length + ' fields'; })()"
playwright-cli -s=qa click "<locator of the field>" && playwright-cli -s=qa press Control+a && playwright-cli -s=qa press Backspace && playwright-cli -s=qa type '131' && playwright-cli -s=qa click "<locator of Save>"
playwright-cli -s=qa requests --filter '/api/' | tail -40
playwright-cli -s=qa response-body <#> | head -c 4000
```
The server must refuse it (a 4xx, no record). A 2xx, a saved record (reload and read) or a 500 is a bug; the draft says the check was lifted. No `<form>`: lift each input's limits. Only if the page's script clamps the keys or keeps Save disabled (an exception: say so in `notes` and the draft), submit by script:
```
playwright-cli -s=qa --raw eval "(() => { const el = document.querySelector('[name=speed]'), v = '131';
  const proto = {INPUT: HTMLInputElement, TEXTAREA: HTMLTextAreaElement, SELECT: HTMLSelectElement}[el.tagName].prototype;
  Object.getOwnPropertyDescriptor(proto, 'value').set.call(el, v);
  el.dispatchEvent(new Event('input', {bubbles: true})); el.dispatchEvent(new Event('change', {bubbles: true}));
  el.form.requestSubmit(); return 'sent ' + el.name + '=' + v; })()"
```

**2. Read with `qa-mem api-probe`** (every run): `qa-mem api-probe GET '<qaBaseUrl>/api/zones/<id>'` (or `OPTIONS`) sends one request from the signed-in browser. Check status, `content-type` (JSON, not HTML), `cache-control`, `etag`, `location`, `allow`. Data a role gets that its AC forbids: a `permissions` bug (no AC: a QUESTION). A 401 or 403 when the app adds its token in JavaScript, or `sent from <host> to another host` (probe from a page framing that host): `not_tested`, `needs_setup`; use 1.

**HTML-encoding canary** (a change): save `qa-sdet-canary <b>b</b> & &amp; "q"` in a text field, then run `qa-mem probe canary 'qa-sdet-canary'` where it shows. `injected` above 0: unescaped output; `&amp;amp;` or `&lt;b&gt;` shown: double-encoding. Never a `<script>` tag or an event handler.

## Evidence image (bug or case)
Only a bug, a FAIL, or a case BLOCKED on the page (`--blocked-by` setup, compatibility, sign-in, page, bug or person) gets an image; never a PASS. Bug: after `recording-stop`. Case: while the failing or blocking state shows (before closing dialogs/menus).
```
qa-mem evidence '<out>/evidence/<BUG-n or TC-n>.png' --selector '<css>' --label '<the label>'
```
- Targets: repeatable `--selector`/`--locator` (adds brief `FRAME:`)/`--ref`, or `--no-box`. Never `--hires`/`--full-page`.
- Label: specific (`Saved at 131 km/h; max is 130`; `TC-<n>: no zone to edit`); generic ones (`Test result`, `ok`) fail. `BUG-*.png` and `--keep-raw` keep a raw copy.
- Denied or exit 1: fix the target, retry; only then `playwright-cli -s=qa screenshot --filename='<png>'` (pass `--unannotated` to `qa-mem case`). No image: `--evidence-error '<why>'`. `highlight` draws no label: say so in `actual`.
- Console error: `qa-mem console-card '<out>/evidence/BUG-<n>-console.png' --match '<its message>'` (`made` false or exit 1: say so on Console).
