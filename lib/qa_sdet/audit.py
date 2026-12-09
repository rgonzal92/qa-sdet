"""What a run still owes before it ends, and checks of what an explorer wrote. `owed` is the one answer to what this
attempt's run owes: the cases it never judged, its missing fields (stop_reason, summary), the changes it never listed,
its unsaved signals, the bug drafts it never listed. `qa-mem finish` (`at_finish`: with what it asks the explorer to
judge, and the severe signals no run closes over), the SubagentStop hook (`at_stop`: the earlier attempt merged back, memory, owed, the explorer asked once) and
teardown (`at_teardown`: the files scrubbed, an unfinished run's rescue) each ask it, on one clock (the time this
attempt's brief was written: run_folder.dispatched) and with one triage of the request log, passed down and on (Known).
Also `audit-bugs`: the bug drafts and repro specs."""

from __future__ import annotations

import re
import sys
from pathlib import Path

from . import brief_format, bug_draft, core, results, run_folder, signals, workspace

TYPE_CHECKING = False  # mypy reads it as True (pyproject always_true): typing stays out of the import path
if TYPE_CHECKING:  # NOSONAR
    from .contracts import JsonObj, Known

# references/bug-draft.md as checks: (critical, problem, test). Critical = the repro or the record is useless.
SPEC_CHECKS = [
    (True, "has no expect( assertion: it passes while the bug exists", lambda t: "expect(" not in t),
    (False, "doesn't import @playwright/test", lambda t: "@playwright/test" not in t),
    (False, "has no test.use({ baseURL", lambda t: not re.search(r"test\.use\(\s*\{[^;]*baseURL", t, re.S)),
    (False, "has no STORAGE_STATE option (an app behind a sign-in needs one)", lambda t: "STORAGE_STATE" not in t),
    (
        False,
        "opens a literal :id path (use the record's real path)",
        lambda t: re.search(r"goto\(\s*['\"`][^'\"`]*/:\w", t),
    ),
    (
        False,
        "opens an absolute URL (give the path: BASE_URL picks the host)",
        lambda t: re.search(r"goto\(\s*['\"`]https?://", t),
    ),
    (False, "waits with waitForTimeout (wait for the element instead)", lambda t: "waitForTimeout" in t),
    # a repro replays a person's actions: these pass a control a person can't use, or skip the keys and the pointer
    (
        False,
        "bypasses the actionability checks with force: true (act as a person: a covered or disabled control is the bug)",
        lambda t: re.search(r"\bforce\s*:\s*true\b", t),
    ),
    (
        False,
        "dispatches a synthetic event (use a real click, press or pressSequentially)",
        lambda t: re.search(r"\.dispatchEvent\s*\(", t),
    ),
    (
        False,
        "submits or sets a value through a DOM shortcut (requestSubmit, the native value setter): type and click instead",
        lambda t: re.search(r"\.requestSubmit\s*\(|getOwnPropertyDescriptor", t),
    ),
]
# what `qa-mem finish` records on its own (runfile): the target of its coverage, the end of its not_tested lines
FINISH_TARGET = "every step (qa-mem finish)"


def spec_issues(text):
    """[(critical, problem)] of a repro spec's text against references/bug-draft.md."""
    return [(c, f"spec {p}") for c, p, f in SPEC_CHECKS if f(text)]


def _ac(v):
    """An AC id as the oracle check compares it: AC1, ac-1 and 1 are AC-1 (the plan's ids are free text)."""
    m = re.fullmatch(r"(?:AC)?-?(\d+)", results.ac_key(v))
    return f"AC-{int(m.group(1))}" if m else results.ac_key(v)


def oracle_issues(draft: bug_draft.Draft, plan, classification: str = ""):
    """[(critical, problem)] of a draft's oracle (its bug_draft.parse) against the plan: an AC it names exists and is
    quoted word for word, and its case rests on no open plan question without an assumption (an open question WITH an
    assumption permits a SUSPECTED bug citing it, never CONFIRMED)."""
    if not isinstance(plan, dict):
        return []
    flat = lambda s: " ".join(re.sub(r"[^\w\s]", " ", core.as_text(s).lower()).split())
    acs = {}
    tickets = results.entries(plan, "tickets")
    own = [t for t in tickets if draft.ticket and core.as_text(t.get("key")).upper() == draft.ticket.upper()]
    for t in own or tickets:  # two tickets may each have an AC-1: the draft's own ticket's only, when the plan has it
        for a in results.entries(t, "acs"):
            acs.setdefault(_ac(a.get("id")), []).append(flat(a.get("text")))
    out = []
    named = [_ac(x) for x in re.findall(r"\bAC[-\s]?\d+\b", draft.oracle, re.I)] if acs else []
    if named:
        quotes = [flat(q) for q in re.findall(r"[\"“]([^\"”]+)[\"”]", draft.oracle) if flat(q)]
        texts = [x for a in named for x in acs.get(a, [])]
        out += [(False, f"draft oracle names {a}: the plan has no {a}") for a in dict.fromkeys(named) if a not in acs]
        if not quotes:
            out.append(
                (False, "draft oracle doesn't quote the AC's text: a rule no AC states is SUSPECTED or a QUESTION")
            )
        elif texts and not all(any(q in x for x in texts) for q in quotes):
            out.append((False, f"draft oracle quote is not the text of {', '.join(dict.fromkeys(named))}"))
    cls = results.first_word(classification or draft.classification)
    cases = set(draft.cases)  # every case that failed on the bug: "TC-3, TC-6"
    open_q: dict[str, bool] = {}  # {Q1: has_assumption}
    for q in results.question_items(plan, "plan"):
        if not q["resolved"] and (mq := re.match(r"Q\d+\b", q["text"], re.I)):
            qid = mq.group(0).upper()
            open_q[qid] = open_q.get(qid, False) or bool(core.as_text(q.get("assumption")).strip())
    for c in results.entries(plan, "cases") if cases else []:
        if str(c.get("id")).upper() in cases:
            said = " ".join(core.as_text(c.get(k)) for k in ("title", "steps", "expected", "notes"))
            for qid in sorted(set(open_q) & {x.upper() for x in re.findall(r"\bQ\d+\b", said, re.I)}):
                if open_q[qid]:
                    if cls != "suspected":
                        out.append(
                            (
                                False,
                                f"draft case {c['id']} rests on open {qid}'s assumption: classify as SUSPECTED citing {qid}, not CONFIRMED",
                            )
                        )
                else:
                    out.append((False, f"draft case {c['id']} rests on open {qid}: a QUESTION naming it, not a bug"))
    return out


# how a problem begins that doubts what a bug rests on (its oracle, its run), not the form of its draft: the handoff
# then says "Check before filing" (the doubt that rides beside a Bug's Jira standing, bug_standing.Bug.doubt)
DOUBTS = ("draft oracle", "draft case", "found on a page whose run")


def _unapproved_pages(run_dir, runs, triaged=None):
    """{page: problem} of the runs that were approved to change nothing in the app and changed something, or sent calls
    that can (signals.run_changes). Found live: a HIGH bug seen only on a record its explorer had created without
    approval was offered for filing. A page is keyed as results.run_bugs keys a bug's `target` (core.keyed_route, its
    query kept: #244)."""
    out = {}
    for name, r in runs:
        c = signals.run_changes(run_dir, name, r, triaged=(triaged or {}).get(name))
        if c and c["unapproved"]:
            page = (
                core.keyed_route(r.get("target")) if str(r.get("target") or "").startswith(("/", "http", "#")) else ""
            )
            out[page] = "found on a page whose run " + (
                "changed app data it was not approved to change"
                if c["unapproved_said"]
                else "sent calls that can change data though it was approved to change nothing"
            )
    return out


UNDRAFTED = (
    "a new bug with no draft_path: write bugs/BUG-<n>.md, its repro spec and image, and name the draft in draft_path"
)


def undrafted(b):
    """A CONFIRMED or SUSPECTED bug that names no draft and is no re-sighting (no hash, no Jira key: run-json.md)."""
    return (
        results.first_word(b.get("classification")) in ("confirmed", "suspected")
        and not run_folder.bug_id(b)
        # a Jira key is tracked in Jira; BUG-n is a draft's id, which ingest creates as a new bug
        and core.bug_ref(b.get("hash")).kind in ("draft", "none")
    )


def audit_bugs(run_dir, loaded=None, triaged=None, names=None):
    """{BUG-n: [(critical, problem)]} for the run's CONFIRMED and SUSPECTED bugs: draft and repro spec present and per
    references/bug-draft.md, the draft's hash the one memory stores, an evidence image, and a run that changed nothing
    it was not approved to. Bugs with no problem are left out. `loaded` (results.load_run), `triaged` ({run file:
    signals.triage_signals}) and `names` (run_folder.evidence_names): what the report read already."""
    run_dir = Path(run_dir)
    loaded = results.load_run(run_dir) if loaded is None else loaded
    unapproved = _unapproved_pages(run_dir, loaded.runs, triaged)
    return _audited(run_dir, loaded.runs, loaded.plan, unapproved, names)


def _audited(run_dir, runs, plan, unapproved, names=None):
    """audit_bugs' problems of the bugs of `runs` ([(run file, run)]), against `plan`; `unapproved`: its
    _unapproved_pages; `names`: the evidence folder's listing, else listed here once."""
    out, bugs = {}, results.run_bugs(runs)
    names = run_folder.evidence_names(run_dir) if bugs and names is None else names
    for b in bugs:
        bid = b.get("id")
        if undrafted(b):
            out[f"bug '{core.short(b.get('title'), 50)}'"] = [(True, UNDRAFTED)]
        if not bid or results.first_word(b.get("classification")) not in ("confirmed", "suspected"):
            continue
        draft, spec, issues = bug_draft.file(run_dir, bid), run_dir / "repro" / f"{bid}.spec.ts", []
        if not draft.is_file():
            issues.append((True, f"no draft bugs/{bid}.md"))
        else:
            text = bug_draft.load(draft)
            parsed = bug_draft.parse(text)
            issues += bug_draft.lint(text) + oracle_issues(parsed, plan, core.as_text(b.get("classification")))
            said, want = parsed.hash, results.stored_hash(b)
            if not said:
                issues.append((False, "draft has no **qa-mem hash:** line"))
            elif not (want.startswith(said.lower()) or said.lower().startswith(want)):
                issues.append((True, f"draft hash {said} is not the bug's ({want}): `qa-mem bug-status` would miss it"))
        if not spec.is_file():
            issues.append((True, f"no repro spec repro/{bid}.spec.ts"))
        else:
            issues += spec_issues(results.read_text(spec))
        # its image or a BUG-<n>-<slug>.png one (qa-explorer.md), as the report shows them; an interrupted screenshot
        # leaves an empty one, which is none
        if not any(kind in ("image", "more") for _, kind in bug_draft.evidence(run_dir, b, names)):
            issues.append((False, f"no evidence image {run_folder.evidence_rel(run_folder.image_name(bid))}"))
        if b.get("target") in unapproved:
            issues.append((False, unapproved[b["target"]]))
        if b.get("id_collision"):  # two bugs under one id: each one's problems kept, not the last one's alone
            issues.append((True, f"two bugs share {bid}: one draft file can't hold both, renumber one"))
        if issues:
            out[bid] = sorted(dict.fromkeys(out.get(bid, []) + issues), key=lambda x: not x[0])
    return out


def _unlisted_changes(run_dir, slug, run, t):
    """What a stopping explorer owes when its saved request log shows calls that can change data (one its notes name
    read-only is none: signals.run_changes, from `t`, owed's triage) and its `changes` names none of its own:
    found live, a record an explorer created and deleted was in no field of its run file. The lines an earlier attempt
    left (its prior copy: the stop hook merged them in) account for no call of this one, and a log older than the brief
    is that attempt's. The calls are not quoted: this text goes to the plugin log."""
    log, pf = run_folder.browser_file(run_dir, slug, "requests"), run_folder.prior(run_dir, slug)
    try:
        if results.mtime(log) < run_folder.dispatched(run_dir, slug):
            return []
        c = signals.run_changes(run_dir, run_folder.run_file(run_dir, slug).name, run, triaged=t)
        prior = results.load_json(pf, []) if pf.is_file() else {}
    except (OSError, ValueError):  # a check that can't read its files holds nobody back
        return []
    was = prior.get("run") if isinstance(prior, dict) else None
    earlier = workspace.plain_lines(was.get("changes")) if isinstance(was, dict) else []
    if not c or not c["calls"] or set(c["said"]) - set(earlier):
        return []
    return [
        f"this run sent {len(c['calls'])} kind(s) of call that can change the app's data (`qa-mem finish "
        f"'{run_dir}' --slug {slug}` lists them, and nothing more is changed): say "
        "in `changes` what each created, edited or deleted and what you undid, one line each (references/run-json.md); "
        "a call that changed nothing (a search sent as POST) gets no line: name it in `notes` on a line of its own, "
        "`Read-only: <METHOD> <path>, …`, each call as `qa-mem finish` lists it"
    ]


# ---------- owed: what a run still owes before it ends ----------
@core.record
class Owed:
    """What this attempt's run still owes before it ends (owed): one answer for finish, the stop hook and teardown."""

    todo: list[str]  # the stop check: what the explorer must still do, as instructions ([]: it may stop)
    writes: list[str]  # the calls that can change data (signals.writes_lines), when `todo` asks for them in `changes`
    open: bool  # never closed: no run file of this attempt (or unreadable), or one with no status or INCOMPLETE
    known: Known  # the run as read and its one triage, for the next reader of the same files ({}: no run file)


@core.record
class Finish:
    """What `finish` asks before it closes the run (at_finish): what to judge, then what the run still owes."""

    judge: list[str]  # the app signals no bug or note explains and the 200s still suspect, as triage lines
    todo: list[str]  # owed's stop check of the run as finish would close it, then each severe signal left to explain
    writes: list[str]  # owed's: the calls that can change data, when `todo` asks for them in `changes`
    coverage: list[JsonObj]  # an open-ended run's console-errors and network-failures checks ([]: none to record)
    unexplained: int  # the app signals no bug or note explains, those the user ignored left out


def owed(run_dir: str | Path, slug: str, as_closed: bool = False, known: Known | None = None) -> Owed:
    """What this attempt's run of the page (run_folder.attempt) still owes before it ends. Its stop check (`todo`, as
    instructions; empty: complete): the run file (one an earlier attempt wrote, put back by carry_prior, is none of this
    one's), the browser signal logs, a status for each case its brief gave, an `actual` on each PASS and FAIL and a
    `bug` on each FAIL, a screenshot of a ticket case, the changes its write calls made listed in `changes`, every
    draft written since its brief listed in `bugs`, the critical problems audit_bugs finds in its bugs, and a run still
    open (neither COMPLETED nor BLOCKED: `qa-mem finish --close` closes it). The request log is triaged once, for all
    of it, or not at all when `known` holds a triage of the same run (memory's, in the stop hook). as_closed: the run
    as `finish` would close it (COMPLETED unless BLOCKED), so the checks of a completed run fire before it is closed,
    not in the stop hook after."""
    run_dir = Path(run_dir)
    if run_folder.is_precheck(run_folder.brief_fields(run_dir, slug).mode):
        from . import precheck

        blocked, todo = precheck.owed_checks(run_dir, slug)
        return Owed(todo=todo, writes=[], open=not blocked and bool(todo), known={})
    run, why = run_folder.attempt_state(run_dir, slug)
    if run is None:
        return Owed(todo=[_no_run(run_dir, slug, why)], writes=[], open=True, known={})
    at = str(run_folder.run_file(run_dir, slug).resolve())
    given = (known or {}).get(at)
    t = given[1] if given and given[0] == run else signals.triage_signals(run_dir, slug, run)
    unlisted = _unlisted_changes(run_dir, slug, run, t)
    mode = run_folder.mode(run_folder.brief_fields(run_dir, slug).mode)  # the head only: page text below names none
    status = results.first_word(run.get("status"))
    closed = "completed" if as_closed and status != "blocked" else status
    return Owed(
        todo=_stop_check(run_dir, slug, run, mode, closed, unlisted),
        writes=signals.writes_lines(t, run_dir, slug) if unlisted else [],
        open=status in ("", "incomplete"),
        known={at: (run, t)},
    )


def at_finish(run_dir: str | Path, slug: str) -> Finish:
    """What `finish` asks of the page's run before it closes it: owed of the run as it would be closed (its triage is
    finish's own: the sweep's read bodies that changed since), then what to judge from that triage. The memory DB is
    read (the signals the user ignored) only here, and only when the run has app signals. A severe signal no bug or
    note explains keeps a run that is not BLOCKED from closing COMPLETED (found by audit: `--close` closed one over a
    500 nobody explained); it is finish's rule alone, so teardown's owed never opens the DB for it."""
    said = owed(run_dir, slug, as_closed=True)
    if not said.known:
        return Finish(judge=[], todo=said.todo, writes=said.writes, coverage=[], unexplained=0)
    ((run, t),) = said.known.values()
    seen = signals.drop_ignored(t, run) if t.app else t
    mode = run_folder.mode(run_folder.brief_fields(run_dir, slug).mode)
    blocked = results.first_word(run.get("status")) == "blocked"
    severe = [key for key, _, _ in seen.app if signals.signal_severity(key) == "severe"]
    left = (
        ["explain each severe app signal: a real failure is a bug, a known or harmless one a `notes` line by method and "
         "path: " + "; ".join(core.short(k, 80) for k in severe[:5])]
        if severe and not blocked
        else []
    )  # fmt: skip
    # a completed run owes its summary in the stop check; a blocked one is asked here, once (found by audit: when the
    # fields left the judge lines, a BLOCKED run with no summary lost the reason its report and next-action give)
    why = (
        ["- no `summary` yet: record why the run was blocked, in one line"]
        if blocked and not str(run.get("summary") or "").strip()
        else []
    )
    return Finish(
        judge=signals.triage_lines(seen, run_dir, slug, quiet=True) + why,
        todo=[*said.todo, *left],
        writes=said.writes,
        coverage=_signal_coverage(seen) if mode and mode.open_ended and not blocked else [],
        unexplained=len(seen.app),
    )


def _tools(run_dir, slug):
    """The commands that write the run file: the explorer never writes it itself (the guard denies it)."""
    return (
        f"record each case with `qa-mem case '{run_dir}' --slug {slug} <TC-id> <STATUS> --note '<line>'` and the rest "
        f"with `qa-mem record '{run_dir}' --slug {slug} '<json>'`, then close with `qa-mem finish '{run_dir}' --slug "
        f"{slug} --close`"
    )


def _no_run(run_dir, slug, why):
    """The stop check of a page with no run file of this attempt: why (run_folder.attempt_state) says which."""
    rf = run_folder.run_file(run_dir, slug)
    if why in ("missing", "earlier"):  # dispatched again: a file the earlier attempt wrote is no record of this one
        return f"this run has no {rf.name} yet: {_tools(run_dir, slug)}; without it this page's results are lost"
    if why == "not an object":
        return f"{rf} is not one JSON object: the next `qa-mem case` or `qa-mem record` starts it again; {_tools(run_dir, slug)}"
    return f"{rf} can't be read: the next `qa-mem case` or `qa-mem record` starts it again; {_tools(run_dir, slug)}"


def _signal_coverage(t):
    """The console-errors and network-failures heuristics of an explore run, covered by owed's own triage of
    every console error and request the browser kept (found by the perf review: an explorer read `console error` and
    `requests` after each step for them): fail while a signal of that kind is still unexplained."""
    console = any(key.startswith("console: ") for key, _, _ in t.app)
    calls = any(not key.startswith("console: ") for key, _, _ in t.app)
    return [
        {"target": FINISH_TARGET, "heuristic": h, "result": "fail" if failed else "pass"}
        for h, failed in (("console-errors", console), ("network-failures", calls))
    ]


def close_blocked(run_dir: str | Path, slug: str, doc: JsonObj) -> None:
    """A BLOCKED run as finish closes it: each given case it never recorded is NOT_RUN, with why, and it stopped because
    it was blocked."""
    told = {str(c.get("id")) for c in results.entries(doc, "cases")}
    why = core.short(" ".join(str(doc.get("summary") or "the run was blocked").split()), 200)
    rest = [
        {"id": cid, "status": "NOT_RUN", "notes": f"not reached: {why}"}
        for cid in results.given_cases(run_dir, slug)
        if cid not in told
    ]
    if rest:
        doc["cases"] = [*results.entries(doc, "cases"), *rest]
    doc["stop_reason"] = doc.get("stop_reason") or "blocked"


def _stop_check(run_dir, slug, run, mode: run_folder.RunMode | None, status, unlisted):
    """owed's `todo` of this attempt's `run`, of the brief's `mode` (None: a brief with none), its `status` as closed; `unlisted`: what
    _unlisted_changes asks. A completed run says what it found and, in explore or spot-check mode, why its loop ended
    (found by audit: `finish --close` closed both blank)."""
    todo = [
        f"save the browser signals before closing: `qa-mem finish '{run_dir}' --slug {slug}` writes "
        f"{f.relative_to(run_dir)}"
        for f in (run_folder.browser_file(run_dir, slug, k) for k in ("requests", "console"))
        if not f.is_file()
    ]
    given = results.given_cases(run_dir, slug)
    told = {str(c.get("id")) for c in results.entries(run, "cases")}
    if missing := [cid for cid in given if cid not in told]:
        todo.append(
            f"give every case of your brief a status in `cases`: {', '.join(missing)} missing "
            "(NOT_RUN with why, when the run ended before you reached it)"
        )
    done = [(str(c.get("id")), core.case_status(c.get("status")), c) for c in results.entries(run, "cases")]
    # only what this explorer can still record: a case kept from the earlier attempt is the report's caveat
    kept = set(results.not_given(run_dir, slug, [cid for cid, _, _ in done]))
    done = [x for x in done if x[0] not in kept]
    if blank := [
        cid for cid, status, c in done if status in ("PASS", "FAIL") and not str(c.get("actual") or "").strip()
    ]:
        todo.append(f"say in `actual` what you saw for each PASS and FAIL case: {', '.join(blank)} need `actual`")
    if no_bug := [cid for cid, st, c in done if st == "FAIL" and not results.names_bug(c.get("bug"))]:
        todo.append(
            f"a FAIL names its bug in `bug` (BUG-<n>, a known bug's hash or a Jira key): {', '.join(no_bug)} failed without a `bug`"
        )
    # in either mode (#67 decision 5), by the rule the report's evidence caveat counts by
    if status != "blocked" and (no_ev := results.evidence_gaps([{**c, "status": st} for _, st, c in done], run_dir)):
        todo.append(
            f"capture a meaningful screenshot with `qa-mem evidence` for {', '.join(no_ev)} (or record "
            "`--evidence-error '<why>'` if capture is not possible) and re-record with `qa-mem case`"
        )
    open_items = brief_format.open_sections(results.read_text(run_folder.brief(run_dir, slug)))
    if (
        open_items
        and status == "completed"
        and mode
        and mode.open_ended
        # what finish records itself is no check of the explorer's: a second `finish --close` counted the first one's
        and not any(
            c.get("target") != FINISH_TARGET
            for pg in results.entries(run, "pages")
            for c in results.entries(pg, "coverage")
        )
        and not results.not_tested(run)
    ):
        todo.append(
            f"your card listed {', '.join(open_items)}, but `coverage` and `not_tested` are both empty: check them, or add a "
            "`not_tested` line for each saying why you did not"
        )
    if status == "completed":
        if not str(run.get("summary") or "").strip():
            todo.append("record a one-line `summary` of what this run found (`qa-mem record`)")
        if mode and mode.stop_reason and not run.get("stop_reason"):
            todo.append("record why the loop ended in `stop_reason` (saturated, charter_complete, diminishing_returns)")
    todo += unlisted
    listed = {run_folder.bug_id(b) for b in results.entries(run, "bugs")} - {""}
    since = run_folder.dispatched(run_dir, slug)  # its own dispatch: a resumed explorer's too
    drafts = [p.stem for p in sorted((run_dir / "bugs").glob("BUG-*.md")) if p.is_file() and results.mtime(p) >= since]
    if unlisted_drafts := [x for x in drafts if x not in listed]:
        todo.append(f"list each bug you drafted in `bugs` (draft_path bugs/<id>.md): {', '.join(unlisted_drafts)}")
    todo += [
        f"bug '{core.short(b.get('title'), 50)}': {UNDRAFTED}" for b in results.entries(run, "bugs") if undrafted(b)
    ]
    own = [(run_folder.run_file(run_dir, slug).name, run)]  # its own bugs; a critical problem needs no other run
    todo += [
        f"{bid}: {problem}"
        for bid, issues in _audited(run_dir, own, None, {}).items()
        if bid in listed
        for critical, problem in issues
        if critical
    ]
    if status not in ("completed", "blocked"):  # found in review: what finish listed was recorded, the run left open
        todo.append(f"close the run: `qa-mem finish '{run_dir}' --slug {slug} --close`")
    return todo


# ---------- owed's callers: the stop hook and teardown (finish is runfile's) ----------
@core.record
class Stop:
    """One agent stopping, as the SubagentStop hook read it (cli reads the hook's input and gives its exit code)."""

    roots: list[str]  # the qa-out folders the hook was given
    page: tuple[str, str] | None  # a stopping explorer's run folder and slug (its brief's); None for any other agent
    ctx: JsonObj  # the explorer's run as the plugin log names it ({run, slug, run_id}); {} for any other agent
    who: str  # the agent's role, or "main"
    mapper_out: str | None  # a stopping mapper's code map file name ("": not known); None for any other agent
    active: bool  # its stop was sent back once already (stop_hook_active)


def _hook_error(at: str | Path, hook: str, ctx: JsonObj, e: BaseException) -> None:
    """A step of the stop hook or teardown that failed, in the plugin log (`hook_error`)."""
    from . import plugin_log

    fields = {"hook": hook, **ctx, "error_type": type(e).__name__, "detail": str(e)}
    plugin_log.append_event(at, "hook_error", fields, create=False)


def at_stop(stop: Stop) -> list[str]:
    """The SubagentStop hook's order: a stopping explorer's earlier attempt merged back into its run file
    (results.carry_prior), every changed run file and code map saved to memory, what its run owes (owed, taking
    memory's triage of it), then the agent asked once. The messages to tell the stopping agent (the hook exits 2 with
    them): its run's stop check (owed's `todo`), then the files memory could not save (ingest.PARKED). Once only: a
    stop already sent back (`active`) is told nothing, and what is still open is logged (`bounce_unresolved`). A merge
    or a memory write that fails is logged and the stop goes on; owed failing is logged and raised, as the hook always
    did: the hook fails loudly (exit 1, its traceback) rather than let an explorer that owes something stop unheard."""
    from . import ingest, plugin_log  # imported here: only the hook needs them (start-up time of case and record)

    ingest.PARKED.clear()
    ingest.LAST_SUMMARY.clear()
    if stop.page and not run_folder.is_precheck(
        run_folder.brief_fields(*stop.page).mode
    ):  # the copy stays: a bounced explorer may write its file again
        results.carry_prior(*stop.page, keep=True)
    known: Known = {}  # memory's triage of each run file it saves: owed takes it for the same run
    # #147: only qa-mapper's stop (or manual CLI ingest) may ingest code maps; an explorer's stop never does
    include_codemaps = stop.who in ("qa-mapper", "main")
    for root in stop.roots:
        try:
            ingest.ingest_pending(root, known=known, include_codemaps=include_codemaps)
        except Exception as e:  # noqa: BLE001
            import sqlite3

            _hook_error(root, "ingest", plugin_log.active_run_context(root), e)
            key = "retry" if isinstance(e, sqlite3.DatabaseError) else "errors"
            ingest.LAST_SUMMARY[key] = ingest.LAST_SUMMARY.get(key, 0) + 1
            print(f"qa-mem: {e}", file=sys.stderr)
    # who hears which parked file: here, not in cli, as ingest fills PARKED above. Parallel mappers: the first to stop
    # parks every bad code map, so each mapper hears about all still parked
    if stop.mapper_out is not None:
        ingest.PARKED.extend(
            x
            for root in stop.roots
            for x in ingest.parked_codemaps(root)
            if not any(p.startswith(x.split(": ", 1)[0] + ":") for p in ingest.PARKED)
        )
        if stop.mapper_out:  # a sibling's parked map is the sibling's to fix: only this mapper's own file
            ingest.PARKED[:] = [x for x in ingest.PARKED if Path(x.split(": ", 1)[0]).name == stop.mapper_out]
    todo = []
    if stop.page:
        try:
            todo = owed(*stop.page, known=known).todo
        except Exception as e:
            _hook_error(Path(stop.page[0]).parent, "ingest", stop.ctx, e)
            raise
    return _ask_once(stop, todo, list(ingest.PARKED))


def _parked_ctx(parked: list[str]) -> JsonObj:
    """{run, slug} when every parked file (`<path>: <error>`) is of one run folder and page; `init`: the code maps."""
    found = set()
    for item in parked:
        f = Path(item.split(": ", 1)[0])
        page = run_folder.page_of(f)
        found.add(("init", "") if f.parent.name == "init" else (page[0].name, page[1]) if page else ("", ""))
    if len(found) != 1 or not next(iter(found))[0]:
        return {}
    run, slug = found.pop()
    return {"run": run, **({"slug": slug} if slug else {})}


def _ask_once(stop: Stop, todo: list[str], parked: list[str]) -> list[str]:
    """at_stop's messages: the stop check's `todo`, then the `parked` files; none for a stop already sent back."""
    from . import plugin_log

    qa_out = next((Path(r) for r in stop.roots if Path(r).is_dir()), None)
    ctx = stop.ctx or _parked_ctx(parked)
    if stop.active:
        if (todo or parked) and qa_out:
            fields = {"kind": "bounce_unresolved", "agent": stop.who, **ctx, "items": (todo + parked)[:5]}
            plugin_log.append_event(qa_out, "notice", fields, create=False)
        return []
    said = []
    if todo and stop.page:
        fields = {"agent": stop.who, "kind": "verify_run", **ctx, "items": todo}
        plugin_log.append_event(Path(stop.page[0]).parent, "stop_bounce", fields, create=False)
        said.append("qa-sdet: before you stop, finish these (then stop again):\n" + "\n".join(f"- {t}" for t in todo))
    if parked:
        if qa_out:
            fields = {"agent": stop.who, "kind": "parked", **_parked_ctx(parked), "items": parked[:5]}
            plugin_log.append_event(qa_out, "stop_bounce", fields, create=False)
        # Exit 2 from a Stop/SubagentStop hook shows this to the agent that just wrote the file, once.
        refs = Path(__file__).resolve().parent.parent.parent / "references"
        said.append(
            f"qa-sdet memory could not save this (file(s) below). For each one YOU wrote this run: fix the field the "
            f"error names (rules: {refs / 'run-json.md'} for run JSON, {refs / 'code-map.md'} for code-map-*.json) "
            "and rewrite the whole file (your run file: send the fix with `qa-mem record`); it is re-read automatically. A file you did not write belongs to another "
            "agent: leave it.\n" + "\n".join(parked)
        )
    return said


def scrub_run(run_dir: str | Path) -> None:
    """Scrub the run's text files (drafts, specs, network evidence, signal logs) now: the filing commands link them, a
    report reads them, and the hooks' scrub pass may not have reached them yet (it stops after a few seconds)."""
    from . import scrub  # only teardown and the report need it

    ev_dir = run_folder.evidence_dir(run_dir)
    ev_files = [
        f
        for f in (ev_dir.iterdir() if ev_dir.is_dir() and not ev_dir.is_symlink() else ())
        if f.suffix.lower() in scrub.SCRUBBABLE_SUFFIXES
    ]
    found = [f for p in ("bugs/*.md", "repro/*") for f in Path(run_dir).glob(p)] + ev_files
    for f in [*found, *run_folder.data(run_dir).glob("*.log")]:
        if f.is_file() and not f.is_symlink():
            try:
                scrub.scrub_file(f)
            except (OSError, ValueError, RecursionError):
                pass  # a file it can't read or parse stays as it is; the hook's pass will try again


def at_teardown(run_dir: str | Path, slug: str) -> tuple[Owed, str]:
    """What the page's run owes when teardown ends it: its earlier attempt merged back (as the stop hook does), its
    files scrubbed (the report takes this triage: none is made of a secret the scrub masks), then owed. A run never
    closed (Owed.open) is rescued: its browser signals saved and its browser closed, its run file left as it is, then
    its files scrubbed and owed again (the body sweep takes the first triage while the request log stays as it was).
    (What it owes, what the browser's close said: "" when it stays open, warm for the next page.)"""
    from . import session

    run_dir = Path(run_dir)
    results.carry_prior(run_dir, slug, keep=True)  # the report merges again, and drops the copy
    scrub_run(run_dir)
    said = owed(run_dir, slug)
    if not said.open:
        return said, ""
    t = next(iter(said.known.values()), (None, None))[1]
    signals.save_signals(run_dir, slug, t)  # its browser's state is unknown
    closed = session.close_qa_safely(reason="crashed")  # never kill-all: its own profile
    scrub_run(run_dir)  # the signals just saved
    return owed(run_dir, slug), closed
