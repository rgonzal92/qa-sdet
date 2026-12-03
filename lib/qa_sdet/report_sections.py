"""REPORT.md, the stakeholder report: display ids (TC-001, F-001), the evidence registry, the bug-draft reader, the
outcome, confidence and disposition, and one builder per section of its 17 (SECTIONS); `report` numbers the ones
that apply. The pieces it shares with the operator handoff are report_blocks'."""

from __future__ import annotations

import re
from pathlib import Path
from urllib.parse import quote

from . import core, md, results, scrub, signals, workspace
from .report_blocks import (
    COVERAGE_ICON,
    Folder,
    TicketResult,
    bug_label,
    bug_title,
    bullets,
    evidence_gaps,
    filing_doubt,
    fold,
    has_image,
    jira_of,
    plural,
    ran_as,
    rating,
    severity,
)

TYPE_CHECKING = False  # mypy reads it as True (pyproject always_true): typing stays out of the import path
if TYPE_CHECKING:  # NOSONAR
    from typing import Any

    from .contracts import JsonObj


# ---------- REPORT.md, the stakeholder report: records, display ids, evidence, outcome, then one builder per section.
# A builder returns the section's blocks, [] when the section does not apply; `report` numbers the ones that do.
STATUS_WORD = {
    "PASS": "PASS",
    "FAIL": "FAIL",
    "BLOCKED": "BLOCKED",
    "NOT_RUN": "NOT EXECUTED",
    "QUESTION": "INCONCLUSIVE",
}
KEPT_VERB = {"PASS": "verified", "FAIL": "observed", "BLOCKED": "blocked", "QUESTION": "noted"}  # as the Jira comment
OUTCOMES = ("Failed", "Blocked", "Inconclusive", "Partially Passed", "Passed")  # worst first
DISPOSITIONS = ("Reopen", "Further Investigation", "Retest", "Close", "No Action Required")  # the most to do first
UNDETERMINED = "Undetermined (black-box QA testing; developer investigation required)"
NO_ASSUMPTION = "None — pending team clarification"
NO_EXCLUSIONS = "No explicit exclusions recorded."
ROOT_CAUSE_WORDS = ("suspected", "hypothesis", "possible", "likely", "maybe", "perhaps")  # a draft's own hedge
REGRESSION_LEADS = ("shared-endpoint", "sibling-field", "child-route")
_ID_RE = re.compile(r"([A-Za-z]+)-(\d+)")
_DRAFT_PARTS = ("steps", "expected", "actual", "impact", "notes")


@core.record
class EvidenceItem:
    """One file of the evidence registry: what REPORT.md cites as E-001."""

    ref: str  # its display id, E-001
    desc: str  # what the file is, as plain text
    rel: str  # its path in the run folder, as on disk (quoted when linked)


@core.record
class ParsedDraft:
    """What a bug draft (bugs/BUG-n.md, references/bug-draft.md) says, read for REPORT.md's Findings; '' or [] for a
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
    retest_of: str  # what the plan says it retests; "" when it retests nothing
    run_abs: Path  # the folder's absolute path, for the commands the handoff prints
    warnings: list[str]  # what could not be read or made sense of in the folder
    unread: list[str]  # the run files that could not be read
    prior_all: list[JsonObj]  # passes from an earlier build not re-run here, each with its `build` and `prior`
    questions: list[JsonObj]  # every question, merged: the open ones first (results.question_rank), then the resolved
    leftovers: list[tuple[str, str, str]]  # (note label, page, what) of the test data a run says is still in the app
    shared: dict[str, list[str]]  # a tested page: the other pages that call one of its endpoints (the code map)
    releases: list[str]  # the release names of the one ticket's fix version (releaseTemplates)
    evidence: list[EvidenceItem]  # the evidence registry, E-001 first


def disp_id(v):
    """An id as REPORT.md shows it, unescaped: TC-1 -> TC-001, AC-12 -> AC-012 (plan.json, the run files and the
    evidence keep TC-1); another id as written, on one line."""
    s = " ".join(core.as_text(v).split())
    m = _ID_RE.fullmatch(s)
    return f"{m.group(1)}-{m.group(2).zfill(3)}" if m else s


def fmt_case_id(cid):
    """A case id for REPORT.md's text, escaped: TC-001."""
    return md.one_line(disp_id(cid))


def fmt_ac_id(aid, key=""):
    """An AC id for REPORT.md's text, escaped: AC-001, or `PROJ-1 / AC-001` beside other tickets' ACs."""
    return md.one_line((f"{key} / " if key else "") + disp_id(aid))


def fmt_finding_id(n):
    return f"F-{n:03d}"


def fmt_question_id(n):
    return f"Q-{n:03d}"


def fmt_evidence_id(n):
    return f"E-{n:03d}"


def case_sort_key(c):
    """TC-2 before TC-10; an id of another shape after them, by its text."""
    s = " ".join(core.as_text(c.get("id")).split())
    m = _ID_RE.fullmatch(s)
    return (0, m.group(1).upper(), int(m.group(2)), "") if m else (1, "", 0, s)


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


def criteria(n):
    return f"{n} acceptance criteri{'on' if n == 1 else 'a'}"


def _sentence(text):
    return f"{text}." if text and text[-1] not in ".!?…:" else text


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


def _bug_files(b):
    """(path in the run folder, what it is) of every file a bug may have: its draft, image, console image, video,
    network capture and repro spec, then the image its `evidence` names."""
    bid = b.get("id") or ""  # BUG-n from results.bug_id: a safe name
    files = (
        [
            (f"bugs/{bid}.md", "Bug draft"),
            (f"evidence/{bid}.png", "Screenshot"),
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
    """The evidence registry: each non-empty file a failed case or a bug has (a passing case takes no image), once,
    numbered E-001.. in the order Results and Findings cite them."""
    run_dir, out, seen = Path(run_dir), [], set()

    def add(rel, desc):
        if rel not in seen and has_image(run_dir / rel):  # an empty file (an interrupted capture) is no evidence
            seen.add(rel)
            out.append(EvidenceItem(ref=fmt_evidence_id(len(out) + 1), desc=desc, rel=rel))

    for c in sorted(cases, key=case_sort_key):
        if c.get("status") == "FAIL" and _ID_RE.fullmatch(str(c.get("id"))):
            add(f"evidence/{c['id']}.png", f"Failure screenshot for {disp_id(c['id'])}")
    for n, b in enumerate(bugs, 1):
        for rel, what in _bug_files(b):
            add(rel, f"{what} for {fmt_finding_id(n)}")
    return out


def ev_link(item: EvidenceItem):
    return f"[{item.ref}]({quote(item.rel)})"


def ev_refs(rep: Report, rels):
    """Links to the registry's items for these paths, in registry order."""
    return [ev_link(x) for x in rep.evidence if x.rel in rels]


def _finding_ids(rep: Report, c):
    """The finding ids of the bugs a case names."""
    return [fmt_finding_id(n) for n, b in enumerate(rep.folder.bugs, 1) if results.bug_refs(b) & results.case_bugs(c)]


def all_cases(rep: Report):
    """Every case REPORT.md lists, in id order: those of this folder's runs and the passes kept from an earlier build."""
    return sorted(rep.folder.cases + rep.prior_all, key=case_sort_key)


def display_text(rep: Report, text):
    """Text naming this folder's cases, ACs and drafts (a verdict's reason) with the ids REPORT.md shows them by: TC-2
    -> TC-002, AC-2 -> AC-002, BUG-1 -> F-001; any other id (a Jira key) as written."""
    names = {str(c["id"]): disp_id(c["id"]) for c in all_cases(rep)}
    names.update({results.ac_id(a): disp_id(results.ac_id(a)) for t in rep.tickets for a in results.entries(t, "acs")})
    names.update({b["id"]: fmt_finding_id(n) for n, b in enumerate(rep.folder.bugs, 1) if b.get("id")})
    return re.sub(r"(?<![\w-])[A-Za-z]+-\d+(?![\w-])", lambda m: names.get(m.group(0), m.group(0)), text)


# ---------- outcome, disposition, confidence (docs/GUIDE.md, Reading REPORT.md)
def blocking_questions(t, folder: Folder):
    """The ticket's open [BLOCKING] plan questions, as its verdict and its Jira comment count them."""
    return [
        q
        for q in results.question_items(folder.plan, "test plan")
        if not q["resolved"] and "[BLOCKING]" in q["text"].upper() and results.question_of(q, t["key"], folder.keys)
    ]


def ticket_outcome(rep: Report, t):
    """(Outcome, Recommended Disposition) of one ticket's verdict; the Outcome is its Jira comment's QA Status."""
    i = rep.info[t["key"]]
    if i.v == "PASS WITH NOTES":
        asked = blocking_questions(t, rep.folder) or any(c["status"] == "QUESTION" for c in i.mine)
        if asked:
            return "Inconclusive", "Further Investigation"
        lost = results.unowned(rep.folder.cases, rep.folder.keys)
        return "Partially Passed", "Further Investigation" if i.bugs or lost else "Retest"
    if i.v == "BLOCKED":
        unknown = any(r == "no test cases" or "could not be read" in r for r in i.blocked)
        return "Blocked", "Further Investigation" if unknown else "Retest"
    return {"PASS": ("Passed", "Close"), "FAIL": ("Failed", "Reopen")}.get(
        i.v, ("Inconclusive", "Further Investigation")
    )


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
    exploration's, or Inconclusive while nothing has run (an analysis, a plan)."""
    if not rep.with_status:
        return "Inconclusive", "Further Investigation"
    if rep.tickets:
        each = [ticket_outcome(rep, t) for t in rep.tickets]
        return min((o for o, _ in each), key=OUTCOMES.index), min((d for _, d in each), key=DISPOSITIONS.index)
    o = explore_outcome(rep)
    return o, "No Action Required" if o == "Passed" else "Further Investigation"


def _counts(rep: Report, key):
    """(passed, total) of a ticket's cases, as its Jira comment counts them (passes kept from an earlier build too)."""
    i = rep.info[key]
    return sum(c["status"] == "PASS" for c in i.mine) + len(i.prior), len(i.mine) + len(i.prior)


def _uncovered(rep: Report):
    """[(ticket, AC)] of the ACs with an id no case covers."""
    out = []
    for t in rep.tickets:
        i = rep.info[t["key"]]
        covered = {a for c in i.mine + i.prior for a in results.case_acs(c)}
        out += [
            (t, a)
            for a in results.entries(t, "acs")
            if results.ac_id(a) and results.ac_key(results.ac_id(a)) not in covered
        ]
    return out


def _severe_signals(rep: Report):
    return [k for _, (sig, _) in rep.triaged for k, _ in sig if signals.signal_severity(k) == "severe"]


def _known_builds(rep: Report):
    return [b for _, r in rep.runs if (b := core.norm_build(r.get("build"))) != core.UNKNOWN]


def _low_confidence(rep: Report, outcome):
    words = {results.first_word(r.get("status")) for _, r in rep.runs}
    blocking = any(blocking_questions(t, rep.folder) for t in rep.tickets) or any(
        not q["resolved"] and "[BLOCKING]" in q["text"].upper() for q in rep.questions if not rep.tickets
    )
    return (
        not rep.with_status
        or not rep.runs
        or bool(rep.unread)
        or bool(words & {"blocked", "incomplete"})
        or blocking
        or any(c["status"] == "QUESTION" for c in rep.folder.cases)
        or (outcome == "Passed" and bool(_severe_signals(rep)))
    )


def confidence_level(rep: Report, outcome):
    """Low: nothing ran, a run blocked, unfinished or unread, an open blocking question or an inconclusive case, or a
    pass over severe browser signals. Medium: passes not re-run here, an unknown build, an uncovered AC, changed
    requirements, a suspected or doubted bug, a failure without its image, blocked or unrun cases. High otherwise."""
    if _low_confidence(rep, outcome):
        return "Low"
    bugs = rep.folder.bugs
    medium = (
        rep.prior_all
        or not _known_builds(rep)
        or _uncovered(rep)
        or any(results.drift_of(t) for t in rep.tickets)
        or any(results.first_word(b.get("classification")) == "suspected" for b in bugs)
        or any(filing_doubt(b, rep.folder) for b in bugs)
        or evidence_gaps(rep.folder.cases, rep.folder.run_dir)
        or any(c["status"] in ("BLOCKED", "NOT_RUN") for c in rep.folder.cases)
    )
    return "Medium" if medium else "High"


# ---------- 1. Overview
def activity(rep: Report):
    if rep.kind == "analysis":
        return "Ticket Analysis (Not Planned)"
    if rep.kind == "plan":
        return "Test Planning (Not Executed)"
    if rep.tickets:
        return f"Ticket Retest (of {rep.retest_of})" if rep.retest_of else "Ticket Verification"
    return "Exploratory Testing"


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


def overview_section(rep: Report):
    url, browser = _env_parts(rep.folder.plan, rep.runs)
    env = scrub.redact(" · ".join(x for x in (url, f"browser {browser}" if browser else "", ran_as(rep.runs)) if x))
    keys = ", ".join(ticket_link(t["key"], rep.folder.cfg) for t in rep.tickets)
    rows = [
        ("Ticket", md.Raw(keys) if keys else "N/A" if rep.kind in ("plan", "analysis") else "N/A (Exploratory)"),
        ("Activity", activity(rep)),
        ("Date", rep.folder.date or "Not recorded"),
        ("Environment", env or "Not recorded"),
        ("Build / Version", build_text(rep)),
        ("Outcome", folder_outcome(rep)[0]),
    ]
    return [table(("Field", "Details"), rows)]


# ---------- 2. Executive Summary
def ticket_summary(rep: Report, t):
    """One ticket's outcome with its passed/total (its Jira comment's QA Status) and its verdict's reason."""
    outcome = ticket_outcome(rep, t)[0]
    passed, total = _counts(rep, t["key"])
    return (
        f"**{outcome}** ({passed}/{total} test cases passed)"
        if rep.runs or rep.unread
        else f"**{outcome}**: testing has not started yet ({total} test cases planned)"
    ) + f" — {md.one_line(_sentence(display_text(rep, rep.info[t['key']].why)))}"


def _lead(rep: Report, outcome):
    """The first paragraph: what was evaluated and its outcome."""
    plan, n_ac = rep.folder.plan, sum(len(results.entries(t, "acs")) for t in rep.tickets)
    keys = ", ".join(md.one_line(t["key"]) for t in rep.tickets)
    if not plan and not rep.runs:
        return "Nothing recorded yet: no plan and no test run in this folder."
    if rep.kind == "analysis":
        open_qs = sum(not q["resolved"] for q in rep.questions)
        return (
            f"Analysis of {keys}: {criteria(n_ac)}, {plural(open_qs, 'open question')}; no test cases are planned yet, "
            f"so nothing has been verified. Outcome: **{outcome}**."
        )
    if rep.kind == "plan":
        return (
            f"Test plan for {keys}: {plural(len(rep.folder.cases), 'test case')} covering {criteria(n_ac)}; nothing has "
            f"been executed yet. Outcome: **{outcome}**."
        )
    if rep.single:
        t = rep.tickets[0]
        what = md.one_line(t["key"]) + (f" ({md.one_line(t['summary'])})" if t.get("summary") else "")
        verb = f"Retest (of {md.one_line(rep.retest_of)}) of" if rep.retest_of else "Verification of"
        return f"{verb} {what} on build {md.one_line(build_text(rep))}. Outcome: {ticket_summary(rep, rep.tickets[0])}"
    if rep.multi:
        return f"Verification of {plural(len(rep.tickets), 'ticket')} ({keys}) on build {md.one_line(build_text(rep))}. Outcome: **{outcome}**."
    pages = ", ".join(dict.fromkeys(md.one_line(r.get("target") or name) for name, r in rep.runs)) or "no page yet"
    return (
        f"Exploratory testing of {pages} on build {md.one_line(build_text(rep))}: "
        f"{plural(len(rep.folder.bugs), 'finding')}, {plural(sum(not q['resolved'] for q in rep.questions), 'open question')}. "
        f"Outcome: **{outcome}**."
    )


def _follow_up(rep: Report):
    """The second paragraph: the top findings, the open blocking questions, and whether more is to be done."""
    rank = lambda nb: (
        results.first_word(nb[1].get("classification")) != "confirmed",
        -results.SEVERITY_RANK.get(results.first_word(nb[1].get("severity")), -1),
    )
    top = sorted(enumerate(rep.folder.bugs, 1), key=rank)
    said = [
        f"{fmt_finding_id(n)} {md.one_line(bug_title(b, rep.folder.run_dir) or 'untitled')} ({md.one_line(rating(b))})"
        for n, b in top[:3]
    ]
    parts = (
        [f"Key findings: {'; '.join(said)}" + (f"; +{len(top) - 3} more" if len(top) > 3 else "") + "."] if said else []
    )
    asked = [
        qid for qid, q, _ in question_entries(rep) if q and not q["resolved"] and "[BLOCKING]" in q["text"].upper()
    ]
    parts += [f"Open blocking questions: {', '.join(asked)}."] if asked else []
    parts.append(
        "Further action is required: see Recommendations and Next Steps."
        if recommendation_rows(rep)
        else "No further action is required."
    )
    return " ".join(parts)


def summary_section(rep: Report):
    outcome = folder_outcome(rep)[0]
    blocks = [_lead(rep, outcome)]
    if rep.multi and rep.with_status:
        blocks.append(
            bullets([f"- {ticket_link(t['key'], rep.folder.cfg)}: {ticket_summary(rep, t)}" for t in rep.tickets])
        )
    return [*blocks, _follow_up(rep)]


# ---------- 3. Objective and Scope
def _objective(rep: Report):
    said = " ".join(core.as_text(rep.folder.plan.get("objective")).split())
    if said:
        return said
    keys = ", ".join(t["key"] for t in rep.tickets)
    n_ac = sum(len(results.entries(t, "acs")) for t in rep.tickets)
    acs = f" against {criteria(n_ac)}" if n_ac else ""
    if rep.kind == "analysis":
        return f"Analyze {keys}: its acceptance criteria, risks and open questions, before any test is planned."
    if rep.kind == "plan":
        return f"Define the test cases that will verify {keys}{acs}."
    if rep.tickets:
        what = keys + (f" ({rep.tickets[0]['summary']})" if rep.single and rep.tickets[0].get("summary") else "")
        again = f", retesting {rep.retest_of}" if rep.retest_of else ""
        verb = "behaves" if rep.single else "behave"
        return f"Verify that {what.replace(', ', ' and ') if len(rep.tickets) == 2 else what} {verb} as specified{acs} on the build under test{again}."
    pages = ", ".join(dict.fromkeys(str(r.get("target") or name) for name, r in rep.runs))
    return f"Explore {pages or 'the app'} for defects a user would meet, with the risk-based heuristics."


def scope_section(rep: Report):
    plans = [_dict(t.get("plan")) for t in rep.tickets]
    inside = [x for p in plans for x in _texts(p.get("scope"))]
    for t in rep.tickets:
        for ac in results.entries(t, "acs"):
            aid = results.ac_id(ac)
            label = " ".join(x for x in (disp_id(aid), " ".join(core.as_text(ac.get("text")).split())) if x)
            inside.append((f"{t['key']} " if rep.multi else "") + (label or "an acceptance criterion with no text"))
    if not rep.tickets:
        inside += list(dict.fromkeys(str(r.get("target") or name) for name, r in rep.runs))
    outside = [x for p in plans for x in _texts(p.get("out_of_scope"))]
    outside += [x for _, r in rep.runs for cat, x in results.not_tested(r) if cat in ("out_of_scope", "safety")]
    listed = lambda xs: bullets([f"- {md.paragraph(x)}" for x in dict.fromkeys(xs)])
    return [
        "### Objective",
        md.paragraph(_objective(rep)),
        "### In Scope",
        listed(inside) if inside else "The pages and test cases under Results.",
        "### Out of Scope",
        listed(outside) if outside else NO_EXCLUSIONS,
    ]


# ---------- 4. Methodology
def _approach(rep: Report):
    pages = list(dict.fromkeys(str(r.get("target") or name) for name, r in rep.runs))
    if rep.kind == "analysis":
        return "Static analysis of the ticket (Stage 1): its acceptance criteria, the pages they touch, risks and open questions. No browser was used."
    if rep.kind == "plan":
        return "Test design from the ticket's acceptance criteria (Stage 2). No test has been executed yet."
    if not rep.runs:
        return "No test run has reported yet."
    return (
        f"Black-box testing in a real browser with Playwright (playwright-cli), one explorer per page "
        f"({', '.join(pages)}), each recording its results as it ran."
    )


def _method_lines(rep: Report):
    plans = [_dict(t.get("plan")) for t in rep.tickets]
    approach = [x for p in plans for x in _texts(p.get("approach"))]
    techniques = sorted(
        {
            str(c["technique"]).strip()
            for c in rep.folder.cases
            if isinstance(c.get("technique"), str) and c["technique"].strip()
        }
    )
    heuristics = sorted(
        {
            core.heuristic_id(c["heuristic"])
            for _, r in rep.runs
            for p in results.entries(r, "pages")
            for c in results.entries(p, "coverage")
            if core.norm(c.get("heuristic"))
        }
    )
    sources = ["the Jira ticket and its acceptance criteria"] if rep.tickets else []
    sources += ["the test plan"] if rep.folder.plan.get("cases") or rep.kind == "plan" else []
    sources += ["results kept from an earlier build"] if rep.prior_all else []
    sources += ["the app's code map"] if any(rep.shared.values()) else []
    sources += ["source code analysis"] if _source_analysis(rep) else []
    sources += ["the app's pages as the explorers found them"] if rep.runs else []
    return [
        (label, text)
        for label, text in (
            ("Approach", "; ".join(approach)),
            ("Techniques", ", ".join(techniques)),
            ("Heuristics exercised", ", ".join(heuristics)),
            ("Information sources", ", ".join(sources)),
        )
        if text
    ]


def _flat_value(v):
    """A plan value on one line: a list joined, an object as `key: value` pairs; '' for none."""
    if isinstance(v, dict):
        return "; ".join(f"{k}: {_flat_value(x)}" for k, x in v.items() if _flat_value(x))
    return "; ".join(_texts(v))


def preconditions_rows(rep: Report):
    """The populated rows of Preconditions and Test Configuration, each value scrubbed of secrets."""
    plan = rep.folder.plan
    env = _dict(plan.get("env"))
    url, browser = _env_parts(plan, rep.runs)
    plans = [_dict(t.get("plan")) for t in rep.tickets]
    data = "; ".join(x for p in plans for x in _texts(p.get("test_data")))
    rows = [
        ("Application URL", url),
        ("Build / Version", build_text(rep) if rep.runs else ""),
        ("Browser / Version", browser),
        ("User Role", ran_as(rep.runs).removeprefix("as ") or _flat_value(env.get("role") or env.get("user_role"))),
        ("Test Data", "; ".join(x for x in (data, _flat_value(env.get("test_data"))) if x)),
        ("Feature Flags", _flat_value(env.get("feature_flags"))),
        ("Dependencies", _flat_value(env.get("dependencies"))),
        ("Initial Application State", _flat_value(env.get("initial_state"))),
    ]
    return [(k, scrub.redact(" ".join(str(v).split()))) for k, v in rows if str(v).strip()]


def methodology_section(rep: Report):
    lines = [f"- **{k}:** {md.cell(v)}" for k, v in _method_lines(rep)]
    rows = preconditions_rows(rep)
    return [
        md.paragraph(_approach(rep)),
        *([bullets(lines)] if lines else []),
        "### Preconditions and Test Configuration",
        table(("Field", "Details"), rows) if rows else "No preconditions or test configuration were recorded.",
    ]


# ---------- 5. Acceptance Criteria Traceability
def ac_status(rep: Report, t, ac):
    """(status, note) of one AC: Not Met, Requires Clarification, Not Verified, Partially Met or Met (docs/GUIDE.md)."""
    aid = results.ac_id(ac)
    if not aid:
        return "Not Verified", "no id: no test case can cover it"
    i, key = rep.info[t["key"]], results.ac_key(aid)
    covering = [c for c in i.mine + i.prior if key in results.case_acs(c)]
    if not rep.with_status:
        return "Not Verified", "not executed yet" if covering else "no test case yet"
    if not covering:
        return "Not Verified", "not covered by a test case"
    now = [c for c in covering if not c.get("prior")]
    linked = [b for b in rep.folder.bugs if any(results.bug_refs(b) & results.case_bugs(c) for c in covering)]
    ids = lambda cs: ", ".join(disp_id(c["id"]) for c in cs)
    failed = [c for c in now if c["status"] == "FAIL"]
    serious = [b for b in linked if results.is_serious(b)]
    if failed or serious:
        return "Not Met", "; ".join(
            x
            for x in (
                f"{ids(failed)} failed" if failed else "",
                f"{len(serious)} serious confirmed defect(s)" if serious else "",
            )
            if x
        )
    asked = [c for c in now if c["status"] == "QUESTION"]
    plain = lambda q: " ".join(q["text"].upper().split())
    blocking = [
        q
        for q in blocking_questions(t, rep.folder)
        if key in re.findall(r"AC-?\d+", plain(q)) or not re.search(r"\bAC-?\d+", plain(q))
    ]
    if asked or blocking:
        return "Requires Clarification", f"{ids(asked)} inconclusive" if asked else "an open blocking question"
    passed = [c for c in covering if c["status"] == "PASS"]
    if not passed:
        return "Not Verified", f"{ids(covering)} not executed or blocked"
    gaps = [
        f"{ids(c for c in covering if c.get('prior'))} verified on an earlier build"
        if any(c.get("prior") for c in covering)
        else "",
        f"{ids(c for c in now if c['status'] in ('BLOCKED', 'NOT_RUN'))} not executed or blocked"
        if any(c["status"] in ("BLOCKED", "NOT_RUN") for c in now)
        else "",
        "requirements changed" if results.drift_of(t) else "",
        f"{len(linked)} lesser or suspected defect(s)" if linked else "",
    ]
    if any(gaps):
        return "Partially Met", "; ".join(x for x in gaps if x)
    return "Met", f"{plural(len(passed), 'covering case')} passed"


def _ac_rows(rep: Report):
    rows = []
    for t in rep.tickets:
        acs = _list(t.get("acs"))
        for ac in acs:
            ac = ac if isinstance(ac, dict) else {"text": ac}
            aid, key = results.ac_id(ac), results.ac_key(results.ac_id(ac))
            mine = rep.info[t["key"]]
            covering = [
                disp_id(c["id"])
                for c in sorted(mine.mine + mine.prior, key=case_sort_key)
                if aid and key in results.case_acs(c)
            ]
            status, note = ac_status(rep, t, ac)
            label = (f"{t['key']} / " if rep.multi else "") + (disp_id(aid) if aid else "(no id)")
            rows.append(
                (label, " ".join(core.as_text(ac.get("text")).split()), ", ".join(covering) or "—", status, note)
            )
    return rows


def _inferred(c):
    """Whether a case checks behaviour no requirement documents: one read from code or resting on an open question."""
    said = " ".join(core.as_text(x) for x in (c.get("title"), c.get("expected")))
    return "(from code)" in said or bool(re.search(r"\bsee q\d+\b", said, re.I)) or c.get("status") == "QUESTION"


def _trace_notes(rep: Report):
    label = lambda t, a: (t["key"] + " / " if rep.multi else "") + disp_id(results.ac_id(a))
    uncovered = [label(t, a) for t, a in _uncovered(rep)]
    notes = [f"Not covered by a test case: {'; '.join(uncovered)}."] if uncovered else []
    for t in rep.tickets:
        acs = _list(t.get("acs"))
        no_id = sum(not (isinstance(a, dict) and results.ac_id(a)) for a in acs)
        them = "it" if no_id == 1 else "them"
        notes += [f"{t['key']}: {criteria(no_id)} with no id: no test case can cover {them}."] if no_id else []
        notes += (
            [f"{t['key']}: the requirements changed after the test plan was made: {results.drift_of(t)}."]
            if results.drift_of(t)
            else []
        )
    inferred = [disp_id(c["id"]) for c in all_cases(rep) if _inferred(c)]
    if inferred:
        notes.append(
            "The criteria above are the ticket's documented requirements; these checks are inferred (from code or an "
            f"unconfirmed assumption) and are not requirements until confirmed: {', '.join(inferred)}."
        )
    if not rep.with_status:
        notes.append("Nothing has been executed yet: every criterion stays Not Verified until the tests run.")
    return notes


def ac_section(rep: Report):
    if not any(isinstance(t.get("acs"), list) and t["acs"] for t in rep.tickets):
        return []
    notes = _trace_notes(rep)
    head = ("ID", "Acceptance Criterion", "Related Test Cases", "Status", "Notes")
    return [table(head, _ac_rows(rep)), *([bullets([f"- {md.paragraph(x)}" for x in notes])] if notes else [])]


# ---------- 6. Results
RESULTS_HEAD = ("ID", "Scenario", "Expected Behavior Source", "Expected Result", "Actual Result", "Status", "Evidence")


def _case_acs_shown(rep: Report, c):
    acs = sorted(results.case_acs(c), key=lambda a: [int(x) if x.isdigit() else x for x in re.split(r"(\d+)", a)])
    return [(f"{c['ticket']} / " if rep.multi and isinstance(c.get("ticket"), str) else "") + disp_id(a) for a in acs]


def expected_behavior_source(rep: Report, c):
    """Where a case's expected result comes from, never the app's own behaviour: what the plan says, else its ACs, an
    open question, the source code, a defensive invariant, or the test plan's own heuristic."""
    said = " ".join(core.as_text(c.get("expected_source")).split())
    if said:
        return said
    if acs := _case_acs_shown(rep, c):
        return ", ".join(acs)
    text = " ".join(core.as_text(x) for x in (c.get("title"), c.get("expected")))
    if re.search(r"\bsee q\d+\b", text, re.I) or c.get("status") == "QUESTION":
        return "Unconfirmed assumption (open question)"
    if "(from code)" in text:
        return "Source code (unconfirmed as requirement)"
    if str(c.get("technique") or "").strip().lower() == "negative":
        return "Defensive invariant / past defect history"
    return "Test plan / general QA heuristic"


def _scenario(rep: Report, c):
    title = " ".join(core.as_text(c.get("title")).split())
    tag = ", ".join(_case_acs_shown(rep, c))
    if (
        not tag
        and isinstance(c.get("ticket"), str)
        and c["ticket"]
        and (rep.multi or c["ticket"] not in rep.folder.keys)
    ):
        tag = c["ticket"]
    return " ".join(x for x in (f"[{tag}]" if tag else "", title) if x) or "untitled"


def _actual(rep: Report, c):
    actual, notes = " ".join(core.as_text(c.get("actual")).split()), " ".join(core.as_text(c.get("notes")).split())
    said = f"{_sentence(actual)} Notes: {notes}" if actual and notes else actual or notes
    if c.get("prior") or c.get("kept"):
        said = " ".join(
            x
            for x in (
                said,
                f"({KEPT_VERB.get(c['status'], 'recorded')} on build {c.get('build') or core.UNKNOWN}, not re-run here)",
            )
            if x
        )
    if not said and c["status"] == "NOT_RUN":
        return "Not executed" if rep.with_status else "Not executed yet"
    return said or "—"


def _case_evidence(rep: Report, c):
    shown = ev_refs(rep, {f"evidence/{c['id']}.png"}) if c["status"] == "FAIL" else []
    shown = [x + (" (not highlighted)" if c.get("annotated") is False else "") for x in shown]
    found = _finding_ids(rep, c)
    said = core.as_text(c.get("bug")).strip()
    keys = [k for k in dict.fromkeys(workspace.KEY_RE.findall(said.upper())) if not re.fullmatch(r"BUG-\d+", k)]
    other = keys if found else [md.cell(said)] if said and results.names_bug(said) else []  # a Jira key it names
    return md.Raw(", ".join(shown + found + other) or "—")


def results_rows(rep: Report):
    rows = []
    for c in all_cases(rep):
        status = STATUS_WORD[c["status"]] if rep.with_status else "NOT EXECUTED"
        expected = " ".join(core.as_text(c.get("expected")).split()) or "—"
        rows.append(
            (
                md.Raw(fmt_case_id(c["id"])),
                _scenario(rep, c),
                expected_behavior_source(rep, c),
                expected,
                _actual(rep, c),
                status,
                _case_evidence(rep, c),
            )
        )
    return rows


def summary_rows(statuses):
    n = lambda w: sum(s == w for s in statuses)
    rows = [("Passed", n("PASS")), ("Failed", n("FAIL")), ("Blocked", n("BLOCKED"))]
    rows += [("Inconclusive", n("INCONCLUSIVE"))] if n("INCONCLUSIVE") else []
    return [*rows, ("Not Executed", n("NOT EXECUTED")), ("Total", len(statuses))]


def _esc_bold(v):
    return md.one_line(v).replace("*", "\\*")


def _steps_parts(rep: Report):
    """The fold's blocks: each ticket's ACs, then each case's page, priority, steps and expected result."""
    parts = []
    for t in rep.tickets:
        acs = results.entries(t, "acs")
        if acs:
            parts.append(f"**Acceptance criteria of {_esc_bold(t['key'])}**")
            items = []
            for ac in acs:
                page = (
                    f" (page: {' '.join(ac['route'].split())})"
                    if isinstance(ac.get("route"), str) and ac["route"].strip()
                    else ""
                )
                text = " ".join(
                    x for x in (disp_id(results.ac_id(ac)), " ".join(core.as_text(ac.get("text")).split())) if x
                )
                items.append(f"- {md.paragraph((text or 'untitled') + page)}")
            parts.append(bullets(items))
    for c in all_cases(rep):
        head = " — ".join(x for x in (f"**{fmt_case_id(c['id'])}**", _esc_bold(c.get("title"))) if x)
        where = [
            f"Page: {md.one_line(c['route'])}" if c.get("route") else "",
            f"Priority: {md.one_line(c['priority'])}" if c.get("priority") else "",
        ]
        parts.append(" · ".join(x for x in (head, *where) if x))
        steps = c.get("steps")
        if isinstance(steps, list) and steps:
            parts.append("\n".join(f"{i}. {md.paragraph(x)}" for i, x in enumerate(steps, 1)))
        elif steps and not isinstance(steps, (list, dict)):
            parts.append(md.paragraph(steps))
        parts += [f"Expected: {md.cell(c['expected'])}"] if c.get("expected") else []
    return parts


def results_section(rep: Report):
    rows = results_rows(rep)
    blocks = [table(RESULTS_HEAD, rows)] if rows else ["No test cases yet: they come with the test plan (Stage 2)."]
    blocks += ["### Results Summary", table(("Status", "Count"), summary_rows([r[5] for r in rows]))]
    parts = _steps_parts(rep)
    return blocks + (
        [fold("Acceptance Criteria and Test Steps", parts, opened=rep.kind == "analysis")] if parts else []
    )


# ---------- 7. Findings
def _found_by(rep: Report, b):
    return [c for c in all_cases(rep) if results.bug_refs(b) & results.case_bugs(c)]


def _classification(rep: Report, b):
    cls = results.first_word(b.get("classification"))
    word = {"confirmed": "Confirmed defect", "suspected": "Suspected defect"}.get(cls) or (
        " ".join(core.as_text(b.get("classification")).split()).capitalize() or "Unclassified"
    )
    if not b.get("id") and b.get("hash"):
        word += f" (known bug {str(b['hash'])[:12]}, seen again)"
    status, known = jira_of(b, rep.folder.states)
    return word + (f"; in Jira as {known} ({status})" if known else "")


def _finding_confidence(rep: Report, b):
    cls = results.first_word(b.get("classification"))
    if cls == "suspected":
        return "Low"
    return "High" if cls == "confirmed" and not filing_doubt(b, rep.folder) else "Medium"


def _root_cause(draft: ParsedDraft):
    if not draft.notes:
        return UNDETERMINED
    return draft.notes if results.first_word(draft.notes) in ROOT_CAUSE_WORDS else f"Suspected: {draft.notes}"


def _bug_advice(rep: Report, b, found):
    """What to do about one finding, in words (no command: those are in the handoff)."""
    status, known = jira_of(b, rep.folder.states)
    doubt = filing_doubt(b, rep.folder)
    cases = ", ".join(disp_id(c["id"]) for c in found)
    spec = b.get("id") and has_image(Path(rep.folder.run_dir) / "repro" / f"{b['id']}.spec.ts")
    if known:
        advice = f"Already tracked in Jira as {known} ({status}): add this sighting there and retest once it is fixed."
    elif results.first_word(b.get("classification")) == "confirmed":
        advice = (
            "Fix it, then retest"
            + (f" {cases}" if cases else "")
            + (" and keep its repro spec as a regression test" if spec else "")
            + "."
        )
    elif results.first_word(b.get("classification")) == "suspected":
        advice = "Reproduce it from a clean state to confirm or rule it out before it is filed."
    else:
        advice = "Review it, then confirm or dismiss it."
    return (f"Check before filing: {doubt}. " if doubt else "") + advice


def _finding_items(rep: Report, b, owners):
    run_dir, bid = Path(rep.folder.run_dir), b.get("id") or ""
    draft = parse_bug_draft(run_dir / "bugs" / f"{bid}.md") if bid else parse_bug_draft(run_dir / "bugs" / "none")
    found = _found_by(rep, b)
    where = [
        f"on {b['route']}" if b.get("route") else "",
        "found by "
        + "; ".join(
            disp_id(c["id"]) + (f" ({', '.join(_case_acs_shown(rep, c))})" if results.case_acs(c) else "")
            for c in found
        )
        if found
        else "",
        f"ticket {', '.join(owners)}" if owners and (rep.multi or set(owners) - set(rep.folder.keys)) else "",
        "no ticket's verdict counts it" if rep.tickets and not owners else "",
    ]
    title = draft.title or core.as_text(b.get("title")) or bid or "untitled finding"
    first = lambda f: next((" ".join(core.as_text(c.get(f)).split()) for c in found if c.get(f)), "")
    return (
        [
            ("Classification", _classification(rep, b)),
            ("Severity", severity(b)),
            ("Confidence", _finding_confidence(rep, b)),
            (
                "Description",
                _sentence(" ".join(title.split()) + (f" ({'; '.join(x for x in where if x)})" if any(where) else "")),
            ),
            ("Expected Behavior", draft.expected or first("expected") or "Not recorded"),
            (
                "Actual Behavior",
                draft.actual or first("actual") or " ".join(core.as_text(b.get("symptom")).split()) or "Not recorded",
            ),
            ("Impact", draft.impact or f"Not described in a draft; rated {severity(b)}."),
            ("Root Cause", _root_cause(draft)),
        ],
        draft,
        found,
    )


def finding_blocks(rep: Report, n, b, owners):
    items, draft, found = _finding_items(rep, b, owners)
    lines = [f"- **{k}:** {md.cell(display_text(rep, v))}" for k, v in items]
    steps = draft.steps or (found[0].get("steps") if found and isinstance(found[0].get("steps"), list) else [])
    if steps:
        lines.append(
            "- **Reproduction Steps:**\n"
            + "\n".join(f"  {i}. {md.paragraph(display_text(rep, x))}" for i, x in enumerate(steps, 1))
        )
    else:
        lines.append("- **Reproduction Steps:** Not recorded")
    rels = {rel for rel, _ in _bug_files(b)}
    plain = lambda rel: (
        b.get("annotated") is False and rel.lower().endswith(".png") and not rel.lower().endswith("-console.png")
    )  # a screenshot taken without its box; a console card is no screenshot
    shown = [ev_link(x) + (" (not highlighted)" if plain(x.rel) else "") for x in rep.evidence if x.rel in rels]
    lines.append(f"- **Evidence:** {', '.join(shown) or 'None attached'}")
    lines.append(f"- **Recommendation:** {md.cell(_bug_advice(rep, b, found))}")
    title = draft.title or core.as_text(b.get("title")) or bug_label(b) or "untitled finding"
    return [f"### {fmt_finding_id(n)} — {md.heading(title)}", bullets(lines)]


def findings_section(rep: Report):
    return [x for n, (b, o) in enumerate(zip(rep.folder.bugs, rep.owners), 1) for x in finding_blocks(rep, n, b, o)]


# ---------- 8. Source Code Analysis (only when the plan holds one: never made up from the code map)
def _source_analysis(rep: Report):
    sa = rep.folder.plan.get("source_analysis")
    keys = ("summary", "components", "execution_flow", "observations", *DEPENDENCY_NOTES)
    return sa if isinstance(sa, dict) and any(sa.get(k) for k in keys) else {}


# source_analysis's notes on the dependency trace (references/feature-trace.md), each a list of texts but the last
DEPENDENCY_NOTES = {
    "circular_dependencies": "Circular dependency",
    "inaccessible_areas": "Not traced (inaccessible)",
    "uncertain_areas": "Uncertain",
    "memory_verified": "Memory and code map against the source",
}


def _observation(x):
    if isinstance(x, dict):
        label = {"confirmed": "Confirmed", "hypothesis": "Hypothesis"}.get(
            str(x.get("status") or "").strip().lower(), ""
        )
        text = " ".join(core.as_text(x.get("text")).split())
        return f"{label}: {text}" if label and text else text
    return " ".join(core.as_text(x).split())


def source_section(rep: Report):
    sa = _source_analysis(rep)
    if not sa:
        return []
    rev = " ".join(core.as_text(sa.get("revision")).split())
    blocks = [
        md.paragraph(
            " ".join(
                x
                for x in (
                    f"Source inspected at revision {rev}." if rev else "",
                    " ".join(core.as_text(sa.get("summary")).split()),
                )
                if x
            )
            or "Source code was inspected."
        )
    ]
    comps = (
        [c for c in sa.get("components") or [] if isinstance(c, dict)] if isinstance(sa.get("components"), list) else []
    )
    if comps:
        rows = [
            tuple(_flat_value(c.get(k)) or "—" for k in ("component", "location", "responsibility", "observations"))
            for c in comps
        ]
        blocks.append(table(("Component", "Source Location", "Responsibility", "Relevant Observations"), rows))
    flow = sa.get("execution_flow")
    if isinstance(flow, list) and _texts(flow):
        blocks += ["### Execution Flow", "\n".join(f"{i}. {md.paragraph(x)}" for i, x in enumerate(_texts(flow), 1))]
    elif _texts(flow):
        blocks += ["### Execution Flow", md.paragraph(_texts(flow)[0])]
    obs = [
        o for o in map(_observation, sa.get("observations") if isinstance(sa.get("observations"), list) else []) if o
    ]
    if obs:
        blocks += ["### Technical Observations", bullets([f"- {md.paragraph(x)}" for x in obs])]
    notes = [f"- {label}: {md.paragraph(x)}" for k, label in DEPENDENCY_NOTES.items() for x in _texts(sa.get(k))]
    if notes:
        blocks += ["### Dependency Notes", bullets(notes)]
    return blocks


# ---------- 9. Coverage and Limitations
def _limitations(rep: Report):
    """What this testing did not establish, one line each (display ids, unescaped)."""
    out = [
        f"{(t['key'] + ' / ') if rep.multi else ''}{disp_id(results.ac_id(a))} is not covered by a test case."
        for t, a in _uncovered(rep)
    ]
    for c in rep.prior_all:
        out.append(
            f"{disp_id(c['id'])} was verified on build {c.get('build') or core.UNKNOWN} and not re-run on this build."
        )
    if rep.runs and not _known_builds(rep):
        out.append("The build under test is unknown: no run could read it.")
    for name, r in rep.runs:
        word, where = results.first_word(r.get("status")), r.get("target") or name
        if word == "blocked":
            out.append(
                _sentence(
                    f"The run on {where} ended BLOCKED"
                    + (f": {' '.join(str(r['summary']).split())}" if r.get("summary") else "")
                )
            )
        elif word != "completed":
            out.append(f"The run on {where} did not finish ({r.get('status') or 'no status'}).")
    out += [f"{x} unreadable: its results are not counted." for x in rep.unread]
    out += [
        f"{disp_id(cid)} failed without an evidence image."
        for cid in evidence_gaps(rep.folder.cases, rep.folder.run_dir)
    ]
    out += [
        f"{disp_id(c['id'])} was {'blocked' if c['status'] == 'BLOCKED' else 'not executed'}."
        for c in rep.folder.cases
        if rep.with_status and c["status"] in ("BLOCKED", "NOT_RUN")
    ]
    out += [
        f"{t['key']}'s requirements changed after its test plan: {results.drift_of(t)}."
        for t in rep.tickets
        if results.drift_of(t)
    ]
    out += [
        f"{x['id']} ({_flat_value(x.get('area')) or '?'}) has no covering test case and no exclusion reason."
        for x in results.impact_items(rep.folder.plan)
        if rep.kind != "analysis" and _impact_coverage(rep, x) == "Uncovered"
    ]
    sa = _source_analysis(rep)
    out += [
        f"{DEPENDENCY_NOTES[k]}: {x}." for k in ("inaccessible_areas", "uncertain_areas") for x in _texts(sa.get(k))
    ]
    if not rep.with_status:
        out.append("Nothing has been executed yet: no result in this report is a test outcome.")
    return out


def not_tested_blocks(runs):
    """Not tested, by category, each group folded."""
    items = [x for _, r in runs for x in results.not_tested(r)]
    blocks = ["### Not Tested"] if items else []
    for key, label in results.NOT_TESTED_CATEGORIES:
        group = [x for k, x in items if k == key]
        if group:
            blocks.append(fold(f"{label} ({len(group)})", ["\n".join(f"- {md.paragraph(x)}" for x in group)]))
    return blocks


def _heuristics(r):
    """{heuristic: its worst result on the run's pages}: fail before blocked before pass."""
    cov, order = {}, ("fail", "blocked", "pass")
    for p in results.entries(r, "pages"):
        for c in results.entries(p, "coverage"):
            if core.norm(c.get("heuristic")):
                h, res = core.heuristic_id(c["heuristic"]), core.coverage_result(c.get("result"))
                if h not in cov or (res in order and (cov[h] not in order or order.index(res) < order.index(cov[h]))):
                    cov[h] = res
    return cov


def sessions_blocks(runs):
    """Each run's page, status, build and heuristics, its stop reason and notes folded."""
    if not runs:
        return []
    blocks = ["### Test Sessions", "Heuristics: ✅ checked, no problem · ❌ problem found · ⛔ could not be checked"]
    for name, r in runs:
        route = r.get("target") or next((p.get("route") for p in results.entries(r, "pages")), "") or name
        icons = ", ".join(f"{h} {COVERAGE_ICON.get(v, v)}" for h, v in _heuristics(r).items())
        title = f"{route} ({r.get('status') or '?'}, build {r.get('build') or '?'})" + (f" — {icons}" if icons else "")
        inner = [f"Stopped: {md.cell(r['stop_reason'])}"] if r.get("stop_reason") else []
        if r.get("notes") or r.get("summary"):
            inner.append(md.paragraph(core.short(r.get("notes") or r.get("summary"), 1500)))
        blocks.append(fold(title, inner))
    return blocks


def coverage_section(rep: Report):
    lims = _limitations(rep)
    blocks = [
        bullets([f"- {md.paragraph(x)}" for x in lims])
        if lims
        else "No coverage gaps recorded: every planned case ran on the build under test."
    ]
    blocks += not_tested_blocks(rep.runs) + sessions_blocks(rep.runs)
    if rep.warnings:
        blocks += ["### Problems Reading This Folder", bullets([f"- {md.one_line(w)}" for w in rep.warnings])]
    return blocks


# ---------- 10. Regression Impact Assessment
_COVERAGE_WORDS = {"verified": "Verified", "blocked": "Blocked", "not": "Not Verified"}


def _page_coverage(rep: Report, page):
    """Verified when a run that finished tested the page, Blocked when its run ended BLOCKED, else Not Verified."""
    words = [
        results.first_word(r.get("status"))
        for _, r in rep.runs
        if core.norm_route(r.get("target")) == core.norm_route(page)
    ]
    return "Blocked" if "blocked" in words else "Verified" if "completed" in words else "Not Verified"


def _impact_coverage(rep: Report, item):
    """An impact_map entry's coverage from its covering cases' results: Failed, then Blocked, Verified when every one
    passed, else Not Verified; with no case, Excluded (a reason given) or Uncovered (an analysis: Not Verified)."""
    ids = results.covering_cases(item)
    if not ids:
        if core.as_text(item.get("exclusion_reason")).strip():
            return "Excluded"
        return "Not Verified" if rep.kind == "analysis" else "Uncovered"
    if not rep.with_status:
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


def _impact_rows(rep: Report):
    """plan.json's impact_map, a row each: `IMP-n area (route)`, why and what covers it, risk, its coverage."""
    rows = []
    for x in results.impact_items(rep.folder.plan):
        route = core.norm_route(x.get("route")) if x.get("route") else ""
        area = " ".join(y for y in (x["id"], _flat_value(x.get("area")), f"({route})" if route else "") if y)
        why = "; ".join(
            y
            for y in (
                ": ".join(z for z in (_flat_value(x.get("dependency_kind")), _flat_value(x.get("relationship"))) if z),
                f"covered by {', '.join(map(disp_id, results.covering_cases(x)))}" if results.covering_cases(x) else "",
                f"excluded: {_flat_value(x.get('exclusion_reason'))}" if _flat_value(x.get("exclusion_reason")) else "",
            )
            if y
        )
        rows.append((area, why or "—", _flat_value(x.get("risk")).capitalize() or "Medium", _impact_coverage(rep, x)))
    return rows


def regression_rows(rep: Report):
    rows = _impact_rows(rep)
    mapped = {core.norm_route(x.get("route")) for x in results.impact_items(rep.folder.plan) if x.get("route")}
    said = rep.folder.plan.get("regression_impact")
    for x in said if isinstance(said, list) else []:
        if isinstance(x, dict) and _flat_value(x.get("area")):
            cov = _COVERAGE_WORDS.get(results.first_word(x.get("coverage_status") or x.get("status")), "Not Verified")
            rows.append(
                (
                    _flat_value(x.get("area")),
                    _flat_value(x.get("reason")) or "—",
                    _flat_value(x.get("risk")).capitalize() or "Medium",
                    cov,
                )
            )
    for page, others in rep.shared.items():
        for other in (o for o in others if core.norm_route(o) not in mapped):  # an impact row names it already
            rows.append(
                (other, f"Calls an endpoint {page} also calls (code map)", "Medium", _page_coverage(rep, other))
            )
    for lead in results.leads(rep.runs):
        if lead.get("kind") in REGRESSION_LEADS:
            area = " ".join(x for x in (lead["route"], _flat_value(lead.get("target"))) if x)
            reason = f"{lead['kind']}: {_flat_value(lead.get('reason')) or 'follow-up lead'}"
            rows.append((area, reason, lead["priority"].capitalize(), _page_coverage(rep, lead["route"])))
    for page in dict.fromkeys(core.norm_route(c.get("route")) for c in rep.prior_all if c.get("route")):
        ids = ", ".join(disp_id(c["id"]) for c in rep.prior_all if core.norm_route(c.get("route")) == page)
        rows.append(
            (page, f"{ids} passed on an earlier build and was not re-run on this one", "Medium", "Not Verified")
        )
    return list(dict.fromkeys(rows))


def regression_section(rep: Report):
    rows = regression_rows(rep)
    if not rows:
        return []
    gaps = [r[0] for r in rows if r[3] != "Verified"]
    note = (
        f"Not verified on this build: {', '.join(dict.fromkeys(gaps))}."
        if gaps
        else "Every affected area was verified on this build."
    )
    return [
        table(("Affected Area", "Reason for Potential Impact", "Risk", "Coverage Status"), rows),
        md.paragraph(note),
    ]


# ---------- 11. Risks and Outstanding Concerns
def _confirmed_problems(rep: Report):
    out = [
        f"{fmt_finding_id(n)} {md.one_line(bug_title(b, rep.folder.run_dir) or 'untitled')} ({md.one_line(severity(b))}): a confirmed defect."
        for n, b in enumerate(rep.folder.bugs, 1)
        if results.first_word(b.get("classification")) == "confirmed" and not filing_doubt(b, rep.folder)
    ]
    named = lambda c: " ".join(x for x in (fmt_case_id(c["id"]), md.one_line(c.get("title"))) if x)
    out += [f"{named(c)} failed." for c in rep.folder.cases if c["status"] == "FAIL"]
    for target, c in rep.changed:
        if c and c["unapproved"]:
            what = "; ".join(c["unapproved_said"]) or f"{plural(len(c['calls']), 'kind')} of call that can change data"
            out.append(
                f"The run on {md.one_line(target)} was approved to change no app data and changed or may have changed: {md.one_line(what)}."
            )
    return out


def _potential_concerns(rep: Report):
    out = [
        f"{fmt_finding_id(n)} {md.one_line(bug_title(b, rep.folder.run_dir) or 'untitled')} ({md.one_line(rating(b))})"
        + (f": {md.one_line(filing_doubt(b, rep.folder))}" if filing_doubt(b, rep.folder) else "")
        for n, b in enumerate(rep.folder.bugs, 1)
        if results.first_word(b.get("classification")) != "confirmed" or filing_doubt(b, rep.folder)
    ]
    out += [
        f"{md.one_line(t['key'])}: the requirements changed after the test plan: {md.one_line(results.drift_of(t))}"
        for t in rep.tickets
        if results.drift_of(t)
    ]
    for t in rep.tickets:
        risks = _texts((_dict(t.get("plan"))).get("risks"))
        out += [f"{'' if rep.single else md.one_line(t['key']) + ': '}Risk: {md.cell(x)}" for x in risks]
    out += [
        f"Follow-up lead ({md.one_line(x['priority'])}) {md.one_line(x['route'])}"
        + (f" ({md.one_line(x['kind'])})" if x.get("kind") else "")
        + ": "
        + md.cell(": ".join(str(x[f]) for f in ("target", "reason") if x.get(f)))
        for x in results.leads(rep.runs)[:10]
    ]
    out += [f"{md.one_line(x)} could not be read: its results are not counted." for x in rep.unread]
    return [x.rstrip(".") + "." for x in out]


def signal_blocks(triaged):
    """The browser signals no bug explains, with their counts, and the third-party ones counted and folded."""
    unexplained = [(route, key, n) for route, (sig, _) in triaged for key, n in sig]
    third = sum(n for _, (_, n) in triaged)
    if not (unexplained or third):
        return []
    blocks = ["#### Browser Signals No Bug Explains" + (f" ({len(unexplained)})" if unexplained else "")]
    cut = signals.SIGNALS_SHOWN  # a severe one past the cut is listed too: the handoff sends the reader here for it
    shown = unexplained[:cut] + [x for x in unexplained[cut:] if signals.signal_severity(x[1]) == "severe"]
    lines = [f"- {md.one_line(route)}: {md.one_line(key)}" + (f" (×{n})" if n > 1 else "") for route, key, n in shown]
    if len(unexplained) > len(shown):
        lines.append(
            f"- +{len(unexplained) - len(shown)} more: see the request and console logs in the folder's `.data/`"
        )
    blocks += ["\n".join(lines)] if lines else []
    if third:  # a CDN or map-tile failure can still break the page: counted, folded, never mixed with the app's
        blocks.append(
            fold(
                f"{third} third-party signal(s) (hosts outside allowedHosts)",
                ["Failed requests to hosts outside `allowedHosts`: see the request logs in the folder's `.data/`."],
            )
        )
    return blocks


def risks_section(rep: Report):
    confirmed, potential, sig = _confirmed_problems(rep), _potential_concerns(rep), signal_blocks(rep.triaged)
    if not (confirmed or potential or sig):
        return []
    listed = lambda xs, none: bullets([f"- {x}" for x in xs]) if xs else none
    return [
        "### Confirmed Problems",
        listed(confirmed, "None confirmed."),
        "### Potential Concerns",
        listed(potential, "None beyond the browser signals below." if sig else "None identified."),
        *sig,
    ]


# ---------- 12. Questions for the Team
def question_entries(rep: Report):
    """[(Q-id, question or None, QUESTION case or None)]: every merged question (the open ones first, by priority, then
    the resolved ones), then each inconclusive case no open question is about."""
    open_qs = [q for q in rep.questions if not q["resolved"]]
    out: list[tuple[JsonObj | None, JsonObj | None]] = [(q, None) for q in rep.questions]
    out += [(None, c) for c in rep.folder.cases if c["status"] == "QUESTION" and not results.asked(c, open_qs)]
    return [(fmt_question_id(n), q, c) for n, (q, c) in enumerate(out, 1)]


def _question_status(q):
    if q["resolved"]:
        return "Resolved"
    rank = results.question_rank(q)
    tag = "[LOW]" in q["text"].upper()
    return ("Open (Blocking)", "Open (High)", "Open (Low)" if tag else "Open")[rank]


def questions_section(rep: Report):
    blocks = []
    for qid, q, c in question_entries(rep):
        if q is not None:
            where = ", ".join(str(w) for w in q["where"])
            answer = "; ".join(
                x for x in (q["answer"], q.get("resolution_impact") and f"Impact: {q['resolution_impact']}") if x
            )
            items = [
                ("Question", q["text"] + (f" (raised in {where})" if where else "")),
                ("Status", _question_status(q)),
                ("Current Assumption", q.get("assumption") or NO_ASSUMPTION),
                ("Resolution", (answer or "Resolved") if q["resolved"] else "Pending"),
            ]
        else:
            said = " ".join(x for x in (core.as_text(c.get("notes")), core.as_text(c.get("actual"))) if x)
            items = [
                (
                    "Question",
                    f"{disp_id(c['id'])} {' '.join(core.as_text(c.get('title')).split())} is inconclusive: {' '.join(said.split()) or 'its expected behaviour needs clarification'}",
                ),
                ("Status", "Open (Inconclusive test case)"),
                ("Current Assumption", NO_ASSUMPTION),
                ("Resolution", "Pending"),
            ]
        blocks += [f"### {qid}", bullets([f"- **{k}:** {md.cell(v)}" for k, v in items])]
    return blocks


# ---------- 13. Automation Opportunities
_API_RE = re.compile(
    r"\b(api|endpoint|status code|[45]\d\d|permission|forbidden|unauthori[sz]ed|server|response)\b", re.I
)
_UNIT_RE = re.compile(
    r"\b(boundary|valid\w*|invalid|reject\w*|accept\w*|format|limit|range|min\w*|max\w*|round\w*)\b", re.I
)


def _layer(rep: Report, c):
    """(layer, why) for automating one case: a confirmed UI bug's repro spec is extended, an API rule is checked at the
    API, a validation rule in a unit test, and only a workflow end to end."""
    text = " ".join(core.as_text(c.get(k)) for k in ("title", "expected", "technique", "actual"))
    specs = [
        (fmt_finding_id(n), f"repro/{b['id']}.spec.ts")
        for n, b in enumerate(rep.folder.bugs, 1)
        if b.get("id")
        and results.bug_refs(b) & results.case_bugs(c)
        and has_image(Path(rep.folder.run_dir) / "repro" / f"{b['id']}.spec.ts")
    ]
    if specs:
        fid, spec = specs[0]
        return "End-to-End", f"Extend {fid}'s repro spec ({spec}) rather than write a new one: it replays the defect."
    if _API_RE.search(text):
        return (
            "API / Integration",
            "The rule is the server's: an API test checks it faster and more reliably than the page.",
        )
    if _UNIT_RE.search(text) or str(c.get("technique") or "").lower() in (
        "boundary",
        "validation",
        "input-format",
        "equivalence",
    ):
        return (
            "Unit",
            "A validation rule: a unit test covers each value; one API check confirms the server enforces it.",
        )
    return "End-to-End", "A user workflow across the page: only an end-to-end test covers it whole."


def automation_rows(rep: Report):
    said = rep.folder.plan.get("automation_opportunities")
    if isinstance(said, list):
        return [
            (
                _flat_value(x.get("test_case") or x.get("case")) or "—",
                _flat_value(x.get("layer")) or "—",
                _flat_value(x.get("priority")) or "Medium",
                _flat_value(x.get("rationale")) or "—",
            )
            for x in said
            if isinstance(x, dict)
        ]
    if not rep.with_status or not rep.runs:
        return []
    confirmed = [b for b in rep.folder.bugs if results.first_word(b.get("classification")) == "confirmed"]
    picked = [
        c
        for c in all_cases(rep)
        if c["status"] in ("PASS", "FAIL")
        and (
            str(c.get("priority") or "").upper() == "P1"
            or any(results.bug_refs(b) & results.case_bugs(c) for b in confirmed)
        )
    ]
    rows = []
    for c in picked:
        layer, why = _layer(rep, c)
        serious = any(results.is_serious(b) and results.bug_refs(b) & results.case_bugs(c) for b in confirmed)
        prio = "High" if serious or str(c.get("priority") or "").upper() == "P1" else "Medium"
        rows.append(
            (
                " ".join(x for x in (disp_id(c["id"]), " ".join(core.as_text(c.get("title")).split())) if x),
                layer,
                prio,
                why,
            )
        )
    return rows


def automation_section(rep: Report):
    rows = automation_rows(rep)
    return [table(("Test Case", "Recommended Test Layer", "Priority", "Rationale"), rows)] if rows else []


# ---------- 14. Test Data and Environment Changes
_MADE_RE = re.compile(r"\b(creat\w*|add\w*|insert\w*|new|upload\w*|post\w*)\b", re.I)
_GONE_RE = re.compile(r"\b(delet\w*|remov\w*|purg\w*|destroy\w*)\b", re.I)
_BACK_RE = re.compile(r"\b(restor\w*|revert\w*|reset|undo\w*|undid)\b", re.I)


def change_row(text, later):
    """(resource, action, cleanup) of one line a run listed under `changes`; `later`: the lines after it on that run,
    which may say it was cleaned up."""
    made, gone = _MADE_RE.search(text), _GONE_RE.search(text)
    action = "Created" if made and (not gone or made.start() < gone.start()) else "Deleted" if gone else "Modified"
    hit = made or gone
    rest = " ".join([text[hit.end() :] if hit else "", *later])
    if action == "Created":
        cleanup = "Removed" if _GONE_RE.search(rest) else "Outstanding"
    elif action == "Modified":
        cleanup = "Restored" if _BACK_RE.search(" ".join([text, *later])) else "Outstanding"
    else:
        cleanup = "Not Required" if re.search(r"\b(again|it|test data|qa-sdet)\b", text, re.I) else "Outstanding"
    return text, action, cleanup


def data_change_rows(rep: Report):
    rows = []
    for target, c in rep.changed:
        said = list(c["said"]) if c else []
        rows += [((f"{x} (on {target})"), *change_row(x, said[k + 1 :])[1:]) for k, x in enumerate(said)]
    for label, page, what in rep.leftovers:
        action = "Created" if label.startswith("Left") else "Created (by an earlier run)"
        rows.append((f"{what} (on {page})", action, "Outstanding"))
    return rows


def _change_notes(rep: Report):
    out = []
    for target, c in rep.changed:
        if c and (c["calls"] or c["unread"]):
            calls = [call + (f" (×{n})" if n > 1 else "") for call, n in c["calls"]]
            calls += [f"{plural(c['unread'], 'GraphQL or RPC call')} nobody read"] if c["unread"] else []
            out.append(f"Calls that can change data on {target}, as the saved request log shows: {'; '.join(calls)}.")
        if c and (c["said"] or c["calls"] or c["unread"]):
            out.append(f"Approved for the run on {target}: {'; '.join(c['allowed']) or 'nothing'}.")
    may = _texts(rep.folder.plan.get("may_change"))
    if may and not any(c and c["allowed"] for _, c in rep.changed):
        out.append(f"Approved data changes for this test: {'; '.join(may)}.")
    return out


def data_changes_section(rep: Report):
    rows, notes = data_change_rows(rep), _change_notes(rep)
    side = [
        f"The run on {target} was approved to change nothing and "
        + (f"lists: {'; '.join(c['unapproved_said'])}" if c["unapproved_said"] else "sent calls that can change data")
        + ": verify the app's data."
        for target, c in rep.changed
        if c and c["unapproved"]
    ]
    if not (rows or notes or side):
        return []
    blocks = (
        [table(("Resource", "Action Performed", "Cleanup Status"), rows)]
        if rows
        else ["No run recorded a change to the app's data."]
    )
    blocks += [bullets([f"- {md.paragraph(x)}" for x in notes])] if notes else []
    blocks += ["### Unintended Side Effects", bullets([f"- {md.paragraph(x)}" for x in side])] if side else []
    return blocks


# ---------- 15. Recommendations and Next Steps
def _bug_recs(rep: Report):
    out = []
    for n, b in enumerate(rep.folder.bugs, 1):
        found = _found_by(rep, b)
        prio = (
            "High"
            if results.is_serious(b)
            else "Medium"
            if results.first_word(b.get("classification")) == "confirmed"
            else "Low"
        )
        what = f"{fmt_finding_id(n)} {bug_title(b, rep.folder.run_dir) or 'untitled'}"
        out.append((prio, f"{what}: {_bug_advice(rep, b, found)}", f"{_classification(rep, b)}, {severity(b)}."))
    return out


def _question_recs(rep: Report):
    out = []
    for qid, q, c in question_entries(rep):
        if q is not None and not q["resolved"]:
            prio = ("High", "Medium", "Low")[results.question_rank(q)]
            out.append(
                (prio, f"Answer {qid}: {q['text']}", "An open question leaves the expected behaviour unconfirmed.")
            )
        elif c is not None:
            out.append(
                (
                    "Medium",
                    f"Clarify {qid}: what {disp_id(c['id'])} should show.",
                    f"{disp_id(c['id'])} is inconclusive until then.",
                )
            )
    return out


def _run_recs(rep: Report):
    out = [
        (
            "High",
            f"Verify the app data the run on {target} changed without approval.",
            "The run was approved to change nothing.",
        )
        for target, c in rep.changed
        if c and c["unapproved"]
    ]
    stuck = [c for c in rep.folder.cases if rep.with_status and c["status"] in ("BLOCKED", "NOT_RUN")]
    if stuck:
        out.append(
            (
                "Medium",
                f"Retest {', '.join(disp_id(c['id']) for c in stuck)} once what blocked them is resolved.",
                "Their results are unknown.",
            )
        )
    for (name, r), (_, c) in zip(rep.runs, rep.changed):
        lacked = [text for cat, text in results.not_tested(r) if cat == "needs_setup"] if c else []
        if lacked:
            out.append(
                (
                    "Medium",
                    f"Approve or set up what the run on {r.get('target') or name} lacked, then run it again: {'; '.join(lacked)}.",
                    "An explorer builds no setup of its own.",
                )
            )
    for label, page, what in rep.leftovers:
        old = not label.startswith("Left")
        out.append(
            (
                "Low" if old else "Medium",
                f"Delete the {'old ' if old else ''}test data still in the app, seen on {page}: {what}.",
                "Test data left in a shared app misleads later tests.",
            )
        )
    if severe := _severe_signals(rep):
        out.append(
            (
                "Medium",
                f"Investigate the {plural(len(severe), 'severe browser signal')} no finding explains.",
                "A 5xx, a failed request, an error body or a leak may hide a defect.",
            )
        )
    return out


def _plan_recs(rep: Report):
    out = [
        (
            "Medium",
            f"Add a test case for {(t['key'] + ' / ') if rep.multi else ''}{disp_id(results.ac_id(a))}.",
            "No test case covers it.",
        )
        for t, a in _uncovered(rep)
    ]
    out += [
        ("Medium", f"Review the test plan of {t['key']} against its changed requirements.", results.drift_of(t))
        for t in rep.tickets
        if results.drift_of(t)
    ]
    if rep.prior_all:
        out.append(
            (
                "Low",
                f"Re-run {', '.join(disp_id(c['id']) for c in rep.prior_all)} on the build under test.",
                "They passed on an earlier build only.",
            )
        )
    out += [
        ("Low", f"Capture the evidence image of {disp_id(cid)}.", "A failure needs its evidence.")
        for cid in evidence_gaps(rep.folder.cases, rep.folder.run_dir)
    ]
    if rep.kind == "analysis":
        out.append(
            (
                "Medium",
                "Plan the test cases (Stage 2: the test plan).",
                "Nothing is verified until tests are planned and run.",
            )
        )
    elif rep.kind == "plan":
        out.append(("Medium", "Run the test plan (Stage 3).", "Nothing is verified until the tests run."))
    return out


def recommendation_rows(rep: Report):
    rows = _bug_recs(rep) + _question_recs(rep) + _run_recs(rep) + _plan_recs(rep)
    return sorted(rows, key=lambda r: ("High", "Medium", "Low").index(r[0]))


def recommendations_section(rep: Report):
    rows = recommendation_rows(rep)
    return [table(("Priority", "Recommended Action", "Rationale"), rows)] if rows else []


# ---------- 16. Conclusion
def conclusion_section(rep: Report):
    outcome, disposition = folder_outcome(rep)
    if rep.multi and rep.with_status:
        why = "; ".join(f"{t['key']}: {ticket_outcome(rep, t)[0]} ({rep.info[t['key']].why})" for t in rep.tickets)
        why = display_text(rep, why)
    elif rep.single and rep.with_status:
        why = display_text(rep, rep.info[rep.tickets[0]["key"]].why)
    elif not rep.with_status:
        why = "nothing has been executed yet"
    else:
        why = f"{plural(len(rep.folder.bugs), 'finding')} on {plural(len(rep.runs), 'run')}"
    items = [
        ("Overall Outcome", outcome),
        ("Confidence", confidence_level(rep, outcome)),
        ("Recommended Disposition", disposition),
        ("Rationale", _sentence(why[:1].upper() + why[1:])),
    ]
    return [bullets([f"- **{k}:** {md.cell(v)}" for k, v in items])]


# ---------- 17. Supporting Evidence
def evidence_section(rep: Report):
    if not rep.evidence:
        return []
    text = lambda x: md.one_line(x.rel).replace("[", "\\[").replace("]", "\\]")
    link = lambda x: md.Raw(f"[{text(x)}]({quote(x.rel)})")
    return [table(("Reference", "Description", "Location"), [(x.ref, x.desc, link(x)) for x in rep.evidence])]


SECTIONS = (  # the canonical order; a builder's [] leaves its section out, and the rest are numbered 1.. in this order
    ("Overview", overview_section),
    ("Executive Summary", summary_section),
    ("Objective and Scope", scope_section),
    ("Methodology", methodology_section),
    ("Acceptance Criteria Traceability", ac_section),
    ("Results", results_section),
    ("Findings", findings_section),
    ("Source Code Analysis", source_section),
    ("Coverage and Limitations", coverage_section),
    ("Regression Impact Assessment", regression_section),
    ("Risks and Outstanding Concerns", risks_section),
    ("Questions for the Team", questions_section),
    ("Automation Opportunities", automation_section),
    ("Test Data and Environment Changes", data_changes_section),
    ("Recommendations and Next Steps", recommendations_section),
    ("Conclusion", conclusion_section),
    ("Supporting Evidence", evidence_section),
)
MANDATORY = (
    "Overview",
    "Executive Summary",
    "Objective and Scope",
    "Methodology",
    "Results",
    "Coverage and Limitations",
    "Conclusion",
)
