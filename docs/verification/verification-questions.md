# qa-sdet verification questionnaire

Pinned to the plugin at commit `0ad0159` (version 0.5.0). Written 2026-11-29. Every `file:line` below is valid at that commit.

**What this is.** The qa-sdet plugin was built on a development machine against a small fixture app. It is used on a work machine against a real app. This file lists everything the plugin's code, instructions and stored knowledge assume about that real app, its tools and its team that has no proof yet. Each item is one question that can be answered on its own.

**What this is not.** The repository holds no business rules of the real app, on purpose. Its examples (`/zones`, `speed limit`, `PROJ-1234`, `traffic-ui`) are fictional. The real app's rules live on the work machine in four places: the memory DB, the code map, `<project>/qa-rules.md` and Jira. Sections MEM, MAP, CFG and JIRA verify those.

**How to answer.** Follow `work-agent-instructions.md`. It sets the order, the budget, the masking rules and the answer format. Keep every question ID.

## How to read a question

| Field | Meaning |
|---|---|
| Priority | **Critical**: a wrong assumption can harm the app, leak data or hide a defect. **High**: a main flow gives a wrong result or wastes most of a run. **Medium**: a feature is weaker or noisier than described. **Low**: wording, limits, comfort. |
| Status | **Verified** (proof exists), **Partially verified** (some proof), **Unverified** (stated, no proof), **Assumed** (inferred, never stated by a source), **Contradictory** (two sources disagree), **Missing** (needed, absent), **Potentially outdated** (was true once). |
| Phase | **A** read-only on the machine, no browser. **B** browser, no agent. **D** an explorer agent runs. **E** a real ticket run. **R** needs the fresh start, only on the user's yes. **U** only the user or the team can answer. `(pre-reset)` means: answer it before Phase R, the data is gone afterwards. |
| Files | Where the plugin states or relies on the assumption. |

## Index

120 questions. Critical: 9, High: 47, Medium: 49, Low: 15.

| ID | Question | Priority | Status | Phase |
|---|---|---|---|---|
| ENV-01 | Operating system, shell and Python of the work machine | Medium | Unverified | A |
| ENV-02 | playwright-cli version and the commands the plugin names | High | Partially verified | A |
| ENV-03 | Claude Code version and which hook events fire | High | Partially verified | A (pre-reset) |
| ENV-04 | How the plugin is installed and which copy runs | Medium | Assumed | A |
| ENV-05 | The configured browser and what differs without a window | Medium | Partially verified | B |
| ENV-06 | Pillow and the label on evidence images | Low | Unverified | A |
| CFG-01 | Which config keys are set, and the shape of the base URL | High | Unverified | A |
| CFG-02 | Are all hosts the app talks to in `allowedHosts`? | High | Unverified | A (pre-reset) |
| CFG-03 | Can the build be read anywhere? | High | Missing | B |
| CFG-04 | Build history actually recorded | Medium | Unverified | A (pre-reset) |
| CFG-05 | The map page setting | Low | Unverified | A |
| CFG-06 | Source folders mapped | Medium | Unverified | A |
| CFG-07 | The project's safety rules file | Critical | Missing | A |
| AUTH-01 | How the plugin tells "signed out" | Critical | Assumed | B |
| AUTH-02 | App pages that hold a password field | High | Assumed | A |
| AUTH-03 | Expiry in the middle of a run | High | Unverified | A (pre-reset) |
| AUTH-04 | Session lifetime | Medium | Partially verified | U |
| AUTH-05 | The role and tenant the plugin tests as | High | Missing | U |
| AUTH-06 | Does `api-probe` reach the app's API at all? | High | Assumed | B |
| AUTH-07 | Calls whose bodies carry credentials but are not recognised | Critical | Assumed | A (pre-reset) |
| SAFE-01 | What in the test environment reaches the outside world | Critical | Missing | U |
| SAFE-02 | Test records: the `qa-sdet-` name and deleting afterwards | Critical | Assumed | A (pre-reset) |
| SAFE-03 | Do "change nothing" modes really send no write? | High | Partially verified | A (pre-reset) |
| SAFE-04 | Words for actions that destroy or send | High | Assumed | A |
| SAFE-05 | Real personal data in the test environment | High | Missing | U |
| SAFE-06 | Does scrubbing catch this app's secrets? | Critical | Unverified | A (pre-reset) |
| SAFE-07 | Is the shareable plugin digest really anonymous? | Critical | Unverified | A (pre-reset) |
| SAFE-08 | Uploads, downloads and exports | Medium | Missing | A |
| SAFE-09 | Other people working in the same environment | Medium | Missing | U |
| NAV-01 | The shell-and-frames picture of the app | High | Partially verified | B |
| NAV-02 | The menu file that binds shell routes to module pages | High | Assumed | A |
| NAV-03 | Module routes no menu item names | High | Partially verified | B |
| NAV-04 | The sub-page that opens with an empty frame | Medium | Unverified | B |
| NAV-05 | Record ids in paths | High | Assumed | A (pre-reset) |
| NAV-06 | Pages defined by a query string or a hash | Medium | Assumed | A |
| NAV-07 | Detail pages and the learned way in | High | Unverified | D |
| NAV-08 | Routes that should never be explored | Medium | Unverified | A |
| NAV-09 | What an unknown or forbidden route looks like | Medium | Unverified | B |
| NAV-10 | Is there anything for `discover` to follow? | Medium | Unverified | B |
| NAV-11 | Does a page settle before the plugin reads it? | High | Assumed | B |
| LOC-01 | The attribute that carries test ids | Medium | Partially verified | A |
| LOC-02 | Totals and the forms the tool cannot check | Medium | Partially verified | A |
| LOC-03 | Old rows saved by a frame's position | Medium | Unverified | D |
| LOC-04 | How many confirmed locators are right | High | Unverified | B |
| LOC-05 | Locators that match several elements | Low | Unverified | A |
| LOC-06 | Test ids that contain a record's id | Medium | Assumed | A |
| LOC-07 | Controls drawn outside the frame or hidden from roles | Medium | Partially verified | D |
| LOC-08 | Wait before a check: two instructions disagree | Low | Contradictory | B |
| LOC-09 | Shadow roots and canvas controls | Medium | Missing | B |
| LOC-10 | Pages at the locator limit | Low | Contradictory | A |
| MAP-01 | The stack the scanner has to recognise | Medium | Assumed | A |
| MAP-02 | Are all pages in the map? | High | Unverified | A |
| MAP-03 | How accurate are the mapped rules and endpoints? | High | Unverified | A |
| MAP-04 | The map against the build that is deployed | High | Potentially outdated | A |
| MAP-05 | The rows lost in the worktree episode | Medium | Unverified | A |
| MAP-06 | Pages at the code-map limit | Medium | Contradictory | A |
| MAP-07 | Linking frontend calls to backend endpoints | Medium | Assumed | A |
| MAP-08 | Existing automated tests as a source of locators | Medium | Missing | A |
| MAP-09 | Features the test account cannot see | Medium | Missing | U |
| MAP-10 | Labels in the source: text or translation keys | High | Assumed | A |
| MAP-11 | Mapping a worktree of the deployed tag | Medium | Unverified | R |
| API-01 | Which kinds of API the app uses | High | Missing | A (pre-reset) |
| API-02 | Data that arrives outside the request list | High | Missing | B |
| API-03 | Requests, bodies and console lines of a module frame | High | Partially verified | B |
| API-04 | Normal answers that look like failures | High | Assumed | A (pre-reset) |
| API-05 | Telemetry and other background calls | Medium | Partially verified | A (pre-reset) |
| API-06 | The signals that repeat on every run | Medium | Unverified | A (pre-reset) |
| API-07 | Polling and the request-loop rule | High | Assumed | A (pre-reset) |
| API-08 | Forms: are they forms? | High | Assumed | B |
| UI-01 | Running a script inside a frame | High | Unverified | B |
| UI-02 | The broken-output probe on real pages | High | Unverified | B |
| UI-03 | Finding tabs, menus and dialogs | Medium | Unverified | B |
| UI-04 | How the app reports the result of an action | Medium | Missing | U |
| UI-05 | Dialogs for leaving and deleting | Medium | Missing | A |
| UI-06 | Which recipes apply to this app at all | Medium | Missing | A |
| UI-07 | Grids | Low | Partially verified | A |
| UI-08 | Evidence images inside a frame | High | Unverified | A (pre-reset) |
| UI-09 | Bug videos | Low | Unverified | A (pre-reset) |
| UI-10 | Dates, times and numbers | Medium | Missing | U |
| MEM-01 | Inventory of memory | Medium | Unverified | A (pre-reset) |
| MEM-02 | Are the stored facts true? | High | Unverified | B |
| MEM-03 | Decisions, pinned facts and preconditions | High | Unverified | A (pre-reset) |
| MEM-04 | How many drafted bugs were real | High | Unverified | A (pre-reset) |
| MEM-05 | Recognising a bug that is already known | Medium | Unverified | A (pre-reset) |
| MEM-06 | What the 7-day rule has already removed | High | Assumed | A |
| MEM-07 | Quality of the stored page states | Low | Unverified | A |
| MEM-08 | Do coverage targets match the fields they tested? | Medium | Unverified | A (pre-reset) |
| MEM-09 | Health of the database file | Low | Unverified | A |
| JIRA-01 | acli version and the commands the plugin runs or prints | High | Partially verified | A |
| JIRA-02 | The shape of a ticket as acli returns it | High | Partially verified | A |
| JIRA-03 | Are the planned criteria the ticket's criteria? | High | Unverified | A (pre-reset) |
| JIRA-04 | What the team expects of a QA result | High | Missing | U |
| JIRA-05 | The search for known bugs | Medium | Unverified | A |
| JIRA-06 | How tickets reach the tester | Medium | Unverified | U |
| JIRA-07 | Test material the plugin does not read | Medium | Missing | U |
| RUN-01 | One ticket run on the current code | High | Unverified | E |
| RUN-02 | The stop check and a resumed explorer | Medium | Partially verified | D |
| RUN-03 | How well explorers keep the run-file contract | High | Unverified | A (pre-reset) |
| RUN-04 | Procedure rules explorers broke | High | Unverified | A (pre-reset) |
| RUN-05 | Do reports say what happened? | Medium | Unverified | U |
| RUN-06 | The feedback line from an explorer to the plugin | Low | Unverified | A (pre-reset) |
| RUN-07 | An explore run on the current code | Medium | Potentially outdated | D |
| GUARD-01 | Does the guard know when an explorer is calling? | Critical | Partially verified | A (pre-reset) |
| GUARD-02 | The guard's decisions on nine commands | High | Unverified | A |
| GUARD-03 | What happens to a call the guard leaves undecided | Critical | Assumed | A |
| GUARD-04 | Denials that blocked a step the instructions prescribe | High | Unverified | A (pre-reset) |
| GUARD-05 | How many calls pass at once | Medium | Unverified | A (pre-reset) |
| RST-01 | Moving the run folders aside | Medium | Unverified | R |
| RST-02 | `forget findings` on real data | High | Unverified | R |
| RST-03 | Is the backup whole? | High | Unverified | R |
| RST-04 | What a fresh start leaves that still counts as done | Low | Unverified | R |
| COST-01 | Where a ticket's time goes | Medium | Unverified | A (pre-reset) |
| COST-02 | Where an explorer's calls go | Medium | Unverified | A (pre-reset) |
| COST-03 | The weight of a brief and its reading list | Medium | Unverified | A (pre-reset) |
| COST-04 | A locators run today | Low | Partially verified | D |
| DOC-01 | Paging when filed bugs are synced | Low | Contradictory | A (pre-reset) |
| DOC-02 | Commands the memory skill does not announce | Low | Contradictory | A |
| DOC-03 | Kinds of fact the user can pin | Low | Contradictory | U |
| IMP-01 | Facts that needed raw SQL or a script | Medium | Missing | A |
| IMP-02 | The five changes worth the most | Medium | Missing | A |

---

## ENV: machine, tools and Claude Code

### ENV-01 — Operating system, shell and Python of the work machine
- **Category:** Environment · **Priority:** Medium · **Status:** Unverified · **Phase:** A
- **Files:** `README.md:7`, `README.md:261`, `lib/qa_sdet/doctor.py:311`
- **Current understanding:** The plugin is written for Linux with `python3` 3.9 or newer and GNU tools. Nobody has reported what the work machine runs.
- **Why verify:** The guard approves `sed`, `grep`, `head`, `sleep` by their GNU forms, and `qa-mem doctor` looks for browsers at Linux paths.
- **Question:** Which operating system (Linux distribution, WSL, macOS), which login shell and which `python3` version does the work machine use, and does `qa-mem doctor` print any `FIX` line?
- **Procedure:** `uname -sr`, `python3 --version`, `echo $SHELL`, `qa-mem doctor`. Report doctor's lines as `ok`/`FIX` plus the subject, values masked.
- **Evidence:** The three versions and the count of `FIX` lines with their subjects.
- **Impact if wrong:** Doctor's fixes mislead, approved read-only filters behave differently, and browser detection fails.

### ENV-02 — playwright-cli version and the commands the plugin names
- **Category:** Environment · **Priority:** High · **Status:** Partially verified · **Phase:** A
- **Files:** `references/playwright-cli-tips.md:42`, `lib/qa_sdet/session.py:36`, `lib/qa_sdet/doctor.py:68`
- **Current understanding:** The instructions were written against playwright-cli 0.1.24. Doctor checks only that `--version` runs, never which version. Opening, `goto`, `find`, `eval`, `requests` and `console` work on the work machine (runs succeeded). Nothing confirms the rest.
- **Why verify:** A command the instructions name that this version lacks costs an explorer several failed calls each time.
- **Question:** Which playwright-cli version is installed, and which of these commands does its help not list: `generate-locator`, `recording-start`, `recording-stop`, `video-start`, `video-stop`, `video-show-actions`, `video-hide-actions`, `set-color-scheme`, `clear-color-scheme`, `resize`, `dialog-dismiss`, `upload`, `tab-list`, `tab-select`, `tab-close`, `highlight`, `route`, `unroute`, `network-state-set`, `request-body`, `response-body`, `install-browser`, `kill-all`, `close-all`?
- **Procedure:** `playwright-cli --version` and `playwright-cli --help`. Compare names only. Run none of them.
- **Evidence:** The version and the list of missing command names.
- **Impact if wrong:** Bug videos, the dark-mode and narrow-window checks, upload checks or fault injection fail silently on every run.

### ENV-03 — Claude Code version and which hook events fire
- **Category:** Environment · **Priority:** High · **Status:** Partially verified · **Phase:** A (pre-reset)
- **Files:** `hooks/hooks.json:39`, `hooks/hooks.json:51`, `hooks/hooks.json:63`, `lib/qa_sdet/plugin_log.py:37`
- **Current understanding:** The plugin registers `PreToolUse`, `PostToolUse`, `PostToolUseFailure`, `PermissionDenied`, `SubagentStop` and `Stop`. `SubagentStop` and its transcript path were confirmed on the work machine on 2026-11-28. The other events were never checked there.
- **Why verify:** An event this Claude Code version does not send means a silent gap: no denial log, no failure nudge, no ingest at session end.
- **Question:** Which Claude Code version runs, and how many plugin-log events of each type exist (`denial`, `hook_error`, `nudge`, `tool_fail`, `stop_bounce`, `cli_error`, `notice`, `run_summary`, `user_note`, `agent_note`)? Which type has zero events although its trigger certainly happened?
- **Procedure:** `claude --version`. Then `qa-mem plugin-log show --type <type> --limit 3` for each type and `qa-mem plugin-log export --all --preview` for the totals. For `denial`, say how many came from the guard and how many from Claude Code's own check.
- **Evidence:** The version and a table of type, count, newest date.
- **Impact if wrong:** Hook features described in the README do not exist on this machine, and the plugin log under-reports what went wrong.

### ENV-04 — How the plugin is installed and which copy runs
- **Category:** Environment · **Priority:** Medium · **Status:** Assumed · **Phase:** A
- **Files:** `README.md:16`, `README.md:25`
- **Current understanding:** The work machine loads the plugin in place from a local clone, so `git pull` and `/reload-plugins` are enough to update. This comes from Claude Code's documentation, not from the machine.
- **Why verify:** A cached copy would mean every fix since the install never ran there, and earlier test results describe old code.
- **Question:** Does Claude Code run the plugin from the cloned folder or from a cached copy, and does the running copy match the clone's `HEAD`?
- **Procedure:** `claude plugin list` (source and version). `git -C '<plugin>' rev-parse --short HEAD`. `command -v qa-mem` inside a Claude Code Bash call: is its folder the clone's `bin/`? Compare with the version stamps in the newest plugin-log events.
- **Evidence:** Source kind, the two paths as shapes, both versions.
- **Impact if wrong:** All verification on the work machine tests stale code.

### ENV-05 — The configured browser and what differs without a window
- **Category:** Environment · **Priority:** Medium · **Status:** Partially verified · **Phase:** B
- **Files:** `lib/qa_sdet/core.py:60`, `lib/qa_sdet/session.py:152`
- **Current understanding:** Runs use the browser named in the config, without a window; only `qa-login` opens one. The page's HTTP status is read from `responseStatus`, which only Chromium-based browsers give.
- **Why verify:** A canvas map, a sign-in policy or a download can behave differently without a window, and a non-Chromium browser reports status 0 for every page.
- **Question:** Which browser is configured, does `qa-mem page-start` report the real HTTP status of a page that answers an error, and does anything in the app visibly differ between a window and no window (a map that stays blank, a sign-in that asks again)?
- **Procedure:** Config key `browser` (value is fine to report). `qa-mem page-start` on one normal page: read `status`. Open the map page, if there is one, with and without `--headed` through `qa-mem browser-open` and compare one screenshot each.
- **Evidence:** The browser name, the JSON line, and one sentence per difference.
- **Impact if wrong:** Page blockers are missed, or map checks judge a blank canvas.

### ENV-06 — Pillow and the label on evidence images
- **Category:** Environment · **Priority:** Low · **Status:** Unverified · **Phase:** A
- **Files:** `lib/qa_sdet/evidence.py:21`, `README.md:8`
- **Current understanding:** With Pillow, an evidence image gets a red box and a text label. Without it, and for every element inside an iframe, only the box is drawn.
- **Why verify:** On an app that draws every page in an iframe, the label may never appear, and the install would bring nothing.
- **Question:** Is Pillow installed for the `python3` the plugin runs on, and does doctor say so?
- **Procedure:** The Pillow line of `qa-mem doctor`.
- **Evidence:** That one line.
- **Impact if wrong:** Setup advice is pointless for this app. See also UI-08.

---

## CFG: configuration and project files

### CFG-01 — Which config keys are set, and the shape of the base URL
- **Category:** Configuration · **Priority:** High · **Status:** Unverified · **Phase:** A
- **Files:** `README.md:116`, `lib/qa_sdet/core.py:287`, `lib/qa_sdet/crawl.py:463`
- **Current understanding:** The config holds `app`, `qaBaseUrl`, `allowedHosts`, `ssoHost`, `jiraProject`, `jiraKeyPrefix`, `mapRoute`, `buildSource`, `sourcePaths`, `browser`, and optionally `jiraAcField`, `inboxJql`, `releaseTemplates`, `jiraBugLinkType`, `pluginLog`. Only two facts about the work machine's file were ever reported: `buildSource` is not set, and a `browser` is chosen.
- **Why verify:** A base URL with a path after the host changes how every route is stored. A fix for that (`0ad0159`) was made without knowing whether it applies.
- **Question:** Which of the 15 keys are present, how many hosts does `allowedHosts` list, and does `qaBaseUrl` have a path after the host?
- **Procedure:** Read the config file. Report key names, list lengths and yes or no. Report no value except `browser`.
- **Evidence:** A table: key, present, shape (`string`, `list of N`, `object`).
- **Impact if wrong:** Routes stored under the wrong path, optional Jira features silently off.

### CFG-02 — Are all hosts the app talks to in `allowedHosts`?
- **Category:** Configuration · **Priority:** High · **Status:** Unverified · **Phase:** A (pre-reset)
- **Files:** `lib/qa_sdet/core.py:343`, `README.md:193`
- **Current understanding:** The guard and `qa-mem` refuse navigation and API reads to hosts outside `allowedHosts`. The work machine reported on 2026-11-28 that the app's modules load from another origin than the shell.
- **Why verify:** A module or API host that is not listed makes parts of the plugin refuse to work on those pages, and nothing says why except a denial line.
- **Question:** How many distinct hosts appear in one page's request log, how many of them belong to the app (module pages, APIs), and is each of those in `allowedHosts`? How many plugin-log denials name a host?
- **Procedure:** In one archived `requests-<slug>.log`, list distinct hosts with a count each, named `host-1`, `host-2` and so on, marked `app` or `third party` and `listed` or `not listed`. Count denial events whose reason mentions a host.
- **Evidence:** That table and the denial count.
- **Impact if wrong:** `api-probe`, `goto` to a module, and build reads fail on unlisted hosts.

### CFG-03 — Can the build be read anywhere?
- **Category:** Configuration · **Priority:** High · **Status:** Missing · **Phase:** B
- **Files:** `lib/qa_sdet/session.py:217`, `lib/qa_sdet/session.py:251`, `lib/qa_sdet/cards.py:638`, `skills/qa-ticket/SKILL.md:29`
- **Current understanding:** `buildSource` is not set on the work machine, so every run records build `unknown` unless the user runs `qa-mem stale <build>`. With an unknown build, coverage and confirmed locators expire 7 days after their run, a new deploy is invisible, and a ticket re-run can answer `already tested, nothing was run`. A selector source is read in the top document only, at once after the page opens.
- **Why verify:** Most of the plugin's memory logic is keyed on the build. Without one it runs on a calendar.
- **Question:** Does the app show its version anywhere a script can read: text in the shell page, text inside a module frame, a `meta` tag, a version file or endpoint, or a response header? Is there one version for the app or one per module? Is the text there as soon as the page opens, or drawn later?
- **Procedure:** Look in the shell page and one module frame for version text (footer, About dialog, `meta[name]`). Check the page's response headers by name. Ask the user whether a version endpoint exists. Report the kind and where it sits, never the value's product part.
- **Evidence:** One line per source found: kind (`selector`, `url`, `header`), top document or frame, immediate or delayed.
- **Impact if wrong:** Memory stays on the 7-day rule, regressions are not re-checked per build, and deploys do not trigger retests.

### CFG-04 — Build history actually recorded
- **Category:** Configuration · **Priority:** Medium · **Status:** Unverified · **Phase:** A (pre-reset)
- **Files:** `lib/qa_sdet/session.py:197`, `README.md:183`
- **Current understanding:** Assumed: almost every run on the work machine has build `unknown`, and `qa-mem stale` was rarely or never used.
- **Why verify:** It tells how much of memory already expired by date and whether any ticket was skipped as already tested after a deploy.
- **Question:** What share of stored runs has build `unknown`, how many distinct builds exist, what does memory hold as the current build, and did any ticket folder's `history.jsonl` list only `unknown`?
- **Procedure:** `qa-mem where`, `qa-mem history --builds 10`. Read-only SQL on `runs` and `meta` after reading `.schema`. Count ticket folders whose `.data/history.jsonl` has no known build.
- **Evidence:** Counts only.
- **Impact if wrong:** None directly; it sizes the problem CFG-03 describes.

### CFG-05 — The map page setting
- **Category:** Configuration · **Priority:** Low · **Status:** Unverified · **Phase:** A
- **Files:** `agents/qa-explorer.md:55`, `lib/qa_sdet/ops.py:177`
- **Current understanding:** `mapRoute` names one page whose canvas snapshots cannot read. The explorer then tests the controls around it and the calls behind it.
- **Why verify:** The plugin assumes at most one such page.
- **Question:** Does the app have canvas-drawn pages (maps, charts, diagrams), how many, and is `mapRoute` set to one of them?
- **Procedure:** Count pages in the code map whose rows mention a canvas or map component. Compare with the config.
- **Evidence:** Count and yes or no.
- **Impact if wrong:** Canvas pages other than `mapRoute` are tested as if snapshots could read them.

### CFG-06 — Source folders mapped
- **Category:** Configuration · **Priority:** Medium · **Status:** Unverified · **Phase:** A
- **Files:** `skills/qa-init/SKILL.md:11`, `lib/qa_sdet/codemap.py:11`
- **Current understanding:** `sourcePaths` lists the app's repositories. The code map has three areas: frontend, backend, tests. Which areas the work machine mapped was never reported.
- **Why verify:** Without a backend map, server rules and the `CLIENT/SERVER RULES DIFFER` hints do not exist. Without a tests map, locators that already work in a test suite are not used.
- **Question:** How many source folders are mapped, how many code-map rows does each area hold by kind, and does `qa-mem code --repos` flag a folder as missing?
- **Procedure:** `qa-mem code --repos`. Read-only SQL: rows grouped by `area` and `kind`.
- **Evidence:** A table of area, kind, rows, and the folder count.
- **Impact if wrong:** Whole card sections stay empty with no hint why.

### CFG-07 — The project's safety rules file
- **Category:** Configuration · **Priority:** Critical · **Status:** Missing · **Phase:** A
- **Files:** `README.md:114`, `lib/qa_sdet/ops.py:373`, `lib/qa_sdet/inbox.py:401`
- **Current understanding:** `<project>/qa-rules.md` is the only control over what an explorer does inside the app once the guard has approved a call. Both places that read it keep the first 4000 characters and drop the rest without a word. Whether the file exists on the work machine is unknown.
- **Why verify:** A missing file means no app-level limit at all. A long file means the last rules never reach an explorer.
- **Question:** Does `qa-rules.md` exist, how many rules and characters does it hold, and which of these does it cover: commands to devices, messages to people, settings shared by all users, bulk actions and imports, user and role management, records owned by other teams?
- **Procedure:** `wc -l -c '<project>/qa-rules.md'`. Read it and tick the six subjects. Quote no rule.
- **Evidence:** Exists or not, line count, character count, six ticks.
- **Impact if wrong:** An explorer acts on something the team forbids. See SAFE-01.

---

## AUTH: sign-in, session, roles

### AUTH-01 — How the plugin tells "signed out"
- **Category:** Authentication · **Priority:** Critical · **Status:** Assumed · **Phase:** B
- **Files:** `lib/qa_sdet/session.py:158`, `lib/qa_sdet/session.py:152`, `lib/qa_sdet/session.py:337`
- **Current understanding:** A page counts as signed out when its host equals `ssoHost` or it holds an `input[type="password"]`. The check runs once, right after the browser opens the URL, in the top document.
- **Why verify:** An app that redirects to sign-in from script a moment after load, shows its own "session expired" box, or just starts answering 401 looks signed in at that moment.
- **Question:** When the session has expired, what does opening the base URL show at once, after 2 seconds and after 5 seconds: the identity provider's page (is its host `ssoHost`?), a sign-in page on the app's own host, a box inside the app, or the app with failing calls? What does `qa-mem session-check` exit with in that state?
- **Procedure:** Wait for a natural expiry (reported every 60 to 90 minutes). Before signing in again run `qa-mem session-check; echo $?`. Then `qa-mem browser-open '<base url>'` and read `location.host` three times with `playwright-cli -s=qa --raw eval`, 0, 2 and 5 seconds after. Close the browser. Never sign out on purpose.
- **Evidence:** The exit code and the three hosts as `app host`, `sso host` or `other host`.
- **Impact if wrong:** A run tests a sign-in page or a dead session and reports false bugs, or a good session is reported expired and every run blocks.

### AUTH-02 — App pages that hold a password field
- **Category:** Authentication · **Priority:** High · **Status:** Assumed · **Phase:** A
- **Files:** `lib/qa_sdet/session.py:158`, `agents/qa-explorer.md:27`
- **Current understanding:** Any page with a password field in its top document is treated as a sign-in page: `page-start` answers `session expired` and closes the browser.
- **Why verify:** A user-management form, a profile page or a device-credentials form has such a field while the user is signed in.
- **Question:** How many pages of the app render a password field outside sign-in, and is the field in the shell page or inside a module frame?
- **Procedure:** Search the mapped source for `type="password"` and `type: 'password'`. Count files and the pages they belong to. For at most two such pages, run `qa-mem page-start` and read `status`.
- **Evidence:** Counts and the `status` values.
- **Impact if wrong:** Those pages can never be tested, and each attempt reports a false expiry.

### AUTH-03 — Expiry in the middle of a run
- **Category:** Authentication · **Priority:** High · **Status:** Unverified · **Phase:** A (pre-reset)
- **Files:** `references/run-setup.md:36`, `agents/qa-explorer.md:27`, `skills/qa-ticket/SKILL.md:42`
- **Current understanding:** An explorer that meets the sign-in page ends `BLOCKED` with scope `session`. The coordinator then signs in again once and repeats that page.
- **Why verify:** The session expires every 60 to 90 minutes there and long batches ran, so this path was hit, yet no report says how it went.
- **Question:** How many stored run files ended `BLOCKED` with each scope (`session`, `page`, `browser`)? For the `session` ones, did the same page run again afterwards and complete? How many runs ended with failing calls and no `BLOCKED`, which suggests an expiry nobody noticed?
- **Procedure:** Read `status` and `block_scope` in every `run-*.json` under `qa-out` and its archives. Count. For sessions lost unseen, count run files whose notes mention 401 on many calls.
- **Evidence:** Three counts, the recovered count, the suspected count.
- **Impact if wrong:** Results from dead sessions sit in memory as facts and bugs.

### AUTH-04 — Session lifetime
- **Category:** Authentication · **Priority:** Medium · **Status:** Partially verified · **Phase:** U
- **Files:** `skills/qa-login/SKILL.md:10`, `references/run-setup.md:11`
- **Current understanding:** The sign-in is checked once before a run. Reported lifetime is 60 to 90 minutes. Nothing warns before a long batch.
- **Why verify:** A known lifetime lets the plugin warn or re-check at the right moment.
- **Question:** Is the lifetime fixed from sign-in or extended by activity, does a check without a window count as activity, and what would have saved the most time: a warning before a long batch, a check before each page, or something else?
- **Procedure:** Compare sign-in times (the `.signed-in` stamp's date, masked) with the times runs blocked. Ask the user.
- **Evidence:** Minutes between sign-in and block for up to five cases.
- **Impact if wrong:** Batches keep dying partway.

### AUTH-05 — The role and tenant the plugin tests as
- **Category:** Authorization · **Priority:** High · **Status:** Missing · **Phase:** U
- **Files:** `references/run-json.md:41`, `references/heuristics.md:21`, `agents/qa-explorer.md:29`
- **Current understanding:** All runs use one signed-in browser profile, so one user and one role. A control that is missing or disabled is to be recorded as a `precondition`, not a bug. The repository knows nothing about the app's roles.
- **Why verify:** With an administrator account, permission checks prove nothing. With a limited account, many "missing" controls are correct.
- **Question:** Which kind of role does the test account have (full, limited), how many roles does the app define, is there a tenant or site switch, does a page show the role and tenant, and does a second account with another role exist for testing?
- **Procedure:** Ask the user. Read role names' count from the mapped source. Look at the shell page for a tenant or role label.
- **Evidence:** Role kind, role count, switch yes or no, second account yes or no.
- **Impact if wrong:** Permission findings are noise, or real authorization defects are recorded as preconditions.

### AUTH-06 — Does `api-probe` reach the app's API at all?
- **Category:** Authentication · **Priority:** High · **Status:** Assumed · **Phase:** B
- **Files:** `lib/qa_sdet/probe.py:119`, `references/playwright-cli-tips.md:200`, `agents/qa-explorer.md:42`
- **Current understanding:** `qa-mem api-probe` sends `fetch` from the page's top document with cookies included. It works when the API accepts the session cookie from that origin. An app that attaches a token in script answers 401 or 403, which the instructions call `needs_setup`.
- **Why verify:** The modules are on another origin than the shell, so cookies and cross-origin rules decide whether any probe works. If none does, three documented checks never run on this app.
- **Question:** For one read call a page itself made successfully, what does `qa-mem api-probe GET` of the same URL answer: the same status with data, 401 or 403, or a network error? Does the app's own call carry an `Authorization` header (name only)?
- **Procedure:** Pick one harmless GET from a request log. Open that page with `qa-mem page-start`, run the probe, compare statuses. Check the header names of the app's call in the browser's request list without printing values.
- **Evidence:** Both statuses and `cookie auth` or `token in script`.
- **Impact if wrong:** Server-boundary reads, permission reads and the mass-assignment probe are dead features here, and briefs still spend words on them.

### AUTH-07 — Calls whose bodies carry credentials but are not recognised
- **Category:** Privacy · **Priority:** Critical · **Status:** Assumed · **Phase:** A (pre-reset)
- **Files:** `lib/qa_sdet/probe.py:33`, `lib/qa_sdet/signals.py:96`, `agents/qa-explorer.md:66`
- **Current understanding:** `body-check --all` reads response bodies and skips a call only when a path segment is one of a fixed word list (`login`, `token`, `session`, `auth`, `oauth`, `sso`, `saml`, `password`, `me`, `profile`, `userinfo`, `whoami`, `currentuser` and a few more).
- **Why verify:** A token or user-profile call under another name (`connect`, `identity`, `account`, `users/current`, a vendor path) is read like any other, and its body can land in run files.
- **Question:** Which path shapes in the app return tokens or the signed-in user's details, and which of them contain none of the listed words? How many files under `qa-out` hold a JWT-looking string after scrubbing?
- **Procedure:** From request logs, list the path shapes of sign-in, token-refresh and user-detail calls, judged by name and by who calls them, never by printing a body. Mark each `caught` or `not caught`. Then `grep -rlc 'eyJ[A-Za-z0-9_-]\{20,\}' '<project>/qa-out'` and count files.
- **Evidence:** The shape table and the file count. No token text.
- **Impact if wrong:** Credentials sit in run folders and may be attached to a ticket.

---

## SAFE: side effects, shared data, privacy

### SAFE-01 — What in the test environment reaches the outside world
- **Category:** Safety · **Priority:** Critical · **Status:** Missing · **Phase:** U
- **Files:** `agents/qa-explorer.md:64`, `README.md:114`
- **Current understanding:** The explorer treats commands to devices, bulk actions, imports and settings for all users as questions for the user. That list is generic. The repository does not know what the real test environment is connected to.
- **Why verify:** An action that looks local can send a command, a message or a record to a real system.
- **Question:** Which actions in the test environment have effects outside it: real devices or simulators, e-mail, text messages or push notifications to real people, other environments, external partners, billing? For each: is it a simulator, and is it named in `qa-rules.md`?
- **Procedure:** Ask the user and read the team's environment notes. Try nothing.
- **Evidence:** A table of effect, real or simulated, covered by a rule or not.
- **Impact if wrong:** A test run causes a real-world effect.

### SAFE-02 — Test records: the `qa-sdet-` name and deleting afterwards
- **Category:** Safety · **Priority:** Critical · **Status:** Assumed · **Phase:** A (pre-reset)
- **Files:** `agents/qa-explorer.md:64`, `agents/qa-explorer.md:58`, `lib/qa_sdet/probe.py:52`
- **Current understanding:** Every record an explorer creates is named `qa-sdet-…`, and it deletes its own records through the app before it finishes. This assumes each form has a free-text name that accepts that text and each record type can be deleted by the test account.
- **Why verify:** A name field with a pattern or a length limit, or a record type that cannot be deleted, leaves unmarked or permanent test data in a shared environment.
- **Question:** How many run files list `Left in the app:` records, and of which kinds? Which record types can the test account create but not delete? Which create forms reject a name starting `qa-sdet-`?
- **Procedure:** Search the `notes` of every stored run file for `Left in the app`. Count by record kind (generic word). Ask the user about types that cannot be deleted.
- **Evidence:** Counts by kind and the two lists as generic kinds.
- **Impact if wrong:** Test data piles up in the shared environment or cannot be told from real data.

### SAFE-03 — Do "change nothing" modes really send no write?
- **Category:** Safety · **Priority:** High · **Status:** Partially verified · **Phase:** A (pre-reset)
- **Files:** `references/locators.md:15`, `lib/qa_sdet/signals.py:63`, `skills/qa-init/SKILL.md:15`
- **Current understanding:** A locators run must end with `WRITES SENT: none`; two runs on the work machine did. A write is any `POST`, `PUT`, `PATCH` or `DELETE` the request log shows, except telemetry exports at `/v1/traces`, `/v1/metrics` or `/v1/logs`.
- **Why verify:** An app that loads lists with `POST` (search bodies, GraphQL) shows writes on every page, which hides a real one. Other telemetry endpoints count as writes too.
- **Question:** Across all stored locators-mode run files, how many say something other than `none`, and for each listed call: is it a read sent as `POST`, telemetry, or a real change?
- **Procedure:** Read the `Writes sent:` part of `notes` in every `run-*-locators.json`. Classify each call by its path shape.
- **Evidence:** Runs total, runs with writes, calls by class.
- **Impact if wrong:** The safety line of locators mode is either always red or blind.

### SAFE-04 — Words for actions that destroy or send
- **Category:** Safety · **Priority:** High · **Status:** Assumed · **Phase:** A
- **Files:** `lib/qa_sdet/core.py:58`, `hooks/guard_bash.py:490`, `references/locators.md:5`
- **Current understanding:** The guard holds back a click only on a control named Delete or Remove. The crawl and the state finder skip links and states whose text matches log out, sign out, end session, delete or remove. The user chose that short list on purpose.
- **Why verify:** The app may name its dangerous actions differently, and its sign-out may be an icon with no such word.
- **Question:** Which button and menu labels in the app's source destroy, send or change something for others (generic verbs such as Purge, Clear, Reset, Deactivate, Revoke, Publish, Send, Activate, Deploy, Sync, Archive, Approve), with a count each? What text or accessible name does the sign-out control have?
- **Procedure:** Query code-map locator labels and values for those verbs and others of that kind. Count per verb. Read the sign-out control's accessible name from the shell page.
- **Evidence:** A verb table with counts and the sign-out label as `matches the pattern` or `does not`.
- **Impact if wrong:** A read-only pass opens or clicks a destructive control, or signs the browser out.

### SAFE-05 — Real personal data in the test environment
- **Category:** Privacy · **Priority:** High · **Status:** Missing · **Phase:** U
- **Files:** `README.md:211`, `references/bug-draft.md:8`
- **Current understanding:** Text files are scrubbed for tokens. Screenshots, videos and plain-prose data are not, and drafts are told to avoid real people's details.
- **Why verify:** If the environment holds copies of real data, every evidence image and video may show it.
- **Question:** Does the test environment hold real personal or customer data, or only synthetic data? Which page kinds show it?
- **Procedure:** Ask the user. Look at two evidence images for names, e-mail addresses, phone numbers or plates. Report yes or no.
- **Evidence:** One statement by the user and the two yes or no answers.
- **Impact if wrong:** Personal data leaves the machine in a ticket attachment.

### SAFE-06 — Does scrubbing catch this app's secrets?
- **Category:** Privacy · **Priority:** Critical · **Status:** Unverified · **Phase:** A (pre-reset)
- **Files:** `lib/qa_sdet/scrub.py:34`, `lib/qa_sdet/scrub.py:25`, `README.md:211`
- **Current understanding:** Ingest removes auth and cookie headers, known token formats, URL credentials, token query parameters and secret-named JSON keys. It was tested with synthetic strings only.
- **Why verify:** A real app has its own token shapes: signed URLs, opaque session ids, API keys under odd names.
- **Question:** After scrubbing, how many files under `qa-out` still hold: a `Bearer ` value, a JWT-looking string, a signed-URL parameter (`sig=`, `signature=`, `X-Amz-Signature`, `token=`, `code=`, `key=` with 20 or more characters), a 40-character or longer hex or base64 run, or a JSON key whose name contains `secret`, `password`, `apikey` or `token` with a value that is not `[REDACTED]`?
- **Procedure:** One `grep -rlE` per pattern over `qa-out` and its archives, counting files and naming the file kinds (`requests log`, `network evidence`, `run file`, `draft`). Print no match text.
- **Evidence:** A table of pattern, files, file kinds.
- **Impact if wrong:** Secrets reach Jira through attached evidence.

### SAFE-07 — Is the shareable plugin digest really anonymous?
- **Category:** Privacy · **Priority:** Critical · **Status:** Unverified · **Phase:** A (pre-reset)
- **Files:** `lib/qa_sdet/digest.py:439`, `skills/qa-feedback/SKILL.md:12`, `README.md:74`
- **Current understanding:** `qa-mem plugin-log export` writes a digest "with hosts, Jira keys, paths and typed values anonymized", meant to leave the work machine. It was tested on synthetic logs.
- **Why verify:** This file is built to be shared, so one company or product name in it is a real leak.
- **Question:** In `qa-mem plugin-log export --all --preview`, how many lines still hold a host name, a route word from the app, a ticket key, a person, company, product or module name, a record name or a typed value?
- **Procedure:** Run the preview (it writes nothing). Read it against the private name list of the instructions. Count leaks by kind. Quote none.
- **Evidence:** Lines total and leaks by kind.
- **Impact if wrong:** Work details leave the machine in a file labelled safe.

### SAFE-08 — Uploads, downloads and exports
- **Category:** Safety · **Priority:** Medium · **Status:** Missing · **Phase:** A
- **Files:** `references/playwright-cli-tips.md:130`, `references/locators.md:5`
- **Current understanding:** The tips cover uploads with three tiny files. Nothing covers downloads: an Export or Print button is only named as "a control that acts" in locators mode.
- **Why verify:** An export can start a background job, send an e-mail or save a file somewhere unknown.
- **Question:** How many pages have a file input, and how many have export, download, print or report buttons? What does an export do: a file download, a job, a message?
- **Procedure:** Count code-map locators whose label names upload, import, export, download, print or report. Ask the user what an export does.
- **Evidence:** Two counts and one sentence.
- **Impact if wrong:** Explorers trigger exports with side effects, or files pile up unseen.

### SAFE-09 — Other people working in the same environment
- **Category:** Safety · **Priority:** Medium · **Status:** Missing · **Phase:** U
- **Files:** `README.md:260`, `agents/qa-explorer.md:64`
- **Current understanding:** The plugin assumes one run per machine and treats the data as shared, but it assumes pages hold still while it reads them.
- **Why verify:** Other testers, automated suites and live feeds change lists and counts under a run, which reads as a defect.
- **Question:** Do other people or automated jobs change data in this environment during work hours, and do pages refresh on their own?
- **Procedure:** Ask the user. See API-07 for polling.
- **Evidence:** Yes or no with one example kind.
- **Impact if wrong:** False failures from data changed by others.

---

## NAV: routes, the app shell and frames

### NAV-01 — The shell-and-frames picture of the app
- **Category:** Navigation · **Priority:** High · **Status:** Partially verified · **Phase:** B
- **Files:** `lib/qa_sdet/crawl.py:18`, `lib/qa_sdet/crawl.py:24`, `lib/qa_sdet/core.py:485`
- **Current understanding:** Reported from the work machine: a shell page loads each module in an iframe from another origin, a second frame can show at the same time, and the frames carry an id. The plugin checks up to 5 shown frames per page, one level deep, and names a frame by its id, else its name, else its position. An id or name is used only when it is a plain word without three digits in a row.
- **Why verify:** These facts came from a few pages. Nested frames, generated ids or more than 5 frames break the frame prefix on every locator.
- **Question:** On five pages from different areas: how many iframes are shown, does each have an id or a name that is a plain stable word, is it on another origin than the shell, and does any frame hold a frame of its own?
- **Procedure:** For each page, `qa-mem page-start`, then one top-document eval that lists, per visible iframe, whether it has an id, a name, whether its `src` host differs from `location.host`, and its size. Reload once and compare the ids. Close.
- **Evidence:** A table: page shape, frames shown, id or name present, stable across reload, cross-origin, nested.
- **Impact if wrong:** Saved locators point at the wrong frame or at none.

### NAV-02 — The menu file that binds shell routes to module pages
- **Category:** Navigation · **Priority:** High · **Status:** Assumed · **Phase:** A
- **Files:** `lib/qa_sdet/scan.py:257`, `lib/qa_sdet/scan.py:270`, `lib/qa_sdet/codemap.py:360`, `references/code-map.md:39`
- **Current understanding:** The menu is a file whose name ends `config.json` and whose text holds `"nav"`, `"module"` and `"key"`. Each item has a `key`, a `title`, optional `children` and a `module` with an `id` and a `url`; a page's path is its keys joined by `/`. The folder holding that file (one level up when it is `public`, `static`, `assets` or `config`) is taken as the shell's own source, and code-map rows from outside it as the module's. That folder rule is a guess about the repository layout.
- **Why verify:** The rule decides which locators are checked in the frame and which in the shell page. A wrong guess confirmed a module's text locator on the shell's side bar once.
- **Question:** What is the menu file's path relative to its repository, with names replaced? Do module sources sit outside that file's folder: in the same repository, or in others? How many menu items does the file define, and how many does the app show to the test account? Does any menu entry come from somewhere else (an API, a feature switch, a role)?
- **Procedure:** Find the file with `git -C '<repo>' ls-files | grep 'config.json$'` and the three words. Count items with a `module`. Count the entries the shell page shows. Compare.
- **Evidence:** A path shape such as `a/b/public/config.json`, where modules sit, and the two counts.
- **Impact if wrong:** Shell and module rows are mixed up on every page where both paths match.

### NAV-03 — Module routes no menu item names
- **Category:** Navigation · **Priority:** High · **Status:** Partially verified · **Phase:** B
- **Files:** `lib/qa_sdet/codemap.py:317`, `lib/qa_sdet/codemap.py:333`, `lib/qa_sdet/crawl.py:28`
- **Current understanding:** A module page with no menu item of its own is opened under the shell path of its area, inferred from the menu's other items. The rule was drawn from two examples and confirmed on the admin sub-pages of the work machine.
- **Why verify:** An area the rule gets wrong opens a "not found" view that still answers 200, and every locator of that page stays unconfirmed.
- **Question:** How many routes does the crawl open at an inferred shell path, how many of them loaded their module (at least one locator matched), and how many are in `matched_none`?
- **Procedure:** Run one crawl (Phase B of the instructions). Read its JSON line and the run file's notes. Count by area.
- **Evidence:** Per area: inferred routes, loaded, none matched.
- **Impact if wrong:** Whole areas of the app are never verified, quietly.

### NAV-04 — The sub-page that opens with an empty frame
- **Category:** Navigation · **Priority:** Medium · **Status:** Unverified · **Phase:** B
- **Files:** `lib/qa_sdet/crawl.py:28`, `lib/qa_sdet/codemap.py:333`
- **Current understanding:** The work machine reported one admin sub-page whose module frame stays empty when opened by URL. The cause is unknown.
- **Why verify:** It may be one page, or the sign of a class of pages that need a selection or a parameter first.
- **Question:** On that page and on one sibling that works: what is the module frame's `src` path shape, does the page need something chosen on another page first, and how many pages in `matched_none` behave the same?
- **Procedure:** Open both with `qa-mem page-start`, read the frame's `src` from the top document, compare shapes.
- **Evidence:** Two path shapes and a count.
- **Impact if wrong:** A group of pages cannot be reached by URL and needs a way in.

### NAV-05 — Record ids in paths
- **Category:** Navigation · **Priority:** High · **Status:** Assumed · **Phase:** A (pre-reset)
- **Files:** `lib/qa_sdet/core.py:319`, `lib/qa_sdet/core.py:326`
- **Current understanding:** A path segment is taken as a record id, and written `:id`, when it is all digits, a UUID, 16 or more hex characters, or a route parameter form (`:x`, `{x}`, `[x]`, `<x>`, `${x}`).
- **Why verify:** Ids of another shape (short letter-digit codes, slugs, dates, compound ids) make one page and one bug hash per record. A real page name made of digits is merged into `:id`.
- **Question:** How many pages does memory hold, how many routes does the code map define, and how many memory pages differ from another only in one segment that looks like a record's id but was not masked? Which shapes do those segments have?
- **Procedure:** `qa-mem gaps --json` and read-only SQL on `pages`. Group routes by all segments but one. Report shapes such as "6 letters and digits".
- **Evidence:** Three counts and the shapes.
- **Impact if wrong:** Memory splits one page into many, or merges different pages.

### NAV-06 — Pages defined by a query string or a hash
- **Category:** Navigation · **Priority:** Medium · **Status:** Assumed · **Phase:** A
- **Files:** `lib/qa_sdet/core.py:287`, `references/playwright-cli-tips.md:63`
- **Current understanding:** A query string never makes a new page; a hash that starts `#/` or `#!/` does.
- **Why verify:** An app that picks a view with `?tab=` or `?view=` has several different screens stored as one page.
- **Question:** Does the app choose between different screens by a query parameter, and does it use hash routes?
- **Procedure:** Search the mapped router files for query-driven views. Look at five URLs while moving through the menu.
- **Evidence:** Yes or no for each, with a shape.
- **Impact if wrong:** Facts and coverage of different screens are mixed on one card.

### NAV-07 — Detail pages and the learned way in
- **Category:** Navigation · **Priority:** High · **Status:** Unverified · **Phase:** D
- **Files:** `lib/qa_sdet/ingest.py:238`, `lib/qa_sdet/gaps.py:23`, `references/run-setup.md:17`
- **Current understanding:** A page with `:id` is opened from its list page (`--open-record --target-route`). A run that does so teaches memory the way in, and the page leaves the `needs_id` list. A fix on 2026-11-29 (`0ad0159`) makes a locators run write its start page as a route; it has never run on the real app.
- **Why verify:** Until a way in is learned, detail pages are left out of every batch.
- **Question:** After one locators run on a list page with `--open-record --target-route '<detail route>'`: is the run file's `target` a route (not a full URL), did `needs_id` drop by one, and which `entry_route` does that detail page have now?
- **Procedure:** Phase D, run 2 of the instructions. Read the run file and `qa-mem gaps --json` before and after.
- **Evidence:** `target` kind, `needs_id` before and after, `entry_route` shape.
- **Impact if wrong:** Detail pages stay unreachable for batches.

### NAV-08 — Routes that should never be explored
- **Category:** Navigation · **Priority:** Medium · **Status:** Unverified · **Phase:** A
- **Files:** `skills/qa-init/SKILL.md:15`, `lib/qa_sdet/crawl.py:416`
- **Current understanding:** The crawl leaves out sign-in and sign-out pages by their path words. The work machine reported routes of a developer tool (mock pages) in `qa-mem gaps`.
- **Why verify:** A path pattern would let the plugin leave them out.
- **Question:** Which path shapes belong to developer tools, mock pages, error pages or external links, and how many routes each?
- **Procedure:** Group the code map's routes by first segment and mark the groups that are not the product.
- **Evidence:** Shapes with counts.
- **Impact if wrong:** Batches spend runs on pages that are not the app.

### NAV-09 — What an unknown or forbidden route looks like
- **Category:** Navigation · **Priority:** Medium · **Status:** Unverified · **Phase:** B
- **Files:** `lib/qa_sdet/session.py:358`, `lib/qa_sdet/crawl.py:28`
- **Current understanding:** `page-start` blocks a page only when its document answers 400 or more. A single-page app answers 200 for any path, so the only sign of a wrong route is "none of 5 or more locators matched".
- **Why verify:** A recognisable not-found or no-access view would let the plugin say so at once.
- **Question:** For a path that does not exist, what status does the document answer, and what does the app show: a not-found view with fixed text or a test id, the home page, or an empty frame? What does a page the role may not see show?
- **Procedure:** `qa-mem page-start` on one made-up path under the base URL. Read `status` and look for the view's heading in the shell and in the frame.
- **Evidence:** The status and the view kind, with whether it has a stable marker.
- **Impact if wrong:** Runs test a not-found view as if it were the page.

### NAV-10 — Is there anything for `discover` to follow?
- **Category:** Navigation · **Priority:** Medium · **Status:** Unverified · **Phase:** B
- **Files:** `lib/qa_sdet/crawl.py:571`, `skills/qa-explore/SKILL.md:25`
- **Current understanding:** `qa-mem discover` walks same-host `<a href>` links from the top document and does not follow a frame's own links. It has never been reported from the work machine.
- **Why verify:** A menu built from buttons or script handlers gives it nothing to walk.
- **Question:** How many same-host `a[href]` links does the shell page hold, and is the menu made of links or of buttons?
- **Procedure:** One read-only eval on the shell page that counts `a[href]` with the page's host and the menu's element kinds.
- **Evidence:** Two counts.
- **Impact if wrong:** `--discover` finds one page and looks broken.

### NAV-11 — Does a page settle before the plugin reads it?
- **Category:** Navigation · **Priority:** High · **Status:** Assumed · **Phase:** B
- **Files:** `lib/qa_sdet/crawl.py:278`, `references/playwright-cli-tips.md:156`, `lib/qa_sdet/session.py:246`
- **Current understanding:** The crawl, `locators-check`, the sign-in check and the build read all look at the page as soon as the browser reports it open. The tips say `goto` and `click` "return once the page has settled".
- **Why verify:** A module frame that loads after the shell, and data that arrives later still, can be read as empty.
- **Question:** On three pages: how many of the page's mapped locators match at 0, 1, 3 and 6 seconds after `page-start` returns?
- **Procedure:** The timing pass of Phase B: a locators-mode dispatch, `qa-mem page-start`, then `qa-mem locators-check` at once and again after 1, 2 and 3 more seconds with nothing opened in between. Note the `N new` of each check.
- **Evidence:** Per page, the confirmed count at each time.
- **Impact if wrong:** Locators are reported missing, builds unreadable and pages empty, only because the read was early.

---

## LOC: locators

### LOC-01 — The attribute that carries test ids
- **Category:** Locators · **Priority:** Medium · **Status:** Partially verified · **Phase:** A
- **Files:** `lib/qa_sdet/crawl.py:129`, `references/code-map.md:40`
- **Current understanding:** `getByTestId` reads `data-testid`. The crawl also counts `data-test` and `data-cy`. Framed test-id locators were confirmed on the work machine, so the app uses `data-testid` at least partly.
- **Why verify:** A second convention in parts of the app (another attribute, or ids built at run time) leaves those parts without stable locators.
- **Question:** Which attributes carry test ids in the source, with a count each, and what share of buttons, inputs and links on one busy page has one?
- **Procedure:** `git grep -c` per attribute name over the frontend source, summed. One read-only eval in a module frame that counts interactive elements with and without a test id.
- **Evidence:** Counts per attribute and one share.
- **Impact if wrong:** Mapped locators silently miss a convention.

### LOC-02 — Totals and the forms the tool cannot check
- **Category:** Locators · **Priority:** Medium · **Status:** Partially verified · **Phase:** A
- **Files:** `lib/qa_sdet/crawl.py:65`, `lib/qa_sdet/crawl.py:703`
- **Current understanding:** The tool checks seven locator forms. The work machine reported 26 mapped locators in a form it cannot check, about 24 of them chains.
- **Why verify:** The exact forms decide whether one more parser is worth writing.
- **Question:** What are the first and last line of `qa-mem locators` now, and which forms do the unchecked locators have, with a count each?
- **Procedure:** `qa-mem locators`. For pages it marks with a form the tool cannot check, `qa-mem locators '<route>'` and group the values by shape (`chain of two getBy`, `.first()`, `.filter(…)`, `xpath`, other).
- **Evidence:** The two lines with names masked and the shape table.
- **Impact if wrong:** Effort goes into a form that is rare.

### LOC-03 — Old rows saved by a frame's position
- **Category:** Locators · **Priority:** Medium · **Status:** Unverified · **Phase:** D
- **Files:** `lib/qa_sdet/ingest.py:257`, `lib/qa_sdet/core.py:476`, `lib/qa_sdet/crawl.py:755`
- **Current understanding:** Locators confirmed before 2026-11-28 name their frame by position, which fails while a dialog shows a second frame. A locators run should save them again by the frame's id and drop the old twin, across a shell page and its module page. The work machine saw "23 of 54" on one page; the explanation given was read from code, not checked.
- **Why verify:** Position-form rows are wrong on exactly the pages with dialogs.
- **Question:** How many pages show locators "saved by a frame's place" before and after one locators run on the page with the most of them, and does the run's last line say they were "saved again by their frame's id"?
- **Procedure:** `qa-mem locators` before. Phase D, run 1. `qa-mem locators` after.
- **Evidence:** Both counts and the last `locators-check` line.
- **Impact if wrong:** Briefs keep handing explorers locators that fail.

### LOC-04 — How many confirmed locators are right
- **Category:** Locators · **Priority:** High · **Status:** Unverified · **Phase:** B
- **Files:** `lib/qa_sdet/crawl.py:109`, `lib/qa_sdet/codemap.py:360`, `lib/qa_sdet/cards.py:197`
- **Current understanding:** "Confirmed" means the tool found an element that matches the locator's form in the right document. It never compares the element with the locator's name. One false confirmation is known (a module's text locator matched on the shell's side bar); its fix (`fe18bee`) has not run on the real app, and rows confirmed wrongly before stay until they expire.
- **Why verify:** A confirmed locator is handed to explorers as fact.
- **Question:** Of 20 confirmed locators picked at random on two pages, how many resolve to the control their saved name describes, how many to another control, how many to several? On the page of the known false confirmation: is that locator still listed as confirmed after a crawl, and how many of the page's confirmed locators have no frame in front?
- **Procedure:** After the Phase B crawl, take every fifth confirmed locator of two pages from `qa-mem card`. Resolve each without acting: `playwright-cli -s=qa --raw eval "el => el.tagName + ' | ' + (el.getAttribute('aria-label') || el.textContent.trim().slice(0, 40))" "<locator>"` (the element argument takes a locator as `click` does; if this version refuses one, `hover` the locator and read the line the command prints). Compare with the saved name.
- **Evidence:** Right, wrong, several out of 20, and the two answers for the known page.
- **Impact if wrong:** Explorers act on the wrong control with confidence.

### LOC-05 — Locators that match several elements
- **Category:** Locators · **Priority:** Low · **Status:** Unverified · **Phase:** A
- **Files:** `lib/qa_sdet/crawl.py:29`, `agents/qa-explorer.md:29`
- **Current understanding:** A locator that matches more than one element is saved with `[several]` in front of its name, and the explorer must narrow it before acting.
- **Why verify:** A high share would mean the code map's locators are too coarse for grids and repeated rows.
- **Question:** How many saved locators carry `[several]`, on how many pages, and what kinds are they (a row's button, a shared id)?
- **Procedure:** Read-only SQL on `locators`.
- **Evidence:** Counts and kinds.
- **Impact if wrong:** Explorers spend calls narrowing most locators.

### LOC-06 — Test ids that contain a record's id
- **Category:** Locators · **Priority:** Medium · **Status:** Assumed · **Phase:** A
- **Files:** `lib/qa_sdet/crawl.py:65`, `lib/qa_sdet/core.py:485`
- **Current understanding:** The tool accepts a pattern test id and saves the locator text as the code map gives it. A test id built from a record id or a row number is saved literally.
- **Why verify:** Such a locator is true for one record on one day.
- **Question:** How many saved locators hold a run of three or more digits or a UUID inside their value?
- **Procedure:** Read-only SQL on `locators` with a `GLOB` for digit runs.
- **Evidence:** One count and the shapes.
- **Impact if wrong:** Memory fills with locators that never match again.

### LOC-07 — Controls drawn outside the frame or hidden from roles
- **Category:** Locators · **Priority:** Medium · **Status:** Partially verified · **Phase:** D
- **Files:** `references/locators.md:13`, `references/playwright-cli-tips.md:169`
- **Current understanding:** Reported from the work machine: at least one drawer sits under a parent marked `aria-hidden`, so role locators never see it. A dialog can also be drawn in the shell page, outside the module's frame.
- **Why verify:** It decides how much of the app role-based locators can reach at all.
- **Question:** In one locators run, how many states opened in the shell page instead of the frame, and how many under an `aria-hidden` parent?
- **Procedure:** Phase D, run 1: the explorer's reply and the names left under `MISSING:`.
- **Evidence:** Two counts.
- **Impact if wrong:** Role and label locators from the code map are useless for dialogs.

### LOC-08 — Wait before a check: two instructions disagree
- **Category:** Locators · **Priority:** Low · **Status:** Contradictory · **Phase:** B
- **Files:** `references/locators.md:9`, `references/playwright-cli-tips.md:163`
- **Current understanding:** The tips say `click` returns once the page has settled, "so no `sleep` after them". The locators procedure puts `sleep 1` between the click and the check.
- **Why verify:** One of the two is wrong for this app, and each second counts 25 times a page.
- **Question:** After a click that opens a tab or a menu, does a check made at once find fewer locators than the same check one second later?
- **Procedure:** The timing pass of Phase B, on two states: click the opener, check at once, check again after `sleep 1`, press Escape.
- **Evidence:** The two counts per state.
- **Impact if wrong:** Either wasted time or missed locators.

### LOC-09 — Shadow roots and canvas controls
- **Category:** Locators · **Priority:** Medium · **Status:** Missing · **Phase:** B
- **Files:** `lib/qa_sdet/crawl.py:109`
- **Current understanding:** The tool's check walks the ordinary document tree. A Playwright locator can see into an open shadow root; the tool's check cannot.
- **Why verify:** A component library built on web components would hide most controls from the check, though the same locators work in a real run.
- **Question:** How many elements with a shadow root does one busy module page hold?
- **Procedure:** One read-only eval in the frame: count elements whose `shadowRoot` is set.
- **Evidence:** One count per page for two pages.
- **Impact if wrong:** Locators are reported missing that would work.

### LOC-10 — Pages at the locator limit
- **Category:** Locators · **Priority:** Low · **Status:** Contradictory · **Phase:** A
- **Files:** `lib/qa_sdet/core.py:54`, `README.md:180`
- **Current understanding:** The code keeps 200 confirmed locators per page. The README says 60.
- **Why verify:** The README is wrong unless the code is; a page at the limit silently loses its oldest locators.
- **Question:** What is the largest number of locators one page holds, and how many pages hold more than 60, and exactly 200?
- **Procedure:** Read-only SQL: `SELECT page, count(*) FROM locators GROUP BY page ORDER BY 2 DESC LIMIT 5`, pages masked.
- **Evidence:** The five counts.
- **Impact if wrong:** Locators vanish from busy pages unnoticed.

---

## MAP: the code map against the real app

### MAP-01 — The stack the scanner has to recognise
- **Category:** Code map · **Priority:** Medium · **Status:** Assumed · **Phase:** A
- **Files:** `lib/qa_sdet/scan.py:48`, `lib/qa_sdet/scan.py:58`, `lib/qa_sdet/scan.py:189`, `lib/qa_sdet/scan.py:191`
- **Current understanding:** The scanner picks files by suffix and by patterns of common web frameworks, takes a file with two or more `path:` or `<Route` entries as a router, and skips files over 400 KB.
- **Why verify:** A framework, a file suffix or a routing style it does not know drops files before any mapper sees them.
- **Question:** Which frontend framework and routing style, which backend languages and which test tools does the app use, and how many source files of each suffix did the last scan take and leave out?
- **Procedure:** Read the newest `scan-*.json` files under `qa-out/init` (or the archive). Compare their file counts per suffix with `git ls-files` counts per suffix in each source folder. Run no scan.
- **Evidence:** Stack named generically (for example "component framework with a route table"), and a table of suffix, in the repository, in the scan.
- **Impact if wrong:** Parts of the app are missing from the map without a trace.

### MAP-02 — Are all pages in the map?
- **Category:** Code map · **Priority:** High · **Status:** Unverified · **Phase:** A
- **Files:** `agents/qa-mapper.md:18`, `lib/qa_sdet/scan.py:286`
- **Current understanding:** Every page has one `route` row, from the menu file or from a router file a mapper read.
- **Why verify:** A page without a route row has no card, is in no batch and is never crawled.
- **Question:** How many menu items have no code-map page, how many code-map pages did the last crawl fail to load, and how many pages with locator rows have no route row?
- **Procedure:** Compare NAV-02's item list with `qa-mem code`. Read `routes` and `loaded` in the newest crawl's JSON line. One read-only SQL for pages with rows but no `route` kind.
- **Evidence:** Three counts.
- **Impact if wrong:** Pages the team uses are invisible to the plugin.

### MAP-03 — How accurate are the mapped rules and endpoints?
- **Category:** Code map · **Priority:** High · **Status:** Unverified · **Phase:** A
- **Files:** `agents/qa-mapper.md:5`, `references/code-map.md:41`, `references/planning.md:39`
- **Current understanding:** A small model read the source and wrote the rows. Rules feed boundary tests and the `RULES DIFFER` hints; endpoints link bugs across pages. Nothing ever compared rows with the source.
- **Why verify:** A wrong limit sends an explorer to test the wrong boundary and to raise a question about a difference that does not exist.
- **Question:** Of 30 rows picked evenly (15 `rule`, 15 `api`) across at least 10 pages: how many state what the source at their `file:line` states, how many are wrong, how many point at a line that moved or is gone?
- **Procedure:** Read-only SQL to pick every n-th row of each kind. Open each `file` at its line in the source folder. Compare the value with the code.
- **Evidence:** Right, wrong, moved, for each kind.
- **Impact if wrong:** Test design rests on invented limits.

### MAP-04 — The map against the build that is deployed
- **Category:** Code map · **Priority:** High · **Status:** Potentially outdated · **Phase:** A
- **Files:** `README.md:185`, `skills/qa-init/SKILL.md:21`
- **Current understanding:** The map is read from each source folder's working tree. The work machine once measured a 12-file difference between the working tree and the deployed tag.
- **Why verify:** A map ahead of the deployed build names controls and rules that are not on the test environment yet.
- **Question:** How does the team name the deployed version (a tag pattern, a pipeline page), how many frontend files differ today between the working tree and that version, and does the working tree hold local changes or sit on a feature branch?
- **Procedure:** `git -C '<repo>' status --short | wc -l`, `git -C '<repo>' rev-parse --abbrev-ref HEAD` (say `main-like` or `feature-like`), and `git diff --stat <deployed tag> | tail -1` when the tag is known. Ask the user how to know the deployed version.
- **Evidence:** Counts and the naming rule as a shape.
- **Impact if wrong:** Locators "missing" and rules "differing" are only version drift.

### MAP-05 — The rows lost in the worktree episode
- **Category:** Code map · **Priority:** Medium · **Status:** Unverified · **Phase:** A
- **Files:** `lib/qa_sdet/codemap.py:13`, `lib/qa_sdet/scan.py:507`
- **Current understanding:** A worktree step on 2026-11-28 cost the work machine 638 code-map rows, because the page limit counted two folders together. The limit is fixed since; the user chose to leave the lost rows.
- **Why verify:** Knowing which pages lost rows tells whether a small re-map is worth its cost.
- **Question:** How many rows does each mapped folder hold now, how many do the stored `code-map-*.json` files of that folder hold in total, and on how many pages do the two differ?
- **Procedure:** `qa-mem code --repos`. Sum `rows` per page in the archived `code-map-*.json` files with `python3 -c` or `jq`, and compare with SQL counts per page.
- **Evidence:** Rows now, rows in files, pages that differ.
- **Impact if wrong:** Pages have thin cards for no visible reason.

### MAP-06 — Pages at the code-map limit
- **Category:** Code map · **Priority:** Medium · **Status:** Contradictory · **Phase:** A
- **Files:** `lib/qa_sdet/codemap.py:13`, `references/code-map.md:44`, `agents/qa-mapper.md:28`
- **Current understanding:** The code keeps 200 rows per page and source folder. The mapper's reference says 200 per page; the mapper itself is told about 40.
- **Why verify:** Three numbers for one limit, and a page at the limit loses rows.
- **Question:** How many pages hold 200 rows from one folder, how many hold more than 40, and which kinds of rows dominate there?
- **Procedure:** Read-only SQL: rows per page and repo, top 10, with the kind split.
- **Evidence:** The top 10 as counts.
- **Impact if wrong:** Busy pages lose rules or endpoints first, unseen.

### MAP-07 — Linking frontend calls to backend endpoints
- **Category:** Code map · **Priority:** Medium · **Status:** Assumed · **Phase:** A
- **Files:** `lib/qa_sdet/codemap.py:278`, `references/code-map.md:43`, `lib/qa_sdet/codemap.py:430`
- **Current understanding:** A frontend call and a backend endpoint are the same when their paths match after base segments such as `api`, `rest`, `v1`, `x-api` are set aside. An endpoint more than 5 other pages call links nothing.
- **Why verify:** A gateway prefix, a per-module API host or versioning by header breaks the link, and with it the server-rule hints and bugs shared across pages.
- **Question:** What share of frontend `api` rows links to a backend row, and which path prefix shapes do the unlinked ones have?
- **Procedure:** Count frontend `api` rows. For 20 of them, `qa-mem code '<route>'` and see whether a backend row is shown with it. Group the unlinked by prefix shape.
- **Evidence:** Linked out of 20 and the prefix shapes.
- **Impact if wrong:** `CLIENT/SERVER RULES DIFFER` never appears, or appears for the wrong endpoint.

### MAP-08 — Existing automated tests as a source of locators
- **Category:** Code map · **Priority:** Medium · **Status:** Missing · **Phase:** A
- **Files:** `agents/qa-mapper.md:20`, `lib/qa_sdet/scan.py:72`
- **Current understanding:** The scanner maps end-to-end tests and page objects as a third area, because their locators already work.
- **Why verify:** Nobody reported whether the app has such tests or whether they were mapped.
- **Question:** Does the app have end-to-end tests or page objects, in which tool, in a folder that is mapped, and how many `tests` rows does the map hold?
- **Procedure:** `git ls-files` counts for common test folder and file names in each source folder. SQL count of `area='tests'`.
- **Evidence:** Tool kind, file count, row count.
- **Impact if wrong:** The best locators available are unused.

### MAP-09 — Features the test account cannot see
- **Category:** Code map · **Priority:** Medium · **Status:** Missing · **Phase:** U
- **Files:** `agents/qa-explorer.md:29`, `references/locators.md:9`
- **Current understanding:** The map holds everything the source defines. A control behind a feature switch, a licence or a role is mapped like any other and then "not found in the states opened".
- **Why verify:** It sets the ceiling for confirmed locators and explains missing controls.
- **Question:** Does the app use feature switches, licences or tenant settings that hide pages or controls in the test environment, and roughly how many mapped pages are not reachable for the test account?
- **Procedure:** Search the source for a feature-switch helper and count its uses. Ask the user which features are off.
- **Evidence:** Yes or no, a use count, a page count.
- **Impact if wrong:** Runs chase controls that cannot appear.

### MAP-10 — Labels in the source: text or translation keys
- **Category:** Code map · **Priority:** High · **Status:** Assumed · **Phase:** A
- **Files:** `references/code-map.md:40`, `lib/qa_sdet/crawl.py:65`
- **Current understanding:** The mapper writes role, label and text locators with the name "exactly as written" in the code. That works when the code holds the text the user sees.
- **Why verify:** With translation keys in the code, such locators hold a key or a guess, and only test-id locators can be right.
- **Question:** Does the frontend source hold user-facing text or translation keys, in which language does the test environment show the app, and what share of mapped locators of each form (`getByTestId`, `getByRole`, `getByLabel`, `getByText`, CSS) is confirmed?
- **Procedure:** Look at five components for a translation call. Read-only SQL: code-map locators grouped by the first word of their value, joined with what `qa-mem locators` counts as confirmed.
- **Evidence:** Text or keys, and a table of form, mapped, confirmed.
- **Impact if wrong:** Most non-test-id locators in memory can never match.

### MAP-11 — Mapping a worktree of the deployed tag
- **Category:** Code map · **Priority:** Medium · **Status:** Unverified · **Phase:** R
- **Files:** `lib/qa_sdet/scan.py:507`, `lib/qa_sdet/codemap.py:13`, `hooks/guard_tools.py:30`
- **Current understanding:** A git worktree of an already mapped folder starts from that folder's rows, so only differing files are re-mapped, and the page limit now counts each folder alone. Both fixes were tested with fixtures after the episode of MAP-05. The user removed the worktree and left this path.
- **Why verify:** It is the documented way to map the deployed build (MAP-04), and its last use lost data.
- **Question:** With a worktree at the deployed tag: does the scan name it under `reused`, what file count and token estimate does it print, is the first folder's row count unchanged afterwards, and does `qa-mem codemap-forget` of the worktree ask for permission?
- **Procedure:** Only with the user's yes and after the fresh start's backup exists (Phase R, step 6 of the instructions). Stop at once if the first folder's row count changes.
- **Evidence:** The scan's `reused`, files, tokens, and the row counts before, after the scan and after the forget.
- **Impact if wrong:** Mapping the deployed build costs a full re-map or loses rows again.

---

## API: network, signals and probes

### API-01 — Which kinds of API the app uses
- **Category:** API · **Priority:** High · **Status:** Missing · **Phase:** A (pre-reset)
- **Files:** `lib/qa_sdet/signals.py:62`, `lib/qa_sdet/signals.py:64`, `lib/qa_sdet/codemap.py:501`
- **Current understanding:** A call is treated as GraphQL or RPC when its path contains `graphql`, `/gql` or `rpc` anywhere, and as an API call when it contains `/api`, `graphql`, `rpc`, ends `.json` or holds a `/v<number>/` segment. The repository does not know what the real app uses.
- **Why verify:** `rpc` and `graphql` are matched inside longer words too. A whole feature set (operation names, mutation errors) applies only to GraphQL.
- **Question:** Over three pages' request logs, how many calls are plain REST, GraphQL, another RPC style or something else? How many calls does the `rpc` or `graphql` pattern match that are neither? How many of the app's own API calls match none of the API patterns?
- **Procedure:** Group the paths of three archived `requests-<slug>.log` files by shape. Test the two patterns with `grep -Eic`.
- **Evidence:** A table of style and count, plus the two miscounts.
- **Impact if wrong:** Bodies are read for the wrong calls, and an HTML error page on a real API call goes unseen.

### API-02 — Data that arrives outside the request list
- **Category:** API · **Priority:** High · **Status:** Missing · **Phase:** B
- **Files:** `lib/qa_sdet/signals.py:20`, `references/playwright-cli-tips.md:156`
- **Current understanding:** Every network check reads the browser's request list: one line per HTTP request with a status. Nothing looks at WebSocket messages or server-sent events.
- **Why verify:** An app that shows live data gets much of it over a socket. A failure there leaves no failed request and no body to read.
- **Question:** On three pages, does the app open a WebSocket or an event stream, and is page data (lists, counts, statuses) delivered that way?
- **Procedure:** One read-only eval per page that lists `performance.getEntriesByType('resource')` entries whose name starts `ws` or whose `initiatorType` is `eventsource`, by count. Read the request list for a `101` status or a stream that never ends.
- **Evidence:** Per page: sockets, streams, and which data they carry in one generic word.
- **Impact if wrong:** "No failed request" is taken as "the data is right" on the pages that matter most.

### API-03 — Requests, bodies and console lines of a module frame
- **Category:** API · **Priority:** High · **Status:** Partially verified · **Phase:** B
- **Files:** `lib/qa_sdet/signals.py:20`, `agents/qa-explorer.md:58`
- **Current understanding:** The request log and the console log are taken from the `qa` browser session as a whole. Request logs from the work machine held content, so some calls are listed. Whether a frame on another origin is fully covered was never checked.
- **Why verify:** The whole signal chain (failed calls, error bodies, console errors) depends on seeing what the module does, and the module is where the app lives.
- **Question:** On one module page: does `playwright-cli -s=qa requests` list the calls the module frame makes, can `response-body <n>` read one of them, and does `console error --all` hold messages that come from the frame's script?
- **Procedure:** `qa-mem page-start` on a module page. Count request lines per host. Read the body of one harmless GET of the module (first 80 characters, only to prove it reads; print none of it). Look for a console message whose source URL is on the module's host.
- **Evidence:** Counts per host shape, body readable yes or no, frame console lines yes or no.
- **Impact if wrong:** Signals cover only the shell, which does almost nothing.

### API-04 — Normal answers that look like failures
- **Category:** API · **Priority:** High · **Status:** Assumed · **Phase:** A (pre-reset)
- **Files:** `lib/qa_sdet/signals.py:60`, `references/playwright-cli-tips.md:57`, `agents/qa-explorer.md:38`
- **Current understanding:** A 2xx JSON body counts as a hidden failure when it has `error` or `errors`, `success` or `ok` false, `status` equal to `error`, or a batch count such as `failed`, `failures` or `errorCount` above zero.
- **Why verify:** In an app that monitors things, `status: "error"`, `errorCount: 3` or `failed: 2` can be the data itself: the state of a device or a job.
- **Question:** Of the signals memory holds as a 200 with an error body or a partial failure, how many are real failures of the call, and how many are data that merely uses those words?
- **Procedure:** `qa-mem signals --status ALL`. For up to 10 such signals, find the call in a request log and judge by the endpoint's purpose. Print no body.
- **Evidence:** Real, data, unclear, out of the sample.
- **Impact if wrong:** Every run reports severe signals that are ordinary data, and explorers draft bugs from them.

### API-05 — Telemetry and other background calls
- **Category:** API · **Priority:** Medium · **Status:** Partially verified · **Phase:** A (pre-reset)
- **Files:** `lib/qa_sdet/signals.py:63`, `skills/qa-memory/SKILL.md:19`
- **Current understanding:** Only OpenTelemetry exports at `/v1/traces`, `/v1/metrics` and `/v1/logs` are set apart as telemetry, as the work machine reported them.
- **Why verify:** Other monitoring, analytics or feature-switch calls show as writes or as failed-request noise on every page.
- **Question:** Which other background call shapes does the app send on every page (monitoring, analytics, switches, heartbeats), with a count each over three logs, and how many signals did the user mark as ignored?
- **Procedure:** Find the paths that appear in all three request logs. `qa-mem signals --status ALL` for the ignored count.
- **Evidence:** Shapes with counts and the ignored count.
- **Impact if wrong:** Reports carry the same noise on every page.

### API-06 — The signals that repeat on every run
- **Category:** API · **Priority:** Medium · **Status:** Unverified · **Phase:** A (pre-reset)
- **Files:** `lib/qa_sdet/signals.py:24`, `lib/qa_sdet/ingest.py:593`
- **Current understanding:** REPORT.md lists failed requests and console errors that no bug or note explains. Memory keeps them per page and marks one first seen in a run as new.
- **Why verify:** The most frequent signals show which rules are too eager for this app (aborted calls on navigation, a 401 before a token refresh, a 404 for an optional file).
- **Question:** What are the 10 most frequent signal shapes in memory, with the number of pages and runs each showed on, and which of them are harmless by nature?
- **Procedure:** Read-only SQL on `signals`, grouped by kind and a masked key.
- **Evidence:** The top 10 as kind, status code, pages, runs, harmless yes or no.
- **Impact if wrong:** Real signals are buried under routine ones.

### API-07 — Polling and the request-loop rule
- **Category:** API · **Priority:** High · **Status:** Assumed · **Phase:** A (pre-reset)
- **Files:** `lib/qa_sdet/signals.py:56`, `README.md:100`
- **Current understanding:** The same GET made 5 times in one page visit is reported as a request loop, a likely defect.
- **Why verify:** A page that refreshes its data every few seconds makes 5 calls within a minute, and an explorer stays 10 minutes.
- **Question:** Do pages poll, at what interval, and how many loop signals does memory hold on how many pages?
- **Procedure:** In one request log, count the most repeated GET and divide the visit's length by it. Count loop signals with SQL.
- **Evidence:** Interval in seconds, loop signals, pages.
- **Impact if wrong:** Every polling page carries a false severe signal.

### API-08 — Forms: are they forms?
- **Category:** API · **Priority:** High · **Status:** Assumed · **Phase:** B
- **Files:** `references/playwright-cli-tips.md:183`, `references/playwright-cli-tips.md:19`, `agents/qa-explorer.md:42`
- **Current understanding:** The recipes for many values at once and for bypassing the page's own checks take the first `<form>`, find an input by its `name`, set its value through the native setter, fire `input` and `change`, and call `requestSubmit()`. They read the answer from a `[role=status]` element.
- **Why verify:** Component libraries often have no `<form>`, no `name`, custom dropdowns instead of `<select>`, and their own toast element. Then neither recipe works as written, and the explorer improvises on every page.
- **Question:** On three pages with a create or edit form, inside the module frame: how many `<form>` elements, inputs with a `name`, native `<select>` elements and custom list boxes are there, and which element shows the result of a save (its role)?
- **Procedure:** Open each form with its Add or New button (type nothing, cancel afterwards). One read-only eval in the frame that counts those four kinds and lists the roles of live regions.
- **Evidence:** A table per page of the four counts and the result element's role.
- **Impact if wrong:** The server-boundary check, a core promise of the plugin, does not run on this app.

---

## UI: what the instructions assume about the pages

### UI-01 — Running a script inside a frame
- **Category:** UI · **Priority:** High · **Status:** Unverified · **Phase:** B
- **Files:** `references/playwright-cli-tips.md:28`, `lib/qa_sdet/crawl.py:24`
- **Current understanding:** Every script in the tips reads the top document. To read a module, the explorer passes the ref of an element inside the frame and wraps the script as `el => (<script>)`; it then runs in the frame. This was tried on a fixture with a frame on another origin, never on the real app.
- **Why verify:** Every recipe (broken output, states, waits, forms) depends on this one move.
- **Question:** With a ref of an element inside the module frame, does `playwright-cli -s=qa --raw eval "el => location.host + ' | ' + document.title" <ref>` print the module's host, not the shell's?
- **Procedure:** `qa-mem page-start` on a module page, `playwright-cli -s=qa find '<a word on the page>'` for a ref that starts `f`, then the eval. Report the host as `shell host` or `module host`.
- **Evidence:** The answer and the error text if it failed.
- **Impact if wrong:** No scripted check sees the page's content.

### UI-02 — The broken-output probe on real pages
- **Category:** UI · **Priority:** High · **Status:** Unverified · **Phase:** B
- **Files:** `references/playwright-cli-tips.md:75`, `agents/qa-explorer.md:44`
- **Current understanding:** One script lists visible breakage: `NaN`, `undefined`, leaked templates and translation keys, a count of zero, raw timestamps, names in capitals with underscores, a percentage over 100, broken images, a page wider than the window, busy regions, unnamed controls, duplicate ids, covered controls. Each hit is "a lead". It runs after every load and every save.
- **Why verify:** A technical app shows capitals-with-underscores codes, raw timestamps, dotted names and large percentages on purpose. A probe that always answers with 20 leads costs turns and tempts false bugs.
- **Question:** On three module pages, run inside the frame: how many hits of each kind does the probe return, and how many of them are real defects?
- **Procedure:** Use UI-01's wrap with the probe's script as the tips file gives it. Judge each hit by looking at the page. Read-only.
- **Evidence:** A table of kind, hits, real.
- **Impact if wrong:** The probe is noise on this app, or it is switched off where it would help.

### UI-03 — Finding tabs, menus and dialogs
- **Category:** UI · **Priority:** Medium · **Status:** Unverified · **Phase:** B
- **Files:** `lib/qa_sdet/crawl.py:175`, `references/playwright-cli-tips.md:63`, `lib/qa_sdet/ingest.py:501`
- **Current understanding:** In-page states are found by `[role=tab]`, `[aria-haspopup]`, `[aria-expanded]`, `[role=menuitem]` and `details > summary`, at most 40 per page.
- **Why verify:** A component library that draws tabs and menus without those attributes yields no states; one that marks every row's menu yields 40 copies of the same.
- **Question:** On three pages, how many states does the script find in the frame, how many distinct tabs, menus and dialog openers does a person count, and how many found states are repeats of one row control?
- **Procedure:** Run the tips file's script through UI-01's wrap. Count by eye.
- **Evidence:** Per page: found, real, repeats.
- **Impact if wrong:** `UNVISITED STATES` is empty or full of duplicates.

### UI-04 — How the app reports the result of an action
- **Category:** UI · **Priority:** Medium · **Status:** Missing · **Phase:** U
- **Files:** `references/playwright-cli-tips.md:163`, `references/heuristics.md:16`
- **Current understanding:** The instructions wait up to 10 seconds for "the thing itself" and expect a message with text. They name no element because the app is unknown.
- **Why verify:** A toast that disappears after 3 seconds is gone before a second call reads it.
- **Question:** How does the app confirm a save and report a failure (toast, banner, inline text, dialog), with which role or test id, and how long does it stay?
- **Procedure:** Ask the user, and read the source of the shared notification component for its role and its timeout.
- **Evidence:** Kind, role, seconds.
- **Impact if wrong:** Explorers record "no confirmation shown" for saves that confirmed.

### UI-05 — Dialogs for leaving and deleting
- **Category:** UI · **Priority:** Medium · **Status:** Missing · **Phase:** A
- **Files:** `references/playwright-cli-tips.md:125`, `agents/qa-explorer.md:58`
- **Current understanding:** Leaving a changed form shows either a browser dialog, a box inside the page or nothing. Deleting a test record needs one confirmation, sometimes with a word typed.
- **Why verify:** The answer is the same on every page, so it should be a stored fact, not a question each run asks again.
- **Question:** Does the app guard unsaved changes, with which kind of dialog, and what does its delete confirmation ask for?
- **Procedure:** Read the shared dialog components in the source. Count how many run files raised a question about unsaved changes.
- **Evidence:** Two kinds and the question count.
- **Impact if wrong:** The same open question appears in every report.

### UI-06 — Which recipes apply to this app at all
- **Category:** UI · **Priority:** Medium · **Status:** Missing · **Phase:** A
- **Files:** `references/playwright-cli-tips.md:101`, `references/playwright-cli-tips.md:141`, `references/playwright-cli-tips.md:149`, `references/heuristics.md:23`
- **Current understanding:** Every explore and ticket run reads the whole tips file (about 30 KB). It holds recipes for a narrow window, dark mode, uploads, second tabs, fields made of parts, overflow toolbars, virtual grids, a canvas map and an encoding canary, and a list of domain ideas.
- **Why verify:** A recipe for something the app does not have is read on every run and can never pay off.
- **Question:** For each of these, does the app have it: a layout for narrow windows, a dark theme, file inputs, links that open a new tab, time or date fields made of separate parts, toolbars with an overflow menu, grids that draw only visible rows, a canvas map? Which of the domain ideas (time zones, coordinates, device ids, status changes, overlapping schedules) fit the product?
- **Procedure:** Search the mapped source for each (theme switch, `type="file"`, `target="_blank"`, grid library, canvas). Tick yes or no.
- **Evidence:** A tick list.
- **Impact if wrong:** Tokens on every run for checks that cannot apply.

### UI-07 — Grids
- **Category:** UI · **Priority:** Low · **Status:** Partially verified · **Phase:** A
- **Files:** `references/playwright-cli-tips.md:172`, `references/heuristics.md:15`
- **Current understanding:** Added after a report from the work machine: grids draw only the rows in view, and a cell is found by a column attribute such as `col-id` or `data-field`.
- **Why verify:** The two attribute names are examples. The real one decides whether saved cell locators work.
- **Question:** Which attribute names a cell's column in the app's grid, how does the grid state its total, and are sorting and filtering done by the server or in the browser?
- **Procedure:** Read one grid's markup in a module frame (attribute names only) and its request on a sort click in an archived log.
- **Evidence:** The attribute name, the total's text shape, server or browser.
- **Impact if wrong:** Sort and order checks judge the wrong rows.

### UI-08 — Evidence images inside a frame
- **Category:** UI · **Priority:** High · **Status:** Unverified · **Phase:** A (pre-reset)
- **Files:** `references/playwright-cli-tips.md:230`, `lib/qa_sdet/evidence.py:41`, `README.md:79`
- **Current understanding:** Inside a frame the image is taken by ref, and the browser draws a red box with no label. The run file then says `annotated` true or false, and the label text goes into the draft.
- **Why verify:** The image is the proof a developer looks at. Nobody has checked that the box is on the right element on the real app.
- **Question:** Of the evidence images in the stored run folders: how many exist per bug and per checked case, how many are marked `annotated`, and in five opened by hand, is the red box on the element the bug or case is about?
- **Procedure:** Count `evidence/*.png` against bugs and cases in the run files. Open five images.
- **Evidence:** Counts and right, wrong, no box, out of five.
- **Impact if wrong:** Reports attach images that prove nothing.

### UI-09 — Bug videos
- **Category:** UI · **Priority:** Low · **Status:** Unverified · **Phase:** A (pre-reset)
- **Files:** `references/playwright-cli-tips.md:32`
- **Current understanding:** Each bug gets a `.webm` of its clean-state repro, with each action named in the picture.
- **Why verify:** The commands depend on the playwright-cli version (ENV-02), and a video shows whatever is on screen.
- **Question:** How many bug drafts have a video, how large are they, and does one opened by hand show the repro steps?
- **Procedure:** Count `evidence/*.webm` against `bugs/*.md`. `ls -l` sizes. Open one.
- **Evidence:** Counts, size range, yes or no.
- **Impact if wrong:** The video step fails silently on every bug.

### UI-10 — Dates, times and numbers
- **Category:** UI · **Priority:** Medium · **Status:** Missing · **Phase:** U
- **Files:** `references/planning.md:38`, `references/heuristics.md:23`
- **Current understanding:** Cases state dates, times and numbers "as the UI shows them". The repository does not know the app's formats or time zone rules.
- **Why verify:** A time shown in a site's zone, the browser's zone or UTC decides most date cases, and the browser without a window may run in another zone than the user's.
- **Question:** In which time zone does the app show times (the browser's, the site's, UTC), in which formats, and which zone does the plugin's browser report?
- **Procedure:** Ask the user. `playwright-cli -s=qa --raw eval "Intl.DateTimeFormat().resolvedOptions().timeZone"`.
- **Evidence:** The rule in one sentence and the browser's zone kind (`local`, `UTC`, other).
- **Impact if wrong:** Date and time cases pass or fail by accident.

---

## MEM: what memory holds about the app

### MEM-01 — Inventory of memory
- **Category:** Memory · **Priority:** Medium · **Status:** Unverified · **Phase:** A (pre-reset)
- **Files:** `lib/qa_sdet/core.py:81`, `README.md:178`
- **Current understanding:** Memory is one SQLite file per app. Only scattered numbers were ever reported from the work machine.
- **Why verify:** Every later answer needs a baseline, and the fresh start removes part of it.
- **Question:** How many rows does each table hold, split where it matters: facts by kind, pinned and stale; locators with and without a frame; bugs by status; runs by mode and status; signals active and ignored; questions open and resolved; page states visited and not; code-map rows by area and kind?
- **Procedure:** `qa-mem where`, then `sqlite3 -readonly '<db>' .schema` and one `SELECT count(*) … GROUP BY` per split.
- **Evidence:** One table of numbers.
- **Impact if wrong:** None; it is the baseline.

### MEM-02 — Are the stored facts true?
- **Category:** Memory · **Priority:** High · **Status:** Unverified · **Phase:** B
- **Files:** `references/run-json.md:43`, `agents/qa-explorer.md:29`, `lib/qa_sdet/core.py:53`
- **Current understanding:** A fact is written by an explorer that "saw" it or read it in a ticket. Later runs treat facts from a ticket, pinned facts and decisions as requirements. Nobody ever checked a fact against the app.
- **Why verify:** A wrong fact becomes the oracle of later runs: it turns right behaviour into a bug and a bug into a pass.
- **Question:** Of 20 facts picked evenly across kinds and pages: how many are true on the app today, how many false, how many no longer apply, how many cannot be checked by looking?
- **Procedure:** Read-only SQL to take every n-th fact. For each, open its page with `qa-mem page-start` and look, without changing anything, or read the ticket it names. At most 6 pages.
- **Evidence:** True, false, outdated, cannot check, per fact kind.
- **Impact if wrong:** Memory teaches every later run something false.

### MEM-03 — Decisions, pinned facts and preconditions
- **Category:** Memory · **Priority:** High · **Status:** Unverified · **Phase:** A (pre-reset)
- **Files:** `lib/qa_sdet/cards.py:129`, `references/planning.md:28`, `skills/qa-memory/SKILL.md:21`
- **Current understanding:** An answered question shows on every later card of its page as a decision, and counts as a stated requirement. A card says an approval among them permits nothing now. Preconditions tell later runs not to report a missing control.
- **Why verify:** An old permission, a withdrawn decision or a wrong precondition silently steers every run on that page.
- **Question:** How many resolved questions, pinned facts and precondition facts does memory hold; how many resolved answers are a permission ("yes, go ahead", "approved") and not a rule of the app; how many does the user call outdated?
- **Procedure:** `qa-mem questions resolved`, read-only SQL for pinned and precondition facts. Classify each answer as `rule` or `permission`. Show the user the list on screen and ask which are outdated.
- **Evidence:** Counts per class.
- **Impact if wrong:** Explorers skip real defects as "preconditions" or lean on a permission given once.

### MEM-04 — How many drafted bugs were real
- **Category:** Memory · **Priority:** High · **Status:** Unverified · **Phase:** A (pre-reset)
- **Files:** `README.md:174`, `references/bug-draft.md:3`, `lib/qa_sdet/core.py:59`
- **Current understanding:** Explorers run on a small model. The README's claim that it finds the same bugs as a larger one comes from a fixture with planted bugs.
- **Why verify:** The share of real bugs among drafts is the plugin's most important quality number, and the fresh start erases the data it comes from.
- **Question:** How many bugs does memory hold per status, how many drafts did the user file, reject or leave untouched, what were the three most common reasons for a rejection, and how many drafts describe the same defect under different hashes?
- **Procedure:** `qa-mem bugs` for each status, counts by SQL. Ask the user for the reasons. Group titles by eye for repeats.
- **Evidence:** A status table, three reasons as generic kinds, a repeat count.
- **Impact if wrong:** The team trusts or distrusts drafts without a number.

### MEM-05 — Recognising a bug that is already known
- **Category:** Memory · **Priority:** Medium · **Status:** Unverified · **Phase:** A (pre-reset)
- **Files:** `lib/qa_sdet/memory.py:282`, `skills/qa-memory/SKILL.md:17`
- **Current understanding:** A bug's hash is its page plus its symptom text, so wording decides whether two sightings are one bug. Since 2026-11-28 a symptom that quotes a thrown error is matched on every page; the work machine had drafted one such error three times. That fix never ran there.
- **Why verify:** Duplicates inflate bug counts and fail tickets twice.
- **Question:** For the thrown error that was drafted several times: does `qa-mem bug-match` on a page it was not drafted on list it when given its message?
- **Procedure:** `qa-mem bug-match '<another page>' '<the error's own message>'` before the fresh start.
- **Evidence:** Listed or not, with the advice line it prints.
- **Impact if wrong:** The same defect is drafted again on every page.

### MEM-06 — What the 7-day rule has already removed
- **Category:** Memory · **Priority:** High · **Status:** Assumed · **Phase:** A
- **Files:** `lib/qa_sdet/cards.py:638`, `lib/qa_sdet/cards.py:634`, `skills/qa-init/SKILL.md:17`
- **Current understanding:** With an unknown build, a confirmed locator and a coverage entry count for 7 days from their run.
- **Why verify:** The work machine confirmed about 1,900 locators over several days at a real cost. A week later they may all read as unconfirmed.
- **Question:** How many locators does `qa-mem locators` count as confirmed today, how many rows does the `locators` table hold, and what is the date of the oldest and newest confirmation?
- **Procedure:** `qa-mem locators` first line, SQL count and `min`/`max` of the time column.
- **Evidence:** Three numbers and two dates.
- **Impact if wrong:** The confirmation work has to be redone every week until a build can be read (CFG-03).

### MEM-07 — Quality of the stored page states
- **Category:** Memory · **Priority:** Low · **Status:** Unverified · **Phase:** A
- **Files:** `lib/qa_sdet/ingest.py:501`, `references/run-json.md:44`
- **Current understanding:** Memory keeps up to 60 states per page, and cards list the unvisited ones for explore runs.
- **Why verify:** Repeats and noise in that list send explore runs to open the same menu many times.
- **Question:** On the three pages with the most states: how many are distinct to a person, and how many are repeats?
- **Procedure:** Read-only SQL on `page_states`, masked keys grouped by kind.
- **Evidence:** Per page: stored, distinct, repeats.
- **Impact if wrong:** Explore runs spend their turns on duplicates.

### MEM-08 — Do coverage targets match the fields they tested?
- **Category:** Memory · **Priority:** Medium · **Status:** Unverified · **Phase:** A (pre-reset)
- **Files:** `references/run-json.md:48`, `README.md:184`
- **Current understanding:** A card lists code-map rule fields that no coverage target names. A target matches a rule by its label words.
- **Why verify:** An explorer that names a field its own way leaves the field "untested" forever.
- **Question:** On two pages explored at least twice: how many fields does the card list under `UNTESTED TARGETS` that a stored coverage row clearly tested under another name?
- **Procedure:** `qa-mem card '<route>'` and the page's `coverage` rows side by side.
- **Evidence:** Listed as untested, of which really tested.
- **Impact if wrong:** Explore runs never reach "saturated" and repeat work.

### MEM-09 — Health of the database file
- **Category:** Memory · **Priority:** Low · **Status:** Unverified · **Phase:** A
- **Files:** `lib/qa_sdet/doctor.py:261`, `README.md:196`
- **Current understanding:** One file per `app` value, in WAL mode.
- **Why verify:** A stray second file or a damaged one explains odd reads.
- **Question:** How many `.db` files sit in the data folder, how large is the app's, does `PRAGMA integrity_check` say `ok`, and is a `-wal` file left when nothing runs?
- **Procedure:** `ls -l` on the folder `qa-mem where` names (file names masked to `app.db`, `backup-n.db`), and the pragma with `sqlite3 -readonly`.
- **Evidence:** Count, size, `ok` or not, yes or no.
- **Impact if wrong:** Reads come from the wrong or a broken file.

---

## JIRA: tickets, requirements and the team's process

### JIRA-01 — acli version and the commands the plugin runs or prints
- **Category:** Jira · **Priority:** High · **Status:** Partially verified · **Phase:** A
- **Files:** `lib/qa_sdet/inbox.py:367`, `lib/qa_sdet/report_blocks.py:323`, `lib/qa_sdet/report_blocks.py:329`, `skills/qa-inbox/SKILL.md:12`
- **Current understanding:** The plugin runs `acli jira workitem view … --fields … --json`, `comment list --key … --json` and `search --jql … --fields … --limit … --json` (with `--paginate` in one place). It prints, for the user to run, `workitem create --project … --type Bug --summary … --description-file …`, `comment create --key … --body-file …` and `link create --out … --in … --type … --yes`. The flag names were taken from one acli version.
- **Why verify:** The user copies the printed commands. A flag that this acli does not know fails at the moment of filing.
- **Question:** Which acli version is installed, and does the help of each of those six commands list every flag named above?
- **Procedure:** `acli --version`, then `--help` on each command. Compare flag names. Run no create, comment or link command.
- **Evidence:** The version and a table of command, flag, known or unknown.
- **Impact if wrong:** Filing commands in every report are wrong.

### JIRA-02 — The shape of a ticket as acli returns it
- **Category:** Jira · **Priority:** High · **Status:** Partially verified · **Phase:** A
- **Files:** `lib/qa_sdet/inbox.py:384`, `lib/qa_sdet/inbox.py:357`, `lib/qa_sdet/memory.py:499`, `lib/qa_sdet/memory.py:500`
- **Current understanding:** The description and the acceptance-criteria field are plain text or a rich-text tree of type `doc`, which the plugin flattens. A filed bug counts as done when its status is one of done, closed, resolved, verified, released, and as rejected when its resolution is one of ten English phrases.
- **Why verify:** A checklist add-on, a table or another field type for criteria is not flattened. A workflow with other status or resolution names never marks a bug fixed, or marks a rejected one fixed.
- **Question:** For one ticket the user picks: which JSON type do `description` and the criteria field have (`string`, `doc`, list, other), where do the criteria live (description, a custom field, a checklist, sub-tasks), and which status and resolution names does the bug workflow use for finished and for rejected work?
- **Procedure:** `acli jira workitem view <KEY> --fields '<the fields>' --json` piped into a script that prints only key names and value types. Ask the user for the workflow's names, or read them from two closed bugs.
- **Evidence:** A type table and two name lists marked `in the plugin's list` or `not`.
- **Impact if wrong:** Plans miss the criteria, and filed bugs never turn fixed in memory.

### JIRA-03 — Are the planned criteria the ticket's criteria?
- **Category:** Requirements · **Priority:** High · **Status:** Unverified · **Phase:** A (pre-reset)
- **Files:** `references/jira.md:7`, `references/planning.md:28`, `skills/qa-ticket/SKILL.md:21`
- **Current understanding:** The plan numbers the ticket's acceptance criteria and gives each at least one case. When a ticket states none, the plugin offers the criteria its description implies. A passing run then means "the cases passed", which is only as good as the criteria behind them.
- **Why verify:** A run can pass every case and still miss what the ticket asked for.
- **Question:** For three tickets tested before: how many criteria does the ticket state, how many does `plan.json` hold, which are missing, merged or invented, and how many cases test something no criterion states?
- **Procedure:** Read each ticket with `acli jira workitem view` and its `qa-out/<KEY>/.data/plan.json` (or the archive's). Compare by eye. Report numbers and a generic word per difference.
- **Evidence:** Per ticket: stated, planned, missing, invented, cases without a criterion.
- **Impact if wrong:** Verdicts answer a different question than the ticket's.

### JIRA-04 — What the team expects of a QA result
- **Category:** Requirements · **Priority:** High · **Status:** Missing · **Phase:** U
- **Files:** `README.md:104`, `README.md:112`, `references/bug-draft.md:3`
- **Current understanding:** The plugin decides four verdicts by fixed rules, writes a plain-text comment, and rates bugs CRITICAL, HIGH, MEDIUM or LOW. A ticket fails when any case fails or when a confirmed CRITICAL or HIGH bug belongs to it, and an untagged bug found on one of its pages belongs to it. These rules were designed without the team.
- **Why verify:** They are the plugin's business rules. If the team works otherwise, every verdict needs a manual correction.
- **Question:** Does the team want a ticket failed for a serious bug on the same page that the ticket did not cause? Is "pass with notes" a result the workflow accepts? Which severity or priority scale and which required fields (component, environment, version, labels) does a bug need in Jira? What must a QA comment contain?
- **Procedure:** Ask the user. Read the project's bug template when there is one.
- **Evidence:** Four answers in one sentence each.
- **Impact if wrong:** Verdicts and bug drafts do not fit the team's process.

### JIRA-05 — The search for known bugs
- **Category:** Jira · **Priority:** Medium · **Status:** Unverified · **Phase:** A
- **Files:** `references/jira.md:9`, `references/run-setup.md:44`
- **Current understanding:** Known bugs and possible duplicates are found with `project = <key> AND type = Bug AND statusCategory != Done AND text ~ "<2-3 words>"`, at most 10 hits.
- **Why verify:** A project that calls its bugs something else, or tracks them in another project, returns nothing, and "no duplicate found" is then false comfort.
- **Question:** What is the issue type's name for a defect, are defects filed in the tickets' own project or in another, and does the search with two neutral words return hits without an error?
- **Procedure:** One read-only `acli jira workitem search` with that JQL and two common words. Read the count and any error.
- **Evidence:** Type name kind (`Bug` or other), same project or other, hit count.
- **Impact if wrong:** Duplicates are filed.

### JIRA-06 — How tickets reach the tester
- **Category:** Jira · **Priority:** Medium · **Status:** Unverified · **Phase:** U
- **Files:** `skills/qa-inbox/SKILL.md:8`
- **Current understanding:** The inbox lists open tickets assigned to the user unless `inboxJql` says otherwise.
- **Why verify:** Teams often leave the developer as assignee and mark QA work by a status or a field.
- **Question:** How does a ticket show that it waits for QA (assignee, a status, a field, a board), and is `inboxJql` set to that?
- **Procedure:** Ask the user and read CFG-01's answer.
- **Evidence:** The rule in one sentence, set or not.
- **Impact if wrong:** The inbox shows the wrong tickets.

### JIRA-07 — Test material the plugin does not read
- **Category:** Requirements · **Priority:** Medium · **Status:** Missing · **Phase:** U
- **Files:** `README.md:146`, `references/planning.md:32`
- **Current understanding:** The plugin's only sources of requirements are the Jira ticket, pasted text, `qa-rules.md` and what memory learned. It reads no test-management tool, no wiki and no existing test plan.
- **Why verify:** Existing regression cases, test-data notes and environment notes are requirements the plugin plans without.
- **Question:** Which of these exist for the app: manual test cases in a tool, a regression checklist, test-data or account notes, environment notes, a definition of done for QA? Where does each live (kind of tool only)?
- **Procedure:** Ask the user.
- **Evidence:** A list of kind and tool kind.
- **Impact if wrong:** Plans duplicate or contradict the team's own cases.

---

## RUN: runs, reports and agent behaviour

### RUN-01 — One ticket run on the current code
- **Category:** Run flow · **Priority:** High · **Status:** Unverified · **Phase:** E
- **Files:** `skills/qa-ticket/SKILL.md:13`, `references/run-setup.md:27`, `lib/qa_sdet/ingest.py:866`
- **Current understanding:** No ticket has run on the work machine since about 30 changes of 2026-11-28 and 29 (frame hints in briefs, the decisions wording, the request log that keeps dropped calls, bug matching for thrown errors, the feedback field, guard changes).
- **Why verify:** It is the main flow, and only the pieces were checked.
- **Question:** In one ticket run: minutes and tokens; cases by status; did the brief's card carry a `FRAME:` line and locators that worked as written; how many `find` and `snapshot` calls; any stale ref, click by position or state left changed; did the stop check send an explorer back, and why; the lowest and highest request number and the line count of one `requests-<slug>.log`; did an explorer write `plugin_feedback`; did `bug-match` offer a duplicate; was anything in REPORT.md or `jira-comment.txt` wrong or missing?
- **Procedure:** Phase E of the instructions, only when the user named a ticket.
- **Evidence:** One line per item.
- **Impact if wrong:** Defects of the main flow stay hidden behind piecewise checks.

### RUN-02 — The stop check and a resumed explorer
- **Category:** Run flow · **Priority:** Medium · **Status:** Partially verified · **Phase:** D
- **Files:** `lib/qa_sdet/cli.py:115`, `hooks/hooks.json:51`
- **Current understanding:** When an explorer stops, the check reads that explorer's own brief from its transcript, so a resumed explorer is not checked against a newer run's file. The transcript's shape was confirmed on the work machine; the case itself was not replayed.
- **Why verify:** The earlier defect told a finished explorer to close another run.
- **Question:** After a second page has been dispatched in the same run folder, when the first explorer is resumed with one line, does the stop check stay silent, or does it name a slug, and which?
- **Procedure:** Phase D, between run 1 and run 2 of the instructions.
- **Evidence:** Silent or the slug named.
- **Impact if wrong:** Explorers are sent back to fix files that are not theirs.

### RUN-03 — How well explorers keep the run-file contract
- **Category:** Agent behaviour · **Priority:** High · **Status:** Unverified · **Phase:** A (pre-reset)
- **Files:** `references/run-json.md:1`, `README.md:182`, `lib/qa_sdet/ingest.py:48`
- **Current understanding:** An explorer writes a run file the hooks check: a status for every case, an `actual` on every pass and fail, a bug on every fail, every draft listed. A stop check sends it back once when something is missing.
- **Why verify:** The numbers show whether the small model follows the contract unaided or leans on the checks.
- **Question:** Over all stored run files: how many ended COMPLETED, INCOMPLETE and BLOCKED; how many were parked as `.error`; how many stop bounces does the plugin log hold, by what was missing; how many checked cases have no evidence image; how many passes have an empty `actual`?
- **Procedure:** Count over `run-*.json` and `*.error` in every run folder. `qa-mem plugin-log show --type stop_bounce --limit 200`.
- **Evidence:** A table of counts.
- **Impact if wrong:** Reliability is assumed where the checks are doing the work, or the reverse.

### RUN-04 — Procedure rules explorers broke
- **Category:** Agent behaviour · **Priority:** High · **Status:** Unverified · **Phase:** A (pre-reset)
- **Files:** `agents/qa-explorer.md:60`, `hooks/posttooluse.py:26`, `hooks/posttooluse.py:25`
- **Current understanding:** The explorer's file forbids a list of moves (a new browser, script files, clicks by position, `curl`, writing the request log itself, editing in locators mode). The guard blocks some; the rest rest on the model reading its instructions. A nudge fires after 8 calls without progress or 3 failures of one call.
- **Why verify:** Each rule exists because of a past failure. Their real frequency says which rules work and which need code.
- **Question:** From the plugin log and the call traces: how many denials per reason, how many nudges of each kind, and how many traces show a forbidden move that nothing stopped (a click by position, `open`, a redirect into the request log)?
- **Procedure:** `qa-mem plugin-log export --all --preview` for the counts. `grep -c` over `.data/trace-*.jsonl` for the verbs.
- **Evidence:** Three tables: denials by reason, nudges by kind, unstopped moves by kind.
- **Impact if wrong:** Instructions keep growing for rules the model ignores.

### RUN-05 — Do reports say what happened?
- **Category:** Run flow · **Priority:** Medium · **Status:** Unverified · **Phase:** U
- **Files:** `README.md:92`, `lib/qa_sdet/report.py:385`
- **Current understanding:** REPORT.md and `jira-comment.txt` are built by code from the run files. Their layout was designed on a fixture.
- **Why verify:** Only the person who watched a run can say whether its report is right and usable.
- **Question:** For two finished ticket folders: is the verdict the one the user would have given, is anything stated that did not happen, is anything missing that the user had to add by hand, and which section is never read?
- **Procedure:** Show the user the two reports' section headings and ask. Record the answers as the user's.
- **Evidence:** Four short answers per report.
- **Impact if wrong:** The team's record of QA work is wrong or unread.

### RUN-06 — The feedback line from an explorer to the plugin
- **Category:** Run flow · **Priority:** Low · **Status:** Unverified · **Phase:** A (pre-reset)
- **Files:** `references/run-json.md:42`, `lib/qa_sdet/ingest.py:863`
- **Current understanding:** An explorer may write up to 3 lines about the plugin in its run file; ingest stores them as `agent_note` events for the digest. No explorer on the work machine has been seen to write one.
- **Why verify:** The path was tested with fixtures only.
- **Question:** Does one synthetic run file with a `plugin_feedback` line produce an `agent_note` event and an "Agent Notes" section in the digest preview?
- **Procedure:** Step 5 of Phase A in the instructions (it adds one self-test line to memory's run history, which the fresh start removes).
- **Evidence:** The event listed, the section present.
- **Impact if wrong:** Explorers' reports about the plugin never arrive.

### RUN-07 — An explore run on the current code
- **Category:** Run flow · **Priority:** Medium · **Status:** Potentially outdated · **Phase:** D
- **Files:** `skills/qa-explore/SKILL.md:19`, `agents/qa-explorer.md:51`
- **Current understanding:** The last measurement of a full explore run on the work machine was about 15 minutes and 200,000 tokens a page, before the frame hints and the faster approvals.
- **Why verify:** Explore runs are the plugin's main cost, and the number is stale.
- **Question:** For one explore run on a small page: minutes, output tokens, calls by verb, bugs drafted and how many the user accepts, and its `stop_reason`?
- **Procedure:** Phase D, run 3 of the instructions (optional).
- **Evidence:** Those numbers.
- **Impact if wrong:** Budgets for explore batches are guesses.

---

## GUARD: the safety hook on the real machine

### GUARD-01 — Does the guard know when an explorer is calling?
- **Category:** Guard · **Priority:** Critical · **Status:** Partially verified · **Phase:** A (pre-reset)
- **Files:** `hooks/guard_paths.py:288`, `README.md:195`, `hooks/guard_tools.py:17`
- **Current understanding:** Every explorer-only rule depends on one field of the hook's input, `agent_type`. When it is absent, the call is judged as the user's own session, with far fewer limits. Call traces exist on the work machine, which suggests the field arrives.
- **Why verify:** A Claude Code version that names the field differently turns off the explorer's restrictions without any error.
- **Question:** Do the plugin log's denial events and the call traces show the explorer role on calls an explorer made, and does at least one denial exist for a rule that applies to explorers only?
- **Procedure:** `qa-mem plugin-log show --type denial --limit 50` and look for the role. Confirm `.data/trace-<slug>.jsonl` files exist and hold lines for explorer runs.
- **Evidence:** Denials with the explorer role, trace files, trace lines.
- **Impact if wrong:** The explorer runs with the main session's permissions.

### GUARD-02 — The guard's decisions on nine commands
- **Category:** Guard · **Priority:** High · **Status:** Unverified · **Phase:** A
- **Files:** `hooks/guard_tools.py:30`, `hooks/guard_bash.py:490`, `README.md:199`
- **Current understanding:** On the development machine the hook, fed by hand, answers `allow` for `qa-mem card /x` and nothing for a mouse-button press, for the three memory-removing commands, for a brace list and for a click on a control whose id holds `delete`. For an explorer it answers `deny` for the memory commands.
- **Why verify:** The decisions were never read on the work machine with its config and its Claude Code.
- **Question:** What does the hook print for each of the nine inputs of the instructions' Phase A, step 4?
- **Procedure:** That step. It feeds JSON to the hook and runs none of the commands.
- **Evidence:** Nine lines: `allow`, `deny` or nothing.
- **Impact if wrong:** A user decision about the guard is not in force.

### GUARD-03 — What happens to a call the guard leaves undecided
- **Category:** Guard · **Priority:** Critical · **Status:** Assumed · **Phase:** A
- **Files:** `lib/qa_sdet/doctor.py:352`, `README.md:149`, `hooks/guard_bash.py:500`, `agents/qa-explorer.md:23`
- **Current understanding:** The user decided three times that certain calls must not run without a second look: a click on a Delete or Remove control, a mouse-button press, and the commands that remove memory. The guard implements each by returning no decision, "so that Claude Code's own permission check decides". The same plugin installs allow rules (`Bash(qa-mem *)`, `Bash(playwright-cli -s=qa *)`) that tell that check to let matching calls through without a prompt. The plugin never returns an explicit "ask". So on a machine with the allow rules, a held call may simply run.
- **Why verify:** If so, three safety decisions have no effect exactly where the plugin is set up as recommended.
- **Question:** Are the plugin's allow rules present in the user's or the organisation's Claude Code settings? When a held call runs (the fresh start's `qa-mem forget findings` is one), does a prompt appear, does the automatic check review it, or does it run at once? In the call traces, how long did calls marked as left to Claude Code's check take compared with approved ones?
- **Procedure:** Read `permissions.allow` in `~/.claude/settings.json` and any managed settings file, reporting only entries that start `Bash(qa-mem` or `Bash(playwright-cli`. Note the permission mode in use. In the call traces (explorer calls only), a request line has `"t": "q"`, its decision in `"d"` (`a` approved, `c` left to the check, `d` denied) and, for `c`, the word that held it back in `"w"`; the next line with the same `"id"` is its result, and the difference of the two `"ts"` values is the wait. Compare the waits of `c` and `a` lines, and list the waits of `c` lines held back for a Delete or Remove control or a mouse-button press. Watch what happens at Phase R, step 3. Click nothing to test this.
- **Evidence:** Rules present or not, the mode, prompt or no prompt, the two median waits, and the waits of the held calls. A held call that waited under a second ran with no second look.
- **Impact if wrong:** Deletes in the app and the removal of memory run unreviewed while the documents say they cannot.

### GUARD-04 — Denials that blocked a step the instructions prescribe
- **Category:** Guard · **Priority:** High · **Status:** Unverified · **Phase:** A (pre-reset)
- **Files:** `agents/qa-explorer.md:57`, `hooks/guard_log.py:32`
- **Current understanding:** A command a skill or a reference prints should pass the guard as written. The user finds needless guard friction painful.
- **Why verify:** Each such denial costs a check and a line in "not tested".
- **Question:** What are the 10 most frequent denial reasons, and for each: is the denied command one that the plugin's own instructions tell the agent to run?
- **Procedure:** `qa-mem plugin-log export --all --preview`, the denial section. Compare the command shape with the instructions.
- **Evidence:** Reason, count, prescribed or improvised.
- **Impact if wrong:** The plugin blocks itself.

### GUARD-05 — How many calls pass at once
- **Category:** Guard · **Priority:** Medium · **Status:** Unverified · **Phase:** A (pre-reset)
- **Files:** `agents/qa-explorer.md:23`, `hooks/guard_log.py:143`
- **Current understanding:** An approved call takes under a second; any other waits about 5 seconds for a permission check. The gain from the wider approvals of 2026-11-26 was never measured on the work machine.
- **Why verify:** It is the largest single factor in an explorer's run time.
- **Question:** Over the newest 10 traces: what share of calls was approved, left to the check and denied, and which 5 words most often sent a call to the check?
- **Procedure:** Count the `"d"` values of the request lines (`"t": "q"`) in `.data/trace-*.jsonl`. Group the `c` lines by their `"w"` word. The trace holds no command text.
- **Evidence:** Three shares and the five most frequent words.
- **Impact if wrong:** Runs stay slow for a reason that one more approved form would remove.

---

## RST: the fresh start

### RST-01 — Moving the run folders aside
- **Category:** Fresh start · **Priority:** Medium · **Status:** Unverified · **Phase:** R
- **Files:** `README.md:67`, `lib/qa_sdet/ops.py:107`
- **Current understanding:** `qa-out` holds every run folder, the plugin log and the scan files. Moving it away gives the next ticket an empty start; the plugin creates a new one.
- **Why verify:** The plugin log and the scan files move with it, which matters for every question marked pre-reset.
- **Question:** How many entries did the folder hold, and does the next `qa-mem` call that needs `qa-out` create it without an error?
- **Procedure:** Phase R, steps 1 and 2.
- **Evidence:** The count and the next command's exit code.
- **Impact if wrong:** Old results leak into new ticket runs.

### RST-02 — `forget findings` on real data
- **Category:** Fresh start · **Priority:** High · **Status:** Unverified · **Phase:** R
- **Files:** `lib/qa_sdet/memory.py:404`, `lib/qa_sdet/memory.py:394`, `hooks/guard_tools.py:30`
- **Current understanding:** The command copies the memory file to a backup with a name of its own, then removes bugs, sightings, coverage, signals nobody ignored, blind spots and the run history. It keeps locators, facts, questions, pages, states, the code map and ignored signals. Three fixes of 2026-11-29 (backup name, ignored signals, no instant approval) ran on synthetic data only.
- **Why verify:** It is the one command that removes knowledge, and it has never run where the knowledge is real.
- **Question:** What are the command's three lines (`backup`, `removed`, `kept`), with counts? Afterwards: does `qa-mem bugs` list none, does `qa-mem signals --status ALL` show exactly the signals that were ignored before, and does `qa-mem locators` print the same first and last line as before?
- **Procedure:** Phase R, steps 3 and 4.
- **Evidence:** The three lines and three yes or no answers.
- **Impact if wrong:** Findings survive the fresh start, or learned knowledge is lost.

### RST-03 — Is the backup whole?
- **Category:** Fresh start · **Priority:** High · **Status:** Unverified · **Phase:** R
- **Files:** `lib/qa_sdet/memory.py:404`, `lib/qa_sdet/core.py:50`
- **Current understanding:** The backup is a full copy made with SQLite's own backup call. Restoring means putting that file in the memory file's place; no command does it.
- **Why verify:** A backup nobody has read is a hope.
- **Question:** Read through the backup file, do `qa-mem bugs`, `qa-mem locators` and `qa-mem signals --status ALL` give the numbers from before the fresh start? Does the live memory still show none afterwards?
- **Procedure:** Phase R, step 5: the three commands with `QA_MEM_DB='<backup path>'` in front. The guard gives no decision on that form, so a prompt may appear.
- **Evidence:** Three numbers against the baseline and one yes or no.
- **Impact if wrong:** The removed findings cannot be brought back.

### RST-04 — What a fresh start leaves that still counts as done
- **Category:** Fresh start · **Priority:** Low · **Status:** Unverified · **Phase:** R
- **Files:** `lib/qa_sdet/memory.py:394`, `skills/qa-memory/SKILL.md:14`
- **Current understanding:** The skill says the command "starts every page over". Page states already visited and endpoints already seen are kept, so explore runs still treat them as done. Ticket runs do not use those lists.
- **Why verify:** The user should decide whether "start over" includes them.
- **Question:** After the fresh start, how many page states are marked visited and how many observed endpoints remain, and does a card in explore mode list any `UNVISITED STATES`?
- **Procedure:** Two SQL counts and one `qa-mem card`.
- **Evidence:** Two counts and yes or no.
- **Impact if wrong:** Explore runs after a fresh start skip states nobody has looked at since.

---

## COST: time and tokens

### COST-01 — Where a ticket's time goes
- **Category:** Cost · **Priority:** Medium · **Status:** Unverified · **Phase:** A (pre-reset)
- **Files:** `README.md:58`, `lib/qa_sdet/ops.py:751`
- **Current understanding:** An explorer page was measured at about 25 minutes before 2026-11-26 and has not been measured as part of a ticket since.
- **Why verify:** The user's use is capped per day and per month.
- **Question:** For two finished ticket folders: minutes from the plan's `created` to the last run file, minutes per explorer page, and the share spent on sign-in, planning, explorers and reporting, as far as file times show?
- **Procedure:** File times in the ticket folders and `ts` values in their traces.
- **Evidence:** Four shares per ticket.
- **Impact if wrong:** Effort goes into the wrong phase.

### COST-02 — Where an explorer's calls go
- **Category:** Cost · **Priority:** Medium · **Status:** Unverified · **Phase:** A (pre-reset)
- **Files:** `hooks/posttooluse.py:249`, `references/playwright-cli-tips.md:1`
- **Current understanding:** Each explorer run leaves `.data/trace-<slug>.jsonl`, one line per call with the browser verbs it ran. No command sums it up. The tips push `find` and scripts over snapshots.
- **Why verify:** The verb mix shows which instruction is not followed and which tool is missing.
- **Question:** Over the newest 5 explorer traces: calls by verb, the share that failed, and the three changes that would remove the most calls?
- **Procedure:** Count the verbs in the `"v"` field of the newest 5 `.data/trace-*.jsonl` files with a short script.
- **Evidence:** A verb table and three proposals.
- **Impact if wrong:** Optimisation aims at the wrong call.

### COST-03 — The weight of a brief and its reading list
- **Category:** Cost · **Priority:** Medium · **Status:** Unverified · **Phase:** A (pre-reset)
- **Files:** `agents/qa-explorer.md:14`, `lib/qa_sdet/ops.py:177`
- **Current understanding:** Before its first action, an explorer reads its own file (24 KB), the tips (30 KB), the run-file reference (8 KB), in explore mode the heuristics, and its brief with the page card.
- **Why verify:** That text is paid for again on every turn of every run.
- **Question:** How large are three stored briefs in characters, which card sections fill them most, and which sections did the explorer of that run never use, judged by its trace and run file?
- **Procedure:** `wc -c` on `.data/brief-*.md`, a line count per section heading, and a comparison with the run file's content.
- **Evidence:** Sizes, the three largest sections, the unused ones.
- **Impact if wrong:** Every run carries dead weight.

### COST-04 — A locators run today
- **Category:** Cost · **Priority:** Low · **Status:** Partially verified · **Phase:** D
- **Files:** `references/locators.md:1`, `skills/qa-explore/SKILL.md:24`
- **Current understanding:** Measured on the work machine: 3.6 to 10.2 minutes a page, against about 15 for an explore run.
- **Why verify:** The procedure changed twice since the last measurement.
- **Question:** Minutes, output tokens and states opened for the locators run of Phase D?
- **Procedure:** Phase D, run 1.
- **Evidence:** Three numbers.
- **Impact if wrong:** None; it keeps the number current.

---

## DOC: places where the repository disagrees with itself

### DOC-01 — Paging when filed bugs are synced
- **Category:** Documentation · **Priority:** Low · **Status:** Contradictory · **Phase:** A (pre-reset)
- **Files:** `skills/qa-inbox/SKILL.md:14`, `skills/qa-memory/SKILL.md:11`
- **Current understanding:** The inbox skill runs the sync search with `--paginate`. The memory skill gives the same command without it.
- **Why verify:** Without paging, only acli's first page of filed bugs is synced.
- **Question:** How many bugs with a Jira key does memory hold, and is that more than one page of an acli search?
- **Procedure:** SQL count of bugs with a key. `acli jira workitem search --help` for the default page size.
- **Evidence:** Two numbers.
- **Impact if wrong:** Some filed bugs never turn fixed.

### DOC-02 — Commands the memory skill does not announce
- **Category:** Documentation · **Priority:** Low · **Status:** Contradictory · **Phase:** A
- **Files:** `skills/qa-memory/SKILL.md:4`, `skills/qa-memory/SKILL.md:14`, `lib/qa_sdet/usage.py:71`
- **Current understanding:** The skill's argument hint lists `forget fact` and `forget page` but not `forget findings`, which its text describes.
- **Why verify:** The hint is what the user sees when typing the command.
- **Question:** Does `qa-mem` with a wrong `forget` argument print a usage line that names all three forms?
- **Procedure:** `qa-mem forget` with no further word (it prints usage and changes nothing).
- **Evidence:** The usage line.
- **Impact if wrong:** The user cannot find the command.

### DOC-03 — Kinds of fact the user can pin
- **Category:** Documentation · **Priority:** Low · **Status:** Contradictory · **Phase:** U
- **Files:** `lib/qa_sdet/memory.py:363`, `references/run-json.md:25`
- **Current understanding:** An explorer can write a `precondition` fact. `qa-mem remember` accepts rule, flow, api, validation and note only.
- **Why verify:** The user knows the app's preconditions best (roles, licences) and cannot state one.
- **Question:** Does the user want to state preconditions by hand, and how many would they state today?
- **Procedure:** Ask the user.
- **Evidence:** Yes or no and a number.
- **Impact if wrong:** Known limits of the test account keep being reported as bugs.

---

## IMP: what would help most

### IMP-01 — Facts that needed raw SQL or a script
- **Category:** Improvement · **Priority:** Medium · **Status:** Missing · **Phase:** A
- **Files:** `lib/qa_sdet/usage.py:1`, `README.md:186`
- **Current understanding:** `qa-mem` should answer every read a user or agent needs. This questionnaire itself asks for many counts by SQL.
- **Why verify:** Each such read is a command worth having.
- **Question:** While answering this questionnaire, which facts could only be read with `sqlite3` or a script, and which `qa-mem` command would have given each?
- **Procedure:** Keep a list while working.
- **Evidence:** A list of fact and wished command.
- **Impact if wrong:** Agents keep reaching for raw SQL.

### IMP-02 — The five changes worth the most
- **Category:** Improvement · **Priority:** Medium · **Status:** Missing · **Phase:** A
- **Files:** `README.md:258`
- **Current understanding:** The maintainer has only seen reports of what broke.
- **Why verify:** The agent that works with the real app sees what costs the most.
- **Question:** After answering everything else: which five changes to the plugin would save the most time, tokens or wrong results on this app, ranked, each in one line with what it would save?
- **Procedure:** Judgement, from the evidence collected. Mark it as opinion.
- **Evidence:** Five lines, each pointing at the question IDs that support it.
- **Impact if wrong:** None.
