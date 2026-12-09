"""The pieces REPORT.md, the Jira comment and the operator handoff share, and the handoff's own, each a string the
report joins with a blank line: the Folder and TicketResult records, ids, places and AC notes as a reader sees them, the
bug labels and a bug's Jira standing as the folder read it (bug_standing decides it, each output words it), the words
both outputs say (plain: each escapes them once, where it writes them), and for the handoff (`qa-mem report --handoff`,
teardown) its status lines, a bug's What to do line and entry with its filing commands, the checks before a Jira comment
is posted and the history table. Each words what results and bug_standing decided and judges nothing. REPORT.md's own
sections are report_sections', the Jira comment report_jira's."""

from __future__ import annotations

import json
import os
import re
import shlex
from pathlib import Path
from urllib.parse import quote

from . import (
    approvals,
    bug_draft,
    bug_standing,
    core,
    evidence,
    jira_dups,
    md,
    plan_file,
    results,
    run_folder,
    scrub,
    workspace,
)

TYPE_CHECKING = False  # mypy reads it as True (pyproject always_true): typing stays out of the import path
if TYPE_CHECKING:  # NOSONAR
    from typing import Any

    from .bug_memory import BugState
    from .contracts import JsonObj, LocationStatus
    from .impact_map import Location
    from .safety_rules import RuleKinds

# a case result in a sentence (GLOSSARY, Case result), in the order a list of results names them
RESULT_SAID = {
    "PASS": "passed",
    "FAIL": "failed",
    "BLOCKED": "blocked",
    "QUESTION": "inconclusive",
    "NOT_RUN": "not run",
}
# a BLOCKED case's reason (core.BLOCK_REASONS) as a reader is told it, before the explorer's note (GLOSSARY, Block
# reason); `other` is the note alone
BLOCKED_SAID = {
    "approval": "Needs your approval:",
    "declined": "You declined this approval:",
    "precheck": "Precheck failed before dispatch:",
    "setup": "Needs test data or setup first:",
    "compatibility": "Target software or capability does not support this feature:",
    "sign-in": "Could not sign in:",
    "page": "The page did not open:",
    "bug": "Another bug stopped it:",
    "person": "Needs a person to do a step:",
    "rule": "Your project's rules don't allow it:",
    "other": "",
}
# what a reason's cases ({0}: their ids) need before they are tested again, as the Jira comment's Required resolution
BLOCKED_FIX = {
    "approval": "Approve the change {0} needs, then retest {0}",
    "declined": "Approve the change {0} needs when the run asks, then retest {0}",
    "precheck": "Satisfy the live precondition for {0}, re-run precheck, then retest {0}",
    "setup": "Set up the test data {0} needs, then retest {0}",
    "compatibility": "Retest {0} on a compatible target or after a target software update",
    "sign-in": "Sign in to the QA app again, then retest {0}",
    "page": "Get the page {0} needs to open, then retest {0}",
    "bug": "Fix the bug that stopped {0}, then retest {0}",
    "person": "Do the step {0} needs a person for, then retest {0}",
    "rule": "Test {0} by hand: the project's rules don't allow a run to",
    "other": "Resolve what blocked {0}, then retest {0}",
}
QUESTION_RANK = ("Blocking", "High", "Low")  # a question's rank in words, by results.question_rank
VIDEO_ATTACH_MB = 10  # a bug's video bigger than this is said in the handoff: Jira may refuse it as an attachment
# a ticket's drift the plan gives no words for (results.drift_of), as the Jira comment and REPORT.md say it
DRIFT_UNSAID = "the ticket changed in Jira after its test plan was made"
# a run's not_tested category as REPORT.md's Not checked and the comment's Not tested say it (out_of_scope and safety
# are said as their own lines; `other` in the comment as written, under its own heading)
NOT_TESTED_SAID = {
    "not_reached": "Not reached",
    "needs_setup": "Needs setup this run lacked",
    "heuristic": "Check not run",
    "other": "Not tested",
}


@core.record
class Folder:
    """A run folder as the report reads it: what its files hold, and what the config, memory, Jira and the audit say
    about its bugs."""

    run_dir: Path
    date: str  # the folder's day
    plan: JsonObj  # .data/plan.json
    keys: list[str]  # the plan's ticket keys
    cases: list[JsonObj]  # the merged cases, without the passes kept from an earlier build
    bugs: list[JsonObj]  # the bugs of its run files
    cfg: JsonObj  # the qa-sdet config
    states: dict[str, BugState]  # each bug's state in memory, by hash (bug_memory.states); {} without a DB
    dups: dict[str, jira_dups.DupSearchResult]  # the saved Jira duplicate checks, by bug id (jira_dups.load_dups)
    audit: dict[str, Any]  # the audit of each bug's draft and spec (audit.audit_bugs)
    evidence: tuple[str, ...] | None = None  # the names in evidence/, listed once (run_folder.evidence_names)


@core.record
class TicketResult:
    """One ticket's results as report.render_report_bundle gathers them."""

    mine: list[JsonObj]  # its cases, as run here
    prior: list[JsonObj]  # its passes from an earlier build, not re-run here
    bugs: list[JsonObj]  # its bugs, as its verdict counts them (a pass not re-run here keeps its page's)
    verdict: results.TicketVerdict  # all that results decided of it: verdict, AC statuses, caveats, questions, ...
    signals: list[tuple[Any, Any]]  # the unexplained browser signals on its pages: (page, signal)
    name: str  # the file name of its Jira comment
    runs: list[tuple[str, JsonObj]]  # the runs that tested it: (name, run file), as results.load_run gives them


def is_plain_screenshot(run_dir: str | Path, obj: JsonObj, rel: str) -> bool:
    """Whether `rel` is a plain screenshot, no Annotated image (a console card is stamped one), for case or bug `obj`,
    failing closed: the image on disk decides (evidence.png_annotated; one that is no whole PNG is plain), and `obj`'s
    `evidence_annotated` map only when the file can't be opened. REPORT.md says "(not highlighted)" for it."""
    if not rel.lower().endswith(".png"):
        return False
    p = Path(run_dir) / rel
    if p.is_file() and os.access(p, os.R_OK):
        return evidence.png_annotated(p) is not True
    said = obj.get("evidence_annotated")
    return not (isinstance(said, dict) and said.get(rel) is True)


def bug_link(bid, run_dir):
    """A link to bugs/BUG-n.md when bid is exactly BUG-n and the draft exists; anything else as escaped text."""
    bid = str(bid or "")
    if re.fullmatch(r"BUG-\d+", bid) and bug_draft.file(run_dir, bid).exists():
        return f"[{bid}](bugs/{bid}.md)"
    return md.one_line(bid)


# how a case kept from an earlier build is said, in REPORT.md and the Jira comment alike
KEPT_VERB = {"PASS": "verified", "FAIL": "observed", "BLOCKED": "blocked", "QUESTION": "noted"}


def _repro_badge(bid, b, audit, run_dir=None):
    """'repro ✓' or '⚠ <worst problem> (+n)' for a CONFIRMED or SUSPECTED draft; '' otherwise."""
    if not bid or results.first_word(b.get("classification")) not in ("confirmed", "suspected"):
        return ""
    issues = audit.get(bid, [])
    return (
        "repro ✓"
        if not issues
        else f"⚠ {issues[0][1]}"
        + (
            f" (+{len(issues) - 1}: qa-mem audit-bugs{' ' + shlex.quote(str(run_dir)) if run_dir else ''})"
            if len(issues) > 1
            else ""
        )
    )


# ---------- REPORT.md blocks: each a string; the report joins them with a blank line, so every heading, list, table,
# fenced block and fold has one around it
def plural(n, word):
    return f"{n} {word}{'s' * (n != 1)}"


def dot_line(bits):
    """One text line of the report from its parts, escaped (a leading `#` or ``` can't head or fence the rest)."""
    s = " · ".join(md.one_line(b) for b in bits if b)
    return ("\\" if s[:1] in tuple("#`~>-+*=_") else "") + s


def _indent(text, n):
    return "\n".join(" " * n + ln if ln else ln for ln in text.split("\n"))


def bullets(items):
    """A tight list from its item texts (continuation lines indented by the caller): no blank line between items, but
    one below an item that ends in a fence."""
    gaps = ["\n\n" if item.rpartition("\n")[2].strip() == "```" else "\n" for item in items[:-1]]
    return "".join(item + gap for item, gap in zip(items, [*gaps, ""], strict=False))  # no items: one gap left over


def numbered(items):
    out = []
    for n, item in enumerate(items, 1):
        first, _, rest = item.partition("\n")
        out.append(f"{n}. {first}" + ("\n" + _indent(rest, len(f"{n}. ")) if rest else ""))
    return bullets(out)


def _sh(lines):
    return "```sh\n" + "\n".join(lines) + "\n```"


def env_parts(plan, runs):
    """(the app's URL, the browsers the runs used, `Chrome, Edge`): plan.json is written before any browser opens, so
    the runs win."""
    env = plan.get("env") if isinstance(plan.get("env"), dict) else {}
    renvs = [r["env"] for _, r in runs if isinstance(r.get("env"), dict)]
    used = ", ".join(sorted({str(e["browser"]) for e in renvs if e.get("browser")})) or str(env.get("browser") or "")
    url = str(env.get("url") or (renvs[0].get("url") if renvs else "") or "")
    return url, ", ".join(b[:1].upper() + b[1:] for b in used.split(", ")) if used else ""


def ran_as(runs):
    """'as <tenant and role>' the runs recorded (a tenant or role changes what a page shows), else '': a run's
    `env.tenant` first (ADR 0016), then its `env.context`. The parts every run shares (its `;` parts, case ignored)
    are said once, with what differs in brackets: found live, three explorers on one tenant and role made a
    300-character line."""
    renvs = [r["env"] for _, r in runs if isinstance(r.get("env"), dict)]
    said = (
        " ".join(scrub.redact("; ".join(str(e[k]) for k in ("tenant", "context") if e.get(k))).split())
        for e in renvs
        if e.get("tenant") or e.get("context")
    )
    ran = list(dict.fromkeys(said))[:3]
    parts = [[p.strip() for p in c.split(";") if p.strip()] for c in ran]
    shared = [p for p in parts[0] if all(p.lower() in {x.lower() for x in ps} for ps in parts)] if ran else []
    if len(ran) < 2 or not shared:
        return "as " + " / ".join(ran) if ran else ""
    known = {p.lower() for p in shared}
    rest = [r for r in dict.fromkeys("; ".join(p for p in ps if p.lower() not in known) for ps in parts) if r]
    return "as " + "; ".join(shared) + (f" ({' / '.join(rest)})" if rest else "")


def changes_lines(changed):
    """One paragraph per run that changed the app's data, or may have: its own `changes`, the calls its saved request
    log shows and what it was approved to change (signals.run_changes). Found live: a shared record an explorer created
    and deleted was on line 261 of its report."""
    out = []
    for target, c in changed:
        if not c or not (c["said"] or c["calls"] or c["unread"]):  # a GraphQL call nobody read may be a mutation
            continue
        calls = [call + (f" (×{n})" if n > 1 else "") for call, n in c["calls"]]
        calls += [f"{plural(c['unread'], 'GraphQL or RPC call')} nobody read"] if c["unread"] else []
        shown = f" Calls that can change data, as the saved request log shows: {md.one_line('; '.join(calls))}."
        out.append(
            f"**Changes made in the app** on {md.one_line(target)}: {md.one_line('; '.join(c['said'])) or 'none listed'}."
            + (shown if calls else "")
            + f" Approved for this run: {md.one_line('; '.join(c['allowed'])) or 'nothing'}."
            + "".join(
                f" An earlier attempt was approved: {md.one_line('; '.join(x)) or 'nothing'}." for x in c["earlier"]
            )
        )
    return out


def approval_plan_lines(plan: JsonObj) -> list[str]:
    """Before a run, the handoff's Approvals needed before running: each needed approval the run will ask the user
    about, its kind, target, cases and the parameters still blank. Never in REPORT.md or the Jira comment."""
    items = approvals.read(plan).items
    out = []
    for i in items:
        bits = [f"on {md.one_line(i.target)}" if i.target else "no target named"]
        page = f"page {md.one_line(', '.join(i.routes))}" if i.routes else "no case named"  # an exploration's
        bits += [f"cases {md.one_line(', '.join(i.cases))}" if i.cases else page]
        bits += [f"needs a value for {md.one_line(', '.join(i.missing_params))}"] if i.missing_params else []
        what = md.one_line(i.kind.replace("_", " ")) or "?"
        out.append(f"- {md.one_line(i.id)} ({what}): {md.one_line(i.summary) or '?'} — {'; '.join(bits)}")
    if not out:
        return []
    return [
        "## Approvals needed before running",
        f"The run asks you to approve or decline each of these {plural(len(out), 'item')} before its first page:",
        bullets(out),
    ]


def approved_scope_line(plan: JsonObj, rules: RuleKinds | None = None) -> str:
    """After a run's approval review, the read-only target scope the user approved for it, plan-wide ('' for none)."""
    lines = approvals.for_cases(plan, None, rules=rules).scope
    return f"**Approved scope** for this test (read only): {md.one_line('; '.join(lines))}." if lines else ""


def approval_todos(cases: list[JsonObj]) -> list[str]:
    """The What to do line of each test blocked by a change no approval covered (`--blocked-by approval`): its page and
    what it needs, in the explorer's words; the run asks about these after its last teardown (run-setup.md)."""
    out = []
    for c in cases:
        if c.get("status") != "BLOCKED" or core.block_reason(c.get("blocked_by")) != "approval":
            continue
        cid = md.one_line(disp_id(c["id"]))
        where = f" on {md.one_line(c['route'])}" if c.get("route") else ""
        note = _upper_first(sentence(plan_file.text(c.get("notes")) or plan_file.text(c.get("actual"))))
        out.append(
            f"{cid}{where} needs your approval"
            + (f": {md.cell(note)}" if note else ".")
            + f" Approve it, then retest {cid}."
        )
    return out


def declined_todos(plan: JsonObj, rules: RuleKinds | None = None) -> list[str]:
    """The What to do line for what the user declined: those cases ended BLOCKED; approving it on the next run tests
    them. Plan-wide: the handoff reports the whole folder."""
    lines = approvals.for_cases(plan, None, rules=rules).declined
    if not lines:
        return []
    return [
        f"You declined {md.one_line('; '.join(lines[:5]))}"
        + (f"; +{len(lines) - 5} more" if len(lines) > 5 else "")
        + ": its cases stay BLOCKED. To test them, approve it when the run asks again (`--retest` or `--resume`)."
    ]


def unapproved_todo(target, c):
    """The What to do line of a run that was approved to change nothing and says, or shows, that it changed something."""
    said = (
        f"lists: {md.one_line('; '.join(c['unapproved_said']))}"
        if c["unapproved_said"]
        else f"sent {plural(len(c['calls']), 'kind')} of call that can change data (Changes made in the app, above)"
    )
    return (
        f"Check what the run on {md.one_line(target)} changed in the app: it was approved to change nothing and {said}"
    )


def standing(b: JsonObj, folder: Folder) -> bug_standing.Bug:
    """Bug `b` of the folder with its Jira standing (bug_standing.of), read from what the folder read: memory's bug
    states, the saved duplicate checks and the audit; its cases among the folder's."""
    src = bug_standing.Sources(
        run_dir=folder.run_dir, states=folder.states, dups=folder.dups, audit=folder.audit, evidence=folder.evidence
    )
    return bug_standing.of(b, folder.cases, src)


def bug_label(b):
    """A bug's draft id, else what its `hash` names (results.known_label): `known bug <hash>`, `PROJ-12 (Jira)` or ''."""
    return b.get("id") or results.known_label(b)


def bug_name(b, run_dir, plain=False):
    """'[BUG-n](bugs/BUG-n.md) <its name>' (its id linked when the draft exists; not when plain), 'known bug <hash>
    <its name>' or its name (bug_draft.name)."""
    ref = bug_link(b["id"], run_dir) if b.get("id") and not plain else md.one_line(bug_label(b))
    return " ".join(x for x in (ref, md.one_line(bug_draft.name(b, run_dir))) if x) or "untitled bug"


def severity(b):
    return " ".join(str(b.get("severity") or "").split()).upper() or "unrated"


def rating(b):
    """A bug's severity, then its classification when it is not CONFIRMED: `HIGH`, `HIGH, SUSPECTED`."""
    cls = results.first_word(b.get("classification"))
    return severity(b) + ("" if cls in ("confirmed", "") else f", {' '.join(str(b['classification']).split()).upper()}")


def _dup_lines(entry: jira_dups.DupSearchResult | None) -> list[str]:
    """Handoff-only bullets for saved Jira duplicate candidates, incomplete-search warnings, and distinct verdicts."""
    if entry is None:
        return []
    if entry.status == "legacy" or entry.version == 1:
        return [f"- {hit.handoff(legacy=True)}" for hit in entry.items]
    lines: list[str] = []
    if entry.status in ("failed", "skipped"):
        why = "; ".join(entry.errors) or entry.skip_reason or "unknown"
        lines.append(f"- duplicate check not completed ({md.one_line(why)}): verify in Jira before filing")
    elif entry.status == "partial" or entry.truncated:
        parts = (["truncated"] if entry.truncated else []) + list(entry.errors[:2])
        lines.append(
            f"- duplicate check partial ({md.one_line('; '.join(parts) or 'incomplete')}): "
            "additional matches may exist in Jira; verify before filing"
        )
    assess = entry.assessment
    if assess and assess.verdict:
        if assess.verdict == "related_distinct":
            match, reason = md.one_line(assess.match), md.one_line(assess.reason)
            who = f"distinct from {match}" if match else "no duplicate found"
            lines.append(f"- duplicate check: {who}" + (f" ({reason})" if reason else ""))
        return lines
    return lines + [f"- {hit.handoff()}" for hit in entry.items]


def bug_todo(b, folder: Folder):
    """The What to do line of one bug, its Jira standing (bug_standing) worded: "" for a draft filed here; comment on
    the Jira key it is in; a duplicate, a regression or a likely duplicate, as its check's verdict says; file a
    CONFIRMED draft (an unfinished check or an audit doubt: check first, and why); else check it."""
    bug = standing(b, folder)
    what = f"{bug_name(b, folder.run_dir)} ({md.one_line(rating(b))})"
    key, doubt = md.one_line(bug.jira_key), md.one_line(bug.doubt)
    if bug.standing == "filed here":
        return ""
    if bug.standing == "in Jira":
        return f"Comment on {key} (already in Jira{f', {md.one_line(bug.jira_status)}' if bug.jira_status else ''}): {what}"
    if bug.standing == "duplicate":
        return f"Duplicate of {key} (comment if new evidence applies): {what}"
    if bug.standing == "regression":
        return f"Regression of {key} (reopen/comment or file linked): {what}"
    if bug.standing == "likely duplicate":
        return f"Check before filing: {what}: likely duplicate of {key}" + (f"; {doubt}" if doubt else "")
    if bug.standing == "to file" and bug.unfinished:
        return f"Check Jira before filing: {what}" + (f": {doubt}" if doubt else "")
    if bug.standing == "to file":
        return f"Check before filing: {what}: {doubt}" if doubt else "File the bug: " + what
    return "Check the bug: " + what


def _create_commands(b, owners, draft: Path, cfg: JsonObj, link_extra: str = "") -> list[str]:
    """Shell-safe `workitem create`, optional story/regression link, and `qa-mem bug-status` lines."""
    proj = next(
        (re.sub(r"-\d+$", "", o) for o in owners if workspace.KEY_RE.fullmatch(o.upper())),
        str(cfg.get("jiraProject") or "").strip() or "<PROJ>",
    )
    ticket = next((o.upper() for o in owners if workspace.KEY_RE.fullmatch(o.upper())), None)
    link_type = str(cfg.get("jiraBugLinkType") or "").strip()
    cmds = [
        f"acli jira workitem create --project {shlex.quote(proj)} --type Bug "
        f"--summary {shlex.quote(bug_draft.name(b, draft.parent.parent) or draft.stem)} --description-file {shlex.quote(str(draft))}"
    ]
    if link_type and ticket:
        # not a vulnerability (S6350): printed for the user, never run; every value is shlex-quoted or a validated Jira key
        cmds.append(
            f"acli jira workitem link create --out <JIRA-KEY> --in {ticket} --type {shlex.quote(link_type)} --yes"
        )  # NOSONAR
    if link_extra and link_extra != ticket:
        cmds.append(
            f"acli jira workitem link create --out <JIRA-KEY> --in {link_extra} "
            f"--type {shlex.quote(link_type or 'Relates')} --yes"
        )  # NOSONAR
    cmds.append(f"qa-mem bug-status {results.stored_hash(b)} FILED <JIRA-KEY>")
    return cmds


def _filing(bug: bug_standing.Bug, owners, folder: Folder):
    """([the list item of a CONFIRMED draft], [its commands]), the commands for the block under the bug's list (a
    fenced block inside a list item makes the list render loose), its Jira standing (bug_standing) worded: filed here,
    nothing to run; in Jira or a duplicate, a comment on that issue (no `workitem create`); a regression, that or a new
    bug linked to it; a likely duplicate, its filing commands behind a warning; to file, its filing commands after what
    to check first; then the files to attach. ([], []) for a bug with no CONFIRMED draft."""
    if bug.draft is None:
        return [], []
    b, draft, key, run_abs = bug.entry, bug.draft, bug.jira_key, Path(folder.run_dir).resolve()
    reason, doubt = md.one_line(bug.reason), md.one_line(bug.doubt)
    why = f" ({reason})" if reason else ""
    if bug.standing == "filed here":  # this draft is the issue: nothing to add to it
        return [f"- filed in Jira as {key} ({md.one_line(bug.jira_status)})"], []
    if bug.standing == "in Jira":  # filed before: the news goes on that issue, not on a duplicate
        said = f"{key} ({md.one_line(bug.jira_status)})" if bug.jira_status else key  # no status: its hash's key
        say = f"already in Jira as {said}: add this draft there as a comment with the block below."
        cmds = [f"acli jira workitem comment create --key {key} --body-file {shlex.quote(str(draft))}"]
    elif bug.standing == "duplicate":
        say = f"confirmed duplicate of {key}{why}: do not file a new bug; add this draft as a comment if new evidence applies."
        cmds = [f"acli jira workitem comment create --key {key} --body-file {shlex.quote(str(draft))}"]
    elif bug.standing == "regression":
        say = (
            f"regression of previously resolved {key}{why}: reopen/comment on {key} or file a linked regression ticket."
        )
        cmds = [
            "# Option A — comment on the previously resolved ticket (reopen in Jira if needed):",
            f"acli jira workitem comment create --key {key} --body-file {shlex.quote(str(draft))}",
            "# Option B — file a new regression bug linked to the resolved ticket:",
            *_create_commands(b, owners, draft, folder.cfg, link_extra=key),
        ]
    elif bug.standing == "likely duplicate":
        extra = f"; {doubt}" if doubt else ""
        say = (
            f"Check before filing: likely duplicate of {key}{why}{extra}: "
            "verify before running the block below, then put the key it prints in place of `<JIRA-KEY>` in the other lines."
        )
        cmds = _create_commands(b, owners, draft, folder.cfg)
    else:
        first = "Check Jira before filing (its duplicate check did not finish)" if bug.unfinished else ""
        first = "; ".join(x for x in (first, f"check it first ({doubt})" if doubt else "") if x)
        say = (
            (f"{first[0].upper()}{first[1:]}, then file it" if first else "File it")
            + ": run the first line of the block below, then put the key it prints in place of `<JIRA-KEY>` in the other lines."
        )
        cmds = _create_commands(b, owners, draft, folder.cfg)
    if bug.files:  # an empty file is nothing to attach
        attach = " ".join(shlex.quote(str(run_abs / rel)) for rel, _ in bug.files)
        cmds.append(f"# attach (look at images and videos first): {attach}")
    for rel, kind in bug.files:
        mb = -(-(run_abs / rel).stat().st_size // 2**20) if kind == "video" else 0  # rounded up
        if mb > VIDEO_ATTACH_MB:
            cmds.append(
                f"# {rel} is {mb} MB, over {VIDEO_ATTACH_MB} MB: Jira may refuse it; trim it before you attach it"
            )
    return [f"- {say}"], cmds


def bug_entry(b, owners, here, level, folder: Folder):
    """A bug's heading and its list: page, the cases that found it, its files and review, possible duplicates and the
    commands to file it. `here`: the plan tickets this part of the report is about (an owner outside them is named)."""
    run_dir, bid = Path(folder.run_dir), b.get("id") or ""
    cls = " ".join(str(b.get("classification") or "").split()).upper()
    head = (
        f"{'#' * level} {bug_name(b, run_dir, plain=True)} ({md.one_line(severity(b) + (', ' + cls if cls else ''))})"
    )
    bug = standing(b, folder)
    found = bug.cases  # the case that failed on it, and its AC
    where = [
        f"Page {md.one_line(b['route'])}" if b.get("route") else "",
        "found by "
        + "; ".join(md.one_line(c["id"]) + (f" ({md.one_line(c['ac'])})" if c.get("ac") else "") for c in found)
        if found
        else "",
        f"ticket {md.one_line(', '.join(owners))}" if owners and set(owners) - set(here) else "",
        "no ticket's verdict counts it" if here and not owners else "",
    ]
    ev = bug.files
    of = lambda kind: next((rel for rel, k in ev if k == kind), "")
    named = run_folder.evidence_rel(Path(core.as_text(b.get("evidence"))).name)
    img = of("image") or (named if named in (rel for rel, _ in ev) else "")  # its own image, else the one it names
    plain = lambda rel: " (not highlighted)" if is_plain_screenshot(run_dir, b, rel) else ""
    link = lambda label, kind: f"[{label}]({quote(of(kind))})" if of(kind) else ""
    files = [
        f"[draft](bugs/{bid}.md)" if bid and bug_draft.file(run_dir, bid).is_file() else "",
        f"[image]({quote(img)}){plain(img)}" if img else "",
        *(
            f"[image ({md.one_line(run_folder.image_slug(Path(rel).name, bid) or '')})]({quote(rel)}){plain(rel)}"
            for rel, k in ev
            if k == "more" and rel != img
        ),
        link("console", "console"),
        link("video", "video"),
        link("repro", "spec"),
        link("network", "network"),
        md.cell(_repro_badge(bid, b, folder.audit, run_dir)),
    ]
    lines = [f"- {x}" for x in (" · ".join(x for x in where if x), " · ".join(x for x in files if x)) if x]
    if bug.standing not in ("filed here", "in Jira"):  # a duplicate search is for a bug Jira has not got
        lines += _dup_lines(bug.check)
    item, cmds = _filing(bug, owners, folder)
    lines += item
    return [head, *([bullets(lines)] if lines else []), *([_sh(cmds)] if cmds else [])]


def post_checks(t, i: TicketResult):
    """What to check before posting a ticket's Jira comment (`i`: its results), from
    its caveats: an unknown build, passes not re-run here, executed cases without their image or error note; for a pass,
    the severe browser signals on its pages (a pass over a 5xx may hide a bug; the verdict never changes), then its
    other unexplained ones."""
    caveat = {r.kind: r for r in i.verdict.caveats}
    out = []
    if "unknown build" in caveat or "partly unknown build" in caveat:
        fix = fix_version(t)
        fix = fix + ".0" if re.fullmatch(r"\d+\.\d+", fix) else fix
        out.append(
            f"The build is unknown in this run: confirm the QA app runs {md.one_line(fix)} (see REPORT.md)."
            if fix
            else "The build is unknown in this run: confirm which build the QA app runs (see REPORT.md)."
        )
    if prior := caveat.get("prior"):
        out.append(
            dot_line([f"{', '.join(prior.ids)} passed on build {prior.detail}"])
            + f" and {'was' if len(prior.ids) == 1 else 'were'} not re-run here"
            + ": see Not checked in REPORT.md."
        )
    if gaps := caveat.get("no evidence"):
        out += [f"{md.one_line(cid)} has no evidence image: take it or say why." for cid in gaps.ids]
    if i.verdict.v not in ("PASS", "PASS WITH NOTES"):
        return out
    severe = caveat["severe signal"].ids if "severe signal" in caveat else []
    if severe:
        out.append(
            f"{plural(len(severe), 'severe browser signal')} on its pages no bug explains (a 5xx, a failed request, an "
            "error body or a leak): a pass over them may hide a bug. Read Browser errors under Not checked in REPORT.md "
            "first."
        )
    if len(i.signals) > len(severe):
        out.append(
            f"{plural(len(i.signals) - len(severe), 'other unexplained browser signal')} (4xx, console errors, request "
            "loops): see Browser errors under Not checked in REPORT.md."
        )
    return out


def post_item(key, name, checks, multi):
    """What to do's item for one Jira comment: its file, the checks before posting it, and where its command is (the
    block after the list, post_block)."""
    head = f"Post the Jira comment{f' for {key}' if multi else ''}: [{name}]({name}) — run " + (
        "its line in the block below" if multi else "the block below"
    )
    return "\n".join([head + (" after these checks:" if checks else "."), *(f"- {c}" for c in checks)])


def post_block(posts):
    """The block after What to do: the command to post each Jira comment, in the list's order. posts: [(key, file)]."""
    return _sh([f"acli jira workitem comment create --key {key} --body-file {shlex.quote(str(f))}" for key, f in posts])


def history_rows(run_dir, key) -> list[JsonObj]:
    """.data/history.jsonl's lines for one ticket, newest first (a line it can't read left out)."""
    rows = []
    for line in reversed(results.read_text(run_folder.history(run_dir)).splitlines()):
        try:
            h = json.loads(line)
        except ValueError:
            continue
        if isinstance(h, dict) and h.get("ticket") == key:
            rows.append(h)
    return rows


def history_table(run_dir, key, now):
    """The table of .data/history.jsonl's lines for one ticket, newest first; '' without one, or when its one line is
    this run's (`now`: the (date, build) the report writes it with), which the status line says already."""
    rows, stamps = [], []
    for h in history_rows(run_dir, key):
        n = h["cases"] if isinstance(h.get("cases"), dict) else {}
        stamps.append((h.get("date"), h.get("build")))
        rows.append(
            md.row(
                h.get("date"),
                h.get("build"),
                results.VERDICT_ICON.get(str(h.get("verdict")), h.get("verdict")),
                f"{n.get('pass', 0)} passed, {n.get('fail', 0)} failed, {n.get('other', 0)} other",
                h.get("bugs"),
            )
        )
    if stamps in ([], [now]):
        return ""
    return "\n".join([md.row("Date", "Build", "Verdict", "Cases", "Bugs"), "|---|---|---|---|---|", *rows])


def question_text(q, bare=False):
    """A question, and where it was asked unless bare."""
    labels = ", ".join(str(w) for w in q["where"])
    return (md.paragraph if bare else md.cell)(q["text"]) + (
        f" _(from {md.cell(labels)})_" if labels and not bare else ""
    )


# ---------- ids, places and AC notes, as REPORT.md and the Jira comment both say them
def disp_id(v):
    """An id as a reader sees it, unescaped: as plan.json and the run files give it (TC-1, AC-12), on one line."""
    return " ".join(core.as_text(v).split())


def case_sort_key(c):
    """TC-2 before TC-10; an id of another shape after them, by its text."""
    s = " ".join(core.as_text(c.get("id")).split())
    m = results.CASE_ID_RE.fullmatch(s)
    return (0, m.group(1).upper(), int(m.group(2)), "") if m else (1, "", 0, s)


def criteria(n):
    return f"{n} acceptance criteri{'on' if n == 1 else 'a'}"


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


def overview(t, plan, single):
    """What the ticket changes, why and what a user sees: its `overview`, else (one ticket, whose summary is the title)
    the plan's objective; '' when neither says it."""
    said = plan_file.text(t.get("overview"))
    return said or (plan_file.text(plan.get("objective")) if single else "")


def place(x):
    """An affected location (its impact_map entry) named for a person: `Schedule, Weekday schedule list`."""
    return ", ".join(y for y in (plan_file.text(x.get("area")), plan_file.text(x.get("component"))) if y) or x["id"]


LOCATION_WORD: dict[LocationStatus, str] = {
    "verified": "Verified",
    "failed": "Failed",
    "blocked": "Blocked",
    "not verified": "Not verified",
    "covered": "Not verified",  # before a run: nothing verified it yet
    "excluded": "Excluded",
    "uncovered": "Not covered",
}


def location_said(x: Location, bugs):
    """(status, note) of an affected location as REPORT.md and the Jira comment say it: Verified; Failed (its bugs
    among `bugs`, else its failed cases); Blocked or Not verified (its cases that did not pass); Excluded; Not covered
    (no case on its page)."""
    if x.status == "failed":
        failed = [c for c in x.cases if c.get("status") == "FAIL"]
        named = [results.bug_in_line(b) for b in bugs if results.bug_cases(b, failed)]
        return "Failed", ", ".join(named) or ", ".join(f"{disp_id(c['id'])} failed" for c in failed)
    word = LOCATION_WORD[x.status]
    if x.status in ("blocked", "not verified") and x.cases:
        open_ = [c for c in x.cases if c.get("status") != "PASS"]
        return word, ", ".join(f"{disp_id(c['id'])} {RESULT_SAID[c['status']]}" for c in open_)
    return word, "no case on its page" if x.status == "uncovered" else ""


# ---------- the words REPORT.md and the Jira comment both say, plain: each output escapes them once, where it writes
def sentence(text):
    """Text ended as a sentence: a `.` unless it ends in one already (or `!`, `?`, `…`, `:`)."""
    return f"{text}." if text and text[-1] not in ".!?…:" else text


def fix_version(t):
    """The ticket's fix version on one line; '' for none (a JSON true included)."""
    fix = t.get("fix_version")
    return " ".join(str(fix).split()) if isinstance(fix, (str, int, float)) and not isinstance(fix, bool) else ""


def release_names(templates, fix):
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


def releases(cfg, t):
    """The release names of the ticket's fix version (releaseTemplates); [] when either is unset."""
    return release_names(cfg.get("releaseTemplates"), fix_version(t))[0]


def build_said(builds, names=()):
    """`1.42 (plus an unknown build) (Release-A-3.5.0)`: the known builds, then the release names; `Unknown` for
    none known."""
    known = [b for b in builds if core.norm_build(b) != core.UNKNOWN]
    base = ", ".join(known) + (" (plus an unknown build)" if len(known) < len(builds) else "") if known else "Unknown"
    return f"{base} ({', '.join(names)})" if names else base


def passed_said(passed, total):
    """`1 of 2 cases passed`."""
    return f"{passed} of {plural(total, 'case')} passed"


def verified_said(items):
    """`4 of 7 verified.`: an impact map's affected locations a run verified."""
    return f"{sum(x.status == 'verified' for x in items)} of {len(items)} verified."


def kept_said(c, builds=()):
    """`(observed on build 1.42, not re-run here)`: a result kept from an earlier build, said so; with the run's
    `builds`, the later known ones it was not re-run on (`not re-run on 1.43`)."""
    ran_on = " ".join(core.as_text(c.get("build")).split()) or core.UNKNOWN
    own = core.norm_build(c.get("build"))
    later = ", ".join(b for b in builds if core.norm_build(b) not in (core.UNKNOWN, own))
    verb = KEPT_VERB.get(c["status"], "recorded")
    return f"({verb} on build {ran_on}, not re-run " + (f"on {later})" if later else "here)")


def _upper_first(s):
    return s[:1].upper() + s[1:]


def blocked_said(c):
    """Why a BLOCKED case could not finish, plain (GLOSSARY, Block reason): its reason's sentence (BLOCKED_SAID), the
    bug that stopped it, then the explorer's note; `No reason recorded.` for neither."""
    reason = core.block_reason(c.get("blocked_by"))
    note = sentence(plan_file.text(c.get("notes")) or plan_file.text(c.get("actual")))
    head = BLOCKED_SAID[reason]
    note = note if head else _upper_first(note)  # a note that starts the sentence starts it in capitals
    if reason == "bug" and (bugs := ", ".join(sorted(results.case_bugs(c)))):
        head = f"{head} {bugs}."
    elif head and not note:
        head = head[:-1] + "."
    return " ".join(x for x in (head, note) if x) or "No reason recorded."


def question_ids(c, entries):
    """{`Q1`: the report's id} of each question case `c`'s text names by an id the report gave another (a run's Q1
    renumbered Q2: results.question_entries' `named_by`)."""
    return {said: x.id for x in entries for cid, said in x.named_by if cid == c["id"] and said != x.id}


def actual_said(c, qid="", renamed=None):
    """What a case saw, plain (REPORT.md's Actual): a pass or failure its `actual` (a failure with its bugs); a blocked
    case its reason (blocked_said); a case not run, that the run ended first; an unclear one, its note and the question
    it waits on (`qid`, the report's id for it), unless the note names it already. `renamed`: question_ids', each
    `Q1` the text says written as the report's id."""
    text = plan_file.text(c.get("actual")) or plan_file.text(c.get("notes"))
    if renamed:
        text = re.sub(r"(?i)\bq\d+\b", lambda m: renamed.get(m.group().upper(), m.group()), text)
    st, note = c.get("status"), _upper_first(sentence(text))
    if st == "FAIL":
        bugs = ", ".join(sorted(results.case_bugs(c)))
        return " ".join(x for x in (note, f"({bugs})" if bugs else "") if x)
    if st == "BLOCKED":
        return blocked_said(c)
    if st == "NOT_RUN":
        return " ".join(x for x in ("The run ended before this test.", note) if x)
    if st == "QUESTION":
        told = qid and re.search(rf"(?i)\b{re.escape(qid)}\b", note)
        return " ".join(x for x in (note, f"See {qid}." if qid and not told else "") if x)
    return note


def case_question(c):
    """`What should TC-4 (Sort by name) expect?`: the question an inconclusive case leaves."""
    title = plan_file.text(c.get("title")) if c else ""
    return f"What should {disp_id(c['id'] if c else '')}" + (f" ({title})" if title else "") + " expect?"
