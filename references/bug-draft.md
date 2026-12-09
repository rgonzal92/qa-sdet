# A bug: severity, draft, repro spec, hash

Severity (impact, not looks): **CRITICAL** security hole, data loss or corruption, core function down. **HIGH** main workflow blocked, wrong data saved or shown, the server allows a forbidden action. **MEDIUM** broken with a workaround, or limited scope. **LOW** minor, no data impact.

Per CONFIRMED or SUSPECTED bug write `<out>/bugs/BUG-<n>.md`, `<out>/repro/BUG-<n>.spec.ts` and the evidence image (tips file). The user files the draft with `--description-file`, so the whole file becomes the Jira description:
- Title: what breaks and where.
- Step 1 opens the full URL (`qaBaseUrl` + the concrete path), never a bare `/path`. Browser = the config `browser`.
- No secrets or personal data in the draft or the spec: no passwords, tokens, cookies, auth headers, keys; no names, emails, phone numbers or plates of real people (write "a user's email", or use a `qa-sdet-` record you made).
- No filing command in the draft: the skill prints it for the user.
- **Hash:** the one `qa-mem bug-match '<route>' '<symptom>'` printed (`NEW BUG …: hash …`, with the draft's BUG-<n>; `qa-mem hash` gives the same); `<route>` is the page where the bug shows (the bug's `route` you record) and the symptom is the one you put there too. Single quotes; a `'` in the symptom is written `'\''`. A regression's draft (a PREVIOUSLY FIXED bug back) gives the fixed bug's hash instead, the one its run file entry carries.

```
# <Short title: what breaks, where>

**Classification:** CONFIRMED | SUSPECTED · **Severity:** HIGH · **Env:** <qaBaseUrl> · **Route:** /path · **Build:** <build> · **Browser:** <browser>
**Ticket:** <KEY or none> · **Case:** <each TC-n that failed on it (TC-3, TC-6), or none> · **Repro:** 2/2 · **Found:** <date> · **qa-mem hash:** <hash>

## Steps
1. Open <qaBaseUrl>/<concrete path>
2. …

## Expected
<what should happen> — **Oracle:** <AC-x: "<the AC's text, quoted>" | rule | invariant>

## Actual
<what happened, exact text and values>

## Impact
<who is hurt and how>. <SEVERITY>: <the severity line above that matches>.

## Evidence (attach these files to the Jira item: the local links below don't open from Jira)
- Screenshot: BUG-<n>.png ![BUG-<n>](../evidence/BUG-<n>.png) (red box marks the problem; list any additional BUG-<n>-<slug>.png)
- Video: BUG-<n>.webm (../evidence/BUG-<n>.webm), the 60 fps clean-state repro with visible cursor (SUSPECTED: the attempt that didn't show it)
- Network: `<METHOD> <path>` → <status> (redacted); the request and response bodies: BUG-<n>-network.txt (../evidence/BUG-<n>-network.txt), when it was an API call (tips file, "Network evidence")
- Console: <message>
- Console image (a bug that is a console error: tips file, "Evidence image"): BUG-<n>-console.png ![BUG-<n> console](../evidence/BUG-<n>-console.png); when `qa-mem console-card` made none (`made` false), end the Console line with `(no console image: Pillow is not installed)` instead
- Repro spec: BUG-<n>.spec.ts (../repro/BUG-<n>.spec.ts); run it with `BASE_URL=<qaBaseUrl> STORAGE_STATE=<a signed-in storage state file> npx playwright test BUG-<n>.spec.ts` (STORAGE_STATE only when the app needs a sign-in)
- API repro (only for a bug in an API call: a 4xx/5xx, or the server accepting what it must refuse): `curl -s -X <METHOD> '<qaBaseUrl><path>' -H 'Content-Type: application/json' -H 'Authorization: <TOKEN>' -d '<the request body, secrets and personal data replaced>'`, with `<TOKEN>` as written, never a real value

## Notes
<possible cause, clearly a hypothesis; related pages>
```

An AC oracle quotes the AC's own words (the brief's "Acceptance criteria" lines), not a rule read into it. A behaviour an open plan question WITHOUT an assumption asks about is a QUESTION naming it, never a bug; when an open plan question carries an `assumption`, a failure against that assumption is a `SUSPECTED` bug citing `Q<n>`, never `CONFIRMED`. `qa-mem audit-bugs` flags an AC oracle without the AC's quoted words, a draft whose `Case:` names a case resting on an open question with no assumption, and a `CONFIRMED` draft resting on an open question's assumption.

Repro spec: the recorded code with locators from the card or `generate-locator` (role, label, test id). First lines:
```ts
import { test, expect } from '@playwright/test';
test.use({ baseURL: process.env.BASE_URL ?? '<qaBaseUrl>',
  ...(process.env.STORAGE_STATE ? { storageState: process.env.STORAGE_STATE } : {}) });
```
Use a relative `page.goto('<path>')` with the concrete path you visited (`/incidents/4521`, not `/incidents/:id`), and wait for elements, not `waitForTimeout`. Replay what a person did: `.click()` then `.pressSequentially('<text>')` for typed text (`.fill()` only for a value no key sets, a color or date input), `.press()`, `.hover()`, `.dragTo()`; never `{ force: true }`, `.dispatchEvent(` or a script submit (`requestSubmit`, the native value setter) unless the draft says why (a server-boundary probe past a clamped field). A bug on a `qa-sdet-` record you created (step 9 deletes it): start on its create or list page and create a new `qa-sdet-` record in the spec, never `goto` the deleted record's path. End with an assertion (`expect(`) of the **expected** behaviour, so the spec fails while the bug exists. `qa-mem audit-bugs` checks drafts and specs against this file.
