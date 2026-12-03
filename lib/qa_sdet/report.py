"""REPORT.md (one stakeholder report per run folder), its operator handoff and the run index. `render_report_bundle`
reads the folder once and gives REPORT.md (the sections `report_sections` builds, the applicable ones numbered in their
canonical order), the Jira comments and the handoff (`qa-mem report --handoff`, teardown: the filing commands and what
to do), after `validate_report_artifacts` has checked REPORT.md against the comments and the folder."""

from __future__ import annotations

import fcntl
import json
import os
import re
from datetime import datetime
from pathlib import Path
from urllib.parse import quote

from . import audit, codemap, core, md, report_blocks, report_jira, report_sections, results, scrub, signals

TYPE_CHECKING = False  # mypy reads it as True (pyproject always_true): typing stays out of the import path
if TYPE_CHECKING:  # NOSONAR
    from collections.abc import Mapping, Sequence
    from typing import Any

    from .contracts import JsonObj, Verdict

Report = report_sections.Report  # the record the sections and the handoff read: it lives with the sections
# the notes an explorer writes on test data still in the app (run-setup.md, step 9), and the handoff's line for each
LEFTOVER_NOTES = (
    ("Left in the app:", "Delete the test data left in the app on {}"),  # step 9 couldn't delete them
    # found live: records of runs a week old were still in the shared QA app, and nothing listed them
    ("Old test data in the app:", "Delete the old test data still in the app, seen on {} (an earlier run's)"),
)


def _newest_run_file(run_dir):
    return max((results.mtime(f) for f in (Path(run_dir) / ".data").glob("run-*.json")), default=0.0)


def _run_date(run_dir, plan):
    """A folder's date: from its name (a dated run folder), else the local day its newest run file was written (a
    ticket's folder, qa-out/<KEY>-<slug>/, holds every re-run), else the plan's `created`."""
    m = re.match(r"\d{4}-\d{2}-\d{2}", Path(run_dir).name)
    if m:
        return m.group(0)
    t = _newest_run_file(run_dir)
    if t:
        return datetime.fromtimestamp(t).strftime("%Y-%m-%d")  # noqa: DTZ006 - local, as folder names are (stored times use core.now(), UTC)
    return str(plan.get("created") or "")[:10]


def _run_builds(runs):
    return sorted({str(r.get("build")) for _, r in runs if r.get("build")})


def _history_stamp(run_dir, runs):
    """(date, build) of this run's line in .data/history.jsonl: the local day its newest run file was written, and its
    runs' builds."""
    date = datetime.fromtimestamp(_newest_run_file(run_dir)).strftime("%Y-%m-%d")  # noqa: DTZ006 - local, as _run_date
    return date, ", ".join(_run_builds(runs)) or core.UNKNOWN


def _bug_states(con):
    """{hash: (status, jira_key, the run ids that sighted it, the ones that had when its Jira key was stored or None)}."""
    seen: dict[str, set[str]] = {}
    for h, rid in con.execute("SELECT hash, run_id FROM sightings"):
        seen.setdefault(h, set()).add(rid)
    # a DB no qa-mem of this version has opened lacks the column: no filing is known
    q = "SELECT hash, status, jira_key, filed_runs FROM bugs"
    if "filed_runs" not in {r[1] for r in con.execute("PRAGMA table_info(bugs)")}:
        q = "SELECT hash, status, jira_key, NULL FROM bugs"
    return {r[0]: (r[1], r[2], frozenset(seen.get(r[0], ())), _filed_runs(r[3])) for r in con.execute(q)}


def _shared_pages(con, routes):
    """{tested page: the other pages the code map says call one of its endpoints}, for the pages that have some."""
    import sqlite3

    out = {}
    for route in routes:
        try:
            pages = sorted(codemap.sharing_pages(con, route))
        except sqlite3.Error:  # a DB from before the code map: nothing is known
            continue
        if pages:
            out[route] = pages
    return out


def _db_report_context(routes):
    """(bug states, shared pages, signal baseline) from the memory DB, opened read-only once: each bug's state
    (_bug_states), for each tested page the pages that share an endpoint with it (_shared_pages), and the signals seen
    before (signals.signal_baseline); ({}, {}, {}) without a DB (the report renders without it)."""
    import sqlite3

    try:
        con = core.connect_ro()
        if con is None:
            return {}, {}, {}
        try:
            try:
                states = _bug_states(con)
            except sqlite3.Error:  # each read stands alone: an odd bugs table still leaves the baseline
                states = {}
            return states, _shared_pages(con, routes), signals.signal_baseline(con)
        finally:
            con.close()
    except sqlite3.Error:
        return {}, {}, {}


def _filed_runs(text):
    """The run ids memory stored with a bug's Jira key (memory.set_bug_status), or None when it stored none."""
    try:
        runs = json.loads(text) if text else None
    except ValueError:
        return None
    return frozenset(map(str, runs)) if isinstance(runs, list) else None


def _safe_key(key):
    return bool(re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,63}", str(key or "")))


def _warn_unknown_acs(tickets, cases, d):
    """A case naming an AC its ticket doesn't list covers nothing: a warning says so."""
    for t in tickets:  # a case naming an AC its ticket doesn't list covers nothing: say so
        have = {results.ac_key(results.ac_id(a)) for a in results.entries(t, "acs") if results.ac_id(a)}
        for c in (c for c in cases if have and c.get("ticket") == t["key"]):
            d["warnings"] += [
                f"{c['id']} names {a}, which {t['key']} doesn't have: fix the case's `ac` in plan.json"
                for a in sorted(results.case_acs(c) - have)
            ]


def _questions(plan, runs):
    """Every question of the plan and the runs, merged: the open ones by priority, then the resolved ones."""
    q_items = results.question_items(plan, "test plan") + [
        q for name, r in runs for q in results.question_items(r, str(r.get("target") or name))
    ]
    merged = results.merge_questions(q_items)
    return sorted([q for q in merged if not q["resolved"]], key=results.question_rank) + [
        q for q in merged if q["resolved"]
    ]


def _leftovers(runs):
    """[(note label, page, what)] of each `Left in the app:` and `Old test data in the app:` line in the runs' notes
    that names something (`none`, `nothing`, `n/a` and `-` name nothing)."""
    return [
        (label, str(r.get("target") or name), m.group(1).strip())
        for label, _ in LEFTOVER_NOTES
        for name, r in runs
        for m in re.finditer(rf"{label}[ \t]*([^\n]+)", core.as_text(r.get("notes")))
        if not re.fullmatch(r"(none|nothing|n/a)\s*([.;,(].*)?|-", m.group(1).strip().lower())
    ]


def _releases(cfg, tickets):
    """The release names of a one-ticket folder's fix version, as its Jira comment's Build line gives them."""
    fix = tickets[0].get("fix_version") if len(tickets) == 1 else None
    fix = " ".join(str(fix).split()) if isinstance(fix, (str, int, float)) and not isinstance(fix, bool) else ""
    return report_jira._release_names(cfg.get("releaseTemplates"), fix)[0] if fix else []


# ---------- the handoff: what the operator does next, printed by `qa-mem report --handoff` and teardown
def _todo(rep: Report, open_qs):
    """What to do, in order: a change a run made unapproved, each bug, each open question, calls that can have made such
    a change, setup a run lacked, test data left in the app, severe signals, then the Jira comments to post."""
    unapproved = [(target, c) for target, c in rep.changed if c and c["unapproved"]]
    todo = [
        report_blocks.unapproved_todo(target, c) for target, c in unapproved if c["unapproved_said"]
    ]  # its own account
    todo += [
        todo
        for b in sorted(rep.folder.bugs, key=lambda b: results.first_word(b.get("classification")) != "confirmed")
        if (
            todo := report_blocks.bug_todo(
                b, rep.folder.run_dir, rep.folder.states, report_blocks.filing_doubt(b, rep.folder)
            )
        )
    ]  # a draft filed from this folder and seen by no other run needs nothing more
    todo += [f"Answer: {report_blocks.question_text(q)}" for q in open_qs]
    # a call is no proof of a change (a POST may only read): after the bugs and the questions
    todo += [report_blocks.unapproved_todo(target, c) for target, c in unapproved if not c["unapproved_said"]]
    for (name, r), (_, c) in zip(
        rep.runs, rep.changed
    ):  # an explorer builds no setup: the user approves it, or makes it
        lacked = [text for cat, text in results.not_tested(r) if cat == "needs_setup"] if c else []
        if lacked:
            todo.append(
                f"Approve or set up what the run on {md.one_line(r.get('target') or name)} lacked, then run it again "
                f"(`--may-change '<what>'`): {md.one_line('; '.join(lacked[:5]))}"
                + (f"; +{len(lacked) - 5} more under Coverage and Limitations" if len(lacked) > 5 else "")
            )
    todo += [
        f"Answer the question {md.one_line(c['id'])} raised: see Results."
        for c in rep.folder.cases
        if c["status"] == "QUESTION" and not results.asked(c, open_qs)
    ]
    say = dict(LEFTOVER_NOTES)
    todo += [f"{say[label].format(md.one_line(page))}: {md.cell(what)}" for label, page, what in rep.leftovers]
    severe = [k for _, (sig, _) in rep.triaged for k, _ in sig if signals.signal_severity(k) == "severe"]
    if severe:
        todo.append(
            f"Look into the {report_blocks.plural(len(severe), 'severe browser signal')} no bug explains (a 5xx, a failed "
            "request, an error body or a leak): see Risks and Outstanding Concerns in REPORT.md."
        )
    todo += [
        report_blocks.post_item(
            t["key"],
            rep.info[t["key"]].name,
            report_blocks.post_checks(t, rep.info[t["key"]], rep.folder.run_dir, rep.retest_of),
            rep.multi,
        )
        for t in _to_post(rep)
    ]
    return todo


def _to_post(rep: Report):
    """The tickets with a Jira comment to post."""
    return [t for t in rep.tickets if rep.info[t["key"]].name in rep.drafts]


def _heading(t):
    """A ticket's heading: its key, and its summary when it has one."""
    return md.one_line(t["key"]) + (f": {md.heading(t['summary'])}" if t.get("summary") else "")


def _status_line(rep: Report, t, whole):
    """One ticket's status line. whole: the ticket is the report's only one, so the line also says what holds for the
    whole folder."""
    i = rep.info[t["key"]]
    passed = sum(c["status"] == "PASS" for c in i.mine) + len(i.prior)
    total = len(i.mine) + len(i.prior)
    n = len(i.bugs)
    return report_blocks.dot_line(
        [
            results.VERDICT_ICON[i.v],
            "build " + (", ".join(i.builds) if rep.runs else "not run yet"),
            rep.folder.date if whole else "",
            f"{passed} of {report_blocks.plural(total, 'case')} passed"
            + (f" ({len(i.prior)} on an earlier build)" if i.prior else ""),
            report_blocks.plural(n, "bug") if n else "no bugs",
            f"retest of {rep.retest_of}" if rep.retest_of and whole else "",
            report_blocks.ran_as(rep.runs) if whole else "",
        ]
    )


def _plan_head(rep: Report, open_qs):
    """An analysis's or a plan's head: what it holds, each ticket's ACs and cases, and its open questions."""
    n_ac = sum(len(results.entries(t, "acs")) for t in rep.tickets)
    blocks = [
        report_blocks.dot_line(
            ["analysis", rep.folder.date, "not planned yet", report_blocks.plural(n_ac, "AC")]
            if rep.kind == "analysis"
            else ["plan", rep.folder.date, "not run yet", report_blocks.plural(len(rep.folder.cases), "case")]
        )
    ]
    if rep.multi:
        cases = lambda t: (
            "" if rep.kind == "analysis" else f", {report_blocks.plural(len(rep.info[t['key']].mine), 'case')}"
        )
        blocks.append(
            report_blocks.bullets(
                [f"- {_heading(t)} — {len(results.entries(t, 'acs'))} AC{cases(t)}" for t in rep.tickets]
            )
        )
    if open_qs:
        blocks += [
            "## Questions",
            report_blocks.bullets([f"- {report_blocks.question_text(q, bare=True)}" for q in open_qs]),
        ]
    return blocks


def _run_head(rep: Report):
    """A run's status line(s): the one ticket's with its reason, each ticket's verdict, or an exploration's runs."""
    if rep.single:
        return [_status_line(rep, rep.tickets[0], True), report_blocks.dot_line([rep.info[rep.folder.keys[0]].why])]
    build = "build " + (", ".join(_run_builds(rep.runs)) or "not run yet")
    if rep.multi:
        verdicts = [
            f"- {md.one_line(k)}: {results.VERDICT_ICON[rep.info[k].v]} — {md.one_line(rep.info[k].why)}"
            for k in rep.folder.keys
        ]
        head = [rep.kind, rep.folder.date, build, f"retest of {rep.retest_of}" if rep.retest_of else ""]
        return [report_blocks.dot_line([*head, report_blocks.ran_as(rep.runs)]), report_blocks.bullets(verdicts)]
    if not (rep.folder.plan or rep.runs):
        return []
    n = len(rep.folder.bugs)
    pages = "; ".join(f"{r.get('target') or name} {r.get('status') or '?'}" for name, r in rep.runs)
    bugs = report_blocks.plural(n, "bug") if n else "no bugs"
    return [report_blocks.dot_line([rep.kind, rep.folder.date, build, pages, bugs, report_blocks.ran_as(rep.runs)])]


def _head_blocks(rep: Report, open_qs):
    """The status line(s) under the handoff's title, then a plan's questions or a run's What to do."""
    if rep.kind in ("analysis", "plan"):
        return _plan_head(rep, open_qs)
    blocks = _run_head(rep) + report_blocks.changes_lines(rep.changed)
    if rep.folder.plan or rep.runs:
        todo = _todo(rep, open_qs)
        posts = [(t["key"], rep.run_abs / rep.info[t["key"]].name) for t in _to_post(rep)]
        blocks += [
            "## What to do",
            report_blocks.numbered(todo) if todo else "Nothing needs your action.",
            *([report_blocks.post_block(posts)] if posts else []),  # in an item, a block makes the list loose
        ]
    return blocks


def _bug_blocks(rep: Report):
    """Each ticket's status line and bugs with their filing commands, then the bugs no ticket owns."""
    blocks = []
    level = 3 if rep.multi else 2
    for t in rep.tickets:
        if rep.multi:
            blocks.append(f"## {_heading(t)}")
            blocks += [_status_line(rep, t, False)] if rep.with_status else []
        mine_bugs = [(b, o) for b, o in zip(rep.folder.bugs, rep.owners) if rep.single or (o and o[0] == t["key"])]
        elsewhere = [  # a bug of several tickets is listed once, under the first
            f"- {report_blocks.bug_name(b, rep.folder.run_dir)}: listed under {md.one_line(o[0])}."
            for b, o in zip(rep.folder.bugs, rep.owners)
            if rep.multi and t["key"] in o[1:]
        ]
        if mine_bugs or elsewhere:
            blocks.append(f"{'#' * level} Bugs")
            for b, o in mine_bugs:
                blocks += report_blocks.bug_entry(b, o, [t["key"]], level + 1, rep.folder)
            blocks += [report_blocks.bullets(elsewhere)] if elsewhere else []
        if rep.multi and (table := _history(rep, t["key"])):
            blocks += ["### History", table]
    if not rep.single:
        rest = [(b, o) for b, o in zip(rep.folder.bugs, rep.owners) if not (o and o[0] in rep.folder.keys)]
        if rest:
            blocks.append("## Other bugs" if rep.tickets else "## Bugs")
            for b, o in rest:
                blocks += report_blocks.bug_entry(b, o, rep.folder.keys, 3, rep.folder)
    return blocks


def _history(rep: Report, key):
    """A ticket's history table; '' when it holds this run's line alone (the status line says it)."""
    return report_blocks.history_table(rep.folder.run_dir, key, _history_stamp(rep.folder.run_dir, rep.runs))


def _history_blocks(rep: Report):
    """History: a single ticket's earlier runs, and drafts of earlier runs this run did not see."""
    blocks = []
    history = [_history(rep, rep.folder.keys[0])] if rep.single else []
    listed = {b["id"] for b in rep.folder.bugs}.union(*map(results.case_bugs, rep.folder.cases))
    # shortcut: a known bug (named by its memory hash) is matched to its earlier draft by title, as the card gives
    # it; read the draft path from memory if explorers start rewording titles
    seen_again = {
        " ".join(core.as_text(b.get("title")).split()) for b in rep.folder.bugs if b.get("hash") and not b.get("id")
    }
    orphans = sorted(
        (
            p
            for p in (rep.folder.run_dir / "bugs").glob("BUG-*.md")
            if re.fullmatch(r"BUG-\d+", p.stem)
            and p.stem not in listed
            and p.is_file()
            and " ".join(report_blocks.draft_title(p, "").split()) not in seen_again
        ),
        key=lambda p: int(p.stem[4:]),
    )
    if rep.runs and orphans:  # a draft whose run file a later one replaced: still shown, but no verdict counts it
        history += [
            "Earlier bugs this run did not see (no verdict counts them; file one if it still applies):",
            "\n".join(
                f"- {report_blocks.bug_link(p.stem, rep.folder.run_dir)} {md.one_line(report_blocks.draft_title(p, ''))}"
                for p in orphans
            ),
        ]
    if any(history):
        blocks += ["## History", *(x for x in history if x)]
    return blocks


def _handoff(rep: Report, issues):
    """The operator handoff (stdout only, never a file): the verdicts, the changes made in the app, What to do with the
    Jira commands, each bug's filing block, the history, what could not be read and the report's validation issues."""
    plan = rep.folder.plan
    title = _heading(rep.tickets[0]) if rep.single else md.heading(plan.get("title") or rep.folder.run_dir.name)
    blocks = [f"# QA handoff — {title}"]
    if not plan and not rep.runs:
        blocks.append("_Nothing recorded yet: no plan and no test run in this folder._")
    blocks += _head_blocks(rep, [q for q in rep.questions if not q["resolved"]])
    blocks += _bug_blocks(rep) + _history_blocks(rep)
    if rep.warnings:
        blocks += ["## Problems reading this folder", "\n".join(f"- {md.one_line(w)}" for w in rep.warnings)]
    if issues:
        blocks += ["## Report validation warnings", "\n".join(f"- {md.one_line(x)}" for x in issues)]
    return "\n\n".join(blocks) + "\n"


# ---------- gathering the folder once
def _folder(run_dir, cfg, cases, bugs, d, triaged, states):
    """The folder as the report's blocks read it: its plan, cases and bugs, and beside the run files each bug's state in
    memory, the saved Jira duplicate hits, and the audit of its draft and spec (from the report's own load and
    triage)."""
    dups = results.load_json(run_dir / ".data" / "jira-dups.json", [])
    return report_blocks.Folder(
        run_dir=run_dir,
        date=_run_date(run_dir, d["plan"]),
        plan=d["plan"],
        keys=[t["key"] for t in results.plan_tickets(d["plan"])],
        cases=cases,
        bugs=bugs,
        cfg=cfg,
        states=states,
        dups=dups if isinstance(dups, dict) else {},
        audit=audit.audit_bugs(run_dir, d, triaged) if bugs else {},
    )


def _fill_tickets(rep: Report, vmap, blocked):
    """Each ticket's results (rep.info) and, for one with a verdict, its Jira comment (rep.drafts)."""
    cases, runs, triaged = rep.folder.cases, rep.runs, rep.triaged
    for t in rep.tickets:
        key = t["key"]
        mine = [c for c in cases if c.get("ticket") == key]
        prior = [c for c in rep.prior_all if c.get("ticket") == key]
        ids = {c["id"] for c in mine}  # the builds of the runs that tested this ticket, not the whole folder's
        tested = [
            k for k, (_, r) in enumerate(runs) if any(str(x.get("id")) in ids for x in results.entries(r, "cases"))
        ]
        builds = (
            sorted({core.norm_build(runs[k][1].get("build")) for k in tested})
            or sorted({core.norm_build(r.get("build")) for _, r in runs})
            or sorted({core.norm_build(c.get("build")) for c in prior})
        )
        got: tuple[Verdict, str] = vmap.get(key) or ("NOT STARTED", "testing hasn't started yet")
        v, why = got
        rep.info[key] = i = report_blocks.TicketResult(
            mine=mine,
            prior=prior,
            builds=builds,
            bugs=[b for b, o in zip(rep.folder.bugs, rep.owners) if key in o],
            v=v,
            why=why,
            blocked=blocked.get(key, []),
            signals=[(triaged[k][0], s) for k in tested for s, _ in triaged[k][1][0]],  # its pages' unexplained signals
            name="jira-comment.txt" if rep.single else f"jira-comment-{key}.txt",
        )
        if v != "NOT STARTED" and _safe_key(key):
            rep.drafts[i.name] = report_jira.comment(t, i, rep.folder)


def _triage(run_dir, runs, cfg, baseline):
    """(each run file's triage, [(target, unexplained signals)], [(target, changes made in the app)]): each run file's
    signals triaged once, for the report, the audit and the handoff alike; `baseline`: signals.signal_baseline's."""
    hosts = core.allowed_hosts(cfg)
    tri = {name: signals.triage_signals(run_dir, name[len("run-") : -len(".json")], r, hosts) for name, r in runs}
    triaged = [
        (r.get("target") or name, signals.run_signals(run_dir, name, r, hosts, baseline, tri[name])) for name, r in runs
    ]
    changed = [(r.get("target") or name, signals.run_changes(run_dir, name, r, hosts, tri[name])) for name, r in runs]
    return tri, triaged, changed


def _gather(run_dir: Path, cfg: JsonObj, d: dict[str, Any]) -> Report:
    """The Report record of a folder `d` (results.load_run's read of it): its cases, bugs and verdicts merged once, each
    run file's signals triaged once and the memory DB opened read-only once."""
    plan, runs = d["plan"], d["runs"]
    kind = str(plan.get("kind") or (runs[0][1].get("mode") if runs else "") or "explore")
    tickets = results.plan_tickets(plan)
    keys = [t["key"] for t in tickets]
    cases, bugs = results.merged_cases(plan, runs, d["warnings"]), results.run_bugs(runs, d["warnings"])
    prior_all = results.prior_passed(plan, keys, cases)
    _warn_unknown_acs(tickets, cases, d)
    with_status = kind not in ("analysis", "plan")
    vmap = results.verdicts(plan, runs, cases, bugs, d["unread"]) if tickets and with_status else {}
    testing = results.testing_of(plan, runs, cases, d["unread"])  # as verdicts() reads them
    blocked = {k: results.blocked_reasons(k, cases, testing, jira=True) for k, (v, _) in vmap.items() if v == "BLOCKED"}
    owners = results.bug_owners(bugs, cases, keys)  # as the verdicts count them: a kept pass keeps its page's bugs
    cases = [c for c in cases if not c.get("prior")]  # from here on in prior_all, as a plan's prior_passed
    prior_all = [{**c, "id": str(c.get("id") or "?"), "status": "PASS", "prior": True} for c in prior_all]
    routes = sorted({core.norm_route(r.get("target")) for _, r in runs if str(r.get("target") or "").startswith("/")})
    states, shared, baseline = _db_report_context(routes)
    tri, triaged, changed = _triage(run_dir, runs, cfg, baseline)
    rep = Report(
        folder=_folder(run_dir, cfg, cases, bugs, d, tri, states),
        runs=runs,
        kind=kind,
        with_status=with_status,
        tickets=tickets,
        single=len(tickets) == 1,
        multi=len(tickets) > 1,
        info={},  # filled below: _fill_tickets
        drafts={},
        owners=owners,
        triaged=triaged,
        changed=changed,
        retest_of=" ".join(plan["retest_of"].split()) if isinstance(plan.get("retest_of"), str) else "",
        run_abs=run_dir.resolve(),
        warnings=d["warnings"],
        unread=list(d["unread"]),
        prior_all=prior_all,
        questions=_questions(plan, runs),
        leftovers=_leftovers(runs),
        shared=shared,
        releases=_releases(cfg, tickets),
        evidence=report_sections.build_evidence(run_dir, cases, bugs),
    )
    _fill_tickets(rep, vmap, blocked)
    return rep


def _title(rep: Report):
    plan, keys = rep.folder.plan, ", ".join(t["key"] for t in rep.tickets)
    if rep.single:
        return f"# QA Report — {_heading(rep.tickets[0])}"
    return f"# QA Report — {md.heading(plan.get('title') or keys or rep.folder.run_dir.name)}"


def render_markdown(rep: Report) -> str:
    """REPORT.md: the title, then every section that applies (report_sections.SECTIONS) in its canonical order, numbered
    1.. without a gap."""
    blocks = [_title(rep)]
    shown = [(title, body) for title, build in report_sections.SECTIONS if (body := build(rep))]
    for n, (title, body) in enumerate(shown, 1):
        blocks += [f"## {n}. {title}", *body]
    return "\n\n".join(blocks) + "\n"


# ---------- report validation: what can be checked by a program before REPORT.md and the comments are handed over
SECTION_RE = re.compile(r"(?m)^## (\d+)\. (.+)$")
# the template's own placeholders, left unfilled (a ticket's [BLOCKING] tag and the like are text, not these)
PLACEHOLDER_RE = re.compile(
    r"\[(?:Ticket ID|Ticket Title|Scenario|Count|Expected Result|Actual Result|Placeholder|TBD|TODO)[^\]\n]*\]"
    r"|(?:<|&lt;)(?:JIRA-KEY|PROJ|TICKET-ID|KEY)>"
)
COMMAND_RE = re.compile(r"(?:^|[\s`(])(acli\s+jira\b|qa-mem\s+[a-z][\w-]+)", re.M)
CELL_SPLIT_RE = re.compile(r"(?<!\\)\|")


def _sections(text):
    """{title: body} of REPORT.md's numbered sections, and the problems with their numbering and order."""
    heads = list(SECTION_RE.finditer(text))
    body = {
        m.group(2): text[m.end() : heads[k + 1].start() if k + 1 < len(heads) else len(text)]
        for k, m in enumerate(heads)
    }
    issues = [
        f"section {m.group(1)} ({m.group(2)}) is numbered out of sequence"
        for k, m in enumerate(heads, 1)
        if m.group(1) != str(k)
    ]
    order = [t for t, _ in report_sections.SECTIONS]
    titles = [m.group(2) for m in heads]
    if [t for t in order if t in titles] != titles:
        issues.append("REPORT.md's sections are not in the canonical order")
    issues += [f"the mandatory section {t} is missing" for t in report_sections.MANDATORY if t not in body]
    return body, issues


def _rows(body, head):
    """The cells of each row of the table in `body` whose header row starts with `head`."""
    lines, out, on = body.splitlines(), [], False
    for ln in lines:
        if ln.startswith(f"| {head} |"):
            on = True
        elif on and ln.startswith("|---"):
            continue
        elif on and ln.startswith("| "):
            out.append([c.strip() for c in CELL_SPLIT_RE.split(ln)[1:-1]])
        elif on:
            break
    return out


def _check_results(body):
    rows = _rows(body, "ID")
    ids = [r[0] for r in rows]
    issues = [f"case {x} is listed twice in Results" for x in sorted({x for x in ids if ids.count(x) > 1})]
    said = {r[0]: r[1] for r in _rows(body, "Status")}
    shown = [r[5] for r in rows if len(r) == len(report_sections.RESULTS_HEAD)]
    if len(shown) != len(rows):
        issues.append("a Results row does not have its 7 columns")
    want = {k: str(v) for k, v in report_sections.summary_rows(shown)}
    if said != want:
        issues.append(f"Results Summary ({said}) does not match the Results table ({want})")
    return issues


def _check_evidence(rep: Report, text, body, items):
    issues, by_ref = [], {x.ref: x for x in items}
    for ref in sorted(set(re.findall(r"\[(E-\d{3})\]\(", text))):
        x = by_ref.get(ref)
        if x is None:
            issues.append(f"{ref} is cited but is no evidence file of this folder")
        elif f"| {ref} |" not in body:
            issues.append(f"{ref} is cited but missing from Supporting Evidence")
        elif not report_blocks.has_image(Path(rep.folder.run_dir) / x.rel):
            issues.append(f"{ref} ({x.rel}) is missing or empty")
    return issues


def _check_acs(rep: Report, body):
    issues = []
    for t in rep.tickets:
        for ac in results.entries(t, "acs"):
            if aid := results.ac_id(ac):
                label = report_sections.fmt_ac_id(aid, t["key"] if rep.multi else "")
                if f"| {label} |" not in body:
                    issues.append(f"{t['key']} {aid} is missing from Acceptance Criteria Traceability")
    return issues


def _check_text(text, drafts):
    """Each file's unfilled placeholders and, in REPORT.md, commands (each named once), and any secret-shaped value."""
    found = lambda pattern, body, g=0: list(dict.fromkeys(m.group(g) for m in pattern.finditer(body)))
    issues = [f"REPORT.md holds a command ({x} …): commands belong in the handoff" for x in found(COMMAND_RE, text, 1)]
    for name, body in [("REPORT.md", text), *drafts.items()]:
        issues += [f"{name} holds an unfilled placeholder: {x}" for x in found(PLACEHOLDER_RE, body)]
        if scrub.redact(body) != body:
            issues.append(f"{name} holds a secret-shaped value the scrubber would redact")
    return issues


def _check_parity(rep: Report, text, drafts):
    """Each Jira comment's QA Status and passed/total are REPORT.md's for its ticket."""
    issues = []
    for t in rep.tickets:
        name = rep.info[t["key"]].name
        m = re.match(r"\*\*QA Status:\*\* (.+?) \((\d+)/(\d+)\)", drafts.get(name, ""))
        if name not in drafts:
            continue
        outcome = report_sections.ticket_outcome(rep, t)[0]
        passed, total = report_sections._counts(rep, t["key"])
        if m is None or (m.group(1), int(m.group(2)), int(m.group(3))) != (outcome, passed, total):
            issues.append(
                f"{name} says {m.group(0) if m else 'no QA Status'}; REPORT.md says {outcome} ({passed}/{total})"
            )
        elif f"**{outcome}** ({passed}/{total} test cases passed)" not in text:
            issues.append(f"REPORT.md does not state {t['key']}'s outcome {outcome} ({passed}/{total})")
        elif rep.single and f"| Outcome | {outcome} |" not in text:
            issues.append(f"REPORT.md's Overview Outcome is not {outcome}, as {name} says")
    return issues


def _check_outcome(rep: Report, text, statuses):
    """An open blocking question or an inconclusive, blocked or unexecuted case never yields Passed or Close; the
    Overview and the Conclusion agree."""
    over = re.search(r"(?m)^\| Outcome \| (.+?) \|$", text)
    concl = re.search(r"(?m)^- \*\*Overall Outcome:\*\* (.+)$", text)
    disp = re.search(r"(?m)^- \*\*Recommended Disposition:\*\* (.+)$", text)
    outcome, disposition = (over.group(1) if over else ""), (disp.group(1) if disp else "")
    issues = (
        []
        if over and concl and concl.group(1) == outcome
        else ["the Overview and the Conclusion give different outcomes"]
    )
    blocking = any(report_sections.blocking_questions(t, rep.folder) for t in rep.tickets)
    unsure = {"INCONCLUSIVE", "BLOCKED", "NOT EXECUTED"} & set(statuses)
    if (blocking or unsure) and (outcome == "Passed" or disposition == "Close"):
        why = "an open blocking question" if blocking else f"a case {sorted(unsure)[0]}"
        issues.append(f"the outcome is {outcome} ({disposition}) despite {why}")
    return issues


def _check_findings(body):
    issues = []
    for block in re.split(r"(?m)^### ", body)[1:]:
        fid = block.split(" ", 1)[0]
        cls = re.search(r"\*\*Classification:\*\* (\w+)", block)
        conf = re.search(r"\*\*Confidence:\*\* (\w+)", block)
        root = re.search(r"\*\*Root Cause:\*\* (.+)", block)
        if cls and conf and cls.group(1) == "Suspected" and conf.group(1) == "High":
            issues.append(f"{fid} is suspected but rated High confidence")
        if not root or not re.match(
            r"(Undetermined|Suspected|Confirmed|" + "|".join(report_sections.ROOT_CAUSE_WORDS) + ")",
            root.group(1),
            re.I,
        ):
            issues.append(f"{fid}'s root cause is stated as fact without source evidence")
    return issues


def validate_report_artifacts(
    rep: Report, report_md: str, drafts: Mapping[str, str], evidence_items: Sequence[report_sections.EvidenceItem]
) -> list[str]:
    """The report validation rules a program can check, before REPORT.md and the Jira comments are handed over; [] when
    all hold: section numbering and order, unique case ids, Results Summary against the Results table, every cited
    E-nnn in Supporting Evidence and on disk (non-empty), every AC traced, no unfilled placeholder, no command and no
    secret, each comment's QA Status and passed/total equal to REPORT.md's, no Passed or Close over an open blocking
    question or an unsure case, suspected findings never High confidence nor a root cause stated as fact, and the
    changes made in the app documented. references/ticket-stages.md lists the checks a reader makes on top."""
    body, issues = _sections(report_md)
    statuses = [r[5] for r in _rows(body.get("Results", ""), "ID") if len(r) > 5]
    issues += _check_results(body.get("Results", ""))
    issues += _check_evidence(rep, report_md, body.get("Supporting Evidence", ""), evidence_items)
    issues += _check_acs(rep, body.get("Acceptance Criteria Traceability", ""))
    issues += _check_text(report_md, dict(drafts))
    issues += _check_parity(rep, report_md, drafts)
    issues += _check_outcome(rep, report_md, statuses)
    issues += _check_findings(body.get("Findings", ""))
    issues += results.impact_warnings(rep.folder.plan)  # plan.json's impact_map: a gap the reader must see
    changed = any(c and (c["said"] or c["calls"] or c["unread"] or c["unapproved"]) for _, c in rep.changed)
    if (changed or rep.leftovers) and "Test Data and Environment Changes" not in body:
        issues.append("the runs changed app data or left test data, but Test Data and Environment Changes is missing")
    return issues


def render_report_bundle(
    run_dir: str | Path, cfg: JsonObj | None = None, loaded: dict[str, Any] | None = None
) -> tuple[str, dict[str, str], str]:
    """(REPORT.md text, {Jira comment file name: text}, the handoff text) from one read of the folder: one
    results.load_run (none when the caller passes `loaded`), one triage of each run file's signals and at most one
    read-only open of the memory DB. Each ticket with a verdict gets one Jira comment, Markdown for Jira Cloud's paste:
    jira-comment.txt, or jira-comment-<KEY>.txt beside other tickets."""
    run_dir = Path(run_dir)
    d = results.load_run(run_dir) if loaded is None else loaded
    rep = _gather(run_dir, core.config() if cfg is None else cfg, d)
    text = render_markdown(rep)
    issues = validate_report_artifacts(rep, text, rep.drafts, rep.evidence)
    return text, rep.drafts, _handoff(rep, issues)


def render_report_parts(
    run_dir: str | Path, cfg: JsonObj | None = None, loaded: dict[str, Any] | None = None
) -> tuple[str, dict[str, str]]:
    """(REPORT.md text, {Jira comment file name: text}): render_report_bundle without the handoff."""
    text, drafts, _ = render_report_bundle(run_dir, cfg, loaded)
    return text, drafts


def render_report(run_dir: str | Path) -> str:
    return render_report_bundle(run_dir)[0]


def render_handoff(run_dir: str | Path, cfg: JsonObj | None = None, loaded: dict[str, Any] | None = None) -> str:
    """The operator handoff of a folder (what `qa-mem report --handoff` prints), rendered without writing anything."""
    return render_report_bundle(run_dir, cfg, loaded)[2]


def run_summary(run_dir: str | Path, loaded: dict[str, Any] | None = None) -> tuple[str, str, str, int, str]:
    """(date, kind, verdict text, bug count, label) for the qa-out/README.md index: the label is `KEY — summary` for a
    one-ticket plan (a ticket's folder), else the folder's name. `loaded`: results.load_run's read of it, when the
    caller has one."""
    from .inbox import unread_plan_key  # below report in the module map: imported where used

    d = results.load_run(run_dir) if loaded is None else loaded
    plan, runs = d["plan"], d["runs"]
    kind = str(plan.get("kind") or (runs[0][1].get("mode") if runs else "") or "explore")
    cases, bugs = results.merged_cases(plan, runs), results.run_bugs(runs)
    tickets = results.plan_tickets(plan)
    if kind == "analysis":
        verdicts = f"analysis only ({report_blocks.plural(sum(len(results.entries(t, 'acs')) for t in tickets), 'AC')})"
    elif kind == "plan":
        verdicts = f"plan only ({len(cases)} cases)"
    elif tickets:
        vmap = results.verdicts(plan, runs, cases, bugs, d["unread"])
        verdicts = ", ".join(f"{t['key']} {results.VERDICT_ICON[vmap[t['key']][0]]}" for t in tickets)
    elif lost := unread_plan_key(Path(run_dir), d):  # its plan.json can't be read: BLOCKED, as the inbox says
        verdicts = f"{lost} {results.VERDICT_ICON['BLOCKED']}"
    else:
        verdicts = ", ".join(str(r.get("status") or "?") for _, r in runs) or "not run yet"
    t = tickets[0] if len(tickets) == 1 else {}
    label = " — ".join(str(x) for x in (t.get("key"), t.get("summary")) if x) or Path(run_dir).name
    return _run_date(run_dir, plan), kind, verdicts, len(bugs), label


def render_index(qa_out, loaded=None):
    """qa-out/README.md: every ticket's and plan's folder with a REPORT.md or a plan, newest first (an explore folder an
    older version left in qa-out is not listed; a folder that can't be read is, as unreadable). `loaded`: {folder:
    results.load_run's read of it} the caller has already (write_report's own folder)."""
    qa_out = Path(qa_out)
    runs = [
        p
        for p in qa_out.iterdir()
        if p.is_dir()
        and not p.is_symlink()
        and p.name not in core.RUN_ROOTS_ONLY  # explore runs and code maps: no ticket or plan
        and ((p / "REPORT.md").exists() or (p / ".data" / "plan.json").exists())
    ]
    when = lambda p: max(
        (results.mtime(x) for x in (p, p / "REPORT.md", p / ".data" / "plan.json") if x.exists()), default=0.0
    )
    rows = []
    for p in runs:
        n: int | str  # the bug count, or "?" for a folder that can't be read
        try:
            date, kind, verdicts, n, label = run_summary(p, (loaded or {}).get(p.resolve()))
            ts = when(p)
        except Exception as e:  # one odd folder must not break the index  # noqa: BLE001 - the error is shown, not swallowed
            m = re.match(r"\d{4}-\d{2}-\d{2}", p.name)
            date, kind, verdicts, n, ts = (m.group(0) if m else ""), "?", f"unreadable ({type(e).__name__})", "?", 0.0
            label = p.name
        if kind in ("explore", "map", "locators"):  # an exploration's (an older version's): in qa-out/runs now
            continue
        name = md.one_line(label).replace("[", "\\[").replace("]", "\\]")
        rows.append(
            ((date, ts), md.row(date, md.Raw(f"[{name}]({quote(p.name, safe='+')}/REPORT.md)"), kind, verdicts, n))
        )
    rows.sort(key=lambda x: x[0], reverse=True)
    return (
        "\n".join(
            [
                "# QA runs",
                "Newest first. Open a run's REPORT.md for test cases, bugs and questions.",
                "",
                md.row("Date", "Run", "Kind", "Verdict", "Bugs"),
                "|---|---|---|---|---|",
            ]
            + [r for _, r in rows]
        )
        + "\n"
    )


def _scrub_run(run_dir):
    """Scrub the run's text files (drafts, specs, network evidence, signal logs) now: the filing commands link them, and
    the hooks' scrub pass may not have reached them yet (it stops after a few seconds)."""
    for pattern in ("bugs/*.md", "repro/*", "evidence/*.txt", "evidence/*.json", ".data/*.log"):
        for f in Path(run_dir).glob(pattern):
            if f.is_file() and not f.is_symlink():
                try:
                    scrub.scrub_file(f)
                except (OSError, ValueError, RecursionError):
                    pass  # a file it can't read or parse stays as it is; the hook's pass will try again


def _write_history(run_dir, d):
    """.data/history.jsonl of a ticket run (d: results.load_run's read of it): one line per ticket verdict, date (of the
    newest run file) and build. A report is rendered several times per run (each page's stop, the skill): a line for
    the same date, build and ticket replaces that ticket's last line, another date or build adds one. Best effort:
    never fails the report."""
    f = run_dir / ".data" / "history.jsonl"
    try:
        plan, runs = d["plan"], d["runs"]
        if (
            str(plan.get("kind") or "") != "ticket"
            or not (runs or d["unread"])
            or f.parent.is_symlink()
            or f.is_symlink()
        ):
            return  # nothing ran yet, or a link: never written through
        cases, bugs = results.merged_cases(plan, runs), results.run_bugs(runs)
        vmap = results.verdicts(plan, runs, cases, bugs, d["unread"])
        date, build = _history_stamp(run_dir, runs)
        lines = f.read_text(encoding="utf-8").splitlines() if f.exists() else []

        def parsed(line):
            try:
                v = json.loads(line)
            except ValueError:
                return {}  # a line it can't read stays as it is
            return v if isinstance(v, dict) else {}

        for t in results.plan_tickets(plan):
            mine = [c for c in cases if c.get("ticket") == t["key"] and not c.get("prior")]  # as verdict() counts
            n = {s: sum(c["status"] == s for c in mine) for s in ("PASS", "FAIL")}
            entry = {
                "date": date,
                "build": build,
                "ticket": t["key"],
                "verdict": vmap[t["key"]][0],
                "cases": {"pass": n["PASS"], "fail": n["FAIL"], "other": len(mine) - n["PASS"] - n["FAIL"]},
                "bugs": len(results.ticket_bugs(t["key"], cases, bugs, list(vmap))),
            }
            last = next((i for i in reversed(range(len(lines))) if parsed(lines[i]).get("ticket") == t["key"]), -1)
            prev = parsed(lines[last]) if last >= 0 else {}
            if (prev.get("date"), prev.get("build")) == (date, build):
                lines[last] = json.dumps(entry, ensure_ascii=False)
            else:
                lines.append(json.dumps(entry, ensure_ascii=False))
        core.write(f, "".join(x + "\n" for x in lines))
    except Exception as e:  # noqa: BLE001 - the history is a side record: REPORT.md and the index must still be written
        _error_notice(run_dir, "history_error", e)


def _error_notice(run_dir, kind, e):
    """A notice in the plugin log: what of the report failed (its run, the error), which the reader may never see."""
    from . import plugin_log

    plugin_log.notice(run_dir, kind, {"run": run_dir.name, "error_type": type(e).__name__, "detail": str(e)})


def _render_or_notice(run_dir, loaded):
    """render_report_bundle's three texts; on a crash, a REPORT.md and a handoff that say what went wrong, and no Jira
    comment (no verdict stands behind one)."""
    try:
        return render_report_bundle(run_dir, loaded=loaded)
    except Exception as e:  # never fail: say what went wrong in the report itself  # noqa: BLE001 - the error is shown, not swallowed
        _error_notice(run_dir, "report_error", e)
        said = (
            f"_Could not render this report: {type(e).__name__}: {md.one_line(core.short(e, 200))}. Check the files in "
            ".data/. Jira comment drafts from an earlier render were removed: no verdict stands behind them._\n"
        )
        return (
            f"# QA report: {md.one_line(run_dir.name)}\n\n{said}",
            {},
            f"# QA handoff — {md.one_line(run_dir.name)}\n\n{said}",
        )


def write_report_with_handoff(run_dir: str | Path, index: bool = True) -> tuple[Path, str]:
    """(<run>/REPORT.md, the handoff text): write_report, and the handoff it rendered in the same pass (never written to
    a file). Validation issues go in the handoff and in the plugin log (`report_validation`)."""
    run_dir = Path(run_dir).resolve()
    if not run_dir.is_dir() or not core.is_run_dir(run_dir):
        raise core.BadInput(f"report: not a run folder (qa-out/<run>/ or qa-out/runs/<run>/): {run_dir}")
    from . import ops  # ops imports this module inside its functions too

    live = ops.run_of(core.qa_out_of(run_dir))  # this folder's page whose explorer still runs: it will write again
    live = live[2] if live and live[1].resolve() == run_dir else None
    for p in sorted((run_dir / ".data").glob("prior-*.json")):  # an explorer that crashed never reached the stop hook
        slug = p.name[len("prior-") : -len(".json")]
        try:
            results.carry_prior(run_dir, slug, keep=slug == live)
        except OSError:
            pass  # the copy stays: the next report or dispatch merges it
    _scrub_run(run_dir)
    # Two reports at once (two sessions, or report + hook): without the lock the later index write could be one
    # rendered before the other run's REPORT.md existed, and that run would vanish from the index; and two renders
    # must not both read the old history file. The history line goes first: the handoff's History shows this run too.
    fd = os.open(run_dir.parent, os.O_RDONLY)  # the runs' folder itself (qa-out, qa-out/runs): no lock file left
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        try:
            loaded = results.load_run(run_dir)
        except Exception:  # noqa: BLE001 - the render below names it in the report itself
            loaded = None
        if loaded is not None:
            _write_history(run_dir, loaded)
        text, drafts, handoff = _render_or_notice(run_dir, loaded)
        if "\n## Report validation warnings\n" in handoff:
            issues = handoff.split("\n## Report validation warnings\n", 1)[1].strip().splitlines()
            from . import plugin_log

            plugin_log.notice(
                run_dir, "report_validation", {"run": run_dir.name, "issues": len(issues), "detail": "; ".join(issues)}
            )
        core.write(run_dir / "REPORT.md", text)
        # Jira comments: written with the report; one no longer due is removed. A failed render removes them all: an
        # earlier pass would stay postable after the run turned FAIL. A .md twin is from before the plain-text comment.
        for name, body in drafts.items():
            core.write(run_dir / name, body)
        for old in [*run_dir.glob("jira-comment*.md"), *run_dir.glob("jira-comment*.txt")]:
            if old.name not in drafts and (old.is_symlink() or old.is_file()):
                old.unlink(missing_ok=True)
        if index and run_dir.parent.name == "qa-out":  # the index of tickets and plans; an explore run has none
            core.write(run_dir.parent / "README.md", render_index(run_dir.parent, {run_dir: loaded}))
    finally:
        os.close(fd)
    return run_dir / "REPORT.md", handoff


def write_report(run_dir: str | Path, index: bool = True) -> Path:
    """<run>/REPORT.md and its Jira comments, the run's history line and, for a folder in qa-out with `index`, the
    qa-out/README.md index. The folder is read once (results.load_run) and each run file's signals triaged once, for
    the history, the render and the audit alike."""
    return write_report_with_handoff(run_dir, index)[0]
