"""REPORT.md's structure as the renderer guarantees it (report_sections), checked on rendered reports by the tests.
Until 0.37 qa-mem checked these on every render (report.validate_report_artifacts); the renderer builds them, so a
test catches a change that breaks one, and the runtime check keeps only what depends on agent text and files. What
REPORT.md and the Jira comments must print is read from the run folder again (results.folder_results), never from the
renderer's own record."""

import re
from types import SimpleNamespace

import support  # noqa: F401 - puts lib/ on sys.path

from qa_sdet import core, impact_map, md, plan_file, report, report_sections, results

SECTION_RE = re.compile(r"(?m)^## ([^:\n]+)(?:: (.+))?$")
CELL_SPLIT_RE = re.compile(r"(?<!\\)\|")
# what REPORT.md never says (#12 §9): a source file or path, the run folder's data, a revision, a command
CODE_WORDS_RE = re.compile(r"\.(?:jsx?|tsx?|py)\b|\.data/|\brevision\b|" + report.COMMAND_RE.pattern)
BOILERPLATE_RE = re.compile(r"(?m)None identified|None confirmed|\bPending\b|\bUndetermined\b|^\*\*[^*\n]+:\*\*\s*$")


def _sections(rep, text):
    """[(title, ticket key or None, body)] of REPORT.md's sections, and the problems with their order: What to do next
    first, then each ticket's own sections ticket by ticket, then the shared ones, in SECTIONS' order."""
    heads = list(SECTION_RE.finditer(text))
    found = [
        (m.group(1), m.group(2), text[m.end() : heads[k + 1].start() if k + 1 < len(heads) else len(text)])
        for k, m in enumerate(heads)
    ]
    rank = {name: k for k, (name, _, _) in enumerate(report_sections.SECTIONS)}
    each = {name for name, _, per in report_sections.SECTIONS if per}
    keys = [t["key"] for t in rep.tickets]
    issues = [f"unknown section {t!r}" for t, _, _ in found if t not in rank]
    place = [
        (rank[t] if t not in each else min(rank[x] for x in each), keys.index(k) if k in keys else 0, rank[t])
        for t, k, _ in found
        if t in rank
    ]
    if place != sorted(place) or len(set(place)) != len(place):
        issues.append("REPORT.md's sections are not in the canonical order")
    if rep.multi and any(k is None for t, k, _ in found if t in each):
        issues.append("a ticket's own section does not name its ticket")
    return found, issues


def _body(found, title, key=None):
    return "".join(b for t, k, b in found if t == title and (key is None or k == key))


def _rows(body, head):
    """The cells of each row of the tables in `body` whose header row starts with `head`."""
    out, on = [], False
    for ln in body.splitlines():
        if ln.startswith(f"| {head} |"):
            on = True
        elif on and ln.startswith("|---"):
            continue
        elif on and ln.startswith("| "):
            out.append([c.strip() for c in CELL_SPLIT_RE.split(ln)[1:-1]])
        else:
            on = False
    return out


def _check_cases(text, found):
    body = _body(found, "Tests")
    rows = _rows(body, "Test")
    ids = [r[0].split(" ")[0] for r in rows]
    issues = [f"case {x} is listed twice in Tests" for x in sorted({x for x in ids if ids.count(x) > 1})]
    if any(len(r) != len(report_sections.TESTS_HEAD) for r in rows):
        issues.append(f"a Tests row does not have its {len(report_sections.TESTS_HEAD)} columns")
    blocks = re.findall(r"(?m)^### (\S+) ", body)
    issues += [f"case {x} has two blocks" for x in sorted({x for x in blocks if blocks.count(x) > 1})]
    linked = report.EVIDENCE_LINK_RE.findall(text)
    issues += [f"{x} is linked twice" for x in sorted({x for x in linked if linked.count(x) > 1})]
    return issues


# an AC status (results.AC_STATUSES) -> expected symbol in JIRA.md's Acceptance Criteria
def _ac_symbol(r):
    if r.status == "Not Met":  # a test of it ran and failed, excluded or not (#185)
        return "❌"
    if r.excluded_reason:
        return "⚠️"
    if r.status == "Met":
        return "✅"
    if r.status == "Not Verified" and (r.gap or all(st == "NOT_RUN" for _, st in r.stuck)):
        return "⏭️"
    return "⚠️"


_DUP_VERDICT_RE = re.compile(r" — (?:Met|Not met|Partially met|Not verified|Needs answer)\b")


def _check_acs(rep, found, drafts):
    """After a run, each ticket's JIRA.md AC line keeps its icon and AC ID, and omits duplicate verdict text."""
    issues = []
    for t in rep.tickets:
        draft = drafts.get(rep.names[t["key"]], "") if rep.ran else ""
        if not draft:
            continue
        for r in rep.fr.tickets[t["key"]].acs:
            if not r.id:
                continue
            sym = _ac_symbol(r)
            m = re.search(rf"(?m)^- {re.escape(sym)} {re.escape(r.id)}(?: .+)?$", draft)
            if m is None:
                issues.append(f"{rep.names[t['key']]} missing {sym} {r.id} for AC status {r.status}")
            elif _DUP_VERDICT_RE.search(m.group(0)):
                issues.append(f"{rep.names[t['key']]} repeats verdict text on {r.id}: {m.group(0)}")
    return issues


def _check_questions(rep, found, drafts):
    """REPORT.md's Questions lists every question entry with the id, rank and tickets results gave it; before a run,
    plan-stage JIRA.md lists the ticket's open blocking and high questions by the same ids."""
    want = []
    for x in rep.fr.questions:
        tag = [] if x.question is None else ["resolved" if x.question["resolved"] else RANK_SAID[x.rank]]
        tag += [", ".join(x.tickets)] if rep.multi and x.tickets else []
        want.append(f"{x.id} ({', '.join(tag)})" if tag else x.id)
    got = re.findall(r"(?m)^- \*\*(.+?)\*\*", _body(found, "Questions"))
    issues = [f"Questions lists {got}; results decided {want}"] if got != want else []
    if not rep.ran:
        for t in rep.tickets:
            draft = drafts.get(rep.names[t["key"]], "")
            if not draft:
                continue
            mine = [
                x.id
                for x in rep.fr.tickets[t["key"]].questions
                if x.case is not None or (x.question is not None and not x.question["resolved"] and x.rank < 2)
            ]
            said = re.findall(r"(?m)^- (Q\d+) ", draft)
            if said != mine:
                issues.append(f"{rep.names[t['key']]} asks {said}; results gave {t['key']} {mine}")
    return issues


# each caveat (results.CAVEATS) as REPORT.md says it: in Not checked, one line per id (`{}`), else a part it adds
CAVEAT_SAID = {
    "prior": ("Not checked", "- {} passed on build"),
    "uncovered ac": ("Acceptance criteria", " **{}** "),
    "excluded ac": ("Acceptance criteria", " **{}** "),
    "no evidence": ("Not checked", "- No screenshot: "),  # one line, each id in it
    "unknown build": ("Not checked", "- The build under test is unknown"),
    "partly unknown build": ("", ""),  # the handoff's check before posting
    "severe signal": ("Not checked", "- Browser errors no bug explains:\n"),
    "discovery gap": ("Not checked", "- Could not confirm: "),
    "unexplained question": ("Questions", "What should {} "),
}


def _check_caveats(rep, text, found, drafts):
    """Each caveat results decided is printed as decided in REPORT.md, and JIRA.md shows uncovered ACs as ⏭️."""
    issues = []
    for r in rep.fr.reasons if rep.ran else []:
        if r.kind not in results.CAVEATS:
            continue
        where, line = CAVEAT_SAID[r.kind]
        if where == "Acceptance criteria":  # beside other tickets `PROJ-1 / AC-1`, said as AC-1 in PROJ-1's section
            for x in r.ids:
                key, _, ac = x.rpartition(" / ")
                body = _body(found, where, key or None)
                said_ac = line.format(md.cell(report_sections.disp_id(ac)))
                issues += [f"{where} does not say {said_ac!r}"] if said_ac not in body else []
            continue
        # an id as REPORT.md prints it, escaped (a case id of any shape reaches the evidence caveat)
        said = [line.format(md.paragraph(report_sections.disp_id(x))) for x in r.ids] if "{}" in line else [line]
        issues += [f"{where} does not say {x!r}" for x in said if where and x not in _body(found, where)]
        if r.kind == "no evidence":
            listed = next((ln for ln in _body(found, where).splitlines() if ln.startswith(line)), "")
            ids = [md.paragraph(report_sections.disp_id(x)) for x in r.ids]
            issues += [
                f"{line}does not name {x}" for x in ids if not re.search(rf"(?<![\w-]){re.escape(x)}(?![\w-])", listed)
            ]
    for t in rep.tickets:
        draft = drafts.get(rep.names[t["key"]], "") if rep.ran else ""
        caveat = {r.kind: r for r in rep.fr.tickets[t["key"]].caveats}
        for x in caveat["uncovered ac"].ids if draft and "uncovered ac" in caveat else []:
            if not re.search(rf"(?m)^- ⏭️ {re.escape(x)}(?: |$)", draft):
                issues.append(f"{rep.names[t['key']]} does not mark uncovered {x} with ⏭️")
    return issues


RANK_SAID = ("Blocking", "High", "Low")  # a question's rank (results.question_rank) as REPORT.md says it
JIRA_QA_LABEL = {"PASSED": "PASS", "FAILED": "FAIL", "BLOCKED": "BLOCKED"}


def _status(text):
    """The QA Status or Outcome REPORT.md's result line starts with."""
    m = re.search(r"(?m)^\*\*(.+?)\*\*", text)
    return m.group(1) if m else ""


def _check_parity(rep, text, drafts):
    """Each JIRA.md's QA Status matches results' verdict (PASS/FAIL/BLOCKED) and lists every ticket case ID, and
    REPORT.md states its outcome; before a run, both say Not tested yet."""
    issues = []
    for t in rep.tickets:
        name = rep.names[t["key"]]
        if name not in drafts:
            continue
        if not rep.ran:
            if not drafts[name].startswith(f"**QA Status:** {report_sections.NOT_TESTED_YET} — test plan ready\n"):
                issues.append(f"{name} is no plan-stage comment, yet nothing ran")
            elif _status(text) != report_sections.NOT_TESTED_YET:
                issues.append(f"REPORT.md's status line is not {report_sections.NOT_TESTED_YET}, as {name} says")
            continue
        m = re.match(r"\*\*QA Status: ([A-Z ]+)\*\* ", drafts[name])
        got = rep.fr.tickets[t["key"]]
        outcome = got.qa_status
        want_jira = JIRA_QA_LABEL.get(outcome, outcome)
        if m is None or m.group(1) != want_jira:
            issues.append(
                f"{name} says {m.group(1) if m else 'no QA Status'}; expected {want_jira} (REPORT.md: {outcome})"
            )
        elif not rep.multi and _status(text) != outcome:
            issues.append(f"REPORT.md's status line is not {outcome}, as {name} says")
        elif rep.multi and f"\n**{outcome}** · " not in _body(_sections(rep, text)[0], "Tests", t["key"]):
            issues.append(f"REPORT.md does not state {t['key']}'s outcome {outcome}")
        if "\n**Build (latest releases)**\n" not in drafts[name]:
            issues.append(f"{name} missing Build (latest releases) section")
        mine = [c["id"] for c in rep.fr.cases if c.get("ticket") == t["key"]]
        for cid in mine:
            if not re.search(rf"(?m)^- \S+ {re.escape(md.jira_text(cid))}(?: |$)", drafts[name]):
                issues.append(f"{name} missing case {cid}")
    return issues


def _check_locations(rep, found, drafts):
    """REPORT.md prints what the impact map decided; before a run, plan-stage JIRA.md counts covered locations."""
    ran = rep.ran
    m = impact_map.read(rep.d.plan, rep.fr.cases if ran else None, rep.run_dir)
    decided, issues = {x.id: x for x in m.locations}, []
    body = _body(found, "Not checked")
    if ran and m.locations:
        verified = sum(x.status == "verified" for x in m.locations)
        n = len(m.locations)
        said = f"- Checked {verified} of {n} place{'s' * (n != 1)} the change touches.\n"
        if said not in body:
            issues.append(f"Not checked does not say {said.strip()!r}, as the impact map")
        for x in m.locations:
            if (
                x.status in ("blocked", "not verified")
                and f"- {report_sections.place(x.entry)}: not checked" not in body
            ):
                issues.append(f"Not checked does not name {x.id}, which the impact map left {x.status}")
    if not ran:
        for t in rep.tickets:
            items = [decided[x.id] for x in rep.fr.tickets[t["key"]].locations]
            draft = drafts.get(rep.names[t["key"]], "")
            if not (draft and items) or "No cases are planned yet." in draft:
                continue
            said = f"{sum(x.status == 'covered' for x in items)} of {len(items)} affected locations"
            if said not in draft:
                issues.append(f"{rep.names[t['key']]} does not say {said!r}, as the impact map")
    return issues


def _check_outcome(rep, text, statuses):
    """An open blocking question or an inconclusive, blocked or unexecuted case never yields Passed; a run gives an
    outcome, a folder with nothing run Not tested yet or Not planned yet."""
    outcome = _status(text)
    ran = rep.fr.kind not in ("analysis", "plan") and (rep.d.runs or rep.d.unread)
    issues = [] if outcome else ["the result line gives no outcome"]
    if not ran and outcome not in (report_sections.NOT_TESTED_YET, report_sections.NOT_PLANNED_YET):
        issues.append(f"nothing ran, yet the status line says {outcome}")
    asked = results.testing_of(rep.d.plan, (), [])  # read from the plan again, not from the renderer's record
    blocking = any(results.open_blocking(t["key"], asked) for t in rep.tickets)
    unsure = {"Unclear", "Blocked", "Not run"} & set(statuses)
    if (blocking or unsure) and outcome in ("Passed", "PASSED"):
        why = "an open blocking question" if blocking else f"a case {sorted(unsure)[0]}"
        issues.append(f"the outcome is {outcome} despite {why}")
    return issues


def drafts_of(run_dir):
    """The Jira comments `report` wrote into the run folder, by file name."""
    return {p.name: p.read_text() for p in run_dir.glob("JIRA*.md") if report._COMMENT_FILE_RE.fullmatch(p.name)}


def written(run_dir):
    """The problems of the REPORT.md and Jira comments `report` wrote into the run folder (issues)."""
    return issues(run_dir, (run_dir / "REPORT.md").read_text(), drafts_of(run_dir))


def _read(run_dir):
    """The run folder as these checks read it, again: the judged read the renderer builds from (report.judged_read: its
    load, signals, audit and results, the unknown-AC warnings included), its tickets and each one's Jira comment file."""
    got = report.judged_read(run_dir, core.config())
    tickets = plan_file.tickets(got.d.plan)
    names = {t["key"]: "JIRA.md" if len(tickets) == 1 else f"JIRA-{t['key']}.md" for t in tickets}
    return SimpleNamespace(
        d=got.d,
        fr=got.fr,
        tickets=tickets,
        multi=len(tickets) > 1,
        names=names,
        ran=got.fr.impact.ran,
        run_dir=run_dir,
        changed=got.changed,
    )


def issues(run_dir, report_md, drafts):
    """The structure problems of the rendered REPORT.md of the run folder `run_dir` and its Jira comments; [] when all
    hold: section order, unique test rows and blocks, each evidence file linked once, each comment's QA Status and
    passed/total the verdict's and REPORT.md's and its AC lines the AC statuses, each question's id, rank and tickets as
    decided in REPORT.md and the comments, each caveat printed as decided, the affected locations as the impact map
    decided them in REPORT.md and the comments, no Passed over an open blocking question or an unsure case and no
    outcome while nothing ran, an unapproved data change said in What to do next, and no boilerplate (#12 §9). Code
    words depend on the plan's text: test_report_sample checks them (CODE_WORDS_RE) on reports from plans written as
    the planner is told to."""
    rep = _read(run_dir)
    found, problems = _sections(rep, report_md)
    statuses = [re.sub(r"^\W+", "", r[1].split(" (")[0]) for r in _rows(_body(found, "Tests"), "Test") if len(r) > 1]
    problems += _check_cases(report_md, found)
    problems += _check_acs(rep, found, drafts)
    problems += _check_questions(rep, found, drafts)
    problems += _check_caveats(rep, report_md, found, drafts)
    problems += _check_parity(rep, report_md, drafts)
    problems += _check_locations(rep, found, drafts)
    problems += _check_outcome(rep, report_md, statuses)
    if any(c and c["unapproved"] for _, c in rep.changed) and "without approval" not in _body(found, "What to do next"):
        problems.append("a run changed app data without approval, but What to do next does not say so")
    problems += [f"REPORT.md has boilerplate {m.group(0)!r}" for m in BOILERPLATE_RE.finditer(report_md)]
    return problems
