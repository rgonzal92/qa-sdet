"""REPORT.md, the stakeholder report, in the app's words (docs/GUIDE.md, "Reading REPORT.md"): its title and status line
(`head`), then its sections (SECTIONS), each left out when it has nothing to say: Summary; for each ticket The ticket
(What was explored for an exploration), Affected locations and Test cases; then Defects, Questions and Not covered.
Ids as the plan gives them (TC-1, AC-1, IMP-1; a bug by its draft's BUG-1, a question as Q1), evidence linked where it
is cited. What a dependency trace found reaches it only as conclusions: never a file, a path or a revision. The pieces
it shares with the operator handoff are report_blocks'."""

from __future__ import annotations

import re
from pathlib import Path
from urllib.parse import quote

from . import bug_draft, core, md, plan_file, results, run_folder, scrub, signals, workspace
from .report_blocks import (
    BLOCKED_FIX,
    DRIFT_UNSAID,
    NOT_TESTED_SAID,
    QUESTION_RANK,
    RESULT_SAID,
    Folder,
    TicketResult,
    actual_said,
    bug_label,
    build_said,
    bullets,
    case_question,
    case_sort_key,
    criteria,
    disp_id,
    env_parts,
    is_plain_screenshot,
    location_said,
    numbered,
    place,
    plural,
    question_ids,
    ran_as,
    sentence,
    severity,
    standing,
)

TYPE_CHECKING = False  # mypy reads it as True (pyproject always_true): typing stays out of the import path
if TYPE_CHECKING:  # NOSONAR
    from typing import Any

    from .contracts import JsonObj
    from .impact_map import ImpactMap


# ---------- records, display ids, evidence, outcome; then the head and one builder per section.
# A builder returns the section's blocks, [] when it has nothing to say; `report` gives each that has a heading.
QA_STATUSES = ("FAILED", "BLOCKED", "PASSED")  # a ticket's (results.TicketVerdict.qa_status), worst first
NOT_TESTED_YET = "Not tested yet"  # a plan, or a folder no run reported to yet: no verdict, no outcome (GLOSSARY)
NOT_PLANNED_YET = "Not planned yet"  # an analysis
NOTHING_RAN = "Nothing has run yet."


@core.record
class EvidenceItem:
    """One file of the evidence registry: what REPORT.md links where it cites it, `[screenshot](evidence/TC-2.png)`."""

    label: str  # its link text, plain: screenshot, bug draft, repro spec
    desc: str  # what the file is and whose, as plain text
    rel: str  # its path in the run folder, as on disk (quoted when linked)
    case: str = ""  # the case whose Test cases row links it: the first to cite it ('' for a bug's own file)


@core.record
class Report:
    """The folder being reported on, as REPORT.md's sections and the handoff read it: each ticket's results, and what
    the sections branch on."""

    folder: Folder  # its plan, cases and bugs, and what is known about the bugs
    runs: list[tuple[str, JsonObj]]  # [(file name, run)] of its run files
    kind: str  # the plan's kind ("analysis", "plan", "ticket", "explore"), else the first run's mode
    with_status: bool  # False for an analysis or a plan: nothing ran, so its cases have no result to show
    tickets: list[JsonObj]  # the plan's tickets that can get a verdict
    single: bool  # one ticket: the report is that ticket's
    multi: bool  # several tickets: a section each
    info: dict[str, TicketResult]  # by ticket key
    drafts: dict[str, str]  # {Jira comment file name: text}
    owners: list[list[str]]  # per bug of the folder, in order: the tickets it counts for
    triaged: list[tuple[Any, Any]]  # per run file: (its target, what signals.run_signals found)
    changed: list[tuple[Any, Any]]  # per run file: (its target, what signals.run_changes says it changed in the app)
    run_abs: Path  # the folder's absolute path, for the commands the handoff prints
    warnings: list[str]  # what could not be read or made sense of in the folder
    unread: list[str]  # the run files that could not be read
    lost: str  # the ticket of the folder whose plan.json can't be read (results' `lost`): Blocked, no verdict
    prior_all: list[JsonObj]  # passes from an earlier build not re-run here, each with its `build` and `prior`
    questions: list[results.Question]  # every question entry, as results decided their ids, ranks and tickets
    reasons: list[results.Reason]  # what leaves the folder's result unsure, its caveats among them (results decided)
    leftovers: list[tuple[str, str, str]]  # (note label, page, what) of the test data a run says is still in the app
    releases: list[str]  # the release names of the one ticket's fix version (releaseTemplates)
    evidence: list[EvidenceItem]  # the evidence registry, in the order Test cases and Defects cite it
    impact: ImpactMap  # the impact map: each affected location's cases and status, and the plan's gaps


def ticket_link(key, cfg):
    """A ticket key, linked to `<jiraBaseUrl>/browse/<KEY>` when the config has a valid jiraBaseUrl and the key is a
    Jira key, else as escaped text."""
    base = core.jira_base_url(cfg.get("jiraBaseUrl")) if isinstance(cfg, dict) else ""
    k = " ".join(core.as_text(key).split())
    return f"[{k}]({base}/browse/{k})" if base and workspace.KEY_RE.fullmatch(k) else md.one_line(k)


def table(head, rows):
    """A Markdown table: md.row escapes each cell, but an md.Raw one (a link) goes in as it is."""
    return "\n".join([md.row(*head), "|" + "---|" * len(head), *(md.row(*r) for r in rows)])


def _dict(v) -> JsonObj:
    """A JSON value that should be an object: itself, else {}."""
    return v if isinstance(v, dict) else {}


def _list(v) -> list[Any]:
    """A JSON value that should be a list: itself, else []."""
    return v if isinstance(v, list) else []


def _items(lines):
    """A tight bullet list of plain lines, each escaped as a line start."""
    return bullets([f"- {md.paragraph(x)}" for x in lines])


# ---------- the evidence registry: what a case's row or a defect links, each file once
def _case_desc(cid, status, rel):
    """(link text, description) of a case's screenshot: `screenshot (zoom)`, `Failure screenshot for TC-2 (zoom)`."""
    base = f"Failure screenshot for {disp_id(cid)}" if status == "FAIL" else f"Screenshot for {disp_id(cid)}"
    slug = run_folder.image_slug(Path(rel).name, cid)  # in any letter case; an image named another way has none
    return ("screenshot", base) if not slug else (f"screenshot ({slug})", f"{base} ({slug})")


_BUG_FILE_SAID = {
    "image": "Screenshot",
    "named": "Screenshot",
    "console": "Console image",
    "video": "Video",
    "network": "Network capture",
    "spec": "Repro spec",
}


def _bug_files(b, run_dir, names):
    """(path in the run folder, what it is) of every non-empty file a bug has: its draft, then its evidence files
    (bug_draft.evidence, `names` the evidence folder's listing; never `.data/raw/*`), the image it names last."""
    bid = b.get("id") or ""  # BUG-n from run_folder.bug_id: a safe name
    draft = [(f"bugs/{bid}.md", "Bug draft")] if bid and bug_draft.has_image(bug_draft.file(run_dir, bid)) else []
    return draft + [
        (
            rel,
            f"Additional screenshot ({run_folder.image_slug(Path(rel).name, bid)})"
            if kind == "more"
            else _BUG_FILE_SAID[kind],
        )
        for rel, kind in sorted(bug_draft.evidence(run_dir, b, names), key=lambda x: x[1] == "named")
    ]


def build_evidence(run_dir, cases, bugs, names=None):
    """The evidence registry: each non-empty file an executed case (PASS/FAIL/QUESTION/BLOCKED; a pass kept from an
    earlier build too), whatever its id, or a bug has, once, in the order Test cases and Defects cite them, a case's file with the first
    case that cites it (two cases failing on one bug may both name its image). Never registers `.data/raw/*`. `names`:
    the evidence folder's listing (run_folder.evidence_names), else listed here once."""
    run_dir, out, seen = Path(run_dir), [], set()
    names = run_folder.evidence_names(run_dir) if names is None else names

    def add(rel, label, desc, case=""):
        if rel not in seen and bug_draft.has_image(run_dir / rel):  # an empty file (an interrupted capture) is none
            seen.add(rel)
            out.append(EvidenceItem(label=label, desc=desc, rel=rel, case=case))

    owners = tuple(dict.fromkeys(str(c.get("id") or "").strip() for c in cases if str(c.get("id") or "").strip()))
    for c in sorted(cases, key=case_sort_key):
        if c.get("status") in ("PASS", "FAIL", "QUESTION", "BLOCKED"):
            for rel in results.case_evidence_paths(run_dir, c, names, owners):
                label, desc = _case_desc(c["id"], c.get("status"), rel)
                add(rel, label, desc, case=str(c["id"]))
    for b in bugs:
        for rel, what in _bug_files(b, run_dir, names):
            add(
                rel,
                what[:1].lower() + what[1:],
                f"{what} for {b.get('id') or bug_draft.name(b, run_dir) or 'untitled'}",
            )
    return out


def _link_text(v):
    """Text for a link's brackets, escaped: a `[` or `]` in it would end the link."""
    return md.one_line(v).replace("[", "\\[").replace("]", "\\]")


def ev_link(item: EvidenceItem):
    """The file linked by what it is: `[screenshot](evidence/TC-2.png)`."""
    return f"[{_link_text(item.label)}]({quote(item.rel)})"


def all_cases(rep: Report):
    """Every case REPORT.md lists, in id order: those of this folder's runs and the passes kept from an earlier build."""
    return sorted(rep.folder.cases + rep.prior_all, key=case_sort_key)


# ---------- outcome, disposition, confidence (docs/GUIDE.md, Reading REPORT.md); a ticket's are results.ticket_verdict's
def unrun(rep: Report):
    """Nothing has run yet: an analysis, a plan, or a folder no run file reported to (an unreadable one did). The impact
    map was read with or without results on that rule (report._gather): it is said once."""
    return not rep.impact.ran


def explore_outcome(rep: Report):
    """The Outcome of a folder with no ticket (an exploration): a failure or a serious confirmed bug fails it, a blocked
    or unreadable run blocks it, an unfinished run, an unanswered case or an open BLOCKING question leaves it
    inconclusive (as a ticket's verdict reads them: before a lesser bug, found by audit), a lesser bug leaves it partly
    passed. A [HIGH] or [LOW] question lowers no outcome, as it lowers no Confidence (results' folder scope)."""
    word = lambda r: results.first_word(r.get("status"))
    cases, bugs = rep.folder.cases, rep.folder.bugs
    if any(c["status"] == "FAIL" for c in cases) or any(results.is_serious(b) for b in bugs):
        return "Failed"
    if rep.unread or any(word(r) == "blocked" for _, r in rep.runs) or any(c["status"] == "BLOCKED" for c in cases):
        return "Blocked"
    unsure = any(c["status"] in ("QUESTION", "NOT_RUN") for c in cases) or any(
        x.question is not None and not x.question["resolved"] and x.rank == 0 for x in rep.questions
    )
    if not rep.runs or unsure or any(word(r) != "completed" for _, r in rep.runs):
        return "Inconclusive"
    return "Partially Passed" if bugs else "Passed"


def folder_outcome(rep: Report):
    """The folder's QA Status or Outcome: its one ticket's QA Status, the worst of several tickets', an exploration's
    Outcome, Blocked for a ticket folder whose plan.json can't be read; while nothing has run, `Not planned yet` (an analysis) or `Not tested yet`."""
    if unrun(rep):
        return NOT_PLANNED_YET if rep.kind == "analysis" else NOT_TESTED_YET
    if rep.tickets:
        return min((rep.info[t["key"]].verdict.qa_status for t in rep.tickets), key=QA_STATUSES.index)
    return "Blocked" if rep.lost else explore_outcome(rep)  # as the inbox and the index say it (results.ticket_state)


def reason_ids(rep: Report, kind):
    """The ids of the folder's reason (results.Reason) of `kind`, [] without one: a caveat's cases, ACs, signals."""
    return next((r.ids for r in rep.reasons if r.kind == kind), [])


# ---------- the head: the title and the status line
def build_text(rep: Report):
    """The build under test as the Jira comment says it (an unknown one in words), with the fix version's release names;
    `Not run yet` before any run."""
    if not rep.runs:
        return "Not run yet"
    builds = (
        rep.info[rep.tickets[0]["key"]].verdict.builds
        if rep.single
        else sorted({core.norm_build(r.get("build")) for _, r in rep.runs})
    )
    return build_said(builds, rep.releases)


def title(rep: Report):
    """`# PROJ-1 — Speed limit form` (the key linked under a valid jiraBaseUrl); else the plan's title or the folder's."""
    if rep.single:
        t = rep.tickets[0]
        return f"# {ticket_link(t['key'], rep.folder.cfg)}" + (
            f" — {md.heading(t['summary'])}" if t.get("summary") else ""
        )
    keys = ", ".join(t["key"] for t in rep.tickets)
    return f"# {md.heading(rep.folder.plan.get('title') or keys or rep.folder.run_dir.name)}"


def _what_waits(rep: Report):
    """What an unrun folder holds, for its status line: `test plan ready, 9 cases`, `ticket analysis, 5 acceptance
    criteria`."""
    if rep.kind == "analysis":
        return "ticket analysis, " + criteria(sum(len(results.entries(t, "acs")) for t in rep.tickets))
    n = len(all_cases(rep))
    return f"test plan ready, {plural(n, 'case')}" if n else "no test plan yet"


def _passed(cases):
    """`1 of 3 tests passed`."""
    return _passed_of(sum(c["status"] == "PASS" for c in cases), len(cases))


def _passed_of(passed, total):
    return f"{passed} of {plural(total, 'test')} passed"


def _ticket_passed(rep: Report, t):
    """A ticket's `1 of 3 tests passed`, as its verdict (and the handoff) counts them: its own tests, a pass kept from
    an earlier build among them (#187)."""
    v = rep.info[t["key"]].verdict
    return _passed_of(v.passed, v.total)


def head(rep: Report):
    """The result line under the title: the QA Status or Outcome, how many tests passed and how many bugs were found
    (an unrun folder: `Not tested yet` or `Not planned yet` and what waits); then build, environment, browser, the
    tenant and role the runs ran as, and the date."""
    outcome = folder_outcome(rep)
    if unrun(rep):
        first = [f"**{outcome}**", md.one_line(_what_waits(rep))]
    else:
        n = len(rep.folder.bugs)
        cases = all_cases(rep)
        ac_tested = sum(rep.info[t["key"]].verdict.acs_tested for t in rep.tickets)
        ac_total = sum(rep.info[t["key"]].verdict.acs_total for t in rep.tickets)
        ac_bit = [f"Tested {ac_tested} of {ac_total} ticket ACs"] if ac_total else []
        said = _ticket_passed(rep, rep.tickets[0]) if rep.single else _passed(cases)  # one ticket: its verdict's
        first = [f"**{outcome}**", *([said] if cases else []), *ac_bit, plural(n, "bug") if n else "no bugs"]
    url, browser = env_parts(rep.folder.plan, rep.runs)
    env = [
        f"Build {build_text(rep)}" if rep.runs else "",
        url,
        browser,
        ran_as(rep.runs),
        rep.folder.date,
    ]
    second = " · ".join(md.one_line(scrub.redact(x)) for x in env if x)
    return [" · ".join(first), *([("\\" if second[:1] in "#`~>-+*=_" else "") + second] if second else [])]


# ---------- What to do next: the reader's to-do list, the most urgent first
def _ticket_cases(rep: Report, t):
    i = rep.info[t["key"]]
    return sorted(i.mine + i.prior, key=case_sort_key)


def _unapproved(rep: Report):
    """A line for each run that changed app data it was approved to leave alone."""
    out = []
    for target, c in rep.changed:
        if c and c["unapproved"]:
            what = "; ".join(c["unapproved_said"]) or f"{plural(len(c['calls']), 'kind')} of call that can change data"
            out.append(f"The run on {target} changed app data without approval ({what}): check the app's data.")
    return out


def _needed(rep: Report):
    """What to do next (before testing, for an unrun folder), one line each: each defect to fix, the questions to
    answer, what each blocked reason's tests need, the tests to run, a run to re-run; as results decided them."""
    open_qs = [x for x in rep.questions if x.question is not None and not x.question["resolved"]]
    if unrun(rep):
        asked = [x.id for x in open_qs if x.rank < 2]
        out = [f"Answer {_and(asked)}."] if asked else []
        out += [f"Add a test for {a}." for a in reason_ids(rep, "uncovered ac")]
        out += [f"Add a test for {place(x.entry)}." for x in rep.impact.uncovered]
        return out
    out = []
    if rep.lost:
        plan = run_folder.plan(rep.folder.run_dir).relative_to(rep.folder.run_dir)
        out.append(f"Restore or fix {plan}: it could not be read, so {rep.lost} has no verdict.")
    keys = {t["key"] for t in rep.tickets}
    for b, owners in zip(rep.folder.bugs, rep.owners, strict=True):
        if keys and not keys & set(owners):  # a bug no ticket of the folder owns asks nothing of its sign-off
            continue
        found = ", ".join(disp_id(c["id"]) for c in _found_by(rep, b))
        ref, said = " ".join(results.bug_in_line(b).split()), bug_draft.name(b, rep.folder.run_dir)
        named = ref + (f" ({said})" if said and said != ref else "")
        if results.first_word(b.get("classification")) == "suspected":
            out.append(f"Confirm or rule out {named} (suspected).")
        else:
            out.append(f"Fix {named}" + (f", then retest {found}." if found else "."))
    explained = {disp_id(c["id"]) for b in rep.folder.bugs for c in _found_by(rep, b)}
    if unexplained := [
        disp_id(c["id"]) for c in rep.folder.cases if c["status"] == "FAIL" and disp_id(c["id"]) not in explained
    ]:
        out.append(f"Find out why {_and(unexplained)} failed, then retest {'it' if len(unexplained) == 1 else 'them'}.")
    # the open blocking questions, the ones a test waits on whatever their rank (#184) and the tests' own, in order
    waited = {results.asked_by(c, rep.questions) for c in rep.folder.cases if c["status"] == "QUESTION"}
    blocking = [
        x.id
        for x in rep.questions
        if x.case is not None
        or (x.question is not None and not x.question["resolved"] and (x.rank == 0 or x.id in waited))
    ]
    out += [f"Answer {_and(blocking)}."] if blocking else []
    by_reason: dict[str, list[str]] = {}
    for c in rep.folder.cases:
        if c["status"] == "BLOCKED":
            by_reason.setdefault(core.block_reason(c.get("blocked_by")), []).append(disp_id(c["id"]))
    out += [sentence(BLOCKED_FIX[r].format(_and(ids))) for r, ids in by_reason.items()]
    if not_run := [disp_id(c["id"]) for c in rep.folder.cases if c["status"] == "NOT_RUN"]:
        out.append(f"Run {_and(not_run)}.")
    for r in rep.reasons:
        if r.kind == "run blocked":
            out.append(f"Clear what stopped the run on {r.ids[0] if r.ids else r.file}, then run it again.")
        elif r.kind in ("run unfinished", "run unknown"):  # it did not finish, or gave no status read as an end
            out.append(f"Finish or re-run the run on {r.ids[0] if r.ids else r.file}.")
    out += [f"Fix or remove {x}: it could not be read, so its results are not counted." for x in rep.unread]
    out += [f"Add a test for {a}, then run it." for a in reason_ids(rep, "uncovered ac")]
    for c in results.unowned(rep.folder.cases, rep.folder.keys):  # no ticket passes while one does not
        cid, said = disp_id(c["id"]), results.ticket_said(c)
        out.append(
            f'Fix {cid}\'s ticket in the test plan: "{said}" names no ticket of this plan.'
            if said
            else f"Give {cid} a ticket in the test plan: it names none."
        )
    for t in rep.tickets:  # what else keeps a ticket from passing, beside a test that did not
        v, key = rep.info[t["key"]].verdict, t["key"]
        for r in v.blocked:
            if r.kind == "no cases":
                out.append(f"Add tests for {key}: it has none.")
            elif r.kind == "repeated id":
                out.append(f"Give {_and(r.ids)} their own ids in the plan: their results can't be told apart.")
        if no_id := sum(r.gap == "no id" for r in v.acs):
            out.append(f"Give {key}'s {criteria(no_id)} an id, so a test can cover {'it' if no_id == 1 else 'them'}.")
        for ac in v.acs:
            if ac.omitted:
                out.append(f"Add {disp_id(ac.id)} to {key}'s test plan (omitted from the plan).")
        if v.drift:
            out.append(f"Update the plan to {key}'s changed requirements, then retest it.")
    return list(dict.fromkeys(out))


def _and(ids):
    return ids[0] if len(ids) == 1 else ", ".join(ids[:-1]) + f" and {ids[-1]}"


def next_section(rep: Report, t=None):
    if not rep.folder.plan and not rep.runs:
        return [md.paragraph("Nothing recorded yet: no plan and no test run in this folder.")]
    items = [*_unapproved(rep), *_needed(rep)]
    return [numbered([md.paragraph(x) for x in items])] if items else []


RUN_KINDS = {
    "explore": "explored",
    "spot-check": "spot-check",
    "ticket": "ticket run",
    "precheck": "precheck",
}  # a run's mode, in words


def explored_section(rep: Report, t):
    """An exploration's charter, then each page explored, how its run ended and its explorer's summary of it, in place
    of The ticket."""
    if rep.tickets or t is not None or not (rep.runs or rep.folder.plan.get("objective")):
        return []
    blocks = [md.paragraph(x)] if (x := plan_file.text(rep.folder.plan.get("objective"))) else []
    pages = [
        f"{r.get('target') or name} ({RUN_KINDS.get(core.as_text(r.get('mode')).strip(), 'explored')}, "
        f"{' '.join(core.as_text(r.get('status') or 'no status').split()).lower()})"
        + (f": {sentence(said)}" if (said := " ".join(core.as_text(r.get("summary")).split())) else "")
        for name, r in rep.runs
    ]
    return blocks + ([_items(pages)] if pages else [])


# ---------- Tests (per ticket): after a run a table of every test, its result and why it did not pass, and its
# screenshot, then each test's steps; before a run each test's steps and expected result
LEGEND = "Failed: the app did something wrong. Blocked: the test could not finish, so that part is not checked."
RESULT_CELL = {
    "PASS": "✅ Passed",
    "FAIL": "❌ Failed",
    "BLOCKED": "⛔ Blocked",
    "NOT_RUN": "Not run",
    "QUESTION": "❓ Unclear",
}
TESTS_HEAD = ("Test", "Result", "Expected", "Actual", "Screenshot")


# ---------- Acceptance criteria: each of the ticket's criteria once, with its text, its result and the tests behind it
AC_ICON = {"Met": "✅", "Not Met": "❌", "Partially Met": "⚠️", "Requires Clarification": "❓"}  # Tests' icons


def _ac_result(rep: Report, r: results.AcResult) -> tuple[str, str]:
    """(icon, what decided it) of one criterion, in the Tests table's words: before a run the tests that cover it."""
    ids = lambda xs: _and([disp_id(x) for x in xs])
    if r.excluded_reason and r.status != "Not Met":  # a test of it ran and failed: Not Met wins (#185)
        return "⏭️", f"Not tested: {r.excluded_reason}"
    if r.gap == "no id":
        return "⏭️", "Not tested: it has no id, so no test can cover it"
    if not r.cases:
        return "⏭️", "No test yet" if rep.kind == "analysis" else "Not tested: no test covers it"
    if unrun(rep):
        return "", f"Tested by {ids(r.cases)}"
    if r.status == "Met":
        return "✅", f"Passed: {ids(r.cases)}"
    if r.status == "Not Met":
        bugs = [x for b in r.bugs if (x := bug_label(b))]
        excluded = f" (excluded: {r.excluded_reason.rstrip('.')})" if r.excluded_reason else ""
        return "❌", "Failed: " + ids(r.failed + [b for b in bugs if b not in r.failed]) + excluded
    if r.status == "Partially Met":
        stuck = {c for c, _ in r.stuck}
        passed = [c for c in r.cases if c not in stuck and c not in r.prior and c not in r.failed]
        why = [f"{ids(passed)} passed"] if passed else []
        why += [f"{disp_id(c)} {RESULT_SAID.get(st, 'not run')}" for c, st in r.stuck]
        why += [f"{ids(r.prior)} passed on an earlier build only"] if r.prior else []
        why += [f"{x} found" for b in r.bugs if (x := bug_label(b))]
        why += ["the ticket changed after the plan"] if r.drift else []
        return "⚠️", "Partly met: " + "; ".join(why or [ids(r.cases)])
    if r.status == "Requires Clarification":
        return "❓", "Unclear: see " + ids(r.questions or r.asked)
    said = [f"{disp_id(c)} {RESULT_SAID.get(st, 'not run')}" for c, st in r.stuck]
    return ("⛔" if any(st == "BLOCKED" for _, st in r.stuck) else "⏭️"), "Not checked: " + ", ".join(said)


def acs_section(rep: Report, t):
    """A ticket's acceptance criteria, one line each: `✅ **AC-1** <its text> Passed: TC-1.`; before a run the tests
    that cover each, and in an analysis `No test yet.`"""
    if t is None:
        return []
    lines = []
    for r in rep.info[t["key"]].verdict.acs:
        icon, said = _ac_result(rep, r)
        text = plan_file.text(r.ac.get("text"))
        head = " ".join(x for x in (icon, f"**{md.cell(disp_id(r.id) or 'No id')}**", md.cell(sentence(text))) if x)
        lines.append(f"- {head} {md.cell(sentence(said))}")
    return [bullets(lines)] if lines else []


def _ac_or_place(rep: Report, c):
    """What a case checks: its ACs, else the affected locations it covers, else ''."""
    acs = sorted(results.case_acs(c), key=lambda a: [int(x) if x.isdigit() else x for x in re.split(r"(\d+)", a)])
    if acs:
        return ", ".join(map(disp_id, acs))
    if c.get("ticket") and not any(results.owns(k, c) for k in rep.folder.keys):
        return disp_id(results.ticket_said(c))
    return ", ".join(place(x.entry) for x in rep.impact.locations if str(c["id"]) in {str(k["id"]) for k in x.cases})


def _test_name(rep: Report, c):
    """`TC-2 Reject 131 (AC-2)`: the test's id, its title and what it checks."""
    checks = _ac_or_place(rep, c)
    return " ".join(x for x in (disp_id(c["id"]), plan_file.text(c.get("title")), f"({checks})" if checks else "") if x)


def result_cell(c):
    """A test's Result: `✅ Passed`, `❌ Failed`, ...; an assumption-judged result appends `(on assumption Q1)`;
    a pass kept from an earlier build appends `(build 1.41)`."""
    word = RESULT_CELL[c["status"]]
    if qid := results.case_assumption(c):
        word = f"{word} (on assumption {qid})"
    return f"{word} (build {c.get('build') or core.UNKNOWN})" if c.get("prior") or c.get("kept") else word


def _actual(rep: Report, c):
    """A test's Actual: what it saw, plain (report_blocks.actual_said), an unclear one sent to the question it waits
    on (results.asked_by: its own, or the open one it asks, #184), each question its text names by the report's id."""
    qid = results.asked_by(c, rep.questions) if c["status"] == "QUESTION" else ""
    said = actual_said(c, qid, question_ids(c, rep.questions))
    same = lambda s: re.sub(r"\W+", " ", s).strip().lower()
    expected = sentence(plan_file.text(c.get("expected")))  # without its source (#188)
    return "" if c["status"] == "PASS" and same(said) == same(expected) else said  # a pass that saw it: said once


def _expected(c):
    """A test's Expected: its expected result, and where it comes from when it is no AC."""
    if not (expected := plan_file.text(c.get("expected"))):
        return ""
    source = " ".join(core.as_text(c.get("expected_source")).split())
    return sentence(expected) + (f" (source: {source})" if source else "")


def _screenshot(rep: Report, c):
    """A test's Screenshot cell: the registry's files whose row is this test's (the first to cite one), its capture
    error when it has none."""
    shown = [
        ev_link(x) + (" (not highlighted)" if is_plain_screenshot(rep.folder.run_dir, c, x.rel) else "")
        for x in rep.evidence
        if x.case and x.case == str(c["id"])
    ]
    err = core.as_text(c.get("evidence_error")).strip()
    if err and not shown:
        shown = [md.cell(f"capture failed: {err}")]
    return md.Raw(", ".join(shown))


def _has_steps(c):
    return bool(plan_file.texts(c.get("navigation")) or plan_file.texts(c.get("steps")))


def _case_block(rep: Report, c):
    """One test, folded: `TC-1 title · priority · AC` to open it, then *Why*, *Preconditions*, one numbered list of its
    navigation (how a newcomer reaches the page) then its steps, and, before a run, **Expected** (after one the table's
    Expected column says it)."""
    meta = [core.as_text(c.get("priority")), _ac_or_place(rep, c)]
    head = " ".join(x for x in (disp_id(c["id"]), core.as_text(c.get("title"))) if x)
    blocks = []
    blocks += [f"*Why:* {md.cell(why)}"] if (why := plan_file.text(c.get("rationale"))) else []
    blocks += [f"*Preconditions:* {md.cell(pre)}"] if (pre := plan_file.text(c.get("prerequisites"))) else []
    steps = c.get("steps")
    listed = plan_file.texts(c.get("navigation")) + (plan_file.texts(steps) if isinstance(steps, list) else [])
    if listed:
        blocks.append("\n".join(f"{i}. {md.paragraph(x)}" for i, x in enumerate(listed, 1)))
    if steps and not isinstance(steps, (list, dict)):
        blocks.append(md.paragraph(steps))
    if unrun(rep) and (expected := _expected(c)):
        blocks.append(f"**Expected:** {md.cell(expected)}")
    summary = md.summary(" · ".join(x.strip() for x in (head, *meta) if x.strip()))
    return ["\n\n".join([f"<details><summary>{summary}</summary>", *blocks, "</details>"])]


def _cases_of(rep: Report, t):
    """The cases listed under ticket `t` (every case of an exploration or of the one ticket); several tickets: its
    own, a shared case under the first of its tickets only (_shared_elsewhere), and under the first ticket those of
    no plan ticket."""
    if not rep.multi:
        return all_cases(rep)
    mine = [c for c in _ticket_cases(rep, t) if c not in _shared_elsewhere(rep, t)]
    if t is rep.tickets[0]:
        mine += [c for c in all_cases(rep) if not any(results.owns(k, c) for k in rep.folder.keys)]
    return sorted(mine, key=case_sort_key)


def _shared_elsewhere(rep: Report, t):
    """Ticket `t`'s own cases listed under an earlier ticket they are shared with (results.case_tickets, the plan's
    order): each test is listed once."""
    return [c for c in _ticket_cases(rep, t) if results.case_tickets(c)[:1] not in ([], [t["key"]])]


def _shared_said(rep: Report, t):
    """`Shared with PROJ-1, and listed there: TC-3.` for each earlier ticket `t`'s shared cases are listed under."""
    by: dict[str, list[str]] = {}
    for c in _shared_elsewhere(rep, t):
        by.setdefault(results.case_tickets(c)[0], []).append(disp_id(c["id"]))
    return [md.paragraph(f"Shared with {k}, and listed there: {_and(ids)}.") for k, ids in by.items()]


def _not_counted(rep: Report, t, cases):
    """`Not counted for PROJ-1: TC-3, which names no ticket of this plan.`: the tests listed under ticket `t` that its
    count leaves out (#187); none in an exploration."""
    if t is None:
        return []
    own = {c["id"] for c in _ticket_cases(rep, t)}
    if not (apart := [disp_id(c["id"]) for c in cases if c["id"] not in own]):
        return []
    which = "which names" if len(apart) == 1 else "which name"
    return [md.paragraph(f"Not counted for {t['key']}: {_and(apart)}, {which} no ticket of this plan.")]


def tests_section(rep: Report, t):
    """A ticket's tests: before a run each one's steps and expected result; after one, beside other tickets its QA
    Status and count first, the tests listed here that its count leaves out, the legend over a failed or blocked test,
    one row per test, then the steps of each test that has any; beside other tickets, the cases it shares listed under
    an earlier one named last."""
    cases = _cases_of(rep, t)
    shared = _shared_said(rep, t) if rep.multi else []
    if unrun(rep):
        return [x for c in cases for x in _case_block(rep, c)] + shared
    blocks: list[str] = []
    if rep.multi and t is not None:
        v = rep.info[t["key"]].verdict
        said = _ticket_passed(rep, t) if cases or shared else "no tests"
        ac_part = f" · Tested {v.acs_tested} of {v.acs_total} ticket ACs" if v.acs_total else ""
        blocks = [f"**{v.qa_status}** · {said}{ac_part}"]
    blocks += _not_counted(rep, t, cases)
    if not cases:
        return blocks + shared
    blocks += [md.paragraph(LEGEND)] if any(c["status"] in ("FAIL", "BLOCKED") for c in cases) else []
    rows = [(_test_name(rep, c), result_cell(c), _expected(c), _actual(rep, c), _screenshot(rep, c)) for c in cases]
    steps = [x for c in cases if _has_steps(c) for x in _case_block(rep, c)]
    return blocks + [table(TESTS_HEAD, rows)] + steps + shared


# ---------- Bugs: each bug, what it does and where it was seen, its files
def _found_by(rep: Report, b):
    return results.bug_cases(b, all_cases(rep))


def _where(rep: Report, b):
    """Where a bug was seen, the tests that found it, a re-sighting's `seen before` and its Jira standing
    (bug_standing) worded: a bug filed here or in Jira is `in Jira as` its key; any other standing is not said here."""
    found, bug = _found_by(rep, b), standing(b, rep.folder)
    key, status = bug.jira_key, bug.jira_status
    return [
        f"On {b['route']}" if b.get("route") else "",
        "found by " + _and([disp_id(c["id"]) for c in found]) if found else "",
        "seen before" if bug.seen_before else "",
        (f"in Jira as {key} ({status})" if status else f"in Jira as {key}")
        if bug.standing in ("filed here", "in Jira")
        else "",
    ]


def bug_block(rep: Report, b, owners):
    """`### BUG-1 title · HIGH` (a ticket tag beside other tickets): where, what was expected and what happened, its
    files (the draft among them)."""
    run_dir, bid = Path(rep.folder.run_dir), b.get("id") or ""
    draft = bug_draft.read(bug_draft.file(run_dir, bid)) if bid else bug_draft.parse("")
    found = _found_by(rep, b)
    name = bug_draft.name(b, run_dir) or "untitled"
    tag = ", ".join(owners) if rep.multi and owners else ""
    heading = " · ".join(md.heading(x) for x in (" ".join(x for x in (bid, name) if x), severity(b), tag) if x)
    blocks = [f"### {heading}"]
    where = [x for x in _where(rep, b) if x]
    blocks += [md.paragraph(sentence(", ".join(where)))] if where else []
    expected = draft.expected or (f"what {disp_id(found[0]['id'])} expects" if found else "")
    got = draft.actual or " ".join(core.as_text(b.get("symptom") or (found[0].get("actual") if found else "")).split())
    said = " ".join(f"**{k}:** {md.cell(sentence(v))}" for k, v in (("Expected", expected), ("Got", got)) if v)
    blocks += [said] if said else []
    rels = {rel for rel, _ in _bug_files(b, run_dir, rep.folder.evidence)}
    shown = [  # a file a test's row links already is not linked again
        ev_link(x) + (" (not highlighted)" if is_plain_screenshot(run_dir, b, x.rel) else "")
        for x in rep.evidence
        if x.rel in rels and not x.case
    ]
    return blocks + ([f"Files: {', '.join(shown)}"] if shown else [])


def signal_lines(triaged):
    """The browser errors no bug explains, each with its count, and the third-party ones counted."""
    unexplained = [(route, key, n) for route, (sig, _) in triaged for key, n in sig]
    third = sum(n for _, (_, n) in triaged)
    cut = signals.SIGNALS_SHOWN  # a severe one past the cut is listed too: the handoff sends the reader here for it
    shown = unexplained[:cut] + [x for x in unexplained[cut:] if signals.signal_severity(x[1]) == "severe"]
    lines = [f"{route}: {key}" + (f" (×{n})" if n > 1 else "") for route, key, n in shown]
    if len(unexplained) > len(shown):
        lines.append(f"+{len(unexplained) - len(shown)} more in the runs' request and console logs")
    if third:  # a CDN or map-tile failure can still break the page: counted, never mixed with the app's
        lines.append(f"{plural(third, 'failed request')} to sites outside the app (a CDN, map tiles)")
    return lines


def bugs_section(rep: Report, t=None):
    return [x for b, o in zip(rep.folder.bugs, rep.owners, strict=True) for x in bug_block(rep, b, o)]


# ---------- Questions: blocking, high, low, then the resolved ones with their answer, then the inconclusive cases no
# question is about; ids, ranks and tickets as results decided them
def questions_section(rep: Report, t=None):
    items = []
    for e in rep.questions:
        qid, q, c = e.id, e.question, e.case
        owners = ", ".join(e.tickets) if rep.multi else ""  # beside other tickets, every one it counts for
        if q is None:
            tag = f" ({md.cell(owners)})" if owners else ""
            items.append(f"- **{qid}{tag}** {md.cell(case_question(c))}")
            continue
        rank = "resolved" if q["resolved"] else QUESTION_RANK[e.rank]
        rank += f", {md.cell(owners)}" if owners else ""
        pages = [str(w) for w in q["where"] if str(w).startswith("/")]
        lines = [f"- **{qid} ({rank})** {md.cell(sentence(results.question_said(q)))}"]
        lines[0] += f" Raised on {md.cell(', '.join(pages))}." if pages else ""
        if q["resolved"]:
            answer = "; ".join(x for x in (q["answer"], q.get("resolution_impact")) if x)
            lines += [f"  *Answer:* {md.cell(sentence(answer))}"] if answer else []
        elif x := q.get(
            "assumption"
        ):  # what the tests rest on; why it matters only when nothing is assumed (two lines at most)
            lines += [f"  *Assumed for now:* {md.cell(sentence(x))}"]
        elif x := q.get("resolution_impact"):
            lines += [f"  *Why it matters:* {md.cell(sentence(x))}"]
        items.append("\n".join(lines))
    return [bullets(items)] if items else []


# ---------- Not checked: what this testing did not establish, with why
def not_covered(rep: Report):
    """What this testing did not establish, one plain line each (display ids, unescaped)."""
    tag = lambda t: f"{t['key']}: " if rep.multi else ""
    out = [NOTHING_RAN] if unrun(rep) and (rep.folder.plan or rep.runs) else []
    out += [
        f"Out of scope: {tag(t)}{x}"
        for t in rep.tickets
        for x in plan_file.texts(_dict(t.get("plan")).get("out_of_scope"))
    ]
    items = [x for _, r in rep.runs for x in results.not_tested(r)]
    out += [f"Out of scope: {x}" for cat, x in items if cat == "out_of_scope"]
    out += [f"Not done on purpose (safety): {x}" for cat, x in items if cat == "safety"]
    out += [f"{NOT_TESTED_SAID[cat]}: {x}" for cat, x in items if cat in NOT_TESTED_SAID]
    for t in rep.tickets:  # a criterion not tested is said once, in Acceptance criteria
        if drift := rep.info[t["key"]].verdict.drift:
            out.append(f"{t['key']}'s requirements changed after the plan: {drift.detail or DRIFT_UNSAID}.")
    kept = {c["id"]: c for c in rep.prior_all}
    out += [
        f"{disp_id(i)} passed on build {kept[i].get('build') or core.UNKNOWN} and was not re-run on this build."
        for i in reason_ids(rep, "prior")
    ]
    if any(r.kind == "unknown build" for r in rep.reasons):
        out.append("The build under test is unknown: no run could read it.")
    for r in rep.reasons:
        where = r.ids[0] if r.ids else r.file
        if r.kind == "run blocked":
            out.append(sentence(f"The run on {where} ended blocked" + (f": {r.detail}" if r.detail else "")))
        elif r.kind in ("run unfinished", "run unknown"):
            out.append(f"The run on {where} did not finish ({r.detail}).")
    out += [f"{x} could not be read: its results are not counted." for x in rep.unread]
    out += [
        f"Problem reading this folder: {sentence(w)}"
        for w in rep.warnings
        if not any(w.startswith(f"{x} ") for x in rep.unread)  # said above
    ]
    out += [
        f"{disp_id(c['id'])} {results.LOST_WORD.get(c['status'], 'not run')} but names no ticket of the plan, so no "
        "ticket can pass until it does."
        for c in results.unowned(rep.folder.cases, rep.folder.keys)
    ]
    if not unrun(rep):
        out += [f"No screenshot: {_and(ids)}." for ids in [reason_ids(rep, "no evidence")] if ids]
    if (items := rep.impact.locations) and not unrun(rep):
        checked = sum(x.status == "verified" for x in items)
        out.append(f"Checked {checked} of {plural(len(items), 'place')} the change touches.")
    for x in items:
        note = location_said(x, rep.folder.bugs)[1]
        if x.status == "excluded":
            out.append(f"{place(x.entry)}: left out: {sentence(x.excluded)}")
        elif x.status == "uncovered":
            out.append(f"{place(x.entry)}: " + ("no test yet." if rep.kind == "analysis" else "no test on its page."))
        elif x.status in ("blocked", "not verified") and not unrun(rep):
            out.append(f"{place(x.entry)}: not checked" + (f" ({note})." if note else "."))
    out += [f"Could not confirm: {sentence(g)}" for g in rep.impact.discovery_gaps]
    tested = {core.norm_route(r.get("target")) for _, r in rep.runs if r.get("target")}  # explored or spot-checked
    for lead in results.leads(rep.runs, skip=tested)[:10]:
        what = " ".join(y for y in (lead["route"], plan_file.text(lead.get("target"))) if y)
        out.append(
            sentence(f"Not followed up: {what}" + (f": {why}" if (why := plan_file.text(lead.get("reason"))) else ""))
        )
    return out


def not_covered_section(rep: Report, t=None):
    """Not checked: one line each, then the browser errors no bug explains, one line, its errors listed under it."""
    items = [f"- {md.paragraph(x)}" for x in not_covered(rep)]
    if lines := signal_lines(rep.triaged):
        items.append("- Browser errors no bug explains:\n" + "\n".join(f"  - {md.paragraph(x)}" for x in lines))
    return [bullets(items)] if items else []


# (title, builder, per ticket): the canonical order. A per-ticket builder takes (rep, ticket), the ticket None in an
# exploration; `report` heads each with `## <title>`, and beside other tickets `## <title>: <KEY>`.
SECTIONS = (
    ("What to do next", next_section, False),
    ("Acceptance criteria", acs_section, True),
    ("Pages explored", explored_section, True),
    ("Tests", tests_section, True),
    ("Bugs", bugs_section, False),
    ("Questions", questions_section, False),
    ("Not checked", not_covered_section, False),
)
