"""The Jira comment: one file per ticket with a verdict, in Markdown that pastes cleanly into a Jira Cloud comment;
never posted (Jira writes are the user's)."""

import re

from . import core, report_blocks, results, workspace

# a question's id and priority tags, in either order, as results.QUESTION_TAG reads them: `Q1: [BLOCKING] `, `[blocking] Q1 `
QUESTION_LEAD = re.compile(r"(?:\s*(?:q\d+\b|\[(?:blocking|high|low)\])[\s:.)–-]*)*", re.I)
CASE_TAG = {"PASS": "PASS", "FAIL": "FAIL", "BLOCKED": "BLOCKED", "NOT_RUN": "NOT EXECUTED", "QUESTION": "INCONCLUSIVE"}
KEPT_VERB = {"PASS": "verified", "FAIL": "observed", "BLOCKED": "blocked", "QUESTION": "noted"}
_PAD_ID_RE = re.compile(r"^([A-Za-z]+-)(\d)$")
_SORT_ID_RE = re.compile(r"^([A-Za-z]+)-(\d+)$")
_MD_ESCAPE_RE = re.compile(r"([\\*_`~])")
NO_ISSUES = "No additional issues were identified within the tested scope."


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


def _fmt_id(cid):
    """TC-1 shown as TC-01, for the comment only: plan.json, the run files and the evidence keep TC-1."""
    return _md_text(_PAD_ID_RE.sub(r"\g<1>0\2", _flat(cid)))


def _case_sort_key(idx, c):
    """TC-2 before TC-10; an id of another shape after them, in its place."""
    m = _SORT_ID_RE.match(_flat(c.get("id")))
    return (0, m.group(1).upper(), int(m.group(2)), idx) if m else (1, "", 0, idx)


def _build_text(builds, release_names):
    known = [_md_text(b) for b in builds if core.norm_build(b) != core.UNKNOWN]
    base = ", ".join(known) + (" (plus an unknown build)" if len(known) < len(builds) else "") if known else "Unknown"
    return f"{base} ({', '.join(_md_text(n) for n in release_names)})" if release_names else base


def _open_blocking_questions(t, folder: report_blocks.Folder):
    """The ticket's open [BLOCKING] questions, as its verdict counts them, without their id and tags."""
    return [
        QUESTION_LEAD.sub("", q["text"], 1) or q["text"]
        for q in results.question_items(folder.plan, "test plan")
        if not q["resolved"] and "[BLOCKING]" in q["text"].upper() and results.question_of(q, t["key"], folder.keys)
    ]


def _status_label(i: report_blocks.TicketResult, open_qs):
    """The Jira status of a verdict: PASS WITH NOTES is Inconclusive while a question is open, else Partially Passed."""
    if i.v == "PASS WITH NOTES":
        return "Inconclusive" if open_qs or any(c["status"] == "QUESTION" for c in i.mine) else "Partially Passed"
    return {"PASS": "Passed", "FAIL": "Failed", "BLOCKED": "Blocked"}[i.v]


def _prior_suffix(c, builds):
    """A result from an earlier build, said so: never `not re-run on` its own build or an unknown one."""
    own = core.norm_build(c.get("build"))
    later = ", ".join(_md_text(b) for b in builds if core.norm_build(b) not in (core.UNKNOWN, own))
    verb = KEPT_VERB.get(c["status"], "recorded")
    ran_on = _md_text(c.get("build")) or core.UNKNOWN
    return f"({verb} on build {ran_on}, not re-run " + (f"on {later})" if later else "here)")


def _case_line(c, builds):
    """`- **TC-01** `[TAG]` — title. What it saw.`: a failure says its actual and expected result, whole."""
    title, said = _md_text(c.get("title")), _md_text(c.get("actual")) or _md_text(c.get("notes"))
    st = c["status"]
    if st == "FAIL":
        expected = _md_text(c.get("expected"))
        body = [
            _sentence(title),
            f"**Actual:** {_sentence(said)}" if said else "",
            f"**Expected:** {_sentence(expected)}" if expected else "",
        ]
    else:
        if st == "PASS" and said.rstrip(".!?…").casefold() == title.rstrip(".!?…").casefold():
            said = ""  # the title says it already
        elif not said and st == "NOT_RUN":
            said = f"No result reported for {_md_text(c['route'])}" if _flat(c.get("route")) else "Not executed"
        elif not said and st == "QUESTION":
            said = "Needs clarification"
        body = [_sentence(title), _sentence(said)]
    body += [_prior_suffix(c, builds)] if c.get("prior") or c.get("kept") else []
    text = " ".join(x for x in body if x)
    return f"- **{_fmt_id(c['id'])}** `[{CASE_TAG[st]}]`" + (f" — {text}" if text else "")


def _bug_notes(t, i: report_blocks.TicketResult, folder: report_blocks.Folder):
    found, filed = [], set()
    for b in i.bugs:
        known = report_blocks.jira_of(b, folder.states)[1]
        filed |= {known} if known else set()
        # a bug with no draft here goes by its hash in REPORT.md and in what a case says: the line says which it is
        ref = "" if known or b.get("id") or not b.get("hash") else f"{_md_text(report_blocks.bug_label(b))}, "
        title = _md_text(b.get("title")) or "untitled"
        found.append(f"{title} ({_md_text(report_blocks.rating(b))}), {ref}{known or 'not filed yet'}")
    named = {k for c in i.mine for k in workspace.KEY_RE.findall(str(c.get("bug") or "").upper())}
    # a case's BUG-n is this folder's draft, listed above: only a Jira key is one more
    return found + [k for k in sorted(named - filed - {t["key"].upper()}) if not re.fullmatch(r"BUG-\d+", k)]


def _additional_notes(t, i: report_blocks.TicketResult, folder: report_blocks.Folder, every, open_qs):
    """Each finding about the ticket as a `- **Label:** text` bullet, in a fixed order; with none, one sentence that
    claims no more than the verdict does."""
    notes = []
    # what blocks it may be no case's line (a run that ended BLOCKED, an unreadable run file): said here in full
    notes += [("Reason", _md_text("; ".join(i.blocked)))] if i.blocked else []
    # under any verdict: what failed or blocked was tested against the earlier requirements too
    notes += [("Requirements changed", _md_text(drift))] if (drift := results.drift_of(t, jira=True)) else []
    # no verdict counts a case whose ticket is no plan ticket's: PASS WITH NOTES, and REPORT.md says which case failed
    lost = [
        " ".join(
            x for x in (_fmt_id(c["id"]), _md_text(c.get("title")), results.LOST_WORD.get(c["status"], "not run")) if x
        )
        for c in results.unowned(folder.cases, folder.keys)
    ]
    notes += [("Not counted (ticket not in this plan)", "; ".join(lost))] if lost else []
    covered = {a for c in every for a in results.case_acs(c)}
    for ac in results.entries(t, "acs"):
        if (aid := results.ac_id(ac)) and results.ac_key(aid) not in covered:
            notes.append(
                ("Not covered by a test case", " ".join(x for x in (_md_text(aid), _md_text(ac.get("text"))) if x))
            )
    if _flat(t.get("fixed_note")) and i.v in ("PASS", "PASS WITH NOTES"):
        notes.append(("Fixed", _md_text(t.get("fixed_note"))))
    notes += [("Bug", b) for b in _bug_notes(t, i, folder)]
    notes += [("Open question", _md_text(q)) for q in open_qs]
    if not notes:
        return NO_ISSUES if i.v == "PASS" else "See test results above."
    return "\n".join(f"- **{k}:** {v}" for k, v in notes)


def comment(t, i: report_blocks.TicketResult, folder: report_blocks.Folder):
    """A ticket's Jira comment: its status with passed/total, the build (and its releases when known), every case once
    in id order with its tag and what it saw, then the notes (why it is blocked, changed requirements, cases no
    verdict counts, uncovered ACs, the fix, the bugs by title, filed or not, its open blocking questions). No draft
    ids, no paths, no placeholders, nothing cut."""
    open_qs = _open_blocking_questions(t, folder)
    every = i.mine + i.prior
    passed = sum(c["status"] == "PASS" for c in i.mine) + len(i.prior)
    fix = t.get("fix_version")
    # JSON true is no version
    fix = _flat(fix) if isinstance(fix, (str, int, float)) and not isinstance(fix, bool) else ""
    names, _ = _release_names(folder.cfg.get("releaseTemplates"), fix)
    ordered = [c for _, c in sorted(enumerate(every), key=lambda kc: _case_sort_key(*kc))]
    lines = [_case_line(c, i.builds) for c in ordered] or ["- No test cases executed."]
    return (
        "\n\n".join(
            [
                f"**QA Status:** {_status_label(i, open_qs)} ({passed}/{len(every)})",
                f"**Build/Version:** {_build_text(i.builds, names)}",
                "### Test Results\n\n" + "\n".join(lines),
                "### Additional Notes\n\n" + _additional_notes(t, i, folder, every, open_qs),
            ]
        )
        + "\n"
    )
