# playwright-cli in a ticket run

Every command starts `playwright-cli -s=qa <cmd>`. Move with `goto` and a full URL, never `open` or `qa-mem browser-open`.

## A page inside a frame
**A page inside a frame**: an eval reads the top document; aim it at the frame's root by the card's `FRAME:` prefix (or a `f1e…` ref): `--raw eval "el => (<the script>)" "locator('#module').contentFrame().locator(':root')"`. A locator naming its frame works as written (never put in `$F`); `run-cases` frames a bare one; else act by the `find` ref.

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

## Evidence image (bug or case)
Only a bug, a FAIL, or a case BLOCKED on the page (`--blocked-by` setup, compatibility, sign-in, page, bug or person) gets an image; never a PASS. Bug: after `recording-stop`. Case: while the failing or blocking state shows (before closing dialogs/menus).
```
qa-mem evidence '<out>/evidence/<BUG-n or TC-n>.png' --selector '<css>' --label '<the label>'
```
- Targets: repeatable `--selector`/`--locator` (adds brief `FRAME:`)/`--ref`, or `--no-box`. Never `--hires`/`--full-page`.
- Label: specific (`Saved at 131 km/h; max is 130`; `TC-<n>: no zone to edit`); generic ones (`Test result`, `ok`) fail. `BUG-*.png` and `--keep-raw` keep a raw copy.
- Denied or exit 1: fix the target, retry; only then `playwright-cli -s=qa screenshot --filename='<png>'` (pass `--unannotated` to `qa-mem case`). No image: `--evidence-error '<why>'`. `highlight` draws no label: say so in `actual`.
- Console error: `qa-mem console-card '<out>/evidence/BUG-<n>-console.png' --match '<its message>'` (`made` false or exit 1: say so on Console).

## Error bodies: disguised failures and leaks (step 9, or when a call looks wrong)
`qa-mem body-check '<out>' --slug <slug> --all` reads the bodies of GraphQL and RPC calls, and of one write and one failed call per endpoint and status (`left` above 0: run it again); a navigation drops them, so run it right after a write (`no body left` is never clean). Triage lists a bad body until a draft or `notes` names the call (GraphQL by its operation, `POST /graphql#SaveNote`, also in `endpoint`). Bugs, even under a 200:
- a 2xx failure: `error`, `errors`, `success` or `ok` false, `status` `error`, a non-empty `userErrors`, an HTML page on an API call;
- a batch item that failed and the page doesn't say so;
- a leak, any status: a stack trace, a SQL error, a debug page (HIGH when it names tables or paths);
- a 5xx on bad input (it needs a 4xx with a message).

## Cases from one script
- Step: `playwright-cli` args (no file option); check (`read` text/value/visible/count, `expect`, `timeout` ≤ 8 s; `text` is what a person sees, a select's chosen option and a field's value too, and `expect` is contained in it as a whole word or number: `13` is not in `130`); capture `{"capture": "<slug>", "target"?: "<locator>"|[...], "label": "<text>"}` saves `TC-<n>-<slug>.png` (its own slug, ≤ 60 chars) before a dialog closes. ≤ 10 cases × 25 steps.
- `["type", "<locator>", "<text>"]` clicks, clears, types keys (`--append`, `--submit`); `fill` refused. Also `drag`, `mousewheel`, `keydown`, `keyup`, `go-forward`.
- Quoting: locator `'`→`\"`, text `'`→`'\''`, `$` stays.
- Judge by printed values; record joined by `;`. A failed step saves `scratch/TC-<n>-fail.yml`; a failed case saves `TC-<n>.png` (`image_error:` fails nothing); a passing case keeps no image, its `capture` images (an earlier call's too) removed. `not finished: time cap`: the call's cap cut that check, no result; run the case again.
- Each case reloads `target`: its steps open any dialog.
- `MAY CHANGE:`: one case a call, by locator, never ref.

## Case, record, finish
Given-case ids only. FAIL, and BLOCKED on the page (`--blocked-by` setup, compatibility, sign-in, page, bug or person): its `evidence/TC-<n>*.png` count by name (FAIL `--bug BUG-<m>`: `--evidence` its `BUG-<m>.png`), or `--evidence-error '<why>'`. PASS, QUESTION and other BLOCKED: no image. Add repeatable `--check '<what was checked>'` (2–4 concise bullets of actual execution; never on NOT_RUN). BLOCKED: `--blocked-by` (step 5).

## In playwright-cli-tips.md, when you need it
Grep it for `^## `; Read one section by offset and limit: "Bug video", "Network evidence", "Server-boundary probes", "Look for broken output", "Human-like interaction and exceptions", "Type key by key", "Keyboard-only accessibility", "Browser conditions".
