# run-<slug>.json and `qa-mem record`

The tool writes `<out>/.data/run-<slug>.json`: `qa-mem case` records a case, `qa-mem record '<out>' --slug <slug> '<fragment>'` merges a JSON object of the fields below, `qa-mem finish` closes the run (step 9). Quote the fragment as Working style says; a `"` inside a JSON string is `\"`. Text: at most 300 characters (`notes` 1500).

```json
{
  "status": "BLOCKED", "block_scope": "page | session | browser",
  "stop_reason": "saturated | charter_complete | diminishing_returns | blocked",
  "summary": "one line", "notes": "what you explored", "env": {"context": "site North; role editor"},
  "questions": [{"text": "for the product owner", "status": "open | resolved", "answer": "when resolved", "assumption": "what you took as true meanwhile"}],
  "not_tested": [{"category": "safety | out_of_scope | not_reached | needs_setup | heuristic | other", "text": "what and why"}],
  "changes": ["created zone qa-sdet-zone-1; deleted in step 9"],
  "leads": [{"route": "/zones/:id", "kind": "shared-endpoint|sibling-field|child-route|signal|state", "target": "…", "reason": "…", "priority": "HIGH|MEDIUM"}],
  "plugin_feedback": ["…"],
  "facts": [{"kind": "rule|flow|api|validation|precondition|note", "text": "verified", "source": "observed|AC|PROJ-1234"}],
  "locators": [{"name": "Save button", "locator": "getByRole('button', { name: 'Save' })"}],
  "coverage": [{"target": "Speed limit field", "heuristic": "boundary", "result": "pass|fail|blocked"}],
  "states": [{"key": "tab: Scheduled", "kind": "tab|dialog|drawer|wizard-step|query-view", "trigger": "<locator>", "status": "visited|unvisited|blocked"}],
  "transitions": [{"to": "/incidents/4521", "trigger": "row click", "sample_path": "/incidents/4521", "kind": "link|nav|detail-row"}],
  "bugs": [{"route": "/form", "title": "…", "symptom": "as given to bug-match", "hash": "only for a re-sighting", "severity": "HIGH",
            "classification": "CONFIRMED", "draft_path": "<out>/bugs/BUG-n.md", "evidence": "<out>/evidence/BUG-n.png",
            "annotated": true, "ticket": "PROJ-1234", "heuristic": "error-handling", "endpoint": "GET /api/zones", "pattern": "silent-error-as-empty"}]
}
```
- Merging: a text field replaces, `notes` adds a line, a list entry with the same key (a bug's `BUG-<n>`, hash, or route and title; a text; a lead's route and target; a coverage target and heuristic) is replaced, the rest added. Page lists go on your brief's page; `pages: [{"route": …, "facts": […]}]` on another. `status` takes only `BLOCKED`; `run_id`, `mode`, `target` and `build` are the tool's. A bad fragment exits 2 with why and changes nothing: fix it and resend.
- Cases: `qa-mem case` only (statuses: step 5). The report's INCONCLUSIVE (QUESTION) and NOT EXECUTED (NOT_RUN) are read back as those statuses. A PASS or FAIL note is the case's `actual`: for a save, say which layer you saw.
- `not_tested.category`: `safety` the rules held it back; `out_of_scope` the plan's (never a failure the app produces itself); `not_reached`; `needs_setup` a fault, account, data or unapproved change the run lacks; `heuristic` an UNTRIED one skipped; `other`.
- `changes`: one line per change to the app's data: the record by name, what you did, and whether it is back (`deleted`, `removed`, `restored` read as cleaned up). Typing into a form you cancel is no change; no change: no `changes`. The stop check sends you back once for a write call with no line. A call that only read (a search sent as POST) gets a `notes` line instead: `Read-only: POST /api/search, POST /api/client-log` (never a GraphQL mutation).
- `plugin_feedback` (at most 3), only when the plugin got in your way: a failed recipe with its error, a false card line, a denied command your procedure names. No page text, URL, route, ticket or record name.
- `facts`: seen, or stated in a ticket (guesses are `questions`); a `precondition` says what the page needs before it can be judged. `locators`: only ones that worked, by role, label or test id (in a frame as `generate-locator` prints it), never a ref.
- `stop_reason`: `saturated` every UNTRIED heuristic and UNTESTED TARGET covered or in `not_tested`; `charter_complete` the `FOCUS:` is done; `diminishing_returns` stopped early; `blocked`. Any other value parks the file.
- `block_scope`: `session` sign-in expired, `browser` can't start or in use, `page` this page only (403, 500, no data). Blocked by the page later in the run: record `{"status": "BLOCKED", "block_scope": "page", "summary": "<why>"}`, then step 9.
- `coverage`: `heuristic` an ID from the card's lists (`regression`: `target` = a PREVIOUSLY FIXED bug's hash); `target` a card label as written. `leads`: at most 10.
- `bugs`: a new one has no `hash`. A KNOWN BUG seen again, the same bug `bug-match` lists, or one under BUGS ON PAGES SHARING AN ENDPOINT that shows here is one entry, no video, draft or image: `{"hash": "<its hash>", "route": "<route>", "title": "<its card title>", "severity": "<its card severity>", "classification": "CONFIRMED"}`. A PREVIOUSLY FIXED bug that is back is a regression: its hash and a short draft saying so. A known Jira bug has no hash: its key goes in `notes`, the `bug` of a failing case and your summary, never in `bugs`. `ticket` only when its case or AC found it. `endpoint` (`METHOD /path`) and `pattern` (kebab-case defect class) when you can.
