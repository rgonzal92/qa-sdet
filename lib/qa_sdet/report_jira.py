"""The Jira comment (GLOSSARY): one file per ticket, in Markdown that pastes cleanly into a Jira Cloud comment; never
posted (ADR 0009: the handoff prints the command, the user runs it). After a run (`comment`): the QA Status with the
cases passed and the build, what was tested, each acceptance criterion's result, the affected locations verified, the
cases that did not pass, the defects and the open blocking and high questions. Before a run (`plan_comment`): what the
plan covers and the questions to answer before testing, never a verdict. A part with nothing to say is left out, and a
passing case is only counted. Every result, id and question is the one results decided and REPORT.md shows: this module
only words them (with report_blocks' shared pieces), never judges them."""

from __future__ import annotations

import re
from pathlib import Path

from . import core, report_blocks, results, workspace

TYPE_CHECKING = False  # mypy reads it as True (pyproject always_true): typing stays out of the import path
if TYPE_CHECKING:  # NOSONAR
    from .contracts import JsonObj
    from .report_sections import Report

_MD_ESCAPE_RE = re.compile(r"([\\*_`~])")


def _release_names(templates, fix):
    """(names, gap): the config's releaseTemplates with {version} filled from the fix version (3.5 -> 3.5.0); no names
    and what is missing when either is."""
    temps = (
        [" ".join(t.split()) for t in templates if isinstance(t, str) and t.strip()]
        if isinstance(templates, list)
        else []
    )
    if not temps:
        return [], "set releaseTemplates in the qa-sdet config"
    if not fix:
        return [], "the ticket has no single fix version (plan.json fix_version)"
    v = fix + ".0" if re.fullmatch(r"\d+\.\d+", fix) else fix
    return [t.replace("{version}", v) for t in temps], ""


def _flat(v):
    return " ".join(core.as_text(v).split())


def _md_text(v):
    """Text from a ticket, a plan or a page on one line, its emphasis, code and link marks escaped for Jira Cloud's
    paste (no HTML entities: those paste literally)."""
    return _MD_ESCAPE_RE.sub(r"\\\1", _flat(v)).replace("](", "]\\(")


def _sentence(text):
    return f"{text}." if text and text[-1] not in ".!?…" else text


def _build_text(builds, release_names):
    known = [_md_text(b) for b in builds if core.norm_build(b) != core.UNKNOWN]
    base = ", ".join(known) + (" (plus an unknown build)" if len(known) < len(builds) else "") if known else "Unknown"
    return f"{base} ({', '.join(_md_text(n) for n in release_names)})" if release_names else base


def _releases(rep: Report, t):
    """The release names of the ticket's fix version (releaseTemplates), [] when either is unset."""
    fix = t.get("fix_version")
    fix = _flat(fix) if isinstance(fix, (str, int, float)) and not isinstance(fix, bool) else ""  # JSON true: none
    return _release_names(rep.folder.cfg.get("releaseTemplates"), fix)[0]


def _part(title, lines):
    """`**Title**` and its list, or '' with nothing to list."""
    return f"**{title}**\n\n" + "\n".join(lines) if lines else ""


def _join(parts):
    return "\n\n".join(x for x in parts if x) + "\n"


# ---------- after a run
def _status(rep: Report, t):
    """`**QA Status:** Failed — 1 of 2 cases passed · build 1.42`: the outcome, the passes (those kept from an earlier
    build counted, with their builds: `(1 on build 1.41)`), the build with its release names."""
    i = rep.info[t["key"]]
    v = i.verdict
    kept = sorted({_md_text(c.get("build")) or core.UNKNOWN for c in i.prior})
    earlier = f" ({len(i.prior)} on build{'s' * (len(kept) > 1)} {', '.join(kept)})" if i.prior else ""
    return (
        f"**QA Status:** {v.outcome} — {v.passed} of {report_blocks.plural(v.total, 'case')} passed{earlier} · "
        f"build {_build_text(v.builds, _releases(rep, t))}"
    )


def _tested(rep: Report, t):
    """What was tested, one sentence: the first of the ticket's overview (one ticket: else the plan's objective), else
    its summary; then its changed requirements and, when it passed, its fix."""
    said = report_blocks.overview(t, rep.folder.plan, rep.single)
    lead = re.split(r"(?<=[.!?])\s+", said, maxsplit=1)[0] if said else ""
    summary = _md_text(t.get("summary"))
    out = [_sentence(_md_text(lead)) if lead else f"Tested: {_sentence(summary)}" if summary else ""]
    # under any verdict: what failed or blocked was tested against the earlier requirements too
    if drift := rep.info[t["key"]].verdict.drift:
        out.append(f"Requirements changed: {_sentence(_md_text(drift.detail or report_blocks.DRIFT_UNSAID))}")
    if _flat(t.get("fixed_note")) and rep.info[t["key"]].verdict.v in ("PASS", "PASS WITH NOTES"):
        out.append(f"Fixed: {_sentence(_md_text(t.get('fixed_note')))}")
    return " ".join(x for x in out if x)


def _ac_line(r: results.AcResult):
    """`- AC-1 <criterion> — Met | Not met: <why> | Partially met: <why> | Not verified: <why> | Needs answer: Qn`: its
    AC status as results decided it."""
    head = " ".join(x for x in (_md_text(r.id), _md_text(r.ac.get("text")).rstrip(".")) if x) or "(no text)"
    if r.status == "Met":
        return f"- {head} — Met"
    if r.status != "Requires Clarification":
        return f"- {head} — {report_blocks.ac_word(r)}: {_md_text(report_blocks.ac_note(r))}"
    qids = ", ".join(r.questions) or "a question"
    ids = ", ".join(report_blocks.disp_id(c) for c in r.asked)
    return f"- {head} — Needs answer: {_md_text(qids)}" + (f" ({_md_text(ids)})" if r.asked else "")


def _locations(rep: Report, t):
    """`**Affected locations:** 4 of 7 verified. Failed: <place> (BUG-1). Blocked: <place> (TC-5 blocked). Not
    verified: <place> (<why>); …`, '' without an impact map."""
    items = rep.info[t["key"]].verdict.locations
    if not items:
        return ""
    groups: dict[str, list[str]] = {"Failed": [], "Blocked": [], "Not verified": []}
    verified = 0
    for x in items:
        status, note = report_blocks.location_said(x, rep.folder.bugs)
        if x.status == "verified":
            verified += 1
            continue
        if x.status == "excluded":
            note = f"left out: {x.excluded}"
        groups.get(status, groups["Not verified"]).append(f"{report_blocks.place(x.entry)} ({note or 'no result'})")
    return f"**Affected locations:** {verified} of {len(items)} verified." + "".join(
        f" {head}: {_md_text('; '.join(said))}." for head, said in groups.items() if said
    )


def _places(items):
    """Affected locations named by page, each page once: `Intersection detail (Running badge, Change pattern button)`."""
    pages: dict[str, list[str]] = {}
    for x in items:
        area, where = report_blocks.flat_value(x.get("area")), report_blocks.flat_value(x.get("component"))
        pages.setdefault(area or report_blocks.place(x), []).extend([where] if area and where else [])
    return "; ".join(f"{page} ({', '.join(said)})" if said else page for page, said in pages.items())


def _prior_suffix(c, builds):
    """A result from an earlier build, said so: never `not re-run on` its own build or an unknown one."""
    own = core.norm_build(c.get("build"))
    later = ", ".join(_md_text(b) for b in builds if core.norm_build(b) not in (core.UNKNOWN, own))
    verb = report_blocks.KEPT_VERB.get(c["status"], "recorded")
    ran_on = _md_text(c.get("build")) or core.UNKNOWN
    return f"({verb} on build {ran_on}, not re-run " + (f"on {later})" if later else "here)")


def _case_line(c, builds, more=""):
    """`- TC-2 [FAIL] <title> — Expected <x>, got <y>.`: a case that did not pass, with what it saw, whole (a block or
    an open question: its reason)."""
    title, said = _md_text(c.get("title")), _md_text(c.get("actual")) or _md_text(c.get("notes"))
    st = c["status"]
    if st == "FAIL":
        expected = _md_text(c.get("expected")).rstrip(".")
        body = (
            f"Expected {expected}, got {_sentence(said)}"
            if expected and said
            else f"Expected {expected}."
            if expected
            else f"Got {_sentence(said)}"
            if said
            else ""
        )
    else:
        if not said:
            said = {
                "NOT_RUN": f"No result reported for {_md_text(c['route'])}"
                if _flat(c.get("route"))
                else "Not executed",
                "BLOCKED": "No reason recorded",
                "QUESTION": "Needs clarification",
            }.get(st, "")
        body = _sentence(said)
    body = " ".join(x for x in (body, _prior_suffix(c, builds) if c.get("prior") or c.get("kept") else "", more) if x)
    head = f"- {_md_text(c['id'])} [{report_blocks.CASE_WORD[st]}]" + (f" {title}" if title else "")
    return head + (f" — {body}" if body else "")


def _not_passed(rep: Report, t):
    """`**Failed / blocked**` and its list: why the ticket is blocked when a reason is no case's line (a run that ended
    BLOCKED, an unreadable run file), each case of its that did not pass, in id order, then each such case of no plan
    ticket (no verdict counts it)."""
    i = rep.info[t["key"]]
    cases = sorted((c for c in i.mine if c["status"] != "PASS"), key=report_blocks.case_sort_key)
    lost = results.unowned(rep.folder.cases, rep.folder.keys)
    why = [x for r in i.verdict.blocked for x in _blocked_said(r)]  # a blocked or unrun case says its own, below
    lines = [f"- Why blocked: {_sentence(_md_text('; '.join(why)))}"] if why else []
    lines += [_case_line(c, i.verdict.builds) for c in cases]
    lines += [_case_line(c, i.verdict.builds, "Not counted: its ticket is not in this plan.") for c in lost]
    shown = {c["status"] for c in cases + lost} | ({"BLOCKED"} if why else set())
    words = " / ".join(w for s, w in report_blocks.RESULT_SAID.items() if s != "PASS" and s in shown)
    return _part(words[:1].upper() + words[1:], lines)


def _blocked_said(r: results.Reason):
    """A reason the ticket is BLOCKED in the comment's words, which name no file; [] for a case's own (its line says
    it)."""
    if r.kind == "unread":
        n = len(r.ids)
        return [f"the results of {'one test run' if n == 1 else f'{n} test runs'} could not be read"]
    if r.kind == "no cases":
        return ["no test cases"]
    if r.kind == "repeated id":
        return [f"{results.cases_said(r.ids)} repeats an id in the test plan: its result can't be told apart"]
    if r.kind == "run blocked":
        where = f"the run on {route}" if (route := core.norm_route(r.ids[0]) if r.ids else "") else "a run"
        return [f"{where} ended BLOCKED" + (f": {r.detail}" if r.detail else "")]
    return []


def _defects(rep: Report, t):
    """`- BUG-1 (HIGH) <title> — <Jira key | not filed yet>`: the ticket's bugs as its verdict counts them (one with no
    draft here by its title and memory hash, as REPORT.md names it), then the Jira keys its cases name."""
    i, found, filed = rep.info[t["key"]], [], set()
    for b in i.bugs:
        known = report_blocks.jira_of(b, rep.folder.states)[1]
        filed |= {known} if known else set()
        # the draft's own title first, as REPORT.md's Defects heading names it
        draft = Path(rep.folder.run_dir) / "bugs" / f"{b['id']}.md" if b.get("id") else None
        said = (report_blocks.draft_title(draft, "") if draft else "") or report_blocks.bug_title(b, rep.folder.run_dir)
        title = _md_text(said) or "untitled"
        rating = _md_text(report_blocks.rating(b))
        head = f"{_md_text(b['id'])} ({rating}) {title}" if b.get("id") else f"{title} ({rating})"
        ref = "" if known or b.get("id") or not b.get("hash") else _md_text(report_blocks.bug_label(b))
        found.append(f"- {head} — " + ", ".join(x for x in (ref, known or "not filed yet") if x))
    named = {k for c in i.mine for k in workspace.KEY_RE.findall(str(c.get("bug") or "").upper())}
    # a case's BUG-n is this folder's draft, listed above: only a Jira key is one more
    found += [f"- {k}" for k in sorted(named - filed - {t["key"].upper()}) if not re.fullmatch(r"BUG-\d+", k)]
    return _part("Defects", found)


def _questions(rep: Report, t, title, assumed="Tested as"):
    """`- Q1 (High) <question> Tested as: <assumption>.`: the ticket's open blocking and high questions, then the
    questions its inconclusive cases leave, each by the id results gave it (as REPORT.md's Questions shows it)."""
    lines = []
    for x in rep.info[t["key"]].verdict.questions:
        if x.case is not None:
            c = x.case
            name = report_blocks.disp_id(c["id"]) + (f" ({said})" if (said := _flat(c.get("title"))) else "")
            lines.append(f"- {x.id} What should {_md_text(name)} expect?")
        elif x.question is not None and not x.question["resolved"] and x.rank < 2:  # blocking and high only
            q = x.question
            line = f"- {x.id} ({report_blocks.QUESTION_RANK[x.rank]}) {_sentence(_md_text(results.question_said(q)))}"
            line += f" {assumed}: {_sentence(_md_text(said))}" if (said := q.get("assumption")) else ""
            lines.append(line)
    return _part(title, lines)


def comment(rep: Report, t: JsonObj) -> str:
    """A ticket's Jira comment after a run: its QA Status, what was tested, each AC's result, the affected locations
    verified, the cases that did not pass, its defects and its open blocking and high questions."""
    acs = [_ac_line(r) for r in rep.info[t["key"]].verdict.acs]
    return _join(
        [
            _status(rep, t),
            _tested(rep, t),
            _part("Acceptance criteria", acs),
            _locations(rep, t),
            _not_passed(rep, t),
            _defects(rep, t),
            _questions(rep, t, "Open questions"),
        ]
    )


# ---------- before a run
def plan_comment(rep: Report, t: JsonObj) -> str:
    """A ticket's Jira comment before a run: `Not tested yet — test plan ready`, how many cases cover how many of its
    ACs and affected locations (each covered place named, each one left without a case said), and the blocking and high
    questions to answer before testing. No verdict, no result."""
    i = rep.info[t["key"]]
    n_ac, items = len(results.entries(t, "acs")), i.verdict.locations
    uncovered = next((r.ids for r in i.verdict.caveats if r.kind == "uncovered ac"), [])
    covered = [x.entry for x in items if x.status == "covered"]
    n = len(i.mine + i.prior)
    said = [
        report_blocks.cover_said(n, n_ac, n_ac - len(uncovered), len(items), len(covered))
        + (f": {_places(covered)}." if covered else ".")
        if n
        else "No cases are planned yet."
    ]
    left = [report_blocks.disp_id(a) for a in uncovered]
    left += [report_blocks.place(x.entry) for x in items if x.status == "uncovered"]
    said += [f"No case yet: {'; '.join(left)}."] if left and n else []
    said += [
        f"Left out: {report_blocks.place(x.entry)}: {_sentence(x.excluded)}" for x in items if x.status == "excluded"
    ]
    return _join(
        [
            "**QA Status:** Not tested yet — test plan ready",
            _md_text(" ".join(said)),
            _questions(rep, t, "Questions before testing", "Until answered"),
        ]
    )
