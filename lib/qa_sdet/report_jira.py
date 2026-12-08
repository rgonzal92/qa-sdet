"""The Jira comment (GLOSSARY): one file per ticket, in Markdown that pastes cleanly into a Jira Cloud comment; never
posted (ADR 0009: the handoff prints the command, the user runs it). After a run (`comment`), what QA did and found: the
QA Status with the cases passed, the build, the browser and the date; what the testing covered; each acceptance
criterion's result; the affected locations by name; every case it ran with its result; the defects; the open blocking
and high questions; and what was not tested. Before a run (`plan_comment`): what the plan covers and the questions to
answer before testing, never a verdict. A part with nothing to say is left out. Every result, id and question is the one results decided and REPORT.md shows: this module
only lays them out, in report_blocks' shared words, never judges them. Each part is plain text until one of its edges
writes it (`_part`'s lines, `_labelled`, a whole paragraph): text is escaped there, once (md.jira_text)."""

from __future__ import annotations

from urllib.parse import urlsplit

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
STATUS_SYMBOL = {"PASSED": "✅", "FAILED": "❌", "BLOCKED": "⚠️"}
CASE_SYMBOL = {"PASS": "✅", "FAIL": "❌", "BLOCKED": "⚠️", "QUESTION": "⚠️", "NOT_RUN": "⏭️"}
# a case result as the Test Execution Summary counts it: each case once, in one of four (QUESTION: it could not be judged)
COUNTED = {"PASS": "Passed", "FAIL": "Failed", "BLOCKED": "Blocked", "QUESTION": "Blocked", "NOT_RUN": "Not Executed"}
COLLAPSE = 15  # past this many passes, Test Results says them one line per AC (a failure or a block keeps its own)
# a Defect fix's original repro as Test Results says it, by its result
ORIGINAL_SAID = {
    "PASS": "Original reported defect is no longer reproducible",
    "FAIL": "Original reported defect still reproduces",
    "BLOCKED": "Original reported defect could not be retested",
    "QUESTION": "Original reported defect could not be judged",
    "NOT_RUN": "Original reported defect was not retested",
}


def _head(folder: Folder, t, i: TicketResult):
    """`**QA Status: FAILED** ❌`, then Environment (the app's host, and the tenant and role it ran as), Build (with
    its release names), Browser and Date, each its own line; one with nothing known is left out, an unknown build
    said so."""
    v = i.verdict
    url, browser = report_blocks.env_parts(folder.plan, i.runs)
    env = ", ".join(x for x in (scrub.redact(urlsplit(url).netloc or url), report_blocks.ran_as(i.runs)) if x)
    known = [b for b in v.builds if core.norm_build(b) != core.UNKNOWN]
    names = report_blocks.releases(folder.cfg, t)
    build = report_blocks.build_said(v.builds, names) if known else "could not be determined"
    return [
        f"**QA Status: {v.qa_status}** {STATUS_SYMBOL[v.qa_status]}",
        _labelled("Environment", env) if env else "",
        _labelled("Build", build),
        _labelled("Browser", scrub.redact(browser)) if browser else "",
        _labelled("Date", folder.date) if folder.date else "",
    ]


def _retest(folder: Folder, t, i: TicketResult):
    """`**Retest:** QA was FAILED on build 1.41 (2026-11-20); TC-2 failed then, passed now.`: the newest QA Status
    the folder's history holds for the ticket on another known build, and what became of the cases that did not pass
    then; '' for none (an older line that kept only PASS WITH NOTES has no QA Status to say)."""
    now = {core.norm_build(b) for b in i.verdict.builds}
    st = {plan_file.text(c["id"]): c["status"] for c in i.mine}
    for h in report_blocks.history_rows(folder.run_dir, t["key"]):
        build = plan_file.text(h.get("build"))
        builds = {core.norm_build(b) for b in build.split(",")}  # a line of several runs names each build
        if builds & (now | {core.UNKNOWN}):  # this build's own line, or one that can't be told apart
            continue
        was = plan_file.text(h.get("qa_status")) or OLD_STATUS.get(plan_file.text(h.get("verdict")), "")
        if was not in STATUS_SYMBOL:
            continue
        said = f"QA was {was} on build {build}" + (f" ({d})" if (d := plan_file.text(h.get("date"))) else "")
        then = [
            f"{x} {word} then, {report_blocks.RESULT_SAID[st[x]]} now"
            for key, word in (("failed", "failed"), ("blocked", "did not pass"))
            for x in (plan_file.texts(h.get(key)) if isinstance(h.get(key), list) else [])
            if x in st
        ]
        return _labelled("Retest", sentence("; ".join([said, *then])))
    return ""


OLD_STATUS = {"PASS": "PASSED", "FAIL": "FAILED", "BLOCKED": "BLOCKED"}  # a history line older than its qa_status


def _original(t, i: TicketResult):
    """A Defect fix's original repro case (plan_file.original_repro), the first by id; None for a story or none
    marked: nothing is guessed."""
    if not plan_file.defect_fix(t):
        return None
    marked = [c for c in i.mine + i.prior if plan_file.original_repro(c)]
    return min(marked, key=report_blocks.case_sort_key) if marked else None


def _ran_this_build(orig, i: TicketResult) -> bool:
    """Whether `orig` ran on the current build (not carried from an earlier build in `i.prior` or `kept`)."""
    return bool(orig and any(c is orig for c in i.mine) and not orig.get("kept"))


def _summary(t, i: TicketResult, orig):
    """`**Test Summary**`: for a Defect fix with its original repro, that it was retested; what the testing did; then
    the ticket's changed requirements and, when it passed, its fix."""
    retested = _ran_this_build(orig, i) and orig["status"] in ("PASS", "FAIL")  # blocked, unrun, or prior-build: none
    out = [f"Retested the reported defect with its original steps ({plan_file.text(orig['id'])})." if retested else ""]
    out.append(_scope(i))
    # under any status: what failed or blocked was tested against the earlier requirements too
    if drift := i.verdict.drift:
        out.append(f"Requirements changed: {sentence(plan_file.text(drift.detail or report_blocks.DRIFT_UNSAID))}")
    if (fixed := plan_file.text(t.get("fixed_note"))) and i.verdict.qa_status == "PASSED":
        out.append(f"Fixed: {sentence(fixed)}")
    return "**Test Summary**\n\n" + md.jira_text(" ".join(x for x in out if x))


def _counts(i: TicketResult):
    """`**Test Execution Summary**`: Total, then Passed, Failed, Blocked and Not Executed: each of its cases once (a pass
    kept from an earlier build a pass), so the four add up to the total; '' with no case."""
    cases = i.mine + i.prior
    n = dict.fromkeys(("Passed", "Failed", "Blocked", "Not Executed"), 0)
    for c in cases:
        n[COUNTED.get(c["status"], "Not Executed")] += 1
    return (
        _part("Test Execution Summary", [f"Total: {len(cases)}"] + [f"{k}: {x}" for k, x in n.items()]) if cases else ""
    )


def _ac_symbol(r: results.AcResult):
    """An AC status's symbol: met ✅; not met ❌; never reached ⏭️ (no case, or its cases not run); else ⚠️."""
    if r.status == "Met":
        return "✅"
    if r.status == "Not Met":
        return "❌"
    if r.status == "Not Verified" and (r.gap or all(st == "NOT_RUN" for _, st in r.stuck)):
        return "⏭️"
    return "⚠️"


def _results(folder: Folder, t, i: TicketResult, orig):
    """`**Test Results**`: a Defect fix's original repro first, then each case in id order with its symbol, title and
    what it saw (a failure points to its details); past COLLAPSE passes of this build, one line per AC they cover.
    Then each case of no plan ticket that neither passed nor failed (no status counts it)."""
    builds = i.verdict.builds
    cases = [c for c in sorted(i.mine + i.prior, key=report_blocks.case_sort_key) if c is not orig]
    lines = []
    if orig:
        said = f"{ORIGINAL_SAID.get(orig['status'], ORIGINAL_SAID['NOT_RUN'])} ({plan_file.text(orig['id'])})"
        body = _case_body(orig, builds)
        lines.append(f"{CASE_SYMBOL.get(orig['status'], '⏭️')} {said}" + (f" — {body}" if body else "."))
    passes = [c for c in cases if c["status"] == "PASS" and not (c.get("prior") or c.get("kept"))]
    folded = len(passes) > COLLAPSE
    if folded:
        lines += _folded(i, passes)
    lines += [
        f"{CASE_SYMBOL.get(c['status'], '⏭️')} {_case_line(c, builds)}" for c in cases if not (folded and c in passes)
    ]
    lost = [c for c in results.unowned(folder.cases, folder.keys) if c["status"] not in ("PASS", "FAIL")]
    lines += [
        f"{CASE_SYMBOL.get(c['status'], '⏭️')} {_case_line(c, builds, 'Not counted: its ticket is not in this plan.')}"
        for c in lost
    ]
    return _part("Test Results", lines)


def _folded(i: TicketResult, passes):
    """`✅ AC-1 <criterion> — TC-1, TC-4 passed`: many passes said by the AC each covers, then those that cover none."""
    ids = lambda cs: ", ".join(plan_file.text(c["id"]) for c in cs)
    lines, said = [], set()
    for r in (r for r in i.verdict.acs if r.id):
        mine = [c for c in passes if results.ac_key(r.id) in results.case_acs(c)]
        said |= {id(c) for c in mine}
        if mine:
            lines.append(f"✅ {core.short(_ac_head(r), 80)} — {ids(mine)} passed")
    rest = [c for c in passes if id(c) not in said]
    return lines + ([f"✅ {ids(rest)} passed"] if rest else [])


def _ac_head(r: results.AcResult):
    return " ".join(x for x in (plan_file.text(r.id), plan_file.text(r.ac.get("text")).rstrip(".")) if x) or "(no text)"


def _case_body(c, builds, more=""):
    """What a case saw, as its line says it: a pass its actual result, cut at PASS_SAID; a failure of this plan's ticket
    its bugs and a pointer to its details; a block or an open question its reason, whole."""
    said = plan_file.text(c.get("actual")) or plan_file.text(c.get("notes"))
    st = c["status"]
    if st == "PASS":
        body = core.short(sentence(plan_file.text(c.get("actual"))), PASS_SAID)
    elif st == "FAIL":
        bugs = ", ".join(sorted(results.case_bugs(c)))
        body = "Failed" + (f" ({bugs})" if bugs else "") + "; see Failure details."
    elif st == "BLOCKED":
        body = report_blocks.blocked_said(c)
    else:
        if not said:
            said = {
                "NOT_RUN": f"No result reported for {route}"
                if (route := plan_file.text(c.get("route")))
                else "Not executed",
                "QUESTION": "Needs clarification",
            }.get(st, "")
        body = sentence(said)
    kept = report_blocks.kept_said(c, builds) if c.get("prior") or c.get("kept") else ""
    return " ".join(x for x in (body, kept, more) if x)


def _case_head(c):
    """`TC-2 <title>`."""
    return plan_file.text(c["id"]) + (f" {title}" if (title := plan_file.text(c.get("title"))) else "")


def _case_line(c, builds, more=""):
    """`TC-2 <title> — <what it saw>`."""
    body = _case_body(c, builds, more)
    return _case_head(c) + (f" — {body}" if body else "")


def _expected_got(c):
    """`Expected <x>, got <y>.`: a failed case's result in one line (a case of no plan ticket, under Other defects)."""
    said = plan_file.text(c.get("actual")) or plan_file.text(c.get("notes"))
    expected = plan_file.text(c.get("expected")).rstrip(".")
    if expected and said:
        return f"Expected {expected}, got {sentence(said)}"
    return f"Expected {expected}." if expected else sentence(said) if said else ""


def _bug_said(folder: Folder, b):
    """`BUG-1 (HIGH) <title> — PROJ-12 | not filed yet`: a bug by its one name, as REPORT.md names it, and its Jira
    state (one with no draft here by its title and memory hash)."""
    known = report_blocks.jira_of(b, folder.states)[1]
    title = plan_file.text(bug_draft.name(b, folder.run_dir)) or "untitled"
    rating = report_blocks.rating(b)
    head = f"{plan_file.text(b['id'])} ({rating}) {title}" if b.get("id") else f"{title} ({rating})"
    ref = "" if known or b.get("id") else report_blocks.bug_label(b)
    return f"{head} — " + ", ".join(x for x in (ref, known or "not filed yet") if x)


def _evidence_names(folder: Folder, cases, bugs):
    """The file names of the cases' images and the bugs' evidence, each once, in order: names only, never a path, and
    never a repro spec (code: the handoff attaches it)."""
    rels = [r for c in cases for r in results.case_evidence_paths(folder.run_dir, c, folder.evidence)]
    rels += [r for b in bugs for r, kind in bug_draft.evidence(folder.run_dir, b, folder.evidence) if kind != "spec"]
    return list(dict.fromkeys(r.rsplit("/", 1)[-1] for r in rels))


def _failures(folder: Folder, i: TicketResult):
    """`**Failure details**`: per failed case of the ticket, its affected component (the affected location it covers,
    else its page), its ACs, expected and actual, its bugs, its evidence files, then its steps to reproduce."""
    out = []
    for c in sorted((c for c in i.mine if c["status"] == "FAIL"), key=report_blocks.case_sort_key):
        where = [
            report_blocks.place(x.entry)
            for x in i.verdict.locations
            if any(y.get("id") == c.get("id") for y in x.cases)
        ]
        keys = results.case_acs(c)
        acs = [_ac_head(r) for r in i.verdict.acs if r.id and results.ac_key(r.id) in keys]
        bugs = [b for b in i.bugs if results.bug_cases(b, [c])]
        named = sorted(r.value for r in core.bug_refs_in(c.get("bug")) if r.kind == "jira")
        lines = [
            f"Affected component: {'; '.join(where) or scrub.redact(plan_file.text(c.get('route')))}"
            if where or c.get("route")
            else "",
            f"Acceptance criterion: {'; '.join(acs)}" if acs else "",
            f"Expected: {sentence(e)}" if (e := plan_file.text(c.get("expected"))) else "",
            f"Actual: {sentence(a)}"
            if (a := plan_file.text(c.get("actual")) or plan_file.text(c.get("notes")))
            else "",
            *(f"Defect: {_bug_said(folder, b)}" for b in bugs),
            *(f"Defect: {k}" for k in named),
            f"Evidence: {', '.join(ev)}" if (ev := _evidence_names(folder, [c], bugs)) else "",
        ]
        block = f"**Failure: {md.jira_text(_case_head(c))}**\n\n" + "\n".join(
            f"- {md.jira_text(x)}" for x in lines if x
        )
        steps = plan_file.texts(c.get("steps"))
        if steps:
            block += "\n\nSteps to reproduce:\n\n" + "\n".join(
                f"{n}. {md.jira_text(x)}" for n, x in enumerate(steps, 1)
            )
        out.append(block)
    return "\n\n".join(["**Failure details**", *out]) if out else ""


def _blockers(t, i: TicketResult):
    """(Blocker, Affected scope, Required resolution) lines: what keeps the ticket's verification incomplete, which of
    its ACs and cases it leaves unverified, and what each needs; three empty lists when nothing does. Read from what
    results decided: its blocked reasons, cases, open blocking questions, ACs with no case or no id, changed
    requirements."""
    v = i.verdict
    ids = lambda cs: _and([plan_file.text(c["id"]) for c in cs])
    why, fix = (
        [x for r in v.blocked for x in _blocked_said(r)],
        [_BLOCKED_FIX[r.kind] for r in v.blocked if r.kind in _BLOCKED_FIX],
    )
    stuck = [
        c for c in sorted(i.mine, key=report_blocks.case_sort_key) if c["status"] in ("BLOCKED", "QUESTION", "NOT_RUN")
    ]
    by_reason: dict[str, list] = {}
    for c in stuck:
        if c["status"] == "BLOCKED":  # each its own line, and one fix per reason (GLOSSARY, Block reason)
            why.append(f"{plan_file.text(c['id'])} blocked: {_case_body(c, v.builds)}")
            by_reason.setdefault(core.block_reason(c.get("blocked_by")), []).append(c)
    fix += [report_blocks.BLOCKED_FIX[r].format(ids(cs)) for r, cs in by_reason.items()]
    for st, said, todo in (
        ("QUESTION", "inconclusive: the requirement is unclear", "Answer the questions below, then retest {}"),
        ("NOT_RUN", "not executed", "Run {}"),
    ):
        if cs := [c for c in stuck if c["status"] == st]:
            why.append(f"{ids(cs)} {said}")
            fix.append(todo.format(ids(cs)))
    open_q = [
        x.id
        for x in v.questions
        if x.case is None and x.question is not None and not x.question["resolved"] and x.rank == 0
    ]
    if open_q:
        why.append(f"open blocking question {_and(open_q)}")
        fix.append(f"Answer {_and(open_q)}")
    uncovered = [report_blocks.disp_id(r.id) for r in v.acs if r.id and r.gap == "no case"]
    if uncovered:
        why.append(f"{_and(uncovered)} {'has' if len(uncovered) == 1 else 'have'} no test case")
        fix.append(f"Add a test case for {_and(uncovered)}")
    if no_id := sum(not results.ac_id(a) for a in results.ticket_acs(t)):
        why.append(f"{report_blocks.criteria(no_id)} with no id")
        fix.append("Number every acceptance criterion and give it a test case")
    if v.drift:
        why.append("the requirements changed after the test plan was made")
        fix.append("Re-plan the tests against the changed requirements")
    if not why:
        return [], [], []
    scope = [
        f"{_ac_head(r)} ({report_blocks.ac_word(r).lower()})"
        for r in v.acs
        if r.status in ("Not Verified", "Requires Clarification")
    ]
    scope += [f"Cases not verified: {ids(stuck)}"] if stuck else []
    return [sentence(x[:1].upper() + x[1:]) for x in why], scope, [sentence(x) for x in dict.fromkeys(fix)]


# what a reason blocked_reasons gives needs, as Required resolution says it (a case's own is said with its cases)
_BLOCKED_FIX = {
    "unread": "Re-run the test run whose results could not be read",
    "no cases": "Plan and run test cases for this ticket",
    "repeated id": "Give each case its own id in the test plan, then re-run them",
    "run blocked": "Clear what stopped the run, then re-run it",
}


def _defects(folder: Folder, t, i: TicketResult):
    """`**Defects**`: the ticket's own bugs no failure above names, then the Jira keys its cases name; and `**Other
    defects found (not counted against this ticket)**`: the bugs found on its pages but not by its cases, and each
    failed case of no plan ticket."""
    own = results.own_bugs(t["key"], i.mine, i.bugs)
    failed = [c for c in i.mine if c["status"] == "FAIL"]
    mine = [_bug_said(folder, b) for b in own if not results.bug_cases(b, failed)]
    filed = {report_blocks.jira_of(b, folder.states)[1] for b in i.bugs} - {""}
    named = {
        r.value for c in i.mine if c["status"] != "FAIL" for r in core.bug_refs_in(c.get("bug")) if r.kind == "jira"
    }
    mine += sorted(named - filed - {t["key"].upper()})
    unsure = "its link to this change was not established"
    other = [f"{_bug_said(folder, b)}; {unsure}" for b in i.bugs if b not in own]
    other += [
        f"{_case_head(c)} — {_expected_got(c)} Not counted: its ticket is not in this plan; {unsure}."
        for c in results.unowned(folder.cases, folder.keys)
        if c["status"] == "FAIL"
    ]
    return _part("Defects", mine), _part("Other defects found (not counted against this ticket)", other)


def _evidence(folder: Folder, t, i: TicketResult):
    """`**Evidence**`: the files the ticket's cases and own bugs left, by name, said to be on this machine only."""
    tried = [c for c in i.mine + i.prior if c["status"] != "NOT_RUN"]  # a blocked case's image shows its blocker
    names = _evidence_names(folder, tried, results.own_bugs(t["key"], i.mine, i.bugs))
    if not names:
        return ""
    return _labelled("Evidence", f"available locally for manual attachment (not attached): {', '.join(names)}.")


def _conclusion(t, i: TicketResult, orig):
    """`**Conclusion**`: one fixed sentence per QA Status and ticket type, from what results decided."""
    v = i.verdict
    fails = sorted((c for c in i.mine if c["status"] == "FAIL"), key=report_blocks.case_sort_key)
    ids = _and([plan_file.text(c["id"]) for c in fails])
    orig_now = _ran_this_build(orig, i)
    if v.qa_status == "PASSED":
        all_met = any(r.id for r in v.acs) and all(r.status == "Met" for r in v.acs if r.id)
        lead = (
            "The original reported defect no longer reproduces and every case passed"
            if orig_now and orig["status"] == "PASS"
            else "Every acceptance criterion was met and every case passed"
            if all_met
            else "Every case passed"
        )
        said = f"{lead}. No defect preventing acceptance was found within the tested scope; the ticket can move on."
    elif v.qa_status == "FAILED":
        if fails:
            bugs = _and(list(dict.fromkeys(results.bug_in_line(b) for b in i.bugs if results.bug_cases(b, fails))))
            if orig and orig["status"] == "FAIL":
                lead = f"The original reported defect still reproduces ({plan_file.text(orig['id'])})."
            elif orig_now and orig["status"] == "PASS":
                lead = f"The original reported defect no longer reproduces, but the fix fails {ids}."
            else:
                lead = f"The ticket does not meet its requirements: {ids} failed."
            said = f"{lead} Fix {bugs or 'the failures above'}, then retest {ids}."
        else:
            own = results.own_bugs(t["key"], i.mine, i.bugs)
            serious = [b for b in own if results.is_serious(b)] or own
            bugs = _and(list(dict.fromkeys(results.bug_in_line(b) for b in serious)))
            retest = sorted(
                (c for c in i.mine if any(results.bug_cases(b, [c]) for b in serious)),
                key=report_blocks.case_sort_key,
            ) or sorted(
                (
                    c
                    for c in i.mine
                    if any(
                        core.same_page(c.get("route"), p)
                        for b in serious
                        for p in (b.get("route"), b.get("target"))
                        if p
                    )
                ),
                key=report_blocks.case_sort_key,
            )
            retest_ids = _and([plan_file.text(c["id"]) for c in retest])
            if orig_now and orig["status"] == "PASS":
                lead = (
                    f"The original reported defect no longer reproduces, but {bugs or 'a blocking defect'} "
                    "prevents acceptance."
                )
            else:
                lead = f"The ticket does not meet its requirements: {bugs or 'a blocking defect'} was found."
            then = f"then retest {retest_ids}." if retest_ids else "then retest."
            said = f"{lead} Fix {bugs or 'the defect above'}, {then}"
    else:
        said = "QA verification is incomplete. Testing resumes once the blocker above is resolved."
    return _labelled("Conclusion", said)


def _ran(c):
    """The case ran to a result (passed, failed or inconclusive), of this build or kept from an earlier one: a blocked
    case reached nothing, one not run never started."""
    return c["status"] in ("PASS", "FAIL", "QUESTION")


def _and(words):
    return ", ".join(words[:-1]) + f" and {words[-1]}" if len(words) > 1 else "".join(words)


def _scope(i: TicketResult):
    """`Ran 2 cases on /form and kept 1 result from an earlier build, covering 2 of 3 acceptance criteria and 4 of 5
    affected locations`: what the testing did, its pages each once in id order, and what its cases reached."""
    ran = sorted((c for c in i.mine if _ran(c) and not c.get("kept")), key=report_blocks.case_sort_key)
    earlier = [*i.prior, *(c for c in i.mine if c.get("kept"))]  # a result this build's runs did not reach
    if not ran and not earlier:
        return "No case ran to a result." if any(c["status"] == "BLOCKED" for c in i.mine) else "No case ran."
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
    """A ticket's Jira comment after a run (`i`: its results), one layout for a story and a Defect fix (GLOSSARY): its
    QA Status and where it ran, a retest's earlier status, the Test Summary, the counts, each AC's result, the affected
    locations, every case's result, the failures' details, what blocks it, its defects and the others found, its open
    questions, its evidence files, what was not tested and the conclusion."""
    orig = _original(t, i)
    blocker, scope, fix = _blockers(t, i)
    mine, other = _defects(folder, t, i)
    return _join(
        [
            *_head(folder, t, i),
            _retest(folder, t, i),
            _summary(t, i, orig),
            _counts(i),
            _part("Acceptance criteria", [f"{_ac_symbol(r)} {_ac_line(r)}" for r in i.verdict.acs]),
            _locations(folder, i),
            _results(folder, t, i, orig),
            _failures(folder, i),
            _part("Blocker", blocker),
            _part("Affected scope", scope),
            _part("Required resolution", fix),
            mine,
            other,
            _questions(i, "Open questions"),
            _evidence(folder, t, i),
            _not_tested(t, i),
            _conclusion(t, i, orig),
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
