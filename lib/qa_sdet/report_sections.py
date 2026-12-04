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

from . import core, md, results, scrub, signals, workspace
from .report_blocks import (
    _ID_RE,
    CASE_WORD,
    DRIFT_UNSAID,
    KEPT_VERB,
    QUESTION_RANK,
    RESULT_SAID,
    Folder,
    TicketResult,
    ac_note,
    ac_word,
    bug_title,
    bullets,
    case_sort_key,
    cover_said,
    criteria,
    disp_id,
    extra_bug_pngs,
    filing_doubt,
    flat_value,
    has_image,
    is_plain_screenshot,
    jira_of,
    location_said,
    overview,
    place,
    plural,
    question_said,
    ran_as,
    severity,
)
from .report_blocks import texts as _texts

TYPE_CHECKING = False  # mypy reads it as True (pyproject always_true): typing stays out of the import path
if TYPE_CHECKING:  # NOSONAR
    from typing import Any

    from .contracts import JsonObj
    from .impact_map import ImpactMap, Location


# ---------- records, display ids, evidence, outcome; then the head and one builder per section.
# A builder returns the section's blocks, [] when it has nothing to say; `report` gives each that has a heading.
OUTCOMES = ("Failed", "Blocked", "Inconclusive", "Partially Passed", "Passed")  # worst first
DISPOSITIONS = ("Reopen", "Further Investigation", "Retest", "Close", "No Action Required")  # the most to do first
NOT_TESTED_YET = "Not tested yet"  # a plan, or a folder no run reported to yet: no verdict, no outcome (GLOSSARY)
NOT_PLANNED_YET = "Not planned yet"  # an analysis
NOTHING_RAN = "Nothing has run yet."
ROOT_CAUSE_WORDS = ("suspected", "hypothesis", "possible", "likely", "maybe", "perhaps")  # a draft's own hedge
_DRAFT_PARTS = ("steps", "expected", "actual", "impact", "notes")
_REGRESSION_TAGS = frozenset({"regression", "targeted-regression", "targeted regression"})
# a run's not_tested category as Not covered says it (out_of_scope and safety are said as their own lines)
_NOT_TESTED_SAID = {
    "not_reached": "Not reached",
    "needs_setup": "Needs setup this run lacked",
    "heuristic": "Check not run",
    "other": "Not tested",
}


@core.record
class EvidenceItem:
    """One file of the evidence registry: what REPORT.md links where it cites it, `[screenshot](evidence/TC-2.png)`."""

    label: str  # its link text, plain: screenshot, bug draft, repro spec
    desc: str  # what the file is and whose, as plain text
    rel: str  # its path in the run folder, as on disk (quoted when linked)


@core.record
class ParsedDraft:
    """What a bug draft (bugs/BUG-n.md, references/bug-draft.md) says, read for REPORT.md's Defects; '' or [] for a
    part it lacks."""

    title: str  # its `# ` line
    steps: list[str]  # its `## Steps`, one step each, without their numbers
    expected: str  # its `## Expected`, on one line
    actual: str  # its `## Actual`
    impact: str  # its `## Impact`
    notes: str  # its `## Notes`: a possible cause, a hypothesis
    repro: str  # its `**Repro:**` value (2/2)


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
    prior_all: list[JsonObj]  # passes from an earlier build not re-run here, each with its `build` and `prior`
    questions: list[results.Question]  # every question entry, as results decided their ids, ranks and tickets
    reasons: list[results.Reason]  # what leaves the folder's result unsure, its caveats among them (results decided)
    leftovers: list[tuple[str, str, str]]  # (note label, page, what) of the test data a run says is still in the app
    releases: list[str]  # the release names of the one ticket's fix version (releaseTemplates)
    evidence: list[EvidenceItem]  # the evidence registry, in the order Test cases and Defects cite it
    impact: ImpactMap  # the impact map: each affected location's cases and status, and the plan's gaps


def fmt_case_id(cid):
    """A case id for REPORT.md's text, escaped: TC-1."""
    return md.one_line(disp_id(cid))


def id_list(ids):
    """Ids joined for a cell, a run of three or more in a row as one range, its ends joined by an en dash (TC-3 to TC-6)."""
    ids = list(dict.fromkeys(disp_id(i) for i in ids))
    out, k = [], 0
    while k < len(ids):
        m, j = _ID_RE.fullmatch(ids[k]), k
        while m and j + 1 < len(ids) and ids[j + 1] == f"{m.group(1)}-{int(m.group(2)) + j + 1 - k}":
            j += 1
        out.append(f"{ids[k]} – {ids[j]}" if j - k >= 2 else ", ".join(ids[k : j + 1]))
        k = j + 1
    return ", ".join(out)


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


def _sentence(text):
    return f"{text}." if text and text[-1] not in ".!?…:" else text


def _items(lines):
    """A tight bullet list of plain lines, each escaped as a line start."""
    return bullets([f"- {md.paragraph(x)}" for x in lines])


def _bold(text):
    """Escaped text in bold, for a table cell (md.Raw: row() leaves it as it is)."""
    return md.Raw(f"**{md.cell(text)}**")


def parse_bug_draft(path):
    """A bug draft's parts (ParsedDraft), read only: its title, steps, expected and actual result, impact, notes and
    repro count; '' for a part it lacks (a draft from before the format, or no draft)."""
    title, part, parts, repro = "", None, {}, ""
    for line in results.read_text(path).splitlines():
        if line.startswith("# ") and not title:
            title = " ".join(line[2:].split())
        elif line.startswith("## "):
            word = (core.norm(line[3:]).split() or [""])[0]
            part = word if word in _DRAFT_PARTS else None
        else:
            if not repro and (m := re.search(r"\*\*Repro:\*\*\s*([^·\n]+)", line)):
                repro = " ".join(m.group(1).split())
            if part and line.strip():
                parts.setdefault(part, []).append(line.strip())
    body = lambda k: " ".join(" ".join(parts.get(k, [])).split())
    steps = [re.sub(r"^(\d{1,3}[.)]|[-*])\s+", "", x) for x in parts.get("steps", [])]
    return ParsedDraft(
        title=title,
        steps=[x for x in steps if x],
        expected=body("expected"),
        actual=body("actual"),
        impact=body("impact"),
        notes=body("notes"),
        repro=repro,
    )


# ---------- the evidence registry: what a case's row or a defect links, each file once
def _case_files(run_dir, c):
    """Ordered deduplicated non-empty screenshot relative paths for a case (never `.data/raw/*`)."""
    return results.case_evidence_paths(run_dir, c)


def _case_desc(cid, status, rel):
    """(link text, description) of a case's screenshot: `screenshot (zoom)`, `Failure screenshot for TC-2 (zoom)`."""
    base = f"Failure screenshot for {disp_id(cid)}" if status == "FAIL" else f"Screenshot for {disp_id(cid)}"
    stem = Path(rel).stem
    prefix = f"{cid}-"
    slug = stem[len(prefix) :] if stem.startswith(prefix) else ""
    return ("screenshot", base) if not slug else (f"screenshot ({slug})", f"{base} ({slug})")


def _bug_files(b, run_dir=None):
    """(path in the run folder, what it is) of every file a bug may have: its draft, image, extra screenshots, console
    image, video, network capture and repro spec, then the image its `evidence` names (never `.data/raw/*`)."""
    bid = b.get("id") or ""  # BUG-n from results.bug_id: a safe name
    extras = (
        [
            (f"evidence/{p.name}", f"Additional screenshot ({p.stem[len(bid) + 1 :]})")
            for p in extra_bug_pngs(Path(run_dir), bid)
        ]
        if run_dir and bid
        else []
    )
    files = (
        [
            (f"bugs/{bid}.md", "Bug draft"),
            (f"evidence/{bid}.png", "Screenshot"),
            *extras,
            (f"evidence/{bid}-console.png", "Console image"),
            (f"evidence/{bid}.webm", "Video"),
            (f"evidence/{bid}-network.txt", "Network capture"),
            (f"repro/{bid}.spec.ts", "Repro spec"),
        ]
        if bid
        else []
    )
    name = Path(core.as_text(b.get("evidence"))).name  # a name only: never a path out of evidence/
    return files + ([(f"evidence/{name}", "Screenshot")] if name not in ("", ".", "..") else [])


def build_evidence(run_dir, cases, bugs):
    """The evidence registry: each non-empty file an executed case (PASS/FAIL/QUESTION/BLOCKED) or a bug has, once,
    in the order Test cases and Defects cite them. Never registers `.data/raw/*`."""
    run_dir, out, seen = Path(run_dir), [], set()

    def add(rel, label, desc):
        if rel not in seen and has_image(run_dir / rel):  # an empty file (an interrupted capture) is no evidence
            seen.add(rel)
            out.append(EvidenceItem(label=label, desc=desc, rel=rel))

    for c in sorted(cases, key=case_sort_key):
        if c.get("status") in ("PASS", "FAIL", "QUESTION", "BLOCKED") and _ID_RE.fullmatch(str(c.get("id"))):
            for rel in _case_files(run_dir, c):
                add(rel, *_case_desc(c["id"], c.get("status"), rel))
    for b in bugs:
        for rel, what in _bug_files(b, run_dir):
            add(rel, what[:1].lower() + what[1:], f"{what} for {b.get('id') or bug_title(b, run_dir) or 'untitled'}")
    return out


def _link_text(v):
    """Text for a link's brackets, escaped: a `[` or `]` in it would end the link."""
    return md.one_line(v).replace("[", "\\[").replace("]", "\\]")


def ev_link(item: EvidenceItem):
    """The file linked by what it is: `[screenshot](evidence/TC-2.png)`."""
    return f"[{_link_text(item.label)}]({quote(item.rel)})"


def _case_bug_names(rep: Report, c):
    """The bugs a case names, escaped for a table cell: by their draft's number, else by their title."""
    return [
        b["id"] if b.get("id") else md.cell(bug_title(b, rep.folder.run_dir) or "untitled")
        for b in rep.folder.bugs
        if results.bug_refs(b) & results.case_bugs(c)
    ]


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
    or unreadable run blocks it, a lesser bug leaves it partly passed, and an unfinished run or an open question leaves
    it inconclusive."""
    word = lambda r: results.first_word(r.get("status"))
    cases, bugs = rep.folder.cases, rep.folder.bugs
    if any(c["status"] == "FAIL" for c in cases) or any(results.is_serious(b) for b in bugs):
        return "Failed"
    if rep.unread or any(word(r) == "blocked" for _, r in rep.runs) or any(c["status"] == "BLOCKED" for c in cases):
        return "Blocked"
    if bugs:
        return "Partially Passed"
    unsure = any(c["status"] in ("QUESTION", "NOT_RUN") for c in cases) or any(
        x.question is not None and not x.question["resolved"] for x in rep.questions
    )
    if not rep.runs or unsure or any(word(r) != "completed" for _, r in rep.runs):
        return "Inconclusive"
    return "Passed"


def folder_outcome(rep: Report):
    """(Outcome, Recommended Disposition) of the folder: its one ticket's, the worst of several tickets', an
    exploration's; while nothing has run, `Not planned yet` (an analysis) or `Not tested yet`, with no disposition."""
    if unrun(rep):
        return (NOT_PLANNED_YET if rep.kind == "analysis" else NOT_TESTED_YET), ""
    if rep.tickets:
        each = [rep.info[t["key"]].verdict for t in rep.tickets]
        return min((x.outcome for x in each), key=OUTCOMES.index), min(
            (x.disposition for x in each), key=DISPOSITIONS.index
        )
    o = explore_outcome(rep)
    return o, "No Action Required" if o == "Passed" else "Further Investigation"


def _known_builds(rep: Report):
    return [b for _, r in rep.runs if (b := core.norm_build(r.get("build"))) != core.UNKNOWN]


def _ids_say(ids, one, many):
    """`TC-1 has no screenshot`, `TC-1 and TC-3 have no screenshot`: ids with the verb that agrees."""
    ids = [disp_id(x) for x in ids]
    said = ids[0] if len(ids) == 1 else ", ".join(ids[:-1]) + f" and {ids[-1]}"
    return f"{said} {one if len(ids) == 1 else many}"


def reason_ids(rep: Report, kind):
    """The ids of the folder's reason (results.Reason) of `kind`, [] without one: a caveat's cases, ACs, signals."""
    return next((r.ids for r in rep.reasons if r.kind == kind), [])


def _reason_said(r: results.Reason):
    """A reason Confidence is lower, as the status line says it."""
    where = r.ids[0] if r.ids else r.file
    said = {
        "nothing ran": lambda: NOTHING_RAN.rstrip(".").lower(),
        "unread": lambda: "a run file could not be read",
        "run blocked": lambda: f"the run on {where} ended blocked",
        "run unfinished": lambda: f"the run on {where} did not finish",
        "blocking question": lambda: _ids_say(r.ids, "is open and blocking", "are open and blocking"),
        "inconclusive": lambda: _ids_say(r.ids, "is inconclusive", "are inconclusive"),
        "severe signal": lambda: "server errors no defect explains",
        "prior": lambda: _ids_say(r.ids, "passed", "passed") + " on an earlier build only",
        "unknown build": lambda: "the build is unknown",
        "uncovered ac": lambda: _ids_say(r.ids, "has no case", "have no case"),
        "drift": lambda: "the requirements changed after the plan",
        "suspected": lambda: f"{where} is suspected, not confirmed",
        "doubted": lambda: f"{where} rests on a doubted check",
        "no evidence": lambda: _ids_say(r.ids, "has no screenshot", "have no screenshot"),
        "not run": lambda: _ids_say(r.ids, "did not run", "did not run"),
        "discovery gap": lambda: "the dependency trace could not confirm every place",
    }
    return said[r.kind]()


def confidence(rep: Report, outcome):
    """(Low, Medium or High, its main reason in one clause), as results.confidence decides it from the folder's
    reasons and its outcome."""
    c = results.confidence(rep.reasons, outcome == "Passed")
    if c.reasons:
        return c.level, _reason_said(c.reasons[0])
    return "High", "every case ran on a known build, with its evidence" if rep.folder.cases else "every run finished"


# ---------- the head: the title and the status line
def _env_parts(plan, runs):
    """(the app's URL, the browsers the runs used): plan.json is written before any browser opens, so the runs win."""
    env = _dict(plan.get("env"))
    renvs = [r["env"] for _, r in runs if isinstance(r.get("env"), dict)]
    used = ", ".join(sorted({str(e["browser"]) for e in renvs if e.get("browser")})) or str(env.get("browser") or "")
    return str(env.get("url") or (renvs[0].get("url") if renvs else "") or ""), used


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
    known = [b for b in builds if core.norm_build(b) != core.UNKNOWN]
    base = ", ".join(known) + (" (plus an unknown build)" if len(known) < len(builds) else "") if known else "Unknown"
    return f"{base} ({', '.join(rep.releases)})" if rep.releases else base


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


def head(rep: Report):
    """The status line under the title: the outcome, confidence with its main reason and the recommended next step
    (an unrun folder: `Not tested yet` or `Not planned yet` and what waits); then build, environment, browser, the
    tenant and role the runs ran as, and the date."""
    outcome, disposition = folder_outcome(rep)
    if unrun(rep):
        first = [f"**{outcome}**", md.one_line(_what_waits(rep))]
    else:
        level, why = confidence(rep, outcome)
        first = [f"**{outcome}**", md.one_line(f"Confidence: {level} ({why})"), f"Recommended: {disposition.lower()}"]
    url, browser = _env_parts(rep.folder.plan, rep.runs)
    env = [
        f"Build {build_text(rep)}" if rep.runs else "",
        url,
        ", ".join(b[:1].upper() + b[1:] for b in browser.split(", ")) if browser else "",
        ran_as(rep.runs),
        rep.folder.date,
    ]
    second = " · ".join(md.one_line(scrub.redact(x)) for x in env if x)
    return [" · ".join(first), *([("\\" if second[:1] in "#`~>-+*=_" else "") + second] if second else [])]


# ---------- Summary
def _counts(cases):
    """`1 of 2 cases passed and 1 failed`: the passes, then each other result that has a case."""
    n = lambda s: sum(c["status"] == s for c in cases)
    rest = [f"{n(s)} {w}" for s, w in RESULT_SAID.items() if s != "PASS" and n(s)]
    said = f"{n('PASS')} of {plural(len(cases), 'case')} passed"
    return said + (
        ", " + ", ".join(rest[:-1]) + " and " + rest[-1] if len(rest) > 1 else f" and {rest[0]}" if rest else ""
    )


def _ticket_cases(rep: Report, t):
    i = rep.info[t["key"]]
    return sorted(i.mine + i.prior, key=case_sort_key)


def _lead(rep: Report):
    """The Summary's first sentences: what was tested, the counts and the result in words."""
    plan = rep.folder.plan
    if not plan and not rep.runs:
        return "Nothing recorded yet: no plan and no test run in this folder."
    n_ac = sum(len(results.entries(t, "acs")) for t in rep.tickets)
    items = rep.impact.locations
    places = f" and {plural(len(items), 'affected location')}" if items else ""
    if rep.kind == "analysis":
        return f"The analysis found {criteria(n_ac)}{places}. No cases are planned yet."
    if unrun(rep):
        covered = sum(x.status == "covered" for x in items)
        said = cover_said(len(all_cases(rep)), n_ac, n_ac - len(reason_ids(rep, "uncovered ac")), len(items), covered)
        return f"The plan's {said}. {NOTHING_RAN}"
    on = f" on build {build_text(rep)}" if _known_builds(rep) else ""
    if rep.single:
        t = rep.tickets[0]
        met = sum(r.status == "Met" for r in rep.info[t["key"]].verdict.acs)
        lead = f"{_counts(_ticket_cases(rep, t))}{on}." + (f" {met} of {criteria(n_ac)} met." if n_ac else "")
        return " ".join(x for x in (lead, _in_words(rep, t)) if x)
    if rep.multi:
        return f"{plural(len(rep.tickets), 'ticket')} tested{on}."
    pages = ", ".join(dict.fromkeys(str(r.get("target") or name) for name, r in rep.runs)) or "no page yet"
    cases = f" {_counts(rep.folder.cases)}." if rep.folder.cases else ""
    return f"Explored {pages}{on}: {plural(len(rep.folder.bugs), 'defect')} found.{cases}"


def _in_words(rep: Report, t):
    """The result in words: what each confirmed defect does, and the ACs left not met; '' when there are neither."""
    unmet = [disp_id(r.id) for r in rep.info[t["key"]].verdict.acs if r.id and r.status == "Not Met"]
    said = []
    for b in rep.folder.bugs:
        if results.first_word(b.get("classification")) != "suspected":
            ref, title = results.bug_ref(b), md.one_line(bug_title(b, rep.folder.run_dir)).rstrip(".")
            said.append(f"{title} ({ref}, {severity(b)})" if title and title != ref else f"{ref} ({severity(b)})")
    tail = f"{_and(unmet)} {'is' if len(unmet) == 1 else 'are'} not met" if unmet else ""
    return _sentence("; ".join(said) + (f", so {tail}" if said and tail else tail))


def _ticket_lines(rep: Report):
    """Several tickets: each one's outcome and counts, a line each."""
    return [
        f"- {ticket_link(t['key'], rep.folder.cfg)}"
        + (f" {md.one_line(t['summary'])}" if t.get("summary") else "")
        + f": **{rep.info[t['key']].verdict.outcome}**, {md.one_line(_counts(_ticket_cases(rep, t)))}."
        for t in rep.tickets
    ]


def _unapproved(rep: Report):
    """A line for each run that changed app data it was approved to leave alone."""
    out = []
    for target, c in rep.changed:
        if c and c["unapproved"]:
            what = "; ".join(c["unapproved_said"]) or f"{plural(len(c['calls']), 'kind')} of call that can change data"
            out.append(f"The run on {target} changed app data without approval ({what}): check the app's data.")
    return out


def _needed(rep: Report):
    """What must happen before sign-off (before testing, for an unrun folder), one line each: each defect to fix, the
    open blocking questions (and high ones before testing), each AC and affected location not verified, with why: as
    results decided them."""
    open_qs = [x for x in rep.questions if x.question is not None and not x.question["resolved"]]
    if unrun(rep):
        asked = [x.id for x in open_qs if x.rank < 2]
        out = [f"Answer {_and(asked)} (Questions, below)."] if asked else []
        out += [f"{a} has no case." for a in reason_ids(rep, "uncovered ac")]
        out += [f"{place(x.entry)}: no case on its page." for x in rep.impact.uncovered]
        return out
    out = []
    for b in rep.folder.bugs:
        found = ", ".join(disp_id(c["id"]) for c in _found_by(rep, b))
        if results.first_word(b.get("classification")) == "suspected":
            out.append(f"Confirm or rule out {results.bug_ref(b)} (suspected).")
        else:
            ref, said = results.bug_ref(b), bug_title(b, rep.folder.run_dir)
            out.append(
                f"Fix {ref}"
                + (f" ({said})" if said and said != ref else "")
                + (f", then retest {found}." if found else ".")
            )
    blocking = [x.id for x in open_qs if x.rank == 0] + [x.id for x in rep.questions if x.case is not None]
    out += [f"Answer {_and(blocking)} (Questions, below)."] if blocking else []
    fixing = {c["id"] for b in rep.folder.bugs for c in _found_by(rep, b)}
    kept = {c["id"] for c in rep.prior_all}
    for t in rep.tickets:
        for r in rep.info[t["key"]].verdict.acs:
            now = [i for i in r.cases if i not in kept]  # a Fix line above retests its failed cases
            if r.status != "Met" and not (r.status == "Not Met" and now and set(r.failed) <= fixing):
                note = ac_result(r)
                out.append(f"{_ac_label(rep, t, r)}: {note[0].lower() + note[1:]}.")
    for x in rep.impact.locations:
        failed = {c["id"] for c in x.cases if c.get("status") == "FAIL"}
        if x.status not in ("verified", "excluded") and not (x.status == "failed" and x.cases and failed <= fixing):
            r = location_result(rep, x)
            out.append(f"{place(x.entry)}: {r[0].lower() + r[1:]}.")
    return out


def _and(ids):
    return ids[0] if len(ids) == 1 else ", ".join(ids[:-1]) + f" and {ids[-1]}"


def summary_section(rep: Report, t=None):
    blocks = [md.paragraph(_lead(rep))]
    blocks += [bullets(_ticket_lines(rep))] if rep.multi and not unrun(rep) else []
    blocks += [md.paragraph(x) for x in _unapproved(rep)]
    if needed := _needed(rep):
        blocks += [f"Needed before {'testing' if unrun(rep) else 'sign-off'}:", _items(needed)]
    return blocks


# ---------- The ticket (per ticket): its overview and its acceptance criteria, then its derived expectations
def _ac_label(rep: Report, t, r: results.AcResult):
    return (f"{t['key']} / " if rep.multi else "") + disp_id(r.id)


def ac_result(r: results.AcResult):
    """An AC's Result cell: `Met`, `Not met: TC-2 failed (BUG-1)`, `Not verified: TC-8 blocked`, ..."""
    note = ac_note(r)
    return f"{ac_word(r)}: {note}" if note else ac_word(r)


def derived_basis(c):
    """Why a case checks something no requirement states (a Derived expectation, GLOSSARY), else '': `code` (it says
    "(from code)"), `assumption, Q1` (its text sends to an open question) or `regression` (its technique or category)."""
    said = " ".join(core.as_text(x) for x in (c.get("title"), c.get("expected")))
    asked = list(dict.fromkeys(q.upper() for q in re.findall(r"\bsee (q\d+)\b", said, re.I)))
    tags = {" ".join(core.as_text(c.get(k)).lower().split()) for k in ("technique", "category")}
    return ", ".join(
        x
        for x in (
            "code" if "(from code)" in said else "",
            "assumption" + (f", {', '.join(asked)}" if asked else "") if asked else "",
            "regression" if tags & _REGRESSION_TAGS and not results.case_acs(c) else "",
        )
        if x
    )


def _case_result(rep: Report, c):
    """A case's own result in words, as its derived row says it."""
    if unrun(rep):
        return ""
    return {"PASS": "Met", "FAIL": "Not met"}.get(c["status"], f"Not verified: {RESULT_SAID[c['status']]}")


def ticket_section(rep: Report, t):
    """A ticket's overview, then `AC | Acceptance criterion | Cases | Result`: its ACs, then a Derived row per case that checks
    what no requirement states, with its basis (Result after a run only; no Cases column in an analysis)."""
    if t is None:
        return []
    ran, has_cases = not unrun(rep), rep.kind != "analysis"
    cases = _ticket_cases(rep, t)
    rows = []
    for r in rep.info[t["key"]].verdict.acs:
        covering = [c["id"] for c in cases if c["id"] in r.cases]
        rows.append(
            (
                disp_id(r.id) or "(no id)",
                " ".join(core.as_text(r.ac.get("text")).split()) or "—",
                id_list(covering) or "—",
                ac_result(r),
            )
        )
    rows += [
        (
            f"Derived ({basis})",
            " ".join(core.as_text(c.get("title")).split()) or "untitled",
            disp_id(c["id"]),
            _case_result(rep, c),
        )
        for c in cases
        if (basis := derived_basis(c))
    ]
    keep = [0, 1] + ([2] if has_cases else []) + ([3] if ran else [])
    head = ("AC", "Acceptance criterion", "Cases", "Result")
    said = overview(t, rep.folder.plan, rep.single) or (
        _sentence(" ".join(core.as_text(t.get("summary")).split())) if rep.multi else ""
    )
    blocks = [md.paragraph(said)] if said else []  # beside other tickets, the heading gives only its key
    blocks += [table([head[k] for k in keep], [[r[k] for k in keep] for r in rows])] if rows else []
    return blocks


def explored_section(rep: Report, t):
    """An exploration's charter, then each page explored, how its run ended and its explorer's summary of it, in place
    of The ticket."""
    if rep.tickets or t is not None or not (rep.runs or rep.folder.plan.get("objective")):
        return []
    blocks = [md.paragraph(x)] if (x := " ".join(core.as_text(rep.folder.plan.get("objective")).split())) else []
    pages = [
        f"{r.get('target') or name} ({' '.join(core.as_text(r.get('status') or 'no status').split()).lower()})"
        + (f": {_sentence(said)}" if (said := " ".join(core.as_text(r.get("summary")).split())) else "")
        for name, r in rep.runs
    ]
    return blocks + ([_items(pages)] if pages else [])


# ---------- Affected locations (per ticket): one row per affected location, then what was ruled out or not confirmed;
# whether each is covered, and by what, is the impact map's (rep.impact), and which ticket shows it results': these only
# word it
def location_result(rep: Report, x: Location):
    """An affected location's Result cell: `Verified`, `Failed: BUG-1`, `Blocked: TC-5 blocked`, `Not verified: TC-5
    not run`, `Excluded`, `Not covered: no case on its page`."""
    status, note = location_said(x, rep.folder.bugs)
    return f"{status}: {note}" if note else status


def impact_of(rep: Report, t):
    """The affected locations shown under ticket `t` (results decided which: TicketVerdict.locations); an exploration's
    every one."""
    return rep.info[t["key"]].verdict.locations if t is not None else rep.impact.locations


def affected_section(rep: Report, t):
    """`Page | Where on it | What the user should see | Cases | Result` (Result after a run), a row per affected location
    from its entry's `area`, `component`, `expected` and `context` alone, and how many were verified; then (under the
    first ticket) the pages checked and not affected, and what the trace could not confirm."""
    items = impact_of(rep, t)
    first = t is None or t is rep.tickets[0]
    ruled = rep.impact.ruled_out if first else []
    gaps = rep.impact.discovery_gaps if first else []
    if not (items or ruled or gaps):
        return []
    ran, blocks = not unrun(rep), []
    rows = []
    for x in items:
        e = x.entry
        what = flat_value(e.get("expected")) + (f" ({c})" if (c := flat_value(e.get("context"))) else "")
        cases = id_list([c["id"] for c in x.cases]) or ("left out" if x.status == "excluded" else "none")
        result = location_result(rep, x)
        rows.append(
            [flat_value(e.get("area")) or "—", flat_value(e.get("component")) or "—", what or "—", cases]
            + ([_bold(result) if x.status == "failed" else result] if ran else [])
        )
    if rows:
        head = ["Page", "Where on it", "What the user should see", "Cases"] + (["Result"] if ran else [])
        blocks.append(table(head, rows))
        if ran:
            blocks.append(f"{sum(x.status == 'verified' for x in items)} of {len(items)} verified.")
    if ruled:
        said = [r["route"] + (f": {r['reason']}" if not md.code_names(r["reason"]) else "") for r in ruled]
        blocks += ["Checked, not affected:", _items([_sentence(x) for x in said])]
    if gaps:
        blocks += ["Could not confirm:", _items(gaps)]
    return blocks


# ---------- Test cases (per ticket): test data once, the results table after a run, then one block per case
def _ac_or_place(rep: Report, c):
    """What a case checks: its ACs, else the affected locations it covers, else ''."""
    acs = sorted(results.case_acs(c), key=lambda a: [int(x) if x.isdigit() else x for x in re.split(r"(\d+)", a)])
    if acs:
        return ", ".join(map(disp_id, acs))
    if c.get("ticket") and c["ticket"] not in rep.folder.keys:
        return disp_id(c["ticket"])
    return ", ".join(place(x.entry) for x in rep.impact.locations if str(c["id"]) in {str(k["id"]) for k in x.cases})


def _actual(rep: Report, c):
    """What a case saw, whole: its actual result and notes, and for a pass kept from an earlier build which build; ''
    when it said nothing."""
    actual, notes = " ".join(core.as_text(c.get("actual")).split()), " ".join(core.as_text(c.get("notes")).split())
    said = f"{_sentence(actual)} Notes: {notes}" if actual and notes else actual or notes
    if c.get("prior") or c.get("kept"):
        kept = f"({KEPT_VERB.get(c['status'], 'recorded')} on build {c.get('build') or core.UNKNOWN}, not re-run here)"
        said = " ".join(x for x in (said, kept) if x)
    return said


def _case_evidence(rep: Report, c):
    rels = set(_case_files(rep.folder.run_dir, c)) if c["status"] in ("PASS", "FAIL", "QUESTION", "BLOCKED") else set()
    shown = [
        ev_link(x) + (" (not highlighted)" if is_plain_screenshot(rep.folder.run_dir, c, x.rel) else "")
        for x in rep.evidence
        if x.rel in rels
    ]
    err = core.as_text(c.get("evidence_error")).strip()
    if err and not shown:
        shown = [md.cell(f"evidence capture failed: {err}")]
    found = _case_bug_names(rep, c)
    said = core.as_text(c.get("bug")).strip()
    keys = [k for k in dict.fromkeys(workspace.KEY_RE.findall(said.upper())) if not re.fullmatch(r"BUG-\d+", k)]
    other = keys if found else [md.cell(said)] if said and results.names_bug(said) else []  # a Jira key it names
    return md.Raw(", ".join(shown + found + other) or "—")


def case_word(c):
    """A case's result in the table: PASS, FAIL, BLOCKED, NOT EXECUTED or INCONCLUSIVE; a pass kept from an earlier
    build `PASS (build 1.41)`."""
    word = CASE_WORD[c["status"]]
    return f"{word} (build {c.get('build') or core.UNKNOWN})" if c.get("prior") or c.get("kept") else word


def _case_block(rep: Report, c):
    """One case: `### TC-1 title · priority · AC`, *Why*, *Preconditions*, its steps, **Expected** and, after a run,
    **Actual** (a case that did not pass or fail says why, or that no reason was recorded)."""
    meta = [md.one_line(c["priority"]) if c.get("priority") else "", md.one_line(_ac_or_place(rep, c))]
    head = " ".join(x for x in (fmt_case_id(c["id"]), md.heading(c.get("title") or "")) if x)
    blocks = [f"### {' · '.join(x for x in (head, *meta) if x)}"]
    blocks += [f"*Why:* {md.cell(why)}"] if (why := flat_value(c.get("rationale"))) else []
    blocks += [f"*Preconditions:* {md.cell(pre)}"] if (pre := flat_value(c.get("prerequisites"))) else []
    steps = c.get("steps")
    if isinstance(steps, list) and _texts(steps):
        blocks.append("\n".join(f"{i}. {md.paragraph(x)}" for i, x in enumerate(_texts(steps), 1)))
    elif steps and not isinstance(steps, (list, dict)):
        blocks.append(md.paragraph(steps))
    said = []
    if expected := " ".join(core.as_text(c.get("expected")).split()):
        source = " ".join(core.as_text(c.get("expected_source")).split())
        said.append(
            f"**Expected:** {md.cell(_sentence(expected))}" + (f" (source: {md.cell(source)})" if source else "")
        )
    if not unrun(rep):
        actual = _actual(rep, c)
        word = RESULT_SAID[c["status"]] if c["status"] in ("BLOCKED", "NOT_RUN", "QUESTION") else ""
        if word:
            actual = f"{word}: {actual}" if actual else f"{word}, no reason recorded"
        said += [f"**Actual:** {md.cell(_sentence(actual))}"] if actual else []
    return blocks + ([" ".join(said)] if said else [])


def _cases_of(rep: Report, t):
    """The cases listed under ticket `t` (every case of an exploration or of the one ticket); several tickets: its
    own, and under the first those of no plan ticket."""
    if not rep.multi:
        return all_cases(rep)
    mine = _ticket_cases(rep, t)
    if t is rep.tickets[0]:
        mine += [c for c in all_cases(rep) if c.get("ticket") not in rep.folder.keys]
    return sorted(mine, key=case_sort_key)


def _test_data(rep: Report, t):
    """The test data and setup the cases use, once: the ticket's `test_data`, then the plan's env (role, test data,
    flags, dependencies, initial state), scrubbed of secrets."""
    env = _dict(rep.folder.plan.get("env"))
    said = _texts(_dict(t.get("plan")).get("test_data")) if t is not None else []
    if t is None or t is rep.tickets[0]:
        said += [
            f"{label}: {v}"
            for label, key in (
                ("Role", "role"),
                ("Role", "user_role"),
                ("Data", "test_data"),
                ("Flags", "feature_flags"),
                ("Depends on", "dependencies"),
                ("Starting state", "initial_state"),
            )
            if (v := flat_value(env.get(key)))
        ]
    return scrub.redact(" ".join("; ".join(said).split()))


def cases_section(rep: Report, t):
    cases = _cases_of(rep, t)
    if not cases:
        return []
    blocks = [f"Test data: {md.cell(data)}"] if (data := _test_data(rep, t)) else []
    if not unrun(rep):
        rows = [
            (
                md.Raw(fmt_case_id(c["id"])),
                " ".join(core.as_text(c.get("title")).split()) or "untitled",
                _ac_or_place(rep, c) or "—",
                _bold(case_word(c)) if c["status"] == "FAIL" else case_word(c),
                _case_evidence(rep, c),
            )
            for c in cases
        ]
        blocks.append(table(RESULTS_HEAD, rows))
    return blocks + [x for c in cases for x in _case_block(rep, c)]


RESULTS_HEAD = ("Case", "Checks", "AC / location", "Result", "Evidence")


# ---------- Defects: each bug, then the browser errors no bug explains
def _found_by(rep: Report, b):
    return [c for c in all_cases(rep) if results.bug_refs(b) & results.case_bugs(c)]


def _root_cause(draft: ParsedDraft):
    """The draft's suspected cause, never stated as fact; '' when it suspects none."""
    if not draft.notes:
        return ""
    return draft.notes if results.first_word(draft.notes) in ROOT_CAUSE_WORDS else f"Suspected: {draft.notes}"


def _where(rep: Report, b, owners):
    """Where a bug was seen, what found it, what Jira and memory know of it, and which ticket counts it."""
    found = _found_by(rep, b)
    status, known = jira_of(b, rep.folder.states)
    acs = lambda c: f" ({_ac_or_place(rep, c)})" if _ac_or_place(rep, c) else ""
    return [
        f"On {b['route']}" if b.get("route") else "",
        "found by " + "; ".join(disp_id(c["id"]) + acs(c) for c in found) if found else "",
        f"known bug {str(b['hash'])[:12]}, seen again" if not b.get("id") and b.get("hash") else "",
        f"in Jira as {known} ({status})" if known else "",
        f"ticket {', '.join(owners)}" if owners and set(owners) - set(rep.folder.keys) else "",
        "no ticket's verdict counts it" if rep.tickets and not owners else "",
    ]


def defect_blocks(rep: Report, b, owners):
    """`### BUG-1 title · SEVERITY · confirmed` (a ticket tag beside other tickets): where, expected against actual,
    impact, a suspected cause when the draft has one, its steps and its evidence."""
    run_dir, bid = Path(rep.folder.run_dir), b.get("id") or ""
    draft = parse_bug_draft(run_dir / "bugs" / f"{bid}.md") if bid else ParsedDraft("", [], "", "", "", "", "")
    found = _found_by(rep, b)
    name = draft.title or core.as_text(b.get("title")) or bid or "untitled defect"
    cls = " ".join(core.as_text(b.get("classification")).split()).lower()
    tag = ", ".join(owners) if rep.multi and owners else ""
    heading = " · ".join(md.heading(x) for x in (" ".join(x for x in (bid, name) if x), severity(b), cls, tag) if x)
    blocks = [f"### {heading}"]
    where = [x for x in _where(rep, b, owners) if x]
    blocks += [md.paragraph(_sentence(", ".join(where)))] if where else []
    expected = draft.expected or (f"what {disp_id(found[0]['id'])} expects" if found else "")
    actual = draft.actual or " ".join(
        core.as_text(b.get("symptom") or (found[0].get("actual") if found else "")).split()
    )
    parts = [("Expected", expected), ("Actual", actual), ("Impact", draft.impact), ("Cause", _root_cause(draft))]
    parts += [("In doubt", filing_doubt(b, rep.folder))]  # what the audit doubts, checked before it is filed
    lines = [f"- **{k}:** {md.cell(v)}" for k, v in parts if v]
    blocks += [bullets(lines)] if lines else []
    if draft.steps:
        blocks.append("\n".join(f"{i}. {md.paragraph(x)}" for i, x in enumerate(draft.steps, 1)))
    elif found and _texts(found[0].get("steps")):
        blocks.append(f"Steps: as {fmt_case_id(found[0]['id'])}.")
    ran = [c for c in all_cases(rep) if c["status"] in ("PASS", "FAIL", "QUESTION", "BLOCKED")]
    cited = {rel for c in ran for rel in _case_files(run_dir, c)}  # linked in its case's row already
    rels = {rel for rel, _ in _bug_files(b, rep.folder.run_dir)} - cited
    shown = [
        ev_link(x) + (" (not highlighted)" if is_plain_screenshot(rep.folder.run_dir, b, x.rel) else "")
        for x in rep.evidence
        if x.rel in rels
    ]
    return blocks + ([f"Evidence: {', '.join(shown)}"] if shown else [])


def signal_lines(triaged):
    """The browser errors no bug explains, a plain line each with its count, and the third-party ones counted."""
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


def defects_section(rep: Report, t=None):
    blocks = [x for b, o in zip(rep.folder.bugs, rep.owners, strict=True) for x in defect_blocks(rep, b, o)]
    if lines := signal_lines(rep.triaged):
        blocks += ["### Unexplained errors", bullets([f"- {md.one_line(x)}" for x in lines])]
    return blocks


# ---------- Questions: blocking, high, low, then the resolved ones with their answer, then the inconclusive cases no
# question is about; ids, ranks and tickets as results decided them
def questions_section(rep: Report, t=None):
    items = []
    for e in rep.questions:
        qid, q, c = e.id, e.question, e.case
        owners = ", ".join(e.tickets) if rep.multi else ""  # beside other tickets, every one it counts for
        if q is None:
            title = " ".join(core.as_text(c.get("title")).split()) if c else ""
            name = disp_id(c["id"] if c else "") + (f" ({title})" if title else "")
            tag = f" ({md.cell(owners)})" if owners else ""
            items.append(f"- **{qid}{tag}** What should {md.cell(name)} expect? It came out inconclusive.")
            continue
        rank = "resolved" if q["resolved"] else QUESTION_RANK[e.rank]
        rank += f", {md.cell(owners)}" if owners else ""
        pages = [str(w) for w in q["where"] if str(w).startswith("/")]
        lines = [f"- **{qid} ({rank})** {md.cell(_sentence(question_said(q)))}"]
        lines[0] += f" Raised on {md.cell(', '.join(pages))}." if pages else ""
        if q["resolved"]:
            answer = "; ".join(x for x in (q["answer"], q.get("resolution_impact")) if x)
            lines += [f"  *Answer:* {md.cell(_sentence(answer))}"] if answer else []
        else:
            lines += [f"  *Why it matters:* {md.cell(_sentence(x))}"] if (x := q.get("resolution_impact")) else []
            lines += [f"  *Until answered:* {md.cell(_sentence(x))}"] if (x := q.get("assumption")) else []
        items.append("\n".join(lines))
    return [bullets(items)] if items else []


# ---------- Not covered: what this testing did not establish, with why
def not_covered(rep: Report):
    """What this testing did not establish, one plain line each (display ids, unescaped)."""
    tag = lambda t: f"{t['key']}: " if rep.multi else ""
    out = [NOTHING_RAN] if unrun(rep) and (rep.folder.plan or rep.runs) else []
    out += [f"Out of scope: {tag(t)}{x}" for t in rep.tickets for x in _texts(_dict(t.get("plan")).get("out_of_scope"))]
    items = [x for _, r in rep.runs for x in results.not_tested(r)]
    out += [f"Out of scope: {x}" for cat, x in items if cat == "out_of_scope"]
    out += [f"Not done on purpose (safety): {x}" for cat, x in items if cat == "safety"]
    out += [f"{_NOT_TESTED_SAID[cat]}: {x}" for cat, x in items if cat in _NOT_TESTED_SAID]
    out += [f"{a} has no case." for a in reason_ids(rep, "uncovered ac")]
    for t in rep.tickets:
        no_id = sum(not (isinstance(a, dict) and results.ac_id(a)) for a in _list(t.get("acs")))
        them = "it" if no_id == 1 else "them"
        out += [f"{t['key']}: {criteria(no_id)} with no id, so no case can cover {them}."] if no_id else []
        if drift := rep.info[t["key"]].verdict.drift:
            out.append(f"{t['key']}'s requirements changed after the plan: {drift.detail or DRIFT_UNSAID}.")
    kept = {c["id"]: c for c in rep.prior_all}
    out += [
        f"{disp_id(i)} passed on build {kept[i].get('build') or core.UNKNOWN} and was not re-run on this build."
        for i in reason_ids(rep, "prior")
    ]
    unknown = next((r for r in rep.reasons if r.kind == "unknown build"), None)
    out += (
        ["The build under test is unknown: no run could read it."]
        if rep.runs and unknown and not unknown.detail
        else []
    )
    for r in rep.reasons:
        where = r.ids[0] if r.ids else r.file
        if r.kind == "run blocked":
            out.append(_sentence(f"The run on {where} ended blocked" + (f": {r.detail}" if r.detail else "")))
        elif r.kind in ("run unfinished", "run unknown"):
            out.append(f"The run on {where} did not finish ({r.detail}).")
    out += [f"{x} could not be read: its results are not counted." for x in rep.unread]
    out += [
        f"Problem reading this folder: {_sentence(w)}"
        for w in rep.warnings
        if not any(w.startswith(f"{x} ") for x in rep.unread)  # said above
    ]
    out += [
        f"{disp_id(c['id'])} {results.LOST_WORD.get(c['status'], 'not run')} but belongs to no ticket of the plan, so no "
        "verdict counts it."
        for c in results.unowned(rep.folder.cases, rep.folder.keys)
    ]
    if not unrun(rep):
        out += [f"{x} was blocked." for x in (disp_id(c["id"]) for c in rep.folder.cases if c["status"] == "BLOCKED")]
        out += [f"{x} was not run." for x in (disp_id(c["id"]) for c in rep.folder.cases if c["status"] == "NOT_RUN")]
        out += [f"{cid} has no screenshot." for cid in reason_ids(rep, "no evidence")]
    for x in rep.impact.locations:
        if x.status == "excluded":
            out.append(f"{place(x.entry)}: left out: {_sentence(x.excluded)}")
        elif x.status == "uncovered" and rep.kind != "analysis":
            out.append(f"{place(x.entry)}: no case on its page and no reason it is left out.")
    for lead in results.leads(rep.runs)[:10]:
        what = " ".join(y for y in (lead["route"], flat_value(lead.get("target"))) if y)
        out.append(_sentence(f"Not followed up: {what}" + (f": {r}" if (r := flat_value(lead.get("reason"))) else "")))
    return out


def not_covered_section(rep: Report, t=None):
    lines = not_covered(rep)
    return [_items(lines)] if lines else []


# (title, builder, per ticket): the canonical order. A per-ticket builder takes (rep, ticket), the ticket None in an
# exploration; `report` heads each with `## <title>`, and beside other tickets `## <title>: <KEY>`.
SECTIONS = (
    ("Summary", summary_section, False),
    ("The ticket", ticket_section, True),
    ("What was explored", explored_section, True),
    ("Affected locations", affected_section, True),
    ("Test cases", cases_section, True),
    ("Defects", defects_section, False),
    ("Questions", questions_section, False),
    ("Not covered", not_covered_section, False),
)
