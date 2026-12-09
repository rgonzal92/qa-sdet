# run-<slug>.json and `qa-mem record`

The tool writes `<out>/.data/run-<slug>.json`: `qa-mem case` records a case, `qa-mem record '<out>' --slug <slug> '<fragment>'` merges a JSON object of the fields below, `qa-mem finish` closes the run (step 9). Quote the fragment as Working style says; a `"` inside a JSON string is `\"`. Text: at most 300 characters (`notes` 1500).

```json
{
  "status": "BLOCKED", "block_scope": "page | session | browser",
  "stop_reason": "saturated | charter_complete | diminishing_returns | blocked",
  "summary": "one line", "notes": "what you explored", "env": {"context": "role editor", "tenant": "as shown"},
  "questions": [{"text": "for the team", "status": "open | resolved", "answer": "when resolved", "assumption": "taken as true meanwhile"}],
  "not_tested": [{"category": "safety | out_of_scope | not_reached | needs_setup | heuristic | other", "text": "what and why"}],
  "changes": ["created zone qa-sdet-zone-1; deleted in step 9"],
  "leads": [{"route": "/zones/:id", "kind": "shared-endpoint|sibling-field|child-route|signal|state", "target": "…", "reason": "…", "priority": "HIGH|MEDIUM"}],
  "plugin_feedback": ["…"],
  "facts": [{"kind": "rule|flow|api|validation|precondition|note", "text": "verified", "source": "observed|AC|PROJ-1234", "scope": "tenant"}],
  "locators": [{"name": "Save", "locator": "getByRole('button', { name: 'Save' })"}],
  "coverage": [{"target": "Speed field", "heuristic": "boundary", "result": "pass|fail|blocked"}],
  "states": [{"key": "tab: Scheduled", "kind": "tab|dialog|drawer|wizard-step|query-view", "trigger": "<locator>", "status": "visited|unvisited|blocked"}],
  "transitions": [{"to": "/incidents/7", "trigger": "row click", "sample_path": "/incidents/7", "kind": "link|nav|detail-row"}],
  "bugs": [{"route": "/form", "title": "…", "symptom": "as given to bug-match", "hash": "only for a re-sighting", "severity": "HIGH",
            "classification": "CONFIRMED", "draft_path": "<out>/bugs/BUG-n.md", "evidence": "<out>/evidence/BUG-n.png",
            "ticket": "PROJ-1234", "heuristic": "error-handling", "endpoint": "GET /api/zones", "pattern": "silent-error-as-empty"}]
}
```
- Merging: text replaces, `notes` appends, list entries with matching key (bug `BUG-<n>`/hash/route+title, text, lead route+target, coverage target+heuristic) replace, rest append. Page lists go on your brief's page; `pages: [{"route": …, "facts": […]}]` on another. `status` takes only `BLOCKED`; `run_id`/`mode`/`target`/`build` are the tool's. Bad fragments exit 2, unsaved: fix, resend.
- Cases: `qa-mem case` (step 5); optional repeatable `--check '<text>'` records `checks` (2–4 concise bullets of what you actually did: setup, controls, inputs/boundaries, comparisons, save/reload/cleanup — no fixture names, incidental dates or outcomes); optional `--assumption Q<n>` records the open question id whose assumption judged a PASS/FAIL case; a BLOCKED one's `--blocked-by` is `blocked_by`. INCONCLUSIVE (QUESTION) and NOT EXECUTED (NOT_RUN) read back as those statuses. PASS/FAIL notes are `actual` (for saves, name the layer seen).
- `not_tested.category`: `safety` held by rules; `out_of_scope` plan's (never an app failure); `not_reached`; `needs_setup` missing fault/account/data/unapproved change; `heuristic` skipped UNTRIED; `other`.
- `changes`: one line per app-data change: record name, action, and cleanup (`deleted`, `removed`, `restored`). Cancelled form edits are no change; no change: omit `changes`. Stop-check bounces once for unexplained writes. Read-only POSTs go in `notes` (`Read-only: POST /api/search, POST /api/client-log`; never GraphQL mutations).
- `plugin_feedback` (≤ 3): only plugin issues (failed recipe + error, false card line, denied documented call); no page text, URL, route, ticket or record name.
- `facts`: observed or stated in a ticket (guesses: `questions`); `precondition` notes required page state; `scope`: brief's TENANT. `locators`: working role/label/test-id ones tools didn't save (framed as `generate-locator` prints), never refs, dates or `qa-sdet-` names.
- `stop_reason`: `saturated` all UNTRIED/UNTESTED TARGET covered or in `not_tested`; `charter_complete` `FOCUS:` done; `diminishing_returns` early stop; `blocked`. Other values exit 2.
- `block_scope`: `session` sign-in expired, `browser` can't start/in use, `page` this page only (403/500/no data). Blocked later: `{"status": "BLOCKED", "block_scope": "page", "summary": "<why>"}`, then step 9.
- `coverage`: `heuristic` ID from card (`regression`: `target` = PREVIOUSLY FIXED hash); `target` card label as written. `leads`: ≤ 10.
- `bugs`: new ones omit `hash`. Re-sighted KNOWN BUG / `bug-match` match / BUGS ON PAGES SHARING AN ENDPOINT: single entry, no video/draft/image: `{"hash": "<its hash>", "route": "<route>", "title": "<its card title>", "severity": "<its card severity>", "classification": "CONFIRMED"}`. Returned PREVIOUSLY FIXED bug: regression with its hash and short draft. Known Jira bug (no hash): key in `notes`, failing case `--bug`, and summary, never `bugs`. `ticket` only when its case/AC found it. Add `endpoint` (`METHOD /path`) and `pattern` (kebab-case) when known.
