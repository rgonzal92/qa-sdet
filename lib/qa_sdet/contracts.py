"""The types the code imports for its JSON, for the type checker only: modules import this under TYPE_CHECKING
(start-up time). The files come from agents, so run_folder.check_run, the PostToolUse hook and the readers validate them at
run time, and a value can still be any JSON. Each Literal matches the runtime's values (test_properties.ContractsMatchCode).
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, Literal, TypedDict

if TYPE_CHECKING:
    from .signals import Triage

JsonObj = dict[str, Any]  # a parsed JSON object: agents and users write these files, any value is possible
# a triage a caller made already, for the next reader of the same files: {a run file's resolved path: (the run as it
# was triaged, its signals.triage_signals)}; taken only for a run read the same (audit.owed, ingest, the report)
Known = dict[str, tuple[JsonObj, "Triage"]]

Verdict = Literal["FAIL", "BLOCKED", "PASS WITH NOTES", "PASS", "NOT STARTED"]  # results.VERDICT_ICON
# an affected location's status (impact_map.Location): before a run the first three, after one all but `covered`
LocationStatus = Literal["covered", "excluded", "uncovered", "verified", "failed", "blocked", "not verified"]
# an acceptance criterion's AC status (results.AcResult), spelled once: results.AC_STATUSES
AcStatus = Literal["Met", "Partially Met", "Not Met", "Not Verified", "Requires Clarification"]
# what a result leaves unsure (results.Reason): results' RUN_NOTES and CAVEATS, a ticket's drift, why it is BLOCKED
ReasonKind = Literal[
    "unread",
    "run blocked",
    "run unfinished",
    "run unknown",
    "severe signal",
    "prior",
    "unknown build",
    "partly unknown build",
    "uncovered ac",
    "excluded ac",
    "drift",
    "no evidence",
    "discovery gap",
    "unexplained question",
    "no cases",
    "repeated id",
    "BLOCKED",
    "NOT_RUN",
]
# why a case is BLOCKED (GLOSSARY, Block reason), spelled once: core.BLOCK_REASONS
BlockReason = Literal[
    "approval", "declined", "precheck", "setup", "compatibility", "sign-in", "page", "bug", "person", "rule", "other"
]
BugRefKind = Literal["draft", "hash", "jira", "none"]  # what a bug reference names (core.BugRef)
# what of a plan a plan-lint result is about (plan_file.LintItem), spelled once: plan_file.LINT_SOURCES
LintSource = Literal["ac", "ac fidelity", "impact", "approval", "rule", "live check", "question", "quality"]
# a run folder's Bug as it stands with Jira (GLOSSARY, Jira standing), spelled once: bug_standing.STANDINGS
JiraStanding = Literal["filed here", "in Jira", "duplicate", "regression", "likely duplicate", "to file", "to check"]
WalkState = Literal[
    "saved", "missing", "unreadable"
]  # a saved walk's state (saved_walk.SavedWalk, impact_map.ImpactMap.walk)


class Marker(TypedDict, total=False):  # qa-out/.active, written by ops.marker_start, read by hooks/guard.py
    expires: int
    faults: bool
    run_dir: str
    slug: str
    mode: str  # one of run_folder.MODE_NAMES; from dispatch
    run_id: str  # the explorer's run id (its brief's), from dispatch: the plugin log's events of the run name it
