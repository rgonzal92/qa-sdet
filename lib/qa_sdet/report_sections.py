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
    CASE_WORD,
    KEPT_VERB,
    QUESTION_LEAD,
    QUESTION_RANK,
    RESULT_SAID,
    Folder,
    TicketResult,
    bug_title,
    bullets,
    evidence_gaps,
    extra_bug_pngs,
    filing_doubt,
    has_image,
    is_plain_screenshot,
    jira_of,
    plural,
    question_said,
    ran_as,
    severity,
)

TYPE_CHECKING = False  # mypy reads it as True (pyproject always_true): typing stays out of the import path
if TYPE_CHECKING:  # NOSONAR
    from typing import Any

    from .contracts import JsonObj


# ---------- records, display ids, evidence, outcome; then the head and one builder per section.
# A builder returns the section's blocks, [] when it has nothing to say; `report` gives each that has a heading.
OUTCOMES = ("Failed", "Blocked", "Inconclusive", "Partially Passed", "Passed")  # worst first
DISPOSITIONS = ("Reopen", "Further Investigation", "Retest", "Close", "No Action Required")  # the most to do first
NOT_TESTED_YET = "Not tested yet"  # a plan, or a folder no run reported to yet: no verdict, no outcome (GLOSSARY)
NOT_PLANNED_YET = "Not planned yet"  # an analysis
NOTHING_RAN = "Nothing has run yet."
ROOT_CAUSE_WORDS = ("suspected", "hypothesis", "possible", "likely", "maybe", "perhaps")  # a draft's own hedge
_ID_RE = re.compile(r"([A-Za-z]+)-(\d+)")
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
    questions: list[JsonObj]  # every question, merged: the open ones first (results.question_rank), then the resolved
    leftovers: list[tuple[str, str, str]]  # (note label, page, what) of the test data a run says is still in the app
    releases: list[str]  # the release names of the one ticket's fix version (releaseTemplates)
    evidence: list[EvidenceItem]  # the evidence registry, in the order Test cases and Defects cite it


def disp_id(v):
    """An id as REPORT.md shows it, unescaped: as plan.json and the run files give it (TC-1, AC-12), on one line."""
    return " ".join(core.as_text(v).split())


def fmt_case_id(cid):
    """A case id for REPORT.md's text, escaped: TC-1."""
    return md.one_line(disp_id(cid))


def case_sort_key(c):
    """TC-2 before TC-10; an id of another shape after them, by its text."""
    s = " ".join(core.as_text(c.get("id")).split())
    m = _ID_RE.fullmatch(s)
    return (0, m.group(1).upper(), int(m.group(2)), "") if m else (1, "", 0, s)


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


def _texts(v):
    """A plan field written as one text or a list of them, as a list of non-empty texts."""
    items = v if isinstance(v, list) else [v]
    return [" ".join(core.as_text(x).split()) for x in items if isinstance(x, (str, int, float)) and str(x).strip()]


def flat_value(v):
    """A plan value on one line: a list joined, an object as `key: value` pairs; '' for none."""
    if isinstance(v, dict):
        return "; ".join(f"{k}: {flat_value(x)}" for k, x in v.items() if flat_value(x))
    return "; ".join(_texts(v))


def criteria(n):
    return f"{n} acceptance criteri{'on' if n == 1 else 'a'}"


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
    """Nothing has run yet: an analysis, a plan, or a folder no run file reported to (an unreadable one did)."""
    return not rep.with_status or not (rep.runs or rep.unread)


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
    unsure = any(c["status"] in ("QUESTION", "NOT_RUN") for c in cases) or any(not q["resolved"] for q in rep.questions)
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


def _uncovered(rep: Report):
    """[(ticket, AC)] of the ACs with an id no case covers."""
    return [
        (t, a)
        for t in rep.tickets
        for a in results.uncovered_acs(t, rep.info[t["key"]].mine + rep.info[t["key"]].prior)
    ]


def _severe_signals(rep: Report):
    return [k for _, (sig, _) in rep.triaged for k, _ in sig if signals.signal_severity(k) == "severe"]


def _known_builds(rep: Report):
    return [b for _, r in rep.runs if (b := core.norm_build(r.get("build"))) != core.UNKNOWN]


def _ac_label(rep: Report, t, a):
    return (f"{t['key']} / " if rep.multi else "") + disp_id(results.ac_id(a))


def _ids_say(ids, one, many):
    """`TC-1 has no screenshot`, `TC-1 and TC-3 have no screenshot`: ids with the verb that agrees."""
    ids = list(ids)
    said = ids[0] if len(ids) == 1 else ", ".join(ids[:-1]) + f" and {ids[-1]}"
    return f"{said} {one if len(ids) == 1 else many}"


def _low_reasons(rep: Report, outcome):
    """Why confidence is Low, the main reason first: nothing ran, a run blocked, unfinished or unread, an open blocking
    question, an inconclusive case, or a pass over severe browser signals."""
    out = [NOTHING_RAN.rstrip(".").lower()] if unrun(rep) or not (rep.runs or rep.unread) else []
    out += ["a run file could not be read"] if rep.unread else []
    for name, r in rep.runs:
        word, where = results.first_word(r.get("status")), r.get("target") or name
        out += [f"the run on {where} ended blocked"] if word == "blocked" else []
        out += [f"the run on {where} did not finish"] if word == "incomplete" else []
    blocking = [q for t in rep.tickets for q in rep.info[t["key"]].verdict.questions]
    blocking += [
        q for q in rep.questions if not rep.tickets and not q["resolved"] and "[BLOCKING]" in q["text"].upper()
    ]
    if blocking:
        ids = list(dict.fromkeys(question_id(rep, q) for q in blocking))
        out.append(_ids_say(ids, "is open and blocking", "are open and blocking"))
    asked = [disp_id(c["id"]) for c in rep.folder.cases if c["status"] == "QUESTION"]
    out += [_ids_say(asked, "is inconclusive", "are inconclusive")] if asked else []
    if outcome == "Passed" and _severe_signals(rep):
        out.append("server errors no defect explains")
    return out


def _medium_reasons(rep: Report):
    """Why confidence is Medium, the main reason first: passes not re-run here, an unknown build, an uncovered AC,
    changed requirements, a suspected or doubted bug, an executed case without its image or error note, blocked or unrun
    cases, an open discovery gap."""
    bugs, out = rep.folder.bugs, []
    if rep.prior_all:
        out.append(
            _ids_say([disp_id(c["id"]) for c in rep.prior_all], "passed", "passed") + " on an earlier build only"
        )
    out += ["the build is unknown"] if not _known_builds(rep) else []
    if uncovered := _uncovered(rep):
        out.append(_ids_say([_ac_label(rep, t, a) for t, a in uncovered], "has no case", "have no case"))
    out += ["the requirements changed after the plan"] if any(results.drift_of(t) for t in rep.tickets) else []
    suspected = [b for b in bugs if results.first_word(b.get("classification")) == "suspected"]
    out += [f"{bug_ref(rep, suspected[0])} is suspected, not confirmed"] if suspected else []
    doubted = [b for b in bugs if filing_doubt(b, rep.folder)]
    out += [f"{bug_ref(rep, doubted[0])} rests on a doubted check"] if doubted else []
    if gaps := evidence_gaps(rep.folder.cases, rep.folder.run_dir):
        out.append(_ids_say(gaps, "has no screenshot", "have no screenshot"))
    stuck = [c for c in rep.folder.cases if c["status"] in ("BLOCKED", "NOT_RUN")]
    out += [_ids_say([disp_id(c["id"]) for c in stuck], "did not run", "did not run")] if stuck else []
    out += ["the dependency trace could not confirm every place"] if discovery_gaps(rep) else []
    return out


def confidence(rep: Report, outcome):
    """(Low, Medium or High, its main reason in one clause): Low and Medium for the first of their reasons
    (_low_reasons, _medium_reasons), else High."""
    for level, reasons in (("Low", _low_reasons(rep, outcome)), ("Medium", _medium_reasons(rep))):
        if reasons:
            return level, reasons[0]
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
        rep.info[rep.tickets[0]["key"]].builds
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
    items = results.impact_items(plan)
    places = f" and {plural(len(items), 'affected location')}" if items else ""
    if rep.kind == "analysis":
        return f"The analysis found {criteria(n_ac)}{places}. No cases are planned yet."
    if unrun(rep):
        covered = sum(bool(on_route_cases(rep, x)) for x in items)
        said = cover_said(len(all_cases(rep)), n_ac, n_ac - len(_uncovered(rep)), len(items), covered)
        return f"The plan's {said}. {NOTHING_RAN}"
    on = f" on build {build_text(rep)}" if _known_builds(rep) else ""
    if rep.single:
        t = rep.tickets[0]
        met = sum(r == "Met" for _, r in _ac_results(rep, t))
        lead = f"{_counts(_ticket_cases(rep, t))}{on}." + (f" {met} of {criteria(n_ac)} met." if n_ac else "")
        return " ".join(x for x in (lead, _in_words(rep, t)) if x)
    if rep.multi:
        return f"{plural(len(rep.tickets), 'ticket')} tested{on}."
    pages = ", ".join(dict.fromkeys(str(r.get("target") or name) for name, r in rep.runs)) or "no page yet"
    cases = f" {_counts(rep.folder.cases)}." if rep.folder.cases else ""
    return f"Explored {pages}{on}: {plural(len(rep.folder.bugs), 'defect')} found.{cases}"


def _in_words(rep: Report, t):
    """The result in words: what each confirmed defect does, and the ACs left not met; '' when there are neither."""
    unmet = [disp_id(a) for ac in ticket_acs(t) if (a := results.ac_id(ac)) and ac_status(rep, t, ac)[0] == "Not Met"]
    said = []
    for b in rep.folder.bugs:
        if results.first_word(b.get("classification")) != "suspected":
            ref, title = bug_ref(rep, b), md.one_line(bug_title(b, rep.folder.run_dir)).rstrip(".")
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
    open blocking questions (and high ones before testing), each AC and affected location not verified, with why."""
    open_qs = [(qid, q) for qid, q, _ in question_entries(rep) if q and not q["resolved"]]
    if unrun(rep):
        asked = [qid for qid, q in open_qs if results.question_rank(q) < 2]
        out = [f"Answer {_and(asked)} (Questions, below)."] if asked else []
        out += [f"{_ac_label(rep, t, a)} has no case." for t, a in _uncovered(rep)] if rep.kind != "analysis" else []
        out += [f"{place(x)}: no case on its page." for x in _impact_left(rep) if rep.kind != "analysis"]
        return out
    out = []
    for b in rep.folder.bugs:
        found = ", ".join(disp_id(c["id"]) for c in _found_by(rep, b))
        if results.first_word(b.get("classification")) == "suspected":
            out.append(f"Confirm or rule out {bug_ref(rep, b)} (suspected).")
        else:
            ref, said = bug_ref(rep, b), bug_title(b, rep.folder.run_dir)
            out.append(
                f"Fix {ref}"
                + (f" ({said})" if said and said != ref else "")
                + (f", then retest {found}." if found else ".")
            )
    blocking = [qid for qid, q in open_qs if results.question_rank(q) == 0]
    blocking += [qid for qid, q, c in question_entries(rep) if c is not None]  # an inconclusive case waits on it
    out += [f"Answer {_and(blocking)} (Questions, below)."] if blocking else []
    fixing = {c["id"] for b in rep.folder.bugs for c in _found_by(rep, b)}
    told = lambda cs: cs and {c["id"] for c in cs if c["status"] == "FAIL"} <= fixing  # a Fix line above retests them
    for t in rep.tickets:
        for a, r in _ac_results(rep, t):
            if r != "Met" and not (r.startswith("Not met") and told(_ac_cases(rep, t, a))):
                out.append(f"{_ac_label(rep, t, a)}: {r[0].lower() + r[1:]}.")
    for x in results.impact_items(rep.folder.plan):
        status, _ = impact_status(rep, x)
        if status not in ("Verified", "Excluded") and not (status == "Failed" and told(_impact_cases(rep, x))):
            r = impact_result(rep, x)
            out.append(f"{place(x)}: {r[0].lower() + r[1:]}.")
    return out


def _ac_cases(rep: Report, t, ac):
    """The cases of this build that cover an AC."""
    key = results.ac_key(results.ac_id(ac) or "")
    return [c for c in rep.info[t["key"]].mine if key and key in results.case_acs(c) and not c.get("prior")]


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
def ac_status(rep: Report, t, ac):
    """(status, note) of one AC: Not Met, Requires Clarification, Not Verified, Partially Met or Met (docs/GUIDE.md)."""
    aid = results.ac_id(ac)
    if not aid:
        return "Not Verified", "no id, so no case can cover it"
    i, key = rep.info[t["key"]], results.ac_key(aid)
    covering = [c for c in i.mine + i.prior if key in results.case_acs(c)]
    if unrun(rep):
        return "Not Verified", "not run yet" if covering else "no case yet"
    if not covering:
        return "Not Verified", "no case"
    now = [c for c in covering if not c.get("prior")]
    linked = [b for b in rep.folder.bugs if any(results.bug_refs(b) & results.case_bugs(c) for c in covering)]
    ids = lambda cs: ", ".join(disp_id(c["id"]) for c in cs)
    failed = [c for c in now if c["status"] == "FAIL"]
    serious = [b for b in linked if results.is_serious(b)]
    if failed or serious:
        named = ", ".join(bug_ref(rep, b) for b in serious)
        return "Not Met", (f"{ids(failed)} failed" if failed else "") + (f" ({named})" if failed and named else named)
    asked = [c for c in now if c["status"] == "QUESTION"]
    plain = lambda q: " ".join(q["text"].upper().split())
    blocking = [
        q
        for q in rep.info[t["key"]].verdict.questions
        if key in re.findall(r"AC-?\d+", plain(q)) or not re.search(r"\bAC-?\d+", plain(q))
    ]
    if asked:
        entries = question_entries(rep)
        qids = ", ".join(dict.fromkeys(q for c in asked if (q := asked_by(c, entries))))
        return "Requires Clarification", f"{qids} ({ids(asked)} inconclusive)" if qids else f"{ids(asked)} inconclusive"
    if blocking:
        return "Requires Clarification", ", ".join(dict.fromkeys(question_id(rep, q) for q in blocking)) + " open"
    passed = [c for c in covering if c["status"] == "PASS"]
    stuck = lambda cs: ", ".join(f"{disp_id(c['id'])} {RESULT_SAID[c['status']]}" for c in cs)
    if not passed:
        return "Not Verified", stuck(covering)
    gaps = [
        f"{ids(c for c in covering if c.get('prior'))} passed on an earlier build only"
        if any(c.get("prior") for c in covering)
        else "",
        stuck(c for c in now if c["status"] in ("BLOCKED", "NOT_RUN")),
        "requirements changed" if results.drift_of(t) else "",
        ", ".join(f"{bug_ref(rep, b)} ({severity(b)})" for b in linked),
    ]
    if any(gaps):
        return "Partially Met", "; ".join(x for x in gaps if x)
    return "Met", ""


def asked_by(c, entries):
    """The Qn the Questions section gives an inconclusive case's question: its own entry, else the open question it
    asks; '' when none does."""
    return next(
        (
            qid
            for qid, q, x in entries
            if (x is not None and x["id"] == c["id"]) or (q and not q["resolved"] and results.asked(c, [q]))
        ),
        "",
    )


def ac_result(rep: Report, t, ac):
    """An AC's Result cell: `Met`, `Not met: TC-2 failed (BUG-1)`, `Not verified: TC-8 blocked`, ..."""
    status, note = ac_status(rep, t, ac)
    word = status[:1] + status[1:].lower()
    return f"{word}: {note}" if note else word


def ticket_acs(t):
    """A ticket's ACs as REPORT.md and the Jira comment list them: each once, one written as text too."""
    return [ac if isinstance(ac, dict) else {"text": ac} for ac in _list(t.get("acs"))]


def _ac_results(rep: Report, t):
    """[(AC, its Result)] of a ticket's ACs."""
    return [(ac, ac_result(rep, t, ac)) for ac in ticket_acs(t)]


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


def overview(rep: Report, t):
    """What the ticket changes, why and what a user sees: its `overview`, else (one ticket, whose summary is the title)
    the plan's objective; '' when neither says it."""
    said = " ".join(core.as_text(t.get("overview")).split())
    return said or (" ".join(core.as_text(rep.folder.plan.get("objective")).split()) if rep.single else "")


def cover_said(n_cases, n_ac, acs, n_items, covered):
    """`9 cases cover 5 of 5 acceptance criteria and 7 of 7 affected locations`: what a plan's cases cover."""
    what = " and ".join(
        x
        for x in (
            f"{acs} of {criteria(n_ac)}" if n_ac else "",
            f"{covered} of {n_items} affected locations" if n_items else "",
        )
        if x
    )
    return plural(n_cases, "case") + (f" {'covers' if n_cases == 1 else 'cover'} {what}" if what else "")


def ticket_section(rep: Report, t):
    """A ticket's overview, then `AC | Acceptance criterion | Cases | Result`: its ACs, then a Derived row per case that checks
    what no requirement states, with its basis (Result after a run only; no Cases column in an analysis)."""
    if t is None:
        return []
    ran, has_cases = not unrun(rep), rep.kind != "analysis"
    cases = _ticket_cases(rep, t)
    rows = []
    for ac, result in _ac_results(rep, t):
        aid, key = results.ac_id(ac), results.ac_key(results.ac_id(ac))
        covering = [c["id"] for c in cases if aid and key in results.case_acs(c)]
        rows.append(
            (
                disp_id(aid) or "(no id)",
                " ".join(core.as_text(ac.get("text")).split()) or "—",
                id_list(covering) or "—",
                result,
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
    said = overview(rep, t) or (_sentence(" ".join(core.as_text(t.get("summary")).split())) if rep.multi else "")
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


# ---------- Affected locations (per ticket): one row per impact_map entry, then what was ruled out or not confirmed
def _off_route(rep: Report, item):
    """The covering cases of an impact_map entry that run on another route than its own: they cover nothing."""
    by_id = {c["id"]: c for c in all_cases(rep)}
    return [i for i in results.covering_cases(item) if i in by_id and not results.on_route(item, by_id[i])]


def on_route_cases(rep: Report, item):
    off = _off_route(rep, item)
    return [i for i in results.covering_cases(item) if i not in off]


def _impact_coverage(rep: Report, item):
    """An impact_map entry's coverage from the results of its covering cases on its route: Failed, then Blocked,
    Verified when every one passed, else Not Verified; with no such case, Excluded (a reason given) or Uncovered (an
    analysis: Not Verified)."""
    ids = on_route_cases(rep, item)
    if not ids:
        if core.as_text(item.get("exclusion_reason")).strip():
            return "Excluded"
        return "Not Verified" if rep.kind == "analysis" else "Uncovered"
    if unrun(rep):
        return "Not Verified"
    got = {c["id"]: c["status"] for c in all_cases(rep)}
    said = [got.get(i) for i in ids]
    return (
        "Failed"
        if "FAIL" in said
        else "Blocked"
        if "BLOCKED" in said
        else "Verified"
        if all(x == "PASS" for x in said)
        else "Not Verified"
    )


def impact_status(rep: Report, item):
    """(status, note) of an affected location: Verified; Failed (its bugs, else its failed cases); Blocked or Not
    verified (its cases that did not pass); Excluded; Not covered (no case on its page)."""
    cov = _impact_coverage(rep, item)
    cases = _impact_cases(rep, item)
    if cov == "Failed":
        failed = [c for c in cases if c["status"] == "FAIL"]
        bugs = [
            bug_ref(rep, b) for b in rep.folder.bugs if any(results.bug_refs(b) & results.case_bugs(c) for c in failed)
        ]
        return "Failed", ", ".join(bugs) or ", ".join(f"{disp_id(c['id'])} failed" for c in failed)
    status = {"Uncovered": "Not covered", "Not Verified": "Not verified"}.get(cov, cov)
    if cov in ("Blocked", "Not Verified") and not unrun(rep) and cases:
        open_ = [c for c in cases if c["status"] != "PASS"]
        return status, ", ".join(f"{disp_id(c['id'])} {RESULT_SAID[c['status']]}" for c in open_)
    return status, "no case on its page" if cov == "Uncovered" else ""


def _impact_cases(rep: Report, item):
    """The cases on an affected location's page that cover it."""
    by_id = {c["id"]: c for c in all_cases(rep)}
    return [by_id[i] for i in on_route_cases(rep, item) if i in by_id]


def impact_result(rep: Report, item):
    """An affected location's Result cell: `Verified`, `Failed: BUG-1`, `Blocked: TC-5 blocked`, `Not verified: TC-5
    not run`, `Excluded`, `Not covered: no case on its page`."""
    status, note = impact_status(rep, item)
    return f"{status}: {note}" if note else status


def place(x):
    """An affected location named for a person: `Schedule, Weekday schedule list`."""
    return ", ".join(y for y in (flat_value(x.get("area")), flat_value(x.get("component"))) if y) or x["id"]


def _impact_left(rep: Report):
    """The entries no case on their page covers and no reason excludes."""
    return [x for x in results.impact_items(rep.folder.plan) if _impact_coverage(rep, x) == "Uncovered"]


def impact_of(rep: Report, t):
    """The impact_map entries shown under ticket `t`: the ticket of their first covering case, else the first ticket."""
    items = results.impact_items(rep.folder.plan)
    if not rep.multi:
        return items
    owner = {c["id"]: c.get("ticket") for c in all_cases(rep)}
    first = rep.tickets[0]["key"]
    pick = lambda x: next((owner[i] for i in results.covering_cases(x) if owner.get(i) in rep.folder.keys), first)
    return [x for x in items if pick(x) == t["key"]]


def affected_section(rep: Report, t):
    """`Page | Where on it | What the user should see | Cases | Result` (Result after a run), a row per impact_map entry
    from its `area`, `component`, `expected` and `context` alone, and how many were verified; then (under the first
    ticket) the pages checked and not affected, and what the trace could not confirm."""
    items = impact_of(rep, t)
    first = t is None or t is rep.tickets[0]
    ruled = results.ruled_out(rep.folder.plan) if first else []
    gaps = discovery_gaps(rep) if first else []
    if not (items or ruled or gaps):
        return []
    ran, blocks = not unrun(rep), []
    rows = []
    for x in items:
        on = on_route_cases(rep, x)
        what = flat_value(x.get("expected")) + (f" ({c})" if (c := flat_value(x.get("context"))) else "")
        cases = id_list(on) or ("left out" if _impact_coverage(rep, x) == "Excluded" else "none")
        result = impact_result(rep, x)
        rows.append(
            [flat_value(x.get("area")) or "—", flat_value(x.get("component")) or "—", what or "—", cases]
            + ([_bold(result) if impact_status(rep, x)[0] == "Failed" else result] if ran else [])
        )
    if rows:
        head = ["Page", "Where on it", "What the user should see", "Cases"] + (["Result"] if ran else [])
        blocks.append(table(head, rows))
        if ran:
            verified = sum(impact_status(rep, x)[0] == "Verified" for x in items)
            blocks.append(f"{verified} of {len(items)} verified.")
    if ruled:
        said = [r["route"] + (f": {r['reason']}" if not md.code_names(r["reason"]) else "") for r in ruled]
        blocks += ["Checked, not affected:", _items([_sentence(x) for x in said])]
    if gaps:
        blocks += ["Could not confirm:", _items(gaps)]
    return blocks


# discovery gaps (GLOSSARY): each plan.json place that lists spots the dependency trace could not follow or confirm, by
# its keys from the plan's top, with the words its lines take. A new source is one more line here: Could not confirm
# lists it and it caps Confidence, with no other report change.
GAP_SOURCES = {
    ("source_analysis", "inaccessible_areas"): "Not traced: {}",
    ("source_analysis", "uncertain_areas"): "Uncertain: {}",
    ("source_analysis", "memory_corrections"): "Memory corrected: {}",
}


def discovery_gaps(rep: Report):
    """Each open discovery gap, plain, one line each, unescaped: the plan's (GAP_SOURCES) as written, those its planner
    wrote in code terms counted instead; the spots the consumer finder's saved walk could not follow, counted; a traced
    plan with no saved walk (results.finder_output_missing)."""
    from . import consumers

    out, coded = [], 0
    for path, said in GAP_SOURCES.items():
        node: Any = rep.folder.plan
        for key in path:
            node = node.get(key) if isinstance(node, dict) else None
        for x in _texts(node):
            if md.code_names(x):
                coded += 1
            else:
                out.append(_sentence(said.format(x)))
    if coded:
        out.append(
            f"{plural(coded, 'more place')} the dependency trace could not confirm, described in code terms only."
        )
    if found := len(consumers.gap_texts(rep.folder.run_dir)):
        out.append(f"{plural(found, 'place')} in the code the automatic dependency search could not follow.")
    if results.finder_output_missing(rep.folder.plan, rep.folder.run_dir):
        out.append("The automatic dependency search was not run: nothing cross-checked the trace.")
    return out


# ---------- Test cases (per ticket): test data once, the results table after a run, then one block per case
def _ac_or_place(rep: Report, c):
    """What a case checks: its ACs, else the affected locations it covers, else ''."""
    acs = sorted(results.case_acs(c), key=lambda a: [int(x) if x.isdigit() else x for x in re.split(r"(\d+)", a)])
    if acs:
        return ", ".join(map(disp_id, acs))
    if c.get("ticket") and c["ticket"] not in rep.folder.keys:
        return disp_id(c["ticket"])
    by_id = {x["id"]: x for x in results.impact_items(rep.folder.plan)}
    return ", ".join(place(by_id[i]) for i in map(str, _list(c.get("impact_ids"))) if i in by_id)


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
def bug_ref(rep: Report, b):
    """A bug as a line names it: its draft's number (`BUG-1`), else `known bug <hash>` or its title."""
    return b.get("id") or (
        f"known bug {str(b['hash'])[:12]}" if b.get("hash") else bug_title(b, rep.folder.run_dir) or "an untitled bug"
    )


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


# ---------- Questions: blocking, high, low, then the resolved ones with their answer
def question_entries(rep: Report):
    """[(Qn, question or None, QUESTION case or None)]: every merged question (the open ones first, by priority, then
    the resolved ones), then each inconclusive case no open question is about. A question goes by the id its text
    starts with (`Q1 [HIGH] …`, as the plan numbers them) while no other has it; the rest are numbered on past them."""
    open_qs = [q for q in rep.questions if not q["resolved"]]
    out: list[tuple[JsonObj | None, JsonObj | None]] = [(q, None) for q in rep.questions]
    out += [(None, c) for c in rep.folder.cases if c["status"] == "QUESTION" and not results.asked(c, open_qs)]
    own = [_own_number(q["text"]) if q else 0 for q, _ in out]
    nxt, taken, ids = max(own, default=0), set(), []
    for n in own:
        if not n or n in taken:
            nxt += 1
            n = nxt
        taken.add(n)
        ids.append(f"Q{n}")
    return [(qid, q, c) for qid, (q, c) in zip(ids, out, strict=True)]


def _own_number(text):
    """The number of the id a question's text starts with (`Q3 [LOW] …`, `[HIGH] Q3: …`), else 0."""
    lead = QUESTION_LEAD.match(text)
    m = re.search(r"q(\d+)", lead.group(0) if lead else "", re.I)
    return int(m.group(1)) if m else 0


def question_id(rep: Report, q):
    """The Qn REPORT.md gives a plan question (a verdict's blocking one: matched by its own id, else its text)."""
    said = " ".join(question_said(q).lower().split())
    entries = [(qid, x) for qid, x, _ in question_entries(rep) if x]
    return next(
        (qid for qid, x in entries if _own_number(x["text"]) and _own_number(x["text"]) == _own_number(q["text"])),
        next((qid for qid, x in entries if " ".join(question_said(x).lower().split()) == said), "a question"),
    )


def questions_section(rep: Report, t=None):
    items = []
    for qid, q, c in question_entries(rep):
        if q is None:
            title = " ".join(core.as_text(c.get("title")).split())
            name = disp_id(c["id"]) + (f" ({title})" if title else "")
            tag = f" ({md.cell(c['ticket'])})" if rep.multi and c.get("ticket") in rep.folder.keys else ""
            items.append(f"- **{qid}{tag}** What should {md.cell(name)} expect? It came out inconclusive.")
            continue
        rank = "resolved" if q["resolved"] else QUESTION_RANK[results.question_rank(q)]
        rank += f", {md.cell(owner)}" if rep.multi and (owner := _question_ticket(rep, q)) else ""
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


def _question_ticket(rep: Report, q):
    """The ticket a question is about: its own `ticket`, else the one ticket whose cases run on the pages it was raised
    on; '' when that is none or several."""
    if (own := str(q.get("ticket") or "").strip().upper()) in rep.folder.keys:
        return own
    pages = {str(w) for w in q["where"]}
    owners = {c.get("ticket") for c in all_cases(rep) if c.get("route") in pages}
    return owners.pop() if len(owners) == 1 and next(iter(owners)) in rep.folder.keys else ""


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
    out += [f"{_ac_label(rep, t, a)} has no case." for t, a in _uncovered(rep) if rep.kind != "analysis"]
    for t in rep.tickets:
        no_id = sum(not (isinstance(a, dict) and results.ac_id(a)) for a in _list(t.get("acs")))
        them = "it" if no_id == 1 else "them"
        out += [f"{t['key']}: {criteria(no_id)} with no id, so no case can cover {them}."] if no_id else []
        out += (
            [f"{t['key']}'s requirements changed after the plan: {results.drift_of(t, jira=True)}."]
            if results.drift_of(t)
            else []
        )
    out += [
        f"{disp_id(c['id'])} passed on build {c.get('build') or core.UNKNOWN} and was not re-run on this build."
        for c in rep.prior_all
    ]
    out += ["The build under test is unknown: no run could read it."] if rep.runs and not _known_builds(rep) else []
    for name, r in rep.runs:
        word, where = results.first_word(r.get("status")), r.get("target") or name
        if word == "blocked":
            why = f": {' '.join(str(r['summary']).split())}" if r.get("summary") else ""
            out.append(_sentence(f"The run on {where} ended blocked{why}"))
        elif word != "completed":
            out.append(f"The run on {where} did not finish ({r.get('status') or 'no status'}).")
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
        out += [f"{cid} has no screenshot." for cid in evidence_gaps(rep.folder.cases, rep.folder.run_dir)]
    for x in results.impact_items(rep.folder.plan):
        cov = _impact_coverage(rep, x)
        if cov == "Excluded":
            out.append(f"{place(x)}: left out: {_sentence(flat_value(x.get('exclusion_reason')))}")
        elif cov == "Uncovered":
            out.append(f"{place(x)}: no case on its page and no reason it is left out.")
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
