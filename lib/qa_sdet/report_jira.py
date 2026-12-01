"""The Jira comment: one plain-text file per ticket with a verdict, never posted (Jira writes are the user's)."""

import re

from . import core, ops, report_blocks, results

VERDICT_WORD = {"PASS": "PASSED", "PASS WITH NOTES": "PASSED WITH NOTES", "FAIL": "FAILED", "BLOCKED": "BLOCKED"}
# a question's id and priority tags, in either order, as results.QUESTION_TAG reads them: `Q1: [BLOCKING] `, `[blocking] Q1 `
QUESTION_LEAD = re.compile(r"(?:\s*(?:q\d+\b|\[(?:blocking|high|low)\])[\s:.)–-]*)*", re.I)
AC_WORD = {"PASS": "passed", "FAIL": "FAILED", "BLOCKED": "blocked", "QUESTION": "open question", "NOT_RUN": "not run"}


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


def _on_build(builds):
    known = [b for b in builds if core.norm_build(b) != core.UNKNOWN]
    if not known:
        return "an unknown build"
    return "build " + ", ".join(known) + (" and an unknown build" if len(known) < len(builds) else "")


def comment(t, i: report_blocks.TicketResult, folder: report_blocks.Folder):
    """A ticket's Jira comment, plain text: the result, build and date, why when BLOCKED, and what changed in its
    requirements since its plan was made; the release and the fix when known; each AC with the cases that tested it, by
    id and title; the ticket's bugs by title, filed or not; its open blocking questions. A line with no result passed:
    an AC says its result under FAILED or BLOCKED, or when it is no plain pass; a case when it did not pass, with what
    it saw. No draft ids, no paths, no placeholders, nothing cut."""
    flat = lambda x: " ".join(core.as_text(x).split())
    head = [f"QA result: {VERDICT_WORD[i.v]} on {_on_build(i.builds)}" + (f" ({folder.date})" if folder.date else "")]
    # what blocks it may be no case's line below (a run that ended BLOCKED, an unreadable run file): said here in full
    head += ["Reason: " + "; ".join(i.blocked)] if i.blocked else []
    # under any verdict: what failed or blocked was tested against the earlier requirements too
    head += [f"Requirements changed: {drift}"] if (drift := results.drift_of(t, jira=True)) else []
    # no verdict counts a case whose ticket is no plan ticket's: PASSED WITH NOTES, and REPORT.md says which case failed
    lost = [
        " ".join(x for x in (flat(c["id"]), flat(c.get("title")), results.LOST_WORD.get(c["status"], "not run")) if x)
        for c in results.unowned(folder.cases, folder.keys)
    ]
    head += ["Not counted, its ticket is not in this plan: " + "; ".join(lost)] if lost else []
    fix = t.get("fix_version")
    fix = (
        flat(fix) if isinstance(fix, (str, int, float)) and not isinstance(fix, bool) else ""
    )  # JSON true is no version
    names, _ = _release_names(folder.cfg.get("releaseTemplates"), fix)
    head += ["Release: " + ", ".join(names)] if names else []
    if flat(t.get("fixed_note")) and i.v in ("PASS", "PASS WITH NOTES"):
        head.append(f"Fixed: {flat(t.get('fixed_note'))}")
    groups, placed, every = ["\n".join(head)], set(), i.mine + i.prior

    def kept(cs):
        """The result of passes not re-run here, with every build they passed on (as REPORT.md's AC heading)."""
        ran = sorted({flat(c.get("build")) or core.UNKNOWN for c in cs})
        # with no case run here, i.builds holds every run's build, the ones these passes ran on too
        own = {core.UNKNOWN, *map(core.norm_build, ran)}
        later = ", ".join(b for b in i.builds if core.norm_build(b) not in own)
        return f"passed on build {', '.join(ran)}, " + (f"not re-run on {later}" if later else "not re-run here")

    def word(c):
        if c.get("prior"):
            return kept([c])
        if c.get("kept"):  # a result the builds run here never reached: said as for a kept pass
            later = ", ".join(b for b in i.builds if core.norm_build(b) != core.norm_build(c.get("build")))
            return f"{AC_WORD[c['status']]} on build {flat(c.get('build'))}, not re-run " + (
                f"on {later}" if later else "here"
            )
        return AC_WORD[c["status"]]

    def now_state(cs):
        """An AC's result from its cases: the worst one's, with its build when every case that ended so is a kept one."""
        worst = report_blocks.worst_status(cs)
        of = [c for c in cs if c["status"] == worst]
        return word(of[0]) if of and all(c.get("kept") for c in of) else AC_WORD[worst]

    said = lambda c: flat(c.get("actual")) or flat(c.get("notes"))

    def line(c, state=""):
        """One case, by its id and title: with no result it passed. A kept pass says its build unless its AC's line
        (`state`) does. A case that did not pass says its result under each AC it covers, and what it saw under the
        first (found live: a reader could not tell which of an AC's cases had failed)."""
        out = " ".join(x for x in ("-", flat(c["id"]), flat(c.get("title"))) if x)
        first = c["id"] not in placed
        placed.add(c["id"])
        if c["status"] == "PASS":
            return out if word(c) in ("passed", state) else f"{out}: {word(c)}"
        return f"{out}: {word(c)}" + (f". {said(c)}" if first and said(c) else "")

    for ac in results.entries(t, "acs"):
        aid = results.ac_id(ac)
        covering = [c for c in every if aid and results.ac_key(aid) in results.case_acs(c)]
        now = [c for c in covering if not c.get("prior")]
        state = "not covered by a case" if not covering else now_state(now) if now else kept(covering)
        # a PASSED result already says every AC passed: only the others are marked
        mark = f"({state})" if state != "passed" or i.v in ("FAIL", "BLOCKED") else ""
        entry = [" ".join(x for x in (flat(aid), mark, flat(ac.get("text"))) if x)]
        groups.append("\n".join(entry + [line(c, state) for c in covering]))
    rest = [c for c in every if c["id"] not in placed]
    if rest:
        groups.append("\n".join(["Other checks:"] + [line(c) for c in rest]))
    found, filed = [], set()
    for b in i.bugs:
        known = report_blocks.jira_of(b, folder.states)[1]
        filed |= {known} if known else set()
        # a bug with no draft here goes by its hash in REPORT.md and in what a case says: the line says which it is
        ref = "" if known or b.get("id") or not b.get("hash") else f"{report_blocks.bug_label(b)}, "
        found.append(
            f"Bug: {flat(b.get('title')) or 'untitled'} ({report_blocks.severity(b)}), {ref}{known or 'not filed yet'}"
        )
    named = {k for c in i.mine for k in ops.KEY_RE.findall(str(c.get("bug") or "").upper())}
    found += [
        f"Bug: {k}" for k in sorted(named - filed - {t["key"].upper()}) if not re.fullmatch(r"BUG-\d+", k)
    ]  # a case's BUG-n is this folder's draft, listed above: only a Jira key is one more
    groups += ["\n".join(found)] if found else []
    qs = [
        QUESTION_LEAD.sub("", q["text"], 1) or q["text"]
        for q in results.question_items(folder.plan, "test plan")
        if not q["resolved"] and "[BLOCKING]" in q["text"].upper() and results.question_of(q, t["key"], folder.keys)
    ]
    groups += ["\n".join(f"Open question: {q}" for q in qs)] if qs else []
    return "\n\n".join(groups) + "\n"
