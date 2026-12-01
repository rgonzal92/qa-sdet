# run-<slug>.json and `qa-mem record`

The tool writes your run file (a Write into it is denied): `qa-mem case` records a case as it ends, `qa-mem record '<out>' --slug <slug> '<fragment>'` merges a JSON object of the fields below, `qa-mem finish` closes the run (step 9). The fragment goes in single quotes, a `'` in it written `'\''`, a `"` in a JSON string `\"`. Text: at most 300 characters (`notes` 1500).

```json
{
  "status": "BLOCKED", "block_scope": "page | session | browser",
  "stop_reason": "saturated | charter_complete | diminishing_returns | blocked",
  "summary": "one line", "notes": "what you explored, in plain words", "env": {"context": "site North; role editor"},
  "questions": [{"text": "for the product owner or a dev", "status": "open | resolved", "answer": "when resolved"}],
  "not_tested": [{"category": "safety | out_of_scope | not_reached | needs_setup | heuristic | other", "text": "what and why"}],
  "changes": ["created zone qa-sdet-zone-1; deleted in step 9"],
  "leads": [{"route": "/zones/:id", "kind": "shared-endpoint|sibling-field|child-route|signal|state", "target": "…", "reason": "…", "priority": "HIGH|MEDIUM"}],
  "plugin_feedback": ["only when the plugin itself got in your way"],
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
- Merging: a text field replaces, `notes` adds a line, a list entry with the same key (a bug's `BUG-<n>`, hash, or route and title; a text; a lead's route and target; a coverage target and heuristic) is replaced, the rest added. Page lists go on your brief's page; `pages: [{"route": …, "facts": […]}]` on another. `status` takes only `BLOCKED`; `run_id`, `mode` and `target` are the tool's (refused); page-start records `build`. A bad fragment exits 2 with why and changes nothing: fix it and send it again.
- Cases: `qa-mem case` only. NOT_RUN says why the run ended first; one you reached but couldn't do is BLOCKED; a FAIL names `BUG-<n>`, a KNOWN BUG's hash or a Jira key. After `RESUME:`, only what you ran.
- `not_tested.category`: `safety` the rules held it back; `out_of_scope`; `not_reached`; `needs_setup` a fault, account or data the run lacks, or a change no `MAY CHANGE:` line names (as the user could approve it: `create a note named qa-sdet-note-1`); `heuristic` an UNTRIED one skipped; `other`.
- `changes`: each change to the app's data, one line: the record by name, what you did, whether it is back. None: leave it out. The stop check sends you back once for a write call with no line. A call that only read (a search sent as POST) gets no line but a `notes` line of its own: `Read-only: POST /api/search, POST /api/client-log` (never a GraphQL mutation or an `api-probe` write).
- `plugin_feedback` (at most 3): what the plugin got wrong (a failed recipe with its error, a false card line, a denied command your procedure names); no page text, URL, route, ticket or record name.
- Facts are seen or stated in a ticket (guesses are `questions`); a `precondition` says what the page needs before it can be judged. Locators: only ones that worked, role, label or test id; in a frame as `generate-locator` prints it, never a ref.
- `stop_reason`: `saturated` every UNTRIED heuristic and UNTESTED TARGET covered or in `not_tested`; `charter_complete` the `FOCUS:` is done; `diminishing_returns` stopped early; `blocked`. Any other value parks the file.
- `block_scope`: `session` sign-in expired, `browser` can't start or in use, `page` this page only (403, 500, no data). A case lacking its setup is a BLOCKED case in a COMPLETED run.
- `coverage`: `heuristic` an ID from the card's lists (`regression`: target = a PREVIOUSLY FIXED bug's hash), `target` a card label as written. In explore mode finish records `console-errors` and `network-failures` itself. `leads` at most 10.
- Bugs: a new one has no `hash`; a re-sighting carries its hash, its card severity and CONFIRMED. `ticket` only when its case or AC found it. `endpoint` (`METHOD /path`) and `pattern` (kebab-case defect class) when you can.
