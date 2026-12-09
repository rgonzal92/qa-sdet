# qa-sdet

QA testing of a web app from Jira tickets: planning tests, running them in a browser, and reporting what a ticket's change does. A memory of the app grows with every run.

## Language

### Tickets and planning

**Ticket**:
A Jira issue whose change QA tests. Each ticket gets one verdict and one run folder, reused by every re-test.
_Avoid_: story, issue

**Acceptance criterion (AC)**:
One requirement the ticket states, numbered per ticket, tied to the page where checking it starts.
_Avoid_: requirement, criterion

**Excluded AC**:
An acceptance criterion intentionally not tested by any case, with a recorded reason, whether a user or a hard ban decided it, and a reference to that decision or rule. The dispatch gate accepts it, but it caps the ticket's verdict.
_Avoid_: dropped AC, skipped AC, out-of-scope AC

**Plan**:
What QA intends to test for one or more tickets: their ACs, questions, impact map and cases. A plan has grown as far as an analysis (no cases), a plan (cases, nothing run) or a tested ticket.

**Analysis**:
A plan that stops before cases: the ACs, the pages they start on, risks, questions and the impact map.

**Derived expectation**:
Something a case checks that the ticket does not state: read from the code, resting on an unanswered question, or existing behaviour that must not regress. It is no acceptance criterion until the team confirms it.
_Avoid_: inferred requirement, derived criterion

**Impact map**:
The affected locations a ticket's change or an exploration's dependency trace credibly reaches beyond its starting page, each one either covered (by cases or spot-checks) or excluded with a reason.
_Avoid_: impact analysis, blast radius

**Affected location**:
One place where a user can see a change's or a traced component's effect: one component or page state on one page, or one surface outside the browser such as an export. A shared component on five pages is five affected locations; two components on one page that both show the effect are two.
_Avoid_: area, impact (alone)

**Dependency trace**:
Following a ticket's change, or an exploration's target page, through the source to the components, state, APIs and copies that consume or affect it, to build the impact map.
_Avoid_: trace (alone)

**Discovery gap**:
A place a dependency trace could not follow or confirm: an import it could not resolve, changed code it does not read, a repo it could not read, memory it had to correct, or a link it could not prove. Full coverage of an impact map with open discovery gaps is not complete coverage.
_Avoid_: unknown, blind spot

**Consumer finder**:
qa-sdet's own walk through the app's source, from a ticket's changed files or an exploration's target route to the routes that share or consume them: the cross-check on a dependency trace.
_Avoid_: consumers, finder (alone)

**Ticket's change**:
What a ticket changed, as git and Jira say it: the commits on HEAD whose message names its key as a whole word, with the files they changed, in the `--repo` folders and its sibling repos; the histories git could not read; the files changed and not committed; and, when no commit names it, the pull requests Jira counts.
_Avoid_: the diff, the commits (alone)

**Narrowing**:
A file a ticket's commit changed seeding only the exports the commit changed, and the exports that read them, instead of every export: only when every line the commit changed, and every later change to the file, sits in whole exports, the later ones in other exports than the ticket's.
_Avoid_: partial seeding, export filter

**Sibling repo**:
A git repo directly under a workspace folder (config `sourceRoots`, `--workspace`) whose commits name a ticket: it joins the `--repo` folders for that ticket.
_Avoid_: workspace repo, neighbour repo

**Seed**:
A file the consumer finder's walk starts from: one the planner names (or that exports an identifier the planner names), one a ticket's commits changed (with `--dirty`, one changed and not committed), or a frontend file that calls a changed `.graphql` document's operations.
_Avoid_: start file, root

**Crossing**:
The consumer finder's step from backend source to the frontend files that call it, where the walk goes on: a handler by its endpoints, a GraphQL resolver by the operations it serves, a changed `.graphql` document by the files that use its operations.
_Avoid_: bridge, hop

**Saved walk**:
The consumer finder's result for one ticket, or for an exploration's target routes together, kept in its run folder: the routes it reached and the places it could not follow.
_Avoid_: consumers.json, consumers-routes.json, finder output

**Ruled-out route**:
A route the consumer finder reached that the plan places outside the change's effect, with the reason why.
_Avoid_: excluded route, ignored route

**Plan lint**:
The warnings qa-sdet gives while a plan is written, about its cases, AC fidelity (missing ticket AC ids and trimmed AC text), live checks (live-state prerequisites, implicit existing-data steps, check-like approval parameters, eligible-record fallbacks and a live device effect whose case reads no live state first), needed approvals, run approvals, impact map and the words it shows people. The lint itself stops nothing; the dispatch gate refuses some of what it warns about.
_Avoid_: plan check, plan validation

**Dispatch gate**:
The check that refuses to start a ticket's run while its plan leaves an acceptance criterion (neither covered by a case nor a valid excluded AC), an affected location (or an AC-named excluded location without a valid decision and reference), a route the consumer finder reached, a needed approval, a case's live check (missing, failed or stale) or a case citing an open question with no assumption oracle unaccounted for.
_Avoid_: preflight, plan gate

**Feature Guide**:
A plain-English, read-only explanation of how one feature works, made from its source: its pages, steps, rules and what else it affects.
_Avoid_: trace, feature trace

**Component profile**:
A reusable, source-verified summary of how one component or feature operates on a page: its interaction mechanics and gotchas, its preconditions, and its compatibility gates. Distinct from a dependency trace (which maps outward impact across pages).
_Avoid_: component trace, component doc

**Precondition**:
Setup, configuration or entity state on the same page or another page that must already exist before a component or case can be exercised cleanly.
_Avoid_: requirement (that is an acceptance criterion), setup assumption

**Compatibility gate**:
A role, capability, license, feature-flag or target software-version rule that determines whether a component or action is available for a given user or target entity, together with how to check it read-only before acting.
_Avoid_: version check (alone), permission check (alone)

**Live check**:
A case's declared read-only check of live app state (record existence, count, protocol, capability, license, membership or absence of a scheduled item in a window) that must hold in the QA environment before approvals are asked. Distinct from a precondition or compatibility gate (the underlying requirement), a live check is the concrete observation that verifies it live. A recorded result is that check's only while its route, check, expect and tenant are the ones it was recorded for.
_Avoid_: preflight check, live assertion

**Precheck**:
The read-only browser pass run before approvals are asked that executes a plan's live checks and records their observed results without changing app data, so unmet live preconditions are caught before the user approves targets or windows and before a test explorer is spent.
_Avoid_: dry run, setup check

**Resolution plan**:
One of 2 to 4 concrete, complete options drafted by the coordinator after a failed or stale precheck—naming exact changes, exact target, earliest and shortest conflict-free time window (or why no window is possible), baseline, cleanup, residual risk and unblocked cases—so the user picks an option instead of supplying parameters by hand. Always ends with the option to skip writes and accept the case as blocked. The plan applied is the one the user was shown: the same action, target, parameters and cases, its time window alone solved again for the clock.
_Avoid_: workaround, fallback option

**Ticket bundle**:
What a plan or a Feature Guide starts from, gathered in one call: the tickets from Jira, the project's rules, the source folders and what memory knows that the user's words, then the tickets', point at. Each of its blocks has a cap, or says it has none.
_Avoid_: prep output, context bundle

**Question**:
Something a ticket leaves unclear that QA asks the user, ranked BLOCKING, HIGH or LOW. Until it is answered, its assumption acts as the run's oracle when present.
_Avoid_: clarification, query

**Assumption oracle**:
The stated assumption attached to an open question that an explorer judges a case against until the question is answered. A case that passes or fails on an assumption oracle is rendered distinctly from a confirmed result, caps the internal verdict below a plain pass, and turns a failure into a suspected bug rather than a confirmed one.
_Avoid_: guessed expected, provisional verdict

**Question status**:
Whether a question is open or resolved.
_Avoid_: status

**Decision**:
A question the user has answered; it stands as the oracle for later plans, so it is not asked again.
_Avoid_: answer, ruling

**Drift**:
A ticket's requirements changing after its plan was made. The user then chooses to regenerate the plan, or keep it; a ticket that keeps a drifted plan cannot get a plain PASS.
_Avoid_: change, staleness

**Test data**:
The records, roles, tenants and flags a ticket's plan names for its cases to use. A run uses those and never another record of a kind they name; reading a kind they don't name is a matter for the safety rules and run approvals, not the test data.
_Avoid_: fixtures, allowed targets

**Needed approval**:
An approval-gated action a plan's cases require—a data change or an operational action—recorded during planning and awaiting the user's decision before a run. Pure reads across pages, records, tenants, devices, logs or exports never require an approval unless a project safety rule explicitly forbids viewing them; nor does opening a create or edit form that the case leaves without saving, unless a project safety rule gates or bans opening one.
_Avoid_: preflight check, proposed approval

**Run approval**:
An action the user approved for one run: an approved change or a rule-gated operational action. It reaches only its cases' briefs, or every brief when it names no case.
_Avoid_: permission, may-change line

**Approved change**:
A run approval that permits creating, editing or deleting app data during that run.
_Avoid_: may-change line, write permission

**Saved-record change**:
Creating, editing or deleting a saved record that will not trigger a live device effect during the run (including a saved scheduler task not due during the run). Requires approval of the exact target and action, with no time window.
_Avoid_: config change (alone), windowed change

**Live device effect**:
An action that can affect live field equipment or external systems during the run: a scheduled task that comes due during the run, a live or quick command, a device upload or download, or a control-mode change (the device put into flash, manual or a program; never a group, a preference or a mode's label set on it). Requires an approved time window in addition to target, baseline and cleanup.
_Avoid_: device write, operational change (alone)

**Safety rule**:
A project limit on QA runs: an immutable hard ban that no approval overrides, an approval-gated rule satisfied by a matching run approval, or a project workflow rule the user may choose to update when it conflicts with a requested test.
_Avoid_: guardrail, rule file

**Build**:
The version of the app on the QA environment when a run happens. Results, facts and locators are judged against the build they came from.
_Avoid_: release, version, deploy

### Testing

**Case**:
One test: steps and an expected result. A case in a ticket's plan belongs to one ticket.
_Avoid_: test, check, TC

**Coordinator**:
The session running a QA skill: it plans, hands each explorer its brief one at a time, and renders the report. Explorers never coordinate.
_Avoid_: main session, orchestrator

**Explorer**:
The agent that tests one page in the browser: it runs the cases it is given, then looks for bugs around them.
_Avoid_: tester

**Mapper**:
The agent that reads one area of the app's source (frontend, backend or tests) to build the code map.

**Brief**:
What one explorer is told before a run: its page, its cases, its run approvals, the known bugs to leave alone and its charter. Its cases are the given cases, the ones the run owes a status: dispatch names them once on the brief's `cases:` line, and the close reads them back from there.
_Avoid_: prompt, dispatch

**Charter**:
The narrowed aim of a bug hunt, such as "date fields".
_Avoid_: focus

**Batch**:
One QA command over one or more tickets or pages, such as testing two tickets end to end. A batch holds one run per page and one run folder per ticket.
_Avoid_: run, session

**Run**:
One explorer's pass over one page, from start until it reaches its stop condition.
_Avoid_: session, page run

**Run mode**:
What a run is for: ticket mode (it runs a ticket's given cases, then looks for bugs around them), explore mode (a bug hunt on a page with no ticket), spot-check mode (a component-only verification pass on a secondary page) or precheck mode (a read-only pass before approvals that runs only a route's live checks). "Explore run" means one run in explore mode, never a whole exploration.

**Run status**:
How a run ended: COMPLETED (its stop check was clean), INCOMPLETE or BLOCKED.
_Avoid_: status

**Attempt**:
One try by an explorer at a page. When the page is dispatched again, the earlier attempt's results are merged into the new run file, so nothing it found is lost.
_Avoid_: retry, prior run

**Stop condition**:
What ends a run: the page is saturated, the charter is done, returns diminish, or the run is blocked. Never a budget of time, turns or calls.
_Avoid_: limit, budget

**Evidence limit**:
A condition that cannot be observed or proven in the UI (such as ruling out concurrent background activity), recorded in the run notes rather than blocking an approved case.
_Avoid_: blocker, assumption

**Run file**:
The record of one run: its case results, bugs and notes.
_Avoid_: run JSON

**Run folder**:
The folder that holds everything for one ticket or one exploration: its plan, its run files and its report.
_Avoid_: run, run dir

**Archived run folder**:
A ticket's run folder set aside in `qa-out/archive/` because its ticket is done in Jira and outside the inbox's open queue, whoever it is assigned to; it returns when the ticket is open again and assigned to the user, or when `qa-mem rundir` asks for the ticket's folder (`plan-find` names it, `bug-context` reads it where it is).
_Avoid_: departed folder

**Inbox**:
The open tickets the user's inbox search lists, each with its last QA result. A ticket's absence from it decides nothing about its run folder; a ticket listed in it is never archived.

**Exploration**:
A bug hunt on one or more pages with no ticket: it gets an outcome, but no verdict. It explores its target pages in explore mode, and it may verify affected components on secondary pages with spot-checks.
_Avoid_: exploration run

**Spot-check**:
A narrow, component-only verification pass on a secondary page during an exploration, checking specific affected locations without exploring the rest of that page or marking that page freshly explored in memory.
_Avoid_: secondary explore, mini-explore, component check

**Target page**:
A page an exploration was asked to explore: the user named it, or `--changed` or `--top` chose it. Its plan lists them as `targets`, and each gets a run in explore mode.
_Avoid_: primary page, main page

**Secondary page**:
A page an exploration did not ask to explore but reaches through a traced component it shares with a target page. It gets a spot-check, never a run in explore mode.
_Avoid_: other page, affected page

**Heuristic**:
A named kind of check an explorer can try on a page, such as boundary values or keyboard-only use.
_Avoid_: technique, check type

**Probe**:
A fixed check run on a page in one step, such as narrow width, dark mode or broken links, or a read-only API request.

**Lead**:
A follow-up an explorer suggests: another page or element worth testing, ranked HIGH or MEDIUM.
_Avoid_: hint, suggestion

**Discovery review**:
The look, after a ticket's or an exploration's primary runs, at what the explorers found beyond their cases: an in-scope lead or bug in a shared component becomes a short follow-up run or a 1-hop spot-check, or a gap with a question.

**Not tested**:
What a run left unchecked, with why: safety, out of scope, not reached, needs setup, a heuristic skipped, or other.
_Avoid_: skipped, untested

### Results

**Case result**:
What one case showed: PASS, FAIL, BLOCKED, NOT_RUN (not run yet) or QUESTION (the ticket was too unclear to judge it). A sentence says passed, failed, blocked, not run or inconclusive.
_Avoid_: status, case status, INCONCLUSIVE, NOT EXECUTED

**Block reason**:
Why a BLOCKED case could not finish, one of a fixed list: it needs an approval nobody was asked for, an approval the user declined, a live precheck failed before dispatch, test data or setup, a compatible target software version or capability, a sign-in, a page that opens, a fix for another bug, a person, or a project rule forbids it; else other. The reports say each in plain words.
_Avoid_: blocker, cause

**Prior pass**:
A case's PASS from an earlier build that was not run again on this one; it is trusted less than a fresh pass.

**Kept result**:
A case's FAIL or QUESTION from an earlier build that this build's run never reached; it still counts toward the verdict. Never a pass.

**Verdict**:
The decision on one ticket after its tests: PASS, PASS WITH NOTES, FAIL, BLOCKED or NOT STARTED. A ticket fails only for its own bugs.
_Avoid_: result, status

**QA Status**:
The label stakeholders read for a ticket's verdict, in the report and the Jira comment alike: PASSED, FAILED or BLOCKED. PASSED only when every acceptance criterion was verified and nothing is left open; a failure of the ticket's own makes it FAILED, even beside blocked cases; an unclear or changed requirement, an acceptance criterion no case covers, an excluded or omitted acceptance criterion, an out-of-scope or impact exclusion naming an acceptance criterion, a case that could not run, a run of its page that did not finish (INCOMPLETE, or no known Run status), or a case naming no ticket of the plan that did not pass (every ticket's) makes it BLOCKED. A defect found beside the ticket's change is listed, never counted against it. A folder where nothing has run yet has no QA Status: it reads Not tested yet (a plan) or Not planned yet (an analysis).
_Avoid_: outcome (for a ticket)

**Outcome**:
The label for an exploration, which has no verdict: Passed, Partially Passed, Failed, Blocked or Inconclusive.
_Avoid_: QA Status (for an exploration)

**Caveat**:
Something a ticket's result does not establish: a pass from an earlier build, an unknown build, missing evidence, a severe signal, an acceptance criterion no case covers, an excluded or omitted acceptance criterion (or an out-of-scope or impact exclusion naming one), an open discovery gap, or an inconclusive case no open question explains. Each is decided once, with the verdict.
_Avoid_: limit, limitation

**AC status**:
How far one acceptance criterion was shown to hold: Met, Partially Met, Not Met, Not Verified or Requires Clarification.

**Report**:
The stakeholder document for one run folder, problems first: the outcome, what to do next, each test and why it did not pass, bugs, questions and what was not checked, in the app's own words. It holds no commands, source paths, revisions or code names: what a dependency trace found reaches it only as conclusions. A page outside the affected locations appears by its route. It and the Jira comment may use familiar industry words (test for a case, defect, error, INCONCLUSIVE, NOT EXECUTED; the Jira comment also QA Status) that the glossary otherwise avoids.
_Avoid_: summary

**Jira comment**:
A report's short form (`JIRA.md`) for the ticket's readers, posted by the user: after a run, five sections in order — QA Status (`PASS` ✅, `FAIL` ❌, or a preserved non-final label/icon such as `BLOCKED` ⚠️), Build (latest releases) from optional externally resolved release metadata (never substituting the tested build or guessing tags), Acceptance Criteria (icon, AC ID, plain-language summary), Test Cases / Results (icon, case ID, short title, and 2–4 bullets from recorded execution only), and Defects (confirmed defects, distinguishing known issues from new findings with Jira links when available; omitted when none). Before a run it says the plan is ready and what must be answered first, never a verdict.

**Handoff**:
The user's own to-do list after a report: bugs to file, the Jira comment to post, what to check first.
_Avoid_: next steps

### Problems

**Bug**:
A problem in the app under test that a run reproduced (CONFIRMED) or saw but could not reproduce (SUSPECTED), with a severity: CRITICAL, HIGH, MEDIUM or LOW. The same symptom on the same page is the same bug. Bare "severity" always means a bug's.
_Avoid_: defect, issue, finding (outside the report)

**Known bug**:
A bug memory or Jira already has, that a run must not report as its own new bug; a run may still report its regression.
_Avoid_: existing bug

**Bug reference**:
What a bug's `hash` or a case's `bug` names: a draft's BUG-n (any case), a known bug's hash, a Jira key as written (upper case: `proj-12` is none), or nothing (`n/a`, `TBD`). In a case's `bug`, a word shaped like a key whose letters name a standard or the plan's own ids (`HTTP-500`, `UTF-8`, `AC-2`, `TC-12`) is no key unless the config names that project. A bug whose `hash` is a Jira key is already in Jira: its label is `PROJ-12 (Jira)`, and memory stores none of it. `core.bug_ref` and `core.bug_refs_in` read one.

**Bug status**:
Where a remembered bug stands: OPEN (found), FILED (in Jira), FIXED, INVALID (the user said it is not a bug) or REGRESSED (seen again after its fix).
_Avoid_: status

**Jira standing**:
Where a run folder's bug stands with Jira, and so what the user does with it: filed here (filed from this folder's draft: nothing to add), in Jira (memory links it to a Jira key, or its `hash` is one: comment there), duplicate or regression (as its duplicate check's verdict says, its draft kept or not), likely duplicate (that verdict on a draft), to file (a CONFIRMED draft) or to check (not CONFIRMED, or no draft and no duplicate or regression verdict). An unfinished duplicate check or a doubt in the bug audit rides beside it: check first. Decided once per bug (`bug_standing`); the handoff, the report and the Jira comment each word it, and dup-check searches Jira for a CONFIRMED draft only while it is neither filed here nor in Jira. Not a **Bug status**, which is memory's.
_Avoid_: Jira status, filing status

**Regression**:
A fixed bug seen again on a newer build.

**Sighting**:
One run seeing a bug. A bug's sightings say how often, and on which builds, it appeared.

**Bug draft**:
A bug written up by an explorer, ready to become a bug ticket, with its evidence and repro spec.
_Avoid_: bug report

**Repro spec**:
An automated script that fails while the bug exists.
_Avoid_: reproduction

**Evidence**:
The screenshots, videos and logs that show a case result or a bug.

**Annotated image**:
An evidence screenshot with a red box around what it proves and a label saying what it shows, checked before it is kept. A bug's console card, drawn by qa-sdet, is one too. Any other screenshot is a plain image.
_Avoid_: highlighted, marked

**Console card**:
An image qa-sdet draws of a bug's console errors on the current page, secrets masked. It is an annotated image.
_Avoid_: console screenshot

**Bug ticket**:
A Jira issue made from a bug draft, a report or a description, created only after the user approves it word for word.

**Defect fix**:
An inbound ticket that fixes a bug (a Jira Bug or Defect): its plan reproduces the intended behavior, varies the trigger and checks the sibling paths of its root cause. Its **original repro** is the case that repeats the reported steps: whether the defect still reproduces. Not a **Bug ticket**, which qa-sdet files outbound.

**Duplicate**:
A Jira issue that already describes the same underlying behavior as a new bug. A resolved one seen again is a regression instead.

**Bug kind**:
A short name for the kind of mistake a bug is, shared by bugs of the same kind.

**Pattern**:
A bug kind found on two or more pages. A bug kind on one page is not yet a pattern.

**Signal**:
A browser error or failed request that no bug explains. Signals never change a verdict.
_Avoid_: error, bug

**Signal severity**:
How bad a signal is: severe (a server error, failed request, error body or leak), client (a 4xx) or other.
_Avoid_: severity

**Signal status**:
Whether a signal still counts: ACTIVE, or IGNORED once the user marks it noise.
_Avoid_: status

**Credential call**:
A request whose answer carries credentials: a sign-in, session, token, password or API-key call, or the user's own profile, known by its path or its GraphQL operation's name. qa-sdet never reads its body. A sign-in call is a credential call that changes no data; a write to the user's profile is one and still a data change.
_Avoid_: auth call, login call

**Finding**:
An item from the analysis of qa-sdet's own plugin log: a problem in qa-sdet itself, never in the app under test. Ranked confirmed, suspected or opportunity; always say "a confirmed finding", never just "confirmed".
_Avoid_: bug

### Memory of the app

**Memory**:
What qa-sdet knows about one app across runs: its pages, facts, locators, bugs, questions, signals and code map.
_Avoid_: database, history

**Page**:
One screen of the app, named by its route. A section is a page too, named by its made-up route.
_Avoid_: screen, view

**Shell route**:
The route at which an app shell, from its own menu, shows a page a mounted module serves: the route users open, `dispatch` opens and a plan names the page by. A shell route and its module route are one page.
_Avoid_: alias, menu route

**Module route**:
The route a mounted module's own router gives a page the app shell shows at a shell route. The consumer finder reaches the module route; the saved walk lists its shell routes beside it.
_Avoid_: module path, inner route

**Section**:
One screen inside an app that does not change the URL, named by its click path under a host page. A screen picked from the host page's tree of a record's screens is a section; a tab, dialog or step that opens inside one screen is a page state.
_Avoid_: subpage

**Page state**:
A part of a page that must be opened to be seen: a tab, dialog, drawer, wizard step or filtered view. A menu's opener is one; its items, which act or navigate, are not.

**Page-state status**:
Whether a page state was visited, blocked or never opened (unvisited) on the current build.
_Avoid_: status

**Page card**:
Everything memory knows about one page, shown at once.

**Fact**:
Something known about a page or the whole app: a rule, flow, API, validation or note. Facts the user pins never go stale.

**Tenant**:
One of the separate sets of data an app keeps, one for each client it serves, that a user may switch between in the app. A run records the one it ran on, and memory keeps the newest run's as the last tenant. Two names that differ only in case or spaces are one tenant.
_Avoid_: customer, account, organization

**Scope**:
The one tenant a fact or a decision holds for. A fact or decision with no scope holds for every tenant; a locator never has one. Cards show the rows with no scope and the last tenant's.
_Avoid_: tenant tag

**Locator**:
How to find one element on a page. A run confirms it on a build.

**Stale**:
Learned on an older build and not yet confirmed on the current one.
_Avoid_: outdated

**Code map**:
The routes, locators, rules and API endpoints read from the app's source.

**Trace knowledge**:
What a dependency trace or Feature Guide learned about the source, trusted only while the source files it read are unchanged.

**Freshness**:
How far trace knowledge, or one affected location it confirmed, still holds, read from the source files it rests on: fresh, aging (older than 30 days), changed (some files changed), stale (every file changed, or old and the repo's HEAD moved since) or unverified (a repo is gone). A stale trace is about changed source files; **Stale** alone stays about builds.

**Gap**:
A page that most needs exploring next: its code changed, a bug regressed, or it was never explored.

**Blind spot**:
Something runs keep leaving unchecked on a page.

**Hotspot**:
A page with the most bug history.

### qa-sdet itself

**Guard**:
qa-sdet's check of each call in QA work, before it runs. It denies an action with consequences, holds a few commands for the user, runs at once a plain call it read in full, and leaves every other call to the host's own permission check.
_Avoid_: sandbox, firewall, hook (alone)

**QA work**:
The calls the guard decides: every call of an explorer or a mapper, every call while a run is live, and any call that names qa-sdet's tools, its data folder or a browser profile. The rest of the user's session is left alone.

**Hold**:
A command the guard asks the user about before it runs: a removal from memory, a change to the host's settings, a browser profile's reset, or a bug ticket's creation. A held command runs only as one plain command.
_Avoid_: confirmation, gate

**Plugin log**:
qa-sdet's record of its own events on one machine: denials, errors, notes and run summaries.

**Plugin note**:
A note the user logs about qa-sdet itself: a bug, nuisance or idea, with a note severity of low, med or high.
_Avoid_: feedback

**Digest**:
An anonymized summary of the plugin log, safe to share.
