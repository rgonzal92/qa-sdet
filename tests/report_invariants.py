"""REPORT.md's structure as the renderer guarantees it (report_sections), checked on rendered reports by the tests.
Until 0.37 qa-mem checked these on every render (report.validate_report_artifacts); the renderer builds them, so a
test catches a change that breaks one, and the runtime check keeps only what depends on agent text and files."""

import re

import support  # noqa: F401 - puts lib/ on sys.path

from qa_sdet import impact_map, md, report, report_sections, results

SECTION_RE = re.compile(r"(?m)^## ([^:\n]+)(?:: (.+))?$")
CELL_SPLIT_RE = re.compile(r"(?<!\\)\|")
# what REPORT.md never says (#12 §9): a source file or path, the run folder's data, a revision, a command
CODE_WORDS_RE = re.compile(r"\.(?:jsx?|tsx?|py)\b|\.data/|\brevision\b|" + report.COMMAND_RE.pattern)
BOILERPLATE_RE = re.compile(r"(?m)None identified|None confirmed|\bPending\b|\bUndetermined\b|^\*\*[^*\n]+:\*\*\s*$")


def _sections(rep, text):
    """[(title, ticket key or None, body)] of REPORT.md's sections, and the problems with their order: Summary first,
    then each ticket's own sections ticket by ticket, then the shared ones, in SECTIONS' order."""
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
    names = [t for t, _, _ in found]
    issues += ["the mandatory section Summary is missing"] if "Summary" not in names else []
    if names[:1] != ["Summary"]:
        issues.append("Summary is not the first section")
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
    body = _body(found, "Test cases")
    rows = _rows(body, "Case")
    ids = [r[0] for r in rows]
    issues = [f"case {x} is listed twice in Test cases" for x in sorted({x for x in ids if ids.count(x) > 1})]
    if any(len(r) != len(report_sections.RESULTS_HEAD) for r in rows):
        issues.append(f"a Test cases row does not have its {len(report_sections.RESULTS_HEAD)} columns")
    blocks = re.findall(r"(?m)^### (\S+) ", body)
    issues += [f"case {x} has two blocks" for x in sorted({x for x in blocks if blocks.count(x) > 1})]
    linked = report.EVIDENCE_LINK_RE.findall(text)
    issues += [f"{x} is linked twice" for x in sorted({x for x in linked if linked.count(x) > 1})]
    return issues


def _check_acs(rep, found):
    """Every AC of every ticket is one row of its ticket's table."""
    issues = []
    for t in rep.tickets:
        rows = _rows(_body(found, "The ticket", t["key"] if rep.multi else None), "AC")
        for ac in results.entries(t, "acs"):
            if aid := results.ac_id(ac):
                n = sum(r[0] == md.one_line(report_sections.disp_id(aid)) for r in rows)
                if n != 1:
                    issues.append(f"{t['key']} {aid} is {n} rows of The ticket, not one")
    return issues


def _status(text):
    """(outcome, disposition) of REPORT.md's status line."""
    m = re.search(r"(?m)^\*\*(.+?)\*\*(?: · Confidence: \w+ \(.*\) · Recommended: (.+))?", text)
    return (m.group(1), m.group(2) or "") if m else ("", "")


def _check_parity(rep, text, drafts):
    """Each Jira comment's QA Status and passed/total are the verdict's, and REPORT.md states that outcome for it;
    before a run, the comment and REPORT.md both say Not tested yet."""
    issues = []
    for t in rep.tickets:
        name = rep.info[t["key"]].name
        if name not in drafts:
            continue
        if report_sections.unrun(rep):
            if not drafts[name].startswith(f"**QA Status:** {report_sections.NOT_TESTED_YET} — test plan ready\n"):
                issues.append(f"{name} is no plan-stage comment, yet nothing ran")
            elif _status(text)[0] != report_sections.NOT_TESTED_YET:
                issues.append(f"REPORT.md's status line is not {report_sections.NOT_TESTED_YET}, as {name} says")
            continue
        m = re.match(r"\*\*QA Status:\*\* (.+?) — (\d+) of (\d+) cases? passed", drafts[name])
        got = rep.info[t["key"]].verdict
        outcome, passed, total = got.outcome, got.passed, got.total
        if m is None or (m.group(1), int(m.group(2)), int(m.group(3))) != (outcome, passed, total):
            issues.append(
                f"{name} says {m.group(0) if m else 'no QA Status'}; REPORT.md says {outcome} ({passed}/{total})"
            )
        elif rep.single and _status(text)[0] != outcome:
            issues.append(f"REPORT.md's status line is not {outcome}, as {name} says")
        elif rep.multi and f": **{outcome}**, " not in text:
            issues.append(f"REPORT.md does not state {t['key']}'s outcome {outcome}")
    return issues


# an affected location's status (qa_sdet.impact_map) as REPORT.md's Result cell starts
LOCATION_SAID = {
    "verified": "Verified",
    "failed": "Failed",
    "blocked": "Blocked",
    "not verified": "Not verified",
    "excluded": "Excluded",
    "uncovered": "Not covered",
}


def _check_locations(rep, found, drafts):
    """REPORT.md and the Jira comments print what the impact map decided, read again from the plan, the cases and the
    saved walk: each affected location's row gives its covering cases on its route (else `left out` or `none`) and,
    after a run, its status; each `n of m verified.` and each comment's count of verified locations (after a run) or
    covered ones (before) is the map's."""
    ran = not report_sections.unrun(rep)
    m = impact_map.read(rep.folder.plan, report_sections.all_cases(rep) if ran else None, rep.folder.run_dir)
    decided, issues = {x.id: x for x in m.locations}, []
    for t in rep.tickets or [None]:
        key = t["key"] if t and rep.multi else None
        items = [decided[x.id] for x in report_sections.impact_of(rep, t)]
        body = _body(found, "Affected locations", key)
        rows = _rows(body, "Page")
        want = [
            [report_sections.id_list([c["id"] for c in x.cases]) or ("left out" if x.status == "excluded" else "none")]
            + ([LOCATION_SAID[x.status]] if ran else [])
            for x in items
        ]
        got = [[r[3]] + ([r[4].strip("*").split(":")[0]] if ran and len(r) > 4 else []) for r in rows]
        if got != want:
            issues.append(f"Affected locations{f' of {key}' if key else ''} shows {got}; the impact map says {want}")
        verified = sum(x.status == "verified" for x in items)
        if ran and items and f"\n{verified} of {len(items)} verified.\n" not in body:
            issues.append(f"Affected locations does not say {verified} of {len(items)} verified, as the impact map")
        draft = drafts.get(rep.info[t["key"]].name, "") if t else ""
        if not (draft and items):
            continue
        if ran:
            said = f"**Affected locations:** {verified} of {len(items)} verified."
        elif "No cases are planned yet." in draft:
            continue
        else:
            said = f"{sum(x.status == 'covered' for x in items)} of {len(items)} affected locations"
        if said not in draft:
            issues.append(f"{rep.info[t['key']].name} does not say {said!r}, as the impact map")
    return issues


def _check_outcome(rep, text, statuses):
    """An open blocking question or an inconclusive, blocked or unexecuted case never yields Passed or Close; a run
    gives both, a folder with nothing run neither."""
    outcome, disposition = _status(text)
    ran = rep.with_status and (rep.runs or rep.unread)
    issues = [] if outcome and (disposition or not ran) else ["the status line gives no Outcome or no Recommended"]
    if not ran and outcome not in (report_sections.NOT_TESTED_YET, report_sections.NOT_PLANNED_YET):
        issues.append(f"nothing ran, yet the status line says {outcome}")
    asked = results.testing_of(rep.folder.plan, (), [])  # read from the plan again, not from the renderer's record
    blocking = any(results.open_blocking(t["key"], asked) for t in rep.tickets)
    unsure = {"INCONCLUSIVE", "BLOCKED", "NOT EXECUTED"} & set(statuses)
    if (blocking or unsure) and (outcome == "Passed" or disposition == "close"):
        why = "an open blocking question" if blocking else f"a case {sorted(unsure)[0]}"
        issues.append(f"the outcome is {outcome} ({disposition}) despite {why}")
    return issues


def _check_defects(body):
    """A cause is never stated as fact: a draft's own hedge, else `Suspected:`."""
    issues = []
    for block in re.split(r"(?m)^### ", body)[1:]:
        fid = block.split("\n", 1)[0]
        cause = re.search(r"\*\*Cause:\*\* (.+)", block)
        if cause and not re.match(
            r"(Suspected|" + "|".join(report_sections.ROOT_CAUSE_WORDS) + ")", cause.group(1), re.I
        ):
            issues.append(f"{fid}'s cause is stated as fact")
    return issues


def issues(rep, report_md, drafts):
    """The structure problems of one rendered REPORT.md and its Jira comments; [] when all hold: section order, Summary
    first, unique case rows and blocks, each evidence file linked once, every AC one row, each comment's QA Status and
    passed/total the verdict's and REPORT.md's, each affected location as the impact map decided it in REPORT.md and
    the comments, no Passed or Close over an open blocking question or an unsure case and
    no outcome while nothing ran, no cause stated as fact, no High Confidence over a discovery gap, an unapproved data
    change said in the Summary, and no boilerplate (#12 §9). Code words depend on the plan's text: test_report_sample
    checks them (CODE_WORDS_RE) on reports from plans written as the planner is told to."""
    found, problems = _sections(rep, report_md)
    statuses = [r[3].split(" (")[0].strip("*") for r in _rows(_body(found, "Test cases"), "Case") if len(r) > 3]
    problems += _check_cases(report_md, found)
    problems += _check_acs(rep, found)
    problems += _check_parity(rep, report_md, drafts)
    problems += _check_locations(rep, found, drafts)
    problems += _check_outcome(rep, report_md, statuses)
    problems += _check_defects(_body(found, "Defects"))
    if "Could not confirm:" in report_md and "Confidence: High" in report_md:
        problems.append("Affected locations lists discovery gaps, but Confidence is High")
    if any(c and c["unapproved"] for _, c in rep.changed) and "without approval" not in _body(found, "Summary"):
        problems.append("a run changed app data without approval, but the Summary does not say so")
    problems += [f"REPORT.md has boilerplate {m.group(0)!r}" for m in BOILERPLATE_RE.finditer(report_md)]
    return problems
