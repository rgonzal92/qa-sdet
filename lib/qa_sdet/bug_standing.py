"""A run folder's Bugs, each read once with its Jira standing (GLOSSARY, Jira standing): its name, one standing of a
closed set (STANDINGS), the reasons to check it before filing that ride beside it, its cases and its files, from the
folder's results, memory's bug states (bug_memory.states) and the saved duplicate checks (jira_dups.load_dups). The
handoff, REPORT.md and the Jira comment each word a standing (report_blocks, report_sections, report_jira) and decide
none; dup-check asks which drafts it searches (`unfiled`) and bug-stage which duplicate verdict counts (`check_of`).
Nothing here asks Jira (ADR 0009): what memory and the saved checks hold is all it reads of it. jira_dups is read
for its types alone: dup-check imports this module inside its search (no import cycle)."""

from __future__ import annotations

from pathlib import Path

from . import bug_draft, bug_memory, core, results

TYPE_CHECKING = False  # mypy reads it as True (pyproject always_true): typing stays out of the import path
if TYPE_CHECKING:  # NOSONAR
    from typing import Any

    from .contracts import JiraStanding, JsonObj
    from .jira_dups import DupSearchResult

# a Bug's Jira standing, the closed set `of` decides one of
STANDINGS: tuple[JiraStanding, ...] = (
    "filed here",  # memory links it to a Jira key filed from this folder's sighting of it: nothing to add
    "in Jira",  # memory links it to a Jira key filed before (a later run saw it again), or its `hash` is one
    "duplicate",  # its duplicate check's verdict: an open Jira issue is the same bug: no new ticket (draft or none)
    "regression",  # its duplicate check's verdict: a resolved Jira issue is the same bug: reopen it, or file linked
    "likely duplicate",  # its duplicate check's verdict on its draft: check that issue before filing
    "to file",  # a CONFIRMED draft (BUG-n) no Jira issue is known for
    "to check",  # not CONFIRMED, no BUG-n, or no draft and no duplicate or regression verdict: nothing to file yet
)
# the duplicate verdicts (jira_dups.ASSESSMENT_VERDICTS) that are a standing when they name the issue they matched
VERDICT_STANDING: dict[str, JiraStanding] = {
    "confirmed_duplicate": "duplicate",
    "regression": "regression",
    "likely_duplicate": "likely duplicate",
}


@core.record
class Sources:
    """What says where a run folder's Bugs stand with Jira, beside its results."""

    run_dir: Path  # the run folder: its drafts and evidence
    states: dict[str, bug_memory.BugState]  # memory's bugs by hash (bug_memory.states); {} without a DB
    dups: dict[str, DupSearchResult]  # the saved duplicate checks by BUG-n (jira_dups.load_dups)
    audit: dict[str, Any] | None = None  # the bug audit by BUG-n (audit.audit_bugs): its doubts; None, none read
    evidence: tuple[str, ...] | None = None  # evidence/'s listing (run_folder.evidence_names); None, listed when needed


@core.record
class Bug:
    """One Bug of a run folder and its Jira standing (`of`)."""

    entry: JsonObj  # its merged entry (results.run_bugs)
    name: str  # its one name (bug_draft.name): its draft's title, else its run file's; '' for neither
    standing: JiraStanding  # one of STANDINGS
    jira_key: str  # filed here, in Jira: memory's key, else its hash's; a verdict's standing: the issue it matched
    jira_status: str  # memory's Bug status of a key memory links it to; '' for a key its hash or a verdict names
    reason: str  # why the duplicate verdict of its standing says so; '' for none
    matched: bool  # the key memory links it to is the issue its check matched (a duplicate, a regression): added
    # to that issue, no ticket of its own
    check: DupSearchResult | None  # its saved duplicate check as it counts (check_of); None for none
    unfinished: bool  # that check may have missed a duplicate (failed, skipped, partial, cut short): check Jira first
    doubt: str  # what the audit doubts its draft rests on (audit.DOUBTS): check it before filing; '' for none
    seen_before: bool  # a re-sighting by a known bug's hash, with no BUG-n of its own
    draft: Path | None  # its draft when it is CONFIRMED and has one (_confirmed_draft); None otherwise
    cases: list[JsonObj]  # the cases that name it (results.bug_cases), of those it was read with
    files: list[tuple[str, str]]  # its evidence files: (path in the run folder, kind) (bug_draft.evidence)


def check_of(bid: str, entries: list[JsonObj], dups: dict[str, DupSearchResult]) -> DupSearchResult | None:
    """The saved duplicate check of BUG-n `bid` as it counts, None for none: without its verdict when two of the
    folder's bugs `entries` share the id (results.run_bugs' `id_collision`): which one it judged can't be told, so it
    counts for neither, in every reader (the handoff, the Jira comment, dup-check, bug-context and bug-stage)."""
    found = dups.get(bid) if bid else None
    shared = any(b.get("id") == bid and b.get("id_collision") for b in entries)
    return core.replace(found, assessment=None) if found is not None and found.assessment and shared else found


def _linked(b: JsonObj, states: dict[str, bug_memory.BugState]) -> bug_memory.BugState | None:
    """The memory bug `b` is when memory links it to a Jira key (KEY_RE: another value links nothing): the one hash of
    every bug memory keeps that its stored hash names, either the prefix (core.match_hash_unique: an ambiguous prefix
    names none, though only one of its bugs has a key: #230), when that bug has a key."""
    full = core.match_hash_unique(results.stored_hash(b), states)
    mem = states[full] if full is not None else None
    return mem if mem is not None and core.KEY_RE.fullmatch(mem.jira_key) else None


def _filed_here(b: JsonObj, mem: bug_memory.BugState, run_dir: Path) -> bool:
    """Whether the Jira key memory links bug `b` to was filed from this sighting: its draft's run had seen it when the
    key was stored, and no run has seen it since (the report rendered again after `qa-mem bug-status <hash> FILED
    <KEY>`; a run that saw it before, another page or the fixed bug's, is no later one). A key stored before memory
    kept who had seen it: no run but the one that found it ever saw it. Filed before its run was ingested (no run had
    seen it): when this folder's draft is the one memory keeps and no other run has seen it since."""
    own, bid = str(b.get("run_id") or ""), str(b.get("id") or "")
    if not own:
        return False
    if mem.filed_runs is None:
        return not mem.seen - {own}
    if not mem.filed_runs and bid:
        return mem.draft_path == str(bug_draft.file(run_dir.resolve(), bid)) and not mem.seen - {own}
    return bool(bid) and own in mem.filed_runs and not mem.seen - mem.filed_runs


def _doubt(bid: str, audit: dict[str, Any] | None) -> str:
    """What the audit doubts BUG-n `bid` rests on (its oracle, a change its run was not approved to make); '' for none.
    Found live: such a draft had its warning under Bugs while What to do said to file it."""
    if not audit or not bid:
        return ""
    from . import audit as bug_audit  # a report's audit is loaded already: dup-check and bug-stage read none

    return next((p for _, p in audit.get(bid, []) if p.startswith(bug_audit.DOUBTS)), "")


def _confirmed_draft(b: JsonObj, run_dir: Path) -> Path | None:
    """Bug `b`'s draft, bugs/BUG-n.md under the resolved folder (the path its filing commands print), when it is
    CONFIRMED and the file is there: what is filed, or added to a Jira issue as a comment; None otherwise."""
    if not _confirmed(b):
        return None
    draft = bug_draft.file(run_dir.resolve(), str(b["id"]))
    return draft if draft.is_file() else None


def _confirmed(b: JsonObj) -> bool:
    """Whether bug `b` is a CONFIRMED BUG-n: one a draft is written for and a duplicate verdict judges."""
    return bool(b.get("id")) and results.first_word(b.get("classification")) == "confirmed"


def of(b: JsonObj, cases: list[JsonObj], src: Sources) -> Bug:
    """Bug `b` of the folder `src` reads, with its Jira standing, first match wins: memory links it to a Jira key
    (filed here, else in Jira), or its `hash` is one (in Jira); else not a CONFIRMED BUG-n (to check); else the
    duplicate verdict that counts names the issue it matched: a duplicate or a regression, its draft on disk or not,
    a likely duplicate with its draft; else no draft (to check); else to file. `cases`: the cases its own are found
    among (results.bug_cases)."""
    bid, run_dir = str(b.get("id") or ""), Path(src.run_dir)
    ref, mem, draft = core.bug_ref(b.get("hash")), _linked(b, src.states), _confirmed_draft(b, run_dir)
    check = check_of(bid, [b], src.dups)
    said = check.assessment if check else None
    match = said.match.strip().upper() if said else ""  # the issue its verdict matched
    verdict = VERDICT_STANDING.get(said.verdict) if said and match else None
    key, status, reason = "", "", ""
    standing: JiraStanding = "to file"
    matched = False
    if mem is not None:
        standing = "filed here" if _filed_here(b, mem, run_dir) else "in Jira"
        key, status = mem.jira_key, mem.status
        matched = verdict in ("duplicate", "regression") and match == key.upper()
    elif ref.kind == "jira":
        standing, key = "in Jira", ref.value
    elif not _confirmed(b):
        standing = "to check"
    elif said and verdict and (draft is not None or verdict != "likely duplicate"):
        standing, key, reason = verdict, match, said.reason
    elif draft is None:  # nothing to file, and a likely duplicate asks for a check before filing
        standing = "to check"
    return Bug(
        entry=b,
        name=bug_draft.name(b, run_dir),
        standing=standing,
        jira_key=key,
        jira_status=status,
        reason=reason,
        matched=matched,
        check=check,
        unfinished=check is not None and check.unfinished(),
        doubt=_doubt(bid, src.audit),
        seen_before=not bid and bool(core.given_hash(b.get("hash"))),
        draft=draft,
        cases=results.bug_cases(b, cases),
        files=bug_draft.evidence(run_dir, b, src.evidence),
    )


def memory_states() -> dict[str, bug_memory.BugState]:
    """Memory's bug states (bug_memory.states), read-only and never creating the DB; {} without one or when it can't
    be read."""
    try:
        con = core.connect_ro()
    except (OSError, core.sqlite3.Error):
        return {}
    if con is None:
        return {}
    try:
        return bug_memory.states(con)
    except core.sqlite3.Error:
        return {}
    finally:
        con.close()


def read(run_dir: str | Path, d: results.FolderRead, dups: dict[str, DupSearchResult]) -> list[Bug]:
    """The Bugs of the run folder `run_dir` (`d`, its results.load_run; `dups`, its saved duplicate checks,
    jira_dups.load_dups), for a command that renders no report (dup-check): its merged bugs and cases
    (results.folder_results, the verdicts alone) and memory's bug states; no audit is read, so no doubt rides."""
    run_dir = Path(run_dir)
    fr = results.folder_results(run_dir, d, judged=False)
    src = Sources(run_dir=run_dir, states=memory_states(), dups=dups)
    return [of(b, fr.cases, src) for b in fr.bugs]


def unfiled(bugs: list[Bug]) -> list[Bug]:
    """The Bugs dup-check searches Jira for: each CONFIRMED draft not filed here and not in Jira (a duplicate verdict
    files nothing: it is searched again, its verdict kept), never a BUG-n two Bugs share (one draft: no verdict could
    be told whose)."""
    return [
        b
        for b in bugs
        if b.draft is not None and b.standing not in ("filed here", "in Jira") and not b.entry.get("id_collision")
    ]
