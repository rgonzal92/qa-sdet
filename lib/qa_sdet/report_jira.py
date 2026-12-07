"""The Jira comment (GLOSSARY): one file per ticket, in Markdown that pastes cleanly into a Jira Cloud comment; never
posted (ADR 0009: the handoff prints the command, the user runs it). After a run (`comment`), what QA did and found: the
QA Status with the cases passed, the build, the browser and the date; what the testing covered; each acceptance
criterion's result; the affected locations by name; every case it ran with its result; the defects; the open blocking
and high questions; and what was not tested. Before a run (`plan_comment`): what the plan covers and the questions to
answer before testing, never a verdict. A part with nothing to say is left out. Every result, id and question is the one results decided and REPORT.md shows: this module
only lays them out, in report_blocks' shared words, never judges them. Each part is plain text until one of its edges
writes it (`_part`'s lines, `_labelled`, a whole paragraph): text is escaped there, once (md.jira_text)."""

from __future__ import annotations

from . import bug_draft, core, md, plan_file, report_blocks, results, scrub
from .report_blocks import sentence

# the most of a pass's actual result its Tested line says: Jira Cloud refuses a comment over 32,767 characters, and 80
# passes said whole passed it (a failure, a block or a question is said whole: what a reader acts on)
PASS_SAID = 150

TYPE_CHECKING = False  # mypy reads it as True (pyproject always_true): typing stays out of the import path
if TYPE_CHECKING:  # NOSONAR
    from .contracts import JsonObj
    from .report_blocks import Folder, TicketResult


# ---------- the edges: plain text in, escaped once
def _part(title, lines):
    """`**Title**` and its list, each line escaped; '' with nothing to list."""
    return f"**{title}**\n\n" + "\n".join(f"- {md.jira_text(x)}" for x in lines) if lines else ""


def _labelled(label, text):
    """`**Label:** <text>`, the text escaped."""
    return f"**{label}:** {md.jira_text(text)}"


def _join(parts):
    return "\n\n".join(x for x in parts if x) + "\n"


# ---------- after a run
def _status(folder: Folder, t, i: TicketResult):
    """`Failed — 1 of 2 cases passed · build 1.42`: the outcome, the passes (those kept from an earlier build counted,
    with their builds: `(1 on build 1.41)`), the build with its release names."""
    v = i.verdict
    kept = sorted({plan_file.text(c.get("build")) or core.UNKNOWN for c in i.prior})
    earlier = f" ({len(i.prior)} on build{'s' * (len(kept) > 1)} {', '.join(kept)})" if i.prior else ""
    names = report_blocks.releases(folder.cfg, t)
    built = report_blocks.build_said(v.builds, names)
    where = [scrub.redact(report_blocks.env_parts(folder.plan, i.runs)[1]), folder.date]  # as REPORT.md's head
    return _labelled(
        "QA Status",
        " · ".join(
            [f"{v.outcome} — {report_blocks.passed_said(v.passed, v.total)}{earlier}", f"build {built}"]
            + [x for x in where if x]
        ),
    )


def _ran(c):
    """The case ran: a result of this build or a pass kept from an earlier one, never one not run."""
    return c["status"] != "NOT_RUN"


def _and(words):
    return ", ".join(words[:-1]) + f" and {words[-1]}" if len(words) > 1 else "".join(words)


def _scope(i: TicketResult):
    """`Ran 2 cases on /form and kept 1 result from an earlier build, covering 2 of 3 acceptance criteria and 4 of 5
    affected locations`: what the testing did, its pages each once in id order, and what its cases reached."""
    ran = sorted((c for c in i.mine if _ran(c) and not c.get("kept")), key=report_blocks.case_sort_key)
    earlier = [*i.prior, *(c for c in i.mine if c.get("kept"))]  # a result this build's runs did not reach
    if not ran and not earlier:
        return "No case ran."
    routes = list(dict.fromkeys(r for c in ran if (r := scrub.redact(plan_file.text(c.get("route"))))))
    kept = f"kept {report_blocks.plural(len(earlier), 'result')} from an earlier build" if earlier else ""
    said = f"Ran {report_blocks.plural(len(ran), 'case')}" + (f" on {_and(routes)}" if routes else "") if ran else ""
    said = " and ".join(x for x in (said, kept) if x)
    said = said[:1].upper() + said[1:]
    ids = {plan_file.text(c["id"]) for c in [*ran, *earlier]}
    acs = [r for r in i.verdict.acs if r.id]
    places = i.verdict.locations  # as Affected locations counts them, the ones left out too
    reached = [
        f"{sum(bool(ids & set(r.cases)) for r in acs)} of {report_blocks.criteria(len(acs))}" if acs else "",
        f"{sum(any(_ran(c) for c in x.cases) for x in places)} of {len(places)} affected locations" if places else "",
    ]
    return sentence(said + (f", covering {' and '.join(x for x in reached if x)}" if any(reached) else ""))


def _tested(t, i: TicketResult):
    """What the testing did, one paragraph: its scope; then the ticket's changed requirements and, when it passed, its
    fix."""
    out = [_scope(i)]
    # under any verdict: what failed or blocked was tested against the earlier requirements too
    if drift := i.verdict.drift:
        out.append(f"Requirements changed: {sentence(plan_file.text(drift.detail or report_blocks.DRIFT_UNSAID))}")
    if (fixed := plan_file.text(t.get("fixed_note"))) and i.verdict.v in ("PASS", "PASS WITH NOTES"):
        out.append(f"Fixed: {sentence(fixed)}")
    return md.jira_text(" ".join(x for x in out if x))


def _ac_line(r: results.AcResult):
    """`AC-1 <criterion> — Met | Not met: <why> | Partially met: <why> | Not verified: <why> | Needs answer: Qn`: its
    AC status as results decided it."""
    head = " ".join(x for x in (plan_file.text(r.id), plan_file.text(r.ac.get("text")).rstrip(".")) if x) or "(no text)"
    if r.status == "Met":
        return f"{head} — Met"
    if r.status != "Requires Clarification":
        return f"{head} — {report_blocks.ac_result(r)}"
    qids = ", ".join(r.questions) or "a question"
    ids = ", ".join(report_blocks.disp_id(c) for c in r.asked)
    return f"{head} — Needs answer: {qids}" + (f" ({ids})" if r.asked else "")


def _locations(folder: Folder, i: TicketResult):
    """`**Affected locations:** 4 of 7 verified. Failed: <place> (BUG-1). Blocked: <place> (TC-5 blocked). Not
    verified: <place> (<why>); …`, '' without an impact map."""
    items = i.verdict.locations
    if not items:
        return ""
    groups: dict[str, list[str]] = {"Failed": [], "Blocked": [], "Not verified": []}
    verified = [x.entry for x in items if x.status == "verified"]
    for x in items:
        status, note = report_blocks.location_said(x, folder.bugs)
        if x.status == "verified":
            continue
        if x.status == "excluded":
            note = f"left out: {x.excluded}"
        groups.get(status, groups["Not verified"]).append(f"{report_blocks.place(x.entry)} ({note or 'no result'})")
    said = "".join(f" {head}: {'; '.join(said)}." for head, said in groups.items() if said)
    count = report_blocks.verified_said(items)
    return _labelled("Affected locations", (f"{count[:-1]}: {_places(verified)}." if verified else count) + said)


def _places(items):
    """Affected locations named by page, each page once: `Intersection detail (Running badge, Change pattern button)`."""
    pages: dict[str, list[str]] = {}
    for x in items:
        area, where = plan_file.text(x.get("area")), plan_file.text(x.get("component"))
        pages.setdefault(area or report_blocks.place(x), []).extend([where] if area and where else [])
    return "; ".join(f"{page} ({', '.join(said)})" if said else page for page, said in pages.items())


def _case_line(c, builds, more=""):
    """`TC-2 [FAIL] <title> — Expected <x>, got <y>.`: a case with what it saw, whole (a pass: its actual result, if it
    gave one; a block or an open question: its reason)."""
    title, said = plan_file.text(c.get("title")), plan_file.text(c.get("actual")) or plan_file.text(c.get("notes"))
    st = c["status"]
    if st == "PASS":
        body = core.short(sentence(plan_file.text(c.get("actual"))), PASS_SAID)
    elif st == "FAIL":
        expected = plan_file.text(c.get("expected")).rstrip(".")
        body = (
            f"Expected {expected}, got {sentence(said)}"
            if expected and said
            else f"Expected {expected}."
            if expected
            else f"Got {sentence(said)}"
            if said
            else ""
        )
    else:
        if not said:
            said = {
                "NOT_RUN": f"No result reported for {route}"
                if (route := plan_file.text(c.get("route")))
                else "Not executed",
                "BLOCKED": "No reason recorded",
                "QUESTION": "Needs clarification",
            }.get(st, "")
        body = sentence(said)
    kept = report_blocks.kept_said(c, builds) if c.get("prior") or c.get("kept") else ""
    body = " ".join(x for x in (body, kept, more) if x)
    head = f"{plan_file.text(c['id'])} [{report_blocks.CASE_WORD[st]}]" + (f" {title}" if title else "")
    return head + (f" — {body}" if body else "")


def _cases(folder: Folder, i: TicketResult):
    """`**Tested**` and its list: why the ticket is blocked when a reason is no case's line (a run that ended BLOCKED,
    an unreadable run file), every case of its, passes kept from an earlier build too, in id order, then each case of
    no plan ticket that did not pass (no verdict counts it)."""
    cases = sorted(i.mine + i.prior, key=report_blocks.case_sort_key)
    lost = [c for c in results.unowned(folder.cases, folder.keys) if c["status"] != "PASS"]
    why = [x for r in i.verdict.blocked for x in _blocked_said(r)]  # a blocked or unrun case says its own, below
    lines = [f"Why blocked: {sentence('; '.join(why))}"] if why else []
    lines += [_case_line(c, i.verdict.builds) for c in cases]
    lines += [_case_line(c, i.verdict.builds, "Not counted: its ticket is not in this plan.") for c in lost]
    return _part("Tested", lines)


def _not_tested(t, i: TicketResult):
    """`**Not tested**` and its list, REPORT.md's Not covered for one ticket: its plan's out of scope, the checks its
    runs left out (each once, a plain one as written) and each acceptance criterion no case covers."""
    plan = t.get("plan") if isinstance(t.get("plan"), dict) else {}
    lines = [f"Out of scope: {x}" for x in plan_file.texts(plan.get("out_of_scope"))]
    for cat, x in (item for _, r in i.runs for item in results.not_tested(r)):
        said = {"out_of_scope": "Out of scope", "safety": "Not done on purpose (safety)", "other": ""}.get(
            cat, report_blocks.NOT_TESTED_SAID.get(cat, "")
        )
        lines.append(f"{said}: {x}" if said else x)
    lines += [f"{report_blocks.disp_id(r.id)} has no case." for r in i.verdict.acs if r.id and r.gap == "no case"]
    return _part("Not tested", list(dict.fromkeys(lines)))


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


def _defects(folder: Folder, t, i: TicketResult):
    """`BUG-1 (HIGH) <title> — <Jira key | not filed yet>`: the ticket's bugs as its verdict counts them (one with no
    draft here by its title and memory hash, as REPORT.md names it), then the Jira keys its cases name."""
    found, filed = [], set()
    for b in i.bugs:
        known = report_blocks.jira_of(b, folder.states)[1]
        filed |= {known} if known else set()
        title = plan_file.text(bug_draft.name(b, folder.run_dir)) or "untitled"  # its one name, as REPORT.md's
        rating = report_blocks.rating(b)
        head = f"{plan_file.text(b['id'])} ({rating}) {title}" if b.get("id") else f"{title} ({rating})"
        ref = "" if known or b.get("id") else report_blocks.bug_label(b)
        found.append(f"{head} — " + ", ".join(x for x in (ref, known or "not filed yet") if x))
    # a case's BUG-n is this folder's draft, listed above: only a Jira key is one more
    named = {r.value for c in i.mine for r in core.bug_refs_in(c.get("bug")) if r.kind == "jira"}
    found += sorted(named - filed - {t["key"].upper()})
    return _part("Defects", found)


def _questions(i: TicketResult, title, assumed="Tested as"):
    """`Q1 (High) <question> Tested as: <assumption>.`: the ticket's open blocking and high questions, then the
    questions its inconclusive cases leave, each by the id results gave it (as REPORT.md's Questions shows it)."""
    lines = []
    for x in i.verdict.questions:
        if x.case is not None:
            lines.append(f"{x.id} {report_blocks.case_question(x.case)}")
        elif x.question is not None and not x.question["resolved"] and x.rank < 2:  # blocking and high only
            q = x.question
            line = (
                f"{x.id} ({report_blocks.QUESTION_RANK[x.rank]}) {sentence(plan_file.text(results.question_said(q)))}"
            )
            line += f" {assumed}: {sentence(plan_file.text(said))}" if (said := q.get("assumption")) else ""
            lines.append(line)
    return _part(title, lines)


def comment(folder: Folder, t: JsonObj, i: TicketResult) -> str:
    """A ticket's Jira comment after a run (`i`: its results): its QA Status, what the testing did, each AC's result,
    the affected locations, every case it ran, its defects, its open blocking and high questions, what was not tested."""
    return _join(
        [
            _status(folder, t, i),
            _tested(t, i),
            _part("Acceptance criteria", [_ac_line(r) for r in i.verdict.acs]),
            _locations(folder, i),
            _cases(folder, i),
            _defects(folder, t, i),
            _questions(i, "Open questions"),
            _not_tested(t, i),
        ]
    )


# ---------- before a run
def plan_comment(t: JsonObj, i: TicketResult) -> str:
    """A ticket's Jira comment before a run: `Not tested yet — test plan ready`, how many cases cover how many of its
    ACs and affected locations (each covered place named, each one left without a case said), and the blocking and high
    questions to answer before testing. No verdict, no result."""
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
        f"Left out: {report_blocks.place(x.entry)}: {sentence(x.excluded)}" for x in items if x.status == "excluded"
    ]
    return _join(
        [
            _labelled("QA Status", "Not tested yet — test plan ready"),
            md.jira_text(" ".join(said)),
            _questions(i, "Questions before testing", "Until answered"),
        ]
    )
