"""REPORT.md's structure as the renderer guarantees it (report_sections), checked on rendered reports by the tests.
Until 0.37 qa-mem checked these on every render (report.validate_report_artifacts); the renderer builds them, so a
test catches a change that breaks one, and the runtime check keeps only what depends on agent text and files."""

import re

import support  # noqa: F401 - puts lib/ on sys.path

from qa_sdet import report, report_sections, results

SECTION_RE = re.compile(r"(?m)^## (\d+)\. (.+)$")


CELL_SPLIT_RE = re.compile(r"(?<!\\)\|")


def _sections(text):
    """{title: body} of REPORT.md's numbered sections, and the problems with their numbering and order."""
    heads = list(SECTION_RE.finditer(text))
    body = {
        m.group(2): text[m.end() : heads[k + 1].start() if k + 1 < len(heads) else len(text)]
        for k, m in enumerate(heads)
    }
    issues = [
        f"section {m.group(1)} ({m.group(2)}) is numbered out of sequence"
        for k, m in enumerate(heads, 1)
        if m.group(1) != str(k)
    ]
    order = [t for t, _ in report_sections.SECTIONS]
    titles = [m.group(2) for m in heads]
    if [t for t in order if t in titles] != titles:
        issues.append("REPORT.md's sections are not in the canonical order")
    issues += [f"the mandatory section {t} is missing" for t in report_sections.MANDATORY if t not in body]
    return body, issues


def _rows(body, head):
    """The cells of each row of the table in `body` whose header row starts with `head`."""
    lines, out, on = body.splitlines(), [], False
    for ln in lines:
        if ln.startswith(f"| {head} |"):
            on = True
        elif on and ln.startswith("|---"):
            continue
        elif on and ln.startswith("| "):
            out.append([c.strip() for c in CELL_SPLIT_RE.split(ln)[1:-1]])
        elif on:
            break
    return out


def _check_results(body):
    rows = _rows(body, "ID")
    ids = [r[0] for r in rows]
    issues = [f"case {x} is listed twice in Results" for x in sorted({x for x in ids if ids.count(x) > 1})]
    said = {r[0]: r[1] for r in _rows(body, "Status")}
    shown = [r[5] for r in rows if len(r) == len(report_sections.RESULTS_HEAD)]
    if len(shown) != len(rows):
        issues.append("a Results row does not have its 7 columns")
    want = {k: str(v) for k, v in report_sections.summary_rows(shown)}
    if said != want:
        issues.append(f"Results Summary ({said}) does not match the Results table ({want})")
    return issues


def _check_acs(rep, body):
    issues = []
    for t in rep.tickets:
        for ac in results.entries(t, "acs"):
            if aid := results.ac_id(ac):
                label = report_sections.fmt_ac_id(aid, t["key"] if rep.multi else "")
                if f"| {label} |" not in body:
                    issues.append(f"{t['key']} {aid} is missing from Acceptance Criteria Traceability")
    return issues


def _check_parity(rep, text, drafts):
    """Each Jira comment's QA Status and passed/total are REPORT.md's for its ticket."""
    issues = []
    for t in rep.tickets:
        name = rep.info[t["key"]].name
        m = re.match(r"\*\*QA Status:\*\* (.+?) \((\d+)/(\d+)\)", drafts.get(name, ""))
        if name not in drafts:
            continue
        got = rep.info[t["key"]].verdict
        outcome, passed, total = got.outcome, got.passed, got.total
        if m is None or (m.group(1), int(m.group(2)), int(m.group(3))) != (outcome, passed, total):
            issues.append(
                f"{name} says {m.group(0) if m else 'no QA Status'}; REPORT.md says {outcome} ({passed}/{total})"
            )
        elif f"**{outcome}** ({passed}/{total} test cases passed)" not in text:
            issues.append(f"REPORT.md does not state {t['key']}'s outcome {outcome} ({passed}/{total})")
        elif rep.single and f"| Outcome | {outcome} |" not in text:
            issues.append(f"REPORT.md's Overview Outcome is not {outcome}, as {name} says")
    return issues


def _check_outcome(rep, text, statuses):
    """An open blocking question or an inconclusive, blocked or unexecuted case never yields Passed or Close; the
    Overview gives both."""
    over = re.search(r"(?m)^\| Outcome \| (.+?) \|$", text)
    disp = re.search(r"(?m)^\| Recommended Disposition \| (.+?) \|$", text)
    outcome, disposition = (over.group(1) if over else ""), (disp.group(1) if disp else "")
    issues = [] if over and disp else ["the Overview gives no Outcome or no Recommended Disposition"]
    asked = results.testing_of(rep.folder.plan, (), [])  # read from the plan again, not from the renderer's record
    blocking = any(results.open_blocking(t["key"], asked) for t in rep.tickets)
    unsure = {"INCONCLUSIVE", "BLOCKED", "NOT EXECUTED"} & set(statuses)
    if (blocking or unsure) and (outcome == "Passed" or disposition == "Close"):
        why = "an open blocking question" if blocking else f"a case {sorted(unsure)[0]}"
        issues.append(f"the outcome is {outcome} ({disposition}) despite {why}")
    return issues


def _check_findings(body):
    issues = []
    for block in re.split(r"(?m)^### ", body)[1:]:
        fid = block.split("\n", 1)[0]  # its heading: BUG-1 — title, or a title alone
        cls = re.search(r"\*\*Classification:\*\* (\w+)", block)
        conf = re.search(r"\*\*Confidence:\*\* (\w+)", block)
        root = re.search(r"\*\*Root Cause:\*\* (.+)", block)
        if cls and conf and cls.group(1) == "Suspected" and conf.group(1) == "High":
            issues.append(f"{fid} is suspected but rated High confidence")
        if not root or not re.match(
            r"(Undetermined|Suspected|Confirmed|" + "|".join(report_sections.ROOT_CAUSE_WORDS) + ")",
            root.group(1),
            re.I,
        ):
            issues.append(f"{fid}'s root cause is stated as fact without source evidence")
    return issues


def _check_cited(text, body):
    """Every evidence file cited in REPORT.md is listed in Supporting Evidence."""
    listed = set(report.EVIDENCE_LINK_RE.findall(body))
    return [
        f"{rel} is cited but missing from Supporting Evidence"
        for rel in sorted(set(report.EVIDENCE_LINK_RE.findall(text.replace(body, ""))))
        if rel not in listed
    ]


def issues(rep, report_md, drafts):
    """The structure problems of one rendered REPORT.md and its Jira comments; [] when all hold: section numbering and
    order, mandatory sections, unique case ids, Results Summary against the Results table, every cited evidence file in
    Supporting Evidence, every AC traced, each comment's QA Status and passed/total equal to REPORT.md's, no Passed or
    Close over an open blocking question or an unsure case, suspected findings never High confidence nor a root cause
    stated as fact, no High Confidence over a listed discovery gap, and the changes made in the app documented."""
    body, found = _sections(report_md)
    statuses = [r[5] for r in _rows(body.get("Results", ""), "ID") if len(r) > 5]
    found += _check_results(body.get("Results", ""))
    found += _check_cited(report_md, body.get("Supporting Evidence", ""))
    found += _check_acs(rep, body.get("Acceptance Criteria Traceability", ""))
    found += _check_parity(rep, report_md, drafts)
    found += _check_outcome(rep, report_md, statuses)
    found += _check_findings(body.get("Findings", ""))
    if "\n### Discovery Gaps\n" in body.get("Coverage and Limitations", "") and "| Confidence | High |" in report_md:
        found.append("Coverage and Limitations lists discovery gaps, but Confidence is High")
    changed = any(c and (c["said"] or c["calls"] or c["unread"] or c["unapproved"]) for _, c in rep.changed)
    if (changed or rep.leftovers) and "\n### Test Data and Environment Changes\n" not in report_md:
        found.append("the runs changed app data or left test data, but Test Data and Environment Changes is missing")
    return found
