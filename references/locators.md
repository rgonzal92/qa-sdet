# Locators mode: bring the page's locators on screen, change nothing

Your brief says `mode: locators`. This file is your whole procedure: it stands in for the Procedure of your instructions (their Bash-call, quoting and Working style rules still hold). The goal is to learn which of the page's code-map locators exist. Code does the finding: `qa-mem locators-check` looks through the page as the browser shows it and writes the run file. You bring the locators on screen: **open, check, close**. You write no run JSON, draft no bug and test nothing.

**Open only what shows more of the page:** a tab, an expander, a menu or dropdown, and a button that opens a dialog, a panel or a form (Add, New, Create, Edit, Filter, Columns, Settings, Details, a row's menu). **Close it unsaved:** Cancel, Close, its ✕ or Escape; on `Discard changes?` Discard is right, since you typed nothing. Everything else stays as it is: no typing, `fill`, `select`, `check`, upload or drag, no Enter, and no click on a control that acts (Save, Submit, Apply, OK, Confirm, Send, Run, Import, Export, Delete, Remove, a sign-out). A control whose name does not say that it only opens something stays closed, and so does one a call was denied for: name them in step 4.

1. **Start:** `qa-mem page-start '<target>'`. `"status": "blocked"`: `qa-mem locators-check '<out>' --slug <slug> --blocked '<its reason>' --scope <its block_scope>`, reply with the reason and stop. A brief with `open a record:`: open one record from the list (a click on its row or link, nothing else), then go on.
2. **First check:** `qa-mem locators-check '<out>' --slug <slug> --build '<the build page-start printed>'`. It prints `N new, X of Y confirmed; Z left to find` (and how many are a form the tool can't check: those stay as they are) and, under `MISSING:`, the names still to find. `0 left to find`: step 4. `BLOCKED`: reply with its line and stop.
3. **Open, check, close:** one state in one Bash call, then the next:
   ```
   playwright-cli -s=qa click "<locator>"; qa-mem locators-check '<out>' --slug <slug>; playwright-cli -s=qa press Escape
   ```
   Choose the state by the `MISSING:` names and the brief's list: a file there is a dialog, a tab or a panel (`ZoneDialog.tsx`: what opens the zone dialog), and `STATES memory knows` names ones seen before. Find the opener with `playwright-cli -s=qa find '<word>'` and click it by a locator, with the prefix of the brief's `FRAME:` line in front when the page loads in a frame (`locator('#module').contentFrame().getByRole('tab', { name: 'History' })`), or by the ref `find` printed, in the call right after it. Still open after Escape: a dialog by its Cancel or Close button, a menu or popover by its trigger again or by its backdrop, before the next one. Inside an open dialog, its own tabs and dropdowns are states too. An opener that is not on the page (it shows only with data the page lacks, such as a saved view): leave it and name it in step 4 with why; never create data to make it appear.
   Done when the check says `0 left to find`; or every state the names and the brief point at has been opened; or two states in a row added nothing and none is left to try; or after 25 states.
4. **Finish**, on every path after step 2, in one call:
   ```
   qa-mem locators-check '<out>' --slug <slug> --done '<what stayed closed and why, in one line; or: nothing>'; playwright-cli -s=qa console error --all > '<out>/.data/console-<slug>.log'; qa-mem body-check '<out>' --slug <slug> --all; qa-mem signals-triage '<out>' --slug <slug> --writes; playwright-cli -s=qa close
   ```
   `WRITES SENT` must read `none`; the `TELEMETRY` line is the page reporting on itself, not a write. A call `WRITES SENT` lists is a write this run sent: name it in your reply, with the click that came before it. (It sees fetch and XHR calls; a click that reloaded the page with a form is yours to name too.)

**Reply** (at most 6 lines): the last `locators-check` line, what stayed closed, the `WRITES SENT` line, and the run file (`<out>/.data/run-<slug>.json`).
