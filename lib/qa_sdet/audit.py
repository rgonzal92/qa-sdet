"""Checks of what an explorer wrote: its bug drafts and repro specs (`audit-bugs`), and its run file when it stops."""

import re
from pathlib import Path

from . import core, results, run_folder, workspace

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
DRAFT_SECTIONS = ("## Steps", "## Expected", "## Actual", "## Evidence")
# what `qa-mem finish` records on its own (runfile): the target of its coverage, the end of its not_tested lines
FINISH_TARGET = "every step (qa-mem finish)"


def spec_issues(text):
    """[(critical, problem)] of a repro spec's text against references/bug-draft.md."""
    return [(c, f"spec {p}") for c, p, f in SPEC_CHECKS if f(text)]


def draft_issues(text):
    """[(critical, problem)] of a bug draft's text against references/bug-draft.md (the hash is checked by audit_bugs)."""
    out = [] if re.match(r"#[ \t]+\S", text) else [(False, "draft has no '# <title>' first line")]
    out += [
        (False, f"draft has no {h} section") for h in DRAFT_SECTIONS if not re.search(rf"^{re.escape(h)}\b", text, re.M)
    ]
    if "**Oracle:**" not in text:
        out.append((False, "draft names no **Oracle:** (AC, rule or invariant) for the expected result"))
    step1 = re.search(r"^1\.\s+(.*)$", text.split("## Steps", 1)[1], re.M) if "## Steps" in text else None
    if step1 and not re.search(r"https?://", step1.group(1)):
        out.append((False, "draft Step 1 doesn't open the full URL"))
    if re.search(r"\*\*Classification:\*\*\s*CONFIRMED", text) and re.search(r"\*\*Repro:\*\*\s*1/", text):
        out.append((False, "draft says CONFIRMED with Repro 1/…: one hit is SUSPECTED"))
    return out


def _ac(v):
    """An AC id as the oracle check compares it: AC1, ac-1 and 1 are AC-1 (the plan's ids are free text)."""
    m = re.fullmatch(r"(?:AC)?-?(\d+)", results.ac_key(v))
    return f"AC-{int(m.group(1))}" if m else results.ac_key(v)


def oracle_issues(text, plan):
    """[(critical, problem)] of a draft's oracle against the plan: an AC it names exists and is quoted word for word,
    and its case rests on no open plan question. Found live: a CONFIRMED draft cited "AC-1 and AC-3 typed-hour rule"
    while only open Q1 asked about that behaviour."""
    if not isinstance(plan, dict):
        return []
    flat = lambda s: " ".join(re.sub(r"[^\w\s]", " ", core.as_text(s).lower()).split())
    acs = {}
    tickets = results.entries(plan, "tickets")
    m = re.search(r"\*\*Ticket:\*\*\s*([A-Za-z][\w]*-\d+)", text)
    own = [t for t in tickets if m and core.as_text(t.get("key")).upper() == m.group(1).upper()]
    for t in own or tickets:  # two tickets may each have an AC-1: the draft's own ticket's only, when the plan has it
        for a in results.entries(t, "acs"):
            acs.setdefault(_ac(a.get("id")), []).append(flat(a.get("text")))
    out = []
    m = re.search(r"\*\*Oracle:\*\*(.*)", text)
    oracle = m.group(1) if m else ""
    named = [_ac(x) for x in re.findall(r"\bAC[-\s]?\d+\b", oracle, re.I)] if acs else []
    if named:
        quotes = [flat(q) for q in re.findall(r"[\"“]([^\"”]+)[\"”]", oracle) if flat(q)]
        texts = [x for a in named for x in acs.get(a, [])]
        out += [(False, f"draft oracle names {a}: the plan has no {a}") for a in dict.fromkeys(named) if a not in acs]
        if not quotes:
            out.append(
                (False, "draft oracle doesn't quote the AC's text: a rule no AC states is SUSPECTED or a QUESTION")
            )
        elif texts and not all(any(q in x for x in texts) for q in quotes):
            out.append((False, f"draft oracle quote is not the text of {', '.join(dict.fromkeys(named))}"))
    m = re.search(r"\*\*Case:\*\*([^·\n]*)", text)  # every case that failed on the bug: "TC-3, TC-6"
    cases = {x.upper() for x in re.findall(r"\bTC-\d+\b", m.group(1), re.I)} if m else set()
    open_q = {
        mq.group(0).upper()
        for q in results.question_items(plan, "plan")
        if not q["resolved"] and (mq := re.match(r"Q\d+\b", q["text"], re.I))
    }
    for c in results.entries(plan, "cases") if cases else []:
        if str(c.get("id")).upper() in cases:
            said = " ".join(core.as_text(c.get(k)) for k in ("title", "steps", "expected", "notes"))
            for q in sorted(open_q & {x.upper() for x in re.findall(r"\bQ\d+\b", said, re.I)}):
                out.append((False, f"draft case {c['id']} rests on open {q}: a QUESTION naming it, not a bug"))
    return out


# how a problem begins that doubts what a bug rests on (its oracle, its run), not the form of its draft: REPORT.md
# then says "Check before filing" (report_blocks.filing_doubt)
DOUBTS = ("draft oracle", "draft case", "found on a page whose run")


def _unapproved_pages(run_dir, runs, triaged=None):
    """{page: problem} of the runs that were approved to change nothing in the app and changed something, or sent calls
    that can (signals.run_changes). Found live: a HIGH bug seen only on a record its explorer had created without
    approval was offered for filing."""
    from . import signals  # signals sits below this module

    out = {}
    for name, r in runs:
        c = signals.run_changes(run_dir, name, r, triaged=(triaged or {}).get(name))
        if c and c["unapproved"]:
            page = core.norm_route(r.get("target")) if str(r.get("target") or "").startswith(("/", "http", "#")) else ""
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
    raw = core.as_text(b.get("hash")).strip()
    return (
        results.first_word(b.get("classification")) in ("confirmed", "suspected")
        and not run_folder.bug_id(b)
        and not core.given_hash(raw)
        # a Jira key is tracked in Jira; BUG-n is a draft's id, which ingest creates as a new bug
        and not (re.fullmatch(r"[A-Za-z][A-Za-z0-9]*-\d+", raw) and not re.fullmatch(r"(?i)BUG-\d+", raw))
    )


def audit_bugs(run_dir, loaded=None, triaged=None):
    """{BUG-n: [(critical, problem)]} for the run's CONFIRMED and SUSPECTED bugs: draft and repro spec present and per
    references/bug-draft.md, the draft's hash the one memory stores, an evidence image, and a run that changed nothing
    it was not approved to. Bugs with no problem are left out. `loaded` (results.load_run) and `triaged` ({run file:
    signals.triage_signals}): what the report read already."""
    run_dir = Path(run_dir)
    out, loaded = {}, results.load_run(run_dir) if loaded is None else loaded
    unapproved = _unapproved_pages(run_dir, loaded["runs"], triaged)
    for b in results.run_bugs(loaded["runs"]):
        bid = b.get("id")
        if undrafted(b):
            out[f"bug '{core.short(b.get('title'), 50)}'"] = [(True, UNDRAFTED)]
        if not bid or results.first_word(b.get("classification")) not in ("confirmed", "suspected"):
            continue
        draft, spec, issues = run_dir / "bugs" / f"{bid}.md", run_dir / "repro" / f"{bid}.spec.ts", []
        if not draft.is_file():
            issues.append((True, f"no draft bugs/{bid}.md"))
        else:
            text = results.read_text(draft)
            issues += draft_issues(text) + oracle_issues(text, loaded.get("plan"))
            m = re.search(r"\*\*qa-mem hash:\*\*\s*`?([0-9a-fA-F]{4,12})\b", text)
            want = results.stored_hash(b)
            if not m:
                issues.append((False, "draft has no **qa-mem hash:** line"))
            elif not (want.startswith(m.group(1).lower()) or m.group(1).lower().startswith(want)):
                issues.append(
                    (True, f"draft hash {m.group(1)} is not the bug's ({want}): `qa-mem bug-status` would miss it")
                )
        if not spec.is_file():
            issues.append((True, f"no repro spec repro/{bid}.spec.ts"))
        else:
            issues += spec_issues(results.read_text(spec))
        png = run_dir / "evidence" / f"{bid}.png"
        if not (png.is_file() and png.stat().st_size > 0):  # an interrupted screenshot leaves an empty one
            issues.append((False, f"no evidence image evidence/{bid}.png"))
        if b.get("target") in unapproved:
            issues.append((False, unapproved[b["target"]]))
        if issues:
            out[bid] = sorted(issues, key=lambda x: not x[0])
    return out


def _unlisted_changes(run_dir, slug, run):
    """What a stopping explorer owes when its saved request log shows calls that can change data (one its notes name
    read-only is none: signals.run_changes) and its `changes` names none of its own: found live, a record an explorer
    created and deleted was in no field of its run file. The lines an earlier attempt left (its prior copy: the stop
    hook merged them in) account for no call of this one, and a log older than the brief is that attempt's. The calls
    are not quoted: this text goes to the plugin log."""
    from . import signals  # it sits below this module

    log, pf = run_folder.browser_file(run_dir, slug, "requests"), run_folder.prior(run_dir, slug)
    try:
        if results.mtime(log) < results.mtime(run_folder.brief(run_dir, slug)):
            return []
        c = signals.run_changes(run_dir, run_folder.run_file(run_dir, slug).name, run)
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
        "`Read-only: <METHOD> <path>, …`, as `--writes` prints it"
    ]


def verify_run(run_dir, slug, since=0, closing=False):
    """What an explorer that is stopping left undone in this attempt's run file (run_folder.attempt), as instructions
    (empty: complete): the run file (one an earlier attempt wrote, put back by carry_prior, is none of this one's), the browser signal logs, a status for each case its brief gave, an `actual` on each PASS and FAIL and a
    `bug` on each FAIL, the changes its write calls made listed in `changes`, every draft it wrote (since `since`)
    listed in `bugs`, the critical problems audit_bugs finds in its bugs, and a run still open (neither COMPLETED nor
    BLOCKED: `qa-mem finish --close` closes it). closing: the run as `finish` would close it (COMPLETED unless
    BLOCKED), so the checks of a completed run fire before it is closed, not in the stop hook after."""
    run_dir = Path(run_dir)
    rf = run_folder.run_file(run_dir, slug)
    mode = run_folder.brief_fields(run_dir, slug).get("mode")  # the head only: page text below it names no mode
    tools = (  # the explorer never writes the run file itself (the guard denies it): these commands do
        f"record each case with `qa-mem case '{run_dir}' --slug {slug} <TC-id> <STATUS> --note '<line>'` and the rest "
        f"with `qa-mem record '{run_dir}' --slug {slug} '<json>'`, then close with `qa-mem finish '{run_dir}' --slug "
        f"{slug} --close`"
    )
    run, why = run_folder.attempt_state(run_dir, slug)
    if why in ("missing", "earlier"):  # dispatched again: a file the earlier attempt wrote is no record of this one
        return [f"this run has no {rf.name} yet: {tools}; without it this page's results are lost"]
    if why == "not an object":
        return [f"{rf} is not one JSON object: the next `qa-mem case` or `qa-mem record` starts it again; {tools}"]
    if run is None:
        return [f"{rf} can't be read: the next `qa-mem case` or `qa-mem record` starts it again; {tools}"]
    status = results.first_word(run.get("status"))
    if closing and status != "blocked":
        status = "completed"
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
    if blank := [
        cid for cid, status, c in done if status in ("PASS", "FAIL") and not str(c.get("actual") or "").strip()
    ]:
        todo.append(f"say in `actual` what you saw for each PASS and FAIL case: {', '.join(blank)} need `actual`")
    if no_bug := [cid for cid, st, c in done if st == "FAIL" and not results.names_bug(c.get("bug"))]:
        todo.append(
            f"a FAIL names its bug in `bug` (BUG-<n>, a known bug's hash or a Jira key): {', '.join(no_bug)} failed without a `bug`"
        )
    if mode == "ticket" and status != "blocked":
        no_ev = [
            cid
            for cid, st, c in done
            if st in ("PASS", "FAIL")
            and not str(c.get("evidence_error") or "").strip()
            and not results.case_evidence_paths(run_dir, c)
        ]
        if no_ev:
            todo.append(
                f"capture a meaningful screenshot with `qa-mem evidence` for {', '.join(no_ev)} (or record "
                "`--evidence-error '<why>'` if capture is not possible) and re-record with `qa-mem case`"
            )
    brief = results.read_text(run_folder.brief(run_dir, slug))
    open_items = [
        k
        for k in ("UNVISITED STATES", "UNEXERCISED ENDPOINTS", "UNTESTED TARGETS")
        if re.search(rf"^{k} \(", brief, re.M)
    ]
    if (
        open_items
        and status == "completed"
        and mode == "explore"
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
    todo += _unlisted_changes(run_dir, slug, run)
    listed = {run_folder.bug_id(b) for b in results.entries(run, "bugs")} - {""}
    drafts = [p.stem for p in sorted((run_dir / "bugs").glob("BUG-*.md")) if p.is_file() and results.mtime(p) >= since]
    if unlisted := [x for x in drafts if x not in listed]:
        todo.append(f"list each bug you drafted in `bugs` (draft_path bugs/<id>.md): {', '.join(unlisted)}")
    todo += [
        f"bug '{core.short(b.get('title'), 50)}': {UNDRAFTED}" for b in results.entries(run, "bugs") if undrafted(b)
    ]
    todo += [
        f"{bid}: {problem}"
        for bid, issues in audit_bugs(run_dir).items()
        if bid in listed
        for critical, problem in issues
        if critical
    ]
    if status not in ("completed", "blocked"):  # found in review: what finish listed was recorded, the run left open
        todo.append(f"close the run: `qa-mem finish '{run_dir}' --slug {slug} --close`")
    return todo
