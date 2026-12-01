# run-<slug>.json and `qa-mem record`

Your run file, `<out>/.data/run-<slug>.json`, is written by the tool, never by you (the guard denies a Write or a redirect into it): `qa-mem case` records one case as it ends, `qa-mem record '<out>' --slug <slug> '<json fragment>'` merges a fragment (one JSON object holding any of the fields below), and `qa-mem finish` closes the run (agents/qa-explorer.md, step 9). The first call starts the file from your brief, `INCOMPLETE`. The plugin's hook ingests it (the only way knowledge reaches the memory) and `qa-mem report` renders from it. Text fields: at most 300 characters.

```
qa-mem record '<out>' --slug <slug> '{"bugs": [{"route": "/form", "title": "Speed accepts 131", "symptom": "131 saved", "severity": "HIGH", "classification": "CONFIRMED", "draft_path": "<out>/bugs/BUG-1.md", "evidence": "<out>/evidence/BUG-1.png", "annotated": true}], "coverage": [{"target": "Speed limit field", "heuristic": "boundary", "result": "fail"}]}'
```

How a fragment is merged:
- A text field (`build`, `summary`, `stop_reason`, `block_scope`) replaces the saved one; `notes` gets the text as a new line; `env` is updated key by key.
- `bugs` are matched by `BUG-<n>` (from `draft_path`), else `hash`, else route and title, and updated field by field (send `{"draft_path": "…/BUG-1.md", "title": "…", "route": "…", "classification": "CONFIRMED"}` to upgrade one); `cases` by `id`, `questions`, `not_tested`, `changes` and `plugin_feedback` by their text, `leads` by route and target: a match is replaced, anything else is added.
- `facts`, `locators`, `coverage`, `states` and `transitions` at the top of a fragment go on your brief's page; `pages` (`[{"route": "/zones/:id", "name": "…", "facts": […]}]`) on the page each entry names. They merge by fact text, locator name, coverage target and heuristic, state key and transition target.
- `status` takes only `BLOCKED`, with its `block_scope` (`qa-mem finish` sets `COMPLETED`); `run_id`, `mode` and `target` come from your brief and are refused, as is any field not below.
- A fragment ingest would park is refused with why, exit 2, and the file stays as it was: fix it and send it again. What is checked: every field's type, and the values of `block_scope`, `stop_reason`, a case's `status`, and a bug's `severity` (CRITICAL, HIGH, MEDIUM or LOW) and `classification` (CONFIRMED or SUSPECTED); those two take any letter case and are stored upper-case. Other values (categories, kinds, priorities) are stored as written, and memory cuts text past 300 characters (`notes` past 1500). Quoting: the fragment goes in single quotes, a `'` in it written `'\''`, a `"` inside a JSON string `\"`.

The whole file, as the readers see it:

```json
{
  "run_id": "ticket-form-20261122-1530",
  "mode": "explore | ticket | map",
  "target": "/form",
  "build": "1.42.0",
  "status": "COMPLETED | INCOMPLETE | BLOCKED", "block_scope": "page | session | browser (BLOCKED only)",
  "stop_reason": "saturated | charter_complete | diminishing_returns | blocked",
  "leads": [{"route": "/zones/:id", "kind": "shared-endpoint|sibling-field|child-route|signal|state", "target": "…",
             "reason": "…", "priority": "HIGH|MEDIUM"}],
  "summary": "one line",
  "env": {"url": "<target URL>", "browser": "<config browser>", "context": "site North; role editor; fresh start"},
  "cases": [{"id": "TC-1", "status": "PASS | FAIL | BLOCKED | NOT_RUN | QUESTION",
             "actual": "what you saw", "notes": "", "bug": "BUG-2 or empty", "annotated": true}],
  "questions": [{"text": "for the product owner or a dev", "status": "open | resolved", "answer": "when resolved"}],
  "not_tested": [{"category": "safety | out_of_scope | not_reached | needs_setup | heuristic | other", "text": "what and why"}],
  "changes": ["created zone qa-sdet-zone-1; deleted in step 9", "group North: Mixed on, then off again"],
  "notes": "what you explored, in plain words (at most 1500 chars)",
  "plugin_feedback": ["only when the plugin itself got in your way: see below"],
  "pages": [{
    "route": "/form", "name": "Signal timing form",
    "facts": [{"kind": "rule|flow|api|validation|precondition|note", "text": "verified", "source": "observed|AC|PROJ-1234"}],
    "locators": [{"name": "Save button", "locator": "getByRole('button', { name: 'Save' })"}],
    "coverage": [{"target": "Speed limit field", "heuristic": "boundary", "result": "pass|fail|blocked"}],
    "states": [{"key": "tab: Scheduled", "kind": "tab|dialog|drawer|wizard-step|query-view", "trigger": "<locator>",
                "status": "visited|unvisited|blocked"}],
    "transitions": [{"to": "/incidents/4521", "trigger": "row click", "sample_path": "/incidents/4521", "kind": "link|nav|detail-row"}]
  }],
  "bugs": [{"route": "/form", "title": "…", "symptom": "short, used for dedup", "hash": "only for a re-sighting",
            "severity": "HIGH", "classification": "CONFIRMED", "draft_path": "<absolute bugs/BUG-n.md>",
            "evidence": "<absolute evidence/BUG-n.png>", "annotated": true, "ticket": "PROJ-1234",
            "heuristic": "error-handling", "endpoint": "GET /api/zones", "pattern": "silent-error-as-empty"}]
}
```
- `run_id`, `mode`, `target`: the tool writes them from your brief (`target` is the route the run started on, never a ticket key). `build`: exactly the text read via `buildSource`, or `unknown` (other text counts as a new build). `run_id` is the brief's `run_id:` line (`<mode>-<slug>-<UTC yyyymmdd-hhmm>`), new for each dispatch: never make one.
- `cases`: one per given case, ids as given, each recorded with `qa-mem case` as it ends; none given: empty. NOT_RUN (the run ended before you reached it) says why in `notes` (`qa-mem finish` gives it to each case a `BLOCKED` run never recorded); one you reached but couldn't do is `BLOCKED`. A PASS or FAIL says what you saw in `actual`. A FAIL names its bug in `bug`: `BUG-<n>`, a KNOWN BUG's hash, or a Jira key (the stop check sends a case without these back). After a `RESUME:` line, list only the cases you ran and the bugs you found: the tool puts the kept results and this page's earlier bugs back into the file when you stop. A case may carry `build` and `ran` (the build and UTC date it ran on): the tool writes them when it keeps a result from an earlier run: don't write them yourself (nor `prior`, which it adds to a kept PASS the new run skipped when neither build is known).
- `not_tested.category`: `safety` held back by the run's rules; `out_of_scope` outside this ticket; `not_reached` the route or the run ended first; `needs_setup` needs a fault, account or data this run lacks, or a change no `MAY CHANGE:` line names (state the change as the user could approve it: `create a note named qa-sdet-note-1`); `heuristic` an UNTRIED heuristic you skipped; `other`.
- `changes`: every change you made to the app's data, one line each, with what you undid: the record or setting by its name, what you did to it (created, edited from A to B, deleted) and whether it is back as it was. None made: leave the field out. The stop check compares it with the calls your saved request log shows (`qa-mem signals-triage '<out>' --slug <slug> --writes`) and sends you back once when a call that can change data has no line. A call that changed nothing gets no line: a save the server refused is left out already, and a call that only read (a search or a client log sent as POST) goes in `notes` on a line of its own, by method and path as `--writes` prints them: `Read-only: POST /api/search, POST /api/client-log`. The stop check and the report then count it as no change (a GraphQL mutation, and a write you sent with `qa-mem api-probe`, always counts). REPORT.md prints the lines under its status line, beside what the brief's `MAY CHANGE:` approved.
- `env.context` (optional, one line): what the page ran as, where the page shows it: the tenant or site, the role, and anything kept from an earlier visit that changes what it shows (a saved view, a filter still applied). The report's first line prints it.
- `plugin_feedback` (leave it out when you have none; at most 3 lines): what the plugin, not the app, got wrong for you in this run, as a fact you saw: a tips recipe that failed (which one, with the error), a card line that was false, a command your procedure names that the guard refused. In your own words, with no page text, URL, route, ticket key or record name: the user passes these lines on to the plugin's maintainer. It is your one way to say it (`qa-mem plugin-log` is the user's).
- Facts are verified (seen, or stated in a ticket); guesses are `questions`. A `precondition` fact says what a page needs before it can be judged, so the next run doesn't report it as a bug: `Edit is off for records another system owns`, `The Export menu needs the reporting license`, `Opens only after a row is picked on /zones`. Locators: only ones that worked, in role, label or test-id form; inside a frame, the form `generate-locator` prints (`locator('iframe[name="module"]').contentFrame().getByTestId('save')`), never a snapshot ref.
- `states` and `transitions` are optional: the page's in-page states the harvester (tips file) found, `visited` once you opened and checked one, and the app pages it links to (a detail page's `sample_path`: a record you opened, ideally a `qa-sdet-` one). Cards then list UNVISITED STATES and how to reach a detail page, and batch runs open `:id` pages from their entry page.
- `stop_reason` (optional; any other value parks the file): why you stopped. `saturated`: every UNTRIED heuristic and UNTESTED TARGET is covered or in `not_tested`; `charter_complete`: the `FOCUS:` charter is done; `diminishing_returns`: you stopped early (agents/qa-explorer.md, "The loop is done when"); `blocked`: status `BLOCKED`. REPORT.md shows it in the Exploration notes, and the coordinator reads it to decide whether to run more pages.
- `leads` (optional, at most 10): pages worth exploring next because of what you found here; REPORT.md lists them and `qa-explore --continue` picks them up.
- `block_scope` (with `BLOCKED`): `session` when the sign-in expired, `browser` when the browser can't start or is in use (page-start's `block_scope`), else `page` (this page only: a 403, a 500, no data to show). A case that lacks its setup is a `BLOCKED` case in a run that ends `COMPLETED`, never a blocked run. The coordinator goes on with the other pages after a `page` blocker.
- `coverage[].heuristic`: an ID from the card's UNTRIED or COVERED lists (`heuristics.md` in explore mode); anything else is stored as `other:<text>` and covers nothing, except `regression` (target = a PREVIOUSLY FIXED bug's hash): the card then marks that bug re-checked on this build. `coverage[].target`: a check on a field the card names under UNTESTED TARGETS or FROM CODE rules uses that label as written (the card matches it to the code rule).
- A bug needs `title` and `route`. A new bug has no `hash` and the same `symptom` you hashed in its draft. A re-sighting of a KNOWN BUG, a PREVIOUSLY FIXED one or one from BUGS ON PAGES SHARING AN ENDPOINT carries its `hash`, the severity its card line shows (`[HIGH]` is `HIGH`) and `classification` `CONFIRMED` (seen again is a reproduction): the report rates it like a new bug. A bug the tool kept from an earlier attempt carries that attempt's `run_id`: don't write it yourself. `ticket`: the ticket whose case or AC found it; leave it out for bugs found around. Optional, for every new bug you can: `heuristic` (the card's ID that found it), `endpoint` (`METHOD /path` of the failing or wrongly accepting call: other pages calling it get the bug on their card), `pattern` (a short kebab-case defect class, e.g. `silent-error-as-empty`, `client-server-validation-mismatch`, `double-submit`, `timezone-offset`, `missing-server-authz`: bugs of one pattern on 2+ pages show as RECURRING APP PATTERNS).
