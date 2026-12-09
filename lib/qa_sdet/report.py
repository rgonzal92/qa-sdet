"""REPORT.md (one stakeholder report per run folder), its operator handoff and the run index. `render_report_bundle`
reads the folder once and gives REPORT.md (the sections `report_sections` builds that have something to say, in their
canonical order), the Jira comments and the handoff (`qa-mem report --handoff`, teardown: the filing commands and what
to do), after `validate_report_artifacts` has checked REPORT.md against the comments and the folder."""

from __future__ import annotations

import json
import re
from datetime import datetime
from pathlib import Path
from urllib.parse import quote, unquote

from . import (
    approvals,
    audit,
    bug_draft,
    bug_memory,
    core,
    jira_dups,
    md,
    plan_file,
    plan_lint,
    report_blocks,
    report_jira,
    report_sections,
    results,
    run_folder,
    safety_rules,
    scrub,
    signals,
    workspace,
)

TYPE_CHECKING = False  # mypy reads it as True (pyproject always_true): typing stays out of the import path
if TYPE_CHECKING:  # NOSONAR
    from collections.abc import Mapping, Sequence
    from typing import Any

    from .contracts import JsonObj, Known

Report = report_sections.Report  # the record the sections and the handoff read: it lives with the sections
# the notes an explorer writes on test data still in the app (run-setup.md, step 9), and the handoff's line for each
LEFTOVER_NOTES = (
    ("Left in the app:", "Delete the test data left in the app on {}"),  # step 9 couldn't delete them
    # found live: records of runs a week old were still in the shared QA app, and nothing listed them
    ("Old test data in the app:", "Delete the old test data still in the app, seen on {} (an earlier run's)"),
)


def _newest_run_file(run_dir):
    return max((results.mtime(f) for f in run_folder.run_files(run_dir)), default=0.0)


def _run_date(run_dir, plan):
    """A folder's date: from its name (a dated run folder), else the local day its newest run file was written (a
    ticket's folder, qa-out/tickets/<KEY>-<slug>/, holds every re-run), else the plan's `created`."""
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
    """(date, build) of this run's line in its history file: the local day its newest run file was written, and its
    runs' builds."""
    date = datetime.fromtimestamp(_newest_run_file(run_dir)).strftime("%Y-%m-%d")  # noqa: DTZ006 - local, as _run_date
    return date, ", ".join(_run_builds(runs)) or core.UNKNOWN


def _db_report_context():
    """(bug states, signal baseline) from the memory DB, opened read-only once: each bug's state (bug_memory.states) and the
    signals seen before (signals.signal_baseline); ({}, {}) without a DB (the report renders without it)."""
    import sqlite3

    try:
        con = core.connect_ro()
        if con is None:
            return {}, {}
        try:
            try:
                states = bug_memory.states(con)
            except sqlite3.Error:  # each read stands alone: an odd bugs table still leaves the baseline
                states = {}
            return states, signals.signal_baseline(con)
        finally:
            con.close()
    except sqlite3.Error:
        return {}, {}


# a Jira comment file as a render names it: JIRA.md and JIRA-<KEY>.md;
# a key in upper case (one the plan spells another way is its own ticket's: write_report), so the user's own
# JIRA-draft-2.md is none, and previously generated jira-comment*.txt files are left alone
_COMMENT_FILE_RE = re.compile(rf"JIRA(-{workspace.KEY_RE.pattern})?\.md", re.ASCII)
# a leftover note that names nothing, a closed list: `none`, `nothing`, `n/a`, alone or before punctuation and a remark
# that names no test record (`none. Browser closed.`); `nothing left behind`, `no old records seen`, alone; `-`. Any
# other wording names something (`none of the zones went: qa-sdet-9 is left`, `nothing left behind, except zone 9`)
_NOTHING_RE = re.compile(
    r"(?:none|nothing|n/a)\s*(?:[.;,(](?!.*qa-sdet).*)?"
    r"|(?:none|nothing|no (?:old |test |leftover )*(?:records?|data|items?|rows?|entries))"
    r"(?: (?:was |were |is |are )?(?:left(?: behind)?|remain(?:s|ing)?|seen|found|created))*\s*\.?|-",
    re.S,
)


def _leftovers(runs):
    """[(note label, page, what)] of each `Left in the app:` and `Old test data in the app:` line in the runs' notes
    that names something (_NOTHING_RE: found by the code audit, `nothing left behind` became a Delete to-do)."""
    return [
        (label, str(r.get("target") or name), m.group(1).strip())
        for label, _ in LEFTOVER_NOTES
        for name, r in runs
        for m in re.finditer(rf"{label}[ \t]*([^\n]+)", core.as_text(r.get("notes")))
        if not _NOTHING_RE.fullmatch(m.group(1).strip().lower())
    ]


# ---------- the handoff: what the operator does next, printed by `qa-mem report --handoff` and teardown
def _todo(rep: Report, open_qs):
    """What to do, in order: a change a run made unapproved, each bug, each open question, calls that can have made such
    a change, setup a run lacked, each test blocked on an approval nobody asked for, what the user declined, test data
    left in the app, severe signals, then the Jira comments to post; the questions and caveats as results decided
    them."""
    unapproved = [(target, c) for target, c in rep.changed if c and c["unapproved"]]
    todo = [
        report_blocks.unapproved_todo(target, c) for target, c in unapproved if c["unapproved_said"]
    ]  # its own account
    todo += [
        todo
        for b in sorted(rep.folder.bugs, key=lambda b: results.first_word(b.get("classification")) != "confirmed")
        if (todo := report_blocks.bug_todo(b, rep.folder))
    ]  # a draft filed from this folder and seen by no other run needs nothing more
    todo += [f"Answer: {report_blocks.question_text(q)}" for q in open_qs]
    # a call is no proof of a change (a POST may only read): after the bugs and the questions
    todo += [report_blocks.unapproved_todo(target, c) for target, c in unapproved if not c["unapproved_said"]]
    for (name, r), (_, c) in zip(
        rep.runs, rep.changed, strict=True
    ):  # an explorer builds no setup: the user approves it, or makes it
        lacked = [text for cat, text in results.not_tested(r) if cat == "needs_setup"] if c else []
        if lacked:
            todo.append(
                f"Approve or set up what the run on {md.one_line(r.get('target') or name)} lacked, then run it again "
                f"(`--may-change '<what>'`): {md.one_line('; '.join(lacked[:5]))}"
                + (f"; +{len(lacked) - 5} more under Not checked in REPORT.md" if len(lacked) > 5 else "")
            )
    todo += report_blocks.approval_todos(rep.folder.cases)  # asked about after the last teardown (run-setup.md)
    todo += report_blocks.declined_todos(rep.folder.plan)
    todo += [
        f"Answer the question {md.one_line(cid)} raised: see Questions in REPORT.md."
        for cid in report_sections.reason_ids(rep, "unexplained question")
    ]
    say = dict(LEFTOVER_NOTES)
    todo += [f"{say[label].format(md.one_line(page))}: {md.cell(what)}" for label, page, what in rep.leftovers]
    if severe := report_sections.reason_ids(rep, "severe signal"):
        todo.append(
            f"Look into the {report_blocks.plural(len(severe), 'severe browser signal')} no bug explains (a 5xx, a failed "
            "request, an error body or a leak): see Browser errors under Not checked in REPORT.md."
        )
    posted = {c["id"] for t in _to_post(rep) for c in rep.info[t["key"]].mine}  # a comment's checks name its own
    todo += [
        f"Capture the evidence image of {md.one_line(cid)}, or say why there is none."
        for cid in report_sections.reason_ids(rep, "no evidence")
        if cid not in posted
    ]
    todo += [
        report_blocks.post_item(
            t["key"], rep.info[t["key"]].name, report_blocks.post_checks(t, rep.info[t["key"]]), rep.multi
        )
        for t in _to_post(rep)
    ]
    return todo


def _to_post(rep: Report):
    """The tickets with a Jira comment to post: none before a run (a plan-stage comment is optional, _plan_post)."""
    return [] if report_sections.unrun(rep) else [t for t in rep.tickets if rep.info[t["key"]].name in rep.drafts]


def _plan_post(rep: Report):
    """Before a run: the plan-stage Jira comments, optional to post (they give no verdict), and their commands."""
    unrun = report_sections.unrun(rep)
    keys = [t["key"] for t in rep.tickets if unrun and rep.info[t["key"]].name in rep.drafts]
    if not keys:
        return []
    names = [rep.info[k].name for k in keys]
    one = len(names) == 1
    return [
        f"Optional: the test plan's Jira comment{'' if one else 's'}, {', '.join(f'[{n}]({n})' for n in names)}, "
        f"{'says' if one else 'say'} what the plan covers and what to answer before testing, with no verdict. To post "
        f"{'it' if one else 'them'}, run the block below.",
        report_blocks.post_block([(k, rep.run_abs / n) for k, n in zip(keys, names, strict=True)]),
    ]


def _heading(t):
    """A ticket's heading: its key, and its summary when it has one."""
    return md.one_line(t["key"]) + (f": {md.heading(t['summary'])}" if t.get("summary") else "")


def _status_line(rep: Report, t, whole):
    """One ticket's status line. whole: the ticket is the report's only one, so the line also says what holds for the
    whole folder."""
    i = rep.info[t["key"]]
    passed, total, n = i.verdict.passed, i.verdict.total, len(i.bugs)
    return report_blocks.dot_line(
        [
            results.VERDICT_ICON[i.verdict.v],
            "build " + (", ".join(i.verdict.builds) if rep.runs else "not run yet"),
            rep.folder.date if whole else "",
            report_blocks.passed_said(passed, total) + (f" ({len(i.prior)} on an earlier build)" if i.prior else ""),
            report_blocks.plural(n, "bug") if n else "no bugs",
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
    if rep.kind == "plan":
        blocks += report_blocks.approval_plan_lines(rep.folder.plan)
    return blocks


def _run_head(rep: Report):
    """A run's status line(s): the one ticket's with its reason, each ticket's verdict, or an exploration's runs."""
    if rep.single:
        return [
            _status_line(rep, rep.tickets[0], True),
            report_blocks.dot_line([rep.info[rep.folder.keys[0]].verdict.why]),
        ]
    build = "build " + (", ".join(_run_builds(rep.runs)) or "not run yet")
    if rep.multi:
        verdicts = [
            f"- {md.one_line(k)}: {results.VERDICT_ICON[rep.info[k].verdict.v]} — {md.one_line(rep.info[k].verdict.why)}"
            for k in rep.folder.keys
        ]
        head = [rep.kind, rep.folder.date, build]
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
        return _plan_head(rep, open_qs) + _plan_post(rep)
    blocks = _run_head(rep) + report_blocks.changes_lines(rep.changed)
    rules = safety_rules.read(rep.folder.run_dir)
    may = approvals.for_cases(
        rep.folder.plan, None, rules=rules
    ).may_change  # plan-wide: the handoff reports the whole folder
    if may and rep.runs and not any(c and c["allowed"] for _, c in rep.changed):  # no brief says what was approved
        blocks.append(f"**Approved data changes** for this test: {md.one_line('; '.join(may))}.")
    if scope := report_blocks.approved_scope_line(rep.folder.plan, rules=rules):
        blocks.append(scope)
    if rep.folder.plan or rep.runs:
        todo = _todo(rep, open_qs)
        posts = [(t["key"], rep.run_abs / rep.info[t["key"]].name) for t in _to_post(rep)]
        blocks += [
            "## What to do",
            report_blocks.numbered(todo) if todo else "Nothing needs your action.",
            *([report_blocks.post_block(posts)] if posts else []),  # in an item, a block makes the list loose
            *_plan_post(rep),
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
        mine_bugs = [
            (b, o) for b, o in zip(rep.folder.bugs, rep.owners, strict=True) if rep.single or (o and o[0] == t["key"])
        ]
        elsewhere = [  # a bug of several tickets is listed once, under the first
            f"- {report_blocks.bug_name(b, rep.folder.run_dir)}: listed under {md.one_line(o[0])}."
            for b, o in zip(rep.folder.bugs, rep.owners, strict=True)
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
        rest = [(b, o) for b, o in zip(rep.folder.bugs, rep.owners, strict=True) if not (o and o[0] in rep.folder.keys)]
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
        " ".join(core.as_text(b.get("title")).split())
        for b in rep.folder.bugs
        if core.given_hash(b.get("hash")) and not b.get("id")
    }
    orphans = sorted(
        (
            p
            for p in (rep.folder.run_dir / "bugs").glob("BUG-*.md")
            if re.fullmatch(r"BUG-\d+", p.stem)
            and p.stem not in listed
            and p.is_file()
            and bug_draft.read(p).title not in seen_again
        ),
        key=lambda p: int(p.stem[4:]),
    )
    if rep.runs and orphans:  # a draft whose run file a later one replaced: still shown, but no verdict counts it
        # a run that did not finish may have drafted one and never listed it: to judge, not an earlier run's (#225)
        unfinished = any(r.get("status") not in run_folder.CLOSED for _, r in rep.runs)
        history += [
            "Bug drafts a run that did not finish never listed (no verdict counts them; judge each when it is re-run):"
            if unfinished
            else "Earlier bugs this run did not see (no verdict counts them; file one if it still applies):",
            "\n".join(
                f"- {report_blocks.bug_link(p.stem, rep.folder.run_dir)} {md.one_line(bug_draft.read(p).title)}"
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
    blocks += _head_blocks(rep, [x.question for x in rep.questions if x.question and not x.question["resolved"]])
    blocks += _bug_blocks(rep) + _history_blocks(rep)
    if rep.warnings:
        blocks += ["## Problems reading this folder", "\n".join(f"- {md.one_line(w)}" for w in rep.warnings)]
    if issues:
        blocks += ["## Report validation warnings", "\n".join(f"- {md.one_line(x)}" for x in issues)]
    return "\n\n".join(blocks) + "\n"


# ---------- gathering the folder once
def _folder(run_dir, cfg, cases, bugs, d, got: Judged):
    """The folder as the report's blocks read it: its plan, cases and bugs, and beside the run files each bug's state in
    memory, the saved Jira duplicate hits, the audit of its draft and spec and the evidence folder's listing (`got`,
    the report's judged read)."""
    dups = jira_dups.load_dups(run_dir)
    return report_blocks.Folder(
        run_dir=run_dir,
        date=_run_date(run_dir, d.plan),
        plan=d.plan,
        keys=[t["key"] for t in plan_file.tickets(d.plan)],
        cases=cases,
        bugs=bugs,
        cfg=cfg,
        states=got.states,
        dups=dups,
        audit=got.audited,
        evidence=got.evidence,
    )


def _load_releases(run_dir: Path, given: object, warnings: list[str]) -> object:
    """Optional externally resolved release metadata for JIRA.md: explicit caller input first, else .data/releases.json
    (never written by qa-mem; scrubbed on read). Returns None when absent or unreadable."""
    if given is not None:
        return scrub.redact_json(given)
    rel_file = run_folder.releases(run_dir)
    if rel_file.is_symlink() or not rel_file.is_file():
        return None
    doc, why = run_folder.read(rel_file)
    if why:
        warnings.append(f"{rel_file.name} unreadable ({why})")
        return None
    try:
        return scrub.redact_json(doc)
    except RecursionError:
        warnings.append(f"{rel_file.name} unreadable (RecursionError)")
        return None


def _fill_tickets(rep: Report, got: dict[str, results.TicketVerdict], external_releases: object = None):
    """Each ticket's results (rep.info), then its Jira comment (rep.drafts): after a run, for one with a verdict; before
    one, a plan's or a ticket folder's plan-stage comment (an analysis has none)."""
    cases, runs, triaged = rep.folder.cases, rep.runs, rep.triaged
    for t in rep.tickets:
        key = t["key"]
        tested = [k for k, (name, _) in enumerate(runs) if name in got[key].runs]  # the runs that tested it
        rep.info[key] = report_blocks.TicketResult(
            mine=[c for c in cases if results.owns(key, c)],
            prior=got[key].prior,
            bugs=got[key].bugs,
            verdict=got[key],
            signals=[(triaged[k][0], s) for k in tested for s, _ in triaged[k][1][0]],  # its pages' unexplained signals
            name="JIRA.md" if rep.single else f"JIRA-{key}.md",
            runs=[runs[k] for k in tested],
        )
    unrun = report_sections.unrun(rep)
    for t in rep.tickets:  # a comment reads every ticket's results (an affected location's covering cases)
        i = rep.info[t["key"]]
        # a Jira comment is for a Jira issue (found by the code audit: a plan from a description, its ticket keyed
        # FEATURE, was given `acli ... comment create --key FEATURE`)
        if not workspace.KEY_RE.fullmatch(str(t["key"]).strip().upper()):
            continue
        if unrun and rep.kind in ("plan", "ticket"):
            rep.drafts[i.name] = report_jira.plan_comment(t, i)
        elif not unrun and i.verdict.v != "NOT STARTED":
            rel_meta = (
                external_releases
                if external_releases is not None
                else t.get("releases")
                if t.get("releases") is not None
                else rep.folder.plan.get("releases")
            )
            rep.drafts[i.name] = report_jira.comment(rep.folder, t, i, releases=rel_meta)


def _triage(run_dir, runs, cfg, baseline, known=None):
    """(each run file's triage, [(target, unexplained signals)], [(target, changes made in the app)]): each run file's
    signals triaged once, for the report, the audit and the handoff alike; `baseline`: signals.signal_baseline's.
    `known` (Known): a triage a caller made already of the scrubbed files (teardown's), taken for a run read the same."""
    hosts = core.allowed_hosts(cfg)

    def triage(name, r):
        slug = run_folder.slug_of(name)
        given = (known or {}).get(str(run_folder.run_file(run_dir, slug).resolve()))
        return given[1] if given and given[0] == r else signals.triage_signals(run_dir, slug, r, hosts)

    tri = {name: triage(name, r) for name, r in runs}
    triaged = [
        (r.get("target") or name, signals.run_signals(run_dir, name, r, hosts, baseline, tri[name])) for name, r in runs
    ]
    changed = [(r.get("target") or name, signals.run_changes(run_dir, name, r, hosts, tri[name])) for name, r in runs]
    return tri, triaged, changed


def _checks(runs, triaged):
    """What results reads beside the run files for the caveats: each run file's severe signals no bug explains."""
    return results.Checks(
        severe={
            name: [k for k, _ in sig if signals.signal_severity(k) == "severe"]
            for (name, _), (_, (sig, _)) in zip(runs, triaged, strict=True)
        },
    )


@core.record
class Judged:
    """A run folder's judged read (judged_read): what the renderer builds its Report from and the tests' invariants
    check, read in one order."""

    d: results.FolderRead  # results.load_run's read of the folder
    states: dict[str, bug_memory.BugState]  # each bug's state in memory, by hash (bug_memory.states); {} without a DB
    tri: dict[str, signals.Triage]  # per run file name, its signal triage (signals.triage_signals)
    triaged: list[tuple[Any, Any]]  # per run file, (target, its unexplained signals) (signals.run_signals)
    changed: list[tuple[Any, Any]]  # per run file, (target, the changes it made in the app) (signals.run_changes)
    audited: dict[str, Any]  # per bug id, the audit of its draft and spec (audit.audit_bugs); {} with no bug
    fr: results.FolderResults  # its results, decided once; their warnings hold the unknown-AC ones (plan_lint)
    evidence: tuple[str, ...]  # the names in evidence/, listed once for every reader (run_folder.evidence_names)


def judged_read(
    run_dir: str | Path, cfg: JsonObj, d: results.FolderRead | None = None, known: Known | None = None
) -> Judged:
    """The judged read of the run folder `run_dir` (`d`: results.load_run's read of it, else read here): the memory DB
    opened read-only once for the bug states and signal baseline, each run file's signals triaged once (`known`:
    _triage's), the evidence folder listed once, the bug audit, then its results decided once
    (results.folder_results), a case naming an AC its ticket lacks named among their warnings."""
    run_dir = Path(run_dir)
    d = results.load_run(run_dir) if d is None else d
    states, baseline = _db_report_context()
    tri, triaged, changed = _triage(run_dir, d.runs, cfg, baseline, known)
    names = run_folder.evidence_names(run_dir)
    audited = audit.audit_bugs(run_dir, d, tri, names) if any(results.entries(r, "bugs") for _, r in d.runs) else {}
    fr = results.folder_results(run_dir, d, core.replace(_checks(d.runs, triaged), evidence=names))
    fr.warnings.extend(i.text for i in plan_lint.unknown_acs(plan_file.tickets(d.plan), fr.cases))  # covers nothing
    return Judged(d=d, states=states, tri=tri, triaged=triaged, changed=changed, audited=audited, fr=fr, evidence=names)


def _gather(run_dir: Path, cfg: JsonObj, got: Judged, releases: object = None) -> Report:
    """The Report record of a folder, built from its judged read `got` (judged_read)."""
    d, fr, triaged, changed = got.d, got.fr, got.triaged, got.changed
    runs = d.runs
    kind, bugs, tickets = fr.kind, fr.bugs, plan_file.tickets(d.plan)
    cases = [c for c in fr.cases if not c.get("prior")]  # a kept pass is in prior_all
    warnings = list(fr.warnings)
    ext_releases = _load_releases(run_dir, releases, warnings)
    rep = Report(
        folder=_folder(run_dir, cfg, cases, bugs, d, got),
        runs=runs,
        kind=kind,
        with_status=kind not in ("analysis", "plan"),
        tickets=tickets,
        single=len(tickets) == 1,
        multi=len(tickets) > 1,
        info={},  # filled below: _fill_tickets
        drafts={},
        owners=fr.owners,
        triaged=triaged,
        changed=changed,
        run_abs=run_dir.resolve(),
        warnings=warnings,
        unread=list(d.unread),
        lost=fr.lost,
        prior_all=fr.prior,
        questions=fr.questions,
        reasons=fr.reasons,
        leftovers=_leftovers(runs),
        releases=report_blocks.releases(cfg, tickets[0]) if len(tickets) == 1 else [],
        evidence=report_sections.build_evidence(run_dir, cases + fr.prior, bugs, got.evidence),
        impact=fr.impact,
    )
    _fill_tickets(rep, fr.tickets, ext_releases)
    return rep


def render_markdown(rep: Report) -> str:
    """REPORT.md: the title and status line (report_sections.head), then every section with something to say
    (report_sections.SECTIONS) in its canonical order, a run of per-ticket ones once for each ticket in turn (`## <title>:
    <KEY>` beside other tickets)."""
    blocks = [report_sections.title(rep), *report_sections.head(rep)]
    groups: list[list[tuple[str, Any, bool]]] = []  # the sections, a run of per-ticket ones as one group
    for x in report_sections.SECTIONS:
        if groups and x[2] and groups[-1][-1][2]:
            groups[-1].append(x)
        else:
            groups.append([x])
    tickets: list[JsonObj | None] = [*rep.tickets] or [None]  # an exploration's per-ticket ones run once, with None
    for group in groups:
        for t in tickets if group[0][2] else [None]:
            for name, build, each in group:
                if body := build(rep, t):
                    key = f": {md.one_line(t['key'])}" if each and rep.multi and t else ""
                    blocks += [f"## {name}{key}", *body]
    return "\n\n".join(blocks) + "\n"


# ---------- report validation: what depends on agent text and files on disk, checked before the hand-over
# (the structure the renderer builds is the tests' job: tests/report_invariants.py)
# the template's own placeholders, left unfilled (a ticket's [BLOCKING] tag and the like are text, not these)
PLACEHOLDER_RE = re.compile(
    r"\[(?:Ticket ID|Ticket Title|Scenario|Count|Expected Result|Actual Result|Placeholder|TBD|TODO)[^\]\n]*\]"
    r"|(?:<|&lt;)(?:JIRA-KEY|PROJ|TICKET-ID|KEY)>"
)
COMMAND_RE = re.compile(r"(?:^|[\s`(])(acli\s+jira\b|qa-mem\s+[a-z][\w-]+)", re.M)
# a link to a file of the folder's evidence (`[screenshot](evidence/TC-2.png)`), its target as written (quoted)
EVIDENCE_LINK_RE = re.compile(r"\]\(((?:evidence|bugs|repro)/[^)\s]+)\)")
LINK_TARGET_RE = re.compile(r"\]\([^)]*\)")  # a Markdown link's target
REVISION_HASH_RE = md.REVISION_HASH_RE  # the commit hash of the plan's own revision, alone


def secret_shaped(body: str) -> bool:
    """Whether the scrub would change `body`: a token, a header's value, or a secret-named key's in JSON text."""
    return scrub.redact_json_text(scrub.redact(body)) != body


def validate_report_artifacts(
    rep: Report, report_md: str, drafts: Mapping[str, str], evidence_items: Sequence[report_sections.EvidenceItem]
) -> list[str]:
    """What a reader must hear before REPORT.md and the Jira comments are handed over; [] when all hold: every cited
    evidence file is this folder's and on disk (non-empty); no bug file is left out because the scrub can't read it
    (bug_draft.unscrubbable); no file holds an unfilled placeholder or a secret-shaped
    value or a code name (md.code_names; backticked text is what a user types) or the plan's revision hash, and REPORT.md no command (agents write the text these come from); the plan lint finds nothing it hasn't said
    already: the impact map's warnings (a case's unknown AC is a folder warning)."""
    found = lambda pattern, body, g=0: list(dict.fromkeys(m.group(g) for m in pattern.finditer(body)))
    rels, issues = {x.rel for x in evidence_items}, []
    revision = md.revision_hashes(rep.folder.plan.get("source_analysis"))
    for rel in sorted({unquote(x) for x in EVIDENCE_LINK_RE.findall(report_md)}):
        if rel not in rels:
            issues.append(f"{rel} is cited but is no evidence file of this folder")
        elif not bug_draft.has_image(Path(rep.folder.run_dir) / rel):
            issues.append(f"{rel} is missing or empty")
    unscrubbed = dict.fromkeys(
        rel for b in rep.folder.bugs for rel in bug_draft.unscrubbable(rep.folder.run_dir, b, rep.folder.evidence)
    )
    issues += [
        f"{rel} can't be scrubbed (not UTF-8, or JSON that doesn't parse), so it is not linked or listed to attach: "
        "take any secret out of it yourself before you attach it"
        for rel in unscrubbed
    ]
    issues += [
        f"REPORT.md holds a command ({x} …): commands belong in the handoff" for x in found(COMMAND_RE, report_md, 1)
    ]
    for name, body in [("REPORT.md", report_md), *drafts.items()]:
        issues += [f"{name} holds an unfilled placeholder: {x}" for x in found(PLACEHOLDER_RE, body)]
        if secret_shaped(body):
            issues.append(f"{name} holds a secret-shaped value the scrubber would redact")
        # a link's target is a file of the folder (repro/BUG-1.spec.ts), never a code name the reader is shown
        said = LINK_TARGET_RE.sub("]", body)
        names = md.code_names(said, backticks=False) + [x for x in revision if x in said]
        if names:
            issues.append(f"{name} names code ({', '.join(names)}): write it in the app's words")
    return issues + [x.text for x in rep.impact.lint]


def render_report_bundle(
    run_dir: str | Path,
    cfg: JsonObj | None = None,
    loaded: results.FolderRead | None = None,
    known: Known | None = None,
    releases: object = None,
    judged: Judged | None = None,
) -> tuple[str, dict[str, str], str]:
    """(REPORT.md text, {Jira comment file name: text}, the handoff text) from one read of the folder: its judged read
    (`judged`, the caller's; else judged_read's here: one results.load_run, none when the caller passes `loaded`, one
    triage of each run file's signals, none for one in `known`: _triage, and at most one read-only open of the memory
    DB). Each ticket with a verdict gets one Jira comment, Markdown for Jira Cloud's paste: JIRA.md, or JIRA-<KEY>.md
    beside other tickets."""
    run_dir, cfg = Path(run_dir), core.config() if cfg is None else cfg
    got = judged_read(run_dir, cfg, loaded, known) if judged is None else judged
    rep = _gather(run_dir, cfg, got, releases)
    text = render_markdown(rep)
    issues = validate_report_artifacts(rep, text, rep.drafts, rep.evidence)
    handoff = _handoff(rep, issues)
    if secret_shaped(handoff):  # its filing commands quote drafts: said in it, as REPORT.md's would be
        handoff = _handoff(rep, [*issues, "the handoff holds a secret-shaped value the scrubber would redact"])
    return text, rep.drafts, handoff


def render_report(run_dir: str | Path) -> str:
    return render_report_bundle(run_dir)[0]


def render_handoff(run_dir: str | Path, cfg: JsonObj | None = None, loaded: results.FolderRead | None = None) -> str:
    """The operator handoff of a folder (what `qa-mem report --handoff` prints), rendered without writing anything."""
    return render_report_bundle(run_dir, cfg, loaded)[2]


def run_summary(run_dir: str | Path, got: Judged | None = None) -> tuple[str, str, str, int, str]:
    """(date, kind, verdict text, bug count, label) for the qa-out/README.md index: the label is `KEY — summary` for a
    one-ticket plan (a ticket's folder), else the folder's name. `got`: its judged read, when the caller has one (the
    report's own folder), else its verdicts alone are read here: both give each ticket the same Verdict."""
    if got is None:
        d = results.load_run(run_dir)
        fr = results.folder_results(run_dir, d, judged=False)  # its verdicts, cases and bugs alone
    else:
        d, fr = got.d, got.fr
    plan, runs = d.plan, d.runs
    kind, cases, tickets = fr.kind, fr.cases, plan_file.tickets(plan)
    state = lambda k: f"{k} {results.VERDICT_ICON[results.ticket_state(fr, k)]}"
    if kind == "analysis":
        verdicts = f"analysis only ({report_blocks.plural(sum(len(results.entries(t, 'acs')) for t in tickets), 'AC')})"
    elif kind == "plan":
        verdicts = f"plan only ({len(cases)} cases)"
    elif tickets:
        verdicts = ", ".join(state(t["key"]) for t in tickets)
    elif fr.lost:  # its plan.json can't be read: BLOCKED, as the inbox says
        verdicts = state(fr.lost)
    else:
        verdicts = ", ".join(str(r.get("status") or "?") for _, r in runs) or "not run yet"
    t = tickets[0] if len(tickets) == 1 else {}
    label = " — ".join(str(x) for x in (t.get("key"), t.get("summary")) if x) or Path(run_dir).name
    return _run_date(run_dir, plan), kind, verdicts, len(fr.bugs), label


INDEX_RACY_NS = 2 * 10**9  # a file written this close to a render may change again within one tick of its file
# system's clock, its size the same (a status word for another): the row read from it is read again next time


def _index_code() -> list[object]:
    """What a kept index row was worked out by: this qa-sdet's code (where it is, its modules' newest time and how many
    there are) and the config (its time and size)."""
    here = Path(__file__).parent
    mods = [f.stat().st_mtime_ns for f in here.glob("*.py")]
    try:
        cfg = core.CONFIG.stat()
        said = [cfg.st_mtime_ns, cfg.st_size]
    except OSError:
        said = []
    return [str(here), max(mods, default=0), len(mods), *said]


def _index_files(p: Path) -> list[list[str | int]] | None:
    """[name, time in ns, size] of each file a folder's index row is read from (plan.json and its run files:
    results.load_run's); a missing one as [name, 0, -1]. None when one can't be looked at."""
    out: list[list[str | int]] = []
    for f in (run_folder.plan(p), *run_folder.run_files(p)):
        try:
            st = f.stat()
        except FileNotFoundError:
            out.append([f.name, 0, -1])
            continue
        except OSError:
            return None
        out.append([f.name, st.st_mtime_ns, st.st_size])
    return out


def _index_row(row: object) -> bool:
    """Whether a kept row has run_summary's shape: (date, kind, verdict text, bug count, label)."""
    types = (str, str, str, int, str)
    return (
        isinstance(row, list)
        and len(row) == len(types)
        and all(isinstance(x, t) and not isinstance(x, bool) for x, t in zip(row, types, strict=True))
    )


class _IndexCache:
    """qa-out/README.md's rows between renders (#181): each folder's run_summary, kept with _index_files of the files
    it was read from, in qa-sdet's data folder beside the memory DB (the guard keeps every agent from writing there),
    never in qa-out, where an explorer writes. A row is worked out again when one of its files changed, another code
    or config kept it, or one was written within INDEX_RACY_NS of the render that read it (it is not kept)."""

    def __init__(self, qa_out: Path) -> None:
        import hashlib
        import time

        tag = hashlib.sha256(str(qa_out.resolve()).encode()).hexdigest()[:24]
        self.file = core.DATA_DIR / "index-cache" / f"{tag}.json"
        self.code = _index_code()
        self.now = time.time_ns()
        try:
            had = json.loads(self.file.read_text(encoding="utf-8"))
        except (OSError, ValueError, RecursionError):
            had = None
        ok = isinstance(had, dict) and had.get("code") == self.code and isinstance(had.get("rows"), dict)
        self.had: dict[str, object] = had["rows"] if ok else {}
        self.rows: dict[str, object] = {}  # what this render keeps: the rows it read or worked out, no gone folder's

    def summary(self, p: Path, got: Judged | None) -> tuple[str, str, str, int, str]:
        """run_summary of folder `p` (`got`: its judged read, the caller's: worked out from it, never the kept row)."""
        key, files = str(p.resolve()), _index_files(p)
        hit = self.had.get(key) if got is None else None
        if isinstance(hit, dict) and files is not None and hit.get("files") == files and _index_row(hit.get("row")):
            self.rows[key] = hit
            date, kind, verdicts, n, label = hit["row"]
            return date, kind, verdicts, n, label
        row = run_summary(p, got)
        if files is not None and all(self.now - int(f[1]) >= INDEX_RACY_NS for f in files):
            self.rows[key] = {"files": files, "row": list(row)}
        return row

    def save(self) -> None:
        """The rows kept, written when they changed; a cache: the index is right without it, so a write that fails is
        let go."""
        if self.rows == self.had:
            return
        try:
            self.file.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            core.write(self.file, json.dumps({"code": self.code, "rows": self.rows}, ensure_ascii=False))
        except OSError:
            pass


def render_index(qa_out, judged=None):
    """qa-out/README.md: every ticket's (in tickets/, or an older one at qa-out's top) and plan's folder with a
    REPORT.md or a plan, newest first, each linked by its path in qa-out (an explore folder an older version left in
    qa-out is not listed; a folder that can't be read is, as unreadable). `judged`: {folder: its judged read} the
    caller has already (write_report's own folder: its row reads the result REPORT.md was rendered from)."""
    qa_out = Path(qa_out)
    runs = [
        p
        for p in workspace.ticket_and_plan_dirs(qa_out)  # explore runs and code maps: no ticket or plan
        if (p / "REPORT.md").exists() or run_folder.plan(p).exists()
    ]
    when = lambda p: max(
        (results.mtime(x) for x in (p, p / "REPORT.md", run_folder.plan(p)) if x.exists()), default=0.0
    )
    rows = []
    cache = _IndexCache(qa_out)
    for p in runs:
        n: int | str  # the bug count, or "?" for a folder that can't be read
        try:
            date, kind, verdicts, n, label = cache.summary(p, (judged or {}).get(p.resolve()))
            ts = when(p)
        except Exception as e:  # one odd folder must not break the index  # noqa: BLE001 - the error is shown, not swallowed
            m = re.match(r"\d{4}-\d{2}-\d{2}", p.name)
            date, kind, verdicts, n, ts = (m.group(0) if m else ""), "?", f"unreadable ({type(e).__name__})", "?", 0.0
            label = p.name
        if kind == "explore":  # an exploration's (an older version's map or locators too): in qa-out/runs now
            continue
        name = md.one_line(label).replace("[", "\\[").replace("]", "\\]")
        rows.append(((date, ts), md.row(date, md.Raw(f"[{name}]({_index_link(qa_out, p)})"), kind, verdicts, n)))
    cache.save()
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


def _index_link(qa_out, run):
    """A run's REPORT.md as qa-out/README.md links it: by its path in qa-out (tickets/<KEY>-<slug>/REPORT.md)."""
    return quote(run.relative_to(qa_out).as_posix(), safe="/+") + "/REPORT.md"


def _write_history(run_dir, d, fr, notices):
    """The history file of a ticket run (run_folder.history; `d` and `fr`: the folder's read and its results, the
    judged read's, the ones REPORT.md is rendered from): one line per ticket verdict, date (of the newest run file) and build. A report is rendered several times per
    batch (each page's stop, the skill): a line for the same date, build and ticket replaces that ticket's last line,
    another date or build adds one. Best effort: never fails the report."""
    f = run_folder.history(run_dir)
    try:
        plan, runs = d.plan, d.runs
        if plan_file.kind(plan) != "ticket" or not (runs or d.unread) or f.parent.is_symlink() or f.is_symlink():
            return  # nothing ran yet, or a link: never written through
        date, build = _history_stamp(run_dir, runs)
        lines = f.read_text(encoding="utf-8").splitlines() if f.exists() else []

        def parsed(line):
            try:
                v = json.loads(line)
            except ValueError:
                return {}  # a line it can't read stays as it is
            return v if isinstance(v, dict) else {}

        for t in plan_file.tickets(plan):
            mine = [c for c in fr.cases if results.owns(t["key"], c) and not c.get("prior")]  # as verdict() counts
            n = {s: sum(c["status"] == s for c in mine) for s in ("PASS", "FAIL")}
            entry = {
                "date": date,
                "build": build,
                "ticket": t["key"],
                "verdict": fr.tickets[t["key"]].v,
                "cases": {"pass": n["PASS"], "fail": n["FAIL"], "other": len(mine) - n["PASS"] - n["FAIL"]},
                "qa_status": fr.tickets[t["key"]].qa_status,
                # which cases did not pass, so a retest's Jira comment can say which pass now
                "failed": [c["id"] for c in mine if c["status"] == "FAIL"],
                "blocked": [c["id"] for c in mine if c["status"] not in ("PASS", "FAIL")],
                "bugs": len(fr.tickets[t["key"]].bugs),
            }
            last = next((i for i in reversed(range(len(lines))) if parsed(lines[i]).get("ticket") == t["key"]), -1)
            prev = parsed(lines[last]) if last >= 0 else {}
            if (prev.get("date"), prev.get("build")) == (date, build):
                lines[last] = json.dumps(entry, ensure_ascii=False)
            else:
                lines.append(json.dumps(entry, ensure_ascii=False))
        core.write(f, "".join(x + "\n" for x in lines))
    except Exception as e:  # noqa: BLE001 - the history is a side record: REPORT.md and the index must still be written
        notices.append(_error_notice(run_dir, "history_error", e))


def _error_notice(run_dir, kind, e):
    """A notice for the plugin log, (kind, fields): what of the report failed (its run, the error), which the reader
    may never see. Logged once qa-out's lock is released (the log's writer takes it too)."""
    return kind, {"run": run_dir.name, "error_type": type(e).__name__, "detail": str(e)}


def _render_or_notice(run_dir, cfg, got, notices, known=None, releases=None):
    """render_report_bundle's three texts from the judged read `got` (None: one it could not make, made again there to
    say why); on a crash, a REPORT.md and a handoff that say what went wrong, and no Jira comment (no verdict stands
    behind one), its notice added to `notices`."""
    try:
        return render_report_bundle(run_dir, cfg, known=known, releases=releases, judged=got)
    except Exception as e:  # never fail: say what went wrong in the report itself  # noqa: BLE001 - the error is shown, not swallowed
        notices.append(_error_notice(run_dir, "report_error", e))
        said = (
            f"_Could not render this report: {type(e).__name__}: {md.one_line(core.short(e, 200))}. Check the files in "
            f"{run_folder.DATA}/. Jira comment drafts from an earlier render were removed: no verdict stands behind them._\n"
        )
        return (
            f"# QA report: {md.one_line(run_dir.name)}\n\n{said}",
            {},
            f"# QA handoff — {md.one_line(run_dir.name)}\n\n{said}",
        )


def write_report_with_handoff(
    run_dir: str | Path, index: bool = True, known: Known | None = None, releases: object = None
) -> tuple[Path, str]:
    """(<run-folder>/REPORT.md, the handoff text): write_report, and the handoff it rendered in the same pass (never written to
    a file). Validation issues go in the handoff and in the plugin log (`report_validation`). `known`: _triage's
    (teardown's, made after its scrub)."""
    run_dir = run_folder.require_dir(run_dir, "report", need_data=False)

    named = run_folder.named_run(
        core.qa_out_of(run_dir)
    )  # this folder's page whose explorer still runs: it writes again
    live = named.slug if named and named.run.resolve() == run_dir else None
    for slug in run_folder.prior_slugs(run_dir):  # an explorer that crashed never reached the stop hook
        results.carry_prior(run_dir, slug, keep=slug == live)
    audit.scrub_run(run_dir)
    # Two reports at once (two sessions, or report + hook): without the lock the later index write could be one
    # rendered before the other run's REPORT.md existed, and that run would vanish from the index; and two renders
    # must not both read the old history file. The history line goes first: the handoff's History shows this run too.
    # The folder is worked out once (judged_read): its history line, REPORT.md and its index row say one verdict;
    # when that read fails, the history line and the index row say the verdicts-only read's.
    qa_out, notices, cfg = core.qa_out_of(run_dir), [], core.config()
    with workspace.qa_out_lock(qa_out):
        try:
            got: Judged | None = judged_read(run_dir, cfg, known=known)
        except Exception:  # noqa: BLE001 - the render below names it in the report itself
            got = None
        if got is not None:
            _write_history(run_dir, got.d, got.fr, notices)
        else:  # the render can't judge the folder (it says so below): the line needs its verdicts alone
            try:
                d = results.load_run(run_dir)
                _write_history(run_dir, d, results.folder_results(run_dir, d, judged=False), notices)
            except Exception:  # noqa: BLE001, S110 - a folder that can't be read at all: the render names it
                pass
        text, drafts, handoff = _render_or_notice(run_dir, cfg, got, notices, known, releases)
        core.write(run_dir / "REPORT.md", text)
        # Jira comments: written with the report; a stale JIRA*.md no longer due is removed. A failed render removes
        # them all so an earlier pass does not stay postable after the run turned FAIL. Previously generated
        # jira-comment*.txt files are left alone.
        for name, body in drafts.items():
            core.write(run_dir / name, body)
        # only a name a render writes (the user's own JIRA-edited.md or JIRA-draft-2.md is untouched)
        theirs = {f"JIRA-{t['key']}" for t in plan_file.tickets(got.d.plan)} if got else set()
        for old in run_dir.glob("JIRA*.md"):
            mine = (_COMMENT_FILE_RE.fullmatch(old.name) or old.stem in theirs) and old.name not in drafts
            if mine and (old.is_symlink() or old.is_file()):
                old.unlink(missing_ok=True)
        if index and run_dir.parent.name in ("qa-out", core.TICKETS_DIR):  # tickets and plans; explore runs have none
            core.write(qa_out / "README.md", render_index(qa_out, {run_dir: got} if got else None))
    if "\n## Report validation warnings\n" in handoff:
        issues = handoff.split("\n## Report validation warnings\n", 1)[1].strip().splitlines()
        notices.append(("report_validation", {"run": run_dir.name, "issues": len(issues), "detail": "; ".join(issues)}))
    from . import plugin_log

    for kind, fields in notices:  # after the lock: the log's writer takes qa-out's too
        plugin_log.notice(run_dir, kind, fields)
    return run_dir / "REPORT.md", handoff


def write_report(run_dir: str | Path, index: bool = True, releases: object = None) -> Path:
    """<run-folder>/REPORT.md and its Jira comments, the run's history line and, for a folder in qa-out with `index`, the
    qa-out/README.md index. The folder is read once (results.load_run) and each run file's signals triaged once, for
    the history, the render and the audit alike."""
    return write_report_with_handoff(run_dir, index, releases=releases)[0]


DIGEST_CHARS = 3000  # teardown's digest (ops.teardown prints them) of REPORT.md (its Summary) and of the handoff


def _head_through(text: str, last: str) -> str:
    """`text` from its start through the `## ` section whose heading starts with `last` (all of it when none does)."""
    parts = re.split(r"(?m)^(?=## )", text)
    head = [parts[0]]
    for part in parts[1:]:
        head.append(part)
        if part.startswith(last):
            break
    return "".join(head).strip()


def report_digest(text: str) -> str:
    """REPORT.md's head as the coordinator reads it after an explorer: the title, the result line and What to do next,
    its first section when it has one; the rest stays in the file."""
    parts = re.split(r"(?m)^(?=## )", text)
    keep = parts[:2] if len(parts) > 1 and parts[1].startswith("## What to do next") else parts[:1]
    return core.short("".join(keep).strip(), DIGEST_CHARS)


def handoff_digest(text: str) -> str:
    """The handoff's head as teardown prints it: the status lines, the changes made in the app and What to do with its
    Jira commands (the filing blocks wait for qa-mem report --handoff), then any report validation warnings."""
    # the warnings once and whole, never in the head's cut: a handoff with no What to do (a plan's) is its own head
    # (found by the code audit: there they came twice)
    body, _, warned = text.partition("\n## Report validation warnings\n")
    head = core.short(_head_through(body, "## What to do"), DIGEST_CHARS)
    return head + (f"\n\n## Report validation warnings\n{warned.rstrip()}" if warned else "")
